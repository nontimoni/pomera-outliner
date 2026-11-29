"""Tab isolation, safe file transitions, and file-level appearance regressions."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt5.QtGui import QPalette
    from PyQt5.QtWidgets import QApplication, QMessageBox
    QT_AVAILABLE = True
except ImportError:
    QT_AVAILABLE = False

from pomera.model import Outline
from pomera.storage import AtomicStore

if QT_AVAILABLE:
    from pomera.app import MainWindow
    from pomera.session import WorkspaceSession


@unittest.skipUnless(QT_AVAILABLE, "PyQt5 is required for tab tests")
class TabTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name)
        self.initial = Outline()
        self.initial.appearance = {"font_size": 14, "writing_mode": "horizontal"}
        self.initial_store = AtomicStore(self.directory / "outline.json")
        self.initial_store.save(self.initial)
        self.window = MainWindow(self.initial, self.initial_store)
        self.window.show()
        self.app.processEvents()
        self.errors = patch("pomera.app.QMessageBox.critical").start()
        self.warnings = patch("pomera.app.QMessageBox.warning").start()
        self.addCleanup(patch.stopall)

    def tearDown(self):
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()
        self.temp.cleanup()

    def insert(self, text):
        self.window.view.title_edit.insert(text)
        self.app.processEvents()

    def select_tab(self, index):
        self.window.tabs.setCurrentIndex(index)
        self.app.processEvents()

    def text(self, outline=None):
        outline = outline or self.window.outline
        return outline.nodes[outline.roots[0]].text

    def make_file(self, filename, text, size=14, mode="horizontal"):
        outline = Outline()
        outline.set_text(outline.selected_id, text)
        outline.appearance = {"font_size": size, "writing_mode": mode}
        store = AtomicStore(self.directory / filename)
        store.save(outline)
        return store

    def test_switch_preserves_cursor_and_undo_without_crosswriting(self):
        self.insert("最初の原稿")
        first_view = self.window.view
        self.window.view.title_edit.setCursorPosition(2)
        self.window.new_document()
        self.app.processEvents()
        self.assertEqual(self.window.tabs.count(), 2)
        self.insert("別タブの原稿")
        second_outline, second_store = self.window.outline, self.window.store
        self.assertTrue(self.window.save())
        second_bytes = second_store.path.read_bytes()
        self.select_tab(0)
        self.assertIs(self.window.outline, self.initial)
        self.assertIs(self.window.view, first_view)
        self.assertEqual(self.window.view.title_edit.cursorPosition(), 2)
        self.assertEqual(self.text(), "最初の原稿")
        self.window.mutate(self.window.outline.undo)
        self.assertEqual(self.text(), "")
        self.assertTrue(self.window.save())
        self.assertEqual(second_store.path.read_bytes(), second_bytes)
        self.assertEqual(self.text(second_outline), "別タブの原稿")

    def test_appearance_is_independent_and_survives_file_reload(self):
        second = self.make_file("縦書き.json", "縦の原稿", 28, "vertical")
        self.window.open_path(second.path)
        self.app.processEvents()
        self.assertEqual((self.window.font_size, self.window.writing_mode), (28, "vertical"))
        self.assertEqual(self.window.font_spin.value(), 28)
        self.assertTrue(self.window.writing_button.isChecked())
        self.window.set_font_size(32)
        self.assertTrue(self.window.save())
        self.select_tab(0)
        self.assertEqual((self.window.font_size, self.window.writing_mode), (14, "horizontal"))
        self.assertEqual(self.window.font_spin.value(), 14)
        self.assertFalse(self.window.writing_button.isChecked())
        self.window.set_font_size(18)
        self.assertTrue(self.window.save())
        self.select_tab(1)
        self.assertEqual((self.window.font_size, self.window.writing_mode), (32, "vertical"))
        self.assertEqual(self.initial_store.load().appearance,
                         {"font_size": 18, "writing_mode": "horizontal"})
        self.assertEqual(second.load().appearance,
                         {"font_size": 32, "writing_mode": "vertical"})
        # A separate window reading the JSON must honor the file's preferences.
        reloaded = MainWindow(second.load(), AtomicStore(self.directory / "reload.json"))
        try:
            self.assertEqual((reloaded.font_size, reloaded.writing_mode), (32, "vertical"))
            self.assertEqual(reloaded.view.title_edit.font().pointSize(), 32)
        finally:
            reloaded.close()
            reloaded.deleteLater()
            self.app.processEvents()

    def test_opening_same_file_activates_existing_tab(self):
        named = self.make_file("原稿.json", "既存の原稿")
        self.window.open_path(named.path)
        self.app.processEvents()
        opened = self.window.outline
        self.insert("を編集中")
        self.select_tab(0)
        self.window.open_path(named.path.parent / "." / named.path.name)
        self.app.processEvents()
        self.assertEqual(self.window.tabs.count(), 2)
        self.assertEqual(self.window.tabs.currentIndex(), 1)
        self.assertIs(self.window.outline, opened)
        self.assertIn("を編集中", self.text())

    def test_restart_restores_active_tab_and_lazy_view_preferences(self):
        self.insert("再開する横書きの原稿")
        self.window.set_font_size(18)
        self.window.new_document()
        self.app.processEvents()
        self.window.set_font_size(30)
        self.window.set_writing_mode("vertical")
        self.insert("再開する縦書きの原稿")
        self.assertTrue(self.window.save())
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()
        workspace = WorkspaceSession.restore(self.directory)
        active = workspace.active_index
        session = workspace.sessions[active]
        self.window = MainWindow(workspace.outlines[active], session.store,
                                 session=session, workspace=workspace)
        self.window.show()
        self.app.processEvents()
        self.assertEqual(self.window.tabs.count(), 2)
        self.assertEqual(self.window.tabs.currentIndex(), 1)
        self.assertEqual(self.text(), "再開する縦書きの原稿")
        self.assertEqual((self.window.font_size, self.window.writing_mode), (30, "vertical"))
        self.select_tab(0)
        self.assertEqual(self.text(), "再開する横書きの原稿")
        self.assertEqual((self.window.font_size, self.window.writing_mode), (18, "horizontal"))
        self.assertEqual(self.window.font_spin.value(), 18)
        self.assertFalse(self.window.writing_button.isChecked())
        self.select_tab(1)
        self.assertEqual(self.text(), "再開する縦書きの原稿")
        self.assertEqual((self.window.font_size, self.window.writing_mode), (30, "vertical"))

    def test_closing_last_tab_saves_and_opens_blank(self):
        self.insert("閉じても残る原稿")
        old_path = self.window.store.path
        self.window.close_tab(0)
        self.app.processEvents()
        self.assertEqual(self.window.tabs.count(), 1)
        self.assertEqual(self.text(), "")
        self.assertNotEqual(self.window.store.path, old_path)
        self.assertEqual(self.text(self.initial_store.load()), "閉じても残る原稿")

    def test_save_as_replaces_only_active_tab_with_blank(self):
        self.insert("残しておく最初のタブ")
        self.window.new_document()
        self.app.processEvents()
        self.insert("名前をつける原稿")
        self.window.set_font_size(26)
        self.window.set_writing_mode("vertical")
        target = self.directory / "保存した原稿.json"
        with patch("pomera.app.QFileDialog.getSaveFileName", return_value=(str(target), "")), \
                patch("pomera.app.QMessageBox.question", return_value=QMessageBox.Yes):
            self.assertTrue(self.window.save_as())
        self.app.processEvents()
        self.assertEqual(self.window.tabs.count(), 2)
        self.assertEqual(self.text(), "")
        self.assertEqual((self.window.font_size, self.window.writing_mode), (26, "vertical"))
        self.assertEqual(self.text(AtomicStore(target).load()), "名前をつける原稿")
        self.select_tab(0)
        self.assertIs(self.window.outline, self.initial)
        self.assertEqual(self.text(), "残しておく最初のタブ")
        self.assertEqual((self.window.font_size, self.window.writing_mode), (14, "horizontal"))

    def test_failed_save_prevents_tab_close_and_preserves_text(self):
        self.insert("保存に失敗しても残す")
        original = self.window.outline
        with patch.object(self.window.store, "save", side_effect=OSError("disk full")):
            self.window.close_tab(0)
        self.assertEqual(self.window.tabs.count(), 1)
        self.assertIs(self.window.outline, original)
        self.assertEqual(self.text(), "保存に失敗しても残す")
        self.assertTrue(self.window.dirty)
        self.errors.assert_called()

    def test_failed_save_prevents_tab_switch_and_preserves_selection(self):
        second = self.make_file("別の原稿.json", "移動先の原稿")
        self.window.open_path(second.path)
        self.select_tab(0)
        self.insert("切替前の未保存の原稿")
        original_view = self.window.view
        original_view.title_edit.setSelection(1, 3)
        with patch.object(self.window.store, "save", side_effect=OSError("disk full")):
            self.select_tab(1)
        self.assertEqual(self.window.tabs.currentIndex(), 0)
        self.assertIs(self.window.outline, self.initial)
        self.assertIs(self.window.view, original_view)
        self.assertEqual(self.window.view.title_edit.selectedText(), "替前の")
        self.assertEqual(self.text(), "切替前の未保存の原稿")
        self.assertEqual(self.text(second.load()), "移動先の原稿")
        self.assertTrue(self.window.dirty)
        self.errors.assert_called()

    def test_empty_title_has_no_prompt_in_either_writing_mode(self):
        self.assertEqual(self.window.view.title_edit.placeholderText(), "")
        self.window.set_writing_mode("vertical")
        self.assertEqual(self.window.view.title_edit._placeholder, "")
        self.assertEqual(self.text(), "")

    def test_dark_manuscript_text_is_white_in_both_modes(self):
        self.window.theme = "dark"
        self.window.apply_theme()
        for key in ("text", "note", "completed", "selection_text"):
            self.assertEqual(self.window.colors[key].lower(), "#ffffff")
        for mode in ("horizontal", "vertical"):
            self.window.set_writing_mode(mode)
            self.assertEqual(self.window.view.title_edit.palette().color(QPalette.Text).name(), "#ffffff")
            self.assertEqual(self.window.view.note_edit.palette().color(QPalette.Text).name(), "#ffffff")


if __name__ == "__main__":
    unittest.main()
