import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

try:
    import yaml
    from pomera.canvas_storage import CanvasStore, parse_node, serialize_node
    YAML_AVAILABLE = True
except ImportError:
    YAML_AVAILABLE = False

from pomera.canvas_model import CanvasDocument


@unittest.skipUnless(YAML_AVAILABLE, "PyYAML is required for ThinkDraw format tests")
class CanvasStorageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.directory = self.base / "source"
        self.directory.mkdir()

    def tearDown(self):
        self.temp.cleanup()

    def seed_vault(self):
        root = '''---
id: root
title: ホーム
type: group
created: 2026-11-28T12:00:00+09:00
members:
  - { id: abcdefghij, x: -300, y: 75, w: 240 }
refs: []
strokes:
  - { id: s1, c: 3, w: 2.5, p: "0,0 10,5 20,-7", hl: true }
future-key: { deep: [one, 2, true] }
---
ホームの本文\n'''
        node = '''---
id: abcdefghij
title: アイデア
type: text
links:
  - { to: zzzzzzzzzz, kind: arrow, label: "なぜ, {か}: 違う", at: 0.3, size: 18 }
body: frontmatterの未知のキー
custom: [one, 2, true]
---
# 本文\n\n![画像](assets/test.bin)\n'''
        other = '''---
id: zzzzzzzzzz
title: 将来の型
type: future-widget
future-data: { arbitrary: [1, 2] }
---
未対応の本文\n'''
        (self.directory / "root.md").write_text(root)
        (self.directory / "abcdefghij.md").write_text(node)
        (self.directory / "zzzzzzzzzz.md").write_text(other)
        (self.directory / "unrelated.md").write_text("このファイルは触らない\n")
        (self.directory / "assets").mkdir()
        (self.directory / "assets/test.bin").write_bytes(b"attachment\x00\xff")
        return CanvasStore(self.directory)

    def test_real_frontmatter_roundtrip_preserves_unknowns_and_only_writes_changed(self):
        store = self.seed_vault()
        originals = {path.name: path.read_bytes() for path in self.directory.glob("*.md")}
        doc = store.load()
        self.assertEqual(doc.nodes["root"]["created"], "2026-11-28T12:00:00+09:00")
        self.assertEqual(doc.nodes["root"]["strokes"][0]["p"], "0,0 10,5 20,-7")
        self.assertEqual(doc.nodes["zzzzzzzzzz"]["type"], "future-widget")
        store.save(doc)
        self.assertEqual({p.name: p.read_bytes() for p in self.directory.glob("*.md")}, originals)
        doc.set_text("abcdefghij", "編集した題")
        store.save(doc)
        for filename in ("root.md", "zzzzzzzzzz.md", "unrelated.md"):
            self.assertEqual((self.directory / filename).read_bytes(), originals[filename])
        text = (self.directory / "abcdefghij.md").read_text()
        parsed, fields = parse_node(text, "abcdefghij")
        self.assertEqual(fields["body"], "frontmatterの未知のキー")
        self.assertEqual(parsed["custom"], ["one", 2, True])
        self.assertEqual(parsed["body"], "# 本文\n\n![画像](assets/test.bin)\n")
        self.assertEqual((self.directory / "abcdefghij.md.bak").read_bytes(), originals["abcdefghij.md"])
        self.assertEqual(store.load().nodes["abcdefghij"]["title"], "編集した題")

    def test_delete_moves_to_trash_and_undo_restores(self):
        store = self.seed_vault()
        doc = store.load()
        doc.delete(["abcdefghij"])
        store.save(doc)
        self.assertFalse((self.directory / "abcdefghij.md").exists())
        self.assertTrue((self.directory / ".trash/abcdefghij.md").exists())
        doc.undo()
        store.save(doc)
        self.assertTrue((self.directory / "abcdefghij.md").exists())
        self.assertFalse((self.directory / ".trash/abcdefghij.md").exists())
        self.assertEqual(store.load().nodes["abcdefghij"]["custom"], ["one", 2, True])

    def test_external_changes_refuse_save(self):
        store = self.seed_vault()
        doc = store.load()
        doc.set_text("abcdefghij", "編集中")
        target = self.directory / "abcdefghij.md"
        external = target.read_text().replace("アイデア", "別アプリの変更")
        target.write_text(external)
        with self.assertRaises(OSError):
            store.save(doc)
        self.assertEqual(target.read_text(), external)
        self.assertEqual(doc.nodes["abcdefghij"]["title"], "編集中")

    def test_malformed_file_blocks_load_and_save(self):
        self.seed_vault()
        path = self.directory / "abcdefghij.md"
        path.write_text("---\ntitle: [broken\n---\n")
        store = CanvasStore(self.directory)
        with self.assertRaises(ValueError):
            store.load()
        with self.assertRaises(ValueError):
            store.save(CanvasDocument())
        self.assertIn("[broken", path.read_text())

    def test_batch_rename_failure_restores_every_original(self):
        import os
        store = self.seed_vault()
        doc = store.load()
        store.save(doc)
        before = {str(p.relative_to(self.directory)): p.read_bytes() for p in self.directory.rglob("*") if p.is_file()}
        doc.set_text("abcdefghij", "changed")
        doc.move("root", {"abcdefghij": (100, 200)})
        real_replace, calls = os.replace, [0]
        def fail_third(source, target):
            calls[0] += 1
            if calls[0] == 3:
                raise OSError("simulated write failure")
            return real_replace(source, target)
        with patch("pomera.canvas_storage.os.replace", side_effect=fail_third):
            with self.assertRaises(OSError):
                store.save(doc)
        after = {str(p.relative_to(self.directory)): p.read_bytes() for p in self.directory.rglob("*") if p.is_file()}
        self.assertEqual(after, before)
        store.save(doc)
        self.assertEqual(store.load().nodes["abcdefghij"]["title"], "changed")

    def test_copy_new_folder_keeps_assets_unknowns_and_preferences(self):
        store = self.seed_vault()
        doc = store.load()
        doc.set_text("abcdefghij", "新しい場所に保存")
        doc.appearance["font_size"] = 26
        target = store.copy_to(self.base / "export/root.md", doc)
        self.assertEqual(target.load().nodes["abcdefghij"]["title"], "新しい場所に保存")
        self.assertEqual(target.load().appearance["font_size"], 26)
        self.assertEqual((target.directory / "assets/test.bin").read_bytes(), b"attachment\x00\xff")
        self.assertEqual((target.directory / "unrelated.md").read_bytes(), (self.directory / "unrelated.md").read_bytes())
        self.assertEqual(store.load().nodes["abcdefghij"]["title"], "アイデア")
        with self.assertRaises(FileExistsError):
            store.copy_to(target.path, doc)

    def test_assets_cannot_escape_vault(self):
        store = self.seed_vault()
        self.assertEqual(store.safe_asset("assets/test.bin"), (self.directory / "assets/test.bin").resolve())
        self.assertIsNone(store.safe_asset("assets/../../other"))
        self.assertIsNone(store.safe_asset("/etc/passwd"))

    def test_yaml_12_scalars_match_original_thinkdraw_parser(self):
        for word in ("on", "off", "yes", "no", "ON", "NO"):
            node, fields = parse_node("---\ntitle: " + word + "\ntype: text\nunknown: " + word + "\n---\n", "abcdefghij")
            self.assertEqual(node["title"], word)
            self.assertEqual(fields["unknown"], word)
        _, fields = parse_node("---\ntitle: x\nleading: 012\noctal: 0o12\nhex: 0x12\nsexagesimal: 12:34\nexponent: 1e3\nbool: true\ndate: 2026-11-28\n---\n", "abcdefghij")
        self.assertEqual(fields, {"title": "x", "leading": 12, "octal": 10, "hex": 18,
                                 "sexagesimal": "12:34", "exponent": 1000.0, "bool": True, "date": "2026-11-28"})

    def test_copy_rescues_memory_after_external_edit_and_keeps_paper(self):
        store = self.seed_vault()
        (self.directory / "paper").mkdir()
        (self.directory / "paper/index.json").write_text('{"future": true}')
        (self.directory / "paper/page.bin").write_bytes(b"paper image")
        doc = store.load()
        doc.set_text("abcdefghij", "メモリに残した編集")
        path = self.directory / "abcdefghij.md"
        external = path.read_text().replace("アイデア", "別アプリで編集")
        path.write_text(external)
        copied = store.copy_to(self.base / "rescued", doc)
        self.assertEqual(copied.load().nodes["abcdefghij"]["title"], "メモリに残した編集")
        self.assertEqual(path.read_text(), external)
        self.assertEqual((copied.directory / "paper/page.bin").read_bytes(), b"paper image")
