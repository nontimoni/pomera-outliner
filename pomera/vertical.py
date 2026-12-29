"""Editable top-to-bottom text with columns progressing from right to left.

Only presentation changes: stored text remains ordinary Unicode. Qt's native
text cursor provides clipboard and editing semantics; a QWidget paints vertical
graphemes and exposes its real caret to the platform input method. This is a
plain-text layout, not a complete Japanese publishing/kinsoku engine.
"""
import bisect
import math
import re
import time
import unicodedata
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache

from PyQt5.QtCore import Qt, QPoint, QRect, QRectF, QTextBoundaryFinder, QTimer, pyqtSignal
from PyQt5.QtGui import QColor, QFont, QFontMetricsF, QInputMethodEvent, QPainter, QPalette, QTextCharFormat, QTextCursor
from PyQt5.QtWidgets import QApplication, QPlainTextEdit, QWidget

from .ime import themed_preedit_event


def utf16_length(text):
    return len(text.encode("utf-16-le")) // 2


def utf16_slice(text, start, end=None):
    encoded = text.encode("utf-16-le")
    return encoded[start * 2:None if end is None else end * 2].decode("utf-16-le", errors="ignore")


def graphemes(text):
    """Yield (text, UTF-16 start, UTF-16 end), preserving combining/ZWJ units."""
    encoded = text.encode("utf-16-le")
    bmp_only = len(encoded) == len(text) * 2
    finder = QTextBoundaryFinder(QTextBoundaryFinder.Grapheme, text)
    start = 0
    end = finder.toNextBoundary()
    while end >= 0:
        cluster = text[start:end] if bmp_only else encoded[start * 2:end * 2].decode("utf-16-le")
        yield cluster, start, end
        start, end = end, finder.toNextBoundary()


_VERTICAL_FORMS = str.maketrans({
    "、": "︑", "。": "︒", "，": "︐", "：": "︓", "；": "︔",
    # U+FE15 / U+FE16 put their ink toward the right of the horizontal
    # advance box in CJK fonts. Our painter already arranges vertical cells,
    # so keep fullwidth ! and ? upright in their ordinary centered forms.
    "〔": "︹", "〕": "︺", "【": "︻", "】": "︼",
    "《": "︽", "》": "︾", "〈": "︿", "〉": "﹀", "「": "﹁", "」": "﹂",
    "『": "﹃", "』": "﹄", "（": "︵", "）": "︶", "［": "﹇", "］": "﹈",
    "｛": "︷", "｝": "︸", "…": "︙", "‥": "︰",
})
_SIDEWAYS = set("ーｰ‐‑–—―〜～")
_SMALL_KANA = set("ぁぃぅぇぉっゃゅょゎゕゖァィゥェォッャュョヮヵヶㇰㇱㇲㇳㇴㇵㇶㇷㇸㇹㇺㇻㇼㇽㇾㇿ")


@lru_cache(maxsize=4096)
def rotated_grapheme(text):
    if not text:
        return False
    char = text[0]
    if char in _SIDEWAYS:
        return True
    if 0x21 <= ord(char) <= 0x7e:
        return True
    return unicodedata.name(char, "").startswith(("LATIN ", "GREEK ", "CYRILLIC "))


@dataclass
class VerticalGlyph:
    text: str
    start: int
    end: int
    column: int
    row: float
    rect: QRectF


# Keep the fast paths restricted to standalone, single UTF-16 unit cells.
# Combining marks (including U+3099/309A), surrogates, variation selectors
# and CRLF still require Qt segmentation of the entire string.
_FULL_CELLS = (
    r"\u3000-\u3029\u3030-\u303f\u3041-\u3096\u309b-\u30ff"
    r"\u3400-\u4dbf\u4e00-\u9fff\uff01-\uff60…‥―—〜"
)
_CELL_TEXT = re.compile(r"[\n" + _FULL_CELLS + r"]*")
_MIXED_CELL_TEXT = re.compile(r"[\n" + _FULL_CELLS + r"]*[\t -~][\n\t -~" + _FULL_CELLS + r"]*")
_CELL_RUNS = re.compile(r"[" + _FULL_CELLS + r"]+|[\n\t -~]")


class _ColumnPositions:
    """Materialize Home/End targets only for the column being navigated."""

    def __init__(self, layout):
        self.layout = layout

    def __getitem__(self, column):
        layout = self.layout
        first = layout._column_starts[column]
        count = layout._caret_count(column)
        return list(zip(layout._column_offsets[column], layout.boundaries[first:first + count]))


