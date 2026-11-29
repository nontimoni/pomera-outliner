"""Explicit saves must persist the visible text and give drafts a usable name."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    import yaml
    from PyQt5.QtCore import Qt
    from PyQt5.QtGui import QInputMethodEvent
    from PyQt5.QtTest import QTest
    from PyQt5.QtWidgets import QApplication
    from pomera.app import MainWindow
    from pomera.canvas_model import CanvasDocument
    from pomera.canvas_storage import CanvasStore
    QT_AVAILABLE = True
except ImportError:
    QT_AVAILABLE = False

from pomera.model import Outline
from pomera.storage import AtomicStore


@unittest.skipUnless(QT_AVAILABLE, "PyQt5 and PyYAML are required")
class ExplicitSaveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name).resolve()
        self.outline = Outline()
        self.first = self.outline.selected_id
        self.store = AtomicStore(self.directory / "原稿.json")
        self.store.save(self.outline)
        self.window = MainWindow(self.outline, self.store)
        self.window.show()
        self.window.activateWindow()
        self.app.processEvents()
        self.errors = patch("pomera.app.QMessageBox.critical").start()
        self.information = patch("pomera.app.QMessageBox.information").start()
        self.addCleanup(patch.stopall)

    def tearDown(self):
        if self.window.view.composing:
            editor = self.window.view.editor if self.window.is_canvas() else (
                self.window.view.title_edit if self.window.view.edit_field == "text"
                else self.window.view.note_edit)
            self.app.sendEvent(editor, QInputMethodEvent())
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()
        self.temp.cleanup()

    def press_save(self, editor):
        editor.setFocus()
        QTest.keyClick(editor, Qt.Key_S, Qt.ControlModifier)
        self.app.processEvents()

    def test_named_outline_save_key_persists_body_and_note_in_both_modes(self):
        for fullscreen in (False, True):
            self.window.showFullScreen() if fullscreen else self.window.showNormal()
            for mode in ("horizontal", "vertical"):
                for field in ("text", "note"):
                    with self.subTest(fullscreen=fullscreen, mode=mode, field=field):
                        self.window.set_writing_mode(mode)
                        self.window.view.begin_edit(self.first, field)
                        editor = (self.window.view.title_edit if field == "text"
                                  else self.window.view.note_edit)
                        value = f"保存 {mode} {field} {fullscreen} 日本語😀"
                        editor.selectAll()
                        editor.insert(value) if field == "text" else editor.insertPlainText(value)
                        self.window.timer.stop()
                        self.assertTrue(self.window.dirty)
                        self.press_save(editor)
                        self.assertEqual(getattr(self.store.load().nodes[self.first], field), value)
                        self.assertFalse(self.window.dirty)
                        self.assertIn("原稿.json", self.window.tabs.tabText(self.window._active_index))
        self.errors.assert_not_called()

    def test_canvas_save_key_persists_text_while_editor_is_open(self):
        document = CanvasDocument()
        item = document.create_text("以前の内容", 30, 50)
        store = CanvasStore(self.directory / "アイデア.thinkdraw" / "root.md")
        store.save(document)
        self.assertTrue(self.window.open_path(store.path))
        self.window.showFullScreen()
        self.app.processEvents()
        view = self.window.view
        view._start_edit(node_id=item)
        view.editor.selectAll()
        view.editor.insertPlainText("キャンバスで入力した日本語😀")
        self.window.timer.stop()
        self.press_save(view.editor)
        self.assertEqual(store.load().nodes[item]["title"], "キャンバスで入力した日本語😀")
        self.assertFalse(self.window.dirty)
        self.errors.assert_not_called()

    def test_first_save_names_draft_and_keeps_writing_in_same_tab(self):
        self.assertTrue(self.window.new_document())
        view, outline = self.window.view, self.window.outline
        first = outline.selected_id
        view.title_edit.insert("名前をつける本文")
        target = self.directory / "執筆中.json"
        tab_count = self.window.tabs.count()
        with patch("pomera.app.QFileDialog.getSaveFileName", return_value=(str(target), "")) as choose:
            self.press_save(view.title_edit)
            choose.assert_called_once()
        self.assertIs(self.window.outline, outline)
        self.assertIs(self.window.view, view)
        self.assertEqual(self.window.tabs.count(), tab_count)
        self.assertEqual(self.window.store.path, target)
        self.assertEqual(self.window.tabs.tabText(self.window._active_index), target.name)
        self.assertEqual(AtomicStore(target).load().nodes[first].text, "名前をつける本文")
        view.title_edit.insert("・続き")
        with patch("pomera.app.QFileDialog.getSaveFileName") as choose:
            self.press_save(view.title_edit)
            choose.assert_not_called()
        self.assertEqual(AtomicStore(target).load().nodes[first].text, "名前をつける本文・続き")

    def test_cancel_first_save_keeps_draft_text_and_autosave_available(self):
        self.assertTrue(self.window.new_document())
        view, outline, store = self.window.view, self.window.outline, self.window.store
        view.title_edit.insert("キャンセルしても残す")
        with patch("pomera.app.QFileDialog.getSaveFileName", return_value=("", "")):
            self.press_save(view.title_edit)
        self.assertIs(self.window.outline, outline)
        self.assertIs(self.window.store, store)
        self.assertEqual(view.title_edit.text(), "キャンセルしても残す")
        self.assertTrue(self.window.timer.isActive())
        self.assertTrue(self.window.save())
        self.assertEqual(store.load().nodes[outline.selected_id].text, "キャンセルしても残す")

    def test_canvas_draft_save_names_file_then_keeps_canvas_in_active_tab(self):
        self.assertTrue(self.window.new_document(kind="thinkdraw"))
        view, document = self.window.view, self.window.outline
        view._start_edit(30, 50)
        view.editor.insertPlainText("新しいアイデア")
        item = view._draft["id"]
        target = self.directory / "考え事.thinkdraw"
        with patch("pomera.app.QFileDialog.getSaveFileName", return_value=(str(target), "")):
            self.press_save(view.editor)
        self.assertIs(self.window.outline, document)
        self.assertIs(self.window.view, view)
        self.assertEqual(self.window.store.path, target / "root.md")
        self.assertEqual(CanvasStore(target / "root.md").load().nodes[item]["title"], "新しいアイデア")
        self.assertEqual(self.window.tabs.tabText(self.window._active_index), target.name)

    def test_canvas_uncommitted_ime_blocks_save_with_visible_instruction(self):
        document = CanvasDocument()
        item = document.create_text("確定した内容", 30, 50)
        store = CanvasStore(self.directory / "変換テスト.thinkdraw" / "root.md")
        store.save(document)
        self.assertTrue(self.window.open_path(store.path))
        view = self.window.view
        view._start_edit(node_id=item)
        self.app.sendEvent(view.editor, QInputMethodEvent("へんかん", []))
        before = store.path.read_bytes()
        with patch("pomera.app.QApplication.inputMethod", return_value=Mock()):
            self.press_save(view.editor)
        self.information.assert_called_once()
        self.assertEqual(store.path.read_bytes(), before)
        self.assertTrue(view.composing)

    def test_named_save_refuses_uncommitted_ime_with_visible_instruction(self):
        self.window.view.title_edit.insert("確定した本文")
        self.assertTrue(self.window.save())
        previous = self.store.path.read_bytes()
        for mode in ("horizontal", "vertical"):
            with self.subTest(mode=mode):
                self.window.set_writing_mode(mode)
                editor = self.window.view.title_edit
                self.app.sendEvent(editor, QInputMethodEvent("へんかん", []))
                self.information.reset_mock()
                with patch("pomera.app.QApplication.inputMethod", return_value=Mock()):
                    self.press_save(editor)
                self.information.assert_called_once()
                self.assertEqual(self.store.path.read_bytes(), previous)
                self.assertTrue(self.window.view.composing)
                self.app.sendEvent(editor, QInputMethodEvent())

    def test_save_commits_ime_before_writing_and_reports_disk_failure(self):
        editor = self.window.view.title_edit
        editor.insert("本文")
        self.app.sendEvent(editor, QInputMethodEvent("へんかん", []))

        def commit():
            event = QInputMethodEvent()
            event.setCommitString("変換")
            self.app.sendEvent(editor, event)

        with patch("pomera.app.QApplication.inputMethod", return_value=Mock(commit=commit)):
            self.press_save(editor)
        self.assertEqual(self.store.load().nodes[self.first].text, "本文変換")
        editor.insert("保存に失敗しても保持")
        with patch.object(self.store, "save", side_effect=OSError("disk full")):
            self.press_save(editor)
        self.errors.assert_called_once()
        self.assertTrue(self.window.dirty)
        self.assertEqual(editor.text(), "本文変換保存に失敗しても保持")
        self.assertEqual(self.store.load().nodes[self.first].text, "本文変換")


if __name__ == "__main__":
    unittest.main()
