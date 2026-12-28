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
LID_CLOSED = b"L"


def stepped_value(current, maximum, delta_percent, minimum):
    if type(delta_percent) is not int or not -100 <= delta_percent <= 100:
        raise ValueError("明るさの増減は-100〜100の整数で指定してください。")
    if not (1 <= minimum <= maximum and 0 <= current <= maximum):
        raise ValueError("明るさの範囲が不正です。")
    if delta_percent == 0:
        return current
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


def restore_direct(root, *, was_blank=False):
    def target(current, maximum, minimum, pomera):
        return max(minimum, (maximum + 1) // 2) if was_blank or current == 0 else current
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


def dim_until_input(root, control, *, lid=False):
    """Hold one temporary reduction until EOF, even if idle becomes lid-closed."""
    root = Path(root)
    if not _on_dm200_battery(root):
        return

    original = dimmed = None

    def dim(current, maximum, minimum, pomera):
        nonlocal original, lid
        if (not pomera or maximum != 255 or current <= minimum
                or (dimmed is not None and current != dimmed)):
            # Do not take ownership of a level set by another writer.
            original = None
            return current
        if select.select([control], [], [], 0)[0]:
            # The lid can close while the idle worker is still starting.
            if lid or control.read(1) != LID_CLOSED or select.select([control], [], [], 0)[0]:
                return current
            lid = True
        if original is None:
            original = current
        return minimum if lid else max(minimum, (current + 1) // 2)

    dimmed, upper = _update_direct(root, dim)
    if original is None:
        return

    def restore(current, maximum, minimum, pomera):
        # An external brightness adjustment, including blanking, takes priority.
        return original if pomera and maximum == upper and current == dimmed else current

    try:
        # No timer or lock held while idle. EOF also covers an editor crash.
        if control.read(1) == LID_CLOSED and not lid:
            lid = True
            if dimmed > POMERA_MINIMUM:
                try:
                    if _on_dm200_battery(root):
                        dimmed, _ = _update_direct(root, dim)
                except (OSError, ValueError):
                    # Keep the earlier reduction until input or lid opening.
                    pass
            control.read(1)
    finally:
        if original is not None:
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
    action.add_argument("--idle-dim", action="store_true")
    action.add_argument("--lid-dim", action="store_true")
    parser.add_argument("--was-blank", action="store_true")
    args = parser.parse_args(arguments)
    if args.was_blank and not args.restore:
        parser.error("--was-blank requires --restore")
    try:
        if args.idle_dim or args.lid_dim:
            dim_until_input(args.root, sys.stdin.buffer, lid=args.lid_dim)
            return 0
        if args.restore:
            value, maximum = restore_direct(args.root, was_blank=args.was_blank)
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
