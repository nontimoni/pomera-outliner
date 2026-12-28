"""DM200 closed-lid recovery. No polling, wake alarms or power-policy changes."""
from pathlib import Path
import sys
import time

from PyQt5.QtCore import QObject, QProcess, QTimer, Qt


def _elapsed_clock():
    return time.clock_gettime(getattr(time, "CLOCK_BOOTTIME", time.CLOCK_MONOTONIC))


class LidSleepGuard(QObject):
    """Let logind act first. Check the live switch again before one fallback."""

    SETTING = "power/lid_sleep"
    GRACE_MS = 12000
    PROBE_MS = 4000

    def __init__(self, idle, display, *, enabled=True, process_factory=QProcess):
        super().__init__(idle)
        self.idle = idle
        self.display = display
        self.enabled = enabled
        self._process_factory = process_factory
        self._process = None
        self._sleeping = False
        self._closed = False
        self._attempted = False
        self._restore_pending = False
        self.grace = QTimer(self)
        self.grace.setSingleShot(True)
        self.grace.setTimerType(Qt.PreciseTimer)
        self.grace.setInterval(self.GRACE_MS)
        self.grace.timeout.connect(self._recheck)
        self.timeout = QTimer(self)
        self.timeout.setSingleShot(True)
        self.timeout.setInterval(self.PROBE_MS)
        self.timeout.timeout.connect(self._timed_out)
        idle.inputWhileClosed.connect(self._input)

    def set_enabled(self, enabled):
        self.enabled = enabled
        self.idle.window.settings.setValue(self.SETTING, enabled)
        if not enabled:
            self._release()

    def suspending(self):
        if self._closed:
            return
        self._sleeping = True
        self._restore_pending = True
        self._cancel()
        self.idle.system_sleep_changed(True)

    def resumed(self):
        if self._closed:
            return
        self._sleeping = False
        self._cancel()
        # A lid notification may be late, absent, or have preceded suspend.
        # Hold before resetting idle time: that reset normally undims the LCD.
        self.idle.hold_for_lid(self.enabled)
        self.idle.system_sleep_changed(False)
        if self.enabled:
            self._restore_pending = True
            self._probe()
        else:
            self._restore_pending = False
            self.display.restore_after_wake()

    def lid_closed(self):
        if self._closed or not self.enabled or self._sleeping or self.idle.lid_held:
            return
        self.idle.hold_for_lid(True)
        # logind can freeze us before the D-Bus round trip finishes. The LCD
        # worker checks the hardware and both supplies itself before writing.
        # A switch event alone is never enough for a suspend request.
        self.display.begin_lid_dim()
        self._probe()

    def lid_opened(self):
        if self._closed:
            return
        self._attempted = False
        self._restore_pending = True
        self._release()
        if self._sleeping:
            # The lid may be the only wake signal. Don't leave a lock screen
            # blank waiting for input that can't reach the editor.
            self.display.restore_after_wake()
            self._restore_pending = False

    def _input(self):
        # A genuine key can recover a missed open or resume. Never consume it.
        self._sleeping = False
        self._release()

    def _release(self):
        self._cancel()
        self.idle.hold_for_lid(False)
        if not self._sleeping:
            if self._restore_pending:
                self.display.restore_after_wake()
            else:
                self.display.end_idle_dim()
            self._restore_pending = False

    def _cancel(self):
        self.grace.stop()
        self.timeout.stop()
        process, self._process = self._process, None
        if process is not None:
            # A delayed finished signal cannot act on the next lid cycle.
            process.finished.connect(process.deleteLater)
            process.kill()
            if process.state() == QProcess.NotRunning:
                process.deleteLater()

    def _recheck(self):
        if (self.enabled and not self._closed and not self._sleeping
                and self.idle.lid_held and not self._attempted and self._process is None):
            self._probe(final=True)

    def _probe(self, *, final=False):
        process = self._process_factory(self)
        self._process = process
        started = _elapsed_clock()

        def done(code, status):
            if process is not self._process:
                return
            self._process = None
            self.timeout.stop()
            result = bytes(process.readAllStandardOutput()).strip()
            process.deleteLater()
            if (code != 0 or status != QProcess.NormalExit or
                    not 0 <= _elapsed_clock() - started < self.PROBE_MS / 1000):
                result = b"unknown"
            self._result(result, final, started)

        process.finished.connect(done)
        process.errorOccurred.connect(
            lambda error: done(-1, QProcess.CrashExit) if error == QProcess.FailedToStart else None)
        self.timeout.start()
        process.start(sys.executable, ["-I", str(Path(__file__).with_name("lid_probe.py"))])

    def _timed_out(self):
        if self._process is not None:
            self._release()

    def _result(self, result, final, started):
        if result == b"open":
            self.lid_opened()
        elif result == b"preparing":
            # The OS is already entering sleep with the lid shut on battery.
            return
        elif result != b"closed":
            # On AC/USB or uncertainty, keep normal wake and idle behaviour.
            self._release()
        elif final:
            # Set before saving: a modal error or failed suspend must not loop.
            self._attempted = True
            self.idle.sleep_for_lid(lambda: (
                self.enabled and not self._closed and self._attempted
                and 0 <= _elapsed_clock() - started < self.PROBE_MS / 1000))
        else:
            if self._restore_pending:
                self.display.begin_lid_dim()
            if not self._attempted and self.idle.supported:
                self.grace.start()

    def close(self):
        self._closed = True
        self._cancel()
        self.display.end_idle_dim()
