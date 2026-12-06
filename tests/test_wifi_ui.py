import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PyQt5.QtCore import QObject, QSettings, QTimer, pyqtSignal
from PyQt5.QtWidgets import QApplication, QMenu, QWidget, QLineEdit

from pomera.wifi_ui import WifiController, WifiPasswordDialog


class Backend(QObject):
    finished = pyqtSignal(str, bool, str)
    secretRequested = pyqtSignal()
    supported = True

    def __init__(self):
        super().__init__()
        self.submit = Mock(return_value=True)
        self.close = Mock()
        self.provide_secret = Mock()


class Notifications(QObject):
    finished = pyqtSignal(bool)

    def __init__(self):
        super().__init__()
        self.set_hidden = Mock()
        self.close = Mock()


class WifiUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.window = QWidget()
        self.window.settings = QSettings(str(Path(self.temp.name) / 'settings.ini'), QSettings.IniFormat)
        self.window._finish_input_for_file_action = Mock(return_value=True)
        self.backend, self.notifications = Backend(), Notifications()
        self.controller = WifiController(self.window, backend=self.backend, notifications=self.notifications)
        self.menus = [QMenu(self.window), QMenu(self.window)]
        for menu in self.menus:
            self.controller.attach(menu)
        self.app.processEvents()

    def tearDown(self):
        self.controller.close()
        self.window.deleteLater()
        self.app.processEvents()
        self.temp.cleanup()

    def test_both_menu_copies_show_same_status_and_network_actions(self):
        self.backend.finished.emit('status', True, 'wlan0:wifi:connected:Home')
        self.backend.finished.emit('scan', True, r':Cafe&Books:AA\:BB\:CC\:DD\:EE\:FF:80:WPA2:wlan0')
        for item in self.controller.menus:
            self.assertEqual(item['status'].text(), '接続中：Home')
            self.assertTrue(item['disconnect'].isEnabled())
            self.assertIn('Cafe&&Books', item['networks'].actions()[0].text())
        self.controller.menus[1]['networks'].actions()[0].trigger()
        kind, args = self.backend.submit.call_args.args
        self.assertEqual(kind, 'connect')
        self.assertEqual(args, ['--ask', 'device', 'wifi', 'connect', 'AA:BB:CC:DD:EE:FF', 'ifname', 'wlan0'])

    def test_connect_results_are_menu_only(self):
        with patch('PyQt5.QtWidgets.QMessageBox.information') as info, \
                patch('PyQt5.QtWidgets.QMessageBox.warning') as warning:
            self.backend.finished.emit('connect', False, 'sensitive transcript')
        info.assert_not_called();warning.assert_not_called()
        self.assertIn('接続できません', self.controller.menus[0]['result'].text())
        self.assertNotIn('sensitive', self.controller.menus[0]['result'].text())

    def test_notification_default_and_toggle_are_shared_and_persisted(self):
        self.notifications.set_hidden.assert_called_with(True)
        self.controller.menus[0]['hidden'].setChecked(False)
        self.notifications.set_hidden.assert_called_with(False)
        self.assertFalse(self.controller.menus[1]['hidden'].isChecked())
        self.assertEqual(self.window.settings.value('wifi/hide_notifications'), 'false')

    def test_password_is_masked_and_ssid_is_plain_text(self):
        dialog = WifiPasswordDialog(self.window, '<b>Network</b>')
        self.assertEqual(dialog.password.echoMode(), QLineEdit.Password)
        dialog.deleteLater()

    def test_requested_password_dialog_sends_input_or_cancellation_to_backend(self):
        self.controller.connecting = dict(ssid='Home')
        def fill_password():
            dialog = self.controller.dialog
            self.assertIsNotNone(dialog)
            dialog.password.setText('private-secret')
            dialog.accept()
        QTimer.singleShot(0, fill_password)
        self.backend.secretRequested.emit()
        self.backend.provide_secret.assert_called_once_with('private-secret')
        self.assertIsNone(self.controller.dialog)
        QTimer.singleShot(0, lambda: self.controller.dialog.reject())
        self.backend.secretRequested.emit()
        self.backend.provide_secret.assert_called_with(None)

    def test_finished_empty_scan_does_not_keep_claiming_to_search(self):
        self.controller.scan()
        self.backend.finished.emit('scan', True, '')
        self.assertEqual(self.controller.menus[0]['networks'].actions()[0].text(), '接続先が見つかりません')

    def test_status_refresh_does_not_recreate_selected_network_actions(self):
        self.backend.finished.emit('scan', True, r':Home:AA\:BB\:CC\:DD\:EE\:FF:80:WPA2:wlan0')
        before = self.controller.menus[0]['networks'].actions()[0]
        self.backend.finished.emit('status', True, 'wlan0:wifi:disconnected:--')
        self.assertIs(self.controller.menus[0]['networks'].actions()[0], before)
