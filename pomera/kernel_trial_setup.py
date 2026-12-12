"""Explicit DM200 preflight. Only a bounded read can run as root."""
from datetime import datetime, timezone
import fcntl
import hashlib
import http.client
import json
import os
from pathlib import Path
import resource
import stat
import subprocess
import tempfile
import time
import urllib.error
import urllib.request

from . import __version__, kernel_trial_readiness as ready, live_fdt
from . import suspend_trace as trace, wake_service, wake_upload as sharing

PROTOCOL = 1
DEB = 'kexec-tools_2.0.29-2_armhf.deb'
URL = 'https://deb.debian.org/debian/pool/main/k/kexec-tools/' + DEB
DEB_SIZE = 72348
DEB_SHA = '13be9d81d7c9d6741865a318f48a39acf5a37aaf018f449e4c633a1278fde58f'
TOOL_SIZE = 133300
TOOL_SHA = 'a0865109d6286c17a2e23d59b489cf24974435a27a5a534209ac56b78de58d2d'
VERSION = 'kexec-tools 2.0.29'
ENV = {'PATH': '/usr/bin:/bin', 'LC_ALL': 'C'}
CACHE = Path.home() / '.local/share/pomera-outliner/kexec-2.0.29-2-armhf'
FDT_READ = ('/usr/bin/sudo', '-k', '--', '/usr/bin/head', '-c',
            str(live_fdt.LIMIT + 1), '--', '/sys/firmware/fdt')
MESSAGES = {
    'model': 'DM200の機種情報を確認できません。',
    'root': '起動元がSDの第2区画（ext4）か確認できません。',
    'loaded_or_unknown': 'ロード済みのカーネルがあるか、状態が不明です。',
    'disabled_or_unknown': 'ロードが禁止されているか、状態が不明です。',
    'architecture': 'ARMv7・armhf環境を確認できません。',
    'privileged_read': '管理者権限での起動情報の読み取りに失敗しました。',
    'read': '起動情報を読み取れません。',
    'invalid_tree': '起動情報の構造を確認できません。',
    'cache': 'アプリ専用の保存先を確認できません。',
    'download': '取得に失敗しました。通信が戻ったら同じメニューから再試行できます。',
    'package': '取得した配布物を照合できません。展開を中止しました。',
    'extract': '実行ファイルの取り出しまたは照合に失敗しました。',
    'save': '実行ファイルを保存できません。',
    'verify': '保存済みのファイルを照合できません。上書きは行いません。',
    'version': 'kexecの版を確認できません。',
}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def failure(reason, exc=None):
    # Never forward exception text, stdout, stderr, or arbitrary paths.
    return dict(status='unavailable', reason=reason, errno=getattr(exc, 'errno', None))


def ordinary(argv, *, timeout=10):
    return subprocess.run(argv, cwd='/', env=ENV, timeout=timeout, check=True,
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL).stdout.strip()


def prerequisites():
    device = ready.inspect()
    root = device['root']
    if device['model'].get('value') != 'King Jim Pomera DM200':
        return 'model'
    if (root.get('filesystem') != 'ext4' or root.get('media', {}).get('value') != 'SD'
            or root.get('partition', {}).get('value') != '2'):
        return 'root'
    if device['kexec_loaded'].get('value') != '0':
        return 'loaded_or_unknown'
    if device['kexec_disabled'].get('value') != '0':
        return 'disabled_or_unknown'
    if os.uname().machine != 'armv7l':
        return 'architecture'
    try:
        if ordinary(['/usr/bin/dpkg', '--print-architecture']) != b'armhf':
            return 'architecture'
    except (OSError, subprocess.SubprocessError):
        return 'architecture'
    return None


def inspect_tree():
    access = 'user'
    try:
        with (ready.SYS / 'firmware/fdt').open('rb') as stream:
            data = stream.read(live_fdt.LIMIT + 1)
    except PermissionError:
        access = 'sudo'
        print('起動情報を読み取ります。パスワードを求められたらLinuxのものを入力してください。')
        try:
            # sudo reads its own password from the terminal. Never pipe it through Python.
            # -k keeps this request from refreshing a cached sudo credential.
            data = subprocess.run(FDT_READ, cwd='/', stdout=subprocess.PIPE,
                                  timeout=120, check=True).stdout
        except (OSError, subprocess.SubprocessError) as exc:
            return failure('privileged_read', exc)
    except OSError as exc:
        return failure('read', exc)
    try:
        with (ready.PROC / 'cmdline').open('rb') as stream:
            cmdline = stream.read(16385)
        cmdline = cmdline.rstrip(b'\n') if len(cmdline) <= 16384 else None
    except OSError:
        cmdline = None
    try:
        return dict(live_fdt.check(data, cmdline), access=access)
    except ValueError:
        return dict(failure('invalid_tree'), access=access)


def verify_tool(path):
    data = sharing.read_bytes(path, TOOL_SIZE)
    if len(data) != TOOL_SIZE or digest(data) != TOOL_SHA:
        raise ValueError()
    return data


