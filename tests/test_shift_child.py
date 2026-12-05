"""A standalone Shift advances one page leader and performs Enter's split."""
import bisect
import copy
from contextlib import contextmanager
import itertools
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5.QtCore import QEvent, QPoint, Qt
from PyQt5.QtGui import QFocusEvent, QInputMethodEvent, QKeyEvent
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication

from pomera.app import MainWindow
from pomera.model import Node, Outline
from pomera.storage import AtomicStore


class ShiftChildTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    @contextmanager
    def fixture(self, mode, wrap=False, count=4):
        outline = Outline()
        outline.nodes = {str(i): Node(str(i), "あ😀いうえお" if i == count - 1 else "親" + str(i),
                                     parent=str(i - 1) if i else None,
                                     children=[str(i + 1)] if i + 1 < count else []) for i in range(count)}
        outline.roots = ["0"]
        outline.selected_id = str(count - 1)
        outline.appearance = {"font_size": 16, "writing_mode": mode, "wrap_lines": wrap}
        with tempfile.TemporaryDirectory() as directory:
            window = MainWindow(outline, AtomicStore(Path(directory) / "outline.json"))
            window.resize(1000, 800)
            window.show()
            window.activateWindow()
            self.app.processEvents()
            window.sleep_controller.timer.stop()
            window.view.begin_edit(str(count - 1), cursor=2)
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

    @staticmethod
    def bar(window):
        return window.view.horizontalScrollBar() if window.writing_mode == "vertical" else window.view.verticalScrollBar()

    def leader(self, window):
        view = window.view
        row = max(0, min(len(view.rows) - 1, bisect.bisect_right(view.offsets, self.bar(window).value() + 16) - 1))
        return view.rows[row][0]

    def shift(self, window):
        editor = window.view.title_edit if window.view.edit_field == "text" else window.view.note_edit
        QTest.keyClick(editor, Qt.Key_Shift)
        self.app.processEvents()

    def assert_caret_visible(self, window):
        editor = window.view.title_edit
        rect = editor.caret_rect() if window.writing_mode == "vertical" else editor.cursorRect()
        self.assertTrue(window.view.viewport().rect().contains(rect.translated(editor.pos())), rect)

    def test_release_splits_text_and_hides_only_one_leading_item(self):
        for mode, wrap, pos in itertools.product(("vertical", "horizontal"), (False, True), (0, 2, 6)):
            with self.subTest(mode=mode, wrap=wrap, pos=pos), self.fixture(mode, wrap) as window:
                view, outline = window.view, window.outline
                view.begin_edit("3", cursor=pos)
                text = outline.nodes["3"].text
                before = copy.deepcopy(outline.to_dict()["nodes"])
                self.assertEqual(self.leader(window), "0")
                QTest.keyPress(view.title_edit, Qt.Key_Shift)
                self.assertEqual(outline.to_dict()["nodes"], before)
                QTest.keyRelease(view.title_edit, Qt.Key_Shift)
                self.app.processEvents()
                child = view.edit_id
                self.assertEqual(outline.nodes[child].parent, "3")
                self.assertEqual(outline.nodes["3"].parent, "2")
                self.assertEqual(outline.nodes["3"].text, text[:pos])
                self.assertEqual(outline.nodes[child].text, text[pos:])
                self.assertEqual(view.title_edit.cursorPosition(), 0)
                self.assertEqual(outline.roots, ["0"])
                self.assertEqual(self.leader(window), "1")
                self.assertNotEqual(self.leader(window), child)
                self.assert_caret_visible(window)

    def test_plain_enter_keeps_existing_page_behavior(self):
        for mode in ("vertical", "horizontal"):
            with self.subTest(mode=mode), self.fixture(mode) as window:
                QTest.keyClick(window.view.title_edit, Qt.Key_Return)
                self.app.processEvents()
                self.assertEqual(window.outline.nodes[window.view.edit_id].parent, "3")
                self.assertEqual(self.leader(window), "0")

    def test_starts_from_current_page_and_advances_once_per_separate_press(self):
        for mode in ("vertical", "horizontal"):
            with self.subTest(mode=mode), self.fixture(mode) as window:
                window.view.begin_edit("1", cursor=0, reanchor=True)
                window.view.begin_edit("3", cursor=6)
                parent = "3"
                for leader in ("2", "3"):
                    self.shift(window)
                    child = window.view.edit_id
                    self.assertEqual(window.outline.nodes[child].parent, parent)
                    self.assertEqual(self.leader(window), leader)
                    self.assert_caret_visible(window)
                    parent = child

    def test_single_item_advances_to_its_new_child(self):
        for mode in ("vertical", "horizontal"):
            with self.subTest(mode=mode), self.fixture(mode, count=1) as window:
                self.shift(window)
                child = window.view.edit_id
                self.assertEqual(self.leader(window), child)
                self.assertEqual(window.outline.nodes[child].parent, "0")

    def test_folded_parent_keeps_existing_children_and_undo_redo(self):
        for mode in ("vertical", "horizontal"):
            with self.subTest(mode=mode), self.fixture(mode) as window:
                outline, view = window.outline, window.view
                outline.nodes["2"].collapsed = True
                view.rebuild("2", cursor=1)
                before = copy.deepcopy(outline.to_dict()["nodes"])
                history = len(outline._undo)
                self.shift(window)
                child = view.edit_id
                self.assertEqual(outline.nodes["2"].children, [child, "3"])
                self.assertEqual(self.leader(window), "1")
                self.assertEqual(len(outline._undo), history + 1)
                after = copy.deepcopy(outline.to_dict()["nodes"])
                window.mutate(outline.undo)
                self.assertEqual(outline.to_dict()["nodes"], before)
                window.mutate(outline.redo)
                self.assertEqual(outline.to_dict()["nodes"], after)

    def test_repeat_notifications_create_only_one_child_on_final_release(self):
        for mode in ("vertical", "horizontal"):
            with self.subTest(mode=mode), self.fixture(mode) as window:
                editor = window.view.title_edit
                QTest.keyPress(editor, Qt.Key_Shift)
                for _ in range(4):
                    for kind in (QEvent.KeyRelease, QEvent.KeyPress):
                        self.app.sendEvent(editor, QKeyEvent(kind, Qt.Key_Shift, Qt.ShiftModifier, "", True))
                self.assertEqual(len(window.outline.nodes), 4)
                QTest.keyRelease(editor, Qt.Key_Shift)
                self.assertEqual(len(window.outline.nodes), 5)

    def test_shift_combinations_never_add_an_extra_child(self):
        for mode, key in itertools.product(("vertical", "horizontal"),
                                          (Qt.Key_A, Qt.Key_Left, Qt.Key_Right, Qt.Key_Up, Qt.Key_Down,
                                           Qt.Key_Return, Qt.Key_Tab, Qt.Key_Control)):
            with self.subTest(mode=mode, key=key), self.fixture(mode) as window:
                QTest.keyClick(window.view.title_edit, key, Qt.ShiftModifier)
                self.app.processEvents()
                self.assertEqual(len(window.outline.nodes), 4)
                if key == Qt.Key_Return:
                    self.assertEqual(window.view.edit_field, "note")

    def test_key_held_before_shift_and_note_field_are_not_standalone_shift(self):
        for mode in ("vertical", "horizontal"):
            with self.subTest(mode=mode), self.fixture(mode) as window:
                editor = window.view.title_edit
                QTest.keyPress(editor, Qt.Key_A)
                QTest.keyPress(editor, Qt.Key_Shift)
                QTest.keyRelease(editor, Qt.Key_Shift)
                QTest.keyRelease(editor, Qt.Key_A)
                self.assertEqual(len(window.outline.nodes), 4)
                window.view.begin_edit("3", "note", cursor=0)
                self.shift(window)
                self.assertEqual(len(window.outline.nodes), 4)
                self.assertEqual(window.outline.nodes["3"].note, "")

    def test_ime_before_or_during_shift_does_not_create_child(self):
        for mode, first in itertools.product(("vertical", "horizontal"), (True, False)):
            with self.subTest(mode=mode, preedit_first=first), self.fixture(mode) as window:
                editor = window.view.title_edit
                before = copy.deepcopy(window.outline.to_dict()["nodes"])
                if first:
                    self.app.sendEvent(editor, QInputMethodEvent("変換中", []))
                QTest.keyPress(editor, Qt.Key_Shift)
                if not first:
                    self.app.sendEvent(editor, QInputMethodEvent("変換中", []))
                QTest.keyRelease(editor, Qt.Key_Shift)
                self.assertEqual(window.outline.to_dict()["nodes"], before)

    def test_shift_with_clicking_another_item_does_not_create_child_on_release(self):
        for mode in ("vertical", "horizontal"):
            with self.subTest(mode=mode), self.fixture(mode) as window:
                view = window.view
                point = view.field_rects(0)[0].center() if mode == "vertical" else QPoint(80, 26)
                QTest.keyPress(view.title_edit, Qt.Key_Shift)
                QTest.mouseClick(view.viewport(), Qt.LeftButton, Qt.ShiftModifier, point)
                self.assertEqual(view.edit_id, "0")
                QTest.keyRelease(view.title_edit, Qt.Key_Shift)
                self.assertEqual(len(window.outline.nodes), 4)

    def test_focus_loss_and_resume_cancel_pending_shift(self):
        for mode, action in itertools.product(("vertical", "horizontal"), ("focus", "resume")):
            with self.subTest(mode=mode, action=action), self.fixture(mode) as window:
                view, editor = window.view, window.view.title_edit
                QTest.keyPress(editor, Qt.Key_Shift)
                if action == "focus":
                    self.app.sendEvent(editor, QFocusEvent(QEvent.FocusOut, Qt.OtherFocusReason))
                else:
                    with patch.object(window.brightness_controller, "restore_after_wake"):
                        window._resume_after_system_sleep()
                QTest.keyRelease(editor, Qt.Key_Shift)
                self.assertEqual(len(window.outline.nodes), 4)
                self.assertFalse(view._shift_held)


if __name__ == "__main__":
    unittest.main()
