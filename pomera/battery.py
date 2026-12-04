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

    @property
    def text(self):
        remaining = f"{self.percentage}%" if self.percentage is not None else "取得できません"
        state = _STATUS_LABELS.get(self.status, _STATUS_LABELS["Unknown"])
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


def _read_number(path):
    value = _read_text(path)
    if value is None or not value.isdigit() or len(value) > 20:
        return None
    return int(value)


def _percentage(device):
    capacity = _read_number(device / "capacity")
    if capacity is not None and 0 <= capacity <= 100:
        return capacity
    for unit in ("energy", "charge"):
        now = _read_number(device / (unit + "_now"))
        full = _read_number(device / (unit + "_full"))
        if now is not None and full is not None and full > 0 and 0 <= now <= full:
            return (100 * now + full // 2) // full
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
        readings.append(BatteryReading(device.name, _percentage(device),
                                       status if status in _STATUS_LABELS else "Unknown"))
    return BatteryStatus(tuple(readings))
