"""Native Qt editor. Only the current field has an editor widget.

The outline is flat in memory; the viewport paints only visible screen rows.
Qt provides text selection, clipboard integration and platform input methods.
"""
import bisect
import html
import json
import logging
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

from PyQt5.QtCore import Qt, QEvent, QProcess, QRect, QSettings, QTimer
from PyQt5.QtGui import QColor, QContextMenuEvent, QFont, QFontMetrics, QKeyEvent, QPainter, QPolygon, QKeySequence, QPalette
from PyQt5.QtCore import QPoint
from PyQt5.QtWidgets import (
    QAbstractScrollArea, QAction, QActionGroup, QApplication, QHBoxLayout, QLabel, QLineEdit,
    QMainWindow, QMenu, QMessageBox, QPlainTextEdit, QPushButton, QSizePolicy, QSpinBox, QStackedWidget, QStyleFactory, QTabBar, QVBoxLayout, QWidget,
)

from .session import DocumentSession, WorkspaceSession, SaveAsTransitionError, default_save_name
from .menu_key import BareMenuKey
from .ime import ThemedLineEdit, ThemedPlainTextEdit
from .battery import read_battery_status
from .palettes import THEME_LABELS, THEMES
from .staircase import staircase_bases
from .file_dialog import AppFileDialog as QFileDialog
from . import __version__


INDENT = 28
TITLE_HEIGHT = 38
NOTE_LINE = 24
ITEM_GAP = 14


def utf16_position(text, position):
    return len(text[:position].encode("utf-16-le")) // 2


def python_position(text, position):
    return len(text.encode("utf-16-le")[:position * 2].decode("utf-16-le", errors="ignore"))


