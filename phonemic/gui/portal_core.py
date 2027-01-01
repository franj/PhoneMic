"""RemoteDesktop portal 会话状态机（纯 Python，不依赖 D-Bus / Qt / 平台）。

为什么单独成模块：
- 「什么时候申请授权、什么时候复用已有会话、什么时候放弃」是纯决策逻辑，
  与 jeepney、PySide6、Xlib 都无关；
- 单独放这里后，Windows 开发机也能直接单测（tests/test_portal_core.py），
  Linux 上由 wayland.Portal 接上真实 D-Bus，tests/test_ubuntu.py 负责接线。

协议流程（org.freedesktop.portal.RemoteDesktop）：
    CreateSession → SelectDevices → Start（此时桌面弹「远程控制」授权框）
"""
from typing import Dict, NamedTuple, Optional, Tuple

KEYBOARD = 1
POINTER = 2
ALL_DEVICES = KEYBOARD | POINTER


class Request(NamedTuple):
    """传输层需要发出的一次 portal 请求。options 里放裸 Python 值。"""
    method: str
    signature: str
    args: Tuple
    options: Dict


class PortalSession:
    """一次 RemoteDesktop 授权会话的协议状态。

    关键语义：``granted`` 为真（devices 非 0）之后，只要 D-Bus 连接还在，
    授权就一直有效。手机断线不需要关闭会话——下次连接直接复用，避免桌面
    环境（KDE）重新弹授权框；只有程序退出或用户主动撤销才真正释放。
    """

    def __init__(self):
        self.session: Optional[str] = None
        self.pending: Optional[str] = None
        self.devices: int = 0

    @property
    def granted(self) -> bool:
        return bool(self.devices)

    def reset(self) -> None:
        self.session = None
        self.pending = None
        self.devices = 0

    def begin(self) -> Request:
        """开始一次新的授权流程（CreateSession）。"""
        self.reset()
        self.pending = "CreateSession"
        return Request("CreateSession", "", (), {})

    def on_response(self, result: int, session_handle: Optional[str] = None,
                    devices: int = 0) -> Optional[Request]:
        """处理 Request::Response。

        result != 0 表示用户拒绝、取消或请求出错：清空状态并返回 None，
        传输层据此关闭连接（连接关闭同时销毁会话）。
        成功时返回下一步要发的请求；流程走完返回 None（此时 devices 已就位）。
        """
        method = self.pending
        if method is None:
            return None
        if result != 0:
            self.reset()
            return None
        if method == "CreateSession":
            self.session = session_handle
            self.pending = "SelectDevices"
            return Request("SelectDevices", "o", (session_handle,),
                           {"types": ALL_DEVICES})
        if method == "SelectDevices":
            self.pending = "Start"
            return Request("Start", "os", (self.session, ""), {})
        if method == "Start":
            self.pending = None
            self.devices = int(devices)
            return None
        self.reset()
        return None

    def allows(self, method: str) -> bool:
        """当前会话是否允许发送某个 Notify* 方法。"""
        if not self.session:
            return False
        required = KEYBOARD if method.startswith("Keyboard") else POINTER
        return bool(self.devices & required)
