"""One-use browser handoff on loopback; no credentials in URLs or logs."""
import hmac
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import queue
import secrets
import threading
import time
from urllib.parse import parse_qs, urlencode

from . import wake_upload as sharing

RECEIVER = 'https://pomera-diagnostics-minegishi.eternalsnow65.chatgpt.site'
MAX_BODY = 65536


class ConnectionSession:
    """Listen only while the connection dialog is open (at most ten minutes).

    The GUI consumes the validated config and writes it. Closing the dialog
    discards any response still in memory without changing the existing config.
    """
    def __init__(self, *, site_url=RECEIVER, lifetime=600, clock=time.monotonic):
        self.site_url = site_url
        self.state = secrets.token_hex(32)
        self.clock = clock
        self.deadline = clock() + lifetime
        self.result = queue.Queue(maxsize=1)
        self.stopped = threading.Event()
        self.used = False
        session = self

        class Handler(BaseHTTPRequestHandler):
            def setup(self):
                self.request.settimeout(1)
                super().setup()

            def log_message(self, *_):
                pass  # Never log the callback path, request or response body.

            def reply(self, status, text):
                body = ('<!doctype html><html lang="ja"><meta charset="utf-8">'
                        '<meta name="viewport" content="width=device-width,initial-scale=1">'
                        '<title>ポメラ診断ログ</title><h1>ポメラ診断ログ</h1><p>'
                        + text + '</p></html>').encode('utf-8')
                self.send_response(status)
                for name, value in [('Content-Type', 'text/html; charset=utf-8'),
                                    ('Content-Length', str(len(body))),
                                    ('Cache-Control', 'no-store'),
                                    ('Referrer-Policy', 'no-referrer'),
                                    ('X-Content-Type-Options', 'nosniff'),
                                    ('Content-Security-Policy', "default-src 'none'; frame-ancestors 'none'"),
                                    ('Connection', 'close')]:
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                self.reply(405, 'アウトライナーの「接続する」から始めてください。')

            do_OPTIONS = do_GET

            def do_POST(self):
                if (session.stopped.is_set() or session.used or session.expired or
                        self.headers.get_all('Host') != [session.host] or
                        self.headers.get_all('Origin') != [session.site_url] or
                        not hmac.compare_digest(self.path, '/connect/' + session.state)):
                    self.reply(403, 'この接続は受け付けられません。アウトライナーからやり直してください。')
                    return
                try:
                    if (self.headers.get('Transfer-Encoding') or
                            len(self.headers.get_all('Content-Length', [])) != 1 or
                            self.headers.get_content_type() != 'application/x-www-form-urlencoded'):
                        raise ValueError
                    length = int(self.headers.get('Content-Length', '0'))
                    if not 0 < length <= MAX_BODY:
                        raise ValueError
                    body = self.rfile.read(length)
                    if len(body) != length:
                        raise ValueError
                    values = parse_qs(body.decode('utf-8'), strict_parsing=True, max_num_fields=2)
                    if set(values) != {'connection'} or len(values['connection']) != 1:
                        raise ValueError
                    config = sharing.validate_config(json.loads(values['connection'][0]))
                    if config['site_url'] != session.site_url:
                        raise ValueError
                    if session.stopped.is_set() or session.expired:
                        raise ValueError
                    session.result.put_nowait(config)
                    session.used = True
                except (ValueError, OSError, sharing.SharingError, queue.Full):
                    self.reply(400, '接続情報を受け取れませんでした。アウトライナーからやり直してください。')
                    return
                self.reply(200, '接続情報を渡しました。アウトライナーで接続結果を確認してください。このタブは閉じられます。')

        class Server(HTTPServer):
            def handle_error(self, *_):
                pass  # Socket disconnects must not expose request information.

        self.server = Server(('127.0.0.1', 0), Handler)
        self.server.timeout = 0.2
        self.host = '127.0.0.1:' + str(self.server.server_port)
        self.thread = threading.Thread(target=self._serve, daemon=True,
                                       name='pomera-diagnostic-connect')
        self.thread.start()

    @property
    def url(self):
        return self.site_url + '/connect?' + urlencode(
            {'port': self.server.server_port, 'state': self.state})

    @property
    def expired(self):
        return self.clock() >= self.deadline

    def _serve(self):
        try:
            while not self.stopped.is_set() and not self.used and not self.expired:
                self.server.handle_request()
        finally:
            self.server.server_close()

    def take_result(self):
        if self.stopped.is_set():
            return None
        try:
            return self.result.get_nowait()
        except queue.Empty:
            return None

    def close(self):
        self.stopped.set()
        # No join on the GUI thread; the short socket timeout bounds shutdown.
        try:
            self.result.get_nowait()
        except queue.Empty:
            pass
