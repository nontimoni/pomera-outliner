"""Linux controls stay in the menu, preserve drafts and never touch this host."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtCore import QObject, Qt, pyqtSignal
from PyQt5.QtGui import QInputMethodEvent
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication
from pomera.app import MainWindow
from pomera.model import Outline
from pomera.storage import AtomicStore


class FakeControl(QObject):
    failed = pyqtSignal(str)
    restoreFailed = pyqtSignal(str)
    suspending = pyqtSignal()
    resumed = pyqtSignal()
    recovered = pyqtSignal()
    lidOpened = pyqtSignal()
    changed = pyqtSignal(int)

    def __init__(self):
        super().__init__()
        self.calls = []

    def change(self, delta):
        self.calls.append(("change", delta))

    def restore_after_wake(self):
        self.calls.append(("restore_after_wake",))

    def release(self):
        self.calls.append(("release",))

    def refresh(self):
        self.calls.append(("refresh",))

    def set_active(self, active):
        self.calls.append(("set_active", active))

    def close(self):
        self.calls.append(("close",))


class SystemControlsGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.brightness = FakeControl()
        self.desktop = FakeControl()
        self.addCleanup(patch.stopall)
        patch("pomera.brightness.BrightnessController", return_value=self.brightness).start()
        patch("pomera.linux_desktop.LinuxDesktopController", return_value=self.desktop).start()
        patch("pomera.app.sys.platform", "linux").start()
        self.warning = patch("pomera.app.QMessageBox.warning").start()
        self.critical = patch("pomera.app.QMessageBox.critical").start()
        self.info = patch("pomera.app.QMessageBox.information").start()
        self.launch = patch("pomera.app.QProcess.startDetached", return_value=(True, 123)).start()
        self.which = patch("pomera.app.shutil.which", return_value="/usr/bin/xfce4-terminal").start()
        outline = Outline()
        outline.appearance = {"font_size": 14, "writing_mode": "horizontal"}
        outline.set_text(outline.selected_id, "本文")
        self.store = AtomicStore(Path(self.temp.name) / "outline.json")
        self.store.save(outline)
        self.window = MainWindow(outline, self.store)
        self.window.sleep_controller.timer.stop()
        self.window.show()
        self.window.activateWindow()
        self.app.processEvents()

    def tearDown(self):
        if self.window.view.composing:
            self.app.sendEvent(self.window.view.title_edit, QInputMethodEvent())
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def test_brightness_shortcuts_preserve_outline_and_work_fullscreen(self):
        self.window.showFullScreen()
        self.app.processEvents()
        before = self.window.outline.to_dict()
        self.window.view.title_edit.setFocus()
        for key in (Qt.Key_Up, Qt.Key_Down):
            QTest.keyClick(self.window.view.title_edit, key, Qt.ControlModifier | Qt.AltModifier)
            self.app.processEvents()
        self.assertEqual(self.brightness.calls, [("change", 5), ("change", -5)])
        self.assertEqual(self.window.outline.to_dict(), before)
        self.assertFalse(self.window.tab_strip.isVisible())
        self.assertFalse(self.window.footer.isVisible())

    def test_brightness_menu_matches_five_percent_shortcuts(self):
        actions = self.window.brightness_actions
        self.assertEqual([a.text() for a in actions],
                         ["画面を明るくする（5%）", "画面を暗くする（5%）"])
        for action in actions:
            action.trigger()
        self.assertEqual(self.brightness.calls, [("change", 5), ("change", -5)])

    def test_brightness_does_not_interrupt_composition_or_repeat_error_dialogs(self):
        self.window.view.composing = True
        self.window.change_brightness(5)
        self.assertFalse(self.brightness.calls)
        self.window.view.composing = False
        self.brightness.failed.emit("permission denied")
        self.brightness.failed.emit("permission denied")
        self.assertEqual(self.warning.call_count, 1)
        self.brightness.changed.emit(50)
        self.brightness.failed.emit("permission denied")
        self.assertEqual(self.warning.call_count, 2)

    def test_desktop_sleep_notices_pause_idle_requests_without_changing_text(self):
        before = self.window.outline.to_dict()
        idle = self.window.sleep_controller
        with patch.object(idle.backend, 'request_suspend') as suspend:
            idle.set_minutes(1)
            self.desktop.suspending.emit()
            self.assertFalse(idle.timer.isActive())
            idle.last_activity -= 600
            idle.poll()
            self.desktop.resumed.emit()
            self.assertTrue(idle.timer.isActive())
            idle.poll()
            suspend.assert_not_called()
            idle.set_minutes(0)
        self.assertEqual(self.window.outline.to_dict(), before)

    def test_resume_and_lid_open_restore_brightness_without_editing_text(self):
        before = self.window.outline.to_dict()
        editor = self.window.view.title_edit
        self.app.sendEvent(editor, QInputMethodEvent("へんかん", []))
        self.desktop.resumed.emit()
        self.desktop.lidOpened.emit()
        self.app.processEvents()
        self.assertEqual(self.brightness.calls, [("restore_after_wake",), ("restore_after_wake",)])
        self.assertEqual(self.window.outline.to_dict(), before)
        self.assertTrue(self.window.view.composing)

    def test_terminal_menu_saves_and_keeps_editor_visible_under_terminal(self):
        self.window.view.title_edit.insert("追記")
        self.window.timer.stop()
        self.assertTrue(self.window.open_linux_terminal())
        self.assertIn("追記", self.store.load().nodes[self.window.outline.selected_id].text)
        self.assertIn(("release",), self.desktop.calls)
        self.assertFalse(self.window.isMinimized())
        self.assertTrue(self.window.isVisible())
        self.launch.assert_called_once_with("/usr/bin/xfce4-terminal", ["--disable-server", "--window"], str(self.window.workspace.directory))

    def test_sleep_trial_menu_saves_then_starts_isolated_helper(self):
        self.window.view.title_edit.insert("追記")
        self.window.timer.stop()
        menu = next(a.menu() for a in self.window.command_menu.actions() if a.text() == "Linux")
        action, = [a for a in menu.actions() if a.text() == "スリープ試験版を準備…"]
        self.launch.assert_not_called()
        menu.setActiveAction(action)
        QTest.keyClick(menu, Qt.Key_Return)
        self.assertIn("追記", self.store.load().nodes[self.window.outline.selected_id].text)
        root = Path(__file__).resolve().parents[1]
        self.launch.assert_called_once_with(
            "/usr/bin/xfce4-terminal",
            ["--disable-server", "--window", "--execute", sys.executable,
             "-I", "-u", str(root / "pomera/dm200_trial.py")], str(root))
        self.assertIn(("release",), self.desktop.calls)
        self.assertTrue(self.window.isVisible())

    def test_sleep_trial_stops_if_saving_any_tab_fails(self):
        with patch.object(self.window, "_save_open_tabs", return_value=False):
            self.assertFalse(self.window.prepare_sleep_trial())
        self.launch.assert_not_called()
        self.assertFalse(self.desktop.calls)

    def test_terminal_failure_stays_in_editor_and_reacquires_guard(self):
        self.launch.return_value = (False, 0)
        self.assertFalse(self.window.open_linux_terminal())
        self.assertFalse(self.window.isMinimized())
        self.assertEqual(self.desktop.calls, [("release",), ("set_active", True)])
        self.warning.assert_called_once()

    def test_wifi_status_updates_both_menu_copies_without_touching_manuscript(self):
        controller = self.window.wifi_controller
        self.assertEqual(len(controller.menus), 2)
        before = self.window.outline.to_dict()
        controller.backend.finished.emit('status', True, 'wlan0:wifi:connected:Home')
        for item in controller.menus:
            self.assertTrue(item['menu'].property('pomeraWifiMenu'))
            self.assertEqual(item['status'].text(), '接続中：Home')
            self.assertTrue(item['disconnect'].isEnabled())
        self.assertEqual(self.window.outline.to_dict(), before)
        self.assertFalse(self.window.footer.isVisible())
        self.warning.assert_not_called()

    def test_quiet_boot_menu_uses_current_workspace_without_closing_editor(self):
        workspace = self.window.workspace
        lock = workspace.lock
        self.window.view.title_edit.insert("設定前の原稿")
        self.window.timer.stop()
        self.assertTrue(self.window.configure_quiet_boot("enable"))
        executable, arguments, directory = self.launch.call_args.args
        self.assertEqual(executable, "/usr/bin/xfce4-terminal")
        self.assertEqual(arguments, ["--disable-server", "--hold", "--execute", sys.executable,
                                    "-m", "pomera.quiet_boot", "enable", "--state-dir",
                                    str(self.window.workspace.directory.resolve())])
        self.assertTrue((Path(directory) / "pomera/quiet_boot.py").is_file())
        self.assertIs(self.window.workspace, workspace)
        self.assertIs(self.window.workspace.lock, lock)
        self.assertTrue(self.window.isVisible())
        self.assertIn("設定前の原稿", self.store.load().nodes[self.window.outline.selected_id].text)

    def test_desktop_escape_does_not_close_tabs_or_start_terminal(self):
        self.window.new_document()
        self.assertTrue(self.window.open_linux_desktop())
        self.assertEqual(self.window.tabs.count(), 2)
        self.assertTrue(self.window.isMinimized())
        self.assertEqual(self.desktop.calls, [("release",)])
        self.launch.assert_not_called()

    def test_save_failure_keeps_editor_and_guard_active(self):
        self.window.view.title_edit.insert("保存が必要")
        self.window.timer.stop()
        with patch.object(self.store, "save", side_effect=OSError("disk full")):
            self.assertFalse(self.window.open_linux_terminal())
            self.assertFalse(self.window.open_linux_desktop())
        self.assertFalse(self.desktop.calls)
        self.assertFalse(self.window.isMinimized())
        self.launch.assert_not_called()

    def test_linux_actions_are_hidden_and_brightness_disabled_on_mac(self):
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()
        with patch("pomera.app.sys.platform", "darwin"):
            self.window = MainWindow(self.store.load(), self.store)
        self.assertFalse(self.window.linux_terminal_action.isVisible())
        self.assertFalse(self.window.linux_desktop_action.isVisible())
        self.assertNotIn("Linux", [a.text() for a in self.window.command_menu.actions()])
        self.assertTrue(all(not a.isEnabled() for a in self.window.brightness_actions))

    def test_keyboard_control_failure_is_nonmodal_and_clears_on_recovery(self):
        before = self.window.outline.to_dict()
        self.desktop.failed.emit('temporary X11 keyboard failure')
        self.warning.assert_not_called()
        self.assertIn('Linuxキー制御を確認', self.window.status.text())
        self.assertEqual(self.window.status.toolTip(), 'temporary X11 keyboard failure')
        self.assertIsNone(QApplication.activeModalWidget())
        self.assertEqual(self.window.outline.to_dict(), before)
        self.desktop.recovered.emit()
        self.assertNotIn('Linuxキー制御を確認', self.window.status.text())
        self.assertIsNone(self.window._desktop_error)


if __name__ == "__main__":
    unittest.main()
