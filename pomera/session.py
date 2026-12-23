"""Document transitions that keep named saves separate from fresh drafts."""
import json
import os
import shutil
from copy import deepcopy
from contextlib import suppress
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from PyQt5.QtCore import QLockFile

from .model import Outline
from .storage import AtomicStore


TOKYO = timezone(timedelta(hours=9), "Asia/Tokyo")


def document_path(path):
    """Canonical paths let a ThinkDraw folder and its root refer to one tab."""
    path = Path(path).expanduser().resolve()
    if path.is_dir() or path.suffix.lower() == ".thinkdraw":
        path = path / "root.md"
    if path.suffix.lower() == ".md" and path.name != "root.md":
        raise ValueError("ThinkDrawはフォルダー、またはその中のroot.mdを指定してください。\n" + str(path))
    return path


def store_for_path(path):
    path = document_path(path)
    if path.name == "root.md":
        from .canvas_storage import CanvasStore
        return CanvasStore(path)
    return AtomicStore(path)


def _is_canvas_store(store):
    return store.path.name == "root.md"


def _fresh_document(kind, appearance=None):
    if kind == "thinkdraw":
        from .canvas_model import CanvasDocument
        document = CanvasDocument()
        if appearance is not None:
            document.appearance = deepcopy(appearance)
        document.appearance["writing_mode"] = "horizontal"
        return document
    if kind not in ("outline", "plain"):
        raise ValueError("不明な原稿の種類です。")
    document = Outline(kind=kind)
    if kind == "plain":
        document.appearance.update(deepcopy(appearance or {}))
    else:
        document.appearance = deepcopy(appearance)
    return document


def _new_draft_path(directory, kind):
    drafts = directory / "drafts"
    drafts.mkdir(parents=True, exist_ok=True)
    while True:
        base = drafts / (uuid4().hex + (".thinkdraw" if kind == "thinkdraw" else ".json"))
        if not base.exists() and not Path(str(base) + ".lock").exists():
            return base / "root.md" if kind == "thinkdraw" else base


def _remove_owned_draft(store):
    # Called only for a fresh UUID draft created by this operation.
    if _is_canvas_store(store):
        with suppress(OSError):
            shutil.rmtree(store.path.parent)
    else:
        for path in (store.path, store.backup_path):
            with suppress(OSError):
                path.unlink()


def default_save_name(now=None):
    """Use the client's Japanese date, even on a UTC-configured Linux host."""
    if now is None:
        now = datetime.now(TOKYO)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=TOKYO)
    return now.astimezone(TOKYO).date().isoformat() + ".json"


class SaveAsTransitionError(OSError):
    """The named archive is safe, but switching to a fresh draft failed."""

    def __init__(self, archived_path, cause):
        self.archived_path = Path(archived_path)
        super().__init__(
            "名前をつけた保存は完了しましたが、新規原稿への切替に失敗しました。"
            "現在の原稿は画面に保持しています。\n"
            + str(self.archived_path) + "\n\n" + str(cause)
        )


