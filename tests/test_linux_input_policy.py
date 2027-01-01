"""LinuxInput 的 portal 授权常驻/复用策略，Windows 上也能跑。

真实 jeepney 编解码与 Qt 接线由 tests/test_ubuntu.py 在 Linux 上覆盖；这里只
验证「首次连接申请、断线保留已授权会话、重连直接复用、退出才释放」这套策略。
Windows 上 Xlib / jeepney 不存在，用最小桩模块替代后导入 linux_input。
"""
import importlib
import sys
import types

import pytest

from phonemic.gui.portal_core import KEYBOARD, POINTER

IS_LINUX = sys.platform == "linux"


class FakePortal:
    """只记录生命周期调用的 Portal 替身。"""

    def __init__(self, changed):
        self.changed = changed
        self.started = 0
        self.closed = 0
        self.devices = 0
        self.session = None
        self.notifications = []

    @property
    def granted(self):
        return bool(self.devices)

    def start(self):
        self.started += 1
        # 真实 Portal 复用已有连接时也会立刻上报一次可用状态
        self.changed(bool(self.devices & KEYBOARD))

    def close(self):
        self.closed += 1
        self.devices = 0
        self.session = None
        self.changed(False)

    def notify(self, method, signature, *args):
        self.notifications.append((method, args))
        if not self.session:
            return False
        required = KEYBOARD if method.startswith("Keyboard") else POINTER
        return bool(self.devices & required)


def _fake_xlib():
    """最小 Xlib 桩：linux_input 导入时只需要这些名字。"""
    x = types.SimpleNamespace(KeyPress=2, KeyRelease=3, ButtonPress=4,
                              ButtonRelease=5, MotionNotify=6)
    xk = types.SimpleNamespace(string_to_keysym=lambda name: sum(map(ord, name)))
    display = types.ModuleType("Xlib.display")
    display.Display = object
    ext = types.ModuleType("Xlib.ext")
    xtest = types.ModuleType("Xlib.ext.xtest")
    xtest.fake_input = lambda *args, **kwargs: None
    ext.xtest = xtest
    xlib = types.ModuleType("Xlib")
    xlib.X, xlib.XK, xlib.display, xlib.ext = x, xk, display, ext
    return {"Xlib": xlib, "Xlib.display": display, "Xlib.ext": ext,
            "Xlib.ext.xtest": xtest}


def _fake_wayland():
    wayland = types.ModuleType("phonemic.gui.wayland")
    wayland.KEYBOARD, wayland.POINTER = KEYBOARD, POINTER
    wayland.Portal = object
    return {"phonemic.gui.wayland": wayland}


@pytest.fixture(scope="module")
def linux_input():
    if IS_LINUX:
        return importlib.import_module("phonemic.gui.linux_input")
    stubs = {**_fake_xlib(), **_fake_wayland()}
    saved = {name: sys.modules.get(name) for name in stubs}
    saved_module = sys.modules.pop("phonemic.gui.linux_input", None)
    sys.modules.update(stubs)
    try:
        module = importlib.import_module("phonemic.gui.linux_input")
    finally:
        for name, old in saved.items():
            if old is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = old
        sys.modules.pop("phonemic.gui.linux_input", None)
        if saved_module is not None:
            sys.modules["phonemic.gui.linux_input"] = saved_module
    return module


@pytest.fixture
def desktop(linux_input, monkeypatch):
    created = []

    def portal_factory(changed):
        portal = FakePortal(changed)
        created.append(portal)
        return portal

    monkeypatch.setattr(linux_input, "Portal", portal_factory)
    monkeypatch.setattr(linux_input, "is_wayland", lambda: True)
    return linux_input.LinuxInput(), created


def test_first_connect_requests_and_reconnect_reuses_granted_session(desktop):
    device, created = desktop
    states = []

    device.connect(states.append)
    assert len(created) == 1
    portal = created[0]
    assert portal.started == 1
    assert states == [False]          # 新会话：授权前不可用

    portal.session = "/s"
    portal.devices = KEYBOARD | POINTER   # 用户在 KDE 弹窗点了「允许」

    device.disconnect()
    assert portal.closed == 0             # 已授权会话保留，不随断线销毁
    assert device.portal is portal
    assert states[-1] is False            # 断线期间界面回到仅手动粘贴

    device.connect(states.append)
    assert len(created) == 1              # 没有新建会话，不会再次弹窗
    assert portal.started == 2
    assert states[-1] is True             # 重连后直接可用


def test_disconnect_while_pending_closes_session_and_cancels_prompt(desktop):
    device, created = desktop
    states = []

    device.connect(states.append)
    portal = created[0]
    assert not portal.granted

    device.disconnect()
    assert portal.closed == 1             # 弹窗还挂着：断线即关闭，顺带取消弹窗
    assert device.portal is None

    device.connect(states.append)
    assert len(created) == 2              # 下次连接重新申请
    assert created[1].started == 1


def test_disconnect_releases_held_mouse_button_before_keeping_session(desktop):
    device, created = desktop
    device.connect(lambda available: None)
    portal = created[0]
    portal.session = "/s"
    portal.devices = POINTER

    device.mouseDown("left")
    assert portal.notifications == [("PointerButton", (272, 1))]

    device.disconnect()
    assert portal.notifications == [
        ("PointerButton", (272, 1)),
        ("PointerButton", (272, 0)),      # 会话常驻后必须自己补发抬起
    ]
    assert portal.closed == 0
    assert not device.pressed


def test_shutdown_releases_granted_portal_even_after_disconnect(desktop):
    device, created = desktop
    device.connect(lambda available: None)
    portal = created[0]
    portal.session = "/s"
    portal.devices = KEYBOARD

    device.disconnect()
    assert portal.closed == 0
    device.shutdown()
    assert portal.closed == 1
    assert device.portal is None


def test_revoked_session_is_requested_again_on_next_connect(desktop):
    device, created = desktop
    states = []

    device.connect(states.append)
    portal = created[0]
    portal.session = "/s"
    portal.devices = KEYBOARD
    device.disconnect()
    assert portal.closed == 0

    # 用户在 KDE 托盘点了「停止远程控制」：真实 Portal 收到 Closed 后自行 close()
    portal.close()
    assert not portal.granted
    assert states[-1] is False

    device.connect(states.append)
    assert len(created) == 1
    assert portal.started == 2            # 原 Portal 重新建立连接、重新申请授权
    assert states[-1] is False            # 新授权未完成前不可用
