"""Wayland keyboard and pointer control via the RemoteDesktop portal.

One private session bus connection per app run, reusing a granted session
across phone disconnects: closing the connection would revoke the permission
and make the desktop (KDE) prompt again on the next connection. Handle
asynchronous permission replies in Qt's event loop. Never replay input from
before consent.
"""
import logging
from uuid import uuid4

from jeepney import (DBusAddress, HeaderFields, MatchRule, MessageType,
                     message_bus, new_method_call)
from jeepney.io.blocking import open_dbus_connection
from PySide6.QtCore import QSocketNotifier

from phonemic.gui.portal_core import KEYBOARD, POINTER, PortalSession

logger = logging.getLogger(__name__)

SERVICE = "org.freedesktop.portal.Desktop"
DESKTOP = DBusAddress("/org/freedesktop/portal/desktop", bus_name=SERVICE,
                      interface="org.freedesktop.portal.RemoteDesktop")


def _value(values, key, default=None):
    """portal 的 vardict 值是 (签名, 值) 二元组，取出裸值。"""
    entry = values.get(key)
    return entry[1] if entry else default


class Portal:
    def __init__(self, changed):
        self.changed = changed
        self.bus = self.notifier = self.pending_path = None
        self.state = PortalSession()

    @property
    def devices(self):
        return self.state.devices

    @property
    def granted(self):
        """用户已授权且会话仍然有效（手机断线也保留）。"""
        return self.state.granted

    def start(self):
        if self.bus:
            # 已有 D-Bus 连接：授权过就直接复用（不再申请），挂起中的继续等
            self.changed(bool(self.state.devices & KEYBOARD))
            return
        try:
            self.bus = open_dbus_connection()
            self.notifier = QSocketNotifier(self.bus.sock.fileno(), QSocketNotifier.Type.Read)
            self.notifier.activated.connect(self._drain)
            for interface in ("org.freedesktop.portal.Request", "org.freedesktop.portal.Session"):
                rule = MatchRule(type="signal", sender=SERVICE, interface=interface)
                self.bus.send(message_bus.AddMatch(rule))
            self.pending_path = None
            self._send(self.state.begin())
        except Exception:
            logger.exception("Cannot open the desktop portal")
            self.close()

    def _send(self, request):
        token = "pm" + uuid4().hex
        sender = self.bus.unique_name[1:].replace(".", "_")
        self.pending_path = f"{DESKTOP.object_path}/request/{sender}/{token}"
        options = {"handle_token": ("s", token)}
        if request.method == "CreateSession":
            options["session_handle_token"] = ("s", "pm" + uuid4().hex)
        for key, value in request.options.items():
            options[key] = ("u", value) if isinstance(value, int) else ("s", value)
        self.bus.send(new_method_call(DESKTOP, request.method,
                                      request.signature + "a{sv}",
                                      (*request.args, options)))

    def _drain(self):
        while self.bus:
            try:
                message = self.bus.receive(timeout=0)
                self._handle(message)
            except TimeoutError:
                return
            except Exception:
                logger.exception("Desktop portal connection failed")
                self.close()

    def _handle(self, message):
        if message.header.message_type == MessageType.error:
            logger.warning("Desktop portal error: %s", message.body)
            self.close()
            return
        if message.header.message_type != MessageType.signal:
            return
        fields = message.header.fields
        path = fields.get(HeaderFields.path)
        member = fields.get(HeaderFields.member)
        if member == "Closed" and path == self.state.session:
            self.close()
            return
        if member != "Response" or path is None or path != self.pending_path:
            return
        self.pending_path = None
        result, values = message.body
        request = self.state.on_response(
            result,
            session_handle=_value(values, "session_handle"),
            devices=_value(values, "devices", 0),
        )
        if request is not None:
            self._send(request)
        elif self.state.session is None:
            self.close()
        else:
            self.changed(bool(self.state.devices & KEYBOARD))

    def notify(self, method, signature, *args):
        if not self.state.allows(method):
            return False
        try:
            self.bus.send(new_method_call(
                DESKTOP, "Notify" + method, "oa{sv}" + signature,
                (self.state.session, {}, *args)))
            return True
        except OSError:
            self.close()
            return False

    def close(self):
        if self.notifier:
            self.notifier.setEnabled(False)
            self.notifier.deleteLater()
        # Closing the private bus connection also cancels a pending permission
        # request and releases all devices held by its portal session.
        if self.bus:
            self.bus.close()
        self.bus = self.notifier = self.pending_path = None
        self.state.reset()
        self.changed(False)
