"""A temporary document tab strip that never resizes the writing surface."""
from PyQt5.QtCore import QEvent, QObject, Qt
from PyQt5.QtWidgets import QApplication, QWidget


class TabPeekController(QObject):
    def __init__(self, window, key):
        super().__init__(window)
        self.window = window
        self.key = key
        self.strip = window.tab_strip
        self.shell = window.centralWidget()
        self.application = QApplication.instance()
        self.active = False
        self._confirm_key = None
        self._closed = False
        self.strip.hide()
        self.application.installEventFilter(self)

    def place(self):
        height = min(self.shell.height(), self.strip.sizeHint().height())
        self.strip.setGeometry(0, 0, self.shell.width(), max(0, height))
        if self.active:
            self.strip.raise_()

    def reveal(self):
        self.active = True
        self.place()
        self.strip.show()
        self.strip.raise_()

    def cancel(self):
        self.active = False
        self._confirm_key = None
        self.strip.hide()

    def eventFilter(self, watched, event):
        if self._closed:
            return False
        kind = event.type()
        if kind == QEvent.ApplicationDeactivate or (
                watched is self.window and kind in (QEvent.WindowDeactivate, QEvent.Hide, QEvent.Close)):
            self.cancel()
        if watched is self.shell and kind == QEvent.Resize:
            self.place()
        elif watched is self.strip and kind in (QEvent.LayoutRequest, QEvent.StyleChange):
            self.place()
        if (kind == QEvent.Show and isinstance(watched, QWidget) and watched.isWindow()
                and watched is not self.window and watched.windowType() != Qt.ToolTip):
            self.cancel()
        # Confirming a tab must not repeat Enter into the manuscript after the
        # strip disappears. Resume normal Enter only after physical release.
        if (kind in (QEvent.ShortcutOverride, QEvent.KeyPress, QEvent.KeyRelease)
                and self._confirm_key == event.key()):
            if kind == QEvent.KeyRelease and not event.isAutoRepeat():
                self._confirm_key = None
            event.accept()
            return True
        if (not isinstance(watched, QWidget) or QWidget.window(watched) is not self.window
                or not self.window.isVisible() or QApplication.activeModalWidget() is not None
                or QApplication.activePopupWidget() is not None):
            return False
        if kind == QEvent.InputMethod:
            # Focus changes between manuscripts can send an empty IME reset.
            # Only actual input/composition ends the peek.
            if (event.preeditString() or event.commitString() or event.replacementLength()
                    or self.window.view.composing):
                self.cancel()
            return False
        if kind not in (QEvent.ShortcutOverride, QEvent.KeyPress, QEvent.KeyRelease):
            return False
        if self.window.view.composing:
            self.cancel()
            return False
        if event.key() == self.key and event.modifiers() == Qt.NoModifier:
            if kind == QEvent.KeyPress and not event.isAutoRepeat():
                self.cancel() if self.active else self.reveal()
            event.accept()
            return True
        confirm = event.key() in (Qt.Key_Return, Qt.Key_Enter)
        plain = event.modifiers() == Qt.NoModifier or (confirm and event.modifiers() == Qt.KeypadModifier)
        if self.active and event.key() in (Qt.Key_Left, Qt.Key_Right, Qt.Key_Escape, Qt.Key_Return, Qt.Key_Enter) and plain:
            if kind == QEvent.KeyPress:
                if event.key() in (Qt.Key_Escape, Qt.Key_Return, Qt.Key_Enter):
                    self.cancel()
                    if event.key() in (Qt.Key_Return, Qt.Key_Enter):
                        self._confirm_key = event.key()
                else:
                    step = -1 if event.key() == Qt.Key_Left else 1
                    index = max(0, min(self.window.tabs.count() - 1, self.window._active_index + step))
                    self.window.tabs.setCurrentIndex(index)
            event.accept()
            return True
        if self.active and event.key() in (Qt.Key_Tab, Qt.Key_Backtab) and event.modifiers() in (Qt.NoModifier, Qt.ShiftModifier):
            if kind == QEvent.KeyPress:
                step = -1 if event.key() == Qt.Key_Backtab or event.modifiers() & Qt.ShiftModifier else 1
                self.window.tabs.setCurrentIndex((self.window._active_index + step) % self.window.tabs.count())
            event.accept()
            return True
        return False

    def close(self):
        self.cancel()
        self._closed = True
        self.application.removeEventFilter(self)
