#!/usr/bin/python3 -I
"""Bounded DM200 suspend tracing. The installed copy uses only the stdlib.

Root owns the system-sleep hook and the trace instances. The desktop recorder
imports the numeric summaries after resume using its existing private outbox.
"""
import argparse
from bisect import bisect_right
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import json
import math
import os
from pathlib import Path
import pwd
import re
import signal
import stat
import subprocess
import sys
import tempfile
import time


SIGNATURE = b'#!/usr/bin/python3 -I\n"""Bounded DM200 suspend tracing.'
INSTALLED = Path('/usr/local/lib/pomera-outliner/suspend_trace.py')
HOOK = Path('/usr/lib/systemd/system-sleep/pomera-suspend-trace')
DATA = Path('/var/lib/pomera-suspend-trace')
MODEL = Path('/sys/firmware/devicetree/base/model')
POWER = Path('/sys/class/power_supply')
RFKILL = Path('/sys/class/rfkill')
IRQ_ROOT = Path('/sys/kernel/irq')
TRACE_ROOTS = (Path('/sys/kernel/tracing'), Path('/sys/kernel/debug/tracing'))
SESSION = re.compile(r'[0-9]{8}-[0-9]{6}-[0-9a-f]{12}\Z')
RESULT = re.compile(r'([0-9]{8}-[0-9]{6}-[0-9a-f]{12})t([0-2])\.json\Z')
LIMIT = 3
MAX_RESULT = 256 * 1024
MAX_TRACE = 4 * 1024 * 1024
AGGREGATION_PROTOCOL = 1
DIAGNOSTIC_PROTOCOL = 1
SETUP_GENERATION = 4
PREFLIGHT_PROTOCOL = 1
GATE_PROTOCOL = 2
TRIAL_RELEASE = '6.18.63-pomera-diag1'
HIST_SIZE = 512
HIST_EVENTS = {
    'irq/irq_handler_entry': 'irq',
    'power/cpu_idle': 'state',
    'timer/timer_expire_entry': 'function',
    'timer/hrtimer_expire_entry': 'function',
}
BOUNDARY = 'power/suspend_resume'
RELAY_NAME = 'pomera_dm200_edge_v1'
RELAY = 'synthetic/' + RELAY_NAME
RELAY_OWNER = Path('/run/pomera-dm200-edge-v1.json')
EVENTS = {'phases': ('power/suspend_resume',),
          'activity': ('power/cpu_idle', 'irq/irq_handler_entry', 'irq/irq_handler_exit')}
PHASES = {'suspend_enter', 'suspend_exit', 'suspend_prepare', 'suspend', 'resume',
          'machine_suspend', 'timekeeping_freeze', 'dpm_prepare', 'dpm_suspend',
          'dpm_suspend_late', 'dpm_suspend_noirq', 'dpm_resume_noirq',
          'dpm_resume_early', 'dpm_resume', 'dpm_complete', 'freeze_processes',
          'thaw_processes', 'syscore_suspend', 'syscore_resume', 'CPU_OFF', 'CPU_ON'}
LINE = re.compile(r'\[(\d+)\]\s+\S+\s+(\d+\.\d+):\s+'
                  r'(suspend_resume|cpu_idle|irq_handler_entry|irq_handler_exit):\s+(.*)')
PHASE = re.compile(r'(\w+)\[(-?\d+)\]\s+(begin|end)\Z')


class TraceError(Exception):
    pass


@contextmanager
def diagnostic(operation, target='helper'):
    """Attach only code-owned labels, never exception messages or filenames."""
    try:
        yield
    except (OSError, TraceError, subprocess.SubprocessError) as error:
        if not hasattr(error, 'trace_diagnostic'):
            error.trace_diagnostic = {'operation': operation, 'target': target}
        raise


def trace_target(path):
    # Only fixed controls in our private instances may leave this process.
    parts = Path(path).parts
    for kind in EVENTS:
        name = 'pomera_suspend_' + kind
        if name not in parts:
            continue
        tail = '/'.join(parts[parts.index(name) + 1:])
        controls = {'', 'tracing_on', 'events/enable', 'current_tracer',
                    'buffer_size_kb', 'trace_clock', 'trace'}
        controls.update('options/' + x for x in
                        ('context-info', 'irq-info', 'latency-format', 'overwrite', 'record-cmd'))
        controls.update('events/' + event + '/' + control
                        for event in (BOUNDARY, RELAY, *HIST_EVENTS)
                        for control in ('format', 'enable', 'trigger', 'hist'))
        if tail in controls:
            return kind + ('/' + tail if tail else '')
    return 'tracefs'


def trace_io(path, operation, *args):
    with diagnostic(operation, trace_target(path)):
        return getattr(path, operation)(*args)


def failure_details(error, stage):
    info = {'protocol': DIAGNOSTIC_PROTOCOL, 'stage': stage,
            'operation': 'unknown', 'target': 'helper',
            'errno': error.errno if isinstance(error, OSError) else None}
    info.update(getattr(error, 'trace_diagnostic', {}))
    return info


def read_json(path, limit=MAX_RESULT):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise TraceError('invalid_file')
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise TraceError('file_too_large')
    return json.loads(raw)


