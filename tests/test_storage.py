import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from pomera.model import Outline
from pomera.storage import AtomicStore


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "draft.json"
        self.store = AtomicStore(self.path)
        self.outline = self.store.load()
        self.node_id = self.outline.selected_id

    def test_utf8_save_backup_and_restore(self):
        self.outline.set_text(self.node_id, "日本語の原稿🌳")
        self.store.save(self.outline)
        self.assertIn("日本語の原稿🌳", self.path.read_text())
        self.outline.set_text(self.node_id, "新しい原稿")
        self.store.save(self.outline)
        self.assertEqual(self.store.load().nodes[self.node_id].text, "新しい原稿")
        self.assertEqual(self.store.load_backup().nodes[self.node_id].text, "日本語の原稿🌳")

    def test_failed_primary_replace_preserves_original(self):
        self.outline.set_text(self.node_id, "saved")
        self.store.save(self.outline)
        before = self.path.read_bytes()
        self.outline.set_text(self.node_id, "unsaved")
        actual_replace = os.replace

        def failing_replace(source, destination):
            if Path(destination) == self.path:
                raise OSError("simulated full disk")
            return actual_replace(source, destination)

        with patch("pomera.storage.os.replace", side_effect=failing_replace):
            with self.assertRaises(OSError):
                self.store.save(self.outline)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.store.load_backup().nodes[self.node_id].text, "saved")
        self.assertEqual(list(self.path.parent.glob("*.tmp")), [])
        self.assertEqual(list(self.path.parent.glob(".*.tmp")), [])

    def test_corrupt_original_never_overwritten_or_rotated(self):
        self.outline.set_text(self.node_id, "good")
        self.store.save(self.outline)
        self.outline.set_text(self.node_id, "second")
        self.store.save(self.outline)
        backup = self.store.backup_path.read_bytes()
        self.path.write_bytes(b"{broken")
        with self.assertRaises(ValueError):
            self.store.load()
        with self.assertRaises(ValueError):
            self.store.save(self.outline)
        self.assertEqual(self.path.read_bytes(), b"{broken")
        self.assertEqual(self.store.backup_path.read_bytes(), backup)
        self.assertEqual(self.store.load_backup().nodes[self.node_id].text, "good")

    def test_invalid_in_memory_document_does_not_touch_disk(self):
        self.store.save(self.outline)
        before = self.path.read_bytes()
        self.outline.nodes[self.node_id].children.append("unknown")
        with self.assertRaises(ValueError):
            self.store.save(self.outline)
        self.assertEqual(self.path.read_bytes(), before)

    def test_permission_error_is_not_swallowed(self):
        with patch("pomera.storage.tempfile.NamedTemporaryFile", side_effect=PermissionError("denied")):
            with self.assertRaises(PermissionError):
                self.store.save(self.outline)
        self.assertFalse(self.path.exists())

    def test_saved_view_state_and_all_fields_roundtrip(self):
        child_id = self.outline.add_after(self.node_id, "子")
        self.outline.indent(child_id)
        self.outline.set_note(self.node_id, "メモ\n二行目")
        self.outline.set_collapsed(self.node_id, True)
        self.outline.toggle_completed(child_id)
        self.outline.zoom(self.node_id)
        self.outline.selected_id = child_id
        expected = self.outline.to_dict()
        self.store.save(self.outline)
        self.assertEqual(self.store.load().to_dict(), expected)


if __name__ == "__main__":
    unittest.main()
