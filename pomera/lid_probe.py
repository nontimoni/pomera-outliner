"""One read-only DM200 lid check, run outside the editor's event loop."""
from pathlib import Path
import subprocess
import time


UPOWER = "org.freedesktop.UPower"
LOGIN = "org.freedesktop.login1"


def _now():
    # A probe frozen across suspend must not return a stale closed reading.
    if hasattr(time, "CLOCK_BOOTTIME"):
        return time.clock_gettime(time.CLOCK_BOOTTIME)
    return time.monotonic()


def _booleans(deadline, *command):
    remaining = deadline - _now()
    if remaining <= 0:
        raise TimeoutError
    result = subprocess.run(
        ["/usr/bin/busctl", "--system", "--no-pager", "--auto-start=no",
         "--allow-interactive-authorization=no", "--timeout=1s", *command],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        timeout=min(1.0, remaining), check=True)
    values = {b"b true": True, b"b false": False}
    return tuple(values[line] for line in result.stdout.splitlines())


def _power(supplies):
    def read(name):
        try:
            return (supplies / name).read_bytes().strip()
        except OSError:
            return None

    sources = read("AC/online"), read("USB/online")
    if b"1" in sources:
        return "external"
    if (sources == (b"0", b"0") and read("BATTERY/present") == b"1"
            and read("BATTERY/status") == b"Discharging"):
        return "battery"
    return "unknown"


def probe(sys_root=Path("/sys")):
    """Only 'closed' allows the caller to consider an extra sleep request."""
    try:
        deadline = _now() + 2.0
        if (sys_root / "firmware/devicetree/base/model").read_bytes() != b"King Jim Pomera DM200\0":
            return "unknown"
        # Check ownership first to avoid starting UPower on a logind-only system.
        running, = _booleans(deadline, "call", "org.freedesktop.DBus",
                             "/org/freedesktop/DBus", "org.freedesktop.DBus",
                             "NameHasOwner", "s", UPOWER)
        if running:
            upower_closed, = _booleans(deadline, "get-property", UPOWER,
                                        "/org/freedesktop/UPower", UPOWER, "LidIsClosed")
        power = _power(sys_root / "class/power_supply")
        closed, preparing = _booleans(deadline, "get-property", LOGIN,
                                      "/org/freedesktop/login1", LOGIN + ".Manager",
                                      "LidClosed", "PreparingForSleep")
        if _now() >= deadline or (running and upower_closed != closed):
            return "unknown"
        if not closed:
            return "open"
        if power != "battery":
            return power
        return "preparing" if preparing else "closed"
    except (OSError, subprocess.SubprocessError, KeyError, ValueError):
        # Includes missing properties, wrong D-Bus types and extra/missing lines.
        return "unknown"


if __name__ == "__main__":
    print(probe())
