#!/usr/bin/env python3
"""Update the application from its public GitHub repository, without Git.

Only application files are installed. Manuscripts, settings, virtual
environments and Syncthing data are never selected from the download.
"""
import argparse
import ast
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
from http.client import HTTPException, IncompleteRead
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import socket
import ssl
import stat
import sys
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zipfile import BadZipFile, ZipFile


REPOSITORY = "nontimoni/pomera-outliner"
BRANCH = "main"
MAX_DOWNLOAD = 32 * 1024 * 1024
MAX_UNPACKED = 64 * 1024 * 1024
MAX_FILE = 8 * 1024 * 1024
MAX_ENTRIES = 4096
DOWNLOAD_ATTEMPTS = 3
STATE_FILE = ".github-update.json"
REQUIRED_FILES = {
    "launch.sh", "update.py", "update.sh", "requirements.txt",
    "pomera/__init__.py", "pomera/__main__.py", "pomera/app.py", "pomera/startup.py",
    "pomera/model.py", "pomera/storage.py", "pomera/session.py",
    "pomera/vertical.py", "pomera/vertical_view.py",
    "pomera/plain_view.py", "pomera/plain_vertical.py",
    "pomera/wrapped_view.py", "pomera/ime_theme.py", "pomera/ime.py", "pomera/pointer.py",
    "pomera/canvas_model.py", "pomera/canvas_storage.py", "pomera/canvas_view.py",
    "pomera/sync.py", "pomera/sync_transport.py", "pomera/sync_ui.py",
    "pomera/phone_ui.py", "pomera/phone_connect.py", "pomera/phone_crypto.py",
    "pomera/_qrcodegen.py", "pomera/qr_widget.py", "pomera/sync_pairing.py",
}
ROOT_FILES = {"launch.sh", "launch.command", "update.py", "update.sh",
              "requirements.txt", "README.md", "VALIDATION.md", "PERFORMANCE.md"}
EXECUTABLE_FILES = {"launch.sh", "launch.command", "update.sh"}


class UpdateError(Exception):
    pass


def _check_url(url):
    try:
        parsed = urlsplit(url)
        allowed = (parsed.scheme == "https" and parsed.hostname in
                   {"api.github.com", "codeload.github.com"}
                   and not parsed.username and not parsed.password and parsed.port in (None, 443))
    except ValueError:
        allowed = False
    if not allowed:
        raise UpdateError("GitHub以外のダウンロード先へは接続しません。")


class _GitHubRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def read_remote(url, limit=MAX_DOWNLOAD):
    _check_url(url)
    started = time.monotonic()
    for attempt in range(1, DOWNLOAD_ATTEMPTS + 1):
        try:
            return _read_remote_once(url, limit, started)
        except HTTPError as error:
            error.close()
            if error.code not in (408, 500, 502, 503, 504):
                raise
            failure = error
        except (HTTPException, URLError, OSError) as error:
            # A certificate failure is not fixed by downloading again. Keep
            # normal TLS validation, including when urllib wraps the error.
            if isinstance(getattr(error, "reason", error), ssl.SSLCertVerificationError):
                raise UpdateError("GitHubの証明書を確認できません。端末の日時と接続を確認してください。") from error
            failure = error
        if attempt == DOWNLOAD_ATTEMPTS:
            raise UpdateError("GitHubから更新データを受信できませんでした（3回試行）。"
                              "接続を確認して、もう一度更新してください。アプリは変更していません。") from failure
        if time.monotonic() - started >= 180:
            raise UpdateError("ダウンロードが時間切れになりました。再実行してください。") from failure
        print(f"通信に失敗しました。更新データを最初から取り直します（{attempt + 1}/{DOWNLOAD_ATTEMPTS}）。", flush=True)
        time.sleep(attempt)


