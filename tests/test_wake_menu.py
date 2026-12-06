"""Recorder controls must not start a host recorder during GUI tests."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PyQt5.QtCore import QEvent
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication
from pomera.app import MainWindow
from pomera.model import Outline
from pomera.storage import AtomicStore


class WakeMenuTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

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
