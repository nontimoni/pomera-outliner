"""Opt-in idle suspension, without changing desktop or machine power policy.

The systemd request follows the current Linux session's normal authorization
and inhibitors; it never powers off, logs out, or writes to kernel sysfs.
https://www.freedesktop.org/software/systemd/man/latest/systemctl.html
"""
import shutil
import sys
import time

from PyQt5.QtCore import QEvent, QObject, QProcess, Qt, QTimer, pyqtSignal, pyqtSlot
from PyQt5.QtWidgets import QApplication, QWidget


class SuspendMonitor(QObject):
    """Observe logind, including lid-triggered sleep, without requesting power actions.

    No blocking D-Bus method calls, helper processes, or polling are needed.
    QtDBus is optional: callers must avoid exclusive input if subscription fails.
    """
    sleepingChanged = pyqtSignal(bool)
    lidOpened = pyqtSignal()
    lidClosed = pyqtSignal()
    ADDRESS = ("org.freedesktop.login1", "/org/freedesktop/login1",
               "org.freedesktop.login1.Manager", "PrepareForSleep")
    LID_ADDRESS = ("org.freedesktop.UPower", "/org/freedesktop/UPower",
                   "org.freedesktop.DBus.Properties", "PropertiesChanged")
    MANAGER_ADDRESS = ADDRESS[:2] + LID_ADDRESS[2:]

    def __init__(self, parent=None, *, platform=None, bus=None):
        super().__init__(parent)
        self.available = False
        self.lid_available = False
        self.manager_lid_available = False
        self._closed = False
        self.bus = None
        if not (sys.platform if platform is None else platform).startswith("linux"):
            return
        if bus is None:
            try:
                from PyQt5.QtDBus import QDBusConnection
                bus = QDBusConnection.systemBus()
            except (ImportError, RuntimeError):
                return
        self.bus = bus
        self.available = bool(bus.isConnected() and bus.connect(
            *self.ADDRESS, self._prepare_for_sleep))
        self.lid_available = bool(bus.isConnected() and bus.connect(
            *self.LID_ADDRESS, self._lid_properties_changed))

    def watch_manager_lid(self):
        """Also accept logind lid hints on DM200 systems without UPower."""
        if self.available and not self.manager_lid_available:
            self.manager_lid_available = bool(self.bus.connect(
                *self.MANAGER_ADDRESS, self._manager_properties_changed))

    @pyqtSlot(str, "QVariantMap", "QStringList")
    def _manager_properties_changed(self, interface, changed, invalidated):
        if interface == self.ADDRESS[2]:
            self._lid_changed(changed.get("LidClosed"))

    @pyqtSlot(str, "QVariantMap", "QStringList")
    def _lid_properties_changed(self, interface, changed, invalidated):
        # UPower supplies lid changes even when closing the lid does not
        # suspend. Other property changes must not turn a blanked LCD on.
        if interface == "org.freedesktop.UPower":
            self._lid_changed(changed.get("LidIsClosed"))

    def _lid_changed(self, closed):
        if not self._closed and type(closed) is bool:
            (self.lidClosed if closed else self.lidOpened).emit()

    @pyqtSlot(bool)
    def _prepare_for_sleep(self, sleeping):
        if not self._closed:
            self.sleepingChanged.emit(sleeping)

    def close(self):
        if self._closed:
            return
        self._closed = True
        if self.available:
            self.bus.disconnect(*self.ADDRESS, self._prepare_for_sleep)
        if self.lid_available:
            self.bus.disconnect(*self.LID_ADDRESS, self._lid_properties_changed)
        if self.manager_lid_available:
            self.bus.disconnect(*self.MANAGER_ADDRESS, self._manager_properties_changed)
        self.manager_lid_available = False
        self.available = False
        self.lid_available = False


