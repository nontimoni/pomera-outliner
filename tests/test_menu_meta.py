"""DM200's Meta/Menu tap must not interrupt IBus Meta+Space switching."""
import ctypes
import struct
import unittest

try:
    from PyQt5.QtCore import QEvent, Qt
    from PyQt5.QtGui import QKeyEvent
    from pomera.menu_key import BareMenuKey
    QT_AVAILABLE = True
except ImportError:
    QT_AVAILABLE = False


class FakeApp:
    def __init__(self):
        self.installed = []
        self.removed = []

    def platformName(self):
        return "xcb"

    def installNativeEventFilter(self, observer):
        self.installed.append(observer)

    def removeNativeEventFilter(self, observer):
        self.removed.append(observer)


@unittest.skipUnless(QT_AVAILABLE, "PyQt5 is required")
class BareMenuKeyTests(unittest.TestCase):
    def setUp(self):
        self.app = FakeApp()
        self.tracker = BareMenuKey(self.app, platform="linux", qt_platform="xcb")
        self.addCleanup(self.tracker.close)

    def raw(self, kind, code, timestamp):
        # Send the actual eight-byte Xcb prefix through the native filter.
        packet = ctypes.create_string_buffer(struct.pack("=BBHI", kind, code, 0, timestamp))
        result = self.tracker._observer.nativeEventFilter(
            b"xcb_generic_event_t", ctypes.addressof(packet))
        self.assertEqual(result, (False, 0))

    def event(self, kind, key=None, code=133, timestamp=0, modifiers=None, repeat=False):
        event = QKeyEvent(kind, Qt.Key_Meta if key is None else key,
                          Qt.NoModifier if modifiers is None else modifiers,
                          code, 0, 0, "", repeat)
        event.setTimestamp(timestamp)
        return event

    def press(self, **kwargs):
        return self.tracker.handle_key(self.event(QEvent.KeyPress, **kwargs))

    def release(self, **kwargs):
        return self.tracker.handle_key(self.event(QEvent.KeyRelease, **kwargs))

    def test_bare_tap_opens_on_release_once(self):
        self.raw(2, 133, 100)
        self.assertFalse(self.press(timestamp=100, modifiers=Qt.MetaModifier))
        self.raw(3, 133, 110)
        self.assertTrue(self.release(timestamp=110))
        self.assertFalse(self.release(timestamp=110))

    def test_async_ibus_consumed_space_does_not_open(self):
        # IBus has already consumed Space while Qt's Meta delivery is pending.
        for kind, code, timestamp in ((2, 133, 100), (2, 65, 101),
                                      (3, 65, 102), (3, 133, 103)):
            self.raw(kind, code, timestamp)
        self.assertFalse(self.press(timestamp=100))
        self.assertFalse(self.release(timestamp=103))

    def test_same_press_propagated_through_parent_widgets_is_still_one_tap(self):
        self.raw(2, 133, 100)
        for _ in range(4):
            self.assertFalse(self.press(timestamp=100, modifiers=Qt.MetaModifier))
        self.raw(3, 133, 110)
        self.assertTrue(self.release(timestamp=110))

    def test_subsequent_tap_is_matched_separately_from_ibus_chord(self):
        for kind, code, timestamp in ((2, 133, 100), (2, 65, 101),
                                      (3, 133, 103), (3, 65, 104),
                                      (2, 133, 200), (3, 133, 210)):
            self.raw(kind, code, timestamp)
        self.press(timestamp=100)
        self.assertFalse(self.release(timestamp=103))
        self.press(timestamp=200)
        self.assertTrue(self.release(timestamp=210))

    def test_ibus_forwarded_events_without_timestamps_keep_chord_boundaries(self):
        for kind, code, timestamp in ((2, 133, 100), (2, 65, 101),
                                      (3, 65, 102), (3, 133, 103),
                                      (2, 133, 200), (3, 133, 210)):
            self.raw(kind, code, timestamp)
        self.press()
        self.assertFalse(self.release())
        self.press()
        self.assertTrue(self.release())

    def test_xcb_requires_raw_press_and_release(self):
        self.press(timestamp=100)
        self.assertFalse(self.release(timestamp=110))
        self.raw(2, 133, 200)
        self.press(timestamp=200)
        self.assertFalse(self.release(timestamp=210))

    def test_focus_or_composition_cancel_discards_delayed_keys(self):
        self.raw(2, 133, 100)
        self.press(timestamp=100)
        self.tracker.cancel()
        self.raw(3, 133, 110)
        self.assertFalse(self.release(timestamp=110))
        self.assertFalse(self.press(timestamp=100))
        self.assertFalse(self.release(timestamp=110))

    def test_history_overflow_is_conservative(self):
        self.raw(2, 133, 100)
        self.press(timestamp=100)
        for index in range(300):
            self.raw(3, 65, 101 + index)
        self.raw(3, 133, 500)
        self.assertFalse(self.release(timestamp=500))

    def test_shift_meta_and_autorepeat_do_not_open(self):
        self.raw(2, 133, 100)
        self.press(timestamp=100, modifiers=Qt.ShiftModifier | Qt.MetaModifier)
        self.raw(3, 133, 110)
        self.assertFalse(self.release(timestamp=110))
        self.raw(2, 133, 200)
        self.press(timestamp=200)
        self.press(timestamp=201, repeat=True)
        self.raw(3, 133, 210)
        self.assertFalse(self.release(timestamp=210))

    def test_rejected_ctrl_meta_cannot_be_reused_by_timestamp_free_ibus_chord(self):
        for kind, code, timestamp in ((2, 37, 90), (2, 133, 100),
                                      (3, 133, 110), (3, 37, 120)):
            self.raw(kind, code, timestamp)
        self.press(timestamp=100, modifiers=Qt.ControlModifier | Qt.MetaModifier)
        self.assertFalse(self.release(timestamp=110, modifiers=Qt.ControlModifier))
        self._assert_next_timestamp_free_chord_is_ignored_then_tap_works()

    def test_rejected_repeat_cannot_be_reused_by_timestamp_free_ibus_chord(self):
        self.raw(2, 133, 50)
        self.press(timestamp=50)
        self.raw(3, 133, 99)
        self.raw(2, 133, 100)
        self.press(timestamp=100, repeat=True)
        self.raw(3, 133, 110)
        self.assertFalse(self.release(timestamp=110))
        self._assert_next_timestamp_free_chord_is_ignored_then_tap_works()

    def _assert_next_timestamp_free_chord_is_ignored_then_tap_works(self):
        for kind, code, timestamp in ((2, 133, 200), (2, 65, 201),
                                      (3, 65, 202), (3, 133, 203)):
            self.raw(kind, code, timestamp)
        self.press()
        self.assertFalse(self.release())
        self.raw(2, 133, 300)
        self.press()
        self.raw(3, 133, 310)
        self.assertTrue(self.release())

    def test_nonkeyboard_native_events_pass_through_without_affecting_tap(self):
        self.raw(2, 133, 100)
        self.press(timestamp=100)
        self.raw(6, 65, 105)  # MotionNotify is not a key.
        self.raw(3, 133, 110)
        self.assertTrue(self.release(timestamp=110))

    def test_linux_non_xcb_uses_qt_events_and_cancels_other_keys(self):
        tracker = BareMenuKey(self.app, platform="linux", qt_platform="wayland")
        self.addCleanup(tracker.close)
        for key in (Qt.Key_Meta, Qt.Key_Super_L, Qt.Key_Super_R):
            tracker.handle_key(self.event(QEvent.KeyPress, key=key))
            self.assertTrue(tracker.handle_key(self.event(QEvent.KeyRelease, key=key)))
        tracker.handle_key(self.event(QEvent.KeyPress))
        tracker.handle_key(self.event(QEvent.KeyPress, key=Qt.Key_Space, code=65))
        self.assertFalse(tracker.handle_key(self.event(QEvent.KeyRelease)))

    def test_macos_command_key_is_unaffected(self):
        app = FakeApp()
        tracker = BareMenuKey(app, platform="darwin", qt_platform="cocoa")
        self.addCleanup(tracker.close)
        self.assertFalse(tracker.handle_key(self.event(QEvent.KeyPress)))
        self.assertFalse(tracker.handle_key(self.event(QEvent.KeyRelease)))
        self.assertEqual(app.installed, [])

    def test_close_unregisters_once_and_disables_recognition(self):
        self.assertEqual(len(self.app.installed), 1)
        self.tracker.close()
        self.tracker.close()
        self.assertEqual(self.app.removed, self.app.installed)
        self.assertFalse(self.press())
        self.assertFalse(self.release())


if __name__ == "__main__":
    unittest.main()
