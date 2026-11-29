"""Hide the mouse arrow during keyboard use, without touching text carets."""
from weakref import WeakKeyDictionary

from PyQt5.QtCore import QEvent, QObject, Qt
from PyQt5.QtGui import QCursor
from PyQt5.QtWidgets import QApplication, QWidget


_POINTER_EVENTS = frozenset((QEvent.Show, QEvent.ShortcutOverride, QEvent.KeyPress,
                           QEvent.InputMethod, QEvent.MouseButtonPress,
                           QEvent.MouseButtonDblClick, QEvent.Wheel,
                           QEvent.MouseMove, QEvent.Enter))


class PointerVisibilityController(QObject):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.application = QApplication.instance()
        self.hidden = False
        self._closed = False
        self._position = QCursor.pos()
        self._cursors = WeakKeyDictionary()
        self._tracking = WeakKeyDictionary()
        for widget in [window, *window.findChildren(QWidget)]:
            self._track(widget)
        self.application.installEventFilter(self)
        self.application.aboutToQuit.connect(self.close)
        if window.isVisible():
            self.hide()

    def _owns(self, widget):
        if not isinstance(widget, QWidget):
            return False
        while widget is not None:
            if widget is self.window:
                return True
            widget = widget.parentWidget()
        return False

    def _track(self, widget):
        if widget not in self._tracking:
            self._tracking[widget] = widget.hasMouseTracking()
            widget.setMouseTracking(True)

    def _hide_widget(self, widget):
        if widget not in self._cursors:
            # Remember whether the cursor was explicit or inherited. Restoring
            # an arrow everywhere would lose the editor's I-beam and drag cursors.
            self._cursors[widget] = QCursor(widget.cursor()) if widget.testAttribute(Qt.WA_SetCursor) else None
            widget.setCursor(Qt.BlankCursor)

    def hide(self):
        if self._closed or self.hidden:
            return
        self.hidden = True
        self._position = QCursor.pos()
        for widget in [self.window, *self.window.findChildren(QWidget)]:
            self._track(widget)
            self._hide_widget(widget)

    def show(self):
        self.hidden = False
        for widget, cursor in list(self._cursors.items()):
            try:
                widget.unsetCursor() if cursor is None else widget.setCursor(cursor)
            except RuntimeError:
                pass  # A tab/dialog may already have destroyed its Qt widget.
        self._cursors.clear()

    def eventFilter(self, watched, event):
        kind = event.type()
        if self._closed or kind not in _POINTER_EVENTS or not self._owns(watched):
            return False
        if kind == QEvent.Show:
            self._track(watched)
            if watched is self.window:
                self.hide()
            elif self.hidden:
                self._hide_widget(watched)
        elif kind in (QEvent.ShortcutOverride, QEvent.KeyPress, QEvent.InputMethod):
            self.hide()
        elif kind in (QEvent.MouseButtonPress, QEvent.MouseButtonDblClick, QEvent.Wheel):
            self.show()
        elif self.hidden and kind == QEvent.MouseMove:
            # Layout changes can deliver a move at the same pointer position.
            if event.globalPos() != self._position:
                self.show()
        elif self.hidden and kind == QEvent.Enter:
            if QCursor.pos() != self._position:
                self.show()
        return False

    def close(self):
        if self._closed:
            return
        self._closed = True
        self.application.removeEventFilter(self)
        self.show()
        for widget, tracking in list(self._tracking.items()):
            try:
                widget.setMouseTracking(tracking)
            except RuntimeError:
                pass
        self._tracking.clear()