def atomic(path, data, mode=0o600, uid=None):
    fd, temporary = tempfile.mkstemp(prefix='.trace-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            os.fchmod(stream.fileno(), mode)
            if uid is not None:
                os.fchown(stream.fileno(), uid, -1)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def write_json(path, value, uid=None):
    raw = json.dumps(value, allow_nan=False).encode() + b'\n'
    if len(raw) > MAX_RESULT:
        raise TraceError('result_too_large')
    atomic(path, raw, uid=uid)


def value(path):
    try:
        return path.read_text()[:1024].strip()
    except OSError as error:
        return {'errno': error.errno}


def endpoint():
    point = {'utc': datetime.now(timezone.utc).isoformat(timespec='milliseconds'),
            'boottime': time.clock_gettime(time.CLOCK_BOOTTIME),
            'monotonic': time.monotonic(),
            'boot_id': value(Path('/proc/sys/kernel/random/boot_id')),
            'success': value(Path('/sys/power/suspend_stats/success')),
            'mem_sleep': value(Path('/sys/power/mem_sleep')),
            'wakeup_irq': value(Path('/sys/power/pm_wakeup_irq'))}
    point['power_supply'] = {
        name: {field: value(POWER / name / field) for field in fields}
        for name, fields in {
            'BATTERY': ('charge_now', 'status', 'present', 'voltage_now'),
            'AC': ('online',), 'USB': ('online',)}.items()}
    point['wlan_blocks'] = [
        {'soft': value(path / 'soft'), 'hard': value(path / 'hard')}
        for path in sorted(RFKILL.glob('rfkill*'))[:64]
        if value(path / 'type') == 'wlan']
    point['capture_finished'] = {
        'utc': datetime.now(timezone.utc).isoformat(timespec='milliseconds'),
        'boottime': time.clock_gettime(time.CLOCK_BOOTTIME),
        'monotonic': time.monotonic()}
    return point


def irq_sources(summary):
    """Read kernel handler labels for observed IRQs; never send raw trace names."""
    numbers = sorted({row['value'] for row in summary['counts_inside_machine_suspend']
                      if row['event'] == 'irq_handler_entry' and 0 <= row['value'] <= 1048576})
    result = []
    for number in numbers[:128]:
        actions = value(IRQ_ROOT / str(number) / 'actions')
        # Kernel handler labels only: no process names, paths, network names,
        # hardware serials or /proc/interrupts dump. Unknown formats stay unknown.
        if isinstance(actions, str) and not re.fullmatch(r'[A-Za-z0-9_.,:+ -]{1,128}', actions):
            actions = {'unavailable': 'unsupported_label'}
        result.append({'irq': number, 'actions': actions})
    return result


def paired_nonidle(raw, windows, issues):
    """Sum only complete exit->entry pairs wholly inside a machine window.

    This is a partial software-state duration, NOT CPU runtime or a duty cycle.
    Missing data invalidates all durations, never yields a deceptively low sum.
    """
    if issues:
        return {'valid': False, 'reason': 'trace_quality', 'per_cpu': []}
    opened, totals, counts, previous = {}, Counter(), Counter(), {}
    for row in records(raw):
        if row is None:
            return {'valid': False, 'reason': 'unparsed_activity', 'per_cpu': []}
        cpu, stamp, event, payload = row
        if event != 'cpu_idle':
            continue
        match = re.search(r'\bstate=(-?\d+)\b', payload)
        if not match:
            return {'valid': False, 'reason': 'invalid_idle_state', 'per_cpu': []}
        for index, (start, end) in enumerate(windows):
            if not start < stamp < end:
                continue
            key = (cpu, index)
            if stamp < previous.get(key, stamp):
                return {'valid': False, 'reason': 'unordered_idle', 'per_cpu': []}
            previous[key] = stamp
            if int(match[1]) in (-1, 4294967295):
                if key in opened:
                    return {'valid': False, 'reason': 'unmatched_idle', 'per_cpu': []}
                opened[key] = stamp
            elif int(match[1]) >= 0:
                if key in opened:
                    totals[cpu] += stamp - opened.pop(key)
                    counts[cpu] += 1
    return {'valid': True, 'scope': 'complete_pairs_only_not_cpu_runtime',
            'unclosed_exits': len(opened),
            'per_cpu': [{'cpu': cpu, 'seconds': totals[cpu], 'pairs': count}
                        for cpu, count in sorted(counts.items())]}


def trace_root():
    for path in TRACE_ROOTS:
        if (path / 'instances').is_dir():
            return path
    # Some distributions expose tracefs without mounting it. This is a runtime
    # mount, performed only by the explicitly installed root helper.
    if TRACE_ROOTS[0].is_dir():
        subprocess.run(['/usr/bin/mount', '-t', 'tracefs', 'tracefs', str(TRACE_ROOTS[0])],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=3, check=False)
        if (TRACE_ROOTS[0] / 'instances').is_dir():
            return TRACE_ROOTS[0]
    raise TraceError('tracefs_unavailable')


def instance(root, kind):
    return root / 'instances' / ('pomera_suspend_' + kind)


def relay_command(root, command):
    # synthetic_events is shared by all instances. Never truncate it. Python
    # open('a') may attempt SEEK_END on this non-seekable tracefs control.
    fd = os.open(root / 'synthetic_events', os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW)
    try:
        raw = (command + '\n').encode('ascii')
        if os.write(fd, raw) != len(raw):
            raise TraceError('relay_short_write')
    finally:
        os.close(fd)


def relay_id(root):
    control = root / 'events' / RELAY / 'format'
    try:
        fmt = control.read_text()
    except FileNotFoundError:
        return None
    number = re.search(r'^ID:\s*(\d+)\s*$', fmt, re.M)
    if not number or 'field:bool start;' not in fmt:
        raise TraceError('relay_format_mismatch')
    return int(number[1])


def create_relay(root):
    # Keep ownership across the pre/post helper processes, only for this boot.
    # A collision with another tracer is never permission to reuse its event.
    with diagnostic('create_relay', 'synthetic_events'):
        if RELAY_OWNER.exists() or (root / 'events' / RELAY).exists():
            raise TraceError('relay_name_in_use')
        relay_command(root, RELAY_NAME + ' bool start')
        try:
            number = relay_id(root)
            if number is None:
                raise TraceError('relay_missing')
            write_json(RELAY_OWNER, number)
        except (OSError, TraceError):
            relay_command(root, '!' + RELAY_NAME)
            raise


def remove_relay(root):
    if not RELAY_OWNER.exists() or not (root / 'instances').is_dir():
        return
    number = relay_id(root)
    if number is not None:
        if read_json(RELAY_OWNER, 64) != number:
            raise TraceError('relay_ownership_mismatch')
        relay_command(root, '!' + RELAY_NAME)
        if (root / 'events' / RELAY).exists():
            raise TraceError('relay_remove_failed')
    RELAY_OWNER.unlink(missing_ok=True)


def cleanup(root):
    """Disable events as well as tracing, including after a partial setup."""
    errors = []
    for kind in EVENTS:
        path = instance(root, kind)
        if not path.exists():
            continue
        # Remove boundary triggers first: they hold references to target hists.
        if kind == 'activity':
            try:
                (path / 'tracing_on').write_text('0')
            except OSError:
                errors.append('activity_disable_failed')
            for event in (BOUNDARY, RELAY, *HIST_EVENTS):
                trigger = path / 'events' / event / 'trigger'
                if trigger.exists():
                    try:
                        clear_triggers(trigger)
                    except (OSError, TraceError):
                        errors.append('hist_cleanup_failed')
        for name in ('tracing_on', 'events/enable'):
            try:
                (path / name).write_text('0')
            except OSError:
                errors.append(kind + '_disable_failed')
        try:
            path.rmdir()  # tracefs removes the instance's virtual files
        except OSError:
            errors.append(kind + '_remove_failed')
    try:
        remove_relay(root)
    except (OSError, TraceError, ValueError):
        errors.append('relay_cleanup_failed')
    return errors


def trigger_write(path, command):
    # One command per write; append preserves existing triggers in tracefs.
    action = command.lstrip('!').split(':', 1)[0]
    if action not in ('hist', 'enable_hist', 'disable_hist'):
        action = 'unknown'
    with diagnostic('trigger_' + action, trace_target(path)):
        with path.open('a') as stream:
            stream.write(command + '\n')


def trigger_lines(path):
    return [line.strip() for line in trace_io(path, 'read_text').splitlines()
            if line.strip() and not line.lstrip().startswith('#')]


def clear_triggers(path):
    # On this kernel !hist without a key is EINVAL. O_TRUNC invokes unreg_all
    # for just this private event. Never echo text read from tracefs as commands.
    if trace_target(path) not in {'activity/events/' + event + '/trigger'
                                  for event in (BOUNDARY, RELAY, *HIST_EVENTS)}:
        raise TraceError('unexpected_trigger_path')
    if trigger_lines(path):
        path.write_text('')
        if trigger_lines(path):
            raise TraceError('trigger_cleanup_incomplete')


def gate_snapshot(events):
    # A bounded diagnostic for partial registration. No raw trace or filters.
    result = {}
    for event in (BOUNDARY, RELAY, *HIST_EVENTS):
        try:
            lines = trigger_lines(events / event / 'trigger')
        except OSError as error:
            result[event] = {'errno': error.errno}
            continue
        result[event] = {command: sum(line.startswith(command + ':') for line in lines)
                         for command in ('hist', 'enable_hist', 'disable_hist')}
        result[event]['paused'] = sum('[paused]' in line for line in lines)
    return result


def hist_command(field, paused=True):
    key = field + '.sym' if field == 'function' else field
    return f'hist:keys=common_cpu,{key}:size={HIST_SIZE}' + (':pause' if paused else '')


def require_fields(path, fields):
    fmt = trace_io(path / 'format', 'read_text')
    for field in fields:
        if not re.search(r'\b' + re.escape(field) + r'(?:\[[^]]*\])?;', fmt):
            raise TraceError('histogram_field_unavailable')


def require_histogram_commands(path):
    raw = trace_io(path, 'read_text')
    lines = raw.splitlines()
    for i, line in enumerate(lines):
        if line.strip() == '# Available triggers:' and i + 1 < len(lines):
            available = set(lines[i + 1].lstrip('#').split())
            commands = {name: name in available
                        for name in ('hist', 'enable_hist', 'disable_hist')}
            if not all(commands.values()):
                error = TraceError('histogram_commands_unavailable')
                error.trace_diagnostic = {'operation': 'check_commands',
                                          'target': trace_target(path), 'commands': commands}
                raise error
            return commands
    raise TraceError('histogram_commands_unknown')


def arm(root, enable=True):
    """Bounded kernel aggregation; never enable the per-event activity stream."""
    result = {'enabled': [], 'missing': [], 'clock': 'boot',
              'mode': 'histogram', 'aggregation_protocol': AGGREGATION_PROTOCOL,
              'gate_protocol': GATE_PROTOCOL}
    for kind in EVENTS:
        path = instance(root, kind)
        trace_io(path, 'mkdir')
        trace_io(path / 'tracing_on', 'write_text', '0')
        trace_io(path / 'events/enable', 'write_text', '0')
        if (path / 'current_tracer').exists():
            trace_io(path / 'current_tracer', 'write_text', 'nop')
        trace_io(path / 'buffer_size_kb', 'write_text', '64')
        clocks = trace_io(path / 'trace_clock', 'read_text').replace('[', '').replace(']', '').split()
        if 'boot' not in clocks:
            raise TraceError('shared_trace_clock_unavailable')
        trace_io(path / 'trace_clock', 'write_text', 'boot')
        for option, setting in (('context-info', '1'), ('irq-info', '1'), ('latency-format', '0'),
                                ('overwrite', '1'), ('record-cmd', '0')):
            control = path / 'options' / option
            if control.exists():
                trace_io(control, 'write_text', setting)
        trace_io(path / 'trace', 'write_text', '')
    phase = instance(root, 'phases') / 'events' / BOUNDARY
    require_fields(phase, ('action', 'start'))
    trace_io(phase / 'enable', 'write_text', '1')
    result['enabled'].append(BOUNDARY)
    activity = instance(root, 'activity') / 'events'
    boundary = activity / BOUNDARY
    require_fields(boundary, ('action', 'start'))
    result['commands'] = require_histogram_commands(boundary / 'trigger')
    try:
        with diagnostic('configure_gates'):
            create_relay(root)
            configure_gates(activity)
    except (OSError, TraceError) as error:
        error.trace_diagnostic['trigger_state'] = gate_snapshot(activity)
        raise
    result['enabled'].extend(HIST_EVENTS)
    if enable:
        for kind in EVENTS:
            trace_io(instance(root, kind) / 'tracing_on', 'write_text', '1')
    return result


def configure_gates(activity):
    # Linux keys both operations by (source, ETT_HIST_ENABLE, target),
    # regardless of the filter. Forward only machine_suspend's bool to a
    # second source so the two edges can control the same paused histogram.
    boundary, relay = activity / BOUNDARY, activity / RELAY
    require_fields(relay, ('start',))
    forward = f'onmatch(power.suspend_resume).trace({RELAY_NAME},start)'
    trigger_write(boundary / 'trigger',
                  f'hist:keys=start:size=128:{forward} if action == "machine_suspend"')
    trigger_write(relay / 'trigger', 'hist:keys=start:size=128')
    for source in (boundary, relay):
        initial = read_hist(source / 'hist', 'start', True)
        if not initial['valid'] or initial['hits'] or initial['paused']:
            raise TraceError('boundary_initial_state_invalid')
    expected = {boundary: set(), relay: set()}
    for event, field in HIST_EVENTS.items():
        target = activity / event
        require_fields(target, (field,))
        trigger_write(target / 'trigger', hist_command(field))
        initial = read_hist(target / 'hist', field)
        if not initial['valid'] or initial['hits'] or not initial['paused']:
            raise TraceError('histogram_initial_state_invalid')
        system, name = event.split('/')
        for source, cmd in (
                (boundary, f'enable_hist:{system}:{name} if action == "machine_suspend" && start == 1'),
                (relay, f'disable_hist:{system}:{name} if start == 0')):
            trigger_write(source / 'trigger', cmd)
            expected[source].add(cmd)
    for source, wanted in expected.items():
        lines = trigger_lines(source / 'trigger')
        rules = [line.replace(':unlimited if ', ' if ') for line in lines
                 if not line.startswith('hist:')]
        if (len(lines) != len(wanted) + 1 or set(rules) != wanted or
                (source == boundary and not any(forward in line for line in lines))):
            raise TraceError('histogram_gate_unavailable')


def parse_hist(raw, field, boundary=False):
    """Allowlist histogram fields; no PID, comm, address, stack or raw dump leaves host."""
    issues, rows, seen = [], [], set()
    headers = [line for line in raw.splitlines() if line.startswith('# trigger info:')]
    paused = len(headers) == 1 and '[paused]' in headers[0]
    if len(headers) != 1:
        issues.append('histogram_header')
    totals = {}
    for key in ('Hits', 'Entries', 'Dropped'):
        matches = re.findall(r'^\s*' + key + r':\s*(\d+)\s*$', raw, re.M)
        if len(matches) != 1:
            issues.append('histogram_totals')
        else:
            totals[key] = int(matches[0])
    for line in raw.splitlines():
        if not line.lstrip().startswith('{'):
            if line.strip() and not (line.startswith('#') or line.strip() == 'Totals:' or
                                    re.fullmatch(r'\s*(Hits|Entries|Dropped):\s*\d+\s*', line)):
                issues.append('histogram_format')
            continue
        match = re.fullmatch(r'\s*\{([^}]+)\}\s*hitcount:\s*(\d+)\s*', line)
        if not match:
            issues.append('histogram_format')
            continue
        fields = {}
        for pair in match[1].split(','):
            key, sep, val = pair.strip().partition(':')
            if not sep or key in fields:
                issues.append('histogram_format')
            fields[key] = val.strip()
        expected = {field} if boundary else {'common_cpu', field}
        if set(fields) != expected:
            issues.append('histogram_fields')
            continue
        try:
            cpu = None if boundary else int(fields['common_cpu'])
            if cpu is not None and not 0 <= cpu < 64:
                raise ValueError()
            val = fields[field]
            if field == 'function':
                # Linux .sym prints [address] symbol; strip the address locally.
                val = re.sub(r'^\[[0-9a-fA-F]+\]\s+', '', val)
                if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_.]{0,127}', val):
                    raise ValueError()
            else:
                val = int(val)
                if not -1 <= val <= 4294967295:
                    raise ValueError()
            key = (cpu, val)
            if key in seen:
                raise ValueError()
            seen.add(key)
            row = {field: val, 'count': int(match[2])}
            if cpu is not None:
                row['cpu'] = cpu
            rows.append(row)
        except ValueError:
            issues.append('histogram_key_unavailable')
    if len(rows) > HIST_SIZE or totals.get('Entries') != len(rows):
        issues.append('histogram_entries')
    if totals.get('Dropped', -1) != 0:
        issues.append('histogram_dropped')
    if totals.get('Hits') != sum(row['count'] for row in rows):
        issues.append('histogram_hits')
    return {'valid': not issues, 'issues': sorted(set(issues)), 'paused': paused,
            'hits': totals.get('Hits'), 'entries': totals.get('Entries'),
            'dropped': totals.get('Dropped'), 'rows': rows if not issues else []}


