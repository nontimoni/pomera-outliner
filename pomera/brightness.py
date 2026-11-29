"""Coarse LCD backlight steps for Pomera's Linux environment.

The image's command rejects values below 41/255. Pomera's backlight uses
the same checked sysfs device and inode lock, adding an explicit off step:
https://github.com/ichinomoto/dm200_tools/blob/v2/rootfs_script/files/usr/local/bin/backlight
Only /sys/class/backlight is considered by the fallback; LEDs are never used.
"""
from collections import deque
import fcntl
import os
from pathlib import Path
import re
import sys

from PyQt5.QtCore import QObject, QProcess, QTimer, pyqtSignal


POMERA_MINIMUM = 41
MAX_PENDING = 100


def parse_status(text):
    match = re.fullmatch(r"\s*([0-9]{1,10})/([0-9]{1,10})\s*", text)
    if not match:
        raise ValueError("明るさの現在値を読み取れません。")
    current, maximum = map(int, match.groups())
    if maximum < POMERA_MINIMUM or maximum > 2147483647 or not 0 <= current <= maximum:
        raise ValueError("明るさの範囲が不正です。")
    return current, maximum


def stepped_value(current, maximum, delta_percent, minimum):
    if type(delta_percent) is not int or not -100 <= delta_percent <= 100:
        raise ValueError("明るさの増減は-100〜100の整数で指定してください。")
    if not (1 <= minimum <= maximum and 0 <= current <= maximum):
        raise ValueError("明るさの範囲が不正です。")
    if delta_percent == 0:
        return current
    step = max(1, (maximum * abs(delta_percent) + 50) // 100)
    return max(minimum, min(maximum, current + (step if delta_percent > 0 else -step)))


def find_backlight(root):
    """Reject ambiguous devices instead of touching an arbitrary display."""
    candidates = [path for path in Path(root).glob("*")
                  if (path / "brightness").is_file() and (path / "max_brightness").is_file()]
    if len(candidates) != 1:
        raise OSError("LCDの明るさ調整先を一つに特定できません。")
    return candidates[0]


def _update_direct(root, target_value):
    device = find_backlight(root)
    maximum = int((device / "max_brightness").read_text(encoding="ascii").strip())
    if not 1 <= maximum <= 2147483647:
        raise ValueError("明るさの上限が不正です。")
    # Keep the existing minimum lit level; off is a separate Pomera step.
    minimum = (min(POMERA_MINIMUM, maximum) if device.name == "backlight"
               else max(1, (maximum + 9) // 10))
    path = device / "brightness"
    with path.open("r", encoding="ascii") as locked:
        # Share the image's inode lock, but never block the GUI on another tool.
        fcntl.flock(locked, fcntl.LOCK_EX | fcntl.LOCK_NB)
        current = int(locked.read().strip())
        if not 0 <= current <= maximum:
            raise ValueError("明るさの現在値が不正です。")
        target = target_value(current, maximum, minimum, device.name == "backlight")
        if target != current:
            with path.open("w", encoding="ascii") as destination:
                destination.write(str(target) + "\n")
    return target, maximum


def adjust_direct(root, delta_percent):
    def target(current, maximum, minimum, pomera):
        # One more Down at the lowest lit level turns the LCD backlight off.
        # Up from zero returns to the lowest visible level, never a dim 1..40.
        if pomera and delta_percent < 0 and current <= minimum:
            return 0
        return stepped_value(current, maximum, delta_percent, minimum)
    return _update_direct(root, target)


def restore_direct(root, *, was_blank=False):
    def target(current, maximum, minimum, pomera):
        return max(minimum, (maximum + 1) // 2) if was_blank or current == 0 else current
    return _update_direct(root, target)


class BrightnessController(QObject):
    """Serialize key presses so each step reads the previous step's result."""
    failed = pyqtSignal(str)
    changed = pyqtSignal(int)

    def __init__(self, parent=None, *, platform=None, executable=None,
                 sysfs_root=Path("/sys/class/backlight"), process_factory=QProcess):
        super().__init__(parent)
        self.platform = sys.platform if platform is None else platform
        default = Path("/usr/local/bin/backlight")
        self.executable = (str(executable) if executable is not None else
                           str(default) if default.is_file() and os.access(default, os.X_OK) else None)
        self.sysfs_root = Path(sysfs_root)
        self.process_factory = process_factory
        self.process = None
        self.pending = deque()
        self._closed = False
        self._blanked = False
        self._phase = None
        self._delta = 0
        self._target = self._maximum = 0
        self._output = self._error = ""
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
        if self._closed:
            return False
        if type(delta_percent) is not int or not -100 <= delta_percent <= 100:
            raise ValueError("明るさの増減は-100〜100の整数で指定してください。")
        if not delta_percent:
            return True
        if not self.supported:
            self.failed.emit("画面の明るさ調整は、LCDバックライトを利用できるLinuxで使えます。")
            return False
        if self._uses_direct():
            try:
                value, maximum = adjust_direct(self.sysfs_root, delta_percent)
            except (OSError, ValueError) as error:
                self.failed.emit("画面の明るさを変更できません。\n" + str(error))
                return False
            self._publish_value(value, maximum)
            return True
        # A bounded queue preserves direction changes and endpoint clamping.
        if len(self.pending) >= MAX_PENDING:
            return False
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
        if self._closed or not self.supported:
            return False
        if self._uses_direct():
            try:
                value, maximum = restore_direct(self.sysfs_root, was_blank=self._blanked)
            except (OSError, ValueError) as error:
                self.failed.emit("画面の明るさを復帰できません。\n" + str(error))
                return False
            self._publish_value(value, maximum)
            return True
        # None denotes a conditional restore, serialized with brightness keys.
        if None not in self.pending:
            self.pending.append(None)
        self._next()
        return True

    def _next(self):
        if self._closed or self.process is not None or not self.pending:
            return
        self._delta = self.pending.popleft()
        self._launch("status", ["status"])

    def _launch(self, phase, arguments):
        self._phase = phase
        self._output = self._error = ""
        process = self.process_factory(self)
        self.process = process
        process.readyReadStandardOutput.connect(lambda: self._read(process))
        process.readyReadStandardError.connect(lambda: self._read(process))
        process.finished.connect(lambda code, status: self._finished(process, code, status))
        process.errorOccurred.connect(lambda error: self._process_error(process, error))
        self.timeout.start()
        # Installed image command only, without a shell or privilege prompt.
        process.start(self.executable, arguments)

    def _read(self, process):
        if process is not self.process:
            return
        self._output = (self._output + bytes(process.readAllStandardOutput()).decode("utf-8", "replace"))[-4096:]
        self._error = (self._error + bytes(process.readAllStandardError()).decode("utf-8", "replace"))[-2048:]

    def _finished(self, process, code, status):
        if process is not self.process:
            return
        self._read(process)
        phase, output, detail = self._phase, self._output, self._error
        self._release()
        if code != 0 or status != QProcess.NormalExit:
            self._fail("明るさの調整に失敗しました。\n" + (detail or output))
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
        if process is not None:
            process.deleteLater()

    def _fail(self, message):
        self.pending.clear()
        self.failed.emit(message.strip())

    def _process_error(self, process, error):
        if process is self.process and error == QProcess.FailedToStart:
            detail = process.errorString()
            self._release()
            self._fail("明るさの調整コマンドを起動できません。\n" + detail)

    def _timed_out(self):
        if self.process is None:
            return
        process = self.process
        self.process = None
        process.kill()
        process.deleteLater()
        self._fail("明るさの調整が時間内に完了しませんでした。")

    def close(self):
        self._closed = True
        self.pending.clear()
        self.timeout.stop()
        if self.process is not None:
            process, self.process = self.process, None
            process.kill()
            process.waitForFinished(100)
            process.deleteLater()
