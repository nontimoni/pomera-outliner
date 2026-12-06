"""X11 diagnostic input categories. No text/keycodes leave this worker.

XI2 observes input categories. Only Ctrl+Alt+M is passively grabbed so it
cannot also enter a terminal command. Never grab the whole keyboard.
ABI declarations follow Xlib.h and XInput2.h (native long/pointer alignment).
"""
import ctypes as C
import json
import time


class Cookie(C.Structure):
    _fields_ = [('type', C.c_int), ('serial', C.c_ulong), ('send_event', C.c_int),
                ('display', C.c_void_p), ('extension', C.c_int), ('evtype', C.c_int),
                ('cookie', C.c_uint), ('data', C.c_void_p)]


class Event(C.Union):
    _fields_ = [('type', C.c_int), ('cookie', Cookie), ('padding', C.c_long * 24)]


class KeyEvent(C.Structure):
    _fields_ = Cookie._fields_[:4] + [('window', C.c_ulong), ('root', C.c_ulong),
        ('subwindow', C.c_ulong), ('time', C.c_ulong), ('x', C.c_int), ('y', C.c_int),
        ('x_root', C.c_int), ('y_root', C.c_int), ('state', C.c_uint),
        ('keycode', C.c_uint), ('same_screen', C.c_int)]


def is_marker(keycode, state, marker_code):
    # Caps Lock / Num Lock do not alter the chord. Super or Shift do.
    return keycode == marker_code and state & ~(2 | 16) == (4 | 8)


class RawPrefix(C.Structure):
    # Only the prefix through detail is accessed; never copy valuators/text.
    _fields_ = Cookie._fields_[:6] + [('time', C.c_ulong), ('deviceid', C.c_int),
                                    ('sourceid', C.c_int), ('detail', C.c_int)]


class Mask(C.Structure):
    _fields_ = [('deviceid', C.c_int), ('mask_len', C.c_int),
                ('mask', C.POINTER(C.c_ubyte))]


def category(keysym):
    if keysym in (0xFFE1, 0xFFE2):
        return 'shift'
    if keysym in (0xFFE3, 0xFFE4, 0xFFE9, 0xFFEA, 0xFFEB, 0xFFEC):
        return 'modifier'
    if keysym in (0x1008FF2A, 0x1008FF2F, 0x1008FF10):
        return 'power'
    return 'ordinary'


def watch():
    x = C.CDLL('libX11.so.6')
    xi = C.CDLL('libXi.so.6')
    def bind(lib, name, result, args):
        function = getattr(lib, name)
        function.restype, function.argtypes = result, args
        return function
    ptr = C.c_void_p
    bind(x, 'XOpenDisplay', ptr, [C.c_char_p])
    bind(x, 'XDefaultRootWindow', C.c_ulong, [ptr])
    bind(x, 'XQueryExtension', C.c_int, [ptr, C.c_char_p] + [C.POINTER(C.c_int)] * 3)
    bind(x, 'XNextEvent', C.c_int, [ptr, C.POINTER(Event)])
    bind(x, 'XGetEventData', C.c_int, [ptr, C.POINTER(Cookie)])
    bind(x, 'XFreeEventData', None, [ptr, C.POINTER(Cookie)])
    bind(x, 'XkbKeycodeToKeysym', C.c_ulong, [ptr, C.c_ubyte, C.c_int, C.c_int])
    bind(x, 'XFlush', C.c_int, [ptr])
    bind(x, 'XCloseDisplay', C.c_int, [ptr])
    bind(x, 'XKeysymToKeycode', C.c_ubyte, [ptr, C.c_ulong])
    bind(x, 'XGrabKey', C.c_int, [ptr, C.c_int, C.c_uint, C.c_ulong, C.c_int, C.c_int, C.c_int])
    bind(x, 'XUngrabKey', C.c_int, [ptr, C.c_int, C.c_uint, C.c_ulong])
    bind(x, 'XSync', C.c_int, [ptr, C.c_int])
    bind(x, 'XSetErrorHandler', ptr, [ptr])
    bind(xi, 'XIQueryVersion', C.c_int, [ptr, C.POINTER(C.c_int), C.POINTER(C.c_int)])
    bind(xi, 'XISelectEvents', C.c_int, [ptr, C.c_ulong, C.POINTER(Mask), C.c_int])
    display = x.XOpenDisplay(None)
    if not display:
        return 1
    try:
        opcode, event_base, error_base = C.c_int(), C.c_int(), C.c_int()
        if not x.XQueryExtension(display, b'XInputExtension', C.byref(opcode),
                                 C.byref(event_base), C.byref(error_base)):
            return 1
        major, minor = C.c_int(2), C.c_int(0)
        if xi.XIQueryVersion(display, C.byref(major), C.byref(minor)):
            return 1
        bits = (C.c_ubyte * 2)(0, 1 << (13 - 8))  # XI_RawKeyPress only
        mask = Mask(1, 2, bits)  # XIAllMasterDevices: avoid slave duplicates
        if xi.XISelectEvents(display, x.XDefaultRootWindow(display), C.byref(mask), 1):
            return 1
        root = x.XDefaultRootWindow(display)
        marker_code = x.XKeysymToKeycode(display, ord('m'))
        errors = []
        handler_type = C.CFUNCTYPE(C.c_int, ptr, ptr)
        handler = handler_type(lambda *_: errors.append(True) or 0)
        previous = x.XSetErrorHandler(C.cast(handler, ptr))
        try:
            for locks in (0, 2, 16, 18):
                if marker_code:
                    x.XGrabKey(display, marker_code, 4 | 8 | locks, root, 0, 1, 1)
            x.XSync(display, 0)
            available = bool(marker_code and not errors)
            if not available:
                for locks in (0, 2, 16, 18):
                    if marker_code:
                        x.XUngrabKey(display, marker_code, 4 | 8 | locks, root)
                x.XSync(display, 0)
        finally:
            x.XSetErrorHandler(previous)
        x.XFlush(display)
        print(json.dumps({'ready': True, 'marker_shortcut': available}), flush=True)
        event = Event()
        while True:
            x.XNextEvent(display, C.byref(event))
            if event.type == 2:
                key_event = C.cast(C.byref(event), C.POINTER(KeyEvent)).contents
                if available and is_marker(key_event.keycode, key_event.state, marker_code):
                    print(json.dumps({'marker': True}), flush=True)
                continue
            cookie = event.cookie
            if (event.type != 35 or cookie.extension != opcode.value or
                    cookie.evtype != 13 or not x.XGetEventData(display, C.byref(cookie))):
                continue
            try:
                raw = C.cast(cookie.data, C.POINTER(RawPrefix)).contents
                key = x.XkbKeycodeToKeysym(display, raw.detail, 0, 0) if 0 <= raw.detail <= 255 else 0
                # Key identity is discarded here, before IPC or persistence.
                print(json.dumps({'category': category(key), 'monotonic': time.monotonic()}), flush=True)
            finally:
                x.XFreeEventData(display, C.byref(cookie))
    finally:
        x.XCloseDisplay(display)
