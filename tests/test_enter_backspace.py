"""Enter makes a sibling, and Backspace joins the previous visible item."""
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5.QtCore import QEvent, Qt
from PyQt5.QtGui import QInputMethodEvent
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication
from pomera.app import MainWindow
from pomera.model import Outline
from pomera.storage import AtomicStore


class EmptyParentMergeTests(unittest.TestCase):
    def test_fills_parent_and_splices_descendants_preserving_order_notes_and_undo(self):
        outline = Outline()
        parent = outline.roots[0]
        outline.set_note(parent, "親の補足")
        old_child = outline.add_after(parent, "既存の子")
        outline.indent(old_child)
        child = outline.split_to_child(parent, 0)
        outline.set_text(child, "戻す😀文章")
        outline.set_note(child, "子の補足")
        outline.nodes[child].completed = True
        grandchild = outline.split_to_child(child, len("戻す😀文章"))
        outline.set_text(grandchild, "孫の本文")
        outline.nodes[child].collapsed = True
        outline.selected_id = child
        before = outline.to_dict()
        self.assertEqual(outline.merge_empty_parent(child), (parent, 0))
        self.assertNotIn(child, outline.nodes)
        self.assertEqual(outline.nodes[parent].text, "戻す😀文章")
        self.assertEqual(outline.nodes[parent].note, "親の補足\n子の補足")
        self.assertEqual(outline.nodes[parent].children, [grandchild, old_child])
        self.assertEqual(outline.nodes[grandchild].parent, parent)
        self.assertEqual(outline.nodes[grandchild].text, "孫の本文")
        self.assertTrue(outline.nodes[parent].completed)
        self.assertFalse(outline.nodes[parent].collapsed)
        after = outline.to_dict()
        outline.undo()
        self.assertEqual(outline.to_dict(), before)
        outline.redo()
        self.assertEqual(outline.to_dict(), after)
        self.assertEqual(Outline.from_dict(after).to_dict(), after)

    def test_nonempty_parent_and_later_child_do_not_merge_into_parent(self):
        outline = Outline()
        parent = outline.roots[0]
        outline.set_text(parent, "親を残す")
        first = outline.split_to_child(parent, len("親を残す"))
        outline.set_text(first, "最初の子")
        before = outline.to_dict()
        self.assertIsNone(outline.merge_empty_parent(first))
        self.assertEqual(outline.to_dict(), before)
        outline.set_text(parent, "")
        later = outline.add_after(first, "二番目の子")
        before = outline.to_dict()
        self.assertIsNone(outline.merge_empty_parent(later))
        self.assertEqual(outline.to_dict(), before)

    def test_zoom_root_cannot_merge_into_hidden_parent_but_child_can_return_to_focus(self):
        outline = Outline()
        parent = outline.roots[0]
        outline.set_text(parent, "文章")
        child = outline.split_to_child(parent, 0)
        outline.zoom(child)
        before = outline.to_dict()
        self.assertIsNone(outline.merge_empty_parent(child))
        self.assertEqual(outline.to_dict(), before)
        outline.zoom(parent)
        self.assertEqual(outline.merge_empty_parent(child), (parent, 0))
        self.assertEqual(outline.focus_id, parent)
        self.assertEqual(outline.selected_id, parent)


class EnterBackspaceGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.window = None

    def close(self):
        if self.window is not None:
            for editor in (self.window.view.title_edit, self.window.view.note_edit):
                self.app.sendEvent(editor, QInputMethodEvent())
            self.window.timer.stop()
            self.window.dirty = False
            self.window.close()
            self.window.deleteLater()
            self.app.sendPostedEvents(None, QEvent.DeferredDelete)
            self.window = None

    def tearDown(self):
        self.close()
        self.temp.cleanup()

    def open(self, mode, wrap):
        self.close()
        self.outline = Outline()
        self.root = self.outline.roots[0]
        self.outline.set_text(self.root, "文😀か\u3099章")
        self.outline.set_note(self.root, "残すノート")
        self.outline.appearance = {"writing_mode": mode, "wrap_lines": wrap, "font_size": 16}
        self.window = MainWindow(self.outline, AtomicStore(Path(self.temp.name) / 'outline.json'))
        self.window.show()
        self.app.processEvents()
        self.window.view.begin_edit(self.root, cursor=0)

    def key(self, key, modifiers=Qt.NoModifier):
        editor = self.window.view.title_edit
        QTest.keyClick(editor, key, modifiers)
        self.app.processEvents()

    def test_enter_then_backspace_restores_original_item_in_all_layouts_and_is_undoable(self):
        for mode in ("horizontal", "vertical"):
            for wrap in (False, True):
                with self.subTest(mode=mode, wrap=wrap):
                    self.open(mode, wrap)
                    before = self.outline.to_dict()
                    self.key(Qt.Key_Return)
                    sibling = self.window.view.edit_id
                    entered = self.outline.to_dict()
                    self.assertEqual(self.outline.roots, [self.root, sibling])
                    self.assertIsNone(self.outline.nodes[sibling].parent)
                    self.assertEqual(self.outline.nodes[self.root].text, "")
                    self.assertEqual(self.outline.nodes[self.root].note, "残すノート")
                    self.assertEqual(self.outline.nodes[sibling].text, "文😀か\u3099章")
                    self.assertEqual(self.window.view.title_edit.cursorPosition(), 0)
                    self.key(Qt.Key_Backspace)
                    self.assertEqual(self.outline.to_dict(), before)
                    self.assertEqual(self.window.view.edit_id, self.root)
                    self.assertEqual(self.window.view.title_edit.cursorPosition(), 0)
                    self.assertTrue(self.window.view.title_edit.hasFocus())
                    self.key(Qt.Key_Z, Qt.ControlModifier)
                    self.assertEqual(self.outline.to_dict(), entered)
                    self.key(Qt.Key_Z, Qt.ControlModifier | Qt.ShiftModifier)
                    self.assertEqual(self.outline.to_dict(), before)
                    self.window.view.title_edit.setCursorPosition(0)
                    self.window.view.title_edit.insert("追記")
                    self.assertTrue(self.outline.nodes[self.root].text.startswith("追記"))

    def test_repeated_enter_at_start_joins_one_sibling_at_a_time(self):
        for mode in ("horizontal", "vertical"):
            with self.subTest(mode=mode):
                self.open(mode, False)
                before = self.outline.to_dict()
                items = [self.root]
                for _ in range(3):
                    self.key(Qt.Key_Return)
                    items.append(self.window.view.edit_id)
                self.assertEqual(self.window.view.rows, [(item, 0) for item in items])
                for count in (3, 2, 1):
                    self.key(Qt.Key_Backspace)
                    self.assertEqual(self.outline.roots, items[:count])
                    self.assertEqual(self.window.view.edit_id, items[count - 1])
                    self.assertEqual(self.outline.nodes[items[count - 1]].text, "文😀か\u3099章")
                self.assertEqual(self.outline.to_dict(), before)

    def test_backspace_on_new_sibling_joins_the_last_visible_descendant(self):
        for mode in ("horizontal", "vertical"):
            with self.subTest(mode=mode):
                self.open(mode, True)
                outline = self.outline
                child = outline.split_to_child(self.root, len(outline.nodes[self.root].text))
                leaf = outline.split_to_child(child, 0)
                outline.set_text(child, "子")
                outline.set_text(leaf, "孫")
                self.window.view.rebuild(self.root, cursor=1)
                self.key(Qt.Key_Return)
                sibling = self.window.view.edit_id
                self.assertEqual(outline.roots, [self.root, sibling])
                self.assertEqual(outline.nodes[self.root].text, "文")
                entered = outline.to_dict()
                self.key(Qt.Key_Backspace)
                self.assertNotIn(sibling, outline.nodes)
                self.assertEqual(self.window.view.edit_id, leaf)
                self.assertEqual(outline.nodes[leaf].text, "孫😀か\u3099章")
                self.assertEqual(outline.nodes[child].children, [leaf])
                self.assertEqual(outline.nodes[self.root].children, [child])
                self.assertEqual(outline.nodes[self.root].text, "文")
                self.assertEqual(self.window.view.title_edit.cursorPosition(), 1)
                self.key(Qt.Key_Z, Qt.ControlModifier)
                self.assertEqual(outline.to_dict(), entered)
                self.assertEqual(self.window.view.edit_id, sibling)

    def test_delete_selection_middle_and_ime_do_not_trigger_sibling_merge(self):
        self.open("vertical", False)
        self.key(Qt.Key_Return)
        sibling = self.window.view.edit_id
        editor = self.window.view.title_edit
        self.key(Qt.Key_Delete)
        self.assertIn(sibling, self.outline.nodes)
        editor.setSelection(0, 2)
        self.key(Qt.Key_Backspace)
        self.assertIn(sibling, self.outline.nodes)
        editor.setCursorPosition(1)
        self.key(Qt.Key_Backspace)
        self.assertIn(sibling, self.outline.nodes)
        self.app.sendEvent(editor, QInputMethodEvent("変換中", []))
        before = self.outline.to_dict()
        self.key(Qt.Key_Backspace)
        self.assertEqual(self.outline.to_dict(), before)


if __name__ == '__main__':
    unittest.main()
