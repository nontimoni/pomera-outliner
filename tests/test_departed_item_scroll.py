"""Leaving a long item resets its display and next editing position."""
import copy
from contextlib import contextmanager
import itertools
import os
from pathlib import Path
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5.QtCore import QEvent, QPoint, Qt
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication

from pomera.app import MainWindow
from pomera.model import Node, Outline
from pomera.storage import AtomicStore


class DepartedItemScrollTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    @contextmanager
    def fixture(self, mode):
        outline = Outline()
        outline.nodes = {"long": Node("long", "あ😀か\u3099" * 100, note="補足😀" * 100),
                         "next": Node("next", "隣の項目")}
        outline.roots = ["long", "next"]
        outline.selected_id = "long"
        outline.appearance = {"writing_mode": mode, "wrap_lines": False, "font_size": 16}
        with tempfile.TemporaryDirectory() as directory:
            window = MainWindow(outline, AtomicStore(Path(directory) / "outline.json"))
            window.resize(800, 440)
            window.show()
            window.activateWindow()
            self.app.processEvents()
            window.sleep_controller.timer.stop()
            flash = self.app.cursorFlashTime()
            self.app.setCursorFlashTime(0)
            try:
                yield window
            finally:
                self.app.setCursorFlashTime(flash)
                window.timer.stop()
                window.dirty = False
                window.close()
                window.deleteLater()
                self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    def scroll_fields(self, window):
        view = window.view
        positions = {}
        for field in ("text", "note"):
            view.begin_edit("long", field, cursor=200)
            self.app.processEvents()
            self.assertGreater(view.item_scroll("long", field), 0)
            editor = view.title_edit if field == "text" else view.note_edit
            positions[field] = editor.cursorPosition()
        return positions

    def test_departure_resets_both_fields_and_carets_without_changing_text_or_history(self):
        for mode in ("vertical", "horizontal"):
            with self.subTest(mode=mode), self.fixture(mode) as window:
                view = window.view
                self.scroll_fields(window)
                before = copy.deepcopy(window.outline.to_dict()["nodes"])
                history = copy.deepcopy(window.outline._undo)
                view.begin_edit("next", cursor=0)
                for field in ("text", "note"):
                    self.assertEqual(view.item_scroll("long", field), 0)
                self.assertEqual(window.outline.to_dict()["nodes"], before)
                self.assertEqual(window.outline._undo, history)
                for field in ("text", "note"):
                    view.begin_edit("long", field)
                    editor = view.title_edit if field == "text" else view.note_edit
                    self.assertEqual(editor.cursorPosition(), 0)
                    self.assertEqual(view.item_scroll(), 0)

    def test_same_item_field_switch_and_rebuild_do_not_reset_scroll(self):
        for mode in ("vertical", "horizontal"):
            with self.subTest(mode=mode), self.fixture(mode) as window:
                view = window.view
                self.scroll_fields(window)
                offsets = {field: view.item_scroll("long", field) for field in ("text", "note")}
                view.rebuild("long", field="note")
                for field in ("text", "note"):
                    self.assertEqual(view.item_scroll("long", field), offsets[field])
                view.begin_edit("long", "text")
                self.assertEqual(view.item_scroll("long", "note"), offsets["note"])

    def test_back_arrow_reenters_long_text_at_start_instead_of_last_line_or_old_height(self):
        for mode in ("vertical", "horizontal"):
            with self.subTest(mode=mode), self.fixture(mode) as window:
                view = window.view
                window.outline.nodes["long"].text += "\n二行目" + "長文" * 100
                view.rebuild("long", cursor=200)
                self.assertGreater(view.item_scroll(), 0)
                view.begin_edit("next", cursor=3)
                QTest.keyClick(view.title_edit, Qt.Key_Right if mode == "vertical" else Qt.Key_Up)
                self.app.processEvents()
                self.assertEqual(view.edit_id, "long")
                self.assertEqual(view.title_edit.cursorPosition(), 0)
                self.assertEqual(view.item_scroll(), 0)

    def test_long_item_resets_caret_even_when_its_scroll_was_already_zero(self):
        for mode in ("vertical", "horizontal"):
            with self.subTest(mode=mode), self.fixture(mode) as window:
                view = window.view
                view.begin_edit("long", cursor=0)
                view.begin_edit("long", cursor=2)
                self.assertEqual(view.item_scroll(), 0)
                view.begin_edit("next", cursor=0)
                view.begin_edit("long")
                self.assertEqual(view.title_edit.cursorPosition(), 0)

    def test_arrow_tab_page_mouse_and_rebuild_departures_reset_long_item(self):
        for mode, move in itertools.product(("vertical", "horizontal"), ("arrow", "tab", "page", "mouse", "rebuild")):
            with self.subTest(mode=mode, move=move), self.fixture(mode) as window:
                view = window.view
                view.begin_edit("long", cursor=200)
                self.assertGreater(view.item_scroll(), 0)
                key = Qt.Key_Left if mode == "vertical" else Qt.Key_Down
                if move == "rebuild":
                    view.rebuild("next", cursor=0)
                elif move == "mouse":
                    row = view.row_lookup["next"]
                    point = (view.field_rects(row)[0].center() if mode == "vertical" else
                             QPoint(80, view.offsets[row] - view.verticalScrollBar().value() + 10))
                    QTest.mouseClick(view.viewport(), Qt.LeftButton, pos=point)
                else:
                    if move == "tab":
                        QTest.keyPress(view.title_edit, Qt.Key_Tab)
                    QTest.keyClick(view.title_edit, key, Qt.ShiftModifier if move == "page" else Qt.NoModifier)
                    if move == "tab":
                        QTest.keyRelease(view.title_edit, Qt.Key_Tab)
                self.app.processEvents()
                self.assertEqual(view.edit_id, "next")
                self.assertEqual(view.item_scroll("long", "text"), 0)

    def test_departed_item_is_repainted_from_the_beginning(self):
        for mode in ("vertical", "horizontal"):
            with self.subTest(mode=mode), self.fixture(mode) as window:
                view = window.view
                view.begin_edit("next", cursor=0)
                self.app.processEvents()
                expected = view.viewport().grab().toImage()
                self.scroll_fields(window)
                view.begin_edit("next", cursor=0)
                self.app.processEvents()
                actual = view.viewport().grab().toImage()
                self.assertEqual(actual, expected)


if __name__ == "__main__":
    unittest.main()
