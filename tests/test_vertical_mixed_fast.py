"""Compare the mixed Japanese/ASCII fast path with Qt's grapheme layout."""
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtGui import QInputMethodEvent
from PyQt5.QtWidgets import QApplication

from pomera.plain_vertical import PlainVerticalEditor
from pomera.vertical import VerticalEditor, VerticalLayout, graphemes


class MixedVerticalLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_ascii_and_japanese_match_qt_across_wraps(self):
        font = self.app.font()
        cell = VerticalLayout("", font).cell_height
        for text in ("原稿ですk", "wあいうえお W.I\t本文、。123、…!?ー終",
                     "\n\t日本語\n\nXあいうえおかきくけこ.\n", " \t\tあア あ \t",
                     "日本語" + "".join(map(chr, range(32, 127))) + "かな"):
            for height in (None, 1, cell + 10, cell * 2 + 10, cell * 3 + 13, cell * 8 + 10):
                with self.subTest(text=text, height=height):
                    with patch("pomera.vertical.graphemes", wraps=graphemes) as segmentation:
                        actual = VerticalLayout(text, font, wrap_height=height)
                        segmentation.assert_not_called()
                        with patch("pomera.vertical._MIXED_CELL_TEXT") as check:
                            check.fullmatch.return_value = False
                            expected = VerticalLayout(text, font, wrap_height=height)
                        segmentation.assert_called_once_with(text)
                    self.assertEqual(actual._positions, expected._positions)
                    self.assertEqual(actual.glyphs, expected.glyphs)
                    self.assertEqual(actual.text_bounds, expected.text_bounds)
                    self.assertEqual((actual.width, actual.height), (expected.width, expected.height))
                    for pos in range(len(text) + 1):
                        self.assertEqual(actual.caret(pos), expected.caret(pos))
                        point = expected.caret(pos).center()
                        self.assertEqual(actual.position_at(point), expected.position_at(point))

    def test_combining_and_multi_unit_clusters_still_use_qt(self):
        for unit in ("か\u3099", "👩‍💻", "𠮟", "a\u0301", "1\ufe0f\u20e3", "\r\n", "ｶﾞ"):
            text = "原稿a" + unit + "後"
            with self.subTest(unit=unit), patch("pomera.vertical.graphemes", wraps=graphemes) as segment:
                layout = VerticalLayout(text, self.app.font(), wrap_height=90)
                segment.assert_called_once_with(text)
                self.assertEqual(list(layout.boundaries), [0] + [end for _, _, end in graphemes(text)])

    def test_ime_consonant_inside_long_text_skips_resegmentation(self):
        for cls in (VerticalEditor, PlainVerticalEditor):
            with self.subTest(editor=cls.__name__):
                editor = cls()
                self.addCleanup(editor.deleteLater)
                editor.wrap_height = 540
                text = "あいうえお" * 2000
                editor.setText(text)
                editor.setCursorPosition(5000)
                with patch("pomera.vertical.graphemes", wraps=graphemes) as segment:
                    for preedit in ("k", "か", "かなs", "仮名", ""):
                        self.app.sendEvent(editor, QInputMethodEvent(preedit, []))
                        self.assertEqual(editor._layout().text, text[:5000] + preedit + text[5000:])
                        self.assertEqual(editor.text(), text)
                    segment.assert_not_called()
