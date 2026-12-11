"""Read-only, bounded kernel feature report; no sudo, tracing or sleep."""
from datetime import datetime, timezone
import fcntl
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import signal

if __package__:
    from . import __version__, suspend_trace as trace, wake_upload as sharing
else:
    from __init__ import __version__
    import suspend_trace as trace
    import wake_upload as sharing

PROTOCOL = 1
MAX_CONFIG = 2 * 1024 * 1024
OPTIONS = ('CONFIG_HIST_TRIGGERS', 'CONFIG_EVENT_TRACING', 'CONFIG_TRACING',
           'CONFIG_FTRACE', 'CONFIG_IKCONFIG', 'CONFIG_IKCONFIG_PROC')
BOOT_ID = Path('/proc/sys/kernel/random/boot_id')
PROC_CONFIG = Path('/proc/config.gz')
BOOT = Path('/boot')


def parse_config(raw):
    text = raw.decode('ascii')
    values = {key: None for key in OPTIONS}
    seen = set()
    for line in text.splitlines():
        for key in OPTIONS:
            value = None
            if line == '# ' + key + ' is not set':
                value = 'n'
            elif line.startswith(key + '='):
                value = line[len(key) + 1:]
                if value not in ('y', 'm', 'n'):
                    raise ValueError('invalid_value')
            if value is not None:
                if key in seen:
                    raise ValueError('duplicate_option')
                seen.add(key)
                values[key] = value
    return values


def inspect_config(kernel):
    """A /boot filename match alone never proves the running build's config."""
    reports = []
    candidates = [('proc_config', PROC_CONFIG, True, 'running_kernel')]
    if re.fullmatch(r'[A-Za-z0-9_.+-]{1,128}', kernel):
        candidates.append(('boot_config', BOOT / ('config-' + kernel), False,
                           'release_filename_only'))
    for source, path, compressed, association in candidates:
        item = dict(source=source, association=association)
        try:
            opener = gzip.open if compressed else open
            with opener(path, 'rb') as stream:
                raw = stream.read(MAX_CONFIG + 1)
            if len(raw) > MAX_CONFIG:
                item.update(status='unavailable', reason='size_limit', errno=None)
            else:
                values = parse_config(raw)
                item.update(status='read', options=values,
                            complete=all(v is not None for v in values.values()))
        except OSError as error:
            item.update(status='unavailable', reason='read_error', errno=error.errno)
        except (EOFError, ValueError):
            item.update(status='unavailable', reason='invalid_config', errno=None)
        reports.append(item)
        if item.get('status') == 'read' and item.get('complete') and compressed:
            break
    return reports


def collect(root):
    root = sharing.private_dir(root)
    session = trace.current_session(root)
    if not session:
        return None
    kernel = os.uname().release
    try:
        boot = BOOT_ID.read_text().strip()
    except OSError:
        return None  # Cannot safely deduplicate different boots.
    if not re.fullmatch(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', boot):
        return None
    token = hashlib.sha256(boot.encode()).hexdigest()[:12]
    dest = root / f'incident-{session}k{PROTOCOL}-{token}.jsonl'
    fd = os.open(root / 'kernel-config.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if dest.exists() or sharing.is_preserved(dest):
            return dest
        report = dict(event='kernel_config', protocol=PROTOCOL, utc=datetime.now(timezone.utc).isoformat(),
                      app_version=__version__, session=session, boot_id=boot, kernel=kernel,
                      sources=inspect_config(kernel))
        marker = dict(event='observation_marker', source='automatic_kernel_config',
                      utc=report['utc'], incident=dest.name)
        trace.atomic(dest, ''.join(json.dumps(x) + '\n' for x in (marker, report)).encode())
    return dest


def main():
    # The editor launches this fresh process even if an older recorder is alive.
    # Keep the user's existing opt-in and active study; never create a session.
    if __package__:
        from . import wake_service
    else:
        import wake_service
    if not wake_service.supported() or not wake_service.enabled():
        return
    def timeout(*_):
        raise TimeoutError()
    signal.signal(signal.SIGALRM, timeout)
    signal.alarm(10)
    try:
        collect(wake_service.log_directory())
    except (OSError, ValueError, trace.TraceError, sharing.SharingError):
        pass  # The existing recorder retries queueing a completed bundle.
    finally:
        signal.alarm(0)


if __name__ == '__main__':
    main()
