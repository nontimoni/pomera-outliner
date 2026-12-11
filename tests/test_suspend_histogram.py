"""Synthetic kernel histograms; never enable tracing or suspend this host."""
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch
from pomera import suspend_trace as st


def histogram(field='irq', rows=((0,25,5),), paused=True, dropped=0):
    keys = field if field == 'start' else 'common_cpu,' + field
    body = []
    for cpu, val, count in rows:
        key = f'{field}: {val}' if field == 'start' else f'common_cpu: {cpu}, {field}: {val}'
        body.append('{ ' + key + ' } hitcount: ' + str(count))
    return ('# event histogram\n# trigger info: hist:keys=' + keys +
            (' [paused]\n' if paused else ' [active]\n') + '\n'.join(body) +
            f'\nTotals:\n    Hits: {sum(x[2] for x in rows)}\n    Entries: {len(rows)}\n    Dropped: {dropped}\n')


class HistogramTests(unittest.TestCase):
    def test_billions_of_hits_do_not_grow_rows(self):
        data = st.parse_hist(histogram(rows=((0,25,10**10),)), 'irq')
        self.assertTrue(data['valid'])
        self.assertEqual(data['hits'], 10**10)
        self.assertEqual(len(data['rows']), 1)

    def test_no_hits_is_valid_only_with_explicit_totals(self):
        self.assertTrue(st.parse_hist(histogram(rows=()), 'irq')['valid'])
        for raw in ('', histogram(rows=()).replace('Dropped: 0','Dropped: ?')):
            self.assertFalse(st.parse_hist(raw, 'irq')['valid'])

    def test_drop_format_total_mismatch_and_unknown_fields_reject_rows(self):
        raw = histogram()
        for bad in (histogram(dropped=1), raw.replace('Hits: 5', 'Hits: 6'),
                    raw.replace('Entries: 1', 'Entries: 0'), raw+'unexpected\n',
                    raw.replace('common_cpu:', 'common_pid:'), raw+raw,
                    histogram(rows=((0,25,5),(0,25,5))), histogram(rows=((99,25,5),))):
            result = st.parse_hist(bad, 'irq')
            self.assertFalse(result['valid'], bad)
            self.assertEqual(result['rows'], [])

    def test_only_kernel_callback_symbols_leave_parser(self):
        good = st.parse_hist(histogram('function', ((0,'[ffffffff12345678] tick_sched_timer',9),)), 'function')
        self.assertTrue(good['valid'])
        self.assertNotIn('ffffffff12345678', json.dumps(good))
        for label in ('0xffffffff12345678','/private/path','(null)','name with spaces'):
            result = st.parse_hist(histogram('function', ((0,label,9),)), 'function')
            self.assertFalse(result['valid'])
            self.assertNotIn(label, json.dumps(result))

    def test_read_is_bounded(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(st,'MAX_RESULT',10):
            p=Path(tmp)/'hist'; p.write_text('x'*11)
            with self.assertRaisesRegex(st.TraceError,'read_limit'):
                st.read_hist(p,'irq')

    def test_gate_counts_pause_and_phase_loss_are_independent_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); events=st.instance(root,'activity')/'events'
            for event,field in {st.BOUNDARY:'start',**st.HIST_EVENTS}.items():
                p=events/event/'hist';p.parent.mkdir(parents=True,exist_ok=True)
                p.write_text(histogram(field, ((0,0,1),(0,1,1)) if field=='start' else (), paused=field!='start'))
            summary={'machine_windows':[(10,1000)],'issues':[]}
            self.assertTrue(st.collect_histograms(root,summary)['valid'])
            target=events/'irq/irq_handler_entry/hist'
            for raw in (histogram(paused=False),histogram(dropped=1)):
                target.write_text(raw)
                self.assertFalse(st.collect_histograms(root,summary)['valid'])
            target.write_text(histogram())
            self.assertFalse(st.collect_histograms(root,dict(summary,issues=['phase_data_loss']))['valid'])
            (events/st.BOUNDARY/'hist').write_text(histogram('start',((0,1,1),)))
            self.assertFalse(st.collect_histograms(root,summary)['valid'])


