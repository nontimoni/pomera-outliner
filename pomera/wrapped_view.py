"""Horizontal soft wrapping without inserting manuscript line breaks."""
import bisect
import math

from PyQt5.QtCore import QPoint, QRect, QRectF, Qt, pyqtSignal
from PyQt5.QtGui import QColor, QFont, QPainter, QPolygon, QTextCursor, QTextDocument, QTextOption
from PyQt5.QtWidgets import QPlainTextEdit

from .app import OutlineView
from .ime import ThemedPlainTextEdit


class WrappedEditor(ThemedPlainTextEdit):
    """QPlainTextEdit with the title editor's small QLineEdit interface."""
    textEdited = pyqtSignal(str)
    layoutChanged = pyqtSignal()

    def __init__(self, parent=None, single_line=False):
        super().__init__(parent)
        self.single_line = single_line
        self._setting = False
        self._processing_input = False
        self._last_text = ""
        self.setFrameShape(QPlainTextEdit.NoFrame)
        self.setLineWrapMode(QPlainTextEdit.WidgetWidth)
        self.setWordWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setUndoRedoEnabled(False)
        self.document().setDocumentMargin(0)
        self.textChanged.connect(self._changed)

    def _changed(self):
        if self._processing_input:
            return
        text = self.text()
        if text != self._last_text:
            self._last_text = text
            if not self._setting:
                self.textEdited.emit(text)
        self.layoutChanged.emit()

    def inputMethodEvent(self, event):
        self._processing_input = True
        try:
            super().inputMethodEvent(event)
        finally:
            self._processing_input = False
        self._changed()

    def text(self):
        return self.toPlainText()

    def setText(self, text):
        self._setting = True
        try:
            self.setPlainText(text)
        finally:
            self._setting = False

    def cursorPosition(self):
        return self.textCursor().position()

    def setCursorPosition(self, position):
        cursor = self.textCursor()
        cursor.setPosition(max(0, min(self.document().characterCount() - 1, position)))
        self.setTextCursor(cursor)

    def hasSelectedText(self):
        return self.textCursor().hasSelection()

    def selectedText(self):
        return self.textCursor().selectedText().replace("\u2029", "\n")

    def selectionStart(self):
        return self.textCursor().selectionStart() if self.hasSelectedText() else -1

    def setSelection(self, start, length):
        cursor = self.textCursor()
        cursor.setPosition(start)
        cursor.setPosition(start + length, QTextCursor.KeepAnchor)
        self.setTextCursor(cursor)

    def insert(self, text):
        self.insertPlainText(text.replace("\n", " ").replace("\r", " ") if self.single_line else text)

    def insertFromMimeData(self, source):
        self.insert(source.text())

    def cursorPositionAt(self, point):
        return self.cursorForPosition(point).position()

    def needed_height(self):
        layout = self.document().documentLayout()
        block = self.document().begin()
        height = 0
        while block.isValid():
            height += layout.blockBoundingRect(block).height()
            block = block.next()
        return math.ceil(height) + 4