class DocumentSession:
    """Own the current document lock and an atomic restart pointer.

    A supplied lock is adopted. ``lock=None`` is useful for injected/test
    sessions; actual application startup supplies an already-acquired lock.
    All new destinations and drafts acquire their own locks before use.
    """

    def __init__(self, directory, store, lock=None):
        self.directory = Path(directory).expanduser().resolve()
        self.pointer_path = self.directory / "session.json"
        self.store = store
        self.lock = lock
        self.workspace = None

    @staticmethod
    def default_save_name(now=None):
        return default_save_name(now)

    @staticmethod
    def resume_path(directory, fallback):
        paths, active = WorkspaceSession.resume_paths(directory, fallback)
        return paths[active]

    @staticmethod
    def _legacy_resume_path(directory, fallback):
        pointer = Path(directory).expanduser().resolve() / "session.json"
        if not pointer.exists():
            return Path(fallback).expanduser().resolve()
        try:
            with pointer.open("r", encoding="utf-8") as stream:
                data = json.load(stream)
        except (json.JSONDecodeError, UnicodeDecodeError) as error:
            raise ValueError("再開用の設定を読み込めません。原稿は変更していません。\n" + str(pointer)) from error
        if (
            not isinstance(data, dict)
            or type(data.get("version")) is not int
            or data["version"] != 1
            or not isinstance(data.get("current_file"), str)
            or not data["current_file"]
        ):
            raise ValueError("再開用の設定形式が不正です。原稿は変更していません。\n" + str(pointer))
        target = Path(data["current_file"])
        if not target.is_absolute():
            raise ValueError("再開用の原稿パスが不正です。\n" + str(pointer))
        target = target.resolve()
        if target == pointer or not target.is_file():
            raise ValueError("前回の原稿が見つかりません。元の保存先を確認してください。\n" + str(target))
        return target

    @staticmethod
    def _same_file(first, second):
        first = Path(first).expanduser().resolve()
        second = Path(second).expanduser().resolve()
        if first == second:
            return True
        try:
            return first.samefile(second)
        except OSError:
            return False

    @staticmethod
    def _acquire_lock(path):
        path = Path(path)
        # Keep a new vault directory absent until copy_to publishes its copy.
        lock_target = path.parent if path.name == "root.md" else path
        lock = QLockFile(str(lock_target) + ".lock")
        lock.setStaleLockTime(0)
        if not lock.tryLock(0):
            raise OSError("この原稿は別のウィンドウで使用中か、保存先へ書き込めません。\n" + str(path))
        return lock

    def _write_pointer(self, path):
        if self.workspace is not None:
            self.workspace._replace_path(self, path)
            return
        self.directory.mkdir(parents=True, exist_ok=True)
        payload = (json.dumps({
            "version": 1,
            "current_file": str(Path(path).expanduser().resolve()),
        }, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        AtomicStore._replace_bytes(self.pointer_path, payload)
        # Match document persistence: directory sync is best effort on macOS.
        try:
            descriptor = os.open(str(self.directory), os.O_RDONLY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
        except OSError:
            pass

    def remember_current(self):
        if not self.store.path.is_file():
            raise ValueError("再開用の設定を保存する前に、現在の原稿を保存してください。\n" + str(self.store.path))
        self._write_pointer(self.store.path)

    def _validate_save_target(self, target):
        reserved = (
            self.pointer_path,
            self.directory / "pomera-settings.ini",
            self.directory / "bookmark-index.json",
            self.store.backup_path,
        )
        if any(self._same_file(target, path) for path in reserved):
            raise ValueError("原稿の保存先には、設定ファイルや現在のバックアップ以外の名前を指定してください。\n" + str(target))
        if target.is_dir():
            raise ValueError("保存先にファイル名を指定してください。\n" + str(target))
        if self.workspace is not None:
            self.workspace._validate_save_target(self, target)

    def save_named(self, document, target):
        """Give a draft a public name without replacing its model or undo history."""
        target = document_path(target)
        self._validate_save_target(target)
        same_current = self._same_file(target, self.store.path)
        canvas = _is_canvas_store(self.store)
        if canvas != (target.name == "root.md"):
            raise ValueError("原稿と同じ種類の保存先を指定してください。")
        if canvas and not same_current:
            source_dir, target_dir = self.store.path.parent.resolve(), target.parent
            if target_dir.exists():
                raise ValueError("既存のフォルダーには保存できません。新しい名前を指定してください。")
            if source_dir in target_dir.parents or target_dir in source_dir.parents:
                raise ValueError("元のThinkDrawフォルダーと重ならない保存先を指定してください。")
        (target.parent.parent if canvas else target.parent).mkdir(parents=True, exist_ok=True)
        new_lock = None
        adopted = False
        try:
            if not (same_current and self.lock is not None and self.lock.isLocked()):
                new_lock = self._acquire_lock(target)
            # Keep the recovery draft current if naming or the restart pointer fails.
            self.store.save(document)
            new_store = self.store if same_current else store_for_path(target)
            if not same_current:
                if canvas:
                    self.store.copy_to(target, document)
                else:
                    new_store.save(document)
            self._write_pointer(target)
            old_lock = self.lock
            self.store = new_store
            if new_lock is not None:
                self.lock = new_lock
                if old_lock is not None:
                    old_lock.unlock()
            adopted = True
            return new_store
        finally:
            if new_lock is not None and not adopted:
                new_lock.unlock()

    def save_as(self, outline, target):
        """Save a named copy, then atomically move this session to a blank draft.

        No in-memory state is changed until both files and the restart pointer
        are safely written. The previous document is never cleared in place.
        """
        if getattr(outline, "kind", None) == "thinkdraw":
            return self._save_canvas_as(outline, target)
        target = Path(target).expanduser().resolve()
        self._validate_save_target(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        same_current = self._same_file(target, self.store.path)
        target_lock = None
        draft_lock = None
        draft_store = None
        transitioned = False
        try:
            if not (same_current and self.lock is not None and self.lock.isLocked()):
                target_lock = self._acquire_lock(target)
            drafts = self.directory / "drafts"
            drafts.mkdir(parents=True, exist_ok=True)
            # UUID names and a lock identify the scratch file owned by this call.
            while True:
                draft_path = drafts / (uuid4().hex + ".json")
                if not draft_path.exists() and not Path(str(draft_path) + ".lock").exists():
                    break
            draft_lock = self._acquire_lock(draft_path)
            draft_store = AtomicStore(draft_path)
            fresh = _fresh_document(outline.kind, outline.appearance)
            draft_store.save(fresh)
            AtomicStore(target).save(outline)
            try:
                self._write_pointer(draft_path)
            except (OSError, ValueError) as error:
                raise SaveAsTransitionError(target, error) from error
            old_lock = self.lock
            self.store, self.lock = draft_store, draft_lock
            if self.workspace is not None:
                self.workspace.outlines[self.workspace.sessions.index(self)] = fresh
            transitioned = True
            if old_lock is not None:
                old_lock.unlock()
            return fresh, draft_store
        finally:
            if target_lock is not None:
                target_lock.unlock()
            if not transitioned:
                if draft_lock is not None:
                    draft_lock.unlock()
                if draft_store is not None:
                    for path in (draft_store.path, draft_store.backup_path):
                        with suppress(OSError):
                            path.unlink()

    def _save_canvas_as(self, document, target):
        target = Path(target).expanduser().resolve()
        if target.name != "root.md":
            if target.suffix.lower() == ".md":
                raise ValueError("ThinkDrawの保存先はフォルダー名を指定してください。")
            target = target / "root.md"
        self._validate_save_target(target)
        same_current = self._same_file(target, self.store.path)
        if not same_current and target.parent.exists():
            raise ValueError("既存のフォルダーには保存できません。新しい名前を指定してください。\n" + str(target.parent))
        if not same_current:
            source_dir = self.store.path.parent.resolve()
            target_dir = target.parent.resolve()
            if source_dir in target_dir.parents or target_dir in source_dir.parents:
                raise ValueError("元のThinkDrawフォルダーと重ならない保存先を指定してください。")
        target.parent.parent.mkdir(parents=True, exist_ok=True)
        target_lock = draft_lock = draft_store = None
        transitioned = False
        try:
            if not (same_current and self.lock is not None and self.lock.isLocked()):
                target_lock = self._acquire_lock(target)
            draft_path = _new_draft_path(self.directory, "thinkdraw")
            draft_lock = self._acquire_lock(draft_path)
            draft_store = store_for_path(draft_path)
            fresh = _fresh_document("thinkdraw", document.appearance)
            draft_store.save(fresh)
            if same_current:
                self.store.save(document)
            else:
                self.store.copy_to(target, document)
            try:
                self._write_pointer(draft_path)
            except (OSError, ValueError) as error:
                raise SaveAsTransitionError(target, error) from error
            old_lock = self.lock
            self.store, self.lock = draft_store, draft_lock
            if self.workspace is not None:
                self.workspace.outlines[self.workspace.sessions.index(self)] = fresh
            transitioned = True
            if old_lock is not None:
                old_lock.unlock()
            return fresh, draft_store
        finally:
            if target_lock is not None:
                target_lock.unlock()
            if not transitioned:
                if draft_lock is not None:
                    draft_lock.unlock()
                if draft_store is not None:
                    _remove_owned_draft(draft_store)

    def open_file(self, path):
        path = document_path(path)
        if not path.is_file():
            raise FileNotFoundError("原稿が見つかりません。\n" + str(path))
        if self._same_file(path, self.store.path):
            return self.store.load(), self.store
        new_lock = self._acquire_lock(path)
        try:
            new_store = store_for_path(path)
            loaded = new_store.load()
            self._write_pointer(path)
        except BaseException:
            new_lock.unlock()
            raise
        old_lock = self.lock
        self.store, self.lock = new_store, new_lock
        if self.workspace is not None:
            self.workspace.outlines[self.workspace.sessions.index(self)] = loaded
        if old_lock is not None:
            old_lock.unlock()
        return loaded, new_store

    def close(self):
        if self.lock is not None:
            self.lock.unlock()
            self.lock = None


class WorkspaceSession:
    """Persist a tab set while every open document keeps its own file lock."""

    def __init__(self, directory, sessions=None, outlines=None, active_index=0, lock=None):
        self.directory = Path(directory).expanduser().resolve()
        self.pointer_path = self.directory / "session.json"
        self.sessions = list(sessions or [])
        self.outlines = list(outlines or [])
        self.active_index = active_index
        self.lock = lock
        for session in self.sessions:
            session.workspace = self

    @classmethod
    def from_current(cls, outline, session):
        return cls(session.directory, [session], [outline])

    @staticmethod
    def resume_paths(directory, fallback):
        pointer = Path(directory).expanduser().resolve() / "session.json"
        if not pointer.exists():
            return [Path(fallback).expanduser().resolve()], 0
        try:
            data = json.loads(pointer.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as error:
            raise ValueError("再開用の設定を読み込めません。原稿は変更していません。\n" + str(pointer)) from error
        if isinstance(data, dict) and type(data.get("version")) is int and data["version"] == 1:
            return [DocumentSession._legacy_resume_path(directory, fallback)], 0
        if (not isinstance(data, dict) or type(data.get("version")) is not int
                or data["version"] != 2 or not isinstance(data.get("files"), list)
                or not data["files"] or type(data.get("active_index")) is not int
                or not 0 <= data["active_index"] < len(data["files"])):
            raise ValueError("再開用のタブ設定が不正です。原稿は変更していません。\n" + str(pointer))
        paths = []
        for filename in data["files"]:
            if not isinstance(filename, str) or not filename or not Path(filename).is_absolute():
                raise ValueError("再開用の原稿パスが不正です。\n" + str(pointer))
            path = Path(filename).resolve()
            if path == pointer or not path.is_file():
                raise ValueError("前回の原稿が見つかりません。元の保存先を確認してください。\n" + str(path))
            if any(DocumentSession._same_file(path, prior) for prior in paths):
                raise ValueError("再開用のタブ設定に同じ原稿が重複しています。\n" + str(path))
            paths.append(path)
        return paths, data["active_index"]

    @classmethod
    def restore(cls, directory, supplied_path=None):
        directory = Path(directory).expanduser().resolve()
        directory.mkdir(parents=True, exist_ok=True)
        workspace = cls(directory)
        try:
            workspace.lock = DocumentSession._acquire_lock(workspace.pointer_path)
            if supplied_path is not None:
                paths, active = [document_path(supplied_path)], 0
            else:
                paths, active = cls.resume_paths(directory, directory / "outline.json")
            for path in paths:
                path = document_path(path)
                if path == workspace.pointer_path:
                    raise ValueError("再開用の設定ファイルを原稿として開くことはできません。")
                path.parent.mkdir(parents=True, exist_ok=True)
                lock = DocumentSession._acquire_lock(path)
                session = DocumentSession(directory, store_for_path(path), lock)
                workspace.sessions.append(session)
                session.workspace = workspace
                outline = session.store.load()
                if not path.exists():
                    session.store.save(outline)
                workspace.outlines.append(outline)
            workspace.active_index = active
            workspace.remember_current()
            return workspace
        except BaseException:
            workspace.close()
            raise

    def _write_manifest(self, paths, active_index):
        if not paths or not 0 <= active_index < len(paths):
            raise ValueError("少なくとも一つの原稿を開いてください。")
        resolved = [Path(path).expanduser().resolve() for path in paths]
        if any(not path.is_file() or path == self.pointer_path for path in resolved):
            raise ValueError("タブを記録する前に、すべての原稿を保存してください。")
        self.directory.mkdir(parents=True, exist_ok=True)
        payload = (json.dumps({"version": 2, "files": [str(path) for path in resolved],
                               "active_index": active_index}, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        AtomicStore._replace_bytes(self.pointer_path, payload)
        try:
            descriptor = os.open(str(self.directory), os.O_RDONLY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
        except OSError:
            pass

    def remember_current(self):
        self._write_manifest([session.store.path for session in self.sessions], self.active_index)

    def _replace_path(self, session, path):
        paths = [current.store.path for current in self.sessions]
        paths[self.sessions.index(session)] = path
        self._write_manifest(paths, self.active_index)

    def _validate_save_target(self, source, target):
        target = Path(target).resolve()
        source_is_canvas = _is_canvas_store(source.store)
        for session in self.sessions:
            if session is source:
                continue
            other = session.store.path.resolve()
            if _is_canvas_store(session.store):
                other_vault = other.parent
                if target == other_vault or other_vault in target.parents:
                    raise ValueError("別のタブで開いているThinkDrawフォルダー内には保存できません。\n" + str(target))
            if source_is_canvas:
                target_vault = target.parent
                if other == target_vault or target_vault in other.parents:
                    raise ValueError("別のタブの原稿を含むフォルダーには保存できません。\n" + str(target_vault))
            if any(DocumentSession._same_file(target, path)
                   for path in (session.store.path, session.store.backup_path)):
                raise ValueError("別のタブで開いている原稿や、そのバックアップには上書きできません。\n" + str(target))
            target_backup = AtomicStore(target).backup_path
            if DocumentSession._same_file(target_backup, session.store.path):
                raise ValueError("保存時のバックアップ先が、別のタブの原稿と重なっています。\n" + str(target_backup))

    def activate(self, index):
        if not 0 <= index < len(self.sessions):
            raise IndexError("tab index out of range")
        self._write_manifest([session.store.path for session in self.sessions], index)
        self.active_index = index

    def open_file(self, path):
        path = document_path(path)
        for index, session in enumerate(self.sessions):
            if DocumentSession._same_file(path, session.store.path):
                self.activate(index)
                return index, self.outlines[index], session
        if path == self.pointer_path or not path.is_file():
            raise ValueError("原稿ファイルを指定してください。\n" + str(path))
        lock = DocumentSession._acquire_lock(path)
        session = DocumentSession(self.directory, store_for_path(path), lock)
        try:
            outline = session.store.load()
            paths = [current.store.path for current in self.sessions] + [path]
            self._write_manifest(paths, len(self.sessions))
        except BaseException:
            session.close()
            raise
        session.workspace = self
        self.sessions.append(session)
        self.outlines.append(outline)
        self.active_index = len(self.sessions) - 1
        return self.active_index, outline, session

    def new_document(self, appearance=None, kind="outline", *, initial_text=None):
        document = _fresh_document(kind, appearance)
        if initial_text is not None:
            if kind != "plain" or not isinstance(initial_text, str):
                raise ValueError("テキストは通常原稿に読み込んでください。")
            document.nodes[document.selected_id].text = initial_text
        path = _new_draft_path(self.directory, kind)
        lock = DocumentSession._acquire_lock(path)
        session = DocumentSession(self.directory, store_for_path(path), lock)
        try:
            session.store.save(document)
            paths = [current.store.path for current in self.sessions] + [path]
            self._write_manifest(paths, len(self.sessions))
        except BaseException:
            session.close()
            _remove_owned_draft(session.store)
            raise
        session.workspace = self
        self.sessions.append(session)
        self.outlines.append(document)
        self.active_index = len(self.sessions) - 1
        return self.active_index, document, session

    def close_document(self, index):
        if not 0 <= index < len(self.sessions):
            raise IndexError("tab index out of range")
        if len(self.sessions) == 1:
            raise ValueError("最後のタブを閉じる前に、新しい原稿を開いてください。")
        remaining = self.sessions[:index] + self.sessions[index + 1:]
        active = self.active_index
        if index < active:
            active -= 1
        elif index == active:
            active = min(index, len(remaining) - 1)
        self._write_manifest([session.store.path for session in remaining], active)
        closed = self.sessions.pop(index)
        self.outlines.pop(index)
        self.active_index = active
        closed.workspace = None
        closed.close()

    def close(self):
        for session in self.sessions:
            session.close()
        if self.lock is not None:
            self.lock.unlock()
            self.lock = None