class FailureDiagnostics(unittest.TestCase):
    def test_trigger_error_keeps_errno_and_fixed_control_only(self):
        target=Path('/private/instances/pomera_suspend_activity/events/power/suspend_resume/trigger')
        with patch.object(Path, 'open', side_effect=OSError(22, 'secret token', '/private/manuscript')):
            try:
                st.trigger_write(target, 'hist:keys=start')
            except OSError as error:
                info=st.failure_details(error, 'prepare')
        self.assertEqual(info['errno'],22)
        self.assertEqual(info['operation'],'trigger_hist')
        self.assertEqual(info['target'],'activity/events/power/suspend_resume/trigger')
        self.assertNotIn('private',json.dumps(info))
        self.assertNotIn('secret',json.dumps(info))
        self.assertNotIn('manuscript',json.dumps(info))

    def test_inner_operation_survives_outer_arm_context(self):
        with patch.object(Path, 'write_text', side_effect=PermissionError(13, 'secret')):
            try:
                with st.diagnostic('arm'):
                    st.trace_io(Path('/instances/pomera_suspend_phases/trace_clock'),'write_text','boot')
            except OSError as error:
                info=st.failure_details(error,'prepare')
        self.assertEqual(info['operation'],'write_text')
        self.assertEqual(info['target'],'phases/trace_clock')
        self.assertEqual(info['errno'],13)

    def test_unrecognized_path_and_missing_errno_are_not_invented(self):
        self.assertEqual(st.trace_target(Path('/private/user-document')), 'tracefs')
        self.assertEqual(st.trace_target(Path('/instances/pomera_suspend_activity/private-secret')), 'tracefs')
        self.assertIsNone(st.failure_details(OSError('secret'), 'prepare')['errno'])


