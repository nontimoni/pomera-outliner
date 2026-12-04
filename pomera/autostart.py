"""Opt-in DM200 console login, Xfce and editor startup; no GUI dependencies.

Run as the normal Linux user. Only the dedicated getty drop-in and systemd
configuration reload use sudo. This tool never restarts getty or the computer.
"""
import argparse
import base64
from contextlib import contextmanager
from datetime import datetime
import fcntl
import json
import os
from pathlib import Path
import pwd
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile


BEGIN = '# BEGIN POMERA OUTLINER AUTOSTART\n'
END = '# END POMERA OUTLINER AUTOSTART\n'
UNIT = Path('/etc/systemd/system/getty@tty1.service.d/90-pomera-outliner.conf')


class SetupError(Exception):
    pass


def system_agetty():
    # Debian's normal-user PATH need not contain sbin.
    for name in ('/usr/sbin/agetty', '/sbin/agetty'):
        if Path(name).is_file() and os.access(name, os.X_OK):
            return name
    return None


def checked_text(value):
    text = str(value)
    if any(ord(char) < 32 or ord(char) == 127 for char in text):
        raise SetupError('パスに改行または制御文字が含まれています。')
    return text


def desktop_argument(value):
    # Desktop Entry has both its general escaping and Exec argument escaping.
    text = checked_text(value).replace('%', '%%')
    for old, new in [('\\', '\\\\'), ('"', '\\"'), ('`', '\\`'), ('$', '\\$')]:
        text = text.replace(old, new)
    return '"' + text.replace('\\', '\\\\') + '"'


def regular_bytes(path):
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise SetupError(f'通常のファイルではありません: {path}')
    return path.read_bytes() if path.exists() else None


def atomic_write(path, data, mode=0o600):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix='.pomera-autostart-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(name, mode)
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def run(args, *, check=True):
    result = subprocess.run(args, text=True, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE)
    if check and result.returncode:
        detail = result.stderr.strip() or result.stdout.strip()
        raise SetupError(f'コマンドに失敗しました: {args[0]} {detail}')
    return result


