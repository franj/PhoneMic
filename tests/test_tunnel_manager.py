"""
TunnelManager 单元测试。
"""

from unittest.mock import patch, MagicMock, call

import threading
import time

import pytest

from phonemic.tunnel.manager import TunnelManager
from phonemic.tunnel.mode import TunnelMode
from phonemic.tunnel.cloudflare import CloudflareTunnel


@pytest.fixture
def manager():
    # 默认关掉重试（max_attempts=1）：多数用例关心的是「失败之后回退做对了没」，
    # 重试路径由 TestRetryAndFallback 单独覆盖。
    return TunnelManager(
        port=12000, bridge=MagicMock(), lan_ip="192.168.1.100",
        retry_delays=(), max_attempts=1,
    )


@pytest.fixture
def sync_switch():
    """让 switch_mode 中的后台线程同步执行，便于测试。"""
    class SyncThread:
        def __init__(self, target=None, daemon=False, **kwargs):
            self._target = target
        def start(self):
            if self._target:
                self._target()
    with patch("phonemic.tunnel.manager.threading.Thread", SyncThread):
        yield


class TestSwitchMode:
    @patch("phonemic.tunnel.manager.restart_server")
    @patch.object(CloudflareTunnel, "_find_binary", return_value="/fake/cloudflared")
    @patch("phonemic.tunnel.manager.CloudflareTunnel")
    def test_switch_to_cloudflare_starts_tunnel(self, mock_cf_cls, mock_binary, mock_restart, manager, sync_switch):
        mock_tunnel = MagicMock()
        mock_cf_cls.return_value = mock_tunnel
        manager._tunnel = mock_tunnel
        mock_tunnel.is_available.return_value = True

        result = manager.switch_mode(TunnelMode.CLOUDFLARE)

        assert result is True
        assert manager.mode == TunnelMode.CLOUDFLARE
        mock_restart.assert_called_once_with("127.0.0.1", 12000, manager._bridge)
        mock_tunnel.start.assert_called_once_with(12000)

    @patch("phonemic.tunnel.manager.restart_server")
    @patch.object(CloudflareTunnel, "is_available", return_value=False)
    def test_switch_to_cloudflare_no_binary_falls_back(self, mock_avail, mock_restart, manager, sync_switch):
        on_error = MagicMock()
        manager.set_callbacks(on_error=on_error)

        result = manager.switch_mode(TunnelMode.CLOUDFLARE)

        assert result is True
        assert manager.mode == TunnelMode.LAN
        mock_restart.assert_any_call("192.168.1.100", 12000, manager._bridge)
        on_error.assert_called()

    @patch("phonemic.tunnel.manager.restart_server")
    def test_switch_to_lan_stops_tunnel(self, mock_restart, manager, sync_switch):
        manager._mode = TunnelMode.CLOUDFLARE
        manager._tunnel = MagicMock()

        manager.switch_mode(TunnelMode.LAN)

        assert manager.mode == TunnelMode.LAN
        manager._tunnel.stop.assert_called_once()
        mock_restart.assert_called_once_with("192.168.1.100", 12000, manager._bridge)

    @patch("phonemic.tunnel.manager.restart_server")
    def test_switch_same_mode_noop(self, mock_restart, manager, sync_switch):
        result = manager.switch_mode(TunnelMode.LAN)
        assert result is True
        mock_restart.assert_not_called()


class TestCallbacks:
    @patch("phonemic.tunnel.manager.restart_server")
    @patch("phonemic.tunnel.manager.get_secret_path", return_value="s3cret")
    def test_on_url_callback(self, mock_secret, mock_restart, manager):
        on_url = MagicMock()
        manager.set_callbacks(on_url=on_url)
        manager._mode = TunnelMode.CLOUDFLARE
        manager._keepalive = MagicMock()

        manager._on_tunnel_url(manager._attempt, "https://test.trycloudflare.com")

        on_url.assert_called_once_with("https://test.trycloudflare.com")
        assert manager._url_obtained is True
        # 拿到地址即启动保活，并带上加密模式的 secret 前缀
        manager._keepalive.start.assert_called_once_with(
            "https://test.trycloudflare.com", "s3cret"
        )

    @patch("phonemic.tunnel.manager.restart_server")
    def test_on_error_callback(self, mock_restart, manager):
        on_error = MagicMock()
        manager.set_callbacks(on_error=on_error)

        manager._on_tunnel_error(manager._attempt, "some error")

        on_error.assert_called_once_with("some error")

    @patch("phonemic.tunnel.manager.restart_server")
    @patch.object(CloudflareTunnel, "is_available", return_value=True)
    def test_on_mode_changed_callback(self, mock_avail, mock_restart, manager, sync_switch):
        on_mode = MagicMock()
        manager.set_callbacks(on_mode_changed=on_mode)
        manager._tunnel = MagicMock()
        manager._tunnel.is_available.return_value = True

        manager.switch_mode(TunnelMode.CLOUDFLARE)

        on_mode.assert_called_once_with(TunnelMode.CLOUDFLARE)


