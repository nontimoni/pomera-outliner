# RK818の電流補正パッチ案

**レビュー・検証用。実機には未適用。アプリの「更新して再起動」では適用されない。**

電流ゼロ点の初期化を補うカーネル修正案。電池の正しい残量が実機で復旧したことを示すものではない。公開ソースと架空のテスト値を使い、個別端末の計測ログは含めない。

## 対象と変更

- 対象：[ichinomoto/linux](https://github.com/ichinomoto/linux/tree/4201b5678385aae50422592fd2a518c180414c4a)、コミット `4201b5678385aae50422592fd2a518c180414c4a`（Linux 6.18.41）。この基準版を既存のSDへそのまま上書きする手順ではない。実機へ導入する際は、使用中のカーネル版・構成との整合性を別途確認する。
- ファイル：[0001-rk818-current-offset-and-low-voltage.patch](0001-rk818-current-offset-and-low-voltage.patch)。変更対象は `drivers/power/supply/rk818_charger.c` と `include/linux/mfd/rk808.h`。
- 起動時に `IOFFSET + POFFSET` を用いて電流ゼロ点を補正し、約8分ごと、およびスリープ復帰後にも補正を確認する。ゼロのPOFFSETと初期化時の範囲外値には、元のRockchip実装と同じ既定値を使う。読み取りエラーを既定値と混同しない。
- 周期的な補正で範囲外の値を得た場合は書き込まず、エラーにする。成功した補正は読み戻して確認し、書き込み／読み戻しの失敗時には変更前の値へ戻す処理を試みる。復元に失敗した場合もエラーを報告する。
- 外部電源がない場合は、誤って正の電流が得られても低電圧判定の対象にする。補正の更新が失敗した場合にも、外部電源なしでの低電圧判定が先に行われる配置とする。
- 充電電流・充電電圧の上限、温度制御、VBUS出力の設定は変更しない。蓄積済みの残量カウンターを、このパッチ独自の推測値へ書き換えない。

元実装との差の説明：[電流補正処理の調査](../RK818_CURRENT_CALIBRATION.md)。

## ソース上での再現確認

以下は開発用Linuxソースに対する操作。実機の起動領域への書き込みやインストールは含まない。

```sh
git clone https://github.com/ichinomoto/linux.git rk818-review
cd rk818-review
git checkout 4201b5678385aae50422592fd2a518c180414c4a
git apply --check /path/to/0001-rk818-current-offset-and-low-voltage.patch
git apply /path/to/0001-rk818-current-offset-and-low-voltage.patch
```

パッチ適用後のソースから実際のC関数を取り出し、模擬レジスターで検証する。Python 3とホスト向けGCCが必要。電源ICやデバイスファイルにはアクセスしない。

```sh
python3 /path/to/test_rk818_patch.py /path/to/rk818-review
```

検証環境がptrace下でLeakSanitizerを実行できない場合のみ、`ASAN_OPTIONS=detect_leaks=0` を付ける。このテストには動的なメモリ確保がなく、AddressSanitizerの境界検査とUndefinedBehaviorSanitizerは引き続き有効になる。

DM200向けのクロスビルドには、ARM向けGCCと上流が指定するLinuxビルド用パッケージが必要。ソースルートから次の対象をビルドする。

```sh
make O=build-review ARCH=arm CROSS_COMPILE=arm-linux-gnueabihf- dm200_defconfig
make O=build-review ARCH=arm CROSS_COMPILE=arm-linux-gnueabihf- -j6 \
  zImage rockchip/rk3128-pomera-dm200.dtb modules
```

## 検証範囲と残る確認

- 模擬レジスターで45項目成功。初期化・保存値・既定値・境界値・不要な再書き込みの抑止・読み取りエラー・部分書き込み・読み戻し不一致・復元失敗・低電圧の猶予時間と時刻の桁あふれを確認した。
- 変更前の公開ソースにパッチを適用し、検証した2ファイルとバイト単位で一致することを確認した。
- Linuxの `checkpatch.pl --no-tree --no-signoff --strict` でエラー・警告・CHECKは0件。
- ARM向けGCC 14.2.0-19、`dm200_defconfig` で `zImage`・`rk3128-pomera-dm200.dtb`・1,037個のモジュールをビルドし、終了コード0を確認した。ビルドログのエラー・警告は0件。生成されたカーネルの版は `6.18.41-g4201b5678385-dirty`（基準版にこのパッチを適用）。生成物は検証用で、実機へのインストールは行っていない。

これらはソース・模擬I/Oの確認であり、実際の電流センサー、充電、電池の劣化、サスペンド、起動時のレジスター状態の確認ではない。電流補正後も、過去に蓄積された残量誤差が即座に消えるとは限らない。上流の満充電判定・OCVによる残量初期化との組み合わせを実機で確認する必要がある。

起動イメージを差し替える前には、現在のSD構成の確認、起動ファイルと原稿の退避、元のカーネルへ戻す方法を確保する必要がある。ここには実機への書き込みスクリプトを用意していない。

## 出典とライセンス

パッチが変更するLinuxドライバー、および取り出して検証する関数はGPL-2.0-only。元ファイルのライセンスを維持する。

- [Rockchipのrk818_battery.c](https://github.com/rockchip-linux/kernel/blob/203a1739ed77a2a391da1d1fabf27b40a320b469/drivers/power/rk818_battery.c)：Copyright (C) 2016 Rockchip Electronics Co., Ltd。`rk818_bat_init_coffset` と `rk818_bat_internal_calib` の計算・既定値・範囲・周期を参照。
- [Rockchipのレジスター定義](https://github.com/rockchip-linux/kernel/blob/203a1739ed77a2a391da1d1fabf27b40a320b469/include/linux/mfd/rk808.h)：RK818の校正・オフセット用レジスターの位置を参照。
- [対象のポメラ用ドライバー](https://github.com/ichinomoto/linux/blob/4201b5678385aae50422592fd2a518c180414c4a/drivers/power/supply/rk818_charger.c)。
