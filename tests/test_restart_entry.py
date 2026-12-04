"""The updater handoff must happen after the editor has released its locks."""
import argparse
import fcntl
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from pomera import __main__ as entry
    QT_AVAILABLE = True
except ImportError:
    QT_AVAILABLE = False


class ProcessReplaced(BaseException):
    """Stop the test where a successful exec would replace the process."""


@unittest.skipUnless(QT_AVAILABLE, "PyQt5 is required")
class RestartEntryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name).resolve()
        self.state = self.directory / "原稿と設定"
        self.args = argparse.Namespace(file=self.directory / "initial.json",
                                       state_dir=None, fullscreen=False)
        self.application = MagicMock()
        self.request = {"state_dir": str(self.state), "fullscreen": True,
                        "theme": "black", "update": True}

    def assert_editor_holds_guard(self):
        with (self.directory / ".app-update.lock").open("a+b") as stream:
            with self.assertRaises(BlockingIOError):
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_normal_exit_never_starts_a_helper(self):
        def run_window(args, app):
            self.assert_editor_holds_guard()
            return 0

        with patch.object(entry, "run_window", side_effect=run_window), \
                patch.object(entry.os, "execv") as execute:
            self.assertEqual(entry.run_application(self.args, self.application,
                                                  self.directory), 0)
        execute.assert_not_called()

    def test_helper_exec_happens_only_after_shared_guard_is_released(self):
        command = ["/venv/bin/python", "/app/pomera/relaunch.py", "--update"]

        def prepare_command(app_directory, **request):
            self.assert_editor_holds_guard()
            self.assertEqual(app_directory, self.directory)
            self.assertEqual(request, self.request)
            return command

        def replace_process(executable, arguments):
            self.assertEqual((executable, arguments), (command[0], command))
            # The same exclusive lock used by update.py can now be acquired.
            with (self.directory / ".app-update.lock").open("a+b") as stream:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(stream, fcntl.LOCK_UN)
            raise ProcessReplaced()

        with patch.object(entry, "run_window", return_value=self.request), \
                patch("pomera.relaunch.build_helper_command", side_effect=prepare_command), \
                patch.object(entry.os, "execv", side_effect=replace_process):
            with self.assertRaises(ProcessReplaced):
                entry.run_application(self.args, self.application, self.directory)

    def test_exec_failure_reopens_saved_workspace_without_original_file_override(self):
        seen = []

        def run_window(args, app):
            self.assert_editor_holds_guard()
            seen.append((args.file, args.state_dir, args.fullscreen))
            return self.request if len(seen) == 1 else 0

        with patch.object(entry, "run_window", side_effect=run_window), \
                patch("pomera.relaunch.build_helper_command", return_value=["python", "helper.py"]), \
                patch.object(entry.os, "execv", side_effect=OSError("interpreter unavailable")) as execute, \
                patch.object(entry.QMessageBox, "critical") as critical:
            self.assertEqual(entry.run_application(self.args, self.application,
                                                  self.directory), 0)
        self.assertEqual(seen, [(self.directory / "initial.json", None, False),
                                (None, self.state, True)])
        execute.assert_called_once()
        critical.assert_called_once()
        self.assertIn("interpreter unavailable", critical.call_args.args[2])

    def test_an_active_updater_prevents_editor_startup(self):
        with (self.directory / ".app-update.lock").open("a+b") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with patch.object(entry, "run_window") as run_window, \
                    patch.object(entry.os, "execv") as execute, \
                    patch.object(entry.QMessageBox, "warning") as warning:
                self.assertEqual(entry.run_application(self.args, self.application,
                                                      self.directory), 1)
            fcntl.flock(stream, fcntl.LOCK_UN)
        run_window.assert_not_called()
        execute.assert_not_called()
        warning.assert_called_once()

    def test_run_window_releases_workspace_and_deletes_old_filters_before_return(self):
        calls = []
        workspace = SimpleNamespace(active_index=0, sessions=[SimpleNamespace(store=object())],
                                    outlines=[object()], close=lambda: calls.append("unlock"))
        window = MagicMock()
        window.relaunch_request = self.request
        window.deleteLater.side_effect = lambda: calls.append("delete")
        self.application.sendPostedEvents.side_effect = lambda *args: calls.append("deferred-delete")
        self.application.exec_.return_value = 0
        with patch("pomera.session.WorkspaceSession.restore", return_value=workspace), \
                patch("pomera.startup.StartupScreen"), \
                patch("pomera.app.MainWindow", return_value=window):
            result = entry.run_window(self.args, self.application)
        self.assertEqual(result, self.request)
        self.assertEqual(calls, ["unlock", "delete", "deferred-delete"])

    def test_visible_startup_tool_cannot_block_real_event_loop_update_handoff(self):
        # A remaining Qt.Tool permits lastWindowClosed but prevents the event
        # loop from quitting. Exercise the real loop in a fresh process.
        script = r'''
import argparse
from types import SimpleNamespace
from unittest.mock import patch
from PyQt5.QtCore import QTimer
from PyQt5.QtWidgets import QApplication, QWidget
from pomera import __main__ as entry
from pomera.startup import StartupScreen
app = QApplication([])
seen = []
class StillCovered(StartupScreen):
    def finish_when_ready(self, window):
        pass
class Editor(QWidget):
    def __init__(self, *args, **kwargs):
        super().__init__()
        self.relaunch_request = {'state_dir': '.', 'fullscreen': False, 'theme': 'black', 'update': True}
        QTimer.singleShot(50, self.close)
workspace = SimpleNamespace(active_index=0, sessions=[SimpleNamespace(store=object())],
                            outlines=[object()], close=lambda: seen.append('unlock'))
def watchdog():
    seen.append('stuck')
    app.exit(7)
QTimer.singleShot(500, watchdog)
with patch('pomera.startup.StartupScreen', StillCovered), \
        patch('pomera.session.WorkspaceSession.restore', return_value=workspace), \
        patch('pomera.app.MainWindow', Editor):
    result = entry.run_window(argparse.Namespace(file=None, state_dir=None, fullscreen=False), app)
assert 'stuck' not in seen, seen
assert result['update'] is True and seen == ['unlock'], (result, seen)
print('update handoff returned after closing the editor')
'''
        result = subprocess.run([sys.executable, "-c", script], capture_output=True,
                                text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("update handoff returned", result.stdout)


if __name__ == "__main__":
    unittest.main()
