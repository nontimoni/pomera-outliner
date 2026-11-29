"""Boot settings are opt-in, reversible and never applied to the test host."""
import base64
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from pomera import autostart


class AutoStartTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.home = self.root / 'home/minegishi'
        self.home.mkdir(parents=True)
        self.app = self.home / 'Applications/pomera-outliner'
        self.app.mkdir(parents=True)
        (self.app / 'launch.sh').write_text('#!/bin/sh\n')
        self.profile = self.home / '.profile'
        self.original = b'# existing user setup\nexport USER_KEEP=unchanged\n'
        self.profile.write_bytes(self.original)
        self.xinitrc = self.home / '.xinitrc'
        self.xinitrc.write_text('export QT_IM_MODULE=ibus\nibus-daemon -drx\nexec startxfce4\n')
        self.unit = self.root / 'etc/systemd/system/getty@tty1.service.d/90-pomera-outliner.conf'
        self.unit.parent.mkdir(parents=True)
        self.firstboot = self.unit.with_name('firstboot.conf')
        self.firstboot.write_bytes(b'[Service]\nExecStartPre=/usr/local/sbin/pomera-user-firstboot.sh\nTTYReset=yes\n')
        self.config_patch = patch.dict(os.environ, {'XDG_CONFIG_HOME':str(self.home / '.config')})
        self.config_patch.start()
        self.setup = autostart.Setup(self.home, self.app, self.home / 'Documents/pomera-outliner',
                                     'minegishi', '/bin/bash', self.unit,
                                     startx='/usr/bin/startx', agetty='/usr/sbin/agetty')
        self.validate_patch = patch.object(self.setup, 'validate')
        self.validate_patch.start()
        self.run_patch = patch.object(autostart, 'run')
        self.runner = self.run_patch.start()
        self.unit_patch = patch.object(self.setup, 'install_unit', side_effect=self.install_unit)
        self.unit_mock = self.unit_patch.start()
        self.reload_patch = patch.object(self.setup, 'reload')
        self.reload_mock = self.reload_patch.start()
        self.platform_patch = patch.object(autostart.sys, 'platform', 'linux')
        self.platform_patch.start()
        self.uid_patch = patch.object(autostart.os, 'geteuid', return_value=1000)
        self.uid_patch.start()

    def tearDown(self):
        for item in (self.uid_patch, self.platform_patch, self.reload_patch, self.unit_patch,
                     self.run_patch, self.validate_patch, self.config_patch):
            item.stop()
        self.temp.cleanup()

    def install_unit(self, content):
        if content is None:
            self.unit.unlink()
        else:
            self.unit.write_bytes(content)

    def test_enable_disable_restores_exact_profile_and_preserves_ime_firstboot(self):
        ime_before = self.xinitrc.read_bytes()
        firstboot_before = self.firstboot.read_bytes()
        self.assertTrue(self.setup.enable())
        after = self.profile.read_bytes()
        self.assertTrue(after.startswith(self.original))
        self.assertIn(b'POMERA_AUTO_X_STARTED=1', after)
        self.assertIn(b'--autologin minegishi', self.unit.read_bytes())
        desktop = self.setup.desktop.read_text()
        self.assertIn('"/bin/sh"', desktop)
        self.assertIn('"--fullscreen"', desktop)
        self.assertIn(str(self.setup.state_dir), desktop)
        self.assertIn('有効', self.setup.status())
        self.assertFalse(self.setup.enable())
        self.assertTrue(self.setup.disable())
        self.assertEqual(self.profile.read_bytes(), self.original)
        self.assertEqual(self.xinitrc.read_bytes(), ime_before)
        self.assertEqual(self.firstboot.read_bytes(), firstboot_before)
        self.assertFalse(self.setup.desktop.exists())
        self.assertFalse(self.unit.exists())
        backups = list(self.setup.records.glob('backup-*/profile.original'))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), self.original)
        self.assertFalse(self.setup.disable())
        self.assertIn('未設定', self.setup.status())
        self.assertEqual([c.args[0] for c in self.runner.call_args_list], [['sudo', '-v'], ['sudo', '-v']])

    def test_login_file_precedence_and_created_profile_removal(self):
        bash_profile = self.home / '.bash_profile'
        bash_profile.write_bytes(b'# bash-specific\n')
        self.setup.enable()
        self.assertIn(autostart.BEGIN.encode(), bash_profile.read_bytes())
        self.assertEqual(self.profile.read_bytes(), self.original)
        self.setup.disable()
        self.assertEqual(bash_profile.read_bytes(), b'# bash-specific\n')
        bash_profile.unlink()
        self.profile.unlink()
        self.setup.enable()
        self.assertTrue(self.profile.exists())
        self.setup.disable()
        self.assertFalse(self.profile.exists())

    def test_unowned_settings_and_symlink_profile_are_never_replaced(self):
        for target in (self.unit, self.setup.desktop):
            with self.subTest(target=target):
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b'existing user setup')
                with self.assertRaisesRegex(autostart.SetupError, '既存'):
                    self.setup.enable()
                self.assertEqual(target.read_bytes(), b'existing user setup')
                self.assertEqual(self.profile.read_bytes(), self.original)
                target.unlink()
        self.profile.unlink()
        self.profile.symlink_to(self.xinitrc)
        with self.assertRaisesRegex(autostart.SetupError, '通常のファイル'):
            self.setup.enable()
        self.assertFalse(self.setup.active.exists())
        self.runner.assert_not_called()

    def test_disable_refuses_later_edits_without_partial_removal(self):
        self.setup.enable()
        expected_unit = self.unit.read_bytes()
        self.profile.write_bytes(self.profile.read_bytes() + b'# later user edit\n')
        with self.assertRaisesRegex(autostart.SetupError, '設定後'):
            self.setup.disable()
        self.assertEqual(self.unit.read_bytes(), expected_unit)
        self.assertTrue(self.setup.desktop.exists())
        self.assertTrue(self.setup.active.exists())

    def test_failed_reload_rolls_back_all_new_settings(self):
        self.reload_mock.side_effect = [autostart.SetupError('reload failed'), None]
        with self.assertRaisesRegex(autostart.SetupError, '元の設定へ戻しました'):
            self.setup.enable()
        self.assertEqual(self.profile.read_bytes(), self.original)
        self.assertFalse(self.setup.desktop.exists())
        self.assertFalse(self.unit.exists())
        self.assertFalse(self.setup.active.exists())
        self.assertEqual(self.reload_mock.call_count, 2)

    def test_failed_disable_restores_enabled_setup(self):
        self.setup.enable()
        before = self.profile.read_bytes(), self.setup.desktop.read_bytes(), self.unit.read_bytes()
        self.reload_mock.side_effect = [autostart.SetupError('reload failed'), None]
        with self.assertRaisesRegex(autostart.SetupError, '解除前の設定へ戻しました'):
            self.setup.disable()
        self.assertEqual((self.profile.read_bytes(), self.setup.desktop.read_bytes(), self.unit.read_bytes()), before)
        self.assertTrue(self.setup.active.exists())

    def test_sudo_auth_failure_leaves_login_and_autostart_unchanged(self):
        self.runner.side_effect = autostart.SetupError('authentication failed')
        with self.assertRaises(autostart.SetupError):
            self.setup.enable()
        self.assertEqual(self.profile.read_bytes(), self.original)
        self.assertFalse(self.setup.desktop.exists())
        self.assertFalse(self.unit.exists())
        self.assertFalse(self.setup.active.exists())

    def test_interrupted_reload_rolls_back_new_settings(self):
        self.reload_mock.side_effect = [KeyboardInterrupt(), None]
        with self.assertRaisesRegex(autostart.SetupError, '元の設定へ戻しました'):
            self.setup.enable()
        self.assertEqual(self.profile.read_bytes(), self.original)
        self.assertFalse(self.unit.exists())
        self.assertFalse(self.setup.desktop.exists())

    def test_agetty_lookup_works_without_sbin_in_user_path(self):
        with patch.dict(os.environ, {'PATH': '/usr/bin:/bin'}), \
                patch.object(autostart.Path, 'is_file', return_value=True), \
                patch.object(autostart.os, 'access', side_effect=lambda name, mode: name == '/usr/sbin/agetty'):
            self.assertEqual(autostart.system_agetty(), '/usr/sbin/agetty')

    def test_boot_guard_runs_only_once_on_local_tty1_and_returns_to_shell(self):
        fake_startx = self.root / 'fake startx'
        fake_startx.write_text('#!/bin/sh\nprintf "start\\n" >> "$TEST_LOG"\nexit 7\n')
        fake_startx.chmod(0o755)
        self.setup.startx = str(fake_startx)
        profile, _, _ = self.setup.generated(self.original)
        self.profile.write_bytes(profile)
        log = self.root / 'startx.log'
        for tty, display, ssh in (('/dev/tty1','',''), ('/dev/tty2','',''),
                                  ('/dev/tty1',':0',''), ('/dev/tty1','','client')):
            with self.subTest(tty=tty, display=display, ssh=ssh):
                log.unlink(missing_ok=True)
                env = dict(os.environ, TEST_LOG=str(log), DISPLAY=display,
                           SSH_CONNECTION=ssh, SSH_TTY='', TEST_TTY=tty)
                env.pop('POMERA_AUTO_X_STARTED', None)
                result = subprocess.run(['/bin/bash','--noprofile','--norc','-c',
                     'tty() { printf "%s\\n" "$TEST_TTY"; }; . "$1"; . "$1"; printf "%s" "$USER_KEEP"',
                     'test',str(self.profile)], env=env, text=True, capture_output=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, 'unchanged')
                expected = tty == '/dev/tty1' and not display and not ssh
                self.assertEqual(log.read_text() if log.exists() else '', 'start\n' if expected else '')

    def test_changed_install_or_state_path_requires_explicit_disable(self):
        self.setup.enable()
        self.setup.state_dir = self.home / 'other drafts'
        with self.assertRaisesRegex(autostart.SetupError, '保存先'):
            self.setup.enable()

    def test_reserved_desktop_characters_are_escaped_and_controls_rejected(self):
        self.assertEqual(autostart.desktop_argument('a%b'), '"a%%b"')
        self.assertEqual(autostart.desktop_argument('a"b$c`d\\e'), '"a\\\\"b\\\\$c\\\\`d\\\\\\\\e"')
        with self.assertRaises(autostart.SetupError):
            autostart.desktop_argument('bad\npath')


if __name__ == '__main__':
    unittest.main()