class TestAutoFallback:
    def _fake_tunnel(self, manager, **attrs):
        """装上可控的假隧道（失败原因 / 是否限流 / 尾部输出都要能断言）。"""
        tunnel = MagicMock()
        tunnel.is_available.return_value = True
        tunnel.failure_detail.return_value = "ERR failed to request quick Tunnel"
        tunnel.failure_tail.return_value = (
            "14:45:37 INF Requesting new quick Tunnel on trycloudflare.com...\n"
            "14:45:39 ERR failed to request quick Tunnel: 429"
        )
        tunnel.is_rate_limited.return_value = False
        for key, value in attrs.items():
            setattr(tunnel, key, value)
        manager._tunnel = tunnel
        return tunnel

    @patch("phonemic.tunnel.manager.restart_server")
    def test_stopped_before_url_triggers_fallback(self, mock_restart, manager):
        on_error = MagicMock()
        manager.set_callbacks(on_error=on_error)
        manager._mode = TunnelMode.CLOUDFLARE
        self._fake_tunnel(manager)

        manager._on_tunnel_stopped(manager._attempt, manager._attempt_cancel)

        assert manager.mode == TunnelMode.LAN
        mock_restart.assert_called_with("192.168.1.100", 12000, manager._bridge)
        on_error.assert_called_once()

    @patch("phonemic.tunnel.manager.restart_server")
    def test_stopped_after_url_no_fallback(self, mock_restart, manager):
        on_error = MagicMock()
        manager.set_callbacks(on_error=on_error)
        manager._mode = TunnelMode.CLOUDFLARE
        manager._url_obtained = True
        self._fake_tunnel(manager)

        manager._on_tunnel_stopped(manager._attempt, manager._attempt_cancel)

        assert manager.mode == TunnelMode.CLOUDFLARE
        on_error.assert_called_once()

    @patch("phonemic.tunnel.manager.restart_server")
    def test_stale_stop_event_is_ignored(self, mock_restart, manager):
        """已经作废的代次回来报「进程没了」，不该把当前模式拽走。"""
        manager._mode = TunnelMode.CLOUDFLARE
        on_error = MagicMock()
        manager.set_callbacks(on_error=on_error)
        self._fake_tunnel(manager)

        manager._on_tunnel_stopped(manager._attempt + 7, threading.Event())

        assert manager.mode == TunnelMode.CLOUDFLARE
        mock_restart.assert_not_called()
        on_error.assert_not_called()


