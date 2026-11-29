"""Naming a draft preserves its active model, durable recovery and document lock."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

try:
    import yaml
    from PyQt5.QtCore import QLockFile
    from pomera.canvas_storage import CanvasStore
    from pomera.session import WorkspaceSession
    AVAILABLE = True
except ImportError:
    AVAILABLE = False

from pomera.model import Outline
from pomera.storage import AtomicStore


@unittest.skipUnless(AVAILABLE, "Qt and PyYAML are required")
class NamedSessionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name).resolve()
        self.state = self.directory / "state"
        self.workspace = WorkspaceSession.restore(self.state)
        self.session = self.workspace.sessions[0]
        self.document = self.workspace.outlines[0]
        self.first = self.document.selected_id
        self.document.set_text(self.first, "まだ命名していない最新の本文")

    def tearDown(self):
        self.workspace.close()
        self.temp.cleanup()

    def assert_available(self, target):
        lock = QLockFile(str(target) + ".lock")
        self.assertTrue(lock.tryLock(0))
        lock.unlock()

    def assert_held(self, target):
        lock = QLockFile(str(target) + ".lock")
        self.assertFalse(lock.tryLock(0))

    def test_naming_preserves_model_undo_and_lock_then_resumes_named_file(self):
        previous_store = self.session.store
        old_lock = self.session.lock
        target = self.directory / "書きかけ.json"
        current = self.session.save_named(self.document, target)
        self.assertIs(current, self.session.store)
        self.assertEqual(current.path, target)
        self.assertIs(self.workspace.outlines[0], self.document)
        self.assertEqual(current.load().nodes[self.first].text, "まだ命名していない最新の本文")
        self.assertEqual(previous_store.load().nodes[self.first].text, "まだ命名していない最新の本文")
        self.assertTrue(self.document.undo())
        self.assertEqual(self.document.nodes[self.first].text, "")
        self.assertTrue(self.document.redo())
        self.assertFalse(old_lock.isLocked())
        self.assert_available(previous_store.path)
        self.assert_held(target)
        recovery_bytes = previous_store.path.read_bytes()
        self.document.set_text(self.first, "名前付きのまま書き続ける")
        current.save(self.document)
        self.assertEqual(previous_store.path.read_bytes(), recovery_bytes)
        self.workspace.close()
        self.workspace = WorkspaceSession.restore(self.state)
        self.assertEqual(self.workspace.sessions[0].store.path, target)
        self.assertEqual(self.workspace.outlines[0].nodes[self.first].text, "名前付きのまま書き続ける")
        self.assert_held(target)

    def test_target_write_failure_keeps_latest_recovery_and_original_pointer(self):
        previous_store, old_lock = self.session.store, self.session.lock
        pointer = self.workspace.pointer_path.read_bytes()
        target = self.directory / "失敗.json"
        actual_save = AtomicStore.save

        def save_or_fail(store, document):
            if store.path == target:
                raise OSError("disk full")
            return actual_save(store, document)

        with patch("pomera.session.AtomicStore.save", new=save_or_fail):
            with self.assertRaises(OSError):
                self.session.save_named(self.document, target)
        self.assertIs(self.session.store, previous_store)
        self.assertIs(self.session.lock, old_lock)
        self.assertTrue(old_lock.isLocked())
        self.assertEqual(previous_store.load().nodes[self.first].text, "まだ命名していない最新の本文")
        self.assertEqual(self.workspace.pointer_path.read_bytes(), pointer)
        self.assertFalse(target.exists())
        self.assert_available(target)

    def test_restart_manifest_failure_retains_both_copies_and_active_draft_lock(self):
        previous_store, old_lock = self.session.store, self.session.lock
        pointer = self.workspace.pointer_path.read_bytes()
        target = self.directory / "保存できたコピー.json"
        with patch.object(self.workspace, "_write_manifest", side_effect=OSError("read only")):
            with self.assertRaises(OSError):
                self.session.save_named(self.document, target)
        self.assertIs(self.session.store, previous_store)
        self.assertIs(self.session.lock, old_lock)
        self.assertTrue(old_lock.isLocked())
        self.assertIs(self.workspace.outlines[0], self.document)
        self.assertEqual(AtomicStore(target).load().to_dict(), previous_store.load().to_dict())
        self.assertEqual(self.workspace.pointer_path.read_bytes(), pointer)
        self.assert_available(target)

    def test_named_target_overwrite_retains_previous_bytes_in_backup(self):
        target = self.directory / "既存原稿.json"
        old = Outline()
        old.set_text(old.selected_id, "上書き前の内容")
        AtomicStore(target).save(old)
        previous = target.read_bytes()
        store = self.session.save_named(self.document, target)
        self.assertEqual(store.backup_path.read_bytes(), previous)
        self.assertEqual(store.load().nodes[self.first].text, "まだ命名していない最新の本文")

    def test_locked_or_other_open_target_is_not_overwritten(self):
        target = self.directory / "別の原稿.json"
        AtomicStore(target).save(Outline())
        original = target.read_bytes()
        lock = QLockFile(str(target) + ".lock")
        self.assertTrue(lock.tryLock(0))
        try:
            with self.assertRaises(OSError):
                self.session.save_named(self.document, target)
        finally:
            lock.unlock()
        self.workspace.open_file(target)
        with self.assertRaises(ValueError):
            self.session.save_named(self.document, target)
        self.assertEqual(target.read_bytes(), original)

    def test_canvas_name_copies_assets_preserves_model_and_adopts_vault_lock(self):
        index, document, session = self.workspace.new_document(kind="thinkdraw")
        item = document.create_text("名前付きキャンバス", 50, 70)
        previous_store, old_lock = session.store, session.lock
        asset = previous_store.path.parent / "assets" / "reference.txt"
        asset.parent.mkdir()
        asset.write_bytes(b"keep attached bytes")
        target = self.directory / "アイデア.thinkdraw" / "root.md"
        store = session.save_named(document, target)
        self.assertEqual(store.path, target)
        self.assertEqual(store.load().nodes[item]["title"], "名前付きキャンバス")
        self.assertEqual((target.parent / "assets" / "reference.txt").read_bytes(), b"keep attached bytes")
        self.assertIs(self.workspace.outlines[index], document)
        self.assertFalse(old_lock.isLocked())
        self.assert_available(previous_store.path.parent)
        self.assert_held(target.parent)
        self.workspace.close()
        self.workspace = WorkspaceSession.restore(self.state)
        self.assertEqual(self.workspace.active_index, index)
        self.assertEqual(self.workspace.sessions[index].store.path, target)
        self.assertEqual(self.workspace.outlines[index].nodes[item]["title"], "名前付きキャンバス")

    def test_canvas_copy_failure_keeps_latest_draft_and_does_not_change_restart(self):
        index, document, session = self.workspace.new_document(kind="thinkdraw")
        item = document.create_text("コピー失敗でも残す", 0, 0)
        source, old_lock = session.store, session.lock
        pointer = self.workspace.pointer_path.read_bytes()
        target = self.directory / "失敗.thinkdraw" / "root.md"
        with patch.object(source, "copy_to", side_effect=OSError("copy failure")):
            with self.assertRaises(OSError):
                session.save_named(document, target)
        self.assertIs(session.store, source)
        self.assertIs(session.lock, old_lock)
        self.assertTrue(old_lock.isLocked())
        self.assertEqual(source.load().nodes[item]["title"], "コピー失敗でも残す")
        self.assertEqual(self.workspace.pointer_path.read_bytes(), pointer)
        self.assert_available(target.parent)


if __name__ == "__main__":
    unittest.main()
