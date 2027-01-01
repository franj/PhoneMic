import argparse
import logging
import multiprocessing
import os
import sys
import ctypes
import threading
import time
from typing import Any, Optional

import urllib.request
import urllib.error
from PySide6.QtCore import QObject, Signal, QTimer, Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QMessageBox

from phonemic.bridge_qt import QtEventBridge
from phonemic.bridge_queue import QueueEventBridge
from phonemic.gui.dashboard import Dashboard
from phonemic.gui.hud import HudWindow
from phonemic.gui.ip_selector import select_lan_ip
from phonemic.gui import direct_input
from phonemic.gui.keyboard import (
    INPUT_MODE_DIRECT,
    flash_insert,
    preview_text,
    send_keys,
    discard_preview,
)
from phonemic.gui.clipboard import copy_image
from phonemic.gui.mouse import perform_mouse, set_stats_hook
from phonemic.gui.mouse_debug import MouseDebugWindow
from phonemic.gui.tray import SystemTray
from phonemic.server.api import start_server, stop_server, restart_server, set_secure_channel, get_secret_path, request_client_rescan, resolve_approval
from phonemic.tunnel.e2ee import SecureChannel
from phonemic.tunnel.manager import TunnelManager, DEFAULT_MAX_ATTEMPTS
from phonemic.tunnel.mode import TunnelMode, set_mode, get_mode, effective_auth_method
from phonemic.utils.network import get_all_lan_ips, find_free_port, find_candidate_by_mac
from phonemic.utils.debug import is_debug_mode, set_debug_mode
from phonemic.utils.paths import get_res_path
from phonemic.utils.i18n import I18n
from phonemic.utils.command_processor import CommandInterceptor
from phonemic.utils.text_corrector import TextCorrector
from phonemic.utils.settings_manager import SettingsManager

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

if sys.platform == "linux":
    from phonemic.gui.linux_input import desktop
else:
    desktop = None


class QueueSignals(QObject):
    event_signal = Signal(str, object)

    def queue_monitor(self, queue: multiprocessing.Queue):
        while True:
            try:
                event, data = queue.get()
                self.event_signal.emit(event, data)
            except Exception as e:
                logger.error(f"Monitor error: {e}")

    def start_thread_pool_queue(self, queue: multiprocessing.Queue):
        self.monitor_thread = threading.Thread(
            target=self.queue_monitor,
            args=(queue,),
            daemon=True
        )
        self.monitor_thread.start()


def wait_for_server(host: str, port: int, secret_path: str = "", timeout: float = 5.0) -> bool:
    """等待服务器就绪，返回是否成功。

    secret_path 非空（加密模式）时探测 /{secret}/ 入口路径，
    根路由在加密模式下返回 404，不能作为就绪信号。
    """
    prefix = f"/{secret_path}" if secret_path else ""
    url = f"http://{host}:{port}{prefix}/"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    start = time.time()
    while time.time() - start < timeout:
        try:
            with opener.open(url, timeout=0.1) as resp:
                if resp.status == 200:
                    return True
        except (urllib.error.URLError, OSError):
            pass
        time.sleep(0.05)
    return False


def parse_args():
    parser = argparse.ArgumentParser(description="PhoneMic - Voice input bridge from phone to PC")
    parser.add_argument("--silent", action="store_true", help="Start minimized to system tray (no main window)")
    parser.add_argument("--select-mode", choices=["auto", "last", "ask"],
                        help="Override network selection strategy: auto=best, last=previous, ask=prompt")
    # 调试模式：手机端日志浮层 + 回传、/test 页面、鼠标曲线调试窗口。
    # 默认关闭 —— 直接运行就是正常使用，不额外多出诊断入口。
    # 与 PHONEMIC_DEBUG=1 等价，命令行优先（见 phonemic/utils/debug.py）。
    parser.add_argument("--debug", action="store_true",
                        help="Enable debug mode (mobile log console, /test page, mouse debug window)")
    return parser.parse_args()


