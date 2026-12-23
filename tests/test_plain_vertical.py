"""Continuous vertical text must behave like one layout, even across edits."""
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtCore import QPoint, QRectF, Qt
from PyQt5.QtGui import QInputMethodEvent
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication

from pomera.plain_vertical import PlainVerticalEditor
from pomera.vertical import VerticalLayout, graphemes, utf16_length


class PlainVerticalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.editor = PlainVerticalEditor()
        self.addCleanup(self.editor.deleteLater)

    def assert_layout(self):
        editor = self.editor
        actual = editor._layout()
        text = editor._display_text()
        expected = VerticalLayout(text, editor.font(), wrap_height=editor.wrap_height)
        self.assertEqual(actual.text, text)
        for name in ("width", "height", "columns", "column_width", "cell_height"):
            self.assertEqual(getattr(actual, name), getattr(expected, name), name)
        for pos in range(-1, utf16_length(text) + 2):
            self.assertEqual(actual.position_location(pos), expected.position_location(pos))
            self.assertEqual(actual.caret(pos), expected.caret(pos))
        for column in range(expected.columns):
            self.assertEqual(actual._column_positions[column], expected._column_positions[column])
            x = expected.width - column * expected.column_width - expected.column_width // 2
            for y in (-10, 0, 35, expected.height + 10):
                point = QPoint(x, y)
                self.assertEqual(actual.position_at(point), expected.position_at(point))
                self.assertEqual(actual._nearest_position(column, y, -1),
                                 expected._nearest_position(column, y, -1))
        for outside in (-1, expected.columns):
            self.assertEqual(actual._nearest_position(outside, 7, 11), 11)
        full = QRectF(0, 0, expected.width, expected.height)
        for rect in (full, QRectF(), QRectF(full.center().x() - 23, 17, 76, 53)):
            self.assertEqual(list(actual.glyphs_in_rect(rect)), list(expected.glyphs_in_rect(rect)))

    def test_empty_lines_graphemes_font_and_wrapping(self):
        for text in ("", "\n\n", "\n👩‍💻か\u3099。\n\nA B\tあいうえお\n👩‍💻か\u3099。\n"):
            self.editor.setText(text)
            for height in (None, 55, 133, None):
                with self.subTest(text=text, height=height):
                    self.editor.wrap_height = height
                    self.assert_layout()
        font = self.editor.font()
        font.setPointSize(29)
        self.editor.setFont(font)
        self.assert_layout()

    def test_ime_and_paragraph_split_join_rebase_later_columns(self):
        editor = self.editor
        editor.wrap_height = 80
        editor.setText("😀\n先頭末尾\n\n後ろ👩‍💻\n")
        editor.setCursorPosition(utf16_length("😀\n先頭"))
        self.assert_layout()
        for preedit in ("にほんご", "日本", ""):
            self.app.sendEvent(editor, QInputMethodEvent(preedit, []))
            self.assert_layout()
            self.assertEqual(editor.text(), "😀\n先頭末尾\n\n後ろ👩‍💻\n")
        event = QInputMethodEvent()
        event.setCommitString("日本")
        self.app.sendEvent(editor, event)
        self.assert_layout()
        editor.insert("\n")
        self.assert_layout()
        QTest.keyClick(editor, Qt.Key_Backspace)
        self.assert_layout()
        self.assertEqual(editor.text(), "😀\n先頭日本末尾\n\n後ろ👩‍💻\n")
        editor.wrap_height = None
        QTest.keyClick(editor, Qt.Key_Home)
        QTest.keyClick(editor, Qt.Key_End, Qt.ShiftModifier)
        self.assertEqual(editor.selectedText(), "先頭日本末尾")

    def test_one_edit_measures_one_paragraph_and_paint_visits_only_visible_text(self):
        editor = self.editor
        lines = [f"段落{i}😀あいうえお" for i in range(1000)]
        editor.setText("\n".join(lines))
        initial = editor._layout()
        editor.setCursorPosition(utf16_length("\n".join(lines[:500]) + "\n"))
        self.assertIs(editor._layout(), initial)
        with patch("pomera.vertical.graphemes", wraps=graphemes) as measure:
            editor.insert("新")
            layout = editor._layout()
            measure.assert_called_once_with("新" + lines[500])
        rect = QRectF(layout.caret(editor.cursorPosition() - 1))
        with patch.object(VerticalLayout, "glyphs_in_rect", autospec=True,
                          side_effect=VerticalLayout.glyphs_in_rect) as paint:
            self.assertEqual([g.text for g in layout.glyphs_in_rect(rect)], ["新"])
            self.assertEqual(paint.call_count, 1)


if __name__ == "__main__":
    unittest.main()