def read_hist(path, field, boundary=False):
    with diagnostic('read_hist', trace_target(path)):
        with path.open() as stream:
            raw = stream.read(MAX_RESULT + 1)
        if len(raw) > MAX_RESULT:
            raise TraceError('histogram_read_limit')
    return parse_hist(raw, field, boundary)


def collect_histograms(root, summary):
    events = instance(root, 'activity') / 'events'
    gate = read_hist(events / BOUNDARY / 'hist', 'start', True)
    relay = read_hist(events / RELAY / 'hist', 'start', True)
    tables, issues = {}, list(summary['issues'])
    windows = len(summary['machine_windows'])
    for counts, name in ((gate, 'boundary'), (relay, 'relay')):
        gates = {row['start']: row['count'] for row in counts['rows']}
        if not counts['valid'] or counts['paused'] or gates != {0: windows, 1: windows} or not windows:
            issues.append('histogram_' + name + '_mismatch')
    for event, field in HIST_EVENTS.items():
        table = read_hist(events / event / 'hist', field)
        tables[event] = table
        if not table['valid'] or not table['paused']:
            issues.append('histogram_invalid:' + event)
    # Counts only, not an idle-duration estimate. Gating itself has no event timestamps.
    return {'protocol': AGGREGATION_PROTOCOL, 'valid': not issues,
            'scope': 'kernel_machine_suspend_gates', 'issues': sorted(set(issues)),
            'gate_protocol': GATE_PROTOCOL, 'boundary': gate, 'relay': relay, 'tables': tables}


