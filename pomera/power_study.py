"""Finite, opt-in battery study during ordinary DM200 use."""
import json
import math
import os
import re
import secrets
import tempfile
from datetime import datetime, timezone
from pathlib import Path

if __package__:
    from . import wake_upload as sharing
else:  # wake_diagnostics.py is also launched directly by Xfce.
    import wake_upload as sharing


SESSION = "power-study-active.json"
GROUPS = ("awake", "sleep_cycle", "inconclusive")
MIN_SECONDS = 15 * 60
MAX_SAMPLE_GAP = 120
LIMIT = 3


def session_id(root):
    try:
        session = sharing.read_json(Path(root) / SESSION)
    except FileNotFoundError:
        return None
    except sharing.SharingError as exc:
        raise ValueError("電池測定の開始設定を読み取れません。") from exc
    if isinstance(session, str) and re.fullmatch(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{12}", session):
        if __package__:
            from . import suspend_trace
        else:
            import suspend_trace
        try:
            return suspend_trace.trial_session() or session
        except suspend_trace.TraceError as exc:
            raise ValueError("invalid trial ID") from exc
    raise ValueError("invalid power study ID")


def set_active(root, active):
    root = Path(root)
    if active:
        if session_id(root) is None:
            stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
            try:
                sharing.write_json(root / SESSION, stamp + "-" + secrets.token_hex(6))
            except sharing.SharingError as exc:
                raise ValueError("電池測定の保存先を確認してください。") from exc
    else:
        (root / SESSION).unlink(missing_ok=True)


def numeric(value):
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,12}", value):
        return int(value)
    return None


def point(state):
    """Use the original acquisition time. Discard reads that crossed a sleep."""
    try:
        first, last = state["capture_started"], state["capture_finished"]
        utc = datetime.fromisoformat(first["utc"]).timestamp()
        end = datetime.fromisoformat(last["utc"]).timestamp()
        boot, mono = first["boottime"], first["monotonic"]
        elapsed = last["boottime"] - boot
        awake = last["monotonic"] - mono
        if not (0 <= end - utc <= 10 and 0 <= elapsed <= 10 and 0 <= awake <= 10
                and abs(elapsed - awake) <= 0.1 and abs(end - utc - elapsed) <= 2):
            return None
        supply = state["power_supply"]
        battery = supply.get("BATTERY", {})
        charge = numeric(battery.get("charge_now"))
        unplugged = (all(supply.get(key, {}).get("online") == "0" for key in ("AC", "USB"))
                     and battery.get("status") == "Discharging" and battery.get("present") == "1")
        wlan = state.get("wlan_blocks")
        wifi = None
        if isinstance(wlan, list) and wlan and all(isinstance(x, dict) and
                all(type(x.get(k)) is bool for k in ("soft", "hard")) for x in wlan):
            wifi = any(not (x["soft"] or x["hard"]) for x in wlan)
        return dict(utc=first["utc"], wall=utc, boot=boot, mono=mono, charge_uah=charge,
                    discharging=unplugged, success=numeric(state.get("suspend_success")), wifi=wifi)
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError, OSError):
        return None


def compare(before, after, group, notices):
    duration = after["wall"] - before["wall"]
    boot_delta = after["boot"] - before["boot"]
    mono_delta = after["mono"] - before["mono"]
    a, b = before["charge_uah"], after["charge_uah"]
    delta = None if None in (before["success"], after["success"]) else after["success"] - before["success"]
    problem = None
    if not (MIN_SECONDS <= duration <= 86400):
        problem = "duration"
    elif not (math.isfinite(boot_delta) and abs(duration - boot_delta) <= 3
              and 0 <= mono_delta <= boot_delta + 0.1):
        problem = "clocks"
    elif group == "awake" and boot_delta - mono_delta > 0.5:
        problem = "clocks"
    elif delta != (1 if group == "sleep_cycle" else 0):
        problem = "suspend_count"
    elif "sleep" in notices and not 0 <= notices["sleep"] - before["boot"] <= MAX_SAMPLE_GAP:
        problem = "stale_before_sleep"
    elif "resume" in notices and not 0 <= after["boot"] - notices["resume"] <= MAX_SAMPLE_GAP:
        problem = "late_sample"
    elif before["wifi"] is None or after["wifi"] is None:
        problem = "wifi_unknown"
    elif before["wifi"] != after["wifi"]:
        problem = "wifi_changed"
    elif notices.get("power_changed") or not (before["discharging"] and after["discharging"]):
        problem = "external_power_or_status"
    elif None in (a, b) or not (0 < b <= a <= 5_000_000):
        problem = "charge_counter"
    elif a == b:
        # Equal endpoints can be a stuck or saturated gauge or a change
        # below its resolution. Do not count them as a valid zero-current run.
        problem = "charge_unchanged"
    report = dict(group="inconclusive" if problem else group, target=group, reason=problem,
                  before=before, after=after, elapsed_s=round(duration, 2),
                  suspend_delta=delta, notices=notices)
    if not problem:
        report["mean_ma"] = round((a - b) * 3.6 / duration, 2)
    return report


