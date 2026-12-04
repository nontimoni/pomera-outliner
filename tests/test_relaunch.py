"""Exercise the detached updater handoff without networking or restarting the host."""
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt5.QtCore import QByteArray, QProcess, Qt
    from PyQt5.QtTest import QTest
    from PyQt5.QtWidgets import QApplication
    from pomera.relaunch import (
        LOG_LIMIT, RelaunchDialog, build_app_command, build_helper_command,
    )
    QT_AVAILABLE = True
except ImportError:
    QT_AVAILABLE = False


@unittest.skipUnless(QT_AVAILABLE, "PyQt5 is required")
class RelaunchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="pomera restart test ")
        self.directory = Path(self.temp.name).resolve()
        self.app_dir = self.directory / "application with spaces"
        self.app_dir.mkdir()
        self.state_dir = self.directory / "原稿 with spaces"
        self.state_dir.mkdir()
        self.dialogs = []
        # Even an accidental execution route in a failing test cannot replace
        # the test runner or change the developer's working directory.
        self.execv = patch("pomera.relaunch.os.execv", side_effect=OSError("test execution blocked")).start()
        self.chdir = patch("pomera.relaunch.os.chdir").start()
        self.cover = patch("pomera.relaunch.start_cover").start()
        patch("pomera.relaunch.finish_cover").start()
        patch("pomera.relaunch.set_cover_message").start()
        self.addCleanup(patch.stopall)

    def tearDown(self):
        for dialog in self.dialogs:
            if dialog.process.state() != QProcess.NotRunning:
                self.assertTrue(dialog.process.waitForFinished(3000), "Synthetic updater did not finish")
            dialog.busy = False
            dialog.close()
            dialog.deleteLater()
        self.app.processEvents()
        self.temp.cleanup()

    def dialog(self, update=True, fullscreen=True):
        dialog = RelaunchDialog(self.app_dir, self.state_dir, fullscreen, "black", update)
        self.dialogs.append(dialog)
        dialog.show()
        self.app.processEvents()
        return dialog

    def fake_updater(self, exit_code=0):
        # The actual QProcess argument boundaries, UTF-8 output and failure
        # status are tested using a stdlib script in an isolated directory.
        (self.app_dir / "update.py").write_text(
            "import json, pathlib, sys\n"
            "pathlib.Path('received.json').write_text(json.dumps(sys.argv[1:]))\n"
            "print('更新を確認しました。', flush=True)\n"
            + ("print('ネットワークに接続できません', file=sys.stderr, flush=True)\n" if exit_code else "")
            + "raise SystemExit(" + str(exit_code) + ")\n", encoding="utf-8")

    def wait_until_finished(self, dialog):
        deadline = time.monotonic() + 4
        while not dialog.update_finished and time.monotonic() < deadline:
            QTest.qWait(20)
        self.assertTrue(dialog.update_finished)

    def test_commands_keep_venv_interpreter_workspace_and_fullscreen_without_old_file(self):
        python = "/opt/my app/.venv/bin/python"
        expected = [python, "-m", "pomera", "--state-dir", str(self.state_dir), "--fullscreen"]
        self.assertEqual(build_app_command(self.app_dir, self.state_dir, True, python), expected)
        helper = build_helper_command(self.app_dir, self.state_dir, True, "green", True, python)
        self.assertEqual(helper, [python, str(self.app_dir / "pomera/relaunch.py"),
                                 "--app-dir", str(self.app_dir), "--state-dir", str(self.state_dir),
                                 "--theme", "green", "--fullscreen", "--update"])
        self.assertNotIn("-m", helper)
        self.assertNotIn("--file", expected)
        self.assertNotIn("--fullscreen", build_app_command(self.app_dir, self.state_dir))
        self.assertNotIn("--update", build_helper_command(self.app_dir, self.state_dir))

    def test_direct_restart_uses_current_python_without_starting_updater(self):
        dialog = self.dialog(update=False)
        with patch.object(dialog.process, "start") as start:
            dialog.start()
            dialog.start()
        start.assert_not_called()
        self.chdir.assert_called_once_with(self.app_dir)
        self.execv.assert_called_once_with(sys.executable,
            [sys.executable, "-m", "pomera", "--state-dir", str(self.state_dir), "--fullscreen"])
        self.assertFalse(dialog.busy)
        self.assertEqual(dialog.restart_button.text(), "再試行")
        self.assertIn("test execution blocked", dialog.log_text)
        self.assertIn(str(self.state_dir), dialog.log_text)

    def test_ime_helper_completes_before_editor_relaunch(self):
        directory = self.app_dir / "pomera"
        directory.mkdir()
        (directory / "ime_theme.py").write_text(
            "import sys\nassert sys.argv[1:] == ['--restart']\nprint('日本語入力を再起動しました。')\n")
        dialog = RelaunchDialog(self.app_dir, self.state_dir, True, "black", refresh_ime=True)
        self.dialogs.append(dialog)
        with patch.object(dialog, "restart_app") as restart:
            dialog.start()
            self.wait_until_finished(dialog)
        restart.assert_called_once_with()
        self.assertIn("日本語入力を再起動", dialog.log_text)
        helper = build_helper_command(self.app_dir, self.state_dir, refresh_ime=True)
        self.assertIn("--refresh-ime", helper)
        self.assertNotIn("--update", helper)

    def test_ime_failure_keeps_error_visible_without_false_success(self):
        directory = self.app_dir / "pomera"
        directory.mkdir()
        (directory / "ime_theme.py").write_text("print('IBusが見つかりません。')\nraise SystemExit(1)\n")
        dialog = RelaunchDialog(self.app_dir, self.state_dir, refresh_ime=True)
        self.dialogs.append(dialog)
        dialog.show()
        dialog.start()
        self.wait_until_finished(dialog)
        self.execv.assert_not_called()
        self.assertIn("反映できません", dialog.heading.text())
        self.assertIn("IBusが見つかりません", dialog.log_text)
        self.assertTrue(dialog.restart_button.isVisible())

    def test_successful_real_process_updates_then_restarts_once(self):
        self.fake_updater()
        dialog = self.dialog()
        with patch.object(dialog, "restart_app") as restart:
            dialog.start()
            self.wait_until_finished(dialog)
            dialog.process_finished(0, QProcess.NormalExit)
        restart.assert_called_once_with()
        self.assertIn("更新を確認しました。", dialog.log_text)
        received = json.loads((self.app_dir / "received.json").read_text())
        self.assertEqual(received, ["--app-dir", str(self.app_dir), "--state-dir", str(self.state_dir)])
        self.execv.assert_not_called()

    def test_update_failure_preserves_details_and_requires_return_to_app(self):
        self.fake_updater(exit_code=1)
        dialog = self.dialog()
        dialog.start()
        self.wait_until_finished(dialog)
        self.execv.assert_not_called()
        self.assertFalse(dialog.busy)
        self.assertTrue(dialog.restart_button.isVisible())
        self.assertTrue(dialog.close_button.isVisible())
        self.assertIn("ネットワークに接続できません", dialog.log_text)
        self.assertEqual(dialog.heading.text(), "更新できませんでした")
        # Enter resumes the same workspace; it does not silently retry updating.
        QTest.keyClick(dialog.restart_button, Qt.Key_Return)
        self.assertEqual(self.execv.call_count, 1)
        self.assertIn(str(self.state_dir), self.execv.call_args.args[1])
        self.assertNotIn("--update", self.execv.call_args.args[1])

    def test_missing_updater_can_return_to_app_without_starting_process(self):
        dialog = self.dialog()
        with patch.object(dialog.process, "start") as start:
            dialog.start()
        start.assert_not_called()
        self.assertFalse(dialog.busy)
        self.assertTrue(dialog.update_finished)
        self.assertIn("見つかりません", dialog.description.text())
        self.execv.assert_not_called()

    def test_failed_to_start_process_shows_recovery_actions(self):
        self.fake_updater()
        dialog = self.dialog()
        with patch.object(dialog.process, "start"):
            dialog.start()
            dialog.process_error(QProcess.FailedToStart)
        self.assertFalse(dialog.busy)
        self.assertTrue(dialog.update_finished)
        self.assertIn("起動できません", dialog.description.text())
        self.assertTrue(dialog.restart_button.isVisible())
        self.execv.assert_not_called()

    def test_close_escape_and_restart_cannot_interrupt_active_update(self):
        dialog = self.dialog()
        QTest.keyClick(dialog, Qt.Key_Escape)
        self.assertTrue(dialog.isVisible())
        self.assertFalse(dialog.close())
        self.assertTrue(dialog.isVisible())
        dialog.restart_app()
        self.execv.assert_not_called()
        self.assertTrue(dialog.busy)

    def test_busy_update_shows_live_phase_and_f2_details_without_interrupting(self):
        (self.app_dir / "update.py").write_text(
            "import pathlib,time\n"
            "print('更新ファイルをダウンロードしています…', flush=True)\n"
            "deadline=time.monotonic()+2\n"
            "while not pathlib.Path('release').exists() and time.monotonic()<deadline: time.sleep(.01)\n")
        dialog = self.dialog()
        with patch.object(dialog, "restart_app") as restart:
            dialog.start()
            deadline = time.monotonic() + 1
            while "ダウンロード" not in dialog.log_text and time.monotonic() < deadline:
                QTest.qWait(10)
            self.assertEqual(dialog.heading.text(), "ダウンロード中…")
            self.assertTrue(dialog.busy)
            self.assertEqual(dialog.process.state(), QProcess.Running)
            QTest.keyClick(dialog, Qt.Key_F2)
            self.assertTrue(dialog.log.isVisible())
            self.assertIn("ダウンロード", dialog.log.toPlainText())
            dialog.show_busy_hint()
            self.assertIn("F2", dialog.hint.text())
            self.assertNotIn("Esc", dialog.hint.text())
            QTest.keyClick(dialog, Qt.Key_Escape)
            self.assertTrue(dialog.isVisible())
            self.assertEqual(dialog.process.state(), QProcess.Running)
            (self.app_dir / "release").touch()
            self.wait_until_finished(dialog)
        restart.assert_called_once_with()

    def test_update_dialog_releases_old_cover_before_starting_child(self):
        self.fake_updater()
        dialog = self.dialog()
        steps = []
        with patch.object(dialog, "grab", side_effect=lambda: steps.append("ready")), \
                patch("pomera.relaunch.finish_cover", side_effect=lambda: steps.append("uncover")), \
                patch.object(dialog.process, "start", side_effect=lambda *args: steps.append("updater")):
            dialog.start()
        self.assertEqual(steps, ["ready", "uncover", "updater"])

    def test_failed_update_restores_recovery_hint_after_slow_status(self):
        dialog = self.dialog()
        dialog.show_busy_hint()
        self.assertNotIn("Esc", dialog.hint.text())
        dialog.update_failed("ネットワークに接続できません")
        self.assertIn("Esc", dialog.hint.text())
        self.assertIn("Enter", dialog.hint.text())
        self.assertFalse(dialog.slow_timer.isActive())

    def test_output_bounds_and_incremental_utf8_preserve_troubleshooting_tail(self):
        dialog = self.dialog()
        encoded = "日本語".encode("utf-8")
        with patch.object(dialog.process, "readAllStandardOutput",
                          side_effect=[QByteArray(encoded[:2]), QByteArray(encoded[2:])]):
            dialog.read_output()
            dialog.read_output()
        self.assertEqual(dialog.log_text, "日本語")
        dialog.append_output("A" * (LOG_LIMIT + 100) + "最後のエラー")
        self.assertEqual(len(dialog.log_text), LOG_LIMIT)
        self.assertTrue(dialog.log_text.endswith("最後のエラー"))
        self.assertEqual(dialog.log.toPlainText(), dialog.log_text)

    def test_restart_failure_stays_visible_and_only_retries_on_request(self):
        self.fake_updater()
        dialog = self.dialog()
        dialog.start()
        self.wait_until_finished(dialog)
        self.assertEqual(self.execv.call_count, 1)
        QTest.qWait(50)
        self.assertEqual(self.execv.call_count, 1)
        self.assertTrue(dialog.isVisible())
        self.assertFalse(dialog.busy)
        self.assertIn("再起動できません", dialog.heading.text())
        self.assertIn("更新を確認しました。", dialog.log_text)
        self.assertIn("test execution blocked", dialog.log_text)
        QTest.keyClick(dialog.restart_button, Qt.Key_Return)
        self.assertEqual(self.execv.call_count, 2)
        self.assertTrue(dialog.close())


if __name__ == "__main__":
    unittest.main()