def read_trace(path):
    with (path / 'trace').open('r', errors='replace') as stream:
        raw = stream.read(MAX_TRACE + 1)
    stats = {}
    for file in sorted((path / 'per_cpu').glob('cpu[0-9]*/stats'))[:64]:
        counters = {}
        for line in file.read_text()[:4096].splitlines():
            name, _, number = line.partition(':')
            if name in ('entries', 'overrun', 'commit overrun', 'dropped events') and number.strip().isdigit():
                counters[name] = int(number)
        stats[file.parent.name] = counters
    return raw[:MAX_TRACE], {'truncated': len(raw) > MAX_TRACE, 'per_cpu': stats}


def records(raw):
    for line in raw.splitlines():
        if line.startswith('#') or not line.strip():
            continue
        match = LINE.search(line)
        if match:
            cpu, stamp, event, payload = match.groups()
            parsed = float(stamp)
            yield (int(cpu), parsed, event, payload) if math.isfinite(parsed) else None
        else:
            yield None


def lost(quality):
    stats = quality['per_cpu']
    return (quality['truncated'] or not stats or
            any('overrun' not in row or any(row.get(key, 0) > 0 for key in
                ('overrun', 'commit overrun', 'dropped events')) for row in stats.values()))


def summarize(phases_raw, activity_raw, phase_quality, activity_quality, capabilities):
    phases, windows, issues = [], [], set()
    opened = None
    for row in records(phases_raw):
        if row is None:
            issues.add('unparsed_phase')
            continue
        cpu, stamp, event, payload = row
        match = PHASE.fullmatch(payload) if event == 'suspend_resume' else None
        if not match:
            issues.add('unparsed_phase')
            continue
        action, val, edge = match.groups()
        if action in PHASES and len(phases) < 512:
            phases.append(dict(time=stamp, cpu=cpu, action=action, value=int(val), edge=edge))
        elif len(phases) >= 512:
            issues.add('phase_limit')
        if action == 'machine_suspend':
            if edge == 'begin':
                if opened is not None:
                    issues.add('nested_boundary')
                opened = stamp
            elif opened is None or stamp < opened:
                issues.add('unmatched_boundary')
            else:
                if len(windows) < 512:
                    windows.append((opened, stamp))
                else:
                    issues.add('window_limit')
                opened = None
    if opened is not None:
        issues.add('unmatched_boundary')
    if not windows:
        issues.add('machine_suspend_not_observed')
    if lost(phase_quality):
        issues.add('phase_data_loss')
    if lost(activity_quality):
        issues.add('activity_data_loss')
    if capabilities['missing']:
        issues.add('tracepoints_missing')
    starts = [start for start, end in windows]
    if starts != sorted(starts):
        issues.add('unordered_boundaries')
        windows = []
        starts = []
    counts = Counter()
    ranges = {}
    first = last = None
    outside = 0
    for row in records(activity_raw):
        if row is None:
            issues.add('unparsed_activity')
            continue
        cpu, stamp, event, payload = row
        index = bisect_right(starts, stamp) - 1
        if index < 0 or not windows[index][0] < stamp < windows[index][1]:
            outside += 1
            continue
        field = re.search(r'\b(state|irq)=(-?\d+)\b', payload)
        if field is None or (event == 'cpu_idle') != (field[1] == 'state'):
            issues.add('unparsed_activity')
            continue
        key = (event, cpu, int(field[2]))
        if key not in counts and len(counts) >= 1024:
            issues.add('counter_limit')
            continue
        counts[key] += 1
        if key in ranges:
            ranges[key] = (min(ranges[key][0], stamp), max(ranges[key][1], stamp))
        else:
            ranges[key] = (stamp, stamp)
        first = stamp if first is None else min(first, stamp)
        last = stamp if last is None else max(last, stamp)
    return {'phases': phases, 'machine_windows': windows[:512],
            'counts_inside_machine_suspend': [dict(event=e, cpu=c, value=v, count=n,
                first_time=ranges[(e, c, v)][0], last_time=ranges[(e, c, v)][1])
                for (e, c, v), n in sorted(counts.items())],
            'first_activity_time': first, 'last_activity_time': last,
            'outside_events': outside, 'issues': sorted(set(issues)),
            'phase_quality': phase_quality, 'activity_quality': activity_quality}


