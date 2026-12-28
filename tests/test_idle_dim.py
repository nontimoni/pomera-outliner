"""Battery dimming on a temporary device tree. Never touch the host LCD."""
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5.QtCore import Qt
from PyQt5.QtGui import QInputMethodEvent
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication

from pomera.app import MainWindow
from pomera.brightness import BrightnessController
from pomera.model import Outline
from pomera.storage import AtomicStore


class IdleDimTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / "class/backlight"
        self.device = self.root / "backlight"
        self.level = self.device / "brightness"
        self.supply = self.root.parent / "power_supply"
        self.compatible = self.base / "firmware/devicetree/base/compatible"
        self.compatible.parent.mkdir(parents=True)
        self.compatible.write_bytes(b"kingjim,pomera-dm200\0rockchip,rk3128\0")
        self.device.mkdir(parents=True)
        self.level.write_text("155")
        (self.device / "max_brightness").write_text("255")
        for name, value in (("AC/online", "0"), ("USB/online", "0"),
                            ("BATTERY/present", "1"), ("BATTERY/status", "Discharging")):
            path = self.supply / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(value)
        self.display = BrightnessController(platform="linux", executable="", sysfs_root=self.root)
        self.addCleanup(self.display.close)

    def wait(self, done):
        limit = time.monotonic() + 4
        while not done():
            self.assertLess(time.monotonic(), limit, "LCD worker did not reach expected state")
            QTest.qWait(5)

    def value(self):
        return int(self.level.read_text().strip() or -1)

    def idle(self):
        self.wait(lambda: self.display.process is None and not self.display.pending)

    def dim(self, expected=78):
        self.display.begin_idle_dim()
        self.wait(lambda: self.value() == expected)
        self.assertFalse(self.display.timeout.isActive())

    def test_temporary_reduction_restores_exact_value_without_rounding(self):
        self.dim()
        self.display.end_idle_dim()
        self.idle()
        self.assertEqual(self.value(), 155)
        self.level.write_text("52")
        self.dim(41)
        self.display.close()
        self.assertEqual(self.value(), 52)

    def test_no_write_when_power_unknown_connected_or_not_discharging(self):
        for name, value in (("AC/online", "1"), ("USB/online", "1"),
                            ("BATTERY/present", "0"), ("BATTERY/status", "Charging"),
                            ("BATTERY/status", "Unknown"), ("USB/online", None)):
            with self.subTest(name=name, value=value):
                path = self.supply / name
                old = path.read_bytes()
                if value is None:
                    path.unlink()
                else:
                    path.write_text(value)
                self.display.begin_idle_dim()
                self.idle()
                self.assertEqual(self.level.read_text(), "155")
                path.write_bytes(old)

    def test_no_write_for_other_hardware_or_already_dim_screen(self):
        for value in ("0", "41", "17"):
            self.level.write_text(value)
            self.display.begin_idle_dim()
            self.idle()
            self.assertEqual(self.level.read_text(), value)
        self.level.write_text("155")
        self.compatible.write_bytes(b"other,device\0")
        self.display.begin_idle_dim()
        self.idle()
        self.assertEqual(self.level.read_text(), "155")

    def test_external_change_during_dim_wins_including_manual_blanking(self):
        for target in ("0", "170"):
            self.level.write_text("155")
            self.dim()
            self.level.write_text(target)
            self.display.end_idle_dim()
            self.idle()
            self.assertEqual(self.level.read_text(), target)

    def test_early_input_wake_and_brightness_keys_are_serialized(self):
        self.display.begin_idle_dim()
        self.display.end_idle_dim()
        self.idle()
        self.assertEqual(self.value(), 155)
        self.dim()
        self.display.restore_after_wake()
        self.idle()
        self.assertEqual(self.value(), 155)
        self.dim()
        self.display.change(-10)
        self.idle()
        self.assertEqual(self.value(), 129)

    def open_window(self):
        for name, kwargs in (
                ("pomera.wake_service.supported", dict(return_value=True)),
                ("pomera.wake_service.log_directory", dict(return_value=self.base / "logs")),
                ("pomera.wake_service.ensure_running", dict(return_value=False)),
                ("pomera.power.SystemSleepBackend.request_suspend", dict(side_effect=AssertionError)),
                ("pomera.brightness.BrightnessController", dict(return_value=self.display))):
            mock = patch(name, **kwargs)
            mock.start()
            self.addCleanup(mock.stop)
        self.now = 100.
        w = MainWindow(Outline(), AtomicStore(self.base / "test.json"))
        self.addCleanup(w.close)
        w.show()
        w.activateWindow()
        self.app.processEvents()
        self.assertTrue(w.idle_dim_action.isChecked())
        self.sleep = w.sleep_controller
        self.sleep.clock = lambda: self.now
        self.sleep.record_activity()
        return w

    def expire(self, after):
        self.now += after
        self.sleep.dim_timer.stop()
        self.sleep.dim_timer.timeout.emit()
        self.app.processEvents()

    def test_key_restarts_deadline_and_first_key_after_dimming_is_typed(self):
        w = self.open_window()
        self.assertFalse(self.sleep.timer.isActive())
        self.now += 40
        QTest.keyClick(w.view.title_edit, Qt.Key_A)
        self.expire(20)
        self.assertTrue(self.sleep.dim_timer.isActive())
        self.assertIsNone(self.display.process)
        self.expire(40)
        self.wait(lambda: self.value() == 78)
        self.assertFalse(self.sleep.dim_timer.isActive())
        QTest.keyClick(w.view.title_edit, Qt.Key_B)
        self.idle()
        self.assertEqual(self.value(), 155)
        self.assertEqual(w.view.title_edit.text(), "ab")
        self.assertTrue(self.sleep.dim_timer.isActive())

    def test_disable_while_dimmed_restores_and_remembers_preference(self):
        w = self.open_window()
        self.expire(60)
        self.wait(lambda: self.value() == 78)
        w.idle_dim_action.trigger()
        self.idle()
        self.assertEqual(self.value(), 155)
        self.assertFalse(w.settings.value("power/idle_dim", True, type=bool))
        self.assertFalse(self.sleep.dim_timer.isActive())
        self.assertEqual(self.sleep.minutes, 0)

    def test_suspend_background_and_composition_do_not_trigger_dimming(self):
        w = self.open_window()
        w.desktop_controller.suspending.emit()
        self.assertFalse(self.sleep.dim_timer.isActive())
        self.expire(120)
        self.assertIsNone(self.display.process)
        w.desktop_controller.resumed.emit()
        self.idle()
        self.assertTrue(self.sleep.dim_timer.isActive())
        with patch.object(w, "isActiveWindow", return_value=False):
            self.expire(60)
            self.assertIsNone(self.display.process)
        editor = w.view.title_edit
        self.app.sendEvent(editor, QInputMethodEvent("にほんご", []))
        try:
            self.expire(60)
            self.assertIsNone(self.display.process)
        finally:
            self.app.sendEvent(editor, QInputMethodEvent())


if __name__ == "__main__":
    unittest.main()
