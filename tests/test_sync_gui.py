"""Sync through real editor tabs and isolated device folders, without networking."""
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt5.QtCore import Qt
    from PyQt5.QtGui import QInputMethodEvent
    from PyQt5.QtTest import QTest
    from PyQt5.QtWidgets import QApplication
    QT_AVAILABLE = True
except ImportError:
    QT_AVAILABLE = False

from pomera.model import Outline
from pomera.storage import AtomicStore
from pomera.sync import SyncEngine

try:
    from pomera.canvas_model import CanvasDocument
    from pomera.canvas_storage import CanvasStore
    YAML_AVAILABLE = True
except ImportError:
    YAML_AVAILABLE = False

if QT_AVAILABLE:
    from pomera.app import MainWindow


@unittest.skipUnless(QT_AVAILABLE, "PyQt5 is required for sync GUI tests")
class SyncGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name).resolve()
        self.local = self.directory / "mac"
        self.local.mkdir()
        self.store = self.make_outline(self.local / "outline.json", "初稿")
        self.window = MainWindow(self.store.load(), self.store)
        self.window.show()
        self.app.processEvents()
        self.window.timer.stop()
        self.controller = self.window.sync_controller
        self.errors = patch("pomera.app.QMessageBox.critical").start()
        self.warnings = patch("pomera.app.QMessageBox.warning").start()
        self.addCleanup(patch.stopall)

    def tearDown(self):
        # Every test owns its data and no background transfer may outlive it.
        self.controller.enabled = False
        self.controller.timer.stop()
        for state in self.window._tab_states:
            if state.view is not None and state.view.composing:
                editor = state.view.editor if getattr(state.outline, "kind", None) == "thinkdraw" else state.view.title_edit
                self.app.sendEvent(editor, QInputMethodEvent())
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()
        self.temp.cleanup()

    def make_outline(self, path, text):
        document = Outline()
        document.set_text(document.roots[0], text)
        document.appearance = {"font_size": 18, "writing_mode": "horizontal"}
        store = AtomicStore(path)
        store.save(document)
        return store

    @staticmethod
    def text(document):
        return document.nodes[document.roots[0]].text

    @staticmethod
    def transfer(source, target):
        shutil.copytree(source.exchange_dir, target.exchange_dir, dirs_exist_ok=True)

    def enable_pair(self):
        # Inject the real persistence engine only: these tests do not launch
        # Syncthing or depend on a host machine's sync configuration.
        self.controller.engine = SyncEngine(self.local, self.local / "sync-exchange", "Mac")
        self.controller.enabled = True
        self.peer = SyncEngine(self.directory / "dm200", self.directory / "peer-exchange", "DM200")
        self.assertTrue(self.controller.run_once(request_network=False), self.controller.message)
        self.transfer(self.controller.engine, self.peer)
        result = self.peer.sync()
        self.assertFalse(result.errors, result.errors)

    def peer_path(self, local_path):
        document_id = next(key for key, binding in self.controller.engine.bindings.items()
                           if Path(binding["path"]) == Path(local_path).resolve())
        return Path(self.peer.bindings[document_id]["path"])

    def edit_peer_outline(self, local_path, text, appearance=None):
        store = AtomicStore(self.peer_path(local_path))
        document = store.load()
        document.set_text(document.roots[0], text)
        if appearance is not None:
            document.appearance = appearance
        store.save(document)

    def receive_peer_edits(self):
        result = self.peer.sync()
        self.assertFalse(result.errors, result.errors)
        self.transfer(self.peer, self.controller.engine)

    def edit_local(self, text):
        self.window.view.title_edit.selectAll()
        self.window.view.title_edit.insert(text)
        self.app.processEvents()
        self.window.timer.stop()
        self.assertTrue(self.window.dirty)

    def make_conflict(self):
        self.enable_pair()
        self.edit_local("Macで編集中の原稿")
        self.edit_peer_outline(self.store.path, "ポメラで追記した原稿")
        self.receive_peer_edits()
        self.assertEqual(self.text(self.store.load()), "初稿")
        old_view = self.window.view
        self.assertTrue(self.controller.run_once(request_network=False), self.controller.message)
        self.assertIs(self.window.view, old_view)
        self.assertEqual(len(self.controller.result.conflicts), 1)
        return self.controller.result.conflicts[0]

    def test_sync_starts_disabled_and_does_not_create_exchange_or_engine(self):
        self.assertFalse(self.controller.enabled)
        self.assertIsNone(self.controller.engine)
        self.assertIsNone(self.controller.transport)
        self.assertFalse(self.controller.timer.isActive())
        self.assertFalse(self.controller.run_once(request_network=False))
        self.assertFalse((self.local / "sync-exchange").exists())
        self.assertFalse((self.local / "sync-state.json").exists())
        self.assertEqual(self.text(self.store.load()), "初稿")

    def test_start_during_pending_stop_keeps_sync_disabled(self):
        self.controller.enabled = True
        self.controller._network_task = object()
        try:
            self.controller.stop()
            self.assertTrue(self.controller._stop_requested)
            with patch.object(self.controller, "_prepare") as prepare:
                self.assertFalse(self.controller.start())
                prepare.assert_not_called()
            self.assertFalse(self.controller.enabled)
            self.assertFalse(self.controller.timer.isActive())
            self.assertEqual(str(self.window.settings.value("sync/enabled")).lower(), "false")
        finally:
            self.controller._network_task = None
            self.controller._stop_requested = False

    def test_periodic_sync_defers_until_editor_autosaves_then_publishes(self):
        self.enable_pair()
        self.window.view.title_edit.insert("入力途中")
        self.assertTrue(self.window.timer.isActive())
        with patch.object(self.controller.engine, "sync", wraps=self.controller.engine.sync) as sync:
            self.controller.timer.timeout.emit()
            sync.assert_not_called()
            self.assertTrue(self.controller._deferred.isActive())
            self.assertEqual(self.text(self.store.load()), "初稿")
            self.window.timer.timeout.emit()
            self.controller._deferred.timeout.emit()
            sync.assert_called_once()
            self.assertFalse(self.controller._deferred.isActive())
            self.assertEqual(self.controller.result.published, 1)

    def test_idle_network_status_is_lazy_but_new_revisions_request_scan(self):
        self.enable_pair()
        self.controller.network = {"running": True}
        self.controller._scan_pending = False
        with patch.object(self.controller, "_poll_network") as poll:
            self.controller.timer.timeout.emit()
            poll.assert_not_called()
            self.edit_local("新しい版")
            self.assertTrue(self.window.save())
            self.controller.timer.timeout.emit()
            self.assertTrue(self.controller._scan_pending)
            poll.assert_called_once()

    def test_remote_updates_reload_active_and_inactive_tabs_without_stale_save(self):
        second = self.make_outline(self.local / "別の原稿.json", "別の初稿")
        self.assertTrue(self.window.open_path(second.path))
        self.app.processEvents()
        old_inactive = self.window._tab_states[0].view
        old_active = self.window.view
        self.enable_pair()
        self.edit_peer_outline(self.store.path, "ポメラで編集した最初のタブ",
                               {"font_size": 26, "writing_mode": "vertical"})
        self.edit_peer_outline(second.path, "ポメラで編集した表示中のタブ",
                               {"font_size": 22, "writing_mode": "horizontal"})
        self.receive_peer_edits()

        self.assertTrue(self.controller.run_once(request_network=False), self.controller.message)
        self.app.processEvents()
        self.assertEqual(set(self.controller.result.updated_paths), {self.store.path, second.path})
        self.assertEqual(self.window._active_index, 1)
        self.assertIsNot(self.window.view, old_active)
        self.assertIsNone(self.window._tab_states[0].view)
        self.assertIsNot(self.window._tab_states[0].view, old_inactive)
        self.assertEqual(self.window.view.title_edit.text(), "ポメラで編集した表示中のタブ")
        self.assertEqual(self.window.font_spin.value(), 22)
        self.assertIs(self.window.workspace.outlines[1], self.window.outline)
        self.assertFalse(self.window.dirty)

        self.window.tabs.setCurrentIndex(0)
        self.app.processEvents()
        self.assertEqual(self.window.view.title_edit.text(), "ポメラで編集した最初のタブ")
        self.assertEqual((self.window.font_size, self.window.writing_mode), (26, "vertical"))
        self.assertTrue(self.window.writing_button.isChecked())
        self.assertTrue(self.window.save())
        self.assertEqual(self.text(self.store.load()), "ポメラで編集した最初のタブ")
        self.assertEqual(self.text(second.load()), "ポメラで編集した表示中のタブ")
        self.assertFalse(self.controller.result.conflicts)
        self.errors.assert_not_called()

    def test_dirty_editor_is_flushed_before_sync_and_both_conflicting_versions_survive(self):
        conflict = self.make_conflict()
        self.assertFalse(self.window.dirty)
        self.assertEqual(self.text(self.window.outline), "Macで編集中の原稿")
        self.assertEqual(self.text(self.store.load()), "Macで編集中の原稿")
        self.assertEqual(self.controller.result.updated_paths, [])
        self.assertEqual(self.controller.result.published, 1)
        self.assertEqual({self.text(AtomicStore(head["path"]).load()) for head in conflict["heads"]},
                         {"Macで編集中の原稿", "ポメラで追記した原稿"})
        self.assertTrue(all(self.controller.engine.is_conflict_path(head["path"])
                            for head in conflict["heads"]))
        self.assertIn("両方の版", self.controller.message)
        self.errors.assert_not_called()

    def test_failed_inactive_reload_cannot_save_stale_model_and_recovers(self):
        second = self.make_outline(self.local / "読み直し待ち.json", "別の初稿")
        self.assertTrue(self.window.open_path(second.path))
        self.window.tabs.setCurrentIndex(0)
        self.app.processEvents()
        self.enable_pair()
        self.edit_peer_outline(self.store.path, "表示中の原稿の更新")
        self.edit_peer_outline(second.path, "非表示の原稿の更新")
        self.receive_peer_edits()
        old_active = self.window.view
        stale_view = self.window._tab_states[1].view

        def reload_store(path):
            return second if Path(path).resolve() == second.path else AtomicStore(path)

        with patch.object(second, "load", side_effect=OSError("一時的に読み込めません")), \
                patch("pomera.sync_ui.store_for_path", side_effect=reload_store):
            self.assertFalse(self.controller.run_once(request_network=False))
            self.assertIsNot(self.window.view, old_active)
            self.assertIs(self.window.outline, self.window.workspace.outlines[0])
            self.assertEqual(self.window.view.title_edit.text(), "表示中の原稿の更新")
            self.assertTrue(self.window.view.isEnabled())
            self.assertEqual(self.controller._pending_reloads, {second.path})
            self.assertIs(self.window._tab_states[1].view, stale_view)
            self.assertFalse(stale_view.isEnabled())

            # The incoming bytes are already on disk. Activating an old view
            # must not allow Save or a file transition to write its stale model.
            received_bytes = second.path.read_bytes()
            self.window.tabs.setCurrentIndex(1)
            self.app.processEvents()
            self.assertEqual(self.window._active_index, 1)
            self.assertFalse(self.window.view.isEnabled())
            with patch.object(self.window.store, "save", wraps=self.window.store.save) as save:
                self.assertFalse(self.window.save())
                self.assertFalse(self.window.new_document())
                self.assertFalse(self.controller.run_once(request_network=False))
                save.assert_not_called()
            self.assertEqual(second.path.read_bytes(), received_bytes)
            self.assertEqual(self.window.tabs.count(), 2)

        self.assertTrue(self.controller.run_once(request_network=False), self.controller.message)
        self.app.processEvents()
        self.assertEqual(self.controller._pending_reloads, set())
        self.assertIsNot(self.window.view, stale_view)
        self.assertTrue(self.window.view.isEnabled())
        self.assertEqual(self.window.view.title_edit.text(), "非表示の原稿の更新")
        self.assertTrue(self.window.save())
        self.assertEqual(self.text(second.load()), "非表示の原稿の更新")
        self.assertEqual(self.text(self.store.load()), "表示中の原稿の更新")
        self.assertFalse(self.controller.result.conflicts)
        self.errors.assert_not_called()

    def test_ime_preedit_defers_remote_reload_until_composition_finishes(self):
        self.enable_pair()
        self.edit_peer_outline(self.store.path, "受信した原稿")
        self.receive_peer_edits()
        old_view = self.window.view
        self.app.sendEvent(old_view.title_edit, QInputMethodEvent("へんかん", []))
        self.assertTrue(old_view.composing)
        with patch.object(self.controller.engine, "sync", wraps=self.controller.engine.sync) as scan:
            self.assertFalse(self.controller.run_once(request_network=False))
            scan.assert_not_called()
        self.assertIs(self.window.view, old_view)
        self.assertEqual(self.text(self.store.load()), "初稿")
        self.assertIn("変換確定後", self.controller.message)

        self.app.sendEvent(old_view.title_edit, QInputMethodEvent())
        self.assertFalse(old_view.composing)
        self.assertTrue(self.controller.run_once(request_network=False), self.controller.message)
        self.assertIsNot(self.window.view, old_view)
        self.assertEqual(self.window.view.title_edit.text(), "受信した原稿")
        self.assertEqual(self.text(self.store.load()), "受信した原稿")

    def test_save_as_registers_named_archive_before_replacing_tab_with_empty_draft(self):
        self.enable_pair()
        self.edit_local("名前をつけて残す原稿")
        target = self.local / "保存した原稿.json"
        with patch("pomera.app.QFileDialog.getSaveFileName", return_value=(str(target), "")):
            self.assertTrue(self.window.save_as())
        self.app.processEvents()
        self.assertEqual(self.text(self.window.outline), "")
        self.assertNotEqual(self.window.store.path, target)
        self.assertEqual(self.text(AtomicStore(target).load()), "名前をつけて残す原稿")
        archive_id = next(key for key, binding in self.controller.engine.bindings.items()
                          if Path(binding["path"]) == target)
        self.assertEqual(self.controller.engine.bindings[archive_id]["title"], target.name)
        self.assertTrue(self.controller.run_once(request_network=False), self.controller.message)
        self.transfer(self.controller.engine, self.peer)
        result = self.peer.sync()
        self.assertFalse(result.errors, result.errors)
        received = AtomicStore(self.peer.bindings[archive_id]["path"]).load()
        self.assertEqual(self.text(received), "名前をつけて残す原稿")
        self.assertEqual(self.text(self.window.outline), "")
        self.errors.assert_not_called()

    @unittest.skipUnless(YAML_AVAILABLE, "PyYAML is required for ThinkDraw sync")
    def test_remote_canvas_update_replaces_visible_model_and_node_geometry(self):
        canvas = CanvasDocument()
        node_id = canvas.create_text("カードの初稿", 10, 20)
        store = CanvasStore(self.local / "地図.thinkdraw" / "root.md")
        store.save(canvas)
        self.assertTrue(self.window.open_path(store.path))
        self.app.processEvents()
        self.enable_pair()
        remote_store = CanvasStore(self.peer_path(store.path))
        remote = remote_store.load()
        remote.set_text(node_id, "ポメラで編集したカード", "本文も同期")
        remote.move(remote.focus_id, {node_id: (300, 400)})
        remote_store.save(remote)
        self.receive_peer_edits()
        old_view = self.window.view
        self.assertTrue(self.controller.run_once(request_network=False), self.controller.message)
        self.app.processEvents()
        self.assertTrue(self.window.is_canvas())
        self.assertIsNot(self.window.view, old_view)
        self.assertIs(self.window.view.outline, self.window.outline)
        self.assertEqual(self.window.outline.nodes[node_id]["title"], "ポメラで編集したカード")
        self.assertEqual(self.window.outline.nodes[node_id]["body"], "本文も同期")
        item = next(item for item in self.window.outline.visible_items() if item["id"] == node_id)
        self.assertEqual((item["x"], item["y"]), (300, 400))
        self.assertFalse(self.window.dirty)
        self.errors.assert_not_called()

    @unittest.skipUnless(YAML_AVAILABLE, "PyYAML is required for ThinkDraw sync")
    def test_canvas_movement_in_progress_defers_sync_then_retains_concurrent_edits(self):
        canvas = CanvasDocument()
        node_id = canvas.create_text("移動するカード", 10, 20)
        store = CanvasStore(self.local / "移動.thinkdraw" / "root.md")
        store.save(canvas)
        self.assertTrue(self.window.open_path(store.path))
        self.app.processEvents()
        self.enable_pair()
        remote_store = CanvasStore(self.peer_path(store.path))
        remote = remote_store.load()
        remote.set_text(node_id, "ポメラの編集")
        remote_store.save(remote)
        self.receive_peer_edits()

        view = self.window.view
        view.finish_input()
        view.setFocus()
        QTest.keyClick(view, Qt.Key_Tab)
        self.assertEqual(view.selection, {node_id})
        QTest.keyPress(view, Qt.Key_Right, Qt.ShiftModifier)
        self.assertIsNotNone(view._keyboard_move_group)
        with patch.object(self.controller.engine, "sync", wraps=self.controller.engine.sync) as scan:
            self.assertFalse(self.controller.run_once(request_network=False))
            scan.assert_not_called()
        self.assertIs(self.window.view, view)
        self.assertEqual(view._moving_pos[node_id], (30, 20))
        self.assertEqual(self.window.outline.visible_items()[0]["x"], 10)

        QTest.keyRelease(view, Qt.Key_Right, Qt.ShiftModifier)
        self.window.timer.stop()
        self.assertIsNone(view._keyboard_move_group)
        self.assertTrue(self.window.dirty)
        self.assertTrue(self.controller.run_once(request_network=False), self.controller.message)
        self.assertIs(self.window.view, view)
        local_document = store.load()
        self.assertEqual(local_document.visible_items()[0]["x"], 30)
        self.assertEqual(local_document.nodes[node_id]["title"], "移動するカード")
        self.assertEqual(len(self.controller.result.conflicts), 1)
        versions = [CanvasStore(head["path"]).load() for head in self.controller.result.conflicts[0]["heads"]]
        self.assertEqual({(document.nodes[node_id]["title"], document.visible_items()[0]["x"])
                          for document in versions}, {("移動するカード", 30), ("ポメラの編集", 10)})
        self.errors.assert_not_called()

    def test_open_conflict_creates_editable_draft_and_preserves_retained_revision(self):
        conflict = self.make_conflict()
        head = next(item for item in conflict["heads"] if item["device_name"] == "DM200")
        retained = Path(head["path"])
        original_bytes = retained.read_bytes()
        self.assertTrue(self.controller.open_conflict_copy(retained, conflict["title"]))
        self.app.processEvents()
        self.assertNotEqual(self.window.store.path, retained)
        self.assertTrue(self.window.store.path.is_relative_to(self.local / "drafts"))
        self.assertEqual(self.window.view.title_edit.text(), "ポメラで追記した原稿")
        self.edit_local("比較用のコピーに追記")
        self.assertTrue(self.window.save())
        self.assertEqual(retained.read_bytes(), original_bytes)
        self.assertTrue(self.controller.run_once(request_network=False), self.controller.message)
        self.assertEqual(retained.read_bytes(), original_bytes)
        self.assertEqual(len(self.controller.result.conflicts), 1)
        self.assertEqual(self.text(self.store.load()), "Macで編集中の原稿")
        self.errors.assert_not_called()


if __name__ == "__main__":
    unittest.main()
