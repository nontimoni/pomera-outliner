"""Synthetic outbox only. No real radio, connection, login, or upload."""
import errno
import hashlib
import http.client
import io
import os
from pathlib import Path
import socket
import ssl
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PyQt5.QtCore import QEvent, Qt
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication

from pomera import wake_retry as retry, wake_upload as up
from pomera.wake_sharing import SharingDialog
from tests.test_wake_upload import CONFIG, CONTENT, NAME

TRIAL = 'incident-20300101-010203-aabbccddeeffe1-1234567890-0123456789.jsonl'


class RetryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        up.save_connection(CONFIG, self.root)
        self.sent = Mock(return_value=hashlib.sha256(CONTENT).hexdigest())
        self.process = self.enterContext(patch.object(retry.QProcess, 'startDetached',
                                                      return_value=(True, 123)))

    def enqueue(self, name=TRIAL):
        path = self.root / name
        path.write_bytes(CONTENT)
        up.enqueue(path)

    def backoff(self, reason='network_unavailable'):
        up.write_json(self.root / 'sharing-status.json',
                      {'failures': 8, 'error': reason, 'next_retry': 3700})

    def test_legacy_long_backoff_interrupted_on_startup_without_recorder_restart(self):
        self.enqueue()
        self.backoff()
        bus = Mock()
        bus.isConnected.return_value = False
        controller = retry.UploadRetry(None, self.root, bus=bus)
        self.assertTrue(controller.timer.isSingleShot())
        self.assertTrue(controller.timer.isActive())
        controller.timer.stop()
        with patch.object(up.time, 'time', return_value=120):
            self.assertFalse(up.upload_due(self.root))
            controller.attempt()
        self.process.assert_called_once()
        args = self.process.call_args.args[1]
        self.assertEqual(args[1:], ['--directory', str(self.root), '--trigger', 'event'])
        self.assertEqual(Path(args[0]).name, 'wake_upload.py')
        self.assertNotIn(CONFIG['site_token'], str(args))
        up.upload_pending(self.root, now=120, trigger='event', sender=self.sent)
        self.sent.assert_called_once_with(CONFIG, TRIAL, CONTENT)
        self.assertEqual(up.queued(self.root), [])
        self.assertIsNone(up.read_status(self.root)['error'])

    def test_connected_states_only_coalesce_and_throttle(self):
        self.enqueue()
        bus = Mock()
        controller = retry.UploadRetry(None, self.root, bus=bus)
        bus.connect.assert_called_once_with(*controller.SIGNAL, controller.network_changed)
        controller.timer.stop()
        for state in (0, 10, 20, 30, 40, 50):
            controller.network_changed(state)
            self.assertFalse(controller.timer.isActive())
        for state in (60, 70):
            controller.network_changed(state)
            self.assertTrue(controller.timer.isActive())
            self.assertEqual(controller.timer.interval(), 4000)
        controller.timer.stop()
        with patch.object(retry.time, 'monotonic', side_effect=[120, 125]):
            controller.attempt()
            controller.schedule()
            self.assertEqual(controller.timer.interval(), 25000)
        controller.timer.stop()

    def test_no_queue_or_either_pause_does_not_launch_or_send(self):
        for manual in (True, False):
            self.assertFalse(retry.launch(self.root, manual=manual))
        self.enqueue()
        for pause in ('recorder', 'sharing'):
            if pause == 'recorder':
                (self.root / 'disabled').touch()
            else:
                (self.root / 'disabled').unlink()
                up.set_enabled(False, self.root)
            for mode in ('timer', 'manual', 'event'):
                self.assertFalse(retry.launch(self.root, manual=mode == 'manual'))
                up.upload_pending(self.root, sender=self.sent, now=150, trigger=mode)
        self.assertEqual(len(up.queued(self.root)), 1)
        self.process.assert_not_called()
        self.sent.assert_not_called()

    def test_manual_retry_still_obeys_lock_and_receipt(self):
        import fcntl
        self.enqueue()
        self.backoff('http_401')
        with (self.root / '.upload.lock').open('w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            up.upload_pending(self.root, sender=self.sent, now=150, trigger='manual')
        self.sent.assert_not_called()
        up.upload_pending(self.root, sender=self.sent, now=151, trigger='manual')
        self.enqueue()
        up.upload_pending(self.root, sender=self.sent, now=152, trigger='event')
        self.assertEqual(self.sent.call_count, 1)
        self.assertEqual(up.queued(self.root), [])

    def test_events_do_not_bypass_other_backoffs(self):
        self.enqueue()
        for error in ('http_403', 'http_429', 'certificate_failed', 'invalid_acknowledgement'):
            self.backoff(error)
            up.upload_pending(self.root, sender=self.sent, now=121, trigger='event')
            self.assertFalse(up.retry_due(up.read_status(self.root), 121, trigger='event'))
        self.sent.assert_not_called()

    def test_network_ceiling_and_interrupted_batch(self):
        self.enqueue()
        self.backoff()
        failed = Mock(side_effect=up.SharingError('dns_failed'))
        up.upload_pending(self.root, sender=failed, now=120, trigger='event')
        state = up.read_status(self.root)
        self.assertEqual(state['next_retry'], 420)
        self.assertEqual(state['last_attempt'], 120)
        self.enqueue(NAME)
        def pause(*args):
            (self.root / 'disabled').touch()
            return self.sent(*args)
        up.upload_pending(self.root, sender=pause, now=420)
        self.assertTrue(up.read_status(self.root)['last_success'])
        self.assertEqual(len(up.queued(self.root)), 1)
        self.assertEqual(self.sent.call_count, 1)

    def test_errors_are_fixed_labels_only(self):
        private = 'sensitive fixture value'
        for exc, reason in (
                (URLError(socket.gaierror(-3, private)), 'dns_failed'),
                (URLError(ssl.SSLCertVerificationError(1, private)), 'certificate_failed'),
                (ssl.SSLError(1, private), 'tls_failed'),
                (TimeoutError(private), 'connection_timeout'),
                (URLError(OSError(errno.ENETUNREACH, private)), 'no_route'),
                (ConnectionRefusedError(private), 'connection_refused'),
                (http.client.IncompleteRead(b'secret'), 'connection_lost'),
                (URLError(private), 'network_unavailable'),
                (HTTPError('https://fixture.example.test', 503, private, {}, io.BytesIO()), 'http_503')):
            opener = Mock()
            opener.open.side_effect = exc
            with self.subTest(reason=reason), self.assertRaises(up.SharingError) as caught:
                up.send(CONFIG, NAME, CONTENT, opener)
            self.assertEqual(str(caught.exception), reason)

    def test_deadline_releases_alarm_and_keeps_pending_on_timeout(self):
        self.enqueue()
        with patch('signal.alarm') as alarm, patch.object(up, 'send', side_effect=TimeoutError()):
            up.upload_pending(self.root, sender=up.bounded_send, now=120)
        self.assertEqual([x.args[0] for x in alarm.call_args_list], [14, 0])
        self.assertEqual(up.read_status(self.root)['error'], 'connection_timeout')
        self.assertEqual(len(up.queued(self.root)), 1)

    def test_dialog_reports_pending_type_and_manual_request_without_claiming_success(self):
        self.enqueue()
        self.backoff('dns_failed')
        up.write_json(self.root / 'suspend-trace-status.json', {'state':'preflight_failed'})
        with patch('pomera.wake_sharing.recording_enabled',return_value=True), \
             patch.object(up.time, 'time', return_value=120):
            dialog = SharingDialog(root=self.root)
            try:
                dialog.show()
                self.app.processEvents()
                self.assertEqual(dialog.tabs.currentIndex(), 0)
                self.assertLessEqual(dialog.height(), 530)
                self.assertTrue(dialog.retry_button.isVisible())
                label = dialog.status.text()
                for text in ('送信待ち：1件', 'カーネル切替の点検 1件', 'DNS', '次回予定', '休止記録'):
                    self.assertIn(text, label)
                self.assertNotIn(TRIAL, label)
                self.process.assert_not_called()
                dialog.retry_button.setFocus()
                QTest.keyClick(dialog.retry_button, Qt.Key_Return)
                self.assertEqual(self.process.call_args.args[1][-1], 'manual')
                self.assertIn('依頼', dialog.retry_button.text())
                self.assertFalse(dialog.retry_button.isEnabled())
                self.assertEqual(len(up.queued(self.root)), 1)
                dialog.retry_delay.stop()
                up.set_enabled(False, self.root)
                dialog.refresh()
                self.assertFalse(dialog.retry_button.isEnabled())
                self.assertNotIn('次回予定', dialog.status.text())
            finally:
                dialog.close()
                dialog.deleteLater()
                self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    def test_new_connection_opens_setup_without_an_upload(self):
        (self.root / 'sharing.json').unlink()
        dialog = SharingDialog(root=self.root)
        try:
            dialog.show()
            self.app.processEvents()
            self.assertEqual(dialog.tabs.currentIndex(), 1)
            self.assertTrue(dialog.connect_button.isVisible())
            self.assertFalse(dialog.retry_button.isEnabled())
            self.process.assert_not_called()
        finally:
            dialog.close()
            dialog.deleteLater()
            self.app.sendPostedEvents(None, QEvent.DeferredDelete)