class TestFallbackIsUnbreakable:
    """回归：失败回退必须走完，不能停在半路。

    现场：监控线程就地回调 → 回退调 ``tunnel.stop()`` → ``join(current_thread)``
    抛 RuntimeError ⇒ 同一函数里后面的 restart_server / mode_changed 全被跳过。
    症状是服务端留在 127.0.0.1（手机连不上）、界面永远「切换中…」。
    """

    @patch("phonemic.tunnel.manager.restart_server")
    def test_tunnel_stop_error_does_not_abort_fallback(self, mock_restart, manager):
        on_error = MagicMock()
        on_mode = MagicMock()
        manager.set_callbacks(on_error=on_error, on_mode_changed=on_mode)
        manager._mode = TunnelMode.CLOUDFLARE
        tunnel = MagicMock()
        tunnel.is_available.return_value = True
        tunnel.failure_detail.return_value = "boom"
        tunnel.is_rate_limited.return_value = False
        tunnel.stop.side_effect = RuntimeError("cannot join current thread")
        manager._tunnel = tunnel

        manager._on_tunnel_stopped(manager._attempt, manager._attempt_cancel)  # 不抛

        # 三件事一件都不能少：模式切回、服务端搬回局域网、界面解除「切换中」
        assert manager.mode == TunnelMode.LAN
        mock_restart.assert_called_once_with("192.168.1.100", 12000, manager._bridge)
        on_mode.assert_called_once_with(TunnelMode.LAN)
        on_error.assert_called_once()

    @patch("phonemic.tunnel.manager.restart_server")
    def test_lan_restart_error_does_not_abort_fallback(self, mock_restart, manager):
        """审查发现 1：重启服务端抛错（端口没释放 ⇒ bind 失败）同样不许切断回退。

        改前只有 ``tunnel.stop()`` 被兜住，restart_server 的异常会冲出
        ``_switch_to_lan`` ⇒ mode_changed 不发（界面卡在「切换中…」、菜单禁用）、
        on_error 也不报（用户不知道为什么）。症状与最初那个 bug 一模一样，只是
        触发点低了一层。
        """
        from phonemic.utils.i18n import I18n

        mock_restart.side_effect = OSError("[WinError 10048] 通常每个套接字地址只允许使用一次")
        on_error = MagicMock()
        on_mode = MagicMock()
        manager.set_callbacks(on_error=on_error, on_mode_changed=on_mode)
        manager._mode = TunnelMode.CLOUDFLARE
        tunnel = MagicMock()
        tunnel.is_available.return_value = True
        tunnel.failure_detail.return_value = "ERR boom"
        tunnel.failure_tail.return_value = "14:45:39 ERR boom"
        tunnel.is_rate_limited.return_value = False
        manager._tunnel = tunnel

        manager._on_tunnel_stopped(manager._attempt, manager._attempt_cancel)  # 不抛

        assert manager.mode == TunnelMode.LAN
        on_mode.assert_called_once_with(TunnelMode.LAN)   # 界面必须被解锁
        on_error.assert_called_once()                     # 且必须告诉用户
        msg = on_error.call_args[0][0]
        assert I18n.instance().tr("tunnel.lan_restart_failed", port=12000) in msg


class TestFailureMessage:
    """弹窗正文 = 一句结论 + cloudflared 的最后几行原样输出。

    改前只有一行 ``failure_detail()``：知道「失败了」，不知道失败在哪一步
    （申请域名就被拒 / 连上了才握手失败 / 输出里带 429 状态码）。
    """

    def _tunnel(self, manager, tail, head_obtained=False):
        tunnel = MagicMock()
        tunnel.is_available.return_value = True
        tunnel.is_rate_limited.return_value = False
        tunnel.failure_detail.return_value = "ERR boom"
        tunnel.failure_tail.return_value = tail
        manager._tunnel = tunnel
        manager._mode = TunnelMode.CLOUDFLARE
        manager._url_obtained = head_obtained
        return tunnel

    @patch("phonemic.tunnel.manager.restart_server")
    @pytest.mark.parametrize(
        "head_obtained, head_key",
        [
            pytest.param(False, "tunnel.start_failed", id="start-failed"),
            pytest.param(True, "tunnel.crashed", id="crashed-mid-run"),
        ],
    )
    def test_tail_lines_reach_the_popup(
        self, mock_restart, manager, head_obtained, head_key
    ):
        """两条失败分支（起不来 / 跑到一半死）都要把尾部输出带进弹窗。

        形状固定：第一行是结论，第二行必须空（否则结论会和 ``14:45:37 INF``
        黏成一行），其后是 cloudflared 原样输出。
        """
        from phonemic.utils.i18n import I18n

        tail = (
            "14:45:37 INF Requesting new quick Tunnel on trycloudflare.com...\n"
            "14:45:39 ERR failed to request quick Tunnel: 429 Too Many Requests"
        )
        self._tunnel(manager, tail, head_obtained)
        on_error = MagicMock()
        manager.set_callbacks(on_error=on_error)

        manager._on_tunnel_stopped(manager._attempt, manager._attempt_cancel)

        lines = on_error.call_args[0][0].splitlines()
        assert lines[0] == I18n.instance().tr(head_key)
        assert lines[1] == ""
        assert lines[2:] == tail.splitlines()

    @patch("phonemic.tunnel.manager.restart_server")
    def test_empty_output_says_so(self, mock_restart, manager):
        """一个空白弹窗会让人以为界面坏了，必须明说「没有任何输出」。"""
        from phonemic.utils.i18n import I18n

        self._tunnel(manager, "")
        on_error = MagicMock()
        manager.set_callbacks(on_error=on_error)

        manager._on_tunnel_stopped(manager._attempt, manager._attempt_cancel)

        text = on_error.call_args[0][0]
        assert I18n.instance().tr("tunnel.no_output") in text


