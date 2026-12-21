"""
PhoneMic 后端服务单元测试
使用真实 HTTP/WebSocket 连接测试 Starlette 服务器。
所有 WebSocket 测试均通过 SecureChannel 认证后发送加密消息。
"""

import asyncio
import base64
import json
import logging
import multiprocessing
import threading
import time
import urllib.request
import urllib.error

import pytest
from websockets.sync.client import connect as ws_connect
from nacl.bindings import crypto_scalarmult
from nacl.public import PrivateKey, PublicKey, SealedBox
from hashlib import blake2b

from phonemic.bridge_queue import QueueEventBridge
from phonemic.server import api as api_mod
from phonemic.server.api import (
    set_bridge, start_server, stop_server, restart_server,
    push_config, send_to_phone, set_secure_channel, request_client_rescan,
)
from phonemic.tunnel.e2ee import SecureChannel
from phonemic.tunnel.crypto import create_provider
from phonemic.tunnel.frame import decode as frame_decode
from phonemic.tunnel.frame import encode as frame_encode

from conftest import get_test_port, shutdown_server, wait_for_server_ready
from conftest import PhoneSimulator


# ---------- 辅助函数 ----------


def _path_prefix(sc):
    """加密模式的随机路径前缀（明文模式为空串 → 根路径）。"""
    return f"/{sc.secret_path}" if sc.secret_path else ""


def ws_url(host, port, sc):
    """WebSocket 地址：加密模式带 /{secret} 前缀。"""
    return f"ws://{host}:{port}{_path_prefix(sc)}/ws"


def http_url(host, port, sc, path="/"):
    """HTTP 地址：加密模式带 /{secret} 前缀。"""
    return f"http://{host}:{port}{_path_prefix(sc)}{path}"


def authenticate(ws, phone):
    """完成三步握手（auth → auth_challenge → auth_proof），返回挑战帧内容。

    auth_challenge 是下行首帧（服务端 tx_seq=0，整帧加密）：必须在这里解密消费，
    手机端 rx 计数才能与服务端后续下行帧（config 等）对齐。
    """
    return phone.handshake(ws)


def authenticate_and_verify(ws, phone):
    """同上，并额外校验挑战帧的形态：nonce 为 16 字节 bin、不回显 algo。"""
    challenge = authenticate(ws, phone)
    assert isinstance(challenge["nonce"], bytes)
    assert len(challenge["nonce"]) == 16
    assert "algo" not in challenge
    assert "ts" not in challenge  # 旧 auth_ack 的装饰字段已随它一起退役
    return challenge


def consume_connect(queue, algo="xsalsa20"):
    """消费 connect 事件，并断言事件携带协商出的算法。"""
    msg_type, payload = queue.get(timeout=2)
    assert msg_type == "connect"
    assert payload == algo


def consume_initial_config(ws, phone):
    """认证后服务器发送的加密 config，消费并整帧解密验证。"""
    msg = ws.recv(timeout=2)
    inner = phone.decrypt(msg)
    assert inner["type"] == "config"
    assert "mobile_max_records" in inner


# ---------- Fixtures ----------
@pytest.fixture
def secure_server():
    """启动带安全通道的服务器并返回 (host, port, queue, sc)"""
    bridge = QueueEventBridge(multiprocessing.Queue())
    set_bridge(bridge)
    queue = bridge.queue
    host = "127.0.0.1"
    port = get_test_port()

    sc = SecureChannel(auth_method="url_fragment")
    set_secure_channel(sc)

    start_server(host, port, bridge)

    if not wait_for_server_ready(host, port, sc.secret_path):
        shutdown_server()
        pytest.fail("Server did not start within timeout")

    yield host, port, queue, sc

    shutdown_server()
    set_secure_channel(None)


@pytest.fixture
def server_no_sc():
    """启动不带安全通道的服务器（用于纯 HTTP 测试和 server lifecycle 测试）。"""
    bridge = QueueEventBridge(multiprocessing.Queue())
    set_bridge(bridge)
    host = "127.0.0.1"
    port = get_test_port()

    sc = SecureChannel(auth_method="url_fragment")
    set_secure_channel(sc)

    start_server(host, port, bridge)

    if not wait_for_server_ready(host, port, sc.secret_path):
        shutdown_server()
        pytest.fail("Server did not start within timeout")

    yield host, port, bridge, sc

    shutdown_server()
    set_secure_channel(None)


# ---------- 测试 WebSocket 消息处理 ----------
def test_websocket_message_parsing(secure_server):
    """验证加密 WebSocket 消息能正确解析并推送到队列"""
    host, port, queue, sc = secure_server
    phone = PhoneSimulator(sc.get_public_key_b64())

    with ws_connect(ws_url(host, port, sc)) as ws:
        authenticate(ws, phone)
        consume_connect(queue)
        consume_initial_config(ws, phone)

        ws.send(phone.encrypt({"type": "preview", "text": "hello"}))
        msg_type, text = queue.get(timeout=2)
        assert msg_type == "preview"
        assert text == "hello"

        ws.send(phone.encrypt({"type": "send", "text": "world"}))
        msg_type, text = queue.get(timeout=2)
        assert msg_type == "send"
        assert text == "world"


def test_websocket_invalid_frame(secure_server):
    """加密模式收到无法解密的帧 → 服务端关闭连接。

    解密失败意味着两端密钥/seq 计数失步，留在同一连接上只会持续错位；
    主动关闭让客户端走重连（新握手新建 Provider、seq 归零）恢复。
    """
    host, port, queue, sc = secure_server
    phone = PhoneSimulator(sc.get_public_key_b64())

    with ws_connect(ws_url(host, port, sc)) as ws:
        authenticate(ws, phone)
        consume_connect(queue)
        consume_initial_config(ws, phone)

        # 发送无法解密的字节（明文 msgpack 也会被当密文解密失败）
        ws.send(b"this is not msgpack")
        with pytest.raises(Exception):
            ws.recv(timeout=3)  # 服务端主动关闭，而非静默丢弃


