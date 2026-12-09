"""Real HTTP and RSA-OAEP with synthetic credentials, never the owner's tokens."""
import base64
import copy
import hashlib
import hmac
import http.client
import json
import shutil
import subprocess
import threading
import time
import unittest
from unittest.mock import patch
from pomera.phone_connect import PhoneSession, private_ipv4, lan_addresses
from pomera.phone_crypto import PhoneKey, PhoneError
from pomera.wake_connect import RECEIVER

TOKEN = 'fixture-site-token-with-enough-characters-123'
UPLOAD = 'a' * 64


class PhoneConnectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.key = PhoneKey()

    @classmethod
    def tearDownClass(cls):
        cls.key.close()

    def session(self, **kwargs):
        # Production rejects loopback. Bind it explicitly only in this test so
        # no other host can observe the test listener or synthetic credentials.
        with patch('pomera.phone_connect.private_ipv4', return_value=True):
            session = PhoneSession('127.0.0.1', key_factory=lambda:copy.copy(self.key), **kwargs)
        deadline = time.monotonic() + 2
        while session.url is None and not session.error and time.monotonic() < deadline:
            time.sleep(.005)
        self.assertIsNotNone(session.url, session.error)
        def cleanup():
            session.close(); session.thread.join(3)
            self.assertFalse(session.thread.is_alive())
        self.addCleanup(cleanup)
        return session

    def request(self, session, method='GET', suffix='/key', body=None, headers=None):
        client = http.client.HTTPConnection('127.0.0.1', session.server.server_port, timeout=3)
        values = {'Host':session.host, 'Origin':RECEIVER, 'Content-Type':'text/plain'}
        values.update(headers or {})
        try:
            client.request(method, session.path + suffix, body=body, headers=values)
            result = client.getresponse()
            return result.status, json.loads(result.read()), dict(result.getheaders())
        finally:
            client.close()

    def encrypt(self, session, value=None):
        # Use the same WebCrypto implementation as the smartphone, independently
        # from the OpenSSL CLI that decrypts on the device.
        if not shutil.which('node'):
            self.skipTest('Node WebCrypto is required for cross-runtime coverage')
        script = """import fs from 'node:fs';
const data=JSON.parse(fs.readFileSync(0,'utf8'));
const key=await crypto.subtle.importKey('spki',Buffer.from(data.key,'base64'),
 {name:'RSA-OAEP',hash:'SHA-256'},false,['encrypt']);
const encrypted=await crypto.subtle.encrypt({name:'RSA-OAEP'},key,
 new TextEncoder().encode(JSON.stringify(data.value)));
process.stdout.write(Buffer.from(encrypted).toString('base64'));"""
        data = {'key':session.key.public_info()['key'],
                'value':value if value is not None else [1,session.state,TOKEN,UPLOAD]}
        return subprocess.run(['node','--input-type=module','-e',script],
            input=json.dumps(data).encode(),stdout=subprocess.PIPE,stderr=subprocess.PIPE,
            check=True,timeout=5).stdout

    def test_webcrypto_encryption_http_handoff_and_authenticated_receipt(self):
        session = self.session()
        self.assertNotIn(session.state,session.path)
        self.assertNotIn(TOKEN,session.url)
        self.assertNotIn(UPLOAD,session.url)
        status, value, headers = self.request(session)
        self.assertEqual(status,200)
        self.assertEqual(headers['Access-Control-Allow-Origin'],RECEIVER)
        self.assertEqual(headers['Cache-Control'],'no-store')
        self.assertEqual(hashlib.sha256(base64.b64decode(value['key'])).hexdigest(),session.key.fingerprint)
        encrypted = self.encrypt(session)
        self.assertNotIn(TOKEN.encode(),encrypted)
        self.assertNotIn(session.state.encode(),encrypted)
        status, reply, _ = self.request(session,'POST','/connect',encrypted)
        self.assertEqual(status,200)
        self.assertEqual(reply['proof'],hmac.new(session.state.encode(),base64.b64decode(encrypted),hashlib.sha256).hexdigest())
        result = session.take_result()
        self.assertEqual(result['site_token'],TOKEN)
        self.assertEqual(result['site_url'],RECEIVER)
        self.assertTrue(result['enabled'])
        self.assertIsNone(session.take_result())
        session.thread.join(3)
        self.assertEqual(session.key.private,b'')
        with self.assertRaises(OSError): self.request(session)

    def test_wrong_nonce_ciphertext_origin_host_path_and_plaintext_are_rejected(self):
        session = self.session()
        for headers in [{'Origin':'https://other.test'}, {'Origin':'null'}, {'Host':'other.test'}]:
            self.assertEqual(self.request(session,headers=headers)[0],403)
        self.assertEqual(self.request(session,suffix='/unexpected')[0],403)
        for value in [[1,'b'*32,TOKEN,UPLOAD], [2,session.state,TOKEN,UPLOAD],
                      [1,session.state,TOKEN,'bad']]:
            self.assertEqual(self.request(session,'POST','/connect',self.encrypt(session,value))[0],400)
        for body in [b'wrong', b'a'*512, json.dumps([1,session.state,TOKEN,UPLOAD]).encode(), b'x'*4096]:
            self.assertEqual(self.request(session,'POST','/connect',body)[0],400)
        self.assertIsNone(session.take_result())
        self.assertEqual(self.request(session,'POST','/connect',self.encrypt(session))[0],200)

    def test_cancel_expiry_and_preflight(self):
        now=[100]
        session=self.session(clock=lambda:now[0],lifetime=10)
        self.assertEqual(self.request(session,'OPTIONS')[0],200)
        now[0]=111
        session.thread.join(3)
        self.assertTrue(session.expired)
        self.assertEqual(session.key.private,b'')
        other=self.session()
        other.close();other.thread.join(3)
        self.assertIsNone(other.take_result())
        self.assertEqual(other.key.private,b'')

    def test_private_addresses_and_route_selection(self):
        for ip in ['127.0.0.1','0.0.0.0','8.8.8.8','169.254.1.2','::1','192.168.0.1.evil.test']:
            self.assertFalse(private_ipv4(ip))
            with self.assertRaises(PhoneError): PhoneSession(ip)
        for ip in ['10.0.0.1','172.16.0.1','172.31.255.254','192.168.1.2']:
            self.assertTrue(private_ipv4(ip))
        results=[subprocess.CompletedProcess([],0,stdout=b'[{"prefsrc":"192.168.4.2"}]'),
                 subprocess.CompletedProcess([],0,stdout=b'[{"addr_info":[{"local":"192.168.4.2"},{"local":"10.1.0.2"},{"local":"127.0.0.1"}]}]')]
        with patch('pomera.phone_connect.subprocess.run',side_effect=results):
            self.assertEqual(lan_addresses(),['192.168.4.2','10.1.0.2'])

    def test_missing_network_and_cancelled_crypto_fail_without_listener(self):
        with patch('pomera.phone_connect.lan_addresses',return_value=[]):
            session=PhoneSession();session.thread.join(2)
        self.assertEqual(session.error,'no_lan');self.assertIsNone(session.server)
        cancelled=threading.Event();cancelled.set()
        with self.assertRaises(PhoneError): PhoneKey(cancelled)


if __name__ == '__main__': unittest.main()
