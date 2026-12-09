#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-only
# Build on a Linux workstation. Never installs, flashes or writes to a device.
set -eu
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
base=$(pwd)
out=$(mktemp -d "$base/dm200-build.XXXXXXXX")
kernel=$out/linux
b=$out/obj
export ARCH=arm CROSS_COMPILE="${CROSS_COMPILE:-arm-linux-gnueabihf-}"
export KBUILD_BUILD_USER=pomera KBUILD_BUILD_HOST=dm200
export KBUILD_BUILD_TIMESTAMP='Wed Dec 9 12:00:00 UTC 2026'
commit=949ac8dac477f27f4ce4c8b85981f7296f12f64b
if [ -n "${KERNEL_TREE:-}" ]; then
    git -C "$KERNEL_TREE" worktree add --detach "$kernel" "$commit"
else
    git init -q "$kernel"
    git -C "$kernel" fetch --depth=1 https://github.com/ichinomoto/linux.git "$commit"
    git -C "$kernel" checkout -q --detach FETCH_HEAD
fi
test "$(git -C "$kernel" rev-parse HEAD)" = "$commit"
git -C "$kernel" apply --check "$here/standby.patch"
git -C "$kernel" apply "$here/standby.patch"
mkdir "$b"
cp "$here/kernel.config" "$b/.config"
cp "$here/initramfs.list" "$b/"
"${CROSS_COMPILE}gcc" -Wall -Wextra -Werror -std=gnu11 -Os -mcpu=cortex-a7 -mfpu=neon-vfpv4 -mfloat-abi=hard -c "$here/init.c" -o "$b/init.o"
"${CROSS_COMPILE}gcc" -static -s -Wl,--build-id=none "$b/init.o" -o "$b/init.bin"
qemu-arm -cpu cortex-a7 "$b/init.bin" --selftest
make -C "$kernel" O="$b" olddefconfig
make -C "$kernel" O="$b" -j"${JOBS:-4}" zImage rockchip/rk3128-pomera-dm200.dtb
python3 "$here/pack.py" "$b" "$out/DMTEST.BIN"
echo "Created $out/DMTEST.BIN"
