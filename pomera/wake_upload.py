"""Private, retryable uploads of finalized observation bundles (stdlib only).

Credentials never enter arguments, logs, manuscripts or the source repository.
The recorder only queues files; networking runs in a separate short-lived worker.
"""
from datetime import datetime, timezone
import errno
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import socket
import ssl
import stat
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, Request

MAX_BYTES = 1024 * 1024
MAX_QUEUE_BYTES = 100 * MAX_BYTES
NETWORK_ERRORS = frozenset(('network_unavailable', 'dns_failed', 'connection_timeout',
                            'no_route', 'connection_refused', 'connection_lost'))
NAME = re.compile(r'incident-[0-9]{8}-[0-9]{6}-[A-Za-z0-9_-]{1,40}\.jsonl\Z')


class SharingError(Exception):
    """Only a fixed, non-sensitive error code may leave the worker."""


def directory():
    return Path.home() / 'pomera-wake-logs'


def private_dir(path):
    path = Path(path)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise SharingError('unsafe_directory')
    if stat.S_IMODE(info.st_mode) != 0o700:
        path.chmod(0o700)
    return path


def read_bytes(path, limit):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise SharingError('invalid_file')
    except BaseException:
        os.close(fd)
        raise
    with os.fdopen(fd, 'rb') as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise SharingError('invalid_file')
    return data