def result_file(pending):
    return DATA / (pending['session'] + 't' + str(pending['index']) + '.json')


def finish(pending, after, status, **fields):
    report = {**pending, 'after': after, 'status': status, **fields,
              'event': 'suspend_trace', 'protocol': 1, 'detail_protocol': 2,
              'diagnostic_protocol': DIAGNOSTIC_PROTOCOL}
    # Paths, usernames and the numeric UID are only for local administration.
    uid = report.pop('uid')
    write_json(result_file(pending), report, uid=uid)
    (DATA / 'pending.json').unlink(missing_ok=True)


def trial_session():
    """Only a matching one-shot boot can opt into the separate trial namespace."""
    if os.uname().release != TRIAL_RELEASE:
        return None
    tokens = Path('/proc/cmdline').read_text().split()
    ids = [x.split('=', 1)[1] for x in tokens if x.startswith('pomera.trial=')]
    if len(ids) != 1 or not SESSION.fullmatch(ids[0]):
        raise TraceError('unknown_trial')
    return ids[0]


def preflight_path():
    trial = trial_session()
    return DATA / (f'check-{trial}.json' if trial else 'preflight.json')


def pre(uid):
    check = read_preflight()
    if trial_session() and not check:
        return  # No trial cycles until this boot has passed its own check.
    if check and check.get('status') != 'ready':
        return  # Reported by the desktop; do not consume three sleep attempts.
    home = Path(pwd.getpwuid(uid).pw_dir)
    logs = home / 'pomera-wake-logs'
    if (logs / 'disabled').exists():
        return
    try:
        session = read_json(logs / 'power-study-active.json', 512)
    except FileNotFoundError:
        return
    if not isinstance(session, str) or not SESSION.fullmatch(session):
        raise TraceError('invalid_session')
    session = trial_session() or session
    try:
        state = read_json(DATA / 'state.json')
    except FileNotFoundError:
        state = {}
    index = state.get('next', 0) if state.get('session') == session else 0
    existing = [int(path.stem[-1]) + 1 for path in DATA.glob(session + 't[0-2].json')]
    index = max([index, *existing])
    if index >= LIMIT:
        return
    # Keep unimported results across restarts. Refuse unlimited disk growth.
    if len(list(DATA.glob('*t[0-2].json'))) >= 30:
        raise TraceError('result_storage_full')
    pending = {'session': session, 'index': index, 'uid': uid,
               'before': endpoint(), 'kernel': os.uname().release}
    write_json(DATA / 'pending.json', pending)
    write_json(DATA / 'state.json', {'session': session, 'next': index + 1})
    try:
        with diagnostic('locate_tracefs'):
            root = trace_root()
        if cleanup(root):
            raise TraceError('old_instance_cleanup_failed')
        with diagnostic('arm'):
            pending['capabilities'] = arm(root)
        write_json(DATA / 'pending.json', pending)
    except (OSError, TraceError, subprocess.SubprocessError) as error:
        errors = []
        for candidate in TRACE_ROOTS:
            errors.extend(cleanup(candidate))
        finish(pending, endpoint(), 'unavailable', reason=error_code(error),
               failure=failure_details(error, 'prepare'), cleanup_errors=sorted(set(errors)))


