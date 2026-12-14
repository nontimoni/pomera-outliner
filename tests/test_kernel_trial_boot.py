"""No hardware, sudo, kexec, systemd or real network operations in these tests."""
import io
import json
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from pomera import kernel_trial as t, kernel_trial_load as l, power_study, suspend_trace as trace

SESSION = '20300101-010203-aabbccddeeff'
TRIAL = '20300101-090801-aabbccddeefe'
OLD = '01020304-1111-2222-3333-000000000000'
NEW = '01020304-1111-2222-3333-000000000001'
ROOT = '/dev/mmcblk1p2'
ARGS = b'console=tty1 root=/dev/mmcblk1p2 rootwait quiet resume=/dev/mmcblk1p3'
OK = SimpleNamespace(returncode=0)
BAD = SimpleNamespace(returncode=1)


class TrialTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.logs = self.base/'logs'
        self.logs.mkdir()
        self.p(t.wake_service, 'log_directory', return_value=self.logs)
        self.p(t.wake_service, 'enabled', return_value=True)
        self.p(t.ready, 'boot_id', return_value=NEW)
        self.p(t.sharing, 'enqueue', return_value=True)
        trace.write_json(self.logs/power_study.SESSION, SESSION)

    def p(self, obj, name, *args, **kwargs):
        ctx = patch.object(obj, name, *args, **kwargs)
        self.addCleanup(ctx.stop)
        return ctx.start()

    def test_pinned_payload_and_bootstrap(self):
        code = Path(t.__file__).parent
        source = (code/'live_fdt.py').read_bytes() + (code/'kernel_trial_load.py').read_bytes()
        self.assertEqual(l.sha(source), t.SOURCE_SHA)
        self.assertEqual(l.sha((code/'suspend_trace.py').read_bytes()), l.HELPER)
        self.assertIn('66333ce340b920f407bbfc9664468908a1a969419befb0b4d3b72d5d96043263', l.PREVIOUS)
        self.assertEqual(l.RELEASE, trace.TRIAL_RELEASE)
        self.assertEqual((l.TOOL, l.TOOL_SIZE), (t.setup.TOOL_SHA, t.setup.TOOL_SIZE))
        compile(source, '<test>', 'exec')
        self.assertLess(len(source), 65536)
        self.assertEqual(len(t.PARTS), (l.SIZE+t.PART_SIZE-1)//t.PART_SIZE)
        # Prove that an altered source stops before interpreting any input.
        args = t.BOOTSTRAP.format(length=len(source), digest=t.SOURCE_SHA)
        result = subprocess.run(['/usr/bin/python3', '-I', '-S', '-c', args, TRIAL],
                                input=b'raise SystemExit(0)\n')
        self.assertEqual(result.returncode, 2)

    def test_consumed_once(self):
        token = t.authorize(self.logs)
        self.assertEqual(t.consume(self.logs, token), NEW)
        with self.assertRaises(FileNotFoundError):
            t.consume(self.logs, token)

    def test_revoked_request_and_newer_request(self):
        first = t.authorize(self.logs)
        second = t.authorize(self.logs)
        t.revoke(self.logs, first)
        self.assertEqual(t.sharing.read_json(self.logs/'trial-request.json')['trial'], second)
        t.revoke(self.logs, second)
        with self.assertRaises(FileNotFoundError):
            t.consume(self.logs, second)

    def test_stale_terminal_cannot_replay(self):
        token = t.authorize(self.logs)
        with patch.object(t.ready, 'boot_id', return_value=OLD), self.assertRaises(l.Stop):
            t.consume(self.logs, token)
        with patch.object(t.time, 'monotonic', return_value=1e12), self.assertRaises(l.Stop):
            t.consume(self.logs, token)

    def test_current_args_keep_sd_remove_resume_once(self):
        cmd = l.arguments(ARGS, ROOT, TRIAL)
        self.assertIn('root=/dev/mmcblk1p2 rootwait quiet', cmd)
        self.assertNotIn('resume=', cmd)
        self.assertIn('nohibernate', cmd)
        self.assertIn('systemd.wants='+l.SERVICE, cmd)
        self.assertIn('pomera.trial='+TRIAL, cmd)

    def test_wrong_root_or_unexpected_boot_arguments_stop(self):
        for extra in (b' root=/dev/mmcblk0p2', b' init=/bin/sh', b' initrd=x', b' -- x',
                      b' pomera.trial=other', b' systemd.wants=unexpected', b' '*3+b'a'*1024):
            with self.subTest(suffix=extra[:24]), self.assertRaises(l.Stop):
                l.arguments(ARGS+extra, ROOT, TRIAL)
        with self.assertRaises(l.Stop):
            l.arguments(ARGS, '/dev/mmcblk0p2', TRIAL)

    def test_sd_must_match_live_mount(self):
        sys, proc = self.base/'sys', self.base/'proc'
        node = sys/'devices/mmcblk1/mmcblk1p2'
        node.mkdir(parents=True)
        (node/'partition').write_text('2')
        (node.parent/'device').mkdir()
        kind = node.parent/'device/type'
        kind.write_text('SD')
        (sys/'dev/block').mkdir(parents=True)
        (sys/'dev/block/179:10').symlink_to(node)
        (proc/'self').mkdir(parents=True)
        (proc/'self/mountinfo').write_text('25 1 179:10 / / rw - ext4 /dev/root rw\n')
        with patch.object(l, 'SYS', sys), patch.object(l, 'PROC', proc):
            self.assertEqual(l.root_name(), ROOT)
            kind.write_text('MMC')
            with self.assertRaises(l.Stop):
                l.root_name()

    def test_power_and_memory_guards(self):
        b = self.base/'class/power_supply/BATTERY'
        b.mkdir(parents=True)
        self.p(l, 'SYS', self.base)
        self.p(l, 'PROC', self.base)
        for percentage, charge, avail, ok in [(29, 1200000, 180000, False), (100, 300000, 180000, False),
                                             (70, 2200000, 40000, False), (50, 2100000, 145000, True)]:
            (b/'present').write_text('1')
            (b/'capacity').write_text(str(percentage))
            (b/'charge_now').write_text(str(charge))
            (self.base/'meminfo').write_text(f'MemAvailable: {avail} kB\n')
            if ok:
                l.supplies()
            else:
                with self.assertRaises(l.Stop):
                    l.supplies()

    def handoff(self, states, answers, fails=None, disabled='0'):
        self.p(l, 'loaded', side_effect=states)
        self.p(l, 'path_text', return_value=disabled)
        calls = self.p(l, 'call', side_effect=answers)
        image, tree = self.base/'image', self.base/'tree'
        image.touch()
        tree.touch()
        if fails:
            with self.assertRaisesRegex(l.Stop, fails):
                l.handoff('test-tool', image, tree, 'fake')
        else:
            l.handoff('test-tool', image, tree, 'fake')
            self.assertFalse(image.exists() or tree.exists())
        return [x.args[0] for x in calls.call_args_list]

    def test_ordinary_shutdown_no_direct_jump(self):
        calls = self.handoff(['0', '1'], [OK, OK])
        self.assertEqual(calls[0][1:4], ['-c', '-l', '--type=zImage'])
        self.assertIn('--dtb='+str(self.base/'tree'), calls[0])
        self.assertIn('--append=fake', calls[0])
        self.assertEqual(calls[1], [l.CTL, '--no-block', '--job-mode=replace-irreversibly',
                                   'start', 'kexec.target'])

    def test_no_touch_when_loaded_or_unknown(self):
        for state, blocked in [('1','0'), ('','0'), ('0','1')]:
            self.assertEqual(self.handoff([state], [], 'occupied', blocked), [])

    def test_failed_load_no_shutdown_no_unload(self):
        self.assertEqual(len(self.handoff(['0'], [BAD], 'load')), 1)

    def test_declined_systemd_job_unloads_only_our_stage(self):
        calls = self.handoff(['0','1','1','0'], [OK,BAD,OK], 'shutdown')
        self.assertEqual(calls[-1], ['test-tool','-c','-u'])

    def test_declined_job_with_unclear_cleanup(self):
        self.handoff(['0','1','1'], [OK,BAD,BAD], 'unload')

    def test_reject_tampering_before_extraction(self):
        for i, data in enumerate((b'abc', b'')):
            with self.assertRaises(l.Stop):
                l.receive(io.BytesIO(data), self.base/str(i), 3, l.sha(b'abd'))

    def test_archive_link_and_parent_path_rejected(self):
        for i, (name, mode) in enumerate((('../x', tarfile.REGTYPE), ('modules/../x', tarfile.REGTYPE),
                                         ('modules/alias', tarfile.SYMTYPE))):
            data = self.base/str(i)
            with tarfile.open(data, 'w:gz') as f:
                fi = tarfile.TarInfo(name)
                fi.type = mode
                fi.size = 1
                f.addfile(fi, io.BytesIO(b'x'))
            with self.assertRaises(l.Stop):
                l.extract(data, self.base)
            self.assertFalse((self.base/'x').exists())

    def test_module_reuse_only_with_exact_bytes(self):
        self.p(l, 'trusted')
        source, target = self.base/'modules', self.base/l.RELEASE
        source.mkdir()
        (source/'test.ko').write_bytes(b'abc')
        manifest = {'test.ko':l.sha(b'abc')}
        l.install_modules(self.base, target, manifest)
        l.install_modules(self.base, target, manifest)
        (target/'test.ko').write_bytes(b'other')
        with self.assertRaises(l.Stop):
            l.install_modules(self.base, target, manifest)
        self.assertEqual((target/'test.ko').read_bytes(), b'other')

    def test_same_name_unit_is_not_overwritten(self):
        target = self.base/l.SERVICE
        target.write_bytes(b'existing')
        self.p(l, 'trusted')
        with self.assertRaises(l.Stop):
            l.same_or_absent(target, l.UNIT_CONTENT)
        self.assertEqual(target.read_bytes(), b'existing')

    def test_managed_helper_backed_up_before_upgrade(self):
        self.p(l, 'TRACE', self.base/'trace')
        self.p(l, 'UNIT', self.base/l.SERVICE)
        self.p(l, 'DATA', self.base)
        self.p(l, 'PREVIOUS', {l.sha(b'old')})
        self.p(l, 'HELPER', l.sha(b'new'))
        self.p(l, 'trusted')
        l.TRACE.write_bytes(b'old')
        l.install_check(b'new')
        l.install_check(b'new')
        self.assertEqual(l.TRACE.read_bytes(), b'new')
        self.assertEqual(next(self.base.glob('before-diag1*')).read_bytes(), b'old')
        l.TRACE.write_bytes(b'foreign')
        with self.assertRaises(l.Stop):
            l.install_check(b'new')

    def test_offline_cache_verified_without_network(self):
        (self.base/'diag1.part0').write_bytes(b'data')
        self.p(t,'PARTS',[l.sha(b'data')])
        self.p(l,'SIZE',4)
        opener = MagicMock()
        self.assertEqual(t.fetch_part(0,self.base,opener), b'data')
        opener.open.assert_not_called()

    def test_incorrect_download_never_cached(self):
        self.p(t,'PARTS',[l.sha(b'data')])
        self.p(l,'SIZE',4)
        opener = MagicMock()
        response = opener.open.return_value.__enter__.return_value
        response.status, response.geturl.return_value = 200, t.BASE+'diag1.part0'
        response.read.return_value = b'evil'
        with self.assertRaises(l.Stop):
            t.fetch_part(0,self.base,opener)
        self.assertFalse((self.base/'diag1.part0').exists())

    def test_normal_session_restored_without_rewriting(self):
        self.assertEqual(trace.current_session(self.logs), SESSION)
        with patch.object(trace, 'trial_session', return_value=TRIAL):
            self.assertEqual(trace.current_session(self.logs), TRIAL)
            self.assertEqual(power_study.session_id(self.logs), TRIAL)
        self.assertEqual(power_study.session_id(self.logs), SESSION)
        power_study.set_active(self.logs,False)
        with patch.object(trace, 'trial_session', return_value=TRIAL):
            self.assertIsNone(trace.current_session(self.logs))

    def test_boot_marker_requires_trial_release_and_one_id(self):
        with patch.object(os, 'uname', return_value=SimpleNamespace(release=l.RELEASE)):
            with patch.object(Path, 'read_text', return_value=l.arguments(ARGS, ROOT, TRIAL)):
                self.assertEqual(trace.trial_session(),TRIAL)
            with patch.object(Path, 'read_text', return_value='pomera.trial=unknown'):
                with self.assertRaises(trace.TraceError):
                    trace.trial_session()

    def test_missing_trial_preflight_never_arms(self):
        self.p(trace, 'trial_session', return_value=TRIAL)
        self.p(trace, 'DATA', self.base)
        orig = self.base/'preflight.json'
        orig.write_text('{}')
        armed = self.p(trace, 'arm')
        trace.pre(101)
        armed.assert_not_called()
        self.assertEqual(orig.read_text(), '{}')

    def test_missing_check_is_not_reported_as_waiting_for_resume(self):
        self.p(trace, 'trial_session', return_value=TRIAL)
        self.p(trace, 'read_preflight', return_value=None)
        trace.report_collection_status(self.logs)
        self.assertIn('集計を開始していません', trace.collection_status_text(self.logs))
        report, = self.logs.glob('incident*')
        self.assertTrue(t.sharing.NAME.fullmatch(report.name))

    def test_trial_status_requires_same_boot(self):
        self.p(trace, 'trial_session', return_value=TRIAL)
        self.p(trace, 'DATA', self.base)
        self.p(trace, 'value', return_value=NEW)
        check = dict(session=TRIAL, protocol=1, generation=4, kernel=os.uname().release,
                     boot_id=NEW, status='ready')
        trace.write_json(trace.preflight_path(), check)
        self.assertIsNone(trace.read_preflight())  # Same boot, old gate configuration.
        trace.write_json(trace.preflight_path(), dict(check, gate_protocol=2, boot_id=OLD))
        self.assertIsNone(trace.read_preflight())
        trace.write_json(trace.preflight_path(), dict(check, gate_protocol=2))
        self.assertEqual(trace.read_preflight()['status'], 'ready')

    def test_trial_recheck_keeps_normal_and_trial_data_and_reports_current_check(self):
        self.p(trace, 'DATA', self.base)
        self.p(trace, 'trial_session', return_value=TRIAL)
        self.p(trace, 'value', return_value=NEW)
        self.p(t.wake_service, 'supported', return_value=True)
        self.p(t.wake_service, 'ensure_running', return_value=True)
        self.p(trace.os, 'geteuid', return_value=1000)
        self.p(trace.time, 'sleep')
        self.p(trace.subprocess, 'run', return_value=OK)
        self.p(trace, 'INSTALLED', Path(trace.__file__))
        self.p(trace, 'HOOK', Path(trace.sys.executable).resolve())
        marker = self.logs/'suspend-detail-generation.json'
        normal = self.base/'preflight.json'
        trace.write_json(marker, 3)
        trace.write_json(normal, {'status':'unavailable'})
        trace.write_json(self.base/'state.json', {'session':TRIAL, 'next':1})
        trace.write_json(trace.preflight_path(), dict(session=TRIAL,protocol=1,generation=4,
                         kernel=os.uname().release,boot_id=NEW,status='ready',gate_protocol=2))
        with patch('sys.stdout',new_callable=io.StringIO):
            trace.setup()
            trace.setup()
        self.assertEqual(trace.read_json(marker),3)
        self.assertEqual(trace.read_json(normal),{'status':'unavailable'})
        self.assertEqual(trace.read_json(self.logs/power_study.SESSION),SESSION)
        self.assertEqual(trace.read_json(self.base/'state.json'),{'session':TRIAL,'next':1})
        report, = self.logs.glob('incident-*d*waiting_for_resume.jsonl')
        self.assertTrue(t.sharing.NAME.fullmatch(report.name))
        marker, status = map(json.loads, report.read_text().splitlines())
        self.assertEqual(marker['source'],'automatic_suspend_trace_status')
        self.assertEqual(status['app_version'],t.__version__)
        self.assertEqual(status['session'],TRIAL)
        self.assertEqual(status['preflight']['gate_protocol'],2)

    def test_relaunch_on_current_boot_does_not_claim_new_boot(self):
        trace.write_json(self.logs/t.PENDING, dict(boot=NEW,trial=TRIAL))
        t.observe_boot(self.logs)
        self.assertFalse(list(self.logs.glob('incident*')))

    def test_trial_is_reported_once_and_return_recorded_independently(self):
        trace.write_json(self.logs/t.PENDING, dict(boot=OLD,trial=TRIAL))
        with patch.object(os,'uname',return_value=SimpleNamespace(release=l.RELEASE)), \
                patch.object(trace,'trial_session',return_value=TRIAL), \
                patch.object(t,'state',return_value={'wifi_interface':False, 'histogram_check':None}):
            t.observe_boot(self.logs)
            t.observe_boot(self.logs)
        with patch.object(os,'uname',return_value=SimpleNamespace(release=l.NORMAL)):
            t.observe_boot(self.logs)
        records=sorted(self.logs.glob('incident*'))
        self.assertEqual(len(records),2)
        header, body = map(json.loads,records[-1].read_text().splitlines())
        self.assertEqual(header['source'],'automatic_kernel_trial_boot')
        self.assertEqual(body['status'],'observed')
        self.assertEqual(body['session'],TRIAL)
        self.assertNotIn('cmdline',body)
        self.assertIsNone(body['histogram_check'])
        self.assertFalse((self.logs/t.PENDING).exists())

    def test_return_only_is_not_proof_of_trial(self):
        trace.write_json(self.logs/t.PENDING, dict(boot=OLD,trial=TRIAL))
        with patch.object(os,'uname',return_value=SimpleNamespace(release=l.NORMAL)):
            t.observe_boot(self.logs)
        path, = self.logs.glob('incident*')
        self.assertEqual(json.loads(path.read_text().splitlines()[-1])['status'],'normal')
        self.assertIn(trace.DATA/f'{TRIAL}t0.json', trace.result_paths(self.logs))
        self.assertFalse((self.logs/f'power-study-{TRIAL}.json').exists())

    def test_backup_is_outside_diagnostics(self):
        from pomera.model import Outline
        self.p(t, 'BACKUPS', self.base/'private')
        tab = SimpleNamespace(outline=Outline())
        folder = t.backup([tab, tab])
        self.assertEqual(len(list(folder.glob('*.json'))),2)
        self.assertEqual((folder/'001.json').stat().st_mode & 0o777,0o600)
        self.assertFalse(list(self.logs.glob('*.jsonl')))
