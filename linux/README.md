# DM200向けLinux導入メモ

この手順は実機未検証です。Mac上の動作確認とは分けて扱います。以下のコマンドは、SD起動Linuxを用意した後にポメラ上で実行する例であり、この配布物が自動実行するものではありません。

0.7.43では、**Tab単独で原稿全体の最上位へ移し、もう一度で元の親・位置へ戻す**操作に変更しました。Tab＋矢印の項目送りはそのまま使えます。[階層切替の詳細](TAB_LEVEL_TOGGLE.md)。

0.7.44では、復帰時の明るさの読み書きが入力処理を止める経路と、復帰後の入力先・Tab同時押し状態を修正しました。[長時間スリープ後の操作不能への対策](RESUME_FREEZE.md)。実機での解消確認はこれからです。

## 前提

[ichinomoto氏の公開SD環境](https://www.ekesete.net/log/?p=9565)はDebian 13（trixie）を使用し、機種別イメージからSD単体で起動する構成です。DM200にはDM200用を選び、作者の手順で専用SDを用意します。カードへのイメージ書き込みは既存のカード内容を消去するため、原稿を置いているカードを更新用に再利用しないでください。

このアプリはPython 3・Qt 5・PyYAMLを使用します。Debian trixieの `python3-pyqt5` には **armhf** 用パッケージがあります。Apple Siliconのarm64とは異なります。[Debianパッケージ一覧](https://packages.debian.org/trixie/python3-pyqt5)

## ソースをMacから渡す

1. ポメラのLinuxを正常終了して電源を切り、SDをMacへ移します。
2. Macから読み書きできるSDの共有領域に `pomera-outliner` フォルダーをコピーします。`.venv` や個人の原稿はアプリ配布物に含めません。MacからLinuxのrootfsへ直接書けることは前提にしません。
3. MacでSDを取り出してから、ポメラに挿入しLinuxを起動します。
4. ポメラで次を実行します。作者は共有領域を `/mnt/sd` にマウントする方法を案内しています。[作者の2026年11月12日のコメント（記事末尾）](https://www.ekesete.net/log/?p=9565)

```sh
sudo mount /mnt/sd
ls /mnt/sd
mkdir -p "$HOME/Applications"
cp -R /mnt/sd/pomera-outliner "$HOME/Applications/"
chmod +x "$HOME/Applications/pomera-outliner/launch.sh"
mkdir -p "$HOME/Documents/pomera-outliner"
```

`mount` が失敗した場合は使用イメージの構成を確認してください。デバイス名を推測してフォーマットする必要はありません。コピー先に旧版がある場合は、下の更新手順を使います。

## 依存パッケージと起動

ネット接続のあるポメラLinuxで導入します。Macの仮想環境は流用せず、Debianのパッケージを利用します。

```sh
sudo apt update
sudo apt install python3-pyqt5 python3-yaml
```

GUIは既存のXfceを使います。FbTermで作業していた場合は `exit` で抜け、通常のコンソールから `startx` で起動するのが公開環境の手順です。[作者のXfce起動説明](https://www.ekesete.net/log/?p=9565)

```sh
startx
```

Xfceのターミナルから起動します。原稿・作業用ファイル・表示設定・再開情報は、`--state-dir` でアプリと別フォルダーにまとめます。

```sh
cd "$HOME/Applications/pomera-outliner"
./launch.sh --state-dir "$HOME/Documents/pomera-outliner" --fullscreen
```

通常表示・全画面とも本文だけを表示し、**F3で原稿タブの表示・非表示を即切替**します。表示中は←／→で前／次の原稿へ移れます。Enterで決定するとタブが閉じ、Escでも閉じられます。タブは本文に重なり、文章の位置を変えません。メニュー・操作ボタン・下部のステータスと句点モード・スクロールバーは隠します。メニューキーまたはShift+F10で保存や設定を開けます。**F11** で通常ウィンドウへ戻ります。保存はCtrl+S、タブ切り替えはCtrl+Tab、同期画面はCtrl+Alt+Sのまま使えます。日本語変換中は変換を確定してからF11を押してください。

初回はこの保存領域の `outline.json` から始めます。以後は `session.json` を使い、前回開いていたすべてのタブと選択中のタブを復元します。「名前をつけて保存」の初期名は日本時間の `YYYY-MM-DD.json` で、保存に成功すると現在のタブだけが空のアウトラインに切り替わります。他のタブはそのままです。新しい原稿は保存領域の `drafts/` に別ファイルとして保存し、名前をつけた原稿は保持します。「上書き保存」は現在の原稿に保存して編集を続けます。保存した原稿を直すときは「ファイル → 開く」で別のタブに開きます。

Ctrl+Shift+Sで名前をつけて保存、Ctrl+Sで上書き保存、Ctrl+Oで開く操作ができます。新しい原稿をタブに開く操作はCtrl+N、現在のタブを閉じる操作はCtrl+Wです。Ctrl+Tabで次、Ctrl+Shift+Tabで前のタブへ移ります。同じファイルを開くと既存のタブへ移り、タブを重複させません。同名ファイルへの保存には上書き確認を出し、キャンセル・失敗時は編集中の原稿を保持します。同じ日の原稿を複数残す場合は、日付の後ろに題名や連番を追加してください。

**メニューキー／Shift＋F10**で操作メニューを開くと、一番下にバッテリー残量が表示されます。開くとすぐに読み取り、表示中は約1秒ごとに更新します。「充電中」「バッテリー使用中」を表示し、取得できない場合はその旨を表示します。メニューを閉じると定期更新を止めます。[バッテリー表示](BATTERY_MENU.md)。

**Ctrl＋↑↓**で編集対象を変えずに画面全体を上下へ送り、**F6**で選択項目を折りたたみ／展開します。表示メニューからも操作できます。[スクロール操作](VIEWPORT_SCROLL_KEYS.md)。

0.7.42では、画面送りで先頭の項目をそろえても、別グループの親子の段差が消えないようにしました。縦書きの高さ・横書きの字下げの両方に適用します。[グループごとの段差](STAIRCASE_GROUPS.md)。

**F4**で縦書き・横書き、**F5**で文章の折り返しを切り替えます。本文・ノートのカーソルと選択範囲は保持し、変換中とダイアログでは切り替えません。文字サイズと横書き・縦書きは、原稿JSON内にファイルごとに保存します。変更は選択中のタブだけに反映し、再度開いたときにも復元します。配色はアプリ全体で共有し、`pomera-settings.ini` に保存します。旧版の文字サイズ・組方向は、まだ設定を持たない原稿を初めて開いたときに引き継ぎ、その原稿内へ移行します。[組方向の切替](WRITING_MODE_SHORTCUT.md)。

特定の原稿から再開する場合は、前回の再開情報に優先する `--file` を併用します。通常の起動と自動起動では `--file` を固定せず、上の `--state-dir` だけを指定してください。

```sh
./launch.sh --state-dir "$HOME/Documents/pomera-outliner" --file "$HOME/Documents/pomera-outliner/原稿.json" --fullscreen
```

`--state-dir` を省略して `--file` だけを指定した場合は、その原稿の親フォルダーを保存領域にします。再開情報の破損や原稿の移動でエラーになった場合は、元の原稿を確認し、正しいパスを明示して開いてください。エラー時に空の原稿で既存データを書き換えることはありません。

## GUIの日本語入力

**配布イメージに設定済みのGUI用IMEを確認し、その構成を使います。** コンソールのFbTerm＋uim／Mozcと、Xfce上のGUI用IMEは別です。FbTermでuimを使っていることだけを理由に、GUIもuimへ変更しないでください。

2026年11月29日に確認した作者のv2ソース（コミット `09f598cc3c27fc35a975d2c5314ff2d6ebe62f4f`、2026年11月12日・日本時間）では、[`.xinitrc`](https://github.com/ichinomoto/dm200_tools/blob/09f598cc3c27fc35a975d2c5314ff2d6ebe62f4f/rootfs_script/files/etc/skel/.xinitrc) が `QT_IM_MODULE=ibus`、`GTK_IM_MODULE=ibus`、`XMODIFIERS=@im=ibus` を設定し、IBusを起動しています。[GUI用パッケージ設定](https://github.com/ichinomoto/dm200_tools/blob/09f598cc3c27fc35a975d2c5314ff2d6ebe62f4f/rootfs_script/rootfs_config.sh)にも `ibus-mozc` が含まれます。これはソースの確認結果であり、ダウンロードしたSDイメージ内の設定・実機動作はまだ確認していません。

まず `startx` でXfceを起動し、**Xfce内のターミナル**で確認します。GUI起動前のコンソールでは、これらの変数が空でもGUIの設定不良とは判断できません。

```sh
echo "QT_IM_MODULE=$QT_IM_MODULE"
echo "GTK_IM_MODULE=$GTK_IM_MODULE"
echo "XMODIFIERS=$XMODIFIERS"
```

IBusが設定されている場合は、そのまま使い、利用できる入力エンジンと現在の選択を確認します。

```sh
ibus list-engine
ibus engine
```

一覧に `mozc-jp` があれば `ibus engine mozc-jp` で選択できます。エンジン名が異なる場合は一覧の名前を使います。[IBusコマンドの説明](https://manpages.debian.org/trixie/ibus/ibus.1.en.html)。`ibus-mozc` が未導入の場合に限り、次で追加してXfceへ入り直します。Debian trixieにはarmhf版があります。[Debian ibus-mozc](https://packages.debian.org/trixie/ibus-mozc)

```sh
sudo apt install ibus-mozc
```

IBusへ接続できない場合や変数が空の場合は、実際の `~/.xinitrc` とGUIの起動方法を確認します。`im-config` でuimへ切り替えたり、環境変数を書き換えたりする前に、配布イメージの設定を確認してください。

**実際のGUIがuim構成であると確認できた場合だけ**、不足しているQt用モジュール・Mozcを `sudo apt install uim-qt5-immodule uim-mozc` で追加します。[Qt用uimモジュール](https://packages.debian.org/trixie/uim-qt5-immodule)、[uim用Mozc](https://packages.debian.org/trixie/uim-mozc)。既存のIBus環境へ、このuim用設定を一律に適用する手順ではありません。

「日本語の長文入力」「候補の移動」「Enterで変換確定しても項目が増えない」「確定後のEnterで項目が増える」「変換中のTab・矢印」「保存後の再起動」を確認してください。純正ATOKを再利用する構成ではありません。

## 執筆中のLinux操作・全画面・明るさ

0.7.12以降、Linux/X11ではアプリが手前にある間、デスクトップの通常のショートカットを一時的に抑えます。Alt+F2やAlt+Tab、Alt+F4の代わりに、ポメラのメニューキー（またはShift+F10）→ **Linux → 端末を開く／デスクトップへ**を使います。現在の原稿を保存し、アプリを最小化してLinuxの操作へ移ります。本文に戻ると再び執筆用のキー操作になります。アプリの終了は「ファイル → 終了」です。

F11で本文だけの全画面にすると、タブ・操作欄に加えてXfceのパネルが重ならないよう最前面表示を要求します。通常ウィンドウへ戻すとLinuxのパネルも通常どおり使えます。原稿タブは通常／全画面ともF3で表示・非表示を切り替え、表示中は←／→で原稿を選びます。デスクトップの設定やパネルのプロセスは変更しません。Ctrl+Alt+F2などXサーバー／OS側の緊急切り替えと電源ボタンはそのままです。実機のXfceパネル・IBusとの組み合わせは更新後に確認してください。

明るさは **Ctrl+Alt+↑／↓** で約10%ずつ変更できます。255段階の場合は1回26段です。0.7.23では、最低点灯値41からさらに↓を押すと0にして消灯します。↑で再点灯できます。消灯した状態でスリープから復帰、または蓋を閉じて開くと、約50％へ戻します。通常の明るさで復帰した場合は変更しません。「表示」メニューからも使えます。既存の細かい調整キーの割り当ては変更しません。[消灯と復帰の説明](BRIGHTNESS.md)。

文字の端からのスクロールは、縦書きが↑↓、横書きが←→です。0.7.13以降は原稿のはみ出し分だけ動き、文章が画面に収まる場合や空の原稿では動きません。カーソル表示用の小さな余白は残します。横書きの↑↓は項目移動のままです。

## 電源投入から執筆画面を開く

0.7.26以降は、アプリの **「Linux → 起動時の黒画面を設定」** から、下記の自動起動に加えてログイン表示を抑え、Xfce起動中も黒い「起動中…」画面を表示できます。電源投入直後のブートローダー／カーネルの表示は別設定です。[設定・解除・未対応の区間](STARTUP_SCREEN.md)を参照してください。黒画面設定を使った場合、解除も先に同メニューの **「起動時の黒画面を解除」** から行います。

手動でLinuxへのログイン、`startx`、日本語入力、アプリの保存ができているDM200向けです。設定すると、起動完了後はユーザー名・パスワードや `startx` を入力せず、前回の原稿を執筆専用の全画面で開きます。Linux自体の起動時間は残ります。SDカードは挿したまま使用します。[SD環境の作者による起動手順](https://www.ekesete.net/log/?p=9565)

アプリをGitHubから更新した後、**ポメラの黒い端末で、普段のユーザーのまま**実行します。コマンド全体に `sudo` は付けません。

```sh
python3 ~/Applications/pomera-outliner/pomera/autostart.py enable
```

必要な箇所だけ `sudo` が呼ばれ、Linuxのパスワードを求められる場合があります。自動ログインするため、次回以降は本体を操作できる人がパスワードなしで原稿を開ける状態になります。[Debianの自動ログイン仕様](https://manpages.debian.org/trixie/util-linux/agetty.8.en.html)

既定の保存領域は `~/Documents/pomera-outliner` です。いつも別の保存領域を使う場合は、設定時に `--state-dir /実際の保存領域` を付けてください。原稿をコピー・削除する処理はありません。

設定完了の表示を確認してから原稿を保存し、再起動してください。

```sh
sudo reboot
```

アプリを閉じるとXfceのデスクトップへ戻ります。全画面のままポメラのメニューキー（またはShift+F10）で操作メニューを開けます。矢印とEnterで選択し、Escで本文へ戻ります。全画面では上下の操作欄を隠します。原稿タブは通常／全画面ともF3で表示・非表示を切り替え、表示中は←／→で原稿を選びます。原稿は操作メニューの「原稿を切り替える」やCtrl+Tabでも切り替えられます。F11で通常表示へ戻ります。初回の自動起動後に、日本語入力と前回の原稿が戻っていることを確認してください。実機での起動完了確認は別途必要です。

設定状態の表示と解除は次のコマンドです。解除後の次回起動から、従来のログインと `startx` に戻ります。

```sh
python3 ~/Applications/pomera-outliner/pomera/autostart.py status
python3 ~/Applications/pomera-outliner/pomera/autostart.py disable
```

設定はtty1の自動ログイン、Bashのログイン時の `startx`、[Xfceのアプリ自動起動](https://docs.xfce.org/xfce/xfce4-session/preferences)に分けて追加します。既存の `.xinitrc` と日本語入力設定は保持します。現在のセッションを終了させる操作や、再起動を自動実行する操作はありません。GUIが開かない場合はCtrl+Alt+F2で別のコンソールへ切り替えてログインし、上の解除コマンドを実行できます。

## 自動起動の例

手動起動・日本語入力・保存が正常に動くことを確認後、同梱の `pomera-outliner.desktop.example` を編集します。すべてのパス中にある `USER` を実際のLinuxユーザー名に置き換え、`--state-dir` の保存領域も確認してください。

```sh
mkdir -p "$HOME/.config/autostart"
cp linux/pomera-outliner.desktop.example "$HOME/.config/autostart/pomera-outliner.desktop"
```

この設定は **Xfceにログインしたとき** のアプリ自動起動用です。電源投入からの自動ログインやXfce起動は変更しません。解除する場合は、追加した `~/.config/autostart/pomera-outliner.desktop` を削除します。

## 原稿を残す更新と持ち出し

0.7.11以降は、メニューキー →「ファイル → 更新して再起動」でGitHubから更新できます。端末から更新する場合は、「ファイル → 終了」で原稿を保存してアプリを終了し、Xfceの黒い端末で次を実行します。SDをMacへ移す必要はありません。

```sh
sh "$HOME/Applications/pomera-outliner/update.sh"
```

旧版に `update.sh` がないときだけ、[上位READMEの初回手順](../README.md#githubから更新する)で更新機能を追加してください。更新はアプリ本体だけに適用し、`~/Documents/pomera-outliner/` の原稿と設定を保持します。以下はSDを使う場合の手順です。

アプリを終了して、`~/Documents/pomera-outliner/` 全体をバックアップします。原稿JSON・`.bak` だけでなく、`drafts/`・`pomera-settings.ini`・`session.json` も含めます。保存領域の外へ名前をつけて保存した原稿は、そちらも別途バックアップしてください。新しいソースは共有領域から別フォルダーへコピーして起動を確かめ、正常なら旧アプリと入れ替えます。保存領域はそのまま残し、同じ `--state-dir` を指定します。起動SDの再作成はしません。

Macへ原稿を持ち出すときは、アプリを閉じてから共有領域の自分で用意したバックアップ用フォルダーへ原稿をコピーし、Linuxを正常にシャットダウンします。作業環境ごと保管する場合は、上の保存領域全体もコピーします。完全に電源が切れてからSDを抜き、Macで読み出してください。保存領域を別の場所へ移した場合は、移動後の原稿を `--file` で指定して再開情報を更新します。JSONは構造を保持する保存形式で、純正ポメラのテキスト編集形式とは異なります。

## 実機で残る確認

- キー配列、日本語の変換確定、候補ウィンドウ位置。
- 1024×600画面での横スクロール・深い階層・長文入力。
- 保存失敗表示、終了前保存、SDの残容量が少ないときの挙動。
- 大量原稿の応答速度、起動・スリープ復帰・消費電力。

アプリの終了はLinuxのシャットダウンではありません。終了後にXfceのシャットダウン操作を行ってください。公開Linux側にも復帰や消費電力の確認事項が残っています。[作者の既知の課題](https://www.ekesete.net/log/?p=9565)

## ThinkDraw形式のキャンバス

「＋ → ThinkDraw キャンバス」で作成し、「開く… → ThinkDrawフォルダーを開く…」から既存のフォルダーを開きます。Electronは使用せずQtで描画します。文字・位置・線・グループは元のThinkDrawと同じMarkdownフォルダー形式です。

ポインターなしで操作できます。Escで文字の編集を終え、矢印／Tabで項目を選択、Shift+矢印で移動、Nで追加、Enterで編集します。C → 相手を選ぶ → Enterで線を接続し、Spaceで複数選択してCtrl+Gでグループ化します。Alt+↑で親グループ、Alt+Homeで全体へ戻ります。F1で操作一覧を表示します。実機のキー配列・入力・性能は確認が必要です。

移動・バックアップでは `root.md` だけでなく、各ノードの `.md`・`assets/`・`paper/`・`.thinkdraw/`・`.trash/` を含め、キャンバスのフォルダー全体をコピーしてください。文字サイズはキャンバス単位で保存し、文字の向きは横書きです。詳細は上位のREADMEを参照してください。

## MacとのWi-Fi同期

Linux上で次を実行して同期用のSyncthingを用意します。アプリが専用の設定で起動するので、別途Syncthingの常駐サービスを有効にする必要はありません。

```sh
sudo apt install syncthing
```

DM200を2.4GHzのWi-Fiへ接続し、Macも同じLANへ接続します。アプリでCtrl+Alt+Sを押して同期画面を開き、端末名を「DM200」にして同期を開始します。Mac側でも同期を開始し、両方の画面で相手の端末IDを登録してください。Tabで入力欄・ボタンを移動でき、Alt+Iで相手のID欄、Alt+Pで登録です。

以後、両方のアプリを起動している間は、開いた原稿と名前をつけて保存した原稿が同期されます。受信した原稿は同期画面の「原稿」一覧から開けます。オフライン時も編集でき、再接続時に転送します。同時編集は両方の版を残し、「同時編集」タブで比較・採用できます。文字サイズ・縦横設定も原稿とともに移ります。

同期はSD起動Linux上の本アプリ同士で使用します。純正ポメラのテキスト編集画面から直接同期する機能ではありません。詳細・上限・保存先は[上位READMEの同期手順](../README.md#macとdm200のwi-fi同期)を参照してください。実際のDM200とのペアリングとWi-Fi接続は未検証です。
