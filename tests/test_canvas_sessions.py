"""Mixed outline and ThinkDraw tab persistence without cross-document writes."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

try:
    import yaml
    from PyQt5.QtCore import QLockFile
    from pomera.canvas_model import CanvasDocument
    from pomera.canvas_storage import CanvasStore
    from pomera.session import (DocumentSession, SaveAsTransitionError,
                                WorkspaceSession, document_path, store_for_path)
    CANVAS_AVAILABLE = True
except ImportError:
    CANVAS_AVAILABLE = False

from pomera.storage import AtomicStore


@unittest.skipUnless(CANVAS_AVAILABLE, "PyQt5 and PyYAML are required for canvas sessions")
class CanvasSessionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name).resolve()
        self.state_dir = self.directory / "state"
        self.workspace = WorkspaceSession.restore(self.state_dir)

    def tearDown(self):
        self.workspace.close()
        self.temp.cleanup()

    def make_canvas(self, name="canvas.thinkdraw"):
        document = CanvasDocument()
        node = document.create_text("互換キャンバス", 120, 80)
        document.appearance["font_size"] = 24
        store = CanvasStore(self.directory / name / "root.md")
        store.save(document)
        return document, store, node

    def test_canvas_folder_and_root_open_the_same_tab(self):
        document, store, node = self.make_canvas()
        first_index, opened, session = self.workspace.open_file(store.path.parent)
        opened.set_text(node, "編集中の内容")
        index, same, same_session = self.workspace.open_file(store.path)
        self.assertEqual(index, first_index)
        self.assertIs(same, opened)
        self.assertIs(same_session, session)
        self.assertEqual(len(self.workspace.sessions), 2)
        self.assertEqual(same.nodes[node]["title"], "編集中の内容")
        self.assertEqual(document_path(store.path.parent), store.path)
        with self.assertRaises(ValueError):
            document_path(store.path.parent / (node + ".md"))

    def test_restore_mixed_tabs_and_canvas_font(self):
        document, store, node = self.make_canvas()
        self.workspace.open_file(store.path)
        self.workspace.new_document({"font_size": 28, "writing_mode": "vertical"}, kind="thinkdraw")
        self.workspace.activate(1)
        paths = [session.store.path for session in self.workspace.sessions]
        self.workspace.close()
        self.workspace = WorkspaceSession.restore(self.state_dir)
        self.assertEqual([session.store.path for session in self.workspace.sessions], paths)
        self.assertEqual(self.workspace.active_index, 1)
        self.assertEqual(self.workspace.outlines[1].nodes[node]["title"], "互換キャンバス")
        self.assertEqual(self.workspace.outlines[1].appearance["font_size"], 24)
        self.assertEqual(self.workspace.outlines[2].appearance,
                         {"font_size": 28, "writing_mode": "horizontal"})
        self.assertIsInstance(self.workspace.sessions[0].store, AtomicStore)
        self.assertIsInstance(self.workspace.sessions[1].store, CanvasStore)
        locked = QLockFile(str(store.path.parent) + ".lock")
        self.assertFalse(locked.tryLock(0))

    def test_save_as_copies_assets_then_blanks_only_canvas_tab(self):
        document, source, node = self.make_canvas()
        assets = source.path.parent / "assets"
        assets.mkdir()
        (assets / "image.txt").write_text("attachment bytes")
        _, opened, session = self.workspace.open_file(source.path)
        opened.set_text(node, "保存する内容")
        outline_path = self.workspace.sessions[0].store.path
        outline_bytes = outline_path.read_bytes()
        target = self.directory / "saved.thinkdraw" / "root.md"
        fresh, store = session.save_as(opened, target)
        self.assertEqual(fresh.kind, "thinkdraw")
        self.assertEqual(set(fresh.nodes), {"root"})
        self.assertEqual(fresh.appearance["font_size"], 24)
        self.assertIs(self.workspace.outlines[1], fresh)
        self.assertEqual(outline_path.read_bytes(), outline_bytes)
        self.assertEqual(CanvasStore(target).load().nodes[node]["title"], "保存する内容")
        self.assertEqual((target.parent / "assets" / "image.txt").read_text(), "attachment bytes")
        self.assertNotEqual(store.path, target)
        saved_bytes = target.read_bytes()
        fresh.create_text("次の内容", 0, 0)
        store.save(fresh)
        self.assertEqual(target.read_bytes(), saved_bytes)

    def test_canvas_save_as_current_folder_keeps_named_content(self):
        _, source, node = self.make_canvas()
        _, opened, session = self.workspace.open_file(source.path)
        opened.set_text(node, "同じ保存先")
        fresh, store = session.save_as(opened, source.path.parent)
        self.assertEqual(CanvasStore(source.path).load().nodes[node]["title"], "同じ保存先")
        self.assertEqual(set(fresh.nodes), {"root"})
        self.assertNotEqual(store.path, source.path)

    def test_copy_and_new_document_failures_keep_tab_and_clean_drafts(self):
        _, source, _ = self.make_canvas()
        _, opened, session = self.workspace.open_file(source.path)
        before = self.workspace.pointer_path.read_bytes()
        drafts = self.state_dir / "drafts"
        with patch.object(session.store, "copy_to", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                session.save_as(opened, self.directory / "failed.thinkdraw")
        self.assertIs(self.workspace.outlines[1], opened)
        self.assertEqual(session.store.path, source.path)
        self.assertEqual(self.workspace.pointer_path.read_bytes(), before)
        self.assertEqual(list(drafts.iterdir()), [])
        with patch.object(self.workspace, "_write_manifest", side_effect=OSError("read only")):
            with self.assertRaises(OSError):
                self.workspace.new_document(kind="thinkdraw")
        self.assertEqual(list(drafts.iterdir()), [])
        self.assertEqual(len(self.workspace.sessions), 2)

    def test_partial_success_keeps_export_and_original_active_tab(self):
        _, source, node = self.make_canvas()
        _, opened, session = self.workspace.open_file(source.path)
        target = self.directory / "export.thinkdraw" / "root.md"
        before = self.workspace.pointer_path.read_bytes()
        with patch.object(self.workspace, "_write_manifest", side_effect=OSError("read only")):
            with self.assertRaises(SaveAsTransitionError):
                session.save_as(opened, target)
        self.assertEqual(CanvasStore(target).load().nodes[node]["title"], "互換キャンバス")
        self.assertEqual(session.store.path, source.path)
        self.assertIs(self.workspace.outlines[1], opened)
        self.assertTrue(session.lock.isLocked())
        self.assertEqual(self.workspace.pointer_path.read_bytes(), before)
        self.assertEqual(list((self.state_dir / "drafts").iterdir()), [])

    def test_other_open_vault_and_descendants_cannot_be_overwritten(self):
        _, first, _ = self.make_canvas("first.thinkdraw")
        _, second, _ = self.make_canvas("second.thinkdraw")
        _, first_document, first_session = self.workspace.open_file(first.path)
        self.workspace.open_file(second.path)
        before = second.path.read_bytes()
        with self.assertRaises(ValueError):
            first_session.save_as(first_document, second.path)
        with self.assertRaises(ValueError):
            first_session.save_as(first_document, second.path.parent / "nested.thinkdraw")
        with self.assertRaises(ValueError):
            self.workspace.sessions[0].save_as(self.workspace.outlines[0], second.path.parent / "outline.json")
        self.assertEqual(second.path.read_bytes(), before)

    def test_invalid_kind_does_not_create_a_file_or_tab(self):
        before = self.workspace.pointer_path.read_bytes()
        with self.assertRaises(ValueError):
            self.workspace.new_document(kind="unsupported")
        self.assertEqual(len(self.workspace.sessions), 1)
        self.assertEqual(self.workspace.pointer_path.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
