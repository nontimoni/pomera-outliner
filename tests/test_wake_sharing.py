import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, Mock
from PyQt5.QtCore import QEvent
from PyQt5.QtWidgets import QApplication
from pomera.wake_sharing import SharingDialog
from pomera import wake_upload as up
from tests.test_wake_upload import CONFIG, NAME, CONTENT
from tests import test_wake_connect
from pomera.wake_connect import ConnectionSession

class SharingDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.app=QApplication.instance() or QApplication([])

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
                with patch('pomera.wake_sharing.QDesktopServices.openUrl') as open_url:
                    dialog.open_receiver()
                    self.assertEqual(open_url.call_args.args[0].toString(),CONFIG['site_url'])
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
                     patch('pomera.wake_sharing.QDesktopServices.openUrl', return_value=True) as browser:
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
                         patch('pomera.wake_sharing.QDesktopServices.openUrl', return_value=launched):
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
                     patch('pomera.wake_sharing.QDesktopServices.openUrl',return_value=True):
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

if __name__=='__main__':unittest.main()
