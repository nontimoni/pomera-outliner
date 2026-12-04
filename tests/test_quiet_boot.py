"""Quiet login/Xfce setup is backed up and reversible in an isolated filesystem."""
import base64
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import test_autostart
from pomera import quiet_boot
from pomera.autostart import SetupError


class QuietBootTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_autostart.AutoStartTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.setup = self.fixture.setup
        (self.setup.app_dir / "pomera").mkdir()
        (self.setup.app_dir / "pomera/startup.py").write_text("# startup helper\n")
        self.quiet = quiet_boot.QuietBoot(self.setup)
        self.runner = patch("pomera.quiet_boot.run", self.fixture.runner)
        self.runner.start()
        self.addCleanup(self.runner.stop)
        self.original_xinitrc = self.fixture.xinitrc.read_bytes()

    def test_new_setup_restores_original_login_and_xinitrc_exactly(self):
        self.assertTrue(self.quiet.enable())
        self.assertIn(b"--boot-session", self.fixture.xinitrc.read_bytes())
        self.assertIn(b"--noissue --skip-login", self.setup.unit.read_bytes())
        self.assertNotIn(b"--noclear", self.setup.unit.read_bytes())
        self.assertIn(b"x-start.log", self.fixture.profile.read_bytes())
        self.assertTrue((self.setup.home / ".hushlogin").exists())
        self.setup.verify_record(self.setup.read_record())
        self.assertFalse(self.quiet.enable())
        self.assertTrue(self.quiet.disable())
        self.assertEqual(self.fixture.xinitrc.read_bytes(), self.original_xinitrc)
        self.assertEqual(self.fixture.profile.read_bytes(), self.fixture.original)
        self.assertFalse(self.setup.unit.exists())
        self.assertFalse((self.setup.home / ".hushlogin").exists())
        self.assertFalse(self.quiet.disable())

    def test_existing_autostart_and_hushlogin_are_preserved_on_disable(self):
        self.setup.enable()
        paths = [self.fixture.xinitrc, self.fixture.profile, self.setup.unit, self.setup.active]
        originals = {p: p.read_bytes() for p in paths}
        hush = self.setup.home / ".hushlogin"
        hush.write_bytes(b"existing\n")
        self.quiet.enable()
        self.quiet.disable()
        for path, data in originals.items():
            self.assertEqual(path.read_bytes(), data)
        self.assertEqual(hush.read_bytes(), b"existing\n")
        self.assertTrue(self.setup.active.exists())

    def test_missing_or_non_xfce_session_is_rejected_before_autologin(self):
        self.fixture.xinitrc.write_bytes(b"exec another-desktop\n")
        with self.assertRaises(SetupError):
            self.quiet.enable()
        self.assertFalse(self.setup.unit.exists())
        self.assertEqual(self.fixture.profile.read_bytes(), self.fixture.original)

    def test_local_session_edits_are_not_overwritten_by_disable(self):
        self.quiet.enable()
        self.fixture.xinitrc.write_bytes(b"user edited this\n")
        with self.assertRaises(SetupError):
            self.quiet.disable()
        self.assertEqual(self.fixture.xinitrc.read_bytes(), b"user edited this\n")
        self.assertTrue(self.quiet.active.exists())

    def test_failed_install_rolls_back_files_and_new_autostart(self):
        write = quiet_boot.atomic_write
        failed = False
        def fail_profile_once(path, data, mode=0o600):
            nonlocal failed
            if path == self.fixture.profile and b"x-start.log" in data and not failed:
                failed = True
                raise OSError("injected write failure")
            return write(path, data, mode)
        with patch("pomera.quiet_boot.atomic_write", side_effect=fail_profile_once):
            with self.assertRaisesRegex(OSError, "injected"):
                self.quiet.enable()
        self.assertEqual(self.fixture.xinitrc.read_bytes(), self.original_xinitrc)
        self.assertEqual(self.fixture.profile.read_bytes(), self.fixture.original)
        self.assertFalse(self.setup.unit.exists())
        self.assertFalse(self.quiet.active.exists())

    def test_interrupted_restore_can_be_retried(self):
        self.setup.enable()
        self.quiet.enable()
        record = self.quiet.read_record()
        record["state"] = "restoring"
        self.quiet.active.write_text(json.dumps(record))
        item = next(i for i in record["files"] if i["path"] == str(self.fixture.xinitrc))
        self.fixture.xinitrc.write_bytes(base64.b64decode(item["before"]))
        self.assertTrue(self.quiet.disable())
        self.assertEqual(self.fixture.xinitrc.read_bytes(), self.original_xinitrc)
        self.setup.verify_record(self.setup.read_record())

    def test_autostart_cannot_be_disabled_under_active_boot_wrapper(self):
        self.quiet.enable()
        before = self.fixture.profile.read_bytes()
        with self.assertRaisesRegex(SetupError, "黒画面を解除"):
            self.setup.disable()
        self.assertEqual(self.fixture.profile.read_bytes(), before)
        self.assertTrue(self.quiet.disable())

    def test_corrupt_record_does_not_change_settings(self):
        self.quiet.enable()
        before = self.fixture.xinitrc.read_bytes()
        self.quiet.active.write_text('{"files": []}')
        with self.assertRaisesRegex(SetupError, "管理記録"):
            self.quiet.disable()
        self.assertEqual(self.fixture.xinitrc.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
