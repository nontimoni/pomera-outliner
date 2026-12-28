"""Enter continues at the same level, leaving descendants on the original item."""
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt5.QtCore import Qt
    from PyQt5.QtTest import QTest
    from PyQt5.QtWidgets import QApplication
    QT_AVAILABLE = True
except ImportError:
    QT_AVAILABLE = False

from pomera.model import Outline
from pomera.storage import AtomicStore

if QT_AVAILABLE:
    from pomera.app import MainWindow, utf16_position


@unittest.skipUnless(QT_AVAILABLE, "PyQt5 is required for Enter tests")
class EnterSiblingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.window = None

    def close_window(self):
        if self.window is not None:
            self.window.timer.stop()
            self.window.dirty = False
            self.window.close()
            self.window.deleteLater()
            self.app.processEvents()
            self.window = None

    def tearDown(self):
        self.close_window()
        self.temp.cleanup()

    def open_outline(self, mode, outline, selected):
        self.close_window()
        outline.appearance = {"font_size": 22, "writing_mode": mode}
        outline.selected_id = selected
        store = AtomicStore(Path(self.temp.name) / (mode + ".json"))
        self.window = MainWindow(outline, store)
        self.window.show()
        self.app.processEvents()
        self.window.view.begin_edit(selected)
        self.app.processEvents()

    def key_at_focus(self, key, modifiers=None):
        target = self.app.focusWidget()
        self.assertIs(target, self.window.view.title_edit)
        QTest.keyClick(target, key, Qt.NoModifier if modifiers is None else modifiers)
        self.app.processEvents()

    def test_repeated_enter_keeps_the_level_and_deleting_the_last_returns(self):
        for mode in ("horizontal", "vertical"):
            for key in (Qt.Key_Return, Qt.Key_Enter):
                for middle_text in ("", "B"):
                    with self.subTest(mode=mode, key=key,
                                      middle_text=middle_text):
                        outline = Outline()
                        root = outline.roots[0]
                        outline.set_text(root, "A")
                        self.open_outline(mode, outline, root)

                        self.key_at_focus(key)
                        middle = self.window.view.edit_id
                        self.assertEqual(outline.roots, [root, middle])
                        if middle_text:
                            QTest.keyClicks(self.app.focusWidget(), middle_text)
                            self.app.processEvents()
                        self.key_at_focus(key)
                        last = self.window.view.edit_id

                        self.assertEqual(outline.roots, [root, middle, last])
                        for item in outline.roots:
                            self.assertIsNone(outline.nodes[item].parent)
                            self.assertEqual(outline.nodes[item].children, [])
                        self.assertEqual(outline.nodes[middle].text, middle_text)
                        self.assertEqual(outline.nodes[last].text, "")
                        self.assertEqual(self.window.view.rows, [(root, 0), (middle, 0), (last, 0)])
                        self.assertIs(self.app.focusWidget(), self.window.view.title_edit)

                        self.key_at_focus(Qt.Key_Backspace)
                        self.assertNotIn(last, outline.nodes)
                        self.assertEqual(self.window.view.edit_id, middle)
                        self.assertIs(self.app.focusWidget(), self.window.view.title_edit)

    def test_enter_leaves_collapsed_branch_intact_and_undo_restores_it(self):
        for mode in ("horizontal", "vertical"):
            for key in (Qt.Key_Return, Qt.Key_Enter):
                for position in (0, 2, len("親😀本文")):
                    with self.subTest(mode=mode, key=key, position=position):
                        outline = Outline()
                        root = outline.roots[0]
                        text = "親😀本文"
                        outline.set_text(root, text)
                        outline.set_note(root, "親のノート")
                        old_child = outline.add_after(root, "既存の子")
                        outline.indent(old_child)
                        grandchild = outline.add_after(old_child, "既存の孫")
                        outline.indent(grandchild)
                        outline.set_collapsed(root, True)
                        sibling = outline.add_after(root, "別の枝")
                        self.open_outline(mode, outline, root)
                        before = outline.to_dict()["nodes"]
                        self.window.view.title_edit.setCursorPosition(utf16_position(text, position))

                        self.key_at_focus(key)
                        added = self.window.view.edit_id

                        self.assertEqual(outline.roots, [root, added, sibling])
                        self.assertEqual(outline.nodes[root].children, [old_child])
                        self.assertEqual(outline.nodes[root].text, text[:position])
                        self.assertEqual(outline.nodes[root].note, "親のノート")
                        self.assertTrue(outline.nodes[root].collapsed)
                        self.assertNotIn(old_child, self.window.view.row_lookup)
                        self.assertEqual(outline.nodes[added].text, text[position:])
                        self.assertIsNone(outline.nodes[added].parent)
                        self.assertEqual(outline.nodes[added].note, "")
                        self.assertEqual(outline.nodes[added].children, [])
                        self.assertIn(added, self.window.view.row_lookup)
                        self.assertEqual(self.window.view.title_edit.cursorPosition(), 0)
                        after = outline.to_dict()["nodes"]
                        for node_id in (old_child, grandchild, sibling):
                            self.assertEqual(after[node_id], before[node_id])

                        self.key_at_focus(Qt.Key_Z, Qt.ControlModifier)
                        self.assertEqual(outline.to_dict()["nodes"], before)
                        self.assertEqual(self.window.view.edit_id, root)
                        self.assertNotIn(old_child, self.window.view.row_lookup)
                        self.key_at_focus(Qt.Key_Z, Qt.ControlModifier | Qt.ShiftModifier)
                        self.assertEqual(outline.to_dict()["nodes"], after)
                        self.assertEqual(self.window.view.edit_id, added)

    def test_enter_after_expanded_nested_branch_keeps_the_same_parent(self):
        for mode in ("horizontal", "vertical"):
            for selection in (False, True):
                with self.subTest(mode=mode, selection=selection):
                    outline = Outline()
                    root = outline.roots[0]
                    current = outline.split_to_child(root, 0)
                    child = outline.split_to_child(current, 0)
                    outline.set_text(child, "残す子")
                    following = outline.add_after(current, "後続")
                    outline.set_text(current, "前😀中後")
                    outline.set_note(current, "残すノート")
                    outline.toggle_completed(current)
                    outline.zoom(root)
                    self.open_outline(mode, outline, current)
                    editor = self.window.view.title_edit
                    if selection:
                        editor.setSelection(1, 3)  # emoji and 中 in UTF-16
                    else:
                        editor.setCursorPosition(5)
                    before = outline.to_dict()

                    self.key_at_focus(Qt.Key_Return)
                    added = self.window.view.edit_id
                    self.assertEqual(outline.focus_id, root)
                    self.assertEqual(outline.nodes[root].children, [current, added, following])
                    self.assertEqual(outline.nodes[current].children, [child])
                    self.assertEqual(outline.nodes[current].note, "残すノート")
                    self.assertTrue(outline.nodes[current].completed)
                    self.assertEqual(outline.nodes[current].text, "前" if selection else "前😀中後")
                    self.assertEqual(outline.nodes[added].parent, root)
                    self.assertEqual(outline.nodes[added].text, "後" if selection else "")
                    self.assertFalse(outline.nodes[added].completed)
                    self.assertEqual(self.window.view.rows,
                                     [(root, 0), (current, 1), (child, 2), (added, 1), (following, 1)])
                    self.assertEqual(editor.cursorPosition(), 0)
                    self.assertIs(self.app.focusWidget(), editor)
                    self.key_at_focus(Qt.Key_Z, Qt.ControlModifier)
                    self.assertEqual(outline.to_dict(), before)
                    self.assertEqual(self.window.view.edit_id, current)

    def test_enter_at_zoom_root_reveals_sibling_one_level_out_and_undo_restores_zoom(self):
        for mode in ("horizontal", "vertical"):
            for nested in (False, True):
                with self.subTest(mode=mode, nested=nested):
                    outline = Outline()
                    root = outline.roots[0]
                    parent = outline.split_to_child(root, 0) if nested else None
                    current = outline.split_to_child(parent, 0) if nested else root
                    outline.set_text(current, "前後")
                    following = outline.add_after(current, "最後")
                    outline.zoom(current)
                    self.open_outline(mode, outline, current)
                    self.window.view.title_edit.setCursorPosition(1)
                    before = outline.to_dict()
                    self.key_at_focus(Qt.Key_Enter)
                    added = self.window.view.edit_id
                    self.assertEqual(outline.focus_id, parent)
                    self.assertEqual(outline.nodes[added].parent, parent)
                    self.assertEqual(outline.nodes[parent].children if nested else outline.roots,
                                     [current, added, following])
                    self.assertEqual(outline.nodes[current].text, "前")
                    self.assertEqual(outline.nodes[added].text, "後")
                    self.assertEqual(outline.selected_id, added)
                    self.assertIn(added, self.window.view.row_lookup)
                    self.assertEqual(self.window.view.title_edit.cursorPosition(), 0)
                    after = outline.to_dict()
                    self.key_at_focus(Qt.Key_Z, Qt.ControlModifier)
                    self.assertEqual(outline.to_dict(), before)
                    self.assertEqual(self.window.view.edit_id, current)
                    self.key_at_focus(Qt.Key_Z, Qt.ControlModifier | Qt.ShiftModifier)
                    self.assertEqual(outline.to_dict(), after)
                    self.assertEqual(self.window.view.edit_id, added)


if __name__ == "__main__":
    unittest.main()
