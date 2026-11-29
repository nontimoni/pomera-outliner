"""Atomic UTF-8 saves with a validated, previous-version backup."""
import json
import os
import tempfile
from pathlib import Path

from .model import Outline


class AtomicStore:
    def __init__(self, path):
        self.path = Path(path).expanduser()
        self.backup_path = self.path.with_name(self.path.name + ".bak")

    @staticmethod
    def _read(path):
        try:
            with path.open("r", encoding="utf-8") as stream:
                return Outline.from_dict(json.load(stream))
        except (json.JSONDecodeError, UnicodeDecodeError) as error:
            raise ValueError("Invalid outline file: " + str(path)) from error

    def load(self) -> Outline:
        if not self.path.exists():
            return Outline()
        return self._read(self.path)

    def load_backup(self) -> Outline:
        """Read backup explicitly; never replace a damaged original silently."""
        return self._read(self.backup_path)

    @staticmethod
    def _replace_bytes(path, payload):
        temp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb", prefix="." + path.name + ".", suffix=".tmp",
                dir=str(path.parent), delete=False,
            ) as stream:
                temp_path = Path(stream.name)
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(str(temp_path), str(path))
            temp_path = None
        finally:
            if temp_path is not None:
                try:
                    temp_path.unlink()
                except FileNotFoundError:
                    pass

    def save(self, outline: Outline):
        data = outline.to_dict()
        # Validate before writing, even if callers changed public fields.
        Outline.from_dict(data)
        payload = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            # Refuse to rotate a corrupt original over a useful backup.
            self._read(self.path)
            previous = self.path.read_bytes()
            self._replace_bytes(self.backup_path, previous)
        self._replace_bytes(self.path, payload)
        # Best-effort directory sync: some filesystems/platforms reject it.
        try:
            descriptor = os.open(str(self.path.parent), os.O_RDONLY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
        except OSError:
            pass