def test_connection_lifecycle(secure_server):
    """测试连接/断开事件是否正确推送"""
    host, port, queue, sc = secure_server
    phone = PhoneSimulator(sc.get_public_key_b64())

    with ws_connect(ws_url(host, port, sc)) as ws:
        authenticate(ws, phone)
        event, _ = queue.get(timeout=2)
        assert event == "connect"

    event, _ = queue.get(timeout=2)
    assert event == "disconnect"


def test_only_one_active_connection(secure_server):
    """新连接应自动替换旧连接"""
    host, port, queue, sc = secure_server
    phone = PhoneSimulator(sc.get_public_key_b64())

    ws1 = ws_connect(ws_url(host, port, sc))
    authenticate(ws1, phone)
    event, _ = queue.get(timeout=2)
    assert event == "connect"
    ws1.recv(timeout=2)  # config

    ws2 = ws_connect(ws_url(host, port, sc))
    # 新连接会替换旧连接
    authenticate(ws2, phone)

    events = []
    for _ in range(2):
        event, _ = queue.get(timeout=2)
        events.append(event)
    assert "disconnect" in events
    assert "connect" in events

    ws1.close()
    ws2.close()


def test_config_message_on_connect(secure_server):
    """连接后客户端应收到加密的 config 消息"""
    host, port, queue, sc = secure_server
    phone = PhoneSimulator(sc.get_public_key_b64())

    with ws_connect(ws_url(host, port, sc)) as ws:
        authenticate(ws, phone)
        consume_connect(queue)

        # 客户端应收到加密的 config 消息
        msg = ws.recv(timeout=2)
        inner = phone.decrypt(msg)
        assert inner["type"] == "config"
        assert "mobile_max_records" in inner
        assert isinstance(inner["mobile_max_records"], int)


def test_config_message_includes_send_mode(secure_server):
    """初始 config 必须携带手机端发送方式（空串=默认，不干预手机端）"""
    host, port, queue, sc = secure_server
    phone = PhoneSimulator(sc.get_public_key_b64())

    with ws_connect(ws_url(host, port, sc)) as ws:
        authenticate(ws, phone)
        consume_connect(queue)

        inner = phone.decrypt(ws.recv(timeout=2))
        assert inner["type"] == "config"
        assert "mobile_send_mode" in inner
        assert inner["mobile_send_mode"] in ("", "auto", "manual")


def test_push_send_mode_to_connected_phone(secure_server):
    """设置变更时以单键形式推送 mobile_send_mode"""
    host, port, queue, sc = secure_server
    phone = PhoneSimulator(sc.get_public_key_b64())

    with ws_connect(ws_url(host, port, sc)) as ws:
        authenticate(ws, phone)
        consume_connect(queue)
        consume_initial_config(ws, phone)

        assert push_config("mobile_send_mode", "manual") is True

        inner = phone.decrypt(ws.recv(timeout=2))
        assert inner["type"] == "config"
        assert inner["mobile_send_mode"] == "manual"


def test_push_config_to_connected_phone(secure_server):
    """push_config 应实时推送加密的配置更新到已连接的手机端"""
    host, port, queue, sc = secure_server
    phone = PhoneSimulator(sc.get_public_key_b64())

    with ws_connect(ws_url(host, port, sc)) as ws:
        authenticate(ws, phone)
        consume_connect(queue)
        consume_initial_config(ws, phone)

        result = push_config("mobile_max_records", 25)
        assert result is True

        msg = ws.recv(timeout=2)
        inner = phone.decrypt(msg)
        assert inner["type"] == "config"
        assert inner["mobile_max_records"] == 25


def test_send_to_phone_custom_message(secure_server):
    """send_to_phone 应能推送加密的自定义消息"""
    host, port, queue, sc = secure_server
    phone = PhoneSimulator(sc.get_public_key_b64())

    with ws_connect(ws_url(host, port, sc)) as ws:
        authenticate(ws, phone)
        consume_connect(queue)
        consume_initial_config(ws, phone)

        result = send_to_phone({"type": "notice", "text": "hello from server"})
        assert result is True

        msg = ws.recv(timeout=2)
        inner = phone.decrypt(msg)
        assert inner["type"] == "notice"
        assert inner["text"] == "hello from server"


def test_request_client_rescan_notifies_and_closes(secure_server):
    """request_client_rescan：通知已连接手机重新扫码，随后关闭连接。"""
    host, port, queue, sc = secure_server
    phone = PhoneSimulator(sc.get_public_key_b64())

    with ws_connect(ws_url(host, port, sc)) as ws:
        authenticate(ws, phone)
        consume_connect(queue)
        consume_initial_config(ws, phone)

        # 触发重新扫码通知（如用户切换加密开关）
        assert request_client_rescan() is True

        # 手机端收到 reconnect 消息（加密信封，解密后为明文指令）
        msg = ws.recv(timeout=2)
        inner = phone.decrypt(msg)
        assert inner["type"] == "reconnect"
        assert inner["reason"] == "config_changed"

        # 连接随后被服务端关闭
        with pytest.raises(Exception):
            ws.recv(timeout=3)

    # 断开事件已推送
    msg_type, _ = queue.get(timeout=2)
    assert msg_type == "disconnect"


def test_request_client_rescan_when_disconnected():
    """没有活动连接时 request_client_rescan 应返回 False。"""
    bridge = QueueEventBridge(multiprocessing.Queue())
    set_bridge(bridge)
    sc = SecureChannel(auth_method="url_fragment")
    set_secure_channel(sc)

    assert request_client_rescan() is False

    set_secure_channel(None)


def test_send_to_phone_when_disconnected():
    """没有连接时 send_to_phone 应返回 False"""
    bridge = QueueEventBridge(multiprocessing.Queue())
    set_bridge(bridge)
    sc = SecureChannel(auth_method="url_fragment")
    set_secure_channel(sc)

    result = send_to_phone({"type": "test"})
    assert result is False

    set_secure_channel(None)


