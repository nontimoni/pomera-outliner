"""Reversible login/Xfce black-screen setup; never writes the SD boot area."""
import argparse
import base64
from datetime import datetime
import json
import os
from pathlib import Path
import pwd
import shlex
import stat
import sys
import tempfile

from .autostart import Setup, SetupError, atomic_write, regular_bytes, run


def encode(data):
    return None if data is None else base64.b64encode(data).decode("ascii")


def decode(data):
    return None if data is None else base64.b64decode(data)


class QuietBoot:
    def __init__(self, setup):
        self.setup = setup
        self.directory = setup.home / ".local/state/pomera-outliner-quiet-boot"
        self.active = self.directory / "active.json"

    def read_record(self):
        data = regular_bytes(self.active)
        if data is None:
            return None
        try:
            record = json.loads(data)
            if (not isinstance(record, dict) or not isinstance(record.get("autostart_created"), bool)
                    or record.get("state") not in ("applying", "enabled", "restoring")):
                raise ValueError()
            expected = {self.setup.home / ".xinitrc", self.setup.unit, self.setup.active,
                        self.setup.home / ".hushlogin"}
            profiles = {self.setup.home / name for name in (".profile", ".bash_profile", ".bash_login")}
            paths = set()
            for item in record["files"]:
                path = Path(item["path"])
                if path in paths or path not in expected | profiles:
                    raise ValueError()
                paths.add(path)
                if item["kind"] != ("unit" if path == self.setup.unit else "file"):
                    raise ValueError()
                if not isinstance(item["mode"], int) or not 0 <= item["mode"] <= 0o777:
                    raise ValueError()
                for side in ("before", "after"):
                    if item[side] is not None:
                        base64.b64decode(item[side], validate=True)
            if not (expected - {self.setup.home / ".hushlogin"}) <= paths or len(paths & profiles) != 1:
                raise ValueError()
            return record
        except (KeyError, TypeError, ValueError) as error:
            raise SetupError("黒い起動画面の管理記録を読めません: " + str(self.active)) from error

    def verify(self, record, partial=False):
        for item in record["files"]:
            current = regular_bytes(Path(item["path"]))
            allowed = [decode(item["after"])]
            if partial:
                allowed.append(decode(item["before"]))
            if current not in allowed:
                raise SetupError("設定後に変更されています。上書きせず停止します: " + item["path"])

    def write_item(self, item, side):
        data = decode(item[side])
        path = Path(item["path"])
        if item["kind"] == "unit":
            if path != self.setup.unit:
                raise SetupError("ログイン設定の保存先が一致しません。")
            self.setup.install_unit(data)
        elif data is None:
            path.unlink(missing_ok=True)
        else:
            atomic_write(path, data, item["mode"])

    def enable(self):
        if sys.platform != "linux" or os.geteuid() == 0:
            raise SetupError("Linuxの通常ユーザーで、sudoを付けず実行してください。")
        existing = self.read_record()
        if existing:
            if existing.get("state") != "enabled":
                raise SetupError("途中の設定が残っています。先にdisableで復元してください。")
            self.verify(existing)
            return False
        original = regular_bytes(self.setup.home / ".xinitrc")
        if original is None or b"startxfce4" not in original:
            raise SetupError("startxfce4を使う既存の.xinitrcを確認できません。設定は変更しません。")
        if not regular_bytes(self.setup.app_dir / "pomera/startup.py"):
            raise SetupError("起動画面のプログラムがありません。アプリを更新してください。")
        created = self.setup.enable()
        try:
            with self.setup.lock():
                record = self.setup.read_record()
                self.setup.verify_record(record)
                self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
                backup = Path(tempfile.mkdtemp(prefix=datetime.now().strftime("backup-%Y%m%d-%H%M%S-"),
                                              dir=self.directory))
                script = backup / "xinitrc.original.sh"
                atomic_write(script, original, 0o700)
                command = " ".join(shlex.quote(str(arg)) for arg in
                                   (sys.executable, self.setup.app_dir / "pomera/startup.py",
                                    "--boot-session", script, "--state-dir", self.setup.state_dir))
                wrapper = ("#!/bin/sh\n# Managed by pomera.quiet_boot\n" + command + "\n"
                           "pomera_status=$?\n"
                           "if [ \"$pomera_status\" -ne 0 ]; then\n"
                           "    exec /bin/sh " + shlex.quote(str(script)) + "\nfi\n").encode()
                profile = self.setup.home / record["profile_name"]
                before_profile = regular_bytes(profile)
                old_command = ("    " + shlex.quote(self.setup.startx) + "\n").encode()
                if before_profile.count(old_command) != 1:
                    raise SetupError("管理対象のstartx行を一意に確認できません。")
                log = self.setup.state_dir / "logs/x-start.log"
                log.parent.mkdir(parents=True, exist_ok=True)
                new_command = ("    printf '\\033[40;37m\\033[2J\\033[H\\033[?25l'\n"
                               "    " + shlex.quote(self.setup.startx) + " > " + shlex.quote(str(log)) + " 2>&1\n"
                               "    printf '\\033[?25h'\n").encode()
                after_profile = before_profile.replace(old_command, new_command)
                before_unit = regular_bytes(self.setup.unit)
                if before_unit.count(b"--noclear") != 1:
                    raise SetupError("管理対象のログイン設定を確認できません。")
                after_unit = before_unit.replace(b"--noclear", b"--noissue --skip-login")
                after_record = dict(record, profile_after=encode(after_profile), unit_after=encode(after_unit))
                active_data = (json.dumps(after_record, ensure_ascii=False, indent=2) + "\n").encode()
                changes = []
                for path, content, kind in (
                    (self.setup.home / ".xinitrc", wrapper, "file"),
                    (profile, after_profile, "file"),
                    (self.setup.unit, after_unit, "unit"),
                    (self.setup.active, active_data, "file"),
                ):
                    before = regular_bytes(path)
                    changes.append(dict(path=str(path), before=encode(before), after=encode(content),
                                        mode=stat.S_IMODE(path.stat().st_mode), kind=kind))
                hush = self.setup.home / ".hushlogin"
                if regular_bytes(hush) is None:
                    changes.append(dict(path=str(hush), before=None, after=encode(b""), mode=0o600, kind="file"))
                quiet = dict(state="applying", files=changes, backup=str(backup), autostart_created=created)
                run(["sudo", "-v"])
                atomic_write(self.active, (json.dumps(quiet, indent=2) + "\n").encode())
                try:
                    for item in changes:
                        if regular_bytes(Path(item["path"])) != decode(item["before"]):
                            raise SetupError("適用中に設定が変更されました: " + item["path"])
                        self.write_item(item, "after")
                    self.setup.reload()
                    quiet["state"] = "enabled"
                    atomic_write(self.active, (json.dumps(quiet, indent=2) + "\n").encode())
                except (OSError, SetupError, KeyboardInterrupt):
                    self.restore(quiet, partial=True)
                    raise
                return True
        except (OSError, SetupError, KeyboardInterrupt):
            if created and not self.active.exists():
                self.setup.disable()
            raise

    def restore(self, record, partial=False):
        self.verify(record, partial)
        record["state"] = "restoring"
        atomic_write(self.active, (json.dumps(record, indent=2) + "\n").encode())
        errors = []
        for item in reversed(record["files"]):
            try:
                self.write_item(item, "before")
            except (OSError, SetupError) as error:
                errors.append(str(error))
        self.setup.reload()
        if errors:
            raise SetupError("一部を復元できませんでした。disableを再実行してください: " + "; ".join(errors))
        self.active.unlink()

    def disable(self):
        if sys.platform != "linux" or os.geteuid() == 0:
            raise SetupError("Linuxの通常ユーザーで、sudoを付けず実行してください。")
        with self.setup.lock():
            record = self.read_record()
            if record is None:
                return False
            self.verify(record, partial=record.get("state") != "enabled")
            run(["sudo", "-v"])
            self.restore(record, partial=record.get("state") != "enabled")
        if record["autostart_created"]:
            self.setup.disable()
        return True


