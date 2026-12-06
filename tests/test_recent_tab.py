"""Alt+Tab returns to the last visited live tab, independently of strip order."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PyQt5.QtCore import QEvent, Qt
from PyQt5.QtGui import QKeyEvent
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication
from pomera.app import MainWindow
from pomera.model import Outline
from pomera.storage import AtomicStore


class RecentTabTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name)
        outline = Outline()
        outline.set_text(outline.selected_id, 'A')
        store = AtomicStore(self.directory / 'A.json')
        store.save(outline)
        self.window = MainWindow(outline, store)
        self.window.show()
        self.window.activateWindow()
        self.app.processEvents()
        self.errors = patch('pomera.app.QMessageBox.critical').start()

    def tearDown(self):
        self.window.close()
        self.window.deleteLater()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)
        patch.stopall()
        self.temp.cleanup()

    def open_three(self):
        for name in ('B', 'C'):
            document = Outline()
            document.set_text(document.selected_id, name)
            path = self.directory / (name + '.json')
            AtomicStore(path).save(document)
            self.assertTrue(self.window.open_path(path))

    def key(self, modifiers=Qt.AltModifier):
        QTest.keyClick(self.window.view.title_edit, Qt.Key_Tab, modifiers)

    def test_last_visited_not_adjacent_and_repeated_alt_tab_toggles(self):
        self.open_three()
        w = self.window
        w.tabs.setCurrentIndex(0)
        w.tabs.setCurrentIndex(2)
        w.tabs.setCurrentIndex(1)
        before = [state.outline.to_dict() for state in w._tab_states]
        for expected in (2, 1, 2, 1):
            self.key()
            self.assertEqual(w._active_index, expected)
        self.assertEqual([state.outline.to_dict() for state in w._tab_states], before)
        QTest.keyPress(w.view.title_edit, Qt.Key_Alt)
        for expected in (2, 1):
            self.key()
            self.assertEqual(w._active_index, expected)
        QTest.keyRelease(w.view.title_edit, Qt.Key_Alt)
        self.app.sendEvent(w.view.title_edit, QKeyEvent(
            QEvent.KeyPress, Qt.Key_Tab, Qt.AltModifier, '', True))
        self.assertEqual(w._active_index, 1)

    def test_ctrl_tab_keeps_order_and_f3_selection_updates_recent(self):
        self.open_three()
        w = self.window
        w.tabs.setCurrentIndex(0)
        self.key(Qt.ControlModifier)
        self.assertEqual(w._active_index, 1)
        self.key(Qt.ControlModifier)
        self.assertEqual(w._active_index, 2)
        self.key(Qt.ControlModifier | Qt.ShiftModifier)
        self.assertEqual(w._active_index, 1)
        self.key()
        self.assertEqual(w._active_index, 2)
        QTest.keyClick(w.view.title_edit, Qt.Key_F3)
        QTest.keyClick(w.view.title_edit, Qt.Key_Left)
        self.assertEqual(w._active_index, 1)
        self.key()
        self.assertEqual(w._active_index, 2)
        self.assertTrue(w.tab_peek.active)

    def test_closed_tabs_are_removed_and_shifted_indices_do_not_change_target(self):
        self.open_three()
        w = self.window
        w.tabs.setCurrentIndex(0)
        w.tabs.setCurrentIndex(2)
        w.tabs.setCurrentIndex(1)
        a, b, c = w._tab_states
        self.assertTrue(w.close_tab(0))
        self.assertIs(w._tab_states[w._active_index], b)
        self.key()
        self.assertIs(w._tab_states[w._active_index], c)
        self.assertFalse(any(tab is a for tab in w._recent_tabs))
        self.assertTrue(w.close_tab(w._active_index))
        self.key()
        self.assertEqual(len(w._tab_states), 1)
        self.assertIs(w._tab_states[0], b)
        self.assertEqual(len(w._recent_tabs), 1)

    def test_failed_save_or_activation_keeps_recent_target(self):
        self.open_three()
        w = self.window
        w.tabs.setCurrentIndex(0)
        w.tabs.setCurrentIndex(2)
        w.outline.set_text(w.outline.selected_id, 'Unsaved C')
        w.view.rebuild();w.changed()
        before = list(w._recent_tabs)
        with patch.object(w.store, 'save', side_effect=OSError('full')):
            self.key()
        self.assertEqual(w._active_index, 2)
        self.assertEqual([id(t) for t in w._recent_tabs], [id(t) for t in before])
        self.assertTrue(w.dirty)
        self.assertTrue(w.save())
        with patch.object(w.workspace, 'activate', side_effect=OSError('manifest failed')):
            self.key()
        self.assertEqual(w._active_index, 2)
        self.assertEqual([id(t) for t in w._recent_tabs], [id(t) for t in before])
        self.key()
        self.assertEqual(w._active_index, 0)

    def test_open_same_tab_and_named_save_keep_previous_tab_identity(self):
        self.open_three()
        w = self.window
        w.open_path(self.directory / 'A.json')
        w.open_path(self.directory / 'A.json')
        self.key()
        self.assertEqual(w.store.path.name, 'C.json')
        target = self.directory / 'C-renamed.json'
        with patch('pomera.app.QFileDialog.getSaveFileName', return_value=(str(target), '')):
            self.assertTrue(w._save_named(start_fresh=False))
        self.key()
        self.assertEqual(w.store.path.name, 'A.json')
        self.key()
        self.assertEqual(w.store.path, target)

    def test_no_previous_tab_is_a_noop(self):
        before = self.window.outline.to_dict()
        self.key()
        self.assertEqual(self.window._active_index, 0)
        self.assertEqual(self.window.outline.to_dict(), before)


if __name__ == '__main__':
    unittest.main()