def _read_remote_once(url, limit, started):
    """Discard a failed response completely; never join bytes across retries."""
    request = Request(url, headers={"User-Agent": "Pomera-Outliner-Updater",
                                   "Accept": "application/vnd.github+json"})
    with build_opener(_GitHubRedirects()).open(request, timeout=20) as response:
        _check_url(response.geturl())
        length = response.getheader("Content-Length")
        expected = None
        # Chunked framing takes precedence over Content-Length.
        if length is not None and response.getheader("Transfer-Encoding", "").lower() != "chunked":
            if not length.isascii() or not length.isdecimal():
                raise UpdateError("更新データのサイズ情報が不正です。")
            expected = int(length)
            if expected > limit:
                raise UpdateError("更新ファイルが容量の上限を超えています。")
        result = bytearray()
        while True:
            if time.monotonic() - started > 180:
                raise UpdateError("ダウンロードが時間切れになりました。再実行してください。")
            chunk = response.read(min(65536, limit + 1 - len(result)))
            if not chunk:
                if expected is not None and len(result) != expected:
                    raise IncompleteRead(b"", max(0, expected - len(result)))
                return bytes(result)
            result.extend(chunk)
            if len(result) > limit:
                raise UpdateError("更新ファイルが容量の上限を超えています。")


def latest_commit():
    url = f"https://api.github.com/repos/{REPOSITORY}/git/ref/heads/{BRANCH}"
    try:
        payload = json.loads(read_remote(url, 1024 * 1024))
        obj = payload["object"]
        commit = obj["sha"]
        if obj["type"] != "commit" or not re.fullmatch(r"[0-9a-f]{40}", commit):
            raise ValueError()
        return commit
    except (KeyError, TypeError, ValueError) as error:
        raise UpdateError("GitHubから更新版の番号を取得できませんでした。") from error


def _installable(path):
    parts = PurePosixPath(path).parts
    return (path in ROOT_FILES or
            len(parts) == 2 and parts[0] == "pomera" and parts[1].endswith(".py") or
            len(parts) == 2 and parts[0] == "linux" and
            (parts[1].endswith(".md") or parts[1].endswith(".desktop.example")))


def validate_archive(data, commit):
    """Return the validated installable bytes, never extracting archive paths."""
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise UpdateError("更新版の番号が不正です。")
    expected_root = REPOSITORY.split("/")[1] + "-" + commit
    selected, seen, selected_names, total = {}, set(), set(), 0
    try:
        with ZipFile(io.BytesIO(data)) as archive:
            infos = archive.infolist()
            if len(infos) > MAX_ENTRIES:
                raise UpdateError("更新ZIPのファイル数が上限を超えています。")
            for info in infos:
                name = info.orig_filename.rstrip("/")
                parts = name.split("/")
                if (not name or "\\" in name or "\x00" in name or ":" in name
                        or any(part in ("", ".", "..") for part in parts)
                        or parts[0] != expected_root or name in seen):
                    raise UpdateError("更新ZIPに不正なパスがあります。")
                seen.add(name)
                file_type = stat.S_IFMT(info.external_attr >> 16)
                if file_type not in (0, stat.S_IFREG, stat.S_IFDIR):
                    raise UpdateError("更新ZIPに通常のファイル以外が含まれています。")
                total += info.file_size
                if info.file_size > MAX_FILE or total > MAX_UNPACKED:
                    raise UpdateError("更新ZIPの展開サイズが上限を超えています。")
                if info.is_dir():
                    continue
                path = "/".join(parts[1:])
                if _installable(path):
                    if path.casefold() in selected_names:
                        raise UpdateError("更新ZIPのファイル名が重複しています。")
                    selected_names.add(path.casefold())
                    selected[path] = archive.read(info)
    except (BadZipFile, RuntimeError, OSError) as error:
        raise UpdateError("更新ZIPを読み込めません。アプリは変更していません。") from error
    if not REQUIRED_FILES.issubset(selected):
        missing = ", ".join(sorted(REQUIRED_FILES - selected.keys()))
        raise UpdateError("更新版に必要なファイルがありません: " + missing)
    try:
        for path, content in selected.items():
            if path.endswith(".py"):
                compile(content, path, "exec")
        version_from_source(selected["pomera/__init__.py"])
    except (SyntaxError, UnicodeError, ValueError) as error:
        raise UpdateError("更新版はこのPythonで読み込めません。アプリは変更していません。") from error
    return selected


