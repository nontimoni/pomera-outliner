"""Plain manuscripts use a single text field in the v1 JSON format."""
import tempfile
import unittest
from pathlib import Path

from pomera.model import Outline
from pomera.storage import AtomicStore

try:
    from pomera.session import WorkspaceSession
except ImportError:
    WorkspaceSession = None


BODY = "\n　書き出し🌳\n\n\t二行目  \n\t\n"


class PlainModelTests(unittest.TestCase):
    def test_legacy_multiline_outline_stays_an_outline_without_a_kind_field(self):
        outline = Outline()
        outline.set_text(outline.selected_id, BODY)
        payload = outline.to_dict()
        self.assertNotIn("kind", payload)
        restored = Outline.from_dict(payload)
        self.assertEqual(restored.kind, "outline")
        self.assertEqual(restored.to_dict(), payload)

    def test_plain_round_trip_and_backup_preserve_every_character(self):
        with tempfile.TemporaryDirectory() as directory:
            store = AtomicStore(Path(directory) / "本文.json")
            document = Outline(kind="plain")
            document.set_text(document.selected_id, BODY)
            store.save(document)
            document.set_text(document.selected_id, BODY + "続き")
            store.save(document)
            self.assertEqual(store.load().to_dict(), document.to_dict())
            saved = store.load_backup()
            self.assertEqual(saved.kind, "plain")
            self.assertEqual(saved.to_dict()["kind"], "plain")
            self.assertEqual(saved.roots, [saved.selected_id])
            self.assertEqual(len(saved.nodes), 1)
            self.assertEqual(saved.nodes[saved.selected_id].text, BODY)

    def test_unknown_kind_is_rejected(self):
        for kind in (None, False, [], "thinkdraw", "unknown"):
            with self.subTest(kind=kind):
                with self.assertRaises(ValueError):
                    Outline(kind=kind)
                with self.assertRaises(ValueError):
                    Outline.from_dict(dict(Outline().to_dict(), kind=kind))

    def test_plain_tag_cannot_hide_outline_content_or_metadata(self):
        outline = Outline()
        root = outline.selected_id
        outline.set_text(root, BODY)
        variants = {}
        for key, value in (("note", "メモ"), ("completed", True), ("collapsed", True)):
            payload = outline.to_dict()
            payload["nodes"][root][key] = value
            variants[key] = payload
        variants["focus"] = dict(outline.to_dict(), focus_id=root)
        variants["origins"] = dict(outline.to_dict(), root_level_origins={
            root: {"parent_id": "original", "index": 0}})
        variants["bookmarks"] = dict(outline.to_dict(), bookmark_export={
            "version": 1, "id": "collection", "copied_ids": []})
        second = outline.add_after(root, "別の本文")
        variants["multiple roots"] = outline.to_dict()
        outline.indent(second)
        variants["child"] = outline.to_dict()
        for name, payload in variants.items():
            with self.subTest(name=name):
                Outline.from_dict(payload)  # Valid before the plain tag is applied.
                with self.assertRaises(ValueError):
                    Outline.from_dict(dict(payload, kind="plain"))


@unittest.skipUnless(WorkspaceSession, "PyQt5 is required for document locks")
class PlainSessionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name).resolve()
        self.workspace = WorkspaceSession.restore(self.directory)
        self.addCleanup(self.workspace.close)

    def test_new_document_wraps_by_default_and_preserves_inherited_direction(self):
        _, default, _ = self.workspace.new_document(kind="plain")
        self.assertEqual(default.appearance,
                         {"font_size": 14, "writing_mode": "horizontal", "wrap_lines": True})
        inherited = {"font_size": 22, "writing_mode": "vertical"}
        _, document, session = self.workspace.new_document(kind="plain", appearance=inherited)
        self.assertNotIn("wrap_lines", inherited)
        self.assertEqual(document.appearance, dict(inherited, wrap_lines=True))
        self.assertEqual(session.store.load().to_dict(), document.to_dict())

    def test_named_save_and_workspace_restore_preserve_both_document_kinds(self):
        index, document, session = self.workspace.new_document(kind="plain")
        document.set_text(document.selected_id, BODY)
        target = self.directory / "日記.json"
        session.save_named(document, target)
        self.workspace.close()
        restored = WorkspaceSession.restore(self.directory)
        self.addCleanup(restored.close)
        self.assertEqual(restored.active_index, index)
        self.assertEqual(restored.sessions[index].store.path, target)
        self.assertEqual([item.kind for item in restored.outlines], ["outline", "plain"])
        self.assertEqual(restored.outlines[index].to_dict(), document.to_dict())

    def test_save_as_keeps_the_next_draft_plain_and_unwrapped(self):
        settings = {"font_size": 18, "writing_mode": "vertical", "wrap_lines": False}
        index, document, session = self.workspace.new_document(kind="plain", appearance=settings)
        document.set_text(document.selected_id, BODY)
        target = self.directory / "保存版.json"
        fresh, store = session.save_as(document, target)
        self.assertEqual(AtomicStore(target).load().to_dict(), document.to_dict())
        self.assertIs(self.workspace.outlines[index], fresh)
        self.assertEqual(fresh.kind, "plain")
        self.assertEqual(fresh.nodes[fresh.selected_id].text, "")
        self.assertEqual(fresh.appearance, settings)
        self.assertIsNot(fresh.appearance, document.appearance)
        self.assertEqual(store.load().to_dict(), fresh.to_dict())


if __name__ == "__main__":
    unittest.main()
