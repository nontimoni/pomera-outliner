import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PyQt5.QtCore import QProcess
from PyQt5.QtWidgets import QApplication, QWidget

from pomera.ime_theme_ui import CandidateThemeController


class CandidateThemeUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.state = Path(self.temp.name) / 'state.json'
        self.state.write_text('{}')
        self.backend = patch('pomera.ime_theme_ui.CandidateTheme', return_value=SimpleNamespace(state=self.state))
        self.backend.start()
        self.window = QWidget()
        self.window.view = SimpleNamespace(composing=False)
        self.window.update_status = Mock()
        self.controller = CandidateThemeController(self.window)
        self.process = Mock()
        self.process.state.return_value = QProcess.NotRunning
        self.process.readAllStandardOutput.return_value = b''
        self.controller.process = self.process

    def tearDown(self):
        self.controller.close()
        self.backend.stop()
        self.window.deleteLater()
        self.app.processEvents()
        self.temp.cleanup()

    def test_rapid_changes_coalesce_and_composition_defers_switch(self):
        self.controller.request('dark')
        self.controller.request('green')
        self.window.view.composing = True
        self.controller.start()
        self.process.start.assert_not_called()
        self.window.view.composing = False
        self.controller.start()
        self.assertEqual(self.process.start.call_args.args[1][-2:], ['--sync', 'green'])

    def test_returning_to_previous_color_during_inflight_switch_is_not_lost(self):
        self.controller.last = 'black'
        self.controller.request('green')
        self.controller.start()
        self.process.state.return_value = QProcess.Running
        self.controller.request('black')
        self.process.state.return_value = QProcess.NotRunning
        self.controller.finished(0, QProcess.NormalExit)
        self.controller.start()
        self.assertEqual(self.process.start.call_args.args[1][-1], 'black')

    def test_disabled_and_unchanged_colors_do_not_start_helpers(self):
        self.controller.last = 'black'
        self.controller.request('black')
        self.assertIsNone(self.controller.pending)
        self.state.unlink()
        self.controller.request('green')
        self.controller.start()
        self.process.start.assert_not_called()

    def test_failure_is_reported_without_dialog_or_retry_loop(self):
        self.controller.request('green')
        self.controller.start()
        self.process.readAllStandardOutput.return_value = '元の配色に戻してください'.encode()
        self.controller.finished(1, QProcess.NormalExit)
        self.assertIn('元の配色', self.window.notice)
        self.window.update_status.assert_called_once()
        self.assertIsNone(self.controller.pending)
