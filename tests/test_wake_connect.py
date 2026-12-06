"""Real loopback requests with synthetic credentials only."""
import http.client
import json
import queue
import time
import unittest
from urllib.parse import urlencode, urlsplit, parse_qs
from pomera.wake_connect import ConnectionSession, MAX_BODY
from tests.test_wake_upload import CONFIG


class BrowserConnectionTests(unittest.TestCase):
    def session(self, **kwargs):
        session = ConnectionSession(site_url=CONFIG['site_url'], **kwargs)
        def cleanup():
            session.close()
            session.thread.join(2)
            self.assertFalse(session.thread.is_alive())
        self.addCleanup(cleanup)
        return session

    def post(self, session, *, path=None, origin=None, config=None, host=None, raw=None,
             content_type='application/x-www-form-urlencoded'):
        client = http.client.HTTPConnection('127.0.0.1', session.server.server_port, timeout=2)
        body = raw if raw is not None else urlencode({'connection':json.dumps(config or CONFIG)})
        try:
            client.request('POST', path or '/connect/' + session.state, body=body,
                           headers={'Host':host or session.host,
                                    'Origin':CONFIG['site_url'] if origin is None else origin,
                                    'Content-Type':content_type})
            response = client.getresponse()
            return response.status, response.read().decode(), dict(response.getheaders())
        finally:
            client.close()

    def test_browser_url_has_only_random_callback_and_one_post_receives_config(self):
        session = self.session()
        self.assertEqual(session.server.server_address[0], '127.0.0.1')
        url = urlsplit(session.url)
        self.assertEqual(url.path, '/connect')
        self.assertEqual(parse_qs(url.query)['state'], [session.state])
        self.assertNotIn(CONFIG['site_token'], session.url)
        code, text, headers = self.post(session)
        self.assertEqual(code, 200)
        self.assertNotIn(CONFIG['site_token'], text)
        self.assertEqual(headers['Cache-Control'], 'no-store')
        self.assertEqual(session.take_result(), CONFIG)
        self.assertIsNone(session.take_result())
        session.thread.join(2)
        self.assertFalse(session.thread.is_alive())
        with self.assertRaises(OSError): self.post(session)

    def test_foreign_origin_host_nonce_or_destination_cannot_replace_connection(self):
        session = self.session()
        for options in [{'origin':'https://attacker.test'}, {'origin':'null'}, {'origin':''},
                        {'host':'attacker.test'}, {'path':'/connect/'+'0'*64},
                        {'config':dict(CONFIG,site_url='https://attacker.test')}]:
            code, _, _ = self.post(session, **options)
            self.assertIn(code, (400,403))
            self.assertIsNone(session.take_result())
        self.assertEqual(self.post(session)[0], 200)
        self.assertEqual(session.take_result(), CONFIG)

    def test_malformed_and_oversize_post_do_not_consume_session(self):
        session = self.session()
        for options in [{'raw':'connection={'}, {'raw':'a=b'},
                        {'raw':'connection={}&connection={}'}, {'raw':'x'*(MAX_BODY+1)},
                        {'content_type':'text/plain'}, {'config':dict(CONFIG,site_token='bad')}]:
            self.assertEqual(self.post(session, **options)[0], 400)
            self.assertIsNone(session.take_result())
        self.assertEqual(self.post(session)[0], 200)

    def test_expiry_and_cancel_close_listener_and_discard_pending_credentials(self):
        now = [100]
        session = self.session(clock=lambda:now[0], lifetime=10)
        now[0] = 111
        session.thread.join(2)
        self.assertFalse(session.thread.is_alive())
        self.assertTrue(session.expired)
        with self.assertRaises(OSError): self.post(session)
        second = self.session()
        self.assertEqual(self.post(second)[0], 200)
        second.close()
        self.assertIsNone(second.take_result())


if __name__ == '__main__': unittest.main()
