import json
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch
import xml.etree.ElementTree as ET

from pomera.ime_theme import (CandidateTheme, SETTINGS, THEME, ThemeError, dark_component,
                              restart_input_method, theme_css, theme_settings)
from pomera.palettes import THEMES


MOZC = '''<component><name>com.google.IBus.Mozc</name>
<exec>/usr/lib/ibus-mozc/ibus-engine-mozc --ibus</exec>
<engines exec="/usr/lib/ibus-mozc/ibus-engine-mozc --xml" />
</component>'''


class CandidateThemeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.home = Path(self.temp.name)
        self.components = self.home / "system-components"
        self.components.mkdir()
        (self.components / "mozc.xml").write_text(MOZC)
        (self.components / "other.xml").write_text("<component><name>other</name></component>")
        self.original = "export QT_IM_MODULE=ibus\nibus-daemon -drx&\nstartxfce4\n"
        (self.home / ".xinitrc").write_text(self.original)
        self.values = {"custom-theme": "'Adwaita'", "use-custom-theme": "false"}
        self.calls = []
        self.fail_next_set = False
        self.ibus_version = "IBus 1.5.33"
        self.package_version = "1.5.32-2"
        self.theme = CandidateTheme(home=self.home, config_home=self.home / ".config",
                                    data_home=self.home / ".local/share", components=self.components, run=self.run_command)

    def tearDown(self):
        self.temp.cleanup()

    def run_command(self, *args):
        self.calls.append(args)
        if args == ("ibus", "version"):
            return self.ibus_version
        if args == ("dpkg-query", "-W", "-f=${source:Version}", "ibus"):
            return self.package_version
        self.assertEqual(args[0], "gsettings")
        action = args[1]
        if action == "list-keys":
            return "\n".join(self.values)
        if action == "writable":
            return "true"
        if action == "get":
            return self.values[args[3]]
        if action == "set":
            if self.fail_next_set:
                self.fail_next_set = False
                raise ThemeError("write failed")
            self.values[args[3]] = args[4]
            return ""
        self.fail(args)

    def test_apply_is_user_local_preserves_engines_and_restores_exactly(self):
        self.assertTrue(self.theme.apply())
        self.assertEqual(self.values, SETTINGS)
        self.assertIn("#000000", self.theme.css.read_text())
        patched = ET.fromstring((self.theme.private_components / "mozc.xml").read_text())
        self.assertIn("--use_mozc_renderer=false", patched.findtext("exec"))
        self.assertEqual(patched.find("engines").attrib, ET.fromstring(MOZC).find("engines").attrib)
        self.assertEqual((self.components / "mozc.xml").read_text(), MOZC)
        self.assertEqual((self.theme.private_components / "other.xml").read_text(), (self.components / "other.xml").read_text())
        self.assertIn("ibus-daemon --cache=refresh -drx&", self.theme.xinitrc.read_text())
        self.assertTrue(self.theme.restore())
        self.assertEqual(self.theme.xinitrc.read_text(), self.original)
        self.assertEqual(self.values, {"custom-theme": "'Adwaita'", "use-custom-theme": "false"})
        self.assertFalse(self.theme.state.exists())
        self.assertFalse(self.theme.css.exists())

    def test_repeat_does_not_replace_original_backup(self):
        self.theme.apply()
        state = self.theme.state.read_bytes()
        self.theme.apply()
        self.assertEqual(self.theme.state.read_bytes(), state)
        self.theme.restore()
        self.assertEqual(self.theme.xinitrc.read_text(), self.original)

    def test_known_stuck_candidate_version_is_blocked_before_writes(self):
        for version in ("IBus 1.5.32", "IBus 1.5.32~beta1", "IBus 1.5.32-2"):
            with self.subTest(version=version):
                self.ibus_version = version
                with self.assertRaisesRegex(ThemeError, "1.5.32"):
                    self.theme.apply()
                self.assertFalse(self.theme.state.exists())
                self.assertFalse(self.theme.css.exists())
                self.assertEqual(self.theme.xinitrc.read_text(), self.original)
                self.assertEqual(self.values, {"custom-theme": "'Adwaita'", "use-custom-theme": "false"})

    def test_blocked_reapply_preserves_backup_and_restore_remains_available(self):
        self.theme.apply()
        backup = self.theme.state.read_bytes()
        self.ibus_version = "IBus 1.5.32"
        with self.assertRaises(ThemeError):
            self.theme.apply()
        self.assertEqual(self.theme.state.read_bytes(), backup)
        self.assertTrue(self.theme.restore())
        self.assertEqual(self.theme.xinitrc.read_text(), self.original)
        self.assertFalse(self.theme.state.exists())

    def test_unknown_version_does_not_modify_settings(self):
        self.ibus_version = "unrecognized output"
        with self.assertRaises(ThemeError):
            self.theme.apply()
        self.assertFalse(self.theme.state.exists())
        self.assertEqual(self.theme.xinitrc.read_text(), self.original)

    def test_pre_regression_version_can_apply_and_restore(self):
        self.ibus_version = "IBus 1.5.31"
        self.assertTrue(self.theme.apply())
        self.assertTrue(self.theme.restore())
        self.assertEqual(self.theme.xinitrc.read_text(), self.original)

    def test_external_edits_are_not_clobbered_on_restore(self):
        self.theme.apply()
        changed = self.theme.xinitrc.read_text() + "# user change\n"
        self.theme.xinitrc.write_text(changed)
        with self.assertRaises(ThemeError):
            self.theme.restore()
        self.assertEqual(self.theme.xinitrc.read_text(), changed)
        self.assertEqual(self.values, SETTINGS)
        self.assertTrue(self.theme.state.exists())

    def test_failed_gsettings_write_rolls_back_startup_and_theme(self):
        self.fail_next_set = True
        with self.assertRaises(ThemeError):
            self.theme.apply()
        self.assertEqual(self.theme.xinitrc.read_text(), self.original)
        self.assertFalse(self.theme.css.exists())
        self.assertFalse(self.theme.state.exists())

    def test_unsupported_startup_does_not_change_any_settings(self):
        self.theme.xinitrc.write_text("startxfce4\n")
        with self.assertRaises(ThemeError):
            self.theme.apply()
        self.assertFalse(self.theme.state.exists())
        self.assertFalse(any(call[1] == "set" for call in self.calls))

    def test_non_mozc_ibus_only_needs_the_theme(self):
        (self.components / "mozc.xml").unlink()
        self.assertFalse(self.theme.apply())
        self.assertEqual(self.theme.xinitrc.read_text(), self.original)
        self.assertFalse(self.theme.restore())

    def test_existing_renderer_flag_is_replaced_once(self):
        patched = dark_component(MOZC.replace("--ibus", "--ibus --use_mozc_renderer=true"))
        command = ET.fromstring(patched).findtext("exec")
        self.assertEqual(command.count("use_mozc_renderer"), 1)
        self.assertIn("--use_mozc_renderer=false", command)

    def test_unrelated_component_is_rejected(self):
        with self.assertRaises(ThemeError):
            dark_component("<component><name>other</name><exec>other</exec></component>")

    def test_live_restart_uses_private_components_theme_and_restores_engine(self):
        self.theme.apply()
        calls = []
        original_environment = {"DISPLAY": ":0", "GTK_THEME": "Adwaita"}
        def run(args, **kwargs):
            calls.append((args, kwargs))
            return SimpleNamespace(returncode=0, stdout="mozc-jp\n")
        restart_input_method(self.theme, run=run, environ=original_environment)
        daemon = next((args, kwargs) for args, kwargs in calls if args[0] == "ibus-daemon")
        self.assertIn("--replace", daemon[0])
        self.assertIn("--cache=refresh", daemon[0])
        self.assertNotIn("GTK_THEME", daemon[1]["env"])
        self.assertEqual(daemon[1]["env"]["IBUS_COMPONENT_PATH"], str(self.theme.private_components))
        self.assertEqual(original_environment, {"DISPLAY": ":0", "GTK_THEME": "Adwaita"})
        self.assertIn(["ibus", "engine", "mozc-jp"], [args for args, _ in calls])

    def test_restore_restart_uses_original_environment(self):
        self.theme.apply()
        self.theme.restore()
        calls = []
        def run(args, **kwargs):
            calls.append((args, kwargs))
            return SimpleNamespace(returncode=0, stdout="mozc-jp\n")
        restart_input_method(self.theme, run=run, environ={"DISPLAY": ":0"})
        env = next(kwargs["env"] for args, kwargs in calls if args[0] == "ibus-daemon")
        self.assertNotIn("GTK_THEME", env)
        self.assertNotIn("IBUS_COMPONENT_PATH", env)

    def test_missing_session_never_replaces_daemon(self):
        calls = []
        def run(args, **kwargs):
            calls.append(args)
            return SimpleNamespace(returncode=1, stdout="")
        with self.assertRaises(ThemeError):
            restart_input_method(self.theme, run=run, environ={})
        self.assertEqual(calls, [["ibus", "engine"]])

    def test_failed_daemon_restart_is_reported(self):
        def run(args, **kwargs):
            return SimpleNamespace(returncode=1 if args[0] == "ibus-daemon" else 0, stdout="mozc-jp\n")
        with self.assertRaises(ThemeError):
            restart_input_method(self.theme, run=run, environ={})

    def test_all_writing_palettes_are_installed_and_follow_without_restart(self):
        self.theme.apply("dark")
        before = self.theme.xinitrc.read_bytes()
        for name, colors in THEMES.items():
            for role in ("background", "text", "selection", "border"):
                self.assertIn(colors[role], theme_css(name))
            self.theme.sync(name)
            self.assertEqual(self.values, theme_settings(name))
            self.assertEqual(self.theme.xinitrc.read_bytes(), before)
        self.assertFalse(any(args[0] == 'ibus-daemon' for args in self.calls))
        self.theme.restore()
        self.assertEqual(self.values, {"custom-theme": "'Adwaita'", "use-custom-theme": "false"})
        self.assertTrue(all(not path.exists() for path, _ in self.theme._theme_files()))
        self.assertFalse(self.theme.sync("green"))

    def test_legacy_black_setting_is_migrated_without_losing_originals(self):
        self.theme.apply()
        state = json.loads(self.theme.state.read_text())
        for key in ('follow', 'panel', 'applied_settings'):
            state.pop(key, None)
        old = []
        for entry in state['files']:
            if 'gtk.css' in entry['path'] and entry['path'] != str(self.theme.css):
                Path(entry['path']).unlink()
            else:
                old.append(entry)
        state['files'] = old
        self.theme.state.write_text(json.dumps(state))
        self.assertFalse(self.theme.sync('green'))
        self.theme.apply('green')
        self.assertEqual(self.values, theme_settings('green'))
        self.theme.restore()
        self.assertEqual(self.theme.xinitrc.read_text(), self.original)
        self.assertEqual(self.values['custom-theme'], "'Adwaita'")

    def test_failed_palette_switch_can_be_restored_and_does_not_lose_backup(self):
        self.theme.apply('dark')
        self.fail_next_set = True
        with self.assertRaises(ThemeError):
            self.theme.sync('green')
        state = json.loads(self.theme.state.read_text())
        self.assertFalse(state['applied'])
        self.assertEqual(state['settings']['custom-theme'], "'Adwaita'")
        self.theme.restore()
        self.assertEqual(self.theme.xinitrc.read_text(), self.original)
        self.assertEqual(self.values['custom-theme'], "'Adwaita'")

    def test_external_theme_edit_and_concurrent_writer_are_not_overwritten(self):
        self.theme.apply('dark')
        with self.theme.locked():
            with self.assertRaises(ThemeError):
                self.theme.sync('green')
        self.theme.css.write_text('user CSS')
        with self.assertRaises(ThemeError):
            self.theme.sync('green')
        self.assertEqual(self.theme.css.read_text(), 'user CSS')

    def prepare_fixed_panel(self):
        from pomera.ime_repair import install_panel
        binary = self.home / 'built-panel'
        binary.write_bytes(b'fake executable for unit test')
        with patch('pomera.ime_repair.subprocess.run'):
            install_panel(binary, self.package_version, self.theme)
        (self.components / 'gtkpanel.xml').write_text(
            '<component><name>org.freedesktop.IBus.Panel</name><exec>/usr/libexec/ibus-ui-gtk3</exec></component>')
        self.ibus_version = 'IBus 1.5.32'
        return self.theme.repair_dir / 'ibus-ui-gtk3'

    def test_verified_local_fix_allows_1532_and_selects_panel_on_restart(self):
        binary = self.prepare_fixed_panel()
        self.theme.apply('dark')
        xml = ET.fromstring((self.theme.private_components / 'gtkpanel.xml').read_text())
        self.assertIn(str(binary), xml.findtext('exec'))
        calls = []
        def run(args, **kwargs):
            calls.append((args, kwargs))
            return SimpleNamespace(returncode=0, stdout='mozc-jp\n')
        restart_input_method(self.theme, run=run, environ={})
        daemon = next(args for args, _ in calls if args[0] == 'ibus-daemon')
        self.assertTrue(any(str(binary) in arg and arg.startswith('--panel=') for arg in daemon))
        self.theme.restore()
        self.assertEqual(self.theme.xinitrc.read_text(), self.original)
        self.assertTrue(binary.is_file())  # kept for a future explicit reapply

    def test_tampered_or_outdated_fix_is_rejected_before_config_changes(self):
        binary = self.prepare_fixed_panel()
        self.package_version = '1.5.32-3'
        with self.assertRaises(ThemeError):
            self.theme.apply('green')
        self.package_version = '1.5.32-2'
        binary.write_bytes(b'changed')
        with self.assertRaises(ThemeError):
            self.theme.apply('green')
        self.assertFalse(self.theme.state.exists())
        self.assertEqual(self.theme.xinitrc.read_text(), self.original)

    def test_restore_discards_only_our_inherited_daemon_overrides(self):
        calls = []
        def run(args, **kwargs):
            calls.append((args, kwargs))
            return SimpleNamespace(returncode=0, stdout='mozc-jp\n')
        restart_input_method(self.theme, run=run,
                             environ={'GTK_THEME': THEME, 'IBUS_COMPONENT_PATH': str(self.theme.private_components)})
        env = next(kwargs['env'] for args, kwargs in calls if args[0] == 'ibus-daemon')
        self.assertNotIn('GTK_THEME', env)
        self.assertNotIn('IBUS_COMPONENT_PATH', env)


if __name__ == "__main__":
    unittest.main()
