"""A continuous manuscript, with native Qt editing in either writing direction."""
from PyQt5.QtCore import QEvent, QRect, Qt
from PyQt5.QtGui import QFont, QKeySequence, QTextCursor
from PyQt5.QtWidgets import QAbstractScrollArea, QApplication, QMenu, QPlainTextEdit

from .plain_vertical import PlainVerticalEditor
from .wrapped_view import WrappedEditor


class PlainView(QAbstractScrollArea):
    """One document and undo stack per tab, with no outline key handlers."""

    def __init__(self, window):
        super().__init__()
        self.window = window
        self.node = window.outline.nodes[window.outline.selected_id]
        self.editor = None
        self.setFrameShape(self.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.configure()

    @property
    def composing(self):
        return bool(self.editor and self.editor.preedit)

    def configure(self):
        vertical = self.window.writing_mode == "vertical"
        self.wrap = self.window.wrap_lines
        if self.editor is None or vertical != self.vertical:
            old = self.editor
            self.vertical = vertical
            editor = (PlainVerticalEditor if vertical else WrappedEditor)(self.viewport())
            if old is None:
                editor.setText(self.node.text)
                editor.setUndoRedoEnabled(True)
                # The document outlives both presentations, including during F4.
                editor.document().setParent(self)
                editor.setCursorPosition(editor.document().characterCount() - 1)
            else:
                cursor = old.textCursor()
                old.textEdited.disconnect(self._edited)
                old.removeEventFilter(self)
                old.hide()
                editor.setDocument(old.document())
                editor.setTextCursor(cursor)
                old.deleteLater()
            self.editor = editor
            # The first QPlainTextEdit may be deleted on rotation. Keep the
            # layout's paint device alive as long as the shared document.
            editor.document().documentLayout().setPaintDevice(self.viewport())
            editor.setAccessibleName("縦書き原稿" if vertical else "横書き原稿")
            editor.textEdited.connect(self._edited)
            editor.installEventFilter(self)
            editor.setContextMenuPolicy(Qt.CustomContextMenu)
            editor.customContextMenuRequested.connect(self.context_menu)
            if vertical:
                editor.layoutChanged.connect(self.ensure_caret)
                editor.cursorPositionChanged.connect(self.ensure_caret)
            else:
                # Qt can round the final caret one pixel past an unwrapped line.
                editor.cursorPositionChanged.connect(editor.ensureCursorVisible)
            self.setFocusProxy(editor)
            editor.show()
        if not vertical:
            self.editor.setLineWrapMode(QPlainTextEdit.WidgetWidth if self.wrap else QPlainTextEdit.NoWrap)
        self.set_font_size(self.window.font_size)
        self.focus_editor()

    def _edited(self, text):
        if text != self.node.text:
            # Qt records incremental changes; avoid full manuscript snapshots.
            self.node.text = text
            self.window.changed(text_only=True)

    def focus_editor(self):
        self.editor.setFocus(Qt.OtherFocusReason)

    def set_font_size(self, size):
        font = QFont(QApplication.font())
        font.setPointSize(size)
        self.editor.setFont(font)
        if not self.vertical:
            # Restore the visible font on the shared document after F4.
            self.editor.document().setDefaultFont(font)
        self.ensure_caret()

    def page_rect(self):
        return self.viewport().rect().adjusted(12, 10, -12, -10)

    def ensure_caret(self):
        page = self.page_rect()
        if page.isEmpty():
            return
        editor = self.editor
        if not self.vertical:
            editor.setGeometry(page)
            editor.ensureCursorVisible()
            return
        editor.wrap_height = page.height() if self.wrap else None
        layout = editor._layout()
        caret = editor.content_caret_rect()
        # Distances from the right and top edges, respectively.
        across, down = self.horizontalScrollBar(), self.verticalScrollBar()
        for bar, extent, visible, step, start, end in (
                (across, layout.width, page.width(), layout.column_width,
                 layout.width - caret.right() - 1, layout.width - caret.left()),
                (down, layout.height, page.height(), layout.cell_height,
                 caret.top(), caret.bottom() + 1)):
            bar.setRange(0, max(0, extent - visible))
            bar.setPageStep(visible)
            bar.setSingleStep(step)
            bar.setValue(max(end - visible, min(start, bar.value())))
        self._position_vertical()

    def _position_vertical(self):
        page = self.page_rect()
        width = max(page.width(), self.editor.needed_width())
        left = page.right() + 1 - width + self.horizontalScrollBar().value()
        content = QRect(left, page.top(), width, page.height())
        self.editor.set_content_view(content, page, self.verticalScrollBar().value())

    def scrollContentsBy(self, dx, dy):
        if self.vertical:
            self._position_vertical()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.editor is not None:
            self.ensure_caret()

    def wheelEvent(self, event):
        if self.vertical and self.wrap and event.angleDelta().y():
            bar = self.horizontalScrollBar()
            bar.setValue(bar.value() - round(event.angleDelta().y() * bar.singleStep() / 120))
            event.accept()
        else:
            super().wheelEvent(event)

    def context_menu(self, position):
        if self.composing:
            return
        editor = self.editor
        menu = QMenu(self)
        menu.addAction("元に戻す", editor.undo).setEnabled(editor.document().isUndoAvailable())
        menu.addAction("やり直す", editor.redo).setEnabled(editor.document().isRedoAvailable())
        menu.addSeparator()
        menu.addAction("切り取り", editor.cut).setEnabled(editor.hasSelectedText())
        menu.addAction("コピー", editor.copy).setEnabled(editor.hasSelectedText())
        menu.addAction("貼り付け", editor.paste)
        menu.addAction("すべて選択", editor.selectAll)
        menu.exec_(editor.mapToGlobal(position))
        menu.deleteLater()

    def eventFilter(self, editor, event):
        if editor is not self.editor or event.type() != QEvent.KeyPress:
            return super().eventFilter(editor, event)
        key, mods = event.key(), event.modifiers()
        if self.composing:
            # Leftover Tab/Return after platform IME processing must not edit
            # the manuscript or move focus to another widget.
            return key in (Qt.Key_Tab, Qt.Key_Backtab, Qt.Key_Return, Qt.Key_Enter)
        if key == Qt.Key_Tab and mods == Qt.NoModifier:
            editor.insertPlainText("\t")
        elif key in (Qt.Key_Return, Qt.Key_Enter) and mods == Qt.ShiftModifier:
            editor.insertPlainText("\n")
        elif event.matches(QKeySequence.Undo):
            editor.undo()
        elif event.matches(QKeySequence.Redo) or (key == Qt.Key_Y and mods == Qt.ControlModifier):
            editor.redo()
        elif key == Qt.Key_F1 and mods == Qt.NoModifier:
            self.window.help()
        elif self.vertical and key in (Qt.Key_PageUp, Qt.Key_PageDown) and mods in (Qt.NoModifier, Qt.ShiftModifier):
            layout = editor._layout()
            column, offset = layout.position_location(editor.cursorPosition())
            step = max(1, self.page_rect().width() // layout.column_width - 1)
            target = column + (step if key == Qt.Key_PageDown else -step)
            position = (0 if target < 0 else editor.document().characterCount() - 1
                        if target >= layout.columns else layout._nearest_position(target, offset, editor.cursorPosition()))
            cursor = editor.textCursor()
            cursor.setPosition(position, QTextCursor.KeepAnchor if mods else QTextCursor.MoveAnchor)
            editor.setTextCursor(cursor)
        else:
            return False
        event.accept()
        return True
