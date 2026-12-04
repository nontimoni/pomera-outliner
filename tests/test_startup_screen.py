"""Painted black screens and real pipe/process handoff, without host changes."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5.QtCore import QEvent, QObject, Qt
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QWidget
from pomera import startup
from pomera.relaunch import RelaunchDialog


class StartupScreenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.widgets = []
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

    def tearDown(self):
        startup.finish_cover()
        QTest.qWait(100)
        for widget in self.widgets:
            if isinstance(widget, startup.StartupScreen):
                widget.dismiss()
            else:
                widget.busy = False
                widget.close()
            widget.deleteLater()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    def test_startup_is_black_and_stays_until_editor_has_painted(self):
        screen = startup.StartupScreen(True)
        self.widgets.append(screen)
        screen.present()
        self.assertTrue(screen.isFullScreen())
        self.assertEqual(screen.grab().toImage().pixelColor(0, 0).name(), "#000000")
        self.assertEqual(screen.heading.text(), "起動中…")
        self.assertEqual(screen.cursor().shape(), Qt.BlankCursor)
        target = QWidget()
        self.widgets.append(target)
        screen.finish_when_ready(target)
        self.assertTrue(screen.isVisible())
        target.show()
        QTest.qWait(50)
        self.assertFalse(screen.isVisible())
        self.assertTrue(target.isVisible())

    def test_obscured_editor_can_finish_without_native_paint_notification(self):
        screen = startup.StartupScreen(True)
        target = QWidget()
        self.widgets.extend([screen, target])
        class SuppressNativePaint(QObject):
            def eventFilter(self, watched, event):
                return watched is target and event.type() == QEvent.Paint
        blocker = SuppressNativePaint()
        self.app.installEventFilter(blocker)
        try:
            screen.present()
            screen.finish_when_ready(target)
            target.show()
            QTest.qWait(100)
            self.assertTrue(target.isVisible())
            self.assertFalse(screen.isVisible(), "a covered editor must not wait for a paint notification")
        finally:
            self.app.removeEventFilter(blocker)

    def test_escape_removes_app_startup_cover_without_quitting_editor(self):
        screen = startup.StartupScreen(True)
        target = QWidget()
        self.widgets.extend([screen, target])
        screen.present()
        screen.finish_when_ready(target)
        with patch.object(QApplication, "quit") as quit_app:
            QTest.keyClick(screen, Qt.Key_Escape)
        self.assertFalse(screen.isVisible())
        quit_app.assert_not_called()
        target.show()
        self.app.processEvents()
        self.assertTrue(target.isVisible())

    def test_timeout_releases_startup_cover_even_without_ready_editor(self):
        screen = startup.StartupScreen(True)
        self.widgets.append(screen)
        screen.present()
        self.assertEqual(screen.recovery_timer.interval(), 30000)
        with patch.object(QApplication, "quit") as quit_app:
            screen.recovery_timer.start(1)
            QTest.qWait(30)
        self.assertFalse(screen.isVisible())
        quit_app.assert_not_called()

    def test_already_visible_editor_does_not_need_another_show_or_paint(self):
        target = QWidget()
        target.show()
        self.app.processEvents()
        screen = startup.StartupScreen(True)
        self.widgets.extend([screen, target])
        screen.present()
        screen.finish_when_ready(target)
        QTest.qWait(30)
        self.assertFalse(screen.isVisible())

    def test_pipe_cover_timeout_exits_only_cover_and_does_not_signal_owner(self):
        read_fd, write_fd = os.pipe()
        ready_read, ready_write = os.pipe()
        screen = startup.PipeCover(read_fd, ready_write, True, "起動中…")
        self.widgets.append(screen)
        try:
            screen.present()
            self.assertEqual(os.read(ready_read, 32), b"READY\n")
            with patch.object(QApplication, "quit") as quit_app, patch.object(startup, "finish_cover") as finish:
                screen.recovery_timer.start(1)
                QTest.qWait(30)
            quit_app.assert_called_once()
            finish.assert_not_called()
            self.assertFalse(screen.isVisible())
            self.assertFalse(screen.notifier.isEnabled())
        finally:
            screen.notifier.setEnabled(False)
            for fd in (read_fd, write_fd, ready_read):
                os.close(fd)

    def test_dismissed_screen_does_not_raise_editor_from_queued_callback(self):
        target = QWidget()
        screen = startup.StartupScreen(True)
        self.widgets.extend([screen, target])
        screen.present()
        screen.finish_when_ready(target)
        target.show()
        screen.dismiss()
        with patch.object(target, "raise_") as raise_editor:
            QTest.qWait(30)
        raise_editor.assert_not_called()

    def test_busy_update_has_only_status_for_every_editor_theme(self):
        for theme in ("dark", "black", "green"):
            dialog = RelaunchDialog(self.temp.name, self.temp.name, True, theme, True)
            self.widgets.append(dialog)
            dialog.showFullScreen()
            self.app.processEvents()
            self.assertEqual(dialog.grab().toImage().pixelColor(0, 0).name(), "#000000")
            self.assertEqual(dialog.heading.text(), "更新中…")
            for widget in (dialog.description, dialog.progress, dialog.log, dialog.hint,
                           dialog.close_button, dialog.restart_button):
                self.assertFalse(widget.isVisible())
            self.assertEqual(dialog.cursor().shape(), Qt.BlankCursor)

    def test_failure_displays_keyboard_actions_and_details_only_on_f2(self):
        dialog = RelaunchDialog(self.temp.name, self.temp.name, True, "dark", True)
        self.widgets.append(dialog)
        dialog.append_output("診断用の詳細")
        dialog.update_failed("通信できません。")
        self.assertTrue(dialog.description.isVisible())
        self.assertIn("Enter", dialog.hint.text())
        self.assertIn("Esc", dialog.hint.text())
        self.assertFalse(dialog.log.isVisible())
        QTest.keyClick(dialog, Qt.Key_F2)
        self.assertTrue(dialog.log.isVisible())
        self.assertIn("診断用", dialog.log.toPlainText())
        QTest.keyClick(dialog, Qt.Key_F2)
        self.assertFalse(dialog.log.isVisible())
        QTest.keyClick(dialog, Qt.Key_Escape)
        self.assertFalse(dialog.isVisible())

    def test_real_cover_acknowledges_paint_and_exits_on_pipe_eof(self):
        startup.start_cover(True, "再起動中…")
        fd = startup.cover_fd()
        pid = int(os.environ[startup.COVER_PID])
        self.assertIsNotNone(fd)
        self.assertFalse(os.get_inheritable(fd))
        child = next(p for p in startup._children if p.pid == pid)
        self.assertIsNone(child.poll())
        self.assertTrue(startup.set_cover_message("起動中…"))
        startup.finish_cover()
        self.assertEqual(child.wait(timeout=5), 0)
        self.assertNotIn(startup.COVER_FD, os.environ)

    def test_cover_survives_real_exec_until_new_editor_releases_it(self):
        phase_two = '''
import os
from PyQt5.QtWidgets import QApplication
from PyQt5.QtTest import QTest
from pomera import startup
app=QApplication([])
pid=int(os.environ[startup.COVER_PID])
os.kill(pid,0)
assert startup.set_cover_message('起動中…')
startup.finish_cover()
QTest.qWait(300)
try:
    os.kill(pid,0)
except ProcessLookupError:
    print('cover handed off and exited')
else:
    raise AssertionError('cover is still running')
'''
        phase_one = ("import os,sys\nfrom PyQt5.QtWidgets import QApplication\n"
                     "from pomera import startup\napp=QApplication([])\n"
                     "startup.start_cover(True,'再起動中…')\n"
                     "startup.exec_with_cover([sys.executable,'-c'," + repr(phase_two) + "])\n")
        result = subprocess.run([sys.executable, "-c", phase_one], capture_output=True,
                                text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("cover handed off and exited", result.stdout)

    def test_invalid_inherited_descriptor_is_ignored(self):
        with patch.dict(os.environ, {startup.COVER_FD: "invalid", startup.COVER_PID: "invalid"}):
            self.assertIsNone(startup.cover_fd())
            self.assertFalse(startup.set_cover_message("起動中…"))
            startup.finish_cover()

    def test_background_child_cannot_keep_cover_alive_and_failed_exec_resets_fd(self):
        startup.start_cover(False, "再起動中…")
        fd = startup.cover_fd()
        pid = int(os.environ[startup.COVER_PID])
        cover = next(p for p in startup._children if p.pid == pid)
        def fail_exec(*args):
            self.assertTrue(os.get_inheritable(fd))
            raise OSError("cannot replace process")
        with patch.object(startup.os, "execv", side_effect=fail_exec):
            with self.assertRaises(OSError):
                startup.exec_with_cover([sys.executable, "-c", "pass"])
        self.assertFalse(os.get_inheritable(fd))
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(10)"],
                                 close_fds=False)
        try:
            startup.finish_cover()
            self.assertEqual(cover.wait(timeout=3), 0)
            self.assertIsNone(child.poll())
        finally:
            child.terminate()
            child.wait(timeout=3)

    def test_boot_ready_signal_keeps_existing_ime_startup_and_releases_cover(self):
        original = Path(self.temp.name) / "xinitrc.sh"
        original.write_text("export QT_IM_MODULE=ibus\nexec sleep 5\n")
        screen = startup.BootCover(original, self.temp.name)
        self.widgets.append(screen)
        screen.present()
        screen.launch_desktop()
        self.assertIsNone(screen.desktop.poll())
        try:
            with patch.dict(os.environ, {startup.BOOT_FIFO: str(screen.fifo)}), \
                    patch.object(startup.os, "execv") as execute:
                startup.finish_cover()
                QTest.qWait(50)
                self.assertTrue(screen.finished)
                self.assertFalse(screen.isVisible())
                execute.assert_called_once()
                self.assertEqual(execute.call_args.args[1][-1], str(screen.desktop.pid))
        finally:
            screen.desktop.terminate()
            screen.desktop.wait(timeout=3)

    def test_boot_escape_and_exec_failure_keep_live_desktop_session(self):
        original = Path(self.temp.name) / "xinitrc.sh"
        original.write_text("exec sleep 5\n")
        screen = startup.BootCover(original, self.temp.name)
        self.widgets.append(screen)
        screen.present()
        screen.launch_desktop()
        try:
            with patch.object(startup.os, "execv", side_effect=OSError("exec unavailable")):
                QTest.keyClick(screen, Qt.Key_Escape)
            self.assertFalse(screen.isVisible())
            self.assertTrue(screen.finished)
            self.assertTrue(screen.poll.isActive())
            self.assertIsNone(screen.desktop.poll())
            screen.desktop.terminate()
            screen.desktop.wait(timeout=3)
            with patch.object(QApplication, "exit") as exit_app:
                screen.check_desktop()
            exit_app.assert_called_once_with(screen.desktop.returncode)
        finally:
            if screen.desktop.poll() is None:
                screen.desktop.terminate()
                screen.desktop.wait(timeout=3)

    def test_missing_desktop_returns_to_original_session_instead_of_blank_screen(self):
        screen = startup.BootCover(Path(self.temp.name) / "xinitrc.sh", self.temp.name)
        self.widgets.append(screen)
        with patch.object(startup.subprocess, "Popen", side_effect=OSError("cannot execute")):
            screen.launch_desktop()
        self.assertIn("Enter", screen.heading.text())
        with patch.object(QApplication, "exit") as exit_app:
            QTest.keyClick(screen, Qt.Key_Return)
        exit_app.assert_called_once_with(70)
        self.assertTrue(screen.finished)


if __name__ == "__main__":
    unittest.main()
