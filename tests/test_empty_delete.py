"""Deleting an empty title must remove only an empty item and keep editing."""
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt5.QtCore import Qt
    from PyQt5.QtGui import QInputMethodEvent
    from PyQt5.QtTest import QTest
    from PyQt5.QtWidgets import QApplication
    QT_AVAILABLE = True
except ImportError:
    QT_AVAILABLE = False

from pomera.model import Outline
from pomera.storage import AtomicStore

if QT_AVAILABLE:
    from pomera.app import MainWindow


@unittest.skipUnless(QT_AVAILABLE, "PyQt5 is required for empty-item deletion tests")
class EmptyItemDeletionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.window = None

    def close_window(self):
        if self.window is not None:
            if self.window.view.composing:
                QApplication.sendEvent(self.window.view.title_edit, QInputMethodEvent())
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
        self.assertIsNotNone(target)
        QTest.keyClick(target, key, Qt.NoModifier if modifiers is None else modifiers)
        self.app.processEvents()

    def assert_title_focus(self, node_id):
        self.assertEqual(self.window.view.edit_id, node_id)
        self.assertEqual(self.window.outline.selected_id, node_id)
        self.assertIs(self.app.focusWidget(), self.window.view.title_edit)

    def test_horizontal_backspace_directly_after_opening_on_an_empty_child(self):
        for wrap in (False, True):
            with self.subTest(wrap=wrap):
                self.close_window()
                outline = Outline()
                parent = outline.roots[0]
                outline.set_text(parent, "親")
                child = outline.split_to_child(parent, 1)
                outline.appearance = {"font_size": 16, "writing_mode": "horizontal", "wrap_lines": wrap}
                store = AtomicStore(Path(self.temp.name) / "open.json")
                self.window = MainWindow(outline, store)
                self.window.show()
                self.app.processEvents()
                # No mouse click, explicit setFocus or begin_edit before the first key.
                self.key_at_focus(Qt.Key_Backspace)
                self.assertNotIn(child, outline.nodes)
                self.assert_title_focus(parent)
                self.key_at_focus(Qt.Key_Z, Qt.ControlModifier)
                self.assert_title_focus(child)

    def test_new_empty_item_does_not_inherit_the_previous_items_preedit(self):
        for mode in ("horizontal", "vertical"):
            for wrap in (False, True):
                for old_title in ("", "本文"):
                    with self.subTest(mode=mode, wrap=wrap, old_title=old_title):
                        outline = Outline()
                        parent = outline.roots[0]
                        outline.set_text(parent, old_title)
                        child = outline.split_to_child(parent, len(old_title))
                        self.open_outline(mode, outline, parent)
                        self.window.set_wrap_lines(wrap)
                        view = self.window.view
                        editor = view.title_edit
                        QApplication.sendEvent(editor, QInputMethodEvent("へんかん", []))
                        self.assertTrue(view.composing)
                        self.key_at_focus(Qt.Key_Backspace)
                        self.assertEqual(outline.nodes[parent].text, old_title)
                        # Simulate reloading the editor before the IME has sent
                        # its empty cleanup event. Both titles may be blank.
                        view.rebuild(child, cursor=0)
                        self.app.processEvents()
                        self.assertFalse(view.composing)
                        self.assertFalse(editor.preedit)
                        self.assertFalse(editor.document().firstBlock().layout().preeditAreaText())
                        self.key_at_focus(Qt.Key_Backspace)
                        self.assertNotIn(child, outline.nodes)
                        self.assertEqual(outline.nodes[parent].text, old_title)
                        self.assert_title_focus(parent)
                        self.key_at_focus(Qt.Key_Z, Qt.ControlModifier)
                        self.assert_title_focus(child)

    def test_enter_created_only_child_deletes_and_returns_to_parent(self):
        for mode in ("horizontal", "vertical"):
            for key in (Qt.Key_Backspace, Qt.Key_Delete):
                with self.subTest(mode=mode, key=key):
                    outline = Outline()
                    parent = outline.roots[0]
                    outline.set_text(parent, "親の文")
                    self.open_outline(mode, outline, parent)
                    event = QInputMethodEvent()
                    event.setCommitString("。")
                    QApplication.sendEvent(self.app.focusWidget(), event)
                    self.app.processEvents()
                    self.key_at_focus(Qt.Key_Return)
                    child = self.window.view.edit_id
                    self.assertEqual(outline.nodes[parent].children, [child])
                    self.assertEqual(outline.nodes[child].text, "")
                    before = outline.to_dict()["nodes"]

                    self.key_at_focus(key)

                    self.assertNotIn(child, outline.nodes)
                    self.assertEqual(outline.nodes[parent].text, "親の文。")
                    self.assertEqual(outline.nodes[parent].children, [])
                    self.assert_title_focus(parent)
                    self.assertEqual(self.window.view.title_edit.cursorPosition(), len("親の文。"))
                    self.key_at_focus(Qt.Key_Z, Qt.ControlModifier)
                    self.assertEqual(outline.to_dict()["nodes"], before)
                    self.assert_title_focus(child)

    def test_empty_root_deletes_with_visible_neighbor_focus_and_undo(self):
        for mode in ("horizontal", "vertical"):
            for key in (Qt.Key_Backspace, Qt.Key_Delete):
                for position in ("first", "after_branch"):
                    with self.subTest(mode=mode, key=key, position=position):
                        outline = Outline()
                        first = outline.roots[0]
                        if position == "first":
                            empty = first
                            neighbor = outline.add_after(first, "次の項目")
                        else:
                            outline.set_text(first, "親")
                            neighbor = outline.add_after(first, "前に見えている子")
                            outline.indent(neighbor)
                            empty = outline.add_after(first)
                            outline.add_after(empty, "次の項目")
                        self.open_outline(mode, outline, empty)
                        before = outline.to_dict()["nodes"]
                        roots = list(outline.roots)

                        self.key_at_focus(key)

                        self.assertNotIn(empty, outline.nodes)
                        self.assertEqual(outline.roots, [node for node in roots if node != empty])
                        self.assertEqual(outline.to_dict()["nodes"],
                                         {node: data for node, data in before.items() if node != empty})
                        self.assert_title_focus(neighbor)
                        self.key_at_focus(Qt.Key_Z, Qt.ControlModifier)
                        self.assertEqual(outline.to_dict()["nodes"], before)
                        self.assertEqual(outline.roots, roots)
                        self.assert_title_focus(empty)

    def test_notes_hidden_children_and_note_editor_are_not_deleted(self):
        for mode in ("horizontal", "vertical"):
            for key in (Qt.Key_Backspace, Qt.Key_Delete):
                for protected in ("note", "hidden_children", "note_editor"):
                    with self.subTest(mode=mode, key=key, protected=protected):
                        outline = Outline()
                        first = outline.roots[0]
                        outline.set_text(first, "前の項目")
                        empty = outline.add_after(first)
                        if protected == "note":
                            outline.set_note(empty, "保持するノート")
                        elif protected == "hidden_children":
                            child = outline.add_after(empty, "保持する子")
                            outline.indent(child)
                            outline.set_collapsed(empty, True)
                        self.open_outline(mode, outline, empty)
                        if protected == "note_editor":
                            self.window.view.begin_edit(empty, "note")
                            self.app.processEvents()
                            self.assertIs(self.app.focusWidget(), self.window.view.note_edit)
                        before = outline.to_dict()["nodes"]

                        self.key_at_focus(key)

                        self.assertEqual(outline.to_dict()["nodes"], before)
                        self.assertEqual(self.window.view.edit_id, empty)

    def test_last_character_is_deleted_before_the_item(self):
        for mode in ("horizontal", "vertical"):
            for key in (Qt.Key_Backspace, Qt.Key_Delete):
                with self.subTest(mode=mode, key=key):
                    outline = Outline()
                    first = outline.roots[0]
                    outline.set_text(first, "前の項目")
                    item = outline.add_after(first, "字")
                    self.open_outline(mode, outline, item)
                    self.window.view.title_edit.setCursorPosition(1 if key == Qt.Key_Backspace else 0)

                    self.key_at_focus(key)

                    self.assertIn(item, outline.nodes)
                    self.assertEqual(outline.nodes[item].text, "")
                    self.assert_title_focus(item)
                    self.key_at_focus(key)
                    self.assertNotIn(item, outline.nodes)
                    self.assert_title_focus(first)

    def test_composing_and_final_blank_item_do_not_trigger_structural_deletion(self):
        for mode in ("horizontal", "vertical"):
            for key in (Qt.Key_Backspace, Qt.Key_Delete):
                for composing in (False, True):
                    with self.subTest(mode=mode, key=key, composing=composing):
                        outline = Outline()
                        empty = outline.roots[0]
                        if composing:
                            outline.add_after(empty, "残す項目")
                        self.open_outline(mode, outline, empty)
                        before = outline.to_dict()["nodes"]
                        if composing:
                            QApplication.sendEvent(self.app.focusWidget(), QInputMethodEvent("へんかん", []))
                            self.app.processEvents()
                            self.assertTrue(self.window.view.composing)

                        self.key_at_focus(key)

                        self.assertEqual(outline.to_dict()["nodes"], before)
                        self.assert_title_focus(empty)


if __name__ == "__main__":
    unittest.main()
