"""Real key and file transitions for continuous writing on the small display."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtCore import QEvent, Qt
from PyQt5.QtGui import QFont, QInputMethodEvent
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QMessageBox

from pomera.app import MainWindow
from pomera.model import Outline
from pomera.storage import AtomicStore


class PlainWritingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name).resolve()
        self.original = Outline()
        self.original.appearance = dict(writing_mode="horizontal", font_size=16, wrap_lines=False)
        self.original.set_text(self.original.selected_id, "既存の本文")
        self.original.set_note(self.original.selected_id, "メモ")
        self.original.add_after(self.original.selected_id, "第二項")
        store = AtomicStore(self.directory / "outline.json")
        store.save(self.original)
        self.window = MainWindow(self.original, store)
        self.window.show()
        self.window.activateWindow()
        self.flush()
        self.errors = patch("pomera.app.QMessageBox.critical").start()
        self.addCleanup(patch.stopall)

    def tearDown(self):
        if self.window.view.composing:
            self.app.sendEvent(self.editor, QInputMethodEvent())
        self.window.close()
        self.window.deleteLater()
        self.flush()

    def flush(self):
        self.app.processEvents()
        # Also destroy the previous editor before carrying on typing after F4.
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)
        self.app.processEvents()

    @property
    def editor(self):
        return self.window.view.editor

    def new(self, mode):
        self.window.plain_actions[0 if mode == "vertical" else 1].trigger()
        self.flush()
        self.assertEqual(self.window.writing_mode, mode)
        self.assertTrue(self.window.wrap_lines)
        self.assertTrue(self.window.is_plain())
        self.assertTrue(self.editor.hasFocus())

    def key(self, key, modifiers=Qt.NoModifier):
        QTest.keyClick(self.editor, key, modifiers)
        self.flush()

    def assert_body(self, text):
        model = self.window.outline
        self.assertEqual(len(model.nodes), 1)
        self.assertEqual(model.nodes[model.selected_id].text, text)
        self.assertEqual(self.editor.text(), text)

    def test_fullscreen_menu_opens_plain_drafts_and_f3_switches_between_them(self):
        window = self.window
        window.showFullScreen()
        self.flush()
        for prefix in ("縦書き", "横書き"):
            QTest.keyClick(self.app.focusWidget(), Qt.Key_F10, Qt.ShiftModifier)
            self.flush()
            menu = window.command_menu
            self.assertTrue(menu.isVisible())
            file_menu = menu.activeAction().menu()
            QTest.keyClick(menu, Qt.Key_Right)
            self.flush()
            self.assertTrue(file_menu.isVisible())
            for _ in range(len(file_menu.actions())):
                action = file_menu.activeAction()
                if action and action.text().startswith(prefix):
                    break
                QTest.keyClick(file_menu, Qt.Key_Down)
            else:
                self.fail("新規作成コマンドがありません")
            QTest.keyClick(file_menu, Qt.Key_Return)
            self.flush()
            self.assertTrue(window.is_plain())
            self.assertTrue(self.editor.hasFocus())
            self.assertIn(prefix, window.tabs.tabText(window.tabs.currentIndex()))
            self.assertFalse(window.vertical_navigation_menu.command_copy.menuAction().isVisible())
            self.editor.insert(prefix)
        self.key(Qt.Key_F3)
        self.key(Qt.Key_Left)
        self.key(Qt.Key_Return)
        self.assert_body("縦書き")
        self.key(Qt.Key_F4)
        self.assertIn("横書き", window.tabs.tabText(window.tabs.currentIndex()))
        self.assertFalse(window.tab_strip.isVisible())
        self.assertTrue(self.editor.hasFocus())

    def test_plain_tabs_survive_theme_changes_and_bookmarks_in_other_tabs(self):
        window = self.window
        self.new("vertical")
        self.editor.insert("甲\n乙")
        self.editor.setCursorPosition(1)
        window.tabs.setCurrentIndex(0)
        window.bookmarks.toggle()
        window.set_theme("green")
        window.tabs.setCurrentIndex(1)
        self.flush()
        self.assert_body("甲\n乙")
        self.assertEqual(self.editor.cursorPosition(), 1)
        for _ in range(2):
            self.key(Qt.Key_F4)
            frame = window.view.grab().toImage()
            self.assertEqual(frame.pixelColor(1, 1).name(), window.colors["background"])
            self.assertEqual(frame.pixelColor(200, 200).name(), window.colors["background"])
        self.assertTrue(window.close_tab(0))
        self.assertTrue(window.close_tab(0))
        self.assertTrue(window.is_plain())
        self.assert_body("")

    def test_plain_keys_and_multiline_paste_do_not_touch_outline(self):
        before = self.original.to_dict()
        for direction in ("vertical", "horizontal"):
            self.new(direction)
            self.assertFalse(self.window.note_action.isEnabled())
            self.assertFalse(self.window.bookmark_action.isEnabled())
            self.assertFalse(self.window.delete_item_action.isVisible())
            self.editor.insert("前後")
            self.editor.setCursorPosition(1)
            self.key(Qt.Key_Return)
            self.key(Qt.Key_Return)
            self.key(Qt.Key_Tab)
            self.app.clipboard().setText("一\n　二\n")
            self.key(Qt.Key_V, Qt.ControlModifier)
            self.assert_body("前\n\n\t一\n　二\n後")
            self.key(Qt.Key_Backspace)
            self.key(Qt.Key_End, Qt.ControlModifier)
            self.key(Qt.Key_Left if direction == "vertical" else Qt.Key_Down)
            self.key(Qt.Key_F6)
            self.window.delete_selection()
            self.window.edit_note()
            self.assert_body("前\n\n\t一\n　二後")
            self.window.tabs.setCurrentIndex(0)
            self.flush()
            self.assertTrue(self.window.is_outline())
            self.assertTrue(self.window.note_action.isEnabled())
            self.assertTrue(self.window.delete_item_action.isVisible())
            self.assertEqual(self.original.to_dict(), before)
        self.errors.assert_not_called()

    def test_vertical_input_font_is_never_used_for_horizontal_display(self):
        self.new("vertical")
        self.editor.insert("漢字かな🙂")
        for _ in range(2):
            visible = self.editor.font().styleStrategy()
            hidden = self.editor.document().defaultFont().styleStrategy()
            self.assertTrue(hidden & QFont.NoFontMerging)
            self.assertEqual(visible, self.app.font().styleStrategy())
            self.key(Qt.Key_F4)
            self.assertEqual(self.editor.document().defaultFont().styleStrategy(), visible)
            self.assert_body("漢字かな🙂")
            self.key(Qt.Key_F4)

    def test_f4_keeps_reversed_selection_unicode_and_undo_redo(self):
        for direction in ("vertical", "horizontal"):
            self.new(direction)
            self.editor.insert("あ😀\nい")
            self.editor.setSelection(4, -3)
            self.key(Qt.Key_F4)
            self.assertEqual(self.editor.cursorPosition(), 1)
            self.assertEqual(self.editor.selectedText(), "😀\n")
            self.editor.insert("空")
            self.assert_body("あ空い")
            self.key(Qt.Key_F5)
            self.key(Qt.Key_F4)
            self.key(Qt.Key_Z, Qt.ControlModifier)
            self.assert_body("あ😀\nい")
            self.window.edit_history("redo")
            self.assert_body("あ空い")
            self.key(Qt.Key_F4)
            self.editor.selectAll()
            self.key(Qt.Key_Backspace)
            self.assert_body("")

    def test_input_method_has_priority_and_autosave_only_sees_commit(self):
        for direction in ("vertical", "horizontal"):
            self.new(direction)
            self.app.sendEvent(self.editor, QInputMethodEvent("あさ", []))
            self.assertTrue(self.window.view.composing)
            for key in (Qt.Key_F4, Qt.Key_F5, Qt.Key_Tab, Qt.Key_Return):
                self.key(key)
            self.assertEqual(self.window.writing_mode, direction)
            self.assertTrue(self.window.wrap_lines)
            self.assert_body("")
            self.assertFalse(self.window.save())
            event = QInputMethodEvent()
            event.setCommitString("朝")
            self.app.sendEvent(self.editor, event)
            self.assert_body("朝")
            self.assertTrue(self.window.timer.isActive())
            self.window.timer.timeout.emit()
            self.assertEqual(self.window.store.load().to_dict(), self.window.outline.to_dict())

    def test_scrolling_wrap_and_resize_keep_the_caret_visible(self):
        self.new("vertical")
        text = ("朝の海。" * 30 + "\n\n") * 80 + "星" * 120
        self.editor.insert(text)
        self.window.resize(600, 310)
        self.flush()
        for wrap in (True, False):
            self.window.set_wrap_lines(wrap)
            for position in (0, len(text) // 2, len(text)):
                self.editor.setCursorPosition(position)
                self.assertTrue(self.editor.rect().contains(self.editor.caret_rect()))
            self.key(Qt.Key_PageUp)
            self.assertLess(self.editor.cursorPosition(), len(text))
            self.key(Qt.Key_F4)
            self.editor.setCursorPosition(len(text))
            self.assertTrue(self.editor.viewport().rect().contains(self.editor.cursorRect()))
            self.assertEqual(self.editor.document().lastBlock().layout().lineCount() > 1, wrap)
            self.key(Qt.Key_F4)
            self.assert_body(text)

    def test_named_save_reopen_and_new_draft_after_save_as(self):
        self.new("horizontal")
        self.editor.insert("風\n\n海\n")
        self.key(Qt.Key_F4)
        path = self.directory / "随筆.json"
        with patch("pomera.app.QFileDialog.getSaveFileName", return_value=(str(path), "")):
            self.key(Qt.Key_S, Qt.ControlModifier)
        self.assertEqual(self.window.store.path, path)
        self.editor.insert("続き")
        self.key(Qt.Key_S, Qt.ControlModifier)
        with patch("pomera.app.QFileDialog.getSaveFileName", return_value=(str(self.directory / "別名.json"), "")):
            self.assertTrue(self.window.save_as())
        self.assertTrue(self.window.is_plain())
        self.assert_body("")
        self.assertEqual(self.window.writing_mode, "vertical")
        self.assertTrue(self.window.open_path(path))
        self.assertEqual(self.window.writing_mode, "vertical")
        self.assert_body("風\n\n海\n続き")
        self.errors.assert_not_called()

    def test_text_import_is_a_new_draft_and_export_is_an_explicit_copy(self):
        source = self.directory / "日記.txt"
        raw = "\ufeff月\r\n\r\n星\r\n".encode("utf-8")
        source.write_bytes(raw)
        self.assertTrue(self.window.open_path(source))
        self.assert_body("月\n\n星\n")
        draft = self.window.store.path
        self.assertNotEqual(draft, source)
        self.editor.insert("海と")
        with patch("pomera.app.QFileDialog.getSaveFileName", return_value=(str(source), "")), \
                patch("pomera.app.QMessageBox.question", return_value=QMessageBox.No):
            self.assertFalse(self.window.export_text())
        self.assertEqual(source.read_bytes(), raw)
        with patch("pomera.app.QFileDialog.getSaveFileName", return_value=(str(self.directory / "複製"), "")):
            self.assertTrue(self.window.export_text())
        self.assertEqual((self.directory / "複製.txt").read_bytes(), "海と月\n\n星\n".encode())
        self.assertEqual(self.window.store.path, draft)
        self.errors.assert_not_called()
        source.write_bytes(b"\xff\xff")
        self.assertFalse(self.window.open_path(source))
        self.assertEqual(self.window.store.path, draft)
        self.assert_body("海と月\n\n星\n")
