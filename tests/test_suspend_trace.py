"""Synthetic tracefs and suspend hooks. Never trace or suspend the test host."""
import io
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from pomera import suspend_trace as st, power_study as ps, wake_upload as up
from pomera.wake_diagnostics import Recorder


SESSION = '20300101-010203-aabbccddeeff'
CAPS = {'enabled': [e for events in st.EVENTS.values() for e in events],
        'missing': [], 'clock': 'boot'}
QUALITY = {'truncated': False, 'per_cpu': {'cpu0': {
    'entries': 8, 'overrun': 0, 'commit overrun': 0, 'dropped events': 0}}}


def line(t, event, payload, cpu=0):
    return f' secret-command-42 [{cpu:03d}] d..2. {t:.6f}: {event}: {payload}\n'


def phases():
    return (line(10, 'suspend_resume', 'machine_suspend[1] begin') +
            line(1000, 'suspend_resume', 'machine_suspend[1] end'))


def activity():
    return (line(9, 'irq_handler_entry', 'irq=44 name=private-name') +
            line(10, 'cpu_idle', 'state=1 cpu_id=0') +
            line(30, 'cpu_idle', 'state=4294967295 cpu_id=0') +
            line(31, 'irq_handler_entry', 'irq=44 name=private-name') +
            line(31.1, 'irq_handler_exit', 'irq=44 ret=handled') +
            line(32, 'cpu_idle', 'state=1 cpu_id=0') +
            line(500, 'irq_handler_entry', 'irq=44 name=private-name') +
            line(500.1, 'irq_handler_exit', 'irq=44 ret=handled') +
            line(1001, 'irq_handler_entry', 'irq=44 name=private-name'))


class TraceParsingTests(unittest.TestCase):
    def summarize(self, phase=None, events=None, pq=None, aq=None, caps=None):
        return st.summarize(phases() if phase is None else phase,
                            activity() if events is None else events,
                            pq or QUALITY, aq or QUALITY, caps or CAPS)

    def test_attributes_only_interior_events_and_omits_names(self):
        report = self.summarize()
        self.assertFalse(report['issues'])
        self.assertEqual(report['machine_windows'], [(10, 1000)])
        self.assertEqual(report['outside_events'], 3)
        irq = next(c for c in report['counts_inside_machine_suspend']
                   if c['event'] == 'irq_handler_entry')
        self.assertEqual(irq['count'], 2)
        self.assertEqual((irq['first_time'], irq['last_time']), (31, 500))
        self.assertNotIn('secret-command', json.dumps(report))
        self.assertNotIn('private-name', json.dumps(report))
        self.assertNotIn('cpu_active_seconds', report)

    def test_multiple_idle_loops_do_not_include_processing_between_them(self):
        phase = phases() + line(1100, 'suspend_resume', 'machine_suspend[1] begin')
        phase += line(1200, 'suspend_resume', 'machine_suspend[1] end')
        events = activity() + line(1050, 'irq_handler_entry', 'irq=44 name=test')
        events += line(1150, 'irq_handler_entry', 'irq=45 name=test')
        report = self.summarize(phase, events)
        self.assertEqual(report['outside_events'], 4)
        self.assertEqual(report['counts_inside_machine_suspend'][-1]['value'], 44)
        self.assertTrue(any(c['value'] == 45 and c['count'] == 1
                            for c in report['counts_inside_machine_suspend']))

    def test_overflow_truncation_and_unknown_format_are_explicit(self):
        for quality in ({'truncated': True, 'per_cpu': QUALITY['per_cpu']},
                        {'truncated': False, 'per_cpu': {}},
                        {'truncated': False, 'per_cpu': {'cpu0': {'overrun': 123}}}):
            report = self.summarize(pq=quality, aq=quality)
            self.assertIn('phase_data_loss', report['issues'])
            self.assertIn('activity_data_loss', report['issues'])
        report = self.summarize(events='new kernel format\n')
        self.assertIn('unparsed_activity', report['issues'])
        self.assertFalse(report['counts_inside_machine_suspend'])

    def test_incomplete_or_absent_boundaries_never_imply_no_cpu_activity(self):
        for phase in ('', line(10, 'suspend_resume', 'machine_suspend[1] begin'),
                      line(10, 'suspend_resume', 'machine_suspend[1] end')):
            report = self.summarize(phase=phase)
            self.assertIn('machine_suspend_not_observed', report['issues'])
            self.assertFalse(report['counts_inside_machine_suspend'])
        missing = dict(CAPS, missing=['power/cpu_idle'])
        self.assertIn('tracepoints_missing', self.summarize(caps=missing)['issues'])

    def test_backwards_boundaries_and_nonfinite_timestamps(self):
        phase = phases() + line(5, 'suspend_resume', 'machine_suspend[1] begin')
        phase += line(6, 'suspend_resume', 'machine_suspend[1] end')
        report = self.summarize(phase=phase)
        self.assertIn('unordered_boundaries', report['issues'])
        self.assertFalse(report['counts_inside_machine_suspend'])
        malformed = line(1, 'cpu_idle', 'state=1 cpu_id=0').replace('1.000000', '9'*400+'.0')
        self.assertEqual(list(st.records(malformed)), [None])


