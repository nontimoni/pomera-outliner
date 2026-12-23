"""Whole-document sync between isolated device folders, without networking."""
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

from pomera.model import Outline
from pomera.storage import AtomicStore
from pomera.sync import SyncEngine, _json, _sha

try:
    from pomera.canvas_storage import CanvasStore
    from pomera.canvas_model import CanvasDocument
    YAML_AVAILABLE = True
except ImportError:
    YAML_AVAILABLE = False


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.a = SyncEngine(self.root / "a", self.root / "exchange-a", "Mac")
        self.b = SyncEngine(self.root / "b", self.root / "exchange-b", "DM200")

    def transfer(self, source, target):
        shutil.copytree(source.exchange_dir, target.exchange_dir, dirs_exist_ok=True)

    def outline(self, device, text="初稿", name="原稿.json"):
        path = device.state_dir / name
        doc = Outline()
        doc.set_text(doc.roots[0], text)
        doc.appearance = {"font_size": 24, "writing_mode": "vertical"}
        AtomicStore(path).save(doc)
        return path

    def edit(self, path, text):
        doc = AtomicStore(path).load()
        doc.set_text(doc.roots[0], text)
        AtomicStore(path).save(doc)

    def text(self, path):
        doc = AtomicStore(path).load()
        return doc.nodes[doc.roots[0]].text

    def initial_pair(self):
        path_a = self.outline(self.a)
        doc_id = self.a.register(path_a, "物語")
        result = self.a.sync()
        self.assertFalse(result.errors, result.errors)
        self.assertEqual(result.published, 1)
        self.transfer(self.a, self.b)
        received = self.b.sync()
        self.assertFalse(received.errors, received.errors)
        self.assertEqual(len(received.imported_paths), 1)
        return doc_id, path_a, received.imported_paths[0]

    def test_roundtrip_offline_edits_preferences_and_idempotent_restart(self):
        doc_id, path_a, path_b = self.initial_pair()
        copied = AtomicStore(path_b).load()
        self.assertEqual(copied.appearance, {"font_size": 24, "writing_mode": "vertical"})
        self.assertEqual(self.b.title_for_path(path_b), "物語")
        self.edit(path_b, "ポメラで書いた続き")
        self.assertEqual(self.b.sync().published, 1)
        self.assertEqual(self.text(path_a), "初稿")
        self.transfer(self.b, self.a)
        result = self.a.sync()
        self.assertFalse(result.errors, result.errors)
        self.assertEqual(result.updated_paths, [path_a])
        self.assertEqual(self.text(path_a), "ポメラで書いた続き")
        self.assertEqual(self.text(next((self.a.state_dir / "sync-backups" / doc_id).glob("*.json"))), "初稿")
        self.transfer(self.a, self.b)
        restarted = SyncEngine(self.a.state_dir, self.a.exchange_dir)
        self.assertEqual(restarted.device_id, self.a.device_id)
        self.assertEqual(restarted.register(path_a), doc_id)
        for engine in (restarted, self.b):
            result = engine.sync()
            self.assertEqual(result.published, 0)
            self.assertEqual(result.updated_paths, [])
            self.assertFalse(result.errors, result.errors)

    def test_idle_sync_does_not_reopen_clean_manuscripts_or_write_state(self):
        doc_id, path_a, path_b = self.initial_pair()
        self.assertFalse(self.a.sync().errors)
        with patch.object(self.a, "_snapshot", wraps=self.a._snapshot) as snapshot, \
                patch.object(AtomicStore, "_replace_bytes", wraps=AtomicStore._replace_bytes) as replace:
            for _ in range(3):
                self.assertFalse(self.a.sync().errors)
            snapshot.assert_not_called()
            replace.assert_not_called()
        # A new remote head must bypass the idle shortcut and recheck local bytes.
        self.edit(path_b, "別の端末の編集")
        self.assertEqual(self.b.sync().published, 1)
        self.transfer(self.b, self.a)
        self.assertEqual(self.a.sync().updated_paths, [path_a])
        self.assertEqual(self.text(path_a), "別の端末の編集")
        self.assertEqual(self.a.bindings[doc_id]["base"], self.b.bindings[doc_id]["base"])

    def test_idle_sync_restores_missing_settings_without_republishing(self):
        self.initial_pair()
        self.assertFalse(self.a.sync().errors)
        saved = self.a.state_path.read_bytes()
        self.a.state_path.unlink()
        result = self.a.sync()
        self.assertFalse(result.errors)
        self.assertEqual(result.published, 0)
        self.assertEqual(self.a.state_path.read_bytes(), saved)

    def test_idle_cache_detects_replacement_with_unchanged_time_and_size(self):
        doc_id, path_a, _ = self.initial_pair()
        before = path_a.stat()
        self.edit(path_a, "追記")
        self.assertEqual(before.st_size, path_a.stat().st_size)
        os.utime(path_a, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.assertEqual(self.a.sync().published, 1)
        self.assertEqual(self.a.bindings[doc_id]["title"], "物語")
        self.a.register(path_a, "改題")
        self.assertEqual(self.a.sync().published, 1)

    def test_failed_state_write_retries_even_if_revision_was_already_published(self):
        doc_id, path_a, _ = self.initial_pair()
        self.edit(path_a, "書き出し後に設定保存だけ失敗")
        with patch.object(AtomicStore, "_replace_bytes", side_effect=OSError("full")):
            self.assertTrue(self.a.sync().errors)
        self.assertFalse(self.a.sync().errors)
        restarted = SyncEngine(self.a.state_dir, self.a.exchange_dir)
        self.assertEqual(restarted.bindings[doc_id], self.a.bindings[doc_id])
        self.assertEqual(restarted.sync().published, 0)

    def test_concurrent_edits_keep_both_and_explicit_resolution_converges(self):
        doc_id, path_a, path_b = self.initial_pair()
        self.edit(path_a, "Macの編集")
        self.edit(path_b, "ポメラの編集")
        self.assertEqual(self.a.sync().published, 1)
        self.assertEqual(self.b.sync().published, 1)
        self.transfer(self.a, self.b)
        self.transfer(self.b, self.a)
        for engine, path, expected in ((self.a, path_a, "Macの編集"), (self.b, path_b, "ポメラの編集")):
            result = engine.sync()
            self.assertFalse(result.errors, result.errors)
            self.assertEqual(self.text(path), expected)
            self.assertEqual(result.updated_paths, [])
            self.assertEqual(len(result.conflicts), 1)
            heads = result.conflicts[0]["heads"]
            self.assertEqual({self.text(head["path"]) for head in heads}, {"Macの編集", "ポメラの編集"})
            self.assertTrue(all(engine.is_conflict_path(head["path"]) for head in heads))
        chosen = next(head for head in self.a.sync().conflicts[0]["heads"] if head["device_name"] == "DM200")
        result = self.a.resolve(doc_id, chosen["revision_id"])
        self.assertEqual(result.conflicts, [])
        self.assertEqual(result.updated_paths, [path_a])
        self.assertEqual(self.text(path_a), "ポメラの編集")
        self.assertTrue(any(self.text(path) == "Macの編集" for path in (self.a.state_dir / "sync-conflicts").rglob("*.json")))
        self.transfer(self.a, self.b)
        result = self.b.sync()
        self.assertFalse(result.conflicts)
        self.assertFalse(result.errors, result.errors)
        self.assertEqual(self.text(path_b), "ポメラの編集")
        self.assertEqual(self.a.bindings[doc_id]["base"], self.b.bindings[doc_id]["base"])

    def test_same_filename_different_documents_and_local_delete_never_deletes_remote(self):
        path_a = self.outline(self.a, "A")
        path_b = self.outline(self.b, "B")
        first = self.a.register(path_a)
        second = self.b.register(path_b)
        self.assertNotEqual(first, second)
        self.a.sync(); self.b.sync()
        self.transfer(self.a, self.b); self.transfer(self.b, self.a)
        self.assertEqual(len(self.a.sync().imported_paths), 1)
        self.assertEqual(len(self.b.sync().imported_paths), 1)
        self.assertEqual(self.text(path_a), "A")
        self.assertEqual(self.text(path_b), "B")
        path_a.unlink()
        self.assertTrue(self.a.sync().errors)
        self.transfer(self.a, self.b)
        self.assertEqual(self.text(Path(self.b.bindings[first]["path"])), "A")

    def test_edited_conflict_copy_is_never_overwritten(self):
        doc_id, path_a, path_b = self.initial_pair()
        self.edit(path_a, 'Macの編集'); self.a.sync()
        self.edit(path_b, 'ポメラの編集'); self.b.sync()
        self.transfer(self.b, self.a)
        conflicts = self.a.sync().conflicts
        chosen = conflicts[0]['heads'][0]
        self.edit(chosen['path'], 'コピー上で追記')
        result = self.a.sync()
        self.assertTrue(result.errors)
        self.assertEqual(self.text(chosen['path']), 'コピー上で追記')
        self.assertEqual(self.text(path_a), 'Macの編集')
        with self.assertRaises(OSError):
            self.a.resolve(doc_id, chosen['revision_id'])
        self.assertEqual(self.text(chosen['path']), 'コピー上で追記')
        with self.assertRaises(ValueError):
            self.a.register(chosen['path'])

    def test_cursor_only_change_does_not_publish_or_conflict(self):
        _, path_a, _ = self.initial_pair()
        doc = AtomicStore(path_a).load()
        child = doc.split_to_child(doc.roots[0], 1)
        AtomicStore(path_a).save(doc)
        self.assertEqual(self.a.sync().published, 1)
        doc.selected_id = doc.roots[0]
        doc.focus_id = child
        AtomicStore(path_a).save(doc)
        result = self.a.sync()
        self.assertEqual(result.published, 0)
        self.assertFalse(result.conflicts)
        self.assertFalse(result.errors)

    def test_title_change_is_preserved_on_other_device(self):
        doc_id, path_a, path_b = self.initial_pair()
        self.assertEqual(self.a.register(path_a, '新しい題名'), doc_id)
        self.assertEqual(self.a.sync().published, 1)
        self.transfer(self.a, self.b)
        self.assertFalse(self.b.sync().errors)
        self.assertEqual(self.b.title_for_path(path_b), '新しい題名')
        self.assertEqual(self.a.sync().published, 0)

    def test_partial_and_corrupt_transfers_do_not_overwrite_valid_local_document(self):
        doc_id, path_a, path_b = self.initial_pair()
        self.edit(path_a, "受信する更新")
        self.a.sync()
        latest = self.a.exchange_dir / doc_id / (self.a.bindings[doc_id]["base"] + ".pmsync")
        target = self.b.exchange_dir / doc_id / latest.name
        target.with_suffix(".tmp").write_bytes(latest.read_bytes()[:20])
        result = self.b.sync()
        self.assertFalse(result.errors)
        self.assertEqual(self.text(path_b), "初稿")
        target.write_bytes(latest.read_bytes()[:20])
        result = self.b.sync()
        self.assertTrue(result.errors)
        self.assertEqual(result.updated_paths, [])
        self.assertEqual(self.text(path_b), "初稿")
        compressed = bytearray(latest.read_bytes())
        with ZipFile(latest) as archive:
            info = archive.getinfo('payload/document.json')
            offset = info.header_offset + 30 + len(info.filename.encode('utf-8')) + len(info.extra)
        # Force DEFLATE's reserved block type while keeping a readable ZIP.
        compressed[offset] = compressed[offset] | 6
        target.write_bytes(compressed)
        self.assertTrue(self.b.sync().errors)
        self.assertEqual(self.text(path_b), "初稿")
        target.write_bytes(latest.read_bytes())
        result = self.b.sync()
        self.assertFalse(result.errors, result.errors)
        self.assertEqual(self.text(path_b), "受信する更新")

    def test_out_of_order_history_waits_and_then_applies(self):
        doc_id, path_a, path_b = self.initial_pair()
        self.edit(path_a, "第二稿"); self.a.sync()
        intermediate = self.a.bindings[doc_id]["base"]
        self.edit(path_a, "第三稿"); self.a.sync()
        latest = self.a.bindings[doc_id]["base"]
        shutil.copy2(self.a.exchange_dir / doc_id / (latest + ".pmsync"), self.b.exchange_dir / doc_id)
        self.assertTrue(self.b.sync().errors)
        self.assertEqual(self.text(path_b), "初稿")
        shutil.copy2(self.a.exchange_dir / doc_id / (intermediate + ".pmsync"), self.b.exchange_dir / doc_id)
        self.assertFalse(self.b.sync().errors)
        self.assertEqual(self.text(path_b), "第三稿")

    def test_invalid_model_or_hash_is_rejected_without_blocking_other_documents(self):
        doc_id, path_a, path_b = self.initial_pair()
        self.edit(path_a, '新稿'); self.a.sync()
        latest = self.a.exchange_dir / doc_id / (self.a.bindings[doc_id]['base'] + '.pmsync')
        with ZipFile(latest) as archive:
            entries = {name: archive.read(name) for name in archive.namelist()}
        manifest = json.loads(entries['manifest.json'])
        # First, retain the signed content hash but alter the actual content.
        target = self.b.exchange_dir / doc_id / latest.name
        with ZipFile(target, 'w', ZIP_DEFLATED) as archive:
            archive.writestr('manifest.json', entries['manifest.json'])
            archive.writestr('payload/document.json', b'{}')
        self.assertTrue(self.b.sync().errors)
        self.assertEqual(self.text(path_b), '初稿')
        target.unlink()
        # Next supply consistent hashes for an invalid outline. The model,
        # not just the container checksum, must be validated before import.
        payload = b'{}'
        manifest['files']['document.json'] = {'size': len(payload), 'sha256': _sha(payload)}
        manifest['digest'] = _sha(_json({'document.json': _sha(payload)}))
        encoded = _json(manifest)
        target = target.with_name(_sha(encoded) + '.pmsync')
        with ZipFile(target, 'w', ZIP_DEFLATED) as archive:
            archive.writestr('manifest.json', encoded)
            archive.writestr('payload/document.json', payload)
        other = self.outline(self.a, '独立した原稿', '別の原稿.json')
        self.a.register(other); self.a.sync()
        self.transfer(self.a, self.b)
        result = self.b.sync()
        self.assertTrue(result.errors)
        self.assertEqual(self.text(path_b), '初稿')
        self.assertEqual([self.text(path) for path in result.imported_paths], ['独立した原稿'])

    def malicious_package(self, entries):
        directory = self.b.exchange_dir / ("a" * 32)
        directory.mkdir(exist_ok=True)
        target = directory / (("b" * 64) + ".pmsync")
        with ZipFile(target, "w", ZIP_DEFLATED) as archive:
            archive.writestr("manifest.json", "{}")
            for name, payload, mode in entries:
                info = ZipInfo(name)
                if mode:
                    info.external_attr = mode << 16
                archive.writestr(info, payload)
        return target

    def test_unsafe_zip_entries_symlinks_and_oversized_payload_are_rejected(self):
        for entries in ([('../../escape', b'bad', None)],
                        [('payload/a', b'outside', stat.S_IFLNK | 0o777)],
                        [('payload/a', b'one', None), ('payload/A', b'two', None)]):
            with self.subTest(entries=entries):
                target = self.malicious_package(entries)
                self.assertTrue(self.b.sync().errors)
                self.assertFalse((self.root / 'escape').exists())
                target.unlink()
        target = self.malicious_package([('payload/a', b'x' * 1024, None)])
        with patch('pomera.sync.MAX_FILE_BYTES', 512):
            self.assertTrue(self.b.sync().errors)

    def test_external_change_during_import_is_retained(self):
        _, path_a, path_b = self.initial_pair()
        self.edit(path_a, "同期先の更新"); self.a.sync(); self.transfer(self.a, self.b)
        real_apply = self.b._apply
        def apply_after_external_edit(path, snapshot, expected, doc_id):
            self.edit(path_b, "受信直前の外部編集")
            return real_apply(path, snapshot, expected, doc_id)
        with patch.object(self.b, '_apply', side_effect=apply_after_external_edit):
            result = self.b.sync()
        self.assertTrue(result.errors)
        self.assertEqual(self.text(path_b), "受信直前の外部編集")
        self.assertEqual(result.updated_paths, [])

    @unittest.skipUnless(YAML_AVAILABLE, 'PyYAML required')
    def test_canvas_whole_vault_assets_trash_and_independent_preferences(self):
        path_a = self.a.state_dir / 'canvas.thinkdraw/root.md'
        store = CanvasStore(path_a)
        doc = CanvasDocument()
        first = doc.create_text('一', 12, 34)
        second = doc.create_text('二', 200, 34)
        doc.connect(first, second)
        doc.appearance['font_size'] = 30
        store.save(doc)
        (path_a.parent / 'assets').mkdir()
        (path_a.parent / 'assets/image.bin').write_bytes(b'\x00\xffimage')
        (path_a.parent / 'paper').mkdir()
        (path_a.parent / 'paper/page.bin').write_bytes(b'paper')
        (path_a.parent / '.thinkdraw/extra.json').write_text('{"unknown":true}')
        (path_a.parent / 'root.md.bak').write_bytes(b'do not transfer')
        (path_a.parent / 'active.lock').write_bytes(b'do not transfer')
        doc_id = self.a.register(path_a, '発想')
        self.assertFalse(self.a.sync().errors)
        self.transfer(self.a, self.b)
        result = self.b.sync()
        self.assertFalse(result.errors, result.errors)
        path_b = result.imported_paths[0]
        received = CanvasStore(path_b).load()
        self.assertEqual(received.nodes, doc.nodes)
        self.assertEqual(received.appearance['font_size'], 30)
        self.assertEqual((path_b.parent / 'assets/image.bin').read_bytes(), b'\x00\xffimage')
        self.assertEqual((path_b.parent / 'paper/page.bin').read_bytes(), b'paper')
        self.assertFalse((path_b.parent / 'root.md.bak').exists())
        self.assertFalse((path_b.parent / 'active.lock').exists())
        doc.delete([second]); store.save(doc)
        (path_a.parent / 'assets/image.bin').write_bytes(b'updated image')
        self.assertFalse(self.a.sync().errors)
        self.transfer(self.a, self.b)
        result = self.b.sync()
        self.assertFalse(result.errors, result.errors)
        self.assertEqual(result.updated_paths, [path_b])
        self.assertNotIn(second, CanvasStore(path_b).load().nodes)
        self.assertTrue((path_b.parent / '.trash' / (second + '.md')).exists())
        self.assertEqual((path_b.parent / 'assets/image.bin').read_bytes(), b'updated image')
        backups = list(path_b.parent.parent.glob('.' + path_b.parent.name + '.sync-backup-*'))
        self.assertEqual(len(backups), 1)
        self.assertIn(second, CanvasStore(backups[0]).load().nodes)
        self.assertEqual(self.a.bindings[doc_id]['digest'], self.b.bindings[doc_id]['digest'])

    @unittest.skipUnless(YAML_AVAILABLE, 'PyYAML required')
    def test_canvas_failed_swap_rolls_back_and_recovers(self):
        path_a = self.a.state_dir / 'canvas.thinkdraw/root.md'
        store = CanvasStore(path_a)
        doc = CanvasDocument(); node = doc.create_text('元', 0, 0); store.save(doc)
        self.a.register(path_a); self.a.sync(); self.transfer(self.a, self.b)
        path_b = self.b.sync().imported_paths[0]
        doc.set_text(node, '変更'); store.save(doc); self.a.sync(); self.transfer(self.a, self.b)
        real_replace = os.replace
        def fail_new(source, target):
            if Path(source).name.startswith('.pomera-sync-new-'):
                raise OSError('simulated interruption')
            return real_replace(source, target)
        with patch('pomera.sync.os.replace', side_effect=fail_new):
            result = self.b.sync()
        self.assertTrue(result.errors)
        self.assertEqual(CanvasStore(path_b).load().nodes[node]['title'], '元')
        restarted = SyncEngine(self.b.state_dir, self.b.exchange_dir)
        self.assertFalse(restarted.sync().errors)
        self.assertEqual(CanvasStore(path_b).load().nodes[node]['title'], '変更')

    @unittest.skipUnless(YAML_AVAILABLE, 'PyYAML required')
    def test_canvas_crash_between_directory_renames_restores_previous_document(self):
        path = self.a.state_dir / 'canvas.thinkdraw/root.md'
        doc = CanvasDocument(); node = doc.create_text('原本', 0, 0)
        CanvasStore(path).save(doc)
        stage = path.parent.parent / '.pomera-sync-new-interrupted'
        backup = path.parent.parent / '.canvas.thinkdraw.sync-backup-interrupted'
        doc.set_text(node, '受信途中')
        CanvasStore(stage).save(doc)
        self.a.recovery_path.write_bytes(_json({
            'version': 1, 'target': str(path.parent), 'stage': str(stage),
            'backup': str(backup), 'had_original': True,
        }))
        os.replace(path.parent, backup)
        self.assertFalse(path.exists())
        recovered = SyncEngine(self.a.state_dir, self.a.exchange_dir)
        self.assertEqual(CanvasStore(path).load().nodes[node]['title'], '原本')
        self.assertFalse(stage.exists())
        self.assertFalse(recovered.recovery_path.exists())

    @unittest.skipUnless(YAML_AVAILABLE, 'PyYAML required')
    def test_ambiguous_directory_names_and_runtime_files_are_rejected(self):
        for files in ({'Assets/one': b'1', 'assets/two': b'2'},
                      {'asset': b'1', 'asset/two': b'2'},
                      {'session.json': b'{}'}, {'temporary.lock': b'lock'}):
            with self.subTest(files=files), self.assertRaises(ValueError):
                self.a._validate_snapshot('thinkdraw', files)

    @unittest.skipUnless(YAML_AVAILABLE, 'PyYAML required')
    def test_source_symlinks_and_config_registration_are_rejected(self):
        path = self.outline(self.a)
        linked = self.a.state_dir / 'linked.json'
        linked.symlink_to(path)
        with self.assertRaises(ValueError):
            self.a.register(linked)
        with self.assertRaises(ValueError):
            self.a.register(self.a.state_path)
        canvas = self.a.state_dir / 'canvas/root.md'
        CanvasStore(canvas).save(CanvasDocument())
        (canvas.parent / 'assets').mkdir()
        (canvas.parent / 'assets/link').symlink_to(path)
        with self.assertRaises(ValueError):
            self.a.register(canvas)


if __name__ == '__main__':
    unittest.main()
