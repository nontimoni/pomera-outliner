#!/usr/bin/env python3
"""Compile and exercise the actual patched RK818 helpers with a fake regmap.

SPDX-License-Identifier: GPL-2.0-only
The extracted kernel helpers retain their upstream GPL-2.0-only license.
No device files or registers are accessed. All fixture values are synthetic.
"""
import argparse
from pathlib import Path
import re
import subprocess
import tempfile


def function(source, name):
    match = re.search(r"^static (?:int|bool) " + name + r"\(", source, re.M)
    if not match:
        raise ValueError("Missing patched function: " + name)
    opening = source.index("{", match.start())
    depth = 1
    cursor = opening + 1
    while depth:
        depth += (source[cursor] == "{") - (source[cursor] == "}")
        cursor += 1
    return source[match.start():cursor]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kernel_tree", type=Path, help="Patched Linux source tree")
    parser.add_argument("--cc", default="gcc", help="Host C compiler")
    args = parser.parse_args()
    source = (args.kernel_tree / "drivers/power/supply/rk818_charger.c").read_text()
    header = (args.kernel_tree / "include/linux/mfd/rk808.h").read_text()
    names = ("RK818_IOFFSET_REGH", "RK818_CAL_OFFSET_REGH", "RK818_POFFSET_REG",
             "RK818_DEFAULT_POFFSET", "RK818_DEFAULT_COFFSET", "RK818_MIN_COFFSET",
             "RK818_MAX_COFFSET", "RK818_LOW_VOLTAGE_MARGIN_UV", "RK818_GAUGE_CORRECTION_MS")
    definitions = []
    for name in names:
        match = re.search(r"^#define " + name + r"\s+[^\n]+", source + "\n" + header, re.M)
        if not match:
            raise ValueError("Missing definition: " + name)
        definitions.append(match.group())
    harness = Path(__file__).with_name("rk818_harness.c").read_text()
    parts = harness.split("/* INSERT_PATCHED_FUNCTIONS */")
    if len(parts) != 2:
        raise ValueError("Invalid test harness")
    code = "\n".join(definitions) + "\n" + parts[0] + "\n"
    for name in ("rk818_read_be16", "rk818_calibrate_current", "rk818_check_low_voltage"):
        code += function(source, name) + "\n"
    code += parts[1]
    with tempfile.TemporaryDirectory(prefix="rk818-test-") as directory:
        c_file = Path(directory) / "test.c"
        binary = Path(directory) / "test"
        c_file.write_text(code)
        subprocess.run([args.cc, "-std=c11", "-Wall", "-Wextra", "-Werror",
                        "-fsanitize=undefined,address", "-g", str(c_file), "-o", str(binary)], check=True)
        subprocess.run([str(binary)], check=True)


if __name__ == "__main__":
    main()
