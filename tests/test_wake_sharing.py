import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from PyQt5.QtCore import QEvent
from PyQt5.QtWidgets import QApplication
from pomera.wake_sharing import SharingDialog
from pomera import wake_upload as up
from tests.test_wake_upload import CONFIG, NAME, CONTENT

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

if __name__=='__main__':unittest.main()
