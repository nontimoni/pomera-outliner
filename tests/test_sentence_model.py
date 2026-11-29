"""Sentence-to-child editing preserves manuscript structure and file settings."""
import tempfile
import unittest
from pathlib import Path

from pomera.model import Outline
from pomera.storage import AtomicStore

try:
    from pomera.session import WorkspaceSession, _fresh_document
    QT_AVAILABLE = True
except ImportError:
    QT_AVAILABLE = False


class SentenceModelTests(unittest.TestCase):
    def test_legacy_documents_default_off_and_enabled_mode_round_trips(self):
        outline = Outline()
        self.assertFalse(outline.sentence_nesting)
        self.assertNotIn("sentence_nesting", outline.to_dict())
        self.assertFalse(Outline.from_dict(outline.to_dict()).sentence_nesting)
        with tempfile.TemporaryDirectory() as tmp:
            store = AtomicStore(Path(tmp) / "sentence.json")
            outline.sentence_nesting = True
            store.save(outline)
            self.assertTrue(store.load().sentence_nesting)
            outline.sentence_nesting = False
            store.save(outline)
            self.assertFalse(store.load().sentence_nesting)
            self.assertNotIn("sentence_nesting", store.load().to_dict())

    def test_input_mode_requires_a_boolean(self):
        payload = Outline().to_dict()
        for value in (None, 0, 1, "true", [], {}):
            with self.subTest(value=value):
                payload["sentence_nesting"] = value
                with self.assertRaisesRegex(ValueError, "sentence_nesting"):
                    Outline.from_dict(payload)
        payload["sentence_nesting"] = False
        self.assertFalse(Outline.from_dict(payload).sentence_nesting)

    def test_each_sentence_continues_one_level_deeper_and_preserves_suffix(self):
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
        outline.sentence_nesting = True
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

    def test_undo_redo_does_not_change_current_input_mode(self):
        outline = Outline()
        first = outline.selected_id
        outline.set_text(first, "文。")
        outline.sentence_nesting = True
        child = outline.split_to_child(first, len("文。"))
        outline.sentence_nesting = False
        self.assertTrue(outline.undo())
        self.assertFalse(outline.sentence_nesting)
        self.assertNotIn(child, outline.nodes)
        self.assertTrue(outline.redo())
        self.assertFalse(outline.sentence_nesting)
        self.assertIn(child, outline.nodes)
        outline.sentence_nesting = True
        self.assertTrue(outline.undo())
        self.assertTrue(outline.sentence_nesting)


@unittest.skipUnless(QT_AVAILABLE, "PyQt5 is required for document locks")
class SentenceSessionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name)
        self.workspace = WorkspaceSession.restore(self.directory)

    def tearDown(self):
        self.workspace.close()
        self.temp.cleanup()

    def test_save_as_retains_mode_in_archive_and_fresh_draft(self):
        outline = self.workspace.outlines[0]
        outline.sentence_nesting = True
        outline.set_text(outline.selected_id, "保存する文。")
        target = self.directory / "named.json"
        fresh, store = self.workspace.sessions[0].save_as(outline, target)
        self.assertTrue(AtomicStore(target).load().sentence_nesting)
        self.assertEqual(AtomicStore(target).load().nodes[outline.selected_id].text, "保存する文。")
        self.assertTrue(fresh.sentence_nesting)
        self.assertTrue(store.load().sentence_nesting)
        self.assertEqual(len(fresh.nodes), 1)
        self.assertEqual(fresh.nodes[fresh.selected_id].text, "")
        self.assertFalse(fresh.undo())

    def test_new_documents_keep_independent_modes_after_restart(self):
        _, enabled, _ = self.workspace.new_document(sentence_nesting=True)
        _, disabled, _ = self.workspace.new_document(sentence_nesting=False)
        self.assertTrue(enabled.sentence_nesting)
        self.assertFalse(disabled.sentence_nesting)
        self.workspace.close()
        self.workspace = WorkspaceSession.restore(self.directory)
        self.assertEqual([doc.sentence_nesting for doc in self.workspace.outlines], [False, True, False])

    def test_canvas_does_not_inherit_sentence_nesting(self):
        canvas = _fresh_document("thinkdraw", sentence_nesting=True)
        self.assertFalse(hasattr(canvas, "sentence_nesting"))


if __name__ == "__main__":
    unittest.main()