class TestLaunchIsSerialisedWithSwitch:
    """审查发现 2：``start()`` 与模式切换之间那段空档不许留下没人管的进程。

    空档里用户切回局域网，``_switch_to_lan`` 早已 ``stop()`` 完毕；等 ``start()``
    真正把进程拉起来，它的回调全被代次挡掉——进程没人回收，白占一个 quick tunnel
    配额（下一次切换更容易撞 429），退出程序也不会关掉它。
    """

    @patch("phonemic.tunnel.manager.restart_server")
    def test_launch_invalidated_mid_start_stops_orphan(self, mock_restart, manager):
        tunnel = MagicMock()
        tunnel.is_available.return_value = True
        manager._tunnel = tunnel
        with manager._lock:
            manager._mode = TunnelMode.CLOUDFLARE
            attempt, cancel = manager._begin_attempt()

        # 模拟退出流程 ``stop()`` 插进这段空档：它只取 _lock，不取 _op_lock，
        # 所以锁挡不住，只能靠 start() 之后的复核兜住。
        def start_side_effect(port):
            with manager._lock:
                manager._invalidate_attempt()

        tunnel.start.side_effect = start_side_effect

        manager._launch_tunnel(attempt, cancel)

        tunnel.stop.assert_called_once()

    @patch("phonemic.tunnel.manager.restart_server")
    def test_normal_launch_keeps_process(self, mock_restart, manager):
        """没撞上作废就别乱杀——否则正常启动也会被收掉。"""
        tunnel = MagicMock()
        tunnel.is_available.return_value = True
        manager._tunnel = tunnel
        with manager._lock:
            manager._mode = TunnelMode.CLOUDFLARE
            attempt, cancel = manager._begin_attempt()

        manager._launch_tunnel(attempt, cancel)

        tunnel.start.assert_called_once_with(12000)
        tunnel.stop.assert_not_called()


