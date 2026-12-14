#!/bin/sh
# Run on a separate Linux build host with the documented dependencies.
set -eu
: "${SOURCE:?Set SOURCE to Linux source at 949ac8dac477f27f4ce4c8b85981f7296f12f64b}"
: "${OUT:?Set OUT to a new absolute output directory}"
case "$OUT" in /*) ;; *) echo 'OUT must be absolute' >&2; exit 1;; esac
[ ! -e "$OUT" ] || { echo 'Use a new OUT directory' >&2; exit 1; }
export ARCH=arm CROSS_COMPILE=${CROSS_COMPILE:-arm-linux-gnueabihf-}
export KBUILD_BUILD_USER=pomera-diag KBUILD_BUILD_HOST=isolated-build
export KBUILD_BUILD_TIMESTAMP='Fri Dec 11 00:00:00 UTC 2026'
export KBUILD_BUILD_VERSION=1
make -C "$SOURCE" O="$OUT" dm200_defconfig
cp "$OUT/.config" "$OUT/baseline.config"
"$SOURCE/scripts/config" --file "$OUT/.config" --enable HIST_TRIGGERS --enable IKCONFIG \
 --enable IKCONFIG_PROC --set-str LOCALVERSION '-pomera-diag1' --disable LOCALVERSION_AUTO
make -C "$SOURCE" O="$OUT" olddefconfig
make -C "$SOURCE" O="$OUT" -j"${JOBS:-8}" zImage rockchip/rk3128-pomera-dm200.dtb modules
python3 "$SOURCE/mkkrnlimg.py" "$OUT/arch/arm/boot/zImage" "$OUT/kernel_dm200.img"
python3 "$SOURCE/mkkrnlimg.py" --verify "$OUT/kernel_dm200.img" "$OUT/arch/arm/boot/zImage"
python3 "$SOURCE/mkresource.py" "$OUT/arch/arm/boot/dts/rockchip/rk3128-pomera-dm200.dtb" "$OUT/resource_dm200.img"
make -C "$SOURCE" O="$OUT" INSTALL_MOD_PATH="$OUT/modules-stage" INSTALL_MOD_STRIP=1 modules_install
