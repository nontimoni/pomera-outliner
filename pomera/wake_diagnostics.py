#!/usr/bin/env python3
"""Sleep/display diagnostics with a local Ctrl+Alt+M observation marker.

The monitor uses the application's existing Qt dependencies. Potentially slow
sysfs/display reads run in a disposable subprocess, never in the editor.
No power settings are changed. Input text and manuscripts are not recorded.
"""
import argparse
from collections import deque
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time


MAX_LOG_BYTES = 32 * 1024 * 1024
MAX_WORKER_BYTES = 65536
AUTO_FILE_BYTES = 8 * 1024 * 1024
POWER_HISTORY_BYTES = 128 * 1024
IRQ_NAMES = re.compile(r"lid|power button|tc358|keyboard|gpio0", re.I)


def clocks():
    result = {"utc": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
              "monotonic": time.monotonic()}
    if hasattr(time, "CLOCK_BOOTTIME"):
        result["boottime"] = time.clock_gettime(time.CLOCK_BOOTTIME)
    return result


def elapsed_clock():
    """Include suspend time in the recording limit, when Linux exposes it."""
    if hasattr(time, "CLOCK_BOOTTIME"):
        return time.clock_gettime(time.CLOCK_BOOTTIME)
    return time.monotonic()


def read_value(path):
    try:
        with Path(path).open("r", encoding="utf-8", errors="replace") as stream:
            return stream.read(1024).replace("\x00", "").strip()
    except OSError as error:
        return {"errno": error.errno}


def power_supplies(sys_root):
    """Keep raw system-battery counters, never serials or guessed percentages.

    Linux ABI units: uV, uA, uW, uAh, uWh; capacity is percent. Some Pomera
    gauges report contradictory counters, so do not derive consumption here.
    """
    result = {}
    for device in sorted((sys_root / 'class/power_supply').glob('*'))[:16]:
        kind = read_value(device / 'type')
        if (not isinstance(kind, str) or
                not (kind in ('Battery', 'Mains', 'Wireless') or kind.startswith('USB'))):
            continue
        if read_value(device / 'scope') == 'Device':
            continue
        fields = ('online',)
        if kind == 'Battery':
            fields = ('status', 'present', 'capacity', 'voltage_now', 'current_now',
                      'power_now', 'charge_now', 'charge_full', 'charge_full_design',
                      'energy_now', 'energy_full', 'energy_full_design')
        values = {name: read_value(device / name) for name in fields}
        values['type'] = kind
        result[device.name] = values
        if len(result) >= 8:
            break
    return result


def clock_span(before, after):
    """Separate OS-awake time from suspend using Linux clocks, not wall time.

    CLOCK_BOOTTIME includes suspend; CLOCK_MONOTONIC does not. This cannot
    establish sleep depth, physical power draw or the number of wakeups.
    """
    if not isinstance(before, dict) or not isinstance(after, dict):
        return None
    for point in (before, after):
        for key in ('monotonic', 'boottime'):
            value = point.get(key)
            if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                return None
    awake = after['monotonic'] - before['monotonic']
    elapsed = after['boottime'] - before['boottime']
    if awake < 0 or elapsed < 0 or awake > elapsed + 0.05:
        return None
    awake = min(awake, elapsed)
    return dict(elapsed_seconds=round(elapsed, 3), awake_seconds=round(awake, 3),
                suspended_seconds=round(elapsed - awake, 3))


class PowerIntervals:
    """Retain endpoints over five minutes or across a detected suspend."""
    def __init__(self):
        self.before = None
        self.latest = None

    def finish_before_sleep(self):
        # Use the last completed reading, with its original timestamp. Starting
        # a new Python worker now can leave it frozen until after resume.
        return self.observe(self.latest, force=True)

    def observe(self, state, force=False):
        if not isinstance(state, dict) or not isinstance(state.get('power_supply'), dict):
            return None
        clock = state.get('capture_started')
        capture = clock_span(clock, state.get('capture_finished'))
        # A worker can itself be frozen while collecting a snapshot. Never
        # treat its post-wake counters as a reliable pre-suspend measurement.
        if capture is None or capture['suspended_seconds'] > 0.1 or capture['elapsed_seconds'] > 10:
            return None
        self.latest = state
        after = dict(clock=clock, supplies=state['power_supply'])
        for key in ('wlan_blocks', 'suspend_success'):
            if key in state:
                after[key] = state[key]
        before = self.before
        if before is None:
            self.before = after
            return None
        span = clock_span(before['clock'], clock)
        if span is None:
            self.before = after
            return None
        def connection(point):
            return {name: {key: values.get(key) for key in ('type', 'status', 'present', 'online')}
                    for name, values in point['supplies'].items() if isinstance(values, dict)}
        changed = connection(before) != connection(after)
        if (not force and not changed and span['elapsed_seconds'] < 300
                and span['suspended_seconds'] < 0.5):
            return None
        if span['elapsed_seconds'] <= 0:
            return None
        self.before = after
        return dict(**span, before=before, after=after, supply_state_changed=changed)


