"""Synthetic diagnostics only. No real key injection, grabs, or suspend."""
import contextlib
import ctypes as C
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from pomera import wake_diagnostics as wake, wake_input as inputs, wake_service as service


class AutomaticWakeTests(unittest.TestCase):
    def test_input_gate_does_not_store_typing_sequence(self):
        gate = wake.ActivityGate()
        self.assertEqual(gate.accept('ordinary', 10), 'after_inactivity')
        for t in range(11, 30):
            self.assertIsNone(gate.accept('ordinary', t))
        gate.arm('resume_notice')
        self.assertEqual(gate.accept('shift', 30), 'resume_notice')
        self.assertIsNone(gate.accept('ordinary', 31))
        self.assertEqual(gate.accept('power', 45), 'after_inactivity')
        self.assertIsNone(gate.accept('private text', 80))

    def test_short_writing_pauses_keep_first_key_records_and_routine_samples(self):
        gate = wake.ActivityGate()
        cadence = wake.SnapshotCadence()
        records, snapshots, periodic = [], [], []
        # One hour, a key every twelve seconds, normal five-second control ticks.
        for now in range(3600):
            if now % 12 == 0:
                reason, capture = gate.classify('ordinary', now, automatic=True, observing=False)
                if reason:
                    records.append(now)
                if capture:
                    snapshots.extend((now, now + 1))
            if now in snapshots:
                cadence.started(now)
            if now % 5 == 0 and cadence.due(now, automatic=True, observing=False):
                periodic.append(now)
                cadence.started(now)
        self.assertEqual(len(records), 300)
        self.assertEqual(snapshots, [0, 1])
        self.assertEqual(periodic, list(range(65, 3600, 60)))

    def test_input_capture_preserves_diagnostic_and_long_idle_cases(self):
        gate = wake.ActivityGate()
        def key(now, category='ordinary', *, automatic=True, observing=False):
            return gate.classify(category, now, automatic=automatic, observing=observing)

        detail = ('after_inactivity', True)
        self.assertEqual(key(0), detail)
        self.assertEqual(key(9), (None, False))
        self.assertEqual(key(19, 'shift'), ('after_inactivity', False))
        self.assertEqual(key(78, 'modifier'), ('after_inactivity', False))
        self.assertEqual(key(138), detail)
        self.assertEqual(key(148, 'power'), detail)
        self.assertEqual(key(158, observing=True), detail)
        self.assertEqual(key(168, automatic=False), detail)
        gate.arm('resume_notice')
        self.assertEqual(key(169, 'private text'), (None, False))
        self.assertEqual(key(170), ('resume_notice', True))
        self.assertEqual(key(171), (None, False))
        gate.arm('lid_open_notice')
        self.assertEqual(key(172, 'shift'), ('lid_open_notice', True))

    def test_key_identity_collapses_before_logging(self):
        for symbol in (ord('a'), ord('z'), ord('1'), 0xFF0D, 0):
            self.assertEqual(inputs.category(symbol), 'ordinary')
        self.assertEqual(inputs.category(0xFFE1), 'shift')
        self.assertEqual(inputs.category(0xFFE3), 'modifier')
        self.assertEqual(inputs.category(0x1008FF2A), 'power')
        for locks in (0, 2, 16, 18):
            self.assertTrue(inputs.is_marker(58, 12 | locks, 58))
        for key, state in ((57, 12), (58, 0), (58, 4), (58, 8), (58, 13), (58, 76)):
            self.assertFalse(inputs.is_marker(key, state, 58))

    def test_xlib_layout_uses_native_pointer_and_long_width(self):
        if C.sizeof(C.c_void_p) == 8:
            self.assertEqual(inputs.RawPrefix.detail.offset, 56)
            self.assertEqual(inputs.Cookie.data.offset, 48)
            self.assertEqual(inputs.KeyEvent.keycode.offset, 84)
        else:
            self.assertEqual(inputs.RawPrefix.detail.offset, 36)
            self.assertEqual(inputs.Cookie.data.offset, 28)
            self.assertEqual(inputs.KeyEvent.keycode.offset, 52)
        self.assertGreaterEqual(C.sizeof(inputs.Event), C.sizeof(inputs.KeyEvent))

    def test_rotation_bounded_and_preserves_manual_logs(self):
        with tempfile.TemporaryDirectory() as root, patch.object(wake, 'AUTO_FILE_BYTES', 350):
            manual = Path(root) / 'wake-manual.jsonl'
            manual.write_text('keep')
            recorder = wake.Recorder(root, automatic=True)
            for i in range(20):
                recorder.write('fixture', number=i, data='x' * 120)
            recorder.close()
            files = list(Path(root).glob('auto.jsonl*'))
            self.assertEqual(len(files), 4)
            for file in files:
                self.assertLessEqual(file.stat().st_size, 350)
                self.assertEqual(stat.S_IMODE(file.stat().st_mode), 0o600)
                for line in file.read_text().splitlines():
                    json.loads(line)
            self.assertEqual(manual.read_text(), 'keep')

    def test_marker_preserves_before_and_after_and_retains_ten_incidents(self):
        with tempfile.TemporaryDirectory() as root, patch.object(wake, 'elapsed_clock', return_value=10) as clock:
            recorder = wake.Recorder(root, automatic=True)
            recorder.write('fixture', phase='before')
            first = recorder.mark()
            clock.return_value = 12
            recorder.write('fixture', phase='after')
            rows = [json.loads(line) for line in first.read_text().splitlines()]
            self.assertEqual([r['event'] for r in rows], ['fixture', 'observation_marker', 'fixture'])
            self.assertEqual(rows[0]['phase'], 'before')
            self.assertEqual(rows[-1]['phase'], 'after')
            clock.return_value = 41
            recorder.write('fixture', phase='outside_window')
            self.assertNotIn('outside_window', first.read_text())
            for i in range(11):
                clock.return_value = 100 + i * 31
                recorder.mark()
            recorder.close()
            self.assertEqual(len(list(Path(root).glob('incident-*.jsonl'))), 10)
            self.assertFalse(first.exists())
            self.assertIn('observation_marker', (Path(root) / 'latest.md').read_text())

    def test_auto_log_rejects_symlink(self):
        with tempfile.TemporaryDirectory() as root:
            target = Path(root) / 'unrelated'
            target.write_text('keep')
            (Path(root) / 'auto.jsonl').symlink_to(target)
            with self.assertRaises(OSError):
                wake.Recorder(root, automatic=True)
            self.assertEqual(target.read_text(), 'keep')

    def test_disabled_preference_survives_launch_and_desktop_is_quoted(self):
        with tempfile.TemporaryDirectory() as root, \
             patch.object(service, 'log_directory', return_value=Path(root) / 'logs'), \
             patch.object(service, 'desktop_file', return_value=Path(root) / 'autostart/recorder.desktop'), \
             patch.object(service, 'supported', return_value=True), \
             patch.object(service, 'command', return_value=['/path with spaces/python', '/app/record.py', '--automatic']), \
             patch.object(service.subprocess, 'Popen') as spawn:
            service.set_enabled(False)
            self.assertFalse(service.ensure_running())
            spawn.assert_not_called()
            self.assertIn('Hidden=true', service.desktop_file().read_text())
            service.set_enabled(True)
            self.assertTrue(service.ensure_running())
            self.assertNotIn('Hidden=true', service.desktop_file().read_text())
            self.assertIn('"/path with spaces/python"', service.desktop_file().read_text())
            self.assertTrue(spawn.call_args.kwargs['start_new_session'])
            service.request_marker()
            self.assertIn('utc', json.loads((service.log_directory() / 'marker-request.json').read_text()))

    def test_unrelated_autostart_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as root:
            file = Path(root) / 'other.desktop'
            file.write_text('unrelated')
            with patch.object(service, 'desktop_file', return_value=file):
                with self.assertRaises(service.SetupError):
                    service.configure(True)
            self.assertEqual(file.read_text(), 'unrelated')

    def test_other_hardware_does_not_install_or_spawn(self):
        with patch.object(service, 'supported', return_value=False), \
             patch.object(service, 'configure') as configure, \
             patch.object(service.subprocess, 'Popen') as spawn:
            self.assertFalse(service.ensure_running())
            configure.assert_not_called()
            spawn.assert_not_called()

    def test_passive_grab_is_only_marker_and_conflict_rolls_it_back(self):
        class Function:
            def __init__(self, fn): self.fn = fn
            def __call__(self, *args): return self.fn(*args)
        for conflict in (False, True):
            calls, state = [], {'next': 0, 'handler': None}
            def next_event(display, event):
                if state['next']:
                    raise StopIteration()
                state['next'] += 1
                key = inputs.KeyEvent(type=2, state=12, keycode=58)
                C.memmove(event, C.byref(key), C.sizeof(key))
                return 0
            def set_handler(handler):
                old, state['handler'] = state['handler'], handler
                return old
            def sync(*_):
                if conflict and state['handler']:
                    C.cast(state['handler'], C.CFUNCTYPE(C.c_int, C.c_void_p, C.c_void_p))(None, None)
                return 0
            functions = {
                'XOpenDisplay': lambda *_: 1, 'XDefaultRootWindow': lambda *_: 2,
                'XQueryExtension': lambda *_: 1, 'XIQueryVersion': lambda *_: 0,
                'XISelectEvents': lambda *_: 0, 'XNextEvent': next_event,
                'XKeysymToKeycode': lambda *_: 58, 'XSetErrorHandler': set_handler,
                'XSync': sync,
            }
            class Library:
                def __getattr__(self, name):
                    def call(*args):
                        calls.append((name, args))
                        return functions.get(name, lambda *_: 0)(*args)
                    value = Function(call)
                    setattr(self, name, value)
                    return value
            library = Library()
            output = io.StringIO()
            with patch.object(inputs.C, 'CDLL', return_value=library), contextlib.redirect_stdout(output):
                with self.assertRaises(StopIteration):
                    inputs.watch()
            rows = [json.loads(line) for line in output.getvalue().splitlines()]
            self.assertEqual(rows[0]['marker_shortcut'], not conflict)
            self.assertEqual(len(rows), 1 if conflict else 2)
            if not conflict:
                self.assertEqual(rows[1], {'marker': True})
            grabs = [args for name, args in calls if name == 'XGrabKey']
            self.assertEqual([args[2] for args in grabs], [12, 14, 28, 30])
            self.assertTrue(all(args[1] == 58 and args[4:] == (0, 1, 1) for args in grabs))
            self.assertFalse(any(name == 'XGrabKeyboard' for name, _ in calls))
            self.assertEqual(sum(name == 'XUngrabKey' for name, _ in calls), 4 if conflict else 0)

    @unittest.skipUnless(importlib.util.find_spec('PyQt5'), 'requires Qt')
    def test_automatic_monitor_handles_marker_then_stops_on_preference(self):
        program = r'''
import argparse
from pathlib import Path
import sys
from unittest.mock import patch
from PyQt5.QtCore import QTimer
from pomera import wake_diagnostics as wake
root = Path(sys.argv[1])
worker = root / 'worker.py'
worker.write_text('import sys,time,json\n'
    'if "--input-watch" in sys.argv:\n'
    ' print(json.dumps({"ready":True,"marker_shortcut":True}),flush=True)\n'
    ' time.sleep(0.3)\n'
    ' print(json.dumps({"marker":True}),flush=True)\n'
    ' time.sleep(20)\n'
    'else:\n'
    ' from pathlib import Path\n'
    ' path = Path(__file__).with_name("counter")\n'
    ' count = int(path.read_text()) if path.exists() else 0\n'
    ' path.write_text(str(count + 1))\n'
    ' clock = {"monotonic":100+300*count,"boottime":100+18300*count}\n'
    ' print(json.dumps({"capture_started":clock,"capture_finished":clock,\n'
    ' "power_supply":{"BATTERY":{"type":"Battery","capacity":"100"}},\n'
    ' "x11":{"monitor":"Off"},"backlight":{}}))\n')
original = wake.Recorder
class Recorder(original):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        QTimer.singleShot(1800, lambda: (root / 'disabled').write_text('disabled'))
with patch.object(wake, '__file__', str(worker)), patch.object(wake, 'Recorder', Recorder), \
     patch.object(wake.shutil, 'which', return_value=None):
    raise SystemExit(wake.run_monitor(argparse.Namespace(output_dir=root, seconds=1, automatic=True)))
'''
        with tempfile.TemporaryDirectory() as root:
            result = subprocess.run([sys.executable, '-c', program, root],
                cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)
            rows = [json.loads(line) for line in (Path(root) / 'auto.jsonl').read_text().splitlines()]
            self.assertIn('observation_marker', [r['event'] for r in rows])
            self.assertEqual(rows[-1]['event'], 'stop')
            files = list(Path(root).glob('incident-*.jsonl'))
            self.assertEqual(len(files), 1)
            incident = [json.loads(line) for line in files[0].read_text().splitlines()]
            self.assertIn('snapshot', [r['event'] for r in incident])
            self.assertIn('observation_marker', [r['event'] for r in incident])
            power = [r for r in incident if r['event'] == 'power_interval']
            self.assertTrue(power)
            self.assertEqual(power[0]['awake_seconds'], 300)
            self.assertEqual(power[0]['suspended_seconds'], 18000)


if __name__ == '__main__':
    unittest.main()