def test_unknown_inner_type_tolerance(secure_server):
    """未知内部消息类型不应崩溃"""
    host, port, queue, sc = secure_server
    phone = PhoneSimulator(sc.get_public_key_b64())

    with ws_connect(ws_url(host, port, sc)) as ws:
        authenticate(ws, phone)
        consume_connect(queue)
        consume_initial_config(ws, phone)

        # 发送加密的未知类型消息（服务器会记录警告但不断开）
        ws.send(phone.encrypt({"type": "unknown_type", "text": "???"}))
        time.sleep(0.3)

        # 后续合法消息应正常工作
        ws.send(phone.encrypt({"type": "preview", "text": "still working"}))
        msg_type, text = queue.get(timeout=2)
        assert msg_type == "preview"
        assert text == "still working"


# ---------- 端到端完整流程测试 ----------
def test_full_e2e_flow(secure_server):
    """完整端到端流程：三步握手→config解密→双向消息→断连"""
    host, port, queue, sc = secure_server
    phone = PhoneSimulator(sc.get_public_key_b64())

    with ws_connect(ws_url(host, port, sc)) as ws:
        # 1. 三步握手：auth（明文）→ auth_challenge → auth_proof（均加密）
        challenge = authenticate_and_verify(ws, phone)

        # 2. 握手走完才有 connect 事件（认证失败发生在注册之前）
        event, _ = queue.get(timeout=2)
        assert event == "connect"

        # 3. 接收并解密 config
        config_inner = phone.decrypt(ws.recv(timeout=2))
        assert config_inner["type"] == "config"
        assert "mobile_max_records" in config_inner

        # 4. 发送加密消息 → 服务器接收
        ws.send(phone.encrypt({"type": "preview", "text": "hello e2e"}))
        msg_type, text = queue.get(timeout=2)
        assert msg_type == "preview"
        assert text == "hello e2e"

        # 5. 服务器推送 → 客户端解密
        send_to_phone({"type": "notice", "text": "server push"})
        msg = ws.recv(timeout=2)
        notice_inner = phone.decrypt(msg)
        assert notice_inner["type"] == "notice"
        assert notice_inner["text"] == "server push"

    # 6. 断连后应收到 disconnect 事件
    event, _ = queue.get(timeout=2)
    assert event == "disconnect"


def test_auth_challenge_decryption(secure_server):
    """验证客户端能解密 auth_challenge 并回 auth_proof（模拟 JS 端 makeAuthProof）"""
    host, port, queue, sc = secure_server
    phone = PhoneSimulator(sc.get_public_key_b64())

    with ws_connect(ws_url(host, port, sc)) as ws:
        ws.send(frame_encode(phone.make_auth()))

        # 整帧解密：seq 由 Provider 内部校验（首帧 seq=0）
        inner = phone.decrypt(ws.recv(timeout=5))
        assert inner["type"] == "auth_challenge"
        assert isinstance(inner["nonce"], bytes)
        assert len(inner["nonce"]) == 16

        # 回 auth_proof 后服务端才认为握手完成
        ws.send(phone.encrypt({"type": "auth_proof", "nonce": inner["nonce"]}))
        event, _ = queue.get(timeout=2)
        assert event == "connect"


def test_close_reason_is_byte_truncated():
    """close reason 按字节裁：非 ASCII 不能撑爆 WS close 帧 123 字节的上限。

    拒绝原因里可能带对端提供的算法名（`algorithm '<algo>' not allowed`），
    按字符截断会让 CJK 膨胀到上限之外、close 直接抛异常。
    """
    assert api_mod._close_reason("") == ""
    assert len(api_mod._close_reason("x" * 500).encode("utf-8")) <= 100
    # 每字 3 字节：99 字节塞得下 33 字，第 34 字会越界
    assert api_mod._close_reason("算" * 200) == "算" * 33
    assert len(api_mod._close_reason("算" * 200).encode("utf-8")) <= 100
    # 孤立代理项（无法直接 UTF-8 编码）不能让它抛异常
    assert len(api_mod._close_reason("a\ud800b").encode("utf-8")) <= 100


def test_reconnection_cycle(secure_server):
    """模拟客户端断连后重连的完整流程（复现重连场景）"""
    host, port, queue, sc = secure_server
    phone = PhoneSimulator(sc.get_public_key_b64())

    # ---- 第一次连接 ----
    with ws_connect(ws_url(host, port, sc)) as ws1:
        authenticate_and_verify(ws1, phone)
        consume_connect(queue)
        consume_initial_config(ws1, phone)

        ws1.send(phone.encrypt({"type": "preview", "text": "first"}))
        msg_type, text = queue.get(timeout=2)
        assert msg_type == "preview"
        assert text == "first"

    # 断连事件
    event, _ = queue.get(timeout=2)
    assert event == "disconnect"

    # ---- 第二次连接（重连）----
    with ws_connect(ws_url(host, port, sc)) as ws2:
        authenticate_and_verify(ws2, phone)
        consume_connect(queue)
        consume_initial_config(ws2, phone)

        ws2.send(phone.encrypt({"type": "send", "text": "second"}))
        msg_type, text = queue.get(timeout=2)
        assert msg_type == "send"
        assert text == "second"

    event, _ = queue.get(timeout=2)
    assert event == "disconnect"


def test_rapid_reconnect(secure_server):
    """快速重连：连接→认证→立即断开→重连（模拟日志中的重连循环）"""
    host, port, queue, sc = secure_server
    phone = PhoneSimulator(sc.get_public_key_b64())

    for i in range(3):
        with ws_connect(ws_url(host, port, sc)) as ws:
            authenticate_and_verify(ws, phone)
            consume_connect(queue)
            consume_initial_config(ws, phone)

            ws.send(phone.encrypt({
                "type": "preview", "text": f"cycle {i}"
            }))
            msg_type, text = queue.get(timeout=2)
            assert msg_type == "preview"
            assert text == f"cycle {i}"

        event, _ = queue.get(timeout=2)
        assert event == "disconnect"


# ---------- 测试 HTTP 路由（加密模式带 /{secret} 前缀）----------
def test_get_root_returns_html(server_no_sc):
    """GET /{secret}/ 应返回 HTML 响应"""
    host, port, _, sc = server_no_sc
    url = http_url(host, port, sc, "/")
    resp = urllib.request.urlopen(url, timeout=2)
    assert resp.status == 200
    assert "text/html" in resp.headers.get("content-type", "")
    body = resp.read().decode("utf-8")
    assert len(body) > 0