class DetailTests(unittest.TestCase):
    def test_power_endpoints_read_only_fixed_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, data in {'BATTERY/charge_now': '2000000', 'BATTERY/status': 'Discharging',
                               'BATTERY/present': '1', 'AC/online': '0', 'USB/online': '0',
                               'rfkill0/type': 'wlan', 'rfkill0/soft': '0',
                               'rfkill0/hard': '0', 'BATTERY/serial_number': 'DO-NOT-SEND'}.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(data)
            with patch.multiple(st, POWER=root, RFKILL=root):
                point = st.endpoint()
            self.assertEqual(point['power_supply']['BATTERY']['charge_now'], '2000000')
            self.assertEqual(point['power_supply']['AC']['online'], '0')
            self.assertEqual(point['wlan_blocks'], [{'soft':'0', 'hard':'0'}])
            self.assertIn('errno', point['power_supply']['BATTERY']['voltage_now'])
            self.assertNotIn('DO-NOT-SEND', json.dumps(point))
            self.assertGreaterEqual(point['capture_finished']['boottime'], point['boottime'])

    def test_only_observed_irq_labels_and_missing_labels(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/'25').mkdir()
            (root/'25/actions').write_text('arch_timer')
            (root/'19').mkdir()
            (root/'19/actions').write_text('/private/path')
            summary = {'counts_inside_machine_suspend': [
                {'event':'irq_handler_entry', 'value':n} for n in (25, 19, 18, 25)]}
            with patch.object(st, 'IRQ_ROOT', root):
                sources = st.irq_sources(summary)
            self.assertEqual(len(sources), 3)
            self.assertEqual(sources[-1], {'irq':25, 'actions':'arch_timer'})
            self.assertIn('errno', sources[0]['actions'])
            self.assertNotIn('/private/path', json.dumps(sources))

    def test_complete_pairs_are_clipped_by_exclusion_not_filled(self):
        raw = (line(9, 'cpu_idle', 'state=-1') + line(11, 'cpu_idle', 'state=1') +
               line(20, 'cpu_idle', 'state=-1') + line(22, 'cpu_idle', 'state=1') +
               line(30, 'cpu_idle', 'state=4294967295', cpu=1) +
               line(33, 'cpu_idle', 'state=1', cpu=1) +
               line(999, 'cpu_idle', 'state=-1') + line(1001, 'cpu_idle', 'state=1'))
        result = st.paired_nonidle(raw, [(10, 1000)], [])
        self.assertTrue(result['valid'])
        self.assertEqual(result['per_cpu'], [{'cpu':0, 'seconds':2, 'pairs':1},
                                            {'cpu':1, 'seconds':3, 'pairs':1}])
        self.assertEqual(result['unclosed_exits'], 1)
        for issues in (['activity_data_loss'], ['phase_data_loss'], ['trace_clock_outside_endpoints']):
            bad = st.paired_nonidle(raw, [(10, 1000)], issues)
            self.assertFalse(bad['valid'])
            self.assertFalse(bad['per_cpu'])

    def test_idle_pairs_never_cross_windows_or_hide_bad_order(self):
        raw = line(30, 'cpu_idle', 'state=-1') + line(1050, 'cpu_idle', 'state=1')
        self.assertEqual(st.paired_nonidle(raw, [(10,1000), (1040,1100)], [])['per_cpu'], [])
        for raw in (line(30,'cpu_idle','state=-1') + line(31,'cpu_idle','state=-1'),
                    line(30,'cpu_idle','state=-1') + line(29,'cpu_idle','state=1')):
            self.assertFalse(st.paired_nonidle(raw, [(10,1000)], [])['valid'])


class HookTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(patch.stopall)
        self.base = Path(tmp.name)
        self.data = self.base / 'data'
        self.data.mkdir()
        self.home = self.base / 'home'
        self.logs = self.home / 'pomera-wake-logs'
        self.logs.mkdir(parents=True)
        self.trace = self.base / 'trace'
        (self.trace / 'instances').mkdir(parents=True)
        self.uid = os.getuid()
        patch.object(st, 'DATA', self.data).start()
        patch.object(st, 'TRACE_ROOTS', (self.trace,)).start()
        patch.object(st.pwd, 'getpwuid', return_value=SimpleNamespace(pw_dir=str(self.home))).start()
        patch.object(st, 'endpoint', side_effect=self.point).start()
        self.t = 0
        st.write_json(self.data / 'config.json', {'uid': self.uid})
        st.write_json(self.logs / ps.SESSION, SESSION)

    def point(self):
        self.t += 1
        return {'utc': f'2030-01-01T01:02:{self.t:02d}+00:00',
                'boottime': (self.t - 1) * 1000, 'monotonic': (self.t - 1) * 1000,
                'boot_id': 'synthetic-boot',
                'success': str(self.t), 'mem_sleep': '[s2idle]', 'wakeup_irq': '44'}

    def fake_arm(self, root):
        for kind in st.EVENTS:
            directory = st.instance(root, kind)
            directory.mkdir()
            (directory / 'tracing_on').write_text('1')
        return CAPS

    def fake_cleanup(self, root):
        for kind in st.EVENTS:
            path = st.instance(root, kind)
            if path.exists():
                shutil.rmtree(path)
        return []

    def mock_capture(self):
        patch.object(st, 'arm', side_effect=self.fake_arm).start()
        patch.object(st, 'cleanup', side_effect=self.fake_cleanup).start()
        def read(path):
            return (phases() if path.name.endswith('phases') else activity()), QUALITY
        patch.object(st, 'read_trace', side_effect=read).start()

    def results(self):
        return sorted(self.data.glob('*t[0-2].json'))

    def test_pre_post_cap_restart_import_and_private_outbox(self):
        self.mock_capture()
        for _ in range(5):
            st.run_hook('pre', 'suspend')
            st.run_hook('post', 'suspend')
        self.assertEqual(len(self.results()), 3)
        self.assertFalse((self.data / 'pending.json').exists())
        self.assertFalse(list((self.trace / 'instances').iterdir()))
        report = st.read_json(self.results()[0])
        self.assertEqual(report['status'], 'collected')
        self.assertEqual(report['detail_protocol'], 2)
        self.assertIn('irq_sources', report)
        self.assertIn('paired_nonidle', report['summary'])
        self.assertEqual(report['session'], SESSION)
        self.assertEqual(report['before']['boot_id'], 'synthetic-boot')
        self.assertFalse(report['summary']['issues'])
        self.assertNotIn('uid', report)
        for path in self.results():
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        config = {'format':'pomera-diagnostics-v1', 'site_url':'https://test.invalid',
                  'site_token':'placeholder-0000000000', 'upload_token':'7'*64}
        up.save_connection(config, self.logs)
        st.collect(self.logs)
        originals = {p.name: p.read_bytes() for p in self.logs.glob('incident-*.jsonl')}
        st.collect(self.logs)
        self.assertEqual(originals, {p.name: p.read_bytes() for p in self.logs.glob('incident-*.jsonl')})
        recorder = Recorder(self.logs, automatic=True)
        recorder.close()
        self.assertEqual(len(up.queued(self.logs)), 3)
        marker, report = [json.loads(s) for s in up.queued(self.logs)[0].read_text().splitlines()]
        self.assertEqual(marker['source'], 'automatic_suspend_trace')
        self.assertEqual(report['event'], 'suspend_trace')
        self.assertEqual(report['protocol'], 1)
        up.set_enabled(False, self.logs)
        up.upload_pending(self.logs, sender=lambda *_: self.fail('sharing disabled'))

    def test_unsupported_trace_is_reported_once_per_attempt_and_capped(self):
        with patch.object(st, 'trace_root', side_effect=st.TraceError('tracefs_unavailable')):
            for _ in range(5):
                st.run_hook('pre', 'suspend')
                st.run_hook('post', 'suspend')
        self.assertEqual(len(self.results()), 3)
        self.assertEqual(st.read_json(self.results()[0])['reason'], 'tracefs_unavailable')
        self.assertFalse((self.data / 'pending.json').exists())

    def test_pre_failure_diagnostics_survive_private_import_and_cap(self):
        def fail(root):
            with st.diagnostic('write_text', 'phases/trace_clock'):
                raise OSError(22, 'private message', '/private/document')
        with patch.object(st, 'arm', side_effect=fail):
            for _ in range(5):
                st.run_hook('pre', 'suspend')
                st.run_hook('post', 'suspend')
        self.assertEqual(len(self.results()), 3)
        st.collect(self.logs)
        for p in self.results():
            report=st.read_json(p)
            self.assertEqual(report['failure']['errno'],22)
            self.assertEqual(report['failure']['stage'],'prepare')
            self.assertEqual(report['diagnostic_protocol'],1)
            self.assertEqual(report['status'],'unavailable')
            self.assertNotIn('private message',p.read_text())
            self.assertNotIn('/private/document',p.read_text())
        imported=list(self.logs.glob('incident-*t*.jsonl'))
        self.assertEqual(len(imported),3)
        for p in imported:
            self.assertEqual(json.loads(p.read_text().splitlines()[1])['failure']['errno'],22)

    def test_failed_preflight_is_sent_without_consuming_sleep_attempts(self):
        report=dict(protocol=1,generation=st.SETUP_GENERATION,kernel=os.uname().release,
                    status='unavailable',reason='histogram_commands_unavailable',
                    failure=dict(protocol=1,stage='prepare',operation='check_commands',
                                 target='activity/events/power/suspend_resume/trigger',errno=None))
        st.write_json(self.data/'preflight.json',report)
        with patch.object(st,'arm') as arm:
            for _ in range(5):
                st.pre(self.uid)
            arm.assert_not_called()
        self.assertFalse(self.results())
        self.assertFalse((self.data/'state.json').exists())
        st.report_collection_status(self.logs)
        status=st.read_json(self.logs/'suspend-trace-status.json')
        self.assertEqual(status['state'],'preflight_failed')
        self.assertEqual(status['preflight'],report)
        self.assertIn('準備に失敗',st.collection_status_text(self.logs))
        self.assertEqual(len(list(self.logs.glob('incident-*preflight_failed.jsonl'))),1)
        st.report_collection_status(self.logs)
        self.assertEqual(len(list(self.logs.glob('incident-*preflight_failed.jsonl'))),1)

    def test_stop_session_and_disabled_recorder_skip_all_tracing(self):
        with patch.object(st, 'trace_root') as root:
            (self.logs / 'disabled').touch()
            st.pre(self.uid)
            (self.logs / 'disabled').unlink()
            (self.logs / ps.SESSION).unlink()
            st.pre(self.uid)
            root.assert_not_called()
        self.assertFalse(self.results())

    def test_partial_setup_and_interrupted_post_leave_explicit_failure(self):
        self.mock_capture()
        st.run_hook('pre', 'suspend')
        st.run_hook('pre', 'suspend')
        self.assertEqual(st.read_json(self.results()[0])['reason'], 'previous_cycle_incomplete')
        with patch.object(st, 'read_trace', side_effect=st.TraceError('hook_timeout')):
            st.run_hook('post', 'suspend')
        self.assertEqual(st.read_json(self.results()[1])['reason'], 'hook_timeout')
        self.assertFalse(list((self.trace / 'instances').iterdir()))

    def test_boot_change_rejects_cross_boot_trace(self):
        self.mock_capture()
        st.run_hook('pre', 'suspend')
        pending = st.read_json(self.data / 'pending.json')
        pending['before']['boot_id'] = 'previous-boot'
        st.write_json(self.data / 'pending.json', pending)
        st.run_hook('post', 'suspend')
        self.assertEqual(st.read_json(self.results()[0])['reason'], 'boot_changed')

    def test_crash_between_pending_and_counter_does_not_reuse_measurement_id(self):
        self.mock_capture()
        st.run_hook('pre', 'suspend')
        (self.data / 'state.json').unlink()
        st.run_hook('pre', 'suspend')
        self.assertEqual(st.read_json(self.results()[0])['index'], 0)
        self.assertEqual(st.read_json(self.data / 'pending.json')['index'], 1)

    def test_committed_result_survives_crash_before_pending_cleanup(self):
        self.mock_capture()
        st.run_hook('pre', 'suspend')
        pending = st.read_json(self.data / 'pending.json')
        st.run_hook('post', 'suspend')
        original = self.results()[0].read_bytes()
        st.write_json(self.data / 'pending.json', pending)
        st.run_hook('pre', 'suspend')
        self.assertEqual(self.results()[0].read_bytes(), original)

    def test_results_prevent_id_reuse_when_counter_is_lost(self):
        self.mock_capture()
        st.run_hook('pre', 'suspend')
        pending = st.read_json(self.data / 'pending.json')
        st.run_hook('post', 'suspend')
        original = self.results()[0].read_bytes()
        st.write_json(self.data / 'pending.json', pending)
        st.run_hook('post', 'suspend')
        self.assertEqual(self.results()[0].read_bytes(), original)
        (self.data / 'state.json').unlink()
        st.run_hook('pre', 'suspend')
        self.assertEqual(st.read_json(self.data / 'pending.json')['index'], 1)

    def test_boot_trace_clock_outside_hook_endpoints_is_flagged(self):
        self.mock_capture()
        st.run_hook('pre', 'suspend')
        after = self.point()
        after['boottime'] = 100
        with patch.object(st, 'endpoint', return_value=after):
            st.run_hook('post', 'suspend')
        report = st.read_json(self.results()[0])
        self.assertIn('trace_clock_outside_endpoints', report['summary']['issues'])

    def test_failed_publication_can_be_retried(self):
        self.mock_capture()
        st.run_hook('pre', 'suspend')
        st.run_hook('post', 'suspend')
        with patch.object(st, 'atomic', side_effect=OSError('disk full')):
            self.assertEqual(st.collect(self.logs), 1)
        self.assertFalse(list(self.logs.glob('incident-*.jsonl')))
        st.collect(self.logs)
        self.assertEqual(len(list(self.logs.glob('incident-*.jsonl'))), 1)

    @unittest.skipIf(os.geteuid() == 0, 'requires an unprivileged reader')
    def test_import_from_search_only_directory_recovers_existing_result(self):
        self.mock_capture()
        st.run_hook('pre', 'suspend')
        st.run_hook('post', 'suspend')
        result = self.results()[0]
        original = result.read_bytes()
        # Root owns the real 0711 directory. For this unprivileged fixture,
        # remove owner read/write too, leaving the same effective search access.
        self.data.chmod(0o111)
        try:
            with self.assertRaises(PermissionError):
                list(self.data.iterdir())
            self.assertEqual(st.collect(self.logs), 0)
            incidents = list(self.logs.glob('incident-*.jsonl'))
            self.assertEqual(len(incidents), 1)
            self.assertEqual(result.read_bytes(), original)
            st.collect(self.logs)
            self.assertEqual(len(list(self.logs.glob('incident-*.jsonl'))), 1)
        finally:
            self.data.chmod(0o700)

    def test_previous_study_result_is_recovered_after_session_change(self):
        self.mock_capture()
        st.run_hook('pre', 'suspend')
        st.run_hook('post', 'suspend')
        st.write_json(self.logs / f'power-study-{SESSION}.json', [])
        st.write_json(self.logs / ps.SESSION, '20300102-010203-112233445566')
        self.assertEqual(st.collect(self.logs), 0)
        self.assertTrue((self.logs / f'incident-{SESSION}t0.jsonl').is_file())
        (self.logs / ps.SESSION).unlink()
        self.assertEqual(len(st.result_paths(self.logs)), 3)

    @unittest.skipIf(os.geteuid() == 0, 'requires an unprivileged reader')
    def test_unreadable_result_is_an_error_not_an_empty_success(self):
        self.mock_capture()
        st.run_hook('pre', 'suspend')
        st.run_hook('post', 'suspend')
        result = self.results()[0]
        result.chmod(0)
        try:
            self.assertEqual(st.collect(self.logs), 1)
        finally:
            result.chmod(0o600)
        self.assertEqual(st.collect(self.logs), 0)
        self.assertEqual(len(list(self.logs.glob('incident-*.jsonl'))), 1)

    def test_missing_results_are_pending_and_symlinks_are_rejected(self):
        self.assertEqual(st.collect(self.logs), 0)
        (self.data / f'{SESSION}t0.json').symlink_to(self.data / 'config.json')
        self.assertEqual(st.collect(self.logs), 1)
        self.assertFalse(list(self.logs.glob('incident-*.jsonl')))

    def test_readiness_is_reported_without_waiting_for_suspend_and_deduplicated(self):
        installed, hook = self.base / 'helper', self.base / 'hook'
        config = {'format':'pomera-diagnostics-v1', 'site_url':'https://test.invalid',
                  'site_token':'placeholder-0000000000', 'upload_token':'7'*64}
        up.save_connection(config, self.logs)
        with patch.multiple(st, INSTALLED=installed, HOOK=hook):
            st.report_collection_status(self.logs)
            self.assertIn('未準備', st.collection_status_text(self.logs))
            installed.write_text("synthetic helper PREFLIGHT_PROTOCOL = 1")
            hook.write_text('synthetic hook')
            hook.chmod(0o700)
            for _ in range(3):
                st.report_collection_status(self.logs)
            self.assertIn('次の休止・復帰待ち', st.collection_status_text(self.logs))
            st.report_collection_status(self.logs, 1)
            self.assertIn('取り込みに失敗', st.collection_status_text(self.logs))
            incidents = list(self.logs.glob('incident-*.jsonl'))
            self.assertEqual(len(incidents), 3)
            for path in incidents:
                self.assertTrue(up.NAME.fullmatch(path.name))
                marker, status = [json.loads(s) for s in path.read_text().splitlines()]
                self.assertEqual(marker['source'], 'automatic_suspend_trace_status')
                self.assertEqual(status['event'], 'suspend_trace_status')
                self.assertNotIn(str(self.home), path.read_text())
                self.assertNotIn(config['site_token'], path.read_text())
                up.enqueue(path)
                receipt = up.private_dir(self.logs / 'sent') / (path.name + '.json')
                up.write_json(receipt, {})
                (self.logs / 'outbox' / path.name).unlink()
                path.unlink()
            st.report_collection_status(self.logs)
            st.report_collection_status(self.logs, 1)
            self.assertFalse(list(self.logs.glob('incident-*.jsonl')))
            (self.logs / ps.SESSION).unlink()
            st.report_collection_status(self.logs)
            self.assertIn('停止中', st.collection_status_text(self.logs))
            self.assertFalse(list(self.logs.glob('incident-*.jsonl')))

    def test_old_root_helper_requests_one_time_upgrade(self):
        installed, hook = self.base / 'helper', self.base / 'hook'
        installed.write_text('previous helper')
        hook.write_text('synthetic hook')
        hook.chmod(0o700)
        with patch.multiple(st, INSTALLED=installed, HOOK=hook):
            st.report_collection_status(self.logs)
        status = st.read_json(self.logs / 'suspend-trace-status.json')
        self.assertEqual(status['state'], 'helper_update_required')
        self.assertIsNone(status['helper_detail_protocol'])
        self.assertIn('更新が必要', st.collection_status_text(self.logs))

    def test_readiness_includes_recovered_results_without_replacing_measurement(self):
        self.mock_capture()
        st.run_hook('pre', 'suspend')
        st.run_hook('post', 'suspend')
        st.collect(self.logs)
        measurement = self.logs / f'incident-{SESSION}t0.jsonl'
        original = measurement.read_bytes()
        st.report_collection_status(self.logs)
        self.assertIn('1件を取り込み済み', st.collection_status_text(self.logs))
        self.assertEqual(measurement.read_bytes(), original)
        marker, status = [json.loads(s) for s in next(self.logs.glob(f'incident-{SESSION}d*.jsonl')).read_text().splitlines()]
        self.assertEqual(status['imported_results'], 1)

    def test_bad_result_does_not_block_other_finalized_results(self):
        self.mock_capture()
        for _ in range(2):
            st.run_hook('pre', 'suspend')
            st.run_hook('post', 'suspend')
        self.results()[0].write_text('[]')
        self.assertEqual(st.collect(self.logs), 1)
        self.assertEqual(len(list(self.logs.glob('incident-*.jsonl'))), 1)

    def test_invalid_symlink_and_oversized_session_cannot_select_root_paths(self):
        session = self.logs / ps.SESSION
        session.write_text(json.dumps('../../elsewhere'))
        with self.assertRaises(st.TraceError):
            st.pre(self.uid)
        session.write_bytes(b'x'*1024)
        with self.assertRaises(st.TraceError):
            st.pre(self.uid)
        session.unlink()
        session.symlink_to(self.data / 'config.json')
        with self.assertRaises(OSError):
            st.pre(self.uid)
        self.assertFalse(self.results())


