import os
import builtins
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from PyQt5.QtCore import QEvent, Qt
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication
from pomera.phone_ui import PhoneDialog
from pomera.wake_sharing import SharingDialog
from pomera import wake_upload as sharing
from tests.test_wake_upload import CONFIG

URL='https://pomera-diagnostics-minegishi.eternalsnow65.chatgpt.site/phone?address=192.168.1.2&port=34000&state='+'a'*32+'&fingerprint='+'b'*64


class PhoneDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])

    def fake(self, **kwargs):
        session=Mock(url=URL,address='192.168.1.2',addresses=['192.168.1.2'],error=None,expired=False)
        session.take_result.return_value=None
        for key,value in kwargs.items():setattr(session,key,value)
        return session

    def dispose(self, dialog):
        dialog.close();dialog.deleteLater();self.app.sendPostedEvents(None,QEvent.DeferredDelete)

    def test_primary_button_opens_phone_not_browser_and_manual_browser_remains_explicit(self):
        with tempfile.TemporaryDirectory() as root:
            dialog=SharingDialog(root=root)
            try:
                with patch('pomera.phone_ui.PhoneDialog') as phone, patch.object(dialog.browser,'open') as browser:
                    phone.return_value.connected=False
                    dialog.connect_button.click()
                    phone.assert_called_once_with(dialog,root=Path(root))
                    phone.return_value.exec_.assert_called_once()
                    browser.assert_not_called()
            finally:self.dispose(dialog)

    def test_missing_qr_module_does_not_escape_qt_clicked_slot(self):
        original_import=builtins.__import__
        def missing(name,*args,**kwargs):
            if name=='phone_ui':
                raise ModuleNotFoundError("No module named 'pomera._qrcodegen'")
            return original_import(name,*args,**kwargs)
        with tempfile.TemporaryDirectory() as root:
            sharing.save_connection(CONFIG,root)
            dialog=SharingDialog(root=root)
            try:
                dialog.show()
                with patch('builtins.__import__',side_effect=missing):
                    dialog.connect_button.click()
                self.assertTrue(dialog.isVisible())
                self.assertIn('必要なファイルが不足',dialog.connection_status.text())
                self.assertEqual(sharing.load_config(root),CONFIG)
            finally:self.dispose(dialog)

    def test_qr_fits_low_resolution_and_escape_closes_listener(self):
        session=self.fake()
        with tempfile.TemporaryDirectory() as root,patch('pomera.phone_ui.PhoneSession',return_value=session):
            dialog=PhoneDialog(root=root)
            try:
                dialog.show();dialog.poll();self.app.processEvents()
                self.assertIsNotNone(dialog.qr.code)
                count=dialog.qr.code.get_size()
                self.assertGreaterEqual(dialog.qr.width()//(count+8),3)
                self.assertLessEqual(dialog.width(),800)
                self.assertLessEqual(dialog.height(),480)
                self.assertTrue(dialog.rect().contains(dialog.retry.geometry().center()))
                QTest.keyClick(dialog,Qt.Key_Escape)
                session.close.assert_called_once()
                self.assertIsNone(dialog.qr.code)
                self.assertIsNone(sharing.load_config(root))
            finally:self.dispose(dialog)

    def test_received_config_is_saved_and_old_queue_worker_started_only_on_success(self):
        session=self.fake();session.take_result.return_value=CONFIG
        with tempfile.TemporaryDirectory() as root,patch('pomera.phone_ui.PhoneSession',return_value=session),patch('pomera.phone_ui.ensure_running') as start:
            dialog=PhoneDialog(root=root)
            try:
                dialog.poll()
                self.assertTrue(dialog.connected)
                self.assertEqual(sharing.load_config(root),CONFIG)
                start.assert_called_once()
                self.assertIn('接続しました',dialog.status.text())
                self.assertIsNone(dialog.session)
            finally:self.dispose(dialog)

    def test_expiry_error_and_save_failure_keep_existing_config(self):
        with tempfile.TemporaryDirectory() as root:
            sharing.save_connection(CONFIG,root)
            for error,expired,received in [('no_lan',False,False),(None,True,False),(None,False,True)]:
                session=self.fake(error=error,expired=expired)
                if received:session.take_result.return_value=CONFIG
                with patch('pomera.phone_ui.PhoneSession',return_value=session),patch('pomera.phone_ui.ensure_running') as start:
                    dialog=PhoneDialog(root=root)
                    try:
                        with patch('pomera.phone_ui.sharing.save_connection',side_effect=OSError):dialog.poll()
                        self.assertFalse(dialog.connected)
                        self.assertTrue(dialog.retry.isEnabled())
                        self.assertIsNone(dialog.qr.code)
                        self.assertEqual(sharing.load_config(root),CONFIG)
                        self.assertNotIn('接続しました',dialog.status.text())
                        start.assert_not_called()
                    finally:self.dispose(dialog)


if __name__=='__main__':unittest.main()