def test_lang_json_route(server_no_sc):
    """GET /{secret}/api/lang.json 返回当前语言的手机端翻译段，且禁用缓存"""
    host, port, _, sc = server_no_sc
    url = http_url(host, port, sc, "/api/lang.json")
    resp = urllib.request.urlopen(url, timeout=2)
    assert resp.status == 200
    assert "application/json" in resp.headers.get("content-type", "")

    cache_control = resp.headers.get("cache-control", "")
    assert "no-cache" in cache_control, f"Expected no-cache, got: {cache_control}"

    data = json.loads(resp.read().decode("utf-8"))
    assert isinstance(data, dict)
    assert len(data) > 0, "language data should not be empty"


def test_favicon_route(server_no_sc):
    """GET /{secret}/favicon.ico 应返回图标文件"""
    host, port, _, sc = server_no_sc
    url = http_url(host, port, sc, "/favicon.ico")
    resp = urllib.request.urlopen(url, timeout=2)
    assert resp.status == 200
    content_type = resp.headers.get("content-type", "")
    assert "image" in content_type, f"Expected image content-type, got: {content_type}"
    body = resp.read()
    assert len(body) > 0, "favicon body should not be empty"


def test_sodium_js_route(server_no_sc):
    """GET /{secret}/sodium.js 应返回完整的 JS 文件（非 gzip）"""
    host, port, _, sc = server_no_sc
    req = urllib.request.Request(
        http_url(host, port, sc, "/sodium.js"),
        headers={"Accept-Encoding": "identity"},
    )
    resp = urllib.request.urlopen(req, timeout=5)
    assert resp.status == 200
    assert "javascript" in resp.headers.get("content-type", "")
    body = resp.read()
    # 内容已由 libsodium（1.0MB）换成 noble 产物（62.8KB）：仍要求是完整库，
    # 只是量级下降一个数量级。
    assert len(body) > 50000, f"sodium.js too small: {len(body)} bytes"


def test_sodium_js_gzip_route(server_no_sc):
    """GET /{secret}/sodium.js 带 gzip 应返回压缩文件"""
    host, port, _, sc = server_no_sc
    req = urllib.request.Request(
        http_url(host, port, sc, "/sodium.js"),
        headers={"Accept-Encoding": "gzip"},
    )
    resp = urllib.request.urlopen(req, timeout=5)
    assert resp.status == 200
    assert resp.headers.get("Content-Encoding") == "gzip"
    body = resp.read()
    # 预压缩的 sodium.js.gz 已删除（它会在 gzip 请求下继续发旧 libsodium）；
    # 现在由 GZipMiddleware 实时压缩 62.8KB 的 noble 产物，约 23KB。
    assert len(body) > 20000, f"sodium.js gzip too small: {len(body)} bytes"


# ---------- 测试手机端日志回传（POST /{secret}/api/client-log）----------
@pytest.fixture
def debug_mode(monkeypatch):
    """打开调试开关。

    日志回传入口只在调试模式（PHONEMIC_DEBUG=1 / --debug）下存在，默认运行
    一律 404；这里打桩等价于带着开关启动，服务端跑在本进程线程里，调用时现查。
    """
    monkeypatch.setattr(api_mod, "is_debug_mode", lambda: True)


def _post(url, payload: bytes):
    """POST 原始字节并返回响应（异常由调用方断言状态码）。"""
    req = urllib.request.Request(
        url, data=payload, method="POST",
        headers={"Content-Type": "application/json"},
    )
    return urllib.request.urlopen(req, timeout=2)


def test_client_log_route(server_no_sc, caplog, debug_mode):
    """手机端日志应原样打进服务端日志，并返回 204（不回帧、不落盘）"""
    host, port, _, sc = server_no_sc
    url = http_url(host, port, sc, "/api/client-log")
    now = int(time.time() * 1000)
    entries = [
        [now, "warn", "[WS] closed code=1006 clean=false"],
        [now + 1, "error", "auth_challenge decrypt failed"],
    ]
    body = json.dumps({"ua": "pytest-mobile-ua", "entries": entries}).encode("utf-8")

    caplog.set_level(logging.INFO)
    resp = _post(url, body)
    assert resp.status == 204

    # 手机端原样回传的现场必须能在服务端日志里看到（含时间戳与级别）
    assert "[WS] closed code=1006 clean=false" in caplog.text
    assert "auth_challenge decrypt failed" in caplog.text
    assert "pytest-mobile-ua" in caplog.text


def test_client_log_rejects_bad_payload(server_no_sc, debug_mode):
    """非法 JSON 或缺 entries 一律 400：日志入口不能变成异常源"""
    host, port, _, sc = server_no_sc
    url = http_url(host, port, sc, "/api/client-log")

    for payload in (b"{not json", json.dumps({"ua": "x"}).encode("utf-8"),
                    json.dumps([1, 2, 3]).encode("utf-8")):
        with pytest.raises(urllib.error.HTTPError) as ei:
            _post(url, payload)
        assert ei.value.code == 400


def test_client_log_rejects_oversize(server_no_sc, debug_mode):
    """超过体积上限直接 413，避免日志入口被滥用打爆服务端日志"""
    host, port, _, sc = server_no_sc
    url = http_url(host, port, sc, "/api/client-log")
    entry = [int(time.time() * 1000), "info", "x" * 500]
    payload = json.dumps({"ua": "x", "entries": [entry] * 600}).encode("utf-8")
    assert len(payload) > 256 * 1024

    with pytest.raises(urllib.error.HTTPError) as ei:
        _post(url, payload)
    assert ei.value.code == 413


def test_post_to_readonly_path_is_405(server_no_sc):
    """只读资源不接受 POST：分发处按方法分流，其余路径一律 405"""
    host, port, _, sc = server_no_sc
    with pytest.raises(urllib.error.HTTPError) as ei:
        _post(http_url(host, port, sc, "/api/lang.json"), b"{}")
    assert ei.value.code == 405