class SnapshotCadence:
    def __init__(self):
        self.last = None

    def started(self, now):
        self.last = now

    def due(self, now, automatic, observing):
        interval = 60 if automatic and not observing else 5
        return self.last is None or now - self.last >= interval


def parse_interrupts(text):
    lines = text.splitlines()
    cpus = len(re.findall(r"\bCPU\d+\b", lines[0])) if lines else 0
    result = []
    for line in lines[1:]:
        if not IRQ_NAMES.search(line) or ":" not in line or not cpus:
            continue
        number, rest = line.split(":", 1)
        fields = rest.split()
        if not number.strip().isdigit() or len(fields) <= cpus:
            continue
        try:
            counts = [int(value) for value in fields[:cpus]]
        except ValueError:
            continue
        result.append({"irq": int(number), "counts": counts,
                       "description": " ".join(fields[cpus:])})
    return result


def query(command):
    if shutil.which(command[0]) is None:
        return {"unavailable": command[0]}
    try:
        done = subprocess.run(command, capture_output=True, text=True,
                              timeout=1.5, check=False)
        if done.returncode:
            # Do not collect arbitrary stderr, environment, or user paths.
            return {"exit_code": done.returncode}
        return done.stdout[:8192]
    except subprocess.TimeoutExpired:
        return {"timeout": True}
    except OSError as error:
        return {"errno": error.errno}


def parse_xset(text):
    if not isinstance(text, str):
        return text
    result = {}
    for name, pattern in (
        ("dpms", r"DPMS is (Enabled|Disabled)"),
        ("monitor", r"Monitor is (On|Off|Standby|Suspend)"),
        ("screensaver_timeout", r"timeout:\s*(\d+)"),
    ):
        match = re.search(pattern, text)
        if match:
            result[name] = match.group(1)
    if "does not have the DPMS Extension" in text:
        result["dpms"] = "unsupported"
    return result


class LidQuery:
    """Keep listening to signals when UPower property reads repeatedly fail."""
    def __init__(self):
        self.failures = 0
        self.retry_at = 0

    def observe(self, value, now):
        if type(value) is bool:
            self.failures = 0
            self.retry_at = 0
        elif now >= self.retry_at:
            self.failures += 1
            if self.failures >= 2:
                self.retry_at = now + 900


def wlan_blocks(sys_root):
    """Read only block flags. No wireless addresses, names or scan results."""
    result = []
    for path in sorted((sys_root / 'class/rfkill').glob('rfkill*'))[:16]:
        if read_value(path / 'type') == 'wlan':
            result.append({key: {'0': False, '1': True}.get(str(read_value(path / key)))
                           for key in ('soft', 'hard')})
    return result


def snapshot(sys_root=Path("/sys"), proc_root=Path("/proc"), run=query, *, query_lid=True):
    result = {"capture_started": clocks()}
    result['power_supply'] = power_supplies(sys_root)
    result['wlan_blocks'] = wlan_blocks(sys_root)
    result['suspend_success'] = read_value(sys_root / 'power/suspend_stats/success')
    result["mem_sleep"] = read_value(sys_root / "power/mem_sleep")
    result["gpio_wakeup"] = read_value(sys_root / "devices/platform/gpio-keys/power/wakeup")
    result["pm_wakeup_irq"] = read_value(sys_root / "power/pm_wakeup_irq")
    result["backlight"] = {}
    for device in sorted((sys_root / "class/backlight").glob("*"))[:8]:
        result["backlight"][device.name] = {
            name: read_value(device / name) for name in
            ("brightness", "actual_brightness", "max_brightness", "bl_power")}
    try:
        result["interrupts"] = parse_interrupts((proc_root / "interrupts").read_text())
    except OSError as error:
        result["interrupts"] = {"errno": error.errno}
    result["x11"] = parse_xset(run(["xset", "q"]))
    lid = (run(["busctl", "--system", "get-property", "org.freedesktop.UPower",
                "/org/freedesktop/UPower", "org.freedesktop.UPower", "LidIsClosed"])
           if query_lid else {"skipped": True})
    if isinstance(lid, str):
        result["upower_lid_closed"] = {"b true": True, "b false": False}.get(lid.strip())
    else:
        result["upower_lid_closed"] = lid
    result["capture_finished"] = clocks()
    return result


