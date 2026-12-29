"""Horizontal outline with fixed-width fields and item/page navigation."""
import bisect
import math

from PyQt5.QtCore import QEvent, QPoint, QRect, QRectF, Qt, pyqtSignal
from PyQt5.QtGui import QColor, QFont, QFontMetricsF, QInputMethodEvent, QKeyEvent, QPainter, QPolygon, QRegion, QTextCursor, QTextDocument, QTextOption
from PyQt5.QtWidgets import QPlainTextEdit

from .app import ITEM_GAP, OutlineView, python_position, utf16_position
from .ime import ThemedPlainTextEdit
from .staircase import staircase_bases
from .vertical_view import OverflowIndicator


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
        self._cached_block = None
        self.preedit = ""
        self.setFrameShape(QPlainTextEdit.NoFrame)
        self.setLineWrapMode(QPlainTextEdit.WidgetWidth)
        self.setWordWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setUndoRedoEnabled(False)
        self.document().setDocumentMargin(0)
        self.cursorPositionChanged.connect(self._cache_current_block)
        self.textChanged.connect(self._changed)

    def _release_block(self):
        block, self._cached_block = self._cached_block, None
        if block is not None and block.isValid():
            block.layout().setCacheEnabled(False)

    def _cache_current_block(self):
        # Qt can reuse shaped glyphs for caret positioning, scrolling and
        # painting. Follow only the active paragraph, even in long notes.
        if not self.hasFocus():
            return
        block = self.textCursor().block()
        if block != self._cached_block:
            self._release_block()
            self._cached_block = block
        # Replacing the text can create a new layout at the same block.
        block.layout().setCacheEnabled(True)

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self._cache_current_block()

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self._release_block()

    def _changed(self):
        if self._processing_input:
            return
        self._cache_current_block()
        text = self.text()
        if text != self._last_text:
            self._last_text = text
            if not self._setting:
                self.textEdited.emit(text)
        self.layoutChanged.emit()

    def inputMethodEvent(self, event):
        # A plain preedit changes the block layout but not the manuscript.
        # Qt can emit textChanged even then. Re-read text for all edits,
        # including replacement or composition over an existing selection.
        may_edit = (event.commitString() or event.replacementStart() or event.replacementLength()
                    or self.hasSelectedText()
                    or any(a.type == QInputMethodEvent.Selection for a in event.attributes()))
        self.preedit = event.preeditString()
        self._processing_input = True
        try:
            super().inputMethodEvent(event)
        finally:
            self._processing_input = False
        if may_edit:
            self._changed()
        else:
            self._cache_current_block()
            self.layoutChanged.emit()

    def keyPressEvent(self, event):
        # The input method receives keys before QWidget. A navigation key
        # or deletion key passed on during preedit must not edit the
        # committed text or insert a tab/newline into a title.
        if self.preedit and event.key() in (Qt.Key_Tab, Qt.Key_Backtab, Qt.Key_Return, Qt.Key_Enter,
                                           Qt.Key_Backspace, Qt.Key_Delete,
                                           Qt.Key_Up, Qt.Key_Down, Qt.Key_Left, Qt.Key_Right,
                                           Qt.Key_PageUp, Qt.Key_PageDown, Qt.Key_Home, Qt.Key_End):
            event.accept()
            return
        if self.single_line and event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Tab, Qt.Key_Backtab):
            event.accept()
            return
        super().keyPressEvent(event)

    def text(self):
        return self.toPlainText()

    def setDocument(self, document):
        # setDocument can delete the old document and invalidate its handles.
        self._release_block()
        super().setDocument(document)
        self._cache_current_block()
        self._last_text = self.text()

    def setText(self, text):
        self._setting = True
        self.preedit = ""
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

    def ensureCursorVisible(self):
        super().ensureCursorVisible()
        # Qt rounds the document width to an integer, but emoji/fallback
        # glyph advances can be fractional. Allow the final caret pixel too.
        bar = self.horizontalScrollBar()
        excess = self.cursorRect().right() - self.viewport().rect().right()
        if excess > 0:
            target = bar.value() + excess
            bar.setMaximum(max(bar.maximum(), target))
            bar.setValue(target)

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
        self._stair_base_depth = 0
        self._stair_anchor_id = None
        self._stair_bases = {}
        self._stair_focus_id = None
        self._cursor_positions = {}
        self._item_scroll = {}
        self._loaded_field = None
        self._tab_held = self._tab_used = False
        self._overflow_indicators = []
        self._overflow_edges = None
        self._item_spacing = None
        self._pan_widths_source = None
        self._pan_widths_suffix = []
        super().__init__(window)

    def create_editors(self):
        self.title_edit = WrappedEditor(self.viewport(), single_line=True)
        self.note_edit = WrappedEditor(self.viewport())
        self.title_edit.setFont(self.font_body)
        self.note_edit.setFont(self.font_note)
        for editor in (self.title_edit, self.note_edit):
            editor.setLineWrapMode(QPlainTextEdit.WidgetWidth if self.wrapped else QPlainTextEdit.NoWrap)
            editor.horizontalScrollBar().valueChanged.connect(self.remember_scroll)
            # Qt grows the range *before* advancing its value, sometimes
            # twice for one character. Let remember_scroll handle the final
            # edges synchronously; only a range-only change needs this check.
            editor.horizontalScrollBar().rangeChanged.connect(self._refresh_field_overflow, Qt.QueuedConnection)
        self.note_edit.setPlaceholderText("ノートを書く…（Escで本文に戻る）")
        self.title_edit.layoutChanged.connect(self.editor_layout_changed)
        self.note_edit.layoutChanged.connect(self.editor_layout_changed)

    @property
    def wrapped(self):
        return bool((self.outline.appearance or {}).get("wrap_lines", False))

    def field_width(self, depth, node_id=None):
        return max(self.metrics.height() * 3, self.viewport().width() - 48 - self.display_depth(depth, node_id) * self.indent - 28)

    def field_document(self, node_id, field):
        node = self.outline.nodes[node_id]
        depth = self.rows[self.row_lookup[node_id]][1]
        font = self.font_body if field == "text" else self.font_note
        width = self.field_width(depth, node_id)
        key = (getattr(node, field), font.toString(), width, self.wrapped)
        cached = self.documents.get((node_id, field))
        if cached is None or cached[0] != key:
            document = QTextDocument()
            document.setDocumentMargin(0)
            document.setDefaultFont(font)
            option = document.defaultTextOption()
            option.setWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere if self.wrapped else QTextOption.NoWrap)
            document.setDefaultTextOption(option)
            document.setPlainText(key[0])
            document.setTextWidth(width if self.wrapped else -1)
            cached = self.documents[node_id, field] = (key, document)
        return cached[1]

    def field_height(self, node_id, field):
        minimum = self.title_height if field == "text" else self.note_line
        if node_id == self.edit_id and field == self.edit_field:
            editor = self.title_edit if field == "text" else self.note_edit
            height = editor.needed_height() + 4
            # The native editor already laid out the visible line, including
            # IME preedit. Don't build a second, hidden QTextDocument on
            # every keystroke. A hidden or resizing wrapped field may
            # not have settled at the target width yet.
            if not self.loading and self._loaded_field == (node_id, field):
                depth = self.rows[self.row_lookup[node_id]][1]
                if not self.wrapped or (editor.isVisible()
                        and editor.viewport().width() == self.field_width(depth, node_id)):
                    return max(minimum, height)
        else:
            height = 0
        height = max(height, math.ceil(self.field_document(node_id, field).size().height()) + 8)
        return max(minimum, height)

    def node_width(self, node_id, depth):
        return 48 + self.display_depth(depth, node_id) * self.indent + self.field_width(depth, node_id) + 4

    def node_height(self, node_id):
        has_note = self.outline.nodes[node_id].note or (node_id == self.edit_id and self.edit_field == "note")
        # Match a vertical item's one-column extent (column + padding + gap).
        # Native line spacing *within* wrapped paragraphs stays unchanged.
        font_key = self.font_body.toString()
        if self._item_spacing is None or self._item_spacing[0] != font_key:
            metrics = QFontMetricsF(self.font_body)
            column = max(10, math.ceil(max(metrics.horizontalAdvance("あ"), metrics.height()) * 1.45))
            self._item_spacing = (font_key, column + 8)
        height = self.field_height(node_id, "text") + (self.field_height(node_id, "note") + 8 if has_note else 0)
        return max(height, self._item_spacing[1]) + ITEM_GAP

    def _measure_offsets(self):
        self._ensure_stair_bases()
        self.widths = [self.node_width(node_id, depth) for node_id, depth in self.rows]
        self.documents = {key: value for key, value in self.documents.items() if key[0] in self.row_lookup}
        self._cursor_positions = {key: value for key, value in self._cursor_positions.items() if key[0] in self.outline.nodes}
        self._restart_item_fields.intersection_update(self._cursor_positions)
        self._item_scroll = {key: value for key, value in self._item_scroll.items() if key[0] in self.outline.nodes}
        if self.edit_id in self.row_lookup:
            width = self.field_width(self.rows[self.row_lookup[self.edit_id]][1], self.edit_id)
            self.title_edit.resize(width, self.title_edit.height())
            self.note_edit.resize(width, self.note_edit.height())
        self.offsets = [16]
        for node_id, _ in self.rows:
            self.offsets.append(self.offsets[-1] + self.node_height(node_id))

    def recalculate_offsets(self):
        if self._reflowing:
            return
        self._reflowing = True
        try:
            self._measure_offsets()
            self.update_scrollbars()
        finally:
            self._reflowing = False

    def _update_scroll_ranges(self):
        self.verticalScrollBar().setPageStep(self.viewport().height())
        self.verticalScrollBar().setSingleStep(self.title_height)
        self.verticalScrollBar().setRange(0, max(0, self.offsets[-1] + 16 - self.viewport().height(),
                                                self.offsets[-2] - 16 if self.rows else 0))
        self.horizontalScrollBar().setPageStep(self.viewport().width())
        self.horizontalScrollBar().setSingleStep(self.indent)
        self._update_horizontal_pan_range()

    def _update_horizontal_pan_range(self):
        # Rows before the page keep their original indentation, but must not
        # create blank sideways travel once they have left the screen. Cache
        # suffix maxima when widths change so scrolling never rescans them.
        if self._pan_widths_source is not self.widths:
            self._pan_widths_source = self.widths
            self._pan_widths_suffix = [0] * (len(self.widths) + 1)
            for row in range(len(self.widths) - 1, -1, -1):
                self._pan_widths_suffix[row] = max(self.widths[row], self._pan_widths_suffix[row + 1])
        first = max(0, min(len(self.widths),
                          bisect.bisect_right(self.offsets, self.verticalScrollBar().value() + 16) - 1))
        maximum = self._pan_widths_suffix[first]
        previous = self._reflowing
        self._reflowing = True
        try:
            self.horizontalScrollBar().setRange(0, max(0, maximum + 24 - self.viewport().width()))
        finally:
            self._reflowing = previous

    def update_scrollbars(self, damage=None):
        previous = self._reflowing
        self._reflowing = True
        old_view = (self.horizontalScrollBar().value(), self.verticalScrollBar().value(), self.viewport().size())
        try:
            # The last item may be deliberately brought to the top, one item
            # at a time. Pressing past the last item never expands this range.
            self._update_scroll_ranges()
            # Range clamps may emit scrollContentsBy synchronously. Apply only
            # the final geometry, after both ranges have reached their bounds.
            self.position_editor()
        finally:
            self._reflowing = previous
        new_view = (self.horizontalScrollBar().value(), self.verticalScrollBar().value(), self.viewport().size())
        if damage is None or old_view != new_view:
            self.viewport().update()
        else:
            self.viewport().update(damage.intersected(self.viewport().rect()))

    def scrollContentsBy(self, dx, dy):
        if not self._reflowing:
            self.position_editor()
            self.viewport().update()

    def position_editor(self):
        if self.edit_id not in self.row_lookup:
            return
        self._update_horizontal_pan_range()
        row = self.row_lookup[self.edit_id]
        depth = self.rows[row][1]
        x = 48 + self.display_depth(depth, self.edit_id) * self.indent - self.horizontalScrollBar().value()
        y = self.offsets[row] - self.verticalScrollBar().value()
        height = self.field_height(self.edit_id, "text")
        width = self.field_width(depth, self.edit_id)
        self.title_edit.setGeometry(x, y + 4, width, height - 4)
        self.note_edit.setGeometry(x, y + height + 4, width, self.field_height(self.edit_id, "note"))
        # The outer outline owns scrolling, including when the caret moves.
        self.title_edit.verticalScrollBar().setValue(0)
        self.note_edit.verticalScrollBar().setValue(0)
        self.update_overflow_indicators()

    def ensure_caret(self, *_, after_layout=False):
        if self.loading or self._reflowing or self.edit_id not in self.row_lookup:
            return
        editor = self.title_edit if self.edit_field == "text" else self.note_edit
        text = getattr(self.outline.nodes[self.edit_id], self.edit_field)
        # layoutChanged follows publication of the committed text. Only
        # independent cursor signals can arrive before that publication.
        if not after_layout and editor.text() != text:
            return  # Qt can emit cursorPositionChanged before the text change.
        editor.ensureCursorVisible()
        editor.verticalScrollBar().setValue(0)
        caret = editor.cursorRect().translated(editor.pos())
        bar = self.verticalScrollBar()
        previous_scroll = bar.value()
        if caret.bottom() > self.viewport().height() - 12:
            bar.setValue(bar.value() + caret.bottom() - self.viewport().height() + 12)
        elif caret.top() < 12:
            bar.setValue(bar.value() + caret.top() - 12)
        # Rebase only when following the caret changes the page, or when
        # indentation leaves too little room to write. Keep the caret's
        # screen height across the reflow, including very long wrapped rows.
        depth = self.rows[self.row_lookup[self.edit_id]][1]
        leader = max(0, min(self.row_lookup[self.edit_id], bisect.bisect_right(self.offsets, bar.value() + 16) - 1))
        available = self.viewport().width() - 76 - self.display_depth(depth, self.edit_id) * self.indent
        if bar.value() != previous_scroll or available < self.metrics.height() * 3:
            anchor_id, base = self.rows[leader]
            if (anchor_id, base) == (self._stair_anchor_id, self._stair_base_depth):
                self._ensure_stair_bases()
                proposed = self._stair_bases
            else:
                proposed = staircase_bases(self.rows, anchor_id, base)
            next_depth = max(0, depth - proposed.get(self.edit_id, 0))
            if self.viewport().width() - 76 - next_depth * self.indent < self.metrics.height() * 3:
                # A later group keeps its own parent/child indentation. If it
                # still leaves too little width, bring the active row to top.
                leader = self.row_lookup[self.edit_id]
                anchor_id, base = self.rows[leader]
            if (anchor_id, base) != (self._stair_anchor_id, self._stair_base_depth):
                screen_y = editor.cursorRect().translated(editor.pos()).top()
                self._stair_anchor_id, self._stair_base_depth = anchor_id, base
                self.recalculate_offsets()
                delta = editor.cursorRect().translated(editor.pos()).top() - screen_y
                bar.setValue(bar.value() + delta)
                if leader == self.row_lookup[self.edit_id]:
                    bar.setValue(max(bar.value(), self.offsets[leader] - 16))
        self.remember_scroll(text=text)

    def remember_scroll(self, *values, text=None):
        if self.loading or self._reflowing or self._loaded_field is None:
            return
        node_id, field = self._loaded_field
        editor = self.title_edit if field == "text" else self.note_edit
        self._item_scroll[node_id, field] = editor.horizontalScrollBar().value()
        # Scrollbar signals don't move the insertion point. Convert from Qt
        # offsets only on caret updates and when leaving a field.
        if not values:
            if text is None:
                text = editor.text()
            cursor = editor.textCursor()
            self._cursor_positions[node_id, field] = len(text) if cursor.atEnd() else python_position(text, cursor.position())
        self._refresh_field_overflow()

    def _field_edges(self):
        maximum = self.item_scroll_maximum()
        scroll = min(self.item_scroll(), maximum)
        return scroll > 0, scroll < maximum

    def _refresh_field_overflow(self, *_):
        # Qt emits range and value changes as the preedit grows. Within a
        # stationary field only crossing a horizontal edge changes a hint.
        # Position, page and theme changes still request a full refresh.
        if (not self.loading and not self._reflowing and self._loaded_field is not None
                and self._field_edges() != self._overflow_edges):
            self.update_overflow_indicators()

    def item_scroll(self, node_id=None, field=None):
        return self._item_scroll.get((node_id or self.edit_id, field or self.edit_field), 0)

    def item_scroll_maximum(self, node_id=None, field=None):
        node_id, field = node_id or self.edit_id, field or self.edit_field
        if (node_id, field) == self._loaded_field:
            editor = self.title_edit if field == "text" else self.note_edit
            return editor.horizontalScrollBar().maximum()
        width = self.field_width(self.rows[self.row_lookup[node_id]][1], node_id)
        return max(0, math.ceil(self.field_document(node_id, field).idealWidth()) + 1 - width)

    def begin_edit(self, node_id, field="text", cursor=None, reanchor=False, page_offset=0, entry_direction=0):
        if node_id not in self.row_lookup:
            return
        self.remember_scroll()
        if self.reset_departed_item_scroll(node_id, field):
            cursor = 0 if cursor is None else cursor
            entry_direction = 0
        old_offsets = self.offsets[:]
        old_page = (self.horizontalScrollBar().value(), self.verticalScrollBar().value(),
                    self.viewport().size(), self._stair_base_depth, self._stair_anchor_id)
        damage = QRegion()
        if self.edit_id in self.row_lookup:
            row = self.row_lookup[self.edit_id]
            damage += QRect(0, self.offsets[row] - old_page[1], self.viewport().width(),
                            self.offsets[row + 1] - self.offsets[row])
        old_editor = self.title_edit if self.edit_field == "text" else self.note_edit
        old_x = old_editor.cursorRect().x()
        selection_changed = self.outline.selected_id != node_id
        if self._loaded_field != (node_id, field):
            self.outline.boundary()
        self.loading = True
        # Reuse the visible editor when moving between items. Hiding it on
        # every arrow key exposes the underlying row and forces another paint.
        editor = self.title_edit if field == "text" else self.note_edit
        (self.note_edit if field == "text" else self.title_edit).hide()
        if self._stair_focus_id != self.outline.focus_id:
            self._stair_focus_id = self.outline.focus_id
            self._stair_base_depth = 0
            self._stair_anchor_id = None
            self._stair_bases = {}
        self.edit_id, self.edit_field = node_id, field
        self.outline.selected_id = node_id
        self.composing = False
        depth = self.rows[self.row_lookup[node_id]][1]
        if reanchor or self.viewport().width() - 76 - self.display_depth(depth, node_id) * self.indent < self.metrics.height() * 3:
            self._stair_base_depth = depth
            self._stair_anchor_id = node_id
        node = self.outline.nodes[node_id]
        font = QFont(self.font_body)
        font.setStrikeOut(node.completed)
        if self.title_edit.font() != font:
            self.title_edit.setFont(font)
        # Qt can reset the previous item's composition without sending an
        # empty IME event. Clear both its layout and the cached preedit when
        # loading the new field, even if both items have empty text.
        if self.title_edit.preedit or self.title_edit.text() != node.text:
            self.title_edit.setText(node.text)
        if self.note_edit.preedit or self.note_edit.text() != node.note:
            self.note_edit.setText(node.note)
        self._loaded_field = (node_id, field)
        self._overflow_edges = None
        previous = self._reflowing
        self._reflowing = True
        try:
            # Measure and clamp first; apply only the final editor geometry.
            # A selection-only move does not invalidate every outline row.
            self._measure_offsets()
            self._update_scroll_ranges()
            if reanchor:
                self.horizontalScrollBar().setValue(0)
                page_offset = min(page_offset, max(0, self.node_height(node_id) - self.metrics.height() - 8))
                self.verticalScrollBar().setValue(self.offsets[self.row_lookup[node_id]] - 16 + page_offset)
            self.position_editor()
            # A previously hidden note does not settle its wrapped layout
            # until shown. Settle it at the final size before hit-testing.
            editor.show()
            text = getattr(node, field)
            position = self._cursor_positions.get((node_id, field), len(text)) if cursor is None else cursor
            editor.setCursorPosition(utf16_position(text, position))
            editor.horizontalScrollBar().setValue(self.item_scroll(node_id, field))
            if entry_direction:
                edge = editor.textCursor()
                edge.movePosition(QTextCursor.Start if entry_direction > 0 else QTextCursor.End)
                y = editor.cursorRect(edge).center().y()
                editor.setTextCursor(editor.cursorForPosition(QPoint(old_x, y)))
            if reanchor:
                # Place the caret on this page, so ensuring it cannot rewind to
                # a remembered position on an earlier page of a long item.
                field_offset = self.field_height(node_id, "text") if field == "note" else 0
                # Qt may scroll its internal viewport while restoring the
                # remembered cursor. This page offset is document-relative.
                editor.verticalScrollBar().setValue(0)
                editor.setTextCursor(editor.cursorForPosition(QPoint(0, max(0, page_offset - field_offset))))
            editor.verticalScrollBar().setValue(0)
        finally:
            self._reflowing = previous
        # The scroll area can receive initial focus when attached to the
        # window. Route the first keystroke to the current editor as well.
        self.setFocusProxy(editor)
        editor.setFocus(Qt.OtherFocusReason)
        self.loading = False
        self.ensure_caret()
        page = (self.horizontalScrollBar().value(), self.verticalScrollBar().value(),
                self.viewport().size(), self._stair_base_depth, self._stair_anchor_id)
        if old_offsets != self.offsets or old_page != page:
            self.viewport().update()
        else:
            row = self.row_lookup[node_id]
            damage += QRect(0, self.offsets[row] - page[1], self.viewport().width(),
                            self.offsets[row + 1] - self.offsets[row])
            self.viewport().update(damage.intersected(QRegion(self.viewport().rect())))
        self.window.update_status()
        if selection_changed:
            self.window.changed()

    def step_items(self, direction):
        row = self.row_lookup[self.edit_id] + direction
        if 0 <= row < len(self.rows):
            self.begin_edit(self.rows[row][0], cursor=0, reanchor=True)

    def page_items(self, direction):
        bar = self.verticalScrollBar()
        desired = max(0, min(bar.maximum(), bar.value() + direction * max(1, self.viewport().height() - 32)))
        if desired == bar.value():
            return
        row = max(0, min(len(self.rows) - 1, bisect.bisect_right(self.offsets, desired + 16) - 1))
        node_id = self.rows[row][0]
        offset = max(0, desired - (self.offsets[row] - 16))
        # Snap ordinary items to their beginning; page within oversized ones.
        if self.offsets[row + 1] - self.offsets[row] <= self.viewport().height() - 32:
            offset = 0
        field = "note" if offset >= self.field_height(node_id, "text") and self.outline.nodes[node_id].note else "text"
        self.begin_edit(node_id, field, reanchor=True, page_offset=offset)

    def jump_item_edge(self, direction):
        editor = self.title_edit if self.edit_field == "text" else self.note_edit
        editor.setCursorPosition(0 if direction < 0 else utf16_position(editor.text(), len(editor.text())))
        editor.ensureCursorVisible()
        self.ensure_caret()

    def advance_tail_view(self):
        """Hide one leader, keeping the selected empty trailing child."""
        bar = self.verticalScrollBar()
        leader = max(0, bisect.bisect_right(self.offsets, bar.value() + 16) - 1)
        if leader >= self.row_lookup[self.edit_id]:
            return
        previous = self._reflowing
        self._reflowing = True
        try:
            self._stair_anchor_id, self._stair_base_depth = self.rows[leader + 1]
            self._measure_offsets()
            self._update_scroll_ranges()
            bar.setValue(self.offsets[leader + 1] - 16)
            self.horizontalScrollBar().setValue(0)
            self.position_editor()
        finally:
            self._reflowing = previous
        self.viewport().update()

    def update_overflow_indicators(self, *_):
        if not self.rows or self.loading:
            return
        if self._loaded_field is not None:
            self._overflow_edges = self._field_edges()
        colors = self.window.colors
        viewport = self.viewport().rect()
        sy = self.verticalScrollBar().value()
        hints = []
        # The 16px leading margin is not another partially visible item.
        start = max(0, bisect.bisect_right(self.offsets, sy + 16) - 1)
        for row in range(start, len(self.rows)):
            node_id, depth = self.rows[row]
            y = self.offsets[row] - sy + 4
            if y >= viewport.height():
                break
            x = 48 + self.display_depth(depth, node_id) * self.indent - self.horizontalScrollBar().value()
            for field in ("text", "note"):
                if field == "note" and not (self.outline.nodes[node_id].note or (node_id, field) == self._loaded_field):
                    continue
                height = self.field_height(node_id, field)
                rect = QRect(x, y, self.field_width(depth, node_id), height)
                visible = rect.intersected(viewport)
                if visible.height() >= 10 and visible.width() >= 20:
                    maximum = self.item_scroll_maximum(node_id, field)
                    scroll = min(self.item_scroll(node_id, field), maximum)
                    bg = colors["active" if node_id == self.edit_id else "background"]
                    for direction, show, point in (
                        ("left", scroll > 0 or rect.left() < 0, QPoint(max(0, visible.left() - 24), visible.top())),
                        ("right", scroll < maximum or rect.right() > viewport.right(), QPoint(min(viewport.width() - 10, visible.right() + 3), visible.top())),
                        ("up", rect.top() < 0, QPoint(min(viewport.width() - 10, visible.right() + 3), visible.top() + 10)),
                        ("down", rect.bottom() > viewport.bottom(), QPoint(min(viewport.width() - 10, visible.right() + 3), visible.bottom() - 9)),
                    ):
                        if show:
                            hints.append(((node_id, field, direction), point, bg))
                y += height
        if sy > 0:
            hints.append(((None, None, "up"), QPoint(4, 2), colors["background"]))
        if self.offsets[-1] - sy > viewport.height():
            hints.append(((None, None, "down"), QPoint(4, viewport.height() - 12), colors["background"]))
        while len(self._overflow_indicators) < len(hints):
            self._overflow_indicators.append(OverflowIndicator(self.viewport()))
        for indicator, (key, point, bg) in zip(self._overflow_indicators, hints):
            indicator.configure(key, point, colors["muted"], bg)
        for indicator in self._overflow_indicators[len(hints):]:
            indicator.hide()

    def edited(self, field, text):
        if self.loading or self.edit_id not in self.outline.nodes:
            return
        if text == getattr(self.outline.nodes[self.edit_id], field):
            return
        getattr(self.outline, "set_" + field)(self.edit_id, text)
        self.window.changed(text_only=True)
        if self.edit_id == self.outline.focus_id:
            self.window.update_breadcrumbs()

    def editor_layout_changed(self):
        if (self.loading or self._reflowing or self.edit_id not in self.row_lookup
                or self.edit_id not in self.outline.nodes):
            return
        # The native editor paints its own committed and composing text.
        # Keep the surrounding row intact unless the field itself resized;
        # even a small height change inside the row padding can move a note.
        editor = self.title_edit if self.edit_field == "text" else self.note_edit
        padding = 4 if self.edit_field == "text" else 0
        if editor.height() + padding == self.field_height(self.edit_id, self.edit_field):
            self.ensure_caret(after_layout=True)
            return
        self._reflowing = True
        try:
            row = self.row_lookup[self.edit_id]
            old_height = self.offsets[row + 1] - self.offsets[row]
            delta = self.node_height(self.edit_id) - old_height
            if delta:
                for index in range(row + 1, len(self.offsets)):
                    self.offsets[index] += delta
            top = self.offsets[row] - self.verticalScrollBar().value()
            # Unchanged row heights leave other items stationary. A wrap or
            # newline changes the positions below this row, but not above it.
            height = self.viewport().height() - top if delta else old_height
            damage = QRect(0, top, self.viewport().width(), height)
            self.update_scrollbars(damage)
        finally:
            self._reflowing = False
        self.ensure_caret(after_layout=True)

    def resizeEvent(self, event):
        self.widths = [self.node_width(node_id, depth) for node_id, depth in self.rows]
        self.recalculate_offsets()
        self.ensure_caret()

    def paintEvent(self, event):
        colors = self.window.colors
        painter = QPainter(self.viewport())
        painter.setClipRect(event.rect())
        painter.fillRect(event.rect(), QColor(colors["background"]))
        sy, sx = self.verticalScrollBar().value(), self.horizontalScrollBar().value()
        start = max(0, bisect.bisect_right(self.offsets, sy + max(16, event.rect().top())) - 1)
        for row in range(start, len(self.rows)):
            node_id, depth = self.rows[row]
            node = self.outline.nodes[node_id]
            depth = self.display_depth(depth, node_id)
            y, x = self.offsets[row] - sy, 48 + depth * self.indent - sx
            if y > event.rect().bottom():
                break
            active = node_id == self.edit_id
            if active or node_id in self.bookmark_ids:
                painter.fillRect(0, y, self.viewport().width(), self.node_height(node_id), QColor(self.item_background(node_id)))
            if depth:
                painter.setPen(QColor(colors["guide"]))
                painter.drawLine(x - self.indent - 9, y, x - self.indent - 9, y + self.node_height(node_id))
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(colors["triangle"]))
            cy = y + self.title_height // 2
            if node.children:
                cx = x - 12
                pts = ([QPoint(cx - 3, cy - 5), QPoint(cx + 3, cy), QPoint(cx - 3, cy + 5)]
                       if node.collapsed and node_id != self.outline.focus_id else
                       [QPoint(cx - 5, cy - 3), QPoint(cx + 5, cy - 3), QPoint(cx, cy + 3)])
                painter.drawPolygon(QPolygon(pts))
            else:
                painter.setBrush(QColor(colors["bullet"]))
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
                width = self.field_width(self.rows[row][1], node_id)
                clip = QRect(x, dy, width, self.field_height(node_id, field)).intersected(event.rect())
                scroll = min(self.item_scroll(node_id, field), self.item_scroll_maximum(node_id, field))
                painter.setClipRect(clip)
                painter.translate(x - scroll, dy)
                context.clip = QRectF(clip).translated(-x + scroll, -dy)
                document.documentLayout().draw(painter, context)
                painter.restore()

    def mousePressEvent(self, event):
        row = bisect.bisect_right(self.offsets, event.y() + self.verticalScrollBar().value()) - 1
        first = max(0, bisect.bisect_right(self.offsets, self.verticalScrollBar().value() + 16) - 1)
        if row < first:
            self.focus_editor()
            return
        if event.button() == Qt.LeftButton and 0 <= row < len(self.rows):
            node_id, depth = self.rows[row]
            x = 48 + self.display_depth(depth, node_id) * self.indent - self.horizontalScrollBar().value()
            y = self.offsets[row] - self.verticalScrollBar().value()
            if x - 22 <= event.x() < x - 4:
                if self.outline.nodes[node_id].children:
                    self.window.mutate(lambda: self.outline.toggle_collapse(node_id), node_id)
                else:
                    self.window.zoom(node_id)
                return
            if event.x() >= x - 4:
                if self.composing:
                    from PyQt5.QtWidgets import QApplication
                    QApplication.inputMethod().commit()
                    if self.composing:
                        return
                field = "note" if self.outline.nodes[node_id].note and event.y() - y >= self.field_height(node_id, "text") else "text"
                self.begin_edit(node_id, field)
                editor = self.title_edit if field == "text" else self.note_edit
                editor.setTextCursor(editor.cursorForPosition(event.pos() - editor.pos()))
                return
        if event.button() == Qt.LeftButton and row >= len(self.rows):
            self.add_item_at_end()
        else:
            self.focus_editor()

    def eventFilter(self, editor, event):
        if self.handle_tab_enter(editor, event):
            return True
        if event.type() == QEvent.FocusOut and not self.loading:
            self._tab_held = self._tab_used = False
        elif event.type() == QEvent.KeyPress and not self.composing:
            if event.key() == Qt.Key_Tab and event.modifiers() == Qt.NoModifier:
                if not event.isAutoRepeat():
                    self._tab_held, self._tab_used = True, False
                event.accept()
                return True
            if self._tab_held and event.key() in (Qt.Key_Shift, Qt.Key_Control, Qt.Key_Alt, Qt.Key_Meta):
                # A modifier pressed after Tab cancels its pending bare-key action.
                self._tab_used = True
            if self._tab_held and event.key() in (Qt.Key_Up, Qt.Key_Down, Qt.Key_Left, Qt.Key_Right) and event.modifiers() == Qt.NoModifier:
                self._tab_used = True
                if event.key() in (Qt.Key_Up, Qt.Key_Down):
                    self.step_items(-1 if event.key() == Qt.Key_Up else 1)
                else:
                    self.jump_item_edge(-1 if event.key() == Qt.Key_Left else 1)
                event.accept()
                return True
            if self._tab_held and not self._tab_used and event.key() not in (Qt.Key_Shift, Qt.Key_Control, Qt.Key_Alt, Qt.Key_Meta):
                self._tab_used = True
                super().handle_key(QKeyEvent(QEvent.KeyPress, Qt.Key_Tab, Qt.NoModifier), editor)
        elif event.type() == QEvent.KeyRelease and event.key() == Qt.Key_Tab and self._tab_held:
            if not event.isAutoRepeat():
                indent = not self._tab_used and event.modifiers() == Qt.NoModifier and not self.composing
                self._tab_held = self._tab_used = False
                if indent:
                    super().handle_key(QKeyEvent(QEvent.KeyPress, Qt.Key_Tab, Qt.NoModifier), editor)
            event.accept()
            return True
        return super().eventFilter(editor, event)

    def handle_key(self, event, editor):
        key, mods = event.key(), event.modifiers()
        if self.composing or editor.preedit:
            return False
        if (key in (Qt.Key_Up, Qt.Key_Down) and mods == Qt.ShiftModifier
                or key in (Qt.Key_PageUp, Qt.Key_PageDown) and mods == Qt.NoModifier):
            self.page_items(-1 if key in (Qt.Key_Up, Qt.Key_PageUp) else 1)
            return True
        if key in (Qt.Key_Left, Qt.Key_Right) and mods == Qt.AltModifier:
            self.pan_horizontal(-1 if key == Qt.Key_Left else 1)
            return True
        if key in (Qt.Key_Left, Qt.Key_Right) and mods in (Qt.NoModifier, Qt.ShiftModifier):
            # Native Qt cursor/selection movement scrolls only this fixed
            # field. Reaching the text end must never pan the whole outline.
            return False
        if editor is self.title_edit and key in (Qt.Key_Up, Qt.Key_Down) and mods == Qt.NoModifier:
            cursor = editor.textCursor()
            if cursor.hasSelection():
                cursor.setPosition(cursor.selectionStart() if key == Qt.Key_Up else cursor.selectionEnd())
                editor.setTextCursor(cursor)
                return True
            operation = QTextCursor.Up if key == Qt.Key_Up else QTextCursor.Down
            probe = QTextCursor(cursor)
            if probe.movePosition(operation):
                return False
            direction = -1 if key == Qt.Key_Up else 1
            if direction < 0 and self.remove_empty_child(event):
                return True
            row = self.row_lookup[self.edit_id] + direction
            if 0 <= row < len(self.rows):
                self.begin_edit(self.rows[row][0], entry_direction=direction)
            elif direction > 0:
                self.add_tail_child(event)
            return True
        return super().handle_key(event, editor)
