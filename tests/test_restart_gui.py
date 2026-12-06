"""Menu restarts must persist the entire workspace before handing off the app."""
import os
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    import yaml
    from PyQt5.QtCore import QSettings
    from PyQt5.QtGui import QInputMethodEvent
    from PyQt5.QtWidgets import QApplication
    from pomera.app import MainWindow
    from pomera.session import WorkspaceSession
    QT_AVAILABLE = True
except ImportError:
    QT_AVAILABLE = False

from pomera.model import Outline
from pomera.storage import AtomicStore


@unittest.skipUnless(QT_AVAILABLE, "PyQt5 and PyYAML are required")
class RestartGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name).resolve()
        self.patches = ExitStack()
        self.suspend = self.patches.enter_context(patch(
            "pomera.power.SystemSleepBackend.request_suspend",
            side_effect=AssertionError("Never suspend the test host")))
        self.errors = self.patches.enter_context(patch("pomera.app.QMessageBox.critical"))
        self.warnings = self.patches.enter_context(patch("pomera.app.QMessageBox.warning"))
        self.information = self.patches.enter_context(patch("pomera.app.QMessageBox.information"))
        self.choose_name = self.patches.enter_context(patch(
            "pomera.app.QFileDialog.getSaveFileName",
            side_effect=AssertionError("Restart must not require naming a draft")))
        outline = Outline()
        outline.appearance = {"font_size": 14, "writing_mode": "horizontal"}
        store = AtomicStore(self.directory / "保存済み原稿.json")
        store.save(outline)
        self.create_window(WorkspaceSession.restore(self.directory, store.path))

    def create_window(self, workspace):
        active = workspace.active_index
        session = workspace.sessions[active]
        self.window = MainWindow(workspace.outlines[active], session.store,
                                 session=session, workspace=workspace)
        self.window.sleep_controller.timer.stop()
        self.window.show()
        self.app.processEvents()

    def tearDown(self):
        self.window.sync_controller._pending_reloads.clear()
        for state in self.window._tab_states:
            if state.view is not None and state.view.composing:
                editor = getattr(state.view, "editor", None) or state.view.title_edit
                self.app.sendEvent(editor, QInputMethodEvent())
        self.window.relaunch_request = None
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()
        self.suspend.assert_not_called()
        self.patches.close()
        self.temp.cleanup()

    def dirty_two_tabs(self):
        self.assertTrue(self.window.new_document())
        self.app.processEvents()
        first, second = self.window._tab_states
        first.outline.set_text(first.outline.selected_id, "保存済みファイルの未保存編集")
        first.dirty = True
        self.window.view.title_edit.insert("New タブの未保存編集")
        self.window.timer.stop()
        self.assertTrue(self.window.dirty)
        return first, second

    @staticmethod
    def outline_text(outline):
        return outline.nodes[outline.roots[0]].text

    def assert_restart_aborted(self):
        self.assertIsNone(self.window.relaunch_request)
        self.assertTrue(self.window.isVisible())
        self.assertIsNotNone(self.window.workspace.lock)

    def dispose_closed_window(self):
        self.window.deleteLater()
        self.app.processEvents()

    def file_actions(self):
        menus = [action.menu() for action in self.window.command_menu.actions()
                 if action.menu() is not None and action.text().startswith("ファイル")]
        self.assertEqual(len(menus), 1)
        return {action.text(): action for action in menus[0].actions()}

    def test_update_saves_named_and_new_tabs_then_restores_active_vertical_document(self):
        states = self.dirty_two_tabs()
        paths = [state.store.path.resolve() for state in states]
        self.window.set_font_size(26)
        self.window.set_writing_mode("vertical")
        self.window.set_theme("black")
        self.window.showFullScreen()
        self.app.processEvents()
        self.window.timer.stop()
        self.assertTrue(self.window.restart_application(update=True))
        request = self.window.relaunch_request
        self.assertEqual(request, {"state_dir": str(self.directory), "fullscreen": True,
                                   "theme": "black", "update": True})
        self.assertFalse(self.window.isVisible())
        self.assertIsNone(self.window.workspace.lock)
        self.assertEqual([self.outline_text(state.store.load()) for state in states],
                         ["保存済みファイルの未保存編集", "New タブの未保存編集"])
        self.choose_name.assert_not_called()
        self.dispose_closed_window()
        self.create_window(WorkspaceSession.restore(self.directory))
        self.assertEqual(self.window.tabs.count(), 2)
        self.assertEqual(self.window.tabs.currentIndex(), 1)
        self.assertEqual([state.store.path.resolve() for state in self.window._tab_states], paths)
        self.assertEqual((self.window.font_size, self.window.writing_mode), (26, "vertical"))
        self.assertEqual(self.window.theme, "black")
        self.assertEqual(self.outline_text(self.window.outline), "New タブの未保存編集")
        self.errors.assert_not_called()

    def test_restart_menu_action_closes_with_restart_only_request(self):
        actions = self.file_actions()
        self.assertIn("更新して再起動", actions)
        self.assertFalse(self.window.menuBar().isVisible())
        self.assertFalse(self.window.footer.isVisible())
        self.assertFalse(self.window.tabs.isVisible())
        actions["アプリを再起動"].trigger()
        self.assertFalse(self.window.isVisible())
        self.assertFalse(self.window.relaunch_request["update"])
        self.assertFalse(self.window.relaunch_request["fullscreen"])

    def test_cover_is_ready_after_all_saves_but_before_editor_closes(self):
        states = self.dirty_two_tabs()
        called = []
        def prepare():
            self.assertTrue(self.window.isVisible())
            self.assertIsNotNone(self.window.workspace.lock)
            self.assertEqual([self.outline_text(state.store.load()) for state in states],
                             ["保存済みファイルの未保存編集", "New タブの未保存編集"])
            called.append(True)
        self.window.prepare_relaunch = prepare
        self.assertTrue(self.window.restart_application())
        self.assertEqual(called, [True])
        self.assertIsNone(self.window.workspace.lock)

    def test_failed_cover_keeps_saved_editor_open_and_usable(self):
        self.window.view.title_edit.insert("保存してから起動画面を用意")
        self.window.timer.stop()
        def fail():
            raise OSError("起動画面を表示できません")
        self.window.prepare_relaunch = fail
        self.assertFalse(self.window.restart_application())
        self.assert_restart_aborted()
        self.assertEqual(self.outline_text(self.window.store.load()), "保存してから起動画面を用意")
        self.window.view.title_edit.insert("さらに編集")
        self.assertTrue(self.window.dirty)
        self.errors.assert_called_once()

    def test_candidate_theme_saves_all_tabs_before_requesting_ibus_restart(self):
        states = self.dirty_two_tabs()
        with patch("pomera.ime_theme.CandidateTheme") as backend:
            self.window.set_candidate_theme(True)
        backend.return_value.apply.assert_called_once_with(self.window.theme)
        self.assertEqual(self.window.relaunch_request["refresh_ime"], True)
        self.assertFalse(self.window.relaunch_request["update"])
        self.assertFalse(self.window.isVisible())
        self.assertEqual([self.outline_text(state.store.load()) for state in states],
                         ["保存済みファイルの未保存編集", "New タブの未保存編集"])

    def test_candidate_theme_save_failure_keeps_editor_and_never_restarts_ibus(self):
        self.window.view.title_edit.insert("保存できない文章")
        with patch("pomera.ime_theme.CandidateTheme") as backend, \
                patch.object(self.window.store, "save", side_effect=OSError("read-only")):
            self.window.set_candidate_theme(True)
        backend.return_value.apply.assert_not_called()
        self.assertIsNone(self.window.relaunch_request)
        self.assertTrue(self.window.isVisible())
        self.assertEqual(self.window.view.title_edit.text(), "保存できない文章")

    def test_version_is_visible_in_command_menu_and_file_action(self):
        from pomera import __version__
        self.assertIn("Pomera Outliner " + __version__, [a.text() for a in self.window.command_menu.actions()])
        self.file_actions()["バージョンと更新情報…"].trigger()
        self.assertIn("実行中のバージョン: " + __version__, self.information.call_args.args[2])
        self.assertIn("起動元:", self.information.call_args.args[2])

    def test_update_action_remains_available_in_fullscreen_hidden_menu(self):
        self.window.showFullScreen()
        self.app.processEvents()
        for widget in (self.window.menuBar(), self.window.toolbar,
                       self.window.footer, self.window.tabs):
            self.assertFalse(widget.isVisible())
        self.file_actions()["更新して再起動"].trigger()
        self.assertTrue(self.window.relaunch_request["update"])
        self.assertTrue(self.window.relaunch_request["fullscreen"])
        self.assertFalse(self.window.isVisible())

    def test_current_save_failure_keeps_every_tab_open_and_no_handoff(self):
        first, second = self.dirty_two_tabs()
        before = [state.outline.to_dict() for state in (first, second)]
        with patch.object(second.store, "save", side_effect=OSError("disk full")), \
                patch.object(self.window.workspace, "close") as close_workspace, \
                patch.object(self.window.sync_controller, "close") as close_sync, \
                patch.object(self.window.sleep_controller, "close") as close_sleep:
            self.assertFalse(self.window.restart_application(update=True))
            close_workspace.assert_not_called()
            close_sync.assert_not_called()
            close_sleep.assert_not_called()
        self.assert_restart_aborted()
        self.assertEqual([state.outline.to_dict() for state in (first, second)], before)
        self.assertTrue(self.window.dirty)
        self.assertTrue(first.dirty)
        self.errors.assert_called_once()

    def test_inactive_save_failure_keeps_text_and_retry_reopens_visible_failed_tab(self):
        first, second = self.dirty_two_tabs()
        original = first.store.path.read_bytes()
        with patch.object(first.store, "save", side_effect=OSError("read only")):
            self.assertFalse(self.window.restart_application(update=True))
        self.assert_restart_aborted()
        self.assertEqual(first.store.path.read_bytes(), original)
        self.assertEqual(self.outline_text(first.outline), "保存済みファイルの未保存編集")
        self.assertEqual(self.outline_text(second.store.load()), "New タブの未保存編集")
        self.assertEqual(self.window.tabs.currentIndex(), 0)
        self.assertTrue(self.window.restart_application(update=False))
        self.dispose_closed_window()
        self.create_window(WorkspaceSession.restore(self.directory))
        self.assertEqual(self.window.tabs.currentIndex(), 0)
        self.assertEqual(self.outline_text(self.window.outline), "保存済みファイルの未保存編集")

    def test_manifest_failure_does_not_release_locks_or_start_handoff(self):
        states = self.dirty_two_tabs()
        original = self.window.workspace.pointer_path.read_bytes()
        with patch.object(self.window.workspace, "remember_current", side_effect=OSError("no space")), \
                patch.object(self.window.workspace, "close") as close_workspace, \
                patch.object(self.window.sync_controller, "close") as close_sync, \
                patch.object(self.window.sleep_controller, "close") as close_sleep:
            self.assertFalse(self.window.restart_application(update=True))
            close_workspace.assert_not_called()
            close_sync.assert_not_called()
            close_sleep.assert_not_called()
        self.assert_restart_aborted()
        self.assertEqual(self.window.workspace.pointer_path.read_bytes(), original)
        self.assertEqual([self.outline_text(state.store.load()) for state in states],
                         ["保存済みファイルの未保存編集", "New タブの未保存編集"])
        self.errors.assert_called_once()

    def test_display_settings_failure_keeps_window_open(self):
        self.window.set_theme("green")
        with patch.object(self.window.settings, "status", return_value=QSettings.AccessError), \
                patch.object(self.window.workspace, "close") as close_workspace:
            self.assertFalse(self.window.restart_application())
            close_workspace.assert_not_called()
        self.assert_restart_aborted()
        self.errors.assert_called_once()

    def test_current_ime_preedit_is_not_lost_on_restart(self):
        editor = self.window.view.title_edit
        self.app.sendEvent(editor, QInputMethodEvent("へんかん", []))
        self.assertTrue(self.window.view.composing)
        with patch.object(self.window.store, "save") as save:
            self.assertFalse(self.window.restart_application(update=True))
            save.assert_not_called()
        self.assert_restart_aborted()
        self.assertTrue(self.window.view.composing)
        self.information.assert_called_once()

    def test_inactive_ime_preedit_blocks_before_any_tab_save(self):
        first, second = self.dirty_two_tabs()
        self.app.sendEvent(first.view.title_edit, QInputMethodEvent("へんかん", []))
        with patch.object(first.store, "save") as save_first, \
                patch.object(second.store, "save") as save_second:
            self.assertFalse(self.window.restart_application(update=True))
            save_first.assert_not_called()
            save_second.assert_not_called()
        self.assert_restart_aborted()
        self.assertTrue(first.view.composing)
        self.information.assert_called_once()

    def test_canvas_open_editor_is_committed_before_restart(self):
        self.assertTrue(self.window.new_document(kind="thinkdraw"))
        self.window.view.add_text()
        self.window.view.editor.insertPlainText("再起動してもキャンバスの文字を残す")
        self.window.timer.stop()
        store = self.window.store
        self.assertTrue(self.window.restart_application(update=True))
        self.assertIn("再起動してもキャンバスの文字を残す",
                      [node["title"] for node in store.load().nodes.values()])
        self.dispose_closed_window()
        self.create_window(WorkspaceSession.restore(self.directory))
        self.assertTrue(self.window.is_canvas())
        self.assertEqual(self.window.store.path, store.path)
        self.assertEqual(self.window.tabs.count(), 2)

    def test_pending_sync_reload_in_inactive_tab_prevents_closing(self):
        first, second = self.dirty_two_tabs()
        self.window.sync_controller._pending_reloads.add(first.store.path.resolve())
        with patch.object(first.store, "save") as save_first, \
                patch.object(second.store, "save") as save_second:
            self.assertFalse(self.window.restart_application(update=True))
            save_first.assert_not_called()
            save_second.assert_not_called()
        self.assert_restart_aborted()
        self.assertEqual(self.window.sync_controller._pending_reloads, {first.store.path.resolve()})
        self.information.assert_called_once()

    def test_missing_relaunch_program_prevents_closing_before_saving(self):
        self.window.view.title_edit.insert("実行環境が欠けても編集中の文字は保持")
        self.window.timer.stop()
        with patch("pomera.app.__file__", str(self.directory / "missing/pomera/app.py")), \
                patch.object(self.window.store, "save") as save:
            self.assertFalse(self.window.restart_application(update=True))
            save.assert_not_called()
        self.assert_restart_aborted()
        self.assertTrue(self.window.dirty)
        self.assertEqual(self.outline_text(self.window.outline), "実行環境が欠けても編集中の文字は保持")
        self.errors.assert_called_once()


if __name__ == "__main__":
    unittest.main()
