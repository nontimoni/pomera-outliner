"""Closed-lid timing and event order with fake power, LCD, DBus and probe."""
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5.QtCore import QObject, QProcess, QSettings, Qt, pyqtSignal
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QLineEdit, QWidget

from pomera.lid_sleep import LidSleepGuard
from pomera.power import IdleSleepController, SuspendMonitor


class Probe(QObject):
    finished = pyqtSignal(int, int)
    errorOccurred = pyqtSignal(int)

    def __init__(self, parent):
        super().__init__(parent)
        self.killed = False
        self.data = b""

    def start(self, executable, args):
        self.command = [executable] + args

    def kill(self):
        self.killed = True

    def state(self):
        return QProcess.Running

    def readAllStandardOutput(self):
        return self.data

    def finish(self, data=b"closed", code=0):
        self.data = data + b"\n"
        self.finished.emit(code, QProcess.NormalExit)


class Backend(QObject):
    finished = pyqtSignal(bool, str)
    supported = True

    def __init__(self):
        super().__init__()
        self.request_suspend = Mock(return_value=True)

    def close(self):
        pass


class LidTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.window = QWidget()
        self.window.settings = QSettings(tmp.name + "/test.ini", QSettings.IniFormat)
        self.window.view = SimpleNamespace(composing=False)
        self.editor = QLineEdit(self.window)
        self.window.show()
        self.window.activateWindow()
        self.app.processEvents()
        self.now = 100
        self.backend = Backend()
        self.save = Mock(return_value=True)
        self.idle = IdleSleepController(self.window, self.save,
                                        clock=lambda: self.now, backend=self.backend)
        self.display = Mock()
        self.idle.set_minutes(1)
        self.idle.set_idle_dimmer(self.display)
        self.guard = LidSleepGuard(self.idle, self.display, process_factory=Probe)

    def tearDown(self):
        self.guard.close()
        self.idle.close()
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def confirm_close(self):
        self.guard.lid_closed()
        self.guard._process.finish()
        self.assertTrue(self.guard.grace.isActive())
        self.assertTrue(self.guard.grace.isSingleShot())
        self.assertEqual(self.guard.grace.interval(), 12000)
        self.assertFalse(self.idle.timer.isActive())
        self.assertFalse(self.idle.dim_timer.isActive())

    def expire(self):
        self.guard.grace.stop()
        self.guard.grace.timeout.emit()
        return self.guard._process

    def test_regular_sleep_then_open_does_not_issue_another_request(self):
        self.confirm_close()
        self.guard.suspending()
        self.assertIsNone(self.expire())
        self.guard.resumed()
        self.display.restore_after_wake.assert_not_called()
        self.display.end_idle_dim.assert_not_called()
        self.guard._process.finish(b"open")
        self.display.restore_after_wake.assert_called_once()
        self.assertTrue(self.idle.timer.isActive())
        self.assertTrue(self.idle.dim_timer.isActive())
        self.assertIsNone(self.expire())
        self.save.assert_not_called()

    def test_untimely_resume_rechecks_without_first_relighting_then_only_one_fallback(self):
        self.guard.suspending()
        self.guard.resumed()  # no close signal
        self.guard._process.finish()
        self.display.begin_lid_dim.assert_called_once()
        self.guard.lid_closed()
        self.idle.record_activity()  # e.g. a window activation
        self.display.end_idle_dim.assert_not_called()
        self.display.restore_after_wake.assert_not_called()
        self.backend.request_suspend.assert_not_called()
        self.expire().finish()
        self.save.assert_called_once()
        self.backend.request_suspend.assert_called_once()
        self.guard.suspending()
        self.backend.finished.emit(True, "")
        self.guard.resumed()
        self.guard._process.finish()
        self.assertFalse(self.guard.grace.isActive())
        self.assertIsNone(self.expire())
        self.now += 120
        self.idle.record_activity()
        self.now += 120
        self.idle.poll()
        self.backend.request_suspend.assert_called_once()
        self.display.restore_after_wake.assert_not_called()
        self.display.end_idle_dim.assert_not_called()
        self.guard.lid_opened()
        self.display.restore_after_wake.assert_called_once()
        self.confirm_close()
        self.expire().finish()
        self.assertEqual(self.backend.request_suspend.call_count, 2)

    def test_missing_native_sleep_denial_and_duplicate_close_never_loop(self):
        self.idle.set_minutes(0)
        self.idle.set_idle_dimmer(None)
        self.confirm_close()
        self.display.begin_lid_dim.assert_called_once()
        self.expire().finish()
        self.backend.request_suspend.assert_called_once()
        self.backend.finished.emit(False, "inhibited")
        self.guard.lid_closed()
        self.assertIsNone(self.expire())
        self.assertFalse(self.idle.timer.isActive())
        self.guard.lid_opened()
        self.assertFalse(self.idle.timer.isActive())

    def test_charging_unknown_or_reopened_at_either_probe_aborts(self):
        for data in (b"open", b"unknown", b"external", b"closed extra", b""):
            with self.subTest(data=data):
                self.guard.lid_closed()
                self.guard._process.finish(data)
                self.assertTrue(self.idle.timer.isActive())
                self.assertFalse(self.guard.grace.isActive())
                self.confirm_close()
                self.expire().finish(data)
                self.assertTrue(self.idle.timer.isActive())
                self.assertFalse(self.guard.grace.isActive())
        self.save.assert_not_called()
        self.backend.request_suspend.assert_not_called()

    def test_stale_finished_signal_after_open_and_close_cannot_request_suspend(self):
        self.confirm_close()
        late = self.expire()
        self.guard.lid_opened()
        self.assertTrue(late.killed)
        self.guard.lid_closed()
        current = self.guard._process
        late.finish()
        self.assertIs(current, self.guard._process)
        self.save.assert_not_called()
        current.finish()
        self.assertTrue(self.guard.grace.isActive())

    def test_lost_open_does_not_swallow_first_key_or_leave_timer_armed(self):
        self.confirm_close()
        late = self.expire()
        QTest.keyClick(self.editor, Qt.Key_A)
        self.assertEqual(self.editor.text(), "a")
        self.assertTrue(late.killed)
        self.assertFalse(self.idle.lid_held)
        self.assertTrue(self.idle.timer.isActive())
        late.finish()
        self.save.assert_not_called()

    def test_open_before_missing_resume_key_recovers_next_cycle(self):
        self.guard.suspending()
        self.guard.lid_opened()
        self.display.restore_after_wake.assert_called_once()
        QTest.keyClick(self.editor, Qt.Key_B)
        self.assertEqual(self.editor.text(), "b")
        self.assertTrue(self.idle.timer.isActive())
        self.display.restore_after_wake.assert_called_once()
        self.confirm_close()

    def test_native_suspend_supersedes_in_flight_probe(self):
        self.confirm_close()
        pending = self.expire()
        self.guard.suspending()
        self.assertTrue(pending.killed)
        pending.finish()
        self.save.assert_not_called()
        self.assertFalse(self.idle.timer.isActive())

    def test_fast_native_sleep_keeps_dim_and_cancels_recheck(self):
        self.guard.lid_closed()
        self.display.begin_lid_dim.assert_called_once()
        self.guard._process.finish(b"preparing")
        self.assertFalse(self.guard.grace.isActive())
        self.guard.suspending()
        self.display.end_idle_dim.assert_not_called()
        self.display.restore_after_wake.assert_not_called()
        self.backend.request_suspend.assert_not_called()
        self.guard.resumed()
        self.guard._process.finish(b"open")
        self.display.restore_after_wake.assert_called_once()

    def test_disabled_option_cancels_probe_and_keeps_normal_wake(self):
        self.confirm_close()
        pending = self.expire()
        self.guard.set_enabled(False)
        self.assertFalse(self.window.settings.value(self.guard.SETTING, True, type=bool))
        self.assertTrue(pending.killed)
        pending.finish()
        self.guard.lid_closed()
        self.guard.suspending()
        self.guard.resumed()
        self.assertIsNone(self.guard._process)
        self.display.restore_after_wake.assert_called_once()
        self.assertTrue(self.idle.timer.isActive())
        self.save.assert_not_called()

    def test_probe_failures_timeouts_and_large_time_gaps_fail_open(self):
        self.guard.resumed()
        process = self.guard._process
        self.assertEqual(process.command[:2], [sys.executable, "-I"])
        self.assertTrue(process.command[2].endswith("/lid_probe.py"))
        process.errorOccurred.emit(QProcess.FailedToStart)
        self.display.restore_after_wake.assert_called_once()
        self.assertFalse(self.idle.lid_held)
        self.guard.lid_closed()
        self.guard._process.finish(code=1)
        self.assertFalse(self.idle.lid_held)
        self.confirm_close()
        pending = self.expire()
        self.guard.timeout.timeout.emit()
        self.assertTrue(pending.killed)
        pending.finish()
        self.assertFalse(self.idle.lid_held)
        self.confirm_close()
        with patch("pomera.lid_sleep._elapsed_clock", side_effect=[1, 601]):
            self.expire().finish()
        self.assertFalse(self.idle.lid_held)
        self.save.assert_not_called()

    def test_slow_save_invalidates_lid_reading(self):
        self.confirm_close()
        with patch("pomera.lid_sleep._elapsed_clock", side_effect=[2, 2.1, 8]):
            self.expire().finish()
        self.save.assert_called_once()
        self.backend.request_suspend.assert_not_called()

    def test_save_or_focus_guard_can_veto_an_extra_request(self):
        self.confirm_close()
        self.window.view.composing = True
        self.expire().finish()
        self.save.assert_not_called()
        self.window.view.composing = False
        self.guard.lid_opened()
        self.confirm_close()
        with patch.object(self.window, "isActiveWindow", return_value=False):
            self.expire().finish()
        self.save.assert_not_called()
        self.guard.lid_opened()
        self.confirm_close()
        self.save.return_value = False
        self.expire().finish()
        self.save.assert_called_once()
        self.guard.lid_opened()
        self.confirm_close()
        self.save.side_effect = lambda: (self.guard.lid_opened(), True)[1]
        self.expire().finish()
        self.assertEqual(self.save.call_count, 2)
        self.backend.request_suspend.assert_not_called()

    def test_close_cancels_and_ignores_late_result(self):
        self.confirm_close()
        pending = self.expire()
        self.guard.close()
        pending.finish()
        self.guard.lid_closed()
        self.assertIsNone(self.guard._process)
        self.assertTrue(pending.killed)
        self.save.assert_not_called()

    def test_manager_and_upower_validate_and_unsubscribe(self):
        bus = Mock()
        monitor = SuspendMonitor(bus=bus, platform="linux")
        monitor.watch_manager_lid()
        monitor.watch_manager_lid()
        self.assertEqual(bus.connect.call_count, 3)
        changes = []
        monitor.lidOpened.connect(lambda: changes.append("open"))
        monitor.lidClosed.connect(lambda: changes.append("closed"))
        for method, interface, key in [(monitor._lid_properties_changed, "org.freedesktop.UPower",
                                        "LidIsClosed"), (monitor._manager_properties_changed,
                                                         monitor.ADDRESS[2], "LidClosed")]:
            method(interface, {key: 1}, [])
            method("other", {key: True}, [])
            method(interface, {}, [key])
            method(interface, {key: True}, [])
            method(interface, {key: False}, [])
        monitor.close()
        monitor._manager_properties_changed(monitor.ADDRESS[2], {"LidClosed": True}, [])
        self.assertEqual(changes, ["closed", "open"] * 2)
        self.assertEqual(bus.connect.call_args_list, bus.disconnect.call_args_list)
