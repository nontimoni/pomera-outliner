"""One explicit boot into the DM200 diagnostic kernel. Never run from startup."""
from datetime import datetime, timezone
import fcntl
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import resource
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from urllib.request import build_opener

from . import __version__, kernel_trial_load as loader, kernel_trial_setup as setup
from . import kernel_trial_readiness as ready, suspend_trace as trace
from . import wake_service, wake_upload as sharing

REVISION = '226bd930b37cc9a6e37606af937256cbba68a29a'
BASE = 'https://raw.githubusercontent.com/nontimoni/pomera-outliner/' + REVISION + '/'
PART_SIZE = 4 * 1024 * 1024
PARTS = (
    'dff9a8ee72bad953485240a35b13333857f4e2735f8ce6dc42f91eeeca7e03e4',
    '1666c9d7e9f036c34e34b93c334747f575d9f3918f0854b22bca94303c56d9c7',
    '7d04048b4110303c11cb49022349fc13c1286f5052ce05e8d79db6041bcd89e8',
    '27347a9de733e87861ca2848def0d9286b5e787365011857e3757971304f1f27',
    '0b37325e9bb1c0a3a17ab1460e0fd952721ccc737df2bc74f61625e08556f855',
    '39d8dc488afc1db77429faacb5cedf2be2a4d73667492e0ca3d076d18c69fef8',
)
SOURCE_SHA = 'b4307dc9d2ed45b42225886d92e13e6298c59fdd2d2cce21817ae0284c9254b4'
# sudo reads the password on the terminal. The isolated interpreter reads only a
# pinned local program (no imports from the checkout) and fixed, verified data.
BOOTSTRAP = """import sys, hashlib
src = sys.stdin.buffer.read({length})
if hashlib.sha256(src).hexdigest() != '{digest}':
    raise SystemExit(2)
exec(compile(src, '<dm200-trial>', 'exec'))
"""
PENDING = 'trial-boot-pending.json'
BACKUPS = Path.home() / '.local/share/pomera-outliner/trial-backups'
ERRORS = {
    'occupied': '既存のロード、禁止設定、または状態不明のため中止しました。',
    'platform': '対応する通常カーネルで起動したDM200専用です。',
    'session': '自動記録と電池測定の状態を確認できません。',
    'power': '電池の残量を確認できないか、残量が不足しています。充電後にお試しください。',
    'memory': '空きメモリーが不足しています。',
    'space': '保存先の空き容量が不足しています。',
    'systemd': '通常の終了処理を確認できません。',
    'network': 'ダウンロードが中断しました。取得済みの部分は次回利用できます。',
    'package': 'ファイルの照合に失敗しました。',
    'helper': '既存の休止記録プログラムの版を確認できません。',
    'modules': '試験専用のモジュールを照合できません。',
    'authorization': '管理者の認証または点検を完了できませんでした。',
    'load': 'カーネルをメモリーに読み込めませんでした。',
    'shutdown': '再起動の依頼に失敗しました。試験用のロードを解除しました。',
    'unload': 'ロードの解除を確認できません。再起動せず、通常の電源オフを選んでください。',
    'load_uncertain': 'ロードの成否が不明です。再起動せず、通常の電源オフを選んでください。',
    'io': '必要なファイルまたは端末の状態を確認できませんでした。',
}
for _code in ('user', 'cpu', 'tree', 'bootargs', 'sd_root', 'hook', 'ownership', 'archive',
              'changed', 'trace_busy', 'conflict', 'tool', 'load_state'):
    ERRORS[_code] = '安全に切り替える条件を確認できませんでした。'


def backup(tabs):
    """Called only after saving every tab. No manuscript data in the outbox."""
    base = sharing.private_dir(BACKUPS)
    target = Path(tempfile.mkdtemp(prefix=datetime.now().strftime('%Y%m%d-%H%M%S-'), dir=base))
    for index, state in enumerate(tabs):
        obj = state.outline.to_dict()
        type(state.outline).from_dict(obj)
        data = json.dumps(obj, ensure_ascii=False, allow_nan=False).encode()
        copy = target / f'{index+1:03d}.json'
        trace.atomic(copy, data)
        if copy.read_bytes() != data:
            raise OSError('backup')
    return target


