#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""One-file staging tool for the DM200 RAM-only sleep test. No boot settings."""
import os
import sys
import stat
import hashlib
import ctypes
import secrets
import subprocess
import zipfile
from pathlib import Path

EXPECTED = "843e093eb426f4ecb288e50397773cc9649d1f37b912cf102568fd4381e00678"
SIZE = 3896624
TARGET = "DMTEST.BIN"
SD = "/dev/mmcblk1p1"
ROOT = "/dev/mmcblk1p2"
DEST = "/mnt/sd"
class Stop(Exception):
    pass

def require(flag, reason):
    if not flag:
        raise Stop(reason)

def verified_payload():
    with zipfile.ZipFile(sys.argv[0]) as bundle:
        matches = [e for e in bundle.infolist() if e.filename == TARGET]
        require(len(matches)==1 and matches[0].file_size==SIZE, "試験ファイルの容量が一致しません。")
        data = bundle.read(matches[0])
    require(hashlib.sha256(data).hexdigest()==EXPECTED, "試験ファイルが破損しています。")
    return data

def dev_number(path):
    st = os.stat(path)
    require(stat.S_ISBLK(st.st_mode), "想定するSDの構成を確認できません。")
    return f"{os.major(st.st_rdev)}:{os.minor(st.st_rdev)}"

def volumes():
    with open('/proc/self/mountinfo',encoding='utf8',errors='replace') as f:
        return [row.split() for row in f]

def inspect(rows, rootdev, partdev):
    root = [r for r in rows if r[4]=='/']
    require(len(root)==1 and root[0][2]==rootdev and root[0][3]=='/', "通常のSD起動を確認できません。")
    existing = [r for r in rows if r[4]==DEST or r[2]==partdev]
    if not existing: return None
    require(len(existing)==1, "SDのマウント先が複数あります。")
    m=existing[0]
    require(m[4]==DEST and m[2]==partdev and m[3]=='/' and m[m.index('-')+1]=='vfat'
            and 'rw' in m[5].split(','), "SDの区画、マウント先、形式、書き込み権限を確認できません。")
    return m[0]

def validate_file(dfd,name):
    fd=os.open(name,os.O_RDONLY|os.O_NONBLOCK|os.O_NOFOLLOW,dir_fd=dfd)
    with os.fdopen(fd,'rb') as f:
        st=os.fstat(fd)
        require(stat.S_ISREG(st.st_mode) and st.st_size==SIZE and
                hashlib.sha256(f.read(SIZE+1)).hexdigest()==EXPECTED,
                "ファイルの照合に失敗しました。既存のファイルは上書きしません。")

def stage(dfd,data):
    require(len(data)==SIZE and hashlib.sha256(data).hexdigest()==EXPECTED, "転送前の照合に失敗しました。")
    same=[name for name in os.listdir(dfd) if name.casefold()==TARGET.casefold()]
    if same:
        require(len(same)==1, "同名ファイルが複数あります。")
        validate_file(dfd,same[0])
        return False
    fs=os.fstatvfs(dfd)
    require(fs.f_bavail*fs.f_frsize >= SIZE+1048576, "SDの空き容量が不足しています。")
    libc=ctypes.CDLL(None,use_errno=True)
    rename=getattr(libc,"renameat2",None)
    require(rename is not None, "上書きを防ぐ機能が使えません。")
    rename.argtypes=[ctypes.c_int,ctypes.c_char_p,ctypes.c_int,ctypes.c_char_p,ctypes.c_uint]
    rename.restype=ctypes.c_int
    tmp="T"+secrets.token_hex(3).upper()+".TMP"
    fd=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=dfd)
    moved=False
    try:
        with os.fdopen(fd,"wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        validate_file(dfd,tmp)
        if rename(dfd,tmp.encode(),dfd,TARGET.encode(),1): # RENAME_NOREPLACE
            code=ctypes.get_errno()
            raise OSError(code,os.strerror(code))
        moved=True
        os.fsync(dfd)
        validate_file(dfd,TARGET)
        return True
    finally:
        if not moved:
            try: os.unlink(tmp,dir_fd=dfd)
            except FileNotFoundError: pass

def main():
    require(os.geteuid()!=0, "sudoを付けずに python3 -I dm.pyz で実行してください。")
    data=verified_payload()
    require(Path('/sys/firmware/devicetree/base/model').read_bytes().rstrip(b'\0')==b'King Jim Pomera DM200',
            "DM200専用です。")
    require(os.path.isdir(DEST) and os.path.realpath(DEST)==DEST,"通常の /mnt/sd が見つかりません。")
    rootdev,partdev=dev_number(ROOT),dev_number(SD)
    current=inspect(volumes(),rootdev,partdev)
    print("DM200 試験版01　ファイルの照合が完了しました。")
    print("追加先は /mnt/sd/DMTEST.BIN です。通常の起動設定は変更しません。")
    if not current: print("SDを一時的にマウントします。必要な場合だけLinuxのパスワードを入力してください。")
    require(input("配置するには y を入力してEnter > ").strip().lower()=='y',"中止しました。")
    own=None
    try:
        if not current:
            require(inspect(volumes(),rootdev,partdev) is None,"マウント状態が変わりました。")
            opts=f"nodev,nosuid,noexec,rw,uid={os.getuid()},gid={os.getgid()},umask=0077"
            subprocess.run(['/usr/bin/sudo','/usr/bin/mount','-t','vfat','-o',opts,SD,DEST],check=True)
            own=inspect(volumes(),rootdev,partdev)
            current=own
        require(current is not None and inspect(volumes(),rootdev,partdev)==current,"マウント状態を確認できません。")
        dfd=os.open(DEST,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        try:
            info=Path(f'/proc/self/fdinfo/{dfd}').read_text().splitlines()
            require(any(row.split()==['mnt_id:',current] for row in info),"SDの接続状態が変わりました。")
            changed=stage(dfd,data)
        finally:
            os.close(dfd)
    finally:
        if own is not None:
            require(inspect(volumes(),rootdev,partdev)==own,"マウント状態が変わりました。取り外しは行っていません。")
            subprocess.run(['/usr/bin/sudo','/usr/bin/umount',DEST],check=True)
    print("配置完了・照合OK" if changed else "同じ試験版が配置済みです。照合OK")
    print("通常起動はそのままです。原稿を保存し、手順書に沿って次回だけ手動で起動してください。")

if __name__=="__main__":
    try: main()
    except (Stop, OSError, EOFError, KeyboardInterrupt, subprocess.CalledProcessError,zipfile.BadZipFile) as e:
        print("処理を停止しました。試験版を起動せず、この画面を確認してください。",e,file=sys.stderr)
        sys.exit(1)
