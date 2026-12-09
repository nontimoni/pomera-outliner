"""Synthetic state only; never suspend or alter the test host's display."""
import importlib.util
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


spec = importlib.util.spec_from_file_location(
    "record_wake", Path(__file__).resolve().parents[1] / "pomera/wake_diagnostics.py")
wake = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wake)

INTERRUPTS = """           CPU0       CPU1       CPU2       CPU3
 101:          4          0          0          0 gpio 2 Edge Power Button
 102:          7          1          0          0 gpio 20 Edge Lid Switch
 103:         19          1          0          0 tc3589x 6 Edge tc3589x-keypad
 104:         99          2          0          0 unrelated private-driver
"""
XSET = """Screen Saver:
  timeout:  600    cycle: 600
Font Path: /private/example-not-for-log
DPMS (Energy Star):
  DPMS is Enabled
  Monitor is Off
"""


class WakeRecorderTests(unittest.TestCase):
    def test_irq_cpu_columns_and_filter(self):
        values = wake.parse_interrupts(INTERRUPTS)
        self.assertEqual([row["irq"] for row in values], [101, 102, 103])
        self.assertEqual(values[1]["counts"], [7, 1, 0, 0])
        self.assertNotIn("private-driver", json.dumps(values))

    def test_inaccessible_or_malformed_interrupts(self):
        self.assertEqual(wake.parse_interrupts(""), [])
        self.assertEqual(wake.parse_interrupts("CPU0\n71: bad Lid Switch"), [])
        self.assertEqual(wake.parse_interrupts("CPU0\nErr: 0 Lid Switch"), [])

    def test_xset_extracts_only_screen_state(self):
        self.assertEqual(wake.parse_xset(XSET), {
            "dpms": "Enabled", "monitor": "Off", "screensaver_timeout": "600"})
        self.assertNotIn("private", json.dumps(wake.parse_xset(XSET)))
        self.assertEqual(wake.parse_xset({"exit_code": 1}), {"exit_code": 1})

    def test_snapshot_missing_optional_attribute_and_lit_state(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            sys_root, proc_root = root / "sys", root / "proc"
            content = {
                sys_root / "power/mem_sleep": "[s2idle]\n",
                sys_root / "devices/platform/gpio-keys/power/wakeup": "enabled\n",
                sys_root / "class/backlight/backlight/brightness": "0\n",
                sys_root / "class/backlight/backlight/bl_power": "4\n",
                proc_root / "interrupts": INTERRUPTS,
            }
            for path, value in content.items():
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(value)
            result = wake.snapshot(sys_root, proc_root,
                                   lambda cmd: XSET if cmd[0] == "xset" else "b false\n")
            self.assertEqual(result["pm_wakeup_irq"], {"errno": 2})
            self.assertIs(result["upower_lid_closed"], False)
            self.assertEqual(result["backlight"]["backlight"]["brightness"], "0")
            self.assertEqual(result["x11"]["monitor"], "Off")
            for path, value in content.items():
                self.assertEqual(path.read_text(), value)

    def test_query_timeout_does_not_include_command_output(self):
        with patch.object(wake.shutil, "which", return_value="/example/tool"):
            with patch.object(wake.subprocess, "run", side_effect=subprocess.TimeoutExpired("tool", 1)):
                self.assertEqual(wake.query(["tool"]), {"timeout": True})
            with patch.object(wake.subprocess, "run", return_value=subprocess.CompletedProcess(
                    ["tool"], 1, "private stdout", "private stderr")):
                self.assertEqual(wake.query(["tool"]), {"exit_code": 1})

    def test_recorder_private_and_no_overwrite(self):
        with tempfile.TemporaryDirectory() as directory:
            first = wake.Recorder(directory)
            second = wake.Recorder(directory)
            try:
                first.write("example", value="試験")
                self.assertNotEqual(first.path, second.path)
                self.assertEqual(stat.S_IMODE(first.path.stat().st_mode), 0o600)
                line = json.loads(first.path.read_text())
                self.assertEqual(line["event"], "example")
                self.assertEqual(line["value"], "試験")
                self.assertIn("monotonic", line)
                before = first.path.read_bytes()
                with patch.object(wake, "MAX_LOG_BYTES", first.size):
                    with self.assertRaises(RuntimeError):
                        first.write("overflow")
                self.assertEqual(first.path.read_bytes(), before)
            finally:
                first.close()
                second.close()

    @unittest.skipUnless(importlib.util.find_spec("PyQt5"), "requires application's Qt")
    def test_monitor_records_notifications_and_exits(self):
        # Synthetic callbacks and worker output exercise the real Qt event loop
        # without a system bus, display changes, or a suspend request.
        program = r'''
import argparse
from pathlib import Path
import sys
from unittest.mock import patch
from PyQt5.QtCore import QTimer
from PyQt5.QtDBus import QDBusConnection
from pomera import wake_diagnostics as wake
root = Path(sys.argv[1])
worker = root / 'worker.py'
worker.write_text('print(\'{"synthetic": true}\')\n')
class Bus:
    def isConnected(self):
        return True
    def connect(self, service, path, interface, name, callback):
        if name == 'PrepareForSleep':
            QTimer.singleShot(100, lambda: callback(True))
            QTimer.singleShot(200, lambda: callback(False))
        else:
            QTimer.singleShot(300, lambda: callback(
                'org.freedesktop.UPower', {'LidIsClosed': False}, []))
        return True
with patch.object(QDBusConnection, 'systemBus', return_value=Bus()), \
     patch.object(wake, '__file__', str(worker)):
    raise SystemExit(wake.run_monitor(argparse.Namespace(output_dir=root, seconds=1)))
'''
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run([sys.executable, "-c", program, directory],
                                    cwd=Path(__file__).resolve().parents[1],
                                    capture_output=True, text=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)
            files = list(Path(directory).glob("wake-*.jsonl"))
            self.assertEqual(len(files), 1)
            rows = [json.loads(line) for line in files[0].read_text().splitlines()]
            self.assertEqual([r["sleeping"] for r in rows
                              if r["event"] == "prepare_for_sleep"], [True, False])
            notices = [r for r in rows if r["event"] == "prepare_for_sleep"]
            self.assertNotIn("notice_elapsed_seconds", notices[0])
            self.assertGreaterEqual(notices[1]["notice_elapsed_seconds"], 0)
            self.assertEqual([r["closed"] for r in rows
                              if r["event"] == "lid_notification"], [False])
            snapshots = [r for r in rows if r["event"] == "snapshot"]
            self.assertGreaterEqual(len(snapshots), 2)
            self.assertTrue(all(r["state"] == {"synthetic": True} for r in snapshots))
            self.assertEqual(rows[-1]["event"], "stop")


if __name__ == "__main__":
    unittest.main()
