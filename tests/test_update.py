"""GitHub updates must replace only application code and remain recoverable."""
import contextlib
import fcntl
import io
import json
import os
from pathlib import Path
import socket
import stat
import tempfile
import unittest
from unittest.mock import MagicMock, patch
from urllib.error import URLError
from zipfile import ZipFile, ZipInfo

import update


COMMIT = "a" * 40


def application_files():
    files = {name: b"# application file\n" for name in update.REQUIRED_FILES}
    files["pomera/__init__.py"] = b'__version__ = "0.7.2"\n'
    return files


def archive_bytes(files=None, extra=(), commit=COMMIT):
    data = io.BytesIO()
    with ZipFile(data, "w") as archive:
        root = "pomera-outliner-" + commit + "/"
        for name, content in (application_files() if files is None else files).items():
            archive.writestr(root + name, content)
        for name, content in extra:
            archive.writestr(name, content)
    return data.getvalue()


def snapshot(directory):
    return {str(p.relative_to(directory)): p.read_bytes()
            for p in directory.rglob("*") if p.is_file()}


class GitHubUpdateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.app_dir = self.root / "Applications/pomera-outliner"
        (self.app_dir / "pomera").mkdir(parents=True)
        (self.app_dir / "pomera/app.py").write_bytes(b"# previous application\n")
        (self.app_dir / "pomera/__init__.py").write_bytes(b'__version__ = "0.7.1"\n')

    def tearDown(self):
        self.temp.cleanup()

    def test_install_backs_up_replaced_files_and_preserves_user_content(self):
        protected = {
            "data/outline.json": b"manuscript",
            "data/syncthing/key.pem": b"test-only private key fixture",
            "runtime/syncthing": b"local binary",
            ".venv/bin/python3": b"local interpreter",
            "examples/welcome.json": b"edited sample manuscript",
            "personal-notes.txt": b"unknown user file",
        }
        for name, content in protected.items():
            path = self.app_dir / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        external = self.root / "Documents/pomera-outliner/outline.json"
        external.parent.mkdir(parents=True)
        external.write_bytes(b"external manuscript")
        old_app = (self.app_dir / "pomera/app.py").read_bytes()
        files = update.validate_archive(archive_bytes(), COMMIT)
        backup = update.apply_update(self.app_dir, files, COMMIT)
        self.assertEqual((backup / "pomera/app.py").read_bytes(), old_app)
        for name, content in files.items():
            self.assertEqual((self.app_dir / name).read_bytes(), content)
        for name, content in protected.items():
            self.assertEqual((self.app_dir / name).read_bytes(), content)
        self.assertEqual(external.read_bytes(), b"external manuscript")
        self.assertTrue((self.app_dir / "update.sh").stat().st_mode & stat.S_IXUSR)
        state = json.loads((self.app_dir / update.STATE_FILE).read_text())
        self.assertEqual(state["commit"], COMMIT)
        self.assertEqual(state["version"], "0.7.2")
        backups = set(backup.parent.iterdir())
        self.assertIsNone(update.apply_update(self.app_dir, files, COMMIT))
        self.assertEqual(set(backup.parent.iterdir()), backups)

    def test_unchanged_launch_scripts_regain_execute_permission(self):
        files = application_files()
        files["launch.command"] = b"#!/bin/sh\nexit 0\n"
        first_backup = update.apply_update(self.app_dir, files, COMMIT)
        scripts = ("launch.sh", "launch.command", "update.sh")
        for name in scripts:
            (self.app_dir / name).chmod(0o644)
        before = snapshot(self.app_dir)
        untouched = self.app_dir / "pomera/app.py"
        untouched.chmod(0o600)
        before_stat = untouched.stat()

        backup = update.apply_update(self.app_dir, files, COMMIT)

        self.assertIsNotNone(backup)
        self.assertNotEqual(backup, first_backup)
        self.assertEqual(snapshot(self.app_dir), before)
        manifest = json.loads((backup / "update-manifest.json").read_text())
        self.assertEqual(manifest["files"], sorted(scripts))
        for name in scripts:
            self.assertEqual(stat.S_IMODE((self.app_dir / name).stat().st_mode), 0o755)
            self.assertEqual(stat.S_IMODE((backup / name).stat().st_mode), 0o644)
        self.assertEqual(untouched.stat().st_mode, before_stat.st_mode)
        self.assertEqual(untouched.stat().st_mtime_ns, before_stat.st_mtime_ns)
        self.assertIsNone(update.apply_update(self.app_dir, files, COMMIT))

    def test_permission_repair_failure_restores_original_modes_and_contents(self):
        files = application_files()
        update.apply_update(self.app_dir, files, COMMIT)
        for name in ("launch.sh", "update.sh"):
            (self.app_dir / name).chmod(0o644)
        before = snapshot(self.app_dir)
        replace = os.replace

        def fail_update_script(source, destination):
            if Path(destination) == self.app_dir / "update.sh":
                raise OSError("simulated SD write failure")
            return replace(source, destination)

        with patch.object(update.os, "replace", side_effect=fail_update_script):
            with self.assertRaisesRegex(update.UpdateError, "元のアプリへ戻しました"):
                update.apply_update(self.app_dir, files, COMMIT)
        self.assertEqual(snapshot(self.app_dir), before)
        for name in ("launch.sh", "update.sh"):
            self.assertEqual(stat.S_IMODE((self.app_dir / name).stat().st_mode), 0o644)

    def test_failed_replacement_restores_existing_and_removes_new_files(self):
        before = snapshot(self.app_dir)
        replace = os.replace
        failed = False

        def fail_once(source, destination):
            nonlocal failed
            if Path(destination) == self.app_dir / "pomera/app.py" and not failed:
                failed = True
                raise OSError("simulated SD write failure")
            return replace(source, destination)

        with patch.object(update.os, "replace", side_effect=fail_once):
            with self.assertRaisesRegex(update.UpdateError, "元のアプリへ戻しました"):
                update.apply_update(self.app_dir, application_files(), COMMIT)
        self.assertTrue(failed)
        self.assertEqual(snapshot(self.app_dir), before)
        backups = list((self.app_dir.parent / ".pomera-outliner-updates").iterdir())
        self.assertEqual(len(backups), 1)
        self.assertEqual((backups[0] / "pomera/app.py").read_bytes(), before["pomera/app.py"])
        self.assertFalse(list(self.app_dir.parent.glob(".pomera-stage-*")))

    def test_archive_ignores_manuscripts_binaries_and_non_application_files(self):
        files = application_files()
        files.update({"data/outline.json": b"must not install",
                      "runtime/syncthing": b"must not install",
                      ".venv/bin/python3": b"must not install",
                      "examples/welcome.json": b"must not replace edited sample",
                      "tests/test_example.py": b"must not install"})
        selected = update.validate_archive(archive_bytes(files), COMMIT)
        self.assertEqual(selected, application_files())

    def test_invalid_zip_paths_and_links_are_rejected_before_install(self):
        root = "pomera-outliner-" + COMMIT + "/"
        invalid = [root + "../outside.py", "/tmp/outside.py", root + "pomera/./extra.py",
                   root + "pomera\\extra.py", "different-root/pomera/app.py"]
        for name in invalid:
            with self.subTest(name=name), self.assertRaises(update.UpdateError):
                update.validate_archive(archive_bytes(extra=[(name, b"x")]), COMMIT)
        link = ZipInfo(root + "unrelated-link")
        link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        with self.assertRaisesRegex(update.UpdateError, "通常のファイル以外"):
            update.validate_archive(archive_bytes(extra=[(link, b"../../outside")]), COMMIT)

    def test_missing_invalid_python_and_case_collisions_are_rejected(self):
        missing = application_files()
        missing.pop("pomera/storage.py")
        syntax = application_files()
        syntax["pomera/app.py"] = b"def incomplete(\n"
        version = application_files()
        version["pomera/__init__.py"] = b'__version__ = open("unexpected")\n'
        collision = application_files()
        collision["pomera/APP.py"] = b"# ambiguous filename\n"
        for name, files in (("missing", missing), ("syntax", syntax),
                            ("version expression", version), ("case collision", collision)):
            with self.subTest(name=name), self.assertRaises(update.UpdateError):
                update.validate_archive(archive_bytes(files), COMMIT)

    def test_download_archive_and_file_size_limits_are_enforced(self):
        data = archive_bytes()
        for name, limit in (("MAX_ENTRIES", 1), ("MAX_FILE", 4), ("MAX_UNPACKED", 4)):
            with self.subTest(name=name), patch.object(update, name, limit):
                with self.assertRaises(update.UpdateError):
                    update.validate_archive(data, COMMIT)
        response = MagicMock()
        response.__enter__.return_value = response
        response.geturl.return_value = "https://api.github.com/valid"
        response.read.side_effect = [b"12345"]
        with patch.object(update, "build_opener") as opener:
            opener.return_value.open.return_value = response
            with self.assertRaisesRegex(update.UpdateError, "容量"):
                update.read_remote("https://api.github.com/valid", limit=4)

    def test_existing_symlink_target_is_rejected_without_following_it(self):
        outside = self.root / "private.txt"
        outside.write_bytes(b"private content")
        (self.app_dir / "update.py").symlink_to(outside)
        with self.assertRaisesRegex(update.UpdateError, "シンボリックリンク"):
            update.apply_update(self.app_dir, application_files(), COMMIT)
        self.assertEqual(outside.read_bytes(), b"private content")
        self.assertEqual((self.app_dir / "pomera/app.py").read_bytes(), b"# previous application\n")

    def test_running_session_and_shared_application_lock_prevent_update(self):
        state = self.root / "custom-state"
        state.mkdir()
        lock = state / "session.json.lock"
        lock.write_text(f"{os.getpid()}\npython\n{socket.gethostname()}\n")
        with patch.object(update.Path, "home", return_value=self.root):
            with self.assertRaisesRegex(update.UpdateError, "アウトライナーが開いています"):
                update.ensure_app_closed(self.app_dir, state)
            lock.write_text(f"99999999\npython\n{socket.gethostname()}\n")
            with patch.object(update, "_pid_alive", return_value=False):
                update.ensure_app_closed(self.app_dir, state)
        with (self.app_dir / ".app-update.lock").open("a+b") as stream:
            fcntl.flock(stream, fcntl.LOCK_SH | fcntl.LOCK_NB)
            with self.assertRaisesRegex(update.UpdateError, "使用中"):
                with update.update_lock(self.app_dir):
                    self.fail("Shared application lock must block an updater")
            fcntl.flock(stream, fcntl.LOCK_UN)
        with update.update_lock(self.app_dir):
            pass

    def test_network_and_invalid_api_responses_leave_application_unchanged(self):
        before = snapshot(self.app_dir)
        for result in (URLError("offline"), b"not JSON", b'{"object":{"type":"tag","sha":"bad"}}'):
            with self.subTest(result=repr(result)), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                kwargs = {"side_effect": result} if isinstance(result, Exception) else {"return_value": result}
                with patch.object(update, "read_remote", **kwargs):
                    self.assertEqual(update.main(["--app-dir", str(self.app_dir)]), 1)
            self.assertEqual(snapshot(self.app_dir), before)

    def test_application_startup_guard_and_updater_lock_exclude_each_other(self):
        try:
            from pomera.__main__ import application_update_lock
        except ImportError:
            self.skipTest("PyQt5 is required to import the application entry point")
        with application_update_lock(self.app_dir):
            with self.assertRaises(update.UpdateError):
                with update.update_lock(self.app_dir):
                    self.fail("An active application must prevent updating its code")
        with update.update_lock(self.app_dir):
            with self.assertRaises(BlockingIOError):
                with application_update_lock(self.app_dir):
                    self.fail("Application startup must wait until the update finishes")
        with application_update_lock(self.app_dir):
            pass

    def test_main_downloads_exact_resolved_commit_and_check_does_not_install(self):
        response = json.dumps({"object": {"type": "commit", "sha": COMMIT}}).encode()
        with contextlib.redirect_stdout(io.StringIO()), patch.object(update, "read_remote", return_value=response) as remote:
            before = snapshot(self.app_dir)
            self.assertEqual(update.main(["--app-dir", str(self.app_dir), "--check"]), 0)
            self.assertEqual(remote.call_count, 1)
            self.assertEqual(snapshot(self.app_dir), before)
        with contextlib.redirect_stdout(io.StringIO()), patch.object(update, "read_remote", side_effect=[response, archive_bytes()]) as remote, patch.object(update, "ensure_app_closed"):
            self.assertEqual(update.main(["--app-dir", str(self.app_dir)]), 0)
            self.assertEqual(remote.call_args_list[1].args[0],
                             f"https://codeload.github.com/nontimoni/pomera-outliner/zip/{COMMIT}")
        self.assertEqual((self.app_dir / "pomera/app.py").read_bytes(), application_files()["pomera/app.py"])

    def test_non_https_or_external_redirects_are_refused(self):
        for url in ("http://api.github.com/valid", "https://example.com/archive.zip",
                    "https://api.github.com:8443/valid", "https://user:password@api.github.com/valid"):
            with self.subTest(url=url), self.assertRaises(update.UpdateError):
                update._check_url(url)


if __name__ == "__main__":
    unittest.main()
