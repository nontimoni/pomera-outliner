# 日本語の変換候補と変換中の文字色（0.7.17）

2026-11-29。DM200のSD起動Linux／Xfce／IBusを対象とする。

## 操作

1. メニュー → ファイル → 更新して再起動。
2. 操作メニュー下部が **Pomera Outliner 0.7.17** になっていることを確認する。
3. メニュー → 表示 → 変換候補の配色 → **黒い候補ウィンドウにする（入力・アプリ再起動）**。
4. 開いている全原稿を保存し、日本語入力とアプリを再起動して同じ原稿を開き直す。ポメラ本体の再起動は不要。

黒背景・白文字・灰色の選択色に設定する。同じユーザーのIBus候補ウィンドウに共通で適用するため、ほかのアプリの変換候補も変わる。デスクトップ全体のGTKテーマは変更しない。Macの標準日本語入力やFcitx向けの機能ではない。

元に戻す場合は **表示 → 変換候補の配色 → 元の配色に戻す（入力・アプリ再起動）**。変更前の設定を戻し、日本語入力とアプリを再起動する。他のアプリで変換中の文字がある場合は、先に確定してから操作する。

## 0.7.17：スペース変換時に本文の文字まで黒くなる報告

候補一覧のテーマと、本文中の変換文字の色指定は別経路。MozcのIBus実装は、選択中の変換文節に固定の黒文字（`0x000000`）と薄い青背景（`0xD1EAFF`）を送る。アプリはその指定をそのまま受け取っていたため、候補一覧を黒くしても本文の変換文字はアプリの配色にそろわなかった。黒文字だけを指定された場合は黒い背景に埋もれる。

0.7.17では、本文内の未確定文字の色をアプリの配色へ変換する。通常は白文字、選択中の文節は白文字とアプリの選択背景（黒系テーマでは灰色）。縦書き・横書き・横書きの折り返し表示、それぞれの本文とノートで適用する。下線や文節範囲・カーソル・確定文字・置換範囲は保持し、原稿の文字列や保存形式は変更しない。

**この修正は「更新して再起動」だけで反映する。候補テーマの再設定やポメラ本体の再起動は不要。** 既存の候補一覧設定・復元用バックアップは変更しない。候補の文字サイズを本文へ同期する機能は今回追加していない。

Qt offscreenで、Mozcと同じ色を含むIMEイベントを送り、実際の描画画像をアプリの期待色と比較。3表示方式×3テーマ×本文／ノートで一致し、黒文字のみの指定でも読みやすい色を保つ。配色変換を無効にすると3表示方式×3テーマで比較が失敗する。UTF-16の文節位置、確定文字と負の置換位置、下線指定を保持することも確認。実機のIBusから来るイベント自体は取得していないため、「候補設定が黒文字を新しく発生させた」とまでは断定しない。

一次資料：[Mozc `preedit_handler.cc` の `ComposePreeditText`](https://github.com/google/mozc/blob/master/src/unix/ibus/preedit_handler.cc)。実装：[アプリ内の配色変換](../pomera/ime.py)。

## 対応方法

候補ウィンドウはアプリのQt画面とは別にIBus／Mozcが描く。IBusの `org.freedesktop.ibus.panel` に `custom-theme` と `use-custom-theme` がある環境で、IBusパネル専用のGTKテーマを指定する。

Debian 13のMozc 2.29.5160は、新しい `mozc_renderer.enabled` 設定の導入前にあたる。この設定を未対応版へ書き込まず、Mozcの起動オプション `--use_mozc_renderer=false` でIBus標準候補へ切り替える。

DM200標準の `~/.xinitrc` に単独の `ibus-daemon` 起動行がある場合だけ、ユーザー用のコンポーネント設定を使う起動行へ変更する。元のMozcエンジン一覧・辞書・キー設定は変更しない。IBusのシステム側コンポーネントXMLをすべてユーザー用ディレクトリへコピーし、Mozcの実行引数だけを変更する。新しい入力エンジンをOSへ追加した場合は、一度元に戻してから黒い配色を再適用し、設定のコピーを更新する。

## 変更箇所と復元

- `~/.local/share/themes/PomeraOutlinerCandidates/gtk-3.0/gtk.css`：IBus専用の配色。
- `~/.local/share/pomera-outliner/ibus-components/`：ユーザー用IBus起動設定。
- `~/.xinitrc`：`IBUS_COMPONENT_PATH` を付け、`--cache=refresh` で起動する行。
- `~/.config/pomera-outliner/ime-theme-state.json`：変更前の内容とIBus設定を記録。

`XDG_DATA_HOME`／`XDG_CONFIG_HOME` がある場合はそれに従う。管理者権限は不要。設定の書き込みと再起動は別処理。全タブの保存と日本語の確定に成功してアプリが終了した後だけ、補助プロセスがIBusを再起動する。保存失敗・未確定入力・同期処理がある場合は再起動を中止する。OSの再起動や強制終了コマンドは使わない。

対応しない起動設定・読み取り専用設定では適用せず理由を表示する。途中で設定に失敗した場合は復元を試み、復元できなければ記録を保持する。適用後に設定ファイルが別途変更された場合は、それを上書きせず停止する。

## 設定しても黒くならない報告への追加対策

0.7.15は起動設定の保存までで、既に動いているIBus／Mozcにはすぐ反映されなかった。さらに、通常の `ibus restart` では古い起動環境が残るため、今回追加した補助処理は `IBUS_COMPONENT_PATH` と `GTK_THEME` を明示して、ユーザーの `ibus-daemon` を `--replace --daemonize --xim --cache=refresh` で起動する。システム全体の環境変数は変更しない。

元の入力エンジン名を記録し、再起動後に同じ入力方式へ戻ったことをコマンドで確認してからアプリを開く。反映処理に失敗した場合はエラー画面を残し、「アプリを開き直す」で保存済み原稿へ戻れる。実機の候補色自体を自動判定したという意味ではない。

既に0.7.15で黒い配色を設定した場合も、0.7.16へ更新後、同じメニューをもう一度実行できる。元設定のバックアップは上書きしない。

## 検証と一次資料

Qt offscreen／一時ホーム／模擬gsettingsで、設定と復元、再適用、失敗時の復元、他エンジンとシステムファイルの保持、別途編集との競合を検証。追加で、再起動コマンドの環境、元エンジンの復帰確認、反映失敗の表示、補助プロセス完了後のアプリ起動、全タブの保存と保存失敗時の中止を模擬コマンド／隔離した補助プロセスで検証。実際のIBusセッションとDM200上の候補表示は未検証。全体結果は [VALIDATION.md](../VALIDATION.md)。

- [Mozc公式：候補ウィンドウと設定導入版](https://github.com/google/mozc/blob/master/docs/configurations.md#candidate-window)
- [Debian 13版Mozcのuse_mozc_renderer](https://sources.debian.org/src/mozc/2.29.5160.102%2Bdfsg-1.4/src/unix/ibus/mozc_engine.cc/)
- [IBusのパネル専用テーマ設定](https://github.com/ibus/ibus/blob/1.5.31/data/dconf/org.freedesktop.ibus.gschema.xml)
- [IBusのGTKテーマ切り替え](https://github.com/ibus/ibus/blob/1.5.31/ui/gtk3/bindingcommon.vala)
- [IBusのIBUS_COMPONENT_PATH読み込み](https://github.com/ibus/ibus/blob/1.5.31/src/ibusregistry.c)
- [DM200 Linuxの標準.xinitrc](https://github.com/ichinomoto/dm200_tools/blob/v2/rootfs_script/files/etc/skel/.xinitrc)
