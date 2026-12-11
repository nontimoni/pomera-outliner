"""Synthetic prerequisites only: never load, reboot, mount or touch block devices."""
import gzip
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from pomera import kernel_trial_readiness as kr, wake_upload as sharing

SESSION = '20300101-010203-aabbccddeeff'
BOOT = '01234567-89ab-cdef-0123-456789abcdef'


class KernelTrialReadinessTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.sys, self.proc = self.root / 'sys', self.root / 'proc'
        self.tool = self.root / 'kexec'
        p = patch.multiple(kr, SYS=self.sys, PROC=self.proc, TOOLS=(self.tool,))
        p.start()
        self.addCleanup(p.stop)
        self.write(self.proc / 'sys/kernel/random/boot_id', BOOT)
        self.write(self.sys / 'firmware/devicetree/base/model', 'King Jim Pomera DM200\0')
        self.write(self.sys / 'kernel/kexec_loaded', '0\n')
        self.write(self.proc / 'sys/kernel/kexec_load_disabled', '0\n')
        self.write(self.proc / 'self/mountinfo',
                   '21 1 179:2 / / rw - ext4 /dev/mmcblk1p2 rw,secret=not-for-log\n')
        self.partition = self.sys / 'devices/mmc_host/mmc1/mmc1:0001/block/mmcblk1/mmcblk1p2'
        self.write(self.partition / 'partition', '2\n')
        self.write(self.partition.parent / 'device/type', 'SD\n')
        link = self.sys / 'dev/block/179:2'
        link.parent.mkdir(parents=True)
        link.symlink_to(self.partition)
        self.write(self.proc / 'config.gz', gzip.compress(
            b'CONFIG_KEXEC=y\nCONFIG_HOTPLUG_CPU=y\nCONFIG_PRIVATE="hidden"\n'))
        self.write(self.sys / 'firmware/fdt', struct.pack('>10I',
                   0xd00dfeed, 200, 56, 160, 40, 17, 16, 0, 20, 100))
        self.write(self.tool, '#!/bin/sh\nexit 99\n')
        self.tool.chmod(0o755)

    def write(self, path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(value.encode() if isinstance(value, str) else value)

    def logs(self):
        root = sharing.private_dir(self.root / 'logs')
        (root / 'power-study-active.json').write_text(json.dumps(SESSION))
        return root

    def test_observations_do_not_claim_ready_or_execute_anything(self):
        before = {p: p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
        with patch('subprocess.run', side_effect=AssertionError('must not run')), \
             patch('subprocess.Popen', side_effect=AssertionError('must not spawn')):
            result = kr.inspect()
        self.assertEqual(result['status'], 'observations_only')
        self.assertFalse(result['load_attempted'])
        self.assertFalse(result['boot_tested'])
        self.assertEqual(result['root']['media']['value'], 'SD')
        self.assertFalse(result['live_fdt']['full_validation'])
        self.assertTrue(result['kexec_tool']['present'])
        self.assertNotIn('not-for-log', json.dumps(result))
        self.assertNotIn('hidden', json.dumps(result))
        self.assertEqual(before, {p: p.read_bytes() for p in self.root.rglob('*') if p.is_file()})

    def test_missing_is_not_disabled_or_supported(self):
        (self.sys / 'kernel/kexec_loaded').unlink()
        (self.proc / 'config.gz').unlink()
        self.tool.unlink()
        result = kr.inspect()
        self.assertEqual(result['kexec_loaded']['errno'], 2)
        self.assertNotIn('value', result['kexec_loaded'])
        self.assertNotIn('options', result['running_config'])
        self.assertFalse(result['kexec_tool']['present'])

    def test_observe_loaded_or_disabled_without_changing(self):
        self.write(self.sys / 'kernel/kexec_loaded', '1')
        self.write(self.proc / 'sys/kernel/kexec_load_disabled', '1')
        result = kr.inspect()
        self.assertEqual(result['kexec_loaded']['value'], '1')
        self.assertEqual(result['kexec_disabled']['value'], '1')

    def test_malformed_and_oversized_value(self):
        for value in ('unknown', '0\n1', 'x' * 300):
            self.write(self.sys / 'kernel/kexec_loaded', value)
            item = kr.inspect()['kexec_loaded']
            self.assertEqual(item['status'], 'unavailable')
            self.assertNotIn('value', item)

    def test_config_n_null_duplicate_and_broken_compression(self):
        self.write(self.proc / 'config.gz', gzip.compress(b'# CONFIG_KEXEC is not set\n'))
        options = kr.running_config()['options']
        self.assertEqual(options['CONFIG_KEXEC'], 'n')
        self.assertIsNone(options['CONFIG_HOTPLUG_CPU'])
        for data in (gzip.compress(b'CONFIG_KEXEC=y\nCONFIG_KEXEC=n'), b'broken',
                     gzip.compress(b'x' * (2 * 1024 * 1024 + 1))):
            self.write(self.proc / 'config.gz', data)
            self.assertEqual(kr.running_config()['status'], 'unavailable')

    def test_permission_error_does_not_leak_message(self):
        with patch.object(Path, 'open', side_effect=PermissionError(13, 'secret')):
            result = kr.read_value(self.sys / 'kernel/kexec_loaded', {'0', '1'})
        self.assertEqual(result['errno'], 13)
        self.assertNotIn('secret', json.dumps(result))

    def test_non_sd_and_nonstandard_root_are_not_accepted_as_sd(self):
        self.write(self.partition.parent / 'device/type', 'MMC')
        self.assertEqual(kr.root_device()['media']['value'], 'MMC')
        self.write(self.proc / 'self/mountinfo', '1 0 0:1 / / rw - overlay overlay rw\n')
        self.assertEqual(kr.root_device()['reason'], 'root_not_ext4')

    def test_bad_root_metadata_and_symlink_outside_sysfs(self):
        for value in ('bad', '1 0 ../secret / / rw - ext4 /dev/secret rw'):
            self.write(self.proc / 'self/mountinfo', value)
            self.assertEqual(kr.root_device()['status'], 'unavailable')
        self.write(self.proc / 'self/mountinfo', '1 0 179:2 / / rw - ext4 private rw')
        link = self.sys / 'dev/block/179:2'
        link.unlink()
        link.symlink_to(self.root)
        self.assertEqual(kr.root_device()['status'], 'unavailable')

    def test_bad_fdt_is_not_full_validation(self):
        for data in (b'short', b'0' * 40, struct.pack('>10I',
                     0xd00dfeed, 200, 56, 160, 40, 17, 16, 0, 100, 100)):
            self.write(self.sys / 'firmware/fdt', data)
            self.assertEqual(kr.live_fdt_header()['status'], 'unavailable')

    def test_once_per_session_boot_and_existing_upload_format(self):
        logs = self.logs()
        dest = kr.collect(logs)
        self.assertRegex(dest.name, sharing.NAME)
        rows = [json.loads(x) for x in dest.read_text().splitlines()]
        self.assertEqual(rows[0]['source'], 'automatic_kernel_trial_readiness')
        self.assertEqual(rows[1]['event'], 'kernel_trial_readiness')
        self.assertEqual(rows[1]['boot_id'], BOOT)
        self.assertEqual(dest.stat().st_mode & 0o777, 0o600)
        sharing.write_json(logs / 'sharing.json', {
            'format': 'pomera-diagnostics-v1', 'site_url': 'https://fixture.example.test',
            'site_token': 'fixture-private-platform-token', 'upload_token': 'a' * 64,
            'enabled': True})
        self.assertTrue(sharing.enqueue(dest))
        self.assertEqual((logs / 'outbox' / dest.name).read_bytes(), dest.read_bytes())
        with patch.object(kr, 'inspect') as inspect:
            self.assertEqual(kr.collect(logs), dest)
            sent = sharing.private_dir(logs / 'sent')
            (sent / (dest.name + '.json')).write_text('{}')
            (logs / 'outbox' / dest.name).unlink()
            dest.unlink()
            kr.collect(logs)
            inspect.assert_not_called()

    def test_no_active_study_or_changed_boot_produces_no_report(self):
        with patch.object(kr, 'inspect') as inspect:
            self.assertIsNone(kr.collect(self.root / 'logs'))
            inspect.assert_not_called()
        logs = self.logs()
        with patch.object(kr, 'boot_id', side_effect=[BOOT, '1' + BOOT[1:]]):
            self.assertIsNone(kr.collect(logs))
        self.assertEqual(list(logs.glob('incident-*')), [])

    def test_disabled_does_not_probe(self):
        with patch('pomera.wake_service.supported', return_value=True), \
             patch('pomera.wake_service.enabled', return_value=False), \
             patch.object(kr, 'collect') as collect:
            kr.main()
        collect.assert_not_called()

    def test_reports_start_independently_of_old_recorder_or_other_probe_failure(self):
        from pomera import wake_service as service
        with patch.object(service, 'supported', return_value=True), \
             patch.object(service, 'enabled', return_value=True), \
             patch.object(service, 'configure'), \
             patch.object(service.subprocess, 'Popen', side_effect=[None, OSError(), None]) as spawn:
            self.assertTrue(service.ensure_running())
        self.assertEqual(spawn.call_args_list[1].args[0][-1], 'pomera.kernel_config')
        self.assertEqual(spawn.call_args_list[2].args[0][-1], 'pomera.kernel_trial_readiness')


if __name__ == '__main__':
    unittest.main()