def fetch_part(index, cache, opener):
    name = f'diag1.part{index}'
    url, dest = BASE + name, cache/name
    size = min(PART_SIZE, loader.SIZE - index * PART_SIZE)
    try:
        data = sharing.read_bytes(dest, size)
        if len(data) == size and loader.sha(data) == PARTS[index]:
            return data
    except FileNotFoundError:
        pass
    for attempt in range(3):
        try:
            with opener.open(url, timeout=30) as reply:
                loader.demand(reply.status == 200 and reply.geturl() == url, 'network')
                data = reply.read(size+1)
            if len(data) < size:
                raise OSError('partial')
            loader.demand(len(data) == size and loader.sha(data) == PARTS[index], 'package')
            trace.atomic(dest, data)
            return data
        except (OSError, http.client.HTTPException) as error:
            if attempt == 2:
                raise loader.Stop('network') from error
            time.sleep(attempt + 1)


def make_input(fp, cache):
    local = Path(__file__).resolve().parent
    source = (local/'live_fdt.py').read_bytes() + (local/'kernel_trial_load.py').read_bytes()
    helper = (local/'suspend_trace.py').read_bytes()
    loader.demand(loader.sha(source) == SOURCE_SHA and loader.sha(helper) == loader.HELPER, 'helper')
    binary = setup.verify_tool(setup.CACHE/'kexec')
    fp.write(source)
    fp.write(binary)
    digest = hashlib.sha256()
    opener = build_opener(sharing.NoRedirect())
    for i in range(len(PARTS)):
        print(f'試験用ファイルを確認中　{i+1}/{len(PARTS)}', flush=True)
        data = fetch_part(i, cache, opener)
        fp.write(data)
        digest.update(data)
    loader.demand(digest.hexdigest() == loader.ARCHIVE, 'package')
    fp.write(helper)
    fp.seek(0)
    return BOOTSTRAP.format(length=len(source), digest=SOURCE_SHA)


def new_id():
    return datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S-') + secrets.token_hex(6)


def authorize(root):
    """One-use local ticket. A desktop restoring terminal argv must not reboot."""
    boot = ready.boot_id()
    name = new_id()
    sharing.write_json(root/'trial-request.json',
                       dict(boot=boot, trial=name, created=time.monotonic()))
    return name


def consume(root, name):
    path = root/'trial-request.json'
    info = sharing.read_json(path)
    loader.demand(trace.SESSION.fullmatch(name) and info['trial'] == name and
                  ready.boot_id() == info['boot'] and 0 <= time.monotonic()-info['created'] <= 90,
                  'session')
    path.unlink()
    return info['boot']


def revoke(root, name):
    """A failed terminal launch must not leave a usable request."""
    path = root / 'trial-request.json'
    try:
        if sharing.read_json(path).get('trial') == name:
            path.unlink()
    except (OSError, AttributeError, sharing.SharingError):
        pass


def record(root, session, boot, status, **fields):
    if not wake_service.enabled() or not trace.current_session(root):
        return
    assert trace.SESSION.fullmatch(session)
    dest = root/f'incident-{session}b1-{status}.jsonl'
    if not sharing.NAME.fullmatch(dest.name):
        raise ValueError('invalid_name')
    if not dest.exists() and not sharing.is_preserved(dest):
        stamp = datetime.now(timezone.utc).isoformat(timespec='milliseconds')
        report = dict(event='kernel_trial_boot', protocol=1, session=session, boot_id=boot,
                      app_version=__version__, utc=stamp, kernel=os.uname().release,
                      status=status, **fields)
        marker = dict(event='observation_marker', source='automatic_kernel_trial_boot',
                      utc=stamp, incident=dest.name)
        trace.atomic(dest, ''.join(json.dumps(x)+'\n' for x in (marker, report)).encode())
    if dest.exists():
        sharing.enqueue(dest)