class Setup:
    def __init__(self, home, app_dir, state_dir, username, shell,
                 unit=UNIT, startx=None, agetty=None):
        self.home = Path(home).resolve()
        self.app_dir = Path(app_dir).resolve()
        self.state_dir = Path(state_dir).expanduser().resolve()
        self.username = username
        self.shell = shell
        self.unit = Path(unit)
        self.startx = startx or shutil.which('startx')
        self.agetty = agetty or system_agetty()
        config_home = os.environ.get('XDG_CONFIG_HOME') or str(self.home / '.config')
        if not Path(config_home).is_absolute():
            raise SetupError('XDG_CONFIG_HOME は絶対パスで指定してください。')
        self.desktop = Path(config_home) / 'autostart/pomera-outliner.desktop'
        self.records = self.home / '.local/state/pomera-outliner-autostart'
        self.active = self.records / 'active.json'

    def profile(self):
        for name in ('.bash_profile', '.bash_login', '.profile'):
            path = self.home / name
            if path.exists() or path.is_symlink():
                regular_bytes(path)
                return path
        return self.home / '.profile'

    def validate(self):
        if sys.platform != 'linux' or not Path('/run/systemd/system').is_dir():
            raise SetupError('この設定は systemd を使う Linux 上で実行してください。')
        if os.geteuid() == 0:
            raise SetupError('sudo を付けず、普段ログインするユーザーで実行してください。')
        if Path(self.shell).name != 'bash':
            raise SetupError('この自動起動設定は Bash ログイン用です。現在のシェルは変更しません。')
        if not re.fullmatch(r'[a-z_][a-z0-9_-]*\$?', self.username):
            raise SetupError('自動ログインに使うユーザー名を確認できません。')
        for value in (self.home, self.app_dir, self.state_dir, self.desktop,
                      self.startx or '', self.agetty or ''):
            checked_text(value)
        if not self.startx or not self.agetty or not shutil.which('startxfce4'):
            raise SetupError('startx・startxfce4・agetty が必要です。先に手動起動を確認してください。')
        if not (self.home / '.xinitrc').is_file():
            raise SetupError('~/.xinitrc がありません。現在の Xfce 起動設定を確認してください。')
        if not (self.app_dir / 'launch.sh').is_file():
            raise SetupError(f'アプリが見つかりません: {self.app_dir / "launch.sh"}')
        for parent in (self.unit.parent, self.unit):
            if parent.is_symlink():
                raise SetupError(f'設定先がシンボリックリンクです: {parent}')
        loaded = run(['systemctl', 'show', 'getty@tty1.service', '--property=LoadState', '--value'])
        if loaded.stdout.strip() != 'loaded':
            raise SetupError('tty1 のログインサービスが見つかりません。')
        display = run(['systemctl', 'show', 'display-manager.service',
                       '--property=ActiveState', '--property=UnitFileState'], check=False)
        fields = dict(line.split('=', 1) for line in display.stdout.splitlines() if '=' in line)
        if (fields.get('ActiveState') in ('active', 'activating', 'reloading') or
                fields.get('UnitFileState') in ('enabled', 'enabled-runtime')):
            raise SetupError('画面ログイン用サービスが有効です。この startx 用設定は適用しません。')

    def generated(self, profile_before):
        block = ('\n' + BEGIN +
                 'if [ "${POMERA_AUTO_X_STARTED:-0}" != 1 ] &&\n'
                 '   [ -z "${DISPLAY:-}" ] && [ -z "${SSH_TTY:-}" ] &&\n'
                 '   [ -z "${SSH_CONNECTION:-}" ] && [ "$(tty 2>/dev/null)" = /dev/tty1 ]; then\n'
                 '    POMERA_AUTO_X_STARTED=1\n'
                 f'    {shlex.quote(self.startx)}\n'
                 'fi\n' + END).encode('utf-8')
        if BEGIN.encode() in (profile_before or b''):
            raise SetupError('管理記録のない自動起動ブロックがあります。既存設定を確認してください。')
        command = ' '.join(desktop_argument(arg) for arg in
                           ('/bin/sh', self.app_dir / 'launch.sh', '--state-dir', self.state_dir, '--fullscreen'))
        desktop = ('[Desktop Entry]\nType=Application\nName=Pomera Outliner\n'
                   f'Exec={command}\nTerminal=false\nStartupNotify=false\nOnlyShowIn=XFCE;\n').encode('utf-8')
        unit = ('# Managed by pomera/autostart.py\n[Service]\nExecStart=\n'
                f'ExecStart=-{self.agetty} --autologin {self.username} --noclear %I $TERM\n').encode('utf-8')
        return (profile_before or b'') + block, desktop, unit

    @contextmanager
    def lock(self):
        self.records.mkdir(parents=True, exist_ok=True)
        with (self.records / 'setup.lock').open('a') as stream:
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise SetupError('別の自動起動設定が実行中です。') from error
            yield

    def read_record(self):
        data = regular_bytes(self.active)
        if data is None:
            return None
        try:
            record = json.loads(data)
            if (not isinstance(record, dict) or
                    not isinstance(record.get('profile_mode'), int) or
                    not 0 <= record['profile_mode'] <= 0o777 or
                    not all(isinstance(record.get(key), str) for key in ('app_dir', 'state_dir'))):
                raise ValueError()
            if record['profile_name'] not in ('.bash_profile', '.bash_login', '.profile'):
                raise ValueError()
            if record['desktop'] != str(self.desktop):
                raise SetupError('XDG_CONFIG_HOME が設定時から変わっています。元の設定で解除してください。')
            for key in ('profile_after', 'desktop_after', 'unit_after'):
                base64.b64decode(record[key], validate=True)
            if record['profile_before'] is not None:
                base64.b64decode(record['profile_before'], validate=True)
            return record
        except (KeyError, ValueError, TypeError) as error:
            raise SetupError(f'自動起動の管理記録を読めません: {self.active}') from error

    def verify_record(self, record):
        profile = self.home / record['profile_name']
        for path, key in ((profile, 'profile_after'), (self.desktop, 'desktop_after'), (self.unit, 'unit_after')):
            if regular_bytes(path) != base64.b64decode(record[key]):
                raise SetupError(f'設定後に内容が変わっています。上書きせず停止しました: {path}')
        if self.profile() != profile:
            raise SetupError('有効な Bash ログインファイルが設定時から変わっています。')

    def install_unit(self, content):
        if content is None:
            run(['sudo', 'rm', '--', str(self.unit)])
            return
        with tempfile.TemporaryDirectory(prefix='pomera-login-') as directory:
            source = Path(directory) / 'autologin.conf'
            source.write_bytes(content)
            run(['sudo', 'install', '-d', '-m', '0755', str(self.unit.parent)])
            run(['sudo', 'install', '-m', '0644', str(source), str(self.unit)])

    def reload(self):
        run(['sudo', 'systemctl', 'daemon-reload'])

    def enable(self):
        self.validate()
        with self.lock():
            record = self.read_record()
            if record:
                self.verify_record(record)
                if record['app_dir'] != str(self.app_dir) or record['state_dir'] != str(self.state_dir):
                    raise SetupError('起動先または原稿の保存先が変わっています。一度 disable してから設定してください。')
                return False
            for path in (self.desktop, self.unit):
                if regular_bytes(path) is not None:
                    raise SetupError(f'既存の設定があるため変更しません: {path}')
            profile = self.profile()
            before = regular_bytes(profile)
            profile_mode = stat.S_IMODE(profile.stat().st_mode) if before is not None else 0o644
            after, desktop, unit = self.generated(before)
            run(['sudo', '-v'])
            backup = Path(tempfile.mkdtemp(prefix=datetime.now().strftime('backup-%Y%m%d-%H%M%S-'), dir=self.records))
            if before is not None:
                atomic_write(backup / 'profile.original', before)
            encode = lambda value: base64.b64encode(value).decode('ascii') if value is not None else None
            record = {'profile_name': profile.name, 'profile_mode': profile_mode,
                      'profile_before': encode(before), 'profile_after': encode(after),
                      'desktop': str(self.desktop), 'desktop_after': encode(desktop),
                      'unit_after': encode(unit), 'app_dir': str(self.app_dir),
                      'state_dir': str(self.state_dir), 'backup': str(backup)}
            record_bytes = (json.dumps(record, ensure_ascii=False, indent=2) + '\n').encode()
            atomic_write(backup / 'record.json', record_bytes)
            touched = []
            try:
                atomic_write(profile, after, profile_mode); touched.append('profile')
                atomic_write(self.desktop, desktop, 0o644); touched.append('desktop')
                # Mark before sudo installation: a failed command may have created the file.
                touched.append('unit'); self.install_unit(unit)
                self.reload()
                atomic_write(self.active, record_bytes)
            except (OSError, SetupError, KeyboardInterrupt) as error:
                rollback_errors = self._rollback_enable(profile, before, profile_mode, touched)
                detail = ' 元の設定へ戻しました。' if not rollback_errors else ' 復旧に失敗した項目: ' + '; '.join(rollback_errors)
                raise SetupError(str(error) + detail + f' バックアップ: {backup}') from error
            return True

    def _rollback_enable(self, profile, before, mode, touched):
        errors = []
        for item in reversed(touched):
            try:
                if item == 'unit':
                    if self.unit.exists():
                        self.install_unit(None)
                    self.reload()
                elif item == 'desktop':
                    self.desktop.unlink(missing_ok=True)
                elif before is None:
                    profile.unlink(missing_ok=True)
                else:
                    atomic_write(profile, before, mode)
            except (OSError, SetupError, KeyboardInterrupt) as error:
                errors.append(f'{item}: {error}')
        return errors

    def disable(self):
        # Disabling also works if Xfce/startx has since been removed.
        if sys.platform != 'linux' or os.geteuid() == 0:
            raise SetupError('Linux の通常ユーザーで、sudo を付けず実行してください。')
        if (self.home / '.local/state/pomera-outliner-quiet-boot/active.json').exists():
            raise SetupError('先に Linux メニューの「起動時の黒画面を解除」を実行してください。')
        with self.lock():
            record = self.read_record()
            if not record:
                return False
            self.verify_record(record)
            run(['sudo', '-v'])
            profile = self.home / record['profile_name']
            before = base64.b64decode(record['profile_before']) if record['profile_before'] is not None else None
            try:
                self.install_unit(None)
                self.reload()
                if before is None:
                    profile.unlink()
                else:
                    atomic_write(profile, before, record['profile_mode'])
                self.desktop.unlink()
                self.active.unlink()
            except (OSError, SetupError, KeyboardInterrupt) as error:
                rollback_errors = []
                for action in (
                    lambda: atomic_write(profile, base64.b64decode(record['profile_after']), record['profile_mode']),
                    lambda: atomic_write(self.desktop, base64.b64decode(record['desktop_after']), 0o644),
                    lambda: self.install_unit(base64.b64decode(record['unit_after'])), self.reload):
                    try:
                        action()
                    except (OSError, SetupError, KeyboardInterrupt) as failure:
                        rollback_errors.append(str(failure))
                detail = ' 解除前の設定へ戻しました。' if not rollback_errors else ' 復旧エラー: ' + '; '.join(rollback_errors)
                raise SetupError(str(error) + detail) from error
            return True

    def status(self):
        record = self.read_record()
        if record is None:
            return '未設定です。'
        self.verify_record(record)
        return f'有効です。tty1 → Xfce → 全画面の原稿\n保存先: {record["state_dir"]}'


