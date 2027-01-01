"""Desktop behavior without access to the user's clipboard, display or session bus."""
import sys
from unittest.mock import Mock

import pytest

if sys.platform != "linux":
    pytest.skip("Linux desktop integration", allow_module_level=True)

from jeepney import DBusAddress, HeaderFields, new_signal
from Xlib import XK

from phonemic.gui import keyboard, linux_input
from phonemic.gui.linux_input import LinuxInput
from phonemic.gui.wayland import KEYBOARD, POINTER, Portal
from phonemic.utils import network, startup


def test_autostart_is_per_user_and_optional(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(sys, "executable", "/home/test/Phone Mic/.venv/bin/python")
    path = tmp_path / "autostart/phonemic.desktop"
    assert not startup.is_auto_start_enabled()
    startup.set_auto_start_enabled(True, silent=True)
    assert startup.is_auto_start_enabled()
    assert 'Exec="/home/test/Phone Mic/.venv/bin/python" -m phonemic.PhoneMic --silent' in path.read_text()
    startup.set_auto_start_enabled(True)
    assert "--silent" not in path.read_text()
    startup.set_auto_start_enabled(False)
    assert not path.exists()


def test_linux_interface_priority():
    assert network._guess_interface_type("wlp3s0") == "wifi"
    assert network._guess_interface_type("enp0s31f6") == "ethernet"
    assert network._is_virtual_interface("docker0")
    assert network._is_virtual_interface("br-abc123")


@pytest.fixture
def desktop(qtbot, monkeypatch):
    device = LinuxInput()
    device.portal = Portal(Mock())
    device.portal.bus = Mock(unique_name=":1.123")
    device.portal.state.session = "/test/session"
    monkeypatch.setattr(keyboard, "pyautogui", device)
    monkeypatch.setattr(linux_input, "QGuiApplication", Mock())
    yield device
    device.shutdown()


def _respond(portal, code=0, **data):
    emitter = DBusAddress(portal.pending_path, interface="org.freedesktop.portal.Request")
    portal._handle(new_signal(emitter, "Response", "ua{sv}", (code, data)))


def test_portal_requires_consent_and_stops_after_revocation(desktop):
    portal = desktop.portal
    bus = portal.bus
    portal._send(portal.state.begin())
    _respond(portal, session_handle=("s", "/test/session"))
    _respond(portal)
    desktop.hotkey("enter")
    assert [call.args[0].header.fields[HeaderFields.member] for call in bus.send.call_args_list] == [
        "CreateSession", "SelectDevices", "Start"
    ]
    _respond(portal, devices=("u", KEYBOARD | POINTER))
    portal.changed.assert_called_once_with(True)
    desktop.scroll(-120)
    msg = bus.send.call_args.args[0]
    assert msg.header.fields[HeaderFields.member] == "NotifyPointerAxisDiscrete"
    assert msg.body == ("/test/session", {}, 0, 1)
    for call in bus.send.call_args_list:
        call.args[0].serialise(serial=1)
    emitter = DBusAddress(portal.state.session, interface="org.freedesktop.portal.Session")
    portal._handle(new_signal(emitter, "Closed", "a{sv}", ({},)))
    desktop.hotkey("enter")
    assert bus.send.call_count == 4
    portal.changed.assert_called_with(False)
    bus.close.assert_called_once()


@pytest.mark.parametrize("mode, keys", [
    ("paste", ["Control_L", "v"]),
    ("terminal", ["Control_L", "Shift_L", "v"]),
    ("copy", []),
])
def test_linux_modes(desktop, mode, keys, qtbot, monkeypatch):
    desktop.portal.state.devices = KEYBOARD
    bus = desktop.portal.bus
    monkeypatch.setattr(keyboard, "_input_mode_override", None)
    linux_input.QGuiApplication.clipboard().text.return_value = "中文🙂"
    keyboard.set_input_mode_override(mode)
    keyboard.flash_insert("中文🙂")
    linux_input.QGuiApplication.clipboard().setText.assert_called_once_with("中文🙂")
    qtbot.waitUntil(lambda: not desktop.timer.isActive())
    events = [c.args[0].body[2:] for c in bus.send.call_args_list]
    pressed = [(XK.string_to_keysym(k), 1) for k in keys]
    assert events == pressed + [(sym, 0) for sym, _ in reversed(pressed)]


def test_denied_portal_still_copies_and_never_replays(desktop):
    portal = desktop.portal
    portal._send(portal.state.begin())
    _respond(portal, code=1)
    desktop.insert("保留文字", "paste")
    linux_input.QGuiApplication.clipboard().setText.assert_called_once_with("保留文字")
    assert not desktop.queue
    assert not desktop.timer.isActive()
    portal.changed.assert_called_once_with(False)


def test_disconnect_cancels_pending_paste_and_keys(desktop, qtbot):
    desktop.portal.state.devices = KEYBOARD
    bus = desktop.portal.bus
    desktop.insert("text", "paste")
    desktop.hotkey("enter")
    desktop.disconnect()
    qtbot.wait(100)
    bus.send.assert_not_called()


def test_user_copy_before_paste_cancels_shortcut(desktop, qtbot):
    desktop.portal.state.devices = KEYBOARD
    desktop.insert("phone", "paste")
    linux_input.QGuiApplication.clipboard().ownsClipboard.return_value = False
    qtbot.waitUntil(lambda: not desktop.timer.isActive())
    desktop.portal.bus.send.assert_not_called()


def test_granted_portal_is_reused_across_reconnect(desktop, monkeypatch):
    """手机断线保留已授权会话，重连直接复用——不再重新弹 KDE 授权框。"""
    monkeypatch.setattr(linux_input, "is_wayland", lambda: True)
    portal = desktop.portal
    bus = portal.bus
    portal._send(portal.state.begin())
    _respond(portal, session_handle=("s", "/test/session"))
    _respond(portal)
    _respond(portal, devices=("u", KEYBOARD | POINTER))
    assert portal.granted
    portal.changed.reset_mock()

    desktop.disconnect()
    bus.close.assert_not_called()
    assert desktop.portal is portal
    portal.changed.assert_called_with(False)

    sends = bus.send.call_count
    changed = Mock()
    desktop.connect(changed)
    assert desktop.portal is portal
    assert bus.send.call_count == sends
    changed.assert_called_once_with(True)


def test_pending_portal_is_closed_on_disconnect(desktop, monkeypatch):
    """授权框还挂着时断线：关闭连接以取消弹窗，下次连接重新申请。"""
    monkeypatch.setattr(linux_input, "is_wayland", lambda: True)
    portal = desktop.portal
    bus = portal.bus
    portal._send(portal.state.begin())
    desktop.disconnect()
    bus.close.assert_called_once()
    assert desktop.portal is None