# ---------- 集成测试 ----------
def test_real_server_with_websocket_client():
    """启动真实服务，使用同步 WebSocket 客户端测试多种加密消息"""
    bridge = QueueEventBridge(multiprocessing.Queue())
    set_bridge(bridge)
    queue = bridge.queue
    host = "127.0.0.1"
    port = get_test_port()

    sc = SecureChannel(auth_method="url_fragment")
    set_secure_channel(sc)

    start_server(host, port, bridge)

    if not wait_for_server_ready(host, port, sc.secret_path):
        shutdown_server()
        pytest.fail("Server did not start within timeout")

    phone = PhoneSimulator(sc.get_public_key_b64())

    test_msgs = [
        ("preview", "integration test"),
        ("send", "你好世界 🌍😊 日本語 漢字"),
        ("preview", "Hello, PhoneMic!"),
        ("preview", ""),
        ("preview", "A" * 11000),
        ("preview", "🐍✨ 混合符号 ¥€$ 测试"),
        ("preview", "  前后空格  "),
        ("preview", "\n\t多行文本\n第二行"),
        ("send", "普通发送"),
        ("send", "超长发送" + "B" * 15000),
        ("send", "表情包 😀😂😍"),
        ("send", ""),
        ("send", "  修剪测试  "),
    ]

    try:
        with ws_connect(ws_url(host, port, sc)) as ws:
            authenticate(ws, phone)
            consume_connect(queue)
            consume_initial_config(ws, phone)

            for orig_type, orig_text in test_msgs:
                ws.send(phone.encrypt({"type": orig_type, "text": orig_text}))
                msg_type, text = queue.get(timeout=2)
                assert msg_type == orig_type
                assert text == orig_text
    finally:
        stop_server()
        set_secure_channel(None)

    msg_type, _ = queue.get(timeout=2)
    assert msg_type == "disconnect"


# ---------- 服务器生命周期测试 ----------
def test_ws_protocol_impl_is_not_legacy(server_no_sc):
    """服务端实际加载的 WS 协议栈必须是 websockets 的新实现（非 legacy）。

    api.py 的 uvicorn.Config 显式传 ws="websockets-sansio"。uvicorn 默认的
    ws="auto" 会挑 websockets_impl —— 它建在 websockets.legacy 上，websockets 16
    下启动即抛三个 DeprecationWarning，且 legacy 栈终将被移除。
    这条断言读的是运行中服务端的真实配置，因此「删掉 ws= 参数」会确定性变红。
    """
    # 局部导入：uvicorn 内部模块若改名/迁移，只失败这一条，不拖垮整个文件
    from uvicorn.protocols.websockets.websockets_sansio_impl import WebSocketsSansIOProtocol

    assert api_mod._server is not None, "server 未启动，配置无从校验"
    assert api_mod._server.config.ws_protocol_class is WebSocketsSansIOProtocol


def test_server_start_stop():
    """验证 start_server / stop_server 能正常启停且释放端口"""
    host = "127.0.0.1"
    port = get_test_port()
    bridge = QueueEventBridge(multiprocessing.Queue())
    sc = SecureChannel(auth_method="url_fragment")
    set_secure_channel(sc)

    start_server(host, port, bridge)

    assert wait_for_server_ready(host, port, sc.secret_path), "Server did not start"

    # shutdown_server 返回时线程已退出、监听套接字已关闭，不必再 sleep 等端口。
    # 那条 sleep(0.5) 在慢机器上照样可能不够（真的没释放时它却会白白通过前一秒）。
    shutdown_server()
    set_secure_channel(None)

    # timeout 只用来区分"秒回"和"不回应"：服务端活着时本机 5ms 内就会给 404，
    # 0.2s 已是 40 倍余量。而 Windows 对无人监听的端口**丢包不回 RST**，给 1s
    # 就是让这条断言每次实等满 1 秒（同 test_keepalive 里的那个坑）。
    with pytest.raises((urllib.error.URLError, OSError, ConnectionRefusedError)):
        urllib.request.urlopen(f"http://{host}:{port}/", timeout=0.2)


def test_server_restart_cycle():
    """验证服务器 stop 后可以重新 start（模拟网络切换场景）"""
    host = "127.0.0.1"
    port = get_test_port()
    port2 = get_test_port()
    bridge = QueueEventBridge(multiprocessing.Queue())
    set_bridge(bridge)
    sc = SecureChannel(auth_method="url_fragment")
    set_secure_channel(sc)

    start_server(host, port, bridge)
    assert wait_for_server_ready(host, port, sc.secret_path), "First start failed"

    shutdown_server()

    start_server(host, port2, bridge)
    assert wait_for_server_ready(host, port2, sc.secret_path), "Restart failed"

    phone = PhoneSimulator(sc.get_public_key_b64())

    with ws_connect(ws_url(host, port2, sc)) as ws:
        authenticate(ws, phone)
        consume_connect(bridge.queue)
        consume_initial_config(ws, phone)

        ws.send(phone.encrypt({"type": "preview", "text": "after restart"}))
        msg_type, text = bridge.queue.get(timeout=2)
        assert msg_type == "preview"
        assert text == "after restart"

    shutdown_server()
    set_secure_channel(None)


# ---------- 测试 restart_server（模式切换）----------
def test_restart_server_with_different_host():
    """restart_server 应能切换绑定地址（模拟 LAN→Cloudflare 模式切换）"""
    port = get_test_port()
    bridge = QueueEventBridge(multiprocessing.Queue())
    set_bridge(bridge)
    sc = SecureChannel(auth_method="url_fragment")
    set_secure_channel(sc)

    start_server("0.0.0.0", port, bridge)
    assert wait_for_server_ready("127.0.0.1", port, sc.secret_path), "LAN mode start failed"

    restart_server("127.0.0.1", port, bridge)
    assert wait_for_server_ready("127.0.0.1", port, sc.secret_path), "Cloudflare mode restart failed"

    phone = PhoneSimulator(sc.get_public_key_b64())

    with ws_connect(ws_url("127.0.0.1", port, sc)) as ws:
        authenticate(ws, phone)
        consume_connect(bridge.queue)
        consume_initial_config(ws, phone)

        ws.send(phone.encrypt({"type": "preview", "text": "after mode switch"}))
        msg_type, text = bridge.queue.get(timeout=2)
        assert msg_type == "preview"
        assert text == "after mode switch"

    shutdown_server()
    set_secure_channel(None)


