> この文書は、README の短い入口化（2026-12-26）に伴い、旧 README の「第5段の通知」節を内容を変えずに移したものです。見出しの階層だけを調整しています。入口は [README](../../README.md)、文書の索引は [docs/README.md](../README.md) を参照してください。

# 第5段の通知

ADR 0082 決定 10 の実装段 5 を `agora_service.sigil`（画面の通知・メール設定・送信待ち管理）と `agora_mail.sigil`（外部配送）に実装している。既存の段 4 までのデータベースは、開くときに `notifications`・`notification_prefs`・`mail_outbox` の 3 表を一度だけ同時に作って引き継ぐ。

- 固定した依存の版:
  - `sigil-db`: `9483e36f08c35bfc62b3beeb008a531887506037`（`9483e36f`）
  - `sigil-stash-kv`: `860185225ca88beea5a1d45e6ebde94cc4c4162d`（`86018522`）
  - `sigil-rune-auth`: `1aa36a7b571dd6ef1c211edb9514d6398c7d593d`（`1aa36a7b`）
  - `sigil-herald-queue`: `c02dd0db5c52d3f5fe455d975c9c11d824b4de42`（`c02dd0db`）
  - `sigil-raven-mail`: `c78e06f7e2a5494f1dd6d13f6849bd7cd3021339`（`c78e06f7`）
- 画面の通知（`agora_service.sigil`）:
  - フォローされた（`Followed`）・いいねされた（`Liked`）・返信された（`Replied`）の 3 種。行為の確定と通知の保存（およびメール設定が有効な場合の送信待ちレコード保存）を同じ sigil-db トランザクションで確定する
  - 重複抑制（`(宛先, 種類, 行為者, 対象)` で一意）、自己行為の抑止、ブロック関係の除外、削除済み対象の除外はいずれも段 1 の契約（`contract.sigil`）を通して判定する（段 3 レビュー P2-3 の `follow` も契約の `follow_user` を通る形に整理した）
  - 入口に対応するサービス関数は `notifications`（`GET /api/notifications` 相当、`Cache-Control: private, no-store`・未読上限 99）、`unread_count`、`mark_read`・`mark_read_until`（`POST /api/notifications/read` の個別・一括既読）、`purge_notifications`（90 日経過行の定期走査回収）
- 外部配送（`agora_mail.sigil`）:
  - 利用者が `set_email_notification` で有効化した場合だけ `mail_outbox` に送信待ちを積む。配送係（`dispatch_outbox`）が同じ宛先・同じ種類で時間の窓内の通知を要約 1 通にまとめ、送信待ちレコード ID を冪等キー（`agora-outbox-<id>`）として `herald-queue` の `raven.send` 入口へ JSON 封筒を投入する
  - メール本文には投稿本文を載せず、通知の種類・件数と画面の通知一覧 URL（`/notifications`）のみとする。配送が失敗しても画面の通知には影響しない
  - 配送係やキューの停止・再開後も未投入の送信待ちとキュー内のジョブが滞留なく復旧し、重複配送が起きても `raven-mail` 側の `admit_job` が同じ `idempotency_key` で抑止する

## メール要約の時間の窓と実測

同じ宛先・同じ種類の通知を 1 通にまとめる既定の時間の窓は `default_summary_window_seconds() = 300` 秒（5 分）とした。Antigravity Remote Agents（Linux x86_64）で、300 秒の窓内に発生した 3 件のいいね通知を要約 1 通として `herald-queue` へ投入し `mail_outbox` を更新するまでの実測値は次のとおり。

| 操作 | 評価器 | ネイティブ |
| --- | ---: | ---: |
| 3 件の通知の要約 1 通化・`raven.send` 投入・outbox 更新 | 835.5 ms（835,505,229 ns） | 119.9 ms（119,887,664 ns） |

```sh
SIGIL=/path/to/sigil ./tests/stage5.sh
```

固定した依存（上記 5 リポジトリ）を使って段 5 の試験と段 1〜4 の回帰試験を評価器とネイティブの双方で実行する。取得済みの作業ツリーは `SIGIL_DB_CORE`・`SIGIL_STASH_KV`・`RUNE_AUTH_ROOT`・`HERALD_QUEUE_ROOT`・`RAVEN_MAIL_ROOT` で渡せる。
