# DM200 RAMTEST 01 の再ビルド

カーネルは [ichinomoto/linux のコミット 949ac8dac477f27f4ce4c8b85981f7296f12f64b](https://github.com/ichinomoto/linux/tree/949ac8dac477f27f4ce4c8b85981f7296f12f64b) を使用します。[対応するベースソースのアーカイブ](https://github.com/ichinomoto/linux/archive/949ac8dac477f27f4ce4c8b85981f7296f12f64b.tar.gz) と、このディレクトリの standby.patch、kernel.config、init.c、initramfs.list、build.sh、pack.py が再ビルド用のソースと設定です。システムにインストールする操作はありません。

Debian 13のx86-64環境でARM hard-float向けGCC 14、binutils、glibc 2.41、GNU make、bc、flex、bison、OpenSSL開発用ファイル、Python 3、device-tree-compiler、git、qemu-userが必要です。空の作業ディレクトリから `sh /path/to/src/build.sh` を実行します。カーネルの取得に時間がかかります。既に同じコミットを持つローカルの完全なGitツリーがあれば、環境変数 KERNEL_TREE で指定できます。ビルド後の表示にあるDMTEST.BINが出力です。コンパイラ、Git状態、時刻などによりサイズやハッシュが変わることがあります。配布版のバイト数を別ビルドに使わないでください。

DMTEST.BINは先頭が機器定義、1 MiB境界からがARM zImageです。組み込んだinitramfsに静的リンクした /init があります。SDイメージやファームウェア更新用ファイルではありません。pack.py は既存の出力の上書きを拒否します。

カーネルの利用条件はLinux-COPYING.txt、GPL-2.txt、Linux-syscall-noteを参照してください。変更部分と試験プログラムはGPL-2.0-onlyです。使用したglibcはDebianの [glibc 2.41-11](https://sources.debian.org/src/glibc/2.41-11/) 系です。glibc-copyright.txt、LGPL-2.1.txtと再リンク可能なinit.oを同梱しました。再リンクには `arm-linux-gnueabihf-gcc -static -s -Wl,--build-id=none init.o -o init.bin` を使えます。

## 検証内容

- GCCによるARMカーネル、DTB、試験プログラムのビルドに成功。git applyの逆適用チェックで差分の対応を確認。
- qemu-armのCortex-A7で計算と除外条件の自己テストに合格。誤ったMMC設定、試験マーカーのない機器定義、短く切れたzImage、古いinitramfsの検査でパッケージ作成を拒否。
- DMTEST.BIN内のDTBとカーネルがそれぞれビルドしたファイルと一致。パッケージから取り出したカーネルをQEMU virtで起動して /init の実行と機種判定を確認。QEMUはDM200のハードウェアを再現しないため、実機での通常起動や復帰の検証にはなりません。
