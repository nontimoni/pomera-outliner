import json
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from pomera import power_study as ps
from pomera import wake_diagnostics as wd, wake_upload as up


def sample(t, charge, success=2, online="0"):
    clock = {"boottime": t, "monotonic": t, "utc": datetime.fromtimestamp(
        1000000000 + t, timezone.utc).isoformat()}
    return {"capture_started": clock, "capture_finished": dict(clock), "suspend_success": str(success),
            "wlan_blocks": [{"soft": False, "hard": False}],
            "power_supply": {"AC": {"online": online}, "USB": {"online": "0"},
                             "BATTERY": {"present": "1", "status": "Discharging", "charge_now": str(charge)}}}


class TestPowerStudy(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.study = ps.Study(self.root)

    def start(self):
        ps.set_active(self.root, True)

    def cycle(self, t=100, count=2, usb="0"):
        self.study.observe(sample(t, 1600000, count, usb))
        self.study.notice(True, t + 4)
        self.study.notice(False, t + 907)
        self.study.observe(sample(t + 911, 1560000, count + 1))

    def test_off_start_restore_stop(self):
        self.cycle()
        self.assertFalse(list(self.root.iterdir()))
        self.start()
        self.cycle()
        self.assertEqual(len(self.study.reports), 1)
        report = self.study.reports[0]
        self.assertEqual(report["group"], "sleep_cycle")
        self.assertEqual(report["mean_ma"], round(40000 * 3.6 / 911, 2))
        self.assertEqual(report["suspend_delta"], 1)
        restored = ps.Study(self.root)
        self.assertTrue(restored.sync())
        self.assertEqual(restored.reports, [report])
        ps.set_active(self.root, False)
        self.assertFalse(restored.sync())
        self.assertEqual(len(list(self.root.glob("incident-*.jsonl"))), 1)

    def test_awake_requires_contiguous_unplugged_samples(self):
        self.start()
        for n in range(28):
            self.study.observe(sample(n*60, 2000000-n*2000, online="1" if n==10 else "0"))
        self.assertEqual([r["group"] for r in self.study.reports], ["awake"])
        self.assertEqual(self.study.reports[0]["mean_ma"], 120)
        self.assertEqual(self.study.reports[0]["before"]["boot"], 660)

    def test_missing_resume_and_late_worker(self):
        self.start()
        self.study.observe(sample(100, 1800000))
        self.study.notice(True, 110)
        self.study.observe(sample(108, 1800000))
        self.study.observe(sample(1170, 1760000, 3))
        self.assertEqual(len(self.study.reports), 1)
        self.assertEqual(self.study.reports[0]["group"], "sleep_cycle")
        self.assertEqual(self.study.reports[0]["before"]["boot"], 100)

    def test_invalid_counters_times_and_charging_never_produce_mean(self):
        a = ps.point(sample(0, 1800000))
        b = ps.point(sample(915, 1780000, 3))
        for patch in ({"boot": 1}, {"charge_uah": None}, {"charge_uah": 1800001},
                      {"success": 2}, {"success": 4}, {"discharging": False}, {"wall": 90}):
            report = ps.compare(a, {**b, **patch}, "sleep_cycle", {})
            self.assertEqual(report["group"], "inconclusive")
            self.assertNotIn("mean_ma", report)
        self.assertEqual(ps.compare(a,b,"sleep_cycle",{"sleep":200})["reason"],"stale_before_sleep")
        self.assertEqual(ps.compare(a, {**b, "success": 2, "mono": 100}, "awake", {})["reason"], "clocks")

    def test_power_connected_while_entering_sleep_excludes_interval(self):
        self.start()
        self.study.observe(sample(100, 1800000))
        self.study.notice(True, 105)
        self.study.observe(sample(108, 1800000, online="1"))
        self.study.notice(False, 1010)
        self.study.observe(sample(1011, 1760000, 3))
        self.assertEqual(self.study.reports[0]["reason"], "external_power_or_status")
        self.assertNotIn("mean_ma", self.study.reports[0])

    def test_flat_counter_preserves_readings_but_does_not_report_zero_draw(self):
        for target, success in (("awake", 2), ("sleep_cycle", 3)):
            with self.subTest(target=target):
                a = ps.point(sample(0, 4200000))
                b = ps.point(sample(1000, 4200000, success))
                report = ps.compare(a, b, target, {})
                self.assertEqual(report["reason"], "charge_unchanged")
                self.assertEqual(report["after"], b)
                self.assertEqual(report["group"], "inconclusive")
                self.assertNotIn("mean_ma", report)

    def test_missing_wifi_at_both_ends_is_not_a_known_radio_state(self):
        a = ps.point(dict(sample(0, 1800000), wlan_blocks=[]))
        b = ps.point(dict(sample(901, 1750000), wlan_blocks=[]))
        report = ps.compare(a, b, "awake", {})
        self.assertEqual(report["reason"], "wifi_unknown")
        self.assertNotIn("mean_ma", report)

    def test_caps_and_queue_replay_after_restart(self):
        self.start()
        for i in range(5):
            self.cycle(100 + i*1000, 2+i)
        for n in range(1,60):
            self.study.observe(sample(5011+n*60,1500000-n*1000,7))
        target = [r["group"] for r in self.study.reports]
        self.assertEqual(target.count("awake"), 3)
        self.assertEqual(target.count("sleep_cycle"), 3)
        self.assertFalse(self.study.sync())
        files = list(self.root.glob("incident-*.jsonl"))
        files[0].unlink()
        self.assertFalse(ps.Study(self.root).sync())  # recover a missing bundle
        config = {"format":"pomera-diagnostics-v1","site_url":"https://test.invalid",
                  "site_token":"placeholder-0000000000","upload_token":"7"*64}
        up.save_connection(config,self.root)
        rec = wd.Recorder(self.root, automatic=True)
        rec.close()
        queued = up.queued(self.root)
        self.assertEqual(len(queued),len(target))
        marker,result = [json.loads(x) for x in queued[0].read_text().splitlines()]
        self.assertEqual(marker["source"], "automatic_power_study")
        self.assertEqual(marker["event"], "observation_marker")
        self.assertEqual(result["protocol"], 1)
        self.assertEqual(result["event"], "power_study")
        up.set_enabled(False,self.root)
        up.upload_pending(self.root,sender=lambda *_:self.fail("sharing paused"))

    def test_restart_does_not_join_samples_crossing_boots(self):
        self.start()
        self.study.observe(sample(10,1700000))
        self.study.notice(True,12)
        self.study = ps.Study(self.root)
        self.study.notice(False,50)
        self.study.observe(sample(51,1680000,3))
        self.assertFalse(self.study.reports)
        self.assertFalse(self.study.notices)