def test_restart_server_preserves_bridge():
    """restart_server 后 bridge 仍能正常推送加密消息"""
    port = get_test_port()
    port2 = get_test_port()
    bridge = QueueEventBridge(multiprocessing.Queue())
    set_bridge(bridge)
    sc = SecureChannel(auth_method="url_fragment")
    set_secure_channel(sc)

    start_server("127.0.0.1", port, bridge)
    assert wait_for_server_ready("127.0.0.1", port, sc.secret_path)

    shutdown_server()
    start_server("127.0.0.1", port2, bridge)
    assert wait_for_server_ready("127.0.0.1", port2, sc.secret_path)

    phone = PhoneSimulator(sc.get_public_key_b64())

    with ws_connect(ws_url("127.0.0.1", port2, sc)) as ws:
        authenticate(ws, phone)
        consume_connect(bridge.queue)
        consume_initial_config(ws, phone)

        result = send_to_phone({"type": "notice", "text": "post-restart"})
        assert result is True

        msg = ws.recv(timeout=2)
        inner = phone.decrypt(msg)
        assert inner["text"] == "post-restart"

    shutdown_server()
    set_secure_channel(None)


# ---------- 并发连接：认证后才抢占 ----------
class TestConnectionPreemption:
    """新连接必须先通过握手才能抢占活动连接。

    握手中的连接不得改变活动连接的加密状态，否则攻击者可用一次
    未认证的连接把通信降级为明文。
    """

    def _assert_still_encrypted(self, ws, phone, value):
        """推送配置并断言活动连接收到的仍是整帧加密的下行帧。"""
        assert push_config("mobile_max_records", value) is True
        msg = ws.recv(timeout=2)
        inner = phone.decrypt(msg)
        assert inner["type"] == "config", f"活动连接被降级为明文: {inner}"
        assert inner["mobile_max_records"] == value

    def test_silent_connection_does_not_downgrade_active(self, secure_server):
        """新连接建连后不发 auth，活动连接保持加密。"""
        host, port, queue, sc = secure_server
        phone = PhoneSimulator(sc.get_public_key_b64())

        with ws_connect(ws_url(host, port, sc)) as ws:
            authenticate_and_verify(ws, phone)
            consume_connect(queue)
            consume_initial_config(ws, phone)

            with ws_connect(ws_url(host, port, sc)):
                self._assert_still_encrypted(ws, phone, 42)

            time.sleep(0.3)
            self._assert_still_encrypted(ws, phone, 7)

    def test_rejected_auth_does_not_downgrade_active(self, secure_server):
        """新连接认证失败，活动连接保持加密且不被抢占。"""
        host, port, queue, sc = secure_server
        phone = PhoneSimulator(sc.get_public_key_b64())

        with ws_connect(ws_url(host, port, sc)) as ws:
            authenticate_and_verify(ws, phone)
            consume_connect(queue)
            consume_initial_config(ws, phone)

            with ws_connect(ws_url(host, port, sc)) as intruder:
                bogus = {"type": "auth", "algo": "xsalsa20", "data": b"bogus"}
                intruder.send(frame_encode(bogus))
                # 认证前失败：不回消息层帧、直接 close 4001
                with pytest.raises(Exception):
                    intruder.recv(timeout=2)

            time.sleep(0.3)
            self._assert_still_encrypted(ws, phone, 13)

    def test_authenticated_connection_replaces_active(self, secure_server):
        """认证成功的新连接正常抢占，旧连接被关闭。"""
        host, port, queue, sc = secure_server
        phone_a = PhoneSimulator(sc.get_public_key_b64())

        with ws_connect(ws_url(host, port, sc)) as ws_a:
            authenticate_and_verify(ws_a, phone_a)
            consume_connect(queue)
            consume_initial_config(ws_a, phone_a)

            phone_b = PhoneSimulator(sc.get_public_key_b64())
            with ws_connect(ws_url(host, port, sc)) as ws_b:
                authenticate_and_verify(ws_b, phone_b)

                # 旧连接被抢占，先收到 disconnect 再收到新连接的 connect
                msg_type, _ = queue.get(timeout=2)
                assert msg_type == "disconnect"
                consume_connect(queue)
                consume_initial_config(ws_b, phone_b)

                assert push_config("mobile_max_records", 99) is True
                msg = ws_b.recv(timeout=2)
                inner = phone_b.decrypt(msg)
                assert inner["type"] == "config"
                assert inner["mobile_max_records"] == 99

            with pytest.raises(Exception):
                ws_a.recv(timeout=2)
# ---------- 日志级别与调试模式标记 ----------


class TestLogLevelResolution:
    """PHONEMIC_LOG 的三档解析：info 默认 / debug / trace，旧开关等价 trace。"""

    @pytest.mark.parametrize("env,expected", [
        ({}, "info"),
        ({"PHONEMIC_LOG": "debug"}, "debug"),
        ({"PHONEMIC_LOG": "trace"}, "trace"),
        ({"PHONEMIC_LOG": "DEBUG"}, "debug"),
        ({"PHONEMIC_LOG": "nonsense"}, "info"),
        ({"PHONEMIC_WS_DEBUG": "1"}, "trace"),
        ({"PHONEMIC_WS_DEBUG": "0"}, "info"),
        ({"PHONEMIC_LOG": "debug", "PHONEMIC_WS_DEBUG": "1"}, "trace"),
    ])
    def test_resolve(self, monkeypatch, env, expected):
        monkeypatch.delenv("PHONEMIC_LOG", raising=False)
        monkeypatch.delenv("PHONEMIC_WS_DEBUG", raising=False)
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        assert api_mod._resolve_log_level() == expected


