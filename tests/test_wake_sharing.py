import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
import json
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, Mock
from PyQt5.QtCore import QEvent
from PyQt5.QtWidgets import QApplication, QWidget
from pomera.wake_sharing import SharingDialog
from pomera import wake_upload as up
from tests.test_wake_upload import CONFIG, NAME, CONTENT
from tests import test_wake_connect
from pomera.wake_connect import ConnectionSession

class SharingDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.app=QApplication.instance() or QApplication([])

    def test_collection_status_is_separate_from_an_empty_upload_queue(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            up.save_connection(CONFIG, root)
            dialog = SharingDialog(root=root)
            try:
                for state, label in [('not_prepared', '未準備'),
                                     ('waiting_for_resume', '次の休止・復帰待ち'),
                                     ('import_failed', '取り込みに失敗'),
                                     ('results_imported', '2件を取り込み済み')]:
                    up.write_json(root / 'suspend-trace-status.json',
                                  dict(state=state, imported_results=2))
                    dialog.refresh()
                    self.assertIn('送信待ち：0件', dialog.status.text())
                    self.assertIn(label, dialog.status.text())
            finally:
                dialog.close(); dialog.deleteLater()
                self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    def test_import_pause_status_and_destination_without_gui_network(self):
        with tempfile.TemporaryDirectory() as root, patch('pomera.wake_sharing.ensure_running') as start:
            root=Path(root); source=root/'download.json'; source.write_text(json.dumps(CONFIG))
            dialog=SharingDialog(root=root)
            try:
                self.assertFalse(dialog.enabled.isEnabled())
                with patch('pomera.wake_sharing.QFileDialog.getOpenFileName',return_value=(str(source),'json')):
                    dialog.choose_file()
                start.assert_called_once_with()
                self.assertTrue(dialog.enabled.isChecked())
                self.assertIn(CONFIG['site_url'],dialog.destination.text())
                self.assertNotIn(CONFIG['site_token'],dialog.destination.text()+dialog.status.text())
                path=root/NAME;path.write_bytes(CONTENT);up.enqueue(path)
                dialog.refresh();self.assertIn('1件',dialog.status.text())
                dialog.enabled.setChecked(False)
                self.assertFalse(up.load_config(root)['enabled'])
                self.assertEqual(len(up.queued(root)),1)
                with patch.object(dialog.browser, 'open', return_value=True) as open_url:
                    dialog.open_receiver()
                    self.assertEqual(open_url.call_args.args[0],CONFIG['site_url'])
            finally:
                dialog.close();dialog.deleteLater();self.app.sendPostedEvents(None,QEvent.DeferredDelete)

    def test_bad_connection_keeps_previous_settings(self):
        with tempfile.TemporaryDirectory() as root:
            root=Path(root);up.write_json(root/'sharing.json',CONFIG)
            bad=root/'bad.json';bad.write_text('{')
            dialog=SharingDialog(root=root)
            try:
                with patch('pomera.wake_sharing.QFileDialog.getOpenFileName',return_value=(str(bad),'json')),patch('pomera.wake_sharing.QMessageBox.warning') as warning:
                    dialog.choose_file();warning.assert_called_once()
                self.assertEqual(up.load_config(root),CONFIG)
            finally:
                dialog.close();dialog.deleteLater();self.app.sendPostedEvents(None,QEvent.DeferredDelete)

    def test_browser_response_automatically_saves_and_starts_existing_queue(self):
        with tempfile.TemporaryDirectory() as root, patch('pomera.wake_sharing.ensure_running') as start:
            root = Path(root)
            (root/NAME).write_bytes(CONTENT)
            session = ConnectionSession(site_url=CONFIG['site_url'])
            dialog = SharingDialog(root=root)
            try:
                with patch('pomera.wake_sharing.ConnectionSession', return_value=session), \
                     patch.object(dialog.browser, 'open', return_value=True) as browser:
                    dialog.connect_browser()
                    browser.assert_called_once()
                    self.assertFalse(dialog.connect_button.isEnabled())
                    self.assertIsNone(up.load_config(root))
                    # Another click cannot replace the in-flight request.
                    dialog.connect_browser(); browser.assert_called_once()
                self.assertEqual(test_wake_connect.BrowserConnectionTests.post(self,session)[0],200)
                dialog.check_connection()
                self.assertEqual(up.load_config(root),CONFIG)
                start.assert_called_once_with()
                self.assertIn('接続しました',dialog.connection_status.text())
                self.assertTrue(dialog.enabled.isChecked())
                self.assertIsNone(dialog.connection)
                # The existing recorder recovers marked files after connection.
                from pomera.wake_diagnostics import Recorder
                recorder=Recorder(root,automatic=True); recorder.close()
                self.assertEqual(len(up.queued(root)),1)
            finally:
                session.close(); session.thread.join(2)
                dialog.close();dialog.deleteLater();self.app.sendPostedEvents(None,QEvent.DeferredDelete)

    def test_cancel_expiry_and_failed_browser_keep_original_connection(self):
        with tempfile.TemporaryDirectory() as root:
            root=Path(root); up.write_json(root/'sharing.json',CONFIG)
            dialog=SharingDialog(root=root)
            try:
                for launched in (False, True):
                    session=Mock(url='https://fixture.test/connect', expired=False)
                    session.take_result.return_value=None
                    with patch('pomera.wake_sharing.ConnectionSession', return_value=session), \
                         patch.object(dialog.browser, 'open', return_value=launched):
                        dialog.connect_browser()
                        if launched:
                            session.expired=True
                            dialog.check_connection()
                        self.assertIsNone(dialog.connection)
                        session.close.assert_called_once()
                        self.assertTrue(dialog.connect_button.isEnabled())
                        self.assertEqual(up.load_config(root),CONFIG)
                session=Mock(url='https://fixture.test/connect')
                with patch('pomera.wake_sharing.ConnectionSession',return_value=session), \
                     patch.object(dialog.browser, 'open', return_value=True):
                    dialog.connect_browser()
                    dialog.reject()
                    session.close.assert_called_once()
                    dialog.check_connection()
                    session.take_result.assert_not_called()
            finally:
                dialog.close();dialog.deleteLater();self.app.sendPostedEvents(None,QEvent.DeferredDelete)

    def test_save_failure_does_not_claim_success(self):
        with tempfile.TemporaryDirectory() as root, patch('pomera.wake_sharing.ensure_running') as start:
            dialog=SharingDialog(root=root)
            session=Mock(); session.take_result.return_value=CONFIG
            dialog.connection=session
            try:
                with patch('pomera.wake_sharing.sharing.save_connection',side_effect=OSError):
                    dialog.check_connection()
                self.assertIn('保存できません',dialog.connection_status.text())
                start.assert_not_called()
                self.assertIsNone(up.load_config(root))
            finally:
                dialog.close();dialog.deleteLater();self.app.sendPostedEvents(None,QEvent.DeferredDelete)

    def test_missing_browser_closes_listener_and_offers_explicit_setup(self):
        with tempfile.TemporaryDirectory() as root:
            parent = QWidget()
            parent.desktop_controller = Mock()
            parent._launch_linux_terminal = Mock(return_value=True)
            dialog = SharingDialog(parent, root=root)
            session = ConnectionSession(site_url=CONFIG['site_url'])
            try:
                with patch('pomera.wake_sharing.ConnectionSession', return_value=session), \
                     patch('pomera.browser_launch.installed_browsers', return_value=[]):
                    dialog.connect_browser()
                session.thread.join(2)
                self.assertFalse(session.thread.is_alive())
                self.assertIsNone(dialog.connection)
                self.assertFalse(dialog.connection_timer.isActive())
                self.assertTrue(dialog.connect_button.isEnabled())
                self.assertFalse(dialog.prepare_browser_button.isHidden())
                self.assertNotIn('接続待ち', dialog.connection_status.text())
                parent._launch_linux_terminal.assert_not_called()
                parent.desktop_controller.release.assert_called_once()
                parent.desktop_controller.set_active.assert_called_once_with(True)
                dialog.prepare_browser_button.click()
                args, directory = parent._launch_linux_terminal.call_args.args
                self.assertEqual(args, ['--disable-server', '--hold', '--execute',
                                        sys.executable, '-m', 'pomera.browser_setup'])
                self.assertTrue((Path(directory)/'pomera/browser_setup.py').is_file())
                self.assertIsNone(up.load_config(root))
            finally:
                session.close()
                dialog.close(); parent.deleteLater()
                self.app.sendPostedEvents(None,QEvent.DeferredDelete)

    def test_async_browser_failure_clears_wait_and_preserves_saved_connection(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root); up.write_json(root/'sharing.json', CONFIG)
            dialog = SharingDialog(root=root)
            session = Mock(url='https://fixture.test/connect')
            try:
                with patch('pomera.wake_sharing.ConnectionSession', return_value=session), \
                     patch.object(dialog.browser, 'open', return_value=True):
                    dialog.connect_browser()
                self.assertFalse(dialog.connect_button.isEnabled())
                dialog.browser.failed.emit('browser_failed')
                session.close.assert_called_once()
                self.assertIsNone(dialog.connection)
                self.assertFalse(dialog.connection_timer.isActive())
                self.assertTrue(dialog.connect_button.isEnabled())
                self.assertIn('起動できません', dialog.connection_status.text())
                self.assertEqual(up.load_config(root), CONFIG)
            finally:
                dialog.close();dialog.deleteLater();self.app.sendPostedEvents(None,QEvent.DeferredDelete)

    def test_failed_setup_terminal_does_not_claim_browser_is_ready(self):
        with tempfile.TemporaryDirectory() as root:
            parent = QWidget()
            parent._launch_linux_terminal = Mock(return_value=False)
            dialog = SharingDialog(parent, root=root)
            try:
                dialog.prepare_browser()
                self.assertIn('端末を開けません', dialog.connection_status.text())
                self.assertIsNone(up.load_config(root))
            finally:
                dialog.close();parent.deleteLater();self.app.sendPostedEvents(None,QEvent.DeferredDelete)

if __name__=='__main__':unittest.main()
