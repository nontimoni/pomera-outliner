"""Persist every open manuscript before sleeping; never suspend the test host."""
import os
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    import yaml
    from PyQt5.QtCore import QEvent, QSettings, Qt
    from PyQt5.QtGui import QInputMethodEvent
    from PyQt5.QtTest import QTest
    from PyQt5.QtWidgets import QApplication, QDialog
    from pomera.app import MainWindow
    from pomera.power import IdleSleepController
    from pomera.session import WorkspaceSession
    QT_AVAILABLE = True
except ImportError:
    QT_AVAILABLE = False

from pomera.model import Outline
from pomera.storage import AtomicStore


@unittest.skipUnless(QT_AVAILABLE, "PyQt5 and PyYAML are required")
class PowerGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name).resolve()
        # Even a future timer/default change must not suspend the developer's PC.
        self.suspend = patch("pomera.power.SystemSleepBackend.request_suspend",
                             side_effect=AssertionError("Never suspend the test host")).start()
        self.errors = patch("pomera.app.QMessageBox.critical").start()
        self.warnings = patch("pomera.app.QMessageBox.warning").start()
        self.information = patch("pomera.app.QMessageBox.information").start()
        self.addCleanup(patch.stopall)
        outline = Outline()
        outline.appearance = {"font_size": 14, "writing_mode": "horizontal"}
        store = AtomicStore(self.directory / "outline.json")
        store.save(outline)
        self.window = MainWindow(outline, store)
        self.show_window()

    def show_window(self):
        self.window.sleep_controller.timer.stop()
        self.window.show()
        self.app.processEvents()

    def test_resume_resets_idle_and_restores_editor_without_changing_text(self):
        self.window.view.title_edit.insert("復帰前の原稿")
        self.window.timer.stop()
        before = self.window.outline.to_dict()
        self.window.view.title_edit.clearFocus()
        with patch.object(self.window.sleep_controller, "record_activity") as activity, \
                patch.object(self.window, "activateWindow") as activate, \
                patch.object(self.window, "raise_") as raise_window:
            self.window.desktop_controller.resumed.emit()
            self.app.processEvents()
            activity.assert_called_once()
            activate.assert_not_called()
            raise_window.assert_not_called()
        self.assertTrue(self.window.view.title_edit.hasFocus())
        self.assertEqual(self.window.outline.to_dict(), before)
        QTest.keyClick(self.window.view.title_edit, Qt.Key_A)
        self.assertIn("a", self.window.view.title_edit.text())

    def test_resume_does_not_move_focus_from_dialog_or_inactive_window(self):
        dialog = QDialog(self.window)
        for blocker in (patch.object(QApplication, "activeModalWidget", return_value=dialog),
                        patch.object(self.window, "isActiveWindow", return_value=False)):
            with blocker, patch.object(self.window.view, "focus_editor") as focus:
                self.window.desktop_controller.resumed.emit()
                self.app.processEvents()
                focus.assert_not_called()
        dialog.deleteLater()

    def test_resume_preserves_uncommitted_japanese_input(self):
        editor = self.window.view.title_edit
        editor.setFocus()
        self.app.sendEvent(editor, QInputMethodEvent("へんかん", []))
        before = self.window.outline.to_dict()
        self.window.desktop_controller.resumed.emit()
        self.app.processEvents()
        self.assertTrue(self.window.view.composing)
        self.assertEqual(self.window.outline.to_dict(), before)

    def test_inactive_resume_restores_selection_on_later_activation_only_once(self):
        window = self.window
        editor = window.view.title_edit
        editor.insert("復帰😀後の原稿")
        cursor = editor.textCursor()
        cursor.setPosition(6)
        cursor.setPosition(2, cursor.KeepAnchor)
        editor.setTextCursor(cursor)
        selection = (cursor.anchor(), cursor.position(), cursor.selectedText())
        before = window.outline.to_dict()
        editor.clearFocus()
        with patch.object(window, "isActiveWindow", return_value=False), \
                patch.object(window.view, "focus_editor") as focus, \
                patch.object(window, "activateWindow") as activate, \
                patch.object(window, "raise_") as raise_window:
            window.desktop_controller.resumed.emit()
            self.app.processEvents()
            focus.assert_not_called()
            activate.assert_not_called()
            raise_window.assert_not_called()
            self.assertTrue(window._resume_focus_pending)

        self.app.sendEvent(window, QEvent(QEvent.WindowActivate))
        self.app.processEvents()
        self.assertTrue(editor.hasFocus())
        self.assertFalse(window._resume_focus_pending)
        cursor = editor.textCursor()
        self.assertEqual((cursor.anchor(), cursor.position(), cursor.selectedText()), selection)
        self.assertEqual(window.outline.to_dict(), before)
        with patch.object(window.view, "focus_editor") as focus:
            self.app.sendEvent(window, QEvent(QEvent.WindowActivate))
            self.app.processEvents()
            focus.assert_not_called()

    def test_resume_focus_waits_for_application_and_dialog_without_resetting_ime(self):
        window = self.window
        editor = window.view.title_edit
        self.app.sendEvent(editor, QInputMethodEvent("へんかん", []))
        before = window.outline.to_dict()
        dialog = QDialog(window)
        with patch.object(QApplication, "applicationState", return_value=Qt.ApplicationInactive), \
                patch.object(window.view, "focus_editor") as focus:
            window.desktop_controller.resumed.emit()
            self.app.processEvents()
            focus.assert_not_called()
            self.assertTrue(window._resume_focus_pending)
        with patch.object(QApplication, "activeModalWidget", return_value=dialog), \
                patch.object(window.view, "focus_editor") as focus:
            self.app.sendEvent(window, QEvent(QEvent.WindowActivate))
            self.app.processEvents()
            focus.assert_not_called()
            self.assertTrue(window._resume_focus_pending)
        self.app.sendEvent(window, QEvent(QEvent.WindowActivate))
        self.app.processEvents()
        self.assertTrue(editor.hasFocus())
        self.assertFalse(window._resume_focus_pending)
        self.assertTrue(window.view.composing)
        self.assertEqual(editor.preedit, "へんかん")
        self.assertEqual(window.outline.to_dict(), before)
        dialog.deleteLater()

    def test_inactive_resume_retries_application_activation_without_window_event(self):
        window = self.window
        before = window.outline.to_dict()
        for kind in (QEvent.ApplicationActivate, QEvent.ApplicationStateChange):
            with self.subTest(kind=kind), \
                    patch.object(QApplication, "applicationState", return_value=Qt.ApplicationInactive) as state, \
                    patch.object(window, "isActiveWindow", return_value=True) as active, \
                    patch.object(window.view, "focus_editor") as focus, \
                    patch.object(window, "activateWindow") as activate, \
                    patch.object(window, "raise_") as raise_window:
                window.desktop_controller.resumed.emit()
                self.app.processEvents()
                self.assertTrue(window._resume_focus_pending)
                focus.assert_not_called()
                state.return_value = Qt.ApplicationActive
                active.return_value = False
                self.app.sendEvent(self.app, QEvent(kind))
                self.app.processEvents()
                focus.assert_not_called()
                self.assertTrue(window._resume_focus_pending)
                active.return_value = True
                self.app.sendEvent(self.app, QEvent(kind))
                self.app.processEvents()
                focus.assert_called_once()
                self.assertFalse(window._resume_focus_pending)
                self.app.sendEvent(self.app, QEvent(kind))
                self.app.processEvents()
                focus.assert_called_once()
                activate.assert_not_called()
                raise_window.assert_not_called()
                self.assertEqual(window.outline.to_dict(), before)

    def test_resume_discards_tab_hold_without_changing_hierarchy_on_next_key(self):
        window = self.window
        outline = window.outline
        root = outline.roots[0]
        outline.set_text(root, "本文")
        child = outline.split_to_child(root, 0)
        window.view.rebuild(child, cursor=0)
        for mode in ("horizontal", "vertical"):
            with self.subTest(mode=mode):
                window.set_writing_mode(mode)
                view = window.view
                view.begin_edit(child, cursor=0)
                editor = view.title_edit
                QTest.keyPress(editor, Qt.Key_Tab)
                self.assertTrue(view._tab_held)
                before = editor.text()
                parents = {node_id: node.parent for node_id, node in outline.nodes.items()}
                window.desktop_controller.resumed.emit()
                self.app.processEvents()
                self.assertFalse(view._tab_held)
                self.assertFalse(view._tab_used)
                QTest.keyClick(editor, Qt.Key_A)
                self.app.processEvents()
                self.assertEqual(editor.text(), "a" + before)
                self.assertEqual({node_id: node.parent for node_id, node in outline.nodes.items()}, parents)
                self.assertEqual(outline.nodes[child].parent, root)

    def test_automatic_brightness_failure_never_opens_modal_but_manual_error_does(self):
        message = "バックライトを復帰できません。"
        with self.assertLogs("pomera.app", level="WARNING") as log:
            self.window.brightness_controller.restoreFailed.emit(message)
        self.assertIn(message, log.output[0])
        self.assertEqual(self.window._last_brightness_error, message)
        self.warnings.assert_not_called()
        self.assertIsNone(QApplication.activeModalWidget())
        self.window.brightness_controller.failed.emit(message)
        self.warnings.assert_called_once_with(self.window, "画面の明るさを変更できません", message)

    def tearDown(self):
        self.window.sync_controller._pending_reloads.clear()
        for state in self.window._tab_states:
            if state.view is not None and state.view.composing:
                editor = getattr(state.view, "editor", None) or state.view.title_edit
                self.app.sendEvent(editor, QInputMethodEvent())
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()
        self.suspend.assert_not_called()
        self.temp.cleanup()

    def dirty_two_tabs(self):
        self.assertTrue(self.window.new_document())
        self.app.processEvents()
        first, second = self.window._tab_states
        # Normally a tab switch saves the old tab. Exercise the remaining-dirty
        # path explicitly, which can also arise from a failed earlier save.
        first.outline.set_text(first.outline.selected_id, "非表示のタブも保存する")
        first.dirty = True
        self.window.view.title_edit.insert("現在のタブも保存する")
        self.window.timer.stop()
        self.assertTrue(self.window.dirty)
        return first, second

    @staticmethod
    def outline_text(outline):
        return outline.nodes[outline.roots[0]].text

    def assert_editor_only_chrome(self, fullscreen=False):
        for widget in (self.window.menuBar(), self.window.toolbar,
                       self.window.footer, self.window.status,
                       self.window.canvas_tools):
            self.assertFalse(widget.isVisible())
        self.assertFalse(self.window.tab_strip.isVisible())
        self.assertFalse(self.window.tabs.isVisible())
        self.assertTrue(self.window.view.isVisible())

    def test_prepare_saves_all_dirty_tabs_and_records_reopen_paths(self):
        states = self.dirty_two_tabs()
        paths = [state.store.path.resolve() for state in states]
        self.window.set_font_size(26)
        self.window.set_writing_mode("vertical")
        self.window.timer.stop()
        views = [state.view for state in states]
        self.assertTrue(self.window._prepare_for_sleep())
        self.assertFalse(self.window.dirty)
        self.assertTrue(all(not state.dirty for state in states))
        self.assertEqual([self.outline_text(state.store.load()) for state in states],
                         ["非表示のタブも保存する", "現在のタブも保存する"])
        self.assertEqual(WorkspaceSession.resume_paths(self.directory, paths[0]), (paths, 1))
        self.assertEqual([state.view for state in states], views)
        self.assertEqual(self.window.tabs.currentIndex(), 1)
        # Check the actual reopen route, including per-file appearance.
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()
        workspace = WorkspaceSession.restore(self.directory)
        active = workspace.active_index
        session = workspace.sessions[active]
        self.window = MainWindow(workspace.outlines[active], session.store,
                                 session=session, workspace=workspace)
        self.show_window()
        self.assertEqual(self.window.tabs.count(), 2)
        self.assertEqual(self.window.tabs.currentIndex(), 1)
        self.assertEqual(self.outline_text(self.window.outline), "現在のタブも保存する")
        self.assertEqual((self.window.font_size, self.window.writing_mode), (26, "vertical"))
        self.assertEqual([session.store.path.resolve() for session in workspace.sessions], paths)

    def test_active_save_failure_keeps_both_tabs_and_aborts(self):
        first, second = self.dirty_two_tabs()
        before = [state.outline.to_dict() for state in (first, second)]
        with patch.object(second.store, "save", side_effect=OSError("disk full")), \
                patch.object(first.store, "save", wraps=first.store.save) as inactive_save, \
                patch.object(self.window.workspace, "remember_current") as remember:
            self.assertFalse(self.window._prepare_for_sleep())
            inactive_save.assert_not_called()
            remember.assert_not_called()
        self.assertTrue(self.window.dirty)
        self.assertTrue(first.dirty)
        self.assertEqual([state.outline.to_dict() for state in (first, second)], before)
        self.assertEqual(self.window.tabs.currentIndex(), 1)
        self.errors.assert_called_once()

    def test_inactive_save_failure_keeps_unsaved_contents_and_aborts(self):
        first, second = self.dirty_two_tabs()
        before = first.outline.to_dict()
        original_bytes = first.store.path.read_bytes()
        with patch.object(first.store, "save", side_effect=OSError("read only")), \
                patch.object(self.window.workspace, "remember_current") as remember:
            self.assertFalse(self.window._prepare_for_sleep())
            remember.assert_not_called()
        self.assertTrue(first.dirty)
        self.assertIsInstance(first.last_error, OSError)
        self.assertEqual(first.outline.to_dict(), before)
        self.assertEqual(first.store.path.read_bytes(), original_bytes)
        self.assertEqual(self.outline_text(second.store.load()), "現在のタブも保存する")
        self.assertEqual(self.window.tabs.currentIndex(), 1)
        self.errors.assert_called_once()
        self.assertTrue(self.window._prepare_for_sleep())
        self.assertFalse(first.dirty)
        self.assertIsNone(first.last_error)

    def test_manifest_failure_aborts_after_preserving_saved_manuscripts(self):
        states = self.dirty_two_tabs()
        pointer = self.window.workspace.pointer_path
        original_manifest = pointer.read_bytes()
        paths = [state.store.path for state in states]
        with patch.object(self.window.workspace, "remember_current", side_effect=OSError("manifest denied")):
            self.assertFalse(self.window._prepare_for_sleep())
        self.assertEqual(pointer.read_bytes(), original_manifest)
        self.assertEqual([state.store.path for state in states], paths)
        self.assertEqual([self.outline_text(state.store.load()) for state in states],
                         ["非表示のタブも保存する", "現在のタブも保存する"])
        self.assertEqual(self.window.tabs.count(), 2)
        self.errors.assert_called_once()

    def test_ime_in_any_tab_blocks_saving_before_sleep(self):
        self.dirty_two_tabs()
        for index, state in enumerate(self.window._tab_states):
            with self.subTest(tab=index):
                editor = state.view.title_edit
                self.app.sendEvent(editor, QInputMethodEvent("へんかん", []))
                self.assertTrue(state.view.composing)
                before = [tab.outline.to_dict() for tab in self.window._tab_states]
                with ExitStack() as stack:
                    saves = [stack.enter_context(patch.object(tab.store, "save"))
                             for tab in self.window._tab_states]
                    remember = stack.enter_context(patch.object(self.window.workspace, "remember_current"))
                    self.assertFalse(self.window._prepare_for_sleep())
                    for save in saves:
                        save.assert_not_called()
                    remember.assert_not_called()
                self.assertTrue(state.view.composing)
                self.assertEqual([tab.outline.to_dict() for tab in self.window._tab_states], before)
                self.app.sendEvent(editor, QInputMethodEvent())
        self.information.assert_not_called()

    def test_canvas_draft_is_committed_and_saved_before_sleep(self):
        self.assertTrue(self.window.new_document(kind="thinkdraw"))
        self.window.view.add_text()
        self.window.view.editor.insertPlainText("キャンバスの編集中テキスト")
        self.app.sendEvent(self.window.view.editor, QInputMethodEvent("へんかん", []))
        with patch.object(self.window.store, "save") as save:
            self.assertFalse(self.window._prepare_for_sleep())
            save.assert_not_called()
        self.app.sendEvent(self.window.view.editor, QInputMethodEvent())
        self.assertTrue(self.window._prepare_for_sleep())
        loaded = self.window.store.load()
        self.assertIn("キャンバスの編集中テキスト",
                      [node["title"] for node in loaded.nodes.values()])

    def test_pending_sync_reload_blocks_saving_all_tabs(self):
        first, _ = self.dirty_two_tabs()
        pending = {first.store.path.resolve()}
        self.window.sync_controller._pending_reloads.update(pending)
        with ExitStack() as stack:
            saves = [stack.enter_context(patch.object(state.store, "save"))
                     for state in self.window._tab_states]
            remember = stack.enter_context(patch.object(self.window.workspace, "remember_current"))
            self.assertFalse(self.window._prepare_for_sleep())
            for save in saves:
                save.assert_not_called()
            remember.assert_not_called()
        self.assertEqual(self.window.sync_controller._pending_reloads, pending)
        self.assertTrue(self.window.dirty)
        self.assertTrue(first.dirty)

    def test_sleep_setting_persists_and_cancel_preserves_previous_choice(self):
        for choice in (125, 0):
            with self.subTest(minutes=choice):
                old_minutes = self.window.sleep_controller.minutes
                with patch("pomera.power_ui.choose_sleep_timeout", return_value=choice) as choose:
                    self.window.show_sleep_settings()
                    choose.assert_called_once_with(self.window, old_minutes)
                self.assertEqual(self.window.sleep_controller.minutes, choice)
                settings = QSettings(self.window.settings.fileName(), QSettings.IniFormat)
                self.assertEqual(int(settings.value(IdleSleepController.SETTING)), choice)
                with patch("pomera.power_ui.choose_sleep_timeout", return_value=None):
                    self.window.show_sleep_settings()
                self.assertEqual(self.window.sleep_controller.minutes, choice)
                self.assertEqual(int(self.window.settings.value(IdleSleepController.SETTING)), choice)
                self.assert_editor_only_chrome()

    def test_sleep_setting_is_reachable_from_hidden_command_menu(self):
        view_menus = [action.menu() for action in self.window.command_menu.actions()
                      if action.menu() is not None and action.text().startswith("表示")]
        self.assertEqual(len(view_menus), 1)
        actions = [action for action in view_menus[0].actions() if action.text() == "スリープ設定…"]
        self.assertEqual(len(actions), 1)
        for fullscreen in (False, True):
            with self.subTest(fullscreen=fullscreen):
                self.window.showFullScreen() if fullscreen else self.window.showNormal()
                self.app.processEvents()
                with patch("pomera.power_ui.choose_sleep_timeout", return_value=None) as choose:
                    actions[0].trigger()
                    choose.assert_called_once_with(self.window, self.window.sleep_controller.minutes)
                self.assert_editor_only_chrome(fullscreen)

    def test_consumed_menu_key_resets_idle_before_menu_opens(self):
        editor = self.window.view.title_edit
        editor.setFocus()
        self.window.activateWindow()
        self.app.processEvents()
        controller = self.window.sleep_controller
        now = [200.0]
        controller.clock = lambda: now[0]
        controller.last_activity = 100.0
        controller._attempted = True
        original = self.window.show_command_menu

        def observe_then_open():
            # Check BEFORE popup focus events can disguise a lost key event.
            self.assertEqual(controller.last_activity, 200.0)
            self.assertFalse(controller._attempted)
            original()

        with patch.object(self.window, "show_command_menu", side_effect=observe_then_open) as open_menu:
            # MainWindow consumes this press; key-release must not be needed
            # for the inactivity filter to see it.
            QTest.keyPress(editor, Qt.Key_Menu)
            open_menu.assert_called_once()
        self.assertTrue(self.window.command_menu.isVisible())
        QTest.keyRelease(editor, Qt.Key_Menu)
        now[0] = 201.0
        QTest.keyClick(self.window.command_menu, Qt.Key_Escape)
        self.app.processEvents()
        self.assertFalse(self.window.command_menu.isVisible())
        self.assertEqual(controller.last_activity, 201.0)
        self.assert_editor_only_chrome()


if __name__ == "__main__":
    unittest.main()
