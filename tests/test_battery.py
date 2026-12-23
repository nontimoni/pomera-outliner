"""Read fake sysfs batteries without accessing or changing the host hardware."""
from pathlib import Path
import struct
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

    def attach_driver(self, device, name="rk818-charger"):
        driver = self.root / "drivers" / name
        driver.mkdir(parents=True, exist_ok=True)
        (device / "device").mkdir()
        (device / "device" / "driver").symlink_to(driver, target_is_directory=True)

    def dm200(self):
        tree = self.root / "sys/firmware/devicetree/base"
        battery = tree / "battery"
        battery.mkdir(parents=True)
        (tree / "compatible").write_bytes(b"kingjim,pomera-dm200\0rockchip,rk3128\0")
        (battery / "compatible").write_bytes(b"simple-battery\0")
        (battery / "ocv-capacity-celsius").write_bytes(struct.pack(">I", 20))
        # Synthetic nonlinear fixture, in the device tree's big-endian cells.
        (battery / "ocv-capacity-table-0").write_bytes(
            struct.pack(">8I", 4200000, 100, 3850000, 50, 3650000, 10, 3300000, 0))
        self.root = self.root / "sys/class/power_supply"
        self.root.mkdir(parents=True)
        self.device("AC", type="Mains", online=0)
        self.device("USB", type="USB", online=0)
        device = self.device("BATTERY", capacity=100, charge_now=3000000, charge_full=3000000,
                             status="Discharging", voltage_now=3750000, current_now=150000, present=1)
        self.attach_driver(device)
        return device, battery

    def test_dm200_uses_a_separate_coarse_hint_only_while_gauge_is_unreliable(self):
        device, _ = self.dm200()
        for counter in (3000000, 3001000, 2999999):
            (device / "charge_now").write_text(str(counter))
            reading = self.read().batteries[0]
            self.assertEqual(reading.text, "電圧目安 約30%（3.750V・電池使用中）")
            self.assertIsNone(reading.percentage)
            self.assertIsNone(reading.reference)
        (device / "charge_now").write_text("3000000")
        for voltage, hint in ((3300000, "10%未満"), (3850000, "約50%"), (4200000, "90%以上"),
                              (4500001, ""), (3000000, ""), ("bad", "")):
            (device / "voltage_now").write_text(str(voltage))
            self.assertEqual(self.read().batteries[0].voltage_hint, hint)
            self.assertNotIn("100%", self.read().menu_text)
        (device / "voltage_now").write_text("3750000")
        (device / "capacity").write_text("0")
        self.assertEqual(self.read().batteries[0].percentage, 0)
        (device / "capacity").write_text("100")
        (device / "charge_now").write_text("1200000")
        (device / "current_now").write_text("-150000")
        self.assertEqual(self.read().batteries[0].text, "40%（バッテリー使用中）")

    def test_dm200_voltage_hint_requires_unplugged_present_discharging_battery(self):
        device, _ = self.dm200()
        for field, value in ((device / "status", "Charging"), (device / "status", "Unknown"),
                             (device / "present", None), (self.root / "USB/online", "1"),
                             (self.root / "AC/online", "1"), (self.root / "AC/online", None)):
            with self.subTest(field=field, value=value):
                original = field.read_bytes()
                if value is None:
                    field.unlink()
                else:
                    field.write_text(value)
                reading = self.read().batteries[0]
                self.assertFalse(reading.voltage_hint)
                self.assertNotIn("%", reading.text)
                self.assertIn("3.750V", reading.text)
                field.write_bytes(original)
        (device / "status").write_text("Full")
        self.assertEqual(self.read().batteries[0].text, "100%（満充電）")

    def test_dm200_wrong_board_or_broken_voltage_tables_do_not_invent_percentages(self):
        device, battery = self.dm200()
        table = battery / "ocv-capacity-table-0"
        for field, data in ((battery.parent / "compatible", b"other-board\0"),
                            (battery / "compatible", b"other-battery\0"),
                            (battery / "ocv-capacity-celsius", struct.pack(">I", 0)),
                            (table, b"broken"), (table, b""),
                            (table, struct.pack(">6I", 4200000, 100, 4200000, 50, 3300000, 0)),
                            (table, struct.pack(">6I", 4200000, 100, 3850000, 101, 3300000, 0)),
                            (table, struct.pack(">6I", 4200000, 99, 3850000, 50, 3300000, 0))):
            original = field.read_bytes()
            field.write_bytes(data)
            self.assertNotIn("%", self.read().menu_text)
            self.assertIn("3.750V", self.read().menu_text)
            field.write_bytes(original)
        table.unlink()
        self.assertNotIn("%", self.read().menu_text)
        (device / "voltage_now").unlink()
        self.assertIn("電池使用中", self.read().menu_text)
        self.assertNotIn("%", self.read().menu_text)

    def test_dm200_valid_energy_beats_hint_but_another_full_value_cannot_restore_100(self):
        device, _ = self.dm200()
        (device / "energy_now").write_text("2000000")
        (device / "energy_full").write_text("4000000")
        self.assertIn("参考50%", self.read().menu_text)
        (device / "energy_now").write_text("4000000")
        self.assertIn("電圧目安", self.read().menu_text)
        (device / "charge_now").write_text("4000000")
        self.assertNotIn("100%", self.read().menu_text)
        (device / "current_now").write_text("-100000")
        self.assertNotIn("100%", self.read().menu_text)

    def test_rk818_stale_full_percentage_uses_live_charge_and_reads_fresh(self):
        device = self.device("BATTERY", capacity=100, charge_now=3150000,
                             charge_full=4200000, status="Discharging")
        self.attach_driver(device)
        self.assertEqual(self.read().menu_text, "バッテリー残量：75%（バッテリー使用中）")
        (device / "charge_now").write_text("2100000", encoding="ascii")
        self.assertEqual(self.read().menu_text, "バッテリー残量：50%（バッテリー使用中）")
        self.assertEqual((device / "capacity").read_text(), "100\n")

    def test_rk818_stale_nonfull_percentage_tracks_live_counter_both_directions(self):
        device = self.device("BATTERY", capacity=81, charge_now=3150000,
                             charge_full=4200000, status="Discharging", current_now=-100000)
        self.attach_driver(device)
        self.assertEqual(self.read().menu_text, "バッテリー残量：75%（バッテリー使用中）")
        (device / "charge_now").write_text("3570000", encoding="ascii")
        (device / "status").write_text("Charging", encoding="ascii")
        (device / "current_now").write_text("250000", encoding="ascii")
        self.assertEqual(self.read().menu_text, "バッテリー残量：85%（充電中）")
        (device / "capacity").write_text("0", encoding="ascii")
        self.assertEqual(self.read().menu_text, "バッテリー残量：0%（充電中）")

    def test_rk818_nonfull_disallows_invalid_or_saturated_override(self):
        device = self.device("BATTERY", capacity=60, charge_now=1,
                             charge_full=4200000, status="Discharging")
        self.attach_driver(device)
        for value in ("4200000", "5500000", "-1", "bad"):
            with self.subTest(charge_now=value):
                (device / "charge_now").write_text(value, encoding="ascii")
                self.assertEqual(self.read().batteries[0].percentage, 60)

    def test_rk818_discharging_at_counter_limit_is_distinct_from_charge_complete(self):
        device = self.device("BATTERY", capacity=100, charge_now=4200000, voltage_now=3850000,
                             charge_full=4200000, status="Discharging", current_now=-150000)
        self.attach_driver(device)
        self.assertEqual(self.read().menu_text,
                         "バッテリー残量：計測上限（3.850V・電池使用中）")
        (device / "voltage_now").unlink()
        self.assertEqual(self.read().menu_text,
                         "バッテリー残量：計測上限（電池使用中）")
        (device / "charge_now").write_text("4158000", encoding="ascii")
        self.assertEqual(self.read().menu_text, "バッテリー残量：99%（バッテリー使用中）")
        (device / "charge_now").write_text("4200000", encoding="ascii")
        (device / "status").write_text("Full", encoding="ascii")
        self.assertEqual(self.read().menu_text, "バッテリー残量：100%（満充電）")

    def test_rk818_nonfull_must_not_round_up_to_full_when_discharging(self):
        device = self.device("BATTERY", capacity=100, charge_now=4199000,
                             charge_full=4200000, status="Discharging")
        self.attach_driver(device)
        self.assertEqual(self.read().menu_text, "バッテリー残量：99%超（バッテリー使用中）")
        (device / "status").write_text("Charging", encoding="ascii")
        self.assertEqual(self.read().menu_text, "バッテリー残量：99%超（充電中）")

    def test_rk818_charge_completion_is_distinct_from_counter_value(self):
        device = self.device("BATTERY", capacity=90, charge_now=3570000,
                             charge_full=4200000, status="Full")
        self.attach_driver(device)
        self.assertEqual(self.read().menu_text, "バッテリー残量：85%（充電終了）")
        (device / "charge_now").write_text("4200000", encoding="ascii")
        self.assertEqual(self.read().menu_text, "バッテリー残量：100%（満充電）")

    def test_rk818_discharge_contradiction_cannot_bypass_check_via_fallback(self):
        device = self.device("BATTERY", status="Discharging", current_now=100000,
                             charge_now=3000000, charge_full=3000000)
        self.attach_driver(device)
        self.assertIsNone(self.read().batteries[0].percentage)

    def test_inconsistent_rk818_keeps_reference_separate_from_verified_percentage(self):
        # Synthetic fixture: counter above full while current contradicts status.
        device = self.device("BATTERY", capacity=100, status="Discharging",
                             health="Good", present=1, technology="Li-ion",
                             voltage_now=3750000, current_now=1000000,
                             charge_now=1010000, charge_full=1000000,
                             charge_full_design=1000000)
        self.attach_driver(device)
        before = {p.name: p.read_bytes() for p in device.iterdir() if p.is_file()}
        reading = self.read()
        self.assertIsNone(reading.batteries[0].percentage)
        self.assertEqual(reading.menu_text,
                         "バッテリー残量：電荷異常・電流不整合（3.750V・電池使用中）")
        self.assertEqual(before, {p.name: p.read_bytes() for p in device.iterdir() if p.is_file()})
        # The driver periodically clamps an overflowing counter back to full.
        # A contradictory positive current still must not become 100% then.
        (device / "charge_now").write_text("1000000", encoding="ascii")
        self.assertIsNone(self.read().batteries[0].percentage)
        self.assertIsNone(self.read().batteries[0].reference)
        self.assertNotIn("100%", self.read().menu_text)
        (device / "voltage_now").write_text("3741000", encoding="ascii")
        self.assertEqual(self.read().menu_text,
                         "バッテリー残量：計測上限・電流不整合（3.741V・電池使用中）")
        # A usable live ratio can be shown as a reference during the conflict.
        (device / "charge_now").write_text("500000", encoding="ascii")
        self.assertIsNone(self.read().batteries[0].percentage)
        self.assertEqual(self.read().menu_text,
                         "バッテリー残量：参考50%（電流不整合・3.741V・電池使用中）")
        # A consistent current restores the regular percent display.
        (device / "current_now").write_text("-200000", encoding="ascii")
        self.assertEqual(self.read().menu_text, "バッテリー残量：50%（バッテリー使用中）")

    def test_rk818_requires_confirmation_before_showing_a_saturated_counter_as_full(self):
        device = self.device(capacity=100, status="Discharging", current_now=1000000,
                             charge_now=1000000, charge_full=1000000)
        self.assertEqual(self.read().batteries[0].percentage, 100)
        self.attach_driver(device)
        for state in ("Charging", "Full", "Not charging", "Unknown"):
            (device / "status").write_text(state, encoding="ascii")
            self.assertEqual(self.read().batteries[0].percentage, 100 if state == "Full" else None)
            self.assertNotIn("電流不整合", self.read().menu_text)
        (device / "status").write_text("Discharging", encoding="ascii")
        for current in ("-200000", "0", "bad"):
            (device / "current_now").write_text(current, encoding="ascii")
            self.assertIsNone(self.read().batteries[0].percentage)
            self.assertNotIn("電流不整合", self.read().menu_text)
        (device / "current_now").write_text("1000000", encoding="ascii")
        for capacity in (0, 50, 99):
            (device / "capacity").write_text(str(capacity), encoding="ascii")
            self.assertEqual(self.read().batteries[0].percentage, capacity)

    def test_observed_plug_in_transition_does_not_flag_positive_current(self):
        device = self.device(capacity=100, status="Discharging", current_now=1000000,
                             charge_now=1000000, charge_full=1000000)
        self.attach_driver(device)
        original = Path.read_text
        status_reads = iter(("Discharging", "Charging"))

        def read_text(path, *args, **kwargs):
            if path == device / "status":
                return next(status_reads)
            return original(path, *args, **kwargs)

        with patch.object(Path, "read_text", read_text):
            reading = self.read().batteries[0]
            self.assertIsNone(reading.percentage)
            self.assertNotIn("電流不整合", reading.text)
            self.assertEqual(reading.status, "Charging")

    def test_unknown_percentage_voltage_is_not_converted_to_a_percentage(self):
        device = self.device(voltage_now=4100000)
        self.assertEqual(self.read().menu_text, "バッテリー残量：不明（電圧4.100V）")
        (device / "voltage_now").write_text("3000000", encoding="ascii")
        self.assertEqual(self.read().menu_text, "バッテリー残量：不明（電圧3.000V）")

    def test_invalid_or_missing_voltage_leaves_existing_unknown_label(self):
        device = self.device(status="Discharging")
        for value in ("-1", "3.750", "bad", "", "9" * 21):
            with self.subTest(value=value):
                (device / "voltage_now").write_text(value, encoding="ascii")
                self.assertEqual(self.read().menu_text, "バッテリー残量：取得できません（バッテリー使用中）")
        (device / "voltage_now").unlink()
        self.assertEqual(self.read().menu_text, "バッテリー残量：取得できません（バッテリー使用中）")

    def test_rk818_counter_overflow_is_unknown_instead_of_full(self):
        device = self.device(capacity=100, charge_now=1797050000,
                             charge_full=4200000, status="Discharging")
        self.attach_driver(device)
        self.assertIsNone(self.read().batteries[0].percentage)
        self.assertEqual(self.read().menu_text, "バッテリー残量：電荷異常（電池使用中）")
        for now, full in ((1, 0), (-1, 4), (5, 4), ("bad", 4), (1, "bad")):
            with self.subTest(now=now, full=full):
                (device / "charge_now").write_text(str(now), encoding="ascii")
                (device / "charge_full").write_text(str(full), encoding="ascii")
                self.assertIsNone(self.read().batteries[0].percentage)

    def test_rk818_bad_charge_uses_valid_energy_ratio_instead_of_stale_full(self):
        device = self.device("BATTERY", capacity=100, status="Discharging",
                             charge_now=5000000, charge_full=4200000,
                             energy_now=3000000, energy_full=12000000)
        self.attach_driver(device)
        self.assertEqual(self.read().menu_text, "バッテリー残量：25%（バッテリー使用中）")
        (device / "current_now").write_text("100000", encoding="ascii")
        self.assertIsNone(self.read().batteries[0].percentage)
        self.assertEqual(self.read().menu_text, "バッテリー残量：参考25%（電流不整合・電池使用中）")
        (device / "energy_full").unlink()
        (device / "status").write_text("Full", encoding="ascii")
        self.assertEqual(self.read().menu_text, "バッテリー残量：電荷異常（充電終了）")

    def test_rk818_full_empty_and_rounded_counters_keep_reported_status(self):
        device = self.device(capacity=100, charge_now=3, charge_full=3, status="Charging")
        self.attach_driver(device)
        for now, percent in ((3, None), (2, 67), (0, 0)):
            (device / "charge_now").write_text(str(now), encoding="ascii")
            reading = self.read().batteries[0]
            self.assertEqual(reading.percentage, percent)
            self.assertEqual(reading.status, "Charging")

    def test_rk818_nonfull_capacity_including_shutdown_zero_is_not_overridden(self):
        device = self.device(capacity=0, charge_now=2, charge_full=4)
        self.attach_driver(device)
        for percent in (0, 70, 99):
            (device / "capacity").write_text(str(percent), encoding="ascii")
            self.assertEqual(self.read().batteries[0].percentage, percent)

    def test_rk818_unavailable_counter_rejects_unconfirmed_full_but_keeps_lower_readings(self):
        device = self.device(capacity=100, charge_full=4200000, charge_full_design=4200000)
        self.attach_driver(device)
        self.assertIsNone(self.read().batteries[0].percentage)
        (device / "charge_full").unlink()
        (device / "charge_now").write_text("2100000", encoding="ascii")
        self.assertIsNone(self.read().batteries[0].percentage)
        (device / "capacity").write_text("65", encoding="ascii")
        self.assertEqual(self.read().batteries[0].percentage, 65)

    def test_full_percentage_quirk_requires_the_actual_rk818_driver(self):
        device = self.device("BATTERY", capacity=100, charge_now=2, charge_full=4)
        self.assertEqual(self.read().batteries[0].percentage, 100)
        self.attach_driver(device, "another-charger")
        self.assertEqual(self.read().batteries[0].percentage, 100)
        (device / "device" / "driver").unlink()
        (device / "device" / "driver").symlink_to(self.root / "missing-rk818-charger")
        self.assertEqual(self.read().batteries[0].percentage, 100)

    def test_rk818_quirk_also_works_through_sysfs_class_symlink(self):
        device = self.device("actual", capacity=100, charge_now=2, charge_full=4)
        self.attach_driver(device)
        root = self.root / "class"
        root.mkdir()
        (root / "BATTERY").symlink_to(device, target_is_directory=True)
        self.assertEqual(read_battery_status(root, platform="linux").batteries[0].percentage, 50)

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