def main(argv=None):
    parser = argparse.ArgumentParser(description='DM200 の自動ログイン・執筆画面の自動起動を設定します。')
    parser.add_argument('action', choices=('enable', 'disable', 'status'))
    parser.add_argument('--state-dir', type=Path, default=Path.home() / 'Documents/pomera-outliner')
    args = parser.parse_args(argv)
    user = pwd.getpwuid(os.getuid())
    try:
        setup = Setup(user.pw_dir, Path(__file__).resolve().parent.parent,
                      args.state_dir, user.pw_name, user.pw_shell)
        if args.action == 'enable':
            changed = setup.enable()
            print('自動起動を設定しました。次回起動から有効です。' if changed else 'すでに設定済みです。')
            print('電源投入時のパスワード入力を省略し、前回の原稿を全画面で開きます。')
            print('今の画面は閉じません。再起動前に原稿を保存してください。')
        elif args.action == 'disable':
            print('自動起動を解除しました。次回起動から通常のログインに戻ります。' if setup.disable() else '自動起動は未設定です。')
        else:
            print(setup.status())
        return 0
    except (SetupError, OSError) as error:
        print(f'設定できませんでした: {error}', file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print('設定を中止しました。', file=sys.stderr)
        return 130


if __name__ == '__main__':
    raise SystemExit(main())
