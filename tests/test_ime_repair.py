import tempfile
import unittest
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import patch

from pomera.ime_repair import patch_sources, prepare
from pomera.ime_theme import CandidateTheme, ThemeError


class CandidateRepairTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.candidate = self.root / 'ui/gtk3/candidatepanel.vala'
        self.panel = self.root / 'ui/gtk3/panel.vala'
        self.candidate.parent.mkdir(parents=True)
        self.candidate.write_text('public new void show() {\n        m_toplevel.show_all();\n}\n')
        self.panel.write_text('if (m_wayland_object_path == null) {\n}\n' * 2)

    def tearDown(self):
        self.temp.cleanup()

    def test_patches_all_three_functional_changes_and_rejects_repeat(self):
        patch_sources(self.root)
        self.assertIn('m_toplevel.show();', self.candidate.read_text())
        self.assertEqual(self.panel.read_text().count('m_is_wayland &&'), 2)
        with self.assertRaises(ThemeError):
            patch_sources(self.root)

    def test_unknown_source_is_not_partially_modified(self):
        original = self.candidate.read_bytes()
        self.panel.write_text('unfamiliar source')
        with self.assertRaises(ThemeError):
            patch_sources(self.root)
        self.assertEqual(self.candidate.read_bytes(), original)

    def test_repaired_upstream_version_needs_no_build_or_sudo(self):
        theme = CandidateTheme(run=lambda *args: 'IBus 1.5.33')
        with patch('pomera.ime_repair.os.geteuid', return_value=1000), \
                patch('pomera.ime_repair.subprocess.run') as run:
            prepare(theme)
        run.assert_not_called()

    def test_other_distribution_is_rejected_before_dependency_install(self):
        theme = CandidateTheme(run=lambda *args: 'IBus 1.5.32')
        with patch('pomera.ime_repair.os.geteuid', return_value=1000), \
                patch('pomera.ime_repair.platform.freedesktop_os_release', return_value={'ID': 'ubuntu'}), \
                patch('pomera.ime_repair.subprocess.run') as run:
            with self.assertRaises(ThemeError):
                prepare(theme)
        run.assert_not_called()

    def test_build_workflow_extracts_only_panel_and_preserves_input_settings(self):
        def command(*args):
            return 'IBus 1.5.32' if args[0] == 'ibus' else '1.5.32-2'
        theme = CandidateTheme(home=self.root, config_home=self.root / 'config',
                               data_home=self.root / 'data', run=command)
        startup = self.root / '.xinitrc'
        startup.write_text('ibus-daemon -drx&\n')
        calls = []
        def run(args, **kwargs):
            calls.append(args)
            cwd = Path(kwargs.get('cwd', self.root))
            if args[0] == 'apt-get' and 'source' in args:
                source = cwd / 'ibus-1.5.32'
                (source / 'debian').mkdir(parents=True)
                (source / 'debian/control').write_text('source metadata')
                target = source / 'ui/gtk3'
                target.mkdir(parents=True)
                (target / 'candidatepanel.vala').write_bytes(self.candidate.read_bytes())
                (target / 'panel.vala').write_bytes(self.panel.read_bytes())
            elif args[0] == 'dpkg-buildpackage':
                self.assertIn('m_toplevel.show();', (cwd / 'ui/gtk3/candidatepanel.vala').read_text())
                (cwd.parent / 'ibus_1.5.32-2_armhf.deb').write_bytes(b'fake package')
            elif args[0] == 'dpkg-deb' and '-x' in args:
                target = Path(args[-1]) / 'usr/libexec/ibus-ui-gtk3'
                target.parent.mkdir(parents=True)
                target.write_bytes(b'fake built executable')
            return SimpleNamespace(returncode=0)
        def output(args, **kwargs):
            return 'ibus\n' if args[-1] == 'Package' else '1.5.32-2\n'
        with patch('pomera.ime_repair.os.geteuid', return_value=1000), \
                patch('pomera.ime_repair.platform.freedesktop_os_release',
                      return_value={'ID': 'debian', 'VERSION_CODENAME': 'trixie'}), \
                patch('pomera.ime_repair.shutil.which', return_value='/usr/bin/tool'), \
                patch('pomera.ime_repair.shutil.disk_usage', return_value=SimpleNamespace(free=2 * 1024**3)), \
                patch.dict('os.environ', {'XDG_CACHE_HOME': str(self.root / 'cache')}), \
                patch('pomera.ime_repair.subprocess.run', side_effect=run), \
                patch('pomera.ime_repair.subprocess.check_output', side_effect=output):
            prepare(theme)
        self.assertEqual(theme.repaired_panel(), theme.repair_dir / 'ibus-ui-gtk3')
        self.assertEqual(startup.read_text(), 'ibus-daemon -drx&\n')
        self.assertFalse(theme.state.exists())
        self.assertFalse(any(cmd[0] == 'sudo' and any(arg.endswith('.deb') for arg in cmd) for cmd in calls))
