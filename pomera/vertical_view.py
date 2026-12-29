"""A vertically written outline: glyphs downward, branches right to left."""
import bisect

from PyQt5.QtCore import QEvent, QPoint, QRect, QRectF, Qt
from PyQt5.QtGui import QColor, QFont, QKeyEvent, QPainter, QPolygon
from PyQt5.QtWidgets import QApplication, QWidget

from .app import ITEM_GAP, OutlineView, python_position, utf16_position
from .vertical import VerticalEditor, VerticalLayout, draw_vertical_text


class OverflowIndicator(QWidget):
    """A small, non-interactive hint above the opaque editing widgets."""
    POINTS = {
        "up": ((1, 7), (5, 2), (9, 7)),
        "down": ((1, 3), (5, 8), (9, 3)),
        "left": ((7, 1), (2, 5), (7, 9)),
        "right": ((3, 1), (8, 5), (3, 9)),
    }

    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WA_OpaquePaintEvent)
        self.setFocusPolicy(Qt.NoFocus)
        self.resize(10, 10)
        self.key = None
        self.style = None

    def configure(self, key, position, foreground, background):
        style = (key[-1], foreground, background)
        self.key = key
        self.move(position)
        if self.style != style:
            self.style = style
            self.update()
        self.show()
        self.raise_()

    def paintEvent(self, event):
        direction, foreground, background = self.style
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(background))
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(foreground))
        painter.drawPolygon(QPolygon([QPoint(*point) for point in self.POINTS[direction]]))