class ActivityGate:
    """Only the first key after a wake notice or 10 seconds without input."""
    AUTO_SNAPSHOT_IDLE_SECONDS = 60

    def __init__(self):
        self.last = None
        self.pending = None

    def arm(self, reason):
        self.pending = reason

    def accept(self, category, now):
        if category not in ('ordinary', 'shift', 'modifier', 'power'):
            return None
        reason = self.pending
        if reason is None and (self.last is None or now - self.last >= 10):
            reason = 'after_inactivity'
        self.last = now
        self.pending = None
        return reason

    def classify(self, category, now, *, automatic, observing):
        """Keep the first-key record even when no extra snapshots are needed."""
        previous = self.last
        reason = self.accept(category, now)
        if reason is None:
            return None, False
        # Short writing pauses should not start two workers or postpone
        # the next routine sample. Explicit wake signals still take priority.
        capture = (not automatic or observing or reason != 'after_inactivity'
                   or category == 'power' or previous is None
                   or now - previous >= self.AUTO_SNAPSHOT_IDLE_SECONDS)
        return reason, capture


def screen_values(state):
    return {'x11': state.get('x11'), 'backlight': state.get('backlight')}


class Recorder:
    def __init__(self, directory, automatic=False):
        directory = Path(directory).expanduser()
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.automatic = automatic
        self.recent = deque(maxlen=80)
        self.context = deque()
        self.context_bytes = 0
        self.power_history = deque()
        self.power_history_bytes = 0
        self.incident = None
        self.incident_path = None
        self.incident_bytes = 0
        self.incident_until = 0
        self.on_finalized = None
        if automatic:
            self.path = directory / 'auto.jsonl'
            self._open_auto()
        else:
            fd, name = tempfile.mkstemp(prefix="wake-", suffix=".jsonl", dir=directory)
            self.path = Path(name)
            self.stream = os.fdopen(fd, "w", encoding="utf-8")
            self.size = 0
        self.queue_closed()

    def queue_closed(self):
        # On process restart, the previous active bundle is closed as well.
        # Never queue the file currently receiving its 30-second post-context.
        if not (self.path.parent / 'sharing.json').exists():
            return False
        if __package__:
            from . import wake_upload as sharing
        else:
            import wake_upload as sharing
        error = None
        for path in self.path.parent.glob('incident-*.jsonl'):
            if self.incident is not None and path == self.incident_path:
                continue
            try:
                sharing.enqueue(path)
            except (OSError, sharing.SharingError) as exc:
                error = str(exc) if isinstance(exc, sharing.SharingError) else 'local_io_error'
        status = self.path.parent / 'sharing-queue-status.json'
        try:
            previous = sharing.read_json(status)
        except (OSError, sharing.SharingError):
            previous = None
        if previous != {'error': error}:
            try:
                sharing.write_json(status, {'error': error})
            except (OSError, sharing.SharingError):
                pass
        return sharing.upload_due(self.path.parent)

    def _finish_incident(self):
        if self.incident is None:
            return
        self.incident.flush()
        os.fsync(self.incident.fileno())
        self.incident.close()
        self.incident = None
        self.queue_closed()
        if self.on_finalized is not None:
            self.on_finalized()

    def finish_due(self):
        if self.incident is not None and elapsed_clock() >= self.incident_until:
            self._finish_incident()
            return True
        return False

    def _open_auto(self):
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
        os.fchmod(fd, 0o600)
        self.size = os.fstat(fd).st_size
        self.stream = os.fdopen(fd, 'a', encoding='utf-8')

    def _rotate(self):
        paths = [self.path] + [self.path.with_name('auto.jsonl.' + str(i)) for i in range(1, 4)]
        if any(p.is_symlink() or (p.exists() and not p.is_file()) for p in paths):
            raise OSError('記録先が通常のファイルではありません。')
        self.stream.close()
        paths[-1].unlink(missing_ok=True)
        for index in range(2, -1, -1):
            if paths[index].exists():
                paths[index].replace(paths[index + 1])
        self._open_auto()

    def write(self, kind, **data):
        row = {"event": kind, **clocks(), **data}
        line = json.dumps(row, ensure_ascii=False) + "\n"
        size = len(line.encode("utf-8"))
        if self.automatic and self.size + size > AUTO_FILE_BYTES:
            self._rotate()
        if not self.automatic and self.size + size > MAX_LOG_BYTES:
            raise RuntimeError("記録が32 MiBに達したため終了します。")
        self.stream.write(line)
        self.stream.flush()
        self.size += size
        self.context.append(line)
        self.context_bytes += size
        while self.context_bytes > 512 * 1024:
            self.context_bytes -= len(self.context.popleft().encode('utf-8'))
        if kind == 'power_interval':
            self.power_history.append(line)
            self.power_history_bytes += size
            while len(self.power_history) > 288 or self.power_history_bytes > POWER_HISTORY_BYTES:
                self.power_history_bytes -= len(self.power_history.popleft().encode('utf-8'))
        if self.incident is not None:
            if elapsed_clock() >= self.incident_until or self.incident_bytes + size > 1024 * 1024:
                self._finish_incident()
            else:
                self.incident.write(line)
                self.incident.flush()
                self.incident_bytes += size
        if self.automatic and kind in ('start', 'stop', 'prepare_for_sleep', 'lid_notification',
                                       'first_input', 'display_change', 'input_unavailable', 'sampling_gap',
                                       'observation_marker', 'shortcut_unavailable', 'power_interval'):
            self.recent.append(row)
            self._summary()

    def mark(self, requested_at=None):
        now = elapsed_clock()
        if self.incident is not None and now >= self.incident_until:
            self._finish_incident()
        if self.incident is None:
            stamp = datetime.now().strftime('%Y%m%d-%H%M%S-')
            fd, name = tempfile.mkstemp(prefix='incident-' + stamp, suffix='.jsonl', dir=self.path.parent)
            self.incident_path = Path(name)
            self.incident = os.fdopen(fd, 'w', encoding='utf-8')
            current = set(self.context)
            # Keep older power intervals even after ordinary context rotates
            # out; avoid duplicating intervals still present in that context.
            context = ''.join(line for line in self.power_history if line not in current)
            context += ''.join(self.context)
            self.incident.write(context)
            self.incident.flush()
            self.incident_bytes = len(context.encode('utf-8'))
            files = sorted((p for p in self.path.parent.glob('incident-*.jsonl')
                            if p.is_file() and not p.is_symlink()), key=lambda p: p.stat().st_mtime_ns)
            for old in files[:-10]:
                if __package__:
                    from .wake_upload import is_preserved
                else:
                    from wake_upload import is_preserved
                # A queue-full or disk failure must not let normal retention
                # delete the only copy of an unsent observation.
                if not (self.path.parent / 'sharing.json').exists() or is_preserved(old):
                    old.unlink()
        self.incident_until = now + 30
        self.write('observation_marker', incident=self.incident_path.name, requested_at=requested_at)
        return self.incident_path

    def _summary(self):
        text = ['# 復帰の自動記録', '', '時刻は端末の現地時刻。画面の物理的な点灯・復帰原因を確定する記録ではありません。',
                '入力は種類のみ。ordinary=通常キー、shift=Shift、modifier=修飾キー、power=電源関連キー。',
                'この一覧は今回の記録プロセスの直近80イベント。詳細・過去の記録はauto.jsonlとその世代ファイルです。', '']
        for row in self.recent:
            local = datetime.fromisoformat(row['utc']).astimezone().isoformat(timespec='seconds')
            details = {k: v for k, v in row.items() if k not in ('utc', 'monotonic', 'boottime', 'event')}
            text.append('- ' + local + ' ' + row['event'] + ' ' + json.dumps(details, ensure_ascii=False))
        fd, name = tempfile.mkstemp(prefix='.summary-', dir=self.path.parent)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                stream.write('\n'.join(text) + '\n')
            os.replace(name, self.path.parent / 'latest.md')
        finally:
            if os.path.exists(name):
                os.unlink(name)

    def close(self):
        if self.incident is not None:
            self._finish_incident()
        self.stream.close()


