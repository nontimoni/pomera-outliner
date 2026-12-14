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
            for event,field in {st.BOUNDARY:'start',st.RELAY:'start',**st.HIST_EVENTS}.items():
                p=events/event/'hist';p.parent.mkdir(parents=True,exist_ok=True)
                p.write_text(histogram(field, ((0,0,1),(0,1,1)) if field=='start' else (), paused=field!='start'))
            summary={'machine_windows':[(10,1000)],'issues':[]}
            self.assertTrue(st.collect_histograms(root,summary)['valid'])
            relay = events/st.RELAY/'hist'
            for invalid in (histogram('start',((0,1,1),),False),
                            histogram('start',((0,0,1),(0,1,1)),False,1),
                            histogram('start',((0,0,1),(0,1,1)),True)):
                relay.write_text(invalid)
                result = st.collect_histograms(root,summary)
                self.assertFalse(result['valid'])
                self.assertIn('histogram_relay_mismatch',result['issues'])
            relay.write_text((events/st.BOUNDARY/'hist').read_text())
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
        patch.object(st,'RELAY_OWNER',self.root/'owner.json').start()
        def relay(root,command):
            self.assertEqual(root,self.root)
            event = root/'events'/st.RELAY
            if command == '!' + st.RELAY_NAME:
                self.assertFalse((st.instance(root,'activity')).exists())
                shutil.rmtree(event)
                return
            self.assertEqual(command, st.RELAY_NAME + ' bool start')
            for base in (root, *list((root/'instances').iterdir())):
                p=base/'events'/st.RELAY
                p.mkdir(parents=True)
                (p/'format').write_text('ID: 321\nfield:bool start;\n')
                (p/'trigger').write_text('# Available triggers:\n# hist enable_hist disable_hist\n')
        self.real_command=st.relay_command
        patch.object(st,'relay_command',side_effect=relay).start()
        def write(path,command):
            self.commands.append((str(path),command))
            if command.startswith(('enable_hist:', 'disable_hist:')):
                # Linux event_enable_register_trigger ignores the action and filter.
                key=command.split()[0].split(':')[1:3]
                if any(line.startswith(('enable_hist:', 'disable_hist:')) and
                       line.split(':')[1:3]==key for line in st.trigger_lines(path)):
                    raise FileExistsError(17,'duplicate target')
                command=command.replace(' if ',':unlimited if ')
            self.assertFalse(command.startswith('!'), 'unregister via the private trigger file')
            listing=command.replace(':pause',' [paused]')
            with path.open('a') as f:f.write(listing+'\n')
            if command.startswith('hist:'):
                field=next(f for e,f in {st.BOUNDARY:'start',st.RELAY:'start',**st.HIST_EVENTS}.items() if str(path.parent).endswith(e))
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
        self.assertEqual(caps['gate_protocol'],2)
        self.assertEqual(len([c for c in commands if c.startswith('disable_hist:')]),4)
        self.assertIn('hist:keys=start:size=128:onmatch(power.suspend_resume).trace('+
                      st.RELAY_NAME+',start) if action == "machine_suspend"', commands)
        for path,command in self.commands:
            if command.startswith('disable_hist:'):
                self.assertTrue(path.endswith(st.RELAY+'/trigger'))
                self.assertTrue(command.endswith(' if start == 0'))
        with self.assertRaises(FileExistsError):
            st.trigger_write(st.instance(self.root,'activity')/'events'/st.BOUNDARY/'trigger',
                             'disable_hist:irq:irq_handler_entry if start == 0')
        self.assertFalse(st.cleanup(self.root))
        self.assertFalse(st.RELAY_OWNER.exists())
        self.assertFalse((self.root/'events'/st.RELAY).exists())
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

    def test_failure_keeps_sanitized_state_then_another_preflight_can_run(self):
        original = st.trigger_write
        def reject(path,command):
            if command.startswith('disable_hist:'):
                with st.diagnostic('trigger_disable_hist', st.trace_target(path)):
                    raise FileExistsError(17, 'do not upload this')
            return original(path,command)
        data=self.root/'data'
        data.mkdir()
        with patch.object(st,'DATA',data), patch.object(st,'TRACE_ROOTS',(self.root,)):
            with patch.object(st,'trigger_write',side_effect=reject):
                report=st.preflight(__import__('os').getuid())
            failure=report['failure']
            self.assertEqual(failure['errno'],17)
            self.assertEqual(failure['target'],'activity/events/'+st.RELAY+'/trigger')
            self.assertEqual(failure['trigger_state'][st.BOUNDARY]['enable_hist'],1)
            self.assertEqual(failure['trigger_state'][st.RELAY]['disable_hist'],0)
            self.assertEqual(failure['trigger_state']['irq/irq_handler_entry']['paused'],1)
            self.assertNotIn('do not upload',json.dumps(report))
            self.assertNotIn('machine_suspend',json.dumps(report))
            self.assertFalse(report['cleanup_errors'])
            self.assertFalse(st.RELAY_OWNER.exists())
            self.assertEqual(st.preflight(__import__('os').getuid())['status'],'ready')
            self.assertFalse((data/'state.json').exists())

    def test_global_event_name_collision_does_not_touch_existing_event(self):
        target=self.root/'events'/st.RELAY
        target.mkdir(parents=True)
        (target/'format').write_text('ID: 91\nfield:bool start;\n')
        with self.assertRaisesRegex(st.TraceError,'relay_name_in_use'):
            st.arm(self.root)
        self.assertFalse(st.cleanup(self.root))
        st.relay_command.assert_not_called()
        self.assertTrue(target.is_dir())

    def test_changed_event_id_or_failed_deletion_is_not_silently_accepted(self):
        st.arm(self.root)
        fmt=self.root/'events'/st.RELAY/'format'
        original=fmt.read_text()
        fmt.write_text(original.replace('321','999'))
        self.assertEqual(st.cleanup(self.root),['relay_cleanup_failed'])
        self.assertTrue(st.RELAY_OWNER.exists())
        self.assertTrue(fmt.exists())
        fmt.write_text(original)
        with patch.object(st,'relay_command',side_effect=OSError(16,'busy')):
            self.assertEqual(st.cleanup(self.root),['relay_cleanup_failed'])
        self.assertFalse(st.cleanup(self.root))
        self.assertFalse(fmt.exists())

    def test_synthetic_control_never_truncates_and_trigger_cleanup_is_scoped(self):
        control=self.root/'synthetic_events'
        control.write_text('other bool x\n')
        self.real_command(self.root, st.RELAY_NAME+' bool start')
        self.assertEqual(control.read_text(),'other bool x\n'+st.RELAY_NAME+' bool start\n')
        with self.assertRaises(st.TraceError):
            st.clear_triggers(control)
        self.assertTrue(control.read_text().startswith('other bool x'))

    def test_missing_gate_in_readback_fails_before_recording(self):
        original=st.trigger_write
        def discard(path,command):
            if not command.startswith('disable_hist:irq:'):
                original(path,command)
        with patch.object(st,'trigger_write',side_effect=discard):
            with self.assertRaisesRegex(st.TraceError,'histogram_gate_unavailable'):
                st.arm(self.root)
        for kind in st.EVENTS:
            self.assertEqual((st.instance(self.root,kind)/'tracing_on').read_text(),'0')
        self.assertFalse(st.cleanup(self.root))

    def test_post_publishes_aggregate_without_idle_time_or_raw_names(self):
        from test_suspend_trace import phases, QUALITY
        st.arm(self.root)
        events=st.instance(self.root,'activity')/'events'
        (events/st.BOUNDARY/'hist').write_text(histogram('start',((0,0,1),(0,1,1)),False))
        (events/st.RELAY/'hist').write_text((events/st.BOUNDARY/'hist').read_text())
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
