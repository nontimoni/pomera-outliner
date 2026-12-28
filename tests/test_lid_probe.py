"""Only temporary sysfs files and simulated D-Bus replies, never host power."""
import io
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from pomera import lid_probe


class LidProbeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.model = self.root / "firmware/devicetree/base/model"
        self.model.parent.mkdir(parents=True)
        self.model.write_bytes(b"King Jim Pomera DM200\0")
        self.power = self.root / "class/power_supply"
        for name, value in (("AC/online", b"0\n"), ("USB/online", b"0\n"),
                            ("BATTERY/present", b"1\n"), ("BATTERY/status", b"Discharging\n")):
            path = self.power / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(value)
        self.answers = {"NameHasOwner": b"b true\n", "LidIsClosed": b"b true\n",
                        "LidClosed": b"b true\nb false\n"}
        run = patch("pomera.lid_probe.subprocess.run", side_effect=self.reply)
        self.run = run.start()
        self.addCleanup(run.stop)

    def reply(self, args, **kwargs):
        self.assertEqual(args[0], "/usr/bin/busctl")
        self.assertIn("--system", args)
        self.assertIn("--auto-start=no", args)
        self.assertIn("--allow-interactive-authorization=no", args)
        self.assertTrue(kwargs["check"])
        self.assertFalse(kwargs.get("shell", False))
        self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
        self.assertGreater(kwargs["timeout"], 0)
        self.assertLessEqual(kwargs["timeout"], 1)
        if "call" in args:
            self.assertEqual(args[args.index("call"):], [
                "call", "org.freedesktop.DBus", "/org/freedesktop/DBus",
                "org.freedesktop.DBus", "NameHasOwner", "s", "org.freedesktop.UPower"])
            key = "NameHasOwner"
        elif "LidIsClosed" in args:
            self.assertEqual(args[args.index("get-property"):], [
                "get-property", "org.freedesktop.UPower", "/org/freedesktop/UPower",
                "org.freedesktop.UPower", "LidIsClosed"])
            key = "LidIsClosed"
        else:
            self.assertEqual(args[args.index("get-property"):], [
                "get-property", "org.freedesktop.login1", "/org/freedesktop/login1",
                "org.freedesktop.login1.Manager", "LidClosed", "PreparingForSleep"])
            key = "LidClosed"
        result = self.answers[key]
        if isinstance(result, Exception):
            raise result
        return subprocess.CompletedProcess(args, 0, result)

    def test_closed_on_battery_with_and_without_upower(self):
        self.assertEqual(lid_probe.probe(self.root), "closed")
        self.assertEqual(self.run.call_count, 3)
        self.answers["NameHasOwner"] = b"b false\n"
        self.answers["LidIsClosed"] = AssertionError("must not activate UPower")
        self.assertEqual(lid_probe.probe(self.root), "closed")
        self.assertEqual(self.run.call_count, 5)

    def test_standalone_script_prints_only_one_token(self):
        read = Path.read_bytes

        def simulated(path):
            return read(self.root / path.relative_to("/sys"))

        with patch.object(Path, "read_bytes", simulated), patch("sys.stdout", new=io.StringIO()) as out:
            runpy.run_path(lid_probe.__file__, run_name="__main__")
            self.assertEqual(out.getvalue(), "closed\n")

    def test_contradictions_and_preparation_prevent_another_request(self):
        self.answers["LidClosed"] = b"b true\nb true\n"
        self.assertEqual(lid_probe.probe(self.root), "preparing")
        self.answers["LidClosed"] = b"b false\nb false\n"
        self.assertEqual(lid_probe.probe(self.root), "unknown")
        self.answers["LidIsClosed"] = b"b false\n"
        self.answers["LidClosed"] = b"b true\nb false\n"
        self.assertEqual(lid_probe.probe(self.root), "unknown")
        self.answers["LidClosed"] = b"b false\nb false\n"
        (self.power / "BATTERY/status").unlink()
        self.assertEqual(lid_probe.probe(self.root), "open")

    def test_known_external_supply_is_distinct_from_incomplete_power_fields(self):
        for name in ("AC/online", "USB/online"):
            path = self.power / name
            path.write_bytes(b"1\n")
            self.assertEqual(lid_probe.probe(self.root), "external")
            path.write_bytes(b"0\n")
        for name, bad in (("AC/online", b""), ("USB/online", b"false"),
                          ("BATTERY/present", b"0"), ("BATTERY/status", b"Charging"),
                          ("BATTERY/status", b"Unknown")):
            with self.subTest(name=name, value=bad):
                path = self.power / name
                original = path.read_bytes()
                path.write_bytes(bad)
                self.assertEqual(lid_probe.probe(self.root), "unknown")
                path.unlink()
                self.assertEqual(lid_probe.probe(self.root), "unknown")
                path.write_bytes(original)

    def test_malformed_missing_and_failed_replies_are_inconclusive(self):
        for key, valid in self.answers.copy().items():
            for bad in (b"", valid + b"b true\n", b"true\n", b"b 1\n",
                        FileNotFoundError(), subprocess.CalledProcessError(1, "busctl"),
                        subprocess.TimeoutExpired("busctl", 1)):
                with self.subTest(key=key, reply=bad):
                    self.answers[key] = bad
                    self.assertEqual(lid_probe.probe(self.root), "unknown")
            self.answers[key] = valid
        self.answers["LidClosed"] = b"b true\n"
        self.assertEqual(lid_probe.probe(self.root), "unknown")

    def test_late_results_are_discarded_even_after_successful_reads(self):
        with patch.object(lid_probe, "_now", side_effect=[0, 0, 0.5, 1.5, 40]):
            self.assertEqual(lid_probe.probe(self.root), "unknown")
            self.assertEqual(self.run.call_args.kwargs["timeout"], 0.5)
        self.run.reset_mock()
        with patch.object(lid_probe, "_now", side_effect=[0, 0, 3]):
            self.assertEqual(lid_probe.probe(self.root), "unknown")
            self.assertEqual(self.run.call_count, 1)

    def test_other_or_unidentified_hardware_never_queries_bus(self):
        self.model.write_bytes(b"King Jim Pomera DM2000\0")
        self.assertEqual(lid_probe.probe(self.root), "unknown")
        self.model.unlink()
        self.assertEqual(lid_probe.probe(self.root), "unknown")
        self.run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