def post():
    try:
        pending = read_json(DATA / 'pending.json')
    except FileNotFoundError:
        for root in TRACE_ROOTS:
            cleanup(root)
        return
    after = endpoint()
    if result_file(pending).exists():
        (DATA / 'pending.json').unlink()
        for root in TRACE_ROOTS:
            cleanup(root)
        return
    result = {}
    try:
        if pending['before']['boot_id'] != after['boot_id']:
            raise TraceError('boot_changed')
        root = trace_root()
        for kind in EVENTS:
            (instance(root, kind) / 'tracing_on').write_text('0')
        phases, pq = read_trace(instance(root, 'phases'))
        histogram = pending['capabilities'].get('mode') == 'histogram'
        if histogram:
            # Even soft-disabled events use tracefs plumbing: retain its loss counters.
            _, aq = read_trace(instance(root, 'activity'))
            activity = ''
        else:
            activity, aq = read_trace(instance(root, 'activity'))
        summary = summarize(phases, activity, pq, aq, pending['capabilities'])
        if pending['capabilities']['clock'] == 'boot':
            start, end = pending['before']['boottime'], after['boottime']
            stamps = [p['time'] for p in summary['phases']]
            stamps.extend(t for t in (summary['first_activity_time'], summary['last_activity_time'])
                          if t is not None)
            if end < start or any(not start - 1 <= stamp <= end + 1 for stamp in stamps):
                summary['issues'].append('trace_clock_outside_endpoints')
        if histogram:
            aggregate = collect_histograms(root, summary)
            summary['aggregation'] = aggregate
            summary['activity_quality'].update(mode='histogram', raw_events_recorded=False)
            summary['paired_nonidle'] = {'valid': False, 'reason': 'not_measured', 'per_cpu': []}
            summary['issues'] = aggregate['issues']
            summary['counts_inside_machine_suspend'] = []
            for event, table in aggregate['tables'].items():
                field = HIST_EVENTS[event]
                if field != 'function' and aggregate['valid']:
                    summary['counts_inside_machine_suspend'].extend(
                        dict(event=event.split('/')[1], cpu=row['cpu'], value=row[field], count=row['count'])
                        for row in table['rows'])
        else:
            summary['paired_nonidle'] = paired_nonidle(activity, summary['machine_windows'], summary['issues'])
        result = dict(status='collected', summary=summary, irq_sources=irq_sources(summary))
    except (OSError, KeyError, TraceError, subprocess.SubprocessError) as error:
        result = dict(status='unavailable', reason=error_code(error),
                      failure=failure_details(error, 'collect'))
    finally:
        errors = []
        for root in TRACE_ROOTS:
            errors.extend(cleanup(root))
    finish(pending, after, **result, cleanup_errors=sorted(set(errors)))


def error_code(error):
    return str(error) if isinstance(error, TraceError) else type(error).__name__


def run_hook(stage, action):
    if action != 'suspend':
        return
    # systemd serializes sleep jobs. The lock also excludes installer activity.
    with (DATA / 'lock').open('a') as guard:
        os.fchmod(guard.fileno(), 0o600)
        fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if stage == 'pre':
            # An interrupted previous cycle has no attributable post endpoint.
            if (DATA / 'pending.json').exists():
                pending = read_json(DATA / 'pending.json')
                for root in TRACE_ROOTS:
                    cleanup(root)
                try:
                    state = read_json(DATA / 'state.json')
                except FileNotFoundError:
                    state = {}
                if state.get('session') != pending['session'] or state.get('next', 0) <= pending['index']:
                    write_json(DATA / 'state.json', {'session': pending['session'],
                                                     'next': pending['index'] + 1})
                if result_file(pending).exists():
                    (DATA / 'pending.json').unlink()
                else:
                    finish(pending, endpoint(), 'unavailable', reason='previous_cycle_incomplete')
            pre(read_json(DATA / 'config.json')['uid'])
        elif stage == 'post':
            post()


def root_dir(path, mode):
    path.mkdir(parents=True, exist_ok=True, mode=mode)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise TraceError('unsafe_install_directory')
    path.chmod(mode)


def preflight(uid):
    """Validate configuration without suspending or enabling trace recording."""
    report = {'protocol': PREFLIGHT_PROTOCOL, 'generation': SETUP_GENERATION,
              'gate_protocol': GATE_PROTOCOL,
              'kernel': os.uname().release, 'utc': datetime.now(timezone.utc).isoformat(),
              'status': 'unavailable'}
    def timeout(*_):
        raise TraceError('preflight_timeout')
    old_handler = signal.signal(signal.SIGALRM, timeout)
    signal.alarm(12)
    try:
        with diagnostic('preflight'):
            root = trace_root()
            if cleanup(root):
                raise TraceError('old_instance_cleanup_failed')
            report['capabilities'] = arm(root, enable=False)
            report['status'] = 'ready'
    except (OSError, TraceError, subprocess.SubprocessError) as error:
        report.update(reason=error_code(error), failure=failure_details(error, 'prepare'))
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old_handler)
        errors = []
        for root in TRACE_ROOTS:
            errors.extend(cleanup(root))
        report['cleanup_errors'] = sorted(set(errors))
        if errors:
            report['status'] = 'unavailable'
            report.setdefault('reason', 'preflight_cleanup_failed')
    if trial_session():
        report.update(session=trial_session(), boot_id=value(Path('/proc/sys/kernel/random/boot_id')))
    write_json(preflight_path(), report, uid=uid)
    return report


def read_preflight():
    try:
        result = read_json(preflight_path())
    except FileNotFoundError:
        return None
    if (not isinstance(result, dict) or result.get('protocol') != PREFLIGHT_PROTOCOL or
            result.get('generation') != SETUP_GENERATION or
            result.get('kernel') != os.uname().release):
        return None
    if trial_session() and (result.get('gate_protocol') != GATE_PROTOCOL or
                            result.get('session') != trial_session() or
                            result.get('boot_id') != value(Path('/proc/sys/kernel/random/boot_id'))):
        return None
    return result


