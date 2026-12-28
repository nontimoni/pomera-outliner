"""Exercise DM200 window wiring with no real bus, probes, LCD or suspend."""
from contextlib import ExitStack
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtCore import QProcess, QSettings, Qt
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication

from pomera.app import MainWindow
from pomera.lid_sleep import LidSleepGuard
from pomera.linux_desktop import LinuxDesktopController
from pomera.model import Outline
from pomera.power import SuspendMonitor
from pomera.storage import AtomicStore


class LidSleepGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.monitor = SuspendMonitor(platform="linux", bus=Mock())
        self.backend = Mock(supported=True)
        self.display = Mock()
        # Use the real desktop signal forwarding, without X11 grabs or D-Bus.
        def desktop(window):
            return LinuxDesktopController(window, qt_platform="xcb", sleep_monitor=self.monitor)

        stack.enter_context(patch.object(LinuxDesktopController, "refresh"))
        stack.enter_context(patch("pomera.linux_desktop.LinuxDesktopController", desktop))
        stack.enter_context(patch("pomera.power.SystemSleepBackend", return_value=self.backend))
        stack.enter_context(patch("pomera.brightness.BrightnessController", return_value=self.display))
        stack.enter_context(patch("pomera.wake_service.supported", return_value=True))
        stack.enter_context(patch("pomera.wake_service.enabled", return_value=False))
        stack.enter_context(patch("pomera.wake_service.log_directory", return_value=root / "logs"))
        for target in ("pomera.wake_retry.UploadRetry", "pomera.wifi_ui.WifiController",
                       "pomera.ime_theme_ui.CandidateThemeController", "pomera.app.read_battery_status",
                       "pomera.app.MainWindow.start_wake_recording", "pomera.app.QMessageBox.critical",
                       "pomera.app.QMessageBox.warning"):
            stack.enter_context(patch(target))
        # Deliver the asynchronous completion ourselves, including its order
        # relative to real Qt input. No helper processes may start in this test.
        stack.enter_context(patch.object(QProcess, "start"))
        stack.enter_context(patch.object(QProcess, "readAllStandardOutput", return_value=b"closed\n"))
        self.store = AtomicStore(root / "outline.json")
        outline = Outline()
        outline.appearance = {"font_size": 14, "writing_mode": "horizontal"}
        self.store.save(outline)
        self.window = MainWindow(outline, self.store)
        self.addCleanup(self.close_window)
        self.guard = self.window.lid_guard
        self.window.show()
        self.window.activateWindow()
        self.app.processEvents()

    def close_window(self):
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def test_view_menu_toggles_and_saves_closed_lid_assistance_independently(self):
        view = next(a.menu() for a in self.window.command_menu.actions() if a.text().startswith("表示"))
        action = self.window.lid_sleep_action
        self.assertIn(action, view.actions())
        self.assertTrue(action.isCheckable() and action.isChecked() and action.isEnabled())
        action.trigger()
        self.window.settings.sync()
        settings = QSettings(self.window.settings.fileName(), QSettings.IniFormat)
        self.assertFalse(settings.value(LidSleepGuard.SETTING, True, type=bool))
        self.assertFalse(any("無操作1分" in item.text() for item in view.actions()))
        self.monitor.lidClosed.emit()
        self.assertIsNone(self.guard._process)
        action.trigger()
        self.assertTrue(self.monitor.manager_lid_available)
        self.monitor._manager_properties_changed(self.monitor.ADDRESS[2], {"LidClosed": True}, [])
        self.assertIsNotNone(self.guard._process)
        self.monitor.lidOpened.emit()
        self.assertIsNone(self.guard._process)
        self.backend.request_suspend.assert_not_called()

    def test_resume_clears_held_tab_and_accepts_input_before_lid_probe_returns(self):
        editor = self.window.view.title_edit
        QTest.keyPress(editor, Qt.Key_Tab)
        self.assertTrue(self.window.view._tab_held)
        self.monitor.sleepingChanged.emit(True)
        self.monitor.sleepingChanged.emit(False)
        self.assertIsNotNone(self.guard._process)
        self.assertFalse(self.window.view._tab_held)
        self.assertFalse(self.window.view._tab_used)
        self.display.restore_after_wake.assert_not_called()
        QTest.keyClick(editor, Qt.Key_A)
        self.assertEqual(editor.text(), "a")
        self.assertIsNone(self.guard._process)
        self.display.restore_after_wake.assert_called_once_with()
        self.backend.request_suspend.assert_not_called()

    def run_fallback(self):
        self.window.view.title_edit.insert("保存前の本文")
        self.window.timer.stop()
        self.monitor.lidClosed.emit()
        self.guard._process.finished.emit(0, QProcess.NormalExit)
        self.display.begin_lid_dim.assert_called_once_with()
        self.assertTrue(self.guard.grace.isActive())
        self.guard.grace.stop()
        self.guard.grace.timeout.emit()
        self.backend.request_suspend.assert_not_called()
        self.guard._process.finished.emit(0, QProcess.NormalExit)

    def test_confirmed_close_saves_manuscript_before_request_even_without_idle_timeout(self):
        saved = []

        def request():
            saved.append(self.store.load().nodes[self.window.outline.selected_id].text)
            return True

        self.backend.request_suspend.side_effect = request
        self.assertEqual(self.window.sleep_controller.minutes, 0)
        self.run_fallback()
        self.assertEqual(saved, ["保存前の本文"])
        self.assertFalse(self.window.dirty)

    def test_save_failure_keeps_draft_and_aborts_closed_lid_request(self):
        with patch.object(self.store, "save", side_effect=OSError("disk full")) as save:
            self.run_fallback()
            save.assert_called_once()
        self.assertTrue(self.window.dirty)
        self.assertEqual(self.window.view.title_edit.text(), "保存前の本文")
        self.backend.request_suspend.assert_not_called()


if __name__ == "__main__":
    unittest.main()
