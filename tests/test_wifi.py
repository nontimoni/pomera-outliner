import unittest
from unittest.mock import patch

from PyQt5.QtCore import QObject, QProcess, pyqtSignal
from PyQt5.QtWidgets import QApplication

from pomera.wifi import WifiBackend, WifiNotifications, network_rows, split_fields, wifi_status


class FakeProcess(QObject):
    finished = pyqtSignal(int, int)
    errorOccurred = pyqtSignal(int)
    readyReadStandardOutput = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.buffer = b''
        self.arguments = None
        self.written = []
        self.running = False
        self.input_closed = False

    def setProcessEnvironment(self, environment):
        self.environment = environment

    def setProcessChannelMode(self, mode):
        pass

    def start(self, executable, arguments):
        self.arguments = arguments
        self.executable = executable
        self.running = True

    def state(self):
        return QProcess.Running if self.running else QProcess.NotRunning

    def readAllStandardOutput(self):
        output, self.buffer = self.buffer, b''
        return output

    def write(self, data):
        self.written.append(bytes(data))

    def closeWriteChannel(self):
        self.input_closed = True

    def kill(self):
        self.running = False
        self.finished.emit(1, QProcess.CrashExit)

    def waitForFinished(self, duration):
        return True

    def receive(self, text):
        self.buffer += text if isinstance(text, bytes) else text.encode()
        self.readyReadStandardOutput.emit()

    def complete(self, code=0):
        self.running = False
        self.finished.emit(code, QProcess.NormalExit)


class WifiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.backend = WifiBackend(executable='/fake/nmcli', process_factory=FakeProcess)
        self.backend.supported = True
        self.results = []
        self.backend.finished.connect(lambda *args: self.results.append(args))

    def tearDown(self):
        self.backend.close()

    def test_escaped_ssid_and_bssid_are_parsed_without_losing_characters(self):
        self.assertEqual(split_fields(r'a\:b:c\\d'), ['a:b', 'c\\d'])
        networks = network_rows(r'*:家\:WiFi:AA\:BB\:CC\:DD\:EE\:FF:75:WPA2:wlan0' + '\n' +
                                r':Other:00\:11\:22\:33\:44\:55:90:--:wlan0')
        self.assertEqual(networks[0]['ssid'], '家:WiFi')
        self.assertEqual(networks[0]['bssid'], 'AA:BB:CC:DD:EE:FF')
        self.assertTrue(networks[0]['active'])
        self.assertEqual(network_rows(':bad:not-a-mac:50:--:wlan0'), [])

    def test_status_uses_wifi_only_and_handles_disconnect(self):
        self.assertEqual(wifi_status('eth0:ethernet:connected:wired\nwlan0:wifi:connected:Home'),
                         ('接続中：Home', 'wlan0'))
        self.assertEqual(wifi_status('wlan0:wifi:disconnected:--'), ('未接続', None))
        self.assertEqual(wifi_status('wlan0:wifi:connecting (prepare):Home'), ('接続中…', None))

    def test_radio_query_returns_state_but_mutation_discards_transcript(self):
        self.backend.submit('radio', ['--terse', 'radio', 'wifi'])
        self.backend.process.receive('disabled\n')
        self.backend.process.complete()
        self.backend.submit('enable', ['radio', 'wifi', 'on'])
        self.backend.process.receive('private')
        self.backend.process.complete()
        self.assertEqual(self.results, [('radio', True, 'disabled\n'), ('enable', True, '')])

    def test_queries_are_serialized_and_utf8_can_span_output_chunks(self):
        self.backend.submit('status', ['device', 'status'])
        first = self.backend.process
        self.backend.submit('scan', ['device', 'wifi', 'list'])
        data = 'wlan0:wifi:connected:家'.encode()
        first.receive(data[:-1]);first.receive(data[-1:]);first.complete()
        self.assertIn('家', self.results[0][2])
        self.assertEqual(self.backend.current, 'scan')
        self.assertEqual(first.environment.value('LC_ALL'), 'C')

    def test_secret_uses_stdin_and_never_result_or_arguments_even_if_echoed(self):
        asked = []
        self.backend.secretRequested.connect(lambda: asked.append(True))
        self.backend.submit('connect', ['--ask', 'device', 'wifi', 'connect', 'AA:BB:CC:DD:EE:FF'])
        process = self.backend.process
        process.receive('Password (802-11-wireless-security.')
        self.assertEqual(asked, [])
        process.receive('psk): ')
        self.assertEqual(asked, [True])
        self.backend.provide_secret('private-secret')
        self.assertEqual(process.written, [b'private-secret\n'])
        self.assertNotIn('private-secret', repr(process.arguments))
        process.receive('private-secret\nconnection failed')
        process.complete(1)
        self.assertEqual(self.results, [('connect', False, '')])
        self.assertEqual(self.backend.output, '')

    def test_cancel_secret_closes_pipe_and_unknown_auth_does_not_prompt(self):
        asked = []
        self.backend.secretRequested.connect(lambda: asked.append(True))
        self.backend.submit('connect', ['--ask'])
        process = self.backend.process
        process.receive('Password (802-1x.password): ')
        self.assertFalse(asked)
        process.receive('\nPassword: ')
        self.assertFalse(asked)
        process.receive('\nPassword (802-11-wireless-security.psk): ')
        self.backend.provide_secret(None)
        self.assertTrue(process.input_closed)
        self.assertFalse(process.written)

    def test_failed_start_and_timeout_allow_later_queries(self):
        self.backend.submit('status', ['device', 'status'])
        self.backend.process.errorOccurred.emit(QProcess.FailedToStart)
        self.assertEqual(self.results, [('status', False, '')])
        self.backend.submit('scan', ['device', 'wifi', 'list'])
        self.backend.cancel()
        self.assertIsNone(self.backend.process)

    def test_notification_preference_changes_only_connection_notifications(self):
        notifications = WifiNotifications()
        process = FakeProcess()
        notifications.process = process
        process.finished.connect(notifications._done)
        with patch('pomera.wifi.QApplication.platformName', return_value='xcb'):
            notifications.set_hidden(True)
        self.assertEqual(process.arguments, ['set', 'org.gnome.nm-applet',
                                             'disable-connected-notifications', 'true'])
        process.complete()
        self.assertEqual(process.arguments, ['set', 'org.gnome.nm-applet',
                                             'disable-disconnected-notifications', 'true'])
        process.complete()
        notifications.close()