class SystemSleepBackend(QObject):
    finished = pyqtSignal(bool, str)

    def __init__(self, parent=None, *, platform=None, executable=None, process_factory=QProcess):
        super().__init__(parent)
        self.platform = sys.platform if platform is None else platform
        self.executable = executable or shutil.which("systemctl")
        self.process_factory = process_factory
        self.process = None
        self.timeout = QTimer(self)
        self.timeout.setSingleShot(True)
        self.timeout.setInterval(15000)
        self.timeout.timeout.connect(self._timed_out)

    @property
    def supported(self):
        return self.platform.startswith("linux") and bool(self.executable)

    def request_suspend(self):
        if self.process is not None:
            return False
        if not self.supported:
            self.finished.emit(False, "このスリープ機能は、systemdを使うLinuxで利用できます。")
            return False
        process = self.process_factory(self)
        self.process = process
        process.finished.connect(self._finished)
        process.errorOccurred.connect(self._process_error)
        self.timeout.start()
        # No shell, sudo, force, poweroff fallback, or interactive prompt.
        process.start(self.executable, ["--no-ask-password", "--check-inhibitors=yes", "suspend"])
        return True

    def _release(self):
        process, self.process = self.process, None
        self.timeout.stop()
        if process is not None:
            process.deleteLater()

    def _finished(self, code, status):
        if self.process is None:
            return
        detail = bytes(self.process.readAllStandardError()).decode("utf-8", errors="replace").strip()
        success = code == 0 and status == QProcess.NormalExit
        self._release()
        self.finished.emit(success, "" if success else (
            "Linuxがスリープ要求を受け付けませんでした。原稿は保存したままです。"
            + ("\n\n" + detail[:1500] if detail else "")))

    def _process_error(self, error):
        if self.process is None or error != QProcess.FailedToStart:
            return
        detail = self.process.errorString()
        self._release()
        self.finished.emit(False, "スリープを実行できません。\n\n" + detail)

    def _timed_out(self):
        if self.process is None:
            return
        # Stop only the client waiting for systemd, never the system service.
        process = self.process
        self.process = None
        process.kill()
        process.deleteLater()
        self.finished.emit(False, "Linuxのスリープ応答を確認できませんでした。原稿は保存したままです。")

    def close(self):
        self.timeout.stop()
        if self.process is not None:
            process, self.process = self.process, None
            process.kill()
            process.waitForFinished(100)
            process.deleteLater()