class TestDevModeMarkInjection:
    """注入给手机页面的调试标记：调试模式为 true，默认运行（含打包版）为 false。

    判定依据是显式开关 phonemic.utils.debug.is_debug_mode()，不再由
    is_frozen()（源码/打包）代劳。
    """

    def _body(self, monkeypatch, debug):
        monkeypatch.setattr(api_mod, "is_debug_mode", lambda: debug)
        return api_mod._serve_mobile().body.decode("utf-8")

    def test_debug_mode_injects_true(self, monkeypatch):
        body = self._body(monkeypatch, True)
        assert "window.__PHONEMIC_DEV__ = true" in body
        # 占位符必须被替换掉，否则客户端拿不到标记
        assert api_mod._DEV_MODE_MARK not in body

    def test_default_run_injects_false(self, monkeypatch):
        body = self._body(monkeypatch, False)
        assert "window.__PHONEMIC_DEV__ = false" in body
        assert api_mod._DEV_MODE_MARK not in body


class _FakeLogRequest:
    """伪 Request：frozen 分支会先把请求体排空再回 404（理由见 api.py），
    所以桩必须提供 stream()——真实 Request 由 starlette 提供。"""

    method = "POST"

    def __init__(self):
        self.drained = False

    def stream(self):
        async def _iter():
            self.drained = True
            yield b'{"entries": [[0, "info", "x"]]}'

        return _iter()

    async def body(self):
        return b'{"entries": [[0, "info", "x"]]}'


def _run_in_thread(coro):
    """在独立线程里跑协程。

    必须在独立线程：pytest-playwright 会让当前线程处于 running event loop 中，
    直接 asyncio.run() 会抛 RuntimeError，协程永不被 await。
    """
    box = {}

    def worker():
        box["resp"] = asyncio.run(coro)

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join()
    return box["resp"]


def _clear_secret_path(monkeypatch):
    """清掉加密通道：无 secret 前缀时白名单路径才可预测（见 _normalize_path）。"""
    monkeypatch.setattr(api_mod, "_secure_channel", None)


class TestClientLogEndpoint:
    """手机端日志回传入口：非调试模式整个关掉（手机端也不会发）。"""

    def test_404_when_not_debug(self, monkeypatch):
        monkeypatch.setattr(api_mod, "is_debug_mode", lambda: False)
        req = _FakeLogRequest()
        assert _run_in_thread(api_mod._receive_client_log(req)).status_code == 404
        # 404 之前必须排空 body，否则 Connection: close 下客户端读不到响应
        assert req.drained is True

    def test_dispatch_404_when_not_debug(self, monkeypatch):
        """走分发层也必须 404，不能在 _dispatch_http 里先拦成 405。

        曾经在分发处加过 `not is_frozen()`（现为 `not is_debug_mode()`）判断：
        关掉时这个端点会变成 405，而 _receive_client_log 的非调试分支成了
        生产路径不可达的死代码。
        """
        monkeypatch.setattr(api_mod, "is_debug_mode", lambda: False)
        _clear_secret_path(monkeypatch)
        req = _FakeLogRequest()
        resp = _run_in_thread(api_mod._dispatch_http(req, "/api/client-log"))
        assert resp.status_code == 404
        assert req.drained is True


class TestDebugLogRoute:
    """debug_log.js：只在调试模式下下发，默认运行 404（_serve_debug_log 唯一入口）。"""

    def test_debug_mode_serves_file(self, monkeypatch):
        monkeypatch.setattr(api_mod, "is_debug_mode", lambda: True)
        resp = api_mod._serve_debug_log()
        assert resp.status_code == 200
        assert resp.media_type == "application/javascript"

    def test_not_debug_404(self, monkeypatch):
        monkeypatch.setattr(api_mod, "is_debug_mode", lambda: False)
        assert api_mod._serve_debug_log().status_code == 404

    def test_missing_file_404(self, monkeypatch, tmp_path):
        """产物里缺文件（自定义构建）：必须 404，不能拖到 FileResponse 抛 500。"""
        monkeypatch.setattr(api_mod, "is_debug_mode", lambda: True)
        monkeypatch.setattr(api_mod, "get_res_path", lambda _name: str(tmp_path / "nope.js"))
        assert api_mod._serve_debug_log().status_code == 404

    def test_dispatch_reaches_it(self, monkeypatch):
        """分发处必须真的调用 _serve_debug_log（否则它又是死代码）。"""
        monkeypatch.setattr(api_mod, "is_debug_mode", lambda: False)
        _clear_secret_path(monkeypatch)

        class _Req:
            method = "GET"

        resp = _run_in_thread(api_mod._dispatch_http(_Req(), "/debug_log.js"))
        assert resp.status_code == 404


class TestTestPageRoute:
    """/test：与 debug_log.js 同构 —— 调试门禁在处理器内部。

    门禁必须在 `_serve_test` 里而不是 `_normalize_path`：加密模式的 secret 分支
    是整条透传的，归一化层只看得见明文分支，`/{secret}/test` 会绕过开关
    （回归用例见 test_dispatcher.py::TestDebugOnlyResources）。
    """

    def test_debug_mode_serves_page(self, monkeypatch):
        monkeypatch.setattr(api_mod, "is_debug_mode", lambda: True)
        resp = api_mod._serve_test()
        assert resp.status_code == 200
        assert resp.media_type == "text/html"

    def test_not_debug_404(self, monkeypatch):
        monkeypatch.setattr(api_mod, "is_debug_mode", lambda: False)
        resp = api_mod._serve_test()
        assert resp.status_code == 404
        # 裸 404（与 debug_log.js 一致），不是带错误提示的 HTML
        assert resp.body == b""

    def test_missing_file_404(self, monkeypatch, tmp_path):
        monkeypatch.setattr(api_mod, "is_debug_mode", lambda: True)
        monkeypatch.setattr(api_mod, "get_res_path", lambda _name: str(tmp_path / "nope.html"))
        assert api_mod._serve_test().status_code == 404


# ---------- 手机端上行 config（wire-protocol.md §7）----------
# 手机端设置页是这几项配置的**唯一编辑入口**，PC 的 settings.json 是唯一真相源。
# 后端职责：白名单 + 规范化 + 「恰好回一帧真实值」（手机端据此自愈）。