def state():
    battery = Path('/sys/class/power_supply/BATTERY')
    try:
        charge = int((battery/'charge_now').read_text())
        meter = (battery/'present').read_text().strip() == '1' and 0 <= charge <= 5000000
    except (OSError, ValueError):
        meter = None
    try:
        wifi = any((x/'wireless').is_dir() or (x/'phy80211').exists()
                   for x in Path('/sys/class/net').iterdir())
    except OSError:
        wifi = None
    check = trace.read_preflight()
    return dict(modules_index=(loader.MODULES/loader.RELEASE/'modules.dep.bin').is_file(),
                wifi_driver=Path('/sys/module/brcmfmac').is_dir(),
                wifi_interface=wifi, battery_counter=meter,
                histogram_check=check.get('status') if check else None)


def observe_boot(root):
    """Only records facts. No privileges, downloads, loads or shutdowns here."""
    try:
        pending = sharing.read_json(root/PENDING)
    except FileNotFoundError:
        return
    trial = pending['trial']
    boot = ready.boot_id()
    if (not trace.SESSION.fullmatch(trial) or not ready.BOOT_RE.fullmatch(pending['boot'])
            or boot == pending['boot'] or not trace.current_session(root)):
        return
    if os.uname().release == loader.RELEASE and trace.trial_session() == trial:
        status = 'observed'
        observations = state()
    else:
        status = 'normal' if os.uname().release == loader.NORMAL else 'other'
        observations = {}
    if ready.boot_id() != boot:
        return
    # The first trial cycle may finish just before reboot, before a p report
    # or a desktop import exists. Retain its ID without touching the p history.
    history = root / f'trial-history-{trial}.json'
    if not history.exists():
        sharing.write_json(history, {'protocol': 1})
    record(root, trial, boot, status, **observations)
    if status != 'observed':
        (root/PENDING).unlink(missing_ok=True)


def launch(root, trial, boot):
    loader.demand(wake_service.supported() and wake_service.enabled() and
                  trace.current_session(root) and os.geteuid() != 0, 'session')
    loader.demand(os.uname().release == loader.NORMAL, 'platform')
    loader.demand(setup.prerequisites() is None, 'platform')
    loader.supplies()
    cache = sharing.private_dir(setup.CACHE.parent/'diag1')
    loader.demand(shutil.disk_usage(cache).free >= 96*1024**2, 'space')
    if setup.prepare_tool().get('status') != 'version_checked':
        raise loader.Stop('tool')
    with tempfile.TemporaryFile(dir=cache) as stream:
        bootstrap = make_input(stream, cache)
        loader.demand(ready.boot_id() == boot and trace.current_session(root) and
                      wake_service.enabled(), 'changed')
        loader.supplies()
        sharing.write_json(root/PENDING, dict(trial=trial, boot=boot))
        os.sync()
        print('ファイルを照合しました。Linuxのパスワードを求められたら入力してください。', flush=True)
        result = subprocess.run(['/usr/bin/sudo', '-k', '--', '/usr/bin/python3', '-I', '-S',
                                 '-c', bootstrap, trial], stdin=stream, stdout=subprocess.PIPE,
                                cwd='/', env=setup.ENV, check=False)
        if result.returncode != 0:
            match = re.search(rb'(?m)^POMERA-TRIAL-STOP ([a-z_]+)$', result.stdout)
            reason = match[1].decode() if match else 'authorization'
            raise loader.Stop(reason if reason in ERRORS else 'io')
    print('試験起動を依頼しました。蓋を開けたままお待ちください。', flush=True)


def main():
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    if len(sys.argv) != 2 or os.geteuid() == 0:
        return 1
    trial = sys.argv[1]
    root = wake_service.log_directory()
    with open(__file__, 'rb') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            boot = consume(root, trial)
        except (OSError, ValueError, KeyError, TypeError, sharing.SharingError, loader.Stop):
            return 1
        try:
            launch(root, trial, boot)
            return 0
        except loader.Stop as error:
            reason = error.args[0]
        except (OSError, ValueError, trace.TraceError, sharing.SharingError, subprocess.SubprocessError):
            reason = 'io'
        print(ERRORS[reason] + ' (' + reason + ')', flush=True)
        try:
            if sharing.read_json(root/PENDING).get('trial') == trial:
                (root/PENDING).unlink()
        except (OSError, AttributeError, sharing.SharingError):
            pass
        try:
            record(root, trial, boot, 'blocked', reason=reason)
        except (OSError, ValueError, trace.TraceError, sharing.SharingError):
            pass
        time.sleep(8)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
