"""Idle power requests use a fake OS backend: tests never suspend the host."""
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt5.QtCore import QEvent, QObject, QProcess, QSettings, Qt, pyqtSignal
    from PyQt5.QtGui import QInputMethodEvent, QKeyEvent
    from PyQt5.QtWidgets import QApplication, QDialog, QLineEdit, QMenu, QWidget
    from pomera.power import IdleSleepController, SystemSleepBackend
    QT_AVAILABLE = True
except ImportError:
    QT_AVAILABLE = False


if QT_AVAILABLE:
    class FakeBackend(QObject):
        finished = pyqtSignal(bool, str)

        def __init__(self):
            super().__init__()
            self.supported = True
            self.requests = 0
            self.closed = False

        def request_suspend(self):
            self.requests += 1
            return True

        def close(self):
            self.closed = True


    class FakeProcess(QObject):
        finished = pyqtSignal(int, int)
        errorOccurred = pyqtSignal(int)

        def __init__(self):
            super().__init__()
            self.calls = []
            self.stderr = b""
            self.killed = False

        def start(self, program, args):
            self.calls.append((program, args))

        def readAllStandardError(self):
            return self.stderr

        def errorString(self):
            return "missing executable"

        def kill(self):
            self.killed = True

        def waitForFinished(self, timeout):
            return True


