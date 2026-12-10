"""Offline tests for the temporary installer. Never mount or start a real trial."""
import hashlib
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

if sys.platform.startswith("linux"):
    import fcntl
    from pomera import dm200_trial as trial


@unittest.skipUnless(sys.platform.startswith("linux"), "DM200 Linux only")
class TrialTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="trial dir ")
        self.addCleanup(tmp.cleanup)
        self.addCleanup(patch.stopall)
        self.model = Path(tmp.name) / "model"
        self.model.write_bytes(b"King Jim Pomera DM200\0")
        self.data = b"test package"
        patch.multiple(trial, SIZE=len(self.data), MODEL=self.model,
                       SHA256=hashlib.sha256(self.data).hexdigest()).start()
        self.uid = patch.object(trial.os, "geteuid", return_value=1000).start()
        self.open = patch.object(trial, "build_opener").start().return_value.open
        self.run = patch.object(trial.subprocess, "run").start()
        self.sleep = patch.object(trial.time, "sleep").start()
        self.output = patch("sys.stdout", new_callable=io.StringIO).start()

    def response(self, content=None):
        response = io.BytesIO(self.data if content is None else content)
        response.status = 200
        response.geturl = lambda: trial.URL
        return response

    def test_verified_package_in_private_dir_uses_terminal_and_cleans_up(self):
        self.open.return_value = self.response()
        def check(argv, cwd):
            archive = Path(cwd) / "dm.pyz"
            self.assertEqual(argv, [sys.executable, "-I", "-u", str(archive)])
            self.assertEqual(archive.read_bytes(), self.data)
            self.assertEqual(Path(cwd).stat().st_mode & 0o077, 0)
            return trial.subprocess.CompletedProcess(argv, 1)
        self.run.side_effect = check
        with patch("builtins.input", return_value=""):
            self.assertEqual(trial.main(), 1)
        self.assertNotIn("準備完了", self.output.getvalue())
        self.assertFalse(Path(self.run.call_args.kwargs["cwd"]).exists())
        self.assertIn(trial.REVISION, self.open.call_args.args[0].full_url)

    def test_short_download_retries_with_fresh_response(self):
        self.open.side_effect = [self.response(b"x"), OSError(), self.response()]
        self.assertEqual(trial.download(), self.data)
        self.assertEqual(self.sleep.call_count, 2)

    def test_network_failure_stops_after_three_attempts(self):
        self.open.side_effect = TimeoutError()
        with self.assertRaisesRegex(trial.TrialError, "Wi-Fi"):
            trial.prepare()
        self.assertEqual(self.open.call_count, 3)
        self.run.assert_not_called()

    def test_bad_content_and_unexpected_endpoint_are_rejected(self):
        wrong_url = self.response()
        wrong_url.geturl = lambda: "https://example.invalid/"
        partial = self.response()
        partial.status = 206
        for response in [wrong_url, partial, self.response(self.data + b"x"),
                         self.response(self.data.upper())]:
            self.open.return_value = response
            with self.assertRaises(trial.TrialError):
                trial.prepare()
        self.sleep.assert_not_called()
        self.run.assert_not_called()

    def test_file_must_match_on_disk(self):
        with patch.object(trial, "download", return_value=b"changed"):
            with self.assertRaisesRegex(trial.TrialError, "保存後"):
                trial.prepare()
        self.run.assert_not_called()

    def test_no_network_for_other_devices_or_root(self):
        self.uid.return_value = 0
        with self.assertRaises(trial.TrialError):
            trial.prepare()
        self.uid.return_value = 1000
        self.model.write_bytes(b"Other machine")
        with self.assertRaises(trial.TrialError):
            trial.prepare()
        self.model.unlink()
        with self.assertRaises(trial.TrialError):
            trial.prepare()
        self.open.assert_not_called()
        self.run.assert_not_called()

    def test_duplicate_launch_is_blocked_before_download(self):
        with open(trial.__file__, "rb") as guard:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaisesRegex(trial.TrialError, "準備中"):
                trial.prepare()
        self.open.assert_not_called()
        self.run.assert_not_called()
