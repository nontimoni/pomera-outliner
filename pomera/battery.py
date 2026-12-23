"""Read Linux battery information on demand, without changing power settings.

The kernel defines capacity as 0..100 percent and charge/energy as distinct
units. Optional attributes may be absent; status is never inferred from an
AC adapter or from the remaining percentage.
https://docs.kernel.org/power/power_supply_class.html
https://www.kernel.org/doc/Documentation/ABI/testing/sysfs-class-power
"""
from dataclasses import dataclass
from pathlib import Path
import struct
import sys
from typing import Optional, Tuple


_STATUS_LABELS = {
    "Charging": "充電中",
    "Discharging": "バッテリー使用中",
    "Full": "満充電",
    "Not charging": "充電していません",
    "Unknown": "状態不明",
}


@dataclass(frozen=True)
class BatteryReading:
    name: str
    percentage: Optional[int]
    status: str = "Unknown"
    voltage_uv: Optional[int] = None
    # A conflicting gauge can still provide a reference value. Do not put
    # an unverified 100 into percentage or label it a confirmed full charge.
    reference: Optional[int] = None
    note: str = ""
    below_full: bool = False
    voltage_hint: str = ""

    @property
    def text(self):
        if self.voltage_hint:
            return f"電圧目安 {self.voltage_hint}（{self.voltage_uv / 1000000:.3f}V・電池使用中）"
        value = self.percentage if self.percentage is not None else self.reference
        if value is None and self.note:
            remaining = self.note
        elif value is None:
            remaining = "不明" if self.voltage_uv is not None else "取得できません"
        else:
            remaining = "99%超" if value == 100 and self.below_full else f"{value}%"
            if self.reference is not None:
                remaining = "参考" + remaining
        details = [self.note] if self.note and value is not None else []
        if self.voltage_uv is not None:
            # Expose the reported voltage, not a guessed state of charge.
            # With two gauge warnings the menu must still fit at 120 DPI.
            prefix = "" if self.note else "電圧"
            details.append(f"{prefix}{self.voltage_uv / 1000000:.3f}V")
        if self.note and self.status == "Discharging":
            details.append("電池使用中")
        elif self.status == "Full" and (self.below_full or self.reference is not None
                                        or (self.note and self.percentage is None)):
            details.append("充電終了")
        elif self.status != "Unknown" or value is not None:
            details.append(_STATUS_LABELS.get(self.status, _STATUS_LABELS["Unknown"]))
        return remaining + ("（" + "・".join(details) + "）" if details else "")


@dataclass(frozen=True)
class BatteryStatus:
    batteries: Tuple[BatteryReading, ...] = ()
    supported: bool = True

    @property
    def menu_text(self):
        prefix = "バッテリー残量："
        if not self.supported:
            return prefix + "未対応"
        if not self.batteries:
            return prefix + "取得できません"
        if len(self.batteries) == 1:
            return prefix + self.batteries[0].text
        # Percentages from batteries with different capacities must not be
        # averaged. Keep every system battery visible, even an unreadable one.
        return prefix + " ／ ".join(f"{battery.name} {battery.text}" for battery in self.batteries)


def _read_text(path):
    try:
        return path.read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        return None


def _parse_number(value):
    if value is None or not value.isdigit() or len(value) > 20:
        return None
    return int(value)


def _read_number(path):
    return _parse_number(_read_text(path))


