"""Read-only prerequisites for a one-boot kernel trial. Never load or boot it."""
from datetime import datetime, timezone
import fcntl
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import stat
import struct

from . import __version__, suspend_trace as trace, wake_upload as sharing

PROTOCOL = 1
SYS = Path('/sys')
PROC = Path('/proc')
TOOLS = (Path('/usr/sbin/kexec'), Path('/sbin/kexec'))
BOOT_RE = re.compile(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\Z')


def read_value(path, allowed, limit=256):
    try:
        with path.open('rb') as stream:
            raw = stream.read(limit + 1)
        if len(raw) > limit:
            return dict(status='unavailable', reason='size_limit', errno=None)
        value = raw.decode('ascii').strip('\x00\n ')
        if value not in allowed:
            raise ValueError()
        return dict(status='read', value=value)
    except OSError as error:
        return dict(status='unavailable', reason='read_error', errno=error.errno)
    except (ValueError, UnicodeError):
        return dict(status='unavailable', reason='invalid_value', errno=None)


def running_config():
    keys = ('CONFIG_KEXEC', 'CONFIG_HOTPLUG_CPU')
    try:
        with gzip.open(PROC / 'config.gz', 'rb') as stream:
            raw = stream.read(2 * 1024 * 1024 + 1)
        if len(raw) > 2 * 1024 * 1024:
            return dict(status='unavailable', reason='size_limit', errno=None)
        values = {key: None for key in keys}
        for key in keys:
            found = []
            for line in raw.decode('ascii').splitlines():
                if line == '# ' + key + ' is not set':
                    found.append('n')
                elif line.startswith(key + '='):
                    found.append(line[len(key) + 1:])
            if len(found) > 1 or any(x not in ('y', 'm', 'n') for x in found):
                raise ValueError()
            if found:
                values[key] = found[0]
        return dict(status='read', association='running_kernel', options=values)
    except OSError as error:
        return dict(status='unavailable', reason='read_error', errno=error.errno)
    except (ValueError, EOFError):
        return dict(status='unavailable', reason='invalid_config', errno=None)


def live_fdt_header():
    # Do not send DTB contents, which may contain device addresses and bootargs.
    try:
        with (SYS / 'firmware/fdt').open('rb') as stream:
            raw = stream.read(40)
        if len(raw) != 40:
            raise ValueError()
        magic, total, off_struct, off_strings, off_rsv, version, compatible, _, strings, tree = struct.unpack('>10I', raw)
        if (magic != 0xd00dfeed or not 40 <= total <= 1024 * 1024
                or version < 17 or compatible > 17
                or not 40 <= off_rsv < total or off_rsv % 8
                or not 40 <= off_struct < total or off_struct % 4
                or not 40 <= off_strings < total
                or off_struct + tree > total or off_strings + strings > total):
            raise ValueError()
        return dict(status='header_read', size=total, full_validation=False)
    except OSError as error:
        return dict(status='unavailable', reason='read_error', errno=error.errno)
    except ValueError:
        return dict(status='unavailable', reason='invalid_header', errno=None)


def root_device():
    # Mount paths, mount options, UUIDs and command lines are never reported.
    try:
        with (PROC / 'self/mountinfo').open('rb') as stream:
            raw = stream.read(128 * 1024 + 1)
        if len(raw) > 128 * 1024:
            return dict(status='unavailable', reason='size_limit', errno=None)
        roots = []
        for line in raw.decode('ascii').splitlines():
            fields = line.split()
            if len(fields) > 6 and fields[4] == '/':
                roots.append(fields)
        if len(roots) != 1:
            raise ValueError()
        fields = roots[0]
        if not re.fullmatch(r'[0-9]+:[0-9]+', fields[2]):
            raise ValueError()
        split = fields.index('-')
        fs = fields[split + 1]
        if fs != 'ext4':
            return dict(status='unsupported', reason='root_not_ext4')
        block = (SYS / 'dev/block' / fields[2]).resolve(strict=True)
        if not block.is_relative_to((SYS / 'devices').resolve()):
            raise ValueError()
        if not re.fullmatch(r'mmcblk[0-9]+p[0-9]+', block.name):
            return dict(status='unsupported', reason='root_not_mmc_partition')
        partition = read_value(block / 'partition', {str(x) for x in range(1, 17)})
        kind = read_value(block.parent / 'device/type', {'SD', 'MMC', 'SDIO'})
        return dict(status='read', filesystem=fs, partition=partition, media=kind)
    except OSError as error:
        return dict(status='unavailable', reason='read_error', errno=error.errno)
    except (ValueError, IndexError):
        return dict(status='unavailable', reason='invalid_mount_metadata', errno=None)


def tool_presence():
    found, errors = False, []
    for path in TOOLS:
        try:
            info = path.stat()
            if stat.S_ISREG(info.st_mode) and os.access(path, os.X_OK):
                found = True
        except FileNotFoundError:
            continue
        except OSError as error:
            errors.append(error.errno)
    return dict(present=True if found else (None if errors else False),
                errno=errors, executed=False)


def inspect():
    return dict(
        model=read_value(SYS / 'firmware/devicetree/base/model', {'King Jim Pomera DM200'}),
        kexec_loaded=read_value(SYS / 'kernel/kexec_loaded', {'0', '1'}),
        kexec_disabled=read_value(PROC / 'sys/kernel/kexec_load_disabled', {'0', '1'}),
        running_config=running_config(), live_fdt=live_fdt_header(),
        root=root_device(), kexec_tool=tool_presence(),
        status='observations_only', load_attempted=False, boot_tested=False)


def boot_id():
    with (PROC / 'sys/kernel/random/boot_id').open('r') as stream:
        boot = stream.read(128).strip()
    if not BOOT_RE.fullmatch(boot):
        raise ValueError('invalid_boot_id')
    return boot


def collect(root):
    root = sharing.private_dir(root)
    session = trace.current_session(root)
    if not session:
        return None
    boot = boot_id()
    token = hashlib.sha256(boot.encode()).hexdigest()[:12]
    dest = root / f'incident-{session}r{PROTOCOL}-{token}.jsonl'
    fd = os.open(root / 'kernel-trial-readiness.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if dest.exists() or sharing.is_preserved(dest):
            return dest
        data = inspect()
        if boot_id() != boot:
            return None
        report = dict(event='kernel_trial_readiness', protocol=PROTOCOL,
                      utc=datetime.now(timezone.utc).isoformat(), session=session,
                      boot_id=boot, kernel=os.uname().release, app_version=__version__,
                      observations=data)
        marker = dict(event='observation_marker', source='automatic_kernel_trial_readiness',
                      utc=report['utc'], incident=dest.name)
        trace.atomic(dest, ''.join(json.dumps(x) + '\n' for x in (marker, report)).encode())
    return dest


def main():
    from . import kernel_trial, wake_service
    if not wake_service.supported() or not wake_service.enabled():
        return
    def timeout(*_):
        raise TimeoutError()
    signal.signal(signal.SIGALRM, timeout)
    signal.alarm(10)
    try:
        try:
            kernel_trial.observe_boot(wake_service.log_directory())
        except (OSError, ValueError, KeyError, TypeError, trace.TraceError, sharing.SharingError):
            pass
        collect(wake_service.log_directory())
    except (OSError, ValueError, trace.TraceError, sharing.SharingError):
        pass
    finally:
        signal.alarm(0)


if __name__ == '__main__':
    main()
