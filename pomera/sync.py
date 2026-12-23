"""Exchange immutable whole-document revisions, never live editor files.

The exchange directory can be replicated by Syncthing. Device-local bindings,
locks, editor sessions and backups stay outside it. Concurrent edits form two
heads; neither is discarded or automatically chosen. The UI must save its open
buffers before calling sync(), and reload only paths returned as updated.
"""
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import tempfile
import unicodedata
import zlib
from uuid import uuid4
from zipfile import ZipFile, ZIP_DEFLATED, ZIP_STORED, BadZipFile

from .model import Outline
from .storage import AtomicStore


ID = re.compile(r"^[0-9a-f]{32}$")
HASH = re.compile(r"^[0-9a-f]{64}$")
# Bounds apply to one transferred document, not to outline editing itself.
MAX_FILES = 10000
MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_TOTAL_BYTES = 128 * 1024 * 1024
MAX_MANIFEST_BYTES = 2 * 1024 * 1024
IGNORED_NAMES = {".DS_Store", "__pycache__", ".git", ".venv", "session.json", "pomera-settings.ini"}


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _sha(payload):
    return hashlib.sha256(payload).hexdigest()


def _sync_directory(path):
    # Some filesystems do not support directory fsync. File contents still
    # receive a mandatory fsync before any atomic rename on those systems.
    try:
        descriptor = os.open(path, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    except OSError:
        pass


def _text(value, maximum=160):
    return isinstance(value, str) and 0 < len(value) <= maximum and not any(ord(c) < 32 or ord(c) == 127 for c in value)


def _safe_name(name):
    if not isinstance(name, str) or not name or len(name) > 1024 or "\\" in name or ":" in name:
        raise ValueError("同期データのファイル名が不正です。")
    path = PurePosixPath(name)
    parts = name.split("/")
    if path.is_absolute() or len(parts) > 32 or any(p in ("", ".", "..") for p in parts):
        raise ValueError("同期データの保存先が不正です。")
    if any(ord(c) < 32 or ord(c) == 127 for c in name):
        raise ValueError("同期データのファイル名が不正です。")
    return name


def _ignored(relative):
    return any(part in IGNORED_NAMES or part.endswith((".lock", ".tmp", ".bak"))
               or part.startswith((".pomera-transaction-", ".pomera-sync-")) for part in relative.parts)


def _canonical(path):
    raw = Path(path).expanduser()
    if raw.is_symlink() or (raw.name == "root.md" and raw.parent.is_symlink()):
        raise ValueError("シンボリックリンクは同期対象にできません。")
    path = raw.resolve()
    return path / "root.md" if path.is_dir() or path.suffix.lower() == ".thinkdraw" else path


def _semantic_digest(kind, files):
    hashes = {}
    for name, payload in files.items():
        if (kind == "outline" and name == "document.json") or (kind == "thinkdraw" and name == ".thinkdraw/pomera.json"):
            data = json.loads(payload)
            if not isinstance(data, dict):
                raise ValueError("原稿の形式が不正です。")
            data.pop("selected_id", None)
            data.pop("focus_id", None)
            payload = _json(data)
        hashes[name] = _sha(payload)
    return _sha(_json(hashes))


def _raw_digest(files):
    return _sha(_json({name: _sha(payload) for name, payload in files.items()}))


def _identity(metadata):
    # Include the change time: file copies can preserve size and mtime.
    return (metadata.st_dev, metadata.st_ino, metadata.st_size, metadata.st_mtime_ns, metadata.st_ctime_ns)


@dataclass
class SyncResult:
    updated_paths: list = field(default_factory=list)
    imported_paths: list = field(default_factory=list)
    conflicts: list = field(default_factory=list)
    published: int = 0
    errors: list = field(default_factory=list)


@dataclass(frozen=True)
class Revision:
    document_id: str
    revision_id: str
    kind: str
    digest: str
    title: str
    device_id: str
    device_name: str
    created: str
    parents: tuple
    package: Path


@dataclass
class Snapshot:
    kind: str
    files: dict
    digest: str
    raw_digest: str


class SyncEngine:
    def __init__(self, state_dir, exchange_dir, device_name=None):
        self.state_dir = Path(state_dir).expanduser().resolve()
        self.exchange_dir = Path(exchange_dir).expanduser().resolve()
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.exchange_dir.mkdir(parents=True, exist_ok=True)
        self.state_path = self.state_dir / "sync-state.json"
        self.recovery_path = self.state_dir / "sync-recovery.json"
        self._cache = {}
        self._clean = {}
        self._stored_state = None
        self._recover()
        self.bindings = {}
        self.device_id = uuid4().hex
        self.device_name = device_name or "この端末"
        if self.state_path.exists():
            self._stored_state = self.state_path.read_bytes()
            data = json.loads(self._stored_state.decode("utf-8"))
            if not isinstance(data, dict) or data.get("version") != 1 or not ID.fullmatch(str(data.get("device_id", ""))):
                raise ValueError("同期の端末設定が不正です。原稿は変更していません。")
            if not isinstance(data.get("bindings"), dict) or not _text(data.get("device_name"), 128):
                raise ValueError("同期の原稿設定が不正です。")
            self.device_id = data["device_id"]
            self.device_name = device_name or data["device_name"]
            for doc_id, binding in data["bindings"].items():
                if not ID.fullmatch(doc_id) or not isinstance(binding, dict):
                    raise ValueError("同期の原稿IDが不正です。")
                if (not isinstance(binding.get("path"), str) or not Path(binding["path"]).is_absolute()
                        or binding.get("kind") not in ("outline", "thinkdraw") or not _text(binding.get("title"))
                        or any(binding.get(key) is not None and not HASH.fullmatch(str(binding[key])) for key in ("base", "digest"))):
                    raise ValueError("同期の原稿設定が不正です。")
                self.bindings[doc_id] = dict(binding)
        if not _text(self.device_name, 128):
            raise ValueError("端末名は1〜128文字で指定してください。")
        self._save_state()

    def _save_state(self):
        payload = _json({"version": 1, "device_id": self.device_id,
                         "device_name": self.device_name, "bindings": self.bindings}) + b"\n"
        if self._stored_state == payload and self.state_path.is_file():
            return
        AtomicStore._replace_bytes(self.state_path, payload)
        _sync_directory(self.state_dir)
        self._stored_state = payload

    def is_conflict_path(self, path):
        return Path(path).expanduser().resolve().is_relative_to(self.state_dir / "sync-conflicts")

    def title_for_path(self, path):
        # Editor paths are normally already canonical. Avoid resolving every
        # path component on the SD card on each textChanged notification.
        key = str(path)
        for binding in self.bindings.values():
            if binding["path"] == key:
                return binding["title"]
        target = _canonical(path)
        return next((b["title"] for b in self.bindings.values() if Path(b["path"]) == target), None)

    def register(self, path, title=None):
        path = _canonical(path)
        if (path.is_relative_to(self.exchange_dir) or path in (self.state_path, self.recovery_path)
                or path.name in IGNORED_NAMES or self.is_conflict_path(path)):
            raise ValueError("同期用のデータや設定ファイルは原稿として登録できません。")
        for doc_id, binding in self.bindings.items():
            if Path(binding["path"]) == path:
                if title is not None and title != binding["title"]:
                    if not _text(title):
                        raise ValueError("原稿名は1〜160文字で指定してください。")
                    binding["title"] = title
                    self._save_state()
                return doc_id
        snapshot = self._snapshot(path)
        if snapshot.kind == "thinkdraw" and self.exchange_dir.is_relative_to(path.parent):
            raise ValueError("同期フォルダーをThinkDraw原稿の中に置くことはできません。")
        title = title or (path.parent.stem if snapshot.kind == "thinkdraw" else path.stem)
        if not _text(title):
            raise ValueError("原稿名は1〜160文字で指定してください。")
        doc_id = uuid4().hex
        self.bindings[doc_id] = {"path": str(path), "kind": snapshot.kind, "title": title, "base": None, "digest": None}
        self._save_state()
        return doc_id

    def _snapshot(self, path):
        path = _canonical(path)
        if not path.is_file():
            raise FileNotFoundError("同期する原稿が見つかりません: " + str(path))
        kind = "thinkdraw" if path.name == "root.md" else "outline"
        if kind == "outline":
            files = {"document.json": self._read_source(path)}
        else:
            files, total = {}, 0
            inventory = self._inventory(path.parent)
            for name in inventory:
                source = path.parent / name
                relative = source.relative_to(path.parent)
                name = _safe_name(relative.as_posix())
                files[name] = self._read_source(source)
                total += len(files[name])
                if len(files) > MAX_FILES or total > MAX_TOTAL_BYTES:
                    raise ValueError("同期する1原稿の容量またはファイル数が上限を超えています。")
            if self._inventory(path.parent) != inventory:
                raise OSError("同期の準備中にThinkDraw原稿が変更されました。もう一度同期してください。")
        return self._validate_snapshot(kind, files)

    @staticmethod
    def _inventory(directory):
        result = {}
        for source in sorted(directory.rglob("*")):
            relative = source.relative_to(directory)
            if source.is_symlink():
                raise ValueError("ThinkDraw原稿内のシンボリックリンクは同期できません: " + str(relative))
            if _ignored(relative) or source.is_dir():
                continue
            metadata = source.stat()
            if not stat.S_ISREG(metadata.st_mode):
                raise ValueError("ThinkDraw原稿内に通常のファイルではない項目があります。")
            result[relative.as_posix()] = _identity(metadata)
        return result

    def _local_identity(self, path):
        if path.name == "root.md":
            if path.parent.is_symlink():
                raise ValueError("シンボリックリンクは同期対象にできません。")
            return self._inventory(path.parent)
        return _identity(path.lstat())

    @staticmethod
    def _read_source(path):
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(descriptor, "rb") as stream:
            before = os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_FILE_BYTES:
                raise ValueError("同期できない種類または容量のファイルです: " + str(path))
            payload = stream.read(MAX_FILE_BYTES + 1)
        after = path.lstat()
        if (not stat.S_ISREG(after.st_mode) or len(payload) > MAX_FILE_BYTES
                or (before.st_ino, before.st_size, before.st_mtime_ns) != (after.st_ino, after.st_size, after.st_mtime_ns)):
            raise OSError("同期の準備中に原稿が変更されました。もう一度同期してください。")
        return payload

    def _validate_snapshot(self, kind, files):
        if not files or len(files) > MAX_FILES or sum(map(len, files.values())) > MAX_TOTAL_BYTES:
            raise ValueError("同期する原稿の容量またはファイル数が不正です。")
        normalized, components = set(), {}
        for name, payload in files.items():
            _safe_name(name)
            if _ignored(PurePosixPath(name)):
                raise ValueError("同期内容に端末の設定または一時ファイルが含まれています。")
            folded = unicodedata.normalize("NFC", name).casefold()
            if folded in normalized or len(payload) > MAX_FILE_BYTES:
                raise ValueError("同期するファイル名が重複しているか、容量が上限を超えています。")
            normalized.add(folded)
            # APFS commonly ignores case and normalizes Unicode; a Linux
            # sender must not introduce ambiguous directories on the Mac.
            parts = name.split("/")
            for index in range(1, len(parts) + 1):
                prefix = "/".join(parts[:index])
                key = unicodedata.normalize("NFC", prefix).casefold()
                kind_at_path = "file" if index == len(parts) else "directory"
                if key in components and components[key] != (prefix, kind_at_path):
                    raise ValueError("同期内容のファイル名またはフォルダー名が重複しています。")
                components[key] = (prefix, kind_at_path)
        if kind == "outline":
            if set(files) != {"document.json"}:
                raise ValueError("アウトラインの同期内容が不正です。")
            Outline.from_dict(json.loads(files["document.json"]))
        elif kind == "thinkdraw":
            if "root.md" not in files:
                raise ValueError("ThinkDraw原稿にroot.mdがありません。")
            from .canvas_storage import CanvasStore
            with tempfile.TemporaryDirectory(prefix=".pomera-sync-validate-", dir=str(self.state_dir)) as directory:
                self._write_files(Path(directory), files)
                CanvasStore(directory).load()
        else:
            raise ValueError("同期する原稿の種類が不正です。")
        return Snapshot(kind, files, _semantic_digest(kind, files), _raw_digest(files))

    @staticmethod
    def _write_files(directory, files):
        directories = {directory}
        for name, payload in files.items():
            target = directory / _safe_name(name)
            target.parent.mkdir(parents=True, exist_ok=True)
            directories.update(parent for parent in target.parents if parent == directory or directory in parent.parents)
            with target.open("xb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
        for parent in sorted(directories, key=lambda item: len(item.parts), reverse=True):
            _sync_directory(parent)

    def _publish(self, doc_id, binding, snapshot, parents):
        manifest = {"version": 1, "document_id": doc_id, "kind": snapshot.kind,
                    "digest": snapshot.digest, "title": binding["title"],
                    "device_id": self.device_id, "device_name": self.device_name,
                    "created": datetime.now(timezone.utc).isoformat(timespec="microseconds"),
                    "parents": sorted(set(parents)),
                    "files": {name: {"sha256": _sha(payload), "size": len(payload)} for name, payload in snapshot.files.items()}}
        encoded = _json(manifest)
        if len(encoded) > MAX_MANIFEST_BYTES:
            raise ValueError("同期するファイルの一覧が大きすぎます。")
        revision_id = _sha(encoded)
        directory = self.exchange_dir / doc_id
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / (revision_id + ".pmsync")
        descriptor, temporary = tempfile.mkstemp(prefix=".revision-", suffix=".tmp", dir=str(directory))
        os.close(descriptor)
        try:
            with ZipFile(temporary, "w", ZIP_DEFLATED) as archive:
                archive.writestr("manifest.json", encoded)
                for name, payload in sorted(snapshot.files.items()):
                    archive.writestr("payload/" + name, payload)
            with open(temporary, "rb") as stream:
                os.fsync(stream.fileno())
            os.replace(temporary, target)
            _sync_directory(directory)
            _sync_directory(self.exchange_dir)
        finally:
            Path(temporary).unlink(missing_ok=True)
        revision = Revision(doc_id, revision_id, snapshot.kind, snapshot.digest, binding["title"],
                            self.device_id, self.device_name, manifest["created"], tuple(manifest["parents"]), target)
        return revision

    def _read_package(self, path):
        if path.is_symlink() or path.stat().st_size > MAX_TOTAL_BYTES + MAX_MANIFEST_BYTES:
            raise ValueError("同期パッケージの種類または容量が不正です。")
        with ZipFile(path) as archive:
            infos = archive.infolist()
            if not 2 <= len(infos) <= MAX_FILES + 1:
                raise ValueError("同期パッケージのファイル数が不正です。")
            seen, total = set(), 0
            for info in infos:
                name = _safe_name(info.filename)
                folded = unicodedata.normalize("NFC", name).casefold()
                mode = (info.external_attr >> 16) & 0xffff
                if (folded in seen or info.is_dir() or info.flag_bits & 1
                        or stat.S_IFMT(mode) not in (0, stat.S_IFREG)
                        or info.compress_type not in (ZIP_STORED, ZIP_DEFLATED)):
                    raise ValueError("同期パッケージに安全に展開できない項目があります。")
                seen.add(folded)
                limit = MAX_MANIFEST_BYTES if name == "manifest.json" else MAX_FILE_BYTES
                if info.file_size > limit:
                    raise ValueError("同期パッケージのファイルが大きすぎます。")
                total += info.file_size
            if total > MAX_TOTAL_BYTES + MAX_MANIFEST_BYTES:
                raise ValueError("同期パッケージの展開容量が大きすぎます。")
            manifest_bytes = archive.read("manifest.json")
            data = json.loads(manifest_bytes)
            if (not isinstance(data, dict) or data.get("version") != 1
                    or not ID.fullmatch(str(data.get("document_id", "")))
                    or not ID.fullmatch(str(data.get("device_id", "")))
                    or data.get("kind") not in ("outline", "thinkdraw")
                    or not HASH.fullmatch(str(data.get("digest", "")))
                    or not _text(data.get("title")) or not _text(data.get("device_name"), 128)
                    or not isinstance(data.get("created"), str) or len(data["created"]) > 64
                    or not isinstance(data.get("parents"), list)
                    or len(data["parents"]) > MAX_FILES
                    or any(not isinstance(p, str) or not HASH.fullmatch(p) for p in data["parents"])
                    or len(set(data["parents"])) != len(data["parents"])
                    or not isinstance(data.get("files"), dict)):
                raise ValueError("同期パッケージの管理情報が不正です。")
            datetime.fromisoformat(data["created"])
            revision_id = _sha(_json(data))
            if path.stem != revision_id or path.parent.name != data["document_id"] or revision_id in data["parents"]:
                raise ValueError("同期パッケージのIDが一致しません。")
            names = {"manifest.json"} | {"payload/" + _safe_name(name) for name in data["files"]}
            if names != {info.filename for info in infos}:
                raise ValueError("同期パッケージのファイル一覧が一致しません。")
            files = {}
            for name, details in data["files"].items():
                if not isinstance(details, dict) or type(details.get("size")) is not int or not HASH.fullmatch(str(details.get("sha256", ""))):
                    raise ValueError("同期ファイルの検証情報が不正です。")
                payload = archive.read("payload/" + name)
                if len(payload) != details["size"] or _sha(payload) != details["sha256"]:
                    raise ValueError("同期ファイルの内容が一致しません。転送の完了を待ってください。")
                files[name] = payload
        snapshot = self._validate_snapshot(data["kind"], files)
        if snapshot.digest != data["digest"]:
            raise ValueError("同期原稿の内容が一致しません。")
        return Revision(data["document_id"], revision_id, data["kind"], data["digest"], data["title"],
                        data["device_id"], data["device_name"], data["created"], tuple(data["parents"]), path), snapshot

    def _scan(self, result):
        groups, invalid = {}, set()
        for directory in sorted(self.exchange_dir.iterdir()):
            if not ID.fullmatch(directory.name):
                continue
            if directory.is_symlink() or not directory.is_dir():
                result.errors.append("同期原稿のフォルダーが不正です: " + directory.name)
                invalid.add(directory.name)
                continue
            for path in sorted(directory.glob("*.pmsync")):
                try:
                    metadata = path.stat()
                    key = _identity(metadata)
                    cached = self._cache.get(path)
                    if cached and cached[0] == key and not path.is_symlink():
                        revision = cached[1]
                    else:
                        revision, _ = self._read_package(path)
                        self._cache[path] = (key, revision)
                    groups.setdefault(directory.name, {})[revision.revision_id] = revision
                except (OSError, ValueError, KeyError, TypeError, BadZipFile, UnicodeError, RuntimeError, EOFError, zlib.error) as error:
                    result.errors.append("同期データを確認できません: " + path.name + " — " + str(error))
                    invalid.add(directory.name)
        return groups, invalid

    @staticmethod
    def _heads(revisions):
        parents = {parent for rev in revisions.values() for parent in rev.parents}
        return sorted((rev for rid, rev in revisions.items() if rid not in parents), key=lambda rev: (rev.created, rev.revision_id))

    @staticmethod
    def _is_ancestor(ancestor, descendant, revisions):
        pending, seen = [descendant], set()
        while pending:
            current = pending.pop()
            if current == ancestor:
                return True
            if current in seen:
                continue
            seen.add(current)
            if current in revisions:
                pending.extend(revisions[current].parents)
        return False

    def _verify_history(self, revisions):
        # Missing ancestors mean the transport has not finished; wait rather
        # than treating the newest arriving file as an unrelated document.
        if any(parent not in revisions for rev in revisions.values() for parent in rev.parents):
            raise ValueError("原稿の履歴を受信中です。次回の同期で再確認します。")
        if revisions and not self._heads(revisions):
            raise ValueError("原稿の履歴が循環しています。")
        kinds = {rev.kind for rev in revisions.values()}
        if len(kinds) > 1:
            raise ValueError("原稿の種類が履歴内で変わっています。")

    def _managed_path(self, doc_id, kind):
        directory = self.state_dir / "synced"
        return directory / (doc_id + ".thinkdraw") / "root.md" if kind == "thinkdraw" else directory / (doc_id + ".json")

    def _ensure_unchanged(self, path, expected_raw):
        if expected_raw is None:
            if path.exists() or (path.name == "root.md" and path.parent.exists()):
                raise FileExistsError("受信先に別のファイルがあります: " + str(path))
        elif self._snapshot(path).raw_digest != expected_raw:
            raise OSError("同期中に原稿が変更されました。変更を保持して同期を中止しました。")

    def _apply(self, path, snapshot, expected_raw, doc_id):
        if self.recovery_path.exists():
            self._recover()
        path = _canonical(path)
        target = path.parent if snapshot.kind == "thinkdraw" else path
        target.parent.mkdir(parents=True, exist_ok=True)
        if snapshot.kind == "outline":
            self._ensure_unchanged(path, expected_raw)
            if expected_raw is not None:
                backup = self.state_dir / "sync-backups" / doc_id / (uuid4().hex + ".json")
                backup.parent.mkdir(parents=True, exist_ok=True)
                AtomicStore._replace_bytes(backup, path.read_bytes())
                _sync_directory(backup.parent)
            self._ensure_unchanged(path, expected_raw)
            AtomicStore._replace_bytes(path, snapshot.files["document.json"])
            _sync_directory(path.parent)
            return
        stage = Path(tempfile.mkdtemp(prefix=".pomera-sync-new-", dir=str(target.parent)))
        backup = target.parent / ("." + target.name + ".sync-backup-" + uuid4().hex)
        journal_written = False
        try:
            self._write_files(stage, snapshot.files)
            self._ensure_unchanged(path, expected_raw)
            journal = {"version": 1, "target": str(target), "stage": str(stage), "backup": str(backup),
                       "had_original": expected_raw is not None}
            AtomicStore._replace_bytes(self.recovery_path, _json(journal))
            _sync_directory(self.state_dir)
            journal_written = True
            if expected_raw is not None:
                os.replace(target, backup)
                _sync_directory(target.parent)
            try:
                os.replace(stage, target)
                _sync_directory(target.parent)
            except BaseException:
                if backup.exists() and not target.exists():
                    os.replace(backup, target)
                    _sync_directory(target.parent)
                raise
            self.recovery_path.unlink(missing_ok=True)
            _sync_directory(self.state_dir)
            journal_written = False
        finally:
            # If rollback failed, preserve both staging data and its journal.
            if not journal_written:
                shutil.rmtree(stage, ignore_errors=True)

    def _recover(self):
        if not self.recovery_path.exists():
            return
        data = json.loads(self.recovery_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("version") != 1:
            raise ValueError("同期の復旧記録が不正です。")
        target, stage, backup = (Path(data[key]) for key in ("target", "stage", "backup"))
        if (not target.is_absolute() or stage.parent != target.parent or backup.parent != target.parent
                or not stage.name.startswith(".pomera-sync-new-") or not backup.name.startswith("." + target.name + ".sync-backup-")
                or any(path.is_symlink() for path in (target, stage, backup))):
            raise ValueError("同期の復旧先が不正です。")
        if not target.exists() and backup.exists():
            os.replace(backup, target)
        elif not target.exists() and not data.get("had_original") and stage.exists():
            # No live document existed before this import; retain the prepared
            # snapshot and let the next sync validate/register it again.
            os.replace(stage, target)
        if not target.exists():
            raise OSError("同期の復旧データを保持しています。保存先を確認してください: " + str(target))
        _sync_directory(target.parent)
        self.recovery_path.unlink()
        _sync_directory(self.state_dir)
        shutil.rmtree(stage, ignore_errors=True)

    def _conflict(self, doc_id, binding, heads):
        rows = []
        for revision in heads:
            base = self.state_dir / "sync-conflicts" / doc_id
            path = (base / (revision.revision_id + ".thinkdraw") / "root.md" if revision.kind == "thinkdraw"
                    else base / (revision.revision_id + ".json"))
            if not path.exists():
                _, snapshot = self._read_package(revision.package)
                self._apply(path, snapshot, None, doc_id)
            else:
                # These immutable copies must not silently become a different
                # revision if opened externally. Never overwrite such edits.
                if self._snapshot(path).digest != revision.digest:
                    raise OSError("競合コピーが編集されています。別名で保存してください: " + str(path))
            rows.append({"revision_id": revision.revision_id, "device_name": revision.device_name,
                         "created": revision.created, "path": path, "kind": revision.kind,
                         "title": revision.title, "is_local": revision.digest == binding.get("digest")})
        return {"document_id": doc_id, "title": binding["title"], "heads": rows}

    def sync(self):
        result = SyncResult()
        groups, invalid = self._scan(result)
        if self._clean and not self.state_path.is_file():
            self._clean.clear()
        for doc_id in sorted(set(groups) | set(self.bindings)):
            if doc_id in invalid:
                continue
            try:
                revisions = groups.get(doc_id, {})
                self._verify_history(revisions)
                binding = self.bindings.get(doc_id)
                heads = self._heads(revisions)
                if binding is None:
                    if not heads:
                        continue
                    # A new document with concurrent heads is imported as one
                    # visible working copy plus all retained versions; it is
                    # still explicitly flagged as conflicting, never resolved.
                    chosen = heads[0]
                    path = self._managed_path(doc_id, chosen.kind)
                    _, incoming = self._read_package(chosen.package)
                    if path.exists():
                        if self._snapshot(path).digest != incoming.digest:
                            raise FileExistsError("未登録の受信先に変更があります: " + str(path))
                    else:
                        self._apply(path, incoming, None, doc_id)
                    binding = {"path": str(path), "kind": chosen.kind, "title": chosen.title,
                               "base": chosen.revision_id, "digest": chosen.digest}
                    self.bindings[doc_id] = binding
                    result.imported_paths.append(path)
                    self._save_state()
                path = Path(binding["path"])
                # An idle pass must not parse every manuscript or materialize
                # a temporary ThinkDraw vault. This shortcut is only for the
                # exact local file(s) AND sole head already verified together.
                # An incoming change always goes through a fresh snapshot and
                # both raw-byte checks before a replacement.
                identity = self._local_identity(path)
                if len(heads) == 1 and self._clean.get(doc_id) == (heads[0].revision_id, identity):
                    head = heads[0]
                    if (head.revision_id == binding["base"] and head.title == binding["title"]
                            and head.digest == binding["digest"] and head.kind == binding["kind"]):
                        continue
                self._clean.pop(doc_id, None)
                local = self._snapshot(path)
                if local.kind != binding["kind"]:
                    raise ValueError("同期原稿の種類が変わっています。")
                previous = revisions.get(binding["base"])
                renamed = previous is not None and binding["title"] != previous.title
                if local.digest != binding["digest"] or renamed:
                    # Identical concurrent edits do not need another branch.
                    matching = next((head for head in heads if head.digest == local.digest and head.title == binding["title"]), None)
                    if matching:
                        binding["base"], binding["digest"] = matching.revision_id, local.digest
                    else:
                        parents = [binding["base"]] if binding["base"] else []
                        if parents and parents[0] not in revisions:
                            raise ValueError("前回の同期履歴が見つかりません。同期フォルダーを確認してください。")
                        revision = self._publish(doc_id, binding, local, parents)
                        revisions[revision.revision_id] = revision
                        binding["base"], binding["digest"] = revision.revision_id, local.digest
                        result.published += 1
                    self._save_state()
                    heads = self._heads(revisions)
                if len(heads) > 1:
                    result.conflicts.append(self._conflict(doc_id, binding, heads))
                    continue
                if not heads:
                    continue
                head = heads[0]
                if binding["base"] and not self._is_ancestor(binding["base"], head.revision_id, revisions):
                    raise ValueError("受信した履歴が前回の原稿につながりません。原稿を保持しています。")
                if head.digest != local.digest:
                    _, incoming = self._read_package(head.package)
                    self._apply(path, incoming, local.raw_digest, doc_id)
                    result.updated_paths.append(path)
                binding["base"], binding["digest"], binding["title"] = head.revision_id, head.digest, head.title
                self._save_state()
                if head.digest == local.digest:
                    self._clean[doc_id] = (head.revision_id, identity)
            except (OSError, ValueError, KeyError, TypeError, BadZipFile, UnicodeError, RuntimeError, EOFError, zlib.error) as error:
                title = self.bindings.get(doc_id, {}).get("title", doc_id)
                result.errors.append(title + ": " + str(error))
        return result

    def resolve(self, document_id, revision_id):
        """Explicitly choose a current head; retain every competing version."""
        result = self.sync()
        scan_result = SyncResult()
        groups, invalid = self._scan(scan_result)
        result.errors.extend(scan_result.errors)
        if document_id in invalid or document_id not in self.bindings:
            raise ValueError("競合原稿を確認できません。もう一度同期してください。")
        revisions = groups.get(document_id, {})
        self._verify_history(revisions)
        heads = self._heads(revisions)
        chosen = next((head for head in heads if head.revision_id == revision_id), None)
        if chosen is None:
            raise ValueError("原稿の版が更新されました。同期し直してから選んでください。")
        binding = self.bindings[document_id]
        path = Path(binding["path"])
        local = self._snapshot(path)
        if local.digest != binding["digest"]:
            raise OSError("編集中の原稿を保存・同期してから競合を解決してください。")
        if len(heads) <= 1:
            return result
        self._conflict(document_id, binding, heads)
        _, snapshot = self._read_package(chosen.package)
        resolved = self._publish(document_id, {**binding, "title": chosen.title}, snapshot, [head.revision_id for head in heads])
        result.published += 1
        if snapshot.digest != local.digest:
            self._apply(path, snapshot, local.raw_digest, document_id)
            result.updated_paths.append(path)
        binding["base"], binding["digest"], binding["title"] = resolved.revision_id, resolved.digest, resolved.title
        self._save_state()
        result.conflicts = [item for item in result.conflicts if item["document_id"] != document_id]
        return result
