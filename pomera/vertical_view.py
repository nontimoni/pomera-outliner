"""A vertically written outline: glyphs downward, branches right to left."""
import bisect

from PyQt5.QtCore import QPoint, QRect, Qt
from PyQt5.QtGui import QColor, QFont, QPainter, QPolygon
from PyQt5.QtWidgets import QApplication

from .app import OutlineView, python_position, utf16_position
from .vertical import VerticalEditor, VerticalLayout, draw_vertical_text


class VerticalOutlineView(OutlineView):
    def __init__(self, window):
        self.title_layouts = {}
        self.note_layouts = {}
        self._row_bottoms = []
        self._in_layout = False
        super().__init__(window)

    def create_editors(self):
        self.title_edit = VerticalEditor(self.viewport())
        self.note_edit = VerticalEditor(self.viewport())
        self.title_edit.setFont(self.font_body)
        self.note_edit.setFont(self.font_note)
        self.title_edit.setPlaceholderText("")
        self.note_edit.setPlaceholderText("ノートを書く…")
        self.title_edit.layoutChanged.connect(self.editor_layout_changed)
        self.note_edit.layoutChanged.connect(self.editor_layout_changed)

    def node_width(self, node_id, depth):
        node = self.outline.nodes[node_id]
        height = self.wrap_height(depth)
        if node_id == self.edit_id:
            self.title_edit.wrap_height = height
            self.note_edit.wrap_height = height
        title = self.title_layouts.get(node_id)
        note = self.note_layouts.get(node_id)
        if title is None or title.text != node.text or title.font.toString() != self.font_body.toString() or title.wrap_height != height:
            title = self.committed_layout(node_id, "text", node.text, self.font_body)
        if note is None or note.text != node.note or note.font.toString() != self.font_note.toString() or note.wrap_height != height:
            note = self.committed_layout(node_id, "note", node.note, self.font_note)
        self.title_layouts[node_id] = title
        self.note_layouts[node_id] = note
        return title.width + (note.width + 10 if node.note or (node_id == self.edit_id and self.edit_field == "note") else 0) + 28

    def committed_layout(self, node_id, field, text, font):
        # The active editor has already laid out the same committed text for
        # its caret. Share it instead of allocating every glyph a second time.
        if node_id == self.edit_id:
            editor = self.title_edit if field == "text" else self.note_edit
            # QFont equality also compares resolve masks inherited from the
            # widget/style. Use the same rendering key as VerticalEditor.
            if not editor.preedit and editor.text() == text and editor.font().toString() == font.toString():
                return editor._layout()
        return VerticalLayout(text, font, wrap_height=self.wrap_height(self.rows[self.row_lookup[node_id]][1]))

    def wrap_height(self, depth):
        if not (self.outline.appearance or {}).get("wrap_lines", False):
            return None
        return max(self.metrics.height() * 2 + 10, self.viewport().height() - 48 - depth * self.indent - 24)

    def row_extent(self, node_id, depth):
        title = self.title_layouts[node_id]
        note = self.note_layouts[node_id]
        title_width, title_height = title.width, title.height
        note_width, note_height = note.width, note.height
        if node_id == self.edit_id:
            editor = self.title_edit if self.edit_field == "text" else self.note_edit
            current = editor._layout()
            if self.edit_field == "text":
                title_width, title_height = current.width, current.height
            else:
                note_width, note_height = current.width, current.height
        has_note = self.outline.nodes[node_id].note or (node_id == self.edit_id and self.edit_field == "note")
        width = title_width + (note_width + 10 if has_note else 0) + 28
        height = max(title_height, note_height) if has_note else title_height
        # The larger clickable empty field is not manuscript content.
        return width, 48 + depth * self.indent + height

    def field_sizes(self, node_id):
        title = self.title_layouts[node_id]
        note = self.note_layouts[node_id]
        title_width, title_height = title.width, max(self.metrics.height() * 6, title.height)
        note_width, note_height = note.width, max(self.note_metrics.height() * 6, note.height)
        # IME composition grows the scrollable area before it is committed.
        if node_id == self.edit_id:
            if self.edit_field == "text":
                title_width = max(title_width, self.title_edit.needed_width())
                title_height = max(title_height, self.title_edit.needed_height())
            else:
                note_width = max(note_width, self.note_edit.needed_width())
                note_height = max(note_height, self.note_edit.needed_height())
        return title_width, title_height, note_width, note_height

    def recalculate_offsets(self):
        if self._in_layout:
            return
        self._in_layout = True
        try:
            # Full document work is needed for structural/font changes, not
            # for every keystroke. Drop caches for hidden/deleted items too.
            self.title_layouts = {key: value for key, value in self.title_layouts.items() if key in self.row_lookup}
            self.note_layouts = {key: value for key, value in self.note_layouts.items() if key in self.row_lookup}
            self.widths, self._row_bottoms = [], []
            for node_id, depth in self.rows:
                self.node_width(node_id, depth)
                width, bottom = self.row_extent(node_id, depth)
                self.widths.append(width)
                self._row_bottoms.append(bottom)
            self.offsets = [16]
            for width in self.widths:
                self.offsets.append(self.offsets[-1] + width)
            self.update_scrollbars()
        finally:
            self._in_layout = False

    def update_scrollbars(self, damage=None):
        previous = self._in_layout
        self._in_layout = True
        old_view = (self.horizontalScrollBar().value(), self.verticalScrollBar().value(), self.viewport().size())
        try:
            self.horizontalScrollBar().setPageStep(self.viewport().width())
            self.horizontalScrollBar().setSingleStep(max(28, self.metrics.height() + 12))
            self.horizontalScrollBar().setRange(0, max(0, self.offsets[-1] + 16 - self.viewport().width()))
            self.verticalScrollBar().setPageStep(self.viewport().height())
            self.verticalScrollBar().setSingleStep(self.indent)
            self.set_vertical_pan_range(max(self._row_bottoms, default=0) + 24)
            if not self.loading:
                self._scroll_to_caret()
            # Range clamps and caret following have now reached their final
            # values. Never resize at the intermediate, pre-scroll position.
            self.position_editor()
        finally:
            self._in_layout = previous
        new_view = (self.horizontalScrollBar().value(), self.verticalScrollBar().value(), self.viewport().size())
        if damage is None or old_view != new_view:
            self.viewport().update()
        else:
            self.viewport().update(damage)

    def field_rects(self, row):
        node_id, depth = self.rows[row]
        content_width = max(self.viewport().width(), self.offsets[-1] + 16)
        right = content_width - self.offsets[row] - self.horizontalScrollBar().value() - 12
        top = 48 + depth * self.indent - self.verticalScrollBar().value()
        title_width, title_height, note_width, note_height = self.field_sizes(node_id)
        title = QRect(int(right - title_width), int(top), int(title_width), int(title_height))
        note = QRect(int(title.left() - 10 - note_width), int(top), int(note_width), int(note_height))
        return title, note

    def position_editor(self):
        if self.edit_id not in self.row_lookup or self.edit_id not in self.title_layouts:
            return
        title, note = self.field_rects(self.row_lookup[self.edit_id])
        with self.title_edit.input_update_batch(), self.note_edit.input_update_batch():
            self.title_edit.set_content_view(title, self.viewport().rect())
            self.note_edit.set_content_view(note, self.viewport().rect())

    def scrollContentsBy(self, dx, dy):
        if not self._in_layout:
            self.position_editor()
            self.viewport().update()

    def editor_layout_changed(self):
        if (self.loading or self._in_layout or self.edit_id not in self.row_lookup
                or self.edit_id not in self.outline.nodes):
            return
        self._in_layout = True
        try:
            row = self.row_lookup[self.edit_id]
            depth = self.rows[row][1]
            self.node_width(self.edit_id, depth)
            width, bottom = self.row_extent(self.edit_id, depth)
            delta = width - self.widths[row]
            self.widths[row] = width
            self._row_bottoms[row] = bottom
            if delta:
                for index in range(row + 1, len(self.offsets)):
                    self.offsets[index] += delta
            # Unchanged column widths leave every other item in place. Limit
            # parent painting to this column, including its old/new height and
            # decorations. Scrolling or a new column still repaints the view.
            damage = None
            if not delta:
                title, note = self.field_rects(row)
                has_note = self.outline.nodes[self.edit_id].note or self.edit_field == "note"
                left = note.left() if has_note else title.left()
                damage = QRect(left - 8, 0, title.right() - left + 20, self.viewport().height())
            self.update_scrollbars(damage)
        finally:
            self._in_layout = False
        self.ensure_caret()

    def begin_edit(self, node_id, field="text", cursor=None):
        if node_id not in self.row_lookup:
            return
        selection_changed = self.outline.selected_id != node_id
        if self.edit_id != node_id or self.edit_field != field:
            self.outline.boundary()
        self.edit_id, self.edit_field = node_id, field
        self.outline.selected_id = node_id
        self.composing = False
        self.loading = True
        self.title_edit.hide()
        self.note_edit.hide()
        node = self.outline.nodes[node_id]
        font = QFont(self.font_body)
        font.setStrikeOut(node.completed)
        self.title_edit.setFont(font)
        self.title_edit.setText(node.text)
        self.note_edit.setPlainText(node.note)
        self.loading = False
        self.recalculate_offsets()
        editor = self.title_edit if field == "text" else self.note_edit
        self.position_editor()
        editor.show()
        editor.setFocus(Qt.OtherFocusReason)
        text = node.text if field == "text" else node.note
        editor.setCursorPosition(utf16_position(text, len(text) if cursor is None else cursor))
        self.ensure_caret()
        self.viewport().update()
        self.window.update_status()
        if selection_changed:
            self.window.changed()

    def ensure_caret(self, *_):
        if self.loading or self._in_layout or self.edit_id not in self.row_lookup:
            return
        self._in_layout = True
        try:
            changed = self._scroll_to_caret()
            if changed:
                self.position_editor()
                self.viewport().update()
        finally:
            self._in_layout = False

    def _scroll_to_caret(self):
        if self.edit_id not in self.row_lookup:
            return False
        editor = self.title_edit if self.edit_field == "text" else self.note_edit
        title, note = self.field_rects(self.row_lookup[self.edit_id])
        field = title if self.edit_field == "text" else note
        origin = field.topLeft() + QPoint(field.width() - editor._layout().width, 0)
        caret = editor.content_caret_rect().translated(origin)
        horizontal = self.horizontalScrollBar()
        vertical = self.verticalScrollBar()
        previous = (horizontal.value(), vertical.value())
        if caret.right() > self.viewport().width() - 24:
            horizontal.setValue(horizontal.value() + caret.right() - self.viewport().width() + 24)
        elif caret.left() < 24:
            horizontal.setValue(horizontal.value() + caret.left() - 24)
        if caret.bottom() > self.viewport().height() - 20:
            vertical.setValue(vertical.value() + caret.bottom() - self.viewport().height() + 20)
        elif caret.top() < 40:
            vertical.setValue(vertical.value() + caret.top() - 40)
        return previous != (horizontal.value(), vertical.value())

    def edited(self, field, text):
        if self.loading or self.edit_id not in self.outline.nodes:
            return
        getattr(self.outline, "set_" + field)(self.edit_id, text)
        # VerticalEditor emits layoutChanged after the committed edit. Update
        # geometry there once, including IME-only changes which do not edit it.
        self.window.changed()
        if self.edit_id == self.outline.focus_id:
            self.window.update_breadcrumbs()

    def visible_row_indices(self):
        # Columns run right to left. Search the cumulative widths instead of
        # calculating field rectangles for every off-screen outline item.
        right = max(self.viewport().width(), self.offsets[-1] + 16) - self.horizontalScrollBar().value() - 12
        start = max(0, bisect.bisect_right(self.offsets, right - self.viewport().width() - 32) - 1)
        stop = min(len(self.rows), bisect.bisect_left(self.offsets, right + 32) + 1)
        return range(start, stop)

    def paintEvent(self, event):
        c = self.window.colors
        painter = QPainter(self.viewport())
        painter.setClipRect(event.rect())
        painter.fillRect(self.viewport().rect(), QColor(c["background"]))
        painter.setRenderHint(QPainter.Antialiasing)
        for row in self.visible_row_indices():
            node_id, depth = self.rows[row]
            title, note = self.field_rects(row)
            node = self.outline.nodes[node_id]
            active = node_id == self.edit_id
            block_left = note.left() if node.note or (active and self.edit_field == "note") else title.left()
            if block_left > self.viewport().width() or title.right() < 0:
                continue
            if active:
                height = max(title.height(), note.height()) if node.note or self.edit_field == "note" else title.height()
                painter.fillRect(QRect(block_left - 8, title.top() - 38, title.right() - block_left + 20, height + 46), QColor(c["active"]))
            if depth:
                painter.setPen(QColor(c["guide"]))
                painter.drawLine(block_left - 8, title.top() - self.indent - 14, title.right() + 8, title.top() - self.indent - 14)
            center = int(title.right() - self.title_layouts[node_id].column_width / 2 - 4)
            painter.setPen(Qt.NoPen)
            if node.children:
                cy = title.top() - 30
                painter.setBrush(QColor(c["triangle"]))
                if node.collapsed and node_id != self.outline.focus_id:
                    points = [QPoint(center - 3, cy - 5), QPoint(center + 3, cy), QPoint(center - 3, cy + 5)]
                else:
                    points = [QPoint(center - 5, cy - 3), QPoint(center + 5, cy - 3), QPoint(center, cy + 3)]
                painter.drawPolygon(QPolygon(points))
            painter.setBrush(QColor(c["branch"] if node.children else c["bullet"]))
            painter.drawEllipse(QPoint(center, title.top() - 14), 4, 4)
            if not (active and self.edit_field == "text"):
                font = QFont(self.font_body)
                font.setStrikeOut(node.completed)
                draw_vertical_text(painter, title, node.text, font, QColor(c["completed"] if node.completed else c["text"]), layout=self.title_layouts[node_id] if node.text else None)
            if node.note and not (active and self.edit_field == "note"):
                draw_vertical_text(painter, note, node.note, self.font_note, QColor(c["note"]), layout=self.note_layouts[node_id])

    def mousePressEvent(self, event):
        if event.button() != Qt.LeftButton:
            super().mousePressEvent(event)
            return
        if self.composing:
            QApplication.inputMethod().commit()
        for row in self.visible_row_indices():
            node_id, depth = self.rows[row]
            title, note = self.field_rects(row)
            center = int(title.right() - self.title_layouts[node_id].column_width / 2 - 4)
            if abs(event.x() - center) <= 10:
                if abs(event.y() - (title.top() - 30)) <= 9 and self.outline.nodes[node_id].children:
                    self.window.mutate(lambda: self.outline.toggle_collapse(node_id), node_id)
                    return
                if abs(event.y() - (title.top() - 14)) <= 9:
                    self.window.zoom(node_id)
                    return
            field = "text" if title.contains(event.pos()) else "note" if note.contains(event.pos()) and self.outline.nodes[node_id].note else None
            if field:
                rect = title if field == "text" else note
                text = self.outline.nodes[node_id].text if field == "text" else self.outline.nodes[node_id].note
                font = self.font_body if field == "text" else self.font_note
                layout = self.title_layouts[node_id] if field == "text" else self.note_layouts[node_id]
                position = layout.position_at(event.pos() - rect.topLeft())
                self.begin_edit(node_id, field, cursor=python_position(text, position))
                return
        if self.rows:
            node_id, _ = self.rows[-1]
            title, note = self.field_rects(len(self.rows) - 1)
            has_note = self.outline.nodes[node_id].note or (node_id == self.edit_id and self.edit_field == "note")
            left = note.left() if has_note else title.left()
            if event.x() < left - 12:
                self.add_item_at_end()
                return
        self.focus_editor()

    def resizeEvent(self, event):
        self.recalculate_offsets()
        self.ensure_caret()

    def handle_key(self, event, editor):
        key, mods = event.key(), event.modifiers()
        # Plain arrows belong to the vertical caret. At the outer edge, move
        # between outline items in reading order (left = next, right = previous).
        if key in (Qt.Key_Up, Qt.Key_Down, Qt.Key_Left, Qt.Key_Right) and mods in (Qt.NoModifier, Qt.ShiftModifier):
            if mods == Qt.NoModifier and key in (Qt.Key_Up, Qt.Key_Down) and not editor.hasSelectedText():
                direction = -1 if key == Qt.Key_Up else 1
                edge = 0 if direction < 0 else utf16_position(editor.text(), len(editor.text()))
                if editor.cursorPosition() == edge:
                    self.pan_vertical(direction)
                    return True
            if mods == Qt.NoModifier and editor is self.title_edit and key in (Qt.Key_Left, Qt.Key_Right):
                layout = editor._layout()
                column, _ = layout.position_location(editor.cursorPosition())
                at_edge = column == layout.columns - 1 if key == Qt.Key_Left else column == 0
                if at_edge:
                    row = self.row_lookup[self.edit_id] + (1 if key == Qt.Key_Left else -1)
                    if 0 <= row < len(self.rows):
                        self.begin_edit(self.rows[row][0], cursor=0)
                        return True
            return False
        return super().handle_key(event, editor)
