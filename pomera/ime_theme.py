"""User-local IBus candidates following the writing palette.

Configuration is separate from the explicit, post-save restart helper.
Older Debian Mozc lacks mozc_renderer.enabled; its engine flag is supported.
"""
import json
import hashlib
from contextlib import contextmanager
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

if __package__:
    from .palettes import THEMES
else:
    from palettes import THEMES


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


def theme_settings(name):
    if name not in THEMES:
        raise ThemeError("候補の配色を確認できません。")
    theme = THEME if name == "black" else THEME + "-" + name
    return {"custom-theme": repr(theme), "use-custom-theme": "true"}


def theme_css(name):
    colors = THEMES[name]
    # All three themes are installed once; switching their names makes GTK
    # reload immediately, without restarting IBus or touching composition.
    replacements = {"#000000": colors["background"], "#ffffff": colors["text"],
                    "#484848": colors["selection"], "#414141": colors["border"]}
    return re.sub(r"#[0-9a-f]{6}", lambda m: replacements.get(m[0], m[0]), CSS)


def ibus_version(text):
    match = re.fullmatch(r"IBus\s+(\d+)\.(\d+)\.(\d+)(?:[-~+][\w.+~-]+)?", text.strip())
    if match is None:
        raise ThemeError("IBusのバージョンを確認できないため、候補の表示方式を変更しませんでした。")
    return tuple(map(int, match.groups()))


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
        self.repair_dir = data / "pomera-outliner/ibus-panel-fixed"
        self.run = run

    @contextmanager
    def locked(self):
        import fcntl
        self.state.parent.mkdir(parents=True, exist_ok=True)
        with self.state.with_suffix(".lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise ThemeError("別の配色処理が実行中です。少し待ってから操作してください。") from error
            try:
                yield
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)

    def repaired_panel(self):
        manifest = self.repair_dir / "manifest.json"
        binary = self.repair_dir / "ibus-ui-gtk3"
        if not manifest.is_file() or not binary.is_file():
            return None
        data = json.loads(manifest.read_text(encoding="utf-8"))
        if (binary.is_symlink() or manifest.is_symlink()
                or data.get("fix") != "2a3f38079b63c0023b3647edbf1a22a423b26728"
                or data.get("sha256") != hashlib.sha256(binary.read_bytes()).hexdigest()
                or data.get("source_version") != self.run("dpkg-query", "-W", "-f=${source:Version}", "ibus")
                or not os.access(binary, os.X_OK)):
            raise ThemeError("候補表示の修復版を検証できません。修復版を作り直してください。")
        return binary

    def compatible_panel(self):
        version = ibus_version(self.run("ibus", "version"))
        if version == (1, 5, 32):
            panel = self.repaired_panel()
            if panel is None:
                raise ThemeError(
                    "IBus 1.5.32系には、変換後も候補の矢印と背景が残る不具合があります。\n"
                    "「表示 → 変換候補の配色 → 候補表示の修復版を準備」から修復版を用意し、\n"
                    "完了後に「背景色に合わせる」を選んでください。設定は変更していません。")
            return panel
        return None

    def _get(self, key):
        return self.run("gsettings", "get", SCHEMA, key)

    def _set(self, key, value):
        self.run("gsettings", "set", SCHEMA, key, value)
        if self._get(key) != value:
            raise ThemeError("日本語入力の設定が保存されませんでした。ログイン中のデスクトップから実行してください。")

    def _theme_files(self):
        return [(self.css.parents[2] / theme_settings(name)["custom-theme"].strip("'") / "gtk-3.0/gtk.css",
                 theme_css(name)) for name in THEMES]

    def _plan_files(self, panel=None):
        changes = self._theme_files()
        mozc = self.components / "mozc.xml"
        if not mozc.exists() and panel is None:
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
            if panel is not None and source.name == "gtkpanel.xml":
                root = ET.fromstring(content)
                element = root.find("exec")
                if element is None or root.findtext("name") != "org.freedesktop.IBus.Panel":
                    raise ThemeError("IBus候補表示の起動設定を確認できません。")
                element.text = shlex.quote(str(panel))
                content = ET.tostring(root, encoding="unicode") + "\n"
            changes.append((self.private_components / source.name,
                            dark_component(content) if source == mozc else content))
        if panel is not None and not (self.components / "gtkpanel.xml").is_file():
            raise ThemeError("IBus候補表示の起動設定が見つかりません。")
        changes.append((self.xinitrc, changed))
        return changes, True

    def apply(self, name="black"):
        with self.locked():
            return self._apply(name)

    def _apply(self, name):
        # 1.5.32 can leave the GTK candidate paging buttons mapped after
        # commit (ibus/ibus#2757, fixed upstream in 1.5.33). Switching Mozc
        # away from its own renderer exposes that popup on affected systems.
        # Check before even an idempotent reapply; restore never uses this gate.
        wanted = theme_settings(name)
        panel = self.compatible_panel()
        if self.state.exists():
            state = json.loads(self.state.read_text(encoding="utf-8"))
            if not state.get("applied"):
                raise ThemeError("前の変更が完了していません。先に「変換候補の配色を元に戻す」を実行してください。")
            self._check_state(state, applied=True)
            if state.get("panel") != (str(panel) if panel else None):
                raise ThemeError("候補表示の版が変わっています。一度「元の配色に戻す」を実行してから設定してください。")
            if state.get("follow") and state.get("applied_settings") == wanted:
                return state["restart"]
            # Migrate the old black-only setting while retaining its original
            # backups, even if the user later switches palettes many times.
            known = {entry["path"] for entry in state["files"]}
            for path, content in self._theme_files():
                if str(path) not in known:
                    if path.exists() or path.is_symlink():
                        raise ThemeError("同名の独自テーマ設定があります: " + str(path))
                    state["files"].append({"path": str(path), "before": None, "after": content})
            return self._write_applied(state, wanted, panel)
        keys = self.run("gsettings", "list-keys", SCHEMA).split()
        if not all(key in keys for key in SETTINGS):
            raise ThemeError("このIBusは候補ウィンドウ専用のテーマ設定に対応していません。設定は変更していません。")
        for key in SETTINGS:
            if self.run("gsettings", "writable", SCHEMA, key) != "true":
                raise ThemeError("日本語入力の配色設定が読み取り専用です。")
        files, restart = self._plan_files(panel)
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
        return self._write_applied(state, wanted, panel)

    def _write_applied(self, state, wanted, panel):
        state["previous_settings"] = state.get("applied_settings", SETTINGS) if state["applied"] else state["settings"]
        state["applied_settings"] = wanted
        state["applied"] = False
        state["follow"] = True
        state["panel"] = str(panel) if panel else None
        atomic_write(self.state, json.dumps(state, ensure_ascii=False, indent=2))
        try:
            for entry in state["files"]:
                atomic_write(Path(entry["path"]), entry["after"])
            for key, value in wanted.items():
                self._set(key, value)
            state["applied"] = True
            state.pop("previous_settings", None)
            atomic_write(self.state, json.dumps(state, ensure_ascii=False, indent=2))
        except Exception as error:
            try:
                self._restore()
            except Exception as rollback:
                raise ThemeError(f"変更を完了できませんでした。復元用の記録を保持しています。\n{error}\n復元: {rollback}") from error
            raise ThemeError("変更を完了できなかったため元に戻しました。\n" + str(error)) from error
        return state["restart"]

    def sync(self, name):
        if not self.state.is_file():
            return False
        with self.locked():
            state = json.loads(self.state.read_text(encoding="utf-8"))
            if not state.get("follow") or not state.get("applied"):
                return False
            wanted = theme_settings(name)
            if state.get("applied_settings") == wanted:
                return False
            self.compatible_panel()
            self._check_state(state, applied=True)
            # Only switch the preinstalled GTK theme, never the daemon/engine.
            state["previous_settings"] = state["applied_settings"]
            state["applied_settings"] = wanted
            state["applied"] = False
            atomic_write(self.state, json.dumps(state, ensure_ascii=False, indent=2))
            try:
                self._set("custom-theme", wanted["custom-theme"])
                state["applied"] = True
                state.pop("previous_settings", None)
                atomic_write(self.state, json.dumps(state, ensure_ascii=False, indent=2))
            except Exception as error:
                raise ThemeError("候補の配色を切り替えられませんでした。「元の配色に戻す」で復元できます。\n" + str(error)) from error
            return True

    def _check_state(self, state, applied=False):
        for entry in state["files"]:
            path = Path(entry["path"])
            current = path.read_text(encoding="utf-8") if path.exists() else None
            expected = (entry["after"],) if applied else (entry["before"], entry["after"])
            if path.is_symlink() or current not in expected:
                raise ThemeError("適用後に設定が編集されています。上書きせず中止しました: " + str(path))
        for key, original in state["settings"].items():
            target = state.get("applied_settings", SETTINGS)[key]
            expected = (target,) if applied else (original, target, state.get("previous_settings", {}).get(key))
            if self._get(key) not in expected:
                raise ThemeError("適用後にIBusの配色設定が変わっています。上書きせず中止しました。")

    def restore(self):
        with self.locked():
            return self._restore()

    def _restore(self):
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
        # GTK_THEME overrides GtkSettings and prevents live theme switching.
        # The custom theme is scoped to IBus by its panel settings instead.
        environment.pop("GTK_THEME", None)
        if state["restart"]:
            environment["IBUS_COMPONENT_PATH"] = str(theme.private_components)
        panel = theme.compatible_panel()
        if state.get("panel") != (str(panel) if panel else None):
            raise ThemeError("候補表示の版が変わっています。一度元の配色へ戻してください。")
    else:
        panel = None
        # A restored session must not retain our private component override.
        if environment.get("IBUS_COMPONENT_PATH") == str(theme.private_components):
            environment.pop("IBUS_COMPONENT_PATH")
        if environment.get("GTK_THEME", "").startswith(THEME):
            environment.pop("GTK_THEME")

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
        args = ["ibus-daemon", "--replace", "--daemonize", "--xim", "--cache=refresh"]
        if panel is not None:
            args.append("--panel=" + shlex.quote(str(panel)))
        result = run(args,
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


def diagnostic_report(theme=None):
    theme = theme or CandidateTheme()
    lines = []
    for label, args in (("IBus", ("ibus", "version")),
                        ("パッケージ", ("dpkg-query", "-W", "-f=${Version}", "ibus")),
                        ("入力方式", ("ibus", "engine")),
                        ("候補テーマ", ("gsettings", "get", SCHEMA, "custom-theme"))):
        try:
            lines.append(label + ": " + theme.run(*args))
        except ThemeError as error:
            lines.append(label + ": " + str(error))
    try:
        panel = theme.compatible_panel()
        lines.append("互換性: 修復版を利用できます" if panel else "互換性: 既知の残留問題の対象版ではありません")
    except (ThemeError, OSError, ValueError) as error:
        lines.append(str(error))
    if theme.state.exists():
        try:
            state = json.loads(theme.state.read_text(encoding="utf-8"))
            theme._check_state(state, applied=bool(state.get("applied")))
            lines.append("配色追従: " + ("有効" if state.get("follow") and state.get("applied") else "未完了／旧設定"))
        except (ThemeError, OSError, ValueError) as error:
            lines.append("設定の確認: " + str(error))
    else:
        lines.append("配色追従: 無効")
    return "\n".join(lines)


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["--restart"]:
            restart_input_method()
            print("日本語入力を再起動し、元の入力方式に戻しました。", flush=True)
        elif len(sys.argv) == 3 and sys.argv[1] == "--sync":
            CandidateTheme().sync(sys.argv[2])
        elif sys.argv[1:] == ["--diagnose"]:
            print(diagnostic_report(), flush=True)
        else:
            raise ThemeError("この補助プログラムはアプリの配色設定から実行してください。")
    except (ThemeError, OSError, ValueError) as error:
        print(str(error), file=sys.stderr, flush=True)
        raise SystemExit(1)
