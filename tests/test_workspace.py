"""Tab persistence and failure isolation for independent document sessions."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

try:
    from PyQt5.QtCore import QLockFile
    from pomera.session import DocumentSession, WorkspaceSession, SaveAsTransitionError
    QT_AVAILABLE = True
except ImportError:
    QT_AVAILABLE = False

from pomera.model import Outline
from pomera.storage import AtomicStore


@unittest.skipUnless(QT_AVAILABLE, "PyQt5 is required for document locks")
class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name).resolve()
        self.workspace = WorkspaceSession.restore(self.directory)

    def tearDown(self):
        self.workspace.close()
        self.temp.cleanup()

    def manuscript(self, name, text="別の原稿"):
        path = self.directory / name
        outline = Outline()
        outline.set_text(outline.selected_id, text)
        AtomicStore(path).save(outline)
        return path

    def pointer(self):
        return self.workspace.pointer_path.read_bytes()

    def assert_unlocked(self, path):
        lock = QLockFile(str(path) + ".lock")
        self.assertTrue(lock.tryLock(0), str(path))
        lock.unlock()

    def test_restores_every_tab_active_selection_and_independent_appearance(self):
        first = self.workspace.outlines[0]
        first.appearance = {"font_size": 18, "writing_mode": "vertical"}
        self.workspace.sessions[0].store.save(first)
        second_path = self.manuscript("two.json")
        self.workspace.open_file(second_path)
        self.workspace.new_document({"font_size": 32, "writing_mode": "horizontal"})
        paths = [session.store.path for session in self.workspace.sessions]
        self.workspace.activate(1)
        self.workspace.close()
        self.workspace = WorkspaceSession.restore(self.directory)
        self.assertEqual([session.store.path for session in self.workspace.sessions], paths)
        self.assertEqual(self.workspace.active_index, 1)
        self.assertEqual(self.workspace.outlines[0].appearance, first.appearance)
        self.assertEqual(self.workspace.outlines[2].appearance["font_size"], 32)
        for path in paths:
            lock = QLockFile(str(path) + ".lock")
            self.assertFalse(lock.tryLock(0))

    def test_legacy_pointer_migrates_after_successful_load(self):
        self.workspace.close()
        path = self.manuscript("legacy.json")
        pointer = self.directory / "session.json"
        pointer.write_text(json.dumps({"version": 1, "current_file": str(path)}))
        self.workspace = WorkspaceSession.restore(self.directory)
        self.assertEqual(self.workspace.sessions[0].store.path, path)
        self.assertEqual(json.loads(pointer.read_text())["version"], 2)
        self.assertEqual(DocumentSession.resume_path(self.directory, path), path)

    def test_duplicate_open_uses_existing_live_model_without_new_lock(self):
        current = self.workspace.outlines[0]
        current.set_text(current.selected_id, "未保存の編集")
        original_path = self.workspace.sessions[0].store.path
        self.workspace.open_file(self.manuscript("second.json"))
        alias = self.directory / "alias.json"
        alias.symlink_to(original_path)
        index, outline, session = self.workspace.open_file(alias)
        self.assertEqual(index, 0)
        self.assertIs(outline, current)
        self.assertEqual(len(self.workspace.sessions), 2)
        self.assertEqual(outline.nodes[outline.selected_id].text, "未保存の編集")

    def test_save_as_replaces_only_one_tab_and_copies_display_preferences(self):
        self.workspace.open_file(self.manuscript("second.json"))
        first_session = self.workspace.sessions[0]
        first_model = self.workspace.outlines[0]
        first_model.appearance = {"font_size": 26, "writing_mode": "vertical"}
        first_model.set_text(first_model.selected_id, "保存して次へ")
        second_path = self.workspace.sessions[1].store.path
        second_bytes = second_path.read_bytes()
        target = self.directory / "named.json"
        fresh, store = first_session.save_as(first_model, target)
        self.assertIs(self.workspace.outlines[0], fresh)
        self.assertEqual(self.workspace.active_index, 1)
        self.assertEqual(self.workspace.sessions[1].store.path, second_path)
        self.assertEqual(second_path.read_bytes(), second_bytes)
        self.assertEqual(fresh.appearance, first_model.appearance)
        self.assertIsNot(fresh.appearance, first_model.appearance)
        self.assertEqual(fresh.nodes[fresh.selected_id].text, "")
        self.assertEqual(AtomicStore(target).load().nodes[first_model.selected_id].text, "保存して次へ")
        self.assertEqual(json.loads(self.pointer())["files"][0], str(store.path))

    def test_save_as_cannot_overwrite_other_tab_or_backup(self):
        self.workspace.open_file(self.manuscript("second.json"))
        first, second = self.workspace.sessions
        before = second.store.path.read_bytes()
        for target in (second.store.path, second.store.backup_path):
            with self.assertRaises(ValueError):
                first.save_as(self.workspace.outlines[0], target)
        self.assertEqual(second.store.path.read_bytes(), before)
        self.assertEqual(len(self.workspace.sessions), 2)

    def test_save_as_manifest_failure_preserves_all_tabs_and_named_archive(self):
        self.workspace.open_file(self.manuscript("second.json"))
        source = self.workspace.sessions[1]
        previous_path = source.store.path
        before = self.pointer()
        target = self.directory / "named.json"
        with patch.object(self.workspace, "_write_manifest", side_effect=OSError("disk full")):
            with self.assertRaises(SaveAsTransitionError):
                source.save_as(self.workspace.outlines[1], target)
        self.assertTrue(target.exists())
        self.assertEqual(source.store.path, previous_path)
        self.assertEqual(self.pointer(), before)
        self.assertTrue(source.lock.isLocked())
        self.assertEqual(list((self.directory / "drafts").iterdir()), [])

    def test_failed_open_activate_close_keep_manifest_state_and_locks(self):
        second = self.manuscript("second.json")
        before = self.pointer()
        with patch.object(self.workspace, "_write_manifest", side_effect=OSError("read only")):
            with self.assertRaises(OSError):
                self.workspace.open_file(second)
        self.assertEqual(len(self.workspace.sessions), 1)
        self.assertEqual(self.pointer(), before)
        self.assert_unlocked(second)
        self.workspace.open_file(second)
        before = self.pointer()
        with patch.object(self.workspace, "_write_manifest", side_effect=OSError("read only")):
            with self.assertRaises(OSError):
                self.workspace.activate(0)
            with self.assertRaises(OSError):
                self.workspace.close_document(0)
        self.assertEqual(self.workspace.active_index, 1)
        self.assertEqual(len(self.workspace.sessions), 2)
        self.assertTrue(all(session.lock.isLocked() for session in self.workspace.sessions))
        self.assertEqual(self.pointer(), before)

    def test_failed_new_document_cleans_only_new_draft_and_keeps_tabs(self):
        before = self.pointer()
        with patch.object(self.workspace, "_write_manifest", side_effect=OSError("read only")):
            with self.assertRaises(OSError):
                self.workspace.new_document()
        self.assertEqual(len(self.workspace.sessions), 1)
        self.assertEqual(self.pointer(), before)
        self.assertEqual(list((self.directory / "drafts").iterdir()), [])

    def test_failed_restore_keeps_manifest_and_releases_earlier_document_locks(self):
        second = self.manuscript("second.json")
        self.workspace.open_file(second)
        first = self.workspace.sessions[0].store.path
        before = self.pointer()
        self.workspace.close()
        second.write_text("{bad json")
        with self.assertRaises(ValueError):
            WorkspaceSession.restore(self.directory)
        self.assertEqual(self.pointer(), before)
        self.assert_unlocked(first)
        self.assert_unlocked(second)
        self.assert_unlocked(self.directory / "session.json")

    def test_locked_workspace_cannot_be_replaced_by_explicit_file(self):
        path = self.manuscript("second.json")
        before = self.pointer()
        with self.assertRaises(OSError):
            WorkspaceSession.restore(self.directory, path)
        self.assertEqual(self.pointer(), before)
        self.assert_unlocked(path)

    def test_closing_tab_updates_active_index_and_leaves_file_intact(self):
        second = self.manuscript("second.json")
        self.workspace.open_file(second)
        self.workspace.new_document()
        self.workspace.activate(1)
        self.workspace.close_document(0)
        self.assertEqual(self.workspace.active_index, 0)
        self.workspace.close_document(0)
        self.assertTrue(second.exists())
        self.assert_unlocked(second)
        self.assertEqual(len(self.workspace.sessions), 1)
        with self.assertRaises(ValueError):
            self.workspace.close_document(0)


if __name__ == "__main__":
    unittest.main()
