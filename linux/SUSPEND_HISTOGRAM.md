# 休止中のカーネル集計

## 0.7.86で試験カーネルの集計を再点検する

「ファイル → 更新して再起動」の後、試験版で起動中なら「Linux → 試験カーネルの集計を再点検…」を一度選ぶ。管理者権限で配置した補助プログラムも更新する。通常版に戻っていれば[試験起動の手順](KERNEL_TRIAL_BOOT.md)に従う。点検を通過すると普段の休止・復帰で最大3回記録し、既存の非公開送信経路へ自動で取り込む。写真・手動マーカー・定時確認は不要。

### 開始と終了を分ける理由

対象のLinuxでは、[開始と停止のコマンド](https://github.com/ichinomoto/linux/blob/949ac8dac477/kernel/trace/trace_events_hist.c#L7031-L7058)が同じ `ETT_HIST_ENABLE` を使う。[登録処理](https://github.com/ichinomoto/linux/blob/949ac8dac477/kernel/trace/trace_events_trigger.c#L1762-L1781)は同一イベント上で種別と対象が重なると、フィルターが違っても2件目を `EEXIST` で拒否する。空の状態からも再現する。

0.7.86では `machine_suspend` の開始時に元のイベントで集計を有効にする。同じ境界の `start` 真偽値だけを一時的な合成イベント `pomera_dm200_edge_v1` に渡し、終了時にそこで集計を止める。集計対象の4表はすべて休止前後に停止状態を確認する。

- 点検と測定を `gate_protocol=2` で識別する。準備世代は4のまま。試験中は測定ID・起動ID・カーネル・方式が一致した点検だけを参照する。`ready` は設定と解除に成功した段階を示す。
- `summary.aggregation.boundary` と `relay` を両方検算する。各表の開始と終了がそれぞれ独立の `machine_windows` の個数に一致しない場合は、集計を不成立とする。
- 設定途中で失敗した場合は解除前に `failure.trigger_state` へ登録数と一時停止数、または読み取り時のエラー番号を残す。フィルター文字列や生のトレースは送信しない。
- [共有の合成イベント一覧](https://github.com/ichinomoto/linux/blob/949ac8dac477/kernel/trace/trace_events_synth.c#L1589-L1624)には専用名の登録と名指しの解除だけを書き込む。同名が既にあれば点検を中止する。登録時のイベント番号を `/run` に保持し、解除時に照合する。[個別イベントの一括解除](https://github.com/ichinomoto/linux/blob/949ac8dac477/kernel/trace/trace_events_trigger.c#L236-L247)は専用インスタンス内の対象ファイルに限り、解除後に読み直す。

### 検証範囲

配布した `6.18.63-pomera-diag1` のイメージをSHA-256で照合し、ネットワークと実機のストレージを接続しないQEMUのARM仮想マシンで検証した。旧版の登録競合と解除エラーを再現した後、修正版の連続点検、休止前後の別プロセスでの集計、3回の上限、他の合成イベントの保持を確認した。仮想マシンの短時間の休止から、DM200実機での消費電流や電池の状態は判断できない。

## 記録方式

旧版は各CPUの活動イベントをリングバッファへ蓄積し、復帰後に解析していた。0.7.78はactivityインスタンスの生イベントを有効化せず、Linuxのhist triggerで件数を集計する。対象はIRQハンドラentry、CPU idle状態、timer_expire_entryとhrtimer_expire_entryの実行先関数。CPU番号とIRQ番号・idle状態・カーネル関数をキーに各512項目まで保持する。イベント回数が増えても同じキーの項目数は増えない。

machine_suspend begin/endにenable_hist/disable_histを設定し、開始前はpause、終了後もpauseを確認する。同じ専用インスタンスで開始・終了回数を別集計し、独立したphaseトレースの完全な境界対数と照合する。境界切替は各トリガーの処理時点で行われ、全CPUのイベントを同一瞬間に同期するものではない。集計値には個々の発生時刻がなく、境界付近の厳密な時刻帰属までは主張しない。

phaseトレースだけは64KiB/CPUの別リングへ記録し、overrun・truncated・境界欠損・時計範囲を検証する。電荷・給電・成功回数・時計・無線の前後端点と取得完了時刻は従来どおり同時に記録する。休止中にユーザー空間で読み出すデーモンや定期タイマーは追加しない。

## 成立条件と制限

- 必要なtracepoint、field、hist trigger、境界トリガー、boot clockがなければunavailableとして報告する。旧方式へ黙って戻さない。
- 初期表が空かつpause、最終表がpause、Dropped=0、Hitsが行合計と一致、Entriesが行数と一致、境界数が一致することを確認する。不明形式・未解決関数・読み取り上限超過も不成立とする。
- `detail_protocol=2`、`summary.aggregation.protocol=1`、`scope=kernel_machine_suspend_gates`。旧版のdetail_protocol=1とは区別する。
- `aggregation.valid=false`やsummary.issuesがある集計を完全な回数として使わない。電池端点の妥当性は別途検証する。
- CPUの非アイドル時間は測らない。paired_nonidleはvalid=false、reason=not_measured。回数をCPU稼働時間・休止割合・消費寄与へ換算しない。
- timer関数は「実行されたコールバック」であり、タイマーを予約した処理や因果関係そのものではない。IRQ25との1対1の対応も主張しない。
- 欠落ゼロを無条件に保証する方式ではない。表の項目数増加・カーネル非対応・phase記録欠落は依然あり得るため、検証済みの測定だけ採用する。計測負荷はゼロではない。
- 関数シンボルの表示に付くアドレスは端末内で除去する。プロセス名、PID、スタック、原稿、生トレース、アドレスは送信しない。数字と許可したカーネル関数名のみを出力する。
- 専用tracefsインスタンスのトリガーと一時的な合成イベントを終了・失敗時に解除する。フックの12/15秒タイムアウトと既存の保存上限は継続する。

## 検証

2026-12-11: system Python 3 / Qt offscreenで関連118件が成功。対象はsuspend（histogram/trace/monitor）、power_study、wake_upload/automatic/recorder/sharing、update/download。git diff --check成功。実機での欠落ゼロ確認は未実施。

合成tracefsで境界トリガーとpause、巨大hitcountの固定項目数、Dropped、合計不整合、未知形式、シンボル解決失敗、アドレス除去、読み取り上限、部分セットアップ失敗時の解除、電池端点付きpostと非公開取り込み、世代切替を検証する。実機のhist機能対応と計測負荷は未確認であり、ローカルテストを実機試験と混同しない。

一次資料:
- https://docs.kernel.org/trace/histogram.html
- https://github.com/torvalds/linux/blob/v6.12/kernel/trace/trace_events_hist.c （.sym表示形式）
- https://github.com/torvalds/linux/blob/v6.12/include/trace/events/timer.h （callback tracepoint）

## 0.7.79: 準備失敗の自動診断

更新して再起動した後、「Linux → 休止中の記録を準備…」を一度実行する。
管理者補助プログラムを更新し、準備世代2から3へ切り替える際に新しい測定IDを開始する。
旧結果は保持する。同じ世代で準備を繰り返しても測定IDをリセットしない。

結果に `diagnostic_protocol=1` を追加した。失敗時には `failure` に
`protocol=1`、`stage`（prepare/collect）、`operation`、`target`、`errno` を記録する。
tracefs準備時のmkdir・read_text・write_text・ヒストグラム/境界トリガー書き込みを識別する。
`target` は専用インスタンス名と許可済みの制御項目だけで、ホストの絶対パスや
例外メッセージ、原稿、認証情報は含めない。errnoがない場合はnullで、推測しない。

診断結果は従来と同じ非公開送信経路へ自動取り込みされる。
準備失敗も最大3回の試行上限に含め、無制限に再試行しない。
今回の更新後は新しいIDで枠を開始するため、前の失敗3回に阻まれない。
準備失敗レコードの端点を休止電流の測定値として扱わない。

この修正は失敗箇所を識別するためのもの。実機の集計機能が動作することや、
電池消費の原因が解消したことを保証するものではない。

検証：合成エラーのerrno/操作名、例外の私的文字列を送らないこと、非公開取り込み、
3回上限、旧世代からの一度だけのID切替、既存の集計と更新経路をテストする。

0.7.79検証結果：関連122件のテスト成功。実機の準備失敗原因は次の非公開診断ログで確認する。

## 0.7.80: 休止前の機能点検

更新・再起動後、「Linux → 休止中の記録を準備…」を一度実行する。
準備世代4で測定IDを一度だけ切り替える。管理者補助プログラムの設置直後に、
専用tracefsインスタンス内で設定を試し、記録を有効にせず解除する。強制休止しない。
点検は12秒で打ち切り、結果を非公開送信経路へ送る。

`preflight.protocol=1`、`generation=4` の状態報告を追加した。
`status=ready` は設定受理と解除を確認した意味で、休止測定成功ではない。
`status=unavailable` は `reason` と `failure` を読む。利用可能コマンドに
hist/enable_hist/disable_histがなければ `histogram_commands_unavailable` と
各コマンドの有無を返す。機能一覧を読めない場合はunknownで、未対応とは断定しない。
機能があっても書き込みが拒否された場合は操作・対象・errnoを保持する。
設定を拒否したまま「準備完了」と表示しない。

点検失敗時は休止フックで再試行せず、3回の枠を消費しない。
点検結果は測定件数にも電流計算にも含めない。カーネルが変わった場合や
準備世代が異なる場合は古い点検結果を流用しない。OS・カーネルは書き換えない。

### 一次資料との照合

- [実機が報告したコミットのtrigger処理](https://github.com/ichinomoto/linux/blob/949ac8dac477/kernel/trace/trace_events_trigger.c)：未登録コマンドもEINVALを返す。空のtriggerファイルは登録済みコマンド一覧を表示する。
- [同コミットのhist実装](https://github.com/ichinomoto/linux/blob/949ac8dac477/kernel/trace/trace_events_hist.c)：histキー・サイズ・フィルターを解析する。EINVALだけでは未対応と構文拒否を区別できない。
- [上流のmapサイズ定義](https://github.com/torvalds/linux/blob/v6.12/kernel/trace/tracing_map.h)：最小サイズは2の7乗。境界集計のsize=128が小さすぎるとは判断できない。

公開ソースの構文確認を実機のビルド設定の確認と混同しない。
この版は機能未確認のまま休止を待つ流れを修正する。実機が集計に対応することや、
集計開始が成功することは新しい点検結果で判断する。

0.7.80検証：関連126件のテスト成功。点検時に記録を有効化しないこと、非対応と設定拒否の識別、失敗時の解除・自動通知・測定枠保持を合成環境で確認。実機対応は未確認。

## 0.7.81: カーネル設定の自動確認

更新して再起動すると、復帰の自動記録が有効で既存の電池測定IDがあるDM200に限り、一般ユーザー権限の別プロセスで設定を確認する。追加の準備メニュー・管理者パスワード・休止・マーカーは不要。以前の記録プロセスが残っていても、新版の確認処理が起動する。既存の測定IDと準備世代4は変更しない。

`/proc/config.gz` を優先する。読み取れない、または必要項目が欠ける場合は、起動中カーネルのrelease名に一致する `/boot/config-<release>` も確認する。後者は名前が一致する候補にすぎず、起動中のビルド設定であるとは断定しない。どちらも読めない場合は失敗理由とerrnoを記録し、権限昇格は行わない。

送信は `source=automatic_kernel_config`、`event=kernel_config`、`protocol=1`。測定ID・boot_id・kernel・app_version・時刻と、固定の6項目（HIST_TRIGGERS / EVENT_TRACING / TRACING / FTRACE / IKCONFIG / IKCONFIG_PROC）だけを含む。値はy/m/n、未記載はnull。全設定、任意文字列、例外メッセージ、原稿は送信しない。展開後2MiB、処理10秒を上限とする。準備状態・電池測定とは別の報告であり、測定件数や電流平均には含めない。

同一測定ID・ブート・収集protocolにつき一度だけ、既存の非公開送信キューへ渡す。未送信ファイルを保持し、既存の送信処理で再試行する。端末のカーネル・tracefs・電源設定を変更せず、カーネル機能を有効にする処理も含まない。

検証: 2026-12-11、設定読取・重複抑止・権限エラー・展開上限・非公開項目の除外と、既存の記録・送信・更新関連133件が成功。実機での設定取得は更新後の報告待ち。
