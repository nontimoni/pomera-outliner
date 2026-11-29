"""Real editor rendering of the foreground/background sent by IBus Mozc."""
import os
from pathlib import Path
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5.QtCore import QEvent
from PyQt5.QtGui import QColor, QFont, QInputMethodEvent, QPalette, QTextCharFormat, QTextFormat
from PyQt5.QtWidgets import QApplication

from pomera.app import MainWindow
from pomera.model import Outline
from pomera.storage import AtomicStore
from pomera.ime import themed_preedit_event


class PreeditColorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_mozc_conversion_uses_editor_colors_in_every_editor(self):
        for mode, wrap in (("vertical", False), ("horizontal", False), ("horizontal", True)):
            for theme in ("black", "dark", "green"):
                with self.subTest(mode=mode, wrap=wrap, theme=theme), tempfile.TemporaryDirectory() as directory:
                    outline = Outline()
                    outline.appearance = {"font_size": 16, "writing_mode": mode, "wrap_lines": wrap}
                    outline.set_text(outline.selected_id, "AB")
                    outline.set_note(outline.selected_id, "CD")
                    window = MainWindow(outline, AtomicStore(Path(directory) / "outline.json"))
                    window.set_theme(theme)
                    window.show()
                    self.app.processEvents()
                    try:
                        for field in ("text", "note"):
                            view = window.view
                            view.begin_edit(outline.selected_id, field)
                            editor = view.title_edit if field == "text" else view.note_edit
                            before = getattr(outline.nodes[outline.selected_id], field)
                            selected = QTextCharFormat()
                            selected.setFontUnderline(True)
                            selected.setForeground(editor.palette().brush(QPalette.HighlightedText))
                            selected.setBackground(editor.palette().brush(QPalette.Highlight))

                            def render(fmt):
                                attrs = [QInputMethodEvent.Attribute(QInputMethodEvent.TextFormat, 0, 2, QTextFormat(fmt)),
                                         QInputMethodEvent.Attribute(QInputMethodEvent.Cursor, 1, 0, None)]
                                self.app.sendEvent(editor, QInputMethodEvent("MW", attrs))
                                self.app.processEvents()
                                return editor.grab().toImage()

                            expected = render(selected)
                            # A comparison of two empty images would not test
                            # composition at all. Check that it was painted.
                            selection_color = editor.palette().color(QPalette.Highlight).rgb()
                            self.assertTrue(any(expected.pixel(x, y) == selection_color
                                                for y in range(expected.height())
                                                for x in range(expected.width())))
                            mozc = QTextCharFormat(selected)
                            mozc.setForeground(QColor("#000000"))
                            mozc.setBackground(QColor("#d1eaff"))
                            actual = render(mozc)
                            self.assertEqual(actual, expected, (mode, wrap, theme, field))
                            plain = QTextCharFormat()
                            plain.setForeground(editor.palette().brush(QPalette.Text))
                            expected_plain = render(plain)
                            plain.setForeground(QColor("black"))
                            self.assertEqual(render(plain), expected_plain)
                            self.assertEqual(getattr(outline.nodes[outline.selected_id], field), before)
                            committed = QInputMethodEvent()
                            committed.setCommitString("MW")
                            self.app.sendEvent(editor, committed)
                            self.assertEqual(getattr(outline.nodes[outline.selected_id], field), before + "MW")
                    finally:
                        for editor in (window.view.title_edit, window.view.note_edit):
                            self.app.sendEvent(editor, QInputMethodEvent())
                        window.close()
                        window.deleteLater()
                        self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    def test_palette_mapping_preserves_ime_ranges_cursor_and_replacement(self):
        palette = QPalette()
        palette.setColor(QPalette.Text, QColor("white"))
        palette.setColor(QPalette.Highlight, QColor("#484848"))
        palette.setColor(QPalette.HighlightedText, QColor("white"))
        fmt = QTextCharFormat()
        fmt.setForeground(QColor("black"))
        fmt.setUnderlineColor(QColor("black"))
        fmt.setUnderlineStyle(QTextCharFormat.DashUnderline)
        fmt.setFontWeight(QFont.Bold)
        attributes = [QInputMethodEvent.Attribute(QInputMethodEvent.TextFormat, 2, 1, QTextFormat(fmt)),
                      QInputMethodEvent.Attribute(QInputMethodEvent.Cursor, 2, 0, None),
                      QInputMethodEvent.Attribute(QInputMethodEvent.Selection, 1, 2, None)]
        event = QInputMethodEvent("😀文", attributes)
        event.setCommitString("確定", -2, 2)
        result = themed_preedit_event(event, palette)
        self.assertEqual(result.preeditString(), "😀文")
        self.assertEqual((result.commitString(), result.replacementStart(), result.replacementLength()),
                         ("確定", -2, 2))
        self.assertEqual([(a.type, a.start, a.length) for a in result.attributes()],
                         [(a.type, a.start, a.length) for a in attributes])
        converted = result.attributes()[0].value.toCharFormat()
        self.assertEqual(converted.foreground().color(), QColor("white"))
        self.assertFalse(converted.hasProperty(QTextCharFormat.BackgroundBrush))
        self.assertEqual(converted.underlineColor(), QColor("white"))
        self.assertEqual(converted.underlineStyle(), QTextCharFormat.DashUnderline)
        self.assertEqual(converted.fontWeight(), QFont.Bold)
        self.assertEqual(event.attributes()[0].value.toCharFormat().foreground().color(), QColor("black"))


if __name__ == "__main__":
    unittest.main()
