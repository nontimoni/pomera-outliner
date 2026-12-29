"""Exercise lid dimming on a temporary DM200 device tree and a real worker."""
import os
from pathlib import Path
import tempfile
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication

from pomera.brightness import BrightnessController


class LidBrightnessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.root = base / "class/backlight"
        device = self.root / "backlight"
        self.level = device / "brightness"
        self.maximum = device / "max_brightness"
        self.model = base / "firmware/devicetree/base/compatible"
        self.supply = base / "class/power_supply"
        for path, value in ((self.level, "155"), (self.maximum, "255"),
                            (self.model, "kingjim,pomera-dm200\0rockchip,rk3128\0"),
                            (self.supply / "AC/online", "0"), (self.supply / "USB/online", "0"),
                            (self.supply / "BATTERY/present", "1"),
                            (self.supply / "BATTERY/status", "Discharging")):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(value)
        self.display = BrightnessController(platform="linux", executable="", sysfs_root=self.root)
        self.addCleanup(self.display.close)
        self.errors = []
        self.display.failed.connect(self.errors.append)
        self.display.restoreFailed.connect(self.errors.append)

    def wait(self, done):
        deadline = time.monotonic() + 4
        while not done():
            self.assertLess(time.monotonic(), deadline, "LCD worker did not reach expected state")
            QTest.qWait(5)
        self.assertFalse(self.errors)

    def level_is(self, expected):
        self.wait(lambda: self.level.read_text().strip() == str(expected))

    def finished(self, expected):
        self.wait(lambda: self.display.process is None and not self.display.pending)
        self.assertEqual(self.level.read_text().strip(), str(expected))

    def test_lid_reduction_is_nonzero_and_restores_exact_original_on_eof(self):
        self.display.begin_lid_dim()
        self.level_is(41)
        self.assertFalse(self.display.timeout.isActive())
        self.display.end_lid_dim()
        self.finished(155)
        self.level.write_text("42")
        self.display.begin_lid_dim()
        self.level_is(41)
        self.display.close()
        self.finished(42)

    def test_low_and_blank_levels_are_never_raised(self):
        for level in ("0", "23", "41"):
            self.level.write_text(level)
            self.display.begin_lid_dim()
            self.finished(level)
            self.assertEqual(self.level.read_text(), level)

    def test_wrong_device_or_unconfirmed_battery_is_ignored(self):
        for path, value in ((self.model, "other,device\0"), (self.maximum, "256"),
                            (self.supply / "AC/online", "1"), (self.supply / "USB/online", "1"),
                            (self.supply / "BATTERY/present", "0"),
                            (self.supply / "BATTERY/status", "Charging"),
                            (self.supply / "BATTERY/status", "Unknown"),
                            (self.supply / "USB/online", None),
                            (self.supply / "BATTERY/status", None)):
            with self.subTest(path=path, value=value):
                old = path.read_bytes()
                if value is None:
                    path.unlink()
                else:
                    path.write_text(value)
                self.display.begin_lid_dim()
                self.finished(155)
                path.write_bytes(old)

    def test_repeated_lid_close_uses_one_worker_and_keeps_the_original_level(self):
        self.display.begin_lid_dim()
        process = self.display.process
        self.display.begin_lid_dim()
        self.level_is(41)
        self.display.begin_lid_dim()
        self.assertIs(self.display.process, process)
        self.assertFalse(self.display.timeout.isActive())
        self.display.end_lid_dim()
        self.finished(155)

    def test_wake_restores_held_level_before_checking_for_a_blanked_display(self):
        self.display.begin_lid_dim()
        self.level_is(41)
        self.display.restore_after_wake()
        self.finished(155)

    def test_manual_level_survives_lid_dim_and_driver_reset(self):
        self.display.change(-5)
        self.finished(143)
        self.display.begin_lid_dim()
        self.level_is(41)
        self.level.write_text("255")
        self.display.restore_after_wake()
        self.finished(143)
        self.display.begin_lid_dim()
        self.level_is(41)
        self.display.restore_after_wake()
        self.finished(143)

    def test_external_level_wins_during_lid_dim(self):
        for level in ("0", "17", "175"):
            self.level.write_text("155")
            self.display.begin_lid_dim()
            self.level_is(41)
            self.level.write_text(level)
            self.display.end_lid_dim()
            self.finished(level)

    def test_immediate_open_and_manual_input_cancel_stale_requests(self):
        self.display.begin_lid_dim()
        self.display.end_lid_dim()
        self.display.begin_lid_dim()
        self.finished(155)
        self.display.begin_lid_dim()
        self.level_is(41)
        self.display.change(-10)
        self.display.begin_lid_dim()
        self.finished(129)
        self.display.change(10)
        self.display.begin_lid_dim()
        self.finished(155)


if __name__ == "__main__":
    unittest.main()