class SyntheticTracefs(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.root=Path(temp.name);(self.root/'instances').mkdir()
        (self.root/'tracing_on').write_text('1')
        self.commands=[]
        mkdir=Path.mkdir
        def create(path,*args,**kwargs):
            fresh=not path.exists();mkdir(path,*args,**kwargs)
            if fresh and path.parent==self.root/'instances':
                for name,data in {'tracing_on':'0','events/enable':'0','buffer_size_kb':'0',
                                  'trace':'','trace_clock':'[local] boot global'}.items():
                    p=path/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_text(data)
                for event,field in {st.BOUNDARY:'start',**st.HIST_EVENTS}.items():
                    p=path/'events'/event;p.mkdir(parents=True,exist_ok=True)
                    (p/'format').write_text('field:int '+field+';\nfield:const char * action;')
                    (p/'enable').write_text('0');(p/'trigger').write_text('# Available triggers:\n# hist enable_hist disable_hist\n')
        self.addCleanup(patch.stopall)
        patch.object(Path,'mkdir',create).start()
        def write(path,command):
            self.commands.append((str(path),command))
            if command.startswith('!'):
                # emulate removal; boundary gates must go before target histograms
                lines=path.read_text().splitlines()
                prefix=command[1:]
                path.write_text('\n'.join(x for x in lines if not x.startswith(prefix)))
                return
            with path.open('a') as f:f.write(command+'\n')
            if command.startswith('hist:'):
                field=next(f for e,f in {st.BOUNDARY:'start',**st.HIST_EVENTS}.items() if str(path.parent).endswith(e))
                (path.parent/'hist').write_text(histogram(field,(),paused=':pause' in command))
        patch.object(st,'trigger_write',side_effect=write).start()
        rmdir=Path.rmdir
        def remove(path):
            if path.parent==self.root/'instances':
                for trig in path.glob('events/*/*/trigger'):
                    self.assertFalse([x for x in trig.read_text().splitlines() if x and not x.startswith('#')])
                shutil.rmtree(path)
            else:rmdir(path)
        patch.object(Path,'rmdir',remove).start()

    def test_preflight_validates_without_recording_or_sleep_attempt(self):
        data=self.root/'data';data.mkdir()
        with patch.object(st,'DATA',data), patch.object(st,'TRACE_ROOTS',(self.root,)):
            original=Path.write_text
            def write(path, text, *args, **kwargs):
                if path.name=='tracing_on':
                    self.assertNotEqual(text,'1')
                return original(path,text,*args,**kwargs)
            with patch.object(Path,'write_text',write):
                report=st.preflight(__import__('os').getuid())
            self.assertEqual(report['status'],'ready')
            self.assertEqual(st.read_preflight(), report)
            self.assertFalse((data/'state.json').exists())
            self.assertFalse(list(data.glob('*t[0-2].json')))
        self.assertFalse(list((self.root/'instances').iterdir()))
        self.assertEqual((self.root/'tracing_on').read_text(),'1')

    def test_missing_hist_support_is_explicit_and_no_trigger_is_written(self):
        original=Path.read_text
        def read(path,*args,**kwargs):
            if path.name=='trigger' and path.parent.name=='suspend_resume':
                return '# Available triggers:\n# traceon traceoff\n'
            return original(path,*args,**kwargs)
        data=self.root/'data';data.mkdir()
        with patch.object(st,'DATA',data), patch.object(st,'TRACE_ROOTS',(self.root,)), \
             patch.object(Path,'read_text',read):
            report=st.preflight(__import__('os').getuid())
        self.assertEqual(report['reason'],'histogram_commands_unavailable')
        self.assertEqual(report['failure']['commands'],dict(hist=False,enable_hist=False,disable_hist=False))
        self.assertIsNone(report['failure']['errno'])
        self.assertEqual(self.commands,[])
        self.assertFalse(list((self.root/'instances').iterdir()))

    def test_supported_commands_but_rejected_configuration_keeps_errno(self):
        original=st.trigger_write
        def fail(path,command):
            if command.startswith('hist:'):
                with st.diagnostic('trigger_hist',st.trace_target(path)):
                    raise OSError(22,'private text')
            return original(path,command)
        data=self.root/'data';data.mkdir()
        with patch.object(st,'DATA',data), patch.object(st,'TRACE_ROOTS',(self.root,)), \
             patch.object(st,'trigger_write',side_effect=fail):
            report=st.preflight(__import__('os').getuid())
        self.assertEqual(report['failure']['errno'],22)
        self.assertEqual(report['status'],'unavailable')
        self.assertNotIn('private text',json.dumps(report))
        self.assertFalse(list((self.root/'instances').iterdir()))

    def test_arm_disables_raw_stream_and_cleanup_removes_triggers(self):
        caps=st.arm(self.root)
        self.assertEqual(caps['mode'],'histogram')
        self.assertEqual(set(caps['enabled']),{st.BOUNDARY,*st.HIST_EVENTS})
        for event in st.HIST_EVENTS:
            path=st.instance(self.root,'activity')/'events'/event
            self.assertEqual((path/'enable').read_text(),'0')
        commands=[c for _,c in self.commands]
        self.assertEqual(len([c for c in commands if c.startswith('enable_hist:')]),4)
        self.assertTrue(all('machine_suspend' in c and 'start == 1' in c for c in commands if c.startswith('enable_hist:')))
        self.assertFalse(st.cleanup(self.root))
        self.assertEqual((self.root/'tracing_on').read_text(),'1')
        self.assertFalse(list((self.root/'instances').iterdir()))

    def test_partial_failure_cleans_existing_triggers(self):
        original=st.require_fields
        def fail(path,fields):
            if path.name=='hrtimer_expire_entry':raise st.TraceError('histogram_field_unavailable')
            return original(path,fields)
        with patch.object(st,'require_fields',side_effect=fail):
            with self.assertRaises(st.TraceError):st.arm(self.root)
        self.assertFalse(st.cleanup(self.root))
        self.assertFalse(list((self.root/'instances').iterdir()))

    def test_post_publishes_aggregate_without_idle_time_or_raw_names(self):
        from test_suspend_trace import phases, QUALITY
        st.arm(self.root)
        events=st.instance(self.root,'activity')/'events'
        (events/st.BOUNDARY/'hist').write_text(histogram('start',((0,0,1),(0,1,1)),False))
        for event,field in st.HIST_EVENTS.items():
            val='tick_sched_timer' if field=='function' else 25 if field=='irq' else 1
            (events/event/'hist').write_text(histogram(field,((0,val,50),)))
        data=self.root/'data';data.mkdir()
        pending={'uid':__import__('os').getuid(),'session':'20300101-010203-aabbccddeeff','index':0,
                 'before':{'boot_id':'boot','boottime':0},
                 'capabilities':{'mode':'histogram','clock':'boot','missing':[]}}
        with patch.object(st,'DATA',data),patch.object(st,'TRACE_ROOTS',(self.root,)),\
             patch.object(st,'endpoint',return_value={'boot_id':'boot','boottime':1100}),\
             patch.object(st,'read_trace',return_value=(phases(),QUALITY)):
            st.write_json(data/'pending.json',pending)
            st.post()
            result=st.read_json(st.result_file(pending))
        self.assertTrue(result['summary']['aggregation']['valid'])
        self.assertEqual(result['detail_protocol'],2)
        self.assertEqual(result['summary']['paired_nonidle']['reason'],'not_measured')
        self.assertFalse(result['cleanup_errors'])
        self.assertFalse(list((self.root/'instances').iterdir()))

if __name__=='__main__':unittest.main()