def check_trial_boot():
    """Called only by the trial systemd job. Keep the normal kernel's check intact."""
    if (os.geteuid() != 0 or not trial_session() or
            MODEL.read_bytes().rstrip(b'\0') != b'King Jim Pomera DM200'):
        raise TraceError('not_trial_boot')
    with (DATA / 'lock').open('a') as guard:
        fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if (DATA / 'pending.json').exists():
            raise TraceError('measurement_in_progress')
        uid = read_json(DATA / 'config.json')['uid']
        if type(uid) is not int or uid <= 0:
            raise TraceError('invalid_install_user')
        if not read_preflight():
            preflight(uid)


def install(uid):
    if os.geteuid() != 0 or uid <= 0:
        raise TraceError('invalid_install_user')
    pwd.getpwuid(uid)
    if MODEL.read_bytes().rstrip(b'\0') != b'King Jim Pomera DM200':
        raise TraceError('unsupported_device')
    for path in (Path('/usr/bin/python3'), Path('/usr/bin/timeout')):
        if not path.is_file():
            raise TraceError('system_program_missing')
    root_dir(DATA, 0o711)
    root_dir(INSTALLED.parent, 0o755)
    root_dir(HOOK.parent, 0o755)
    with (DATA / 'lock').open('a') as guard:
        os.fchmod(guard.fileno(), 0o600)
        fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if (DATA / 'pending.json').exists():
            raise TraceError('measurement_in_progress')
        if (DATA / 'config.json').exists() and read_json(DATA / 'config.json')['uid'] != uid:
            raise TraceError('installed_for_another_user')
        if INSTALLED.is_symlink() or (INSTALLED.exists() and not INSTALLED.read_bytes().startswith(SIGNATURE)):
            raise TraceError('existing_helper')
        hook = ('#!/bin/sh\n# Managed by Pomera suspend trace\n'
                'exec /usr/bin/timeout --signal=TERM --kill-after=2s 15s '
                '/usr/bin/python3 -I ' + str(INSTALLED) + ' --hook "$1" "$2"\n').encode()
        if HOOK.is_symlink() or (HOOK.exists() and b'# Managed by Pomera suspend trace\n' not in HOOK.read_bytes()):
            raise TraceError('existing_hook')
        source = Path(__file__).read_bytes()
        atomic(INSTALLED, source, 0o755)
        write_json(DATA / 'config.json', {'uid': uid})
        atomic(HOOK, hook, 0o755)
        preflight(uid)


def setup():
    if os.geteuid() == 0:
        raise TraceError('通常ユーザーのアウトライナーから実行してください。')
    if __package__:
        from . import power_study, wake_service
    else:
        import power_study, wake_service
    if not wake_service.supported() or not wake_service.enabled():
        raise TraceError('DM200で「復帰の自動記録」をオンにしてください。')
    trial = trial_session()
    if trial and not current_session(wake_service.log_directory()):
        raise TraceError('電池の自動測定がオフのため、試験の再点検を中止しました。')
    marker = wake_service.log_directory() / 'suspend-detail-generation.json'
    try:
        upgrade = read_json(marker) != SETUP_GENERATION
    except FileNotFoundError:
        upgrade = True
    print('休止中のタイマー・割り込み集計を準備します。管理者パスワードを入力してください。', flush=True)
    result = subprocess.run(['/usr/bin/sudo', '/usr/bin/python3', '-I', str(Path(__file__).resolve()),
                             '--install', str(os.getuid())])
    if result.returncode:
        raise TraceError('準備を完了できませんでした。再度メニューから実行できます。')
    if upgrade and not trial:
        # Preserve the old ID even when no battery interval was produced yet.
        old = power_study.session_id(wake_service.log_directory())
        if old:
            history = wake_service.log_directory() / f'power-study-{old}.json'
            if not history.exists():
                write_json(history, [])
        power_study.set_active(wake_service.log_directory(), False)
    if not trial:
        power_study.set_active(wake_service.log_directory(), True)
        write_json(marker, SETUP_GENERATION)
    if not wake_service.ensure_running():
        raise TraceError('記録プロセスを起動できませんでした。アウトライナーを開き直してください。')
    report_collection_status(wake_service.log_directory())
    check = read_preflight()
    if check and check.get('status') == 'ready':
        print('準備・機能確認完了。次の休止から最大3回、自動で記録・送信します。', flush=True)
    else:
        print('集計機能の確認に通りませんでした。診断結果を自動送信します。休止テストは不要です。', flush=True)
    time.sleep(2)


def collect(root):
    """Copy finalized, bounded results into the existing user-owned outbox."""
    if __package__:
        from . import wake_upload as sharing
    else:
        import wake_upload as sharing
    root = sharing.private_dir(root)
    errors = 0
    for path in result_paths(root):
        match = RESULT.fullmatch(path.name)
        dest = root / ('incident-' + path.stem + '.jsonl')
        if dest.exists() or sharing.is_preserved(dest):
            continue
        try:
            info = path.lstat()
            if info.st_uid != os.getuid() or not stat.S_ISREG(info.st_mode):
                raise TraceError('invalid_result_owner_or_type')
            report = read_json(path)
            if (not isinstance(report, dict) or report.get('event') != 'suspend_trace' or
                    report.get('protocol') != 1 or report.get('session') != match[1] or
                    report.get('index') != int(match[2]) or
                    not isinstance(report.get('after'), dict)):
                raise TraceError('invalid_result')
            stamp = report['after']['utc']
            datetime.fromisoformat(stamp)
            marker = dict(event='observation_marker', source='automatic_suspend_trace',
                          utc=stamp, incident=dest.name)
            raw = ''.join(json.dumps(row, allow_nan=False) + '\n' for row in (marker, report)).encode()
            atomic(dest, raw)
        except FileNotFoundError:
            continue  # This attempt has not produced a result yet.
        except (OSError, ValueError, TypeError, KeyError, TraceError):
            errors += 1
    return errors


def current_session(root):
    try:
        session = read_json(Path(root) / 'power-study-active.json', 512)
    except FileNotFoundError:
        return None
    if not isinstance(session, str) or not SESSION.fullmatch(session):
        raise TraceError('invalid_session')
    return trial_session() or session