class VerticalLayout:
    """Vertical graphemes, optionally flowing into columns at wrap_height."""

    def __init__(self, text, font, height=None, padding=4, *, wrap_height=None):
        self.text = text
        self.font = QFont(font)
        self.padding = max(0, int(padding))
        self.wrap_height = wrap_height
        metrics = QFontMetricsF(self.font)
        em = max(metrics.horizontalAdvance("あ"), metrics.height())
        self.cell_height = max(8, int(math.ceil(em * 1.08)))
        self.column_width = max(10, int(math.ceil(em * 1.45)))
        limit = max(self.cell_height, wrap_height - self.padding * 2 - 2) if wrap_height else None

        # Offsets include the bottom of the final glyph. On soft wraps the
        # caret at that boundary belongs to the first row of the next column.
        self._column_offsets = []
        if _CELL_TEXT.fullmatch(text):
            self._clusters = text
            self.boundaries = range(len(text) + 1)
            self._column_starts = []
            capacity = int(limit // self.cell_height) if limit else len(text) + 1
            start = 0
            for line in text.split("\n"):
                # A trailing or consecutive LF still owns a caret column.
                for index in range(0, max(1, len(line)), capacity):
                    length = min(len(line) - index, capacity)
                    self._column_starts.append(start + index)
                    self._column_offsets.append(range(0, (length + 1) * self.cell_height, self.cell_height))
                start += len(line) + 1
        else:
            self._layout_mixed(metrics, limit)

        self.columns = len(self._column_offsets)
        self.width = self.columns * self.column_width + self.padding * 2
        longest = max(offsets[-1] for offsets in self._column_offsets)
        self.height = int(math.ceil(max(self.cell_height, longest))) + self.padding * 2 + 2
        self._column_bounds = {}
        self.text_bounds = QRectF()
        for col, offsets in enumerate(self._column_offsets):
            if len(offsets) > 1:
                bounds = QRectF(self._column_x(col), self.padding, self.cell_height, offsets[-1])
                self._column_bounds[col] = bounds
                self.text_bounds = self.text_bounds.united(bounds)

    def _layout_mixed(self, metrics, limit):
        # A pending IME consonant, a space or a digit need not trigger
        # per-grapheme work for the Japanese text on either side.
        simple = not self.text.isascii() and _MIXED_CELL_TEXT.fullmatch(self.text)
        if simple:
            self._clusters = self.text
            self.boundaries = range(len(self.text) + 1)
            items = ((m.group(), m.start(), m.end()) for m in _CELL_RUNS.finditer(self.text))
        else:
            self._clusters = []
            self.boundaries = [0]
            items = graphemes(self.text)
        self._column_starts = [0]
        offsets = [0.0]
        advances = {}
        for cluster, start, end in items:
            if simple:
                index = start
                if end - start > 1:
                    # Only full-width cells are grouped. Keep fractional
                    # offsets from the preceding proportional ASCII glyph.
                    step = self.cell_height
                    while index < end:
                        base = offsets[-1]
                        count = end - index
                        if limit is not None:
                            count = min(count, max(0, int((limit - base) // step)))
                        if base:
                            offsets.extend(base + k * step for k in range(1, count + 1))
                        else:
                            offsets.extend(range(step, (count + 1) * step, step))
                        index += count
                        if index < end:
                            self._column_offsets.append(offsets)
                            self._column_starts.append(index)
                            offsets = [0.0]
                    continue
            else:
                index = len(self._clusters)
                self._clusters.append(cluster)
                self.boundaries.append(end)
            if cluster in ("\n", "\r", "\r\n", "\u2029"):
                self._column_offsets.append(offsets)
                self._column_starts.append(index + 1)
                offsets = [0.0]
                continue
            if cluster == "\t":
                advance = self.cell_height * 2
            elif cluster == " ":
                advance = self.cell_height / 2
            elif rotated_grapheme(cluster) and cluster[0] not in _SIDEWAYS:
                if cluster not in advances:
                    advances[cluster] = max(2.0, metrics.horizontalAdvance(cluster))
                advance = advances[cluster]
            else:
                advance = self.cell_height
            if limit is not None and offsets[-1] and offsets[-1] + advance > limit:
                self._column_offsets.append(offsets)
                self._column_starts.append(index)
                offsets = [0.0]
            offsets.append(offsets[-1] + advance)
        self._column_offsets.append(offsets)

    def _caret_count(self, column):
        if column + 1 == self.columns:
            return len(self._column_offsets[column])
        return self._column_starts[column + 1] - self._column_starts[column]

    @property
    def _column_positions(self):
        return _ColumnPositions(self)

    @property
    def _positions(self):
        return {position: (col, y) for col in range(self.columns)
                for y, position in self._column_positions[col]}

    @property
    def glyphs(self):
        return list(self.glyphs_in_rect(self.text_bounds))

    def _column_x(self, column):
        return self.width - self.padding - (column + 1) * self.column_width + (self.column_width - self.cell_height) / 2

    def position_location(self, position):
        index = max(0, bisect.bisect_right(self.boundaries, max(0, position)) - 1)
        column = bisect.bisect_right(self._column_starts, index) - 1
        return column, self._column_offsets[column][index - self._column_starts[column]]

    def caret(self, position):
        column, offset = self.position_location(position)
        return QRect(int(self._column_x(column)), int(self.padding + offset), self.cell_height, 2)

    def position_at(self, point):
        column = max(0, min(self.columns - 1, int((self.width - self.padding - point.x()) / self.column_width)))
        return self._nearest_position(column, point.y() - self.padding, 0)

    def _nearest_position(self, column, offset, fallback):
        if not 0 <= column < self.columns:
            return fallback
        offsets = self._column_offsets[column]
        count = self._caret_count(column)
        index = bisect.bisect_left(offsets, offset, 0, count)
        if index == count or (index and offset - offsets[index - 1] <= offsets[index] - offset):
            index -= 1
        return self.boundaries[self._column_starts[column] + index]

    def adjacent_column(self, position, delta):
        column, offset = self.position_location(position)
        target = column + delta
        return self._nearest_position(target, offset, position)

    def glyphs_in_rect(self, rect):
        """Allocate glyphs only for exposed columns and rows, never for the full text."""
        rect = QRectF(rect)
        if rect.isEmpty():
            return
        first = max(0, int(math.floor((self.width - self.padding - rect.right()) / self.column_width)) - 1)
        last = min(self.columns - 1, int(math.floor((self.width - self.padding - rect.left()) / self.column_width)) + 1)
        for column in range(first, last + 1):
            bounds = self._column_bounds.get(column)
            if bounds is None or not bounds.intersects(rect):
                continue
            offsets = self._column_offsets[column]
            start = max(0, bisect.bisect_right(offsets, rect.top() - self.padding) - 1)
            stop = min(len(offsets) - 1, bisect.bisect_left(offsets, rect.bottom() - self.padding))
            for row in range(start, stop):
                index = self._column_starts[column] + row
                offset = offsets[row]
                cell = QRectF(bounds.left(), self.padding + offset, self.cell_height, offsets[row + 1] - offset)
                yield VerticalGlyph(self._clusters[index], self.boundaries[index], self.boundaries[index + 1],
                                    column, offset / self.cell_height, cell)

    def overflow_directions(self, visible):
        """Hidden text, ignoring padding; vertical hints concern exposed columns."""
        visible = QRectF(visible)
        if visible.isEmpty() or self.text_bounds.isEmpty():
            return set()
        directions = set()
        if self.text_bounds.left() < visible.left():
            directions.add("left")
        if self.text_bounds.right() > visible.right():
            directions.add("right")
        first = max(0, int(math.floor((self.width - self.padding - visible.right()) / self.column_width)) - 1)
        last = min(self.columns - 1, int(math.floor((self.width - self.padding - visible.left()) / self.column_width)) + 1)
        for column in range(first, last + 1):
            bounds = self._column_bounds.get(column)
            if bounds is None or bounds.right() <= visible.left() or bounds.left() >= visible.right():
                continue
            if bounds.top() < visible.top():
                directions.add("up")
            if bounds.bottom() > visible.bottom():
                directions.add("down")
        return directions


def _draw_glyph(painter, glyph, font, color):
    painter.save()
    painter.setFont(font)
    painter.setPen(color)
    rect = QRectF(glyph.rect)
    text = glyph.text.translate(_VERTICAL_FORMS)
    if rotated_grapheme(glyph.text) and text == glyph.text:
        painter.translate(rect.center())
        painter.rotate(90)
        rotated = QRectF(-rect.height() / 2, -rect.width() / 2, rect.height(), rect.width())
        painter.drawText(rotated, Qt.AlignCenter | Qt.TextSingleLine, text)
    else:
        if text and text[0] in _SMALL_KANA:
            rect.translate(rect.width() * 0.12, -rect.height() * 0.12)
        painter.drawText(rect, Qt.AlignCenter | Qt.TextSingleLine, text)
    painter.restore()


def draw_vertical_text(painter, rect, text, font, color, layout=None, offset_y=0):
    """Paint plain text, aligned to rect's right edge; return its layout."""
    rect = QRectF(rect)
    layout = layout or VerticalLayout(text, font, rect.height())
    painter.save()
    painter.setClipRect(rect, Qt.IntersectClip)
    painter.translate(rect.right() - layout.width, rect.top() - offset_y)
    for glyph in layout.glyphs_in_rect(painter.clipBoundingRect()):
        _draw_glyph(painter, glyph, font, color)
    painter.restore()
    return layout


class _TextEngine(QPlainTextEdit):
    def process_key(self, event):
        super().keyPressEvent(event)

    def process_input_method(self, event):
        super().inputMethodEvent(event)


class VerticalEditor(QWidget):
    # Leave a steady, visible caret while reading. In particular, avoid
    # waking the GUI to lay out/paint the same text indefinitely.
    BLINK_SECONDS = 10
    textEdited = pyqtSignal(str)
    textChanged = pyqtSignal()
    cursorPositionChanged = pyqtSignal()
    layoutChanged = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_InputMethodEnabled, True)
        # paintEvent fills every exposed pixel. Do not also paint the outline
        # underneath this editor on each keystroke or caret blink.
        self.setAttribute(Qt.WA_OpaquePaintEvent, True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setCursor(Qt.IBeamCursor)
        self._engine = _TextEngine(self)
        self._engine.hide()
        self._engine.setUndoRedoEnabled(False)
        self._engine.setLineWrapMode(QPlainTextEdit.NoWrap)
        self._engine.document().setDocumentMargin(0)
        self._setting = False
        self._last_text = ""
        self._painted_tail = None
        self._processing_input_method = False
        self._native_preedit = False
        self._pending_cursor = False
        self._input_update_depth = 0
        self._input_update_pending = False
        self._placeholder = ""
        self.preedit = ""
        self.composing = False
        self._preedit_attributes = []
        self._preedit_cursor = 0
        self._preedit_cursor_visible = True
        self._preedit_cursor_color = None
        self._mouse_anchor = None
        self._column_goal = None
        self._moving_column = False
        self._cache = None
        self.wrap_height = None
        self._content_width = None
        self._content_offset = QPoint()
        self._blink_visible = True
        self._blink_until = 0
        self._blink = QTimer(self)
        self._blink.timeout.connect(self._blink_cursor)
        self._engine.textChanged.connect(self._text_changed)
        self._engine.cursorPositionChanged.connect(self._cursor_changed)
        self._engine.selectionChanged.connect(self.update)

    def _text_changed(self, *, preedit_only=False):
        if self._processing_input_method:
            return
        with self.input_update_batch():
            text = self._last_text if preedit_only else self.text()
            # QTextDocument can notify for preedit formatting alone. Only
            # committed changes belong in save/undo transactions.
            if text != self._last_text:
                self.reset_column_goal()
                self._last_text = text
                self.textChanged.emit()
                if not self._setting:
                    self.textEdited.emit(text)
            self.layoutChanged.emit()
            if self._pending_cursor:
                self._pending_cursor = False
                self.cursorPositionChanged.emit()
            self._update_after_input()
            self._update_input_method()

    def _update_after_input(self):
        # Columns are anchored on the right. At the end of a manuscript,
        # changing the preedit or appending/deleting a suffix leaves the
        # earlier columns untouched. Include a neighbour for wrap boundaries,
        # a combining character joining its base, and the previous caret.
        previous = self._painted_tail
        self._painted_tail = None
        cursor = self.textCursor()
        text = self._last_text
        if (previous and text and not self._setting and not cursor.hasSelection()
                and cursor.atEnd() and (text.startswith(previous) or previous.startswith(text))):
            layout = self._layout()
            end = min(cursor.position(), utf16_length(previous))
            before = layout.caret(max(0, end - 1)).translated(self._text_origin(layout))
            right = before.right() + layout.column_width
            if 0 < right < self.width():
                self.update(0, 0, right + 1, self.height())
                return
        self.update()

    def _cursor_changed(self):
        if not self._moving_column:
            self.reset_column_goal()
        self._restart_blink()
        if self._processing_input_method or self.text() != self._last_text:
            # Qt reports the new cursor before textChanged. Scrolling now uses
            # the previous document extent, then scrolls again after layout.
            self._pending_cursor = True
            return
        with self.input_update_batch():
            self.cursorPositionChanged.emit()
            self.update()
            self._update_input_method()

    @contextmanager
    def input_update_batch(self):
        """Expose one final caret after layout, clipping and scrolling agree."""
        self._input_update_depth += 1
        try:
            yield
        finally:
            self._input_update_depth -= 1
            if not self._input_update_depth and self._input_update_pending:
                self._input_update_pending = False
                self._update_input_method()

    def _update_input_method(self):
        if self.hasFocus():
            if self._input_update_depth:
                self._input_update_pending = True
                return
            QApplication.inputMethod().update(Qt.ImQueryInput)

    def _display_text(self):
        if not self.preedit:
            return self.text()
        position = self.cursorPosition()
        text = self.text()
        if position == self.document().characterCount() - 1:
            return text + self.preedit
        return utf16_slice(text, 0, position) + self.preedit + utf16_slice(text, position)

    def _layout(self, height=None):
        # Geometry, the IME and painting ask repeatedly during the same edit.
        # Check the revision first so they do not each copy the manuscript.
        font = self.font()
        key = (self.document().revision(), font.toString(), self.wrap_height, self.preedit,
               self.cursorPosition() if self.preedit else None)
        if self._cache is None or self._cache[0] != key:
            self._cache = (key, VerticalLayout(self._display_text(), font, wrap_height=self.wrap_height))
        return self._cache[1]

    def needed_width(self, height=None):
        return self._layout(height).width

    def needed_height(self):
        return self._layout().height

    def set_content_view(self, content_rect, viewport_rect, offset_y=0):
        """Show a clipped part of a field without allocating a content-sized widget."""
        visible = content_rect.intersected(viewport_rect)
        if visible.isEmpty():
            visible = QRect(0, 0, 0, 0)
        offset = content_rect.topLeft() - visible.topLeft() - QPoint(0, offset_y)
        if (self._content_width == content_rect.width() and self._content_offset == offset
                and self.geometry() == visible):
            return
        self._content_width = content_rect.width()
        self._content_offset = offset
        self.setGeometry(visible)
        self.update()
        self._update_input_method()

    def _text_origin(self, layout):
        width = self.width() if self._content_width is None else self._content_width
        return self._content_offset + QPoint(width - layout.width, 0)

    def _display_position(self, position):
        if self.preedit and position > self.cursorPosition():
            return position + utf16_length(self.preedit)
        return position

    def caret_rect(self):
        layout = self._layout()
        return self.content_caret_rect().translated(self._text_origin(layout))

    def content_caret_rect(self):
        """Caret in layout coordinates, independent of the widget's geometry."""
        layout = self._layout()
        position = self.cursorPosition() + (self._preedit_cursor if self.preedit else 0)
        return layout.caret(position)

    def text(self):
        return self._engine.toPlainText()

    def toPlainText(self):
        return self.text()

    def setText(self, text):
        self.reset_column_goal()
        self._painted_tail = None
        self._setting = True
        self._native_preedit = False
        self.preedit = ""
        self.composing = False
        self._cache = None
        try:
            self._engine.setPlainText(text)
        finally:
            self._setting = False
        self.update()

    def setPlainText(self, text):
        self.setText(text)

    def cursorPosition(self):
        return self._engine.textCursor().position()

    def setCursorPosition(self, position):
        cursor = self._engine.textCursor()
        cursor.setPosition(max(0, min(utf16_length(self.text()), int(position))))
        self.setTextCursor(cursor)

    def textCursor(self):
        return self._engine.textCursor()

    def setTextCursor(self, cursor):
        if not self._moving_column:
            self.reset_column_goal()
        self._engine.setTextCursor(cursor)

    def hasSelectedText(self):
        return self.textCursor().hasSelection()

    def selectedText(self):
        return self.textCursor().selectedText().replace("\u2029", "\n")

    def selectionStart(self):
        cursor = self.textCursor()
        return cursor.selectionStart() if cursor.hasSelection() else -1

    def setSelection(self, start, length):
        cursor = self.textCursor()
        limit = utf16_length(self.text())
        cursor.setPosition(max(0, min(limit, start)))
        cursor.setPosition(max(0, min(limit, start + length)), QTextCursor.KeepAnchor)
        self.setTextCursor(cursor)

    def insert(self, text):
        cursor = self.textCursor()
        cursor.insertText(text)
        self.setTextCursor(cursor)

    def insertPlainText(self, text):
        self.insert(text)

    def selectAll(self):
        self.reset_column_goal()
        self._engine.selectAll()

    def cut(self):
        self._engine.cut()

    def copy(self):
        self._engine.copy()

    def paste(self):
        self._engine.paste()

    def document(self):
        return self._engine.document()

    def setDocument(self, document):
        """Use an existing plain-text document, including its undo history."""
        self._painted_tail = None
        self._cache = None
        self.reset_column_goal()
        self._engine.setDocument(document)
        self._native_preedit = False
        self._last_text = self.text()

    def undo(self):
        self._engine.undo()

    def redo(self):
        self._engine.redo()

    def setUndoRedoEnabled(self, enabled):
        self._engine.setUndoRedoEnabled(enabled)

    def setPlaceholderText(self, text):
        self._placeholder = text
        self.update()

    def setFont(self, font):
        super().setFont(font)
        if hasattr(self, "_engine"):
            self.reset_column_goal()
            # The hidden editor supplies only editing and undo. Do not
            # search fallback fonts and shape a second, horizontal copy of
            # each paragraph there. The visible painter uses the real font.
            hidden = QFont(font)
            hidden.setStyleStrategy(font.styleStrategy() | QFont.NoFontMerging | QFont.PreferNoShaping)
            self._engine.setFont(hidden)
            self.document().setDefaultFont(hidden)
            self._cache = None
            self.layoutChanged.emit()
            self._update_input_method()

    def setTextMargins(self, *_):
        pass

    def setMaxLength(self, *_):
        pass

    def setFrame(self, *_):
        pass

    def setLineWrapMode(self, *_):
        pass

    def cursorPositionAt(self, point):
        layout = self._layout()
        local = point - self._text_origin(layout)
        position = layout.position_at(local)
        if self.preedit:
            anchor = self.cursorPosition()
            if position > anchor:
                position = max(anchor, position - utf16_length(self.preedit))
        return max(0, min(utf16_length(self.text()), position))

    def _move(self, position, keep_anchor=False):
        cursor = self.textCursor()
        cursor.setPosition(max(0, min(utf16_length(self.text()), position)),
                           QTextCursor.KeepAnchor if keep_anchor else QTextCursor.MoveAnchor)
        self.setTextCursor(cursor)

    def reset_column_goal(self):
        self._column_goal = None

    def move_column(self, direction, keep_anchor=False):
        """Keep the desired height when crossing shorter or empty columns."""
        layout = self._layout()
        position = self.cursorPosition()
        column, offset = layout.position_location(position)
        if self._column_goal is None or self._column_goal[0] is not layout:
            self._column_goal = (layout, offset)
        target = layout._nearest_position(column + direction, self._column_goal[1], position)
        self._moving_column = True
        try:
            self._move(target, keep_anchor)
        finally:
            self._moving_column = False
        return target != position

    def _grapheme_neighbor(self, direction):
        finder = QTextBoundaryFinder(QTextBoundaryFinder.Grapheme, self.text())
        finder.setPosition(self.cursorPosition())
        position = finder.toPreviousBoundary() if direction < 0 else finder.toNextBoundary()
        return self.cursorPosition() if position < 0 else position

    def keyPressEvent(self, event):
        if self.preedit:
            # The platform IME has already had the key. A leftover Return must
            # never turn its conversion confirmation into a document newline.
            event.accept()
            return
        mods = event.modifiers()
        simple = mods in (Qt.NoModifier, Qt.ShiftModifier)
        shift = bool(mods & Qt.ShiftModifier)
        key = event.key()
        if not self.preedit and simple and key in (Qt.Key_Up, Qt.Key_Down, Qt.Key_Left, Qt.Key_Right):
            if self.hasSelectedText() and not shift:
                cursor = self.textCursor()
                target = cursor.selectionStart() if key in (Qt.Key_Up, Qt.Key_Right) else cursor.selectionEnd()
                self._move(target)
            elif key in (Qt.Key_Up, Qt.Key_Down):
                self._move(self._grapheme_neighbor(-1 if key == Qt.Key_Up else 1), shift)
            else:
                self.move_column(1 if key == Qt.Key_Left else -1, shift)
            event.accept()
        elif not self.preedit and simple and key in (Qt.Key_Home, Qt.Key_End):
            layout = self._layout()
            column, _ = layout.position_location(self.cursorPosition())
            positions = [p for _, p in layout._column_positions[column]]
            self._move(min(positions) if key == Qt.Key_Home else max(positions), shift)
            event.accept()
        elif not self.preedit and mods == Qt.NoModifier and key in (Qt.Key_Backspace, Qt.Key_Delete):
            cursor = self.textCursor()
            if not cursor.hasSelection():
                cursor.setPosition(self._grapheme_neighbor(-1 if key == Qt.Key_Backspace else 1), QTextCursor.KeepAnchor)
            cursor.removeSelectedText()
            self.setTextCursor(cursor)
            event.accept()
        else:
            self._engine.process_key(event)

    def inputMethodEvent(self, event):
        self.reset_column_goal()
        original = event
        event = themed_preedit_event(event, self.palette())
        self.preedit = event.preeditString()
        self.composing = bool(self.preedit)
        self._preedit_attributes = event.attributes()
        self._preedit_cursor = utf16_length(self.preedit)
        self._preedit_cursor_visible = True
        self._preedit_cursor_color = None
        for attribute in self._preedit_attributes:
            if attribute.type == QInputMethodEvent.Cursor:
                self._preedit_cursor = max(0, min(utf16_length(self.preedit), attribute.start))
                self._preedit_cursor_visible = attribute.length != 0
                # Qt commonly supplies an invalid QVariant here. PyQt5's
                # conversion of that optional Cursor.value can segfault; the
                # surrounding text color is the documented default.
        self._restart_blink()
        # We paint the preedit ourselves. Sending each change of kana or
        # conversion candidate to the hidden horizontal editor also reshapes
        # the entire paragraph. Qt still owns all edits and selection changes.
        forward = (event.commitString() or event.replacementStart() or event.replacementLength()
                   or self.hasSelectedText() or self._native_preedit
                   or any(attr.type == QInputMethodEvent.Selection for attr in self._preedit_attributes))
        if forward:
            self._processing_input_method = True
            try:
                self._engine.process_input_method(event)
                self._native_preedit = bool(self.preedit)
            finally:
                self._processing_input_method = False
        # Commit/cursor/preedit notifications describe one atomic IME event.
        self._text_changed(preedit_only=not forward)
        original.accept()

    def inputMethodQuery(self, query):
        cursor = self.textCursor()
        if query == Qt.ImEnabled:
            return self.isEnabled()
        if query in (Qt.ImCursorRectangle, Qt.ImMicroFocus):
            return QRectF(self.caret_rect())
        if query == Qt.ImAnchorRectangle:
            layout = self._layout()
            return QRectF(layout.caret(self._display_position(cursor.anchor())).translated(self._text_origin(layout)))
        if query == Qt.ImFont:
            return self.font()
        if query in (Qt.ImCursorPosition, Qt.ImAbsolutePosition):
            return cursor.position()
        if query == Qt.ImAnchorPosition:
            return cursor.anchor()
        if query == Qt.ImSurroundingText:
            return self.text()
        if query == Qt.ImCurrentSelection:
            return self.selectedText()
        if query == Qt.ImTextBeforeCursor:
            return utf16_slice(self.text(), 0, cursor.position())
        if query == Qt.ImTextAfterCursor:
            return utf16_slice(self.text(), cursor.position())
        if query == Qt.ImHints:
            return self.inputMethodHints()
        if query == Qt.ImMaximumTextLength:
            return None
        return super().inputMethodQuery(query)

    def _preedit_format(self, start, end):
        result = None
        for attribute in self._preedit_attributes:
            if attribute.type == QInputMethodEvent.TextFormat and attribute.start < end and attribute.start + attribute.length > start:
                value = attribute.value
                if not isinstance(value, QTextCharFormat) and hasattr(value, "toCharFormat"):
                    value = value.toCharFormat()
                if isinstance(value, QTextCharFormat):
                    if result is None:
                        result = QTextCharFormat(value)
                    else:
                        result.merge(value)
        return result

    def paintEvent(self, event):
        painter = QPainter(self)
        visible = QRectF(event.rect()).intersected(QRectF(self.visibleRegion().boundingRect()))
        painter.setClipRect(visible)
        palette = self.palette()
        painter.fillRect(self.rect(), palette.color(QPalette.Base))
        self._painted_tail = None
        if self.document().isEmpty() and not self.preedit:
            draw_vertical_text(painter, self.rect(), self._placeholder, self.font(), palette.color(QPalette.PlaceholderText))
        else:
            layout = self._layout()
            painter.translate(self._text_origin(layout))
            cursor = self.textCursor()
            if cursor.atEnd() and not cursor.hasSelection():
                self._painted_tail = self._last_text
            selection_start = self._display_position(cursor.selectionStart())
            selection_end = self._display_position(cursor.selectionEnd())
            pre_start = cursor.position()
            pre_end = pre_start + utf16_length(self.preedit)
            font = self.font()
            foreground = palette.color(QPalette.Text)
            for glyph in layout.glyphs_in_rect(painter.clipBoundingRect()):
                color = foreground
                selected = selection_start < glyph.end and selection_end > glyph.start
                preedit = bool(self.preedit) and pre_start < glyph.end and pre_end > glyph.start
                fmt = self._preedit_format(glyph.start - pre_start, glyph.end - pre_start) if preedit else None
                if selected:
                    painter.fillRect(glyph.rect, palette.color(QPalette.Highlight))
                    color = palette.color(QPalette.HighlightedText)
                if fmt is not None:
                    if fmt.hasProperty(QTextCharFormat.BackgroundBrush):
                        painter.fillRect(glyph.rect, fmt.background())
                    if fmt.hasProperty(QTextCharFormat.ForegroundBrush):
                        color = fmt.foreground().color()
                _draw_glyph(painter, glyph, font, color)
                underline = preedit
                if fmt is not None and fmt.hasProperty(QTextCharFormat.TextUnderlineStyle):
                    underline = fmt.fontUnderline()
                if underline:
                    painter.setPen(color)
                    painter.drawLine(QPoint(int(glyph.rect.right()), int(glyph.rect.top())),
                                     QPoint(int(glyph.rect.right()), int(glyph.rect.bottom())))
            painter.resetTransform()
        if self.hasFocus() and self._blink_visible and (not self.preedit or self._preedit_cursor_visible):
            painter.fillRect(self.caret_rect(), self._preedit_cursor_color or palette.color(QPalette.Text))

    def mousePressEvent(self, event):
        if event.button() != Qt.LeftButton:
            super().mousePressEvent(event)
            return
        if self.preedit:
            QApplication.inputMethod().commit()
        self.setFocus(Qt.MouseFocusReason)
        target = self.cursorPositionAt(event.pos())
        self._move(target, bool(event.modifiers() & Qt.ShiftModifier))
        self._mouse_anchor = self.textCursor().anchor()
        event.accept()

    def mouseMoveEvent(self, event):
        if self._mouse_anchor is not None and event.buttons() & Qt.LeftButton:
            cursor = self.textCursor()
            cursor.setPosition(self._mouse_anchor)
            cursor.setPosition(self.cursorPositionAt(event.pos()), QTextCursor.KeepAnchor)
            self.setTextCursor(cursor)
            event.accept()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._mouse_anchor = None
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton:
            cursor = self.textCursor()
            cursor.setPosition(self.cursorPositionAt(event.pos()))
            cursor.select(QTextCursor.WordUnderCursor)
            self.setTextCursor(cursor)
            event.accept()

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self._restart_blink()
        self._update_input_method()
        self.update()

    def focusOutEvent(self, event):
        self._blink.stop()
        super().focusOutEvent(event)
        self.update()

    def _restart_blink(self):
        self._blink_visible = True
        flash = QApplication.cursorFlashTime()
        if flash <= 0 or not self.hasFocus() or (self.preedit and not self._preedit_cursor_visible):
            self._blink.stop()
            return
        self._blink_until = time.monotonic() + self.BLINK_SECONDS
        self._blink.start(max(200, flash // 2))

    def _blink_cursor(self):
        if time.monotonic() >= self._blink_until:
            self._blink.stop()
            if self._blink_visible:
                return
        self._blink_visible = not self._blink_visible
        self.update(self.caret_rect().adjusted(-1, -1, 1, 1))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_input_method()
        self.update()
