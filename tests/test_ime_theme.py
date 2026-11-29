import json
from pathlib import Path
import tempfile
import unittest
import xml.etree.ElementTree as ET

from pomera.ime_theme import CandidateTheme, SETTINGS, ThemeError, dark_component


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
        self.theme = CandidateTheme(home=self.home, config_home=self.home / ".config",
                                    data_home=self.home / ".local/share", components=self.components, run=self.run_command)

    def tearDown(self):
        self.temp.cleanup()

    def run_command(self, *args):
        self.calls.append(args)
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


if __name__ == "__main__":
    unittest.main()
