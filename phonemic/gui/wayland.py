"""Wayland keyboard and pointer control via the RemoteDesktop portal.

One private session bus connection per phone connection. Handle asynchronous
permission replies in Qt's event loop. Never replay input from before consent.
"""
import logging
from uuid import uuid4

from jeepney import (DBusAddress, HeaderFields, MatchRule, MessageType,
                     message_bus, new_method_call)
from jeepney.io.blocking import open_dbus_connection
from PySide6.QtCore import QSocketNotifier

logger = logging.getLogger(__name__)

SERVICE = "org.freedesktop.portal.Desktop"
DESKTOP = DBusAddress("/org/freedesktop/portal/desktop", bus_name=SERVICE,
                      interface="org.freedesktop.portal.RemoteDesktop")
KEYBOARD, POINTER = 1, 2


class Portal:
    def __init__(self, changed):
        self.changed = changed
        self.bus = self.notifier = self.session = self.pending = None
        self.devices = 0

    def start(self):
        if self.bus:
            return
        try:
            self.bus = open_dbus_connection()
            self.notifier = QSocketNotifier(self.bus.sock.fileno(), QSocketNotifier.Type.Read)
            self.notifier.activated.connect(self._drain)
            for interface in ("org.freedesktop.portal.Request", "org.freedesktop.portal.Session"):
                rule = MatchRule(type="signal", sender=SERVICE, interface=interface)
                self.bus.send(message_bus.AddMatch(rule))
            self._request("CreateSession", "", (), session_handle_token=("s", "pm" + uuid4().hex))
        except Exception:
            logger.exception("Cannot open the desktop portal")
            self.close()

    def _request(self, method, signature, args, **options):
        token = "pm" + uuid4().hex
        sender = self.bus.unique_name[1:].replace(".", "_")
        self.pending = (method, f"{DESKTOP.object_path}/request/{sender}/{token}")
        options["handle_token"] = ("s", token)
        self.bus.send(new_method_call(DESKTOP, method, signature + "a{sv}", (*args, options)))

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
        if member == "Closed" and path == self.session:
            self.close()
            return
        if member != "Response" or not self.pending or path != self.pending[1]:
            return

        method, _ = self.pending
        self.pending = None
        result, values = message.body
        if result != 0:
            self.close()
        elif method == "CreateSession":
            self.session = values["session_handle"][1]
            self._request("SelectDevices", "o", (self.session,), types=("u", KEYBOARD | POINTER))
        elif method == "SelectDevices":
            self._request("Start", "os", (self.session, ""))
        elif method == "Start":
            self.devices = values["devices"][1]
            self.changed(bool(self.devices & KEYBOARD))

    def notify(self, method, signature, *args):
        required = KEYBOARD if method.startswith("Keyboard") else POINTER
        if not self.devices & required:
            return False
        try:
            self.bus.send(new_method_call(DESKTOP, "Notify" + method, "oa{sv}" + signature,
                                          (self.session, {}, *args)))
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
        self.bus = self.notifier = self.session = self.pending = None
        self.devices = 0
        self.changed(False)
