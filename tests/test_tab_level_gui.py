"""Tab indents a branch under the preceding sibling and Shift+Tab outdents."""
from contextlib import contextmanager
import itertools
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5.QtCore import QEvent, Qt
from PyQt5.QtGui import QFocusEvent, QInputMethodEvent, QKeyEvent, QTextCursor
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication

from pomera.app import MainWindow
from pomera.model import Node, Outline
from pomera.storage import AtomicStore


class TabLevelGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    @contextmanager
    def fixture(self, mode, wrapped=False):
        outline = Outline()
        outline.nodes = {
            "root": Node("root", "原稿", children=["lead", "branch", "tail"]),
            "lead": Node("lead", "前の枝", parent="root"),
            "branch": Node("branch", "元の親", parent="root", children=["before", "target", "after"]),
            "before": Node("before", "前の兄弟", parent="branch"),
            "target": Node("target", "あ😀いうえお", "注😀記の本文", parent="branch", children=["grand"]),
            "grand": Node("grand", "子の本文", "子のノート", parent="target"),
            "after": Node("after", "後の兄弟", parent="branch", children=["after_child"]),
            "after_child": Node("after_child", "後の兄弟の子", parent="after"),
            "tail": Node("tail", "末尾の枝", parent="root"),
            "other": Node("other", "別の最上位項目"),
        }
        outline.roots = ["root", "other"]
        outline.selected_id = "target"
        outline.appearance = {"font_size": 16, "writing_mode": mode, "wrap_lines": wrapped}
        with tempfile.TemporaryDirectory() as directory:
            store = AtomicStore(Path(directory) / "outline.json")
            store.save(outline)
            window = MainWindow(outline, store)
            window.resize(1000, 800)
            window.show()
            window.activateWindow()
            self.app.processEvents()
            window.timer.stop()
            window.sleep_controller.timer.stop()
            window.view.begin_edit("target", cursor=0)
            self.app.processEvents()
            try:
                yield window
            finally:
                for state in window._tab_states:
                    if state.view is not None:
                        for editor in (state.view.title_edit, state.view.note_edit):
                            self.app.sendEvent(editor, QInputMethodEvent())
                window.timer.stop()
                window.dirty = False
                window.close()
                window.deleteLater()
                self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    @staticmethod
    def editor(window):
        view = window.view
        return view.title_edit if view.edit_field == "text" else view.note_edit

    def key(self, window, key, modifiers=Qt.NoModifier):
        QTest.keyClick(self.editor(window), key, modifiers)
        self.app.processEvents()

    def editing_state(self, window):
        cursor = self.editor(window).textCursor()
        return (window.view.edit_id, window.view.edit_field,
                cursor.position(), cursor.anchor(), cursor.selectedText())

    @staticmethod
    def manuscript(outline):
        data = outline.to_dict()
        return data["nodes"], data["roots"], data["focus_id"]

    def select_utf16(self, window, reverse):
        cursor = self.editor(window).textCursor()
        cursor.setPosition(5 if reverse else 3)
        if reverse:
            cursor.setPosition(1, QTextCursor.KeepAnchor)
        self.editor(window).setTextCursor(cursor)
        self.app.processEvents()

    def test_deep_branch_roundtrip_retains_siblings_subtree_field_and_utf16_selection(self):
        cases = itertools.product(("vertical", "horizontal"), (False, True), ("text", "note"), (False, True))
        for mode, wrapped, field, reverse in cases:
            with self.subTest(mode=mode, wrapped=wrapped, field=field, reverse=reverse), self.fixture(mode, wrapped) as window:
                outline = window.outline
                window.view.begin_edit("target", field, cursor=0)
                self.select_utf16(window, reverse)
                editing = self.editing_state(window)
                manuscript = self.manuscript(outline)
                self.key(window, Qt.Key_Tab)
                self.assertEqual(outline.nodes["target"].parent, "before")
                self.assertEqual(outline.nodes["before"].children, ["target"])
                self.assertEqual(outline.roots, ["root", "other"])
                self.assertEqual(outline.nodes["branch"].children, ["before", "after"])
                self.assertEqual(outline.nodes["target"].children, ["grand"])
                self.assertEqual(outline.nodes["grand"].parent, "target")
                self.assertEqual(self.editing_state(window), editing)
                self.key(window, Qt.Key_Backtab, Qt.ShiftModifier)
                self.assertEqual(outline.nodes["target"].parent, "branch")
                self.assertEqual(outline.nodes["branch"].children, ["before", "target", "after"])
                self.assertEqual(self.editing_state(window), editing)
                self.assertEqual(self.manuscript(outline), manuscript)

    def test_edits_made_while_indented_survive_shift_tab(self):
        for mode, field in itertools.product(("vertical", "horizontal"), ("text", "note")):
            with self.subTest(mode=mode, field=field), self.fixture(mode, wrapped=True) as window:
                window.view.begin_edit("target", field, cursor=0)
                self.key(window, Qt.Key_Tab)
                editor = self.editor(window)
                cursor = editor.textCursor()
                cursor.movePosition(QTextCursor.End)
                editor.setTextCursor(cursor)
                original = getattr(window.outline.nodes["target"], field)
                editor.insert("追記😀")
                self.app.processEvents()
                editing = self.editing_state(window)
                self.key(window, Qt.Key_Tab, Qt.ShiftModifier)
                self.assertEqual(window.outline.nodes["target"].parent, "branch")
                self.assertEqual(getattr(window.outline.nodes["target"], field), original + "追記😀")
                self.assertEqual(self.editing_state(window), editing)

    def test_release_indents_once_and_autorepeat_never_restructures(self):
        for mode in ("vertical", "horizontal"):
            with self.subTest(mode=mode), self.fixture(mode) as window:
                outline, editor = window.outline, self.editor(window)
                before = self.manuscript(outline)
                history = len(outline._undo)
                QTest.keyPress(editor, Qt.Key_Tab)
                self.assertEqual(self.manuscript(outline), before)
                for _ in range(3):
                    for kind in (QEvent.KeyRelease, QEvent.KeyPress):
                        self.app.sendEvent(editor, QKeyEvent(kind, Qt.Key_Tab, Qt.NoModifier, "", True))
                self.assertEqual(self.manuscript(outline), before)
                QTest.keyRelease(editor, Qt.Key_Tab)
                self.app.processEvents()
                self.assertEqual(outline.nodes["target"].parent, "before")
                self.assertEqual(len(outline._undo), history + 1)
                QTest.keyRelease(self.editor(window), Qt.Key_Tab)
                self.assertEqual(outline.nodes["target"].parent, "before")
                self.assertEqual(len(outline._undo), history + 1)
                # This is now a first child. A second Tab has no prior sibling.
                self.key(window, Qt.Key_Tab)
                self.assertEqual(outline.nodes["target"].parent, "before")
                self.assertEqual(len(outline._undo), history + 1)
                self.key(window, Qt.Key_Backtab, Qt.ShiftModifier)
                self.assertEqual(self.manuscript(outline), before)
                self.assertEqual(len(outline._undo), history + 2)

    def test_modifier_pressed_after_tab_cancels_pending_indent_in_either_release_order(self):
        cases = itertools.product(("vertical", "horizontal"),
                                  ((Qt.Key_Control, Qt.ControlModifier), (Qt.Key_Shift, Qt.ShiftModifier)),
                                  (False, True))
        for mode, (modifier_key, modifier), release_modifier_first in cases:
            with self.subTest(mode=mode, modifier=modifier_key, modifier_first=release_modifier_first), self.fixture(mode) as window:
                editor = self.editor(window)
                before = self.manuscript(window.outline)
                history = len(window.outline._undo)
                self.app.sendEvent(editor, QKeyEvent(QEvent.KeyPress, Qt.Key_Tab, Qt.NoModifier))
                self.app.sendEvent(editor, QKeyEvent(QEvent.KeyPress, modifier_key, modifier))
                releases = ((modifier_key, Qt.NoModifier), (Qt.Key_Tab, Qt.NoModifier)) if release_modifier_first else (
                    (Qt.Key_Tab, modifier), (modifier_key, Qt.NoModifier))
                for key, modifiers in releases:
                    self.app.sendEvent(editor, QKeyEvent(QEvent.KeyRelease, key, modifiers))
                self.app.processEvents()
                self.assertEqual(self.manuscript(window.outline), before)
                self.assertEqual(len(window.outline._undo), history)
                self.key(window, Qt.Key_Tab)
                self.assertEqual(window.outline.nodes["target"].parent, "before")

    def test_focus_loss_and_ime_cancel_pending_tab_without_committing_composition(self):
        for mode in ("vertical", "horizontal"):
            with self.subTest(mode=mode), self.fixture(mode) as window:
                editor = self.editor(window)
                before = self.manuscript(window.outline)
                QTest.keyPress(editor, Qt.Key_Tab)
                self.app.sendEvent(editor, QFocusEvent(QEvent.FocusOut))
                QTest.keyRelease(editor, Qt.Key_Tab)
                self.assertEqual(self.manuscript(window.outline), before)
                self.app.sendEvent(editor, QFocusEvent(QEvent.FocusIn))
                # A composition that starts while Tab is held also cancels
                # its pending action on release, without forcing an IME commit.
                QTest.keyPress(editor, Qt.Key_Tab)
                self.app.sendEvent(editor, QInputMethodEvent("へんかん", []))
                with patch.object(QApplication.inputMethod(), "commit") as commit:
                    QTest.keyRelease(editor, Qt.Key_Tab)
                    self.key(window, Qt.Key_Tab)
                    commit.assert_not_called()
                self.assertTrue(window.view.composing)
                self.assertEqual(self.manuscript(window.outline), before)
                self.app.sendEvent(editor, QInputMethodEvent())
                self.key(window, Qt.Key_Tab)
                self.assertEqual(window.outline.nodes["target"].parent, "before")

    def test_tab_arrow_chords_keep_navigation_without_indent(self):
        for mode, wrapped in itertools.product(("vertical", "horizontal"), (False, True)):
            with self.subTest(mode=mode, wrapped=wrapped), self.fixture(mode, wrapped) as window:
                before = self.manuscript(window.outline)
                history = len(window.outline._undo)
                QTest.keyPress(self.editor(window), Qt.Key_Tab)
                self.key(window, Qt.Key_Down if mode == "vertical" else Qt.Key_Right)
                QTest.keyRelease(self.editor(window), Qt.Key_Tab)
                self.assertEqual(window.view.edit_id, "target")
                self.assertEqual(self.editor(window).cursorPosition(), 7)
                self.assertEqual(self.manuscript(window.outline), before)
                QTest.keyPress(self.editor(window), Qt.Key_Tab)
                self.key(window, Qt.Key_Left if mode == "vertical" else Qt.Key_Down)
                QTest.keyRelease(self.editor(window), Qt.Key_Tab)
                self.assertEqual(window.view.edit_id, "grand")
                self.assertEqual(self.manuscript(window.outline), before)
                self.assertEqual(len(window.outline._undo), history)

    def test_indent_and_outdent_each_undo_and_redo_one_level(self):
        for mode in ("vertical", "horizontal"):
            with self.subTest(mode=mode), self.fixture(mode) as window:
                outline = window.outline
                before = self.manuscript(outline)
                self.key(window, Qt.Key_Tab)
                self.key(window, Qt.Key_Z, Qt.ControlModifier)
                self.assertEqual(self.manuscript(outline), before)
                self.key(window, Qt.Key_Z, Qt.ControlModifier | Qt.ShiftModifier)
                self.assertEqual(outline.nodes["target"].parent, "before")
                self.key(window, Qt.Key_Backtab, Qt.ShiftModifier)
                self.assertEqual(self.manuscript(outline), before)
                self.key(window, Qt.Key_Z, Qt.ControlModifier)
                self.assertEqual(outline.nodes["target"].parent, "before")
                self.key(window, Qt.Key_Z, Qt.ControlModifier | Qt.ShiftModifier)
                self.assertEqual(self.manuscript(outline), before)
                self.key(window, Qt.Key_Backtab, Qt.ShiftModifier)
                self.assertEqual(outline.nodes["target"].parent, "root")
                self.assertEqual(outline.nodes["target"].children, ["grand"])

    def test_existing_root_attaches_to_previous_root_and_first_root_is_noop(self):
        for mode in ("vertical", "horizontal"):
            with self.subTest(mode=mode), self.fixture(mode) as window:
                outline = window.outline
                window.view.begin_edit("root", cursor=1)
                before, history = self.manuscript(outline), len(outline._undo)
                self.key(window, Qt.Key_Tab)
                self.assertEqual(self.manuscript(outline), before)
                self.assertEqual(len(outline._undo), history)
                self.assertEqual(self.editor(window).cursorPosition(), 1)
                window.view.begin_edit("other", cursor=2)
                self.key(window, Qt.Key_Tab)
                self.assertEqual(outline.roots, ["root"])
                self.assertEqual(outline.nodes["other"].parent, "root")
                self.assertEqual(outline.nodes["root"].children, ["lead", "branch", "tail", "other"])
                self.assertEqual(outline.nodes["tail"].children, [])
                self.assertEqual(self.editor(window).cursorPosition(), 2)

    def test_tab_ignores_saved_root_toggle_destination_from_older_documents(self):
        for mode in ("vertical", "horizontal"):
            with self.subTest(mode=mode), self.fixture(mode) as window:
                outline = window.outline
                outline.toggle_root_level("target")  # State saved by the old Tab shortcut.
                window.view.rebuild("target", cursor=1)
                previous = outline.to_dict()
                self.assertEqual(previous["root_level_origins"]["target"]["parent_id"], "branch")
                self.key(window, Qt.Key_Tab)
                self.assertEqual(outline.nodes["target"].parent, "root")
                self.assertEqual(outline.nodes["root"].children[-1], "target")
                self.assertNotIn("root_level_origins", outline.to_dict())
                saved = Outline.from_dict(outline.to_dict())
                self.assertEqual(saved.nodes["target"].children, ["grand"])
                self.key(window, Qt.Key_Z, Qt.ControlModifier)
                self.assertEqual(outline.to_dict(), previous)

    def test_indenting_in_zoom_keeps_zoom_and_note_selection(self):
        for mode in ("vertical", "horizontal"):
            with self.subTest(mode=mode), self.fixture(mode, wrapped=True) as window:
                window.zoom("branch")
                window.view.begin_edit("target", "note", cursor=0)
                self.select_utf16(window, True)
                before, editing = self.manuscript(window.outline), self.editing_state(window)
                self.key(window, Qt.Key_Tab)
                self.assertEqual(window.outline.focus_id, "branch")
                self.assertEqual(window.outline.nodes["target"].parent, "before")
                self.assertIn("target", window.view.row_lookup)
                self.assertEqual(self.editing_state(window), editing)
                self.key(window, Qt.Key_Backtab, Qt.ShiftModifier)
                self.assertEqual(window.outline.focus_id, "branch")
                self.assertEqual(self.manuscript(window.outline), before)
                self.assertEqual(self.editing_state(window), editing)

    def test_enter_then_tab_appends_after_existing_children_while_tab_enter_prepends(self):
        for mode, chord in itertools.product(("vertical", "horizontal"), (False, True)):
            with self.subTest(mode=mode, chord=chord), self.fixture(mode, wrapped=True) as window:
                outline = window.outline
                window.view.begin_edit("target", cursor=2)
                before = self.manuscript(outline)
                if chord:
                    QTest.keyPress(self.editor(window), Qt.Key_Tab)
                self.key(window, Qt.Key_Return)
                added = window.view.edit_id
                if chord:
                    QTest.keyRelease(self.editor(window), Qt.Key_Tab)
                    self.app.processEvents()
                    self.assertEqual(outline.nodes["target"].children, [added, "grand"])
                else:
                    self.assertEqual(outline.nodes["branch"].children, ["before", "target", added, "after"])
                    self.assertEqual(outline.nodes[added].parent, "branch")
                    split = self.manuscript(outline)
                    self.key(window, Qt.Key_Tab)
                    self.assertEqual(outline.nodes["target"].children, ["grand", added])
                self.assertEqual(outline.nodes["branch"].children, ["before", "target", "after"])
                self.assertEqual(outline.nodes[added].parent, "target")
                self.assertEqual(outline.nodes["target"].text, "あ😀")
                self.assertEqual(outline.nodes["target"].note, "注😀記の本文")
                self.assertEqual(outline.nodes[added].text, "いうえお")
                self.assertEqual(window.view.edit_id, added)
                self.assertEqual(self.editor(window).cursorPosition(), 0)
                self.key(window, Qt.Key_Z, Qt.ControlModifier)
                if not chord:
                    self.assertEqual(self.manuscript(outline), split)
                    self.key(window, Qt.Key_Z, Qt.ControlModifier)
                self.assertEqual(self.manuscript(outline), before)

    def test_repeated_indent_uses_each_previous_sibling_and_preserves_subtree(self):
        for mode, collapsed in itertools.product(("vertical", "horizontal"), (False, True)):
            with self.subTest(mode=mode, collapsed=collapsed), self.fixture(mode) as window:
                outline = window.outline
                outline.set_collapsed("target", collapsed)
                window.view.rebuild("after", cursor=1)
                before = self.manuscript(outline)
                self.key(window, Qt.Key_Tab)
                self.assertEqual(outline.nodes["branch"].children, ["before", "target"])
                self.assertEqual(outline.nodes["target"].children, ["grand", "after"])
                self.assertFalse(outline.nodes["target"].collapsed)
                self.assertEqual(outline.nodes["after"].parent, "target")
                self.assertEqual(outline.nodes["after"].children, ["after_child"])
                self.assertIn("after_child", window.view.row_lookup)
                self.key(window, Qt.Key_Tab)
                self.assertEqual(outline.nodes["target"].children, ["grand"])
                self.assertEqual(outline.nodes["grand"].children, ["after"])
                self.assertEqual(outline.nodes["after"].parent, "grand")
                self.assertEqual(outline.nodes["after_child"].parent, "after")
                self.assertEqual(self.editor(window).cursorPosition(), 1)
                self.key(window, Qt.Key_Z, Qt.ControlModifier)
                self.key(window, Qt.Key_Z, Qt.ControlModifier)
                self.assertEqual(self.manuscript(outline), before)

    def test_first_nested_sibling_and_zoom_root_do_not_indent(self):
        for mode, zoom in itertools.product(("vertical", "horizontal"), (False, True)):
            with self.subTest(mode=mode, zoom=zoom), self.fixture(mode) as window:
                outline = window.outline
                if zoom:
                    window.zoom("target")  # "before" exists, but is outside the view.
                window.view.begin_edit("target" if zoom else "before", cursor=1)
                before, editing = self.manuscript(outline), self.editing_state(window)
                history = len(outline._undo)
                self.key(window, Qt.Key_Tab)
                self.assertEqual(self.manuscript(outline), before)
                self.assertEqual(self.editing_state(window), editing)
                self.assertEqual(len(outline._undo), history)

    def test_dedicated_shortcut_still_promotes_directly_to_root(self):
        for mode in ("vertical", "horizontal"):
            with self.subTest(mode=mode), self.fixture(mode) as window:
                outline = window.outline
                self.key(window, Qt.Key_Tab)
                self.assertEqual(outline.nodes["target"].parent, "before")
                mods = Qt.AltModifier | (Qt.ControlModifier if sys.platform == "darwin" else Qt.ShiftModifier)
                self.key(window, Qt.Key_Left, mods)
                self.assertEqual(outline.roots, ["root", "target", "other"])
                self.assertIsNone(outline.nodes["target"].parent)
                self.assertEqual(outline.nodes["target"].children, ["grand"])

    def test_control_tab_switches_documents_without_restructuring_either_outline(self):
        for mode in ("vertical", "horizontal"):
            with self.subTest(mode=mode), self.fixture(mode) as window:
                first = window.outline
                window.new_document()
                self.app.processEvents()
                second = window.outline
                window.view.title_edit.insert("別原稿")
                self.app.processEvents()
                window.tabs.setCurrentIndex(0)
                self.app.processEvents()
                before = [self.manuscript(outline) for outline in (first, second)]
                self.key(window, Qt.Key_Tab, Qt.ControlModifier)
                self.assertIs(window.outline, second)
                self.key(window, Qt.Key_Tab, Qt.ControlModifier | Qt.ShiftModifier)
                self.assertIs(window.outline, first)
                self.assertEqual([self.manuscript(outline) for outline in (first, second)], before)


if __name__ == "__main__":
    unittest.main()