class IdleSleepController(QObject):
    """Count inactivity only while the writing window can safely be suspended."""

    failed = pyqtSignal(str)
    inputWhileClosed = pyqtSignal()
    SETTING = "power/idle_minutes"
    DIM_SECONDS = 60
    # Keep enough heartbeats to detect missed resume notifications (a gap
    # over 10 seconds), but only check every second near the idle deadline.
    CHECK_SECONDS = 5
    INPUT_EVENTS = frozenset((QEvent.KeyPress, QEvent.KeyRelease, QEvent.InputMethod,
                             QEvent.MouseButtonPress, QEvent.MouseButtonRelease,
                             QEvent.MouseButtonDblClick, QEvent.MouseMove, QEvent.Wheel,
                             QEvent.TouchBegin, QEvent.TouchUpdate))

    def __init__(self, window, prepare_for_sleep, *, clock=time.monotonic, backend=None):
        super().__init__(window)
        self.window = window
        self.prepare_for_sleep = prepare_for_sleep
        self.clock = clock
        self.backend = backend if backend is not None else SystemSleepBackend(self)
        self.backend.finished.connect(self._finished)
        try:
            self.minutes = max(0, int(window.settings.value(self.SETTING, "0")))
        except (TypeError, ValueError, OverflowError):
            self.minutes = 0
        self.last_activity = self.clock()
        self._attempted = False
        self._busy = False
        self._closed = False
        self.timer = QTimer(self)
        self._sleeping = False
        self.lid_held = False
        self._dimmer = None
        self.dim_timer = QTimer(self)
        self.dim_timer.setSingleShot(True)
        self.dim_timer.setTimerType(Qt.PreciseTimer)
        self.dim_timer.timeout.connect(self._dim_if_idle)
        self.timer.setInterval(1000 * self.CHECK_SECONDS)
        self.timer.timeout.connect(self._timer_tick)
        self._sync_timer()
        QApplication.instance().installEventFilter(self)

    @property
    def supported(self):
        return self.backend.supported

    def set_minutes(self, minutes):
        if type(minutes) is not int or minutes < 0:
            raise ValueError("スリープ時間は0以上の整数で指定してください。0は制限なしです。")
        self.minutes = minutes
        # Store decimal text rather than a Qt signed integer: there is no
        # product-defined maximum duration and no QTimer interval overflow.
        self.window.settings.setValue(self.SETTING, str(minutes))
        self.window.settings.sync()
        self.record_activity()
        self._sync_timer()

    def _sync_timer(self):
        self._last_tick = self.clock()
        if self.minutes and self.supported and not (self._sleeping or self._closed or self.lid_held):
            self.timer.start(1000 * self.CHECK_SECONDS)
        else:
            self.timer.stop()

    def system_sleep_changed(self, sleeping):
        # A timer that expired while frozen can run before the resume slot.
        self._sleeping = sleeping
        self.record_activity()
        self._sync_timer()

    def hold_for_lid(self, held):
        """Gate both idle timers, including callbacks already queued at resume."""
        if held != self.lid_held:
            self.lid_held = held
            self.record_activity()
            self._sync_timer()

    def set_idle_dimmer(self, dimmer):
        """Keep temporary dimming independent of the opt-in suspend setting."""
        self.dim_timer.stop()
        if self._dimmer is not None:
            self._dimmer.end_idle_dim()
        self._dimmer = dimmer
        if dimmer is not None and not (self._sleeping or self._closed or self.lid_held):
            self.dim_timer.start(1000 * self.DIM_SECONDS)

    def _dim_if_idle(self):
        if self._closed or self._sleeping or self.lid_held or self._busy or self._dimmer is None:
            return
        remaining = self.DIM_SECONDS - (self.clock() - self.last_activity)
        if remaining > 0:
            self.dim_timer.start(max(1, round(1000 * min(self.DIM_SECONDS, remaining))))
        elif not self._blocked() and not (self.minutes and self.minutes * 60 <= self.DIM_SECONDS):
            self._dimmer.begin_idle_dim()

    def _timer_tick(self):
        now = self.clock()
        gap = now - self._last_tick
        self._last_tick = now
        # Some devices advance the monotonic clock even across suspend.
        # Don't infer inactivity from a long gap with no Qt event processing.
        if gap > 10 or gap < 0:
            self.record_activity()
        else:
            self.poll()
        if self.timer.isActive():
            # Compare before converting the timeout to float or timer units.
            # The stored number of minutes may be arbitrarily large.
            near = now - self.last_activity + self.CHECK_SECONDS >= self.minutes * 60
            delay = 1000 if near and not self._attempted else 1000 * self.CHECK_SECONDS
            if self.timer.interval() != delay:
                self.timer.setInterval(delay)

    def record_activity(self):
        self.last_activity = self.clock()
        if self._dimmer is not None and not self._closed:
            if self._sleeping or self.lid_held:
                self.dim_timer.stop()
            elif not self.dim_timer.isActive():
                self._dimmer.end_idle_dim()
                self.dim_timer.start(1000 * self.DIM_SECONDS)
        if self._attempted:
            # Once we tried to suspend, no timer is needed until input
            # resumes. A denied request must not itself cause another one.
            self._sync_timer()
        self._attempted = False

    def _owns(self, watched):
        if not isinstance(watched, QWidget):
            return False
        current = watched
        while current is not None:
            if current is self.window:
                return True
            current = current.parentWidget()
        return False

    def eventFilter(self, watched, event):
        if self._closed:
            return False
        kind = event.type()
        if watched is self.window and kind in (QEvent.WindowActivate, QEvent.WindowDeactivate):
            self.record_activity()
        elif kind in self.INPUT_EVENTS and self._owns(watched):
            if (self.lid_held or self._sleeping) and (
                    kind in (QEvent.KeyPress, QEvent.MouseButtonPress, QEvent.TouchBegin, QEvent.Wheel)
                    or (kind == QEvent.InputMethod and (event.commitString() or event.preeditString()))):
                # Recover if the matching logind resume signal was lost.
                self.inputWhileClosed.emit()
                if self._sleeping:
                    self.system_sleep_changed(False)
                else:
                    self.record_activity()
            else:
                self.record_activity()
        return False

    def _blocked(self):
        if (not self.window.isVisible() or not self.window.isActiveWindow()
                or QApplication.activeModalWidget() is not None
                or QApplication.activePopupWidget() is not None):
            return True
        views = [getattr(self.window, "view", None)]
        views.extend(getattr(state, "view", None) for state in getattr(self.window, "_tab_states", ()))
        return any(view is not None and (
            getattr(view, "composing", False) or getattr(view, "_gesture", None)
            or getattr(view, "_keyboard_move_group", None)) for view in views)

    def poll(self):
        if (self._closed or self._sleeping or self.lid_held or self._busy
                or not self.minutes or not self.supported):
            return
        if self._blocked():
            # Returning from another app, a dialog or IME starts a new idle period.
            self.last_activity = self.clock()
            return
        if not self._attempted and self.clock() - self.last_activity >= self.minutes * 60:
            self._request()

    def sleep_now(self):
        return self._request()

    def sleep_for_lid(self, still_closed):
        if not self.lid_held or not self.supported or self._blocked():
            return False
        return self._request(lid_check=still_closed)

    def _request(self, *, lid_check=None):
        if self._closed or self._sleeping or self._busy:
            return False
        self._attempted = True
        self.timer.stop()
        if not self.supported:
            self.failed.emit("このスリープ機能は、systemdを使うLinuxで利用できます。")
            return False
        try:
            ready = self.prepare_for_sleep()
        except (OSError, ValueError) as error:
            self.failed.emit("原稿を保存できないため、スリープしませんでした。\n\n" + str(error))
            return False
        if not ready:
            return False
        # Saving may have taken too long or delivered more events, including a lid open.
        if lid_check is not None and (self._closed or self._sleeping or not self.lid_held
                                      or self._blocked() or not lid_check()):
            return False
        self._busy = True
        started = self.backend.request_suspend()
        if not started:
            self._busy = False
        return started

    def _finished(self, success, message):
        self._busy = False
        self.timer.stop()
        self.last_activity = self.clock()
        # A successful request is only an OS request, not proof of hardware
        # sleep/resume. After either result, require fresh activity to retry.
        self._attempted = True
        if not success and not self._closed:
            self.failed.emit(message)

    def close(self):
        self._closed = True
        self.set_idle_dimmer(None)
        self.timer.stop()
        QApplication.instance().removeEventFilter(self)
        self.backend.close()
