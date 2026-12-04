"""Viewport panning and branch folding have distinct keyboard commands."""
import copy
import itertools
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import call, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5.QtCore import QEvent, QPoint, Qt
from PyQt5.QtGui import QInputMethodEvent, QKeyEvent, QTextCursor
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QDialog, QLineEdit, QMenu

from pomera.app import MainWindow
from pomera.model import Outline
from pomera.storage import AtomicStore


class ScrollFoldKeyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.outline = Outline()
        self.outline.appearance = {"font_size": 16, "writing_mode": "horizontal"}
        self.first = self.outline.selected_id
        self.outline.set_text(self.first, "あ😀いうえお" * 100)
        self.outline.set_note(self.first, "か😀きくけこ" * 100)
        self.child = self.outline.add_after(self.first, "折りたたむ子")
        self.outline.indent(self.child)
        previous = self.first
        for index in range(20):
            previous = self.outline.add_after(previous, "別の項目 " + str(index))
            # A deep staircase creates outer vertical overflow in vertical
            # writing; long text alone scrolls inside its fixed field.
            self.outline.indent(previous)
        self.window = MainWindow(self.outline, AtomicStore(Path(self.temp.name) / "outline.json"))
        self.window.resize(800, 440)
        self.window.show()
        self.window.activateWindow()
        self.window.view.begin_edit(self.first, cursor=0)
        self.app.processEvents()
        for method in ("critical", "warning", "information"):
            mocked = patch("pomera.app.QMessageBox." + method)
            mocked.start()
            self.addCleanup(mocked.stop)

    def tearDown(self):
        if self.window.view.composing:
            self.app.sendEvent(self.editor(), QInputMethodEvent())
        self.window.close()
        self.window.deleteLater()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)
        self.temp.cleanup()

    @property
    def view(self):
        return self.window.view

    def editor(self):
        return self.view.title_edit if self.view.edit_field == "text" else self.view.note_edit

    def key(self, key, modifiers=Qt.NoModifier, target=None):
        target = target or self.editor()
        target.setFocus()
        QTest.keyClick(target, key, modifiers)
        self.app.processEvents()

    def select(self, anchor=5, position=1):
        cursor = self.editor().textCursor()
        cursor.setPosition(anchor)
        cursor.setPosition(position, QTextCursor.KeepAnchor)
        self.editor().setTextCursor(cursor)
        self.app.processEvents()

    def editing_state(self):
        cursor = self.editor().textCursor()
        return (self.view.edit_id, self.view.edit_field,
                cursor.position(), cursor.anchor(), cursor.selectedText())

    def test_ctrl_arrows_pan_one_outer_step_preserving_edit_state_and_bounds(self):
        for mode, field in itertools.product(("horizontal", "vertical"), ("text", "note")):
            with self.subTest(mode=mode, field=field):
                self.window.set_writing_mode(mode)
                self.view.begin_edit(self.first, field, cursor=0)
                self.select()
                bar = self.view.verticalScrollBar()
                step = bar.singleStep()
                self.assertGreater(bar.maximum(), 4 * step)
                bar.setValue(2 * step)
                self.app.processEvents()
                editing, document = self.editing_state(), self.outline.to_dict()
                horizontal = self.view.horizontalScrollBar().value()
                history = copy.deepcopy((self.outline._undo, self.outline._redo))
                for key, expected in ((Qt.Key_Down, 3 * step), (Qt.Key_Up, 2 * step)):
                    self.key(key, Qt.ControlModifier)
                    self.assertEqual(bar.value(), expected)
                    self.assertEqual(self.view.horizontalScrollBar().value(), horizontal)
                    self.assertEqual(self.editing_state(), editing)
                    self.assertEqual(self.outline.to_dict(), document)
                    self.assertEqual((self.outline._undo, self.outline._redo), history)
                for edge, key in ((0, Qt.Key_Up), (bar.maximum(), Qt.Key_Down)):
                    bar.setValue(edge)
                    self.key(key, Qt.ControlModifier)
                    self.assertEqual(bar.value(), edge)
                    self.assertEqual(self.editing_state(), editing)
                    self.assertEqual(self.outline.to_dict(), document)

    def test_f6_toggles_branch_without_losing_field_caret_or_selection(self):
        for mode, field, selection in itertools.product(
                ("horizontal", "vertical"), ("text", "note"), (False, True)):
            with self.subTest(mode=mode, field=field, selection=selection):
                self.window.set_writing_mode(mode)
                self.view.begin_edit(self.first, field, cursor=0)
                self.select(5, 1) if selection else self.select(3, 3)
                editing = self.editing_state()
                before = self.outline.to_dict()
                self.assertIn(self.child, self.view.row_lookup)
                for collapsed in (True, False):
                    self.key(Qt.Key_F6)
                    self.assertEqual(self.outline.nodes[self.first].collapsed, collapsed)
                    self.assertEqual(self.child in self.view.row_lookup, not collapsed)
                    self.assertEqual(self.editing_state(), editing)
                    self.assertIn(self.child, self.outline.nodes)
                    self.assertEqual(self.outline.nodes[self.child].parent, self.first)
                self.assertEqual(self.outline.to_dict(), before)

    def test_f6_repeat_does_not_fold_again_until_new_press(self):
        QTest.keyPress(self.editor(), Qt.Key_F6)
        self.app.processEvents()
        self.assertTrue(self.outline.nodes[self.first].collapsed)
        for unused in range(3):
            for kind in (QEvent.KeyRelease, QEvent.KeyPress):
                self.app.sendEvent(self.editor(), QKeyEvent(kind, Qt.Key_F6, Qt.NoModifier, "", True))
            self.app.processEvents()
            self.assertTrue(self.outline.nodes[self.first].collapsed)
        QTest.keyRelease(self.editor(), Qt.Key_F6)
        self.key(Qt.Key_F6)
        self.assertFalse(self.outline.nodes[self.first].collapsed)

    def test_f6_does_nothing_on_leaf_or_zoom_root(self):
        for mode in ("horizontal", "vertical"):
            self.window.zoom(None)
            self.window.set_writing_mode(mode)
            self.view.begin_edit(self.child, cursor=0)
            before, history = self.outline.to_dict(), copy.deepcopy(self.outline._undo)
            self.key(Qt.Key_F6)
            self.assertEqual(self.outline.to_dict(), before)
            self.assertEqual(self.outline._undo, history)
            self.window.zoom(self.first)
            self.view.begin_edit(self.first, cursor=0)
            before, history = self.outline.to_dict(), copy.deepcopy(self.outline._undo)
            self.key(Qt.Key_F6)
            self.assertEqual(self.outline.to_dict(), before)
            self.assertEqual(self.outline._undo, history)
            self.assertIn(self.child, self.view.row_lookup)

    def test_composition_excludes_panning_and_folding_without_forced_commit(self):
        for mode, field in itertools.product(("horizontal", "vertical"), ("text", "note")):
            with self.subTest(mode=mode, field=field):
                self.window.set_writing_mode(mode)
                self.view.begin_edit(self.first, field, cursor=0)
                self.app.sendEvent(self.editor(), QInputMethodEvent("へんかん", []))
                self.app.processEvents()
                self.assertTrue(self.view.composing)
                before = self.outline.to_dict()
                bar = self.view.verticalScrollBar()
                scroll = bar.value()
                with patch.object(QApplication.inputMethod(), "commit") as commit:
                    for key, modifiers in ((Qt.Key_F6, Qt.NoModifier),
                                           (Qt.Key_Down, Qt.ControlModifier),
                                           (Qt.Key_Up, Qt.ControlModifier)):
                        self.key(key, modifiers)
                        self.assertEqual(self.outline.to_dict(), before)
                        self.assertEqual(bar.value(), scroll)
                        self.assertTrue(self.view.composing)
                    commit.assert_not_called()
                self.app.sendEvent(self.editor(), QInputMethodEvent())

    def test_dialog_and_popup_keys_do_not_pan_or_fold_the_document(self):
        before = self.outline.to_dict()
        bar = self.view.verticalScrollBar()
        bar.setValue(bar.singleStep() * 2)
        scroll = bar.value()
        for modal in (False, True):
            dialog = QDialog(self.window)
            dialog.setModal(modal)
            field = QLineEdit(dialog)
            dialog.show()
            dialog.activateWindow()
            self.app.processEvents()
            try:
                self.key(Qt.Key_F6, target=field)
                self.key(Qt.Key_Down, Qt.ControlModifier, target=field)
                self.assertEqual(self.outline.to_dict(), before)
                self.assertEqual(bar.value(), scroll)
            finally:
                dialog.close()
                dialog.deleteLater()
                self.window.activateWindow()
                self.app.processEvents()
        menu = QMenu(self.window)
        menu.addAction("操作")
        menu.popup(self.window.mapToGlobal(QPoint(20, 20)))
        self.app.processEvents()
        try:
            self.assertIs(self.app.activePopupWidget(), menu)
            self.key(Qt.Key_F6, target=menu)
            self.key(Qt.Key_Down, Qt.ControlModifier, target=menu)
            self.assertEqual(self.outline.to_dict(), before)
            self.assertEqual(bar.value(), scroll)
        finally:
            menu.close()
            menu.deleteLater()
            self.app.processEvents()

    def test_modified_f6_and_ctrl_shift_do_not_use_scroll_or_fold_commands(self):
        for mode in ("horizontal", "vertical"):
            self.window.set_writing_mode(mode)
            self.view.begin_edit(self.first, cursor=0)
            with patch.object(self.view, "pan_vertical") as pan:
                for modifiers in (Qt.ShiftModifier, Qt.ControlModifier, Qt.AltModifier, Qt.MetaModifier):
                    self.key(Qt.Key_F6, modifiers)
                    self.assertFalse(self.outline.nodes[self.first].collapsed)
                for key in (Qt.Key_Up, Qt.Key_Down):
                    self.key(key, Qt.ControlModifier | Qt.ShiftModifier)
                pan.assert_not_called()
            self.assertFalse(self.outline.nodes[self.first].collapsed)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Brightness shortcut is Linux-only")
    def test_ctrl_alt_arrows_keep_brightness_shortcuts(self):
        for mode in ("horizontal", "vertical"):
            self.window.set_writing_mode(mode)
            with patch.object(self.window.brightness_controller, "change") as brightness, \
                    patch.object(self.view, "pan_vertical") as pan:
                self.key(Qt.Key_Up, Qt.ControlModifier | Qt.AltModifier)
                self.key(Qt.Key_Down, Qt.ControlModifier | Qt.AltModifier)
                self.assertEqual(brightness.call_args_list, [call(10), call(-10)])
                pan.assert_not_called()
            self.assertFalse(self.outline.nodes[self.first].collapsed)

    def test_vertical_alt_arrows_still_pan(self):
        self.window.set_writing_mode("vertical")
        self.view.begin_edit(self.first, cursor=0)
        self.select()
        bar = self.view.verticalScrollBar()
        step = bar.singleStep()
        bar.setValue(step * 2)
        editing = self.editing_state()
        self.key(Qt.Key_Down, Qt.AltModifier)
        self.assertEqual(bar.value(), step * 3)
        self.key(Qt.Key_Up, Qt.AltModifier)
        self.assertEqual(bar.value(), step * 2)
        self.assertEqual(self.editing_state(), editing)

    def test_f6_does_not_modify_canvas_selection_or_draft(self):
        self.assertTrue(self.window.new_document(kind="thinkdraw"))
        view = self.view
        node = self.window.outline.create_text("図の文章", 100, 90)
        view.rebuild()
        view._select_keyboard(node)
        before = self.window.outline.to_dict()
        self.key(Qt.Key_F6, target=view)
        view._start_edit(node_id=node)
        draft = dict(view._draft)
        self.key(Qt.Key_F6, target=view.editor)
        self.assertEqual(view._draft, draft)
        self.assertEqual(self.window.outline.to_dict(), before)


if __name__ == "__main__":
    unittest.main()
