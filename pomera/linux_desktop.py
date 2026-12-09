"""Temporary X11 writing focus, without changing desktop configuration.

Use the native QWindow grab, not QWidget.grabKeyboard: native events still
pass through Qt's normal focused-widget and input-method routing. Qt manages
its own popup grabs. X11 drops the grab when our connection/window disappears,
so a crash cannot leave persistent desktop shortcuts disabled.

Primary references:
https://doc.qt.io/archives/qt-5.15/qwindow.html#setKeyboardGrabEnabled
https://github.com/qt/qtbase/blob/5.15/src/plugins/platforms/xcb/qxcbwindow.cpp
https://github.com/xfce-mirror/xfwm4/blob/master/src/stacking.c
"""
from contextlib import contextmanager
import sys

from PyQt5.QtCore import QEvent, QObject, Qt, QTimer, pyqtSignal
from PyQt5.QtWidgets import QApplication, QWidget


class LinuxDesktopController(QObject):
    failed = pyqtSignal(str)
    recovered = pyqtSignal()
    RETRY_DELAYS = (100, 300, 700)
    suspending = pyqtSignal()
    resumed = pyqtSignal()
    lidOpened = pyqtSignal()

    def __init__(self, window, *, platform=None, qt_platform=None, sleep_monitor=None):
        super().__init__(window)
        self.window = window
        self.application = QApplication.instance()
        self.supported = ((sys.platform if platform is None else platform).startswith("linux")
                          and (self.application.platformName() if qt_platform is None
                               else qt_platform) == "xcb")
        self._closed = False
        self._enabled = True
        self._suspended = False
        self._left_after_release = False
        self._external_input_depth = 0
        self._held = None
        self._above_handle = None
        self._above_before = False
        self._reported_failure = False
        self._fullscreen_override = None
        self._sleeping = False
        self._awaiting_input = False
        self.sleep_monitor = None
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.refresh)
        self.retry_timer = QTimer(self)
        self.retry_timer.setSingleShot(True)
        self.retry_timer.timeout.connect(self.refresh)
        self._retry_target = None
        self._retry_count = 0
        if self.supported:
            from .power import SuspendMonitor
            self.sleep_monitor = (sleep_monitor if sleep_monitor is not None
                                  else SuspendMonitor(self))
            self.sleep_monitor.sleepingChanged.connect(self._system_sleep_changed)
            self.sleep_monitor.lidOpened.connect(self.lidOpened)
            self.application.installEventFilter(self)
            self.application.aboutToQuit.connect(self.close)
            self._queue_refresh()

    def _owns(self, widget):
        if not isinstance(widget, QWidget):
            return False
        while widget is not None:
            if widget is self.window:
                return True
            widget = widget.parentWidget()
        return False

    def _queue_refresh(self):
        if self.supported and not self._closed:
            self.timer.start(0)

    def _clear_retry(self):
        self.retry_timer.stop()
        self._retry_target = None
        self._retry_count = 0

    def _handle_for(self, widget):
        return widget.window().windowHandle()

    def _drop_grab(self):
        handle, self._held = self._held, None
        if handle is not None:
            try:
                handle.setKeyboardGrabEnabled(False)
            except RuntimeError:
                # Destroying the native window also releases the X11 grab.
                pass

    def _restore_above(self):
        handle, self._above_handle = self._above_handle, None
        if handle is not None:
            try:
                # Restore only our own added hint. No desktop/panel settings
                # are changed, and an originally-topmost window stays so.
                if not self._above_before:
                    handle.setFlag(Qt.WindowStaysOnTopHint, False)
            except RuntimeError:
                pass

    def _set_fullscreen_above(self, enabled):
        handle = self._handle_for(self.window) if enabled else None
        if handle is self._above_handle:
            return
        self._restore_above()
        if handle is not None:
            self._above_before = bool(handle.flags() & Qt.WindowStaysOnTopHint)
            self._above_handle = handle
            if not self._above_before:
                handle.setFlag(Qt.WindowStaysOnTopHint, True)
            handle.raise_()

    def refresh(self):
        if not self.supported or self._closed:
            return
        active = self.application.activeWindow()
        popup = self.application.activePopupWidget()
        modal = self.application.activeModalWidget()
        owns_popup = self._owns(popup)
        owns_active = self._owns(active) or owns_popup or self._owns(modal)
        visible = self.window.isVisible() and not self.window.isMinimized()
        if (not self.sleep_monitor.available or self._sleeping or self._awaiting_input
                or not self._enabled or self._suspended or self._external_input_depth
                or not visible or not owns_active
                or self.application.applicationState() != Qt.ApplicationActive):
            self._clear_retry()
            self._drop_grab()
            self._restore_above()
            return
        fullscreen = (self.window.isFullScreen() if self._fullscreen_override is None
                      else self._fullscreen_override)
        self._set_fullscreen_above(fullscreen)
        if owns_popup:
            # QMenu/QComboBox have already replaced the native grab. Ungrabbing
            # here would release *their* grab on the same X connection. Forget
            # ours and let Qt restore normal delivery when the popup closes.
            self._clear_retry()
            self._held = None
            return
        target = modal if self._owns(modal) else active
        handle = self._handle_for(target)
        if handle is None or handle is self._held:
            return
        if handle is not self._retry_target:
            self._clear_retry()
            self._retry_target = handle
        elif self.retry_timer.isActive():
            # Show/focus notifications can arrive in a burst. Honor the
            # backoff instead of retrying each event before X11 maps a dialog.
            return
        try:
            acquired = handle.isExposed() and handle.setKeyboardGrabEnabled(True)
        except RuntimeError:
            acquired = False
        if acquired:
            # Replacing an active grab on our own X connection is atomic.
            self._held = handle
            self._clear_retry()
            was_reported = self._reported_failure
            self._reported_failure = False
            if was_reported:
                self.recovered.emit()
        else:
            self._drop_grab()
            if self._retry_count < len(self.RETRY_DELAYS):
                delay = self.RETRY_DELAYS[self._retry_count]
                self._retry_count += 1
                self.retry_timer.start(delay)
            elif not self._reported_failure:
                self._reported_failure = True
                self.failed.emit("Linux側のキー制御を取得できませんでした。"
                                 "Alt＋TabなどはLinux側に渡る場合があります。本文の編集は続けられます。")

    def _system_sleep_changed(self, sleeping):
        if self._closed:
            return
        self._sleeping = sleeping
        if sleeping:
            self.suspending.emit()
        # Resume does not necessarily generate Qt WindowDeactivate/Activate.
        # Keep native input released until an input event actually reaches us;
        # stale activeWindow state must not grab keys away from a lock screen.
        self._awaiting_input = True
        self.timer.stop()
        self._clear_retry()
        self._drop_grab()
        self._restore_above()
        # Qt popups own their own grabs. Close only our popups so those grabs
        # cannot survive sleep either. Never close another application's UI.
        seen = set()
        popup = self.application.activePopupWidget()
        while self._owns(popup) and id(popup) not in seen:
            seen.add(id(popup))
            popup.close()
            popup = self.application.activePopupWidget()
        if not sleeping:
            self.resumed.emit()

    def set_active(self, active):
        self._enabled = bool(active)
        if active:
            self._suspended = False
            self._left_after_release = False
        self.refresh()

    def set_fullscreen(self, fullscreen):
        self._fullscreen_override = bool(fullscreen)
        self.refresh()

    def release(self):
        """Allow an explicit terminal/desktop handoff until we return to it."""
        self._suspended = True
        self._left_after_release = False
        self._clear_retry()
        self._drop_grab()
        self._restore_above()

    @contextmanager
    def external_input(self):
        """Keep native grabs off throughout an external-app workflow.

        Window activation and explicit set_active calls may happen while a
        modal settings dialog opens a browser. Neither ends this lease.
        On return, require real input before recapturing the keyboard, as
        focus state can still refer to our window while the browser is front.
        """
        self._external_input_depth += 1
        try:
            self.release()
            yield
        finally:
            self._external_input_depth -= 1
            if not self._external_input_depth:
                self._suspended = False
                self._left_after_release = False
                self._awaiting_input = True
                self._queue_refresh()

    def eventFilter(self, watched, event):
        if self._closed or not self.supported:
            return False
        kind = event.type()
        if (self._awaiting_input and not self._sleeping and self._owns(watched)
                and kind in (QEvent.KeyPress, QEvent.MouseButtonPress)
                and event.spontaneous()
                and not (kind == QEvent.KeyPress and event.isAutoRepeat())):
            self._awaiting_input = False
            self._queue_refresh()
        if kind == QEvent.ApplicationDeactivate:
            self._clear_retry()
            self._drop_grab()
            self._restore_above()
            if self._suspended:
                self._left_after_release = True
        if self._owns(watched):
            if kind in (QEvent.WindowDeactivate, QEvent.Hide) and watched is self.window:
                if self._suspended:
                    self._left_after_release = True
            elif kind == QEvent.WindowActivate and watched is self.window:
                if self._suspended and self._left_after_release:
                    self._suspended = False
                    self._left_after_release = False
            if kind == QEvent.WindowStateChange and watched is self.window:
                self._fullscreen_override = None
            if kind == QEvent.WinIdChange and watched is self.window:
                # QWindow may be the same Python object with a new native XID.
                self._drop_grab()
            if kind in (QEvent.WindowActivate, QEvent.WindowDeactivate, QEvent.Show,
                        QEvent.Hide, QEvent.FocusIn, QEvent.FocusOut,
                        QEvent.WindowStateChange, QEvent.WinIdChange):
                self._queue_refresh()
        elif kind in (QEvent.ApplicationActivate, QEvent.ApplicationStateChange):
            self._queue_refresh()
        # Never consume/rewrite text, IME, menu or editor shortcut events.
        return False

    def close(self):
        if self._closed:
            return
        self._closed = True
        self.timer.stop()
        self._clear_retry()
        self._drop_grab()
        self._restore_above()
        if self.sleep_monitor is not None:
            self.sleep_monitor.sleepingChanged.disconnect(self._system_sleep_changed)
            self.sleep_monitor.lidOpened.disconnect(self.lidOpened)
            self.sleep_monitor.close()
        if self.supported:
            self.application.removeEventFilter(self)
            try:
                self.application.aboutToQuit.disconnect(self.close)
            except (TypeError, RuntimeError):
                pass
