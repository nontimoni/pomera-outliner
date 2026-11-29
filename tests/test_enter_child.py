"""Enter continues in a child, including empty and collapsed outline items."""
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


@unittest.skipUnless(QT_AVAILABLE, "PyQt5 is required for Enter-child tests")
class EnterChildTests(unittest.TestCase):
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

    def test_repeated_enter_creates_child_then_grandchild_and_delete_returns(self):
        for mode in ("horizontal", "vertical"):
            for key in (Qt.Key_Return, Qt.Key_Enter):
                for sentence_mode in (False, True):
                    for child_text in ("", "B"):
                        with self.subTest(mode=mode, key=key, sentence_mode=sentence_mode,
                                          child_text=child_text):
                            outline = Outline()
                            root = outline.roots[0]
                            outline.set_text(root, "A")
                            outline.sentence_nesting = sentence_mode
                            self.open_outline(mode, outline, root)

                            self.key_at_focus(key)
                            child = self.window.view.edit_id
                            self.assertEqual(outline.nodes[child].parent, root)
                            if child_text:
                                QTest.keyClicks(self.app.focusWidget(), child_text)
                                self.app.processEvents()
                            self.key_at_focus(key)
                            grandchild = self.window.view.edit_id

                            self.assertEqual(outline.roots, [root])
                            self.assertEqual(outline.nodes[root].children, [child])
                            self.assertEqual(outline.nodes[child].children, [grandchild])
                            self.assertEqual(outline.nodes[grandchild].parent, child)
                            self.assertEqual(outline.nodes[child].text, child_text)
                            self.assertEqual(outline.nodes[grandchild].text, "")
                            self.assertEqual(self.window.view.rows, [(root, 0), (child, 1), (grandchild, 2)])
                            self.assertIs(self.app.focusWidget(), self.window.view.title_edit)

                            self.key_at_focus(Qt.Key_Backspace)
                            self.assertNotIn(grandchild, outline.nodes)
                            self.assertEqual(self.window.view.edit_id, child)
                            self.assertIs(self.app.focusWidget(), self.window.view.title_edit)

    def test_enter_expands_collapsed_parent_preserves_branch_and_undo_restores_it(self):
        for mode in ("horizontal", "vertical"):
            for key in (Qt.Key_Return, Qt.Key_Enter):
                for position in (0, len("親😀本文")):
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

                        self.assertEqual(outline.roots, [root, sibling])
                        self.assertEqual(outline.nodes[root].children, [added, old_child])
                        self.assertEqual(outline.nodes[root].text, text[:position])
                        self.assertEqual(outline.nodes[root].note, "親のノート")
                        self.assertFalse(outline.nodes[root].collapsed)
                        self.assertEqual(outline.nodes[added].text, text[position:])
                        self.assertEqual(outline.nodes[added].parent, root)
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


if __name__ == "__main__":
    unittest.main()
