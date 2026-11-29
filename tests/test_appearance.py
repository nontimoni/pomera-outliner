"""File display settings survive persistence independently of text history."""
import json
import tempfile
import unittest
from pathlib import Path

from pomera.model import Outline
from pomera.storage import AtomicStore


class AppearanceTests(unittest.TestCase):
    def test_legacy_documents_remain_compatible_without_preferences(self):
        outline = Outline()
        self.assertIsNone(outline.appearance)
        payload = outline.to_dict()
        self.assertNotIn("appearance", payload)
        restored = Outline.from_dict(payload)
        self.assertIsNone(restored.appearance)
        self.assertEqual(restored.to_dict(), payload)

    def test_separate_files_keep_independent_preferences(self):
        with tempfile.TemporaryDirectory() as directory:
            first = Outline()
            first.appearance = {"font_size": 22, "writing_mode": "vertical"}
            second = Outline()
            second.appearance = {"font_size": 14, "writing_mode": "horizontal"}
            first_store = AtomicStore(Path(directory) / "縦書き.json")
            second_store = AtomicStore(Path(directory) / "横書き.json")
            first_store.save(first)
            second_store.save(second)
            self.assertEqual(first_store.load().appearance, first.appearance)
            self.assertEqual(second_store.load().appearance, second.appearance)

    def test_serialized_and_restored_preferences_do_not_share_mutable_state(self):
        outline = Outline()
        outline.appearance = {"font_size": 22, "writing_mode": "vertical"}
        payload = outline.to_dict()
        payload["appearance"]["font_size"] = 36
        self.assertEqual(outline.appearance["font_size"], 22)
        restored = Outline.from_dict(payload)
        payload["appearance"]["font_size"] = 48
        self.assertEqual(restored.appearance["font_size"], 36)

    def test_text_undo_and_redo_preserve_latest_display_preferences(self):
        outline = Outline()
        outline.appearance = {"font_size": 14, "writing_mode": "horizontal"}
        outline.set_text(outline.selected_id, "本文")
        outline.appearance = {"font_size": 26, "writing_mode": "vertical"}
        self.assertTrue(outline.undo())
        self.assertEqual(outline.nodes[outline.selected_id].text, "")
        self.assertEqual(outline.appearance, {"font_size": 26, "writing_mode": "vertical"})
        self.assertTrue(outline.redo())
        self.assertEqual(outline.nodes[outline.selected_id].text, "本文")
        self.assertEqual(outline.appearance, {"font_size": 26, "writing_mode": "vertical"})

    def test_invalid_display_preferences_are_rejected(self):
        payload = Outline().to_dict()
        invalid = [None, [], "vertical", {},
                   {"font_size": True, "writing_mode": "horizontal"},
                   {"font_size": 22.0, "writing_mode": "horizontal"},
                   {"font_size": "22", "writing_mode": "horizontal"},
                   {"font_size": 7, "writing_mode": "horizontal"},
                   {"font_size": 73, "writing_mode": "horizontal"},
                   {"font_size": 22, "writing_mode": "left-to-right"},
                   {"font_size": 22}, {"writing_mode": "vertical"}]
        for preference in invalid:
            with self.subTest(preference=preference):
                payload["appearance"] = preference
                with self.assertRaises(ValueError):
                    Outline.from_dict(payload)

    def test_supported_font_boundaries_and_modes_roundtrip(self):
        for size in (8, 72):
            for mode in ("horizontal", "vertical"):
                with self.subTest(size=size, mode=mode):
                    outline = Outline()
                    outline.appearance = {"font_size": size, "writing_mode": mode}
                    restored = Outline.from_dict(json.loads(json.dumps(outline.to_dict())))
                    self.assertEqual(restored.appearance, outline.appearance)


if __name__ == "__main__":
    unittest.main()
