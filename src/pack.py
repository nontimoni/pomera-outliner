#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Create a RAM load file. This never opens a raw device or a partition."""
from pathlib import Path
import sys, hashlib, struct, subprocess, tempfile
def check(ok, reason):
    if not ok: raise ValueError(reason)
def pack(outdir, destination):
    b=Path(outdir)
    z=(b/'arch/arm/boot/zImage').read_bytes()
    dt=b/'arch/arm/boot/dts/rockchip/rk3128-pomera-dm200.dtb'
    d=dt.read_bytes()
    c=(b/'.config').read_text().splitlines()
    for key in ('MMC','HIBERNATION','MODULES','MTD','SCSI','EXT4_FS','VFAT_FS'):
        check('# CONFIG_'+key+' is not set' in c,key)
    for key in ('ARCH_ROCKCHIP','SMP','SUSPEND','PM_SLEEP_SMP','HOTPLUG_CPU','CMDLINE_FORCE','KEYBOARD_TC3589X','KEYBOARD_GPIO','INPUT_EVDEV','RTC_DRV_RK808','CHARGER_RK818','DRM_ROCKCHIP','ROCKCHIP_LVDS','DRM_PANEL_LVDS','DRM_FBDEV_EMULATION','FB_DEVICE','FRAMEBUFFER_CONSOLE','PWM_ROCKCHIP','BACKLIGHT_PWM','ARM_ARCH_TIMER','BLK_DEV_INITRD','TIMERFD','AUTO_ZRELADDR','VT_CONSOLE','DEVTMPFS'):
        check('CONFIG_'+key+'=y' in c,key)
    args=next(x for x in c if x.startswith('CONFIG_CMDLINE='))
    check('rdinit=/init ' in args and 'noresume' in args and 'mmcblk' not in args,'cmdline')
    check(struct.unpack_from('>II',d)==(0xd00dfeed,len(d)) and len(d)<1024**2,'FDT')
    def prop(node,key):
        return subprocess.check_output(['fdtget','-t','s',str(dt),node,key],text=True).strip()
    check(prop('/','model')=='King Jim Pomera DM200','model')
    check(prop('/','compatible')=='kingjim,pomera-dm200 rockchip,rk3128','compatible')
    check('kingjim,ram-standby-test' in subprocess.check_output(['fdtget','-p',str(dt),'/'],text=True).splitlines(),'guard')
    for a in ('10214000','10218000','1021c000'):
        check(prop('/mmc@'+a,'status')=='disabled','MMC DT')
    magic,start,end=struct.unpack_from('<III',z,0x24)
    check(magic==0x016f2818 and end-start==len(z) and 0<len(z)<32*1024**2,'zImage')
    check((b/'init.bin').read_bytes() in (b/'usr/initramfs_data.cpio').read_bytes(),'stale init')
    data=d.ljust(1024**2,b'\0')+z
    dest=Path(destination)
    check(not dest.exists(),'refusing to replace an existing file')
    with dest.open('xb') as f: f.write(data)
    print(len(data),'bytes, SHA256', hashlib.sha256(data).hexdigest())
if __name__=='__main__':
    pack(sys.argv[1],sys.argv[2])