def main(argv=None):
    parser = argparse.ArgumentParser(description="ログインからエディタまで黒い起動画面にします。")
    parser.add_argument("action", choices=("enable", "disable", "status"))
    parser.add_argument("--state-dir", type=Path, default=Path.home() / "Documents/pomera-outliner")
    args = parser.parse_args(argv)
    user = pwd.getpwuid(os.getuid())
    setup = Setup(user.pw_dir, Path(__file__).resolve().parent.parent, args.state_dir,
                  user.pw_name, user.pw_shell)
    quiet = QuietBoot(setup)
    try:
        if args.action == "enable":
            print("黒い起動画面を設定しました。" if quiet.enable() else "設定済みです。")
            print("次の電源投入から、ログイン・デスクトップの起動を黒い画面で覆います。")
            print("電源投入直後のロゴ・カーネルログは、SDの起動領域側の確認が別途必要です。")
            print("Alt+F4で端末を閉じ、Alt+Tabでエディタへ戻れます。")
        elif args.action == "disable":
            print("設定前に戻しました。" if quiet.disable() else "黒い起動画面は未設定です。")
        else:
            record = quiet.read_record()
            if record:
                quiet.verify(record, partial=record.get("state") != "enabled")
            print("黒い起動画面: " + (record["state"] if record else "未設定"))
            print("カーネル引数: " + Path("/proc/cmdline").read_text().strip())
        return 0
    except (OSError, SetupError, ValueError) as error:
        print("設定できませんでした: " + str(error), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("設定を中止しました。", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
