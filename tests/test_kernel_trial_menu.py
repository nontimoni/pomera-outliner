"""Software-only confirmation and backup tests. A real terminal is never launched."""
from contextlib import ExitStack
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5.QtWidgets import QAction, QApplication, QMessageBox
from pomera import app, kernel_trial as trial, suspend_trace, wake_service, wake_upload
from pomera.model import Outline
from pomera.storage import AtomicStore


class BootMenuTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        ctx = ExitStack()
        self.addCleanup(ctx.close)
        parent = Path(ctx.enter_context(tempfile.TemporaryDirectory()))
        self.root = parent / 'logs'
        self.root.mkdir()
        ctx.enter_context(patch.object(wake_service, 'log_directory', return_value=self.root))
        ctx.enter_context(patch.object(wake_service, 'supported', return_value=True))
        ctx.enter_context(patch.object(wake_service, 'ensure_running', return_value=True))
        ctx.enter_context(patch.object(suspend_trace, 'current_session', return_value='enabled'))
        ctx.enter_context(patch.object(wake_upload, 'load_config', return_value={'enabled': True}))
        ctx.enter_context(patch('platform.release', return_value=trial.loader.NORMAL))
        ctx.enter_context(patch.object(trial, 'BACKUPS', parent/'copies'))
        self.question = ctx.enter_context(patch.object(QMessageBox,'question',return_value=QMessageBox.Yes))
        self.warning = ctx.enter_context(patch.object(QMessageBox,'warning'))
        doc = Outline()
        store = AtomicStore(parent/'original.json')
        store.save(doc)
        self.w = app.MainWindow(doc,store)
        self.action = next(a for a in self.w.findChildren(QAction) if a.text() == '試験カーネルで一度だけ起動…')
        ctx.enter_context(patch.object(app.shutil,'which',return_value='dummy-terminal'))
        self.launch = ctx.enter_context(patch.object(app,'QProcess'))
        self.proc = self.launch.return_value
        self.proc.waitForStarted.return_value = True
        self.addCleanup(self.w.deleteLater)
        self.addCleanup(self.w.close)

    def test_default_cancel_and_no_side_effects(self):
        self.question.return_value = QMessageBox.Cancel
        self.action.trigger()
        self.assertEqual(self.question.call_args.args[-1], QMessageBox.Cancel)
        self.assertFalse(trial.BACKUPS.exists())
        self.launch.assert_not_called()

    def test_running_trial_offers_recheck_without_any_boot_request(self):
        doc = Outline()
        store = AtomicStore(self.root/'trial.json')
        store.save(doc)
        with patch('platform.release',return_value=trial.loader.RELEASE):
            window = app.MainWindow(doc,store)
            self.addCleanup(window.deleteLater)
            self.addCleanup(window.close)
            actions = {a.text():a for a in window.findChildren(QAction)}
            self.assertFalse(actions['試験カーネルで起動中（次回は通常起動）'].isEnabled())
            self.assertNotIn('試験カーネルで一度だけ起動…',actions)
            with patch.object(window,'_launch_linux_terminal',return_value=True) as launch:
                actions['試験カーネルの集計を再点検…'].trigger()
                self.assertEqual(launch.call_args.args[0][-3:],['-m','pomera.suspend_trace','--setup'])
            self.assertFalse((self.root/'trial-request.json').exists())

    def test_unsaved_input_or_backup_failure_cannot_request_boot(self):
        with patch.object(self.w,'_prepare_for_sleep',return_value=False):
            self.action.trigger()
        with patch.object(trial,'backup',side_effect=OSError()):
            self.action.trigger()
        self.assertFalse((self.root/'trial-request.json').exists())
        self.launch.assert_not_called()

    def test_process_has_one_use_ticket_and_no_password_or_document(self):
        self.action.trigger()
        self.assertTrue(self.proc.start.called)
        self.assertFalse(self.w.isEnabled())
        command, args = self.proc.start.call_args.args
        self.assertEqual(command,'dummy-terminal')
        self.assertEqual(args[-3:-1],['-m','pomera.kernel_trial'])
        self.assertTrue(suspend_trace.SESSION.fullmatch(args[-1]))
        self.assertNotIn('original.json',str(args))
        self.assertTrue((self.root/'trial-request.json').exists())
        self.assertEqual(len(list(trial.BACKUPS.glob('*/*.json'))),1)
        self.assertFalse(self.w.start_kernel_trial())
        self.proc.finished.connect.call_args.args[0]()
        self.assertTrue(self.w.isEnabled())
        self.assertFalse((self.root/'trial-request.json').exists())

    def test_recover_when_terminal_not_started(self):
        self.proc.waitForStarted.return_value = False
        self.action.trigger()
        self.warning.assert_called_once()
        self.assertTrue(self.w.isEnabled())
        self.assertFalse((self.root/'trial-request.json').exists())

    def test_unconfigured_sharing_blocks_launch(self):
        with patch.object(wake_upload,'load_config',return_value=None):
            self.action.trigger()
        self.warning.assert_called_once()
        self.question.assert_not_called()
        self.launch.assert_not_called()
