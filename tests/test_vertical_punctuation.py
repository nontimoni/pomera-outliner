"""Raster regressions for punctuation placement in the shared vertical painter."""
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt5.QtCore import QRectF, Qt
    from PyQt5.QtGui import QColor, QFont, QFontDatabase, QImage, QPainter
    from PyQt5.QtWidgets import QApplication
    from pomera.vertical import VerticalEditor, VerticalLayout, draw_vertical_text
    QT_AVAILABLE = True
except ImportError:
    QT_AVAILABLE = False


@unittest.skipUnless(QT_AVAILABLE, "PyQt5 is required for vertical tests")
class VerticalPunctuationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def fonts(self):
        families = {self.app.font().family()}
        installed = set(QFontDatabase().families())
        families.update(installed.intersection({"Noto Sans CJK JP", "Noto Serif CJK JP",
                                               "Hiragino Sans", "Hiragino Mincho ProN"}))
        for family in sorted(families):
            for size in (8, 14, 24, 72):
                for bold in (False, True):
                    font = QFont(family, size)
                    font.setBold(bold)
                    yield font

    def render(self, text, font):
        layout = VerticalLayout(text, font)
        image = QImage(layout.width, layout.height, QImage.Format_ARGB32)
        image.fill(Qt.white)
        painter = QPainter(image)
        draw_vertical_text(painter, QRectF(image.rect()), text, font, QColor(Qt.black), layout)
        painter.end()
        return image, layout

    def test_fullwidth_marks_are_centered_on_the_column(self):
        for font in self.fonts():
            for mark in "！？":
                with self.subTest(font=font.toString(), mark=mark):
                    image, layout = self.render(mark, font)
                    pixels = [(x, y) for x in range(image.width()) for y in range(image.height())
                              if image.pixelColor(x, y).lightness() < 128]
                    self.assertTrue(pixels)
                    left = min(x for x, _ in pixels)
                    right = max(x for x, _ in pixels)
                    # Pixel centers are at x + 0.5. Allow raster hinting, but
                    # not the quarter-em right offset of U+FE15 / U+FE16.
                    center = (left + right + 1) / 2
                    self.assertAlmostEqual(center, layout.glyphs[0].rect.center().x(), delta=1.5)

    def test_fullwidth_marks_use_upright_regular_glyphs(self):
        for mark in "！？":
            font = QFont(self.app.font())
            font.setPointSize(24)
            actual, layout = self.render(mark, font)
            expected = QImage(actual.size(), actual.format())
            expected.fill(Qt.white)
            painter = QPainter(expected)
            painter.setFont(font)
            painter.setPen(Qt.black)
            painter.drawText(layout.glyphs[0].rect, Qt.AlignCenter | Qt.TextSingleLine, mark)
            painter.end()
            self.assertEqual(actual, expected)

    def test_text_cells_caret_and_selection_are_preserved(self):
        editor = VerticalEditor()
        self.addCleanup(editor.deleteLater)
        text = "あ！？!?,。か\u3099"
        editor.setText(text)
        editor.setSelection(1, 2)
        before = (editor.text(), editor.cursorPosition(), editor.selectedText())
        editor.grab()
        self.assertEqual((editor.text(), editor.cursorPosition(), editor.selectedText()), before)
        reference = VerticalLayout("あいう", editor.font())
        marks = VerticalLayout("あ！？", editor.font())
        self.assertEqual([g.rect for g in marks.glyphs], [g.rect for g in reference.glyphs])
        self.assertEqual([marks.caret(i) for i in range(4)], [reference.caret(i) for i in range(4)])

    def test_ascii_marks_still_rotate_and_japanese_stop_stays_upper_right(self):
        font = QFont(self.app.font())
        font.setPointSize(24)
        for mark in "!?":
            image, layout = self.render(mark, font)
            pixels = [(x, y) for x in range(image.width()) for y in range(image.height())
                      if image.pixelColor(x, y).lightness() < 128]
            width = max(x for x, _ in pixels) - min(x for x, _ in pixels)
            height = max(y for _, y in pixels) - min(y for _, y in pixels)
            self.assertGreater(width, height)
        image, layout = self.render("。", font)
        pixels = [(x, y) for x in range(image.width()) for y in range(image.height())
                  if image.pixelColor(x, y).lightness() < 128]
        cx = (min(x for x, _ in pixels) + max(x for x, _ in pixels) + 1) / 2
        cy = (min(y for _, y in pixels) + max(y for _, y in pixels) + 1) / 2
        self.assertGreater(cx, layout.glyphs[0].rect.center().x())
        self.assertLess(cy, layout.glyphs[0].rect.center().y())


if __name__ == "__main__":
    unittest.main()
