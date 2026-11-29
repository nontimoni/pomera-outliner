"""Writing-only fullscreen must remain usable with the keyboard and Japanese IME."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    import yaml
    from PyQt5.QtCore import Qt
    from PyQt5.QtGui import QInputMethodEvent, QTextCursor
    from PyQt5.QtTest import QTest
    from PyQt5.QtWidgets import QApplication
    from pomera.app import MainWindow
    QT_AVAILABLE = True
except ImportError:
    QT_AVAILABLE = False

from pomera.model import Outline
from pomera.storage import AtomicStore


@unittest.skipUnless(QT_AVAILABLE, "PyQt5 and PyYAML are required")
class FullscreenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.outline = Outline()
        self.first = self.outline.selected_id
        self.outline.set_text(self.first, "書いている文章")
        self.outline.set_note(self.first, "途中のノート")
        self.store = AtomicStore(Path(self.temp.name) / "outline.json")
        self.store.save(self.outline)
        self.window = MainWindow(self.outline, self.store)
        self.window.show()
        self.window.activateWindow()
        self.app.processEvents()
        self.errors = patch("pomera.app.QMessageBox.critical").start()
        self.addCleanup(patch.stopall)

    def tearDown(self):
        if self.window.view.composing:
            editor = (self.window.view.editor if self.window.is_canvas() else
                      self.window.view.title_edit if self.window.view.edit_field == "text" else
                      self.window.view.note_edit)
            self.app.sendEvent(editor, QInputMethodEvent())
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()
        self.temp.cleanup()

    def key(self, target, key, modifiers=Qt.NoModifier):
        target.setFocus()
        QTest.keyClick(target, key, modifiers)
        self.app.processEvents()

    def assert_writing_only(self):
        self.assertTrue(self.window.isFullScreen())
        for widget in (self.window.menuBar(), self.window.toolbar,
                       self.window.footer, self.window.canvas_tools,
                       self.window.status):
            self.assertFalse(widget.isVisible(), widget.objectName() or type(widget).__name__)
        self.assertFalse(self.window.tab_strip.isVisible())
        self.assertFalse(self.window.tabs.isVisible())
        self.assertTrue(self.window.view.isVisible())
        self.assertEqual(self.window.stack.geometry(), self.window.centralWidget().rect())
        self.assertEqual(self.window.view.horizontalScrollBarPolicy(), Qt.ScrollBarAlwaysOff)
        self.assertEqual(self.window.view.verticalScrollBarPolicy(), Qt.ScrollBarAlwaysOff)

    def test_direct_fullscreen_hides_tabs_and_normal_restores_only_tabs(self):
        # This is the same entry point used by --fullscreen, not the menu toggle.
        self.window.showFullScreen()
        self.app.processEvents()
        self.assert_writing_only()
        self.window.showNormal()
        self.app.processEvents()
        self.assertTrue(self.window.tab_strip.isVisible())
        self.assertTrue(self.window.tabs.isVisible())
        self.assertEqual(self.window.stack.geometry().top(), self.window.tab_strip.geometry().bottom() + 1)
        for widget in (self.window.menuBar(), self.window.toolbar):
            self.assertFalse(widget.isVisible())
        for mode in ("horizontal", "vertical"):
            self.window.set_writing_mode(mode)
            self.window.update_status()
            for widget in (self.window.footer, self.window.status,
                           self.window.hint):
                self.assertFalse(widget.isVisible())
        self.assertFalse(self.window.canvas_tools.isVisible())
        self.assertEqual(self.window.view.horizontalScrollBarPolicy(), Qt.ScrollBarAlwaysOff)
        self.assertEqual(self.window.view.verticalScrollBarPolicy(), Qt.ScrollBarAlwaysOff)

    def test_f11_preserves_outline_editor_selection_and_note_mode(self):
        for mode in ("horizontal", "vertical"):
            self.window.set_writing_mode(mode)
            for field in ("text", "note"):
                with self.subTest(mode=mode, field=field):
                    view = self.window.view
                    view.begin_edit(self.first, field)
                    editor = view.title_edit if field == "text" else view.note_edit
                    if field == "text":
                        editor.setSelection(1, 3)
                        selection = (editor.cursorPosition(), editor.selectionStart(), editor.selectedText())
                    else:
                        cursor = editor.textCursor()
                        cursor.setPosition(1)
                        cursor.setPosition(4, QTextCursor.KeepAnchor)
                        editor.setTextCursor(cursor)
                        selection = (cursor.position(), cursor.anchor(), cursor.selectedText())
                    before = self.outline.to_dict()
                    self.key(editor, Qt.Key_F11)
                    self.assert_writing_only()
                    self.assertIs(self.window.view, view)
                    self.assertEqual(view.edit_field, field)
                    self.key(editor, Qt.Key_F11)
                    self.assertFalse(self.window.isFullScreen())
                    self.assertIs(self.window.view, view)
                    self.assertEqual(view.edit_field, field)
                    if field == "text":
                        after = (editor.cursorPosition(), editor.selectionStart(), editor.selectedText())
                    else:
                        cursor = editor.textCursor()
                        after = (cursor.position(), cursor.anchor(), cursor.selectedText())
                    self.assertEqual(after, selection)
                    self.assertEqual(self.outline.to_dict(), before)

    def test_f11_from_canvas_selection_and_editor_preserves_draft(self):
        self.assertTrue(self.window.new_document(kind="thinkdraw"))
        view = self.window.view
        node = self.window.outline.create_text("移動しない文字", 100, 90)
        view.rebuild()
        view._select_keyboard(node)
        before = self.window.outline.to_dict()
        self.key(view, Qt.Key_F11)
        self.assert_writing_only()
        self.assertEqual(view.selection, {node})
        self.key(view, Qt.Key_F11)
        self.assertFalse(self.window.isFullScreen())
        self.assertFalse(self.window.canvas_tools.isVisible())
        view._start_edit(node_id=node)
        cursor = view.editor.textCursor()
        cursor.setPosition(1)
        cursor.setPosition(3, QTextCursor.KeepAnchor)
        view.editor.setTextCursor(cursor)
        draft = dict(view._draft)
        self.key(view.editor, Qt.Key_F11)
        self.assert_writing_only()
        self.assertEqual(view._draft, draft)
        self.key(view.editor, Qt.Key_F11)
        self.assertFalse(self.window.isFullScreen())
        self.assertIs(self.window.view, view)
        self.assertEqual(view._draft, draft)
        self.assertEqual((view.editor.textCursor().position(), view.editor.textCursor().anchor()), (3, 1))
        self.assertEqual(self.window.outline.to_dict(), before)

    def test_fullscreen_survives_new_tabs_mode_theme_and_control_updates(self):
        self.window.showFullScreen()
        self.app.processEvents()
        self.window.set_writing_mode("vertical")
        self.window.set_theme("black")
        self.app.processEvents()
        self.assert_writing_only()
        self.assertTrue(self.window.new_document(kind="thinkdraw"))
        self.app.processEvents()
        self.assert_writing_only()
        self.assertTrue(self.window.new_document(kind="outline"))
        self.window.set_writing_mode("horizontal")
        self.app.processEvents()
        self.assert_writing_only()
        for index in (1, 0, 2):
            self.window.tabs.setCurrentIndex(index)
            self.app.processEvents()
            self.assert_writing_only()
        self.window.showNormal()
        self.app.processEvents()
        self.assertFalse(self.window.canvas_tools.isVisible())
        self.window.tabs.setCurrentIndex(1)
        self.app.processEvents()
        self.assertFalse(self.window.canvas_tools.isVisible())
        self.assertFalse(self.window.writing_button.isVisible())

    def test_hidden_menu_keeps_new_tab_switch_save_as_and_sync_shortcuts(self):
        self.window.showFullScreen()
        self.app.processEvents()
        self.key(self.window.view.title_edit, Qt.Key_N, Qt.ControlModifier)
        self.assertEqual(self.window.tabs.count(), 2)
        second_view = self.window.view
        second_view.title_edit.insert("新しい文章")
        named_path = Path(self.temp.name) / "全画面で保存.json"
        with patch("pomera.app.QFileDialog.getSaveFileName", return_value=(str(named_path), "")):
            self.key(second_view.title_edit, Qt.Key_S, Qt.ControlModifier)
        self.assertEqual(self.window.store.path, named_path.resolve())
        self.assertEqual(self.window.store.load().nodes[self.window.outline.selected_id].text, "新しい文章")
        self.key(second_view.title_edit, Qt.Key_Tab, Qt.ControlModifier)
        self.assertEqual(self.window._active_index, 0)
        self.key(self.window.view.title_edit, Qt.Key_Tab, Qt.ControlModifier | Qt.ShiftModifier)
        self.assertEqual(self.window._active_index, 1)
        self.assertIs(self.window.view, second_view)
        with patch.object(self.window, "save_as") as save_as:
            self.key(second_view.title_edit, Qt.Key_S, Qt.ControlModifier | Qt.ShiftModifier)
            save_as.assert_called_once()
        with patch.object(self.window.sync_controller, "show_dialog") as sync_dialog:
            self.key(second_view.title_edit, Qt.Key_S, Qt.ControlModifier | Qt.AltModifier)
            sync_dialog.assert_called_once()
        self.assert_writing_only()

    def test_hidden_scrollbars_still_follow_long_text_in_both_writing_modes(self):
        self.outline.set_text(self.first, "長い本文" * 500)
        for mode in ("horizontal", "vertical"):
            with self.subTest(mode=mode):
                self.window.set_writing_mode(mode)
                view = self.window.view
                view.rebuild(self.first, cursor=0)
                self.window.showFullScreen()
                self.app.processEvents()
                self.assert_writing_only()
                bar = view.horizontalScrollBar() if mode == "horizontal" else view.verticalScrollBar()
                self.assertGreater(view.item_scroll_maximum() if mode == "vertical" else bar.maximum(), 1000)
                self.key(view.title_edit, Qt.Key_End)
                self.assertGreater(view.item_scroll() if mode == "vertical" else bar.value(), 0)
                if mode == "vertical":
                    self.assertEqual(bar.value(), 0)
                    self.assertTrue(view.title_edit.rect().contains(view.title_edit.caret_rect()))
                self.assertEqual(view.title_edit.cursorPosition(), len(self.outline.nodes[self.first].text))

    def test_f11_does_not_interrupt_ime_composition(self):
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
                self.window.showFullScreen()
                self.app.processEvents()
                self.app.sendEvent(editor, QInputMethodEvent("へんかん", []))
                self.assertTrue(self.window.view.composing)
                before = self.window.outline.to_dict()
                self.key(editor, Qt.Key_F11)
                self.assertTrue(self.window.isFullScreen())
                self.assertTrue(self.window.view.composing)
                self.assertEqual(self.window.outline.to_dict(), before)
                committed = QInputMethodEvent()
                committed.setCommitString("変換")
                self.app.sendEvent(editor, committed)
                self.assertFalse(self.window.view.composing)
                self.key(editor, Qt.Key_F11)
                self.assertFalse(self.window.isFullScreen())

    def test_escape_keeps_note_and_canvas_edit_behavior_in_fullscreen(self):
        self.window.showFullScreen()
        self.window.view.begin_edit(self.first, "note")
        self.app.processEvents()
        self.key(self.window.view.note_edit, Qt.Key_Escape)
        self.assertTrue(self.window.isFullScreen())
        self.assertEqual(self.window.view.edit_field, "text")
        self.assertTrue(self.window.new_document(kind="thinkdraw"))
        self.window.view.add_text()
        self.window.view.editor.insertPlainText("編集中")
        self.key(self.window.view.editor, Qt.Key_Escape)
        self.assertTrue(self.window.isFullScreen())
        self.assertIsNone(self.window.view._draft)
        self.assertIs(self.app.focusWidget(), self.window.view)

    def test_autosave_failure_is_visible_with_status_hidden_and_keeps_text(self):
        for fullscreen in (False, True):
            with self.subTest(fullscreen=fullscreen):
                self.window.showFullScreen() if fullscreen else self.window.showNormal()
                self.app.processEvents()
                self.errors.reset_mock()
                self.window.view.title_edit.insert("保存したい文章")
                expected = self.outline.nodes[self.first].text
                with patch.object(self.store, "save", side_effect=OSError("disk full")):
                    self.assertFalse(self.window.save())
                    self.assertFalse(self.window.save())
                    self.errors.assert_called_once()
                    self.assertTrue(self.window.dirty)
                    self.assertEqual(self.outline.nodes[self.first].text, expected)
                self.assertTrue(self.window.save())
                self.assertEqual(self.store.load().nodes[self.first].text, expected)


if __name__ == "__main__":
    unittest.main()