@pytest.fixture
def isolated_settings(tmp_path):
    """把 settings.json 指到临时目录，并把相关键落到已知值。

    两者都必要：前者避免改写开发者本机配置，后者避免用例结论受本机真实设置影响
    （这些用例断言的是「值变化能否触发回声」，起点若是目标值就永远等不到那一帧）。
    """
    from phonemic.utils.settings_manager import SettingsManager

    sm = SettingsManager.instance()
    snapshot = dict(sm._settings)
    saved_path = sm._config_path
    sm._config_path = tmp_path / "settings.json"
    sm._settings.update({
        "mobile_max_records": 10,
        "mobile_send_mode": "",
        "mobile_show_clear_btn": True,
        "mobile_show_quick_bar": True,
        "mobile_quick_actions": [{"keys": "enter"}],
        "mobile_ios_voice_probe": True,
    })
    try:
        yield sm
    finally:
        sm._settings = snapshot
        sm._config_path = saved_path


def _uplink(ws, phone, key, value):
    """发一帧上行 config（加密）。"""
    ws.send(phone.encrypt({"type": "config", "key": key, "value": value}))


class TestUplinkConfig:
    def _connected(self, secure_server, queue_empty=True):
        host, port, queue, sc = secure_server
        phone = PhoneSimulator(sc.get_public_key_b64())
        ws = ws_connect(ws_url(host, port, sc))
        authenticate(ws, phone)
        consume_connect(queue)
        consume_initial_config(ws, phone)
        return ws, phone

    def test_initial_config_carries_ui_keys(self, secure_server):
        """首帧全量：换设备 / 清缓存后靠它把全部设置带回来"""
        host, port, queue, sc = secure_server
        phone = PhoneSimulator(sc.get_public_key_b64())

        with ws_connect(ws_url(host, port, sc)) as ws:
            authenticate(ws, phone)
            consume_connect(queue)

            inner = phone.decrypt(ws.recv(timeout=2))
            assert inner["type"] == "config"
            for key in ("mobile_max_records", "mobile_send_mode",
                        "mobile_show_clear_btn", "mobile_show_quick_bar",
                        "mobile_quick_actions", "mobile_ios_voice_probe",
                        "max_frame_size"):
                assert key in inner, f"首帧缺少配置键: {key}"
            assert isinstance(inner["mobile_quick_actions"], list)

    def test_ios_voice_probe_uplink_roundtrip(self, secure_server, isolated_settings):
        ws, phone = self._connected(secure_server)
        with ws:
            _uplink(ws, phone, "mobile_ios_voice_probe", False)
            inner = phone.decrypt(ws.recv(timeout=2))
            assert inner["type"] == "config"
            assert inner["mobile_ios_voice_probe"] is False
            assert isolated_settings.get("mobile_ios_voice_probe") is False

    def test_accepts_value_and_echoes_exactly_once(self, secure_server, isolated_settings):
        """落盘 + 由 connect_changed 热推回一帧（不能再补第二帧）"""
        ws, phone = self._connected(secure_server)
        with ws:
            _uplink(ws, phone, "mobile_show_clear_btn", False)

            inner = phone.decrypt(ws.recv(timeout=2))
            assert inner["type"] == "config"
            assert inner["mobile_show_clear_btn"] is False
            assert isolated_settings.get("mobile_show_clear_btn") is False

            with pytest.raises(TimeoutError):
                ws.recv(timeout=0.4)      # 恰好一帧：多推一帧就说明回声被放大了

    def test_rejects_bad_type_and_echoes_real_value(self, secure_server, isolated_settings):
        """非法值不落盘，但必须回真实值 —— 否则手机端会永远停在乐观更新的错误状态"""
        ws, phone = self._connected(secure_server)
        with ws:
            before = isolated_settings.get("mobile_show_quick_bar")
            _uplink(ws, phone, "mobile_show_quick_bar", "yes")

            inner = phone.decrypt(ws.recv(timeout=2))
            assert inner["mobile_show_quick_bar"] == before
            assert isolated_settings.get("mobile_show_quick_bar") == before

    def test_clamps_max_records(self, secure_server, isolated_settings):
        ws, phone = self._connected(secure_server)
        with ws:
            _uplink(ws, phone, "mobile_max_records", 999)
            assert phone.decrypt(ws.recv(timeout=2))["mobile_max_records"] == 50
            assert isolated_settings.get("mobile_max_records") == 50

    def test_send_mode_rejects_empty(self, secure_server, isolated_settings):
        """"""" 只作为「从未配置过」的初始态，手机端写回必须是具体模式"""
        ws, phone = self._connected(secure_server)
        with ws:
            isolated_settings.set("mobile_send_mode", "manual")
            assert phone.decrypt(ws.recv(timeout=2))["mobile_send_mode"] == "manual"

            _uplink(ws, phone, "mobile_send_mode", "")
            assert phone.decrypt(ws.recv(timeout=2))["mobile_send_mode"] == "manual"
            assert isolated_settings.get("mobile_send_mode") == "manual"

    def test_quick_actions_roundtrip(self, secure_server, isolated_settings):
        """只存 keys：显示名由手机端查内置池，历史 label 被剥掉后原样回落盘"""
        ws, phone = self._connected(secure_server)
        with ws:
            value = [{"keys": "ctrl+y"}, {"keys": "enter", "label": "发送"}]
            _uplink(ws, phone, "mobile_quick_actions", value)

            expected = [{"keys": "ctrl+y"}, {"keys": "enter"}]
            echoed = phone.decrypt(ws.recv(timeout=2))["mobile_quick_actions"]
            assert echoed == expected
            assert isolated_settings.get("mobile_quick_actions") == expected

    def test_quick_actions_rejects_oversize(self, secure_server, isolated_settings):
        ws, phone = self._connected(secure_server)
        with ws:
            before = isolated_settings.get("mobile_quick_actions")
            _uplink(ws, phone, "mobile_quick_actions", [{"keys": "enter"}] * 7)

            assert phone.decrypt(ws.recv(timeout=2))["mobile_quick_actions"] == before

    def test_unknown_key_is_dropped_silently(self, secure_server, isolated_settings):
        """白名单外的键：不落盘、不回帧（旧手机页面不该因为多问一句就被打断）"""
        ws, phone = self._connected(secure_server)
        with ws:
            before = isolated_settings.get("auth_method")
            _uplink(ws, phone, "auth_method", "tofu")

            with pytest.raises(TimeoutError):
                ws.recv(timeout=0.4)
            assert isolated_settings.get("auth_method") == before