def main():
    args = parse_args()

    if args.debug:
        set_debug_mode(True)
    if is_debug_mode():
        logger.info("调试模式已开启（PHONEMIC_DEBUG / --debug）")

    app = QApplication.instance()
    if app is None:
        # Wayland restricts background clipboard ownership. Prefer XWayland
        # for Qt windows, while routing input through the permission portal.
        if desktop and os.getenv("DISPLAY"):
            os.environ.setdefault("QT_QPA_PLATFORM", "xcb")
        app = QApplication(sys.argv)

    app_id = "PhoneMic"
    app.setApplicationName(app_id)
    app.setApplicationDisplayName(app_id)
    if desktop:
        app.setDesktopFileName("phonemic")
    elif sys.platform == "win32":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(app_id)
        except Exception:
            pass
    app.setWindowIcon(QIcon(get_res_path("favicon.ico")))

    # 配置管理器
    sm = SettingsManager.instance()
    i18n = I18n.instance()

    # 1. 确定网络选择模式
    mode_override = args.select_mode
    if mode_override:
        # 命令行覆盖，但不保存到配置（本次生效）
        mode = mode_override
    else:
        mode = sm.get("network_selection_mode", "ask")
    last_mac = sm.get("last_network_mac", None)

    # 2. 根据模式选择 IP
    candidates = get_all_lan_ips()
    if not candidates:
        QMessageBox.critical(None, i18n.tr("error.title"), i18n.tr("error.no_lan_ip"))
        sys.exit(1)

    selected_ip = None
    selected_mac = None

    if mode == "auto":
        # 自动选择最佳（第一个候选）
        selected_ip = candidates[0].ip
        selected_mac = candidates[0].mac
    elif mode == "last":
        # 尝试用上次的 MAC 匹配
        if last_mac:
            matched = find_candidate_by_mac(last_mac, candidates)
            if matched:
                selected_ip = matched.ip
                selected_mac = matched.mac
            else:
                logger.warning(i18n.tr("log.last_mac_not_found"))
                selected_ip = candidates[0].ip
                selected_mac = candidates[0].mac
        else:
            # 没有上次记录，回退到 auto
            selected_ip = candidates[0].ip
            selected_mac = candidates[0].mac
    else:  # "ask"
        ip, mac = select_lan_ip()
        if ip is None:
            # 用户取消，退出
            sys.exit(0)
        selected_ip = ip
        selected_mac = mac
    # 保存 MAC（如果非空）到 last_network_mac，以便 last 模式后续使用
    if selected_mac:
        sm.set("last_network_mac", selected_mac)

    # 3. 查找端口
    actual_port = find_free_port(start_port=12000, host=selected_ip)
    if actual_port is None:
        QMessageBox.critical(None, i18n.tr("error.title"), i18n.tr("error.no_free_port"))
        sys.exit(1)

    logger.info(i18n.tr("log.selected_ip_port", ip=selected_ip, port=actual_port))

    # 4. 准备后端
    use_queue = False
    bridge = QueueEventBridge(multiprocessing.Queue()) if use_queue else QtEventBridge()

    start_server(selected_ip, actual_port, bridge)

    # 安全通道
    auth_method = sm.get("auth_method", "tofu")
    tunnel_mode = get_mode()
    # Cloudflare 公网可达，TOFU 首次连接无信任锚，强制 url_fragment
    secure_channel = SecureChannel(auth_method=effective_auth_method(auth_method, tunnel_mode), mode=tunnel_mode.value)
    set_secure_channel(secure_channel)

    if not wait_for_server(selected_ip, actual_port, secure_channel.secret_path):
        QMessageBox.critical(None, i18n.tr("error.title"), i18n.tr("error.server_timeout", port=actual_port))
        sys.exit(1)

    # 5. 创建 Dashboard 和 Tray
    dashboard = Dashboard(selected_ip, actual_port)
    hud = HudWindow()
    # 悬浮窗首次 show() 要做一次性初始化（绘制/字体引擎、DWM 合成通道，实测
    # 300~600ms），之后只要几毫秒。这段初始化没法拆分，只能延后到启动之后再跑，
    # 否则第一次说话时窗口要等半秒才出现。延后 300ms 是让主界面先画完首帧。
    QTimer.singleShot(300, hud.prewarm)
    tray = SystemTray(dashboard, get_res_path("favicon.ico"))
    dashboard.tray = tray

    if is_debug_mode():
        # 鼠标帧调试窗口（临时工具）：独立弹出、默认隐藏，从 Dashboard「程序」菜单打开
        mouse_debug_win = MouseDebugWindow()
        set_stats_hook(mouse_debug_win.widget.push)
        dashboard.set_mouse_debug_window(mouse_debug_win)

    if args.silent and tray.tray_icon is not None:
        dashboard.hide()
    else:
        dashboard.show()

    # 注册网络切换回调
    def restart_network():
        nonlocal selected_ip, actual_port, selected_mac
        candidates_now = get_all_lan_ips()
        if len(candidates_now) <= 1:
            QMessageBox.information(dashboard, i18n.tr("info.title"), i18n.tr("info.single_network_no_switch"))
            return

        # 先让用户选择，此时服务器仍在运行，无副作用
        new_ip, new_mac = select_lan_ip(dashboard)
        if new_ip is None or new_ip == selected_ip:
            return  # 取消 / 选了当前地址：什么都不做

        old_ip = selected_ip
        old_mac = selected_mac
        selected_ip = new_ip
        selected_mac = new_mac
        restart_server(selected_ip, actual_port, bridge)
        if not wait_for_server(selected_ip, actual_port, get_secret_path()):
            QMessageBox.critical(dashboard, i18n.tr("error.title"), i18n.tr("error.switch_network_fail", old_ip=old_ip))
            selected_ip = old_ip
            selected_mac = old_mac
            restart_server(old_ip, actual_port, bridge)
            wait_for_server(old_ip, actual_port, get_secret_path())
        else:
            dashboard.update_network(selected_ip, actual_port)
            if selected_mac:
                sm.set("last_network_mac", selected_mac)
            QMessageBox.information(dashboard, i18n.tr("info.title"), i18n.tr("info.switch_network_success", ip=selected_ip))

    dashboard.set_restart_network_callback(restart_network)

    # 6. 隧道管理（Cloudflare / LAN 模式切换）
    tunnel_mgr = TunnelManager(actual_port, bridge, selected_ip)
    # 最多尝试次数（含首次）取自设置，并实时跟随修改——改完不必重启程序
    tunnel_mgr.set_max_attempts(sm.get("tunnel_max_attempts", DEFAULT_MAX_ATTEMPTS))
    sm.connect_changed("tunnel_max_attempts", tunnel_mgr.set_max_attempts)

    def _on_tunnel_url(url: str):
        bridge.emit("tunnel_url", url)

    def _on_tunnel_error(err: str):
        bridge.emit("tunnel_error", err)

    def _on_mode_changed(mode: TunnelMode):
        bridge.emit("tunnel_mode_changed", mode.value)

    def _on_tunnel_reachability(reachable: bool):
        bridge.emit("tunnel_reachability", reachable)

    tunnel_mgr.set_callbacks(
        on_url=_on_tunnel_url,
        on_error=_on_tunnel_error,
        on_mode_changed=_on_mode_changed,
        on_reachability=_on_tunnel_reachability,
    )
    dashboard.set_mode_switch_callback(lambda mode: tunnel_mgr.switch_mode(mode))
    # 「重启服务」：模式不变也能执行（CF 换新域名，LAN 换新身份，都要重新扫码）。
    # manager 内部自己起后台线程，这里直接接上即可。
    dashboard.set_restart_service_callback(tunnel_mgr.restart_service)

    # 安全通道
    dashboard.set_secure_channel(secure_channel)

    def _recreate_secure_channel(auth_method: str):
        """认证方式变更时重建 SecureChannel，同步更新 api 和 dashboard。

        URL（随机路径/公钥）已变化，通知已连接的手机端重新扫码并断开旧连接，
        避免旧连接继续以旧加密状态通信、且自动重连陷入死循环。
        """
        mode = dashboard.get_mode()
        new_sc = SecureChannel(auth_method=effective_auth_method(auth_method, mode), mode=mode.value)
        set_secure_channel(new_sc)
        dashboard.set_secure_channel(new_sc)
        request_client_rescan()

    dashboard.set_algorithm_change_callback(_recreate_secure_channel)
    dashboard.set_approval_callback(resolve_approval)

    # 启动时同步模式（配置为 Cloudflare 时自动连接隧道）
    if dashboard.get_mode() == TunnelMode.CLOUDFLARE:
        dashboard._set_busy(True)
        dashboard._set_ip_text(i18n.tr("dashboard.cf_connecting"))
        QTimer.singleShot(500, lambda: tunnel_mgr.switch_mode(TunnelMode.CLOUDFLARE))

    # 6. 事件处理
    command_interceptor = CommandInterceptor()
    text_corrector = TextCorrector()

    # 上屏方式变更时，若切到「模拟键盘（实时）」，先结束可能残留的上一轮 direct 会话。
    # direct_input 是模块级单例：停在 ABANDONED 会粘住下一轮——新的一轮 update()
    # 一直返回 False（不再打字），整轮静默退化成「预览 + 悬浮窗」。
    # 刻意不在「切离 direct」时重置：那时输入框里可能还留着 preview 打出的文字，
    # 重置会让随后的 discard_preview() 变成空操作，命令命中时就少删了那串字面文字。
    def _on_input_mode_setting_changed(mode: Any) -> None:
        if mode == INPUT_MODE_DIRECT:
            direct_input.reset()

    sm.connect_changed("text_input_mode", _on_input_mode_setting_changed)

    def on_backend_event(event_type: str, payload: Any):
        if event_type == "preview":
            # 直接输入模式下文字已打进目标输入框，此时不该同时弹悬浮窗预览
            if not (isinstance(payload, str) and preview_text(payload)):
                hud.on_preview_text(payload)
        elif event_type == "send":
            # 先按用户词典纠正，再交给命令拦截器：这样「确定」被听成「却定」时，
            # 纠正后仍能命中用户已写好的命令；命令未命中则上屏纠正后的文本。
            # 纠正不影响 preview：识别中的半截词匹配不上，且会干扰直接输入模式。
            corrected, corrected_changed = text_corrector.correct(payload)
            if corrected_changed:
                logger.info(f"词典纠正: {payload!r} -> {corrected!r}")
            # 命中命令时先撤销 preview 阶段打出的字面文字再执行，否则「回车」
            # 这类文字会和命令的效果一起留在目标程序里
            if not command_interceptor.process_send_text(
                corrected, before_execute=discard_preview
            ):
                flash_insert(corrected)
            hud.on_preview_text("")
        elif event_type == "key":
            # 面板快捷键按钮：keys 为 "ctrl+z" / "ctrl+a, delete" 形式
            send_keys(payload)
        elif event_type == "mouse":
            # 鼠标面板：payload 是完整 mouse 帧，a 决定动作（wire-protocol.md §7）
            perform_mouse(payload)
        elif event_type == "file_saved":
            # 手机端文件传输完成落盘（payload: {path, name, size}），弹托盘通知
            tray.notify_file_saved(payload["path"], payload["name"])
        elif event_type == "photo_received":
            # 手机端图片传完（payload: {data, name, size}）→ 写系统剪贴板。
            # Qt 剪贴板必须在 GUI 线程操作，本回调跑在主线程，安全。
            name = payload.get("name") or ""
            if copy_image(payload["data"]):
                tray.notify_photo_copied(name)
            else:
                tray.notify_photo_failed(name)
        elif event_type == "connect":
            # payload 为本次握手协商出的算法名
            algo = payload if isinstance(payload, str) else None
            dashboard.update_connection_status(True, algo)
            tray.update_connection_status(True)
            if desktop:
                dashboard.set_keyboard_available(False)
                desktop.connect(dashboard.set_keyboard_available)
        elif event_type == "approval_snapshot":
            # TOFU 审批队列的全量快照：payload = {"items": [{"id","pin","ip","remaining"}, ...],
            # "pending": N}，排队最久的在前。界面只显示 items[0]；空列表即收起面板——
            # 撤销 / 换人 / 补位都不另发事件，界面因此可以是纯函数（见 dashboard）。
            if isinstance(payload, dict):
                dashboard.show_approval_snapshot(payload.get("items") or [])
        elif event_type == "disconnect":
            # 一轮会话到此为止：清掉可能停在 ABANDONED 的 direct 会话，
            # 否则下一轮会静默退化成「预览 + 悬浮窗」（原因见上屏方式变更处）。
            direct_input.reset()
            dashboard.update_connection_status(False)
            tray.update_connection_status(False)
            if desktop:
                desktop.disconnect()
        elif event_type == "tunnel_url":
            # 用户已在切换途中点回局域网时，旧 CF 尝试的 URL 可能还排在事件队列里：
            # 此时界面已是 LAN，丢弃即可，不能拿它清掉忙碌态或显示 CF 地址。
            if dashboard.get_mode() == TunnelMode.CLOUDFLARE:
                dashboard.update_tunnel_url(payload)
                dashboard.on_switch_completed()
        elif event_type == "tunnel_error":
            # 正文是「一句结论 + cloudflared 最后几行原样输出」，必须按纯文本显示：
            # QMessageBox 会嗅探富文本，而隧道失败恰恰可能把网关返回的 HTML 错误页
            # 原样打出来（公司网 / 酒店网常见），那样整段会变成一堆错乱的标签。
            box = QMessageBox(dashboard)
            box.setIcon(QMessageBox.Icon.Warning)
            box.setWindowTitle(i18n.tr("tunnel.error_title"))
            box.setTextFormat(Qt.TextFormat.PlainText)
            box.setText(str(payload))
            box.exec()
            dashboard.on_switch_completed()
        elif event_type == "tunnel_reachability":
            # 保活探测结果：公网入口失效 / 恢复。只更新主界面状态栏，不弹托盘通知。
            # 失效只会发生在用户离开电脑时（人在用时保活流量不断，隧道不会被回收），
            # 而托盘通知只显示几秒必然错过；状态栏常驻，用户回来一眼就能看到。
            # 同一状态只在翻转时上报一次，避免 60s 一轮刷屏。
            dashboard.set_tunnel_reachability(bool(payload))
        elif event_type == "tunnel_mode_changed":
            mode = TunnelMode(payload)
            dashboard._mode = mode
            set_mode(mode)
            # 模式变更后重建 SecureChannel（mode 影响认证方式和 secret_path 生成）
            new_sc = SecureChannel(
                auth_method=effective_auth_method(sm.get("auth_method", "tofu"), mode),
                mode=mode.value,
            )
            set_secure_channel(new_sc)
            dashboard.set_secure_channel(new_sc)
            dashboard._apply_mode_ui()
            dashboard.update_connection_status(dashboard.connected)
            if mode == TunnelMode.LAN:
                dashboard.on_switch_completed()
        else:
            logger.warning(f"Unknown event: {event_type}")

    if use_queue:
        queue_signals = QueueSignals()
        queue_signals.start_thread_pool_queue(bridge.queue)
        queue_signals.event_signal.connect(on_backend_event)
    else:
        bridge.event_signal.connect(on_backend_event)

    # 8. 退出清理
    def on_quit():
        logger.info("Shutting down...")
        if desktop:
            # 退出要连常驻的 portal 授权会话一起释放（disconnect 会保留它）
            desktop.shutdown()
        tunnel_mgr.stop()
        stop_server()

    app.aboutToQuit.connect(on_quit)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()