def run_monitor(args):
    # Import Qt only in the parent. The worker and tests need just stdlib.
    try:
        from PyQt5.QtCore import QObject, QProcess, QTimer, pyqtSlot, QCoreApplication
        from PyQt5.QtDBus import QDBusConnection
    except ImportError:
        print("アウトライナーで使っているPyQt5とQtDBusが必要です。", file=sys.stderr)
        return 1

    app = QCoreApplication([sys.argv[0]])
    automatic = getattr(args, 'automatic', False)
    recorder = Recorder(args.output_dir, automatic=automatic)
    if __package__:
        from .power_study import Study
    else:
        from power_study import Study
    study = Study(recorder.path.parent)

    class Monitor(QObject):
        def __init__(self):
            super().__init__()
            self.process = None
            self.buffer = bytearray()
            self.timed_out = False
            self.last_tick = time.monotonic()
            self.started = elapsed_clock()
            self.stopped = False
            self.requested = None
            self.activity = ActivityGate()
            self.screen = None
            self.power_intervals = PowerIntervals()
            self.cadence = SnapshotCadence()
            self.lid_query = LidQuery()
            self.sleep_notice = None
            self.after_resume = False
            self.source_stamp = Path(__file__).stat().st_mtime_ns
            self.input_buffer = bytearray()
            self.input_ready = False
            self.input_process = None
            self.last_marker = -10.0
            self.upload_process = None
            self.last_upload = -60.0
            self.upload_deadline = QTimer(self)
            self.upload_deadline.setSingleShot(True)
            self.upload_deadline.setInterval(45000)
            self.upload_deadline.timeout.connect(self.upload_timeout)
            recorder.on_finalized = self.start_upload if automatic else None
            self.timer = QTimer(self)
            self.timer.setInterval(5000)
            self.timer.timeout.connect(self.tick)
            self.deadline = QTimer(self)
            self.deadline.setSingleShot(True)
            self.deadline.setInterval(6000)
            self.deadline.timeout.connect(self.worker_timeout)
            self.bus = QDBusConnection.systemBus()
            self.sleep_signal = bool(self.bus.isConnected() and self.bus.connect(
                "org.freedesktop.login1", "/org/freedesktop/login1",
                "org.freedesktop.login1.Manager", "PrepareForSleep", self.sleep_changed))
            self.lid_signal = bool(self.bus.isConnected() and self.bus.connect(
                "org.freedesktop.UPower", "/org/freedesktop/UPower",
                "org.freedesktop.DBus.Properties", "PropertiesChanged", self.lid_changed))
            self.note("start", kernel=os.uname().release,
                      model=read_value(Path("/sys/firmware/devicetree/base/model")),
                      sleep_signal=self.sleep_signal, lid_signal=self.lid_signal)
            self.timer.start()
            self.take_snapshot("start")
            if automatic:
                self.start_input()
                self.start_upload()

        def start_upload(self):
            if self.stopped or self.upload_process is not None:
                return
            self.last_upload = time.monotonic()
            try:
                if __package__:
                    from .suspend_trace import collect, report_collection_status, TraceError
                else:
                    from suspend_trace import collect, report_collection_status, TraceError
                failures = collect(recorder.path.parent)
                report_collection_status(recorder.path.parent, failures)
                if failures:
                    self.note('suspend_trace_unavailable', failed_results=failures)
            except (OSError, ValueError, KeyError, RuntimeError, TraceError) as error:
                self.note('suspend_trace_unavailable', error=type(error).__name__)
            if not recorder.queue_closed():
                return
            process = QProcess(self)
            process.setStandardOutputFile(os.devnull)
            process.setStandardErrorFile(os.devnull)
            process.finished.connect(self.upload_finished)
            process.errorOccurred.connect(self.upload_error)
            self.upload_process = process
            process.start(sys.executable, [str(Path(__file__).with_name('wake_upload.py').resolve()),
                                           '--directory', str(recorder.path.parent)])
            self.upload_deadline.start()

        def upload_timeout(self):
            if self.upload_process is not None:
                self.upload_process.kill()

        def upload_error(self, error):
            if error == QProcess.FailedToStart:
                self.upload_finished()

        def upload_finished(self, *_):
            self.upload_deadline.stop()
            if self.upload_process is not None:
                self.upload_process.deleteLater()
                self.upload_process = None

        def note(self, kind, **data):
            if self.stopped:
                return
            try:
                recorder.write(kind, **data)
            except (OSError, RuntimeError) as error:
                print(str(error), file=sys.stderr, flush=True)
                self.stopped = True
                QTimer.singleShot(0, app.quit)

        @pyqtSlot(bool)
        def sleep_changed(self, sleeping):
            now = elapsed_clock()
            if automatic:
                try:
                    study.notice(sleeping, now)
                except (OSError, ValueError, RuntimeError) as error:
                    self.note('power_study_unavailable', error=type(error).__name__)
            details = {}
            if sleeping:
                self.sleep_notice = now
            else:
                self.activity.arm('resume_notice')
                self.after_resume = True
                if self.sleep_notice is not None and now >= self.sleep_notice:
                    # Time between notices includes transition costs, not sleep depth.
                    details['notice_elapsed_seconds'] = round(now - self.sleep_notice, 3)
                self.sleep_notice = None
            self.note("prepare_for_sleep", sleeping=sleeping, **details)
            print("スリープ開始通知" if sleeping else "復帰通知を記録しました", flush=True)
            if sleeping and automatic:
                interval = self.power_intervals.finish_before_sleep()
                if interval is not None:
                    self.note('power_interval', **interval)
                return
            self.take_snapshot("sleep" if sleeping else "resume")
            if not sleeping:
                QTimer.singleShot(1000, lambda: self.take_snapshot("resume+1s"))
                QTimer.singleShot(3000, lambda: self.take_snapshot("resume+3s"))
                if automatic:
                    QTimer.singleShot(3000, self.start_upload)

        @pyqtSlot(str, "QVariantMap", "QStringList")
        def lid_changed(self, interface, changed, invalidated):
            if interface == "org.freedesktop.UPower" and type(changed.get("LidIsClosed")) is bool:
                if not changed['LidIsClosed']:
                    self.activity.arm('lid_open_notice')
                self.note("lid_notification", closed=changed["LidIsClosed"])
                self.take_snapshot("lid")

        def tick(self):
            if automatic:
                try:
                    stop = ((recorder.path.parent / 'disabled').exists() or
                            Path(__file__).stat().st_mtime_ns != self.source_stamp)
                except OSError:
                    stop = True
                if stop:
                    app.quit()
                    return
                request = recorder.path.parent / 'marker-request.json'
                if request.is_file() and not request.is_symlink():
                    try:
                        value = json.loads(request.read_text()[:512])
                        requested = value.get('utc')
                        datetime.fromisoformat(requested)
                        request.unlink()
                        self.mark(requested)
                    except (OSError, ValueError, TypeError, AttributeError):
                        self.note('marker_request_invalid')
            now = time.monotonic()
            if automatic and now - self.last_upload >= 60:
                self.start_upload()
            elapsed = now - self.last_tick
            self.last_tick = now
            if elapsed > 10:
                self.note("sampling_gap", seconds=elapsed)
            if not automatic and elapsed_clock() - self.started >= args.seconds:
                self.note("stop", reason="duration")
                app.quit()
                return
            # Finalize at 30 seconds even when the next routine sample is a
            # minute away. The five-second timer also checks stop/marker files.
            try:
                recorder.finish_due()
            except (OSError, RuntimeError) as error:
                self.note('incident_finalize_failed', error=type(error).__name__)
                app.quit()
                return
            if self.cadence.due(now, automatic, recorder.incident is not None):
                self.take_snapshot("periodic")

        def start_input(self):
            self.input_process = QProcess(self)
            self.input_process.setProcessChannelMode(QProcess.SeparateChannels)
            self.input_process.readyReadStandardOutput.connect(self.read_input)
            self.input_process.readyReadStandardError.connect(lambda: self.input_process.readAllStandardError())
            self.input_process.finished.connect(self.input_finished)
            self.input_process.errorOccurred.connect(lambda error: self.note('input_unavailable', error=int(error)))
            self.input_process.start(sys.executable, [str(Path(__file__).resolve()), '--input-watch'])

        def read_input(self):
            self.input_buffer.extend(bytes(self.input_process.readAllStandardOutput()))
            if len(self.input_buffer) > MAX_WORKER_BYTES:
                self.input_buffer.clear()
                self.input_process.kill()
                return
            while b'\n' in self.input_buffer:
                line, _, remainder = self.input_buffer.partition(b'\n')
                self.input_buffer[:] = remainder
                try:
                    value = json.loads(line)
                    if value.get('ready') is True:
                        self.input_ready = True
                        self.note('input_ready', marker_shortcut=value.get('marker_shortcut') is True)
                        if not value.get('marker_shortcut'):
                            self.note('shortcut_unavailable')
                            self.notify('Ctrl＋Alt＋Mを登録できません。Linuxメニューの「復帰の症状を記録」を使えます。')
                        continue
                    if value.get('marker') is True:
                        self.mark()
                        continue
                    category = value.get('category')
                    observed = value.get('monotonic')
                    if not isinstance(observed, (int, float)):
                        continue
                    reason, capture = self.activity.classify(
                        category, observed, automatic=automatic, observing=recorder.incident is not None)
                    if reason:
                        self.note('first_input', category=category, reason=reason,
                                  observed_monotonic=observed)
                    if capture:
                        self.take_snapshot('first_input')
                        QTimer.singleShot(1000, lambda: self.take_snapshot('first_input+1s'))
                except (ValueError, AttributeError):
                    continue

        def notify(self, message):
            program = shutil.which('notify-send')
            if program:
                QProcess.startDetached(program, ['-a', 'Pomera', '-t', '3000', message])

        def mark(self, requested_at=None):
            now = time.monotonic()
            if now - self.last_marker < 2:
                return
            self.last_marker = now
            try:
                recorder.mark(requested_at)
            except (OSError, RuntimeError) as error:
                self.notify('復帰の診断記録を保存できません。')
                self.note('marker_failed', error=type(error).__name__)
                return
            self.notify('復帰の症状を記録しました')
            self.take_snapshot('observation_marker')
            for delay in (1000, 3000, 10000, 25000):
                QTimer.singleShot(delay, lambda: self.take_snapshot('after_observation'))

        def input_finished(self, code, status):
            self.note('input_unavailable', exit_code=code)
            if not self.input_ready and not self.stopped:
                self.notify('Ctrl＋Alt＋Mを利用できません。Linuxメニューの「復帰の症状を記録」を使えます。')
            # The X session ended: desktop autostart will use the next DISPLAY.
            if self.input_ready and not self.stopped:
                app.quit()

        def take_snapshot(self, reason):
            if self.stopped:
                return
            if self.process is not None:
                # Preserve the request while an older read completes. Never
                # accumulate workers if a kernel sysfs read is stuck.
                self.note("snapshot_deferred", reason=reason)
                self.requested = reason
                return
            self.requested = None
            self.cadence.started(time.monotonic())
            self.buffer.clear()
            self.timed_out = False
            process = QProcess(self)
            process.setProcessChannelMode(QProcess.MergedChannels)
            process.readyReadStandardOutput.connect(self.read_worker)
            after_resume = self.after_resume
            process.finished.connect(lambda code, status: self.worker_finished(
                code, status, reason, after_resume))
            process.errorOccurred.connect(self.worker_error)
            self.process = process
            self.note("snapshot_requested", reason=reason)
            args = [str(Path(__file__).resolve()), "--snapshot"]
            if automatic and time.monotonic() < self.lid_query.retry_at:
                args.append("--skip-lid-query")
            process.start(sys.executable, args)
            self.deadline.start()

        def read_worker(self):
            if self.process is not None:
                self.buffer.extend(bytes(self.process.readAllStandardOutput()))
                if len(self.buffer) > MAX_WORKER_BYTES:
                    self.worker_timeout()

        def worker_timeout(self):
            if self.process is not None and not self.timed_out:
                self.timed_out = True
                self.note("snapshot_timeout")
                self.process.kill()

        def worker_error(self, error):
            if error == QProcess.FailedToStart and self.process is not None:
                self.note("snapshot_start_failed")
                self.deadline.stop()
                self.process.deleteLater()
                self.process = None

        def worker_finished(self, code, status, reason, after_resume):
            self.deadline.stop()
            self.read_worker()
            if not self.timed_out and code == 0 and status == QProcess.NormalExit:
                try:
                    value = json.loads(self.buffer)
                    self.note("snapshot", reason=reason, state=value)
                    if automatic:
                        try:
                            study.observe(value)
                        except (OSError, ValueError, RuntimeError) as error:
                            self.note('power_study_unavailable', error=type(error).__name__)
                    lid = value.get('upower_lid_closed')
                    if automatic and lid != {'skipped': True}:
                        self.lid_query.observe(lid, time.monotonic())
                    # A worker launched before resume can finish after the notice.
                    # Only a new sample may consume the post-resume request.
                    interval = self.power_intervals.observe(
                        value, force=after_resume or reason == 'observation_marker')
                    if after_resume and interval is not None:
                        self.after_resume = False
                    if interval is not None:
                        self.note('power_interval', **interval)
                    screen = screen_values(value)
                    if screen != self.screen:
                        self.screen = screen
                        self.note('display_change', state=screen)
                except (ValueError, UnicodeError):
                    self.note("snapshot_invalid")
            elif not self.timed_out:
                self.note("snapshot_failed", exit_code=code)
            process = self.process
            self.process = None
            if process is not None:
                process.deleteLater()
            if self.requested is not None:
                reason = self.requested
                QTimer.singleShot(0, lambda: self.take_snapshot(reason))

        def close(self):
            self.timer.stop()
            self.deadline.stop()
            self.note("stop", reason="exit")
            self.stopped = True
            recorder.on_finalized = None
            self.upload_deadline.stop()
            if self.upload_process is not None:
                self.upload_process.kill()
                self.upload_process.waitForFinished(200)
            if self.input_process is not None:
                self.input_process.kill()
                self.input_process.waitForFinished(200)
            if self.process is not None:
                self.process.kill()
                self.process.waitForFinished(200)

    monitor = Monitor()
    print("記録中です。ターミナルを閉じずに、普段どおり使ってください。", flush=True)
    print("蓋は閉じて構いません。" + ("自動記録はLinuxメニューで停止できます。" if automatic else
          "終了：このターミナルでCtrl+C（最長24時間）。"), flush=True)
    print("記録ファイル：" + str(recorder.path), flush=True)
    if not monitor.sleep_signal:
        print("注意：復帰通知を購読できません。画面状態の定期記録のみ続けます。", flush=True)
    # Let Python process SIGINT even when Qt is otherwise idle.
    import signal
    signal.signal(signal.SIGINT, lambda *_: app.quit())
    pulse = QTimer()
    # Automatic mode already has a five-second control timer. Avoid four
    # otherwise idle wakeups per second solely to service terminal SIGINT.
    if not automatic:
        pulse.start(250)
    pulse.timeout.connect(lambda: None)
    try:
        return app.exec_()
    finally:
        monitor.close()
        recorder.close()
        print("記録を終了しました：" + str(recorder.path), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--skip-lid-query", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--input-watch", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--automatic", action="store_true", help="バックグラウンド自動記録（世代管理あり）")
    parser.add_argument("--seconds", type=int, default=86400,
                        help="記録時間（秒、最大86400。通常は指定不要）")
    parser.add_argument("--output-dir", default=str(Path.home() / "pomera-wake-logs"))
    args = parser.parse_args()
    if not sys.platform.startswith("linux"):
        parser.error("Linux専用の診断です。")
    if args.snapshot:
        print(json.dumps(snapshot(query_lid=not args.skip_lid_query), ensure_ascii=False))
        return 0
    if args.input_watch:
        try:
            if __package__:
                from .wake_input import watch
            else:
                from wake_input import watch
            return watch()
        except (OSError, AttributeError):
            return 1
    if not 1 <= args.seconds <= 86400:
        parser.error("--secondsは1〜86400です。")
    if not args.automatic:
        return run_monitor(args)
    import fcntl
    directory = Path(args.output_dir).expanduser()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(directory / '.recorder.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        # An older recorder notices an application update within five seconds.
        # Wait only in this detached process, never in the editor's GUI.
        for attempt in range(41):
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if attempt == 40:
                    return 0
                time.sleep(0.2)
        if (directory / 'disabled').exists():
            return 0
        return run_monitor(args)
    finally:
        os.close(fd)


if __name__ == "__main__":
    raise SystemExit(main())