def version_from_source(source):
    for node in ast.parse(source).body:
        if (isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and
                t.id == "__version__" for t in node.targets)):
            value = ast.literal_eval(node.value)
            if isinstance(value, str) and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", value):
                return value
    raise ValueError("アプリのバージョンが不正です。")


def _pid_alive(pid):
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def ensure_app_closed(app_dir, state_dir=None):
    candidates = {app_dir / "data", Path.home() / "Documents/pomera-outliner"}
    if state_dir is not None:
        candidates.add(Path(state_dir).expanduser().resolve())
    for directory in candidates:
        lock_path = directory / "session.json.lock"
        if not lock_path.exists():
            continue
        try:
            lines = lock_path.read_text(encoding="utf-8").splitlines()
            pid = int(lines[0])
            local = len(lines) < 3 or lines[2] in (socket.gethostname(), "")
        except (OSError, ValueError, IndexError, UnicodeError) as error:
            raise UpdateError("アプリの使用状態を確認できません。アプリを閉じて再実行してください。") from error
        if local and _pid_alive(pid):
            raise UpdateError("アウトライナーが開いています。原稿を保存し、Alt+F4などでアプリを終了してから更新してください。")
    # Also catch Linux launches with a custom --state-dir, without depending
    # on procps or PyQt being importable in this standalone updater.
    proc = Path("/proc")
    if proc.is_dir():
        for entry in proc.iterdir():
            if not entry.name.isdigit():
                continue
            try:
                args = (entry / "cmdline").read_bytes().split(b"\0")
                module = any(args[i:i + 2] == [b"-m", b"pomera"] for i in range(len(args) - 1))
                if module and (entry / "cwd").resolve() == app_dir:
                    raise UpdateError("アウトライナーが開いています。保存してアプリを終了してから更新してください。")
            except (OSError, RuntimeError):
                continue


def _safe_target(app_dir, relative):
    target = app_dir / relative
    for parent in (target, *target.parents):
        if parent == app_dir:
            break
        if parent.is_symlink():
            raise UpdateError("更新先にシンボリックリンクがあります: " + str(parent))
        if parent.exists() and parent != target and not parent.is_dir():
            raise UpdateError("更新先のフォルダーが不正です: " + str(parent))
    if target.exists() and not target.is_file():
        raise UpdateError("更新先が通常のファイルではありません: " + str(target))
    return target


@contextmanager
def update_lock(app_dir):
    path = app_dir / ".app-update.lock"
    if path.is_symlink():
        raise UpdateError("更新ロックが不正です。")
    with path.open("a+b") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise UpdateError("アプリまたは別の更新処理が使用中です。終了してから再実行してください。") from error
        try:
            yield
        finally:
            fcntl.flock(stream, fcntl.LOCK_UN)


