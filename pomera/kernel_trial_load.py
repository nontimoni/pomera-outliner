"""DM200 single-boot loader. Standard library only. No network, shell or user paths.

The menu runner pins and passes this source together with live_fdt.py. Only
constant-size, digest-checked inputs follow the source on stdin. Run in isolated
mode with sudo, never as an installed setuid program or an autostart entry.
"""
import ctypes
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import tempfile

if __package__:
    from .live_fdt import check

NORMAL = '6.18.63-g949ac8dac477'
RELEASE = '6.18.63-pomera-diag1'
SIZE = 21395057
ARCHIVE = 'e9378c7a2edce1470e20525834bfd5c98a3d3e9061e005809eb02f556983060c'
IMAGE = '97b76e18c5e6a8414d73e54f5c3fe5177c4d677feedf4e629021446ad2612ca9'
TOOL_SIZE = 133300
TOOL = 'a0865109d6286c17a2e23d59b489cf24974435a27a5a534209ac56b78de58d2d'
HELPER = '4f067a6edb0fe0f71961f23bb85604edc4276f8510af5921f4739c11a559a9cc'
PREVIOUS = {'db5ba65908fd18540de962e009ed881d1070f856fae02727c2534060d5c1377c',
            '1650f579ea33f4feb16acb27e01269b8f176f9504f8ee738690005fa98a6df54',
            '66333ce340b920f407bbfc9664468908a1a969419befb0b4d3b72d5d96043263',
            '57c30f2d9ac670ae0c4a5165216e9e9ad901fd68ecee8421016c6f73cd86bc11'}