class TraceFsTests(unittest.TestCase):
    def test_capped_trace_read_and_overruns(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(st, 'MAX_TRACE', 100):
            path = Path(tmp)
            (path / 'trace').write_text('x'*101)
            stats = path / 'per_cpu/cpu0/stats'
            stats.parent.mkdir(parents=True)
            stats.write_text('entries: 4\noverrun: 300\ncommit overrun: 0\ndropped events: 0\n')
            raw, quality = st.read_trace(path)
            self.assertEqual(len(raw), 100)
            self.assertTrue(st.lost(quality))


@unittest.skipUnless(st.sys.platform.startswith('linux'), 'DM200 Linux setup')
class SetupTests(unittest.TestCase):
    def test_install_copies_standalone_helper_and_fixed_hook_idempotently(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            model = base / 'model'
            model.write_bytes(b'King Jim Pomera DM200\0')
            installed, hook, data = base / 'lib/helper.py', base / 'hooks/trace', base / 'data'
            def make(path, mode):
                path.mkdir(parents=True, exist_ok=True, mode=mode)
            with patch.multiple(st, MODEL=model, INSTALLED=installed, HOOK=hook, DATA=data), \
                 patch.object(st.os, 'geteuid', return_value=0), \
                 patch.object(st, 'root_dir', side_effect=make), \
                 patch.object(st, 'preflight'), \
                 patch.object(st.pwd, 'getpwuid', return_value=SimpleNamespace()):
                st.install(1000)
                self.assertEqual(installed.read_bytes(), Path(st.__file__).read_bytes())
                self.assertIn(f'/usr/bin/python3 -I {installed} --hook "$1" "$2"', hook.read_text())
                self.assertIn('--kill-after=2s 15s', hook.read_text())
                self.assertEqual(st.read_json(data / 'config.json'), {'uid': 1000})
                self.assertEqual(stat.S_IMODE(hook.stat().st_mode), 0o755)
                st.install(1000)
                with self.assertRaisesRegex(st.TraceError, 'another_user'):
                    st.install(1001)
                st.write_json(data / 'pending.json', {})
                with self.assertRaisesRegex(st.TraceError, 'in_progress'):
                    st.install(1000)
                (data / 'pending.json').unlink()
                hook.write_text('unrelated system hook')
                with self.assertRaisesRegex(st.TraceError, 'existing_hook'):
                    st.install(1000)
                model.write_bytes(b'Other device')
                with self.assertRaisesRegex(st.TraceError, 'unsupported_device'):
                    st.install(1000)

    def test_setup_cancel_preserves_session_and_success_starts_recorder(self):
        with tempfile.TemporaryDirectory() as tmp, \
             patch('pomera.wake_service.supported', return_value=True), \
             patch('pomera.wake_service.enabled', return_value=True), \
             patch('pomera.wake_service.ensure_running', return_value=True) as run, \
             patch('pomera.wake_service.log_directory', return_value=Path(tmp)), \
             patch.object(st.os, 'geteuid', return_value=1000), \
             patch.object(st.subprocess, 'run') as command, \
             patch.object(st.time, 'sleep'), patch('sys.stdout', new_callable=io.StringIO):
            command.return_value = subprocess.CompletedProcess([], 1)
            with self.assertRaises(st.TraceError):
                st.setup()
            self.assertIsNone(ps.session_id(tmp))
            run.assert_not_called()
            command.return_value = subprocess.CompletedProcess([], 0)
            st.setup()
            session = ps.session_id(tmp)
            st.setup()
            self.assertEqual(session, ps.session_id(tmp))
            self.assertEqual(run.call_count, 2)

    def test_detail_upgrade_rotates_capped_session_once_and_preserves_old_results(self):
        with tempfile.TemporaryDirectory() as tmp, \
             patch('pomera.wake_service.supported', return_value=True), \
             patch('pomera.wake_service.enabled', return_value=True), \
             patch('pomera.wake_service.ensure_running', return_value=True), \
             patch('pomera.wake_service.log_directory', return_value=Path(tmp)), \
             patch.object(st.os, 'geteuid', return_value=1000), \
             patch.object(st.subprocess, 'run') as command, \
             patch.object(st.time, 'sleep'), patch('sys.stdout', new_callable=io.StringIO):
            st.write_json(Path(tmp) / ps.SESSION, SESSION)
            st.write_json(Path(tmp) / 'suspend-detail-generation.json', 3)
            command.return_value = subprocess.CompletedProcess([], 1)
            with self.assertRaises(st.TraceError):
                st.setup()
            self.assertEqual(ps.session_id(tmp), SESSION)
            command.return_value = subprocess.CompletedProcess([], 0)
            st.setup()
            new = ps.session_id(tmp)
            self.assertNotEqual(new, SESSION)
            self.assertTrue((Path(tmp) / f'power-study-{SESSION}.json').exists())
            self.assertTrue(any(SESSION in p.name for p in st.result_paths(tmp)))
            st.setup()
            self.assertEqual(ps.session_id(tmp), new)

    def test_module_and_isolated_installed_copy_can_parse_arguments(self):
        for args in (['-m', 'pomera.suspend_trace', '--help'],
                     ['-I', str(Path(st.__file__).resolve()), '--help']):
            result = subprocess.run([st.sys.executable, *args], capture_output=True, timeout=5)
            self.assertEqual(result.returncode, 0, result.stderr.decode())

    def test_detached_recorder_can_import_status_helper_without_package(self):
        with tempfile.TemporaryDirectory() as tmp:
            st.write_json(Path(tmp) / ps.SESSION, SESSION)
            code = ('import sys; from pathlib import Path; '
                    'sys.path.insert(0, sys.argv[1]); import suspend_trace as st; '
                    'st.INSTALLED=Path(sys.argv[2])/"absent-helper"; '
                    'st.HOOK=Path(sys.argv[2])/"absent-hook"; '
                    'st.report_collection_status(Path(sys.argv[2]))')
            result = subprocess.run([st.sys.executable, '-I', '-c', code,
                                     str(Path(st.__file__).parent), tmp],
                                    capture_output=True, timeout=5)
            self.assertEqual(result.returncode, 0, result.stderr.decode())
            report = st.read_json(Path(tmp) / 'suspend-trace-status.json')
            self.assertEqual(report['state'], 'not_prepared')
            self.assertEqual(report['session'], SESSION)


if __name__ == '__main__':
    unittest.main()
