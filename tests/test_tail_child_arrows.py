"""Real arrow keys add a trailing child and back out of empty leaf children."""
import copy
import bisect
from contextlib import contextmanager
import itertools
import os
from pathlib import Path
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5.QtCore import QEvent, Qt
from PyQt5.QtGui import QInputMethodEvent, QKeyEvent
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication

from pomera.app import MainWindow
from pomera.model import Node, Outline
from pomera.storage import AtomicStore


class TailChildArrowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    @contextmanager
    def fixture(self, mode, wrap=False, text="親😀の本文", depth=1):
        outline = Outline()
        ids = [str(i) for i in range(depth)]
        outline.nodes = {name: Node(name, text if i == depth - 1 else "親" + name,
                                   parent=ids[i - 1] if i else None,
                                   children=[ids[i + 1]] if i + 1 < depth else [])
                         for i, name in enumerate(ids)}
        outline.roots = [ids[0]]
        outline.selected_id = ids[-1]
        outline.appearance = {"writing_mode": mode, "wrap_lines": wrap, "font_size": 16}
        with tempfile.TemporaryDirectory() as directory:
            window = MainWindow(outline, AtomicStore(Path(directory) / "outline.json"))
            window.resize(640, 440)
            window.show()
            window.activateWindow()
            self.app.processEvents()
            window.sleep_controller.timer.stop()
            try:
                yield window
            finally:
                for editor in (window.view.title_edit, window.view.note_edit):
                    self.app.sendEvent(editor, QInputMethodEvent())
                window.timer.stop()
                window.dirty = False
                window.close()
                window.deleteLater()
                self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    def key(self, window, forward=True, repeat=False, mods=Qt.NoModifier):
        key = ((Qt.Key_Left if forward else Qt.Key_Right) if window.writing_mode == "vertical"
               else (Qt.Key_Down if forward else Qt.Key_Up))
        editor = window.view.title_edit if window.view.edit_field == "text" else window.view.note_edit
        if repeat:
            self.app.sendEvent(editor, QKeyEvent(QEvent.KeyPress, key, mods, "", True))
        else:
            QTest.keyClick(editor, key, mods)
        self.app.processEvents()

    def assert_caret_visible(self, window):
        view, editor = window.view, window.view.title_edit
        rect = editor.caret_rect() if window.writing_mode == "vertical" else editor.cursorRect()
        self.assertTrue(view.viewport().rect().contains(rect.translated(editor.pos())), rect)

    def test_add_without_splitting_then_remove_and_restore_parent_caret(self):
        for mode, wrap in itertools.product(("vertical", "horizontal"), (False, True)):
            with self.subTest(mode=mode, wrap=wrap), self.fixture(mode, wrap) as window:
                view, outline = window.view, window.outline
                view.begin_edit("0", cursor=2)
                position = view.title_edit.cursorPosition()
                before = copy.deepcopy(outline.to_dict()["nodes"])
                history = len(outline._undo)
                self.key(window)
                child = view.edit_id
                self.assertEqual(outline.nodes[child].parent, "0")
                self.assertEqual(outline.nodes[child].text, "")
                self.assertEqual(outline.nodes["0"].text, "親😀の本文")
                self.assertEqual(view.title_edit.cursorPosition(), 0)
                self.assertEqual(len(outline._undo), history + 1)
                self.assert_caret_visible(window)
                self.key(window, False)
                self.assertEqual(outline.to_dict()["nodes"], before)
                self.assertEqual(view.edit_id, "0")
                self.assertEqual(view.title_edit.cursorPosition(), position)
                self.assertEqual(len(outline._undo), history + 2)
                self.assertTrue(window.dirty)
                self.assert_caret_visible(window)

    def test_each_operation_has_its_own_undo_and_redo(self):
        for mode in ("vertical", "horizontal"):
            with self.subTest(mode=mode), self.fixture(mode) as window:
                self.key(window)
                child = window.view.edit_id
                self.key(window, False)
                for action, target, present in (("undo", child, True), ("undo", "0", False),
                                                ("redo", child, True), ("redo", "0", False)):
                    window.mutate(getattr(window.outline, action))
                    self.assertEqual(window.view.edit_id, target)
                    self.assertEqual(child in window.outline.nodes, present)

    def test_existing_items_including_offscreen_items_take_precedence(self):
        for mode in ("vertical", "horizontal"):
            with self.subTest(mode=mode), self.fixture(mode, depth=25) as window:
                view = window.view
                view.begin_edit("0", cursor=0)
                before = copy.deepcopy(window.outline.to_dict()["nodes"])
                for i in range(1, 25):
                    self.key(window)
                    self.assertEqual(view.edit_id, str(i))
                self.assertEqual(window.outline.to_dict()["nodes"], before)
                self.key(window)
                self.assertEqual(window.outline.nodes[view.edit_id].parent, "24")
                self.assert_caret_visible(window)

    def test_wrapped_lines_and_explicit_newlines_move_before_adding(self):
        for mode, text in itertools.product(("vertical", "horizontal"), ("本文" * 100, "甲乙\n丙丁")):
            with self.subTest(mode=mode, text=text[:10]), self.fixture(mode, True, text) as window:
                view = window.view
                view.begin_edit("0", cursor=0)
                before = copy.deepcopy(window.outline.to_dict()["nodes"])
                self.key(window)
                self.assertEqual(view.edit_id, "0")
                self.assertGreater(view.title_edit.cursorPosition(), 0)
                self.assertEqual(window.outline.to_dict()["nodes"], before)
                view.begin_edit("0", cursor=len(text))
                self.key(window)
                self.assertEqual(window.outline.nodes[view.edit_id].parent, "0")
                self.assertEqual(window.outline.nodes["0"].text, text)

    def test_long_unicode_and_deep_scrolled_parent_can_be_returned_to(self):
        for mode, wrap in itertools.product(("vertical", "horizontal"), (False, True)):
            with self.subTest(mode=mode, wrap=wrap), self.fixture(mode, wrap, "あ😀か\u3099" * 40, 25) as window:
                view = window.view
                text = window.outline.nodes["24"].text
                view.begin_edit("24", cursor=len(text))
                position = view.title_edit.cursorPosition()
                overflow = view.item_scroll_maximum() > 0
                self.key(window)
                self.assertEqual(window.outline.nodes[view.edit_id].parent, "24")
                self.assert_caret_visible(window)
                self.key(window, False)
                self.assertEqual(view.edit_id, "24")
                self.assertEqual(view.title_edit.cursorPosition(), 0 if overflow else position)
                self.assertEqual(window.outline.nodes["24"].text, text)
                self.assert_caret_visible(window)

    def test_autorepeat_neither_creates_a_chain_nor_deletes_empty_ancestors(self):
        for mode in ("vertical", "horizontal"):
            with self.subTest(mode=mode), self.fixture(mode, text="") as window:
                self.key(window, repeat=True)
                self.assertEqual(len(window.outline.nodes), 1)
                self.key(window)
                first = window.view.edit_id
                for _ in range(4):
                    self.key(window, repeat=True)
                self.assertEqual(len(window.outline.nodes), 2)
                QTest.keyPress(window.view.title_edit, Qt.Key_Tab)
                QTest.keyClick(window.view.title_edit, Qt.Key_Return)
                QTest.keyRelease(window.view.title_edit, Qt.Key_Tab)
                second = window.view.edit_id
                self.key(window, False)
                for _ in range(4):
                    self.key(window, False, repeat=True)
                self.assertNotIn(second, window.outline.nodes)
                self.assertEqual(window.view.edit_id, first)
                self.assertIn(first, window.outline.nodes)
                self.key(window, False)
                self.assertEqual(window.view.edit_id, "0")

    def test_empty_trailing_child_advances_one_leader_per_press_without_more_children(self):
        for mode, wrap in itertools.product(("vertical", "horizontal"), (False, True)):
            with self.subTest(mode=mode, wrap=wrap), self.fixture(mode, wrap, text="", depth=4) as window:
                view, outline = window.view, window.outline
                before = copy.deepcopy(outline.to_dict()["nodes"])
                history = len(outline._undo)
                bar = view.horizontalScrollBar() if mode == "vertical" else view.verticalScrollBar()
                for leader in (1, 2, 3, 3, 3):
                    self.key(window)
                    self.assertEqual(view.edit_id, "3")
                    self.assertEqual(bisect.bisect_right(view.offsets, bar.value() + 16) - 1, leader)
                    self.assertEqual(view.title_edit.cursorPosition(), 0)
                    self.assertEqual(outline.to_dict()["nodes"], before)
                    self.assertEqual(len(outline._undo), history)
                    self.assert_caret_visible(window)
                self.key(window, False)
                self.assertNotIn("3", outline.nodes)
                self.assertEqual(view.edit_id, "2")

    def test_empty_leaf_returns_to_parent_even_with_siblings(self):
        for mode, position in itertools.product(("vertical", "horizontal"), (0, 1)):
            with self.subTest(mode=mode, position=position), self.fixture(mode) as window:
                outline = window.outline
                sibling = outline.split_to_child("0", len(outline.nodes["0"].text))
                outline.nodes[sibling].text = "兄弟の本文"
                leaf = outline.split_to_child("0", len(outline.nodes["0"].text))
                outline.nodes["0"].children = [leaf, sibling] if position == 0 else [sibling, leaf]
                window.view.rebuild(leaf)
                self.key(window, False)
                self.assertEqual(window.view.edit_id, "0")
                self.assertEqual(outline.nodes["0"].children, [sibling])
                self.assertEqual(outline.nodes[sibling].text, "兄弟の本文")

    def test_back_arrow_arrives_at_empty_child_before_a_second_press_deletes_it(self):
        for mode in ("vertical", "horizontal"):
            with self.subTest(mode=mode), self.fixture(mode) as window:
                outline = window.outline
                leaf = outline.split_to_child("0", len(outline.nodes["0"].text))
                sibling = outline.add_after(leaf, "次の項目")
                window.view.rebuild(sibling, cursor=0)
                before = copy.deepcopy(outline.to_dict()["nodes"])
                history = len(outline._undo)
                self.key(window, False)
                self.assertEqual(window.view.edit_id, leaf)
                self.assertEqual(outline.to_dict()["nodes"], before)
                self.assertEqual(len(outline._undo), history)
                self.key(window, False)
                self.assertNotIn(leaf, outline.nodes)
                self.assertEqual(window.view.edit_id, "0")
                self.assertIn(sibling, outline.nodes)

    def test_back_arrow_on_parent_keeps_its_unselected_empty_child(self):
        for mode in ("vertical", "horizontal"):
            with self.subTest(mode=mode), self.fixture(mode) as window:
                outline = window.outline
                self.key(window)
                leaf = window.view.edit_id
                window.view.begin_edit("0", cursor=0)
                before = copy.deepcopy(outline.to_dict()["nodes"])
                self.key(window, False)
                self.assertIn(leaf, outline.nodes)
                self.assertEqual(outline.to_dict()["nodes"], before)

    def test_text_note_children_completed_and_whitespace_prevent_deletion(self):
        for mode, content in itertools.product(("vertical", "horizontal"), ("text", "note", "children", "completed", "space")):
            with self.subTest(mode=mode, content=content), self.fixture(mode) as window:
                outline = window.outline
                self.key(window)
                child = window.view.edit_id
                node = outline.nodes[child]
                if content == "children":
                    outline.split_to_child(child, 0)
                    node.collapsed = True
                elif content == "space":
                    node.text = " "
                else:
                    setattr(node, content, True if content == "completed" else "保持")
                window.view.rebuild(child, cursor=0)
                before = copy.deepcopy(outline.to_dict()["nodes"])
                self.key(window, False)
                self.assertEqual(outline.to_dict()["nodes"], before)

    def test_root_and_zoomed_empty_branch_are_not_deleted(self):
        for mode, zoom in itertools.product(("vertical", "horizontal"), (False, True)):
            with self.subTest(mode=mode, zoom=zoom), self.fixture(mode, text="", depth=2 if zoom else 1) as window:
                if zoom:
                    window.zoom("1")
                before = copy.deepcopy(window.outline.to_dict()["nodes"])
                self.key(window, False)
                self.assertEqual(window.outline.to_dict()["nodes"], before)
                self.key(window)
                child = window.view.edit_id
                self.key(window, False)
                self.assertNotIn(child, window.outline.nodes)
                self.assertEqual(window.outline.to_dict()["nodes"], before)

    def test_collapsed_tail_retains_existing_children_and_text(self):
        for mode in ("vertical", "horizontal"):
            with self.subTest(mode=mode), self.fixture(mode, depth=3) as window:
                outline = window.outline
                outline.nodes["0"].collapsed = True
                window.view.rebuild("0", cursor=0)
                self.key(window)
                child = window.view.edit_id
                self.assertEqual(outline.nodes["0"].children, [child, "1"])
                self.assertEqual(outline.nodes["1"].children, ["2"])
                self.assertFalse(outline.nodes["0"].collapsed)
                self.key(window, False)
                self.assertEqual(outline.nodes["0"].children, ["1"])

    def test_selection_ime_notes_and_modified_arrows_do_not_create_items(self):
        for mode, action in itertools.product(("vertical", "horizontal"), ("selection", "ime", "note", "shift", "tab")):
            with self.subTest(mode=mode, action=action), self.fixture(mode) as window:
                view = window.view
                before = copy.deepcopy(window.outline.to_dict()["nodes"])
                if action == "selection":
                    view.title_edit.setSelection(0, 2)
                elif action == "ime":
                    self.app.sendEvent(view.title_edit, QInputMethodEvent("みかくてい", []))
                elif action == "note":
                    view.begin_edit("0", "note", cursor=0)
                elif action == "tab":
                    QTest.keyPress(view.title_edit, Qt.Key_Tab)
                self.key(window, mods=Qt.ShiftModifier if action == "shift" else Qt.NoModifier)
                if action == "tab":
                    QTest.keyRelease(view.title_edit, Qt.Key_Tab)
                self.assertEqual(window.outline.to_dict()["nodes"], before)


if __name__ == "__main__":
    unittest.main()
