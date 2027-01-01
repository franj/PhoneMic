"""RemoteDesktop portal 会话状态机（纯逻辑：不依赖 D-Bus / Qt / 平台）。

这些用例在 Windows 与 Linux 上都会跑；真实的 jeepney 消息编解码与 Qt 通知器
接线由 tests/test_ubuntu.py 在 Linux 上覆盖。
"""
from phonemic.gui.portal_core import (ALL_DEVICES, KEYBOARD, POINTER,
                                      PortalSession)


def test_first_grant_walks_create_select_start():
    state = PortalSession()
    assert state.begin() == ("CreateSession", "", (), {})
    assert not state.granted

    request = state.on_response(0, session_handle="/s")
    assert request == ("SelectDevices", "o", ("/s",), {"types": ALL_DEVICES})

    request = state.on_response(0)
    assert request == ("Start", "os", ("/s", ""), {})

    assert state.on_response(0, devices=KEYBOARD | POINTER) is None
    assert state.granted
    assert state.devices == KEYBOARD | POINTER
    assert state.session == "/s"


def test_not_granted_until_start_is_accepted():
    state = PortalSession()
    state.begin()
    state.on_response(0, session_handle="/s")
    assert state.session == "/s"
    assert not state.granted
    state.on_response(0)
    assert not state.granted


def test_denial_resets_session_and_pending_flow():
    state = PortalSession()
    state.begin()
    state.on_response(0, session_handle="/s")
    assert state.on_response(1) is None
    assert state.session is None
    assert state.pending is None
    assert state.devices == 0
    assert not state.granted


def test_start_denial_clears_granted_state():
    state = PortalSession()
    state.begin()
    state.on_response(0, session_handle="/s")
    state.on_response(0)
    assert state.on_response(1) is None
    assert state.session is None
    assert not state.granted


def test_allows_requires_session_and_granted_device():
    state = PortalSession()
    assert not state.allows("KeyboardKeysym")
    state.begin()
    assert not state.allows("KeyboardKeysym")
    state.on_response(0, session_handle="/s")
    state.on_response(0)
    assert not state.allows("KeyboardKeysym")
    state.on_response(0, devices=KEYBOARD)
    assert state.allows("KeyboardKeysym")
    assert not state.allows("PointerMotion")
    assert not state.allows("PointerButton")


def test_pointer_only_grant_blocks_keyboard():
    state = PortalSession()
    state.begin()
    state.on_response(0, session_handle="/s")
    state.on_response(0)
    state.on_response(0, devices=POINTER)
    assert state.allows("PointerMotion")
    assert state.allows("PointerAxisDiscrete")
    assert not state.allows("KeyboardKeysym")


def test_response_without_pending_request_is_ignored():
    state = PortalSession()
    assert state.on_response(0, session_handle="/s") is None
    assert state.session is None
    state.begin()
    state.on_response(0, session_handle="/s")
    state.on_response(0)
    state.on_response(0, devices=KEYBOARD)
    assert state.on_response(0, devices=KEYBOARD) is None
    assert state.devices == KEYBOARD