class TestRetryAndFallback:
    """启动失败先重试，尝试次数用尽才回退。"""

    def _mgr(self, retry_delays=(), rate_limit_delay=0.01, max_attempts=1):
        return TunnelManager(
            port=12000, bridge=MagicMock(), lan_ip="192.168.1.100",
            retry_delays=retry_delays,
            rate_limit_delay=rate_limit_delay,
            max_attempts=max_attempts,
        )

    @patch("phonemic.tunnel.manager.restart_server")
    @pytest.mark.parametrize(
        "retry_delays, rate_limited, detail",
        [
            pytest.param(
                (0.01,), False, "ERR dial tcp: i/o timeout", id="plain-failure"
            ),
            pytest.param(
                (), True,
                "ERR Error unmarshaling QuickTunnel response: error code: 1015",
                id="rate-limited",
            ),
        ],
    )
    def test_retry_pacing_then_fallback(
        self, mock_restart, retry_delays, rate_limited, detail
    ):
        """失败先按各自节奏重试一次，仍失败才回退到局域网。

        两行参数是两种「失败」的节奏：普通失败走 ``retry_delays`` 曲线；被
        Cloudflare 限流（1015）固定等 ``rate_limit_delay``。后者那行刻意把普通
        重试清空——两种失败的额度共用 ``max_attempts``，但节奏各管各的。
        """
        manager = self._mgr(retry_delays=retry_delays, max_attempts=2)
        tunnel = MagicMock()
        tunnel.is_available.return_value = True
        tunnel.failure_detail.return_value = detail
        tunnel.is_rate_limited.return_value = rate_limited
        manager._tunnel = tunnel
        on_error = MagicMock()
        manager.set_callbacks(on_error=on_error)

        with manager._lock:
            manager._mode = TunnelMode.CLOUDFLARE
            attempt, cancel = manager._begin_attempt()
        manager._launch_tunnel(attempt, cancel)
        assert tunnel.start.call_count == 1

        # 第一次失败 → 排重试（不立刻回退）
        manager._on_tunnel_stopped(attempt, cancel)
        assert manager.mode == TunnelMode.CLOUDFLARE
        deadline = time.monotonic() + 2.0
        while tunnel.start.call_count < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert tunnel.start.call_count == 2

        # 重试也失败 → 用尽（max_attempts=2）→ 回退
        manager._on_tunnel_stopped(attempt, cancel)
        assert manager.mode == TunnelMode.LAN
        mock_restart.assert_called_with("192.168.1.100", 12000, manager._bridge)
        on_error.assert_called_once()

    @patch("phonemic.tunnel.manager.restart_server")
    def test_rate_limited_uses_new_attempts_before_fallback(self, mock_restart):
        """429 会一路重试到尝试上限（含首发共 3 次），且上限取的是「改过的设置」。

        构造给 5、运行中改小到 3：既是「限流用满额度」这条需求的回归，也钉住
        ``set_max_attempts`` 改动实时生效（下一次收口就按 3 算，不是 5）。
        """
        manager = self._mgr(rate_limit_delay=0.01, max_attempts=5)
        manager.set_max_attempts(3)
        tunnel = MagicMock()
        tunnel.is_available.return_value = True
        tunnel.failure_detail.return_value = "quick tunnel provisioning failed with status 429"
        tunnel.is_rate_limited.return_value = True
        manager._tunnel = tunnel
        on_error = MagicMock()
        manager.set_callbacks(on_error=on_error)

        with manager._lock:
            manager._mode = TunnelMode.CLOUDFLARE
            attempt, cancel = manager._begin_attempt()
        manager._launch_tunnel(attempt, cancel)

        for expected in (2, 3):
            manager._on_tunnel_stopped(attempt, cancel)
            assert manager.mode == TunnelMode.CLOUDFLARE, f"第 {expected - 1} 次重试后不该回退"
            deadline = time.monotonic() + 2.0
            while tunnel.start.call_count < expected and time.monotonic() < deadline:
                time.sleep(0.01)
            assert tunnel.start.call_count == expected

        # 第 3 次（== 新上限）仍被限流 → 这回收口
        manager._on_tunnel_stopped(attempt, cancel)
        assert manager.mode == TunnelMode.LAN
        on_error.assert_called_once()
        assert tunnel.start.call_count == 3

    @pytest.mark.parametrize(
        "raw, expected",
        [
            pytest.param(0, 1, id="below-min"),
            pytest.param(999, 20, id="above-max"),
            pytest.param("abc", 5, id="not-a-number"),
            pytest.param(True, 5, id="bool-is-not-count"),
        ],
    )
    def test_max_attempts_clamped(self, raw, expected):
        """脏值不能把重试变成死循环或当场不试：夹到 1..20，非整数回落默认。"""
        manager = TunnelManager(port=12000, bridge=MagicMock())
        manager.set_max_attempts(raw)
        assert manager.max_attempts == expected

    @patch("phonemic.tunnel.manager.restart_server")
    def test_switch_to_lan_cancels_pending_retry(self, mock_restart):
        """用户切走时，等着重试的线程必须立刻放弃，不能偷偷再把隧道拉起来。"""
        manager = self._mgr(retry_delays=(0.05,), max_attempts=5)
        tunnel = MagicMock()
        tunnel.is_available.return_value = True
        tunnel.failure_detail.return_value = "ERR boom"
        tunnel.is_rate_limited.return_value = False
        manager._tunnel = tunnel

        with manager._lock:
            manager._mode = TunnelMode.CLOUDFLARE
            attempt, cancel = manager._begin_attempt()
        manager._launch_tunnel(attempt, cancel)
        manager._on_tunnel_stopped(attempt, cancel)   # 排了一次重试

        manager._switch_to_lan()

        time.sleep(0.2)      # 超过重试延迟，确认它没醒过来干活
        assert tunnel.start.call_count == 1



