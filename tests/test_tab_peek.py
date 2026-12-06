"""Toggleable document tabs must not relayout or edit the manuscript."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5.QtCore import QEvent, QPoint, Qt
from PyQt5.QtGui import QInputMethodEvent, QKeyEvent
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QDialog, QToolTip

from pomera.app import MainWindow
from pomera.model import Outline
from pomera.storage import AtomicStore


class TabPeekTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        outline = Outline()
        self.first = outline.selected_id
        outline.set_text(self.first, "長い本文を読む" * 80)
        outline.set_note(self.first, "長い補足" * 80)
        outline.add_after(self.first, "次の項目")
        outline.selected_id = self.first
        outline.appearance = {"font_size": 16, "writing_mode": "horizontal"}
        store = AtomicStore(Path(self.temp.name) / "outline.json")
        store.save(outline)
        self.window = MainWindow(outline, store)
        self.window.resize(800, 440)
        self.window.show()
        self.window.activateWindow()
        self.app.processEvents()
        self.window.timer.stop()
        self.window.sleep_controller.timer.stop()
        self.window.view.begin_edit(self.first, cursor=0)
        self.errors = patch("pomera.app.QMessageBox.critical").start()
        self.addCleanup(patch.stopall)

    def tearDown(self):
        self.window.command_menu.close()
        for state in self.window._tab_states:
            view = state.view
            if view is not None and view.composing:
                editor = view.editor if hasattr(view, "editor") else (
                    view.title_edit if view.edit_field == "text" else view.note_edit)
                self.app.sendEvent(editor, QInputMethodEvent())
        self.window.close()
        self.window.deleteLater()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)
        self.temp.cleanup()

    @property
    def editor(self):
        view = self.window.view
        return view.title_edit if view.edit_field == "text" else view.note_edit

    def press(self):
        QTest.keyPress(self.editor, Qt.Key_F3)

    def release(self):
        QTest.keyRelease(self.editor, Qt.Key_F3)

    def toggle(self):
        QTest.keyClick(self.editor, Qt.Key_F3)

    def assert_hidden(self):
        self.assertFalse(self.window.tab_strip.isVisible())
        self.assertFalse(self.window.tab_peek.active)

    def snapshot(self):
        view, editor = self.window.view, self.editor
        cursor = editor.textCursor()
        return (self.window.stack.geometry(), view.viewport().geometry(), editor.geometry(),
                cursor.position(), cursor.anchor(), view.edit_field, view.edit_id,
                view.horizontalScrollBar().value(), view.verticalScrollBar().value(),
                dict(view._item_scroll), tuple(view.offsets), self.app.focusWidget())

    def test_immediate_overlay_preserves_layout_selection_and_scroll(self):
        for fullscreen in (False, True):
            self.window.showFullScreen() if fullscreen else self.window.showNormal()
            for mode in ("horizontal", "vertical"):
                self.window.set_writing_mode(mode)
                for wrapped in (False, True):
                    self.window.set_wrap_lines(wrapped)
                    for field in ("text", "note"):
                        with self.subTest(fullscreen=fullscreen, mode=mode, wrapped=wrapped, field=field):
                            self.window.view.begin_edit(self.first, field, cursor=200)
                            self.editor.setSelection(200, 3)
                            self.app.processEvents()
                            before = self.snapshot()
                            document = self.window.outline.to_dict()
                            self.assert_hidden()
                            self.press()
                            # No timer or event-loop turn is needed to reveal it.
                            self.assertTrue(self.window.tab_strip.isVisible())
                            self.assertEqual(self.window.tab_strip.width(), self.window.centralWidget().width())
                            self.assertEqual(self.snapshot(), before)
                            self.app.processEvents()
                            self.assertEqual(self.snapshot(), before)
                            self.release()
                            self.assertTrue(self.window.tab_strip.isVisible())
                            self.assertEqual(self.snapshot(), before)
                            self.toggle()
                            self.assert_hidden()
                            self.app.processEvents()
                            self.assertEqual(self.snapshot(), before)
                            self.assertEqual(self.window.outline.to_dict(), document)

    def test_tab_shortcuts_keep_visible_until_f3_in_new_editor(self):
        self.window.new_document()
        self.window.view.title_edit.insert("別の原稿")
        self.window.save()
        self.window.tabs.setCurrentIndex(0)
        self.app.processEvents()
        before = [state.outline.to_dict() for state in self.window._tab_states]
        old_editor = self.editor
        self.toggle()
        QTest.keyClick(old_editor, Qt.Key_Tab)
        self.app.processEvents()
        self.assertEqual(self.window._active_index, 1)
        self.assertIsNot(self.editor, old_editor)
        self.assertTrue(self.window.tab_strip.isVisible())
        QTest.keyClick(self.editor, Qt.Key_Tab, Qt.ShiftModifier)
        self.assertEqual(self.window._active_index, 0)
        self.assertTrue(self.window.tab_strip.isVisible())
        QTest.keyClick(self.editor, Qt.Key_Tab)
        self.assertEqual(self.window._active_index, 1)
        self.toggle()
        self.assert_hidden()
        self.assertEqual([state.outline.to_dict() for state in self.window._tab_states], before)
        self.assertFalse(self.window.view._tab_held)
        QTest.keyClick(self.editor, Qt.Key_Tab, Qt.ControlModifier)
        self.assertEqual(self.window._active_index, 0)
        self.assert_hidden()

    def test_alt_tab_toggles_recent_tabs_without_editing_and_hides_on_release(self):
        self.window.new_document()
        self.window.view.title_edit.insert('別の原稿')
        self.window.save()
        self.window.tabs.setCurrentIndex(0)
        for mode in ('horizontal','vertical'):
            self.window.set_writing_mode(mode)
            for wrap in (False,True):
                self.window.set_wrap_lines(wrap)
                for field in ('text','note'):
                    self.window.view.begin_edit(self.first,field,cursor=3)
                    before=[state.outline.to_dict() for state in self.window._tab_states]
                    QTest.keyClick(self.editor,Qt.Key_Tab,Qt.AltModifier)
                    self.assertEqual(self.window._active_index,1)
                    QTest.keyClick(self.editor,Qt.Key_Tab,Qt.AltModifier)
                    self.assertEqual(self.window._active_index,0)
                    self.assertEqual([state.outline.to_dict() for state in self.window._tab_states],before)
                    self.assertFalse(self.window.view._tab_held)
                    self.assert_hidden()
        self.toggle()
        QTest.keyClick(self.editor,Qt.Key_Tab,Qt.AltModifier)
        self.assertEqual(self.window._active_index,1)
        self.assertTrue(self.window.tab_strip.isVisible())

    def test_alt_tab_from_canvas_editor_and_save_failure_keeps_current_tab(self):
        w=self.window
        w.new_document(kind='thinkdraw')
        view=w.view
        node=w.outline.create_text('配置と文章を保持する',100,90)
        view.rebuild();view._start_edit(node_id=node)
        before=w.outline.to_dict()
        QTest.keyClick(view.editor,Qt.Key_Tab,Qt.AltModifier)
        self.assertEqual(w._active_index,0)
        QTest.keyClick(self.editor,Qt.Key_Tab,Qt.AltModifier)
        self.assertEqual(w._active_index,1)
        self.assertEqual(w.outline.to_dict(),before)
        w.tabs.setCurrentIndex(0)
        w.outline.set_text(self.first,'未保存の文章');w.view.rebuild(self.first);w.changed()
        with patch.object(w.store,'save',side_effect=OSError('full')):
            QTest.keyClick(self.editor,Qt.Key_Tab,Qt.AltModifier)
        self.assertEqual(w._active_index,0)
        self.assertTrue(w.dirty)
        self.assertEqual(w.outline.nodes[self.first].text,'未保存の文章')

    def test_plain_arrows_switch_tabs_without_moving_text_carets(self):
        for mode in ("horizontal", "vertical"):
            self.window.set_writing_mode(mode)
            self.window.view.begin_edit(self.first, "note", cursor=40)
            self.editor.setSelection(40, 3)
            self.app.processEvents()
            first_cursor = self.editor.textCursor()
            first_selection = (first_cursor.position(), first_cursor.anchor())
            first_scroll = dict(self.window.view._item_scroll)
            if self.window.tabs.count() == 1:
                self.window.new_document()
                self.window.view.title_edit.insert("別の文章も保持する")
                self.window.save()
            else:
                self.window.tabs.setCurrentIndex(1)
            self.window.set_writing_mode(mode)
            self.window.view.title_edit.setCursorPosition(5)
            self.window.save()
            self.window.tabs.setCurrentIndex(0)
            before = [state.outline.to_dict() for state in self.window._tab_states]
            self.toggle()
            QTest.keyClick(self.editor, Qt.Key_Left)  # Clamp at the first tab.
            self.assertEqual(self.window._active_index, 0)
            self.assertTrue(self.window.tab_strip.isVisible())
            QTest.keyClick(self.editor, Qt.Key_Right)
            self.assertEqual(self.window._active_index, 1)
            self.assertEqual(self.editor.cursorPosition(), 5)
            QTest.keyClick(self.editor, Qt.Key_Right)  # Clamp at the last tab.
            self.assertEqual(self.window._active_index, 1)
            self.assertEqual(self.editor.cursorPosition(), 5)
            QTest.keyClick(self.editor, Qt.Key_Left)
            self.assertEqual(self.window._active_index, 0)
            cursor = self.editor.textCursor()
            self.assertEqual((cursor.position(), cursor.anchor()), first_selection)
            self.assertEqual(self.window.view._item_scroll, first_scroll)
            self.assertTrue(self.window.tab_strip.isVisible())
            self.assertEqual([state.outline.to_dict() for state in self.window._tab_states], before)
            self.toggle()
            self.assert_hidden()

    def test_single_tab_arrows_are_consumed_and_editing_returns_after_close(self):
        self.window.view.begin_edit(self.first, cursor=10)
        before = self.snapshot()
        document = self.window.outline.to_dict()
        self.toggle()
        for key in (Qt.Key_Left, Qt.Key_Right):
            QTest.keyClick(self.editor, key)
            self.assertEqual(self.window._active_index, 0)
            self.assertEqual(self.snapshot(), before)
            self.assertEqual(self.window.outline.to_dict(), document)
        self.toggle()
        self.assert_hidden()
        QTest.keyClick(self.editor, Qt.Key_Left)
        self.assertEqual(self.editor.cursorPosition(), 9)
        self.toggle()
        QTest.keyClick(self.editor, Qt.Key_Escape)
        self.assert_hidden()
        QTest.keyClick(self.editor, Qt.Key_Right)
        self.assertEqual(self.editor.cursorPosition(), 10)

    def test_canvas_arrows_switch_manuscripts_without_moving_canvas_selection(self):
        self.window.new_document(kind="thinkdraw")
        view = self.window.view
        node = self.window.outline.create_text("そのままの配置", 100, 90)
        view.rebuild()
        view._select_keyboard(node)
        before = self.window.outline.to_dict()
        QTest.keyClick(view, Qt.Key_F3)
        self.assertTrue(self.window.tab_strip.isVisible())
        QTest.keyClick(view, Qt.Key_Left)
        self.assertEqual(self.window._active_index, 0)
        QTest.keyClick(self.editor, Qt.Key_Right)
        self.assertEqual(self.window._active_index, 1)
        self.assertEqual(self.window.outline.to_dict(), before)
        self.assertEqual(view.selection, {node})
        QTest.keyClick(view, Qt.Key_F3)
        self.assert_hidden()

    def test_enter_confirms_selected_tab_without_editing_text_or_note(self):
        self.window.new_document()
        second = self.window.outline.selected_id
        self.window.outline.set_text(second, "選んだ原稿の本文")
        self.window.outline.set_note(second, "選んだ原稿のノート")
        self.window.view.rebuild(second)
        self.window.save()
        for mode in ("horizontal", "vertical"):
            self.window.set_writing_mode(mode)
            for field in ("text", "note"):
                for key, modifiers in ((Qt.Key_Return, Qt.NoModifier), (Qt.Key_Enter, Qt.KeypadModifier)):
                    with self.subTest(mode=mode, field=field, key=key):
                        self.window.view.begin_edit(second, field, cursor=3)
                        self.editor.setSelection(3, 2)
                        self.window.tabs.setCurrentIndex(0)
                        self.toggle()
                        QTest.keyClick(self.editor, Qt.Key_Right)
                        self.assertEqual(self.window._active_index, 1)
                        before = self.snapshot()
                        document = self.window.outline.to_dict()
                        QTest.keyClick(self.editor, key, modifiers)
                        self.assert_hidden()
                        self.assertEqual(self.window._active_index, 1)
                        self.assertEqual(self.snapshot(), before)
                        self.assertEqual(self.window.outline.to_dict(), document)

    def test_confirming_enter_repeat_is_consumed_until_release(self):
        self.window.view.begin_edit(self.first, cursor=10)
        before = self.window.outline.to_dict()
        self.toggle()
        QTest.keyPress(self.editor, Qt.Key_Return)
        self.assert_hidden()
        for kind in (QEvent.KeyRelease, QEvent.KeyPress, QEvent.KeyPress):
            self.app.sendEvent(self.editor, QKeyEvent(kind, Qt.Key_Return, Qt.NoModifier, "", True))
        self.assertEqual(self.window.outline.to_dict(), before)
        QTest.keyRelease(self.editor, Qt.Key_Return)
        QTest.keyClick(self.editor, Qt.Key_Return)
        self.assertNotEqual(self.window.outline.to_dict(), before)

    def test_enter_closes_tabs_without_starting_canvas_edit(self):
        self.window.new_document(kind="thinkdraw")
        view = self.window.view
        node = self.window.outline.create_text("キャンバスの文字", 100, 90)
        view.rebuild()
        view._select_keyboard(node)
        before = self.window.outline.to_dict()
        for key in (Qt.Key_Return, Qt.Key_Enter):
            QTest.keyClick(view, Qt.Key_F3)
            QTest.keyClick(view, key)
            self.assert_hidden()
            self.assertEqual(self.window.outline.to_dict(), before)
            self.assertEqual(view.selection, {node})
            self.assertFalse(view.editor.isVisible())

    def test_auto_repeat_does_not_hide_or_reopen_cancelled_overlay(self):
        self.press()
        for kind in (QEvent.KeyRelease, QEvent.KeyPress):
            self.app.sendEvent(self.editor, QKeyEvent(kind, Qt.Key_F3, Qt.NoModifier, "", True))
            self.assertTrue(self.window.tab_strip.isVisible())
        self.app.sendEvent(self.window, QEvent(QEvent.WindowDeactivate))
        self.assert_hidden()
        self.app.sendEvent(self.editor, QKeyEvent(QEvent.KeyPress, Qt.Key_F3, Qt.NoModifier, "", True))
        self.assert_hidden()
        self.release()
        self.press()
        self.assertTrue(self.window.tab_strip.isVisible())
        self.release()

    def test_modal_closes_tabs_and_its_f3_does_not_reopen_them(self):
        dialog = QDialog(self.window)
        try:
            self.toggle()
            self.assertTrue(self.window.tab_strip.isVisible())
            dialog.setModal(True)
            dialog.show()
            self.app.processEvents()
            self.assert_hidden()
            QTest.keyClick(dialog, Qt.Key_F3)
            self.assert_hidden()
        finally:
            dialog.close()
            dialog.deleteLater()

    def test_deactivation_hide_and_resume_clear_overlay(self):
        for target, kind in ((self.window, QEvent.WindowDeactivate),
                             (self.app, QEvent.ApplicationDeactivate)):
            self.press()
            self.assertTrue(self.window.tab_strip.isVisible())
            self.app.sendEvent(target, QEvent(kind))
            self.assert_hidden()
        self.press()
        self.window.hide()
        self.window.show()
        self.app.processEvents()
        self.assert_hidden()
        self.press()
        self.window.desktop_controller.resumed.emit()
        self.assert_hidden()
        self.app.processEvents()
        self.assert_hidden()

    def test_preedit_is_preserved_and_has_priority(self):
        for mode in ("horizontal", "vertical"):
            self.window.set_writing_mode(mode)
            editor = self.editor
            before = self.window.outline.to_dict()
            self.press()
            # Empty focus/IME reset notifications are not new composition.
            self.app.sendEvent(editor, QInputMethodEvent())
            self.assertTrue(self.window.tab_strip.isVisible())
            self.app.sendEvent(editor, QInputMethodEvent("へんかん", []))
            self.assert_hidden()
            self.assertTrue(self.window.view.composing)
            self.release()
            self.press()
            self.assert_hidden()
            self.assertTrue(self.window.view.composing)
            self.assertEqual(self.window.outline.to_dict(), before)
            self.release()
            self.app.sendEvent(editor, QInputMethodEvent())

    def test_ctrl_shortcuts_and_modified_f3_do_not_reveal_tabs(self):
        editor = self.editor
        QTest.keyPress(editor, Qt.Key_Control)
        self.assert_hidden()
        QTest.keyClick(editor, Qt.Key_C, Qt.ControlModifier)
        self.assert_hidden()
        QTest.keyRelease(editor, Qt.Key_Control)
        for modifiers in (Qt.ControlModifier, Qt.AltModifier, Qt.ShiftModifier):
            QTest.keyClick(editor, Qt.Key_F3, modifiers)
            self.assert_hidden()

    def test_resize_and_theme_keep_overlay_above_full_size_body(self):
        self.press()
        self.window.resize(880, 480)
        self.window.set_theme("black")
        self.app.processEvents()
        self.assertTrue(self.window.tab_strip.isVisible())
        self.assertEqual(self.window.tab_strip.width(), self.window.centralWidget().width())
        self.assertEqual(self.window.stack.geometry(), self.window.centralWidget().rect())
        self.assertIs(self.app.focusWidget(), self.editor)
        geometry = self.window.stack.geometry()
        self.release()
        self.assertTrue(self.window.tab_strip.isVisible())
        self.toggle()
        self.assert_hidden()
        self.app.processEvents()
        self.assertEqual(self.window.stack.geometry(), geometry)

    def test_tab_tooltip_does_not_hide_tabs(self):
        self.press()
        try:
            QToolTip.showText(self.window.tabs.mapToGlobal(QPoint(10, 10)),
                              "原稿の保存先", self.window.tabs)
            self.app.processEvents()
            self.assertTrue(QToolTip.isVisible())
            self.assertTrue(self.window.tab_strip.isVisible())
            self.release()
            self.assertTrue(self.window.tab_strip.isVisible())
            self.toggle()
            self.assert_hidden()
        finally:
            QToolTip.hideText()
            self.app.processEvents()

    def test_ctrl_tab_reveals_temporarily_until_control_release(self):
        w = self.window
        w.new_document()
        geometry = w.stack.geometry()
        self.app.sendEvent(self.editor, QKeyEvent(QEvent.KeyPress, Qt.Key_Control, Qt.ControlModifier))
        for mods, expected in ((Qt.ControlModifier, 0),
                               (Qt.ControlModifier | Qt.ShiftModifier, 1)):
            self.app.sendEvent(self.editor, QKeyEvent(QEvent.KeyPress, Qt.Key_Tab, mods))
            self.app.sendEvent(self.editor, QKeyEvent(QEvent.KeyRelease, Qt.Key_Tab, mods))
            self.assertTrue(w.tab_strip.isVisible())
            self.assertEqual(w.tabs.currentIndex(), expected)
            self.assertFalse(w.tab_peek.active)
            self.assertEqual(w.stack.geometry(), geometry)
        self.app.sendEvent(self.editor, QKeyEvent(QEvent.KeyRelease, Qt.Key_Control, Qt.NoModifier))
        self.assert_hidden()
        self.toggle()
        QTest.keyClick(self.editor, Qt.Key_Tab, Qt.ControlModifier)
        self.assertTrue(w.tab_strip.isVisible())
        self.assertTrue(w.tab_peek.active)

    def test_transient_ctrl_strip_does_not_capture_plain_arrows(self):
        self.window.new_document()
        self.window.view.title_edit.insert('abcdef')
        self.window.view.title_edit.setCursorPosition(3)
        self.window.tab_peek.begin_switch(Qt.Key_Control)
        self.assertTrue(self.window.tab_strip.isVisible())
        QTest.keyClick(self.editor, Qt.Key_Left)
        self.assert_hidden()
        self.assertEqual(self.window._active_index, 1)
        self.assertEqual(self.editor.cursorPosition(), 2)


if __name__ == "__main__":
    unittest.main()
