"""Build the upstream IBus 1.5.32 popup fix without replacing OS binaries.

Source is obtained through signed Debian APT metadata for the exact installed
source version. Only build dependencies need sudo; compilation and the final
candidate-panel copy remain user-local. Run explicitly from the app menu.
"""
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile

from .ime_theme import CandidateTheme, ThemeError, atomic_write, ibus_version

FIX = "2a3f38079b63c0023b3647edbf1a22a423b26728"


def patch_sources(source):
    """Apply the functional changes of upstream 2a3f380, or change nothing."""
    candidate = source / "ui/gtk3/candidatepanel.vala"
    panel = source / "ui/gtk3/panel.vala"
    old_candidate = candidate.read_text(encoding="utf-8")
    old_panel = panel.read_text(encoding="utf-8")
    before = "public new void show() {\n        m_toplevel.show_all();"
    after = "public new void show() {\n        m_toplevel.show();"
    condition = "if (m_wayland_object_path == null) {"
    if old_candidate.count(before) != 1 or old_panel.count(condition) != 2:
        raise ThemeError("IBusのソースが想定と異なるため修復を中止しました。")
    # Check all contexts before writing either source file.
    atomic_write(candidate, old_candidate.replace(before, after))
    atomic_write(panel, old_panel.replace(condition,
                                        "if (m_is_wayland && m_wayland_object_path == null) {"))


def install_panel(binary, source_version, theme):
    if theme.run("dpkg-query", "-W", "-f=${source:Version}", "ibus") != source_version:
        raise ThemeError("準備中にIBusの版が変わりました。もう一度修復版を準備してください。")
    # --help also checks the host architecture and dynamic library linkage.
    try:
        subprocess.run([str(binary), "--help"], check=True, timeout=10,
                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    except subprocess.CalledProcessError as error:
        detail = (error.stderr or b"").decode("utf-8", "replace")
        raise ThemeError("修復版をこの端末で実行できませんでした。\n" + detail) from error
    theme.repair_dir.mkdir(parents=True, exist_ok=True)
    target = theme.repair_dir / "ibus-ui-gtk3"
    if target.is_symlink() or (theme.repair_dir / "manifest.json").is_symlink():
        raise ThemeError("修復版の保存先を確認できません。")
    fd, temporary = tempfile.mkstemp(dir=theme.repair_dir, prefix=".panel-")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(binary.read_bytes())
            os.fchmod(stream.fileno(), 0o700)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
    finally:
        Path(temporary).unlink(missing_ok=True)
    atomic_write(theme.repair_dir / "manifest.json", json.dumps({
        "fix": FIX, "source_version": source_version,
        "sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
    }, ensure_ascii=False, indent=2))


def prepare(theme=None):
    theme = theme or CandidateTheme()
    if os.geteuid() == 0:
        raise ThemeError("この準備は通常のユーザーで実行してください。必要な場面だけsudoを使います。")
    if ibus_version(theme.run("ibus", "version")) != (1, 5, 32):
        print("IBus 1.5.32系ではありません。配色メニューの「背景色に合わせる」をお試しください。")
        return
    release = platform.freedesktop_os_release()
    if release.get("ID") != "debian" or release.get("VERSION_CODENAME") != "trixie":
        raise ThemeError("この修復準備はDebian trixie専用です。入力システムの状態を共有してください。")
    source_version = theme.run("dpkg-query", "-W", "-f=${source:Version}", "ibus")
    if not source_version.startswith("1.5.32") or any(c.isspace() for c in source_version):
        raise ThemeError("DebianのIBusソース版を確認できません。")
    for tool in ("sudo", "apt-get", "dpkg-deb"):
        if shutil.which(tool) is None:
            raise ThemeError(tool + " が見つかりません。")
    cache = Path(os.environ.get("XDG_CACHE_HOME", str(Path.home() / ".cache"))) / "pomera-outliner"
    cache.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(cache).free < 1024 ** 3:
        raise ThemeError("修復版の作成には空き容量が少なくとも1GB必要です。")
    print("IBusの候補表示だけに上流の修正を取り込みます。OSのIBus本体は置き換えません。", flush=True)
    print("ビルド用パッケージの導入時にsudoのパスワードを求めます。作成には時間がかかります。", flush=True)
    with tempfile.TemporaryDirectory(prefix="ibus-repair-", dir=cache) as temporary:
        work = Path(temporary)
        lists = work / "lists"
        (lists / "partial").mkdir(parents=True)
        apt_cache = work / "apt-cache"
        (apt_cache / "archives/partial").mkdir(parents=True)
        sources = work / "sources.list"
        sources.write_text("deb-src [signed-by=/usr/share/keyrings/debian-archive-keyring.gpg] "
                           "https://deb.debian.org/debian trixie main\n", encoding="utf-8")
        source_options = ["-o", "Dir::Etc::sourcelist=" + str(sources),
                          "-o", "Dir::Etc::sourceparts=-", "-o", "Dir::State::lists=" + str(lists),
                          "-o", "Dir::Cache=" + str(apt_cache)]

        def run(args, cwd=work):
            print("\n実行: " + " ".join(args), flush=True)
            subprocess.run(args, cwd=cwd, check=True)

        # No foreign distribution, unsigned downloads, permanent source-list
        # changes, blanket upgrade, or installation of rebuilt .deb packages.
        run(["sudo", "apt-get", "update"])
        run(["sudo", "apt-get", "--no-remove", "install", "build-essential", "dpkg-dev", "fakeroot"])
        run(["apt-get", *source_options, "update"])
        run(["apt-get", *source_options, "source", "ibus=" + source_version])
        roots = [path for path in work.glob("ibus-*") if (path / "debian/control").is_file()]
        if len(roots) != 1:
            raise ThemeError("IBusのソースを一つに特定できません。")
        source = roots[0]
        downloaded_version = subprocess.check_output(
            ["dpkg-parsechangelog", "-S", "Version"], cwd=source, text=True).strip()
        if downloaded_version != source_version:
            raise ThemeError("取得したソースと実機のIBusの版が一致しません。")
        run(["sudo", "apt-get", "--no-remove", "build-dep", str(source)])
        patch_sources(source)
        run(["dpkg-buildpackage", "-b", "-uc", "-us", "-J1"], cwd=source)
        packages = []
        for path in work.glob("ibus_*.deb"):
            name = subprocess.check_output(["dpkg-deb", "-f", str(path), "Package"], text=True).strip()
            version = subprocess.check_output(["dpkg-deb", "-f", str(path), "Version"], text=True).strip()
            if name == "ibus" and version == source_version:
                packages.append(path)
        if len(packages) != 1:
            raise ThemeError("作成したIBusパッケージを一つに特定できません。")
        extracted = work / "extracted"
        run(["dpkg-deb", "-x", str(packages[0]), str(extracted)])
        binaries = list(extracted.rglob("ibus-ui-gtk3"))
        if len(binaries) != 1 or not binaries[0].is_file() or binaries[0].is_symlink():
            raise ThemeError("修復した候補表示プログラムを確認できません。")
        with theme.locked():
            install_panel(binaries[0], source_version, theme)
    print("\n修復版を準備しました。アウトライナーに戻り、\n"
          "表示 → 変換候補の配色 → 背景色に合わせる を選んでください。", flush=True)


if __name__ == "__main__":
    try:
        prepare()
    except (ThemeError, OSError, ValueError, subprocess.SubprocessError) as error:
        print("\n修復版を準備できませんでした。現在の入力設定は変更していません。\n" + str(error),
              file=sys.stderr, flush=True)
        raise SystemExit(1)
