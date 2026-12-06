#!/usr/bin/env python3
"""Read-only sleep/display recorder. No power requests or input-event capture.

The monitor uses the application's existing Qt dependencies. Potentially slow
sysfs/display reads run in a disposable subprocess, never in the editor.
"""
import argparse
from datetime import datetime, timezone
import json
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


def snapshot(sys_root=Path("/sys"), proc_root=Path("/proc"), run=query):
    result = {"capture_started": clocks()}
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
    lid = run(["busctl", "--system", "get-property", "org.freedesktop.UPower",
               "/org/freedesktop/UPower", "org.freedesktop.UPower", "LidIsClosed"])
    if isinstance(lid, str):
        result["upower_lid_closed"] = {"b true": True, "b false": False}.get(lid.strip())
    else:
        result["upower_lid_closed"] = lid
    result["capture_finished"] = clocks()
    return result


class Recorder:
    def __init__(self, directory):
        directory = Path(directory).expanduser()
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix="wake-", suffix=".jsonl", dir=directory)
        self.path = Path(name)
        self.stream = os.fdopen(fd, "w", encoding="utf-8")
        self.size = 0

    def write(self, kind, **data):
        line = json.dumps({"event": kind, **clocks(), **data}, ensure_ascii=False) + "\n"
        size = len(line.encode("utf-8"))
        if self.size + size > MAX_LOG_BYTES:
            raise RuntimeError("記録が32 MiBに達したため終了します。")
        self.stream.write(line)
        self.stream.flush()
        self.size += size

    def close(self):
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
    recorder = Recorder(args.output_dir)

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
            self.note("prepare_for_sleep", sleeping=sleeping)
            print("スリープ開始通知" if sleeping else "復帰通知を記録しました", flush=True)
            self.take_snapshot("sleep" if sleeping else "resume")
            if not sleeping:
                QTimer.singleShot(1000, lambda: self.take_snapshot("resume+1s"))
                QTimer.singleShot(3000, lambda: self.take_snapshot("resume+3s"))

        @pyqtSlot(str, "QVariantMap", "QStringList")
        def lid_changed(self, interface, changed, invalidated):
            if interface == "org.freedesktop.UPower" and type(changed.get("LidIsClosed")) is bool:
                self.note("lid_notification", closed=changed["LidIsClosed"])
                self.take_snapshot("lid")

        def tick(self):
            now = time.monotonic()
            elapsed = now - self.last_tick
            self.last_tick = now
            if elapsed > 10:
                self.note("sampling_gap", seconds=elapsed)
            if elapsed_clock() - self.started >= args.seconds:
                self.note("stop", reason="duration")
                app.quit()
                return
            self.take_snapshot("periodic")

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
            self.buffer.clear()
            self.timed_out = False
            process = QProcess(self)
            process.setProcessChannelMode(QProcess.MergedChannels)
            process.readyReadStandardOutput.connect(self.read_worker)
            process.finished.connect(lambda code, status: self.worker_finished(code, status, reason))
            process.errorOccurred.connect(self.worker_error)
            self.process = process
            self.note("snapshot_requested", reason=reason)
            process.start(sys.executable, [str(Path(__file__).resolve()), "--snapshot"])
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

        def worker_finished(self, code, status, reason):
            self.deadline.stop()
            self.read_worker()
            if not self.timed_out and code == 0 and status == QProcess.NormalExit:
                try:
                    value = json.loads(self.buffer)
                    self.note("snapshot", reason=reason, state=value)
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
            if self.process is not None:
                self.process.kill()
                self.process.waitForFinished(200)

    monitor = Monitor()
    print("記録中です。ターミナルを閉じずに、普段どおり使ってください。", flush=True)
    print("蓋は閉じて構いません。終了：このターミナルでCtrl+C（最長24時間）。", flush=True)
    print("記録ファイル：" + str(recorder.path), flush=True)
    if not monitor.sleep_signal:
        print("注意：復帰通知を購読できません。画面状態の定期記録のみ続けます。", flush=True)
    # Let Python process SIGINT even when Qt is otherwise idle.
    import signal
    signal.signal(signal.SIGINT, lambda *_: app.quit())
    pulse = QTimer()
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
    parser.add_argument("--seconds", type=int, default=86400,
                        help="記録時間（秒、最大86400。通常は指定不要）")
    parser.add_argument("--output-dir", default=str(Path.home() / "pomera-wake-logs"))
    args = parser.parse_args()
    if not sys.platform.startswith("linux"):
        parser.error("Linux専用の診断です。")
    if args.snapshot:
        print(json.dumps(snapshot(), ensure_ascii=False))
        return 0
    if not 1 <= args.seconds <= 86400:
        parser.error("--secondsは1〜86400です。")
    return run_monitor(args)


if __name__ == "__main__":
    raise SystemExit(main())
