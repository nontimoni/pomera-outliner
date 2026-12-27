"""Alt+Tab cycles frozen history until release, then commits the chosen tab."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PyQt5.QtCore import QEvent, Qt, QSettings
from PyQt5.QtGui import QInputMethodEvent, QKeyEvent
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QDialog
from pomera.app import MainWindow
from pomera.model import Outline
from pomera.storage import AtomicStore
from pomera.session import WorkspaceSession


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

    def hold_alt(self):
        self.app.sendEvent(self.window.view.title_edit,
                           QKeyEvent(QEvent.KeyPress, Qt.Key_Alt, Qt.AltModifier))

    def held_tab(self):
        self.app.sendEvent(self.window.view.title_edit,
                           QKeyEvent(QEvent.KeyPress, Qt.Key_Tab, Qt.AltModifier))
        self.app.sendEvent(self.window.view.title_edit,
                           QKeyEvent(QEvent.KeyRelease, Qt.Key_Tab, Qt.AltModifier))

    def release_alt(self):
        self.app.sendEvent(self.window.view.title_edit,
                           QKeyEvent(QEvent.KeyRelease, Qt.Key_Alt, Qt.NoModifier))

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
        self.app.sendEvent(w.view.title_edit, QKeyEvent(
            QEvent.KeyPress, Qt.Key_Tab, Qt.AltModifier, '', True))
        self.assertEqual(w._active_index, 1)

    def test_held_alt_walks_all_recent_tabs_and_release_promotes_only_choice(self):
        self.open_three()
        w = self.window
        w.tabs.setCurrentIndex(0)  # MRU is A, C, B; strip order is A, B, C.
        a, b, c = w._tab_states
        original = [id(tab) for tab in w._recent_tabs]
        documents = [tab.outline.to_dict() for tab in w._tab_states]
        self.hold_alt()
        for expected in (2, 1, 0, 2, 1):
            self.held_tab()
            self.assertEqual(w._active_index, expected)
            self.assertEqual([id(tab) for tab in w._recent_tabs], original)
        self.release_alt()
        self.assertEqual([id(tab) for tab in w._recent_tabs], [id(b), id(a), id(c)])
        self.assertIsNone(w.recent_tab_controller.order)
        self.key()
        self.assertEqual(w._active_index, 0)
        self.key()
        self.assertEqual(w._active_index, 1)
        self.assertEqual([tab.outline.to_dict() for tab in w._tab_states], documents)

    def test_repeat_during_cycle_does_not_step_and_alt_first_release_does_not_edit(self):
        self.open_three()
        w = self.window
        before = [tab.outline.to_dict() for tab in w._tab_states]
        self.hold_alt();self.held_tab()
        self.assertEqual(w._active_index, 1)
        for kind in (QEvent.KeyRelease, QEvent.KeyPress):
            self.app.sendEvent(w.view.title_edit, QKeyEvent(kind, Qt.Key_Tab, Qt.AltModifier, '', True))
        self.assertEqual(w._active_index, 1)
        self.release_alt()
        self.app.sendEvent(w.view.title_edit, QKeyEvent(QEvent.KeyRelease, Qt.Key_Tab, Qt.NoModifier))
        self.assertEqual([tab.outline.to_dict() for tab in w._tab_states], before)
        self.assertIsNone(w.recent_tab_controller.order)

    def test_deactivation_resume_and_external_selection_end_cycle(self):
        self.open_three()
        w = self.window
        self.hold_alt();self.held_tab()
        self.assertEqual(w._active_index, 1)
        self.app.sendEvent(w, QEvent(QEvent.WindowDeactivate))
        self.assertIsNone(w.recent_tab_controller.order)
        self.key()
        self.assertEqual(w._active_index, 2)
        self.hold_alt();self.held_tab()
        w._resume_after_system_sleep()
        self.assertIsNone(w.recent_tab_controller.order)
        w.tabs.setCurrentIndex(0)
        self.hold_alt();self.held_tab()
        w.tabs.setCurrentIndex(2)
        self.assertIsNone(w.recent_tab_controller.order)
        self.key()
        self.assertEqual(w._active_index, 0)

    def test_failed_step_commits_last_successfully_displayed_tab(self):
        self.open_three()
        w = self.window
        w.tabs.setCurrentIndex(0)
        self.hold_alt();self.held_tab()
        self.assertEqual(w._active_index, 2)
        w.outline.set_text(w.outline.selected_id, 'Unsaved C');w.view.rebuild();w.changed()
        with patch.object(w.store, 'save', side_effect=OSError('full')):
            self.held_tab()
        self.assertEqual(w._active_index, 2)
        self.assertTrue(w.dirty)
        self.assertIsNone(w.recent_tab_controller.order)
        self.release_alt()
        self.assertTrue(w.save())
        self.key()
        self.assertEqual(w._active_index, 0)

    def test_closing_a_tab_mid_cycle_discards_snapshot(self):
        self.open_three()
        w = self.window
        w.tabs.setCurrentIndex(0)
        self.hold_alt();self.held_tab()
        self.assertTrue(w.close_tab(w._active_index))
        self.assertIsNone(w.recent_tab_controller.order)
        self.release_alt()
        self.key()
        self.assertEqual(w.store.path.name, 'A.json')

    def test_modal_ends_cycle_and_does_not_switch_the_background_tabs(self):
        self.open_three()
        w = self.window
        self.hold_alt();self.held_tab()
        dialog = QDialog(w)
        dialog.setModal(True)
        try:
            dialog.show();self.app.processEvents()
            self.assertIsNone(w.recent_tab_controller.order)
            QTest.keyClick(dialog, Qt.Key_Tab, Qt.AltModifier)
            self.assertEqual(w._active_index, 1)
        finally:
            dialog.close();dialog.deleteLater()
        w.activateWindow();self.app.processEvents()
        self.key()
        self.assertEqual(w._active_index, 2)

    def test_input_method_commit_during_step_does_not_reorder_history(self):
        self.open_three()
        w = self.window
        original = [id(tab) for tab in w._recent_tabs]
        def commit_input():
            event = QInputMethodEvent()
            event.setCommitString('確定')
            self.app.sendEvent(w.view.title_edit, event)
            return True
        self.hold_alt()
        with patch.object(w, '_finish_input_for_file_action', side_effect=commit_input):
            self.held_tab()
        self.assertEqual(w._active_index, 1)
        self.assertIn('確定', w._tab_states[2].outline.nodes[w._tab_states[2].outline.selected_id].text)
        self.assertEqual([id(tab) for tab in w._recent_tabs], original)
        self.held_tab()
        self.assertEqual(w._active_index, 0)
        self.release_alt()
        self.key()
        self.assertEqual(w._active_index, 2)

    def test_ctrl_tab_toggles_previous_and_f3_selection_updates_recent(self):
        self.open_three()
        w = self.window
        w.tabs.setCurrentIndex(0)
        for expected in (2, 0, 2):
            self.key(Qt.ControlModifier)
            self.assertEqual(w._active_index, expected)
        self.app.sendEvent(w.view.title_edit, QKeyEvent(
            QEvent.KeyPress, Qt.Key_Tab, Qt.ControlModifier, '', True))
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
        self.restart()
        self.key()
        self.assertEqual(self.window.store.path.name, 'A.json')

    def test_no_previous_tab_is_a_noop(self):
        before = self.window.outline.to_dict()
        self.key()
        self.assertEqual(self.window._active_index, 0)
        self.assertEqual(self.window.outline.to_dict(), before)

    def restart(self, *, clear_history=False, history=None):
        self.window.close()
        self.window.deleteLater()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)
        settings = QSettings(str(self.directory / 'pomera-settings.ini'), QSettings.IniFormat)
        if clear_history:
            settings.remove('tabs/recent_paths')
        elif history is not None:
            settings.setValue('tabs/recent_paths', history)
        settings.sync()
        workspace = WorkspaceSession.restore(self.directory)
        index = workspace.active_index
        session = workspace.sessions[index]
        self.window = MainWindow(workspace.outlines[index], session.store,
                                 session=session, workspace=workspace)
        self.window.show();self.window.activateWindow();self.app.processEvents()

    def test_restored_tabs_without_saved_history_are_all_reachable(self):
        self.open_three()
        self.window.tabs.setCurrentIndex(0)
        self.restart(clear_history=True)
        w = self.window
        before = [tab.outline.to_dict() for tab in w._tab_states]
        self.hold_alt()
        for expected in (2, 1, 0):
            self.held_tab()
            self.assertEqual(w._active_index, expected)
        self.release_alt()
        self.assertEqual([tab.outline.to_dict() for tab in w._tab_states], before)

    def test_new_tab_after_restart_does_not_exclude_the_restored_tabs(self):
        self.open_three()
        self.restart(clear_history=True)
        self.window.new_document()
        self.assertEqual(self.window._active_index, 3)
        self.hold_alt()
        for expected in (2, 1, 0, 3):
            self.held_tab()
            self.assertEqual(self.window._active_index, expected)
        self.release_alt()

    def test_recent_order_survives_restart_and_only_final_selection_is_saved(self):
        self.open_three()
        for index in (0, 2, 1):
            self.window.tabs.setCurrentIndex(index)
        self.restart()
        self.key()
        self.assertEqual(self.window._active_index, 2)
        self.key()
        self.assertEqual(self.window._active_index, 1)
        before = self.window.settings.value('tabs/recent_paths')
        self.hold_alt();self.held_tab();self.held_tab()
        self.assertEqual(self.window._active_index, 0)
        self.assertEqual(self.window.settings.value('tabs/recent_paths'), before)
        self.release_alt()
        self.restart()
        self.key()
        self.assertEqual(self.window._active_index, 1)

    def test_partial_duplicate_or_stale_saved_history_is_completed(self):
        self.open_three()
        self.restart(history=[str(self.directory / 'missing.json'),
                              str(self.directory / 'A.json'), str(self.directory / 'A.json')])
        self.assertEqual([tab.store.path.name for tab in self.window._recent_tabs],
                         ['C.json', 'A.json', 'B.json'])
        self.assertTrue(self.window.switch_recent_tab())
        self.assertEqual(self.window._active_index, 0)

    def test_native_alt_tab_reaches_restored_lazy_tabs(self):
        import struct
        from pomera.native_tab import NativeTabFilter, TabKeymap
        self.open_three()
        self.restart(clear_history=True)
        w = self.window
        native = NativeTabFilter(w.recent_tab_controller, TabKeymap(23, frozenset((64,)), 8, 18))
        w.recent_tab_controller.native = native
        def key(kind, code, stamp):
            return native.handle_packet(struct.pack('=BBHIIIIhhhhHBB', kind, code, 0,
                stamp, 0, int(w.winId()), 0, 0, 0, 0, 0, 8, 1, 0))
        for stamp, expected in ((100, 1), (200, 0), (300, 2)):
            self.assertTrue(key(2, 23, stamp))
            self.assertTrue(key(3, 23, stamp + 1))
            self.assertEqual(w._active_index, expected)
        self.assertFalse(key(3, 64, 400))
        self.assertIsNone(w.recent_tab_controller.order)

    def test_held_alt_reveals_strip_and_release_hides_it_without_relayout(self):
        self.open_three()
        w = self.window
        before = [tab.outline.to_dict() for tab in w._tab_states]
        geometry = w.stack.geometry()
        self.hold_alt()
        self.assertFalse(w.tab_strip.isVisible())
        for expected in (1, 0, 2):
            self.held_tab()
            self.app.processEvents()
            self.assertTrue(w.tab_strip.isVisible())
            self.assertFalse(w.tab_peek.active)
            self.assertEqual(w.tabs.currentIndex(), expected)
            self.assertEqual(w.tab_strip.y(), 0)
            self.assertEqual(w.stack.geometry(), geometry)
            self.assertIs(self.app.focusWidget(), w.view.title_edit)
        self.release_alt()
        self.assertFalse(w.tab_strip.isVisible())
        self.assertEqual(w.stack.geometry(), geometry)
        self.assertEqual([tab.outline.to_dict() for tab in w._tab_states], before)

    def test_f3_opened_strip_survives_alt_release(self):
        self.open_three()
        w = self.window
        QTest.keyClick(w.view.title_edit, Qt.Key_F3)
        self.hold_alt();self.held_tab();self.release_alt()
        self.assertTrue(w.tab_strip.isVisible())
        self.assertTrue(w.tab_peek.active)
        QTest.keyClick(w.view.title_edit, Qt.Key_F3)
        self.assertFalse(w.tab_strip.isVisible())
        self.assertFalse(w.tab_peek.active)

    def test_temporary_strip_closes_on_failed_switch_deactivation_and_resume(self):
        self.open_three()
        w = self.window
        w.outline.set_text(w.outline.selected_id, 'Unsaved');w.view.rebuild();w.changed()
        with patch.object(w.store, 'save', side_effect=OSError('full')):
            self.hold_alt();self.held_tab()
        self.assertFalse(w.tab_strip.isVisible())
        self.release_alt()
        self.assertTrue(w.save())
        self.hold_alt();self.held_tab()
        self.assertTrue(w.tab_strip.isVisible())
        self.app.sendEvent(w, QEvent(QEvent.WindowDeactivate))
        self.assertFalse(w.tab_strip.isVisible())
        self.hold_alt();self.held_tab()
        w._resume_after_system_sleep()
        self.assertFalse(w.tab_strip.isVisible())

    def test_ime_commit_for_alt_switch_does_not_hide_transient_strip_early(self):
        self.open_three()
        w = self.window
        def commit_input():
            event = QInputMethodEvent()
            event.setCommitString('確定')
            self.app.sendEvent(w.view.title_edit, event)
            return True
        self.hold_alt()
        with patch.object(w, '_finish_input_for_file_action', side_effect=commit_input):
            self.held_tab()
        self.assertTrue(w.tab_strip.isVisible())
        self.release_alt()
        self.assertFalse(w.tab_strip.isVisible())


if __name__ == '__main__':
    unittest.main()
