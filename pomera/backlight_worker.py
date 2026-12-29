"""Perform one LCD backlight operation outside the editor's GUI process.

This file also runs directly by absolute path, with no package imports or Qt.
It uses only the caller's existing permissions and never changes power policy.
"""
import argparse
import fcntl
import json
from pathlib import Path
import select
import sys
import time


POMERA_MINIMUM = 41
MANUAL_STEP_PERCENT = 5


def stepped_value(current, maximum, delta_percent, minimum):
    if type(delta_percent) is not int or not -100 <= delta_percent <= 100:
        raise ValueError("明るさの増減は-100〜100の整数で指定してください。")
    if not (1 <= minimum <= maximum and 0 <= current <= maximum):
        raise ValueError("明るさの範囲が不正です。")
    if delta_percent == 0:
        return current
    if abs(delta_percent) == MANUAL_STEP_PERCENT and maximum >= 100:
        # Match the controller's rounded percentage. Adding 13/255 on every
        # press would turn four steps from 50% into 71% instead of 70%.
        percent = round(current * 100 / maximum) + delta_percent
        return max(minimum, min(maximum, (maximum * percent + 50) // 100))
    step = max(1, (maximum * abs(delta_percent) + 50) // 100)
    return max(minimum, min(maximum, current + (step if delta_percent > 0 else -step)))


def find_backlight(root):
    """Reject ambiguous devices instead of touching an arbitrary display."""
    candidates = [path for path in Path(root).glob("*")
                  if (path / "brightness").is_file() and (path / "max_brightness").is_file()]
    if len(candidates) != 1:
        raise OSError("LCDの明るさ調整先を一つに特定できません。")
    return candidates[0]


def _update_direct(root, target_value):
    device = find_backlight(root)
    maximum = int((device / "max_brightness").read_text(encoding="ascii").strip())
    if not 1 <= maximum <= 2147483647:
        raise ValueError("明るさの上限が不正です。")
    minimum = (min(POMERA_MINIMUM, maximum) if device.name == "backlight"
               else max(1, (maximum + 9) // 10))
    path = device / "brightness"
    with path.open("r", encoding="ascii") as locked:
        # Cooperate with the image's existing backlight command without waiting
        # for another writer. Kernel sysfs reads/writes may still block here,
        # which is why this operation belongs in a separate process.
        fcntl.flock(locked, fcntl.LOCK_EX | fcntl.LOCK_NB)
        current = int(locked.read().strip())
        if not 0 <= current <= maximum:
            raise ValueError("明るさの現在値が不正です。")
        target = target_value(current, maximum, minimum, device.name == "backlight")
        if target != current:
            with path.open("w", encoding="ascii") as destination:
                destination.write(str(target) + "\n")
    return target, maximum


def adjust_direct(root, delta_percent):
    def target(current, maximum, minimum, pomera):
        if pomera and delta_percent < 0 and current <= minimum:
            return 0
        return stepped_value(current, maximum, delta_percent, minimum)
    return _update_direct(root, target)


def wake_value(current, maximum, minimum, *, was_blank=False, preferred=None):
    """Use the last successful manual setting on the same brightness scale."""
    if preferred is not None and not was_blank:
        level, upper = preferred
        if upper == maximum and minimum <= level <= maximum:
            return level
    if was_blank or current == 0:
        return max(minimum, (maximum + 1) // 2)
    return current


def restore_direct(root, *, was_blank=False, preferred=None):
    def target(current, maximum, minimum, pomera):
        return wake_value(current, maximum, minimum, was_blank=was_blank,
                          preferred=preferred if pomera else None)
    return _update_direct(root, target)


def _on_dm200_battery(root):
    supplies = root.parent / "power_supply"
    tree = root.parent.parent / "firmware/devicetree/base"
    if b"kingjim,pomera-dm200" not in (tree / "compatible").read_bytes().split(b"\0"):
        return False
    # Do not rely on a percentage or a stuck charge counter for this decision.
    for field, expected in (("AC/online", "0"), ("USB/online", "0"),
                            ("BATTERY/present", "1"), ("BATTERY/status", "Discharging")):
        if (supplies / field).read_text(encoding="ascii").strip() != expected:
            return False
    return True


def dim_while_closed(root, control):
    """Keep a closed DM200 at the visible minimum until the editor closes the pipe."""
    root = Path(root)
    if not _on_dm200_battery(root):
        return

    original = None

    def dim(current, maximum, minimum, pomera):
        nonlocal original
        if not pomera or maximum != 255 or current <= minimum:
            return current
        if select.select([control], [], [], 0)[0]:
            # The lid may already have reopened while this worker was starting.
            return current
        original = current
        return minimum

    dimmed, upper = _update_direct(root, dim)
    if original is None:
        return

    def restore(current, maximum, minimum, pomera):
        # An external brightness adjustment, including blanking, takes priority.
        return original if pomera and maximum == upper and current == dimmed else current

    try:
        # No timer or lock held while closed. EOF also covers an editor crash.
        control.read(1)
    finally:
        for attempt in range(3):
            try:
                _update_direct(root, restore)
                break
            except BlockingIOError:
                if attempt == 2:
                    raise
                time.sleep(0.05)


def main(arguments=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--change", type=int)
    action.add_argument("--restore", action="store_true")
    action.add_argument("--lid-dim", action="store_true")
    restore = parser.add_mutually_exclusive_group()
    restore.add_argument("--was-blank", action="store_true")
    restore.add_argument("--preferred", type=int, nargs=2, metavar=("LEVEL", "MAXIMUM"))
    args = parser.parse_args(arguments)
    if (args.was_blank or args.preferred is not None) and not args.restore:
        parser.error("--was-blank and --preferred require --restore")
    try:
        if args.lid_dim:
            dim_while_closed(args.root, sys.stdin.buffer)
            return 0
        if args.restore:
            value, maximum = restore_direct(args.root, was_blank=args.was_blank,
                                            preferred=args.preferred)
        else:
            if not -100 <= args.change <= 100:
                raise ValueError("明るさの増減は-100〜100の整数で指定してください。")
            value, maximum = adjust_direct(args.root, args.change)
    except (OSError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 1
    print(json.dumps({"value": value, "maximum": maximum}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
