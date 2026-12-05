# 蓋を開けても表示されず、電源ボタンで点灯・消灯する症状

2026年11月30日（日本時間）。アプリ0.7.24のソースと、DM200用Linuxの配布元ソースを調査した記録。

2026年12月5日の「画面は点くが操作できない」報告は、[入力復帰の追加対策](RESUME_FREEZE.md)として分けて調査している。以下は画面が点かない症状を調べ始めた当時の記録。

## 報告された動作

- ポメラの蓋を閉じて開くと、画面に何も表示されない。
- 電源ボタンを一度押すと、一度点いてから消える。
- もう一度押すと表示される。
- 追加報告では「蓋を閉じてもスリープしていないかもしれない。開けても点かない」。蓋を閉じた際のスリープ移行も未確認として扱う。

画面だけが消灯しているのか、OSがスリープ中なのか、復帰直後に再びスリープするのかは、見た目だけでは確定できない。実機ログは未取得。実機で使用中のアプリ・カーネル・SDイメージの版も、この報告では未確認。

## ソースから確認できたこと

| 場所 | 確認結果 |
| --- | --- |
| DM200用logind設定 | 電源ボタンと蓋を閉じる動作に、どちらもsuspendを指定 |
| 配布元のXfce電源設定 | 電源ボタンと蓋の処理をlogindへ任せる設定 |
| DM200のカーネル用デバイスツリー | 電源ボタンと蓋スイッチにwakeup-sourceを指定 |
| 配布元のスリープ設定 | suspend-to-idle（s2idle）を指定 |
| アプリの復帰処理 | logindの復帰通知／UPowerの蓋開放通知を受け、消灯していたバックライトを約50％へ戻す |
| アプリの電源処理 | 電源ボタンを独自にスリープへ割り当てていない。X11のDPMSや画面ブランキングを直接解除する処理もない |

配布元の現在の設定は、実機の設定が同じであることを保証しない。Xfceのユーザー設定や古いSDイメージで異なる場合がある。

「画面だけ消灯していて、最初の電源操作で表示が戻った後、その操作によるスリープに入った」という順序は報告と整合する。ただし、これは仮説。蓋からの復帰不良、復帰後の表示ドライバー、電源イベントの重複なども実機の記録で区別する必要がある。

## 蓋の検知とスリープ移行の確認

現在の優先確認は、logindが蓋の開閉を記録しているか、その後にスリープへ入っているか。画面が暗いことだけをスリープの証拠にはしない。

原稿を保存してから蓋を一度閉じて開く。画面を操作できる状態へ戻した直後に、メニューキー → **Linux → 端末を開く**で次の一行を実行する。

```sh
journalctl -b -u systemd-logind -u systemd-suspend.service -n 30 --no-pager
```

出力の写真またはテキストを確認する。logindには蓋の入力を受けた際の `Lid closed.` / `Lid opened.` の記録があり、スリープ要求やsystemd-suspend側の開始・終了記録と時刻を照合できる。

- 蓋の開閉の記録があれば、少なくともその入力がlogindに届いたことが分かる。
- 開閉の記録があってスリープしない場合は、電源設定、他のソフトによる抑止、スリープ要求の失敗などを調べる。
- スリープと復帰の記録があれば、表示・バックライトの復帰と、電源ボタンの追加操作の順序を調べる。
- 記録がない場合も、直近30行より古い、ログの保存・閲覧権限、異なる電源管理などがあり得る。蓋センサーの故障とは断定しない。空の出力や権限エラーもそのまま確認する。

このコマンドはログを読むだけで、電源設定は変更しない。画面を戻すために電源ボタンを押した場合は、その回数も合わせて記録する。

## 通常キーでの復帰確認（前回の提案）

1. 原稿をCtrl＋Sで保存する。
2. 蓋を閉じてから開き、5秒ほど待つ。
3. 画面が暗いままなら、電源ボタンの代わりに **Shiftを一度だけ** 押す。
4. 表示が戻るか、戻った後に点いたままになるかを記録する。

Shiftなら原稿へ文字を追加せずに試せる。通常のキーで復帰できることが分かれば、電源操作による追加のスリープを避けて切り分けを進められる。キー入力自体がOSを復帰させる構成もあるため、この結果だけで「画面だけの消灯」とは断定しない。

## 次に必要になる実機情報

通常の操作に戻ったら、メニューキー → **Linux → 端末を開く**。以下は状態を読むコマンドで、設定変更やスリープ要求は行わない。症状を再現した直後の記録が有用。

```sh
uname -r
cat /sys/power/mem_sleep
xset q
journalctl -b --since '10 minutes ago' -u systemd-logind -u systemd-suspend.service --no-pager -o short-monotonic
```

`xset q`はXfce内の端末で実行する。電源ボタンを押して表示が戻った後の値は、暗かった瞬間の値とは限らない。ログを読む権限が足りない場合や記録が空の場合も、それ自体を確認結果として扱う。

必要に応じて、液晶バックライトの設定値と電源状態も確認する。

```sh
for name in brightness actual_brightness max_brightness bl_power; do
    file="/sys/class/backlight/backlight/$name"
    if [ -r "$file" ]; then
        printf '%s: ' "$name"
        cat "$file"
    fi
done
```

この段階では原因を確定していないため、アプリ更新で解消したという扱いにはしない。アプリの明るさ復元と、OS・表示装置の復帰は分けて確認する。

## 一次資料

- [DM200用logind設定](https://github.com/ichinomoto/dm200_tools/blob/v2/rootfs_script/files/etc/systemd/logind.conf.d/60-pomera-power.conf)
- [Xfceの電源設定](https://github.com/ichinomoto/dm200_tools/blob/v2/rootfs_script/files-x/etc/xdg/xfce4/xfconf/xfce-perchannel-xml/xfce4-power-manager.xml)
- [DM200用スリープ設定](https://github.com/ichinomoto/dm200_tools/blob/v2/rootfs_script/files/etc/systemd/sleep.conf.d/60-pomera-sleep.conf)
- [DM200のデバイスツリー](https://github.com/ichinomoto/linux/blob/pomera/linux-6.18.y/arch/arm/boot/dts/rockchip/rk3128-pomera-dm200.dts)
- [systemd-logindの蓋入力とログ処理](https://github.com/systemd/systemd/blob/main/src/login/logind-button.c)
- [アプリの明るさ復元](../pomera/brightness.py)・[スリープ／蓋の通知](../pomera/power.py)・[既存の復帰対策](RESUME.md)
