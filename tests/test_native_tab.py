"""Pre-IME Xcb packet tests: Alt+Tab must never arrive as manuscript text."""
import ctypes
import struct
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PyQt5.QtCore import QEvent, Qt
from PyQt5.QtGui import QInputMethodEvent, QKeyEvent
from PyQt5.QtWidgets import QApplication, QDialog

from pomera.native_tab import NativeTabFilter, TabKeymap, load_keymap
from pomera.app import MainWindow
from pomera.model import Outline
from pomera.storage import AtomicStore


class NativeTabTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        directory = Path(self.temp.name)
        for name in ('A', 'B', 'C'):
            outline = Outline()
            outline.set_text(outline.selected_id, name)
            store = AtomicStore(directory / (name + '.json'))
            store.save(outline)
            if name == 'A':
                self.window = MainWindow(outline, store)
                self.window.show()
                self.window.activateWindow()
            else:
                self.window.open_path(store.path)
        self.app.processEvents()
        self.controller = self.window.recent_tab_controller
        self.native = NativeTabFilter(self.controller, TabKeymap(23, frozenset((64, 108)), 8, 18))
        self.controller.native = self.native
        self.clock = 100

    def tearDown(self):
        self.window.close()
        self.window.deleteLater()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)
        self.temp.cleanup()

    def raw(self, kind, code=23, state=8, timestamp=None, target=None):
        self.clock += 10
        packet = struct.pack('=BBHIIIIhhhhHBB', kind, code, 0,
                             self.clock if timestamp is None else timestamp, 0,
                             int(self.window.winId()) if target is None else target,
                             0, 0, 0, 0, 0, state, 1, 0)
        buffer = ctypes.create_string_buffer(packet)
        return self.native.nativeEventFilter(b'xcb_generic_event_t', ctypes.addressof(buffer))[0]

    def drain(self):
        self.app.processEvents()

    def test_native_interception_prevents_ime_tab_commit_in_both_modes(self):
        for mode in ('vertical', 'horizontal'):
            for index in range(3):
                self.window.tabs.setCurrentIndex(index)
                self.window.set_writing_mode(mode)
            before = [tab.outline.to_dict() for tab in self.window._tab_states]
            self.assertFalse(self.raw(2, 64, 0))
            consumed = self.raw(2)
            if not consumed:
                # Reproduce the reported downstream failure: IME commits a
                # tab without a Qt Key_Tab event, bypassing QAction shortcuts.
                commit = QInputMethodEvent()
                commit.setCommitString('\t')
                self.app.sendEvent(self.window.view.title_edit, commit)
            self.assertTrue(consumed)
            self.assertTrue(self.raw(3))
            self.assertFalse(self.raw(3, 64))
            self.drain()
            self.assertEqual(self.window._active_index, 1)
            self.assertIsNone(self.controller.order)
            self.assertEqual([tab.outline.to_dict() for tab in self.window._tab_states], before)

    def test_native_held_cycle_and_fast_release_keep_mru_order(self):
        self.window.tabs.setCurrentIndex(0)
        original = list(self.window._recent_tabs)
        self.raw(2, 64, 0)
        for expected in (2, 1, 0, 2):
            self.assertTrue(self.raw(2));self.assertTrue(self.raw(3))
            self.drain()
            self.assertEqual(self.window._active_index, expected)
            self.assertEqual(self.window._recent_tabs, original)
        self.raw(3, 64);self.drain()
        # A complete new chord must also work without intermediate Qt events.
        self.raw(2, 64, 0);self.raw(2);self.raw(3);self.raw(3, 64)
        self.drain()
        self.assertEqual(self.window._active_index, 0)
        self.assertIsNone(self.controller.order)

    def test_native_repeat_and_alt_released_before_tab_do_not_edit(self):
        before = [tab.outline.to_dict() for tab in self.window._tab_states]
        self.raw(2);self.drain()
        for _ in range(3):
            self.assertTrue(self.raw(2))  # Detectable auto-repeat.
        self.assertTrue(self.raw(3, timestamp=1000))
        self.assertTrue(self.raw(2, timestamp=1000))  # Legacy auto-repeat.
        self.drain()
        self.assertEqual(self.window._active_index, 1)
        self.raw(3, 64);self.drain()
        self.assertTrue(self.raw(3, state=0))
        self.assertIsNone(self.controller.order)
        self.assertEqual([tab.outline.to_dict() for tab in self.window._tab_states], before)

    def test_locks_are_ignored_other_shortcuts_and_other_windows_are_untouched(self):
        for state in (0, 4, 8 | 4, 8 | 1, 8 | 64, 8 | 128):
            self.assertFalse(self.raw(2, state=state))
        self.assertFalse(self.raw(2, code=56))  # Alt+B.
        self.assertFalse(self.raw(2, target=0))
        self.assertTrue(self.raw(2, state=8 | 18))
        self.assertTrue(self.raw(3, state=8 | 18))
        self.raw(3, 64);self.drain()
        self.assertEqual(self.window._active_index, 1)

    def test_delayed_qt_alt_events_do_not_finish_native_cycle(self):
        self.raw(2, 64, 0);self.raw(2);self.raw(3);self.drain()
        self.app.sendEvent(self.window.view.title_edit,
                           QKeyEvent(QEvent.KeyPress, Qt.Key_Alt, Qt.AltModifier))
        self.assertIsNotNone(self.controller.order)
        self.raw(2);self.raw(3);self.drain()
        self.assertEqual(self.window._active_index, 0)
        self.raw(3, 64);self.drain()
        self.assertIsNone(self.controller.order)

    def test_modal_and_deactivation_clear_held_state(self):
        self.raw(2)
        dialog = QDialog(self.window);dialog.setModal(True)
        try:
            dialog.show();self.drain()
            self.assertFalse(self.raw(2))
            self.assertEqual(self.window._active_index, 1)
        finally:
            dialog.close();dialog.deleteLater()
        self.window.activateWindow();self.drain()
        self.raw(2)
        self.app.sendEvent(self.window, QEvent(QEvent.WindowDeactivate))
        self.drain()
        self.assertEqual(self.window._active_index, 2)
        self.assertFalse(self.native.down)
        self.assertIsNone(self.controller.order)

    def test_resume_clears_held_native_keys(self):
        self.raw(2)
        self.window._resume_after_system_sleep();self.drain()
        self.assertEqual(self.window._active_index, 1)
        self.assertFalse(self.native.down)
        self.raw(2);self.raw(3);self.raw(3, 64);self.drain()
        self.assertEqual(self.window._active_index, 2)

    def test_keymap_unavailable_falls_back_without_crashing(self):
        with patch('pomera.native_tab.C.CDLL', side_effect=OSError('no X11')):
            self.assertIsNone(load_keymap())

    def test_native_save_failure_preserves_content_and_selection(self):
        w = self.window
        w.outline.set_text(w.outline.selected_id, 'Unsaved C')
        w.view.rebuild();w.changed()
        with patch.object(w.store, 'save', side_effect=OSError('full')), \
                patch('pomera.app.QMessageBox.critical'):
            self.raw(2);self.raw(3);self.raw(3, 64);self.drain()
        self.assertEqual(w._active_index, 2)
        self.assertTrue(w.dirty)
        self.assertEqual(w.view.title_edit.text(), 'Unsaved C')
        self.assertIsNone(self.controller.order)
        self.assertTrue(w.save())

    def test_qt_fallback_without_x11_keeps_working(self):
        self.controller.native = None
        editor = self.window.view.title_edit
        self.app.sendEvent(editor, QKeyEvent(QEvent.KeyPress, Qt.Key_Tab, Qt.AltModifier))
        self.app.sendEvent(self.window.view.title_edit,
                           QKeyEvent(QEvent.KeyRelease, Qt.Key_Alt, Qt.NoModifier))
        self.assertEqual(self.window._active_index, 1)
        self.assertIsNone(self.controller.order)

    def test_fast_following_input_is_committed_to_selected_tab(self):
        self.assertTrue(self.raw(2))
        self.assertTrue(self.raw(3))
        self.raw(3, 64)
        # No event-loop wait between the shortcut and the next IME commit.
        commit = QInputMethodEvent()
        commit.setCommitString('次')
        self.app.sendEvent(self.window.view.title_edit, commit)
        a, b, c = self.window._tab_states
        self.assertIn('次', b.outline.nodes[b.outline.selected_id].text)
        self.assertEqual(c.outline.nodes[c.outline.selected_id].text, 'C')

    def test_short_or_non_key_packets_are_ignored(self):
        self.assertFalse(self.native.handle_packet(b''))
        self.assertFalse(self.native.handle_packet(bytes(32)))
        buffer = ctypes.create_string_buffer(bytes([35]))
        result = self.native.nativeEventFilter(b'xcb_generic_event_t', ctypes.addressof(buffer))
        self.assertEqual(result, (False, 0))

    def test_native_alt_release_does_not_activate_the_menu(self):
        self.raw(2, 64, 0);self.raw(2);self.raw(3);self.raw(3, 64)
        self.assertIsNone(self.controller.order)
        release = QKeyEvent(QEvent.KeyRelease, Qt.Key_Alt, Qt.NoModifier)
        self.assertTrue(self.controller.eventFilter(self.window.view.title_edit, release))
        # A subsequent bare Alt tap retains normal Qt menu handling.
        self.raw(2, 64, 0);self.raw(3, 64)
        self.assertFalse(self.controller.eventFilter(self.window.view.title_edit, release))

    def test_native_cycle_shows_strip_until_physical_alt_release(self):
        self.raw(2, 64, 0)
        for expected in (1, 0, 2):
            self.raw(2);self.raw(3)
            self.assertTrue(self.window.tab_strip.isVisible())
            self.assertEqual(self.window.tabs.currentIndex(), expected)
        self.raw(3, 64)
        self.assertFalse(self.window.tab_strip.isVisible())
        self.assertFalse(self.window.tab_peek.active)