class Study:
    def __init__(self, root):
        self.root = Path(root)
        self.session = None
        self.reports = []
        self.reset()

    def reset(self):
        self.previous = self.awake_start = self.sleep_start = None
        self.notices = {}

    def sync(self):
        session = session_id(self.root)
        if session != self.session:
            reports = []
            if session:
                path = self.root / ("power-study-" + session + ".json")
                if path.exists():
                    try:
                        reports = sharing.read_json(path, limit=65536)
                    except sharing.SharingError as exc:
                        raise ValueError("invalid power study results") from exc
                    if not isinstance(reports, list) or len(reports) > LIMIT * len(GROUPS):
                        raise ValueError("invalid power study results")
                    if any(not isinstance(r, dict) or r.get("group") not in GROUPS or
                           not isinstance(r.get("after"), dict) or "utc" not in r["after"] for r in reports):
                        raise ValueError("invalid power study record")
            self.session, self.reports = session, reports
            self.reset()
            if session:
                try:
                    for idx, row in enumerate(reports):
                        self.publish(idx, row)
                except OSError:
                    self.session = None
                    raise
        return bool(session) and not all(self.full(g) for g in GROUPS[:2])

    def full(self, group):
        return sum(row["group"] == group for row in self.reports) >= LIMIT

    def publish(self, idx, report):
        name = f"incident-{self.session}p{idx}.jsonl"
        dest = self.root / name
        if dest.exists() or sharing.is_preserved(dest):
            return
        fd, tmp = tempfile.mkstemp(prefix=".study-", dir=self.root)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                marker = dict(event="observation_marker", source="automatic_power_study",
                              utc=report["after"]["utc"], incident=name)
                for row in (marker, dict(event="power_study", protocol=1, utc=marker["utc"], **report)):
                    stream.write(json.dumps(row, allow_nan=False) + "\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp, dest)
        finally:
            Path(tmp).unlink(missing_ok=True)

    def save(self, report):
        if self.full(report["group"]):
            return
        updated = self.reports + [report]
        try:
            sharing.write_json(self.root / ("power-study-" + self.session + ".json"), updated)
        except sharing.SharingError as exc:
            raise ValueError("invalid power study directory") from exc
        self.reports = updated
        try:
            self.publish(len(updated) - 1, report)
        except OSError:
            self.session = None  # reread the durable results and retry publishing
            raise

    def notice(self, sleeping, stamp):
        if not self.sync():
            return
        if sleeping:
            self.sleep_start = self.previous
            self.notices = {"sleep": stamp}
        else:
            self.notices["resume"] = stamp
        self.awake_start = None

    def observe(self, state):
        if not self.sync():
            return
        end = point(state)
        if end is None:
            self.awake_start = None
            return
        start = self.sleep_start or self.previous
        if self.notices:
            last_notice = self.notices.get("resume", self.notices.get("sleep"))
            # A pre-sleep worker may deliver its result after the resume signal.
            if end["boot"] < last_notice:
                return
        if self.previous and (not end["discharging"] or not self.previous["discharging"]
                or None in (end["charge_uah"], self.previous["charge_uah"])
                or end["charge_uah"] > self.previous["charge_uah"]
                or not (0 <= end["wall"] - self.previous["wall"] <= MAX_SAMPLE_GAP)
                or end["wifi"] != self.previous["wifi"]):
            self.awake_start = None
        if start:
            count_changed = (end["success"] != start["success"])
            gap = end["wall"] - start["wall"]
            # A notice can precede actual suspension. Wait for evidence or a
            # resume notification before consuming the pending pre-sleep sample.
            if "sleep" in self.notices and "resume" not in self.notices and not count_changed and gap <= MAX_SAMPLE_GAP:
                if not end["discharging"]:
                    self.notices["power_changed"] = True
                return
            if self.notices or count_changed or gap > MAX_SAMPLE_GAP:
                report = compare(start, end, "sleep_cycle", self.notices)
                if gap >= MIN_SECONDS or self.notices or count_changed:
                    self.save(report)
                self.reset()
        elif self.notices:
            self.reset()
        self.previous = end
        if not end["discharging"] or end["charge_uah"] is None or end["success"] is None:
            self.awake_start = None
            return
        start = self.awake_start
        if start and (end["wall"] < start["wall"] or end["charge_uah"] > start["charge_uah"]):
            start = None
        if start and end["wall"] - start["wall"] >= MIN_SECONDS:
            self.save(compare(start, end, "awake", {}))
            start = None
        self.awake_start = start or end
