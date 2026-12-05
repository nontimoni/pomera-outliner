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

    @property
    def text(self):
        remaining = f"{self.percentage}%" if self.percentage is not None else "取得できません"
        state = _STATUS_LABELS.get(self.status, _STATUS_LABELS["Unknown"])
        if self.percentage is None and self.voltage_uv is not None:
            # Expose the reported voltage, not a guessed state of charge.
            details = f"電圧{self.voltage_uv / 1000000:.3f}V"
            if state != _STATUS_LABELS["Unknown"]:
                details += "・" + state
            return f"不明（{details}）"
        if self.percentage is None and state == _STATUS_LABELS["Unknown"]:
            return remaining
        return f"{remaining}（{state}）"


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


def _percentage(device, status=None):
    capacity = _read_number(device / "capacity")
    if capacity == 100 and _uses_rk818_charger(device):
        # RK818 reports positive current for charging, but Discharging when
        # external power is absent. A positive gauge offset can continually
        # refill the counter; the kernel then clamps it back to full. Do not
        # let that exact-full value bypass the over-capacity check below.
        # Recheck status to avoid flagging an observed plug-in transition.
        if status == "Discharging" and (_read_number(device / "current_now") or 0) > 0:
            if _read_text(device / "status") == "Discharging":
                return None
        # Older Pomera RK818 kernels expose a saved SOC as capacity; other
        # versions can clamp an overflowing charge counter to 100. Validate
        # this particular full reading against the live counter when both
        # attributes exist. Never turn a contradictory counter into 100%.
        # Do not override lower capacities: zero can be a shutdown warning.
        now = _read_text(device / "charge_now")
        full = _read_text(device / "charge_full")
        if now is not None and full is not None:
            return _ratio_percentage(_parse_number(now), _parse_number(full))
    if capacity is not None and 0 <= capacity <= 100:
        return capacity
    for unit in ("energy", "charge"):
        now = _read_number(device / (unit + "_now"))
        full = _read_number(device / (unit + "_full"))
        percentage = _ratio_percentage(now, full)
        if percentage is not None:
            return percentage
    return None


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
        percentage = _percentage(device, status)
        voltage = _read_number(device / "voltage_now") if percentage is None else None
        readings.append(BatteryReading(device.name, percentage,
                                       status if status in _STATUS_LABELS else "Unknown", voltage))
    return BatteryStatus(tuple(readings))
