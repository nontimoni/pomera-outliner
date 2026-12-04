"""Global vertical panning reveals long text in ordinary shallow outlines."""
import copy
import math
import os
from pathlib import Path
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5.QtCore import QEvent, QPoint, QRect, Qt
from PyQt5.QtGui import QInputMethodEvent, QTextCursor
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication

from pomera.app import MainWindow
from pomera.model import Outline
from pomera.storage import AtomicStore


class VerticalGlobalScrollTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.outline = Outline()
        self.first = self.outline.selected_id
        self.outline.set_text(self.first, "あ😀いうえお" + "本文" * 50)
        self.outline.set_note(self.first, "か😀きくけこ" + "補足" * 60)
        self.child = self.outline.add_after(self.first, "子項目" * 45)
        self.outline.indent(self.child)
        self.outline.set_note(self.child, "子の補足" * 36)
        self.sibling = self.outline.add_after(self.first, "隣の文章" * 35)
        self.outline.set_note(self.sibling, "隣の補足" * 35)
        self.outline.selected_id = self.first
        self.outline.appearance = {"font_size": 16, "writing_mode": "vertical", "wrap_lines": False}
        self.window = MainWindow(self.outline, AtomicStore(Path(self.temp.name) / "outline.json"))
        self.window.theme = "black"
        self.window.apply_theme()
        self.window.resize(800, 440)
        self.window.show()
        self.window.activateWindow()
        self.view.begin_edit(self.first, cursor=0)
        self.app.processEvents()
        self.stop_blink()

    @property
    def view(self):
        return self.window.view

    def editor(self):
        return self.view.title_edit if self.view.edit_field == "text" else self.view.note_edit

    def stop_blink(self):
        for editor in (self.view.title_edit, self.view.note_edit):
            editor._blink.stop()
            editor._blink_visible = True

    def tearDown(self):
        for editor in (self.view.title_edit, self.view.note_edit):
            self.app.sendEvent(editor, QInputMethodEvent())
        self.window.timer.stop()
        self.window.dirty = False
        self.window.close()
        self.window.deleteLater()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)
        self.temp.cleanup()

    def key(self, key, modifiers=Qt.NoModifier):
        QTest.keyClick(self.editor(), key, modifiers)
        self.app.processEvents()

    def image(self):
        image = self.window.screen().grabWindow(self.window.winId()).toImage()
        self.assertFalse(image.isNull())
        return image

    def text_pixels(self, image, rectangle):
        origin = self.view.viewport().mapTo(self.window, QPoint(0, 0))
        rectangle = rectangle.intersected(self.view.viewport().rect()).translated(origin)
        return sum(image.pixelColor(x, y).name() == "#ffffff"
                   for y in range(rectangle.top(), rectangle.bottom() + 1)
                   for x in range(rectangle.left(), rectangle.right() + 1))

    def field_origins(self):
        return {(node_id, field): (frame.left(), frame.top() - self.view.item_scroll(node_id, field))
                for row, (node_id, _) in enumerate(self.view.rows)
                for field, frame in zip(("text", "note"), self.view.field_rects(row))}

    def item_offsets(self):
        return {(node_id, field): self.view.item_scroll(node_id, field)
                for node_id, _ in self.view.rows for field in ("text", "note")}

    def editing_state(self):
        cursor = self.editor().textCursor()
        return (self.view.edit_id, self.view.edit_field, cursor.position(), cursor.anchor(), cursor.selectedText())

    def test_shallow_columns_reveal_continuation_after_more_than_a_viewport_of_global_pan(self):
        for field in ("text", "note"):
            with self.subTest(field=field):
                self.view.begin_edit(self.first, field, cursor=0)
                self.stop_blink()
                cursor = self.editor().textCursor()
                cursor.setPosition(5)
                cursor.setPosition(1, QTextCursor.KeepAnchor)
                self.editor().setTextCursor(cursor)
                self.app.processEvents()
                bar = self.view.verticalScrollBar()
                self.assertEqual(bar.value(), 0)
                self.assertEqual(max(depth for _, depth in self.view.rows), 1)
                step = bar.singleStep()
                presses = math.ceil(self.view.viewport().height() / step) + 3
                distance = presses * step
                self.assertGreater(bar.maximum(), distance)
                origins, offsets = self.field_origins(), self.item_offsets()
                editing, document = self.editing_state(), self.outline.to_dict()
                history = copy.deepcopy((self.outline._undo, self.outline._redo))
                before_image = self.image()
                for unused in range(presses):
                    self.key(Qt.Key_Down, Qt.ControlModifier)
                self.assertEqual(bar.value(), distance)
                self.assertEqual(self.field_origins(), {key: (x, y - distance) for key, (x, y) in origins.items()})
                self.assertEqual(self.item_offsets(), offsets)
                self.assertEqual(self.editing_state(), editing)
                self.assertEqual(self.outline.to_dict(), document)
                self.assertEqual((self.outline._undo, self.outline._redo), history)
                partial = self.image()
                self.assertNotEqual(partial, before_image)
                # Every title/note column must reveal text below its former
                # fixed frame, not leave the viewport empty after panning.
                for row, (node_id, _) in enumerate(self.view.rows):
                    for field_name, frame in zip(("text", "note"), self.view.field_rects(row)):
                        band = QRect(frame.left() + 2, self.view.viewport().height() - 110,
                                     max(1, frame.width() - 4), 70)
                        self.assertGreater(self.text_pixels(partial, band), 5, (node_id, field_name, band))
                self.view.viewport().update()
                self.view.title_edit.update()
                self.view.note_edit.update()
                self.app.processEvents()
                self.assertEqual(self.image(), partial)
                for unused in range(presses):
                    self.key(Qt.Key_Up, Qt.ControlModifier)
                self.assertEqual(bar.value(), 0)
                self.assertEqual(self.field_origins(), origins)
                self.assertEqual(self.editing_state(), editing)
                self.assertEqual(self.image(), before_image)

    def test_global_range_ends_at_actual_text_and_cannot_scroll_into_blank_page(self):
        bar = self.view.verticalScrollBar()
        bottom = max(48 + self.view.display_depth(depth) * self.view.indent
                     + max(0, layout.height - self.view.item_scroll(node_id, field))
                     for node_id, depth in self.view.rows
                     for field, layout in (("text", self.view.title_layouts[node_id]),
                                           ("note", self.view.note_layouts[node_id])))
        self.assertEqual(bar.maximum(), max(0, bottom + 24 - self.view.viewport().height()))
        # Use keys to reach the natural maximum; never fabricate a range.
        for unused in range(math.ceil(bar.maximum() / bar.singleStep())):
            self.key(Qt.Key_Down, Qt.ControlModifier)
        maximum = bar.maximum()
        self.assertEqual(bar.value(), maximum)
        image = self.image()
        band = QRect(20, self.view.viewport().height() - 80, self.view.viewport().width() - 40, 60)
        self.assertGreater(self.text_pixels(image, band), 5)
        self.key(Qt.Key_Down, Qt.ControlModifier)
        self.assertEqual(bar.value(), maximum)
        self.assertEqual(self.image(), image)

    def test_short_and_wrapped_shallow_content_has_no_artificial_vertical_overflow(self):
        for node in self.outline.nodes.values():
            node.text, node.note = "短文", "補足"
        self.view.rebuild(self.first, cursor=0)
        self.app.processEvents()
        self.assertEqual(self.view.verticalScrollBar().maximum(), 0)
        self.key(Qt.Key_Down, Qt.ControlModifier)
        self.assertEqual(self.view.verticalScrollBar().value(), 0)
        for node in self.outline.nodes.values():
            node.text, node.note = "長い文章" * 60, "長い補足" * 60
        self.window.set_wrap_lines(True)
        self.view.rebuild(self.first, cursor=0)
        self.app.processEvents()
        self.assertGreater(self.view.horizontalScrollBar().maximum(), 0)
        self.assertEqual(self.view.verticalScrollBar().maximum(), 0)
        self.key(Qt.Key_Down, Qt.ControlModifier)
        self.assertEqual(self.view.verticalScrollBar().value(), 0)

    def test_plain_arrow_after_return_to_top_still_scrolls_only_the_active_field(self):
        for field in ("text", "note"):
            with self.subTest(field=field):
                self.view.begin_edit(self.first, field, cursor=0)
                self.stop_blink()
                for unused in range(4):
                    self.key(Qt.Key_Down, Qt.ControlModifier)
                for unused in range(4):
                    self.key(Qt.Key_Up, Qt.ControlModifier)
                self.assertEqual(self.view.verticalScrollBar().value(), 0)
                editor = self.editor()
                layout = editor._layout()
                origin = editor._text_origin(layout)
                last_visible = max(position for position in layout.boundaries
                                   if editor.rect().contains(layout.caret(position).translated(origin)))
                editor.setCursorPosition(last_visible)
                target = editor._grapheme_neighbor(1)
                before = self.item_offsets()
                other_frames = [self.view.field_rects(row) for row in range(1, len(self.view.rows))]
                self.key(Qt.Key_Down)
                self.assertEqual(editor.cursorPosition(), target)
                self.assertGreater(self.view.item_scroll(self.first, field), before[self.first, field])
                self.assertEqual(self.view.verticalScrollBar().value(), 0)
                self.assertEqual([self.view.field_rects(row) for row in range(1, len(self.view.rows))], other_frames)
                after = self.item_offsets()
                after.pop((self.first, field))
                before.pop((self.first, field))
                self.assertEqual(after, before)


if __name__ == "__main__":
    unittest.main()
