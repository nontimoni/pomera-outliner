"""Recognize the DM200 Menu button without taking over IME shortcuts.

The upstream DM200 keymap exposes the button as LEFTMETA. On X11, Qt maps
Super to Meta, and IBus may consume the Space in Meta+Space before Qt widgets
see it. Observe raw Xcb keys (never consume them) to distinguish that chord.

Sources: https://github.com/ichinomoto/linux/tree/pomera/linux-6.18.y
https://github.com/qt/qtbase/blob/5.15/src/plugins/platforms/xcb/qxcbconnection.cpp
https://github.com/qt/qtbase/blob/5.15/src/plugins/platforminputcontexts/ibus/qibusplatforminputcontext.cpp
Xcb invokes native filters before IBus, which can replay Qt key events
asynchronously.
"""
import ctypes
import struct
import sys
import weakref
from collections import deque
from typing import NamedTuple

from PyQt5.QtCore import QAbstractNativeEventFilter, QEvent, Qt
from PyQt5.QtWidgets import QApplication


class _RawKey(NamedTuple):
    serial: int
    kind: int
    scan_code: int
    timestamp: int


class _XcbKeyObserver(QAbstractNativeEventFilter):
    def __init__(self, tracker):
        super().__init__()
        self._tracker = weakref.ref(tracker)

    def nativeEventFilter(self, event_type, message):
        # xcb_key_press/release_event_t begins with type, keycode, sequence,
        # and a uint32 timestamp. No text or unrelated event data is retained.
        if bytes(event_type) == b"xcb_generic_event_t":
            tracker = self._tracker()
            if tracker is not None:
                tracker._observe_xcb(ctypes.string_at(int(message), 8))
        return False, 0


class BareMenuKey:
    """Return True once when a bare Linux Meta/Super tap is completed.

    Feed *all* eligible Qt KeyPress/KeyRelease events to ``handle_key``.
    Call ``cancel`` during composition or focus loss and ``close`` when the
    owning window closes. Qt.Key_Menu and Shift+F10 remain the caller's job.
    On Xcb, missing native evidence deliberately does not open the menu.
    """
    META_KEYS = frozenset((Qt.Key_Meta, Qt.Key_Super_L, Qt.Key_Super_R))

    def __init__(self, app=None, *, platform=None, qt_platform=None):
        app = app or QApplication.instance()
        self._enabled = (sys.platform if platform is None else platform).startswith("linux")
        self._xcb = self._enabled and (
            qt_platform if qt_platform is not None else
            app.platformName() if app is not None else ""
        ) == "xcb"
        self._app = weakref.ref(app) if app is not None else lambda: None
        self._raw = deque(maxlen=256)
        self._serial = 0
        self._last_press_serial = 0
        self._pending = None
        self._observer = None
        self._closed = False
        if self._xcb and app is not None:
            self._observer = _XcbKeyObserver(self)
            app.installNativeEventFilter(self._observer)

    def _observe_xcb(self, packet):
        """Record a bounded raw-key history; also permits packet-level tests."""
        if self._closed or not self._xcb or len(packet) < 8:
            return
        kind, scan_code, _, timestamp = struct.unpack_from("=BBHI", packet)
        kind &= 0x7f  # Xcb's synthetic-event flag is not part of the type.
        if kind in (2, 3):  # XCB_KEY_PRESS / XCB_KEY_RELEASE
            self._serial += 1
            self._raw.append(_RawKey(self._serial, kind, scan_code, timestamp))

    def _raw_press(self, event):
        scan_code, timestamp = event.nativeScanCode(), event.timestamp()
        if not scan_code:
            return None
        for record in self._raw:
            if (record.serial > self._last_press_serial and record.kind == 2
                    and record.scan_code == scan_code
                    and (not timestamp or record.timestamp == timestamp)):
                self._last_press_serial = record.serial
                return record
        return None

    def _raw_bare_release(self, press, event):
        if press is None or not self._raw or self._raw[0].serial > press.serial:
            return False
        timestamp = event.timestamp()
        for record in self._raw:
            if record.serial <= press.serial:
                continue
            if record.kind == 2:
                # A different key, or a repeated physical press, is not a tap.
                return False
            if record.scan_code == press.scan_code:
                return not timestamp or record.timestamp == timestamp
        return False

    def handle_key(self, event):
        if self._closed or not self._enabled:
            return False
        kind = event.type()
        if kind not in (QEvent.KeyPress, QEvent.KeyRelease):
            return False
        key = event.key()
        if key not in self.META_KEYS:
            if kind == QEvent.KeyPress:
                self._pending = None
            return False
        if event.isAutoRepeat():
            self.cancel()
            return False
        modifiers = int(event.modifiers()) & ~int(Qt.MetaModifier)
        if kind == QEvent.KeyPress:
            identity = (key, event.nativeScanCode(), event.timestamp())
            if self._pending is not None and identity == self._pending[:3]:
                # An ignored modifier key bubbles through parent widgets;
                # an application event filter sees each delivery of it.
                return False
            # Two Meta keys held together also count as a chord.
            if self._pending is not None or modifiers:
                # IBus forwardKeyEvent may omit timestamps. Do not leave a
                # rejected raw press available to match a later chord.
                self.cancel()
                return False
            raw_press = self._raw_press(event) if self._xcb else None
            self._pending = (*identity, raw_press)
            return False
        pending, self._pending = self._pending, None
        if pending is None or modifiers or key != pending[0]:
            return False
        if pending[1] != event.nativeScanCode():
            return False
        return self._raw_bare_release(pending[3], event) if self._xcb else True

    def cancel(self):
        self._pending = None
        self._raw.clear()
        self._last_press_serial = self._serial

    def close(self):
        if self._closed:
            return
        self._closed = True
        self.cancel()
        observer, self._observer = self._observer, None
        app = self._app()
        if observer is not None and app is not None:
            try:
                app.removeNativeEventFilter(observer)
            except RuntimeError:
                # The application may already have been destroyed by Qt.
                pass

    def __del__(self):
        if hasattr(self, "_closed"):
            self.close()
