"""Retired punctuation preferences never change existing document structure."""
import json
import tempfile
import unittest
from pathlib import Path

from pomera.model import Outline
from pomera.storage import AtomicStore

try:
    from pomera.session import WorkspaceSession
    QT_AVAILABLE = True
except ImportError:
    QT_AVAILABLE = False


class SentenceModelTests(unittest.TestCase):
    def legacy_document(self):
        outline = Outline()
        first = outline.selected_id
        outline.set_text(first, "一文目。")
        child = outline.split_to_child(first, len("一文目。"))
        outline.set_text(child, "既存の子。")
        outline.set_note(child, "子のノート")
        outline.set_collapsed(first, True)
        payload = outline.to_dict()
        payload["sentence_nesting"] = True
        return payload

    def test_legacy_enabled_mode_is_ignored_without_changing_nodes(self):
        payload = self.legacy_document()
        loaded = Outline.from_dict(payload)
        self.assertFalse(hasattr(loaded, "sentence_nesting"))
        expected = dict(payload)
        del expected["sentence_nesting"]
        self.assertEqual(loaded.to_dict(), expected)
        self.assertFalse(loaded.undo())

    def test_old_mode_is_dropped_on_save_and_does_not_reappear_after_undo(self):
        payload = self.legacy_document()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "legacy.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            store = AtomicStore(path)
            outline = store.load()
            outline.set_text(outline.selected_id, "編集。")
            self.assertTrue(outline.undo())
            store.save(outline)
            self.assertNotIn("sentence_nesting", json.loads(path.read_text()))
            self.assertEqual(store.load().to_dict()["nodes"], payload["nodes"])

    def test_split_to_child_still_preserves_suffix_and_hierarchy(self):
        outline = Outline()
        first = outline.selected_id
        outline.set_text(first, "一文目😀。二文目。続き")
        child = outline.split_to_child(first, len("一文目😀。"))
        grandchild = outline.split_to_child(child, len("二文目。"))
        self.assertEqual(outline.roots, [first])
        self.assertEqual(outline.nodes[first].text, "一文目😀。")
        self.assertEqual(outline.nodes[child].text, "二文目。")
        self.assertEqual(outline.nodes[grandchild].text, "続き")
        self.assertEqual(outline.nodes[child].parent, first)
        self.assertEqual(outline.nodes[grandchild].parent, child)
        self.assertEqual(outline.visible_rows(), [(first, 0), (child, 1), (grandchild, 2)])
        self.assertEqual(outline.selected_id, grandchild)

    def test_split_preserves_existing_branches_and_is_one_undoable_change(self):
        outline = Outline()
        first = outline.selected_id
        outline.set_text(first, "句点。後ろの文章")
        outline.set_note(first, "親のノート")
        old_child = outline.add_after(first, "既存の子")
        outline.indent(old_child)
        grandchild = outline.add_after(old_child, "既存の孫")
        outline.indent(grandchild)
        sibling = outline.add_after(first, "次の兄弟")
        outline.set_collapsed(old_child, True)
        outline.set_collapsed(first, True)
        before = outline.to_dict()
        added = outline.split_to_child(first, len("句点。"))
        self.assertEqual(outline.roots, [first, sibling])
        self.assertEqual(outline.nodes[first].children, [added, old_child])
        self.assertEqual(outline.nodes[first].note, "親のノート")
        self.assertEqual(outline.nodes[added].text, "後ろの文章")
        self.assertEqual(outline.nodes[added].note, "")
        self.assertFalse(outline.nodes[first].collapsed)
        self.assertTrue(outline.nodes[old_child].collapsed)
        self.assertEqual(outline.nodes[old_child].children, [grandchild])
        after = outline.to_dict()
        self.assertTrue(outline.undo())
        self.assertEqual(outline.to_dict(), before)
        self.assertTrue(outline.redo())
        self.assertEqual(outline.to_dict(), after)


@unittest.skipUnless(QT_AVAILABLE, "PyQt5 is required for document locks")
class SentenceSessionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name)
        self.workspace = WorkspaceSession.restore(self.directory)

    def tearDown(self):
        self.workspace.close()
        self.temp.cleanup()

    def test_save_as_drops_old_mode_and_preserves_archive_text(self):
        payload = self.workspace.outlines[0].to_dict()
        payload["sentence_nesting"] = True
        outline = Outline.from_dict(payload)
        self.workspace.outlines[0] = outline
        outline.set_text(outline.selected_id, "保存する文。")
        target = self.directory / "named.json"
        fresh, store = self.workspace.sessions[0].save_as(outline, target)
        self.assertNotIn("sentence_nesting", json.loads(target.read_text()))
        self.assertEqual(AtomicStore(target).load().nodes[outline.selected_id].text, "保存する文。")
        self.assertNotIn("sentence_nesting", store.load().to_dict())
        self.assertEqual(len(fresh.nodes), 1)
        self.assertEqual(fresh.nodes[fresh.selected_id].text, "")
        self.assertFalse(fresh.undo())


if __name__ == "__main__":
    unittest.main()