def obtain():
    # Reuse a matching system copy if available. Never execute an unknown version.
    for path in ready.TOOLS:
        try:
            return verify_tool(path), None
        except (OSError, ValueError, sharing.SharingError):
            continue
    print('Debianからkexecを取得し、配布物と実行ファイルを照合します。')
    opener = urllib.request.build_opener(sharing.NoRedirect())
    try:
        with opener.open(URL, timeout=25) as response:
            if response.status != 200 or response.geturl() != URL:
                return None, failure('download')
            data = response.read(DEB_SIZE + 1)
    except urllib.error.HTTPError as exc:
        exc.close()
        return None, dict(failure('download'), http_status=exc.code)
    except (http.client.HTTPException, OSError) as exc:
        return None, failure('download', exc)
    if len(data) != DEB_SIZE or digest(data) != DEB_SHA:
        return None, failure('package')
    with tempfile.TemporaryDirectory(dir=CACHE) as temporary:
        directory = Path(temporary)
        archive = directory / DEB
        archive.write_bytes(data)
        extracted = directory / 'unpacked'
        # Extract the pinned archive as the desktop user. No maintainer scripts.
        ordinary(['/usr/bin/dpkg-deb', '--extract', str(archive), str(extracted)])
        return verify_tool(extracted / 'usr/sbin/kexec'), None


def prepare_tool():
    path = CACHE / 'kexec'
    stage = 'cache'
    try:
        sharing.private_dir(CACHE)
        try:
            info = path.lstat()
        except FileNotFoundError:
            stage = 'extract'
            binary, issue = obtain()
            if issue:
                return issue
            stage = 'save'
            with tempfile.TemporaryDirectory(dir=CACHE) as temporary:
                candidate = Path(temporary) / 'kexec'
                trace.atomic(candidate, binary, mode=0o700)
                os.link(candidate, path)  # publish atomically, never replace an existing file
            info = path.lstat()
        stage = 'verify'
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o700):
            raise ValueError()
        verify_tool(path)
        stage = 'version'
        if ordinary([str(path), '--version']) != VERSION.encode('ascii'):
            raise ValueError()
        return dict(status='version_checked', version=VERSION, package=DEB)
    except (OSError, subprocess.SubprocessError, ValueError, sharing.SharingError) as exc:
        return failure(stage, exc)


def observe():
    reason = prerequisites()
    if reason:
        return dict(status='blocked', reason=reason)
    tree = inspect_tree()
    ok = tree.get('model_matches') is True
    print('起動情報の点検 ' + ('機種一致' if ok else '確認できませんでした'))
    tool = prepare_tool()
    verified = tool['status'] == 'version_checked'
    print('kexecの点検 ' + (VERSION if verified else '確認できませんでした'))
    return dict(status='prepared' if ok and verified else 'incomplete',
                live_fdt=tree, kexec_tool=tool)


def record(root, session, boot, observations):
    if (not session or not wake_service.enabled() or trace.current_session(root) != session
            or ready.boot_id() != boot):
        return 'skipped'
    root = sharing.private_dir(root)
    # A retry after a failure can publish a changed outcome within the same boot.
    outcome = digest(json.dumps(observations, sort_keys=True).encode())[:10]
    key = f'e{PROTOCOL}-{digest(boot.encode())[:10]}-{outcome}'
    dest = root / f'incident-{session}{key}.jsonl'
    if sharing.is_preserved(dest):
        return 'known'
    if not dest.exists():
        report = dict(event='kernel_trial_setup', protocol=PROTOCOL, session=session,
                      boot_id=boot, app_version=__version__, kernel=os.uname().release,
                      utc=datetime.now(timezone.utc).isoformat(), observations=observations,
                      load_attempted=False, boot_tested=False)
        marker = dict(event='observation_marker', source='kernel_trial_setup',
                      utc=report['utc'], incident=dest.name)
        trace.atomic(dest, ''.join(json.dumps(x) + '\n' for x in (marker, report)).encode())
    return 'queued' if sharing.enqueue(dest) else 'local'


def run():
    if os.geteuid() == 0 or not wake_service.supported():
        print('DM200の通常ユーザーでのみ実行できます。')
        return False
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    root = wake_service.log_directory()
    try:
        boot = ready.boot_id()
        session = trace.current_session(root) if wake_service.enabled() else None
    except (OSError, ValueError, trace.TraceError):
        print('起動情報または測定IDを確認できません。')
        return False
    print('カーネル切替の準備と点検を行います。ロードや再起動は行いません。')
    print('kexecはアプリ専用に保存します。起動情報の原文は記録しません。')
    # No writable lock file or setup directory is needed before checking the device.
    with open(__file__, 'rb') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print('すでに点検中です。')
            return False
        observations = observe()
        try:
            logged = record(root, session, boot, observations)
        except (OSError, ValueError, trace.TraceError, sharing.SharingError):
            logged = 'error'
    if observations['status'] == 'blocked':
        print('点検を中止しました。' + MESSAGES[observations['reason']])
    elif observations['status'] == 'prepared':
        print('準備と点検が完了しました。カーネルの起動は未確認です。')
    else:
        print('未確認の項目があります。')
        for key in ('live_fdt', 'kexec_tool'):
            if 'reason' in observations[key]:
                print(MESSAGES[observations[key]['reason']])
    print({'queued': '点検結果を既存の送信待ちに追加しました。',
           'known': '同じ結果が送信待ちまたは送信済みです。',
           'local': '点検結果を端末に記録しました。共有は未接続です。',
           'skipped': '自動記録がオフか測定IDまたは起動状態が変わったため記録しません。',
           'error': '点検結果を送信待ちに追加できませんでした。'}[logged])
    return observations['status'] == 'prepared' and logged != 'error'


def main():
    try:
        ok = run()
    except (OSError, ValueError, trace.TraceError, sharing.SharingError):
        print('準備を完了できませんでした。')
        ok = False
    except KeyboardInterrupt:
        return 1
    time.sleep(4 if ok else 10)
    return 0 if ok else 1


if __name__ == '__main__':
    raise SystemExit(main())
