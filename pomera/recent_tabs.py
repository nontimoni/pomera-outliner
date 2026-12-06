"""Cycle a fixed MRU snapshot while Alt is held; commit only on release."""
from PyQt5.QtCore import QEvent, QObject, Qt
from PyQt5.QtWidgets import QApplication, QWidget


class RecentTabController(QObject):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.application = QApplication.instance()
        self.order = None
        self.switching = False
        self._finish_pending = False
        self._closed = False
        self.native = None
        self.application.installEventFilter(self)
        if self.application.platformName() == 'xcb':
            from .native_tab import NativeTabFilter, load_keymap
            keymap = load_keymap()
            if keymap is not None:
                self.native = NativeTabFilter(self, keymap)
                self.application.installNativeEventFilter(self.native)

    def reset(self):
        self.window.tab_peek.end_switch(Qt.Key_Alt)
        self.order = None
        self._finish_pending = False

    def finish(self):
        if self.switching:
            # A save-error dialog can run a nested event loop during a step.
            # Wait for its success/failure before committing the visible tab.
            self._finish_pending = True
            return
        if self.order is not None:
            self.reset()
            w = self.window
            w._remember_recent_tab(w._tab_states[w._active_index])

    def step(self):
        if self.switching:
            return False
        w = self.window
        current = w._tab_states[w._active_index]
        live = {id(tab): index for index, tab in enumerate(w._tab_states)}
        if self.order is None:
            order = [current] + [tab for tab in w._recent_tabs
                                 if tab is not current and id(tab) in live]
            if len(order) < 2:
                return True
            self.order = order
        self.order = [tab for tab in self.order if id(tab) in live]
        position = next((i for i, tab in enumerate(self.order) if tab is current), None)
        if position is None or len(self.order) < 2:
            self.finish()
            return True
        target = self.order[(position + 1) % len(self.order)]
        w.tab_peek.begin_switch(Qt.Key_Alt)
        self.switching = True
        try:
            success = w._activate_tab(live[id(target)])
        finally:
            self.switching = False
        if not success or self._finish_pending:
            self.finish()
        return success

    def eventFilter(self, watched, event):
        if self._closed:
            return False
        kind = event.type()
        if kind == QEvent.ApplicationDeactivate or (
                watched is self.window and kind in (QEvent.WindowDeactivate, QEvent.Hide, QEvent.Close)):
            self.cancel()
        if (kind == QEvent.Show and isinstance(watched, QWidget) and watched.isWindow()
                and watched is not self.window and watched.windowType() != Qt.ToolTip):
            self.cancel()
        if kind == QEvent.KeyRelease and event.key() == Qt.Key_Alt and not event.isAutoRepeat():
            cycling = self.order is not None
            if self.native is None:
                self.finish()
            elif self.native.suppress_alt_release:
                # The native release already committed the cycle. Qt never
                # saw Tab, so consume this release to prevent a bare-Alt menu.
                cycling = True
                self.native.suppress_alt_release = False
            if cycling and isinstance(watched, QWidget) and QWidget.window(watched) is self.window:
                event.accept()
                return True
        if kind not in (QEvent.ShortcutOverride, QEvent.KeyPress, QEvent.KeyRelease, QEvent.InputMethod):
            return False
        if (not isinstance(watched, QWidget) or QWidget.window(watched) is not self.window
                or not self.window.isVisible() or QApplication.activeModalWidget() is not None
                or QApplication.activePopupWidget() is not None):
            return False
        if kind == QEvent.InputMethod:
            if not self.switching and (event.preeditString() or event.commitString() or event.replacementLength()):
                self.finish()
            return False
        if event.key() == Qt.Key_Tab and event.modifiers() == Qt.AltModifier:
            # Override QAction dispatch so one physical press advances exactly
            # once. Key releases and auto-repeat must never edit the manuscript.
            if kind == QEvent.KeyPress and not event.isAutoRepeat():
                self.step()
            event.accept()
            return True
        if (kind == QEvent.KeyPress and not event.isAutoRepeat()
                and not (self.native is not None and event.key() == Qt.Key_Alt)):
            # Another command/input ends the cycle. This also recovers from a
            # missed Alt release before a new chord or ordinary text input.
            self.finish()
        return False

    def cancel(self):
        if self.native is not None:
            self.native.reset()
        self.finish()

    def close(self):
        self.finish()
        self._closed = True
        self.application.removeEventFilter(self)
        if self.native is not None:
            self.native.reset()
            self.application.removeNativeEventFilter(self.native)
