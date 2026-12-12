"""Use synthetic trees, archives and process results only. No real privilege or boot."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from pomera import kernel_trial_setup as setup, live_fdt as fdt


BOOT = '01234567-89ab-cdef-0123-456789abcdef'
SESSION = '20300101-010203-aabbccddeeff'
SECRET = b'private-boot-parameters'
TOOL = b'fake-executable'
DEB = b'fixture-archive'


def tree(model=fdt.MODEL, bootargs=SECRET + b'\0'):
    def words(*args):
        return struct.pack('>' + 'I' * len(args), *args)

    def prop(offset, raw):
        return words(3, len(raw), offset) + raw + bytes((-len(raw)) % 4)

    names = b'model\0bootargs\0linux,initrd-start\0linux,initrd-end\0'
    block = words(1, 0, 4) + prop(0, model)
    block += words(1) + b'chosen\0\0'
    if bootargs is not None:
        block += prop(6, bootargs)
    block += prop(15, words(100)) + prop(34, words(200)) + words(2, 2, 9)
    end = 56 + len(block)
    return (words(0xd00dfeed, end + len(names), 56, end, 40, 17, 16, 0, len(names), len(block))
            + bytes(16) + block + names)


class TreeTests(unittest.TestCase):
    def test_checks_tree_without_exposing_contents(self):
        result = fdt.check(tree(), SECRET)
        self.assertTrue(result['model_matches'])
        self.assertTrue(result['cmdline_matches'])
        self.assertEqual(result['initrd_markers'], 2)
        self.assertNotIn(SECRET.decode(), json.dumps(result))
        self.assertFalse(fdt.check(tree(b'other\0'), SECRET)['model_matches'])
        self.assertFalse(fdt.check(tree(), b'different')['cmdline_matches'])
        self.assertIsNone(fdt.check(tree(), None)['cmdline_matches'])
        self.assertIsNone(fdt.check(tree(bootargs=None), SECRET)['cmdline_matches'])

    def test_rejects_corrupt_blocks_tokens_and_strings(self):
        blob = tree()
        for data in (blob[:-1], bytes(fdt.LIMIT + 1), tree(bootargs=b'no terminator')):
            with self.assertRaises(ValueError):
                fdt.check(data, None)
        for pos, value in ((0, 0), (8, 40), (12, 60), (16, 41), (20, 16),
                           (32, 9999), (40, 42), (56, 99), (72, 9999),
                           (76, 9999), (struct.unpack_from('>I', blob, 12)[0] - 4, 4)):
            with self.subTest(pos=pos), self.assertRaises(ValueError):
                fdt.check(blob[:pos] + struct.pack('>I', value) + blob[pos + 4:], None)


class Response(io.BytesIO):
    status = 200

    def geturl(self):
        return setup.URL


class SetupTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.cache = self.base / 'cache'
        self.root = self.base / 'logs'
        self.root.mkdir()
        self.fdt = self.base / 'firmware/fdt'
        self.fdt.parent.mkdir()
        self.fdt.write_bytes(tree())
        (self.base / 'cmdline').write_bytes(SECRET + b'\n')
        self.tool = self.cache / 'kexec'
        self.system = self.base / 'system'
        self.device = dict(model=dict(value='King Jim Pomera DM200'),
                           root=dict(filesystem='ext4', partition=dict(value='2'), media=dict(value='SD')),
                           kexec_loaded=dict(value='0'), kexec_disabled=dict(value='0'))
        self.stdout = io.StringIO()
        self.enterContext(redirect_stdout(self.stdout))
        self.enterContext(patch.multiple(setup, CACHE=self.cache, TOOL_SIZE=len(TOOL),
                                         TOOL_SHA=setup.digest(TOOL), DEB_SIZE=len(DEB),
                                         DEB_SHA=setup.digest(DEB)))
        self.enterContext(patch.multiple(setup.ready, SYS=self.base, PROC=self.base, TOOLS=(self.system,)))
        self.enterContext(patch.object(setup.ready, 'inspect', return_value=self.device))
        self.boot = self.enterContext(patch.object(setup.ready, 'boot_id', return_value=BOOT))
        self.enterContext(patch.object(setup.wake_service, 'log_directory', return_value=self.root))
        self.enterContext(patch.object(setup.wake_service, 'supported', return_value=True))
        self.enterContext(patch.object(setup.os, 'geteuid', return_value=1000))
        self.enterContext(patch.object(setup.os, 'uname',
                                       return_value=SimpleNamespace(machine='armv7l', release='fixture')))
        self.enterContext(patch.object(setup.resource, 'setrlimit'))
        self.process = self.enterContext(patch.object(subprocess, 'run', side_effect=self.command))
        self.opener = self.enterContext(patch.object(setup.urllib.request, 'build_opener'))
        self.opener.return_value.open.return_value = Response(DEB)
        self.arch = b'armhf'
        self.binary = TOOL
        self.version = setup.VERSION.encode('ascii')

    def command(self, args, **kw):
        self.assertTrue(kw['check'])
        self.assertEqual(kw['cwd'], '/')
        self.assertEqual(kw['stdout'], subprocess.PIPE)
        if args == ('/usr/bin/sudo', '-k', '--', '/usr/bin/head', '-c', '1048577',
                    '--', '/sys/firmware/fdt'):
            self.assertNotIn('input', kw)
            self.assertNotIn('stdin', kw)
            return SimpleNamespace(stdout=tree())
        self.assertEqual(kw['env'], setup.ENV)
        self.assertEqual(kw['stdin'], subprocess.DEVNULL)
        if args == ['/usr/bin/dpkg', '--print-architecture']:
            return SimpleNamespace(stdout=self.arch)
        if args[:2] == ['/usr/bin/dpkg-deb', '--extract']:
            self.assertEqual(Path(args[2]).read_bytes(), DEB)
            dest = Path(args[3]) / 'usr/sbin/kexec'
            dest.parent.mkdir(parents=True)
            dest.write_bytes(self.binary)
            return SimpleNamespace(stdout=b'')
        self.assertEqual(args, [str(self.tool), '--version'])
        self.assertEqual(self.tool.read_bytes(), TOOL)
        return SimpleNamespace(stdout=self.version + b'\n')

    def connect(self):
        setup.trace.write_json(self.root / 'power-study-active.json', SESSION)
        setup.sharing.write_json(self.root / 'sharing.json', dict(
            format='pomera-diagnostics-v1', site_url='https://fixture.example.test',
            site_token='fixture-private-platform-token', upload_token='a' * 64, enabled=False))

    def test_explicit_setup_queues_only_summary_and_reuses_cache(self):
        self.connect()
        self.assertTrue(setup.run())
        self.assertTrue(setup.run())
        self.opener.return_value.open.assert_called_once_with(setup.URL, timeout=25)
        self.assertEqual(list(self.cache.iterdir()), [self.tool])
        self.assertEqual(self.tool.stat().st_mode & 0o777, 0o700)
        logs = list((self.root / 'outbox').iterdir())
        self.assertEqual(len(logs), 1)
        self.assertRegex(logs[0].name, setup.sharing.NAME)
        marker, report = map(json.loads, logs[0].read_text().splitlines())
        self.assertEqual(marker['source'], 'kernel_trial_setup')
        self.assertEqual(marker['incident'], logs[0].name)
        self.assertEqual(report['event'], 'kernel_trial_setup')
        self.assertEqual(report['session'], SESSION)
        self.assertEqual(report['boot_id'], BOOT)
        self.assertEqual(report['observations']['status'], 'prepared')
        self.assertFalse(report['load_attempted'] or report['boot_tested'])
        self.assertNotIn(SECRET.decode(), logs[0].read_text() + self.stdout.getvalue())
        self.assertNotIn('private-platform', logs[0].read_text())
        self.assertNotIn(str(self.base), logs[0].read_text())
        self.assertFalse(setup.sharing.load_config(self.root)['enabled'])
        self.assertEqual(setup.trace.current_session(self.root), SESSION)
        self.assertEqual(self.process.call_count, 5)

    def test_fixed_sudo_read_only_on_permission_denied(self):
        with patch.object(Path, 'open', side_effect=[PermissionError(), io.BytesIO(SECRET)]):
            got = setup.inspect_tree()
        self.assertEqual(got['access'], 'sudo')
        self.assertTrue(got['cmdline_matches'])
        self.assertEqual(self.process.call_count, 1)
        self.fdt.unlink()
        self.assertEqual(setup.inspect_tree()['errno'], 2)
        self.assertEqual(self.process.call_count, 1)

    def test_denied_sudo_and_timeout_do_not_guess_errno_or_leak_details(self):
        for exc in (subprocess.CalledProcessError(1, 'private'), subprocess.TimeoutExpired('private', 1)):
            self.process.side_effect = exc
            with patch.object(Path, 'open', side_effect=PermissionError()):
                got = setup.inspect_tree()
            self.assertEqual(got, dict(status='unavailable', reason='privileged_read', errno=None))
            self.assertNotIn('private', self.stdout.getvalue())

    def test_wrong_model_or_corrupt_tree_not_prepared(self):
        self.system.write_bytes(TOOL)
        for data in (tree(model=b'other\0'), b'broken'):
            self.fdt.write_bytes(data)
            self.assertEqual(setup.observe()['status'], 'incomplete')
        self.opener.assert_not_called()

    def test_bad_architecture_model_media_or_flags_stop_before_download_or_sudo(self):
        for obj, key, bad in ((self.device['model'], 'value', 'other'),
                              (self.device['root']['partition'], 'value', '1'),
                              (self.device['root']['media'], 'value', 'MMC'),
                              (self.device['kexec_loaded'], 'value', '1'),
                              (self.device['kexec_disabled'], 'value', '1'),
                              (self.device['kexec_disabled'], 'value', None)):
            with patch.dict(obj, {key: bad}):
                self.assertEqual(setup.observe()['status'], 'blocked')
        self.process.assert_not_called()
        self.arch = b'armel'
        self.assertEqual(setup.observe()['reason'], 'architecture')
        self.assertEqual(self.process.call_count, 1)
        self.opener.assert_not_called()
        self.assertFalse(self.cache.exists())

    def test_refuses_root_and_double_launch(self):
        with patch.object(os, 'geteuid', return_value=0):
            self.assertFalse(setup.run())
        with patch.object(setup.fcntl, 'flock', side_effect=BlockingIOError()):
            self.assertFalse(setup.run())
        self.opener.assert_not_called()
        self.process.assert_not_called()

    def test_bad_deb_size_digest_or_redirect_never_unpacked(self):
        for data in (DEB[:-1], DEB + b'+', b'x' * len(DEB), DEB):
            response = Response(data)
            if data == DEB:
                response.geturl = lambda: 'https://unrelated.example.test'
            self.opener.return_value.open.return_value = response
            self.assertEqual(setup.prepare_tool()['status'], 'unavailable')
            self.assertFalse(self.tool.exists())
        self.process.assert_not_called()

    def test_offline_and_http_errors_preserve_the_independent_tree_check(self):
        for error in (OSError(101, 'secret'), setup.urllib.error.HTTPError(
                setup.URL, 404, 'secret', {}, io.BytesIO(SECRET))):
            self.opener.return_value.open.side_effect = error
            got = setup.observe()
            self.assertEqual(got['status'], 'incomplete')
            self.assertEqual(got['live_fdt']['status'], 'checked')
            self.assertEqual(got['kexec_tool']['reason'], 'download')
            self.assertNotIn('secret', json.dumps(got))
            self.assertFalse(self.tool.exists())
        self.assertEqual(got['kexec_tool']['http_status'], 404)

    def test_missing_fdt_does_not_prevent_user_tool_preparation(self):
        self.fdt.unlink()
        got = setup.observe()
        self.assertEqual(got['live_fdt']['reason'], 'read')
        self.assertEqual(got['kexec_tool']['status'], 'version_checked')
        self.assertEqual(got['status'], 'incomplete')
        self.assertFalse(any('/usr/bin/sudo' in call.args[0] for call in self.process.call_args_list))

    def test_unexpected_binary_never_executed(self):
        self.binary = b'x' * len(TOOL)
        self.assertEqual(setup.prepare_tool()['status'], 'unavailable')
        self.assertEqual(self.process.call_count, 1)
        self.assertFalse(self.tool.exists())
        self.assertFalse(list(self.cache.iterdir()))

    def test_unverified_existing_file_and_symlink_are_never_overwritten(self):
        self.cache.mkdir()
        self.tool.write_bytes(b'x' * len(TOOL))
        self.tool.chmod(0o700)
        self.assertEqual(setup.prepare_tool()['reason'], 'verify')
        self.assertEqual(self.tool.read_bytes(), b'x' * len(TOOL))
        self.tool.unlink()
        self.system.write_bytes(TOOL)
        self.tool.symlink_to(self.system)
        self.assertEqual(setup.prepare_tool()['reason'], 'verify')
        self.assertTrue(self.tool.is_symlink())
        self.opener.assert_not_called()
        self.process.assert_not_called()

    def test_version_mismatch_reported_and_successful_retry_is_distinct(self):
        self.connect()
        self.system.write_bytes(TOOL)
        self.version = b'wrong-version'
        self.assertFalse(setup.run())
        self.version = setup.VERSION.encode('ascii')
        self.assertTrue(setup.run())
        self.assertEqual(len(list((self.root / 'outbox').iterdir())), 2)
        self.opener.assert_not_called()

    def test_disabled_no_session_or_changed_identity_no_incident(self):
        self.system.write_bytes(TOOL)
        self.assertTrue(setup.run())
        self.connect()
        (self.root / 'disabled').touch()
        self.assertTrue(setup.run())
        (self.root / 'disabled').unlink()
        self.boot.side_effect = [BOOT, 'changed']
        self.assertTrue(setup.run())
        self.boot.side_effect = None
        with patch.object(setup.trace, 'current_session', side_effect=[SESSION, 'changed']):
            self.assertTrue(setup.run())
        self.assertEqual(list(self.root.glob('incident-*')), [])
