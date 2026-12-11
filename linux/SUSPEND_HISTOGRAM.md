# 休止中のカーネル集計（0.7.78）

## 導入

「ファイル → 更新して再起動」の後、一度だけ「Linux → 休止中の記録を準備…」を実行する。管理者権限で配置された補助プログラムも更新するため、この準備が必要。旧記録を保存したまま、新しい測定IDへ一度だけ切り替わる。普段の休止・復帰で最大3回記録し、既存の非公開送信経路へ自動で取り込む。写真・手動マーカー・定時確認は不要。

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
- 専用tracefsインスタンスのみ変更し、終了・失敗時に境界トリガー、hist、イベントを解除する。フックの12/15秒タイムアウトと既存の保存上限は継続する。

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
