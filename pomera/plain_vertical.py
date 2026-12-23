"""Paragraph-local vertical layout for a continuous plain-text manuscript."""
from bisect import bisect_right

from PyQt5.QtCore import QRectF

from .vertical import VerticalEditor, VerticalGlyph, VerticalLayout


class _ColumnPositions:
    """Translate just the column requested by VerticalEditor's Home/End."""

    def __init__(self, layout):
        self.layout = layout

    def __getitem__(self, column):
        layout = self.layout
        index = bisect_right(layout._first_columns, column) - 1
        local = column - layout._first_columns[index]
        positions = layout._parts[index]._column_positions[local]
        return [(y, layout._starts[index] + pos) for y, pos in positions]


class _ManuscriptLayout(VerticalLayout):
    """Keep paragraph geometry local so an edit can move all following columns."""

    def __init__(self, text, font, wrap_height, previous):
        self.text = text
        self.font = font
        self.wrap_height = wrap_height
        self.by_text = {}
        self._parts = []
        self._starts = []
        self._first_columns = []
        start = self.columns = self.height = 0
        # Qt normalizes paragraph breaks to LF. Keep leading, trailing and
        # consecutive empty paragraphs, each of which has its own caret.
        for line in text.split("\n"):
            part = self.by_text.get(line) or previous.get(line)
            if part is None:
                part = VerticalLayout(line, font, wrap_height=wrap_height)
            self.by_text[part.text] = part
            self._parts.append(part)
            self._starts.append(start)
            self._first_columns.append(self.columns)
            start += part.boundaries[-1] + 1  # UTF-16 units plus the LF
            self.columns += part.columns
            self.height = max(self.height, part.height)

        first = self._parts[0]
        self.padding = first.padding
        self.column_width = first.column_width
        self.cell_height = first.cell_height
        self.width = self.columns * self.column_width + 2 * self.padding

    @property
    def _column_positions(self):
        return _ColumnPositions(self)

    def position_location(self, position):
        index = max(0, bisect_right(self._starts, position) - 1)
        column, y = self._parts[index].position_location(position - self._starts[index])
        return self._first_columns[index] + column, y

    def _nearest_position(self, column, offset, fallback):
        if not 0 <= column < self.columns:
            return fallback
        index = bisect_right(self._first_columns, column) - 1
        local = column - self._first_columns[index]
        return self._starts[index] + self._parts[index]._nearest_position(local, offset, 0)

    def _paragraph_at_x(self, x):
        column = (self.width - self.padding - x) / self.column_width
        return max(0, bisect_right(self._first_columns, column) - 1)

    def glyphs_in_rect(self, rect):
        rect = QRectF(rect)
        if rect.isEmpty():
            return
        first = self._paragraph_at_x(rect.right())
        last = self._paragraph_at_x(rect.left())
        for index in range(first, last + 1):
            part = self._parts[index]
            column = self._first_columns[index]
            start = self._starts[index]
            dx = self.width - column * self.column_width - part.width
            for glyph in part.glyphs_in_rect(rect.translated(-dx, 0)):
                yield VerticalGlyph(glyph.text, start + glyph.start, start + glyph.end,
                                    column + glyph.column, glyph.row, glyph.rect.translated(dx, 0))


class PlainVerticalEditor(VerticalEditor):
    def _layout(self, height=None):
        font = self.font()
        key = (font, self.wrap_height, self.document().revision(), self.preedit,
               self.cursorPosition() if self.preedit else None)
        if self._cache is None or self._cache[0] != key:
            # Only retain paragraphs still in this manuscript, with matching
            # metrics. Ordinary cursor moves need no copy of the document.
            previous = {}
            if self._cache is not None and self._cache[0][:2] == key[:2]:
                previous = self._cache[1].by_text
            layout = _ManuscriptLayout(self._display_text(), font, self.wrap_height, previous)
            self._cache = (key, layout)
        return self._cache[1]