@unittest.skipUnless(QT_AVAILABLE, "PyQt5 is required")
class IdleSleepTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.now = 100.0
        self.window = QWidget()
        self.window.settings = QSettings(str(Path(self.temp.name) / "settings.ini"), QSettings.IniFormat)
        self.window.view = SimpleNamespace(composing=False, _gesture=None, _keyboard_move_group=None)
        self.window._tab_states = []
        self.editor = QLineEdit(self.window)
        self.window.show()
        self.window.activateWindow()
        self.app.processEvents()
        self.prepare = Mock(return_value=True)
        self.backend = FakeBackend()
        self.controller = IdleSleepController(self.window, self.prepare,
                                              clock=lambda: self.now, backend=self.backend)
        self.controller.timer.stop()
        self.errors = []
        self.controller.failed.connect(self.errors.append)

    def tearDown(self):
        self.controller.close()
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()
        self.temp.cleanup()

    def advance(self, seconds):
        self.now += seconds
        self.controller.poll()

    def key(self, target=None):
        self.app.sendEvent(target or self.editor, QKeyEvent(QEvent.KeyPress, Qt.Key_A, Qt.NoModifier, "a"))

    def test_idle_timer_reduces_polling_and_finishes_at_the_configured_deadline(self):
        self.controller.set_minutes(10)
        timer = self.controller.timer
        checks = 0
        started = self.now
        while timer.isActive() and checks < 600:
            self.now += timer.interval() / 1000
            timer.timeout.emit()
            checks += 1
        self.assertEqual(self.now - started, 600)
        self.assertLessEqual(checks, 125)
        self.assertEqual(self.backend.requests, 1)
        self.backend.finished.emit(False, "denied")
        self.assertFalse(timer.isActive())
        self.now += 3600
        self.key()
        self.assertTrue(timer.isActive())
        self.assertEqual(timer.interval(), 5000)
        self.advance(599)
        self.assertEqual(self.backend.requests, 1)
        self.advance(1)
        self.assertEqual(self.backend.requests, 2)

    def test_key_near_deadline_and_large_timeouts_return_to_slow_checks(self):
        self.controller.set_minutes(1)
        timer = self.controller.timer
        for _ in range(11):
            self.now += 5
            timer.timeout.emit()
        self.assertEqual(timer.interval(), 1000)
        self.key()
        self.now += 1
        timer.timeout.emit()
        self.assertEqual(timer.interval(), 5000)
        self.controller.set_minutes(10**400)
        self.now += 5
        timer.timeout.emit()
        self.assertEqual(timer.interval(), 5000)
        self.assertEqual(self.backend.requests, 0)

    def test_sleep_stops_expired_timer_and_resume_restarts_whole_interval(self):
        self.controller.set_minutes(1)
        self.assertTrue(self.controller.timer.isActive())
        self.advance(59)
        self.controller.system_sleep_changed(True)
        self.assertFalse(self.controller.timer.isActive())
        self.advance(1800)
        self.controller.timer.timeout.emit()
        self.assertFalse(self.controller.sleep_now())
        self.prepare.assert_not_called()
        self.controller.system_sleep_changed(False)
        self.assertTrue(self.controller.timer.isActive())
        self.advance(59)
        self.assertEqual(self.backend.requests, 0)
        self.advance(1)
        self.assertEqual(self.backend.requests, 1)
        self.controller.set_minutes(0)
        self.controller.system_sleep_changed(True)
        self.controller.system_sleep_changed(False)
        self.assertFalse(self.controller.timer.isActive())

    def test_missed_sleep_signals_and_late_tick_do_not_trigger_another_suspend(self):
        self.controller.set_minutes(1)
        self.now += 900
        self.controller.timer.timeout.emit()
        for _ in range(59):
            self.now += 1
            self.controller.timer.timeout.emit()
        self.assertEqual(self.backend.requests, 0)
        self.now += 1
        self.controller.timer.timeout.emit()
        self.assertEqual(self.backend.requests, 1)

    def test_real_key_restores_idle_timeout_if_resume_notification_was_lost(self):
        self.controller.set_minutes(1)
        self.controller.system_sleep_changed(True)
        self.advance(120)
        self.key()
        self.assertTrue(self.controller.timer.isActive())
        self.advance(59)
        self.assertEqual(self.backend.requests, 0)
        self.advance(1)
        self.assertEqual(self.backend.requests, 1)

    def test_default_disabled_and_setting_persists_without_duration_cap(self):
        self.advance(10**9)
        self.assertEqual(self.backend.requests, 0)
        duration = 10**25
        self.controller.set_minutes(duration)
        self.assertEqual(self.controller.minutes, duration)
        stored = QSettings(self.window.settings.fileName(), QSettings.IniFormat)
        self.assertEqual(stored.value(IdleSleepController.SETTING), str(duration))
        self.advance(10**12)
        self.assertEqual(self.backend.requests, 0)
        self.controller.set_minutes(0)
        self.assertEqual(stored.value(IdleSleepController.SETTING), "0")
        for invalid in (-1, 1.5, True, "10"):
            with self.assertRaises(ValueError):
                self.controller.set_minutes(invalid)

    def test_last_key_and_ime_restart_idle_deadline_before_one_saved_request(self):
        self.controller.set_minutes(1)
        self.advance(59)
        self.key()
        self.advance(59)
        self.app.sendEvent(self.editor, QInputMethodEvent("にほんご", []))
        self.advance(59)
        self.assertEqual(self.backend.requests, 0)
        self.advance(1)
        self.prepare.assert_called_once()
        self.assertEqual(self.backend.requests, 1)
        self.advance(10000)
        self.assertEqual(self.backend.requests, 1)

    def test_background_modal_popup_and_ime_wait_for_new_idle_period(self):
        self.controller.set_minutes(1)
        blockers = (
            patch.object(self.window, "isActiveWindow", return_value=False),
            patch("pomera.power.QApplication.activeModalWidget", return_value=object()),
            patch("pomera.power.QApplication.activePopupWidget", return_value=object()),
        )
        for blocker in blockers:
            with blocker:
                self.advance(70)
                self.assertEqual(self.backend.requests, 0)
            self.advance(59)
            self.assertEqual(self.backend.requests, 0)
            self.controller.record_activity()
        hidden = SimpleNamespace(composing=True)
        self.window._tab_states = [SimpleNamespace(view=hidden)]
        self.advance(100)
        hidden.composing = False
        self.advance(59)
        self.assertEqual(self.backend.requests, 0)
        self.advance(1)
        self.assertEqual(self.backend.requests, 1)

    def test_gestures_block_auto_sleep_and_dialog_typing_counts_as_activity(self):
        self.controller.set_minutes(1)
        self.window.view._keyboard_move_group = ["move"]
        self.advance(70)
        self.window.view._keyboard_move_group = None
        self.window.view._gesture = {"drag": True}
        self.advance(70)
        self.window.view._gesture = None
        dialog = QDialog(self.window)
        entry = QLineEdit(dialog)
        self.key(entry)
        self.advance(59)
        self.assertEqual(self.backend.requests, 0)
        self.advance(1)
        self.assertEqual(self.backend.requests, 1)
        dialog.deleteLater()

    def test_failed_save_never_requests_sleep_or_retries_without_new_input(self):
        self.prepare.return_value = False
        self.controller.set_minutes(1)
        self.advance(60)
        self.advance(600)
        self.prepare.assert_called_once()
        self.assertEqual(self.backend.requests, 0)
        self.assertFalse(self.controller.timer.isActive())
        self.prepare.return_value = True
        self.key()
        self.assertTrue(self.controller.timer.isActive())
        self.advance(60)
        self.assertEqual(self.backend.requests, 1)

    def test_wake_or_backend_failure_requires_fresh_activity_before_retry(self):
        for success in (True, False):
            self.controller.set_minutes(1)
            start = self.backend.requests
            self.advance(60)
            self.assertEqual(self.backend.requests, start + 1)
            self.backend.finished.emit(success, "permission denied")
            self.advance(100000)
            self.assertEqual(self.backend.requests, start + 1)
            self.key()
            self.advance(59)
            self.assertEqual(self.backend.requests, start + 1)
            self.advance(1)
            self.assertEqual(self.backend.requests, start + 2)
            self.backend.finished.emit(True, "")
        self.assertEqual(self.errors, ["permission denied"])

    def test_unsupported_platform_never_auto_suspends_and_manual_explains(self):
        self.backend.supported = False
        self.controller.set_minutes(1)
        self.advance(600)
        self.prepare.assert_not_called()
        self.assertEqual(self.errors, [])
        self.assertFalse(self.controller.sleep_now())
        self.assertIn("Linux", self.errors[-1])
        self.assertEqual(self.backend.requests, 0)

    def test_window_activation_resets_deadline_and_close_stops_controller(self):
        self.controller.set_minutes(1)
        self.now += 1000
        self.app.sendEvent(self.window, QEvent(QEvent.WindowActivate))
        self.advance(59)
        self.assertEqual(self.backend.requests, 0)
        self.controller.close()
        self.assertFalse(self.controller.timer.isActive())
        self.assertTrue(self.backend.closed)
        self.advance(1000)
        self.assertFalse(self.controller.sleep_now())
        self.assertEqual(self.backend.requests, 0)


