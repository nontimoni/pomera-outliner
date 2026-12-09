"""Interrupted GitHub downloads must be retried without installing partial data."""
import contextlib
from http.client import HTTPResponse, IncompleteRead
import io
from pathlib import Path
import ssl
import tempfile
import unittest
from unittest.mock import Mock, patch, call
from urllib.error import HTTPError, URLError

import update

URL = 'https://codeload.github.com/nontimoni/pomera-outliner/zip/' + 'a' * 40


def response(body, headers=b''):
    sock = Mock()
    sock.makefile.return_value = io.BytesIO(b'HTTP/1.1 200 OK\r\n' + headers + b'\r\n' + body)
    result = HTTPResponse(sock)
    result.begin()
    result.geturl = lambda: URL
    return result


class DownloadTests(unittest.TestCase):
    def setUp(self):
        self.opener = Mock()
        self.mock_open = patch.object(update, 'build_opener', return_value=self.opener)
        self.mock_open.start(); self.addCleanup(self.mock_open.stop)
        self.sleep_patch = patch.object(update.time, 'sleep')
        self.sleep = self.sleep_patch.start(); self.addCleanup(self.sleep_patch.stop)
        self.output = io.StringIO()
        self.redirect = contextlib.redirect_stdout(self.output)
        self.redirect.__enter__(); self.addCleanup(self.redirect.__exit__, None, None, None)

    def test_real_chunked_http_read_failure_discards_partial_bytes_and_retries(self):
        broken = response(b'4\r\nold!\r\n8\r\ncut', b'Transfer-Encoding: chunked\r\n')
        complete = response(b'6\r\nnewzip\r\n0\r\n\r\n', b'Transfer-Encoding: chunked\r\n')
        self.opener.open.side_effect = [broken, complete]
        self.assertEqual(update.read_remote(URL), b'newzip')
        self.assertEqual(self.opener.open.call_count, 2)
        self.assertTrue(broken.isclosed()); self.assertTrue(complete.isclosed())
        self.sleep.assert_called_once_with(1)
        self.assertIn('2/3', self.output.getvalue())
        urls = [c.args[0].full_url for c in self.opener.open.call_args_list]
        self.assertEqual(urls, [URL, URL])

    def test_short_content_length_response_also_retries(self):
        self.opener.open.side_effect = [response(b'cut', b'Content-Length: 12\r\n'),
                                       response(b'complete', b'Content-Length: 8\r\n')]
        self.assertEqual(update.read_remote(URL), b'complete')
        self.assertEqual(self.opener.open.call_count, 2)

    def test_three_failures_end_with_readable_error(self):
        self.opener.open.side_effect = IncompleteRead(b'partial-private-body')
        with self.assertRaisesRegex(update.UpdateError, '3回試行') as raised:
            update.read_remote(URL)
        self.assertEqual(self.opener.open.call_count, 3)
        self.assertEqual(self.sleep.call_args_list, [call(1), call(2)])
        self.assertNotIn('partial-private-body', str(raised.exception) + self.output.getvalue())

    def test_transient_socket_and_server_failures_retry(self):
        for error in (TimeoutError(), ConnectionResetError(), URLError('offline'),
                      HTTPError(URL, 503, 'unavailable', {}, io.BytesIO())):
            with self.subTest(error=type(error).__name__):
                self.opener.open.reset_mock()
                self.opener.open.side_effect = [error, response(b'ok')]
                self.assertEqual(update.read_remote(URL), b'ok')
                self.assertEqual(self.opener.open.call_count, 2)

    def test_non_retryable_http_errors_are_closed_and_not_repeated(self):
        for status in (403, 404, 429):
            with self.subTest(status=status):
                stream = io.BytesIO()
                self.opener.open.reset_mock()
                self.opener.open.side_effect = HTTPError(URL, status, 'no', {}, stream)
                with self.assertRaises(HTTPError):
                    update.read_remote(URL)
                self.assertEqual(self.opener.open.call_count, 1)
                self.assertTrue(stream.closed)
        self.sleep.assert_not_called()

    def test_certificate_failure_never_disables_verification_or_retries(self):
        for error in (ssl.SSLCertVerificationError('fixture'),
                      URLError(ssl.SSLCertVerificationError('fixture'))):
            self.opener.open.reset_mock()
            self.opener.open.side_effect = error
            with self.assertRaisesRegex(update.UpdateError, '証明書'):
                update.read_remote(URL)
            self.assertEqual(self.opener.open.call_count, 1)
        self.sleep.assert_not_called()

    def test_oversize_and_unapproved_redirects_do_not_retry(self):
        wrong = response(b'body'); wrong.geturl = lambda: 'https://example.test/archive'
        for received in (response(b'12345'), response(b'', b'Content-Length: 5\r\n'), wrong):
            self.opener.open.reset_mock()
            self.opener.open.side_effect = None
            self.opener.open.return_value = received
            with self.assertRaises(update.UpdateError):
                update.read_remote(URL, limit=4)
            self.assertEqual(self.opener.open.call_count, 1)
        self.sleep.assert_not_called()

    def test_total_download_budget_is_not_reset_by_retries(self):
        self.opener.open.side_effect = IncompleteRead(b'cut')
        with patch.object(update.time, 'monotonic', side_effect=[0, 181]), \
             self.assertRaisesRegex(update.UpdateError, '時間切れ'):
            update.read_remote(URL)
        self.assertEqual(self.opener.open.call_count, 1)
        self.sleep.assert_not_called()

    def test_failed_download_does_not_reach_installation_or_touch_manuscript(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root/'pomera').mkdir()
            app = root/'pomera/app.py'; app.write_text('# old app\n')
            manuscript = root/'manuscript.json'; manuscript.write_text('fixture manuscript')
            self.opener.open.side_effect = IncompleteRead(b'cut')
            errors = io.StringIO()
            with patch.object(update, 'latest_commit', return_value='a'*40), \
                 patch.object(update, 'ensure_app_closed'), \
                 patch.object(update, 'apply_update') as install, contextlib.redirect_stderr(errors):
                self.assertEqual(update.main(['--app-dir', str(root)]), 1)
            install.assert_not_called()
            self.assertEqual(app.read_text(), '# old app\n')
            self.assertEqual(manuscript.read_text(), 'fixture manuscript')
            self.assertIn('3回試行', errors.getvalue())
            self.assertNotIn('Traceback', errors.getvalue())


if __name__ == '__main__':
    unittest.main()
