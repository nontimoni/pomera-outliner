"""Exercise actual keyboard navigation and a background transport with synthetic device IDs."""
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import get_ident
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5.QtCore import Qt, QTimer
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QLabel, QPushButton

from pomera.app import MainWindow
from pomera.model import Outline
from pomera.storage import AtomicStore
from pomera.sync_pairing import SyncPairingDialog
from pomera.qr_widget import QrCode
from pomera.sync_transport import TransportError
from tests.test_sync_transport import OWN_ID, PEER_ID, example_id

PHONE = {"device_id": PEER_ID, "name": "スマホ", "address": "192.168.1.2:1234"}
OTHER = {"device_id": example_id("D"), "name": "スマホ", "address": "192.168.1.3:1234"}


class PairingDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        store = AtomicStore(Path(temp.name) / "demo.json")
        store.save(Outline())
        self.window = MainWindow(store.load(), store)
        self.window.show()
        self.ctl = self.window.sync_controller
        self.transport = self.ctl.transport = Mock()
        self.state = dict(running=True, device_id=OWN_ID, paired_peers=[], pending_devices=[],
                          pending_error="", gui_address="private-local-endpoint")
        self.transport.status.side_effect = lambda: self.state.copy()
        self.transport.start.side_effect = self.transport.status
        self.transport.accept_pending.return_value = self.state.copy()
        self.ctl.show_dialog()
        self.main = self.ctl.dialog
        self.app.processEvents()

    def tearDown(self):
        if self.app.activeModalWidget() is not None:
            self.app.activeModalWidget().reject()
        self.wait_for_network()
        self.ctl.enabled = False
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def wait_for_network(self):
        for _ in range(200):
            QTest.qWait(5)
            if self.ctl._network_task is None:
                return
        self.fail("network task did not finish")

    def open_qr(self, *peers):
        self.state["pending_devices"] = list(peers)
        self.main.enable_button.click()
        self.wait_for_network()
        self.assertTrue(self.main.phone_button.isEnabled())
        self.main.phone_button.click()
        self.wait_for_network()
        dialog = self.app.activeModalWidget()
        self.assertIsInstance(dialog, SyncPairingDialog)
        return dialog

    def report(self, **changes):
        self.state.update(changes)
        self.ctl.network = self.state.copy()
        self.ctl.changed.emit()
        self.app.processEvents()

    def test_only_local_device_id_is_encoded_and_qr_polling_is_scoped(self):
        self.assertFalse(self.main.phone_button.isEnabled())
        self.main.phone_button.click()
        self.transport.start.assert_not_called()
        with patch("pomera.qr_widget.QrCode.encode_text", wraps=QrCode.encode_text) as encode:
            dialog = self.open_qr()
            self.assertEqual(encode.call_count, 1)
            self.assertEqual(encode.call_args.args[0], OWN_ID)
            self.assertTrue(dialog.timer.isActive())
            self.assertFalse(dialog.review_button.isEnabled())
            self.assertLessEqual(dialog.width(), 800)
            self.assertLessEqual(dialog.height(), 480)
            self.assertGreaterEqual(dialog.qr.width() // (dialog.qr.code.get_size() + 8), 4)
            self.state["pending_devices"] = [PHONE]
            dialog.timer.timeout.emit()
            self.wait_for_network()
            self.assertTrue(dialog.review_button.isEnabled())
            self.assertEqual(encode.call_count, 1)
            QTest.keyClick(dialog, Qt.Key_Escape)
            self.assertFalse(dialog.timer.isActive())
            self.assertTrue(self.main.isVisible())
            self.assertTrue(self.ctl.enabled)
        self.transport.accept_pending.assert_not_called()
        self.transport.pair.assert_not_called()

    def test_enter_on_confirmation_cancels_and_explicit_approval_stays_on_selected_id(self):
        dialog = self.open_qr(PHONE)
        self.report(pending_devices=[OTHER, PHONE])
        self.assertEqual(dialog.requests.currentRow(), 1)
        seen = []

        def inspect():
            modal = self.app.activeModalWidget()
            if modal is None or modal is dialog:
                return
            seen.append([label.text() for label in modal.findChildren(QLabel)])
            QTest.keyClick(modal, Qt.Key_Return)

        QTimer.singleShot(20, inspect)
        QTest.keyClick(dialog.requests, Qt.Key_Return)
        self.assertEqual(len(seen), 1)
        self.wait_for_network()
        self.assertIn(PEER_ID[:31] + "\n" + PEER_ID[32:], seen[0])
        self.assertTrue(dialog.timer.isActive())
        self.transport.accept_pending.assert_not_called()

        threads = []
        def accept(peer_id):
            threads.append(get_ident())
            return {**self.state, "pending_devices": [OTHER], "paired_peers": [PHONE]}
        self.transport.accept_pending.side_effect = accept

        def approve():
            modal = self.app.activeModalWidget()
            if modal is None or modal is dialog:
                return
            for button in modal.findChildren(QPushButton):
                if "登録して共有" in button.text():
                    button.click()
                    return
            modal.reject()

        QTimer.singleShot(20, approve)
        dialog.review_button.setFocus()
        QTest.keyClick(dialog.review_button, Qt.Key_Return)
        self.wait_for_network()
        self.transport.accept_pending.assert_called_once_with(PEER_ID)
        self.assertEqual(len(threads), 1)
        self.assertNotEqual(threads[0], get_ident())
        self.assertIn("登録しました", dialog.status.text())
        self.assertIn("Pomera Outliner", dialog.status.text())
        self.assertFalse(dialog.timer.isActive())
        self.assertFalse(dialog.qr.isVisible())
        self.transport.pair.assert_not_called()

    def test_request_removed_during_confirmation_cannot_switch_to_another_id(self):
        dialog = self.open_qr(PHONE)
        def confirm(peer):
            self.assertEqual(peer["device_id"], PEER_ID)
            self.report(pending_devices=[OTHER])
            return True
        with patch.object(dialog, "_confirm", side_effect=confirm):
            dialog.review()
        self.transport.accept_pending.assert_not_called()
        self.transport.pair.assert_not_called()
        self.assertIn("確認できません", dialog.status.text())

    def test_withdrawal_at_recheck_does_not_stop_existing_sync_or_claim_success(self):
        dialog = self.open_qr(PHONE)
        self.state["pending_devices"] = []
        self.transport.accept_pending.side_effect = TransportError("申請は取り消されました")
        with patch.object(dialog, "_confirm", return_value=True):
            dialog.review()
        self.wait_for_network()
        self.assertIn("取り消されました", dialog.status.text())
        self.assertTrue(self.ctl.network["running"])
        self.assertTrue(dialog.timer.isActive())
        self.assertFalse(dialog.review_button.isEnabled())
        self.transport.pair.assert_not_called()

    def test_unavailable_endpoint_and_service_stop_keep_manual_pairing_separate(self):
        dialog = self.open_qr()
        self.report(pending_error="手入力で登録してください")
        self.assertIn("手入力", dialog.status.text())
        self.assertFalse(dialog.review_button.isEnabled())
        self.report(running=False)
        self.assertFalse(dialog.timer.isActive())
        self.assertFalse(dialog.qr.isVisible())
        dialog.reject()
        self.report(running=True)
        self.assertTrue(self.ctl.pair(PEER_ID))
        self.wait_for_network()
        self.transport.pair.assert_called_once_with(PEER_ID, "もう一方の端末")
        self.transport.accept_pending.assert_not_called()

    def test_local_identity_change_closes_qr_and_missing_module_falls_back_to_manual(self):
        dialog = self.open_qr(PHONE)
        self.report(device_id=OTHER["device_id"])
        self.assertFalse(dialog.timer.isActive())
        self.assertFalse(dialog.qr.isVisible())
        self.transport.accept_pending.assert_not_called()
        dialog.reject()
        with patch("pomera.sync_pairing.SyncPairingDialog", side_effect=ImportError):
            self.main.phone_button.click()
        self.assertIn("IDを入力", self.ctl.message)
        self.assertTrue(self.main.peer_id.isEnabled())


if __name__ == "__main__":
    unittest.main()