class VerticalOutlineView(OutlineView):
    def indentation(self):
        return max(18, round(super().indentation() * 2 / 3))

    def __init__(self, window):
        self.title_layouts = {}
        self.note_layouts = {}
        self._row_bottoms = []
        self._pan_bottoms = None
        self._in_layout = False
        self._stair_base_depth = 0
        self._stair_anchor_id = None
        self._stair_bases = {}
        self._stair_focus_id = None
        self._item_scroll = {}
        self._cursor_positions = {}
        self._loaded_field = None
        self._tab_held = False
        self._tab_used = False
        self._overflow_indicators = []
        self._placed_fields = None
        self._active_overflow = None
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
        height = self.wrap_height(depth, node_id)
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
        return title.width + (note.width + 10 if node.note or (node_id == self.edit_id and self.edit_field == "note") else 0) + ITEM_GAP

    def committed_layout(self, node_id, field, text, font):
        # The active editor has already laid out the same committed text for
        # its caret. Share it instead of allocating every glyph a second time.
        if node_id == self.edit_id:
            editor = self.title_edit if field == "text" else self.note_edit
            # QFont equality also compares resolve masks inherited from the
            # widget/style. Use the same rendering key as VerticalEditor.
            if not editor.preedit and editor.text() == text and editor.font().toString() == font.toString():
                return editor._layout()
        return VerticalLayout(text, font, wrap_height=self.wrap_height(self.rows[self.row_lookup[node_id]][1], node_id))

    def frame_height(self, depth, node_id=None):
        return max(self.metrics.height() * 2 + 10,
                   self.viewport().height() - 48 - self.display_depth(depth, node_id) * self.indent - 24)

    def wrap_height(self, depth, node_id=None):
        return self.frame_height(depth, node_id) if (self.outline.appearance or {}).get("wrap_lines", False) else None

    def item_scroll(self, node_id=None, field=None):
        return self._item_scroll.get((node_id or self.edit_id, field or self.edit_field), 0)

    def item_scroll_maximum(self, node_id=None, field=None):
        node_id, field = node_id or self.edit_id, field or self.edit_field
        depth = self.rows[self.row_lookup[node_id]][1]
        layout = (self.title_layouts if field == "text" else self.note_layouts)[node_id]
        if node_id == self.edit_id and field == self.edit_field:
            layout = (self.title_edit if field == "text" else self.note_edit)._layout()
        return max(0, layout.height - self.frame_height(depth, node_id))

    def _clamp_item_scroll(self, node_id):
        for field in ("text", "note"):
            key = (node_id, field)
            self._item_scroll[key] = min(self._item_scroll.get(key, 0),
                                         self.item_scroll_maximum(node_id, field))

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
        width = title_width + (note_width + 10 if has_note else 0) + ITEM_GAP
        # Whole-screen panning must include text below a fixed editing frame.
        # Each field's saved local scroll has already consumed part of it.
        height = max(0, title_height - self.item_scroll(node_id, "text"))
        if has_note:
            height = max(height, note_height - self.item_scroll(node_id, "note"))
        # The larger clickable empty field is not manuscript content.
        return width, 48 + self.display_depth(depth, node_id) * self.indent + height

    def _set_row_bottom(self, row, bottom):
        self._row_bottoms[row] = bottom
        # A change in one column can only affect suffixes starting at
        # that column or earlier. Stop as soon as a maximum is unchanged.
        if self._pan_bottoms is not None:
            for index in range(row, -1, -1):
                extent = max(self._row_bottoms[index], self._pan_bottoms[index + 1])
                if extent == self._pan_bottoms[index]:
                    break
                self._pan_bottoms[index] = extent

    def _refresh_item_scroll_extent(self, node_id):
        row = self.row_lookup[node_id]
        self._set_row_bottom(row, self.row_extent(node_id, self.rows[row][1])[1])
        self._update_vertical_pan_range()

    def _update_vertical_pan_range(self):
        # Earlier columns keep their original staircase, but once hidden to
        # the right they must not add empty vertical scrolling to this page.
        # Cache suffix maxima to avoid rescanning the document on page moves.
        if self._pan_bottoms is None:
            self._pan_bottoms = [0] * (len(self._row_bottoms) + 1)
            for row in range(len(self._row_bottoms) - 1, -1, -1):
                self._pan_bottoms[row] = max(self._row_bottoms[row], self._pan_bottoms[row + 1])
        start = min(self.visible_row_indices().start, len(self._row_bottoms))
        previous = self._in_layout
        self._in_layout = True
        try:
            self.set_vertical_pan_range(self._pan_bottoms[start] + 24)
        finally:
            self._in_layout = previous

    def field_sizes(self, node_id):
        title = self.title_layouts[node_id]
        note = self.note_layouts[node_id]
        title_width, note_width = title.width, note.width
        if node_id == self.edit_id:
            if self.edit_field == "text":
                title_width = max(title_width, self.title_edit.needed_width())
            else:
                note_width = max(note_width, self.note_edit.needed_width())
        # The frame's top moves with the whole page, but its lower clipping
        # edge stays on screen so newly revealed continuation can be painted.
        # Keep wrap_height/frame_height independent of this pan: no reflow.
        height = self.frame_height(self.rows[self.row_lookup[node_id]][1], node_id) + self.verticalScrollBar().value()
        return title_width, height, note_width, height

    def recalculate_offsets(self):
        if self._in_layout:
            return
        self._in_layout = True
        try:
            self._measure_offsets()
            self.update_scrollbars()
        finally:
            self._in_layout = False

    def _measure_offsets(self):
        # Pure layout work, with no intermediate editor geometry/IME updates.
        self._ensure_stair_bases()
        self.title_layouts = {key: value for key, value in self.title_layouts.items() if key in self.row_lookup}
        self.note_layouts = {key: value for key, value in self.note_layouts.items() if key in self.row_lookup}
        self._item_scroll = {key: value for key, value in self._item_scroll.items() if key[0] in self.outline.nodes}
        self._cursor_positions = {key: value for key, value in self._cursor_positions.items() if key[0] in self.outline.nodes}
        self._restart_item_fields.intersection_update(self._cursor_positions)
        self.widths, self._row_bottoms = [], []
        self._pan_bottoms = None
        for node_id, depth in self.rows:
            self.node_width(node_id, depth)
            self._clamp_item_scroll(node_id)
            width, bottom = self.row_extent(node_id, depth)
            self.widths.append(width)
            self._row_bottoms.append(bottom)
        self.offsets = [16]
        for width in self.widths:
            self.offsets.append(self.offsets[-1] + width)

    def _update_scroll_ranges(self):
        self.horizontalScrollBar().setPageStep(self.viewport().width())
        self.horizontalScrollBar().setSingleStep(max(28, self.metrics.height() + 12))
        # The final item can be placed on the right edge even on a short page.
        last_start = self.offsets[-2] - 16 if self.rows else 0
        last_width = self.widths[-1] if self.rows else 0
        self.horizontalScrollBar().setRange(0, max(0, last_start + last_width - self.viewport().width() + 48,
                                                 last_start))
        self.verticalScrollBar().setPageStep(self.viewport().height())
        self.verticalScrollBar().setSingleStep(self.indent)
        self._update_vertical_pan_range()

    def update_scrollbars(self, damage=None):
        previous = self._in_layout
        self._in_layout = True
        offsets = self.offsets
        old_view = (self.horizontalScrollBar().value(), self.verticalScrollBar().value(), self.viewport().size())
        try:
            self._update_scroll_ranges()
            if not self.loading:
                self._scroll_to_caret()
            # Range clamps and caret following have now reached their final
            # values. Never resize at the intermediate, pre-scroll position.
            # A staircase rebase can replace every offset even if the
            # resulting page happens to have the same scrollbar values.
            if self.position_editor(same_columns=damage is not None and offsets is self.offsets):
                return
        finally:
            self._in_layout = previous
        new_view = (self.horizontalScrollBar().value(), self.verticalScrollBar().value(), self.viewport().size())
        if damage is None or offsets is not self.offsets or old_view != new_view:
            self.viewport().update()
        else:
            self.viewport().update(damage)

    def field_rects(self, row):
        node_id, depth = self.rows[row]
        right = self.viewport().width() - 24 - (self.offsets[row] - 16) + self.horizontalScrollBar().value()
        top = 48 + self.display_depth(depth, node_id) * self.indent - self.verticalScrollBar().value()
        title_width, title_height, note_width, note_height = self.field_sizes(node_id)
        title = QRect(int(right - title_width), int(top), int(title_width), int(title_height))
        note = QRect(int(title.left() - 10 - note_width), int(top), int(note_width), int(note_height))
        return title, note

    def position_editor(self, *, same_columns=False):
        """Place both fields and return whether the backing page is unchanged."""
        if self.edit_id not in self.row_lookup or self.edit_id not in self.title_layouts:
            return False
        # Reanchor paths change the horizontal origin inside a layout batch;
        # refresh here too, after that final origin has been chosen.
        self._update_vertical_pan_range()
        title, note = self.field_rects(self.row_lookup[self.edit_id])
        viewport = self.viewport().rect()
        with self.title_edit.input_update_batch(), self.note_edit.input_update_batch():
            self.title_edit.set_content_view(title, viewport, self.item_scroll(self.edit_id, "text"))
            self.note_edit.set_content_view(note, viewport, self.item_scroll(self.edit_id, "note"))
        fields = (self.edit_id, self.edit_field, title, note, viewport,
                  self.horizontalScrollBar().value(), self.verticalScrollBar().value())
        if same_columns and self._placed_fields == fields:
            # The editor paints its own text and local scroll. Neither the
            # backing column nor any other field moved, so only this field
            # can have gained or lost an overflow arrow.
            editor, frame = (self.title_edit, title) if self.edit_field == "text" else (self.note_edit, note)
            directions = self._field_overflow(editor._layout(), frame, self.item_scroll(), viewport)
            if directions == self._active_overflow:
                return True
        self._placed_fields = fields
        self.update_overflow_indicators()
        return False

    @staticmethod
    def _field_overflow(layout, frame, scroll, viewport):
        origin = QPoint(frame.left() + frame.width() - layout.width, frame.top() - scroll)
        bounds = layout.text_bounds.translated(origin)
        directions = set()
        if not bounds.isEmpty():
            if bounds.left() < viewport.left():
                directions.add("left")
            if bounds.right() > viewport.right():
                directions.add("right")
        visible = frame.intersected(viewport)
        if not visible.isEmpty():
            directions.update(layout.overflow_directions(QRectF(visible).translated(-origin)) & {"up", "down"})
        return directions

    def update_overflow_indicators(self):
        self._active_overflow = None
        viewport = self.viewport().rect()
        if viewport.width() < 12 or viewport.height() < 12:
            for marker in self._overflow_indicators:
                marker.hide()
            return
        c = self.window.colors
        specs = []
        rows = self.visible_row_indices()
        # Entire items beyond the page also count as a continuation. Folded
        # descendants are absent from rows and do not create page hints.
        horizontal = set()
        if rows.start > 0:
            horizontal.add("right")
        if rows.stop < len(self.rows):
            horizontal.add("left")
        for row in rows:
            node_id, _ = self.rows[row]
            node = self.outline.nodes[node_id]
            active = node_id == self.edit_id
            for field, frame in zip(("text", "note"), self.field_rects(row)):
                if field == "note" and not node.note and not (active and self.edit_field == "note"):
                    continue
                layout = (self.title_layouts if field == "text" else self.note_layouts)[node_id]
                if active and field == self.edit_field:
                    layout = (self.title_edit if field == "text" else self.note_edit)._layout()
                directions = self._field_overflow(layout, frame, self.item_scroll(node_id, field), viewport)
                if active and field == self.edit_field:
                    self._active_overflow = directions
                horizontal.update(directions & {"left", "right"})
                if not directions.intersection(("up", "down")):
                    continue
                x = max(0, min(viewport.width() - 10, frame.right() + 2))
                background = self.item_background(node_id)
                for direction in ("up", "down"):
                    if direction not in directions:
                        continue
                    y = frame.top() - 19 if direction == "up" else frame.bottom() + 3
                    y = max(12, min(viewport.height() - 10, y))
                    specs.append(((node_id, field, direction), QPoint(x, y), background))
        for direction in ("left", "right"):
            if direction in horizontal:
                x = 2 if direction == "left" else viewport.width() - 12
                specs.append(((None, None, direction), QPoint(x, 2), c["background"]))
        # Reuse only as many tiny widgets as can be visible at once. No
        # full-screen transparent overlay or per-document widget allocation.
        for index, (key, position, background) in enumerate(specs):
            if index == len(self._overflow_indicators):
                self._overflow_indicators.append(OverflowIndicator(self.viewport()))
            self._overflow_indicators[index].configure(key, position, c["muted"], background)
        for marker in self._overflow_indicators[len(specs):]:
            marker.hide()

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
            self._clamp_item_scroll(self.edit_id)
            width, bottom = self.row_extent(self.edit_id, depth)
            delta = width - self.widths[row]
            self.widths[row] = width
            self._set_row_bottom(row, bottom)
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

    def remember_cursor(self):
        if self._loaded_field is None:
            return
        node_id, field = self._loaded_field
        if node_id in self.outline.nodes:
            editor = self.title_edit if field == "text" else self.note_edit
            self._cursor_positions[(node_id, field)] = python_position(editor.text(), editor.cursorPosition())

    def begin_edit(self, node_id, field="text", cursor=None, *, reanchor=False, page_offset=0, entry_direction=0):
        if node_id not in self.row_lookup:
            return
        self.remember_cursor()
        if self.reset_departed_item_scroll(node_id, field):
            cursor = 0 if cursor is None else cursor
            entry_direction = 0
        selection_changed = self.outline.selected_id != node_id
        if self.edit_id != node_id or self.edit_field != field:
            self.outline.boundary()
        if self._stair_focus_id != self.outline.focus_id:
            self._stair_focus_id = self.outline.focus_id
            self._stair_base_depth = 0
            self._stair_anchor_id = None
        if reanchor:
            self._stair_base_depth = self.rows[self.row_lookup[node_id]][1]
            self._stair_anchor_id = node_id
        self.edit_id, self.edit_field = node_id, field
        self.outline.selected_id = node_id
        self.composing = False
        self.loading = True
        with self.title_edit.input_update_batch(), self.note_edit.input_update_batch():
            self.title_edit.hide()
            self.note_edit.hide()
            node = self.outline.nodes[node_id]
            font = QFont(self.font_body)
            font.setStrikeOut(node.completed)
            self.title_edit.setFont(font)
            self.title_edit.setText(node.text)
            self.note_edit.setPlainText(node.note)
            editor = self.title_edit if field == "text" else self.note_edit
            text = node.text if field == "text" else node.note
            if cursor is None:
                cursor = self._cursor_positions.get((node_id, field), len(text))
            editor.setCursorPosition(utf16_position(text, max(0, min(len(text), cursor))))
            self._loaded_field = (node_id, field)
            self.recalculate_offsets()
            if entry_direction:
                # Enter through the adjacent edge, retaining this item's
                # remembered reading height rather than its distant column.
                layout = editor._layout()
                column = 0 if entry_direction > 0 else layout.columns - 1
                position = editor.cursorPosition()
                _, offset = layout.position_location(position)
                editor.setCursorPosition(layout._nearest_position(column, offset, position))
            if reanchor:
                self.horizontalScrollBar().setValue(self.offsets[self.row_lookup[node_id]] - 16 + page_offset)
                self.verticalScrollBar().setValue(0)
                # Keep the remembered vertical reading position, but choose a
                # caret in this page's rightmost column. A remembered caret in
                # a distant column must not pull the new page straight back.
                frame = self.field_rects(self.row_lookup[node_id])[0 if field == "text" else 1]
                layout = editor._layout()
                x = layout.width - (frame.right() - self.viewport().width() + 24) - layout.column_width / 2
                editor.setCursorPosition(layout.position_at(QPoint(int(x), editor.content_caret_rect().top())))
            self.loading = False
            self.ensure_caret()
            self.position_editor()
            editor.show()
            editor.setFocus(Qt.OtherFocusReason)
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

    def _scroll_to_caret(self, *, allow_rebase=True):
        if self.edit_id not in self.row_lookup:
            return False
        editor = self.title_edit if self.edit_field == "text" else self.note_edit
        title, note = self.field_rects(self.row_lookup[self.edit_id])
        field = title if self.edit_field == "text" else note
        layout = editor._layout()
        horizontal, vertical = self.horizontalScrollBar(), self.verticalScrollBar()
        previous = (horizontal.value(), vertical.value(), self.item_scroll())
        caret = editor.content_caret_rect().translated(field.topLeft() + QPoint(field.width() - layout.width, 0))
        if caret.right() > self.viewport().width() - 24:
            horizontal.setValue(horizontal.value() - (caret.right() - self.viewport().width() + 24))
        elif caret.left() < 24:
            horizontal.setValue(horizontal.value() + 24 - caret.left())
        depth = self.rows[self.row_lookup[self.edit_id]][1]
        needs_room = self.display_depth(depth, self.edit_id) > self._visible_stair_depth()
        if allow_rebase and (horizontal.value() != previous[0] or needs_room) and self._rebase_visible_staircase():
            self._scroll_to_caret(allow_rebase=False)
            return True
        # A panned frame may begin above the screen while its caret is still
        # visible. Recover only an actually hidden caret, not that frame top.
        caret = editor.content_caret_rect()
        scroll = self.item_scroll()
        screen_top = field.top() + caret.top() - scroll
        if field.top() > self.viewport().height() - 40:
            vertical.setValue(vertical.value() + field.top() - 48)
            title, note = self.field_rects(self.row_lookup[self.edit_id])
            field = title if self.edit_field == "text" else note
        elif screen_top < 0 and vertical.value() > 0:
            vertical.setValue(max(0, vertical.value() + screen_top - layout.padding))
            title, note = self.field_rects(self.row_lookup[self.edit_id])
            field = title if self.edit_field == "text" else note
        visible_top = max(0, -field.top())
        visible_bottom = min(field.height(), self.viewport().height() - field.top())
        if caret.top() - scroll < visible_top:
            scroll = max(0, caret.top() - visible_top - layout.padding)
        elif caret.bottom() - scroll >= visible_bottom:
            scroll = caret.bottom() - visible_bottom + 1
        self._item_scroll[(self.edit_id, self.edit_field)] = max(0, min(self.item_scroll_maximum(), scroll))
        if self.item_scroll() != previous[2]:
            self._refresh_item_scroll_extent(self.edit_id)
        return previous != (horizontal.value(), vertical.value(), self.item_scroll())

    def _visible_stair_depth(self):
        minimum_frame = self.metrics.height() * 2 + 10
        return max(0, (self.viewport().height() - 48 - 24 - minimum_frame) // self.indent)

    def _rebase_visible_staircase(self):
        """Automatic horizontal following keeps the visible rightmost step at top."""
        for row in self.visible_row_indices():
            node_id, depth = self.rows[row]
            title, note = self.field_rects(row)
            has_note = self.outline.nodes[node_id].note or (node_id == self.edit_id and self.edit_field == "note")
            left = note.left() if has_note else title.left()
            if left >= self.viewport().width() or title.right() < 0:
                continue
            # A staircase can run out of height before running out of width.
            # Bring just enough leading items out of view to leave the active
            # frame fully visible, then put the new rightmost step at the top.
            active_row = self.row_lookup[self.edit_id]
            minimum_base = self.rows[active_row][1] - self._visible_stair_depth()
            horizontal = self.horizontalScrollBar()
            within = horizontal.value() - (self.offsets[row] - 16)
            original_row = row
            # A later shallow group resets the base, even when the current
            # leader is deep. Advance past the last base that leaves too
            # little height for the active item.
            for candidate in range(row, active_row + 1):
                if self.rows[candidate][1] < minimum_base:
                    row = candidate + 1
            if row != original_row:
                within = 0
            node_id, depth = self.rows[row]
            if (node_id == self._stair_anchor_id and depth == self._stair_base_depth
                    and self.verticalScrollBar().value() == 0):
                return False
            self._stair_base_depth = depth
            self._stair_anchor_id = node_id
            self._measure_offsets()
            self._update_scroll_ranges()
            horizontal.setValue(self.offsets[row] - 16 + min(within, self.widths[row] - ITEM_GAP))
            self.verticalScrollBar().setValue(0)
            return True
        return False

    def scroll_item_at_edge(self, direction, editor):
        """Consume an outward arrow only at the visible text boundary."""
        if editor.hasSelectedText() or editor.preedit:
            return False
        layout = editor._layout()
        position = editor.cursorPosition()
        target = editor._grapheme_neighbor(direction)
        if target == position:
            return True  # True document edge: no blank-space/global panning.
        column, _ = layout.position_location(position)
        if layout.position_location(target)[0] != column:
            return False  # Normal movement across a newline/wrapped column.
        frame = self.field_rects(self.row_lookup[self.edit_id])[0 if self.edit_field == "text" else 1]
        scroll = self.item_scroll()
        caret, next_caret = layout.caret(position), layout.caret(target)
        visible_top = max(0, -frame.top())
        visible_bottom = min(frame.height(), self.viewport().height() - frame.top())
        if not (visible_top <= caret.top() - scroll and caret.bottom() - scroll < visible_bottom):
            return False
        outside = (next_caret.top() - scroll < visible_top if direction < 0
                   else next_caret.bottom() - scroll >= visible_bottom)
        if not outside:
            return False
        maximum = self.item_scroll_maximum()
        if (direction < 0 and scroll <= 0) or (direction > 0 and scroll >= maximum):
            return False
        previous = self._in_layout
        self._in_layout = True
        old_global_scroll = self.verticalScrollBar().value()
        try:
            with editor.input_update_batch():
                self._item_scroll[(self.edit_id, self.edit_field)] = max(0, min(maximum, scroll + next_caret.top() - caret.top()))
                self._refresh_item_scroll_extent(self.edit_id)
                editor.setCursorPosition(target)
                self.position_editor()
        finally:
            self._in_layout = previous
        if self.verticalScrollBar().value() != old_global_scroll:
            self.viewport().update()
        else:
            self.viewport().update(frame)
        return True

    def step_items(self, direction):
        """Anchor the adjacent visible item, independent of screen/column width."""
        if self.composing or self.edit_id not in self.row_lookup:
            return
        row = self.row_lookup[self.edit_id] + direction
        if 0 <= row < len(self.rows):
            node_id = self.rows[row][0]
            self.begin_edit(node_id, cursor=self._cursor_positions.get((node_id, "text"), 0),
                            reanchor=True)

    def advance_tail_view(self):
        """Hide one leader, keeping the selected empty trailing child."""
        active_row = self.row_lookup[self.edit_id]
        for row in self.visible_row_indices():
            node_id, _ = self.rows[row]
            title, note = self.field_rects(row)
            left = note.left() if self.outline.nodes[node_id].note else title.left()
            if left >= self.viewport().width() or title.right() < 0:
                continue
            if row >= active_row:
                return
            anchor = row + 1
            previous = self._in_layout
            self._in_layout = True
            try:
                with self.title_edit.input_update_batch(), self.note_edit.input_update_batch():
                    self._stair_base_depth = self.rows[anchor][1]
                    self._stair_anchor_id = self.rows[anchor][0]
                    self._measure_offsets()
                    self._update_scroll_ranges()
                    self.horizontalScrollBar().setValue(self.offsets[anchor] - 16)
                    self.verticalScrollBar().setValue(0)
                    self._scroll_to_caret(allow_rebase=False)
                    self.position_editor()
            finally:
                self._in_layout = previous
            self.viewport().update()
            return

    def page_items(self, direction):
        if self.composing or not self.rows:
            return
        self.remember_cursor()
        bar = self.horizontalScrollBar()
        step = max(1, self.viewport().width() - 48)
        wanted = max(0, min(bar.maximum(), bar.value() + direction * step))
        if wanted == bar.value():
            return
        row = max(0, min(len(self.rows) - 1, bisect.bisect_right(self.offsets, wanted + 16) - 1))
        node_id = self.rows[row][0]
        start = self.offsets[row] - 16
        # If a single item is wider than a page, traverse its visible columns
        # before leaving it. Otherwise snap the new page to an item boundary.
        inside_wide_item = (self.widths[row] > step and wanted > start
                            and start <= bar.value() < start + self.widths[row])
        field = "note" if (inside_wide_item and self.outline.nodes[node_id].note
                           and wanted - start >= self.title_layouts[node_id].width + 10) else "text"
        cursor = self._cursor_positions.get((node_id, field), 0)
        self.begin_edit(node_id, field, cursor=cursor, reanchor=True,
                        page_offset=wanted - start if inside_wide_item else 0)

    def jump_item_edge(self, direction):
        if self.composing or self.edit_id not in self.row_lookup:
            return
        editor = self.title_edit if self.edit_field == "text" else self.note_edit
        previous = self._in_layout
        self._in_layout = True
        try:
            with editor.input_update_batch():
                position = 0 if direction < 0 else utf16_position(editor.text(), len(editor.text()))
                editor.setCursorPosition(position)
                self._item_scroll[(self.edit_id, self.edit_field)] = 0 if direction < 0 else self.item_scroll_maximum()
                self._refresh_item_scroll_extent(self.edit_id)
                self._scroll_to_caret()
                self.position_editor()
        finally:
            self._in_layout = previous
        self.viewport().update()

    def edited(self, field, text):
        if self.loading or self.edit_id not in self.outline.nodes:
            return
        getattr(self.outline, "set_" + field)(self.edit_id, text)
        # VerticalEditor emits layoutChanged after the committed edit. Update
        # geometry there once, including IME-only changes which do not edit it.
        self.window.changed(text_only=True)
        if self.edit_id == self.outline.focus_id:
            self.window.update_breadcrumbs()

    def visible_row_indices(self):
        # Columns run right to left. Search the cumulative widths instead of
        # calculating field rectangles for every off-screen outline item.
        right = self.viewport().width() - 8 + self.horizontalScrollBar().value()
        # The leading 24px gutter is not a partially visible previous item.
        # This also keeps tail stepping from choosing an already hidden item
        # again when the inter-item gap is narrower than the gutter.
        start = max(0, bisect.bisect_right(self.offsets, self.horizontalScrollBar().value() + 16) - 1)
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
            if active or node_id in self.bookmark_ids:
                height = max(title.height(), note.height()) if node.note or self.edit_field == "note" else title.height()
                painter.fillRect(QRect(block_left - 8, title.top() - 38, title.right() - block_left + 20, height + 46), QColor(self.item_background(node_id)))
            if depth:
                painter.setPen(QColor(c["guide"]))
                painter.drawLine(block_left - 8, title.top() - self.indent - 14, title.right() + 8, title.top() - self.indent - 14)
            center = int(title.right() - self.title_layouts[node_id].column_width / 2 - 4)
            painter.setPen(Qt.NoPen)
            if node.children:
                cy = title.top() - 14
                painter.setBrush(QColor(c["triangle"]))
                if node.collapsed and node_id != self.outline.focus_id:
                    points = [QPoint(center - 3, cy - 5), QPoint(center + 3, cy), QPoint(center - 3, cy + 5)]
                else:
                    points = [QPoint(center - 5, cy - 3), QPoint(center + 5, cy - 3), QPoint(center, cy + 3)]
                painter.drawPolygon(QPolygon(points))
            else:
                painter.setBrush(QColor(c["bullet"]))
                painter.drawEllipse(QPoint(center, title.top() - 14), 4, 4)
            if not (active and self.edit_field == "text"):
                font = QFont(self.font_body)
                font.setStrikeOut(node.completed)
                draw_vertical_text(painter, title, node.text, font, QColor(c["completed"] if node.completed else c["text"]), layout=self.title_layouts[node_id] if node.text else None, offset_y=self.item_scroll(node_id, "text"))
            if node.note and not (active and self.edit_field == "note"):
                draw_vertical_text(painter, note, node.note, self.font_note, QColor(c["note"]), layout=self.note_layouts[node_id], offset_y=self.item_scroll(node_id, "note"))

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
            if abs(event.x() - center) <= 10 and abs(event.y() - (title.top() - 14)) <= 9:
                if self.outline.nodes[node_id].children:
                    self.window.mutate(lambda: self.outline.toggle_collapse(node_id), node_id)
                else:
                    self.window.zoom(node_id)
                return
            field = "text" if title.contains(event.pos()) else "note" if note.contains(event.pos()) and self.outline.nodes[node_id].note else None
            if field:
                rect = title if field == "text" else note
                text = self.outline.nodes[node_id].text if field == "text" else self.outline.nodes[node_id].note
                font = self.font_body if field == "text" else self.font_note
                layout = self.title_layouts[node_id] if field == "text" else self.note_layouts[node_id]
                position = layout.position_at(event.pos() - rect.topLeft() + QPoint(0, self.item_scroll(node_id, field)))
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

    def eventFilter(self, editor, event):
        if self.handle_tab_enter(editor, event):
            return True
        # Tab is a physical key, not a Qt modifier. Defer indentation
        # until release so Tab+arrows never change hierarchy before navigation.
        if event.type() == QEvent.FocusOut:
            # begin_edit hides/shows editors while changing the page/field.
            # Keep a held chord through that internal focus transfer, while
            # a real focus loss still cancels the pending hierarchy change.
            if not self.loading:
                self._tab_held = self._tab_used = False
        elif event.type() == QEvent.KeyPress and not self.composing and not editor.preedit:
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
                if event.key() in (Qt.Key_Left, Qt.Key_Right):
                    self.step_items(1 if event.key() == Qt.Key_Left else -1)
                else:
                    self.jump_item_edge(-1 if event.key() == Qt.Key_Up else 1)
                event.accept()
                return True
            if self._tab_held and not self._tab_used and event.key() not in (Qt.Key_Shift, Qt.Key_Control, Qt.Key_Alt, Qt.Key_Meta):
                self._tab_used = True
                super().handle_key(QKeyEvent(QEvent.KeyPress, Qt.Key_Tab, Qt.NoModifier), editor)
        elif event.type() == QEvent.KeyRelease and event.key() == Qt.Key_Tab and self._tab_held:
            if not event.isAutoRepeat():
                indent = not self._tab_used and event.modifiers() == Qt.NoModifier and not self.composing and not editor.preedit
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
        if key in (Qt.Key_Left, Qt.Key_Right) and mods == Qt.ShiftModifier:
            self.page_items(1 if key == Qt.Key_Left else -1)
            return True
        if key in (Qt.Key_Left, Qt.Key_Right) and mods == (Qt.ControlModifier | Qt.ShiftModifier):
            # Keep column-wise text selection available alongside page keys.
            if not editor.move_column(1 if key == Qt.Key_Left else -1, True):
                editor._engine.process_key(event)
            return True
        if key in (Qt.Key_Up, Qt.Key_Down) and mods == Qt.AltModifier:
            self.pan_vertical(-1 if key == Qt.Key_Up else 1)
            return True
        if key in (Qt.Key_Up, Qt.Key_Down, Qt.Key_Left, Qt.Key_Right) and mods in (Qt.NoModifier, Qt.ShiftModifier):
            if mods == Qt.NoModifier and key in (Qt.Key_Up, Qt.Key_Down):
                editor.reset_column_goal()
                return self.scroll_item_at_edge(-1 if key == Qt.Key_Up else 1, editor)
            if mods == Qt.NoModifier and not editor.hasSelectedText() and editor is self.title_edit and key in (Qt.Key_Left, Qt.Key_Right):
                layout = editor._layout()
                column, _ = layout.position_location(editor.cursorPosition())
                at_edge = column == layout.columns - 1 if key == Qt.Key_Left else column == 0
                if at_edge:
                    if key == Qt.Key_Right and self.remove_empty_child(event):
                        return True
                    row = self.row_lookup[self.edit_id] + (1 if key == Qt.Key_Left else -1)
                    if 0 <= row < len(self.rows):
                        node_id = self.rows[row][0]
                        self.begin_edit(node_id, cursor=self._cursor_positions.get((node_id, "text"), 0),
                                        entry_direction=1 if key == Qt.Key_Left else -1)
                        return True
                    if key == Qt.Key_Left:
                        self.add_tail_child(event)
                        return True
            return False
        return super().handle_key(event, editor)
