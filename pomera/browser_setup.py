"""One-time Debian browser installation, launched only by an explicit button.

APT and sudo run in the user's terminal. No password is captured by the editor.
"""
from pathlib import Path
import shutil
import subprocess


def is_debian():
    try:
        values = dict(line.split('=', 1) for line in Path('/etc/os-release').read_text().splitlines()
                      if '=' in line and not line.startswith('#'))
    except OSError:
        return False
    return 'debian' in (values.get('ID', '').strip('"') + ' ' +
                        values.get('ID_LIKE', '').strip('"')).split()


def main():
    if not is_debian() or not shutil.which('apt-get') or not shutil.which('sudo'):
        print('この環境では自動準備できません。Firefoxなどのブラウザーを導入してください。')
        return 1
    print('Firefox ESRを準備します。LinuxのパスワードやAPTの確認が出たら、この端末で入力してください。', flush=True)
    try:
        subprocess.run(['sudo', 'apt-get', 'update'], check=True)
        subprocess.run(['sudo', 'apt-get', '--no-remove', 'install', 'firefox-esr'], check=True)
    except (OSError, subprocess.CalledProcessError):
        print('ブラウザーの準備は完了していません。上のエラーを確認してください。')
        return 1
    if not shutil.which('firefox-esr'):
        print('Firefox ESRを確認できませんでした。上の出力を確認してください。')
        return 1
    print('\nブラウザーの準備が完了しました。\nこの端末を閉じ、診断ログの共有設定で「接続する」を押してください。', flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