def result_paths(root):
    # DATA is root-owned 0711: we can open a known filename but cannot list it.
    # Never use glob on DATA: pathlib silently treats EACCES as an empty list.
    # The active ID covers a first attempt before any battery report exists;
    # local study histories also recover results from previous sessions.
    sessions = set()
    for prefix in ('power-study-', 'trial-history-'):
        for path in Path(root).glob(prefix + '*.json'):
            session = path.name[len(prefix):-len('.json')]
            if SESSION.fullmatch(session):
                sessions.add(session)
    session = current_session(root)
    if session:
        sessions.add(session)
    return [DATA / f'{session}t{index}.json'
            for session in sorted(sessions) for index in range(LIMIT)]


def _same_collection_status(path, status):
    """Reuse a private, valid status file until a field other than UTC changes."""
    try:
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or
                stat.S_IMODE(info.st_mode) != 0o600):
            return False
        previous = read_json(path)
        if not isinstance(previous, dict):
            return False
        stamp = previous.get('utc')
        if not isinstance(stamp, str) or datetime.fromisoformat(stamp).tzinfo != timezone.utc:
            return False
        # JSON distinguishes false from zero, unlike Python dict equality.
        return (json.dumps(previous, sort_keys=True, allow_nan=False) ==
                json.dumps(dict(status, utc=stamp), sort_keys=True, allow_nan=False))
    except (OSError, TraceError, ValueError, RecursionError):
        return False


def report_collection_status(root, failures=0):
    """Publish readiness once per state/version/session, without a sleep test."""
    if __package__:
        from . import __version__, wake_upload as sharing
    else:
        from __init__ import __version__
        import wake_upload as sharing
    root = sharing.private_dir(root)
    session = current_session(root)
    prepared = (INSTALLED.is_file() and not INSTALLED.is_symlink() and
                HOOK.is_file() and not HOOK.is_symlink() and os.access(HOOK, os.X_OK))
    detail_ready = False
    if prepared:
        try:
            with INSTALLED.open('rb') as stream:
                detail_ready = b"PREFLIGHT_PROTOCOL = 1" in stream.read(65536)
        except OSError:
            pass
    imported = 0
    if session:
        imported = sum((root / f'incident-{session}t{i}.jsonl').is_file() or
                       sharing.is_preserved(root / f'incident-{session}t{i}.jsonl')
                       for i in range(LIMIT))
    check = read_preflight()
    state = ('trial_check_missing' if trial_session() and session and not check else
             'preflight_failed' if check and check.get('status') != 'ready' else
             'import_failed' if failures else
             'helper_update_required' if prepared and not detail_ready else 'results_imported' if imported else
             'not_prepared' if not prepared else 'inactive' if not session else 'waiting_for_resume')
    stamp = datetime.now(timezone.utc).isoformat(timespec='milliseconds')
    status = dict(event='suspend_trace_status', protocol=1, utc=stamp,
                  app_version=__version__, session=session, state=state,
                  helper_present=prepared, helper_diagnostic_protocol=1 if detail_ready else None, helper_detail_protocol=2 if detail_ready else None, imported_results=imported, import_failures=failures)
    if check:
        status['preflight'] = check
    path = root / 'suspend-trace-status.json'
    if not _same_collection_status(path, status):
        write_json(path, status)
    # Finite states per active session/version. Repeated polling and
    # restarts reuse the same immutable incident, including after it was sent.
    if session:
        dest = root / f'incident-{session}d{__version__.replace(".", "")}-{state}.jsonl'
        if not dest.exists() and not sharing.is_preserved(dest):
            marker = dict(event='observation_marker', source='automatic_suspend_trace_status',
                          utc=stamp, incident=dest.name)
            raw = ''.join(json.dumps(row, allow_nan=False) + '\n' for row in (marker, status)).encode()
            atomic(dest, raw)


def collection_status_text(root):
    """A small cached status for the sharing dialog; no tracing or network."""
    try:
        status = read_json(Path(root) / 'suspend-trace-status.json', 4096)
        state = status.get('state')
        labels = {
            'trial_check_missing': '休止記録：新版の点検結果がなく集計を開始していません。「Linux → 試験カーネルの集計を再点検…」で確認できます。',
            'preflight_failed': '休止記録：集計機能の準備に失敗（カーネル切替の点検とは別）。',
            'helper_update_required': '休止記録：更新が必要です。「Linux → 休止中の記録を準備…」を一度実行してください。',
            'not_prepared': '休止記録：未準備。「Linux → 休止中の記録を準備…」を実行してください。',
            'waiting_for_resume': '休止記録：次の休止・復帰待ち（時間経過だけでは作成されません）。',
            'inactive': '休止記録：電池の自動測定が停止中です。',
            'import_failed': '休止記録：取り込みに失敗しています。自動で再試行します。',
            'results_imported': '休止記録：{}件を取り込み済み。'.format(status.get('imported_results', 0)),
        }
        return labels.get(state, '休止記録：状態を確認できません。')
    except FileNotFoundError:
        return '休止記録：収集プロセスからの状態確認待ちです。'
    except (OSError, ValueError, TypeError, AttributeError, TraceError):
        return '休止記録：状態を確認できません。'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--setup', action='store_true')
    group.add_argument('--install', type=int)
    group.add_argument('--hook', nargs=2)
    group.add_argument('--check-trial-boot', action='store_true')
    args = parser.parse_args()
    try:
        if args.setup:
            setup()
        elif args.install is not None:
            install(args.install)
        elif args.check_trial_boot:
            check_trial_boot()
        else:
            if os.geteuid() != 0:
                raise TraceError('root_required')
            def timeout(*_):
                raise TraceError('hook_timeout')
            signal.signal(signal.SIGTERM, timeout)
            signal.signal(signal.SIGALRM, timeout)
            signal.alarm(12)
            try:
                run_hook(*args.hook)
            finally:
                signal.alarm(0)
    except (OSError, ValueError, KeyError, TraceError, subprocess.SubprocessError) as error:
        if args.hook:
            for root in TRACE_ROOTS:
                cleanup(root)
        print('休止記録の準備・取得に失敗しました（' + error_code(error) + '）。', file=sys.stderr)
        if args.setup:
            input('Enterでアウトライナーに戻ります。')
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