@unittest.skipUnless(QT_AVAILABLE, "PyQt5 is required")
class SystemSleepBackendTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.process = FakeProcess()
        self.backend = SystemSleepBackend(platform="linux", executable="/usr/bin/systemctl",
                                          process_factory=lambda parent: self.process)
        self.results = []
        self.backend.finished.connect(lambda success, message: self.results.append((success, message)))

    def tearDown(self):
        self.backend.close()
        self.backend.deleteLater()
        self.app.processEvents()

    def test_only_noninteractive_suspend_is_requested_after_explicit_call(self):
        self.assertEqual(self.process.calls, [])
        self.assertTrue(self.backend.request_suspend())
        self.assertEqual(self.process.calls, [("/usr/bin/systemctl", ["--no-ask-password", "--check-inhibitors=yes", "suspend"])])
        self.assertFalse(self.backend.request_suspend())
        self.process.finished.emit(0, QProcess.NormalExit)
        self.assertEqual(self.results, [(True, "")])
        self.assertFalse(self.backend.timeout.isActive())

    def test_os_denial_timeout_and_failed_start_report_failure(self):
        self.process.stderr = b"Access denied"
        self.backend.request_suspend()
        self.process.finished.emit(1, QProcess.NormalExit)
        self.assertFalse(self.results[0][0])
        self.assertIn("Access denied", self.results[0][1])
        self.backend.request_suspend()
        self.backend._timed_out()
        self.assertTrue(self.process.killed)
        self.assertFalse(self.results[-1][0])
        self.backend.request_suspend()
        self.process.errorOccurred.emit(QProcess.FailedToStart)
        self.assertFalse(self.results[-1][0])
        self.assertEqual(len(self.results), 3)

    def test_non_linux_backend_cannot_start_any_process(self):
        self.backend.platform = "darwin"
        self.assertFalse(self.backend.request_suspend())
        self.assertEqual(self.process.calls, [])
        self.assertFalse(self.results[0][0])


if __name__ == "__main__":
    unittest.main()
