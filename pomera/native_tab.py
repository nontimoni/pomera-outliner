"""Intercept X11 Alt+Tab before the input method can convert it to text.

Only our active main window is affected; no X11 grabs or keymap changes.
Qt's Xcb plugin calls native filters before QPlatformInputContext.filterEvent:
https://github.com/qt/qtbase/blob/5.15/src/plugins/platforms/xcb/qxcbconnection.cpp
https://github.com/qt/qtbase/blob/5.15/src/plugins/platforms/xcb/qxcbkeyboard.cpp
"""
import ctypes as C
import struct
from dataclasses import dataclass

from PyQt5.QtCore import QAbstractNativeEventFilter
from PyQt5.QtWidgets import QApplication, QWidget


@dataclass(frozen=True)
class TabKeymap:
    tab: int
    alt_keys: frozenset
    alt_mask: int
    locks: int


def load_keymap():
    """Use the active X11 mapping, not PC-specific hardcoded keycodes."""
    try:
        x = C.CDLL('libX11.so.6')
        signatures = {
            'XOpenDisplay': (C.c_void_p, [C.c_char_p]),
            'XCloseDisplay': (C.c_int, [C.c_void_p]),
            'XKeysymToKeycode': (C.c_ubyte, [C.c_void_p, C.c_ulong]),
            'XkbKeysymToModifiers': (C.c_uint, [C.c_void_p, C.c_ulong]),
        }
        for name, (result, args) in signatures.items():
            function = getattr(x, name)
            function.restype, function.argtypes = result, args
        display = x.XOpenDisplay(None)
        if not display:
            return None
        try:
            tab = x.XKeysymToKeycode(display, 0xff09)
            alt_keys = frozenset(x.XKeysymToKeycode(display, sym)
                                 for sym in (0xffe9, 0xffea)) - {0}
            alt_mask = (x.XkbKeysymToModifiers(display, 0xffe9)
                        | x.XkbKeysymToModifiers(display, 0xffea))
            locks = (2 | x.XkbKeysymToModifiers(display, 0xff7f)
                     | x.XkbKeysymToModifiers(display, 0xff14))
            if tab and alt_keys and alt_mask:
                return TabKeymap(tab, alt_keys, alt_mask, locks)
        finally:
            x.XCloseDisplay(display)
    except (OSError, AttributeError):
        return None


class NativeTabFilter(QAbstractNativeEventFilter):
    def __init__(self, controller, keymap):
        super().__init__()
        self.controller = controller
        self.keymap = keymap
        self.down = False
        self.release_time = None
        self.suppress_alt_release = False

    def reset(self):
        self.down = False
        self.release_time = None
        self.suppress_alt_release = False

    def eligible(self):
        c = self.controller
        return (not c._closed and c.window.isVisible()
                and QApplication.activeWindow() is c.window
                and QApplication.activeModalWidget() is None
                and QApplication.activePopupWidget() is None)

    def handle_packet(self, packet):
        if len(packet) < 32:
            return False
        kind, code, _, timestamp, _, target = struct.unpack_from('=BBHIII', packet)
        kind &= 0x7f
        if kind not in (2, 3):
            return False
        if not self.eligible():
            self.reset()
            return False
        widget = QWidget.find(target)
        if widget is None or QWidget.window(widget) is not self.controller.window:
            return False
        state = struct.unpack_from('=H', packet, 28)[0] & 0xff
        mapping = self.keymap
        if kind == 2 and code in mapping.alt_keys:
            self.suppress_alt_release = False
        alt_tab = (code == mapping.tab and bool(state & mapping.alt_mask)
                   and not state & ~(mapping.alt_mask | mapping.locks))
        if code == mapping.tab and (alt_tab or self.down):
            if kind == 2:
                # Detectable repeat is press-only; legacy X11 repeat is a
                # release/press pair sharing one timestamp. Consume both.
                repeat = self.down or self.release_time == timestamp
                self.down = True
                self.suppress_alt_release = True
                if not repeat and alt_tab:
                    # Act before later keys/IME commits are delivered, so a
                    # fast Alt+Tab followed by typing edits the chosen tab.
                    self.controller.step()
            else:
                self.down = False
                self.release_time = timestamp
            return True
        if ((code in mapping.alt_keys or kind == 2)
                and self.controller.order is not None):
            # Observe Alt releases here too: IBus need not forward them.
            # Other input ends a cycle; ordinary typing needs no extra work.
            self.controller.finish()
        # Alt and all other keys continue through normal Qt/IME processing.
        return False

    def nativeEventFilter(self, event_type, message):
        if bytes(event_type) != b'xcb_generic_event_t':
            return False, 0
        # Never read a full key packet for a shorter/different event.
        prefix = C.string_at(int(message), 1)
        if prefix[0] & 0x7f not in (2, 3):
            return False, 0
        return self.handle_packet(C.string_at(int(message), 32)), 0
