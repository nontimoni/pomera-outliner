"""Synthetic configs only; do not collect the test host's configuration."""
import gzip
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from pomera import kernel_config as kc, wake_upload as sharing

SESSION = '20300101-010203-aabbccddeeff'
BOOT = '01234567-89ab-cdef-0123-456789abcdef'


class KernelConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.proc = self.root / 'config.gz'
        self.boot = self.root / 'boot'
        self.boot.mkdir()
        self.bootid = self.root / 'boot_id'
        self.bootid.write_text(BOOT)
        p = patch.multiple(kc, PROC_CONFIG=self.proc, BOOT=self.boot, BOOT_ID=self.bootid)
        p.start()
        self.addCleanup(p.stop)

    def test_running_config_and_privacy(self):
        raw = '\n'.join(key + '=y' for key in kc.OPTIONS)
        self.proc.write_bytes(gzip.compress((raw + '\nCONFIG_PRIVATE="secret"\n').encode()))
        result = kc.inspect_config('test')
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]['association'], 'running_kernel')
        self.assertEqual(result[0]['options']['CONFIG_HIST_TRIGGERS'], 'y')
        self.assertNotIn('secret', json.dumps(result))

    def test_missing_proc_fallback_not_proof_of_running_build(self):
        (self.boot / 'config-test').write_text('# CONFIG_HIST_TRIGGERS is not set\n')
        result = kc.inspect_config('test')
        self.assertEqual(result[0]['errno'], 2)
        self.assertEqual(result[1]['association'], 'release_filename_only')
        self.assertEqual(result[1]['options']['CONFIG_HIST_TRIGGERS'], 'n')
        self.assertIsNone(result[1]['options']['CONFIG_TRACING'])
        self.assertFalse(result[1]['complete'])

    def test_invalid_compression_and_size_are_not_disabled(self):
        for raw in (b'not gzip', gzip.compress(b'a' * (kc.MAX_CONFIG + 1))):
            self.proc.write_bytes(raw)
            result = kc.inspect_config('test')
            self.assertEqual(result[0]['status'], 'unavailable')
            self.assertNotIn('options', result[0])

    def test_duplicate_or_invalid_whitelisted_value_rejected(self):
        for raw in (b'CONFIG_HIST_TRIGGERS=y\nCONFIG_HIST_TRIGGERS=n',
                    b'CONFIG_HIST_TRIGGERS=secret'):
            with self.assertRaises(ValueError):
                kc.parse_config(raw)

    def test_permission_error_is_explicit(self):
        with patch.object(kc.gzip, 'open', side_effect=PermissionError(13, 'private path')):
            result = kc.inspect_config('test')[0]
        self.assertEqual(result['errno'], 13)
        self.assertNotIn('private path', json.dumps(result))

    def test_inactive_study_does_not_collect(self):
        with patch.object(kc, 'inspect_config') as inspect:
            self.assertIsNone(kc.collect(self.root / 'logs'))
        inspect.assert_not_called()

    def test_once_per_session_boot_even_after_sent_and_normal_queue_compatible(self):
        logs = sharing.private_dir(self.root / 'logs')
        (logs / 'power-study-active.json').write_text(json.dumps(SESSION))
        with patch.object(kc, 'inspect_config', return_value=[]) as inspect:
            dest = kc.collect(logs)
            self.assertRegex(dest.name, sharing.NAME)
            rows = [json.loads(x) for x in dest.read_text().splitlines()]
            self.assertEqual(rows[0]['source'], 'automatic_kernel_config')
            self.assertEqual(rows[1]['boot_id'], BOOT)
            self.assertEqual(rows[1]['protocol'], 1)
            self.assertEqual(dest.stat().st_mode & 0o777, 0o600)
            kc.collect(logs)
            inspect.assert_called_once()
            sent = sharing.private_dir(logs / 'sent')
            (sent / (dest.name + '.json')).write_text('{}')
            dest.unlink()
            kc.collect(logs)
            inspect.assert_called_once()
            self.bootid.write_text('11234567-89ab-cdef-0123-456789abcdef')
            kc.collect(logs)
            self.assertEqual(inspect.call_count, 2)

    def test_kernel_release_cannot_escape_boot_directory(self):
        self.assertEqual(len(kc.inspect_config('../private')), 1)
