"""Read/write ThinkDraw Markdown vaults without changing unrelated files."""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile

import yaml

from .canvas_model import CanvasDocument, ROOT_ID, new_node


NODE_FILE = re.compile(r"^(root|[a-z0-9]{10})\.md$")
META_FILE = Path(".thinkdraw/pomera.json")


class _SafeLoader(yaml.SafeLoader):
    pass


# ISO timestamps are frontmatter strings, not Python datetime objects.
_SafeLoader.yaml_implicit_resolvers = {
    key: [(tag, pattern) for tag, pattern in values if tag not in {
        "tag:yaml.org,2002:timestamp", "tag:yaml.org,2002:bool",
        "tag:yaml.org,2002:int", "tag:yaml.org,2002:float"}]
    for key, values in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
_SafeLoader.add_implicit_resolver("tag:yaml.org,2002:bool", re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"), list("tTfF"))
_SafeLoader.add_implicit_resolver("tag:yaml.org,2002:int", re.compile(r"^[-+]?(?:0o[0-7]+|0x[0-9a-fA-F]+|[0-9]+)$"), list("-+0123456789"))
_SafeLoader.add_implicit_resolver("tag:yaml.org,2002:float", re.compile(r"^[-+]?(?:(?:[0-9]+\.[0-9]*|\.[0-9]+)(?:[eE][-+]?[0-9]+)?|[0-9]+[eE][-+]?[0-9]+|\.(?:inf|Inf|INF|nan|NaN|NAN))$"), list("-+0123456789."))


def _integer(loader, node):
    value = loader.construct_scalar(node)
    unsigned = value.lstrip("+-")
    return int(value, 8 if unsigned.startswith("0o") else 16 if unsigned.startswith("0x") else 10)


_SafeLoader.add_constructor("tag:yaml.org,2002:int", _integer)


def _mapping(loader, node, deep=False):
    loader.flatten_mapping(node)
    result = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if not isinstance(key, str) or key in result:
            raise ValueError("frontmatterのキーが重複しているか、文字列ではありません。")
        result[key] = loader.construct_object(value_node, deep=deep)
    return result


_SafeLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping)


def parse_node(payload, node_id):
    try:
        source = payload.decode("utf-8-sig") if isinstance(payload, bytes) else payload.lstrip("\ufeff")
        fields = {}
        body = source
        has_frontmatter = source.startswith("---\n") or source.startswith("---\r\n")
        if has_frontmatter:
            lines = source.splitlines(keepends=True)
            end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
            if end is None:
                raise ValueError("frontmatterの終端がありません。")
            fields = yaml.load("".join(lines[1:end]), Loader=_SafeLoader) or {}
            if not isinstance(fields, dict):
                raise ValueError("frontmatterはキーと値で記述してください。")
            body = "".join(lines[end + 1:])
        node = deepcopy(fields)
        defaults = new_node(node_id, "", "text" if has_frontmatter else "note", body)
        defaults["created"] = defaults["updated"] = ""
        for key, value in defaults.items():
            node.setdefault(key, value)
        # File names are authoritative, as in ThinkDraw's parseNode.
        node["id"], node["body"] = node_id, body
        return node, fields
    except (UnicodeError, yaml.YAMLError, TypeError) as error:
        raise ValueError("ThinkDrawのMarkdownを読み込めません: " + node_id) from error


def serialize_node(node, template=None):
    # A frontmatter key called body is unrelated to the Markdown body. Preserve
    # it from the source template rather than silently replacing or deleting it.
    fields = {key: deepcopy(value) for key, value in node.items() if key != "body"}
    if template and "body" in template:
        fields["body"] = deepcopy(template["body"])
    text = yaml.safe_dump(fields, allow_unicode=True, sort_keys=False, default_flow_style=False, width=120)
    return ("---\n" + text + "---\n" + node["body"]).encode("utf-8")


class CanvasStore:
    def __init__(self, path):
        path = Path(path).expanduser()
        # A root.md selection and a folder selection both address one vault.
        directory = path.parent if path.name == "root.md" or path.suffix.lower() == ".md" else path
        self.directory = directory.resolve()
        self.path = self.directory / "root.md"
        self.backup_path = self.directory / "root.md.bak"
        self.asset_root = self.directory / "assets"
        self._fingerprints = None
        self._loaded_nodes = {}
        self._templates = {}
        self._meta = {}

    def _file_paths(self):
        paths = sorted(path for path in self.directory.glob("*.md") if NODE_FILE.fullmatch(path.name)) if self.directory.exists() else []
        meta = self.directory / META_FILE
        if meta.exists():
            paths.append(meta)
        return paths

    def _fingerprint(self):
        result = {}
        for path in self._file_paths():
            if path.is_symlink() or not path.is_file():
                raise ValueError("ThinkDraw原稿に通常のファイルではない項目があります: " + str(path))
            result[str(path.relative_to(self.directory))] = hashlib.sha256(path.read_bytes()).hexdigest()
        return result

    def _check_external_changes(self):
        if self._fingerprints is not None and self._fingerprint() != self._fingerprints:
            raise OSError("ThinkDrawまたは別のアプリで原稿が変更されています。現在の編集内容は保持しています。別名で保存するか、原稿を開き直してください。")

    def load(self):
        if self.directory.exists() and not self.directory.is_dir():
            raise ValueError("ThinkDrawのフォルダーを指定してください。")
        before = self._fingerprint()
        document = CanvasDocument()
        nodes, templates = {}, {}
        for path in self._file_paths():
            if path.suffix != ".md":
                continue
            node, raw = parse_node(path.read_bytes(), path.stem)
            nodes[path.stem], templates[path.stem] = node, raw
        if nodes:
            if ROOT_ID not in nodes:
                raise ValueError("ThinkDrawのroot.mdがありません。元のフォルダーを確認してください。")
            document.nodes = nodes
        meta_path = self.directory / META_FILE
        metadata = {}
        if meta_path.exists():
            try:
                metadata = json.loads(meta_path.read_text(encoding="utf-8"))
            except (UnicodeError, json.JSONDecodeError) as error:
                raise ValueError("キャンバスの表示設定を読み込めません。") from error
            if not isinstance(metadata, dict):
                raise ValueError("キャンバスの表示設定が不正です。")
            document.appearance = deepcopy(metadata.get("appearance", document.appearance))
            focus = metadata.get("focus_id", ROOT_ID)
            document.focus_id = focus if focus in document.nodes and document.nodes[focus].get("type") == "group" else ROOT_ID
            selected = metadata.get("selected_id")
            document.selected_id = selected if selected in document.nodes else None
        document = CanvasDocument.from_dict(document.to_dict())
        after = self._fingerprint()
        if before != after:
            raise OSError("読み込み中にThinkDraw原稿が変更されました。もう一度開いてください。")
        self._fingerprints = after
        self._loaded_nodes = deepcopy(document.nodes if nodes else {})
        self._templates, self._meta = templates, metadata
        return document

    @staticmethod
    def _write_staged(path, payload):
        with path.open("wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())

    def _commit(self, changes):
        """Stage every byte before replacing files; roll back a failed batch."""
        if not changes:
            return
        self.directory.mkdir(parents=True, exist_ok=True)
        stage = Path(tempfile.mkdtemp(prefix=".pomera-transaction-", dir=str(self.directory)))
        before, prepared, applied = {}, {}, []
        keep_recovery = False
        try:
            for index, (relative, payload) in enumerate(changes.items()):
                target = self.directory / relative
                # Internal metadata/trash symlinks must not route writes outside.
                if target.is_symlink() or self.directory not in target.resolve().parents:
                    raise ValueError("保存先がThinkDrawフォルダーの外を指しています: " + str(target))
                if target.exists():
                    old = stage / (str(index) + ".old")
                    self._write_staged(old, target.read_bytes())
                    before[relative] = old
                else:
                    before[relative] = None
                if payload is not None:
                    new = stage / (str(index) + ".new")
                    self._write_staged(new, payload)
                    prepared[relative] = new
            self._check_external_changes()
            try:
                for relative, payload in changes.items():
                    target = self.directory / relative
                    target.parent.mkdir(parents=True, exist_ok=True)
                    if payload is None:
                        if target.exists():
                            target.unlink()
                    else:
                        os.replace(str(prepared[relative]), str(target))
                    applied.append(relative)
            except BaseException as error:
                recovery_errors = []
                for relative in reversed(applied):
                    target = self.directory / relative
                    try:
                        if before[relative] is None:
                            target.unlink(missing_ok=True)
                        else:
                            os.replace(str(before[relative]), str(target))
                    except OSError as recovery_error:
                        recovery_errors.append(recovery_error)
                if recovery_errors:
                    keep_recovery = True
                    raise OSError("保存中にエラーが発生しました。元のファイルの復旧用データを保持しています: " + str(stage)) from error
                raise
        finally:
            if not keep_recovery:
                shutil.rmtree(stage, ignore_errors=True)

    def save(self, document):
        CanvasDocument.from_dict(document.to_dict())
        if self._fingerprints is None:
            self.load()  # Validate originals before rotating any backup.
        self._check_external_changes()
        changes = {}
        for node_id, node in document.nodes.items():
            if node == self._loaded_nodes.get(node_id):
                continue
            filename = node_id + ".md"
            target = self.directory / filename
            if target.exists():
                changes[filename + ".bak"] = target.read_bytes()
            changes[filename] = serialize_node(node, self._templates.get(node_id))
            trash = self.directory / ".trash" / filename
            if trash.exists():
                changes[str(Path(".trash") / filename)] = None
        for node_id in self._loaded_nodes.keys() - document.nodes.keys():
            filename = node_id + ".md"
            source = self.directory / filename
            if source.exists():
                changes[str(Path(".trash") / filename)] = source.read_bytes()
                changes[filename] = None
        metadata = {**deepcopy(self._meta), "version": 1, "appearance": deepcopy(document.appearance),
                    "focus_id": document.focus_id, "selected_id": document.selected_id}
        encoded_meta = (json.dumps(metadata, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        meta_path = self.directory / META_FILE
        if not meta_path.exists() or meta_path.read_bytes() != encoded_meta:
            changes[str(META_FILE)] = encoded_meta
        self._commit(changes)
        self._fingerprints = self._fingerprint()
        self._loaded_nodes = deepcopy(document.nodes)
        self._meta = metadata
        for node_id in document.nodes:
            self._templates.setdefault(node_id, {})

    def copy_to(self, target_root, document):
        target = CanvasStore(target_root)
        if target.directory == self.directory:
            self.save(document)
            return self
        if target.directory.exists():
            raise FileExistsError("既存のフォルダーには保存できません。新しい名前を指定してください。\n" + str(target.directory))
        if self.directory in target.directory.parents or target.directory in self.directory.parents:
            raise ValueError("元の原稿と重ならない新しいフォルダーを指定してください。")
        source_before = self._fingerprint()
        target.directory.parent.mkdir(parents=True, exist_ok=True)
        stage = Path(tempfile.mkdtemp(prefix=".pomera-export-", dir=str(target.directory.parent)))
        try:
            if self.directory.exists():
                for source in self.directory.iterdir():
                    relevant = source.name in {"assets", "paper", ".trash", ".thinkdraw"} or source.suffix == ".md" or source.name.endswith(".md.bak")
                    if not relevant:
                        continue
                    if NODE_FILE.fullmatch(source.name):
                        continue  # Export the in-memory snapshot, not external edits.
                    destination = stage / source.name
                    if source.is_symlink():
                        raise ValueError("コピー元にシンボリックリンクがあります: " + str(source))
                    if source.is_dir():
                        shutil.copytree(source, destination, symlinks=True, ignore=shutil.ignore_patterns("*.lock", ".pomera-transaction-*"))
                    else:
                        shutil.copy2(source, destination)
            # The source may have changed externally since it was opened. A new
            # destination can safely rescue this tab's in-memory snapshot while
            # leaving the other application's current files entirely untouched.
            for node_id, node in document.nodes.items():
                self._write_staged(stage / (node_id + ".md"), serialize_node(node, self._templates.get(node_id)))
            (stage / META_FILE).unlink(missing_ok=True)
            copied = CanvasStore(stage)
            copied.load()
            copied._templates = deepcopy(self._templates)
            copied._meta = deepcopy(self._meta)
            copied.save(document)
            if self._fingerprint() != source_before:
                raise OSError("コピー中に元のThinkDraw原稿が変更されました。もう一度保存してください。")
            # Rename the fully prepared vault; never merge with another vault.
            if target.directory.exists():
                raise FileExistsError("保存先のフォルダーが作成されています。別の名前を指定してください。")
            os.rename(str(stage), str(target.directory))
            target.load()
            return target
        finally:
            if stage.exists():
                shutil.rmtree(stage, ignore_errors=True)

    def safe_asset(self, relative):
        if not isinstance(relative, str) or not relative.startswith("assets/"):
            return None
        candidate = (self.directory / relative).resolve()
        assets = self.asset_root.resolve()
        if self.directory not in assets.parents or assets not in candidate.parents or not candidate.is_file():
            return None
        return candidate
