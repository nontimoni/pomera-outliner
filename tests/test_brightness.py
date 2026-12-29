"""Exercise brightness against temporary files/processes, never the host LCD."""
import fcntl
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5.QtCore import QProcess
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication

from pomera.brightness import (BrightnessController, adjust_direct, parse_status,
                               parse_worker_status, stepped_value)


class BrightnessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.sysfs = self.root / "backlights"
        self.sysfs.mkdir()
        self.controller = None
        self.changes, self.errors, self.restore_errors = [], [], []

    def tearDown(self):
        if self.controller is not None:
            self.controller.close()
        self.app.processEvents()
        self.temp.cleanup()

    def device(self, name="backlight", current=128, maximum=255):
        path = self.sysfs / name
        path.mkdir()
        (path / "brightness").write_text(str(current))
        (path / "max_brightness").write_text(str(maximum))
        return path

    def make_controller(self, executable="", platform="linux"):
        self.controller = BrightnessController(platform=platform, executable=executable,
                                               sysfs_root=self.sysfs)
        self.controller.changed.connect(self.changes.append)
        self.controller.failed.connect(self.errors.append)
        self.controller.restoreFailed.connect(self.restore_errors.append)
        return self.controller

    def command(self, current=128, maximum=255, fail=False):
        state = self.root / "value"
        state.write_text(str(current))
        log = self.root / "calls"
        script = self.root / "fake backlight"
        script.write_text(
            "#!" + sys.executable + "\n"
            "from pathlib import Path\nimport sys\n"
            f"state = Path({str(state)!r})\n"
            f"with Path({str(log)!r}).open('a') as log: log.write(sys.argv[1] + '\\n')\n"
            f"if {fail!r}:\n    print('permission denied', file=sys.stderr)\n    raise SystemExit(1)\n"
            f"if sys.argv[1] == 'status': print(state.read_text() + '/{maximum}')\n"
            "else: state.write_text(str(int(sys.argv[1])))\n")
        script.chmod(0o755)
        return script, state, log

    def wait_idle(self):
        deadline = time.monotonic() + 4
        while self.controller.process is not None or self.controller.pending:
            if time.monotonic() > deadline:
                self.fail("Brightness process did not finish")
            QTest.qWait(5)
        self.app.processEvents()

    def test_coarse_step_and_pomera_safe_floor(self):
        self.assertEqual(stepped_value(128, 255, 10, 41), 154)
        self.assertEqual(stepped_value(128, 255, -10, 41), 102)
        self.assertEqual(stepped_value(50, 255, -10, 41), 41)
        self.assertEqual(stepped_value(250, 255, 10, 41), 255)
        self.assertEqual(stepped_value(0, 255, 10, 41), 41)

    def test_five_percent_steps_do_not_accumulate_rounding_errors(self):
        for value in range(41, 256):
            for delta in (-5, 5):
                with self.subTest(value=value, delta=delta):
                    result = stepped_value(value, 255, delta, 41)
                    self.assertTrue(41 <= result <= 255)
                    self.assertEqual(round(result * 100 / 255),
                                     max(16, min(100, round(value * 100 / 255) + delta)))
        self.assertEqual(stepped_value(5, 10, 5, 1), 6)
        self.assertEqual(stepped_value(5, 10, -5, 1), 4)

    def test_five_percent_direct_round_trip_and_blanking(self):
        path = self.device(current=128)
        controller = self.make_controller()
        for delta in [5] * 10 + [-5] * 10:
            self.assertTrue(controller.change(delta))
        self.wait_idle()
        self.assertEqual(self.changes, list(range(55, 101, 5)) + list(range(95, 49, -5)))
        self.assertEqual((path / "brightness").read_text(), "128\n")
        (path / "brightness").write_text("51")
        for delta in (-5, -5, 5, 5):
            controller.change(delta)
        self.wait_idle()
        self.assertEqual(self.changes[-4:], [16, 0, 16, 21])
        self.assertFalse(self.errors)

    def test_five_percent_command_round_trip(self):
        script, state, log = self.command()
        controller = self.make_controller(script)
        for delta in (5, 5, 5, 5, -5, -5, -5, -5):
            controller.change(delta)
        self.wait_idle()
        self.assertEqual(self.changes, [55, 60, 65, 70, 65, 60, 55, 50])
        self.assertEqual(state.read_text(), "128")
        self.assertFalse(self.errors)

    def test_rejects_bad_status_and_delta_without_writing(self):
        self.assertEqual(parse_status("128/255\n"), (128, 255))
        for value in ("128", "256/255", "4/0", "-1/255", "128/255\nextra", "4/9999999999"):
            with self.assertRaises(ValueError):
                parse_status(value)
        path = self.device()
        controller = self.make_controller()
        for delta in (None, 0.5, True, 101):
            with self.assertRaises(ValueError):
                controller.change(delta)
        self.assertEqual((path / "brightness").read_text(), "128")

    def test_direct_fallback_steps_and_never_scans_leds(self):
        path = self.device()
        led = self.root / "leds" / "charge"
        led.mkdir(parents=True)
        (led / "brightness").write_text("1")
        controller = self.make_controller()
        self.assertTrue(controller.supported)
        self.assertTrue(controller.change(-10))
        self.wait_idle()
        self.assertEqual((path / "brightness").read_text(), "102\n")
        self.assertEqual(self.changes, [40])
        self.assertEqual((led / "brightness").read_text(), "1")

    def test_other_display_preserves_ten_percent_floor(self):
        path = self.device("intel_backlight", current=15, maximum=100)
        self.assertEqual(adjust_direct(self.sysfs, -10), (10, 100))
        self.assertEqual((path / "brightness").read_text(), "10\n")

    def test_pomera_down_reaches_off_even_with_old_command_and_up_is_visible(self):
        path = self.device(current=50)
        script, state, log = self.command()
        controller = self.make_controller(script)
        controller.change(-10)
        self.wait_idle()
        self.assertEqual((path / "brightness").read_text(), "41\n")
        controller.change(-10)
        self.wait_idle()
        self.assertEqual((path / "brightness").read_text(), "0\n")
        controller.change(-10)
        self.wait_idle()
        self.assertEqual((path / "brightness").read_text(), "0\n")
        controller.change(10)
        self.wait_idle()
        self.assertEqual((path / "brightness").read_text(), "41\n")
        self.assertFalse(log.exists())
        self.assertFalse(self.errors)

    def test_off_restores_half_on_wake_including_driver_reset_and_failure_retry(self):
        path = self.device(current=41)
        controller = self.make_controller()
        controller.change(-10)
        self.wait_idle()
        # A driver may choose its own level before the wake notification.
        (path / "brightness").write_text("255")
        with (path / "brightness").open("r") as other:
            fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertTrue(controller.restore_after_wake())
            self.wait_idle()
        self.assertEqual(len(self.restore_errors), 1)
        self.assertFalse(self.errors)
        self.assertTrue(controller.restore_after_wake())
        self.wait_idle()
        self.assertEqual((path / "brightness").read_text(), "128\n")
        self.assertEqual(self.changes[-1], 50)
        controller.change(10)
        self.assertTrue(controller.restore_after_wake())
        self.wait_idle()
        self.assertEqual((path / "brightness").read_text(), "154\n")
        controller.close()
        self.assertFalse(controller.restore_after_wake())

    def test_external_zero_restores_but_lit_display_is_unchanged(self):
        path = self.device(current=180)
        controller = self.make_controller()
        controller.restore_after_wake()
        self.wait_idle()
        self.assertEqual((path / "brightness").read_text(), "180")
        (path / "brightness").write_text("0")
        controller.restore_after_wake()
        self.wait_idle()
        self.assertEqual((path / "brightness").read_text(), "128\n")

    def test_wake_reapplies_manual_level_after_driver_resets_and_skips_same_value(self):
        level = self.device() / "brightness"
        controller = self.make_controller()
        controller.change(-5)
        controller.change(-5)
        self.wait_idle()
        self.assertEqual(level.read_text(), "102\n")
        for reset in (255, 0, 41, 128):
            with self.subTest(reset=reset):
                level.write_text(str(reset))
                controller.restore_after_wake()
                self.wait_idle()
                self.assertEqual(level.read_text(), "102\n")
                self.assertEqual(self.changes[-1], 40)
        level.write_text("102")
        controller.restore_after_wake()
        self.wait_idle()
        self.assertEqual(level.read_text(), "102")  # A write would add LF.
        self.assertFalse(self.restore_errors)

    def test_wake_preserves_exact_value_and_does_not_reuse_it_on_another_scale(self):
        path = self.device(current=128)
        level = path / "brightness"
        controller = self.make_controller()
        controller.change(10)
        self.wait_idle()
        self.assertEqual(level.read_text(), "154\n")  # Displayed 60% would round-trip to 153.
        level.write_text("200")
        controller.restore_after_wake()
        self.wait_idle()
        self.assertEqual(level.read_text(), "154\n")
        (path / "max_brightness").write_text("1023")
        level.write_text("690")
        controller.restore_after_wake()
        self.wait_idle()
        self.assertEqual(level.read_text(), "690")
        self.assertFalse(self.restore_errors)

    def test_failed_adjustment_and_failed_restore_keep_last_successful_level(self):
        level = self.device() / "brightness"
        controller = self.make_controller()
        controller.change(5)
        self.wait_idle()
        level.write_text("255")
        with level.open("r") as other:
            fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
            controller.change(-5)
            self.wait_idle()
            controller.restore_after_wake()
            self.wait_idle()
        self.assertEqual((len(self.errors), len(self.restore_errors)), (1, 1))
        self.assertEqual(level.read_text(), "255")
        controller.restore_after_wake()
        self.wait_idle()
        self.assertEqual(level.read_text(), "140\n")

    def test_command_only_restores_before_applying_queued_adjustment(self):
        script, state, log = self.command()
        controller = self.make_controller(script)
        controller.change(-5)
        self.wait_idle()
        state.write_text("255")
        controller.restore_after_wake()
        controller.change(-5)
        controller.restore_after_wake()
        self.wait_idle()
        self.assertEqual(state.read_text(), "102")
        self.assertEqual(log.read_text().splitlines(),
                         ["status", "115", "status", "115", "status", "102", "status"])
        self.assertEqual(self.changes, [45, 45, 40, 40])
        self.assertFalse(self.restore_errors)

    def test_other_linux_display_keeps_external_brightness(self):
        level = self.device("intel_backlight", current=60, maximum=100) / "brightness"
        controller = self.make_controller()
        controller.change(-5)
        self.wait_idle()
        level.write_text("74")
        controller.restore_after_wake()
        self.wait_idle()
        self.assertEqual(level.read_text(), "74")

    def test_command_only_restore_is_conditional_and_serialized(self):
        script, state, log = self.command(current=0)
        controller = self.make_controller(script)
        controller.restore_after_wake()
        controller.change(10)
        controller.restore_after_wake()
        self.wait_idle()
        self.assertEqual(state.read_text(), "154")
        self.assertEqual(log.read_text().splitlines(), ["status", "128", "status", "154", "status"])

    def test_ambiguous_devices_and_other_platform_do_not_write(self):
        first = self.device()
        second = self.device("second")
        controller = self.make_controller()
        self.assertFalse(controller.change(10))
        self.assertEqual((first / "brightness").read_text(), "128")
        self.assertEqual((second / "brightness").read_text(), "128")
        controller.close()
        controller = self.make_controller(platform="darwin")
        self.assertFalse(controller.supported)
        self.assertFalse(controller.change(10))
        self.assertEqual((first / "brightness").read_text(), "128")

    def test_direct_fallback_does_not_wait_for_other_backlight_writer(self):
        path = self.device()
        controller = self.make_controller()
        with (path / "brightness").open("r") as other:
            fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertTrue(controller.change(10))
            self.wait_idle()
        self.assertEqual((path / "brightness").read_text(), "128")
        self.assertTrue(self.errors)

    def test_direct_queue_preserves_off_restore_and_intervening_key_order(self):
        path = self.device(current=41)
        controller = self.make_controller()
        controller.change(-10)
        controller.restore_after_wake()
        controller.change(-100)
        controller.change(-10)
        controller.restore_after_wake()
        self.wait_idle()
        self.assertEqual(self.changes, [0, 50, 16, 0, 50])
        self.assertEqual((path / "brightness").read_text(), "128\n")
        self.assertFalse(self.errors)
        self.assertFalse(self.restore_errors)

    def test_direct_worker_runs_from_unrelated_working_directory(self):
        path = self.device(current=0)
        controller = self.make_controller()
        previous = Path.cwd()
        try:
            os.chdir(self.root)
            # Any numeric sysfs read in the GUI process would fail here. The
            # standalone child must do that work and import without this cwd.
            with patch.object(Path, "read_text", side_effect=AssertionError("GUI sysfs read")):
                self.assertTrue(controller.restore_after_wake())
                self.wait_idle()
        finally:
            os.chdir(previous)
        self.assertEqual((path / "brightness").read_text(), "128\n")
        self.assertEqual(self.changes, [50])

    def test_worker_response_rejects_non_numeric_or_out_of_range_values(self):
        self.assertEqual(parse_worker_status('{"value": 0, "maximum": 255}\n'), (0, 255))
        for value in (None, [], {}, {"value": True, "maximum": 255},
                      {"value": 1.5, "maximum": 255}, {"value": -1, "maximum": 255},
                      {"value": 256, "maximum": 255}, {"value": 0, "maximum": 0},
                      {"value": 0, "maximum": 2147483648},
                      {"value": 1, "maximum": 255, "extra": 1}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_worker_status(json.dumps(value))
        with self.assertRaises(ValueError):
            parse_worker_status("not json")

    def test_bad_direct_response_fails_without_publishing_or_running_queued_step(self):
        self.device()
        script = self.root / "bad worker.py"
        log = self.root / "worker calls"
        script.write_text(
            "from pathlib import Path\n"
            f"with Path({str(log)!r}).open('a') as stream: stream.write('called\\n')\n"
            "print('{\"value\": true, \"maximum\": 255}')\n")
        controller = self.make_controller()
        controller.worker_path = script
        controller.change(10)
        controller.change(10)
        self.wait_idle()
        self.assertEqual(log.read_text().splitlines(), ["called"])
        self.assertEqual(self.changes, [])
        self.assertEqual(len(self.errors), 1)

    def test_command_serializes_repeated_keys_and_direction_changes(self):
        script, state, log = self.command()
        controller = self.make_controller(script)
        for delta in (10, 10, -10):
            self.assertTrue(controller.change(delta))
        self.wait_idle()
        self.assertEqual(state.read_text(), "154")
        self.assertEqual(log.read_text().splitlines(), ["status", "154", "status", "180", "status", "154"])
        self.assertEqual(self.changes, [60, 71, 60])
        self.assertEqual(self.errors, [])

    def test_endpoint_key_order_remains_correct_without_redundant_write(self):
        script, state, log = self.command(current=240)
        controller = self.make_controller(script)
        for delta in (10, 10, -10):
            controller.change(delta)
        self.wait_idle()
        self.assertEqual(state.read_text(), "229")
        self.assertEqual(log.read_text().splitlines(), ["status", "255", "status", "status", "229"])
        self.assertEqual(self.changes, [100, 100, 90])

    def test_command_failure_discards_remaining_steps_and_reports_reason(self):
        script, state, log = self.command(fail=True)
        controller = self.make_controller(script)
        controller.change(10)
        controller.change(10)
        self.wait_idle()
        self.assertEqual(state.read_text(), "128")
        self.assertEqual(log.read_text().splitlines(), ["status"])
        self.assertEqual(self.changes, [])
        self.assertIn("permission denied", self.errors[0])

    def test_missing_command_reports_error_without_sudo_fallback(self):
        controller = self.make_controller(self.root / "missing command")
        controller.change(10)
        self.wait_idle()
        self.assertEqual(len(self.errors), 1)
        self.assertIn("起動できません", self.errors[0])
        self.assertEqual(self.changes, [])

    def test_close_stops_commands_and_discards_further_presses(self):
        script, state, log = self.command()
        controller = self.make_controller(script)
        controller.close()
        self.assertFalse(controller.change(10))
        self.assertFalse(log.exists())
        self.assertEqual(state.read_text(), "128")


if __name__ == "__main__":
    unittest.main()