class OutlineView(QAbstractScrollArea):
    def __init__(self, window):
        super().__init__()
        self.window = window
        self.outline = window.outline
        self.rows = []
        self.offsets = [0]
        self.widths = []
        self.row_lookup = {}
        self.edit_id = None
        self.edit_field = "text"
        self.composing = False
        self.loading = False
        self._restart_item_fields = set()
        self.font_body = QFont(QApplication.font())
        self.font_body.setPointSize(window.font_size)
        self.font_note = QFont(self.font_body)
        self.font_note.setPointSize(max(8, window.font_size - 2))
        self.metrics = QFontMetrics(self.font_body)
        self.note_metrics = QFontMetrics(self.font_note)
        self.indent = self.indentation()
        controller = getattr(window, 'bookmarks', None)
        self.bookmark_ids = controller.index.ids_for(window.store.path) if controller and controller.index else set()
        self.title_height = max(TITLE_HEIGHT, self.metrics.height() + 12)
        self.note_line = max(NOTE_LINE, self.note_metrics.height() + 6)
        self.setFrameShape(QAbstractScrollArea.NoFrame)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.create_editors()
        for widget in (self.title_edit, self.note_edit):
            widget.installEventFilter(self)
            widget.setContextMenuPolicy(Qt.CustomContextMenu)
            widget.customContextMenuRequested.connect(lambda pos, widget=widget: self.context_menu(widget, pos))
            widget.hide()
        self.title_edit.textEdited.connect(lambda text: self.edited("text", text))
        # Custom editors publish committed text once, before their layout
        # notification. Qt's raw textChanged can also fire for IME formatting.
        if hasattr(self.note_edit, "textEdited"):
            self.note_edit.textEdited.connect(lambda text: self.edited("note", text))
        else:
            self.note_edit.textChanged.connect(lambda: self.edited("note", self.note_edit.toPlainText()))
        self.title_edit.cursorPositionChanged.connect(self.ensure_caret)
        self.note_edit.cursorPositionChanged.connect(self.ensure_caret)
        self.rebuild()

    def create_editors(self):
        self.title_edit = ThemedLineEdit(self.viewport())
        self.title_edit.setMaxLength(2147483647)
        self.title_edit.setFrame(False)
        self.title_edit.setFont(self.font_body)
        self.title_edit.setTextMargins(0, 0, 0, 0)
        self.title_edit.setPlaceholderText("")
        self.note_edit = ThemedPlainTextEdit(self.viewport())
        self.note_edit.setFont(self.font_note)
        self.note_edit.setFrameShape(QPlainTextEdit.NoFrame)
        self.note_edit.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.note_edit.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.note_edit.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.note_edit.setUndoRedoEnabled(False)
        self.note_edit.setPlaceholderText("ノートを書く…（Escで本文に戻る）")
        self.note_edit.document().setDocumentMargin(0)

    def indentation(self):
        return max(INDENT, self.metrics.height() + 6)

    def item_background(self, node_id):
        if node_id in self.bookmark_ids:
            return '#504328' if node_id == self.edit_id else '#3b3420'
        return self.window.colors['active' if node_id == self.edit_id else 'background']

    def apply_bookmark_style(self):
        background = self.item_background(self.edit_id)
        c = self.window.colors
        for editor in (self.title_edit, self.note_edit):
            palette = editor.palette()
            if palette.color(QPalette.Base) != QColor(background):
                palette.setColor(QPalette.Base, QColor(background))
                editor.setPalette(palette)
            style = f"background: {background}; color: {c['text']}; border: none; selection-background-color: {c['selection']}; selection-color: {c['selection_text']};"
            if editor.styleSheet() != style:
                editor.setStyleSheet(style)

    def set_font_size(self, size):
        self.font_body.setPointSize(size)
        self.font_note.setPointSize(max(8, size - 2))
        self.metrics = QFontMetrics(self.font_body)
        self.note_metrics = QFontMetrics(self.font_note)
        self.indent = self.indentation()
        self.title_height = max(TITLE_HEIGHT, self.metrics.height() + 12)
        self.note_line = max(NOTE_LINE, self.note_metrics.height() + 6)
        title_font = QFont(self.font_body)
        if self.edit_id in self.outline.nodes:
            title_font.setStrikeOut(self.outline.nodes[self.edit_id].completed)
        self.title_edit.setFont(title_font)
        self.note_edit.setFont(self.font_note)
        self.widths = [self.node_width(node_id, depth) for node_id, depth in self.rows]
        self.recalculate_offsets()
        self.ensure_caret()

    def _ensure_stair_bases(self):
        anchor = self._stair_anchor_id
        if anchor is not None and anchor not in self.row_lookup:
            # Deleted or folded out of the visible outline: discard the old
            # page origin rather than applying it to an unrelated branch.
            self._stair_anchor_id = anchor = None
            self._stair_base_depth = 0
        key = (anchor, self._stair_base_depth)
        if (getattr(self, "_stair_rows", None) is not self.rows
                or getattr(self, "_stair_key", None) != key):
            self._stair_bases = staircase_bases(self.rows, anchor, self._stair_base_depth)
            self._stair_rows, self._stair_key = self.rows, key

    def display_depth(self, depth, node_id=None):
        if node_id is None:
            return max(0, depth - self._stair_base_depth)
        # rebuild measures rows before the subclass's layout pass; populate
        # lazily and reuse the map for paint, hit testing and text layout.
        self._ensure_stair_bases()
        return max(0, depth - self._stair_bases.get(node_id, 0))

    def node_width(self, node_id, depth):
        node = self.outline.nodes[node_id]
        note_width = max((self.note_metrics.horizontalAdvance(line) for line in node.note.split("\n")), default=0)
        return 84 + depth * self.indent + max(self.metrics.horizontalAdvance(node.text), note_width)

    def node_height(self, node_id):
        node = self.outline.nodes[node_id]
        lines = len(node.note.split("\n")) if node.note else 0
        if node_id == self.edit_id and self.edit_field == "note":
            lines = max(lines, 1)
        return self.title_height + lines * self.note_line + (8 if lines else 0)

    def rebuild(self, selected=None, cursor=None, field="text"):
        if selected is None:
            selected = self.outline.selected_id
        # Hiding a focused editor can flush an IME notification synchronously.
        # After deletion, rows/edit_id still refer to the removed item here.
        # begin_edit releases this guard after loading the replacement field.
        self.loading = True
        self.title_edit.hide()
        self.note_edit.hide()
        self.edit_id = selected
        self.edit_field = field
        self.rows = self.outline.visible_rows()
        self.row_lookup = {node_id: row for row, (node_id, _) in enumerate(self.rows)}
        if selected not in self.row_lookup:
            selected = self.rows[0][0]
            self.edit_id = selected
        self.widths = [self.node_width(node_id, depth) for node_id, depth in self.rows]
        self.recalculate_offsets()
        self.begin_edit(selected, field, cursor)
        self.window.update_breadcrumbs()

    def recalculate_offsets(self):
        self.offsets = [16]
        for node_id, _ in self.rows:
            self.offsets.append(self.offsets[-1] + self.node_height(node_id))
        self.update_scrollbars()

    def update_scrollbars(self):
        self.verticalScrollBar().setPageStep(self.viewport().height())
        self.verticalScrollBar().setSingleStep(self.title_height)
        self.verticalScrollBar().setRange(0, max(0, self.offsets[-1] + 48 - self.viewport().height()))
        self.horizontalScrollBar().setPageStep(self.viewport().width())
        self.horizontalScrollBar().setSingleStep(self.indent)
        maximum = max(0, max(self.widths, default=0) + 24 - self.viewport().width())
        self.horizontalScrollBar().setRange(0, maximum)
        self.position_editor()
        self.viewport().update()

    def set_vertical_pan_range(self, content_bottom):
        # Only the document's overflow is scrollable, with no blank page at
        # either end. setRange also clamps the position after a resize/delete.
        self.verticalScrollBar().setRange(0, max(0, content_bottom - self.viewport().height()))

    def pan_vertical(self, direction):
        bar = self.verticalScrollBar()
        bar.setValue(bar.value() + direction * max(1, bar.singleStep()))

    def pan_horizontal(self, direction):
        bar = self.horizontalScrollBar()
        bar.setValue(bar.value() + direction * max(1, bar.singleStep()))

    def begin_edit(self, node_id, field="text", cursor=None):
        if node_id not in self.row_lookup:
            return
        selection_changed = self.outline.selected_id != node_id
        if self.edit_id != node_id or self.edit_field != field:
            self.outline.boundary()
        self.edit_id = node_id
        self.edit_field = field
        self.outline.selected_id = node_id
        self.composing = False
        self.loading = True
        self.title_edit.hide()
        self.note_edit.hide()
        node = self.outline.nodes[node_id]
        title_font = QFont(self.font_body)
        title_font.setStrikeOut(node.completed)
        self.title_edit.setFont(title_font)
        self.title_edit.setText(node.text)
        self.note_edit.setPlainText(node.note)
        self.loading = False
        self.recalculate_offsets()
        row = self.row_lookup[node_id]
        top, bottom = self.offsets[row], self.offsets[row + 1]
        bar = self.verticalScrollBar()
        if top < bar.value():
            bar.setValue(top)
        elif bottom > bar.value() + self.viewport().height():
            bar.setValue(bottom - self.viewport().height())
        x = 48 + self.rows[row][1] * self.indent
        hbar = self.horizontalScrollBar()
        if x < hbar.value() or x > hbar.value() + self.viewport().width() - 80:
            hbar.setValue(max(0, x - 48))
        self.position_editor()
        editor = self.title_edit if field == "text" else self.note_edit
        editor.show()
        editor.setFocus(Qt.OtherFocusReason)
        if field == "text":
            self.title_edit.setCursorPosition(utf16_position(node.text, len(node.text) if cursor is None else cursor))
        else:
            text_cursor = self.note_edit.textCursor()
            text_cursor.movePosition(text_cursor.End)
            self.note_edit.setTextCursor(text_cursor)
        self.viewport().update()
        self.window.update_status()
        if selection_changed:
            self.window.changed()

    def position_editor(self):
        if self.edit_id not in self.row_lookup:
            return
        row = self.row_lookup[self.edit_id]
        depth = self.rows[row][1]
        x = 48 + depth * self.indent - self.horizontalScrollBar().value()
        y = self.offsets[row] - self.verticalScrollBar().value()
        width = max(self.viewport().width() - x - 28, self.widths[row] - depth * self.indent - 48)
        self.title_edit.setGeometry(x, y + 3, width, self.title_height - 6)
        self.note_edit.setGeometry(x, y + self.title_height, width, self.node_height(self.edit_id) - self.title_height)

    def ensure_caret(self, *_):
        if self.loading or self.edit_id not in self.row_lookup:
            return
        row = self.row_lookup[self.edit_id]
        if self.edit_field == "text":
            text = self.title_edit.text()
            cursor = python_position(text, self.title_edit.cursorPosition())
            x = 48 + self.rows[row][1] * self.indent + self.metrics.horizontalAdvance(text[:cursor])
            top = self.offsets[row] + 3
            bottom = top + self.title_height - 6
        else:
            caret = self.note_edit.cursorRect().translated(self.note_edit.pos())
            x = caret.x() + self.horizontalScrollBar().value()
            top = caret.top() + self.verticalScrollBar().value()
            bottom = caret.bottom() + self.verticalScrollBar().value()
        bar = self.horizontalScrollBar()
        if x > bar.value() + self.viewport().width() - 40:
            bar.setValue(x - self.viewport().width() + 40)
        elif x < bar.value() + 24:
            bar.setValue(max(0, x - 24))
        vertical = self.verticalScrollBar()
        if top < vertical.value() + 12:
            vertical.setValue(top - 12)
        elif bottom > vertical.value() + self.viewport().height() - 12:
            vertical.setValue(bottom - self.viewport().height() + 12)

    def edited(self, field, text):
        if self.loading or self.edit_id not in self.outline.nodes:
            return
        getattr(self.outline, "set_" + field)(self.edit_id, text)
        row = self.row_lookup[self.edit_id]
        self.widths[row] = self.node_width(self.edit_id, self.rows[row][1])
        if field == "note":
            self.recalculate_offsets()
        else:
            self.update_scrollbars()
        self.ensure_caret()
        self.window.changed()
        if self.edit_id == self.outline.focus_id:
            self.window.update_breadcrumbs()

    def context_menu(self, editor, position):
        menu = QMenu(self)
        menu.addAction("元に戻す", lambda: self.window.mutate(self.outline.undo))
        menu.addAction("やり直す", lambda: self.window.mutate(self.outline.redo))
        menu.addSeparator()
        menu.addAction("切り取り", editor.cut)
        menu.addAction("コピー", editor.copy)
        menu.addAction("貼り付け", editor.paste)
        menu.addAction("すべて選択", editor.selectAll)
        menu.exec_(editor.mapToGlobal(position))

    def paintEvent(self, event):
        colors = self.window.colors
        painter = QPainter(self.viewport())
        painter.fillRect(self.viewport().rect(), QColor(colors["background"]))
        sy = self.verticalScrollBar().value()
        sx = self.horizontalScrollBar().value()
        start = max(0, bisect.bisect_right(self.offsets, sy) - 1)
        for row in range(start, len(self.rows)):
            node_id, depth = self.rows[row]
            node = self.outline.nodes[node_id]
            y = self.offsets[row] - sy
            if y > self.viewport().height():
                break
            x = 48 + depth * self.indent - sx
            active = node_id == self.edit_id
            if active or node_id in self.bookmark_ids:
                painter.fillRect(0, y, self.viewport().width(), self.node_height(node_id), QColor(self.item_background(node_id)))
            if depth and x - 20 > 0:
                painter.setPen(QColor(colors["guide"]))
                painter.drawLine(x - self.indent - 9, y, x - self.indent - 9, y + self.node_height(node_id))
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(colors["triangle"]))
            if node.children:
                cx, cy = x - 28, y + self.title_height // 2
                if node.collapsed and node_id != self.outline.focus_id:
                    pts = [QPoint(cx - 3, cy - 5), QPoint(cx + 3, cy), QPoint(cx - 3, cy + 5)]
                else:
                    pts = [QPoint(cx - 5, cy - 3), QPoint(cx + 5, cy - 3), QPoint(cx, cy + 3)]
                painter.drawPolygon(QPolygon(pts))
            painter.setBrush(QColor(colors["branch"] if node.children else colors["bullet"]))
            painter.drawEllipse(QPoint(x - 12, y + self.title_height // 2), 4, 4)
            font = QFont(self.font_body)
            font.setStrikeOut(node.completed)
            painter.setFont(font)
            painter.setPen(QColor(colors["completed"] if node.completed else colors["text"]))
            if not (active and self.edit_field == "text"):
                painter.drawText(QRect(x, y, max(self.widths[row], self.viewport().width()), self.title_height), Qt.AlignVCenter, node.text)
            if node.note and not (active and self.edit_field == "note"):
                painter.setFont(self.font_note)
                painter.setPen(QColor(colors["note"]))
                for line, text in enumerate(node.note.split("\n")):
                    painter.drawText(QRect(x, y + self.title_height + line * self.note_line, self.widths[row], self.note_line), Qt.AlignVCenter, text)

    def add_item_at_end(self):
        if self.composing:
            return
        outline = self.outline
        siblings = outline.roots if outline.focus_id is None else outline.nodes[outline.focus_id].children
        if siblings:
            last = outline.nodes[siblings[-1]]
            if not (last.text or last.note or last.children or last.completed):
                self.begin_edit(last.id, cursor=0)
                return
        new_id = outline.append_to_focus()
        self.rebuild(new_id, cursor=0)
        self.window.changed()

    def focus_editor(self):
        editor = self.title_edit if self.edit_field == "text" else self.note_edit
        editor.setFocus(Qt.MouseFocusReason)

    def delete_empty_item(self, *, lift_children=False):
        node = self.outline.nodes[self.edit_id]
        if node.children:
            if lift_children:
                first = self.outline.remove_empty_heading(node.id)
                if first is not None:
                    self.rebuild(first, cursor=0)
                    self.window.changed()
            return
        if node.text or node.note or len(self.outline.nodes) == 1:
            return
        row = self.row_lookup[self.edit_id]
        neighbor = (self.rows[row - 1][0] if row > 0 else
                    self.rows[1][0] if len(self.rows) > 1 else None)
        selected = self.outline.delete(self.edit_id)
        self.rebuild(neighbor if neighbor is not None else selected)
        self.window.changed()

    def add_tail_child(self, event):
        """Continue past the last item without splitting its text at the caret."""
        if event.isAutoRepeat():
            return
        node = self.outline.nodes[self.edit_id]
        if (node.parent in self.row_lookup
                and not (node.text or node.note or node.children or node.completed)):
            self.advance_tail_view()
            return
        child = self.outline.split_to_child(node.id, len(node.text))
        self.rebuild(child, cursor=0)
        self.window.changed()

    def enter_item(self, *, as_child=False):
        leader = None
        if as_child and self.rows:
            bar = self.horizontalScrollBar() if self.window.writing_mode == "vertical" else self.verticalScrollBar()
            row = max(0, min(len(self.rows) - 1, bisect.bisect_right(self.offsets, bar.value() + 16) - 1))
            leader = self.rows[row][0]
        editor = self.title_edit
        start = editor.selectionStart() if editor.hasSelectedText() else editor.cursorPosition()
        pos = python_position(editor.text(), start)
        new_id = self.outline.split(self.edit_id, pos, selection_length=len(editor.selectedText()),
                                    as_child=as_child)
        self.rebuild(new_id, cursor=0)
        if leader in self.row_lookup:
            # Advance from the original page leader, not from the new child
            # or a temporary page chosen while rebuilding the editor.
            row = min(self.row_lookup[leader] + 1, self.row_lookup[new_id])
            anchor, depth = self.rows[row]
            self.window._restore_text_page_origin((anchor, anchor, depth))
        self.window.changed()

    def handle_tab_enter(self, editor, event):
        if (event.type() != QEvent.KeyPress or not self._tab_held
                or event.key() not in (Qt.Key_Return, Qt.Key_Enter)):
            return False
        # Enter consumes the held Tab even during IME conversion or in a
        # note, so releasing Tab cannot indent the item afterward.
        self._tab_used = True
        if (self.composing or editor.preedit or event.modifiers() not in (Qt.NoModifier, Qt.KeypadModifier)
                or editor is not self.title_edit):
            return False
        if not event.isAutoRepeat():
            self.enter_item(as_child=True)
        event.accept()
        return True

    def remove_empty_child(self, event):
        """Back out of an empty leaf, retaining roots and the zoom boundary."""
        node = self.outline.nodes[self.edit_id]
        if (node.text or node.note or node.children or node.completed
                or node.parent not in self.row_lookup):
            return False
        if not event.isAutoRepeat():
            parent = node.parent
            self.outline.delete(node.id)
            self.rebuild(parent)
            self.window.changed()
        return True

    def reset_departed_item_scroll(self, node_id, field):
        """Reset overflowing fields on departure and report a fresh entry."""
        loaded = self._loaded_field
        if loaded is not None and loaded[0] != node_id:
            previous = loaded[0]
            for old_field in ("text", "note"):
                key = (previous, old_field)
                overflowing = self._item_scroll.get(key, 0) > 0
                if previous in self.row_lookup and previous in self.outline.nodes:
                    overflowing |= self.item_scroll_maximum(previous, old_field) > 0
                if overflowing:
                    self._cursor_positions[key] = 0
                    self._restart_item_fields.add(key)
                self._item_scroll[key] = 0
        key = (node_id, field)
        restart = key in self._restart_item_fields
        self._restart_item_fields.discard(key)
        return restart

    def mousePressEvent(self, event):
        if event.button() != Qt.LeftButton:
            super().mousePressEvent(event)
            return
        if self.composing:
            QApplication.inputMethod().commit()
        row = bisect.bisect_right(self.offsets, event.y() + self.verticalScrollBar().value()) - 1
        if row >= len(self.rows):
            self.add_item_at_end()
            return
        if row < 0:
            self.focus_editor()
            return
        node_id, depth = self.rows[row]
        x = event.x() + self.horizontalScrollBar().value() - (48 + depth * self.indent)
        if -38 <= x < -21 and self.outline.nodes[node_id].children:
            self.window.mutate(lambda: self.outline.toggle_collapse(node_id), node_id)
        elif -21 <= x < -4:
            self.window.zoom(node_id)
        else:
            field = "note" if event.y() + self.verticalScrollBar().value() >= self.offsets[row] + self.title_height else "text"
            self.begin_edit(node_id, field)
            if field == "text":
                self.title_edit.setCursorPosition(self.title_edit.cursorPositionAt(QPoint(max(0, x), 12)))

    def scrollContentsBy(self, dx, dy):
        self.position_editor()
        self.viewport().update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.update_scrollbars()

    def eventFilter(self, editor, event):
        if event.type() == QEvent.InputMethod:
            self.composing = bool(event.preeditString())
        if event.type() == QEvent.FocusOut:
            self.outline.boundary()
        if event.type() == QEvent.KeyPress:
            if self.composing:
                return False
            if self.handle_key(event, editor):
                event.accept()
                return True
        return super().eventFilter(editor, event)

    def change_indent(self, editor, *, outdent=False):
        """Move the branch one level and retain the active field and selection."""
        if self.composing or getattr(editor, "preedit", "") or not self.edit_id:
            return
        node_id, field = self.edit_id, self.edit_field
        if hasattr(editor, "textCursor"):
            cursor = editor.textCursor()
            position, anchor = cursor.position(), cursor.anchor()
        else:
            position = editor.cursorPosition()
            start = editor.selectionStart()
            length = len(editor.selectedText().encode("utf-16-le")) // 2
            anchor = (start + length if position == start else start) if length else position
        move = self.outline.outdent if outdent else self.outline.indent
        if not move(node_id):
            return
        text = getattr(self.outline.nodes[node_id], field)
        self.rebuild(node_id, cursor=python_position(text, position), field=field)
        target = self.title_edit if field == "text" else self.note_edit
        if hasattr(target, "textCursor"):
            cursor = target.textCursor()
            cursor.setPosition(anchor)
            cursor.setPosition(position, cursor.KeepAnchor)
            target.setTextCursor(cursor)
        else:
            target.setSelection(anchor, position - anchor)
        self.ensure_caret()
        self.window.changed()

    def handle_key(self, event, editor):
        key, mods = event.key(), event.modifiers()
        primary = bool(mods & Qt.ControlModifier)  # Qt maps this to Command on macOS.
        shift = bool(mods & Qt.ShiftModifier)
        alt = bool(mods & Qt.AltModifier)
        node_id = self.edit_id
        if not node_id:
            return False
        if event.matches(QKeySequence.Undo):
            self.window.mutate(self.outline.undo)
        elif event.matches(QKeySequence.Redo) or (primary and key == Qt.Key_Y):
            self.window.mutate(self.outline.redo)
        elif primary and key == Qt.Key_S:
            self.window.save_as() if shift else self.window.explicit_save()
        elif key == Qt.Key_F11:
            self.window.toggle_fullscreen()
        elif key == Qt.Key_F1:
            self.window.help()
        elif key == Qt.Key_Escape and editor is self.note_edit:
            self.begin_edit(node_id, "text")
        elif key == Qt.Key_Left and mods == (
                (Qt.ControlModifier | Qt.AltModifier) if sys.platform == "darwin"
                else (Qt.AltModifier | Qt.ShiftModifier)):
            if self.outline.promote_to_root(node_id):
                self.rebuild(node_id)
                self.window.changed()
        elif key == Qt.Key_Tab and mods == Qt.NoModifier:
            if not event.isAutoRepeat():
                self.change_indent(editor)
        elif (key == Qt.Key_Backtab and mods in (Qt.NoModifier, Qt.ShiftModifier)
                or key == Qt.Key_Tab and mods == Qt.ShiftModifier):
            self.change_indent(editor, outdent=True)
        elif key == Qt.Key_Backspace and primary and shift:
            self.window.mutate(lambda: self.outline.delete(node_id))
        elif (key in (Qt.Key_Backspace, Qt.Key_Delete) and mods == Qt.NoModifier
                and editor is self.title_edit and not self.title_edit.text()):
            self.delete_empty_item(lift_children=key == Qt.Key_Backspace and not event.isAutoRepeat())
        elif key in (Qt.Key_Return, Qt.Key_Enter) and primary:
            self.window.mutate(lambda: self.outline.toggle_completed(node_id), node_id)
        elif key in (Qt.Key_Return, Qt.Key_Enter) and mods == Qt.ShiftModifier and editor is self.title_edit:
            self.begin_edit(node_id, "note")
        elif key in (Qt.Key_Return, Qt.Key_Enter) and editor is self.title_edit:
            self.enter_item()
        elif key in (Qt.Key_Up, Qt.Key_Down) and shift and ((sys.platform == "darwin" and primary) or (sys.platform != "darwin" and alt)):
            self.window.mutate(lambda: self.outline.move(node_id, -1 if key == Qt.Key_Up else 1), node_id)
        elif key in (Qt.Key_Up, Qt.Key_Down) and mods == Qt.ControlModifier:
            # Match Ctrl alone: Ctrl+Alt adjusts brightness and Ctrl+Shift
            # keeps its existing movement/selection meaning.
            self.pan_vertical(-1 if key == Qt.Key_Up else 1)
        elif key in (Qt.Key_Period, Qt.Key_Comma) and ((sys.platform == "darwin" and primary) or (sys.platform != "darwin" and alt)):
            self.window.zoom(node_id if key == Qt.Key_Period else self.outline.nodes[self.outline.focus_id].parent if self.outline.focus_id else None)
        elif key in (Qt.Key_Left, Qt.Key_Right) and mods == Qt.NoModifier:
            direction = -1 if key == Qt.Key_Left else 1
            if editor is self.title_edit:
                selected = editor.hasSelectedText()
                text, position = editor.text(), editor.cursorPosition()
            else:
                cursor = editor.textCursor()
                selected = cursor.hasSelection()
                text, position = editor.toPlainText(), cursor.position()
            edge = 0 if direction < 0 else utf16_position(text, len(text))
            if selected or position != edge:
                return False
            self.pan_horizontal(direction)
        elif key in (Qt.Key_Up, Qt.Key_Down) and mods == Qt.NoModifier and editor is self.title_edit:
            row = self.row_lookup[node_id] + (-1 if key == Qt.Key_Up else 1)
            if 0 <= row < len(self.rows):
                pos = python_position(self.title_edit.text(), self.title_edit.cursorPosition())
                self.begin_edit(self.rows[row][0], cursor=pos)
        elif key == Qt.Key_Backspace and mods == Qt.NoModifier and editor is self.title_edit and self.title_edit.cursorPosition() == 0 and not self.title_edit.hasSelectedText():
            merged = self.outline.merge_previous(node_id)
            if merged:
                self.rebuild(merged[0], cursor=merged[1])
                self.window.changed()
        elif key == Qt.Key_Home and primary:
            self.begin_edit(self.rows[0][0], cursor=0)
        elif key == Qt.Key_End and primary:
            self.begin_edit(self.rows[-1][0])
        elif key in (Qt.Key_PageUp, Qt.Key_PageDown) and mods == Qt.NoModifier:
            row = self.row_lookup[node_id]
            step = max(1, self.viewport().height() // self.title_height - 1)
            row = max(0, min(len(self.rows) - 1, row + (-step if key == Qt.Key_PageUp else step)))
            self.begin_edit(self.rows[row][0])
        else:
            return False
        return True


class MainWindow(QMainWindow):
    def __init__(self, outline, store, session=None, workspace=None):
        super().__init__()
        self.outline = outline
        self.store = store
        self.session = session or DocumentSession(store.path.parent, store)
        self.workspace = workspace or WorkspaceSession.from_current(outline, self.session)
        self._active_index = self.workspace.active_index
        self._tab_states = []
        self._recent_tabs = []
        from .bookmark_ui import BookmarkController
        self.bookmarks = BookmarkController(self)
        self._resume_focus_pending = False
        self._desktop_error = None
        self.relaunch_request = None
        self.prepare_relaunch = None
        self.settings = QSettings(str(self.session.directory / "pomera-settings.ini"), QSettings.IniFormat)
        self.theme = self.settings.value("appearance/theme", "dark")
        if self.theme not in THEMES:
            self.theme = "dark"
        try:
            legacy_size = max(8, min(72, int(self.settings.value("appearance/font_size", 14))))
        except (TypeError, ValueError):
            legacy_size = 14
        legacy_mode = self.settings.value("appearance/writing_mode", "horizontal")
        self.legacy_appearance = {"font_size": legacy_size, "writing_mode": legacy_mode if legacy_mode in ("horizontal", "vertical") else "horizontal"}
        migrated = outline.appearance is None
        if migrated:
            outline.appearance = dict(self.legacy_appearance)
        self.font_size = outline.appearance["font_size"]
        self.writing_mode = outline.appearance["writing_mode"]
        self.colors = THEMES[self.theme]
        self.dirty = migrated or not store.path.exists()
        self.last_error = None
        self.notice = None
        self.setWindowTitle("Pomera Outliner")
        self.resize(1024, 600)
        self.setMinimumSize(480, 300)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(700)
        self.timer.timeout.connect(self.save)
        shell = QWidget()
        shell.setObjectName("shell")
        layout = QVBoxLayout(shell)
        layout.setContentsMargins(14, 12, 14, 8)
        layout.setSpacing(4)
        self.toolbar = QWidget()
        top = QHBoxLayout(self.toolbar)
        top.setContentsMargins(0, 0, 0, 0)
        home = QPushButton("⌂  すべて")
        home.clicked.connect(lambda: self.zoom(None))
        top.addWidget(home)
        self.breadcrumb = QLabel("")
        self.breadcrumb.setTextFormat(Qt.RichText)
        self.breadcrumb.setTextInteractionFlags(Qt.LinksAccessibleByMouse | Qt.LinksAccessibleByKeyboard)
        self.breadcrumb.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.breadcrumb.linkActivated.connect(self.zoom)
        top.addWidget(self.breadcrumb, 1)
        parent = QPushButton("親へ戻る")
        parent.clicked.connect(self.zoom_parent)
        top.addWidget(parent)
        save_button = QPushButton("上書き保存")
        save_button.clicked.connect(self.explicit_save)
        top.addWidget(save_button)
        save_as_button = QPushButton("名前をつけて保存")
        save_as_button.clicked.connect(self.save_as)
        top.addWidget(save_as_button)
        help_button = QPushButton("操作")
        help_button.clicked.connect(self.help)
        top.addWidget(help_button)
        self.theme_button = QPushButton()
        self.theme_button.setFocusPolicy(Qt.NoFocus)
        self.theme_button.setAccessibleName("背景色")
        top.addWidget(self.theme_button)
        self.font_spin = QSpinBox()
        self.font_spin.setRange(8, 72)
        self.font_spin.setSuffix(" pt")
        self.font_spin.setValue(self.font_size)
        self.font_spin.setToolTip("文字サイズ")
        self.font_spin.setAccessibleName("文字サイズ")
        self.font_spin.valueChanged.connect(self.set_font_size)
        top.addWidget(self.font_spin)
        self.writing_button = QPushButton("縦書き")
        self.writing_button.setCheckable(True)
        self.writing_button.setFocusPolicy(Qt.NoFocus)
        self.writing_button.setToolTip("縦書き：上から下、列は右から左")
        self.writing_button.toggled.connect(lambda checked: self.set_writing_mode("vertical" if checked else "horizontal"))
        top.addWidget(self.writing_button)
        layout.addWidget(self.toolbar)
        tab_strip = self.tab_strip = QWidget(shell)
        tab_strip.setObjectName("tabStrip")
        tab_strip.hide()
        tab_row = QHBoxLayout(tab_strip)
        tab_row.setContentsMargins(0, 0, 0, 0)
        tab_row.setSpacing(0)
        self.tabs = QTabBar()
        # A standalone macOS tab bar centers its tabs and draws a native groove.
        # Use the same flat, left-aligned editor tabs on every platform.
        self.tab_style = QStyleFactory.create("Fusion")
        self.tab_style.setParent(self.tabs)
        self.tabs.setStyle(self.tab_style)
        self.tabs.setDocumentMode(True)
        self.tabs.setDrawBase(False)
        self.tabs.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self.tabs.setAccessibleName("原稿タブ")
        self.tabs.setFocusPolicy(Qt.NoFocus)
        self.tabs.setExpanding(False)
        self.tabs.setTabsClosable(False)
        self.tabs.setUsesScrollButtons(True)
        self.tabs.setElideMode(Qt.ElideMiddle)
        tab_row.addWidget(self.tabs)
        new_button = QPushButton("＋")
        new_button.setFocusPolicy(Qt.NoFocus)
        new_button.setFixedWidth(44)
        new_button.setStyleSheet("padding: 0 16px 0 4px;")
        new_button.setToolTip("New")
        new_button.setAccessibleName("New")
        new_menu = QMenu(new_button)
        new_menu.addAction("New Outline", lambda: self.new_document(kind="outline"))
        self.plain_actions = []
        for title, direction in (("縦書き原稿を新規作成", "vertical"), ("横書き原稿を新規作成", "horizontal")):
            action = QAction(title, self)
            action.triggered.connect(lambda checked=False, direction=direction:
                                     self.new_document(kind="plain", writing_mode=direction))
            self.plain_actions.append(action)
            new_menu.addAction(action)
        new_menu.addAction("New ThinkDraw", lambda: self.new_document(kind="thinkdraw"))
        new_button.setMenu(new_menu)
        tab_row.addWidget(new_button)
        tab_row.addStretch(1)
        # The tab strip overlays the shell; it never takes space from the editor.
        self.canvas_tools = QWidget()
        canvas_row = QHBoxLayout(self.canvas_tools)
        canvas_row.setContentsMargins(0, 0, 0, 0)
        for title, method in (("文字を追加", "add_text"), ("まとめる", "group_selection"), ("全体表示", "fit_all")):
            button = QPushButton(title)
            button.clicked.connect(lambda checked=False, method=method: getattr(self.view, method)())
            canvas_row.addWidget(button)
        link_button = QPushButton("線でつなぐ")
        link_menu = QMenu(link_button)
        for title, kind in (("線", "line"), ("矢印", "arrow"), ("両矢印", "double"), ("破線", "dashed"), ("部分・全体", "part")):
            link_menu.addAction(title, lambda checked=False, kind=kind: self.view.connect_selection(kind))
        link_button.setMenu(link_menu)
        canvas_row.addWidget(link_button)
        canvas_row.addStretch(1)
        layout.addWidget(self.canvas_tools)
        self.stack = QStackedWidget()
        layout.addWidget(self.stack, 1)
        self.view = self.create_view()
        self.stack.addWidget(self.view)
        for index, (document, document_session) in enumerate(zip(self.workspace.outlines, self.workspace.sessions)):
            needs_migration = document.appearance is None
            if needs_migration:
                document.appearance = dict(self.legacy_appearance)
            active = index == self._active_index
            state = SimpleNamespace(outline=document, store=document_session.store, session=document_session,
                view=self.view if active else None, dirty=self.dirty if active else needs_migration,
                last_error=None, notice=None, font_size=document.appearance["font_size"],
                writing_mode=document.appearance["writing_mode"])
            self._tab_states.append(state)
            self.tabs.addTab(self.document_name(state.store, state.session, document))
            self._add_tab_close_button(index)
        self._restore_recent_tabs()
        self.tabs.setCurrentIndex(self._active_index)
        self.tabs.currentChanged.connect(self._activate_tab)
        self.tabs.tabCloseRequested.connect(self.close_tab)
        self.footer = QWidget()
        bottom = QHBoxLayout(self.footer)
        bottom.setContentsMargins(0, 0, 0, 0)
        self.status = QLabel("")
        self.status.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.status.setMinimumWidth(170)
        self.status.setStyleSheet("font-size: 11px;")
        self.status.setTextFormat(Qt.PlainText)
        bottom.addWidget(self.status, 1)
        self.hint = QLabel("Enter 同じ階層に追加   ·   Tab 一段下げる   ·   Tab+Enter 項目送り＋子項目")
        self.hint.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.hint.setMinimumWidth(180)
        bottom.addWidget(self.hint, 2)
        layout.addWidget(self.footer)
        self.setCentralWidget(shell)
        file_menu = self.menuBar().addMenu("ファイル(&F)")
        new_action = QAction("New Outline", self)
        new_action.setShortcut(QKeySequence.New)
        new_action.triggered.connect(lambda: self.new_document(kind="outline"))
        file_menu.addAction(new_action)
        file_menu.addActions(self.plain_actions)
        canvas_action = QAction("New ThinkDraw", self)
        canvas_action.setShortcut(QKeySequence("Ctrl+Shift+N"))
        canvas_action.triggered.connect(lambda: self.new_document(kind="thinkdraw"))
        file_menu.addAction(canvas_action)
        file_menu.addAction("ThinkDrawフォルダーを開く…", self.open_canvas_folder)
        open_action = QAction("開く…", self)
        open_action.setShortcut(QKeySequence.Open)
        open_action.triggered.connect(self.open_document)
        file_menu.addAction(open_action)
        save_action = QAction("上書き保存", self)
        save_action.setShortcut(QKeySequence.Save)
        save_action.triggered.connect(self.explicit_save)
        file_menu.addAction(save_action)
        save_as_action = QAction("名前をつけて保存…", self)
        save_as_action.setShortcut(QKeySequence.SaveAs)
        save_as_action.triggered.connect(self.save_as)
        file_menu.addAction(save_as_action)
        self.export_text_action = file_menu.addAction("本文をテキストに書き出す…", self.export_text)
        sync_action = QAction("Macとポメラの同期…", self)
        sync_action.setShortcut(QKeySequence("Ctrl+Alt+S"))
        sync_action.triggered.connect(lambda: self.sync_controller.show_dialog())
        file_menu.addAction(sync_action)
        close_action = QAction("タブを閉じる", self)
        close_action.setShortcut(QKeySequence.Close)
        close_action.triggered.connect(lambda: self.close_tab(self._active_index))
        file_menu.addAction(close_action)
        recent_tab_action = QAction("直前のタブに戻る", self)
        # Commit each Ctrl+Tab immediately, even while Ctrl stays down.
        # RecentTabController handles held Alt+Tab as a separate history walk.
        recent_tab_action.setShortcuts([QKeySequence("Ctrl+Tab"), QKeySequence("Alt+Tab")])
        recent_tab_action.setAutoRepeat(False)
        recent_tab_action.triggered.connect(self.switch_recent_tab)
        file_menu.addAction(recent_tab_action)
        for title, keys, step in (("次のタブ", None, 1),
                                 ("前のタブ", "Ctrl+Shift+Tab", -1)):
            action = QAction(title, self)
            if keys:
                action.setShortcut(QKeySequence(keys))
            action.triggered.connect(lambda checked=False, step=step: self.tabs.setCurrentIndex((self._active_index + step) % self.tabs.count()))
            file_menu.addAction(action)
        file_menu.addAction("保存先を表示", lambda: QMessageBox.information(self, "原稿の保存先", str(self.store.path)))
        file_menu.addSeparator()
        file_menu.addAction("更新して再起動", lambda: self.restart_application(update=True))
        file_menu.addAction("アプリを再起動", self.restart_application)
        file_menu.addAction("バージョンと更新情報…", self.show_version)
        file_menu.addAction("終了", self.close)
        edit_menu = self.menuBar().addMenu("編集(&E)")
        edit_menu.addAction("元に戻す", lambda: self.edit_history("undo"))
        edit_menu.addAction("やり直す", lambda: self.edit_history("redo"))
        self.delete_item_action = edit_menu.addAction("選択項目を削除", self.delete_selection)
        self.note_action = edit_menu.addAction("ノートを編集", self.edit_note)
        self.bookmark_action = edit_menu.addAction('ブックマークを追加／解除', self.bookmarks.toggle)
        self.bookmark_action.setShortcut(QKeySequence('Alt+B'))
        self.bookmark_action.setAutoRepeat(False)
        bookmark_list = edit_menu.addAction('ブックマーク一覧（全ファイル）', self.bookmarks.show)
        bookmark_list.setShortcut(QKeySequence('Ctrl+Alt+B'))
        bookmark_list.setAutoRepeat(False)
        edit_menu.addSeparator()
        view_menu = self.menuBar().addMenu("表示(&V)")
        theme_menu = view_menu.addMenu("背景色")
        self.theme_group = QActionGroup(self)
        self.theme_group.setExclusive(True)
        self.theme_actions = {}
        # macOS adopts menu-bar menus as native menus; give the toolbar its
        # own popup while sharing actions and their checked state.
        theme_popup = QMenu(self.theme_button)
        for key, label in THEME_LABELS.items():
            action = QAction(label, self)
            action.setCheckable(True)
            action.triggered.connect(lambda checked=False, key=key: self.set_theme(key))
            self.theme_group.addAction(action)
            theme_menu.addAction(action)
            theme_popup.addAction(action)
            self.theme_actions[key] = action
        self.theme_button.setMenu(theme_popup)
        # Display function-key hints without registering those QAction shortcuts, so
        # an active input method gets them before ordinary editor key handling.
        self.vertical_action = QAction("縦書き（右から左）\tF4", self)
        self.vertical_action.setCheckable(True)
        self.vertical_action.triggered.connect(lambda checked: self.set_writing_mode("vertical" if checked else "horizontal"))
        view_menu.addAction(self.vertical_action)
        self.wrap_action = QAction("文章を折り返して表示（F5）", self)
        self.wrap_action.setCheckable(True)
        self.wrap_action.setShortcut(QKeySequence("Ctrl+Shift+W"))
        self.wrap_action.setAutoRepeat(False)
        self.wrap_action.triggered.connect(self.set_wrap_lines)
        view_menu.addAction(self.wrap_action)
        self.fold_action = view_menu.addAction("選択項目を折りたたむ／展開する\tF6", self.toggle_selected_fold)
        self.viewport_pan_actions = []
        pan_modifier = "Command" if sys.platform == "darwin" else "Ctrl"
        for label, arrow, direction in (("上", "↑", -1), ("下", "↓", 1)):
            action = view_menu.addAction(f"画面全体を{label}へ（{pan_modifier}+{arrow}）")
            action.triggered.connect(lambda checked=False, direction=direction: self.pan_outline_vertical(direction))
            self.viewport_pan_actions.append(action)
        self.vertical_navigation_menu = view_menu.addMenu("縦書きの移動")
        for label, method, direction in (
                ("左へ1項目送る（Tab+←）", "step_items", 1),
                ("右へ1項目戻る（Tab+→）", "step_items", -1),
                ("左へ画面送り（Shift+←）", "page_items", 1),
                ("右へ画面送り（Shift+→）", "page_items", -1),
                ("項目の先頭へ（Tab+↑）", "jump_item_edge", -1),
                ("項目の末尾へ（Tab+↓）", "jump_item_edge", 1),
                ("画面全体を上へ（Alt+↑）", "pan_vertical", -1),
                ("画面全体を下へ（Alt+↓）", "pan_vertical", 1)):
            action = self.vertical_navigation_menu.addAction(label)
            action.triggered.connect(lambda checked=False, method=method, direction=direction:
                                     self.navigate_vertical(method, direction))
        self.horizontal_navigation_menu = view_menu.addMenu("横書きの移動")
        for label, method, direction in (
                ("下へ1項目送る（Tab+↓）", "step_items", 1),
                ("上へ1項目戻る（Tab+↑）", "step_items", -1),
                ("下へ画面送り（Shift+↓）", "page_items", 1),
                ("上へ画面送り（Shift+↑）", "page_items", -1),
                ("項目の先頭へ（Tab+←）", "jump_item_edge", -1),
                ("項目の末尾へ（Tab+→）", "jump_item_edge", 1),
                ("画面全体を左へ（Alt+←）", "pan_horizontal", -1),
                ("画面全体を右へ（Alt+→）", "pan_horizontal", 1)):
            action = self.horizontal_navigation_menu.addAction(label)
            action.triggered.connect(lambda checked=False, method=method, direction=direction:
                                     self.navigate_horizontal(method, direction))
        if sys.platform.startswith("linux"):
            candidate_menu = view_menu.addMenu("変換候補の配色")
            candidate_menu.addAction("背景色に合わせる（初回は入力・アプリ再起動）", lambda: self.set_candidate_theme(True))
            candidate_menu.addAction("元の配色に戻す（入力・アプリ再起動）", lambda: self.set_candidate_theme(False))
            candidate_menu.addSeparator()
            candidate_menu.addAction("入力システムの状態を確認", lambda: self.open_candidate_helper(False))
            candidate_menu.addAction("候補表示の修復版を準備", lambda: self.open_candidate_helper(True))
        for label, shortcut, delta in (("文字を大きく", "Ctrl++", 2), ("文字を小さく", "Ctrl+-", -2)):
            action = QAction(label, self)
            action.setShortcut(QKeySequence(shortcut))
            action.triggered.connect(lambda checked=False, delta=delta: self.set_font_size(self.font_size + delta))
            view_menu.addAction(action)
        reset_font = QAction("文字サイズを標準に戻す", self)
        reset_font.setShortcut(QKeySequence("Ctrl+Alt+0"))
        reset_font.triggered.connect(lambda: self.set_font_size(14))
        view_menu.addAction(reset_font)
        view_menu.addAction("全画面（本文のみ）", self.toggle_fullscreen)
        view_menu.addAction("スリープ設定…", self.show_sleep_settings)
        from .backlight_worker import MANUAL_STEP_PERCENT
        self.brightness_actions = []
        for label, keys, delta in (("画面を明るくする", "Ctrl+Alt+Up", MANUAL_STEP_PERCENT),
                                   ("画面を暗くする", "Ctrl+Alt+Down", -MANUAL_STEP_PERCENT)):
            action = QAction(f"{label}（{abs(delta)}%）", self)
            action.setShortcut(QKeySequence(keys))
            action.triggered.connect(lambda checked=False, delta=delta: self.change_brightness(delta))
            action.setVisible(sys.platform.startswith("linux"))
            action.setEnabled(sys.platform.startswith("linux"))
            view_menu.addAction(action)
            self.brightness_actions.append(action)
        view_menu.addSeparator()
        self.home_action = view_menu.addAction("すべての項目へ戻る", lambda: self.zoom(None))
        self.parent_action = view_menu.addAction("親へ戻る", self.zoom_parent)
        linux_menu = QMenu("Linux", self)
        self.linux_terminal_action = linux_menu.addAction("端末を開く", self.open_linux_terminal)
        self.linux_desktop_action = linux_menu.addAction("デスクトップへ", self.open_linux_desktop)
        self.wifi_controller = None
        self.lid_sleep_action = None
        if sys.platform.startswith('linux'):
            from .wifi_ui import WifiController
            self.wifi_controller = WifiController(self)
            self.wifi_controller.attach(linux_menu.addMenu('Wi-Fi'))
            # Temporary DM200 trial. No network or SD access until explicitly selected.
            linux_menu.addAction('スリープ試験版を準備…', self.prepare_sleep_trial)
            from .wake_service import enabled, supported
            self.wake_recording_action = linux_menu.addAction('復帰の自動記録')
            self.wake_recording_action.setCheckable(True)
            wake_supported = supported()
            if wake_supported:
                from .lid_sleep import LidSleepGuard
                self.lid_sleep_action = view_menu.addAction("電池使用時、蓋を閉じたままならスリープを補助")
                self.lid_sleep_action.setCheckable(True)
                self.lid_sleep_action.setChecked(
                    self.settings.value(LidSleepGuard.SETTING, True, type=bool))
            self.wake_recording_action.setEnabled(wake_supported)
            self.wake_recording_action.setChecked(wake_supported and enabled())
            self.wake_recording_action.toggled.connect(self.set_wake_recording)
            from .power_study import session_id
            from .wake_service import log_directory
            self.power_study_action = linux_menu.addAction('電池の自動測定')
            self.power_study_action.setCheckable(True)
            self.power_study_action.setEnabled(wake_supported)
            try:
                self.power_study_action.setChecked(wake_supported and bool(session_id(log_directory())))
            except (OSError, ValueError, RuntimeError):
                pass
            self.power_study_action.triggered.connect(self.set_power_study)
            linux_menu.aboutToShow.connect(self.refresh_power_study)
            trace_action = linux_menu.addAction('休止中の記録を準備…', self.prepare_suspend_trace)
            trace_action.setEnabled(wake_supported)
            trial_action = linux_menu.addAction('カーネル切替の準備と点検…', self.prepare_kernel_trial)
            trial_action.setEnabled(wake_supported)
            from .kernel_trial_load import NORMAL, RELEASE
            import platform
            in_trial = platform.release() == RELEASE
            if in_trial:
                trace_action.setText('試験カーネルの集計を再点検…')
                trial_action.setEnabled(False)
            boot_action = linux_menu.addAction(
                '試験カーネルで起動中（次回は通常起動）' if in_trial else '試験カーネルで一度だけ起動…',
                self.start_kernel_trial)
            boot_action.setEnabled(wake_supported and platform.release() == NORMAL)
            marker_action = linux_menu.addAction('復帰の症状を記録', self.mark_wake_problem)
            marker_action.setEnabled(wake_supported)
            # When the editor owns the X11 keyboard grab the recorder's passive
            # grab cannot take this chord. Route it through the menu action here.
            marker_action.setShortcut(QKeySequence('Ctrl+Alt+M'))
            marker_action.setAutoRepeat(False)
            linux_menu.addAction('復帰の診断記録を開く', self.open_wake_records)
            linux_menu.addAction('診断ログの共有設定', self.configure_wake_sharing)
        linux_menu.addSeparator()
        linux_menu.addAction("起動時の黒画面を設定", lambda: self.configure_quiet_boot("enable"))
        linux_menu.addAction("起動時の黒画面を解除", lambda: self.configure_quiet_boot("disable"))
        linux = sys.platform.startswith("linux")
        for action in (self.linux_terminal_action, self.linux_desktop_action):
            action.setVisible(linux)
        self._create_command_menu((file_menu, edit_menu, view_menu, linux_menu) if linux
                                  else (file_menu, edit_menu, view_menu))
        if linux:
            self.command_menu.aboutToShow.connect(self.refresh_power_study)
        # Menu-only shortcuts are disabled when the menu bar is hidden.
        # Associate them with the window too, so saving and tab navigation
        # remain available in the writing-only fullscreen view.
        for action in self.findChildren(QAction):
            if not action.shortcut().isEmpty():
                self.addAction(action)
        self.update_writing_controls()
        self.apply_theme()
        if self.dirty:
            self.timer.start()
        from .sync_ui import SyncController
        self.sync_controller = SyncController(self)
        self.menu_key = BareMenuKey()
        # An application filter reaches the focused editor before its native
        # context-menu handling. Scope it to this window and its own menus.
        QApplication.instance().installEventFilter(self)
        from .tab_peek import TabPeekController
        self.tab_peek = TabPeekController(self, Qt.Key_F3)
        from .recent_tabs import RecentTabController
        self.recent_tab_controller = RecentTabController(self)
        from .ime_theme_ui import CandidateThemeController
        self.candidate_theme_controller = CandidateThemeController(self)
        self.candidate_theme_controller.request(self.theme)
        # Qt calls application filters in reverse installation order: observe
        # activity before our menu handler consumes the physical Menu key.
        from .power import IdleSleepController
        self.sleep_controller = IdleSleepController(self, self._prepare_for_sleep)
        self.sleep_controller.failed.connect(self._sleep_failed)
        from .brightness import BrightnessController
        self.brightness_controller = BrightnessController(self)
        self._last_brightness_error = None
        self._last_brightness_error_is_automatic = False
        self.brightness_controller.failed.connect(self._brightness_failed)
        self.brightness_controller.restoreFailed.connect(self._brightness_restore_failed)
        self.brightness_controller.changed.connect(self._brightness_changed)
        from .linux_desktop import LinuxDesktopController
        self.desktop_controller = LinuxDesktopController(self)
        self.desktop_controller.failed.connect(self._desktop_failed)
        self.desktop_controller.recovered.connect(self._desktop_recovered)
        self.lid_guard = None
        monitor = getattr(self.desktop_controller, "sleep_monitor", None)
        if self.lid_sleep_action is not None and monitor is not None and monitor.available:
            self.lid_guard = LidSleepGuard(self.sleep_controller, self.brightness_controller,
                                           enabled=self.lid_sleep_action.isChecked())
            self.lid_sleep_action.toggled.connect(self.lid_guard.set_enabled)
            monitor.watch_manager_lid()
            monitor.lidClosed.connect(self.lid_guard.lid_closed)
            self.desktop_controller.lidOpened.connect(self.lid_guard.lid_opened)
            self.desktop_controller.suspending.connect(self.lid_guard.suspending)
        else:
            if self.lid_sleep_action is not None:
                self.lid_sleep_action.setEnabled(False)
            self.desktop_controller.suspending.connect(
                lambda: self.sleep_controller.system_sleep_changed(True))
            self.desktop_controller.lidOpened.connect(self.brightness_controller.restore_after_wake)
        self.desktop_controller.resumed.connect(self._resume_after_system_sleep)
        from .pointer import PointerVisibilityController
        self.pointer_controller = PointerVisibilityController(self)
        if sys.platform.startswith('linux'):
            QTimer.singleShot(1000, self.start_wake_recording)
            if wake_supported:
                from .wake_retry import UploadRetry
                self.upload_retry = UploadRetry(self, log_directory())
                self.desktop_controller.resumed.connect(self.upload_retry.schedule)
        self.bookmarks.sync_open(report_errors=True)

    def start_wake_recording(self):
        from .wake_service import ensure_running
        ensure_running()

    def configure_wake_sharing(self):
        from .wake_sharing import SharingDialog
        # Use normal desktop input throughout login, terminal setup and the
        # settings dialog. An activation event must not re-grab browser keys.
        with self.desktop_controller.external_input():
            SharingDialog(self).exec_()

    def set_wake_recording(self, checked):
        from .wake_service import set_enabled, enabled, SetupError
        try:
            set_enabled(checked)
            if checked:
                self.start_wake_recording()
        except (OSError, SetupError) as error:
            QMessageBox.warning(self, '復帰の記録を設定できません', str(error))
            self.wake_recording_action.blockSignals(True)
            self.wake_recording_action.setChecked(enabled())
            self.wake_recording_action.blockSignals(False)

    def mark_wake_problem(self):
        from .wake_service import request_marker, SetupError
        try:
            request_marker()
        except (OSError, SetupError) as error:
            QMessageBox.warning(self, '症状を記録できません', str(error))
            return
        # The desktop notifier may be unavailable or hidden under fullscreen.
        # This only confirms a local request, not a completed upload.
        if not hasattr(self, 'wake_request_notice'):
            notice = self.wake_request_notice = QLabel('復帰の記録を依頼しました（約30秒間）', self)
            notice.setAttribute(Qt.WA_TransparentForMouseEvents)
            self.wake_notice_timer = QTimer(notice)
            self.wake_notice_timer.setSingleShot(True)
            self.wake_notice_timer.timeout.connect(notice.hide)
        notice = self.wake_request_notice
        colors = self.colors
        notice.setStyleSheet(f"background: {colors['active']}; color: {colors['text']}; "
                             f"border: 1px solid {colors['accent']}; padding: 6px 12px;")
        notice.adjustSize()
        notice.move(max(0, (self.width() - notice.width()) // 2), 10)
        notice.show()
        notice.raise_()
        self.wake_notice_timer.start(3500)

    def set_power_study(self, checked):
        from .power_study import set_active
        from .wake_service import enabled, ensure_running, log_directory
        try:
            if checked and not enabled():
                raise ValueError('「Linux → 復帰の自動記録」をオンにしてから開始してください。')
            if checked and not ensure_running():
                raise ValueError('復帰の自動記録を起動できませんでした。')
            set_active(log_directory(), checked)
        except (OSError, ValueError, RuntimeError) as error:
            self.power_study_action.setChecked(not checked)
            QMessageBox.warning(self, '電池の自動測定', str(error))

    def refresh_power_study(self):
        from .power_study import session_id
        from .wake_service import log_directory
        try:
            self.power_study_action.setChecked(bool(session_id(log_directory())))
        except (OSError, ValueError, RuntimeError):
            pass

    def open_wake_records(self):
        from PyQt5.QtCore import QUrl
        from PyQt5.QtGui import QDesktopServices
        from .wake_service import log_directory
        directory = log_directory()
        try:
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(directory))):
                raise OSError('フォルダーを開けません。保存先: ' + str(directory))
        except OSError as error:
            QMessageBox.warning(self, '診断記録を開けません', str(error))

    def _resume_after_system_sleep(self):
        if self.lid_guard is not None:
            self.lid_guard.resumed()
        else:
            self.sleep_controller.system_sleep_changed(False)
        self.menu_key.cancel()
        self.tab_peek.cancel()
        self.recent_tab_controller.cancel()
        # Key releases can be lost while suspended. Do not interpret the next
        # typed character or arrow as the end of an old physical Tab chord.
        for state in self._tab_states:
            view = state.view
            if view is not None and hasattr(view, "_tab_held"):
                view._tab_held = view._tab_used = False
        self._resume_focus_pending = True
        # Restore the editor only if this is still the active application.
        # Do not activate/raise a window over a lock screen or another app.
        QTimer.singleShot(0, self._restore_resume_focus)
        if self.lid_guard is None:
            self.brightness_controller.restore_after_wake()

    def _restore_resume_focus(self):
        if self._resume_focus_pending and QApplication.applicationState() == Qt.ApplicationActive:
            self._restore_menu_focus()

    def change_brightness(self, delta):
        if not self.view.composing:
            self.brightness_controller.change(delta)

    def _brightness_changed(self, percent):
        self._last_brightness_error = None
        self._last_brightness_error_is_automatic = False

    def _brightness_restore_failed(self, message):
        # A wake notification can arrive behind the lock screen. Do not leave
        # an unexpected modal window between the user and the restored editor.
        self._last_brightness_error = message
        self._last_brightness_error_is_automatic = True
        logging.getLogger(__name__).warning("Display brightness restore failed: %s", message)

    def _brightness_failed(self, message):
        if message != self._last_brightness_error or self._last_brightness_error_is_automatic:
            self._last_brightness_error = message
            self._last_brightness_error_is_automatic = False
            QMessageBox.warning(self, "画面の明るさを変更できません", message)

    def _desktop_failed(self, message):
        # A warning dialog changes native focus again and can itself trigger
        # another grab failure. Keep the editor/dialog usable during recovery.
        self._desktop_error = message
        logging.getLogger(__name__).warning("Linux keyboard control failed: %s", message)
        self.update_status()

    def _desktop_recovered(self):
        self._desktop_error = None
        self.update_status()

    def _prepare_linux_escape(self):
        if not sys.platform.startswith("linux"):
            return False
        if not self._finish_input_for_file_action():
            return False
        return not self.dirty or self.save(show_error=True)

    def open_linux_terminal(self):
        return self._launch_linux_terminal(["--disable-server", "--window"], str(self.workspace.directory))

    def prepare_sleep_trial(self):
        helper = Path(__file__).resolve().with_name("dm200_trial.py")
        if not helper.is_file():
            QMessageBox.warning(self, "試験版を準備できません", "「ファイル → 更新して再起動」を実行してください。")
            return False
        if not self._save_open_tabs():
            return False
        return self._launch_linux_terminal(
            ["--disable-server", "--window", "--execute", sys.executable, "-I", "-u", str(helper)],
            str(helper.parent.parent))

    def prepare_suspend_trace(self):
        if not self._save_open_tabs():
            return False
        directory = Path(__file__).resolve().parent.parent
        return self._launch_linux_terminal(
            ['--disable-server', '--window', '--execute', sys.executable,
             '-m', 'pomera.suspend_trace', '--setup'], str(directory))

    def prepare_kernel_trial(self):
        if not self._save_open_tabs():
            return False
        directory = Path(__file__).resolve().parent.parent
        return self._launch_linux_terminal(
            ['--disable-server', '--window', '--execute', sys.executable,
             '-u', '-m', 'pomera.kernel_trial_setup'], str(directory))

    def start_kernel_trial(self):
        """Keep the saved workspace read-only until the separate terminal exits."""
        from . import kernel_trial, wake_service, wake_upload, suspend_trace
        if getattr(self, '_trial_process', None) is not None or not wake_service.supported():
            return False
        root = wake_service.log_directory()
        terminal = shutil.which('xfce4-terminal')
        try:
            if not terminal or not wake_service.enabled() or not suspend_trace.current_session(root):
                raise ValueError()
            if not (wake_upload.load_config(root) or {}).get('enabled'):
                raise ValueError()
        except (OSError, ValueError, wake_upload.SharingError, suspend_trace.TraceError):
            QMessageBox.warning(self, '試験起動を中止しました',
                '端末、復帰の自動記録、電池の自動測定、診断ログの自動送信を確認できません。')
            return False
        answer = QMessageBox.question(self, '試験用カーネルで一度だけ再起動しますか？',
            'ほかのアプリの作業も保存してください。\n'
            '全タブの控えを作り、約21 MBを取得します。\n'
            '専用モジュールと点検用プログラムを配置して再起動します。\n'
            '次回は通常起動です。停止時は電源操作が必要な場合があります。',
            QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel)
        if answer != QMessageBox.Yes:
            return False
        try:
            if not self._prepare_for_sleep():
                QMessageBox.warning(self, '試験起動を中止しました', '入力や同期の途中か、保存を確認できませんでした。')
                return False
            self.settings.sync()
            if self.settings.status() != QSettings.NoError:
                raise OSError()
            kernel_trial.backup(self._tab_states)
            trial = kernel_trial.authorize(root)
        except (OSError, ValueError, wake_upload.SharingError, suspend_trace.TraceError):
            QMessageBox.warning(self, '試験起動を中止しました', '原稿の保存・退避か起動情報の確認に失敗しました。')
            return False
        proc = QProcess(self)
        self._trial_process = proc
        proc.setWorkingDirectory(str(Path(__file__).resolve().parent.parent))

        def done(*_):
            if self._trial_process is proc:
                kernel_trial.revoke(root, trial)
                self._trial_process = None
                self.setEnabled(True)
                self.sleep_controller.record_activity()
                self.desktop_controller.set_active(self.isActiveWindow())
                proc.deleteLater()

        proc.finished.connect(done)
        self.command_menu.close()
        self.desktop_controller.release()
        self.setEnabled(False)
        proc.start(terminal, ['--disable-server', '--window', '--execute', sys.executable,
                              '-u', '-m', 'pomera.kernel_trial', trial])
        if not proc.waitForStarted(3000):
            done()
            QMessageBox.warning(self, '試験起動を中止しました', '点検用の画面を開けません。')
            return False
        self.lower()
        return True

    def configure_quiet_boot(self, action):
        directory = str(Path(__file__).resolve().parent.parent)
        return self._launch_linux_terminal(
            ["--disable-server", "--hold", "--execute", sys.executable, "-m", "pomera.quiet_boot", action,
             "--state-dir", str(self.workspace.directory.resolve())], directory)

    def _launch_linux_terminal(self, arguments, directory):
        if not self._prepare_linux_escape():
            return False
        terminal = shutil.which("xfce4-terminal")
        if not terminal:
            QMessageBox.warning(self, "端末を開けません", "xfce4-terminal が見つかりません。")
            return False
        self.desktop_controller.release()
        result = QProcess.startDetached(terminal, arguments, directory)
        started = result[0] if isinstance(result, tuple) else result
        if not started:
            self.desktop_controller.set_active(True)
            QMessageBox.warning(self, "端末を開けません", "Linuxの端末を起動できませんでした。")
            return False
        self.command_menu.close()
        # Keep the manuscripts and their window open underneath the terminal.
        # The released X11 grab/above flag lets the terminal receive input.
        self.lower()
        return True

    def open_linux_desktop(self):
        if not self._prepare_linux_escape():
            return False
        self.desktop_controller.release()
        self.command_menu.close()
        self.showMinimized()
        return True

    def _check_relaunch_available(self, update):
        directory = Path(__file__).resolve().parent.parent
        paths = [directory / "pomera/relaunch.py", directory / "pomera/startup.py"]
        if update:
            paths.append(directory / "update.py")
        for path in paths:
            with path.open("rb") as source:
                if not source.read(1):
                    raise OSError("再起動に必要なファイルが空です: " + str(path))

    def restart_application(self, update=False, *, refresh_ime=False):
        """Request a handoff only after all manuscripts have safely closed."""
        if self.relaunch_request is not None:
            return False
        try:
            self._check_relaunch_available(update)
        except OSError as error:
            QMessageBox.critical(self, "再起動できません", str(error))
            return False
        if self.sync_controller._pending_reloads:
            QMessageBox.information(self, "同期を確認してください",
                "同期した原稿の読み込みを終えてから、もう一度実行してください。")
            return False
        if any(state.view is not None and state.view.composing
               for state in self._tab_states if state.view is not self.view):
            QMessageBox.information(self, "変換を確定してください",
                "別のタブの入力中の変換を確定してから、もう一度実行してください。")
            return False
        self.relaunch_request = {
            "state_dir": str(self.workspace.directory.resolve()),
            "fullscreen": self.isFullScreen(), "theme": self.theme,
            "update": bool(update),
        }
        if refresh_ime:
            self.relaunch_request["refresh_ime"] = True
        if not self.close():
            self.relaunch_request = None
            return False
        return True

    def show_sleep_settings(self):
        from .power_ui import choose_sleep_timeout
        if sys.platform.startswith("linux") and not self.sleep_controller.supported:
            QMessageBox.warning(self, "スリープを設定できません",
                "Linuxのスリープ用コマンドが見つかりません。")
            return
        minutes = choose_sleep_timeout(self, self.sleep_controller.minutes)
        if minutes is not None:
            self.sleep_controller.set_minutes(minutes)

    def _sleep_failed(self, message):
        QMessageBox.warning(self, "スリープできません", message)

    def _prepare_for_sleep(self):
        """Persist every open manuscript before asking Linux to suspend."""
        self.tab_peek.cancel()
        if self.sync_controller._pending_reloads:
            return False
        if any(state.view is not None and state.view.composing for state in self._tab_states):
            return False
        if not self._finish_input_for_file_action():
            return False
        if self.dirty and not self.save(show_error=True):
            return False
        self._capture_tab()
        for state in self._tab_states:
            if not state.dirty:
                continue
            try:
                state.store.save(state.outline)
                state.dirty, state.last_error = False, None
            except (OSError, ValueError) as error:
                state.last_error = error
                QMessageBox.critical(self, "保存できないためスリープを中止しました",
                    self.document_name(state.store, state.session) + "\n\n" + str(error))
                return False
        try:
            self.workspace.remember_current()
        except (OSError, ValueError) as error:
            QMessageBox.critical(self, "スリープを中止しました",
                "原稿の再開情報を保存できません。\n\n" + str(error))
            return False
        return True

    def _create_command_menu(self, source_menus):
        self.command_menu = QMenu("操作メニュー", self)
        self.command_menu.setObjectName("commandMenu")

        def copy_menu(source, destination):
            if source in (self.vertical_navigation_menu, self.horizontal_navigation_menu):
                source.command_copy = destination
            if source.property('pomeraWifiMenu') and self.wifi_controller is not None:
                self.wifi_controller.attach(destination)
                return
            # Share actions and checked/enabled state, but not QMenus: macOS
            # may have adopted the original menus into its native menu bar.
            for action in source.actions():
                if action.menu() is not None:
                    copy_menu(action.menu(), destination.addMenu(action.text()))
                else:
                    destination.addAction(action)

        for source in source_menus:
            copy_menu(source, self.command_menu.addMenu(source.title()))
        self.command_tabs = self.command_menu.addMenu("原稿を切り替える")
        self.command_canvas = self.command_menu.addMenu("キャンバス")
        for label, method in (("文字を追加", "add_text"), ("まとめる", "group_selection"), ("全体表示", "fit_all")):
            self.command_canvas.addAction(label, lambda checked=False, method=method: getattr(self.view, method)())
        lines = self.command_canvas.addMenu("線でつなぐ")
        for label, kind in (("線", "line"), ("矢印", "arrow"), ("両矢印", "double"), ("破線", "dashed"), ("部分・全体", "part")):
            lines.addAction(label, lambda checked=False, kind=kind: self.view.connect_selection(kind))
        self.command_menu.addSeparator()
        self.command_menu.addAction("操作一覧", self.help)
        version_action = self.command_menu.addAction("Pomera Outliner " + __version__)
        version_action.setEnabled(False)
        self.battery_action = self.command_menu.addAction("バッテリー残量：未取得")
        self.battery_action.setEnabled(False)
        # Keep a visible menu current after plugging/unplugging the charger,
        # without polling while the user is writing.
        self.battery_refresh_timer = QTimer(self)
        self.battery_refresh_timer.setInterval(1000)
        self.battery_refresh_timer.timeout.connect(self.refresh_visible_battery_status)
        self.command_menu.aboutToShow.connect(self.start_battery_updates)
        self.command_menu.aboutToHide.connect(self.battery_refresh_timer.stop)
        self.command_menu.aboutToHide.connect(lambda: QTimer.singleShot(0, self._restore_menu_focus))

    def start_battery_updates(self):
        # aboutToShow arrives before isVisible() becomes true.
        self.refresh_battery_status()
        self.battery_refresh_timer.start()

    def refresh_visible_battery_status(self):
        if not self.isVisible() or not self.command_menu.isVisible():
            self.battery_refresh_timer.stop()
            return
        self.refresh_battery_status()

    def refresh_battery_status(self):
        label = read_battery_status().menu_text
        if self.battery_action.text() != label:
            self.battery_action.setText(label)

    def show_command_menu(self):
        if self.view.composing:
            return
        if self.command_menu.isVisible():
            self.command_menu.close()
            return
        self.command_tabs.clear()
        for index in range(self.tabs.count()):
            action = self.command_tabs.addAction(self.tabs.tabText(index).replace("&", "&&"))
            action.setCheckable(True)
            action.setChecked(index == self._active_index)
            action.triggered.connect(lambda checked=False, index=index: self.tabs.setCurrentIndex(index))
        self.command_canvas.menuAction().setVisible(self.is_canvas())
        menu_top = self.tab_strip.geometry().bottom() + 1 if self.tab_strip.isVisible() else 8
        self.command_menu.popup(self.centralWidget().mapToGlobal(QPoint(8, menu_top)))
        # setActiveAction(File) also opens its submenu in Qt. Select through
        # keyboard navigation instead: the first real Down then reaches Edit,
        # and Right/Enter explicitly opens the highlighted category.
        self.command_menu.setActiveAction(None)
        QApplication.sendEvent(self.command_menu, QKeyEvent(QEvent.KeyPress, Qt.Key_Down, Qt.NoModifier))

    def _restore_menu_focus(self):
        if (self.isVisible() and self.isActiveWindow()
                and QApplication.activeModalWidget() is None
                and QApplication.activePopupWidget() is None):
            # Menu actions may have switched tabs or replaced the editor.
            self.view.focus_editor()
            self._resume_focus_pending = False

    @staticmethod
    def _command_menu_key(event):
        return ((event.key() == Qt.Key_Menu and event.modifiers() == Qt.NoModifier)
                or (event.key() == Qt.Key_F10 and event.modifiers() == Qt.ShiftModifier))

    def eventFilter(self, watched, event):
        kind = event.type()
        if (self._resume_focus_pending
                and ((watched is self and kind == QEvent.WindowActivate)
                     or kind in (QEvent.ApplicationActivate, QEvent.ApplicationStateChange))):
            # The resume signal can arrive while the lock screen still owns
            # focus. Some platforms reactivate the application without another
            # WindowActivate; the restore guards still require our active window.
            QTimer.singleShot(0, self._restore_resume_focus)
        if watched is self and kind == QEvent.WindowDeactivate:
            self.menu_key.cancel()
        # Most application events are paints/layout/style notifications. They
        # cannot invoke a command menu and must not walk its widget tree.
        if kind not in (QEvent.ShortcutOverride, QEvent.KeyPress, QEvent.KeyRelease,
                        QEvent.InputMethod, QEvent.ContextMenu):
            return super().eventFilter(watched, event)
        if (not self.isVisible() or not isinstance(watched, QWidget)
                or getattr(self, "view", None) is None):
            return super().eventFilter(watched, event)
        window = QWidget.window(watched)
        owned_menu = isinstance(window, QMenu) and window in self.findChildren(QMenu)
        if (window is not self and not owned_menu) or QApplication.activeModalWidget() is not None:
            if event.type() in (QEvent.KeyPress, QEvent.KeyRelease):
                self.menu_key.cancel()
            return super().eventFilter(watched, event)
        if kind == QEvent.InputMethod or self.view.composing:
            self.menu_key.cancel()
        elif kind in (QEvent.KeyPress, QEvent.KeyRelease) and self.menu_key.handle_key(event):
            self.show_command_menu()
            event.accept()
            return True
        if (kind in (QEvent.KeyPress, QEvent.KeyRelease) and event.key() in (Qt.Key_F4, Qt.Key_F5, Qt.Key_F6)
                and event.modifiers() == Qt.NoModifier and window is self
                and QApplication.activePopupWidget() is None
                and not self.view.composing and not self.is_canvas()):
            if kind == QEvent.KeyPress and not event.isAutoRepeat():
                if event.key() == Qt.Key_F4:
                    self.set_writing_mode("horizontal" if self.writing_mode == "vertical" else "vertical")
                elif event.key() == Qt.Key_F5:
                    self.set_wrap_lines(not self.wrap_lines)
                else:
                    self.toggle_selected_fold()
            event.accept()
            return True
        if kind in (QEvent.ShortcutOverride, QEvent.KeyPress, QEvent.KeyRelease) and self._command_menu_key(event):
            if self.view.composing:
                return False
            if kind == QEvent.KeyPress and not event.isAutoRepeat():
                self.show_command_menu()
            event.accept()
            return True
        if kind == QEvent.ContextMenu and event.reason() == QContextMenuEvent.Keyboard:
            # Xcb emits this BEFORE Key_Menu. Consume it and let the key
            # open our menu once, rather than also opening an editor popup.
            event.accept()
            return True
        return super().eventFilter(watched, event)

    def is_canvas(self):
        return getattr(self.outline, "kind", "outline") == "thinkdraw"

    def is_plain(self):
        return self.outline.kind == "plain"

    def is_outline(self):
        return self.outline.kind == "outline"

    @property
    def wrap_lines(self):
        return bool((self.outline.appearance or {}).get("wrap_lines", False))

    def create_view(self):
        if self.is_plain():
            from .plain_view import PlainView
            return PlainView(self)
        if self.is_canvas():
            from .canvas_view import CanvasView
            view = CanvasView(self)
            view.keyboardStatusChanged.connect(lambda message, view=view: self._canvas_hint(view, message))
            return view
        if self.writing_mode == "vertical":
            from .vertical_view import VerticalOutlineView
            return VerticalOutlineView(self)
        from .wrapped_view import WrappedOutlineView
        return WrappedOutlineView(self)

    def _canvas_hint(self, view, message):
        if getattr(self, "view", None) is view and hasattr(self, "hint"):
            self.hint.setText(message)
            self.hint.setToolTip(message + "\nF1で操作一覧")

    def save_display_setting(self, key, value):
        if key in ("font_size", "writing_mode"):
            self.outline.appearance.update(font_size=self.font_size, writing_mode=self.writing_mode)
            self.changed()
            return
        self.settings.setValue("appearance/" + key, value)
        self.settings.sync()
        if self.settings.status() != QSettings.NoError:
            QMessageBox.warning(self, "表示設定を保存できません", "表示は変更しましたが、次回起動用の設定を保存できませんでした。原稿の保存先フォルダーへのアクセス権を確認してください。")

    def set_font_size(self, size):
        size = max(8, min(72, int(size)))
        if size == self.font_size:
            return
        self.font_size = size
        self.font_spin.blockSignals(True)
        self.font_spin.setValue(size)
        self.font_spin.blockSignals(False)
        self.view.set_font_size(size)
        self.save_display_setting("font_size", size)

    def edit_note(self):
        if not self.is_outline() or self.view.composing:
            return
        editor = self.view.title_edit if self.view.edit_field == "text" else self.view.note_edit
        if not getattr(editor, "preedit", ""):
            self.view.begin_edit(self.view.edit_id, "note")

    def navigate_vertical(self, method, direction):
        if self.is_outline() and self.writing_mode == "vertical" and not self.view.composing:
            getattr(self.view, method)(direction)
            self.view.focus_editor()

    def navigate_horizontal(self, method, direction):
        if self.is_outline() and self.writing_mode == "horizontal" and not self.view.composing:
            getattr(self.view, method)(direction)
            self.view.focus_editor()

    def pan_outline_vertical(self, direction):
        if self.is_outline() and not self.view.composing:
            self.view.pan_vertical(direction)

    def can_toggle_fold(self):
        if not self.is_outline():
            return False
        node_id = getattr(self.view, "edit_id", None)
        node = self.outline.nodes.get(node_id)
        # The zoom root always shows its children; do not change an invisible
        # folded flag there or on a leaf with no children to hide.
        return node is not None and bool(node.children) and node_id != self.outline.focus_id

    def toggle_selected_fold(self):
        if not self.can_toggle_fold() or self.view.composing:
            return
        node_id, field = self.view.edit_id, self.view.edit_field
        editor = self.view.title_edit if field == "text" else self.view.note_edit
        if getattr(editor, "preedit", ""):
            return
        cursor = editor.textCursor()
        position, anchor = cursor.position(), cursor.anchor()
        text = getattr(self.outline.nodes[node_id], field)
        self.outline.toggle_collapse(node_id)
        self.view.rebuild(node_id, cursor=python_position(text, position), field=field)
        editor = self.view.title_edit if field == "text" else self.view.note_edit
        cursor = editor.textCursor()
        cursor.setPosition(anchor)
        cursor.setPosition(position, cursor.KeepAnchor)
        editor.setTextCursor(cursor)
        self.view.ensure_caret()
        self.changed()

    def update_writing_controls(self):
        canvas = self.is_canvas()
        plain = self.is_plain()
        self.export_text_action.setVisible(plain)
        self.note_action.setEnabled(self.is_outline())
        for action in (self.delete_item_action, self.home_action, self.parent_action,
                       self.note_action, self.bookmark_action, self.fold_action):
            action.setVisible(not plain)
        self.writing_button.setEnabled(not canvas)
        self.writing_button.setVisible(not canvas)
        self.vertical_action.setEnabled(not canvas)
        self.wrap_action.setEnabled(not canvas)
        for action in self.viewport_pan_actions:
            action.setEnabled(self.is_outline())
            action.setVisible(not plain)
        self.wrap_action.setChecked(not canvas and self.wrap_lines)
        vertical = not canvas and self.writing_mode == "vertical"
        self.writing_button.setChecked(vertical)
        self.vertical_action.setChecked(vertical)
        for menu, active in ((self.vertical_navigation_menu, vertical),
                             (self.horizontal_navigation_menu, not vertical)):
            menu.setEnabled(self.is_outline() and active)
            menu.menuAction().setVisible(not plain)
            menu.command_copy.menuAction().setVisible(not plain)
        if plain:
            self.hint.setText("Enter 改行   ·   F4 縦書き／横書き   ·   F5 折り返し")
        else:
            self.hint.setText(self.view.keyboard_status() if canvas else "Tab+←→ 1項目ずつ   ·   Tab+↑↓ 項目の先頭・末尾" if vertical else "Tab+↑↓ 1項目ずつ   ·   Tab+←→ 項目の先頭・末尾")
        self.hint.setToolTip(self.hint.text() + "\nF1で操作一覧")
        self._update_fullscreen_ui()

    def _update_fullscreen_ui(self):
        # F3 and held tab-switch chords reveal an overlay in both modes;
        # switching manuscripts must keep it visible without resizing text.
        peek = getattr(self, "tab_peek", None)
        if peek is None or not peek.visible:
            self.tab_strip.hide()
        else:
            peek.place()
        for widget in (self.menuBar(), self.toolbar, self.footer, self.canvas_tools):
            widget.hide()
        layout = self.centralWidget().layout()
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.view.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.view.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.WindowStateChange and hasattr(self, "footer"):
            # Qt can deliver a generic event wrapper during fullscreen close
            # or restart. Track state ourselves instead of assuming oldState
            # is exposed on the Python event object.
            previous = getattr(self, "_last_window_state", Qt.WindowNoState)
            self._last_window_state = self.windowState()
            if self.isFullScreen() and not previous & Qt.WindowFullScreen:
                self._windowed_maximized = bool(previous & Qt.WindowMaximized)
            self._update_fullscreen_ui()
            self.view.focus_editor()

    def keyPressEvent(self, event):
        # Unhandled keys from canvas/editor/widgets bubble here. Keeping F11
        # out of the shortcut map lets the input method handle it first.
        if (event.key() == Qt.Key_F11 and event.modifiers() == Qt.NoModifier
                and not self.view.composing):
            self.toggle_fullscreen()
            event.accept()
            return
        super().keyPressEvent(event)

    def set_writing_mode(self, mode):
        if self.is_canvas() or mode not in ("horizontal", "vertical") or mode == self.writing_mode:
            return
        self._replace_text_view(mode=mode)

    def set_wrap_lines(self, enabled):
        if self.is_canvas() or bool(enabled) == self.wrap_lines:
            return
        self._replace_text_view(wrap=bool(enabled))

    def set_candidate_theme(self, enabled):
        controller = self.candidate_theme_controller
        controller.timer.stop()
        controller.pending = None
        if controller.process.state() != QProcess.NotRunning:
            QTimer.singleShot(100, lambda: self.set_candidate_theme(enabled))
            return
        if not self._save_open_tabs():
            return
        from .ime_theme import CandidateTheme, ThemeError
        try:
            theme = CandidateTheme()
            theme.apply(self.theme) if enabled else theme.restore()
        except (ThemeError, OSError, ValueError) as error:
            QMessageBox.warning(self, "変換候補の配色を変更できません", str(error))
            return
        finally:
            if self.dirty:
                self.timer.start()
        # closeEvent saves every tab and refuses if input/saving is unfinished.
        # Only the detached helper replaces IBus, after this Qt client exits.
        self.restart_application(refresh_ime=True)

    def open_candidate_helper(self, repair):
        directory = str(Path(__file__).resolve().parent.parent)
        module = "pomera.ime_repair" if repair else "pomera.ime_theme"
        args = ["--disable-server", "--hold", "--execute", sys.executable, "-m", module]
        if not repair:
            args.append("--diagnose")
        return self._launch_linux_terminal(args, directory)

    def show_version(self):
        directory = Path(__file__).resolve().parent.parent
        message = f"実行中のバージョン: {__version__}\n起動元: {directory}"
        try:
            record = json.loads((directory / ".github-update.json").read_text(encoding="utf-8"))
            if isinstance(record, dict):
                message += "\n最後のアプリ内更新: " + str(record.get("version", "不明"))
                message += "\n更新コミット: " + str(record.get("commit", "不明"))[:12]
        except (OSError, ValueError):
            message += "\nアプリ内更新の記録: なし（手動配置・Git更新の場合もあります）"
        QMessageBox.information(self, "バージョンと更新情報", message)

    def _replace_text_view(self, mode=None, wrap=None):
        if self.view.composing:
            QApplication.inputMethod().commit()
            if self.view.composing:
                self.update_writing_controls()
                return
        if self.is_plain():
            if mode is not None:
                self.writing_mode = mode
            if wrap is not None:
                self.outline.appearance["wrap_lines"] = wrap
            self.view.configure()
            self.update_writing_controls()
            self.apply_theme()
            self.save_display_setting("writing_mode", self.writing_mode)
            return
        old = self.view
        page_origin = None
        if mode is not None and old.rows:
            # The page leader is independent of the selected item. Pixel
            # offsets cannot be reused after rotating/reflowing the text.
            bar = old.horizontalScrollBar() if self.writing_mode == "vertical" else old.verticalScrollBar()
            row = max(0, min(len(old.rows) - 1, bisect.bisect_right(old.offsets, bar.value() + 16) - 1))
            page_origin = (old.rows[row][0], old._stair_anchor_id, old._stair_base_depth)
        node_id, field = old.edit_id, old.edit_field
        editor = old.title_edit if field == "text" else old.note_edit
        if field == "text":
            cursor = editor.cursorPosition()
            selection_start, selection_length = editor.selectionStart(), len(editor.selectedText().encode("utf-16-le")) // 2
            anchor = selection_start + selection_length if cursor == selection_start else selection_start
        else:
            text_cursor = editor.textCursor()
            cursor, anchor = text_cursor.position(), text_cursor.anchor()
        if mode is not None:
            self.writing_mode = mode
        if wrap is not None:
            self.outline.appearance["wrap_lines"] = wrap
        self.view = self.create_view()
        self.stack.removeWidget(old)
        self.stack.addWidget(self.view)
        self.stack.setCurrentWidget(self.view)
        controller = getattr(self, "sync_controller", None)
        self.view.setEnabled(controller is None or self.store.path.resolve() not in controller._pending_reloads)
        self._tab_states[self._active_index].view = self.view
        old.hide()
        self.view.show()
        self.view.rebuild(node_id, field=field)
        target = self.view.title_edit if field == "text" else self.view.note_edit
        if field == "text":
            target.setCursorPosition(cursor)
            if selection_start >= 0 and selection_length:
                target.setSelection(anchor, cursor - anchor)
        else:
            text_cursor = target.textCursor()
            text_cursor.setPosition(anchor)
            text_cursor.setPosition(cursor, text_cursor.KeepAnchor)
            target.setTextCursor(text_cursor)
        self.view.ensure_caret()
        old.deleteLater()
        self.update_writing_controls()
        self.apply_theme()
        if page_origin is not None:
            self._restore_text_page_origin(page_origin)
        self.save_display_setting("writing_mode", self.writing_mode)

    def _restore_text_page_origin(self, origin):
        view = self.view
        node_id, stair_anchor, stair_depth = origin
        if node_id not in view.row_lookup:
            return
        # Restore after the new view has its final size, field and selection.
        # Suppress caret following while measuring the preserved staircase;
        # otherwise the temporary page chosen during construction wins again.
        previous = view.loading
        view.loading = True
        try:
            view._stair_anchor_id = stair_anchor
            view._stair_base_depth = stair_depth
            view._stair_focus_id = self.outline.focus_id
            view.recalculate_offsets()
            view.horizontalScrollBar().setValue(0)
            view.verticalScrollBar().setValue(0)
            bar = view.horizontalScrollBar() if self.writing_mode == "vertical" else view.verticalScrollBar()
            bar.setValue(view.offsets[view.row_lookup[node_id]] - 16)
            view.position_editor()
        finally:
            view.loading = previous
        # Keep that leader whenever the caret fits. A long wrapped item or
        # reduced writing area may still require the normal minimal scroll.
        view.ensure_caret()
        view.viewport().update()

    def apply_theme(self):
        """Recolor widgets in place without rebuilding text or moving the caret."""
        c = self.colors = THEMES[self.theme]
        palette = QPalette(self.palette())
        for role, color in (
            (QPalette.Window, c["background"]), (QPalette.Base, c["background"]),
            (QPalette.AlternateBase, c["active"]), (QPalette.WindowText, c["text"]),
            (QPalette.Text, c["text"]), (QPalette.Button, c["background"]),
            (QPalette.ButtonText, c["text"]), (QPalette.ToolTipBase, c["active"]),
            (QPalette.ToolTipText, c["text"]), (QPalette.Highlight, c["selection"]),
            (QPalette.HighlightedText, c["selection_text"]),
            (QPalette.PlaceholderText, c["muted"]), (QPalette.Link, c["link"]),
        ):
            palette.setColor(role, QColor(color))
        if self.palette() != palette:
            self.setPalette(palette)
        stylesheet = f"""
            QMainWindow, QWidget#shell, QDialog, QDialog QWidget {{ background: {c['background']}; color: {c['text']}; }}
            QDialog QLineEdit, QDialog QPlainTextEdit, QDialog QTextEdit,
            QDialog QAbstractItemView, QDialog QComboBox, QDialog QSpinBox {{
                background: {c['active']}; color: {c['text']};
                border: 1px solid {c['border']}; padding: 4px;
                selection-background-color: {c['selection']}; selection-color: {c['selection_text']}; }}
            QDialog QLineEdit:focus, QDialog QPlainTextEdit:focus, QDialog QTextEdit:focus,
            QDialog QAbstractItemView:focus, QDialog QComboBox:focus, QDialog QSpinBox:focus {{ border-color: {c['accent']}; }}
            QDialog QPushButton {{ background: {c['active']}; color: {c['text']};
                border: 1px solid {c['border']}; border-radius: 4px; padding: 6px 10px; }}
            QDialog QPushButton:hover {{ background: {c['hover']}; }}
            QDialog QPushButton:focus, QDialog QPushButton:default {{ border-color: {c['accent']}; }}
            QDialog QPushButton:disabled {{ color: {c['muted']}; }}
            QPushButton {{ border: none; color: {c['link']}; padding: 6px 10px; }}
            QPushButton:hover, QPushButton:focus {{ background: {c['hover']}; border-radius: 5px; }}
            QPushButton:checked {{ background: {c['selection']}; color: {c['selection_text']}; border-radius: 5px; }}
            QWidget#tabStrip, QTabBar {{ background: {c['active']}; }}
            QTabBar::tab {{ background: {c['active']}; color: {c['muted']}; padding: 6px 12px; margin: 0; border: none; border-top: 2px solid transparent; border-right: 1px solid {c['border']}; }}
            QTabBar::tab:hover:!selected {{ background: {c['hover']}; }}
            QTabBar::tab:selected {{ background: {c['background']}; color: {c['text']}; border-top-color: {c['accent']}; }}
            QStackedWidget {{ background: {c['background']}; }}
            QSpinBox {{ background: {c['active']}; color: {c['text']}; border: 1px solid {c['border']}; border-radius: 4px; padding: 4px; }}
            QLabel {{ color: {c['muted']}; }}
            QMenu, QMenuBar {{ background: {c['background']}; color: {c['text']}; }}
            QMenu {{ border: 1px solid {c['border']}; }}
            QMenu::item:selected, QMenuBar::item:selected {{ background: {c['selection']}; color: {c['selection_text']}; }}
            QMenu::separator {{ height: 1px; background: {c['border']}; margin: 4px; }}
            QScrollBar {{ background: {c['background']}; border: none; }}
            QScrollBar:horizontal {{ height: 12px; }}
            QScrollBar:vertical {{ width: 12px; }}
            QScrollBar::handle {{ background: {c['border']}; border-radius: 5px; }}
            QScrollBar::handle:horizontal {{ min-width: 24px; }}
            QScrollBar::handle:vertical {{ min-height: 24px; }}
            QScrollBar::handle:hover {{ background: {c['muted']}; }}
            QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
            QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
            QToolTip {{ background: {c['active']}; color: {c['text']}; border: 1px solid {c['border']}; }}
        """
        # Reapplying an identical stylesheet repolishes every descendant,
        # including hidden manuscript views. Switching tabs needs no such work.
        if self.styleSheet() != stylesheet:
            self.setStyleSheet(stylesheet)
        editors = ()
        if self.is_plain():
            editors = (self.view.editor,)
            background = c["background"]
            self.view.viewport().setPalette(palette)
        elif self.is_outline():
            editors = (self.view.title_edit, self.view.note_edit)
            background = self.view.item_background(self.view.edit_id)
        for editor in editors:
            editor_palette = QPalette(palette)
            editor_palette.setColor(QPalette.Base, QColor(background))
            if editor.palette() != editor_palette:
                editor.setPalette(editor_palette)
            editor_style = f"background: {background}; color: {c['text']}; border: none; selection-background-color: {c['selection']}; selection-color: {c['selection_text']};"
            if editor.styleSheet() != editor_style:
                editor.setStyleSheet(editor_style)
        hint_style = f"font-size: 11px; color: {c['muted']};"
        if self.hint.styleSheet() != hint_style:
            self.hint.setStyleSheet(hint_style)
        self.theme_button.setText("背景：" + THEME_LABELS[self.theme])
        self.theme_button.setToolTip("青系・黒系・緑系の暗い背景から選びます")
        for key, action in self.theme_actions.items():
            action.setChecked(key == self.theme)
        self.update_breadcrumbs()
        self.update_status()
        if self.is_canvas():
            self.view.apply_theme()
        elif self.is_outline():
            self.view.update_overflow_indicators()
        controller = getattr(self, "sync_controller", None)
        if controller is not None and controller.dialog is not None:
            controller.dialog.refresh()
        self.view.viewport().update()

        candidates = getattr(self, "candidate_theme_controller", None)
        if candidates is not None:
            candidates.request(self.theme)

    def set_theme(self, theme):
        if theme not in THEME_LABELS:
            return
        self.theme = theme
        self.apply_theme()
        self.save_display_setting("theme", self.theme)

    def edit_history(self, method):
        if self.is_plain():
            if not self.view.composing:
                getattr(self.view.editor, method)()
        else:
            self.mutate(getattr(self.outline, method))

    def delete_selection(self):
        if self.is_canvas():
            self.view.delete_selection()
        elif self.is_outline():
            self.mutate(lambda: self.outline.delete(self.view.edit_id))

    def mutate(self, action, selected=None):
        if self.is_canvas():
            if not self.view.finish_input():
                return
            action()
            self.view.rebuild()
            self.changed()
            return
        if self.view.composing:
            return
        action()
        self.view.rebuild(selected if selected in self.outline.nodes else self.outline.selected_id)
        self.changed()

    def zoom(self, node_id):
        if self.is_plain():
            return
        if self.is_canvas():
            if hasattr(self, "view"):
                self.view.go_home()
            return
        if hasattr(self, "view") and self.view.composing:
            QApplication.inputMethod().commit()
        self.outline.zoom(node_id)
        if hasattr(self, "view"):
            self.view.rebuild(node_id or self.outline.selected_id)
        self.changed()

    def zoom_parent(self):
        if self.is_canvas():
            self.view.go_parent()
            return
        focus = self.outline.focus_id
        self.zoom(self.outline.nodes[focus].parent if focus else None)

    def update_breadcrumbs(self):
        if not hasattr(self, "breadcrumb"):
            return
        if self.is_plain():
            self.breadcrumb.setText("縦書き原稿" if self.writing_mode == "vertical" else "横書き原稿")
            self.breadcrumb.setToolTip(str(self.store.path))
            return
        if self.is_canvas():
            group = self.outline.nodes.get(self.outline.focus_id, {})
            self.breadcrumb.setText("ThinkDraw · " + html.escape(group.get("title") or "ホーム"))
            self.breadcrumb.setToolTip(str(self.store.path.parent))
            return
        ancestors = []
        node_id = self.outline.focus_id
        while node_id is not None:
            node = self.outline.nodes[node_id]
            ancestors.append((node_id, node.text or "無題"))
            node_id = node.parent
        ancestors.reverse()
        full = "  ›  ".join(text for _, text in ancestors)
        shown = ancestors[-4:]
        links = [f'<a href="{html.escape(node_id, quote=True)}" style="color:{self.colors["link"]}; text-decoration:none">{html.escape(text[:24] + ("…" if len(text) > 24 else ""))}</a>' for node_id, text in shown]
        self.breadcrumb.setText(("…  ›  " if len(ancestors) > 4 else "") + "  ›  ".join(links) if links else "アウトライン")
        self.breadcrumb.setToolTip(full)
        self.breadcrumb.setMinimumWidth(0)

    def changed(self, *, text_only=False):
        # Further characters in the same unsaved field don't change the
        # tab, bookmarks or actions. Avoid resolving the title on SD again.
        refresh = not text_only or not self.dirty or self.notice is not None
        self.notice = None
        self.dirty = True
        self.timer.start()
        if refresh:
            self.update_status()

    def update_status(self):
        if hasattr(self, 'bookmark_action'):
            self.bookmark_action.setEnabled(self.is_outline())
        if getattr(self, 'view', None) is not None and self.is_outline():
            self.view.apply_bookmark_style()
        if hasattr(self, "fold_action"):
            self.fold_action.setEnabled(self.can_toggle_fold())
        if not hasattr(self, "status"):
            return
        state = "保存できません — メモリ内に編集中の内容を保持" if self.last_error else "保存待ち…" if self.dirty else "保存済み"
        name = self.document_name(self.store, self.session, self.outline)
        count = max(0, len(self.outline.nodes) - (1 if self.is_canvas() else 0))
        # Typing normally leaves these labels unchanged. Reapplying the style
        # on every key repolishes widgets even though the footer is hidden.
        status_key = (self._active_index, name, str(self.store.path), self.dirty,
                      str(self.last_error), self.notice, count, self.outline.kind, self.theme, self._desktop_error)
        if getattr(self, "_status_key", None) == status_key:
            return
        self._status_key = status_key
        if self._tab_states:
            self.tabs.setTabText(self._active_index, ("● " if self.dirty else "") + name)
            self.tabs.setTabToolTip(self._active_index, str(self.store.path))
        shown_name = name if len(name) <= 32 else name[:29] + "…"
        headline = self.notice if self.notice and not self.last_error and not self.dirty else state
        kind = "ThinkDraw" if self.is_canvas() else ""
        warning = "    ·    Linuxキー制御を確認" if self._desktop_error else ""
        detail = "通常原稿" if self.is_plain() else f"{count:,} 項目"
        self.status.setText(f"{headline}    ·    {shown_name}    ·    {detail}" + ("    ·    " + kind if kind else "") + warning)
        self.status.setToolTip(str(self.last_error or self._desktop_error or self.store.path))
        self.status.setStyleSheet("font-size: 11px; color: " + (self.colors["error"] if self.last_error else self.colors["muted"]) + ";")
        self.setWindowTitle(("● " if self.dirty else "") + name + " — Pomera Outliner")

    def is_draft_document(self, store=None, session=None):
        store, session = store or self.store, session or self.session
        if store.path.name == "root.md":
            return store.path.parent.parent == session.directory / "drafts"
        return store.path.parent == session.directory / "drafts" or store.path == session.directory / "outline.json"

    def document_name(self, store, session, document=None):
        if self.is_draft_document(store, session):
            if document is not None and document.kind == "plain":
                return "新規・縦書き" if document.appearance["writing_mode"] == "vertical" else "新規・横書き"
            return "New"
        controller = getattr(self, "sync_controller", None)
        if controller is not None and controller.engine is not None:
            title = controller.engine.title_for_path(store.path)
            if title:
                return title
        if store.path.name == "root.md":
            return store.path.parent.name
        return store.path.name

    def _add_tab_close_button(self, index):
        button = QPushButton("×")
        button.setFixedSize(22, 22)
        button.setFocusPolicy(Qt.NoFocus)
        button.setAccessibleName("タブを閉じる")
        button.setToolTip("タブを閉じる")
        button.setStyleSheet("padding: 0; font-size: 16px;")
        button.clicked.connect(lambda: self.close_tab(next(
            (i for i in range(self.tabs.count()) if self.tabs.tabButton(i, QTabBar.RightSide) is button), -1)))
        self.tabs.setTabButton(index, QTabBar.RightSide, button)

    def _capture_tab(self):
        state = self._tab_states[self._active_index]
        for key in ("outline", "store", "session", "view", "dirty", "last_error", "notice", "font_size", "writing_mode"):
            setattr(state, key, getattr(self, key))

    def _restore_recent_tabs(self):
        paths = self.settings.value('tabs/recent_paths', [])
        if isinstance(paths, str):
            paths = [paths]
        if not isinstance(paths, (list, tuple)):
            paths = []
        by_path = {str(tab.store.path.resolve()): tab for tab in self._tab_states}
        self._recent_tabs = [by_path[path] for path in paths
                             if isinstance(path, str) and path in by_path]
        self._remember_recent_tab(self._tab_states[self._active_index])

    def _remember_recent_tab(self, state):
        controller = getattr(self, 'recent_tab_controller', None)
        if controller is not None:
            if controller.switching:
                return
            controller.reset()
        # Track tab objects, not numeric positions or filenames: closing a tab
        # shifts indices, and named saves can change the document in that tab.
        live = {id(tab) for tab in self._tab_states}
        # Include every restored tab even when upgrading from a version that
        # saved no history. Unrecorded tabs follow newest-opened-first order.
        recent, seen = [], set()
        for tab in [state, *self._recent_tabs, *reversed(self._tab_states)]:
            if id(tab) in live and id(tab) not in seen:
                recent.append(tab)
                seen.add(id(tab))
        self._recent_tabs = recent
        self.settings.setValue('tabs/recent_paths',
                               [str(tab.store.path.resolve()) for tab in recent])

    def switch_recent_tab(self):
        for recent in self._recent_tabs:
            for index, state in enumerate(self._tab_states):
                if state is recent and index != self._active_index:
                    return self._activate_tab(index)
        return True

    def _show_tab(self, index):
        self._active_index = index
        state = self._tab_states[index]
        for key in ("outline", "store", "session", "view", "dirty", "last_error", "notice", "font_size", "writing_mode"):
            setattr(self, key, getattr(state, key))
        self.bookmarks.saved(self.store.path, self.outline)
        self.bookmarks.sync_open(report_errors=True)
        if self.view is None:
            self.view = self.create_view()
            state.view = self.view
            self.stack.addWidget(self.view)
        elif getattr(state, 'bookmark_refresh', False):
            self.bookmarks.rebuild_view(state)
        self.stack.setCurrentWidget(self.view)
        controller = getattr(self, "sync_controller", None)
        self.view.setEnabled(controller is None or self.store.path.resolve() not in controller._pending_reloads)
        self.tabs.blockSignals(True)
        self.tabs.setCurrentIndex(index)
        self.tabs.blockSignals(False)
        self.font_spin.blockSignals(True)
        self.font_spin.setValue(self.font_size)
        self.font_spin.blockSignals(False)
        self.update_writing_controls()
        self.apply_theme()
        if not self.is_outline():
            self.view.focus_editor()
        else:
            editor = self.view.title_edit if self.view.edit_field == "text" else self.view.note_edit
            editor.setFocus(Qt.OtherFocusReason)
        if self.dirty:
            self.timer.start()
        # Only completed activations count. Failed saves must keep both the
        # current manuscript and the previous-tab target unchanged.
        self._remember_recent_tab(state)

    def _activate_tab(self, index):
        if index < 0 or index == self._active_index:
            return True
        previous = self._active_index
        success = False
        try:
            if not self._finish_input_for_file_action() or (self.dirty and not self.save(show_error=True)):
                return False
            self._capture_tab()
            self.workspace.activate(index)
            self._show_tab(index)
            success = True
            return True
        except (OSError, ValueError) as error:
            QMessageBox.critical(self, "タブを切り替えられません", str(error))
            return False
        finally:
            if not success:
                self.tabs.blockSignals(True)
                self.tabs.setCurrentIndex(previous)
                self.tabs.blockSignals(False)
                if self.dirty:
                    self.timer.start()

    def _append_tab(self, outline, session):
        migrated = outline.appearance is None
        if migrated:
            outline.appearance = dict(self.legacy_appearance)
        self._tab_states.append(SimpleNamespace(outline=outline, store=session.store, session=session,
            view=None, dirty=migrated, last_error=None, notice=None,
            font_size=outline.appearance["font_size"], writing_mode=outline.appearance["writing_mode"]))
        self.tabs.blockSignals(True)
        self.tabs.addTab(self.document_name(session.store, session, outline))
        self._add_tab_close_button(self.tabs.count() - 1)
        self.tabs.blockSignals(False)

    def new_document(self, checked=False, kind="outline", writing_mode=None, *, initial_text=None):
        if not self._finish_input_for_file_action() or (self.dirty and not self.save(show_error=True)):
            return False
        try:
            self._capture_tab()
            appearance = dict(self.outline.appearance)
            if kind == "thinkdraw":
                appearance["writing_mode"] = "horizontal"
            elif kind == "plain" and writing_mode is not None:
                appearance.update(writing_mode=writing_mode, wrap_lines=True)
            index, outline, session = self.workspace.new_document(appearance, kind=kind, initial_text=initial_text)
            self._append_tab(outline, session)
            self._show_tab(index)
            if initial_text is not None:
                self.view.editor.setCursorPosition(0)
            return True
        except (OSError, ValueError) as error:
            QMessageBox.critical(self, "新しいタブを開けません", str(error))
            return False

    def close_tab(self, index):
        if index < 0 or index >= len(self._tab_states):
            return False
        if index != self._active_index and not self._activate_tab(index):
            return False
        if not self._finish_input_for_file_action() or (self.dirty and not self.save(show_error=True)):
            return False
        self._capture_tab()
        if len(self._tab_states) == 1 and not self.new_document(kind=self.outline.kind):
            return False
        try:
            self.workspace.close_document(index)
        except (OSError, ValueError) as error:
            QMessageBox.critical(self, "タブを閉じられません", str(error))
            return False
        state = self._tab_states.pop(index)
        self.tabs.blockSignals(True)
        self.tabs.removeTab(index)
        self.tabs.blockSignals(False)
        if state.view is not None:
            self.stack.removeWidget(state.view)
            state.view.deleteLater()
        self._show_tab(self.workspace.active_index)
        return True

    def _replace_document(self, outline, store):
        """Replace only the active tab after the named save is safely persisted."""
        self.timer.stop()
        old_view = self.view
        self.stack.removeWidget(old_view)
        old_view.hide()
        self.outline, self.store = outline, store
        self.font_size = outline.appearance["font_size"]
        self.writing_mode = outline.appearance["writing_mode"]
        self.dirty = False
        self.last_error = None
        self.notice = None
        self.view = self.create_view()
        self.stack.addWidget(self.view)
        self._capture_tab()
        self._show_tab(self._active_index)
        old_view.deleteLater()

    def _finish_input_for_file_action(self):
        controller = getattr(self, "sync_controller", None)
        if controller is not None and not controller.ensure_current_ready():
            return False
        self.timer.stop()
        if self.is_canvas():
            finished = self.view.finish_input()
            if not finished:
                QMessageBox.information(self, "変換を確定してください", "入力中の変換を確定してから、もう一度保存・読み込みを行ってください。")
                self.timer.start()
            return finished
        if self.view.composing:
            QApplication.inputMethod().commit()
            if self.view.composing:
                QMessageBox.information(self, "変換を確定してください", "入力中の変換を確定してから、もう一度保存・読み込みを行ってください。")
                self.timer.start()
                return False
        self.timer.stop()
        return True

    def explicit_save(self):
        """Name a new draft once; subsequent Ctrl+S updates that same file."""
        if self.is_draft_document():
            return self._save_named(start_fresh=False)
        if not self._finish_input_for_file_action():
            return False
        return self.save(show_error=True)

    def save_as(self):
        return self._save_named(start_fresh=True)

    def export_text(self):
        """Write a UTF-8 copy without moving the draft or changing its format."""
        if not self.is_plain() or not self._finish_input_for_file_action():
            return False
        if self.dirty and not self.save(show_error=True):
            return False
        initial = (self.session.directory / default_save_name()
                   if self.is_draft_document() else self.store.path).with_suffix(".txt")
        filename, _ = QFileDialog.getSaveFileName(
            self, "本文をテキストに書き出す", str(initial), "テキスト (*.txt)",
            options=QFileDialog.DontConfirmOverwrite)
        if not filename:
            return False
        try:
            from .storage import AtomicStore
            target = Path(filename).expanduser()
            if target.suffix.lower() != ".txt":
                target = Path(str(target) + ".txt")
            if target.is_symlink() or DocumentSession._same_file(target, self.store.path):
                raise ValueError("原稿やリンクと重ならない名前を指定してください。")
            self.session._validate_save_target(target)
            if target.exists() and QMessageBox.question(
                    self, "同名のファイルがあります", f"「{target.name}」を上書きしますか？",
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                return False
            AtomicStore._replace_bytes(target, self.view.node.text.encode("utf-8"))
            return True
        except (OSError, ValueError) as error:
            QMessageBox.critical(self, "テキストを書き出せません", str(error))
            return False

    def _save_named(self, start_fresh):
        if not self._finish_input_for_file_action():
            return False
        previous_path, saved_document = self.store.path, self.outline
        try:
            canvas = self.is_canvas()
            initial = self.session.directory / (default_save_name().removesuffix(".json") + ".thinkdraw" if canvas else default_save_name())
            filename, _ = QFileDialog.getSaveFileName(
                self, "キャンバスの保存フォルダー名" if canvas else "名前をつけて保存", str(initial), "ThinkDrawフォルダー (*.thinkdraw)" if canvas else "Pomera原稿 (*.json)",
                options=QFileDialog.DontConfirmOverwrite,
            )
            if not filename:
                return False
            target = Path(filename).expanduser()
            if canvas:
                if target.name == "root.md":
                    target = target.parent
                if target.suffix.lower() != ".thinkdraw":
                    target = Path(str(target) + ".thinkdraw")
                target = target.resolve() / "root.md"
                if target.parent.exists() and target.resolve() != self.store.path.resolve():
                    raise ValueError("同名のフォルダーがあります。別の名前を指定してください。")
            else:
                if target.suffix.lower() != ".json":
                    target = Path(str(target) + ".json")
                target = target.resolve()
            if target.exists():
                answer = QMessageBox.question(
                    self, "同名の原稿があります", f"「{target.name}」を上書きしますか？",
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
                )
                if answer != QMessageBox.Yes:
                    return False
            if start_fresh:
                outline, store = self.session.save_as(self.outline, target)
                self._replace_document(outline, store)
            else:
                self.store = self.session.save_named(self.outline, target)
                self.dirty = False
                self.last_error = None
                self._capture_tab()
            self.bookmarks.relocated(previous_path, target)
            self.bookmarks.saved(target, saved_document)
            self.sync_controller.register_path(target, target.parent.name if canvas else target.name)
            self.notice = (target.parent.name if canvas else target.name) + " を保存しました"
            self.update_status()
            self.status.setToolTip(str(target))
            return True
        except SaveAsTransitionError as error:
            self.sync_controller.register_path(error.archived_path)
            QMessageBox.warning(self, "原稿は保存しました", "名前をつけた保存には成功しましたが、新しい原稿への切り替えに失敗しました。現在の原稿を表示したままにしています。\n\n保存先：" + str(error.archived_path) + "\n\n" + str(error))
            return False
        except (OSError, ValueError) as error:
            QMessageBox.critical(self, "名前をつけて保存できません", "現在の原稿はそのまま保持しています。保存先を確認して、もう一度お試しください。\n\n" + str(error))
            return False
        finally:
            if self.dirty:
                self.timer.start()

    def open_document(self):
        if not self._finish_input_for_file_action():
            return False
        filename, _ = QFileDialog.getOpenFileName(
            self, "原稿をタブで開く", str(self.session.directory),
            "原稿・テキスト・ThinkDraw (*.json *.txt root.md);;Pomera原稿 (*.json);;"
            "テキストを新規原稿に読み込む (*.txt);;ThinkDraw (root.md)")
        if not filename:
            if self.dirty:
                self.timer.start()
            return False
        return self.open_path(filename)

    def open_canvas_folder(self):
        if not self._finish_input_for_file_action():
            return False
        directory = QFileDialog.getExistingDirectory(self, "ThinkDrawフォルダーを開く", str(self.session.directory))
        if not directory:
            if self.dirty:
                self.timer.start()
            return False
        return self.open_path(directory)

    def open_path(self, path):
        if not self._finish_input_for_file_action() or (self.dirty and not self.save(show_error=True)):
            return False
        try:
            source = Path(path).expanduser()
            if source.suffix.lower() == ".txt" and source.is_file():
                try:
                    text = source.read_text(encoding="utf-8-sig")
                except UnicodeDecodeError as error:
                    raise ValueError("UTF-8のテキストファイルを指定してください。") from error
                return self.new_document(kind="plain", writing_mode=self.writing_mode, initial_text=text)
            self._capture_tab()
            index, outline, session = self.workspace.open_file(path)
            if index == len(self._tab_states):
                self._append_tab(outline, session)
            self._show_tab(index)
            return True
        except (OSError, ValueError) as error:
            QMessageBox.critical(self, "原稿を開けません", "現在の原稿はそのまま保持しています。\n\n" + str(error))
            return False
        finally:
            if self.dirty:
                self.timer.start()

    def save(self, show_error=False):
        controller = getattr(self, "sync_controller", None)
        if controller is not None and not controller.ensure_current_ready():
            if show_error:
                QMessageBox.warning(self, "受信した原稿を確認しています", "受信した原稿を読み直せるまで、上書き保存を保留しています。同期画面で再試行できます。")
            return False
        self.timer.stop()
        if self.view.composing:
            if show_error:
                QApplication.inputMethod().commit()
            else:
                self.timer.start()
                return False
            if self.view.composing:
                QMessageBox.information(self, "変換を確定してください", "入力中の変換を確定してから、もう一度保存してください。")
                self.timer.start()
                return False
        try:
            self.store.save(self.outline)
        except (OSError, ValueError) as error:
            previous_error = self.last_error
            self.last_error = error
            self.dirty = True
            if show_error or (not self.status.isVisible() and previous_error is None):
                QMessageBox.critical(self, "保存できません", "編集中の内容は保持しています。保存先の空き容量・アクセス権を確認して、再度保存してください。\n\n" + str(error))
            self.update_status()
            return False
        self.last_error = None
        self.dirty = False
        self.bookmarks.saved(self.store.path, self.outline)
        self.update_status()
        return True

    def _save_open_tabs(self):
        if not self._finish_input_for_file_action():
            return False
        if self.dirty and not self.save(show_error=True):
            return False
        self._capture_tab()
        for index, state in enumerate(self._tab_states):
            if state.dirty:
                try:
                    state.store.save(state.outline)
                    state.dirty = False
                except (OSError, ValueError) as error:
                    state.last_error = error
                    self._show_tab(index)
                    QMessageBox.critical(self, "保存できません", "編集中のタブを保持しています。\n\n" + str(error))
                    return False
        return True

    def closeEvent(self, event):
        if not self._save_open_tabs():
            event.ignore()
            return
        self.recent_tab_controller.finish()
        self._remember_recent_tab(self._tab_states[self._active_index])
        if self.relaunch_request is not None:
            try:
                self.workspace.active_index = self._active_index
                self.workspace.remember_current()
                self.settings.sync()
                if self.settings.status() != QSettings.NoError:
                    raise OSError("表示設定を保存できません。")
            except (OSError, ValueError) as error:
                QMessageBox.critical(self, "再起動を中止しました",
                    "原稿の再開情報を保存できません。\n\n" + str(error))
                event.ignore()
                return
            if self.prepare_relaunch is not None:
                try:
                    self.prepare_relaunch()
                except OSError as error:
                    QMessageBox.critical(self, "再起動を開始できません", str(error))
                    event.ignore()
                    return
        self.sync_controller.close()
        self.candidate_theme_controller.close()
        if self.wifi_controller is not None:
            self.wifi_controller.close()
        if self.lid_guard is not None:
            self.lid_guard.close()
        self.sleep_controller.close()
        self.brightness_controller.close()
        self.desktop_controller.close()
        self.pointer_controller.close()
        self.tab_peek.close()
        self.recent_tab_controller.close()
        self.settings.sync()
        self.workspace.close()
        self.battery_refresh_timer.stop()
        self.command_menu.close()
        self.menu_key.close()
        event.accept()

    def toggle_fullscreen(self):
        if self.isFullScreen():
            self.showMaximized() if getattr(self, "_windowed_maximized", False) else self.showNormal()
        else:
            self.showFullScreen()

    def help(self):
        if self.is_plain():
            cmd = "Command" if sys.platform == "darwin" else "Ctrl"
            QMessageBox.information(self, "通常原稿の操作",
                "Enter  改行　　Tab  タブ文字を挿入\n"
                "Shift＋矢印  範囲選択　　PageUp／PageDown  画面送り\n"
                "縦書きでは上下で文字移動、左右で列移動\n"
                "F4  縦書き／横書き　　F5  折り返し\n"
                f"{cmd}＋Z  元に戻す　　{cmd}＋Shift＋Z  やり直す\n"
                f"{cmd}＋S  保存　　{cmd}＋O  開く\n"
                f"{cmd}＋Shift＋S  名前をつけて保存し、空の通常原稿へ\n"
                "F3  タブ一覧　　F11  全画面\n"
                "メニューキー／Shift＋F10  操作メニュー")
            return
        if self.is_canvas():
            QMessageBox.information(self, "ThinkDrawキャンバスの操作",
                "配置中：\n矢印／Tab・Shift+Tab：項目を選ぶ\n"
                "Shift+矢印：項目を動かす　N：新しい項目\n"
                "Enter：編集／グループを開く　F2：名前を編集\n"
                "C → 相手を選ぶ → Enter：線をつなぐ／外す\n"
                "Space：複数選択　Ctrl / Command+G：グループ化\n"
                "Alt+↑：親グループ　Alt+Home：すべて\n"
                "Ctrl / Command+矢印：画面移動　＋／−：拡大縮小\n"
                "Shift+Enter：本文編集　Delete：削除\n\n"
                "文字の編集中：\nEnter：次の文字　Tab：線でつながった文字\n"
                "Shift+Enter：改行　Esc：配置操作に戻る\n\n"
                "Ctrl / Command+Z：元に戻す　Ctrl / Command+0：全体表示\n"
                "F3：原稿タブの表示／非表示　表示中は←→で切替、Enterで決定（Escでも閉じる）\n"
                "F11：執筆だけの全画面／通常表示\n"
                "メニューキー／Shift+F10：操作メニュー（矢印・Enter、Escで閉じる）\n"
                "マウスでも操作できます。右ドラッグで移動、左ドラッグで接続。\n"
                "ThinkDrawと同じMarkdownフォルダー形式で保存します。")
            return
        cmd = "Command" if sys.platform == "darwin" else "Ctrl"
        move = "Command+Shift" if sys.platform == "darwin" else "Alt+Shift"
        zoom = "Command" if sys.platform == "darwin" else "Alt"
        root_move = "Command+Option+←" if sys.platform == "darwin" else "Alt+Shift+←"
        vertical_keys = ("縦書き：Tab+←→で1項目ずつ移動し、右端・最上段で編集\n"
                         "Tab+Enter：右端の項目を1つ隠し、子項目を作る\n"
                         "最後の項目の左端で←：空の子項目を追加\n"
                         "末尾の空の子でさらに←：右端の項目を1つ隠す\n"
                         "選択中の空の末端の子項目で→：削除して親へ戻る\n"
                         "長文から別項目へ移動：表示・カーソルを先頭へ戻す\n"
                         "Shift+←→：画面単位で移動\n"
                         "↑↓：表示端で、見切れた本文だけ項目内スクロール\n"
                         "Tabを押しながら↑↓：項目の先頭／末尾へ\n"
                         f"{cmd}+Shift+←→：列方向の文字選択\n"
                         "Alt+↑↓：画面全体の上下移動\n\n") if self.writing_mode == "vertical" else (
                         "横書き：Tab+↑↓で1項目ずつ移動し、上端・左端で編集\n"
                         "Tab+Enter：最上段の項目を1つ隠し、子項目を作る\n"
                         "Shift+↑↓／PageUp・PageDown：画面単位で移動\n"
                         "←→：文字移動、見切れた本文だけ項目内スクロール\n"
                         "↑↓：折り返し行の移動、端から隣の項目へ\n"
                         "最後の項目の最下行で↓：空の子項目を追加\n"
                         "末尾の空の子でさらに↓：最上段の項目を1つ隠す\n"
                         "選択中の空の末端の子項目で↑：削除して親へ戻る\n"
                         "長文から別項目へ移動：表示・カーソルを先頭へ戻す\n"
                         "Tab+←→：項目の先頭／末尾へ\n"
                         "Shift+←→：文字選択（Shift+↑↓は画面送り）\n"
                         "Alt+←→：画面全体の左右移動\n\n")
        QMessageBox.information(self, "キーボードで使う", vertical_keys + f"Enter：同じ階層に項目を追加し、カーソル以降を移す\n文頭でBackspace：直前の項目の末尾へ結合する\nTab：一段下げる（同じ階層の一つ前の項目の子にする）\nShift+Tab：一段上げる\n{root_move}：最上位の階層へ移す\n{move}+↑↓：子孫ごと上下へ移動\n{cmd}+↑↓：編集対象を変えず画面全体を上下スクロール\nF6：選択項目の折りたたみ／展開\n{zoom}+. / ,：ズーム / 親へ戻る\nShift+Enter／編集 → ノートを編集（Escで本文へ）\n{cmd}+Enter：完了の切り替え\n{cmd}+Shift+Backspace：枝を削除\n{cmd}+Z / Shift+Z：元に戻す / やり直す\n{cmd}+S：保存（Newは名前を指定、以後は上書き）\n{cmd}+Shift+S：名前をつけて保存 → 空の原稿\nF5 / {cmd}+Shift+W：文章の折り返しを切り替え\n{cmd}+O：原稿をタブで開く\n{cmd}+N：新しいタブ　{cmd}+W：タブを閉じる\nF3：原稿タブの表示／非表示　表示中は←→で切替、Enterで決定（Escでも閉じる）\nAlt+Tab：最近使った順へ（Altを押したままTabで次、Altを離して確定）\nAlt+B：ブックマークを追加／解除　Ctrl+Alt+B：ブックマーク一覧\nCtrl+Tab：直前のタブと往復\nCtrl+Shift+Tab：並び順で1つ前のタブへ\nF4：縦書き／横書き切替　 F11：全画面\nメニューキー／Shift+F10：操作メニュー（矢印・Enter、Escで閉じる）\n\n丸い点：ズーム　三角：折りたたみ\n折り返しオン：横書きは右端、縦書きは下端で次の行・列へ。\n折り返しオフ：長い行はスクロールして読めます。\n\n日本語の変換中は、変換操作を優先します。")