class TestKeepaliveWiring:
    """保活的启停接线与状态上报。"""

    @patch("phonemic.tunnel.manager.restart_server")
    def test_switch_to_lan_stops_keepalive(self, mock_restart, manager, sync_switch):
        manager._mode = TunnelMode.CLOUDFLARE
        manager._tunnel = MagicMock()
        manager._keepalive = MagicMock()

        manager.switch_mode(TunnelMode.LAN)

        manager._keepalive.stop.assert_called_once()

    @patch("phonemic.tunnel.manager.restart_server")
    def test_stop_stops_keepalive_and_tunnel(self, mock_restart, manager):
        manager._tunnel = MagicMock()
        manager._keepalive = MagicMock()

        manager.stop()

        manager._keepalive.stop.assert_called_once()
        manager._tunnel.stop.assert_called_once()

    @patch("phonemic.tunnel.manager.restart_server")
    def test_tunnel_stopped_stops_keepalive(self, mock_restart, manager):
        """cloudflared 进程结束后继续探测只会刷无效告警，必须先停保活。"""
        manager._mode = TunnelMode.CLOUDFLARE
        manager._url_obtained = True
        manager._tunnel = MagicMock()
        manager._keepalive = MagicMock()

        manager._on_tunnel_stopped(manager._attempt, manager._attempt_cancel)

        manager._keepalive.stop.assert_called_once()

    @patch("phonemic.tunnel.manager.restart_server")
    def test_reachability_forwarded(self, mock_restart, manager):
        on_reachability = MagicMock()
        manager.set_callbacks(on_reachability=on_reachability)

        manager._on_keepalive_state(False)
        manager._on_keepalive_state(True)

        assert on_reachability.call_args_list == [call(False), call(True)]

    @patch("phonemic.tunnel.manager.restart_server")
    def test_reachability_callback_optional(self, mock_restart, manager):
        """未注册回调时状态变化不应抛异常。"""
        manager._on_keepalive_state(False)
        manager._on_keepalive_state(True)


class TestRestartService:
    """网络菜单「重启服务」：模式不变也能重启，两种模式都作废旧身份。

    与 switch_mode 的关键差别是「模式相同也要执行」——CF 下换新域名、LAN 下换
    新 secret 路径与密钥对，手机端都必须重新扫码。
    """

    @patch("phonemic.tunnel.manager.restart_server")
    def test_lan_restart_restarts_server_and_renews_identity(
        self, mock_restart, manager, sync_switch
    ):
        on_mode = MagicMock()
        manager.set_callbacks(on_mode_changed=on_mode)
        manager._tunnel = MagicMock()
        manager._keepalive = MagicMock()

        manager.restart_service()

        mock_restart.assert_called_once_with("192.168.1.100", 12000, manager._bridge)
        manager._tunnel.stop.assert_called_once()
        manager._keepalive.stop.assert_called_once()
        # 借 mode_changed 通道发布「身份已更新」，上层据此重建 SecureChannel
        on_mode.assert_called_once_with(TunnelMode.LAN)

    @patch("phonemic.tunnel.manager.restart_server")
    def test_lan_restart_not_blocked_by_same_mode(self, mock_restart, manager, sync_switch):
        """switch_mode 对「已是当前模式」直接返回；重启服务必须仍然执行。"""
        manager._tunnel = MagicMock()
        manager._keepalive = MagicMock()

        manager.switch_mode(TunnelMode.LAN)
        mock_restart.assert_not_called()

        manager.restart_service()
        mock_restart.assert_called_once()

    @patch("phonemic.tunnel.manager.restart_server")
    def test_cf_restart_relaunches_tunnel(self, mock_restart, manager, sync_switch):
        on_mode = MagicMock()
        manager.set_callbacks(on_mode_changed=on_mode)
        manager._mode = TunnelMode.CLOUDFLARE
        manager._tunnel = MagicMock()
        manager._keepalive = MagicMock()

        manager.restart_service()

        # 必须先停掉 cloudflared：start() 见到进程还活着会直接返回，拿不到新域名
        manager._tunnel.stop.assert_called_once()
        manager._keepalive.stop.assert_called_once()
        mock_restart.assert_called_once_with("127.0.0.1", 12000, manager._bridge)
        manager._tunnel.start.assert_called_once_with(12000)
        on_mode.assert_called_once_with(TunnelMode.CLOUDFLARE)

    @patch("phonemic.tunnel.manager.restart_server")
    def test_restart_error_reported(self, mock_restart, manager, sync_switch):
        on_error = MagicMock()
        manager.set_callbacks(on_error=on_error)
        manager._tunnel = MagicMock()
        manager._keepalive = MagicMock()
        manager._tunnel.stop.side_effect = RuntimeError("boom")

        manager.restart_service()

        on_error.assert_called_once_with("boom")



