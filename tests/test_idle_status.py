"""Exercise the recorder's periodic checks with local fixtures only."""
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

from pomera import suspend_trace as trace, wake_upload as upload


SESSION = '20300102-010203-112233445566'


class IdleStatusTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.logs = upload.private_dir(base / 'logs')
        self.status = self.logs / 'suspend-trace-status.json'
        paths = patch.multiple(trace, DATA=base / 'data', HOOK=base / 'hook',
                               INSTALLED=base / 'helper', trial_session=lambda: None)
        paths.start()
        self.addCleanup(paths.stop)

    def enable_study(self):
        trace.write_json(self.logs / 'power-study-active.json', SESSION)

    def tick(self):
        trace.report_collection_status(self.logs, trace.collect(self.logs))

    def test_sixty_unchanged_checks_do_not_modify_files_or_permissions(self):
        for active in (False, True):
            with self.subTest(active=active):
                if active:
                    self.enable_study()
                self.tick()
                before = self.status.read_bytes()
                with patch('os.fsync', wraps=os.fsync) as sync, \
                        patch('os.replace', wraps=os.replace) as replace, \
                        patch('os.chmod', wraps=os.chmod) as chmod, \
                        patch('os.fchmod', wraps=os.fchmod) as fchmod:
                    for _ in range(60):
                        self.tick()
                    for operation in (sync, replace, chmod, fchmod):
                        operation.assert_not_called()
                self.assertEqual(self.status.read_bytes(), before)

    def test_changed_counts_and_preflight_are_saved_even_when_state_is_unchanged(self):
        check = {'status': 'unavailable', 'reason': 'first'}
        with patch.object(trace, 'read_preflight', return_value=check):
            trace.report_collection_status(self.logs, 1)
            previous = trace.read_json(self.status)
            trace.report_collection_status(self.logs, 2)
            updated = trace.read_json(self.status)
            self.assertEqual(updated['state'], previous['state'])
            self.assertEqual(updated['import_failures'], 2)
            check['reason'] = 'second'
            trace.report_collection_status(self.logs, 2)
            self.assertEqual(trace.read_json(self.status)['preflight'], check)

    def test_unchanged_status_retries_missing_incident_independently(self):
        self.enable_study()
        self.tick()
        incident, = self.logs.glob('incident-*.jsonl')
        incident.unlink()
        with patch.object(trace, 'write_json', wraps=trace.write_json) as write:
            self.tick()
            write.assert_not_called()
        marker, status = map(json.loads, incident.read_text().splitlines())
        self.assertEqual(marker['utc'], status['utc'])
        self.assertEqual(status['session'], SESSION)
        self.assertEqual(status['state'], 'not_prepared')

    def test_invalid_or_nonprivate_status_is_replaced_without_following_links(self):
        self.tick()
        valid = trace.read_json(self.status)
        for raw in (b'{', b'[]', b'x' * (trace.MAX_RESULT + 1),
                    json.dumps(dict(valid, utc='invalid')).encode(),
                    json.dumps(dict(valid, imported_results=False)).encode()):
            with self.subTest(raw=raw[:32]):
                self.status.write_bytes(raw)
                self.tick()
                restored = trace.read_json(self.status)
                self.assertEqual(restored['state'], valid['state'])
                self.assertIs(type(restored['imported_results']), int)
                self.assertNotEqual(restored['utc'], 'invalid')
        self.status.chmod(0o644)
        self.tick()
        self.assertEqual(stat.S_IMODE(self.status.stat().st_mode), 0o600)
        original = self.status.rename(self.logs / 'original.json')
        before = original.read_bytes()
        self.status.symlink_to(original)
        self.tick()
        self.assertFalse(self.status.is_symlink())
        self.assertEqual(original.read_bytes(), before)

    def test_directory_permissions_repaired_only_for_owned_directories(self):
        self.logs.chmod(0o755)
        upload.private_dir(self.logs)
        self.assertEqual(stat.S_IMODE(self.logs.stat().st_mode), 0o700)
        link = self.logs.parent / 'link'
        link.symlink_to(self.logs)
        with self.assertRaises(upload.SharingError):
            upload.private_dir(link)
        with patch('os.getuid', return_value=os.getuid() + 1), self.assertRaises(upload.SharingError):
            upload.private_dir(self.logs)
