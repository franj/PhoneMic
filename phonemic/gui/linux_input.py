"""Ubuntu desktop input. The Qt GUI thread owns the clipboard and all devices."""
import logging
import os
import string
from collections import deque

from PySide6.QtCore import QTimer
from PySide6.QtGui import QGuiApplication
from Xlib import X, XK
from Xlib.display import Display
from Xlib.ext import xtest

from phonemic.gui.wayland import KEYBOARD, Portal

logger = logging.getLogger(__name__)

_NAMES = {
    'ctrl': 'Control_L', 'alt': 'Alt_L', 'shift': 'Shift_L', 'win': 'Super_L',
    'esc': 'Escape', 'escape': 'Escape', 'enter': 'Return', 'return': 'Return',
    'tab': 'Tab', 'backspace': 'BackSpace', 'delete': 'Delete', 'del': 'Delete',
    'space': 'space', 'insert': 'Insert', 'home': 'Home', 'end': 'End',
    'pageup': 'Page_Up', 'pagedown': 'Page_Down', 'pgup': 'Page_Up', 'pgdn': 'Page_Down',
    'left': 'Left', 'right': 'Right', 'up': 'Up', 'down': 'Down',
    'capslock': 'Caps_Lock', 'printscreen': 'Print', 'pause': 'Pause',
    **{f'f{i}': f'F{i}' for i in range(1, 25)},
}
_KEYSYMS = {key: XK.string_to_keysym(name) for key, name in _NAMES.items()}
_KEYSYMS.update({ch: ord(ch) for ch in string.ascii_lowercase + string.digits + "-=[]\\;'./`"})
KEYBOARD_KEYS = _KEYSYMS.keys()
_BUTTONS = {'left': (1, 272), 'middle': (2, 274), 'right': (3, 273)}


def is_wayland():
    # Qt may use XWayland for background clipboard access. That doesn't
    # make XTest capable of reaching native Wayland applications.
    return bool(os.getenv("WAYLAND_DISPLAY") or os.getenv("XDG_SESSION_TYPE") == "wayland")


class LinuxInput:
    def __init__(self):
        self.portal = None
        self.display = None
        self.pressed = set()
        self.queue = deque()
        self.timer = None

    def connect(self, changed):
        if is_wayland():
            if self.portal is None:
                self.portal = Portal(changed)
            self.portal.start()
        else:
            try:
                if self.display is None:
                    display = Display()
                    if not display.has_extension("XTEST"):
                        display.close()
                        raise RuntimeError("XTEST is not supported")
                    self.display = display
                changed(True)
            except Exception:
                logger.exception("X11 unavailable, using clipboard only")
                changed(False)

    def disconnect(self):
        self.queue.clear()
        if self.timer:
            self.timer.stop()
        if self.portal:
            self.portal.close()
            self.portal = None
        if self.display:
            try:
                for button in list(self.pressed):
                    self.button(button, False)
            finally:
                self.display.close()
                self.display = None
        self.pressed.clear()

    def _key(self, sym, down):
        if self.portal:
            return self.portal.notify("KeyboardKeysym", "iu", sym, int(down))
        if self.display:
            code = self.display.keysym_to_keycode(sym)
            if code:
                xtest.fake_input(self.display, X.KeyPress if down else X.KeyRelease, code)
                self.display.flush()
                return True
        return False

    def _combo(self, keys):
        held = []
        try:
            for key in keys:
                sym = _KEYSYMS[key]
                if not self._key(sym, True):
                    return
                held.append(sym)
        finally:
            for sym in reversed(held):
                self._key(sym, False)

    def _enqueue(self, callback, delay):
        # Qt must keep servicing X selection requests between pastes. A
        # blocking sleep here would prevent other applications reading them.
        if self.timer is None:
            self.timer = QTimer()
            self.timer.setSingleShot(True)
            self.timer.timeout.connect(self._advance)
        self.queue.append((callback, delay))
        if not self.timer.isActive():
            self._advance()

    def _advance(self):
        while self.queue:
            callback, delay = self.queue.popleft()
            try:
                callback()
            except Exception:
                logger.exception("Desktop input failed")
            if delay:
                self.timer.start(delay)
                break

    def insert(self, text, mode):
        # Keep the last text available for manual paste, including when the
        # portal is unavailable, pending, denied or revoked.
        can_type = self.display is not None or (self.portal and self.portal.devices & KEYBOARD)
        automatic = mode != "copy" and can_type
        self._enqueue(lambda: QGuiApplication.clipboard().setText(text), 60 if automatic else 0)
        if automatic:
            keys = ("ctrl", "shift", "v") if mode == "terminal" else ("ctrl", "v")

            def paste():
                # An intervening user copy must never be pasted into the target.
                clipboard = QGuiApplication.clipboard()
                if clipboard.ownsClipboard() and clipboard.text() == text:
                    self._combo(keys)

            self._enqueue(paste, 150)

    def hotkey(self, *keys, _pause=False):
        self._enqueue(lambda: self._combo(keys), 0)

    def moveRel(self, dx, dy, _pause=False):
        if self.portal:
            self.portal.notify("PointerMotion", "dd", dx, dy)
        elif self.display:
            xtest.fake_input(self.display, X.MotionNotify, 1, x=dx, y=dy)
            self.display.flush()

    def button(self, button, down):
        xcode, evdev = _BUTTONS[button]
        if self.portal:
            self.portal.notify("PointerButton", "iu", evdev, int(down))
        elif self.display:
            xtest.fake_input(self.display, X.ButtonPress if down else X.ButtonRelease, xcode)
            self.display.flush()
            if down:
                self.pressed.add(button)
            else:
                self.pressed.discard(button)

    def mouseDown(self, button, _pause=False):
        self.button(button, True)

    def mouseUp(self, button, _pause=False):
        self.button(button, False)

    def click(self, button, _pause=False):
        self.button(button, True)
        self.button(button, False)

    def doubleClick(self, button, _pause=False):
        self.click(button)
        self.click(button)

    def scroll(self, delta, _pause=False):
        # A phone wheel notch is 120 units. Positive here means upwards.
        steps = min(32, max(1, round(abs(delta) / 120))) if delta else 0
        if self.portal:
            self.portal.notify("PointerAxisDiscrete", "ui", 0, -steps if delta > 0 else steps)
        elif self.display:
            for _ in range(steps):
                for event in (X.ButtonPress, X.ButtonRelease):
                    xtest.fake_input(self.display, event, 4 if delta > 0 else 5)
            self.display.flush()


desktop = LinuxInput()