class WrappedOutlineView(OutlineView):
    def __init__(self, window):
        self.documents = {}
        self._reflowing = False
        super().__init__(window)

    def create_editors(self):
        self.title_edit = WrappedEditor(self.viewport(), single_line=True)
        self.note_edit = WrappedEditor(self.viewport())
        self.title_edit.setFont(self.font_body)
        self.note_edit.setFont(self.font_note)
        self.note_edit.setPlaceholderText("ノートを書く…（Escで本文に戻る）")
        # Publish the committed note before layoutChanged; QPlainTextEdit's
        # outer textChanged slots otherwise run after this editor's layout.
        self.note_edit.textEdited.connect(lambda text: self.edited("note", text))
        self.title_edit.layoutChanged.connect(self.editor_layout_changed)
        self.note_edit.layoutChanged.connect(self.editor_layout_changed)

    def field_width(self, depth):
        return max(self.metrics.height() * 3, self.viewport().width() - 48 - depth * self.indent - 28)

    def field_document(self, node_id, field):
        node = self.outline.nodes[node_id]
        depth = self.rows[self.row_lookup[node_id]][1]
        font = self.font_body if field == "text" else self.font_note
        width = self.field_width(depth)
        key = (getattr(node, field), font.toString(), width)
        cached = self.documents.get((node_id, field))
        if cached is None or cached[0] != key:
            document = QTextDocument()
            document.setDocumentMargin(0)
            document.setDefaultFont(font)
            option = document.defaultTextOption()
            option.setWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
            document.setDefaultTextOption(option)
            document.setPlainText(key[0])
            document.setTextWidth(width)
            cached = self.documents[node_id, field] = (key, document)
        return cached[1]

    def field_height(self, node_id, field):
        minimum = self.title_height if field == "text" else self.note_line
        height = math.ceil(self.field_document(node_id, field).size().height()) + 8
        if node_id == self.edit_id and field == self.edit_field:
            editor = self.title_edit if field == "text" else self.note_edit
            height = max(height, editor.needed_height() + 4)
        return max(minimum, height)

    def node_width(self, node_id, depth):
        return 48 + depth * self.indent + self.field_width(depth) + 4

    def node_height(self, node_id):
        has_note = self.outline.nodes[node_id].note or (node_id == self.edit_id and self.edit_field == "note")
        return self.field_height(node_id, "text") + (self.field_height(node_id, "note") + 8 if has_note else 0)

    def recalculate_offsets(self):
        if self._reflowing:
            return
        self._reflowing = True
        try:
            self.documents = {key: value for key, value in self.documents.items() if key[0] in self.row_lookup}
            if self.edit_id in self.row_lookup:
                width = self.field_width(self.rows[self.row_lookup[self.edit_id]][1])
                self.title_edit.resize(width, self.title_edit.height())
                self.note_edit.resize(width, self.note_edit.height())
            super().recalculate_offsets()
        finally:
            self._reflowing = False

    def update_scrollbars(self):
        self.verticalScrollBar().setPageStep(self.viewport().height())
        self.verticalScrollBar().setSingleStep(self.title_height)
        self.set_vertical_pan_range(self.offsets[-1] + 16)
        self.horizontalScrollBar().setPageStep(self.viewport().width())
        self.horizontalScrollBar().setRange(0, max(0, max(self.widths, default=0) + 24 - self.viewport().width()))
        self.position_editor()
        self.viewport().update()

    def position_editor(self):
        if self.edit_id not in self.row_lookup:
            return
        row = self.row_lookup[self.edit_id]
        depth = self.rows[row][1]
        x = 48 + depth * self.indent - self.horizontalScrollBar().value()
        y = self.offsets[row] - self.verticalScrollBar().value()
        height = self.field_height(self.edit_id, "text")
        width = self.field_width(depth)
        self.title_edit.setGeometry(x, y + 4, width, height - 4)
        self.note_edit.setGeometry(x, y + height + 4, width, self.field_height(self.edit_id, "note"))
        # The outer outline owns scrolling, including when the caret moves.
        self.title_edit.verticalScrollBar().setValue(0)
        self.note_edit.verticalScrollBar().setValue(0)

    def ensure_caret(self, *_):
        if self.loading or self._reflowing or self.edit_id not in self.row_lookup:
            return
        editor = self.title_edit if self.edit_field == "text" else self.note_edit
        if editor.text() != getattr(self.outline.nodes[self.edit_id], self.edit_field):
            return  # Qt can emit cursorPositionChanged before the text change.
        caret = editor.cursorRect().translated(editor.pos())
        bar = self.verticalScrollBar()
        if caret.bottom() > self.viewport().height() - 12:
            bar.setValue(bar.value() + caret.bottom() - self.viewport().height() + 12)
        elif caret.top() < 12:
            bar.setValue(bar.value() + caret.top() - 12)

    def edited(self, field, text):
        if self.loading or self.edit_id not in self.outline.nodes:
            return
        if text == getattr(self.outline.nodes[self.edit_id], field):
            return
        getattr(self.outline, "set_" + field)(self.edit_id, text)
        self.window.changed()
        if self.edit_id == self.outline.focus_id:
            self.window.update_breadcrumbs()

    def editor_layout_changed(self):
        if (self.loading or self._reflowing or self.edit_id not in self.row_lookup
                or self.edit_id not in self.outline.nodes):
            return
        self._reflowing = True
        try:
            row = self.row_lookup[self.edit_id]
            old_height = self.offsets[row + 1] - self.offsets[row]
            delta = self.node_height(self.edit_id) - old_height
            if delta:
                for index in range(row + 1, len(self.offsets)):
                    self.offsets[index] += delta
            self.update_scrollbars()
        finally:
            self._reflowing = False
        self.ensure_caret()

    def resizeEvent(self, event):
        self.widths = [self.node_width(node_id, depth) for node_id, depth in self.rows]
        self.recalculate_offsets()
        self.ensure_caret()

    def paintEvent(self, event):
        colors = self.window.colors
        painter = QPainter(self.viewport())
        painter.fillRect(event.rect(), QColor(colors["background"]))
        sy, sx = self.verticalScrollBar().value(), self.horizontalScrollBar().value()
        start = max(0, bisect.bisect_right(self.offsets, sy) - 1)
        for row in range(start, len(self.rows)):
            node_id, depth = self.rows[row]
            node = self.outline.nodes[node_id]
            y, x = self.offsets[row] - sy, 48 + depth * self.indent - sx
            if y > self.viewport().height():
                break
            active = node_id == self.edit_id
            if active:
                painter.fillRect(0, y, self.viewport().width(), self.node_height(node_id), QColor(colors["active"]))
            if depth:
                painter.setPen(QColor(colors["guide"]))
                painter.drawLine(x - self.indent - 9, y, x - self.indent - 9, y + self.node_height(node_id))
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(colors["triangle"]))
            cy = y + self.title_height // 2
            if node.children:
                cx = x - 28
                pts = ([QPoint(cx - 3, cy - 5), QPoint(cx + 3, cy), QPoint(cx - 3, cy + 5)]
                       if node.collapsed and node_id != self.outline.focus_id else
                       [QPoint(cx - 5, cy - 3), QPoint(cx + 5, cy - 3), QPoint(cx, cy + 3)])
                painter.drawPolygon(QPolygon(pts))
            painter.setBrush(QColor(colors["branch"] if node.children else colors["bullet"]))
            painter.drawEllipse(QPoint(x - 12, cy), 4, 4)
            for field in ("text", "note"):
                if (active and field == self.edit_field) or (field == "note" and not node.note):
                    continue
                document = self.field_document(node_id, field)
                font = QFont(self.font_body if field == "text" else self.font_note)
                font.setStrikeOut(field == "text" and node.completed)
                document.setDefaultFont(font)
                context = document.documentLayout().PaintContext()
                context.palette.setColor(context.palette.Text, QColor(colors["text" if field == "text" else "note"]))
                painter.save()
                dy = y + 4 + (self.field_height(node_id, "text") if field == "note" else 0)
                painter.translate(x, dy)
                context.clip = QRectF(event.rect()).translated(-x, -dy)
                document.documentLayout().draw(painter, context)
                painter.restore()

    def mousePressEvent(self, event):
        row = bisect.bisect_right(self.offsets, event.y() + self.verticalScrollBar().value()) - 1
        if event.button() == Qt.LeftButton and 0 <= row < len(self.rows):
            node_id, depth = self.rows[row]
            x = 48 + depth * self.indent - self.horizontalScrollBar().value()
            y = self.offsets[row] - self.verticalScrollBar().value()
            if event.x() >= x - 4:
                if self.composing:
                    from PyQt5.QtWidgets import QApplication
                    QApplication.inputMethod().commit()
                    if self.composing:
                        return
                field = "note" if event.y() - y >= self.field_height(node_id, "text") else "text"
                self.begin_edit(node_id, field)
                editor = self.title_edit if field == "text" else self.note_edit
                editor.setTextCursor(editor.cursorForPosition(event.pos() - editor.pos()))
                return
        super().mousePressEvent(event)

    def handle_key(self, event, editor):
        if editor is self.title_edit and event.key() in (Qt.Key_Up, Qt.Key_Down) and event.modifiers() == Qt.NoModifier:
            cursor = editor.textCursor()
            operation = QTextCursor.Up if event.key() == Qt.Key_Up else QTextCursor.Down
            probe = QTextCursor(cursor)
            if probe.movePosition(operation):
                return False
        return super().handle_key(event, editor)
