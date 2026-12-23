"""Exercise the installed payload, not imports from the developer checkout."""
import os
from pathlib import Path, PurePosixPath
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import update
from tests.test_update import archive_bytes, application_files, COMMIT


def legacy_installable(path):
    """0.7.69 and earlier select only direct pomera/*.py children."""
    parts=PurePosixPath(path).parts
    return (path in update.ROOT_FILES or
            len(parts)==2 and parts[0]=='pomera' and parts[1].endswith('.py') or
            len(parts)==2 and parts[0]=='linux' and
            (parts[1].endswith('.md') or parts[1].endswith('.desktop.example')))


class InstalledPhoneTests(unittest.TestCase):
    def test_old_updater_payload_can_open_qr_without_checkout_or_vendor_directory(self):
        source=Path(__file__).resolve().parent.parent
        files={name:(source/name).read_bytes() for name in update.ROOT_FILES if (source/name).is_file()}
        for path in (source/'pomera').rglob('*.py'):
            files[str(path.relative_to(source))]=path.read_bytes()
        with patch.object(update,'_installable',side_effect=legacy_installable):
            selected=update.validate_archive(archive_bytes(files),COMMIT)
        self.assertIn('pomera/_qrcodegen.py',selected)
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);app_dir=root/'application';(app_dir/'pomera').mkdir(parents=True)
            (app_dir/'pomera/app.py').write_text('# existing installation\n')
            data=root/'manuscripts';data.mkdir()
            manuscript=data/'novel.json';manuscript.write_bytes(b'original manuscript')
            update.apply_update(app_dir,selected,COMMIT)
            self.assertFalse((app_dir/'pomera/vendor').exists())
            # Isolated Python cannot accidentally find modules in this checkout.
            script=r'''
import sys
sys.path.insert(0,sys.argv[1])
from pathlib import Path
from unittest.mock import Mock,patch
from PyQt5.QtWidgets import QApplication
from PyQt5.QtCore import QTimer
from PyQt5.QtTest import QTest
from PyQt5.QtCore import Qt
from pomera.phone_ui import PhoneDialog
from pomera.wake_sharing import SharingDialog
from pomera import _qrcodegen
assert str(Path(_qrcodegen.__file__).resolve()).startswith(sys.argv[1])
app=QApplication([])
session=Mock(url='https://fixture.example.test/phone?address=192.168.1.2&port=34000&state='+'a'*32+'&fingerprint='+'b'*64,
 address='192.168.1.2',addresses=['192.168.1.2'],error=None,expired=False)
session.take_result.return_value=None
dialog=SharingDialog(root=Path(sys.argv[2])/'diagnostics')
dialog.show()
observations=[]
def inspect():
    modal=app.activeModalWidget()
    try:
        assert isinstance(modal,PhoneDialog)
        modal.poll()
        assert modal.qr.code.get_size()>0
        observations.append('QR visible')
    finally:
        if modal: QTest.keyClick(modal,Qt.Key_Escape)
QTimer.singleShot(50,inspect)
with patch('pomera.phone_ui.PhoneSession',return_value=session),patch.object(dialog.browser,'open') as browser:
    dialog.connect_button.click()
    browser.assert_not_called()
assert observations==['QR visible']
session.close.assert_called_once()
assert dialog.isVisible()
dialog.close()
print('Installed QR dialog opened and closed; editor process survived')
'''
            result=subprocess.run([sys.executable,'-I','-c',script,str(app_dir),str(data)],
                cwd=root,env=dict(os.environ,QT_QPA_PLATFORM='offscreen'),
                capture_output=True,text=True,timeout=15)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)
            self.assertIn('Installed QR dialog',result.stdout)
            self.assertEqual(manuscript.read_bytes(),b'original manuscript')

    def test_incomplete_qr_release_is_rejected_before_any_replacement(self):
        for name in ('pomera/_qrcodegen.py','pomera/qr_widget.py','pomera/sync_pairing.py','pomera/phone_ui.py',
                     'pomera/phone_connect.py','pomera/phone_crypto.py'):
            files=application_files();files.pop(name)
            with self.subTest(name=name),self.assertRaises(update.UpdateError):
                update.validate_archive(archive_bytes(files),COMMIT)


if __name__=='__main__':unittest.main()
