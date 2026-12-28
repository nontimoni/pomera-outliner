"""Coarse LCD backlight steps for Pomera's Linux environment.

The image's command rejects values below 41/255. Pomera's backlight uses
the same checked sysfs device and inode lock, adding an explicit off step:
https://github.com/ichinomoto/dm200_tools/blob/v2/rootfs_script/files/usr/local/bin/backlight
Only /sys/class/backlight is considered by the fallback; LEDs are never used.
"""
from collections import deque
import json
import os
from pathlib import Path
import re
import sys

from PyQt5.QtCore import QObject, QProcess, QTimer, pyqtSignal

from .backlight_worker import (LID_CLOSED, POMERA_MINIMUM, adjust_direct, find_backlight,
                               restore_direct, stepped_value)

MAX_PENDING = 100
_closing_processes = set()


def _release_closing_process(process):
    """Keep a killed helper alive until the OS confirms it has exited."""
    if process in _closing_processes:
        _closing_processes.remove(process)
        process.deleteLater()


def parse_status(text):
    match = re.fullmatch(r"\s*([0-9]{1,10})/([0-9]{1,10})\s*", text)
    if not match:
        raise ValueError("明るさの現在値を読み取れません。")
    current, maximum = map(int, match.groups())
    if maximum < POMERA_MINIMUM or maximum > 2147483647 or not 0 <= current <= maximum:
        raise ValueError("明るさの範囲が不正です。")
    return current, maximum


def parse_worker_status(text):
    try:
        data = json.loads(text)
    except (ValueError, TypeError, RecursionError) as error:
        raise ValueError("明るさ調整の応答が不正です。") from error
    if (not isinstance(data, dict) or set(data) != {"value", "maximum"}
            or type(data["value"]) is not int or type(data["maximum"]) is not int
            or not 1 <= data["maximum"] <= 2147483647
            or not 0 <= data["value"] <= data["maximum"]):
        raise ValueError("明るさ調整の応答が不正です。")
    return data["value"], data["maximum"]