def _ratio_percentage(now, full):
    if now is not None and full is not None and full > 0 and 0 <= now <= full:
        return (100 * now + full // 2) // full
    return None


def _uses_rk818_charger(device):
    # Match the bound driver, not the generic supply name "BATTERY".
    try:
        return (device / "device" / "driver").resolve(strict=True).name == "rk818-charger"
    except (OSError, RuntimeError):
        return False


def _dm200_voltage_hint(device, voltage):
    """Compare terminal voltage with this DM200's own 20 °C OCV table.

    A loaded voltage is not an open-circuit measurement. Keep this coarse
    hint out of the charge counter, confirmed percentage and power study.
    """
    supplies = device.parent
    if voltage is None or supplies.parts[-2:] != ("class", "power_supply"):
        return ""
    tree = supplies.parent.parent / "firmware/devicetree/base"
    battery = tree / "battery"
    try:
        if (b"kingjim,pomera-dm200" not in (tree / "compatible").read_bytes().split(b"\0")
                or b"simple-battery" not in (battery / "compatible").read_bytes().split(b"\0")
                or (battery / "ocv-capacity-celsius").read_bytes() != struct.pack(">I", 20)):
            return ""
        raw = (battery / "ocv-capacity-table-0").read_bytes()
    except OSError:
        return ""
    if not 3 * 8 <= len(raw) <= 101 * 8 or len(raw) % 8:
        return ""
    points = list(struct.iter_unpack(">II", raw))
    if (points[0][1] != 100 or points[-1][1] != 0
            or not 2500000 <= points[-1][0] <= voltage <= points[0][0] <= 4500000
            or any(v1 <= v2 or p1 <= p2 for (v1, p1), (v2, p2) in zip(points, points[1:]))):
        return ""
    for (upper, high), (lower, low) in zip(points, points[1:]):
        if voltage >= lower:
            percent = low + (high - low) * (voltage - lower) / (upper - lower)
            if percent < 10:
                return "10%未満"
            if percent >= 90:
                return "90%以上"
            return f"約{int((percent + 5) // 10) * 10}%"
    return ""


def _reading(device, percentage, status, *, reference=None, note="", below_full=False):
    voltage = _read_number(device / "voltage_now") if percentage is None or note else None
    return BatteryReading(device.name, percentage,
                          status if status in _STATUS_LABELS else "Unknown",
                          voltage, reference, note, below_full)


def _unreliable_limit(device, status, note):
    voltage = _read_number(device / "voltage_now")
    hint = ""
    if (status == "Discharging" and _read_text(device / "present") == "1"
            and all(_read_text(device.parent / source / "online") == "0"
                    for source in ("AC", "USB"))):
        hint = _dm200_voltage_hint(device, voltage)
    return BatteryReading(device.name, None, status if status in _STATUS_LABELS else "Unknown",
                          voltage, note=note, voltage_hint=hint)


def _rk818_reading(device, capacity, status):
    # Some DM200 kernels return the saved SOC register at *any* percentage.
    # Use fresh, same-unit counters for known states.
    now_text = _read_text(device / "charge_now")
    full_text = _read_text(device / "charge_full")
    now, full = _parse_number(now_text), _parse_number(full_text)
    ratio = _ratio_percentage(now, full)
    # Only a positive current conflicts with Discharging. Negative readings
    # and absent readings are never interpreted as positive values.
    current = _read_number(device / "current_now")
    # A cable change during the sysfs reads must update both the consistency
    # check and the displayed state, rather than retaining the first state.
    status = _read_text(device / "status") or status
    conflict = status == "Discharging" and current is not None and current > 0
    # Never promote a lower warning using a saturated or contradictory gauge.
    if capacity is not None and capacity < 100:
        if conflict or (now == full and ratio is not None and status != "Full"):
            return _reading(device, capacity, status, note="電流不整合" if conflict else "計測上限")
        if status not in ("Charging", "Discharging", "Full", "Not charging"):
            return _reading(device, capacity, status)
    # A saturated RK818 can feed the very same 100 into both capacity
    # and charge_now. Never recycle it as a second, "reference" reading.
    at_limit = ratio == 100 and (now == full or conflict) and status != "Full"
    if ratio is None or at_limit:
        invalid = ratio is None and now_text is not None and full_text is not None
        if capacity in (None, 100):
            energy_now = _read_number(device / "energy_now")
            energy_full = _read_number(device / "energy_full")
            energy = _ratio_percentage(energy_now, energy_full)
            if energy is not None and (energy < 100 or (status == "Full" and not invalid)):
                return _reading(device, None if conflict else energy, status,
                                reference=energy if conflict else None,
                                note="電流不整合" if conflict else "", below_full=energy_now < energy_full)
        notes = []
        if at_limit:
            notes.append("計測上限")
        elif invalid:
            notes.append("電荷異常")
        if conflict:
            notes.append("電流不整合")
        if capacity == 100 and not notes and status != "Full":
            notes.append("計測上限")
        if capacity in (None, 100) and notes:
            return _unreliable_limit(device, status, "・".join(notes))
        return _reading(device, capacity, status, note="・".join(notes))
    if conflict:
        return _reading(device, None, status, reference=ratio, note="電流不整合", below_full=now < full)
    return _reading(device, ratio, status, below_full=now < full)


def read_battery_status(root=Path("/sys/class/power_supply"), platform=None):
    """Return one fresh, read-only snapshot suitable for a menu label.

    Only Battery supplies are considered; peripherals (scope=Device) and
    explicitly absent batteries are excluded. Missing optional scope/present
    attributes do not prevent reading older drivers. Failed reads remain
    unknown instead of becoming 0%. No result is cached between calls.
    """
    platform = sys.platform if platform is None else platform
    if not platform.startswith("linux"):
        return BatteryStatus(supported=False)
    try:
        devices = sorted(Path(root).iterdir(), key=lambda device: device.name)
    except OSError:
        return BatteryStatus()
    readings = []
    for device in devices:
        if _read_text(device / "type") != "Battery":
            continue
        if _read_text(device / "scope") == "Device" or _read_text(device / "present") == "0":
            continue
        status = _read_text(device / "status")
        percentage = _read_number(device / "capacity")
        if percentage is not None and percentage > 100:
            percentage = None
        # A reported 0% can be an imminent low-voltage shutdown warning.
        if percentage != 0 and _uses_rk818_charger(device):
            readings.append(_rk818_reading(device, percentage, status))
            continue
        if percentage is None:
            for unit in ("energy", "charge"):
                percentage = _ratio_percentage(_read_number(device / (unit + "_now")),
                                               _read_number(device / (unit + "_full")))
                if percentage is not None:
                    break
        readings.append(_reading(device, percentage, status))
    return BatteryStatus(tuple(readings))
