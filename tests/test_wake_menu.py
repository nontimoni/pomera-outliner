"""Recorder controls must not start a host recorder during GUI tests."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PyQt5.QtCore import QEvent, Qt
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QAction, QApplication, QDialog, QLineEdit
from pomera.app import MainWindow
from pomera.model import Outline
from pomera.storage import AtomicStore


class WakeMenuTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    @unittest.skipUnless(sys.platform.startswith('linux'), 'Linux suspend tracing')
    def test_trace_preparation_saves_and_launches_one_helper_then_refreshes_state(self):
        from pomera.power_study import set_active
        with tempfile.TemporaryDirectory() as root, \
             patch('pomera.wake_service.log_directory', return_value=Path(root)), \
             patch('pomera.wake_service.supported', return_value=True), \
             patch('pomera.wake_service.ensure_running', return_value=True):
            outline = Outline()
            store = AtomicStore(Path(root) / 'document.json')
            store.save(outline)
            window = MainWindow(outline, store)
            try:
                action = next(a for a in window.findChildren(QAction)
                              if a.text() == '休止中の記録を準備…')
                with patch.object(window, '_save_open_tabs', return_value=True) as save, \
                     patch.object(window, '_launch_linux_terminal', return_value=True) as launch:
                    action.trigger()
                    save.assert_called_once_with()
                    arguments, directory = launch.call_args.args
                    self.assertEqual(arguments[-3:], ['-m', 'pomera.suspend_trace', '--setup'])
                    self.assertTrue((Path(directory) / 'pomera/suspend_trace.py').is_file())
                    launch.reset_mock()
                    save.return_value = False
                    action.trigger()
                    launch.assert_not_called()
                    trial = next(a for a in window.findChildren(QAction)
                                 if a.text() == 'カーネル切替の準備と点検…')
                    trial.trigger()
                    launch.assert_not_called()
                    save.return_value = True
                    trial.trigger()
                    launch.assert_called_once_with(
                        ['--disable-server', '--window', '--execute', sys.executable,
                         '-u', '-m', 'pomera.kernel_trial_setup'], directory)
                    self.assertTrue((Path(directory) / 'pomera/kernel_trial_setup.py').is_file())
                self.assertFalse(window.power_study_action.isChecked())
                set_active(root, True)  # external setup process enabled the study
                window.command_menu.aboutToShow.emit()
                self.assertTrue(window.power_study_action.isChecked())
            finally:
                window.close()
                window.deleteLater()
                self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    @unittest.skipUnless(sys.platform.startswith('linux'), 'Linux diagnostic shortcut')
    def test_editor_routes_shortcut_to_marker_without_inserting_text(self):
        with tempfile.TemporaryDirectory() as root, \
             patch('pomera.wake_service.supported', return_value=True), \
             patch('pomera.wake_service.enabled', return_value=True), \
             patch('pomera.wake_service.ensure_running', return_value=True), \
             patch('pomera.wake_service.request_marker') as marker:
            outline = Outline()
            item = outline.selected_id
            outline.set_text(item, '本文の例')
            outline.set_note(item, 'ノートの例')
            store = AtomicStore(Path(root) / 'document.json')
            store.save(outline)
            window = MainWindow(outline, store)
            try:
                window.showFullScreen()
                window.activateWindow()
                self.app.processEvents()
                action = next(a for a in window.findChildren(QAction)
                              if a.text().startswith('復帰の症状を記録'))
                self.assertFalse(action.autoRepeat())
                for mode in ('vertical', 'horizontal'):
                    window.set_writing_mode(mode)
                    for field in ('text', 'note'):
                        with self.subTest(mode=mode, field=field):
                            window.view.begin_edit(item, field, cursor=1)
                            editor = (window.view.title_edit if field == 'text'
                                      else window.view.note_edit)
                            editor.setFocus()
                            self.app.processEvents()
                            marker.reset_mock()
                            QTest.keyClick(editor, Qt.Key_M, Qt.ControlModifier | Qt.AltModifier)
                            self.app.processEvents()
                            marker.assert_called_once_with()
                            self.assertEqual(outline.nodes[item].text, '本文の例')
                            self.assertEqual(outline.nodes[item].note, 'ノートの例')
                            self.assertTrue(editor.hasFocus())
                            self.assertTrue(window.wake_request_notice.isVisible())
                            self.assertTrue(window.wake_notice_timer.isActive())
                marker.reset_mock()
                dialog = QDialog(window)
                field = QLineEdit(dialog)
                dialog.setModal(True)
                dialog.show()
                dialog.activateWindow()
                field.setFocus()
                self.app.processEvents()
                QTest.keyClick(field, Qt.Key_M, Qt.ControlModifier | Qt.AltModifier)
                marker.assert_not_called()
                dialog.close()
                action.trigger()
                marker.assert_called_once_with()
                self.assertIn('依頼しました', window.wake_request_notice.text())
                window.wake_notice_timer.timeout.emit()
                self.assertFalse(window.wake_request_notice.isVisible())
                with patch('pomera.app.QMessageBox.warning') as warning:
                    marker.side_effect = OSError('test')
                    action.trigger()
                    warning.assert_called_once()
                    self.assertFalse(window.wake_request_notice.isVisible())
            finally:
                window.close()
                window.deleteLater()
                self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    @unittest.skipUnless(sys.platform.startswith('linux'), 'Linux battery study')
    def test_study_menu_starts_and_stops_across_editor_sessions(self):
        from pomera.power_study import session_id
        with tempfile.TemporaryDirectory() as root, \
             patch('pomera.wake_service.log_directory', return_value=Path(root)), \
             patch('pomera.wake_service.supported', return_value=True), \
             patch('pomera.wake_service.ensure_running', return_value=True):
            outline = Outline()
            store = AtomicStore(Path(root) / 'document.json')
            store.save(outline)
            for initial in (False, True):
                window = MainWindow(outline, store)
                try:
                    action = window.power_study_action
                    self.assertEqual(action.isChecked(), initial)
                    action.trigger()
                    self.assertEqual(bool(session_id(root)), not initial)
                finally:
                    window.close()
                    window.deleteLater()
                    self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    def test_automatic_start_toggle_and_marker_leave_manuscript_intact(self):
        with tempfile.TemporaryDirectory() as root, \
             patch('pomera.wake_service.supported', return_value=True), \
             patch('pomera.wake_service.enabled', return_value=True), \
             patch('pomera.wake_service.ensure_running', return_value=True) as start, \
             patch('pomera.wake_service.set_enabled') as setting, \
             patch('pomera.wake_service.request_marker') as marker:
            outline = Outline()
            outline.set_text(outline.selected_id, 'synthetic manuscript')
            store = AtomicStore(Path(root) / 'document.json')
            store.save(outline)
            window = MainWindow(outline, store)
            try:
                QTest.qWait(1200)
                start.assert_called_once_with()
                # Initial opening persists the editor's default appearance.
                before = store.path.read_bytes()
                window.wake_recording_action.setChecked(False)
                setting.assert_called_with(False)
                window.wake_recording_action.setChecked(True)
                setting.assert_called_with(True)
                self.assertEqual(start.call_count, 2)
                window.mark_wake_problem()
                marker.assert_called_once_with()
                self.assertFalse(window.dirty)
                self.assertEqual(store.path.read_bytes(), before)
            finally:
                window.close()
                window.deleteLater()
                self.app.sendPostedEvents(None, QEvent.DeferredDelete)


if __name__ == '__main__':
    unittest.main()
