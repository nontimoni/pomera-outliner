"""The hardware Menu key exposes commands without leaving the writing view."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
try:
    import yaml
    from PyQt5.QtCore import Qt, QPoint
    from PyQt5.QtGui import QContextMenuEvent, QInputMethodEvent, QTextCursor
    from PyQt5.QtTest import QTest
    from PyQt5.QtWidgets import QApplication, QDialog, QLineEdit, QVBoxLayout
    from pomera.app import MainWindow
    from pomera.menu_key import BareMenuKey
    QT_AVAILABLE = True
except ImportError:
    QT_AVAILABLE = False

from pomera.model import Outline
from pomera.storage import AtomicStore


@unittest.skipUnless(QT_AVAILABLE, "PyQt5 and PyYAML are required")
class MenuKeyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.outline = Outline()
        self.first = self.outline.selected_id
        self.outline.set_text(self.first, "書きかけの本文")
        self.outline.set_note(self.first, "書きかけのノート")
        self.store = AtomicStore(Path(self.temp.name) / "outline.json")
        self.store.save(self.outline)
        self.window = MainWindow(self.outline, self.store)
        self.window.showFullScreen()
        self.window.activateWindow()
        self.app.processEvents()
        self.errors = patch("pomera.app.QMessageBox.critical").start()
        self.addCleanup(patch.stopall)

    def tearDown(self):
        popup = getattr(self.window, "command_menu", None)
        if popup is not None:
            popup.close()
        if self.window.view.composing:
            view = self.window.view
            editor = view.editor if self.window.is_canvas() else (
                view.title_edit if view.edit_field == "text" else view.note_edit)
            self.app.sendEvent(editor, QInputMethodEvent())
        self.app.processEvents()
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()
        self.temp.cleanup()

    def key(self, target, key, modifiers=Qt.NoModifier):
        QTest.keyClick(target, key, modifiers)
        self.app.processEvents()

    def assert_writing_only(self):
        self.assertTrue(self.window.isFullScreen())
        for widget in (self.window.menuBar(), self.window.toolbar, self.window.footer,
                       self.window.canvas_tools):
            self.assertFalse(widget.isVisible())
        self.assertFalse(self.window.tab_strip.isVisible())
        self.assertFalse(self.window.tabs.isVisible())
        self.assertEqual(self.window.stack.geometry(), self.window.centralWidget().rect())

    def open_menu(self, editor, key=Qt.Key_Menu, modifiers=Qt.NoModifier):
        editor.setFocus()
        self.key(editor, key, modifiers)
        menu = self.window.command_menu
        self.assertTrue(menu.isVisible())
        self.assert_writing_only()
        return menu

    def select(self, menu, prefix):
        """Use arrow keys to select a named command in a visible popup."""
        menu.setActiveAction(None)
        for unused in range(len(menu.actions()) + 1):
            self.key(menu, Qt.Key_Down)
            action = menu.activeAction()
            if action is not None and action.text().startswith(prefix):
                return action
        self.fail(f"No keyboard-accessible action beginning with {prefix!r}")

    def submenu(self, menu, prefix):
        action = self.select(menu, prefix)
        self.assertIsNotNone(action.menu())
        self.key(menu, Qt.Key_Right)
        submenu = action.menu()
        self.assertTrue(submenu.isVisible())
        return submenu

    def test_menu_escape_keeps_outline_selection_and_note_in_both_directions(self):
        for mode in ("horizontal", "vertical"):
            self.window.set_writing_mode(mode)
            for field in ("text", "note"):
                with self.subTest(mode=mode, field=field):
                    view = self.window.view
                    view.begin_edit(self.first, field)
                    editor = view.title_edit if field == "text" else view.note_edit
                    if field == "text":
                        editor.setSelection(1, 3)
                        before = (editor.cursorPosition(), editor.selectionStart(), editor.selectedText())
                    else:
                        cursor = editor.textCursor()
                        cursor.setPosition(1)
                        cursor.setPosition(4, QTextCursor.KeepAnchor)
                        editor.setTextCursor(cursor)
                        before = (cursor.position(), cursor.anchor(), cursor.selectedText())
                    document = self.outline.to_dict()
                    menu = self.open_menu(editor)
                    self.key(menu, Qt.Key_Escape)
                    self.assertFalse(menu.isVisible())
                    self.assertIs(self.app.focusWidget(), editor)
                    self.assertEqual(view.edit_field, field)
                    if field == "text":
                        after = (editor.cursorPosition(), editor.selectionStart(), editor.selectedText())
                    else:
                        cursor = editor.textCursor()
                        after = (cursor.position(), cursor.anchor(), cursor.selectedText())
                    self.assertEqual(after, before)
                    self.assertEqual(self.outline.to_dict(), document)
                    self.assert_writing_only()

    def test_menu_key_toggles_closed_and_shift_f10_is_an_alternative(self):
        editor = self.window.view.title_edit
        menu = self.open_menu(editor)
        self.key(menu, Qt.Key_Menu)
        self.assertFalse(menu.isVisible())
        self.assertIs(self.app.focusWidget(), editor)
        menu = self.open_menu(editor, Qt.Key_F10, Qt.ShiftModifier)
        self.key(menu, Qt.Key_Escape)
        self.assertFalse(menu.isVisible())
        self.assertIs(self.app.focusWidget(), editor)
        self.assert_writing_only()
        menu = self.open_menu(editor)
        submenu = self.submenu(menu, "ファイル")
        self.key(submenu, Qt.Key_Menu)
        self.assertFalse(menu.isVisible())
        self.assertFalse(submenu.isVisible())
        self.assertIs(self.app.focusWidget(), editor)

    def test_open_selects_file_without_opening_it_and_down_selects_edit(self):
        editor = self.window.view.title_edit
        for key, modifiers in ((Qt.Key_Menu, Qt.NoModifier), (Qt.Key_F10, Qt.ShiftModifier)):
            with self.subTest(key=key):
                menu = self.open_menu(editor, key, modifiers)
                first = menu.actions()[0]
                self.assertTrue(first.text().startswith("ファイル"))
                self.assertIs(menu.activeAction(), first)
                # Include Qt's delayed submenu popup, not just this event.
                QTest.qWait(350)
                self.assertFalse(first.menu().isVisible())
                self.assertIs(self.app.activePopupWidget(), menu)
                self.key(self.app.activePopupWidget(), Qt.Key_Down)
                self.assertTrue(menu.activeAction().text().startswith("編集"))
                self.assertIs(self.app.activePopupWidget(), menu)
                self.key(menu, Qt.Key_Escape)
                self.assertIs(self.app.focusWidget(), editor)

    def test_category_enter_right_and_left_keep_keyboard_navigation_at_correct_level(self):
        editor = self.window.view.title_edit
        menu = self.open_menu(editor)
        self.key(menu, Qt.Key_Down)
        edit = menu.activeAction().menu()
        self.key(menu, Qt.Key_Right)
        self.assertTrue(edit.isVisible())
        self.assertIs(self.app.activePopupWidget(), edit)
        self.key(edit, Qt.Key_Left)
        self.assertFalse(edit.isVisible())
        self.assertIs(self.app.activePopupWidget(), menu)
        self.assertIs(menu.activeAction().menu(), edit)
        self.key(menu, Qt.Key_Down)
        self.assertTrue(menu.activeAction().text().startswith("表示"))
        view = menu.activeAction().menu()
        self.key(menu, Qt.Key_Return)
        self.assertTrue(view.isVisible())
        self.key(view, Qt.Key_Escape)
        self.assertTrue(menu.isVisible())
        self.key(menu, Qt.Key_Escape)
        self.assertFalse(menu.isVisible())
        self.assertIs(self.app.focusWidget(), editor)

    def test_native_keyboard_context_event_does_not_open_a_second_popup(self):
        editor = self.window.view.title_edit
        editor.setFocus()
        for before_key in (True, False):
            event = QContextMenuEvent(QContextMenuEvent.Keyboard, QPoint(0, 0),
                                      editor.mapToGlobal(QPoint(0, 0)))
            event.setAccepted(False)
            self.app.sendEvent(editor, event)
            self.assertTrue(event.isAccepted())
            if before_key:
                self.assertFalse(self.window.command_menu.isVisible())
                menu = self.open_menu(editor)
            else:
                self.assertTrue(menu.isVisible())
                popup = self.app.activePopupWidget()
                while popup is not None and popup is not menu:
                    popup = popup.parent()
                self.assertIs(popup, menu)
        self.key(menu, Qt.Key_Escape)
        self.assertIs(self.app.focusWidget(), editor)
        self.assert_writing_only()

    def test_menu_key_does_not_override_an_open_dialog(self):
        dialog = QDialog(self.window)
        dialog.setModal(True)
        editor = QLineEdit("設定中", dialog)
        QVBoxLayout(dialog).addWidget(editor)
        dialog.show()
        dialog.activateWindow()
        editor.setFocus()
        self.app.processEvents()
        try:
            self.assertIs(self.app.activeModalWidget(), dialog)
            self.key(editor, Qt.Key_Menu)
            self.assertFalse(self.window.command_menu.isVisible())
            self.assertIs(self.app.focusWidget(), editor)
            self.assertEqual(editor.text(), "設定中")
        finally:
            dialog.close()
            dialog.deleteLater()
            self.app.processEvents()

    def test_keyboard_menu_changes_direction_without_revealing_chrome(self):
        menu = self.open_menu(self.window.view.title_edit)
        view_menu = self.submenu(menu, "表示")
        self.select(view_menu, "縦書き")
        self.key(view_menu, Qt.Key_Return)
        self.assertEqual(self.window.writing_mode, "vertical")
        self.assertFalse(menu.isVisible())
        self.assertIs(self.app.focusWidget(), self.window.view.title_edit)
        self.assertEqual(self.window.view.title_edit.text(), "書きかけの本文")
        self.assert_writing_only()

    def test_keyboard_menu_changes_theme_and_font_while_preserving_text(self):
        editor = self.window.view.title_edit
        document = self.outline.to_dict()
        menu = self.open_menu(editor)
        view_menu = self.submenu(menu, "表示")
        theme_menu = self.submenu(view_menu, "背景色")
        self.select(theme_menu, "緑")
        self.key(theme_menu, Qt.Key_Return)
        self.assertTrue(self.window.theme_actions["green"].isChecked())
        self.assertEqual(self.outline.to_dict(), document)
        old_size = self.window.font_size
        menu = self.open_menu(self.window.view.title_edit)
        view_menu = self.submenu(menu, "表示")
        self.select(view_menu, "文字を大きく")
        self.key(view_menu, Qt.Key_Return)
        self.assertEqual(self.window.font_size, old_size + 2)
        self.assertEqual(self.outline.nodes[self.first].text, "書きかけの本文")
        self.assert_writing_only()

    def test_keyboard_menu_can_create_a_tab_and_focus_its_editor(self):
        menu = self.open_menu(self.window.view.title_edit)
        file_menu = self.submenu(menu, "ファイル")
        self.select(file_menu, "New Outline")
        self.key(file_menu, Qt.Key_Return)
        self.assertEqual(self.window.tabs.count(), 2)
        self.assertEqual(self.window._active_index, 1)
        self.assertIs(self.app.focusWidget(), self.window.view.title_edit)
        self.assertFalse(menu.isVisible())
        self.assert_writing_only()

    def test_hidden_tab_chooser_restores_each_documents_view_and_cursor(self):
        first_view = self.window.view
        first_view.title_edit.setSelection(1, 3)
        self.assertTrue(self.window.new_document(kind="outline"))
        self.window.view.title_edit.insert("別の原稿を縦書きで")
        self.window.set_writing_mode("vertical")
        second_view = self.window.view
        second_view.title_edit.setSelection(2, 4)
        # QLineEdit already clears its selection when new_document hides it;
        # menu switching must preserve the retained cursor and document view.
        expected = [(first_view, 0, 4), (second_view, 1, 6)]
        for view, index, cursor in expected:
            with self.subTest(index=index):
                menu = self.open_menu(self.window.view.title_edit)
                tabs = self.submenu(menu, "原稿を切り替える")
                # Both unnamed drafts can be labelled New. Select the tab's
                # position with the keyboard, not the first matching label.
                tabs.setActiveAction(None)
                for _ in range(index + 1):
                    self.key(tabs, Qt.Key_Down)
                self.assertIs(tabs.activeAction(), tabs.actions()[index])
                self.key(tabs, Qt.Key_Return)
                self.assertEqual(self.window._active_index, index)
                self.assertIs(self.window.view, view)
                self.assertIs(self.app.focusWidget(), view.title_edit)
                self.assertEqual(view.title_edit.cursorPosition(), cursor)
                self.assert_writing_only()

    def test_linux_bare_meta_tap_opens_once_despite_widget_propagation(self):
        self.window.menu_key.close()
        self.window.menu_key = BareMenuKey(self.app, platform="linux", qt_platform="offscreen")
        editor = self.window.view.title_edit
        editor.setFocus()
        QTest.keyPress(editor, Qt.Key_Meta)
        self.app.processEvents()
        self.assertFalse(self.window.command_menu.isVisible())
        QTest.keyRelease(editor, Qt.Key_Meta)
        self.app.processEvents()
        self.assertTrue(self.window.command_menu.isVisible())
        self.assert_writing_only()
        self.key(self.window.command_menu, Qt.Key_Escape)
        self.assertIs(self.app.focusWidget(), editor)
        QTest.keyPress(editor, Qt.Key_Meta)
        self.key(editor, Qt.Key_Space, Qt.MetaModifier)
        QTest.keyRelease(editor, Qt.Key_Meta)
        self.app.processEvents()
        self.assertFalse(self.window.command_menu.isVisible())
        self.assert_writing_only()

    def test_exit_from_menu_closes_without_restoring_editor_focus(self):
        menu = self.open_menu(self.window.view.title_edit)
        file_menu = self.submenu(menu, "ファイル")
        self.select(file_menu, "終了")
        self.key(file_menu, Qt.Key_Return)
        self.app.processEvents()
        self.assertFalse(self.window.isVisible())
        self.assertFalse(menu.isVisible())
        self.assertFalse(file_menu.isVisible())
        self.assertIsNot(self.app.focusWidget(), self.window.view.title_edit)

    def test_canvas_menu_cancel_keeps_placement_and_active_text_draft(self):
        self.assertTrue(self.window.new_document(kind="thinkdraw"))
        view = self.window.view
        node = self.window.outline.create_text("キャンバスの文字", 100, 90)
        view.rebuild()
        view._select_keyboard(node)
        document = self.window.outline.to_dict()
        menu = self.open_menu(view)
        self.key(menu, Qt.Key_Escape)
        self.assertEqual(view.selection, {node})
        self.assertIs(self.app.focusWidget(), view)
        self.assertEqual(self.window.outline.to_dict(), document)
        view._start_edit(node_id=node)
        cursor = view.editor.textCursor()
        cursor.setPosition(1)
        cursor.setPosition(4, QTextCursor.KeepAnchor)
        view.editor.setTextCursor(cursor)
        draft = dict(view._draft)
        menu = self.open_menu(view.editor)
        self.key(menu, Qt.Key_Escape)
        self.assertEqual(view._draft, draft)
        self.assertIs(self.app.focusWidget(), view.editor)
        self.assertEqual((view.editor.textCursor().position(), view.editor.textCursor().anchor()), (4, 1))
        self.assertEqual(self.window.outline.to_dict(), document)
        self.assert_writing_only()

    def test_ime_preedit_and_modified_menu_do_not_open_commands(self):
        for kind in ("horizontal", "vertical", "canvas"):
            with self.subTest(kind=kind):
                if kind == "canvas":
                    self.assertTrue(self.window.new_document(kind="thinkdraw"))
                    self.window.view.add_text()
                    editor = self.window.view.editor
                else:
                    self.window.set_writing_mode(kind)
                    self.window.view.begin_edit(self.first, "text")
                    editor = self.window.view.title_edit
                editor.setFocus()
                self.app.sendEvent(editor, QInputMethodEvent("へんかん", []))
                self.assertTrue(self.window.view.composing)
                for key, modifiers in ((Qt.Key_Menu, Qt.NoModifier), (Qt.Key_F10, Qt.ShiftModifier)):
                    self.key(editor, key, modifiers)
                    self.assertFalse(self.window.command_menu.isVisible())
                    self.assertTrue(self.window.view.composing)
                self.app.sendEvent(editor, QInputMethodEvent())
                for modifiers in (Qt.ShiftModifier, Qt.ControlModifier, Qt.AltModifier):
                    self.key(editor, Qt.Key_Menu, modifiers)
                    self.assertFalse(self.window.command_menu.isVisible())
                self.assert_writing_only()


if __name__ == "__main__":
    unittest.main()