def write_json(path, value):
    path = Path(path)
    private_dir(path.parent)
    fd, temporary = tempfile.mkstemp(prefix='.sharing-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(value, stream, ensure_ascii=False)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def read_json(path, limit=16384):
    try:
        return json.loads(read_bytes(path, limit))
    except (ValueError, UnicodeError):
        raise SharingError('invalid_file') from None


def validate_config(value):
    if not isinstance(value, dict) or value.get('format') != 'pomera-diagnostics-v1':
        raise SharingError('invalid_connection')
    origin = value.get('site_url')
    if not isinstance(origin, str) or len(origin) > 500:
        raise SharingError('invalid_connection')
    try:
        url = urlsplit(origin)
        valid = (url.scheme == 'https' and url.hostname and '.' in url.hostname and
                 not url.username and not url.password and url.path in ('', '/') and
                 not url.query and not url.fragment and url.port in (None, 443) and
                 not any(c.isspace() or ord(c) < 32 for c in origin))
    except ValueError:
        valid = False
    if not valid:
        raise SharingError('invalid_connection')
    for key in ('site_token', 'upload_token'):
        token = value.get(key)
        if not isinstance(token, str) or not 16 <= len(token) <= 8192 or not all(33 <= ord(c) <= 126 for c in token):
            raise SharingError('invalid_connection')
    if not re.fullmatch(r'[0-9a-f]{64}', value['upload_token']):
        raise SharingError('invalid_connection')
    return {'format': value['format'], 'site_url': origin.rstrip('/'),
            'site_token': value['site_token'], 'upload_token': value['upload_token'],
            'enabled': value.get('enabled', True) is True}


def load_config(root):
    try:
        path = Path(root) / 'sharing.json'
        info = path.lstat()
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
            raise SharingError('unsafe_connection_permissions')
        return validate_config(read_json(path))
    except FileNotFoundError:
        return None


def import_connection(source, root=None):
    return save_connection(read_json(source), root)


def save_connection(value, root=None):
    """Validate before replacing a connection, whether received or imported."""
    root = Path(root) if root is not None else directory()
    config = validate_config(value)
    config['enabled'] = True
    write_json(root / 'sharing.json', config)
    # A changed connection may fix a previous failure; retry promptly.
    write_json(root / 'sharing-status.json', {'failures': 0, 'next_retry': 0})
    return config['site_url']


def set_enabled(enabled, root=None):
    root = Path(root) if root is not None else directory()
    config = load_config(root)
    if config is None:
        raise SharingError('not_connected')
    config['enabled'] = bool(enabled)
    write_json(root / 'sharing.json', config)


def queued(root):
    return sorted((p for p in (Path(root) / 'outbox').glob('incident-*.jsonl')
                   if NAME.fullmatch(p.name) and p.is_file() and not p.is_symlink()),
                  key=lambda p: p.name)


def enqueue(path):
    """Hardlink a closed bundle before normal retention can remove its source."""
    path = Path(path)
    root = path.parent
    if load_config(root) is None:
        return False
    if not NAME.fullmatch(path.name) or path.is_symlink() or not path.is_file():
        raise SharingError('invalid_incident')
    receipt = root / 'sent' / (path.name + '.json')
    if receipt.is_file() and not receipt.is_symlink():
        return True
    target = private_dir(root / 'outbox') / path.name
    if target.exists():
        if target.is_symlink() or not target.is_file():
            raise SharingError('invalid_queue')
        return True
    if sum(p.stat().st_size for p in queued(root)) + path.stat().st_size > MAX_QUEUE_BYTES:
        raise SharingError('queue_full')
    if not 0 < path.stat().st_size <= MAX_BYTES:
        raise SharingError('invalid_incident')
    try:
        os.link(path, target, follow_symlinks=False)
    except FileExistsError:
        pass
    return True


def is_preserved(path):
    root, name = Path(path).parent, Path(path).name
    return any(p.is_file() and not p.is_symlink() for p in
               (root / 'outbox' / name, root / 'sent' / (name + '.json')))


def read_status(root):
    try:
        value = read_json(Path(root) / 'sharing-status.json')
        return value if isinstance(value, dict) else {}
    except (OSError, SharingError):
        return {}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Authentication may never follow a redirect to a different host/path.
        return None


def network_error(exc):
    """Report fixed categories only. Exception text can contain addresses and URLs."""
    if isinstance(exc, URLError):
        exc = exc.reason
    if isinstance(exc, socket.gaierror):
        return 'dns_failed'
    if isinstance(exc, ssl.SSLCertVerificationError):
        return 'certificate_failed'
    if isinstance(exc, ssl.SSLError):
        return 'tls_failed'
    if isinstance(exc, TimeoutError) or getattr(exc, 'errno', None) == errno.ETIMEDOUT:
        return 'connection_timeout'
    if getattr(exc, 'errno', None) in (errno.ENETDOWN, errno.ENETUNREACH, errno.EHOSTUNREACH):
        return 'no_route'
    if isinstance(exc, ConnectionRefusedError):
        return 'connection_refused'
    if isinstance(exc, (ConnectionError, http.client.HTTPException)):
        return 'connection_lost'
    return 'network_unavailable'


def send(config, name, content, opener=None):
    digest = hashlib.sha256(content).hexdigest()
    try:
        text = content.decode('utf-8')
        if not any(json.loads(line).get('event') == 'observation_marker' for line in text.splitlines()):
            raise SharingError('invalid_incident')
    except (ValueError, AttributeError, UnicodeError):
        raise SharingError('invalid_incident') from None
    body = json.dumps({'name': name, 'sha256': digest, 'content': text}, ensure_ascii=False).encode('utf-8')
    request = Request(config['site_url'] + '/api/ingest', data=body, method='POST', headers={
        'Content-Type': 'application/json', 'Accept': 'application/json',
        'User-Agent': 'PomeraWakeDiagnostics/1.0',
        'OAI-Sites-Authorization': 'Bearer ' + config['site_token'],
        'Authorization': 'Bearer ' + config['upload_token'],
    })
    opener = opener or build_opener(NoRedirect())
    try:
        with opener.open(request, timeout=10) as response:
            payload = response.read(4097)
            if response.status != 200 or len(payload) > 4096:
                raise SharingError('invalid_acknowledgement')
            result = json.loads(payload)
            if not isinstance(result, dict) or result.get('ok') is not True or result.get('sha256') != digest:
                raise SharingError('invalid_acknowledgement')
    except HTTPError as error:
        error.close()
        raise SharingError('http_' + str(error.code)) from None
    except (OSError, http.client.HTTPException) as error:
        raise SharingError(network_error(error)) from None
    except (ValueError, UnicodeError):
        raise SharingError('invalid_acknowledgement') from None
    return digest


def retry_due(state, now, *, trigger='timer'):
    # A user retry can skip a deadline, never the two opt-ins or the file lock.
    if trigger == 'manual':
        return True
    if (trigger == 'event' and isinstance(state.get('error'), str)
            and state['error'] in NETWORK_ERRORS):
        return True
    # Ignore corrupt deadlines or an RTC correction beyond the maximum delay.
    try:
        delay = float(state.get('next_retry', 0)) - now
    except (TypeError, ValueError, OverflowError):
        return True
    return not 0 < delay <= 3600


def upload_due(root, *, trigger='timer'):
    """Cheap preflight only. The worker checks config and deadlines under lock."""
    try:
        if (Path(root) / 'disabled').exists() or not queued(root):
            return False
        config = load_config(root)
        return bool(config and config['enabled'] and
                    retry_due(read_status(root), time.time(), trigger=trigger))
    except (OSError, SharingError):
        # Let the worker report configuration errors through its normal path.
        return True


def upload_pending(root, *, sender=send, now=None, trigger='timer'):
    """One locked batch; an interrupted request is safely retried by its hash."""
    import fcntl
    root = private_dir(root)
    fd = os.open(root / '.upload.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        state = read_status(root)
        now = time.time() if now is None else now
        if (root / 'disabled').exists() or not retry_due(state, now, trigger=trigger):
            return
        try:
            batch = queued(root)[:3]
            if not batch:
                return
            for path in batch:
                config = load_config(root)
                if not config or not config['enabled'] or (root / 'disabled').exists():
                    return
                receipt = root / 'sent' / (path.name + '.json')
                if receipt.is_file() and not receipt.is_symlink():
                    path.unlink()
                    continue
                state['last_attempt'] = now
                digest = sender(config, path.name, read_bytes(path, MAX_BYTES))
                # Persist receipt before unlinking. A crash at any step cannot
                # cause lost work or duplicate server records.
                sent_at = datetime.now(timezone.utc).isoformat(timespec='seconds')
                write_json(receipt, {'sha256': digest, 'sent_at': sent_at})
                path.unlink()
                state.update(last_success=sent_at, last_name=path.name, failures=0,
                             error=None, next_retry=0)
                # Preserve partial progress if the following request is interrupted.
                if path != batch[-1]:
                    write_json(root / 'sharing-status.json', state)
            state.update(failures=0, error=None, next_retry=0)
        except (OSError, SharingError) as error:
            previous = state.get('failures')
            failures = min(previous + 1, 10) if type(previous) is int and previous >= 0 else 1
            reason = str(error) if isinstance(error, SharingError) else 'local_io_error'
            ceiling = 300 if reason in NETWORK_ERRORS else 3600
            state.update(failures=failures, error=reason,
                         next_retry=now + min(60 * 2 ** (failures - 1), ceiling))
        state['queued'] = len(queued(root))
        write_json(root / 'sharing-status.json', state)
    finally:
        os.close(fd)


def bounded_send(config, name, content):
    """Linux worker main thread only. Also bound DNS and slow partial responses."""
    import signal

    def timeout(*_):
        raise TimeoutError()

    previous = signal.signal(signal.SIGALRM, timeout)
    signal.alarm(14)
    try:
        return send(config, name, content)
    except TimeoutError:
        raise SharingError('connection_timeout') from None
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory', type=Path, default=directory())
    parser.add_argument('--trigger', choices=('timer', 'event', 'manual'), default='timer')
    args = parser.parse_args()
    try:
        upload_pending(args.directory, trigger=args.trigger, sender=bounded_send)
    except (OSError, SharingError, ValueError, TypeError):
        raise SystemExit(1)