def apply_update(app_dir, files, commit):
    """Install validated bytes with a backup and rollback; return backup path."""
    app_dir = Path(app_dir).expanduser().resolve()
    if not app_dir.is_dir() or not (app_dir / "pomera/app.py").is_file():
        raise UpdateError("アプリが見つかりません。--app-dirでインストール先を指定してください。")
    if (not re.fullmatch(r"[0-9a-f]{40}", commit) or not REQUIRED_FILES.issubset(files)
            or any(not _installable(p) for p in files)):
        raise UpdateError("更新対象のファイルが不正です。")
    if len({name.casefold() for name in files}) != len(files):
        raise UpdateError("更新対象のファイル名が重複しています。")
    version = version_from_source(files["pomera/__init__.py"])
    payload = dict(files)
    payload[STATE_FILE] = (json.dumps({"repository": REPOSITORY, "commit": commit,
                                     "version": version}, ensure_ascii=False, indent=2) + "\n").encode()
    targets = {name: _safe_target(app_dir, name) for name in payload}
    changed = {name: content for name, content in payload.items()
               if not targets[name].exists() or targets[name].read_bytes() != content
               or (name in EXECUTABLE_FILES and not targets[name].stat().st_mode & stat.S_IXUSR)}
    if not changed:
        return None
    backup_root = app_dir.parent / ("." + app_dir.name + "-updates")
    if backup_root.is_symlink():
        raise UpdateError("バックアップ先がシンボリックリンクです。")
    backup_root.mkdir(mode=0o700, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup = Path(tempfile.mkdtemp(prefix=stamp + "-" + commit[:12] + "-", dir=backup_root))
    applied, created_dirs = [], []
    with tempfile.TemporaryDirectory(prefix=".pomera-stage-", dir=app_dir.parent) as temp:
        stage = Path(temp)
        # Complete every backup and staged file before the first replacement.
        for name, content in changed.items():
            staged = stage / name
            staged.parent.mkdir(parents=True, exist_ok=True)
            staged.write_bytes(content)
            mode = 0o755 if name in EXECUTABLE_FILES else 0o644
            staged.chmod(mode)
            if targets[name].exists():
                original = backup / name
                original.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(targets[name], original)
        (backup / "update-manifest.json").write_text(json.dumps({
            "commit": commit, "version": version, "files": sorted(changed),
            "new_files": sorted(name for name in changed if not targets[name].exists()),
        }, indent=2) + "\n", encoding="utf-8")
        try:
            for name in sorted(changed):
                target = _safe_target(app_dir, name)
                if not target.parent.exists():
                    target.parent.mkdir(parents=True)
                    created_dirs.append(target.parent)
                os.replace(stage / name, target)
                applied.append(name)
        except BaseException as error:
            failures = []
            for name in reversed(applied):
                try:
                    original = backup / name
                    if original.exists():
                        restore = stage / name
                        restore.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(original, restore)
                        os.replace(restore, targets[name])
                    else:
                        targets[name].unlink()
                except OSError:
                    failures.append(name)
            for directory in reversed(created_dirs):
                try:
                    directory.rmdir()
                except OSError:
                    pass
            if failures:
                raise UpdateError("更新と復元に失敗しました。バックアップを保持しています: " + str(backup)) from error
            raise UpdateError("更新に失敗したため元のアプリへ戻しました。バックアップ: " + str(backup)) from error
    return backup


def main(argv=None):
    parser = argparse.ArgumentParser(description="GitHubからPomera Outlinerのアプリ本体を更新")
    parser.add_argument("--app-dir", type=Path, default=Path(__file__).resolve().parent,
                        help="アプリのフォルダー（初回の更新スクリプトを別の場所に置いた場合に指定）")
    parser.add_argument("--state-dir", type=Path, help="独自の原稿保存領域を使っている場合に指定")
    parser.add_argument("--check", action="store_true", help="GitHubの最新コミットだけを確認し、更新しない")
    args = parser.parse_args(argv)
    app_dir = args.app_dir.expanduser().resolve()
    try:
        if not app_dir.is_dir() or not (app_dir / "pomera/app.py").is_file():
            raise UpdateError("アプリが見つかりません。--app-dirでインストール先を指定してください。")
        print("GitHubの更新版を確認しています…", flush=True)
        commit = latest_commit()
        if args.check:
            print("GitHub main: " + commit)
            return 0
        with update_lock(app_dir):
            ensure_app_closed(app_dir, args.state_dir)
            print("更新ファイルをダウンロードしています…", flush=True)
            data = read_remote(f"https://codeload.github.com/{REPOSITORY}/zip/{commit}")
            print("更新ファイルを検証しています…", flush=True)
            files = validate_archive(data, commit)
            ensure_app_closed(app_dir, args.state_dir)
            print("更新を適用しています…", flush=True)
            backup = apply_update(app_dir, files, commit)
        print("更新完了: Pomera Outliner " + version_from_source(files["pomera/__init__.py"]))
        if backup:
            print("以前のアプリのバックアップ: " + str(backup))
        else:
            print("すでに最新の内容です。")
        print("原稿・表示設定・同期データはそのままです。アプリを開き直してください。")
        return 0
    except (UpdateError, HTTPError, URLError, OSError, ValueError) as error:
        print("更新できませんでした: " + str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
