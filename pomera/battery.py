"""Read Linux battery information on demand, without changing power settings.

The kernel defines capacity as 0..100 percent and charge/energy as distinct
units. Optional attributes may be absent; status is never inferred from an
AC adapter or from the remaining percentage.
https://docs.kernel.org/power/power_supply_class.html
https://www.kernel.org/doc/Documentation/ABI/testing/sysfs-class-power
"""
from dataclasses import dataclass
from pathlib import Path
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

    @property
    def text(self):
        value = self.percentage if self.percentage is not None else self.reference
        if value is None:
            remaining = "不明" if self.voltage_uv is not None else "取得できません"
        else:
            remaining = "99%超" if value == 100 and self.below_full else f"{value}%"
            if self.reference is not None:
                remaining = "参考" + remaining
        details = [self.note] if self.note else []
        if self.voltage_uv is not None:
            # Expose the reported voltage, not a guessed state of charge.
            # With two gauge warnings the menu must still fit at 120 DPI.
            prefix = "" if self.note else "電圧"
            details.append(f"{prefix}{self.voltage_uv / 1000000:.3f}V")
        if self.note and self.status == "Discharging":
            details.append("電池使用中")
        elif self.status == "Full" and (self.below_full or self.reference is not None):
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


def _reading(device, percentage, status, *, reference=None, note="", below_full=False):
    voltage = _read_number(device / "voltage_now") if percentage is None or note else None
    return BatteryReading(device.name, percentage,
                          status if status in _STATUS_LABELS else "Unknown",
                          voltage, reference, note, below_full)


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
    if ratio is None:
        invalid = now_text is not None and full_text is not None
        if capacity in (None, 100):
            energy_now = _read_number(device / "energy_now")
            energy_full = _read_number(device / "energy_full")
            energy = _ratio_percentage(energy_now, energy_full)
            if energy is not None:
                return _reading(device, None if conflict else energy, status,
                                reference=energy if conflict else None,
                                note="電流不整合" if conflict else "", below_full=energy_now < energy_full)
        notes = []
        if invalid:
            notes.append("電荷異常")
        if conflict:
            notes.append("電流不整合")
        if notes and capacity == 100:
            return _reading(device, None, status, reference=capacity, note="・".join(notes))
        return _reading(device, capacity, status, note="・".join(notes))
    # A positive offset can refill a discharging gauge. The driver may
    # clamp an overflowing counter to exactly full. Distinguish this from
    # both charge completion and an almost-full reading rounded to 100.
    at_limit = now == full and status == "Discharging"
    if conflict:
        note = "計測上限・電流不整合" if at_limit else "電流不整合"
        return _reading(device, None, status, reference=ratio, note=note, below_full=now < full)
    return _reading(device, ratio, status, note="計測上限" if at_limit else "", below_full=now < full)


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
