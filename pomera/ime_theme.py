"""User-local dark IBus candidates for the DM200 Xfce/startx session.

Configuration is separate from the explicit, post-save restart helper.
Older Debian Mozc lacks mozc_renderer.enabled; its engine flag is supported.
"""
import json
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET


SCHEMA = "org.freedesktop.ibus.panel"
THEME = "PomeraOutlinerCandidates"
SETTINGS = {"custom-theme": "'" + THEME + "'", "use-custom-theme": "true"}
CSS = '''@import url("resource:///org/gtk/libgtk/theme/Adwaita/gtk-contained-dark.css");
@define-color theme_bg_color #000000;
@define-color theme_fg_color #ffffff;
@define-color theme_base_color #000000;
@define-color theme_text_color #ffffff;
@define-color theme_selected_bg_color #484848;
@define-color theme_selected_fg_color #ffffff;
* {
  background-color: #000000;
  background-image: none;
  color: #ffffff;
  border-color: #414141;
  box-shadow: none;
  text-shadow: none;
}
*:selected, *:hover, .selected, .candidate-row:selected, .candidate-row:hover {
  background-color: #484848;
  color: #ffffff;
}
window { border: 1px solid #414141; }
'''


class ThemeError(Exception):
    pass


def command(*args):
    try:
        result = subprocess.run(args, text=True, capture_output=True, timeout=5, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ThemeError("日本語入力の設定コマンドを実行できません: " + str(error)) from error
    if result.returncode:
        raise ThemeError(result.stderr.strip() or "日本語入力の設定を変更できませんでした。")
    return result.stdout.strip()


def atomic_write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o600
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".pomera-ime-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            os.fchmod(stream.fileno(), mode)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def dark_component(text):
    try:
        root = ET.fromstring(text)
    except ET.ParseError as error:
        raise ThemeError("Mozcの起動設定を読み取れません。") from error
    if root.findtext("name") != "com.google.IBus.Mozc":
        raise ThemeError("Mozc以外の起動設定は変更できません。")
    element = root.find("exec")
    if element is None or not element.text:
        raise ThemeError("Mozcの起動コマンドが見つかりません。")
    args = shlex.split(element.text)
    args = [arg for arg in args if not re.fullmatch(r"--(?:no)?use_mozc_renderer(?:=.*)?", arg)]
    # Stock Debian uses an equals-style bool flag; reject an unfamiliar split
    # boolean instead of changing unrelated engine arguments.
    if any(arg.lower() in ("true", "false") for arg in args):
        raise ThemeError("独自のMozc起動設定があるため、自動変更を中止しました。")
    element.text = shlex.join(args + ["--use_mozc_renderer=false"])
    return ET.tostring(root, encoding="unicode") + "\n"


class CandidateTheme:
    def __init__(self, *, home=None, config_home=None, data_home=None,
                 components=Path("/usr/share/ibus/component"), run=command):
        self.home = Path.home() if home is None else Path(home)
        config = Path(config_home or os.environ.get("XDG_CONFIG_HOME") or self.home / ".config")
        data = Path(data_home or os.environ.get("XDG_DATA_HOME") or self.home / ".local/share")
        self.state = config / "pomera-outliner/ime-theme-state.json"
        self.css = data / "themes" / THEME / "gtk-3.0/gtk.css"
        self.private_components = data / "pomera-outliner/ibus-components"
        self.components = Path(components)
        self.xinitrc = self.home / ".xinitrc"
        self.run = run

    def _get(self, key):
        return self.run("gsettings", "get", SCHEMA, key)

    def _set(self, key, value):
        self.run("gsettings", "set", SCHEMA, key, value)
        if self._get(key) != value:
            raise ThemeError("日本語入力の設定が保存されませんでした。ログイン中のデスクトップから実行してください。")

    def _plan_files(self):
        changes = [(self.css, CSS)]
        mozc = self.components / "mozc.xml"
        if not mozc.exists():
            return changes, False
        if not self.xinitrc.is_file() or self.xinitrc.is_symlink():
            raise ThemeError("この環境のMozc起動方法を自動判定できません。DM200の ~/.xinitrc が必要です。設定は変更していません。")
        startup = self.xinitrc.read_text(encoding="utf-8")
        if "IBUS_COMPONENT_PATH" in startup:
            raise ThemeError("既存のIBus独自設定があるため、自動変更を中止しました。")
        pattern = r"(?m)^([ \t]*)(ibus-daemon)(?=[ \t]|$)"
        if len(re.findall(pattern, startup)) != 1:
            raise ThemeError("~/.xinitrc のIBus起動行を一つに特定できません。設定は変更していません。")
        prefix = "IBUS_COMPONENT_PATH=" + shlex.quote(str(self.private_components)) + " ibus-daemon --cache=refresh"
        changed = re.sub(pattern, lambda match: match[1] + prefix, startup)
        # Include every installed component, preserving other input engines.
        # Regular copies let rollback avoid following arbitrary symlink targets.
        for source in sorted(self.components.glob("*.xml")):
            content = source.read_text(encoding="utf-8")
            changes.append((self.private_components / source.name,
                            dark_component(content) if source == mozc else content))
        changes.append((self.xinitrc, changed))
        return changes, True

    def apply(self):
        # 1.5.32 can leave the GTK candidate paging buttons mapped after
        # commit (ibus/ibus#2757, fixed upstream in 1.5.33). Switching Mozc
        # away from its own renderer exposes that popup on affected systems.
        # Check before even an idempotent reapply; restore never uses this gate.
        version_text = self.run("ibus", "version")
        version = re.fullmatch(r"IBus\s+(\d+)\.(\d+)\.(\d+)(?:[-~+][\w.+~-]+)?", version_text.strip())
        if version is None:
            raise ThemeError("IBusのバージョンを確認できないため、候補の表示方式を変更しませんでした。")
        if tuple(map(int, version.groups())) == (1, 5, 32):
            raise ThemeError(
                "IBus 1.5.32系には、変換後も候補の矢印と背景が残る既知の不具合があります。\n"
                "黒い候補への切り替えは行いませんでした。\n\n"
                "既に設定した場合は「表示 → 変換候補の配色 → 元の配色に戻す」を選んでください。\n"
                "黒い候補を使うには、IBus側の修正版への更新が必要です。")
        if self.state.exists():
            state = json.loads(self.state.read_text(encoding="utf-8"))
            if not state.get("applied"):
                raise ThemeError("前の変更が完了していません。先に「変換候補の配色を元に戻す」を実行してください。")
            self._check_state(state, applied=True)
            return state["restart"]
        keys = self.run("gsettings", "list-keys", SCHEMA).split()
        if not all(key in keys for key in SETTINGS):
            raise ThemeError("このIBusは候補ウィンドウ専用のテーマ設定に対応していません。設定は変更していません。")
        for key in SETTINGS:
            if self.run("gsettings", "writable", SCHEMA, key) != "true":
                raise ThemeError("日本語入力の配色設定が読み取り専用です。")
        files, restart = self._plan_files()
        state = {"applied": False, "restart": restart,
                 "settings": {key: self._get(key) for key in SETTINGS}, "files": []}
        for path, after in files:
            if path.is_symlink():
                raise ThemeError("設定先がシンボリックリンクのため変更しません: " + str(path))
            before = path.read_text(encoding="utf-8") if path.exists() else None
            # Never adopt an unrelated existing file in our private directory.
            if path != self.xinitrc and before is not None and before != after:
                raise ThemeError("同名の独自テーマ設定があります: " + str(path))
            state["files"].append({"path": str(path), "before": before, "after": after})
        atomic_write(self.state, json.dumps(state, ensure_ascii=False, indent=2))
        try:
            for entry in state["files"]:
                atomic_write(Path(entry["path"]), entry["after"])
            for key, value in SETTINGS.items():
                self._set(key, value)
            state["applied"] = True
            atomic_write(self.state, json.dumps(state, ensure_ascii=False, indent=2))
        except Exception as error:
            try:
                self.restore()
            except Exception as rollback:
                raise ThemeError(f"変更を完了できませんでした。復元用の記録を保持しています。\n{error}\n復元: {rollback}") from error
            raise ThemeError("変更を完了できなかったため元に戻しました。\n" + str(error)) from error
        return restart

    def _check_state(self, state, applied=False):
        for entry in state["files"]:
            path = Path(entry["path"])
            current = path.read_text(encoding="utf-8") if path.exists() else None
            expected = (entry["after"],) if applied else (entry["before"], entry["after"])
            if path.is_symlink() or current not in expected:
                raise ThemeError("適用後に設定が編集されています。上書きせず中止しました: " + str(path))
        for key, original in state["settings"].items():
            expected = (SETTINGS[key],) if applied else (original, SETTINGS[key])
            if self._get(key) not in expected:
                raise ThemeError("適用後にIBusの配色設定が変わっています。上書きせず中止しました。")

    def restore(self):
        if not self.state.exists():
            return False
        state = json.loads(self.state.read_text(encoding="utf-8"))
        self._check_state(state)
        # Restore startup before removing the component directory's files.
        for entry in reversed(state["files"]):
            path = Path(entry["path"])
            if entry["before"] is None:
                path.unlink(missing_ok=True)
            else:
                atomic_write(path, entry["before"])
        for key, value in state["settings"].items():
            self._set(key, value)
        self.state.unlink()
        return state["restart"]


def restart_input_method(theme=None, *, run=subprocess.run, environ=None,
                         monotonic=time.monotonic, sleep=time.sleep):
    """Run only after the editor has saved all tabs and released its session.

    `ibus restart` retains the old daemon environment. Replace the user's
    daemon explicitly so it loads the private component path and GTK theme.
    This helper exits before a fresh Qt editor reconnects to the new IBus bus.
    """
    theme = theme or CandidateTheme()
    environment = dict(os.environ if environ is None else environ)
    if theme.state.exists():
        state = json.loads(theme.state.read_text(encoding="utf-8"))
        if not state.get("applied"):
            raise ThemeError("配色設定の適用が完了していません。先に元の配色へ戻してください。")
        theme._check_state(state, applied=True)
        environment["GTK_THEME"] = THEME
        if state["restart"]:
            environment["IBUS_COMPONENT_PATH"] = str(theme.private_components)

    def engine_command(*args):
        return run(["ibus", "engine", *args], text=True, capture_output=True,
                   timeout=2, check=False)

    try:
        current = engine_command()
        engine = current.stdout.strip()
        if current.returncode or not engine:
            raise ThemeError("起動中のIBusを確認できません。デスクトップで日本語入力が動く状態から実行してください。")
        # Detached daemon children must not inherit a captured pipe, otherwise
        # communicate() waits for the daemon's lifetime instead of its launcher.
        result = run(["ibus-daemon", "--replace", "--daemonize", "--xim", "--cache=refresh"],
                     env=environment, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, timeout=8, check=False)
        if result.returncode:
            raise ThemeError("IBusを再起動できませんでした。設定は保存されています。")
        deadline = monotonic() + 8
        while monotonic() < deadline:
            try:
                selected = engine_command(engine)
                active = engine_command() if selected.returncode == 0 else None
                if active is not None and active.returncode == 0 and active.stdout.strip() == engine:
                    return
            except subprocess.TimeoutExpired:
                pass
            sleep(0.15)
        raise ThemeError("IBusの再起動後、元の入力方式の復帰を確認できませんでした。原稿は保存されています。")
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ThemeError("日本語入力の再起動に失敗しました: " + str(error)) from error


if __name__ == "__main__":
    if sys.argv[1:] != ["--restart"]:
        raise SystemExit("この補助プログラムはアプリの配色設定から実行してください。")
    try:
        restart_input_method()
        print("日本語入力を再起動し、元の入力方式に戻しました。", flush=True)
    except (ThemeError, OSError, ValueError) as error:
        print(str(error), file=sys.stderr, flush=True)
        raise SystemExit(1)
