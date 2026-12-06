"""Battery and suspend diagnostics using synthetic counters only."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from pomera import wake_diagnostics as wake


def sample(awake, elapsed, capacity='100', status='Discharging'):
    clock = {'utc': '2026-12-06T00:00:00+00:00', 'monotonic': awake, 'boottime': elapsed}
    return {'capture_started': clock,
            'capture_finished': dict(clock, monotonic=awake + .01, boottime=elapsed + .01),
            'power_supply': {'BATTERY': {'type': 'Battery', 'capacity': capacity,
                                        'status': status, 'charge_now': '4203000',
                                        'charge_full': '4200000', 'current_now': '2704776'}}}


class PowerDiagnosticsTests(unittest.TestCase):
    def test_raw_battery_counters_and_supply_state_exclude_peripheral_and_identity(self):
        with tempfile.TemporaryDirectory() as root:
            sysroot = Path(root)
            data = {'BATTERY': {'type': 'Battery', 'scope': 'System', 'capacity': '100',
                                'current_now': '2704776', 'voltage_now': '3338000',
                                'charge_now': '4203000', 'charge_full': '4200000',
                                'status': 'Discharging', 'serial_number': 'private-number'},
                    'USB': {'type': 'USB', 'online': '0'},
                    'mouse': {'type': 'Battery', 'scope': 'Device', 'capacity': '50'}}
            for name, fields in data.items():
                device = sysroot / 'class/power_supply' / name
                device.mkdir(parents=True)
                for key, value in fields.items():
                    (device / key).write_text(value)
            result = wake.power_supplies(sysroot)
            self.assertEqual(set(result), {'BATTERY', 'USB'})
            self.assertEqual(result['BATTERY']['charge_now'], '4203000')
            self.assertEqual(result['BATTERY']['current_now'], '2704776')
            self.assertEqual(result['BATTERY']['energy_now'], {'errno': 2})
            self.assertEqual(result['USB']['online'], '0')
            self.assertNotIn('private-number', json.dumps(result))
            for name, fields in data.items():
                for key, value in fields.items():
                    self.assertEqual((sysroot / 'class/power_supply' / name / key).read_text(), value)

    def test_missing_battery_files_stay_unknown(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertEqual(wake.power_supplies(Path(root)), {})
            battery = Path(root) / 'class/power_supply/BATTERY'
            battery.mkdir(parents=True)
            (battery / 'type').write_text('Battery')
            self.assertEqual(wake.power_supplies(Path(root))['BATTERY']['capacity'], {'errno': 2})

    def test_separates_real_suspend_from_process_delay_and_ignores_wall_clock(self):
        before = dict(monotonic=100, boottime=100, utc='2026-12-06T00:00:00Z')
        after = dict(monotonic=120, boottime=28920, utc='2020-01-01T00:00:00Z')
        self.assertEqual(wake.clock_span(before, after),
                         dict(elapsed_seconds=28820, awake_seconds=20, suspended_seconds=28800))
        delayed = dict(monotonic=28920, boottime=28920)
        self.assertEqual(wake.clock_span(before, delayed)['suspended_seconds'], 0)

    def test_missing_reset_or_nonfinite_clocks_do_not_become_zero_sleep(self):
        good = dict(monotonic=100, boottime=100)
        for bad in ({}, dict(monotonic=99, boottime=99), dict(monotonic=200, boottime=150),
                    dict(monotonic=101, boottime=float('nan')), dict(monotonic=True, boottime=101)):
            self.assertIsNone(wake.clock_span(good, bad))

    def test_five_minute_interval_and_overnight_sleep_preserve_raw_endpoints(self):
        tracker = wake.PowerIntervals()
        self.assertIsNone(tracker.observe(sample(100, 100)))
        self.assertIsNone(tracker.observe(sample(160, 160)))
        row = tracker.observe(sample(400, 400, '90'))
        self.assertEqual(row['awake_seconds'], 300)
        self.assertEqual(row['suspended_seconds'], 0)
        row = tracker.observe(sample(405, 29205, '85'))
        self.assertEqual(row['suspended_seconds'], 28800)
        self.assertEqual(row['awake_seconds'], 5)
        self.assertEqual(row['before']['supplies']['BATTERY']['capacity'], '90')
        self.assertEqual(row['after']['supplies']['BATTERY']['capacity'], '85')
        self.assertNotIn('consumption', row)

    def test_capture_spanning_sleep_is_not_mistaken_for_pre_sleep_counters(self):
        tracker = wake.PowerIntervals()
        tracker.observe(sample(100, 100))
        partial = sample(105, 105, '5')
        partial['capture_finished']['boottime'] += 3600
        self.assertIsNone(tracker.observe(partial))
        row = tracker.observe(sample(110, 3710, '4'))
        self.assertEqual(row['before']['supplies']['BATTERY']['capacity'], '100')
        self.assertEqual(row['suspended_seconds'], 3600)

    def test_marker_and_supply_change_flush_short_intervals(self):
        tracker = wake.PowerIntervals()
        tracker.observe(sample(100, 100))
        row = tracker.observe(sample(110, 110), force=True)
        self.assertEqual(row['elapsed_seconds'], 10)
        row = tracker.observe(sample(120, 120, status='Charging'))
        self.assertTrue(row['supply_state_changed'])
        self.assertEqual(row['after']['supplies']['BATTERY']['status'], 'Charging')

    def test_ordinary_periodic_collection_is_reduced_but_incidents_stay_detailed(self):
        cadence = wake.SnapshotCadence()
        cadence.started(0)
        collected = []
        for now in range(5, 601, 5):
            if cadence.due(now, automatic=True, observing=False):
                collected.append(now)
                cadence.started(now)
        self.assertEqual(collected, list(range(60, 601, 60)))
        self.assertTrue(cadence.due(605, automatic=True, observing=True))
        self.assertTrue(cadence.due(605, automatic=False, observing=False))
        self.assertFalse(cadence.due(604, automatic=True, observing=True))

    def test_marker_preserves_older_power_history_without_duplicate_rows(self):
        with tempfile.TemporaryDirectory() as root, patch.object(wake, 'elapsed_clock', return_value=1):
            recorder = wake.Recorder(root, automatic=True)
            recorder.write('power_interval', sample_id='old', **dict(awake_seconds=300, suspended_seconds=0))
            for _ in range(6):
                recorder.write('fixture', padding='x' * 100000)
            recorder.write('power_interval', sample_id='recent', awake_seconds=2, suspended_seconds=28800)
            path = recorder.mark()
            recorder.close()
            rows = [json.loads(line) for line in path.read_text().splitlines()]
            self.assertEqual([r['sample_id'] for r in rows if r['event'] == 'power_interval'], ['old', 'recent'])
            self.assertLess(path.stat().st_size, 1024 * 1024)

    def test_power_history_size_is_bounded_and_keeps_newest(self):
        with tempfile.TemporaryDirectory() as root, patch.object(wake, 'POWER_HISTORY_BYTES', 1200):
            recorder = wake.Recorder(root, automatic=True)
            for number in range(20):
                recorder.write('power_interval', number=number, padding='x' * 300)
            self.assertLessEqual(recorder.power_history_bytes, 1200)
            self.assertEqual(json.loads(recorder.power_history[-1])['number'], 19)
            recorder.close()

    def test_incident_finishes_without_waiting_for_next_routine_sample(self):
        with tempfile.TemporaryDirectory() as root, patch.object(wake, 'elapsed_clock', return_value=1) as clock:
            recorder = wake.Recorder(root, automatic=True)
            finalized = []
            recorder.on_finalized = lambda: finalized.append(True)
            recorder.mark()
            clock.return_value = 30
            self.assertFalse(recorder.finish_due())
            clock.return_value = 31
            self.assertTrue(recorder.finish_due())
            self.assertIsNone(recorder.incident)
            self.assertEqual(finalized, [True])
            self.assertFalse(recorder.finish_due())
            recorder.close()


if __name__ == '__main__':
    unittest.main()