SERVICE = 'pomera-diag1-check.service'
UNIT = Path('/etc/systemd/system') / SERVICE
TRACE = Path('/usr/local/lib/pomera-outliner/suspend_trace.py')
DATA = Path('/var/lib/pomera-suspend-trace')
HOOK = Path('/usr/lib/systemd/system-sleep/pomera-suspend-trace')
MODULES = Path('/lib/modules')
SYS, PROC = Path('/sys'), Path('/proc')
CTL = '/usr/bin/systemctl'
ENV = {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C', 'LC_ALL': 'C'}
UNIT_CONTENT = (f"""[Unit]
Description=Check DM200 histogram support on the requested trial boot
ConditionKernelVersion={RELEASE}
ConditionKernelCommandLine=pomera.trial
After=local-fs.target
Before=display-manager.service

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 -I -S {TRACE} --check-trial-boot
TimeoutStartSec=25
UMask=0077
""").encode()
EXPECTED_HOOK = (b'#!/bin/sh\n# Managed by Pomera suspend trace\n'
                 b'exec /usr/bin/timeout --signal=TERM --kill-after=2s 15s '
                 b'/usr/bin/python3 -I /usr/local/lib/pomera-outliner/suspend_trace.py --hook "$1" "$2"\n')


class Stop(Exception):
    pass


def demand(ok, reason):
    if not ok:
        raise Stop(reason)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def trusted(path, folder=False):
    s = path.lstat()
    demand(s.st_uid == 0 and not s.st_mode & 0o022 and
           (stat.S_ISDIR(s.st_mode) if folder else stat.S_ISREG(s.st_mode)),
           'ownership')


def secured_directory(path):
    # Debian may map /lib to /usr/lib. Check the resolved hierarchy too.
    resolved = path.resolve(strict=True)
    for component in (resolved, *resolved.parents):
        trusted(component, folder=True)
    return resolved


def path_text(path):
    return path.read_text(encoding='ascii').strip()


def root_name():
    rows = [s.split() for s in (PROC / 'self/mountinfo').read_bytes().splitlines()]
    roots = [x for x in rows if len(x) > 6 and x[4] == b'/']
    demand(len(roots) == 1, 'sd_root')
    row = roots[0]
    demand(row[3] == b'/' and row[row.index(b'-')+1] == b'ext4' and
           b'rw' in row[5].split(b',') and re.fullmatch(rb'\d+:\d+', row[2]), 'sd_root')
    block = (SYS / 'dev/block' / row[2].decode()).resolve(strict=True)
    demand(block.is_relative_to((SYS / 'devices').resolve()) and
           block.name == 'mmcblk1p2' and path_text(block / 'partition') == '2' and
           path_text(block.parent / 'device/type') == 'SD', 'sd_root')
    return '/dev/' + block.name


def arguments(cmdline, root, session):
    # Keep the installed system's boot arguments, except hibernation on this
    # kernel. Do not attempt to restore a different kernel's hibernation image.
    demand(re.fullmatch(r'[0-9]{8}-[0-9]{6}-[0-9a-f]{12}', session), 'session')
    args = cmdline.decode('ascii').split()
    demand(b'"' not in cmdline and b"'" not in cmdline and
           all(32 <= b < 127 for b in cmdline) and
           [a for a in args if a.startswith('root=')] == ['root=' + root] and
           not any(a == '--' or a.startswith(('init=', 'initrd=', 'rdinit=', 'systemd.run=',
                   'systemd.unit=', 'pomera.trial=', 'systemd.wants=', 'kexec=')) for a in args),
           'bootargs')
    args = [a for a in args if a not in ('resumewait', 'noresume', 'nohibernate')
            and not a.startswith(('resume=', 'resume_offset=', 'resumedelay=', 'panic='))]
    args += ['nohibernate', 'panic=10', 'pomera.trial=' + session, 'systemd.wants=' + SERVICE]
    result = ' '.join(args)
    demand(len(result) < 1024, 'bootargs')
    return result


def supplies():
    power = SYS / 'class/power_supply'
    demand(path_text(power / 'BATTERY/present') == '1', 'power')
    capacity = int(path_text(power / 'BATTERY/capacity'))
    demand(30 <= capacity <= 100, 'power')
    charge = int(path_text(power / 'BATTERY/charge_now'))
    demand(800000 <= charge <= 5000000, 'power')
    mem = re.search(rb'^MemAvailable:\s+(\d+) kB$', (PROC / 'meminfo').read_bytes(), re.M)
    demand(mem and int(mem[1]) >= 96 * 1024, 'memory')


def loaded():
    return path_text(SYS / 'kernel/kexec_loaded')


def conditions(session):
    demand(os.uname().release == NORMAL and os.uname().machine == 'armv7l', 'platform')
    demand((SYS / 'firmware/devicetree/base/model').read_bytes() ==
           b'King Jim Pomera DM200\0', 'platform')
    demand(loaded() == '0' and path_text(PROC / 'sys/kernel/kexec_load_disabled') == '0', 'occupied')
    cpus = SYS / 'devices/system/cpu'
    demand(path_text(cpus / 'possible') == '0-3' and
           all(path_text(cpus / f'cpu{i}/online') in ('0', '1') for i in range(1, 4)), 'cpu')
    supplies()
    cmdline = (PROC / 'cmdline').read_bytes().rstrip(b'\n')
    with (SYS / 'firmware/fdt').open('rb') as fp:
        tree = fp.read(1024 * 1024 + 1)
    info = check(tree, cmdline)
    demand(info['model_matches'] and info['cmdline_matches'] and info['initrd_markers'] == 0,
           'tree')
    return tree, arguments(cmdline, root_name(), session)


def call(argv, timeout=15):
    return subprocess.run(argv, cwd='/', env=ENV, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=timeout)


def system_ready():
    demand(path_text(PROC / '1/comm') == 'systemd' and
           Path('/usr/lib/systemd/system-generators/systemd-debug-generator').is_file(), 'systemd')
    for name in ('kexec.target', 'systemd-kexec.service'):
        r = call([CTL, 'show', '--property=LoadState', '--value', name])
        demand(r.returncode == 0 and r.stdout.strip() == b'loaded', 'systemd')
    r = call([CTL, '--version'])
    demand(r.returncode == 0 and r.stdout.startswith(b'systemd ') and
           int(r.stdout.split()[1]) >= 252, 'systemd')


def receive(stream, out, size, expected):
    dig = hashlib.sha256()
    with out.open('xb') as dest:
        while size:
            buf = stream.read(min(size, 131072))
            demand(buf, 'package')
            dest.write(buf)
            dig.update(buf)
            size -= len(buf)
    demand(dig.hexdigest() == expected, 'package')


def extract(path, directory):
    """Read a pinned tar stream. Never honor archive ownership, modes or links."""
    manifest = {}
    total = 0
    with tarfile.open(path, mode='r|gz') as archive:
        for item in archive:
            name = item.name
            parts = name.split('/')
            demand(item.isreg() and 0 < item.size <= 10*1024*1024 and
                   name not in manifest and len(manifest) < 1056 and len(name) <= 255 and
                   (name == 'zImage' or (parts[0] == 'modules' and len(parts) > 1)) and
                   all(re.fullmatch(r'[A-Za-z0-9_+.-]+', p) and p not in ('.', '..')
                       for p in parts), 'archive')
            target = directory / name
            target.parent.mkdir(exist_ok=True, parents=True)
            dig = hashlib.sha256()
            with archive.extractfile(item) as src, target.open('xb') as dest:
                for buf in iter(lambda: src.read(131072), b''):
                    total += len(buf)
                    demand(total <= 44753690, 'archive')
                    dest.write(buf)
                    dig.update(buf)
            manifest[name] = dig.hexdigest()
    demand(total == 44753690 and len(manifest) == 1056 and manifest.pop('zImage', None) == IMAGE
           and 'modules/modules.dep.bin' in manifest and
           sum(k.endswith('.ko') for k in manifest) == 1041, 'archive')
    return {k[len('modules/'):]: v for k, v in manifest.items()}


def check_modules(target, manifest):
    trusted(target, folder=True)
    found = {}
    for path in target.rglob('*'):
        if path.is_dir():
            trusted(path, folder=True)
        else:
            trusted(path)
            key = path.relative_to(target).as_posix()
            demand(key in manifest and path.stat().st_size <= 10*1024*1024, 'modules')
            found[key] = sha(path.read_bytes())
    demand(found == manifest, 'modules')


def install_modules(directory, target, manifest):
    if not os.path.lexists(target):
        staged = directory / 'modules'
        for child in staged.rglob('*'):
            child.chmod(0o755 if child.is_dir() else 0o644)
        staged.chmod(0o755)
        check_modules(staged, manifest)
        # RENAME_NOREPLACE, including if an empty destination just appeared.
        rename = ctypes.CDLL(None, use_errno=True).renameat2
        demand(rename(-100, os.fsencode(staged), -100, os.fsencode(target), 1) == 0, 'modules')
    check_modules(target, manifest)


def put(path, data, mode, replace=False):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as buf:
        tmp = Path(buf.name)
        try:
            buf.write(data)
            buf.flush()
            os.fchmod(buf.fileno(), mode)
            os.fsync(buf.fileno())
            if replace:
                os.replace(tmp, path)
            else:
                os.link(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def same_or_absent(path, data):
    if not os.path.lexists(path):
        return False
    trusted(path)
    demand(path.stat().st_size == len(data) and path.read_bytes() == data, 'conflict')
    return True


def inspect_install(uid):
    for directory in (DATA, UNIT.parent, TRACE.parent, HOOK.parent):
        secured_directory(directory)
    for path in (TRACE, HOOK, DATA/'lock', DATA/'config.json'):
        trusted(path)
    demand(not os.path.lexists(DATA / 'pending.json') and
           json.loads((DATA/'config.json').read_bytes()) == {'uid': uid}, 'trace_busy')
    demand(HOOK.read_bytes() == EXPECTED_HOOK and os.access(HOOK, os.X_OK), 'hook')
    demand(sha(TRACE.read_bytes()) in PREVIOUS | {HELPER}, 'helper')
    same_or_absent(UNIT, UNIT_CONTENT)
    for base in (Path('/etc/systemd/system'), Path('/run/systemd/system'),
                 Path('/usr/lib/systemd/system'), Path('/usr/local/lib/systemd/system')):
        demand(not os.path.lexists(base/(SERVICE+'.d')), 'conflict')
        if base != UNIT.parent:
            demand(not os.path.lexists(base/SERVICE), 'conflict')


def install_check(helper):
    demand(sha(helper) == HELPER, 'helper')
    old = TRACE.read_bytes()
    if sha(old) != HELPER:
        demand(sha(old) in PREVIOUS, 'helper')
        backup = DATA / ('before-diag1-' + sha(old)[:12] + '.py')
        if not same_or_absent(backup, old):
            put(backup, old, 0o600)
        put(TRACE, helper, 0o755, replace=True)
    if not same_or_absent(UNIT, UNIT_CONTENT):
        put(UNIT, UNIT_CONTENT, 0o644)
    demand(sha(TRACE.read_bytes()) == HELPER and UNIT.read_bytes() == UNIT_CONTENT, 'helper')


def handoff(tool, image, tree, cmdline):
    # The caller holds the recorder and trial locks. No --force, -e, bootloader
    # writes, auto-selection of a kernel by systemctl, or implicit shutdown.
    demand(loaded() == '0' and path_text(PROC/'sys/kernel/kexec_load_disabled') == '0', 'occupied')
    command = [str(tool), '-c', '-l', '--type=zImage', '--image-size=0x04000000',
               '--dtb=' + str(tree), '--append=' + cmdline, str(image)]
    try:
        result = call(command, 45)
    except subprocess.TimeoutExpired as exc:
        raise Stop('load_uncertain') from exc
    demand(result.returncode == 0, 'load')
    try:
        demand(loaded() == '1', 'load_state')
        # kexec now owns copies. Drop transient copies before systemd starts
        # unmounting filesystems. Keep the tool for rollback on job rejection.
        tree.unlink()
        image.unlink()
        # Use systemd's normal kexec transaction. Never invoke an immediate jump.
        result = call([CTL, '--no-block', '--job-mode=replace-irreversibly',
                       'start', 'kexec.target'], 25)
        demand(result.returncode == 0, 'shutdown')
    except BaseException:
        # Only our own confirmed successful load permits any unload attempt.
        try:
            state = loaded()
            if state == '1':
                demand(call([str(tool), '-c', '-u']).returncode == 0, 'unload')
            demand(loaded() == '0', 'unload')
        except (OSError, subprocess.SubprocessError, Stop) as exc:
            raise Stop('unload') from exc
        raise


def apply(session, stream):
    uid = int(os.environ.get('SUDO_UID', '0'))
    demand(os.geteuid() == 0 and uid > 0 and sys.flags.isolated and sys.flags.no_site, 'user')
    os.chdir('/')
    os.umask(0o077)
    tree, cmdline = conditions(session)
    system_ready()
    inspect_install(uid)
    base = secured_directory(MODULES)
    demand(shutil.disk_usage(base).free >= 128*1024**2, 'space')
    with (DATA / 'lock').open('r') as guard, \
            tempfile.TemporaryDirectory(prefix='.pomera-diag1-', dir=base) as tmp, \
            tempfile.TemporaryDirectory(prefix='pomera-dtb-', dir='/run') as private:
        fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        inspect_install(uid)
        stage = Path(tmp)
        tool, packed, live = stage/'kexec', stage/'diag1.tgz', Path(private)/'live.dtb'
        receive(stream, tool, TOOL_SIZE, TOOL)
        receive(stream, packed, SIZE, ARCHIVE)
        helper = stream.read(128*1024+1)
        demand(sha(helper) == HELPER, 'helper')
        tool.chmod(0o700)
        version = call([str(tool), '--version'])
        demand(version.returncode == 0 and version.stdout.strip() == b'kexec-tools 2.0.29', 'tool')
        manifest = extract(packed, stage)
        packed.unlink()
        live.write_bytes(tree)
        demand(live.read_bytes() == tree, 'tree')
        install_modules(stage, base / RELEASE, manifest)
        install_check(helper)
        os.sync()
        demand(conditions(session) == (tree, cmdline), 'changed')
        demand(sha((stage/'zImage').read_bytes()) == IMAGE, 'package')
        system_ready()
        print('照合完了。通常の終了処理を経て試験用カーネルに移ります。', flush=True)
        # Do not leave a staged kernel behind on Ctrl-C or a terminal hangup.
        for sig in (signal.SIGINT, signal.SIGHUP, signal.SIGTERM):
            signal.signal(sig, signal.SIG_IGN)
        handoff(tool, stage/'zImage', live, cmdline)


def main():
    try:
        apply(sys.argv[1], sys.stdin.buffer)
        return 0
    except Stop as error:
        print('POMERA-TRIAL-STOP', error.args[0], flush=True)
    except (OSError, tarfile.TarError, ValueError, EOFError, subprocess.SubprocessError,
            IndexError, AttributeError, KeyError, TypeError):
        print('POMERA-TRIAL-STOP io', flush=True)
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
