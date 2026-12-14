# DM200 の一回起動試験用 Linux

Pomera DM200（SD起動）の休止中に、タイマーなどの呼び出し回数を集計するための試験ビルドです。実機起動・復帰や電池持ちの改善は未確認です。通常起動領域への書き込みには使えません。DM250、DM250USには使わないでください。

- 版名は `6.18.63-pomera-diag1`。変更箇所は [設定の差分](config-changes.txt) を参照してください。カーネルソースへの変更はありません。
- [完全な対応ソースのダウンロード](https://github.com/ichinomoto/linux/archive/949ac8dac477f27f4ce4c8b85981f7296f12f64b.tar.gz) と、同じコミットを指す [linux](linux) サブモジュールを用意しています。設定、生成スクリプト、[ライセンス](COPYING) はこのブランチに含まれます。
- `diag1.part0` から `diag1.part5` は順番に連結すると単一の gzip 圧縮 tar になります。連結時の SHA-256 は `e9378c7a2edce1470e20525834bfd5c98a3d3e9061e005809eb02f556983060c` です。`zImage` と、この版専用のモジュールおよび依存索引のみを収録しました。起動引数、機種固有の情報、利用者の記録は含みません。

## ソースと再生成

[固定コミット](https://github.com/ichinomoto/linux/tree/949ac8dac477f27f4ce4c8b85981f7296f12f64b) のソース一式を取得し、別の Linux ビルド機で次を実行します。ARM GNU クロスコンパイラ、ホストのビルドツール、flex、bison、bc、kmod、libelf と libssl の開発パッケージ、Python 3 が必要です。配布物の作成には Debian の GCC 14.2.0-19 を使用しました。コンパイラ・圧縮ライブラリ等の差によってハッシュは変わり得ます。

```sh
git submodule update --init --depth 1 linux
export SOURCE="$PWD/linux" OUT="$PWD/build-diag1"
sh build.sh
mkdir package
cd package
python3 ../pack.py "$OUT/arch/arm/boot/zImage" "$OUT/modules-stage/lib/modules/6.18.63-pomera-diag1"
```

[アプリの手順と制限](https://github.com/nontimoni/pomera-outliner/blob/main/linux/KERNEL_TRIAL_BOOT.md)