class TestCancelSwitchDuringCloudflare:
    """切 Cloudflare 途中点回局域网：旧切换必须作废，不能事后再把隧道拉起来。"""

    @patch("phonemic.tunnel.manager.restart_server")
    def test_lan_supersedes_cf_that_has_not_started(self, mock_restart):
        """CF 切换线程还没拿到 _op_lock 时，manager._mode 仍是 LAN。

        修复前 switch_mode(LAN) 会因「模式相同」直接返回，随后排队的 CF 线程照常
        启动隧道——用户的取消等于没点。现在按请求序号取代，CF 线程自己退出。
        """
        manager = TunnelManager(
            port=12000, bridge=MagicMock(), lan_ip="192.168.1.100",
            retry_delays=(), max_attempts=1,
        )
        tunnel = MagicMock()
        tunnel.is_available.return_value = True
        manager._tunnel = tunnel

        done = threading.Event()
        modes = []
        def on_mode(mode):
            modes.append(mode)
            if mode == TunnelMode.LAN:
                done.set()
        manager.set_callbacks(on_mode_changed=on_mode)

        with manager._op_lock:
            manager.switch_mode(TunnelMode.CLOUDFLARE)
            manager.switch_mode(TunnelMode.LAN)

        assert done.wait(2.0)
        time.sleep(0.1)
        assert manager.mode == TunnelMode.LAN
        tunnel.start.assert_not_called()
        assert modes == [TunnelMode.LAN]
        mock_restart.assert_called_once_with("192.168.1.100", 12000, manager._bridge)

    @patch("phonemic.tunnel.manager.restart_server")
    def test_lan_during_cf_server_restart_never_launches_tunnel(self, mock_restart):
        """CF 切换卡在重启服务端时点局域网：CF 分支收手，局域网分支完成回退。"""
        manager = TunnelManager(
            port=12000, bridge=MagicMock(), lan_ip="192.168.1.100",
            retry_delays=(), max_attempts=1,
        )
        tunnel = MagicMock()
        tunnel.is_available.return_value = True
        manager._tunnel = tunnel

        entered = threading.Event()
        release = threading.Event()
        def restart(ip, port, bridge):
            if ip == "127.0.0.1":
                entered.set()
                assert release.wait(2.0)
        mock_restart.side_effect = restart

        done = threading.Event()
        modes = []
        def on_mode(mode):
            modes.append(mode)
            if mode == TunnelMode.LAN:
                done.set()
        manager.set_callbacks(on_mode_changed=on_mode)

        manager.switch_mode(TunnelMode.CLOUDFLARE)
        assert entered.wait(2.0)
        manager.switch_mode(TunnelMode.LAN)
        release.set()
        try:
            assert done.wait(2.0)
        finally:
            release.set()
        time.sleep(0.1)

        assert manager.mode == TunnelMode.LAN
        tunnel.start.assert_not_called()
        assert modes == [TunnelMode.LAN]
        assert call("127.0.0.1", 12000, manager._bridge) in mock_restart.call_args_list
        assert call("192.168.1.100", 12000, manager._bridge) in mock_restart.call_args_list
        tunnel.stop.assert_called()

    @patch("phonemic.tunnel.manager.restart_server")
    def test_switch_back_to_lan_stops_running_tunnel(self, mock_restart):
        """隧道已经起来后再点局域网：cloudflared 必须被停掉。"""
        manager = TunnelManager(
            port=12000, bridge=MagicMock(), lan_ip="192.168.1.100",
            retry_delays=(), max_attempts=1,
        )
        tunnel = MagicMock()
        tunnel.is_available.return_value = True
        manager._tunnel = tunnel

        started = threading.Event()
        tunnel.start.side_effect = lambda port: started.set()
        done = threading.Event()
        manager.set_callbacks(
            on_mode_changed=lambda m: done.set() if m == TunnelMode.LAN else None
        )

        manager.switch_mode(TunnelMode.CLOUDFLARE)
        assert started.wait(2.0)
        manager.switch_mode(TunnelMode.LAN)
        assert done.wait(2.0)
        time.sleep(0.1)

        assert manager.mode == TunnelMode.LAN
        tunnel.stop.assert_called()
