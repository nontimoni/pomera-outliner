"""Changing direction keeps the page's leading item unless the caret needs room."""
import bisect
import copy
from contextlib import contextmanager
import itertools
import os
from pathlib import Path
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5.QtCore import QEvent, Qt
from PyQt5.QtGui import QTextCursor
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication

from pomera.app import MainWindow
from pomera.model import Node, Outline
from pomera.storage import AtomicStore


class WritingModeOriginTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    @contextmanager
    def fixture(self, mode, wrap=False, chain=False):
        outline = Outline()
        ids = ["item" + str(i) for i in range(24)]
        outline.nodes = {name: Node(name, "本文😀" + str(i), note="補足😀" + str(i),
                                   parent=ids[i - 1] if chain and i else None,
                                   children=[ids[i + 1]] if chain and i + 1 < len(ids) else [])
                         for i, name in enumerate(ids)}
        outline.roots = ids[:1] if chain else ids[:]
        outline.selected_id = ids[0]
        outline.appearance = {"writing_mode": mode, "font_size": 16, "wrap_lines": wrap}
        with tempfile.TemporaryDirectory() as directory:
            window = MainWindow(outline, AtomicStore(Path(directory) / "outline.json"))
            window.resize(1000, 700)
            window.show()
            window.activateWindow()
            self.app.processEvents()
            window.sleep_controller.timer.stop()
            try:
                yield window, ids
            finally:
                window.timer.stop()
                window.dirty = False
                window.close()
                window.deleteLater()
                self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    @staticmethod
    def page_bar(window):
        view = window.view
        return view.horizontalScrollBar() if window.writing_mode == "vertical" else view.verticalScrollBar()

    def leader(self, window):
        view = window.view
        row = min(len(view.rows) - 1, max(0, bisect.bisect_right(view.offsets, self.page_bar(window).value() + 16) - 1))
        return view.rows[row][0]

    @staticmethod
    def editor(window):
        return window.view.title_edit if window.view.edit_field == "text" else window.view.note_edit

    def set_page(self, window, origin, active, field="text"):
        window.view.begin_edit(origin, cursor=0, reanchor=True)
        window.view.begin_edit(active, field, cursor=0)
        self.app.processEvents()
        self.assertEqual(self.leader(window), origin)

    def toggle(self, window):
        QTest.keyClick(self.editor(window), Qt.Key_F4)
        self.app.processEvents()

    def assert_caret_visible(self, window):
        editor = self.editor(window)
        if window.writing_mode == "vertical":
            self.assertTrue(editor.rect().contains(editor.caret_rect()), editor.caret_rect())
            rect = editor.caret_rect().translated(editor.pos())
        else:
            rect = editor.cursorRect().translated(editor.pos())
        self.assertTrue(window.view.viewport().rect().contains(rect), rect)

    def test_f4_keeps_leading_item_separate_from_active_item_and_selection(self):
        for mode, wrap, field in itertools.product(("horizontal", "vertical"), (False, True), ("text", "note")):
            with self.subTest(mode=mode, wrap=wrap, field=field), self.fixture(mode, wrap) as (window, ids):
                self.set_page(window, ids[7], ids[9], field)
                editor = self.editor(window)
                cursor = editor.textCursor()
                cursor.setPosition(4)
                cursor.setPosition(1, QTextCursor.KeepAnchor)
                editor.setTextCursor(cursor)
                before = copy.deepcopy(window.outline.to_dict()["nodes"])
                undo = copy.deepcopy(window.outline._undo)
                for unused in range(4):
                    self.toggle(window)
                    self.assertEqual(self.leader(window), ids[7])
                    self.assertEqual(window.view.edit_id, ids[9])
                    self.assertEqual(window.view.edit_field, field)
                    cursor = self.editor(window).textCursor()
                    self.assertEqual((cursor.anchor(), cursor.position()), (4, 1))
                    self.assert_caret_visible(window)
                    self.assertEqual(window.outline.to_dict()["nodes"], before)
                    self.assertEqual(window.outline._undo, undo)

    def test_keeps_rebased_hierarchy_and_last_item(self):
        for mode, wrap in itertools.product(("horizontal", "vertical"), (False, True)):
            with self.subTest(mode=mode, wrap=wrap), self.fixture(mode, wrap, chain=True) as (window, ids):
                self.set_page(window, ids[12], ids[14])
                for unused in range(2):
                    self.toggle(window)
                    self.assertEqual(self.leader(window), ids[12])
                    depths = [window.view.display_depth(window.view.rows[window.view.row_lookup[x]][1], x)
                              for x in ids[12:15]]
                    self.assertEqual(depths, [0, 1, 2])
                    self.assert_caret_visible(window)
                self.set_page(window, ids[-1], ids[-1])
                self.toggle(window)
                self.assertEqual(self.leader(window), ids[-1])
                self.assert_caret_visible(window)

    def test_current_origin_wins_over_older_origin_in_other_direction(self):
        with self.fixture("horizontal") as (window, ids):
            self.set_page(window, ids[7], ids[9])
            self.toggle(window)
            self.set_page(window, ids[13], ids[14])
            self.toggle(window)
            self.assertEqual(self.leader(window), ids[13])

    def test_manual_pan_keeps_visible_leader_even_when_staircase_anchor_differs(self):
        for mode in ("horizontal", "vertical"):
            with self.subTest(mode=mode), self.fixture(mode) as (window, ids):
                self.set_page(window, ids[7], ids[9])
                self.page_bar(window).setValue(window.view.offsets[8] - 16)
                self.app.processEvents()
                self.assertEqual(self.leader(window), ids[8])
                self.assertEqual(window.view._stair_anchor_id, ids[7])
                self.toggle(window)
                self.assertEqual(self.leader(window), ids[8])
                self.assert_caret_visible(window)

    def test_other_manuscript_keeps_its_own_origin(self):
        with self.fixture("horizontal") as (window, ids):
            self.set_page(window, ids[7], ids[9])
            self.assertTrue(window.new_document())
            second = window.view.edit_id
            self.toggle(window)
            self.assertEqual(self.leader(window), second)
            window.tabs.setCurrentIndex(0)
            self.app.processEvents()
            self.assertEqual(self.leader(window), ids[7])
            self.toggle(window)
            self.assertEqual(self.leader(window), ids[7])
            window.tabs.setCurrentIndex(1)
            self.app.processEvents()
            self.assertEqual(self.leader(window), second)

    def test_reflow_can_move_origin_only_when_caret_would_be_hidden(self):
        for mode in ("horizontal", "vertical"):
            with self.subTest(mode=mode), self.fixture(mode, wrap=True) as (window, ids):
                self.set_page(window, ids[7], ids[9])
                self.toggle(window)
                self.assertEqual(self.leader(window), ids[7])
                # Add enough real text to require a new page. The origin is
                # allowed to move; the selected text and caret must survive.
                self.editor(window).insert("長い本文😀" * 150)
                self.app.processEvents()
                position = self.editor(window).cursorPosition()
                text = window.outline.nodes[ids[9]].text
                self.toggle(window)
                self.assertEqual(window.view.edit_id, ids[9])
                self.assertEqual(self.editor(window).cursorPosition(), position)
                self.assertEqual(window.outline.nodes[ids[9]].text, text)
                self.assert_caret_visible(window)


if __name__ == "__main__":
    unittest.main()
