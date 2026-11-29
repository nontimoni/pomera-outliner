"""Session transitions preserve archives, originals and active documents."""
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

try:
    from PyQt5.QtCore import QLockFile
    from pomera.session import DocumentSession, SaveAsTransitionError
    QT_AVAILABLE = True
except ImportError:
    QT_AVAILABLE = False

from pomera.model import Outline
from pomera.storage import AtomicStore


@unittest.skipUnless(QT_AVAILABLE, "PyQt5 is required for document locks")
class SessionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name).resolve()
        self.store = AtomicStore(self.directory / "original.json")
        self.outline = Outline()
        self.first = self.outline.selected_id
        self.outline.set_text(self.first, "保存する原稿😀")
        child = self.outline.add_after(self.first, "子の文章")
        self.outline.indent(child)
        self.store.save(self.outline)
        lock = QLockFile(str(self.store.path) + ".lock")
        lock.setStaleLockTime(0)
        self.assertTrue(lock.tryLock(0))
        self.session = DocumentSession(self.directory, self.store, lock)
        self.session.remember_current()

    def tearDown(self):
        self.session.close()
        self.temp.cleanup()

    def test_date_default_uses_japanese_midnight(self):
        before = datetime(2026, 11, 28, 14, 59, tzinfo=timezone.utc)
        after = datetime(2026, 11, 28, 15, 0, tzinfo=timezone.utc)
        self.assertEqual(DocumentSession.default_save_name(before), "2026-11-28.json")
        self.assertEqual(DocumentSession.default_save_name(after), "2026-11-29.json")

    def test_save_as_archives_then_autosaves_only_fresh_draft(self):
        original = self.store.path.read_bytes()
        self.outline.set_text(self.first, "名前をつける最新の原稿")
        before = self.outline.to_dict()
        target = self.directory / "2026-11-28.json"
        fresh, current = self.session.save_as(self.outline, target)
        archived = target.read_bytes()
        self.assertEqual(AtomicStore(target).load().to_dict(), before)
        self.assertEqual(self.store.path.read_bytes(), original)
        self.assertEqual(self.outline.to_dict(), before)
        self.assertNotEqual(current.path, target)
        self.assertEqual(current.path.parent, self.directory / "drafts")
        self.assertEqual(len(fresh.nodes), 1)
        self.assertEqual(fresh.nodes[fresh.selected_id].text, "")
        self.assertFalse(fresh.undo())
        self.assertFalse(fresh.redo())
        self.assertIsNone(fresh.focus_id)
        fresh.set_text(fresh.selected_id, "次の原稿")
        current.save(fresh)
        self.assertEqual(target.read_bytes(), archived)
        self.assertEqual(DocumentSession.resume_path(self.directory, self.store.path), current.path)
        blocked = QLockFile(str(current.path) + ".lock")
        self.assertFalse(blocked.tryLock(0))
        old_available = QLockFile(str(self.store.path) + ".lock")
        self.assertTrue(old_available.tryLock(0))
        old_available.unlock()

    def test_save_as_same_path_retains_named_content_and_moves_away(self):
        self.outline.set_text(self.first, "同じファイル名で確定")
        expected = self.outline.to_dict()
        fresh, current = self.session.save_as(self.outline, self.store.path)
        self.assertEqual(self.store.load().to_dict(), expected)
        self.assertNotEqual(current.path, self.store.path)
        current.save(fresh)
        self.assertEqual(self.store.load().to_dict(), expected)

    def test_named_save_failure_keeps_session_and_cleans_new_draft(self):
        target = self.directory / "failed.json"
        old_lock = self.session.lock
        before = self.outline.to_dict()
        pointer = self.session.pointer_path.read_bytes()
        actual_save = AtomicStore.save

        def save_or_fail(store, outline):
            if store.path == target:
                raise OSError("disk full")
            return actual_save(store, outline)

        with patch("pomera.session.AtomicStore.save", new=save_or_fail):
            with self.assertRaises(OSError):
                self.session.save_as(self.outline, target)
        self.assertIs(self.session.store, self.store)
        self.assertIs(self.session.lock, old_lock)
        self.assertTrue(old_lock.isLocked())
        self.assertEqual(self.outline.to_dict(), before)
        self.assertEqual(self.session.pointer_path.read_bytes(), pointer)
        self.assertFalse(target.exists())
        self.assertEqual(list((self.directory / "drafts").iterdir()), [])

    def test_pointer_failure_reports_archive_and_keeps_active_document(self):
        target = self.directory / "saved.json"
        before = self.outline.to_dict()
        old_lock = self.session.lock
        pointer = self.session.pointer_path.read_bytes()
        with patch.object(self.session, "_write_pointer", side_effect=OSError("cannot update restart pointer")):
            with self.assertRaises(SaveAsTransitionError) as raised:
                self.session.save_as(self.outline, target)
        self.assertEqual(raised.exception.archived_path, target)
        self.assertEqual(AtomicStore(target).load().to_dict(), before)
        self.assertIs(self.session.store, self.store)
        self.assertIs(self.session.lock, old_lock)
        self.assertTrue(old_lock.isLocked())
        self.assertEqual(self.outline.to_dict(), before)
        self.assertEqual(self.session.pointer_path.read_bytes(), pointer)
        self.assertEqual(list((self.directory / "drafts").iterdir()), [])
        target_lock = QLockFile(str(target) + ".lock")
        self.assertTrue(target_lock.tryLock(0))
        target_lock.unlock()

    def test_locked_save_target_is_never_modified(self):
        target = self.directory / "busy.json"
        AtomicStore(target).save(Outline())
        previous = target.read_bytes()
        lock = QLockFile(str(target) + ".lock")
        self.assertTrue(lock.tryLock(0))
        try:
            with self.assertRaises(OSError):
                self.session.save_as(self.outline, target)
            self.assertEqual(target.read_bytes(), previous)
            self.assertIs(self.session.store, self.store)
        finally:
            lock.unlock()

    def test_resume_rejects_corrupt_or_missing_target_without_writes(self):
        pointer = self.session.pointer_path
        original = self.store.path.read_bytes()
        for payload in (b"{broken", b"[]", b'{"version":true,"current_file":"x"}',
                        json.dumps({"version": 1, "current_file": str(self.directory / "missing.json")}).encode()):
            pointer.write_bytes(payload)
            with self.assertRaises(ValueError):
                DocumentSession.resume_path(self.directory, self.store.path)
            self.assertEqual(pointer.read_bytes(), payload)
            self.assertEqual(self.store.path.read_bytes(), original)
        pointer.unlink()
        self.assertEqual(DocumentSession.resume_path(self.directory, self.store.path), self.store.path)

    def test_open_file_changes_lock_and_resume_target_only_after_success(self):
        target = self.directory / "other.json"
        other = Outline()
        other.set_text(other.selected_id, "開く原稿")
        AtomicStore(target).save(other)
        old_lock = self.session.lock
        loaded, current = self.session.open_file(target)
        self.assertEqual(loaded.to_dict(), other.to_dict())
        self.assertEqual(current.path, target)
        self.assertFalse(old_lock.isLocked())
        self.assertTrue(self.session.lock.isLocked())
        self.assertEqual(DocumentSession.resume_path(self.directory, self.store.path), target)

    def test_open_failure_keeps_lock_and_pointer(self):
        pointer = self.session.pointer_path.read_bytes()
        old_lock = self.session.lock
        missing = self.directory / "missing.json"
        with self.assertRaises(FileNotFoundError):
            self.session.open_file(missing)
        broken = self.directory / "broken.json"
        broken.write_text("{broken", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.session.open_file(broken)
        target = self.directory / "other.json"
        AtomicStore(target).save(Outline())
        with patch.object(self.session, "_write_pointer", side_effect=OSError("pointer failed")):
            with self.assertRaises(OSError):
                self.session.open_file(target)
        self.assertIs(self.session.store, self.store)
        self.assertIs(self.session.lock, old_lock)
        self.assertTrue(old_lock.isLocked())
        self.assertEqual(self.session.pointer_path.read_bytes(), pointer)
        lock = QLockFile(str(target) + ".lock")
        self.assertTrue(lock.tryLock(0))
        lock.unlock()

    def test_reserved_save_destinations_cannot_overwrite_session_or_backup(self):
        pointer = self.session.pointer_path.read_bytes()
        for target in (self.session.pointer_path, self.store.backup_path, self.directory / "pomera-settings.ini"):
            with self.assertRaises(ValueError):
                self.session.save_as(self.outline, target)
        self.assertEqual(self.session.pointer_path.read_bytes(), pointer)
        self.assertTrue(self.session.lock.isLocked())


if __name__ == "__main__":
    unittest.main()
