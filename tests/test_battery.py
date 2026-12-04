"""Read fake sysfs batteries without accessing or changing the host hardware."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from pomera.battery import read_battery_status


class BatteryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def device(self, name="BAT0", **attributes):
        device = self.root / name
        device.mkdir()
        attributes.setdefault("type", "Battery")
        for key, value in attributes.items():
            (device / key).write_text(str(value) + "\n", encoding="ascii")
        return device

    def read(self):
        return read_battery_status(self.root, platform="linux")

    def test_capacity_and_reported_status_are_read_fresh_without_writes(self):
        device = self.device(capacity=76, status="Charging", scope="System", present=1)
        snapshot = {path.name: path.read_bytes() for path in device.iterdir()}
        self.assertEqual(self.read().menu_text, "バッテリー残量：76%（充電中）")
        self.assertEqual(snapshot, {path.name: path.read_bytes() for path in device.iterdir()})
        (device / "capacity").write_text("75\n", encoding="ascii")
        (device / "status").write_text("Discharging\n", encoding="ascii")
        self.assertEqual(self.read().menu_text, "バッテリー残量：75%（バッテリー使用中）")

    def test_zero_and_full_percent_do_not_invent_charging_status(self):
        device = self.device(capacity=0, status="Discharging")
        self.assertEqual(self.read().menu_text, "バッテリー残量：0%（バッテリー使用中）")
        (device / "capacity").write_text("100\n", encoding="ascii")
        (device / "status").write_text("Not charging\n", encoding="ascii")
        self.assertEqual(self.read().menu_text, "バッテリー残量：100%（充電していません）")
        (device / "status").write_text("Full\n", encoding="ascii")
        self.assertEqual(self.read().menu_text, "バッテリー残量：100%（満充電）")
        for value in ("Unknown", "unexpected", ""):
            (device / "status").write_text(value, encoding="ascii")
            self.assertEqual(self.read().menu_text, "バッテリー残量：100%（状態不明）")
        (device / "status").unlink()
        self.assertEqual(self.read().batteries[0].status, "Unknown")

    def test_ignores_adapter_peripheral_and_absent_battery(self):
        self.device("AC", type="Mains", capacity=100, status="Charging")
        self.device("USB", type="USB", capacity=100)
        self.device("mouse", scope="Device", capacity=8)
        self.device("BAT1", present=0, capacity=99)
        self.device("BAT0", capacity=61)
        status = self.read()
        self.assertEqual([(battery.name, battery.percentage) for battery in status.batteries],
                         [("BAT0", 61)])

    def test_sysfs_class_symlink_is_supported(self):
        device = self.device("actual", capacity=42)
        root = self.root / "class"
        root.mkdir()
        (root / "BAT0").symlink_to(device, target_is_directory=True)
        self.assertEqual(read_battery_status(root, platform="linux").batteries[0].percentage, 42)

    def test_capacity_takes_precedence_over_matching_unit_fallbacks(self):
        device = self.device(capacity=70, energy_now=1, energy_full=4,
                             charge_now=1, charge_full=2)
        self.assertEqual(self.read().batteries[0].percentage, 70)
        (device / "capacity").unlink()
        self.assertEqual(self.read().batteries[0].percentage, 25)
        (device / "energy_full").unlink()
        self.assertEqual(self.read().batteries[0].percentage, 50)

    def test_ratio_is_rounded_and_never_mixes_charge_energy_or_design_values(self):
        device = self.device(energy_now=2, energy_full=3)
        self.assertEqual(self.read().batteries[0].percentage, 67)
        (device / "energy_full").unlink()
        (device / "charge_full").write_text("4", encoding="ascii")
        (device / "energy_full_design").write_text("4", encoding="ascii")
        self.assertIsNone(self.read().batteries[0].percentage)
        self.assertIn("取得できません", self.read().menu_text)

    def test_malformed_percentage_is_unknown_or_uses_valid_fallback(self):
        device = self.device()
        for value in ("-1", "101", "50.5", "NaN", "1_0", "", "20\n30", "9" * 21):
            with self.subTest(capacity=value):
                (device / "capacity").write_text(value, encoding="ascii")
                self.assertIsNone(self.read().batteries[0].percentage)
                self.assertEqual(self.read().menu_text, "バッテリー残量：取得できません")
        (device / "capacity").write_bytes(b"\xff")
        self.assertIsNone(self.read().batteries[0].percentage)
        (device / "charge_now").write_text("2", encoding="ascii")
        (device / "charge_full").write_text("5", encoding="ascii")
        self.assertEqual(self.read().batteries[0].percentage, 40)

    def test_invalid_ratios_do_not_become_zero_or_full_percent(self):
        device = self.device()
        for now, full in ((1, 0), (-1, 5), (6, 5), ("bad", 5), (1, "bad")):
            with self.subTest(now=now, full=full):
                (device / "energy_now").write_text(str(now), encoding="ascii")
                (device / "energy_full").write_text(str(full), encoding="ascii")
                self.assertIsNone(self.read().batteries[0].percentage)

    def test_missing_and_unreadable_sysfs_never_report_zero(self):
        self.assertEqual(self.read().menu_text, "バッテリー残量：取得できません")
        self.assertEqual(read_battery_status(self.root / "missing", platform="linux").menu_text,
                         "バッテリー残量：取得できません")
        with patch.object(Path, "iterdir", side_effect=PermissionError("denied")):
            self.assertEqual(self.read().menu_text, "バッテリー残量：取得できません")
        device = self.device(capacity=88)
        original = Path.read_text

        def read_text(path, *args, **kwargs):
            if path == device / "capacity":
                raise PermissionError("denied")
            return original(path, *args, **kwargs)

        with patch.object(Path, "read_text", read_text):
            self.assertIsNone(self.read().batteries[0].percentage)
            self.assertEqual(self.read().menu_text, "バッテリー残量：取得できません")

    def test_multiple_batteries_are_separate_including_unknown_reading(self):
        self.device("BAT2", capacity=80, status="Full")
        self.device("BAT0", capacity=20, status="Discharging")
        self.device("BAT1")
        self.assertEqual(self.read().menu_text,
                         "バッテリー残量：BAT0 20%（バッテリー使用中） ／ BAT1 取得できません ／ BAT2 80%（満充電）")

    def test_other_platform_does_not_read_sysfs(self):
        for platform in ("darwin", "win32"):
            with patch.object(Path, "iterdir", side_effect=AssertionError("unexpected read")):
                status = read_battery_status(self.root, platform=platform)
            self.assertFalse(status.supported)
            self.assertEqual(status.menu_text, "バッテリー残量：未対応")


if __name__ == "__main__":
    unittest.main()
