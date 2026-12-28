"""Leaving the DM200 open must not change brightness, including after upgrades."""
from contextlib import ExitStack
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, call, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5.QtCore import QSettings, Qt, QTimer
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication

from pomera.app import MainWindow
from pomera.model import Outline
from pomera.power import IdleSleepController
from pomera.storage import AtomicStore


class OpenDisplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def open_window(self, *, legacy=None, minutes=0):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        settings = QSettings(str(root / "pomera-settings.ini"), QSettings.IniFormat)
        if legacy is not None:
            settings.setValue("power/idle_dim", legacy)
        settings.setValue(IdleSleepController.SETTING, str(minutes))
        settings.sync()
        self.backend = Mock(supported=True)
        self.display = Mock()
        stack.enter_context(patch("pomera.power.SystemSleepBackend", return_value=self.backend))
        stack.enter_context(patch("pomera.brightness.BrightnessController", return_value=self.display))
        stack.enter_context(patch("pomera.wake_service.supported", return_value=True))
        stack.enter_context(patch("pomera.wake_service.enabled", return_value=False))
        stack.enter_context(patch("pomera.wake_service.log_directory", return_value=root / "logs"))
        stack.enter_context(patch("pomera.wake_retry.UploadRetry"))
        stack.enter_context(patch("pomera.app.MainWindow.start_wake_recording"))
        window = MainWindow(Outline(), AtomicStore(root / "test.json"))
        stack.callback(window.close)
        window.show()
        window.activateWindow()
        self.app.processEvents()
        self.sleep = window.sleep_controller
        self.now = 100.
        self.sleep.clock = lambda: self.now
        self.sleep.record_activity()
        self.display.reset_mock()
        return window

    def test_fresh_install_has_no_active_idle_timer_or_brightness_change(self):
        window = self.open_window()
        self.assertFalse(any(timer.isActive() for timer in self.sleep.findChildren(QTimer)))
        self.now += 3600
        self.sleep.poll()
        QTest.keyClick(window.view.title_edit, Qt.Key_A)
        self.assertEqual(window.view.title_edit.text(), "a")
        self.assertFalse(any(timer.isActive() for timer in self.sleep.findChildren(QTimer)))
        self.assertEqual(self.display.method_calls, [])
        self.backend.request_suspend.assert_not_called()

    def test_old_enabled_setting_does_not_dim_or_override_manual_adjustment(self):
        window = self.open_window(legacy=True)
        self.assertFalse(any(timer.isActive() for timer in self.sleep.findChildren(QTimer)))
        self.now += 60
        self.sleep.poll()
        window.brightness_actions[1].trigger()
        self.now += 600
        self.sleep.poll()
        QTest.keyClick(window.view.title_edit, Qt.Key_B)
        self.assertEqual(window.view.title_edit.text(), "b")
        self.assertEqual(self.display.method_calls, [call.change(-5)])
        self.backend.request_suspend.assert_not_called()

    def test_configured_sleep_still_runs_at_its_deadline_without_dimming(self):
        self.open_window(legacy=True, minutes=2)
        self.assertEqual(self.sleep.minutes, 2)
        self.assertEqual([t for t in self.sleep.findChildren(QTimer) if t.isActive()],
                         [self.sleep.timer])
        self.now += 60
        self.sleep.poll()
        self.backend.request_suspend.assert_not_called()
        self.now += 60
        self.sleep.poll()
        self.backend.request_suspend.assert_called_once_with()
        self.assertEqual(self.display.method_calls, [])


if __name__ == "__main__":
    unittest.main()
