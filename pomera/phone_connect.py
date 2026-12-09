"""Ten-minute encrypted LAN handoff from the owner's phone, no local browser."""
import base64
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, HTTPServer
import ipaddress
import json
import queue
import secrets
import subprocess
import threading
import time
from urllib.parse import urlencode

from .phone_crypto import PhoneError, PhoneKey
from .wake_connect import RECEIVER
from . import wake_upload as sharing

PRIVATE_NETWORKS = tuple(ipaddress.ip_network(x) for x in
                         ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16'))


def private_ipv4(value):
    try:
        ip = ipaddress.ip_address(value)
        return ip.version == 4 and any(ip in net for net in PRIVATE_NETWORKS)
    except ValueError:
        return False


def lan_addresses():
    """Read local routing metadata; no Internet probe, root, or Wi-Fi changes."""
    def query(args):
        try:
            data = subprocess.run(['ip', '-j', '-4', *args], check=True,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  timeout=3).stdout
            return json.loads(data)
        except (OSError, ValueError, subprocess.SubprocessError):
            return []
    addresses = []
    for item in query(['route', 'get', '1.1.1.1']):
        value = item.get('prefsrc', item.get('src', ''))
        if private_ipv4(value):
            addresses.append(value)
    for interface in query(['addr', 'show', 'up']):
        for info in interface.get('addr_info', []):
            value = info.get('local', '')
            if private_ipv4(value) and value not in addresses:
                addresses.append(value)
    return addresses


class PhoneSession:
    def __init__(self, address=None, *, lifetime=600, clock=time.monotonic, key_factory=None):
        if address is not None and not private_ipv4(address):
            raise PhoneError('no_lan')
        self.address = address
        self.addresses = []
        self.site_url = RECEIVER
        self.clock = clock
        self.deadline = clock() + lifetime
        self.state = secrets.token_hex(16)
        self.path = '/pair/' + hashlib.sha256(self.state.encode('ascii')).hexdigest()
        self.result = queue.Queue(maxsize=1)
        self.stopped = threading.Event()
        self.used = False
        self.error = None
        self.url = None
        self.key = None
        self.server = None
        self.key_factory = key_factory or (lambda: PhoneKey(self.stopped))
        self.thread = threading.Thread(target=self._serve, daemon=True, name='pomera-phone-connect')
        self.thread.start()

    @property
    def expired(self):
        return self.clock() >= self.deadline

    def _handler(self):
        session = self

        class Handler(BaseHTTPRequestHandler):
            def setup(self):
                self.request.settimeout(2)
                super().setup()

            def log_message(self, *_):
                pass

            def allowed(self):
                return (not session.stopped.is_set() and not session.expired and not session.used
                        and self.headers.get_all('Host') == [session.host]
                        and self.headers.get_all('Origin') == [session.site_url])

            def reply(self, status, value):
                body = json.dumps(value).encode('utf-8')
                self.send_response(status)
                for name, value in [('Content-Type', 'application/json'),
                                    ('Content-Length', str(len(body))),
                                    ('Cache-Control', 'no-store'), ('Connection', 'close'),
                                    ('Referrer-Policy', 'no-referrer'),
                                    ('X-Content-Type-Options', 'nosniff')]:
                    self.send_header(name, value)
                if self.headers.get_all('Origin') == [session.site_url]:
                    self.send_header('Access-Control-Allow-Origin', session.site_url)
                    self.send_header('Vary', 'Origin')
                    self.send_header('Access-Control-Allow-Methods', 'GET, POST, OPTIONS')
                    self.send_header('Access-Control-Allow-Headers', 'Content-Type')
                self.end_headers()
                self.wfile.write(body)

            def do_OPTIONS(self):
                self.reply(200 if self.allowed() and self.path in
                           (session.path + '/key', session.path + '/connect') else 403, {})

            def do_GET(self):
                if not self.allowed() or self.path != session.path + '/key':
                    self.reply(403, {'error': 'rejected'})
                    return
                self.reply(200, session.key.public_info())

            def do_POST(self):
                if not self.allowed() or self.path != session.path + '/connect':
                    self.reply(403, {'error': 'rejected'})
                    return
                try:
                    if (self.headers.get('Transfer-Encoding') or
                            len(self.headers.get_all('Content-Length', [])) != 1 or
                            self.headers.get_content_type() != 'text/plain'):
                        raise ValueError
                    length = int(self.headers['Content-Length'])
                    if length != 512:  # Exactly one RSA-3072 ciphertext, base64 encoded.
                        raise ValueError
                    body = self.rfile.read(length)
                    if len(body) != length:
                        raise ValueError
                    cipher = base64.b64decode(body, validate=True)
                    value = session.key.decrypt(cipher)
                    if (not isinstance(value, list) or len(value) != 4 or value[0] != 1 or
                            not isinstance(value[1], str) or
                            not hmac.compare_digest(value[1], session.state)):
                        raise ValueError
                    config = sharing.validate_config({'format': 'pomera-diagnostics-v1',
                        'site_url': session.site_url, 'site_token': value[2], 'upload_token': value[3]})
                    if session.stopped.is_set() or session.expired:
                        raise ValueError
                    session.result.put_nowait(config)
                    session.used = True
                    # Only the holder of the private key can recover the QR nonce.
                    proof = hmac.new(session.state.encode('ascii'), cipher, hashlib.sha256).hexdigest()
                except (ValueError, OSError, PhoneError, sharing.SharingError, queue.Full):
                    self.reply(400, {'error': 'invalid_message'})
                    return
                self.reply(200, {'proof': proof})

        return Handler

    def _serve(self):
        class Server(HTTPServer):
            def handle_error(self, *_):
                pass
        try:
            available = lan_addresses()
            self.addresses = available if self.address is None else [
                self.address, *(value for value in available if value != self.address)]
            if not self.addresses:
                raise PhoneError('no_lan')
            self.address = self.addresses[0]
            self.key = self.key_factory()
            if self.stopped.is_set() or self.expired:
                return
            self.server = Server((self.address, 0), self._handler())
            self.server.timeout = 0.2
            self.host = self.address + ':' + str(self.server.server_port)
            self.url = self.site_url + '/phone?' + urlencode({
                'address': self.address, 'port': self.server.server_port,
                'state': self.state, 'fingerprint': self.key.fingerprint})
            while not self.stopped.is_set() and not self.used and not self.expired:
                self.server.handle_request()
        except PhoneError as error:
            self.error = str(error)
        except OSError:
            self.error = 'listen_failed'
        finally:
            if self.server:
                self.server.server_close()
            if self.key:
                self.key.close()

    def take_result(self):
        if self.stopped.is_set():
            return None
        try:
            return self.result.get_nowait()
        except queue.Empty:
            return None

    def close(self):
        self.stopped.set()
        try:
            self.result.get_nowait()
        except queue.Empty:
            pass