class BrightnessController(QObject):
    """Serialize key presses so each step reads the previous step's result."""
    failed = pyqtSignal(str)
    restoreFailed = pyqtSignal(str)
    changed = pyqtSignal(int)

    def __init__(self, parent=None, *, platform=None, executable=None,
                 sysfs_root=Path("/sys/class/backlight"), process_factory=QProcess,
                 worker_path=None):
        super().__init__(parent)
        self.platform = sys.platform if platform is None else platform
        default = Path("/usr/local/bin/backlight")
        self.executable = (str(executable) if executable is not None else
                           str(default) if default.is_file() and os.access(default, os.X_OK) else None)
        self.sysfs_root = Path(sysfs_root).resolve()
        self.process_factory = process_factory
        self.worker_path = Path(worker_path or Path(__file__).with_name("backlight_worker.py")).resolve()
        self.process = None
        self._terminating = False
        self.pending = deque()
        self._closed = False
        self._blanked = False
        self._lid_dim = False
        self._phase = None
        self._delta = 0
        self._target = self._maximum = 0
        self._output = self._error = ""
        self._output_overflow = False
        self.timeout = QTimer(self)
        self.timeout.setSingleShot(True)
        self.timeout.setInterval(5000)
        self.timeout.timeout.connect(self._timed_out)

    @property
    def supported(self):
        if not self.platform.startswith("linux"):
            return False
        if self.executable:
            return True
        try:
            find_backlight(self.sysfs_root)
            return True
        except OSError:
            return False

    @property
    def available(self):
        return self.supported

    def change(self, delta_percent):
        if self._closed or self._terminating:
            return False
        if type(delta_percent) is not int or not -100 <= delta_percent <= 100:
            raise ValueError("明るさの増減は-100〜100の整数で指定してください。")
        if not delta_percent:
            return True
        if not self.supported:
            self.failed.emit("画面の明るさ調整は、LCDバックライトを利用できるLinuxで使えます。")
            return False
        # A bounded queue preserves direction changes and endpoint clamping.
        if len(self.pending) >= MAX_PENDING:
            return False
        self.end_idle_dim()
        self.pending.append(delta_percent)
        self._next()
        return True

    def _uses_direct(self):
        if not self.executable:
            return True
        try:
            return find_backlight(self.sysfs_root).name == "backlight"
        except OSError:
            return False

    def _publish_value(self, value, maximum):
        self._blanked = value == 0
        self.changed.emit(round(value * 100 / maximum))

    def restore_after_wake(self):
        """Restore a blanked display to half brightness; leave a lit one alone."""
        if self._closed or self._terminating or not self.supported:
            return False
        self.end_idle_dim()
        # None denotes a conditional restore, serialized with brightness keys.
        if not self.pending or self.pending[-1] is not None:
            if len(self.pending) >= MAX_PENDING:
                return False
            self.pending.append(None)
        self._next()
        return True

    def begin_idle_dim(self):
        """Start one conditional dim. Never queue a stale dim behind a key."""
        self._begin_dim(lid=False)

    def begin_lid_dim(self):
        """Reduce to the visible floor after the caller confirms a closed lid."""
        self._begin_dim(lid=True)

    def _begin_dim(self, *, lid):
        if (self._closed or self._terminating or not self.platform.startswith("linux")
                or self._blanked or self.pending):
            return
        if self.process is not None:
            # Deepen an existing idle dim without restoring the screen first.
            # Only EOF releases the original level. Ignore repeated lid events.
            if lid and self._phase == "idle" and not self._lid_dim and not self.timeout.isActive():
                self._lid_dim = True
                self.process.write(LID_CLOSED)
            return
        self._lid_dim = lid
        self._launch("idle", [str(self.worker_path), "--root", str(self.sysfs_root),
                              "--lid-dim" if lid else "--idle-dim"])

    def end_idle_dim(self):
        if self.process is not None and self._phase == "idle" and not self.timeout.isActive():
            self.process.closeWriteChannel()
            self.timeout.start()

    def _next(self):
        if self._closed or self.process is not None or not self.pending:
            return
        self._delta = self.pending.popleft()
        if self._uses_direct():
            arguments = [str(self.worker_path), "--root", str(self.sysfs_root)]
            if self._delta is None:
                arguments.append("--restore")
                if self._blanked:
                    arguments.append("--was-blank")
            else:
                arguments.extend(["--change", str(self._delta)])
            self._launch("direct", arguments)
        else:
            self._launch("status", ["status"])

    def _launch(self, phase, arguments):
        self._phase = phase
        self._output = self._error = ""
        self._output_overflow = False
        process = self.process_factory(self)
        self.process = process
        process.readyReadStandardOutput.connect(lambda: self._read(process))
        process.readyReadStandardError.connect(lambda: self._read(process))
        process.finished.connect(lambda code, status: self._finished(process, code, status))
        process.errorOccurred.connect(lambda error: self._process_error(process, error))
        if phase != "idle":
            self.timeout.start()
        # The packaged worker or existing image command, without a shell or
        # privilege prompt. Neither changes the caller's permissions.
        process.start(sys.executable if phase in ("direct", "idle") else self.executable, arguments)

    def _read(self, process):
        if process is not self.process:
            return
        output = self._output + bytes(process.readAllStandardOutput()).decode("utf-8", "replace")
        self._output_overflow = self._output_overflow or len(output) > 4096
        self._output = output[-4096:]
        self._error = (self._error + bytes(process.readAllStandardError()).decode("utf-8", "replace"))[-2048:]

    def _finished(self, process, code, status):
        if process is not self.process:
            return
        if self._phase == "idle":
            # A missing supply or read-only backlight must not discard queued
            # manual adjustments or interrupt the writer with a dialog.
            self._release()
            QTimer.singleShot(0, self._next)
            return
        if self._terminating:
            self._release()
            return
        self._read(process)
        phase, output, detail = self._phase, self._output, self._error
        overflow = self._output_overflow
        self._release()
        if code != 0 or status != QProcess.NormalExit:
            self._fail("明るさの調整に失敗しました。\n" + (detail or output))
            return
        if overflow:
            self._fail("明るさ調整の応答が大きすぎます。")
            return
        if phase == "direct":
            try:
                self._target, self._maximum = parse_worker_status(output)
            except ValueError as error:
                self._fail(str(error))
                return
        if phase == "status":
            try:
                current, self._maximum = parse_status(output)
                if self._delta is None:
                    self._target = (max(POMERA_MINIMUM, (self._maximum + 1) // 2)
                                    if self._blanked or current == 0 else current)
                else:
                    self._target = stepped_value(current, self._maximum, self._delta, POMERA_MINIMUM)
            except ValueError as error:
                self._fail(str(error))
                return
            if current != self._target:
                self._launch("write", [str(self._target)])
                return
        self._publish_value(self._target, self._maximum)
        QTimer.singleShot(0, self._next)

    def _release(self):
        self.timeout.stop()
        process, self.process = self.process, None
        self._terminating = False
        if process is not None:
            process.deleteLater()

    def _fail(self, message):
        self.pending.clear()
        if not self._closed:
            signal = self.restoreFailed if self._delta is None else self.failed
            signal.emit(message.strip())

    def _process_error(self, process, error):
        if process is self.process and error == QProcess.FailedToStart:
            detail = process.errorString()
            terminating = self._terminating
            self._release()
            if self._phase == "idle":
                QTimer.singleShot(0, self._next)
            elif not terminating:
                self._fail("明るさの調整コマンドを起動できません。\n" + detail)

    def _timed_out(self):
        if self.process is None:
            return
        process = self.process
        self.timeout.stop()
        self._terminating = True
        # A driver-blocked process may not exit immediately after SIGKILL.
        # Keep its slot until finished, so a retry can never overlap it.
        process.kill()
        if self._phase != "idle":
            self._fail("明るさの調整が時間内に完了しませんでした。")

    def close(self):
        self._closed = True
        self.pending.clear()
        if self.process is not None and self._phase == "idle":
            self.end_idle_dim()
            self.process.waitForFinished(350)
        self.timeout.stop()
        if self.process is not None:
            process, self.process = self.process, None
            process.setParent(None)
            _closing_processes.add(process)
            process.finished.connect(lambda *_: _release_closing_process(process))
            process.errorOccurred.connect(lambda error: _release_closing_process(process)
                                         if error == QProcess.FailedToStart else None)
            process.kill()
            if process.state() == QProcess.NotRunning:
                _release_closing_process(process)
