"""GUI regressions for archiving a named manuscript and starting a fresh draft."""
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt5.QtWidgets import QApplication, QMessageBox
    QT_AVAILABLE = True
except ImportError:
    QT_AVAILABLE = False

from pomera.model import Outline
from pomera.storage import AtomicStore

if QT_AVAILABLE:
    from pomera.app import MainWindow


@unittest.skipUnless(QT_AVAILABLE, "PyQt5 is required for save workflow tests")
class SaveWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name)
        self.initial = Outline()
        self.first = self.initial.roots[0]
        self.store = AtomicStore(self.directory / "outline.json")
        self.window = MainWindow(self.initial, self.store)
        self.window.show()
        self.app.processEvents()
        self.errors = patch("pomera.app.QMessageBox.critical").start()
        self.warnings = patch("pomera.app.QMessageBox.warning").start()
        self.addCleanup(patch.stopall)

    def tearDown(self):
        self.window.timer.stop()
        self.window.dirty = False
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()
        self.temp.cleanup()

    def seed_manuscript(self):
        self.initial.set_text(self.first, "日本語の原稿😀")
        child = self.initial.add_after(self.first, "保存したい子項目")
        self.initial.indent(child)
        self.initial.set_note(self.first, "補足\n二行目")
        self.initial.set_collapsed(self.first, True)
        self.window.view.rebuild(self.first)
        self.window.changed()
        return self.initial.to_dict()

    def choose_save_path(self, target, overwrite=True):
        with patch("pomera.app.QFileDialog.getSaveFileName", return_value=(str(target), "Pomera原稿 (*.json)")), \
                patch("pomera.app.QMessageBox.question", return_value=QMessageBox.Yes if overwrite else QMessageBox.No):
            result = self.window.save_as()
        self.app.processEvents()
        return result

    def assert_blank(self):
        self.assertEqual(len(self.window.outline.nodes), 1)
        node = self.window.outline.nodes[self.window.outline.roots[0]]
        self.assertEqual((node.text, node.note, node.children), ("", "", []))
        self.assertIsNone(self.window.outline.focus_id)
        self.assertEqual(self.window.view.outline, self.window.outline)
        self.assertEqual(self.window.view.title_edit.text(), "")

    def test_default_name_is_todays_japan_date_and_cancel_keeps_work(self):
        before = self.seed_manuscript()
        today = datetime.now(timezone(timedelta(hours=9))).strftime("%Y-%m-%d")
        with patch("pomera.app.QFileDialog.getSaveFileName", return_value=("", "")) as dialog:
            self.window.save_as()
        initial_path = dialog.call_args.args[2]
        self.assertEqual(Path(initial_path).name, today + ".json")
        self.assertIs(self.window.outline, self.initial)
        self.assertIs(self.window.store, self.store)
        self.assertEqual(self.window.outline.to_dict(), before)
        self.assertTrue(self.window.dirty)
        self.assertTrue(self.window.timer.isActive())

    def test_named_save_keeps_snapshot_and_new_autosave_cannot_overwrite_it(self):
        before = self.seed_manuscript()
        target = self.directory / "完成原稿.json"
        self.choose_save_path(target)
        self.assertEqual(AtomicStore(target).load().to_dict(), before)
        archived = target.read_bytes()
        self.assert_blank()
        self.assertNotEqual(self.window.store.path.resolve(), target.resolve())
        self.assertNotEqual(self.window.store.path.resolve(), self.store.path.resolve())
        self.assertFalse(self.window.outline.undo())
        self.window.view.title_edit.insert("次の原稿")
        self.assertTrue(self.window.save())
        self.assertEqual(target.read_bytes(), archived)
        self.assertEqual(self.window.store.load().nodes[self.window.outline.selected_id].text, "次の原稿")

    def test_new_document_menu_undo_targets_current_outline(self):
        self.seed_manuscript()
        target = self.directory / "完成.json"
        self.choose_save_path(target)
        self.window.view.title_edit.insert("新しい文")
        self.window.outline.boundary()
        self.window.view.title_edit.insert("を追加")
        undo_action = next(action for menu in self.window.menuBar().actions() if menu.menu()
                           for action in menu.menu().actions() if action.text() == "元に戻す")
        undo_action.trigger()
        self.app.processEvents()
        self.assertEqual(self.window.outline.nodes[self.window.outline.selected_id].text, "新しい文")
        self.assertEqual(AtomicStore(target).load().nodes[self.first].text, "日本語の原稿😀")

    def test_failed_save_as_leaves_current_model_and_view_intact(self):
        before = self.seed_manuscript()
        view = self.window.view
        with patch.object(self.window.session, "save_as", side_effect=OSError("disk full")):
            self.choose_save_path(self.directory / "失敗.json")
        self.assertIs(self.window.outline, self.initial)
        self.assertIs(self.window.store, self.store)
        self.assertIs(self.window.view, view)
        self.assertEqual(self.window.outline.to_dict(), before)
        self.assertTrue(self.window.dirty)
        self.assertTrue(self.window.timer.isActive())
        self.errors.assert_called()

    def test_saving_to_current_path_preserves_named_copy_when_new_draft_opens(self):
        before = self.seed_manuscript()
        self.assertTrue(self.window.save())
        self.choose_save_path(self.store.path)
        self.assert_blank()
        self.assertEqual(self.store.load().to_dict(), before)
        self.window.view.title_edit.insert("別の原稿")
        self.assertTrue(self.window.save())
        self.assertEqual(self.store.load().to_dict(), before)

    def test_existing_name_declined_does_not_change_either_document(self):
        before = self.seed_manuscript()
        target = self.directory / "既存.json"
        existing = Outline()
        existing.set_text(existing.selected_id, "以前の原稿")
        AtomicStore(target).save(existing)
        payload = target.read_bytes()
        self.choose_save_path(target, overwrite=False)
        self.assertEqual(target.read_bytes(), payload)
        self.assertIs(self.window.outline, self.initial)
        self.assertEqual(self.window.outline.to_dict(), before)
        self.assertTrue(self.window.timer.isActive())

    def test_named_save_preserves_vertical_font_and_theme_for_blank_draft(self):
        self.seed_manuscript()
        self.window.theme = "dark"
        self.window.apply_theme()
        self.window.set_font_size(24)
        self.window.set_writing_mode("vertical")
        settings_file = self.window.settings.fileName()
        self.choose_save_path(self.directory / "縦書き原稿.json")
        self.assert_blank()
        self.assertEqual(self.window.theme, "dark")
        self.assertEqual(self.window.font_size, 24)
        self.assertEqual(self.window.writing_mode, "vertical")
        self.assertEqual(self.window.view.title_edit.font().pointSize(), 24)
        self.assertEqual(self.window.settings.fileName(), settings_file)
        self.window.view.title_edit.insert("新稿")
        self.assertEqual(self.window.outline.nodes[self.window.outline.selected_id].text, "新稿")

    def test_open_named_manuscript_then_overwrite_only_updates_that_file(self):
        before = self.seed_manuscript()
        target = self.directory / "再編集.json"
        self.choose_save_path(target)
        draft_store = self.window.store
        self.window.view.title_edit.insert("作業中の別原稿")
        with patch("pomera.app.QFileDialog.getOpenFileName", return_value=(str(target), "Pomera原稿 (*.json)")):
            self.window.open_document()
        self.app.processEvents()
        self.assertEqual(self.window.store.path.resolve(), target.resolve())
        self.assertEqual(self.window.outline.to_dict(), before)
        draft_bytes = draft_store.path.read_bytes()
        self.window.view.title_edit.insert("・追記")
        self.assertTrue(self.window.save(show_error=True))
        self.assertIn("・追記", AtomicStore(target).load().nodes[self.first].text)
        self.assertEqual(draft_store.path.read_bytes(), draft_bytes)


if __name__ == "__main__":
    unittest.main()
