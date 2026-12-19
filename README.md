# sigil-agora-post

> **English summary** — An application-layer Sigil component providing an SNS (social networking service) like X or Threads: posts, follows, timelines, reactions and notifications. It proves that loosely coupled Sigil components can compose into a real service.
>
> Implementation stages 1-7 (contracts, posts, follows, reactions, notifications, attachments, deployment) are in place. DMs, search, trends and monetization are out of the initial scope.
>
> Most documents in this repository are in Japanese. AI agents: start with [llms.txt](llms.txt) for a machine-readable summary (what this is, how to try it, constraints, what to read next). The Japanese text below is authoritative.


X や Threads のような SNS（ソーシャルネットワーキングサービス）を提供する、Sigil 部品群のアプリケーション層の部品。agora＝古代ギリシャで人々が集い、語り合った広場を名前の由来とし、post＝投稿を示す。

## 役割

- 投稿、フォロー関係（ソーシャルグラフ）、タイムライン／フィード、反応（いいね等）、通知を担う
- 役割は「人と投稿のつながり」に一つに絞る。コメント（投稿への返信）は投稿と地続きのため初期範囲に含める。DM・検索・トレンド・収益化は初期範囲に入れず、後段で扱う
- 部品群を「使う側」に立つアプリケーション層の部品の2件目（1件目は sigil-lantern-stream）。疎結合な部品の組み合わせで本格的なサービスが作れることの実証（ドッグフーディング）の範囲を、映像の公開から人と人のつながりへ広げる
- 将来、所有者の VTuber キャラクター「シジ」の発信の場になりうる

## 既存部品との分担

- 認証: アカウントは sigil-rune-auth
- 保存: 投稿・フォロー関係・反応は sigil-db
- 通知の配送: sigil-herald-queue へ投入し、sigil-raven-mail 等が配送する。本部品は通知の発生まで
- メディアの配信: 画像等のファイルは sigix が静的配信する
- 入口の経路: sigil-atlas-dns → sigil-shield-tls → sigil-aegis-waf → sigix の主経路に乗る
- 監視: sigil-argus-observe

## 状態

[ADR 0082](https://github.com/goodnasubi/sigil/blob/94373979983a5b90f01035cfcafe40c1b6988ffb/docs/decisions/0082-agora-post.md) 決定 10 の実装段 1「契約と状態機械」、実装段 2「投稿とプロフィール」、実装段 3「フォロー・ブロック・タイムライン」、実装段 4「反応と返信」、実装段 5「通知」、実装段 6「添付画像」、実装段 7「通しの配備」を実装済み。

## 第1段の契約試験

[ADR 0082](https://github.com/goodnasubi/sigil/blob/94373979983a5b90f01035cfcafe40c1b6988ffb/docs/decisions/0082-agora-post.md) 決定 10 の実装段 1 を `contract.sigil` に実装している。認証済み主体（`Principal`）と時計の読み取り（`Clock`）を型付きの値として受け取り、純粋な判定（`effects none`）で模擬ストア（`Store`）を更新する。

- 本文の UTF-8 検証、制御文字（LF・TAB を除く）拒否、NFC 正規化と正規化後 500 文字（Unicode コードポイント数）上限
- 投稿の状態遷移（`Published` → `Deleted` の終端）、墓標（本文・添付・反応参照の消去と親子関係の保持）、編集なし（`edit: none`）
- 操作 ID による作成の冪等と内容不一致の拒否（`Conflict`）、不透明な投稿 ID の発行
- 片方向フォローの冪等・上限（既定 2000）、フォロー関係の公開範囲は本人だけ（`graph_visibility: owner_only`）
- ブロックの冪等と効果（双方向フォロー解除、以後のフォロー・返信・反応の一様な拒否、タイムライン・返信・通知からの除外）
- いいね反応の冪等と非正規化件数の照合、自己いいね時の通知抑止、反応者一覧の投稿者・運用者限定
- 返信のルート直下への平坦化、ルート投稿者による非表示、運用者による強制削除・投稿停止と監査ログ
- 通知（フォロー・いいね・返信）の発生、`(宛先, 種類, 行為者, 対象)` による重複抑制、削除済み対象の除外、個別・一括既読、未読上限 99、90 日保持
- ホーム（直近 7 日）・主体別・返信一覧のキーセットページ境界（既定 20・最大 50、追加・削除下での安定性、改竄カーソルでの権限逸脱防止）

Linux で Sigil と C コンパイラを用意し、次を実行する。確認に使った Sigil は `goodnasubi/sigil@94373979983a5b90f01035cfcafe40c1b6988ffb`。

```sh
SIGIL=/path/to/sigil ./tests/stage1.sh
```

同じ Sigil の試験を評価器とネイティブ実行で走らせ、どちらも期待出力と完全一致すると成功する。

## 第2段の投稿とプロフィール

ADR 0082 決定 10 の実装段 2 を `agora_service.sigil`（投稿サービス）と `agora_auth.sigil`（認証層）に実装している。段 1 の契約（`contract.sigil`）を判定の核としてそのまま呼び、保存と認証を実部品へ接続する。

- 保存（sigil-db）: 1 回の操作は直列トランザクション 1 つで、成功は WAL の同期の後にだけ返す。成否が不明になった店は止まり、閉じて開き直すまで何も受けない。起動時に保存済みの表から契約の `Store` を組み立て直すので、再起動後も投稿・プロフィール・墓標・操作 ID・投稿停止・監査ログが戻り、権限の判定は変わらない
- 認証（sigil-rune-auth）: 利用者表と永続セッションを使い、セッションの秘密値から 16 バイトの利用者 ID を得る。認証できない要求は投稿サービスへ渡さない
- 投稿: 認証済みの作成と削除、操作 ID による冪等（同内容の再送は同じ投稿 ID、違う内容は `Conflict`）、投稿者本人と運用者の権限の分離（運用者は強制削除と投稿停止だけ。本人用の削除経路は使えない）、墓標
- プロフィール: 作成・取得・更新、一意のハンドル、表示名
- 頻度制限: 主体ごとに既定 30 回 / 3600 秒（初期値）。超えると `RateLimited`（HTTP 429）。操作 ID の再送は数えない
- 運用者: 契約は正の主体番号を要求するため、運用者の利用者 ID もプロフィールを持つ必要がある
- 段 2 の範囲外: 返信（段 4）、フォロー・ブロック・反応・通知（段 3〜5）、HTTP の入口。頻度制限の窓はプロセス内の状態で、再起動で空になる
- 投稿 ID: 契約の ID は乱数ではなく線形合同法の値なので、サービスは作成のたびに OS の乱数で種を引き直す

```sh
SIGIL=/path/to/sigil ./tests/stage2.sh
```

固定した依存（sigil-db `9483e36f`、sigil-stash-kv `86018522`、sigil-rune-auth `1aa36a7b`）を取得して作業用の root へ並べ、`fmt --check`・`check`・評価器とネイティブの実行を行い、期待出力と完全一致すると成功する。続けて段 1 の試験（`tests/stage1.sh`）も走らせ、実部品の接続後も段 1 の契約が保たれていることを確かめる。取得済みの作業ツリーは `SIGIL_DB_CORE`・`SIGIL_STASH_KV`・`RUNE_AUTH_ROOT` で渡せる。セッションの検証に使う PBKDF2 の反復回数は試験では規則の下限 4096 にしてあり、評価器での実行は約 30 秒かかる。


## 第3段のフォロー・ブロック・タイムライン

- フォローと解除は方向付きで冪等。フォロー上限は主体ごとに 2,000 件で、フォロー中・フォロワーの一覧と件数、ブロック一覧は認証済みの本人が取得できる。
- ブロック登録と双方向のフォロー削除を、sigil-db の一つのトランザクションで確定する。解除後もフォローは解除されたままになる。どちらの向きでも、ブロック中のフォローは一様に拒否する。段 1 の返信・反応・通知のブロック判定は契約試験で確認し、実部品への接続は後段で扱う。
- ホームは自分とフォロー中の主体の、現在時刻までの直近 7 日の投稿を時刻索引から読む。主体別一覧は投稿者の索引で候補を絞る。降順のキーは投稿時刻と投稿 ID で、削除済み投稿は墓標として返し、閲覧者がブロックした主体の投稿は除く。カーソルは署名なしで、取得ごとに現在のフォロー・ブロック・削除状態を適用する。件数は既定 20 件、最大 50 件。サービスの応答には `Cache-Control: private, no-store` 用の値を含む。
- フォローの頻度上限は初期値として主体ごとに新規追加 60 件 / 3,600 秒。再送と拒否は数えず、61 件目は残り秒数付きの `RateLimited`（HTTP 429）を返す。頻度の窓は段 2 の投稿と同様にプロセス内に保持する。グラフは再起動後も保持され、段 2 の DB を開く際には表と索引を一つのトランザクションで追加する。

```sh
SIGIL=/path/to/sigil ./tests/stage3.sh
```

段 2 と同じ固定依存で、段 3 の機能試験・負荷試験と段 1・2 の回帰試験を評価器とネイティブの双方で実行する。負荷試験は 2,000 フォロー、窓内 2,000 投稿、窓外 2,000 投稿を実 DB に用意し、ホームの先頭 20 件の取得時間を計測する。計測には DB の起動・データ投入を含めない。頻度試験は一つの主体で 60 件の追加が成功するまでと、続く 1 件が 429 になるまでの合計時間を測る。経過時間は単一リクエストと直列書き込みの測定値で、配備時の並行リクエストは段 7 で扱う。

Codex Cloud（Linux x86_64、AMD EPYC 7763、3 vCPU）で、Sigil `94373979983a5b90f01035cfcafe40c1b6988ffb` を使用した 1 回の測定結果。

| 操作 | 評価器 | ネイティブ |
| --- | ---: | ---: |
| ホーム先頭 20 件（2,000 フォロー、窓内 2,000 投稿） | 4.393 秒 | 350 ms |
| 新規フォロー 60 件と 61 件目の 429（直列） | 9.219 秒 | 844 ms |

窓外 2,000 投稿を索引の範囲で除いた条件で、フォロー上限に達した主体のホームをネイティブで 350 ms で組み立てられた。フォローの初期値には、60 件の連続登録と直後の拒否をこの条件で確認できた 60 件 / 時を採用した。

## 第4段の反応と返信

ADR 0082 決定 10 の実装段 4 を `agora_service.sigil` に実装している。段 1 の契約をそのまま呼び、保存は sigil-db、認証は sigil-rune-auth を使う。既存の段 3 までのデータベースは、開くときに `likes`・`hidden_replies` の表を一度だけ作って引き継ぐ。

- 反応（いいね）: `like`・`unlike`。組（投稿 ID、主体）の行が正本で、付与と取り消しは冪等。投稿の反応数の列は、行の追加・削除と同じトランザクションで増減する。墓標への遷移は、その投稿の反応の行も同じトランザクションで消す。反応した主体の一覧（`likers`）は投稿者と運用者だけで、一般の閲覧者は件数だけ。自分の投稿へのいいねは許可する（通知は段 5）。削除済み・ブロック関係・存在しない投稿への反応は拒否する（403）
- 件数の照合: `reconcile_likes` が、保存した反応の行数と投稿の反応数の列、契約の照合（`reconcile_like_count`）を突き合わせ、食い違う投稿と投稿の無い反応の数を返す。0 ならずれは無い。試験は追加・取り消し・墓標・一括・再起動の各時点で 0 を確かめる
- 返信: `create_reply`。親の投稿 ID を持ち、ルートは契約が決める。返信への返信も同じルートの下に平坦に並び、親の投稿 ID が返信先を示す。親が墓標になっても返信は残る。一覧 `replies` はルート直下の返信を時刻の昇順のキーセットで返す。ホームに出るのはフォロー中の主体が書いた返信だけ
- 非表示: `hide`。ルート投稿者だけが、自分の投稿に付いた返信を非表示にできる（冪等。返信は削除しない。理由を保存する）。非表示の返信は、ルート投稿者と運用者の返信一覧には残り、一般の閲覧者の返信一覧・ホーム・主体別一覧からは外れる。契約の `get_replies` を、ルート投稿者と運用者には非表示の返信も返すよう変えた（段 1 の試験の観点は変わらない）
- 運用者: 強制削除は返信にも効き、同じ `deleted`（理由と監査ログ付き）に遷移する。投稿停止は段 2 のとおり
- 頻度制限（初期値。段 2〜4 の実測で見直す）: 返信は主体ごとに 60 回 / 3600 秒（`default_reply_limit`）、新規のいいねは 120 回 / 3600 秒（`default_like_limit`）。超過は 429。冪等な再送と取り消しは数えない。投稿は 30 回、フォローは 60 件 / 時（段 2・3）。頻度制限の窓はプロセス内の状態で、再起動で空になる

```sh
SIGIL=/path/to/sigil ./tests/stage4.sh
```

段 4 の試験に続けて段 3・段 2・段 1 の試験も同じ依存で走らせる。評価器とネイティブの双方が期待出力と一致すると成功する。評価器では全体で約 11 分かかる。

### 一覧の取得コストの記録（段 3 のレビューの申し送り P2-1・P2-2）

段 4 では実装を変えず、実測条件を記録する。

- ホーム（P2-1）: 7 日の窓の中の投稿を時刻の索引で読み、フォロー関係で絞る。読む量は「窓内の全投稿」に比例し、フォロー中の件数には依存しない。段 3 の負荷試験（フォロー 2,000 件・窓内 2,000 投稿・窓外 2,000 投稿）での最初の 1 ページは、評価器で約 4.9 秒、ネイティブで約 0.24 秒（このリポジトリの CI と同じ依存・単一スレッド・初回取得。環境で変わる）
- 主体別（P2-2）: 対象の主体の投稿を作成者の索引で全件読み、キーセットで切る。読む量は「その主体の全投稿」に比例する。上限は投稿の頻度制限（30 回 / 時）に事実上支配される
- 方針: 初期の利用者数では、この読み方で足りると判断した。窓内の投稿数が数万を超える、または 1 主体の投稿が数千を超える見込みになったときは、フォロー関係ごとの索引、またはページ単位の走査の打ち切りを段 7（通しの配備）の前に導入する。それまでは負荷試験（`tests/stage3.sh`）の実測を目安に見直す

## 第5段の通知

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

### メール要約の時間の窓と実測

同じ宛先・同じ種類の通知を 1 通にまとめる既定の時間の窓は `default_summary_window_seconds() = 300` 秒（5 分）とした。Antigravity Remote Agents（Linux x86_64）で、300 秒の窓内に発生した 3 件のいいね通知を要約 1 通として `herald-queue` へ投入し `mail_outbox` を更新するまでの実測値は次のとおり。

| 操作 | 評価器 | ネイティブ |
| --- | ---: | ---: |
| 3 件の通知の要約 1 通化・`raven.send` 投入・outbox 更新 | 835.5 ms（835,505,229 ns） | 119.9 ms（119,887,664 ns） |

```sh
SIGIL=/path/to/sigil ./tests/stage5.sh
```

固定した依存（上記 5 リポジトリ）を使って段 5 の試験と段 1〜4 の回帰試験を評価器とネイティブの双方で実行する。取得済みの作業ツリーは `SIGIL_DB_CORE`・`SIGIL_STASH_KV`・`RUNE_AUTH_ROOT`・`HERALD_QUEUE_ROOT`・`RAVEN_MAIL_ROOT` で渡せる。


## 段 6 添付画像（ADR 0082 決定 10）

- 登録は `POST /api/attachments`。rune-auth のセッション ID は 32 バイトの値を十六進化し、`Authorization: Bearer <token>` で渡す。本文には JPEG・PNG・WebP のファイルをそのまま入れ、対応する `Content-Type` を付ける。成功時は `201` と不透明な添付 ID を返す。
- 投稿は `POST /api/posts`。同じ認証で JSON の `operation_id`、`body`、`attachments`（登録済み ID の配列、最大 4 件）を送る。本文を空にできるのは添付がある場合。参照できるのは登録者本人で、有効期限内かつ他の投稿がまだ参照していない添付に限る。操作 ID の再送は本文と添付 ID の順序が一致すると同じ投稿 ID を返す。公開投稿の `GET /api/posts/<id>` は本文・墓標状態・順序付きの添付 ID を返す。
- 未参照の添付は登録から 24 時間で参照できなくなり、起動時と稼働中は毎分回収する。画像は登録時に再符号化し、同期した後に DB へ登録する。公開は投稿・通知と同じトランザクションで確定する。本人による削除（`DELETE /api/posts/<id>`）と既存の運用者強制削除では、墓標化と同じトランザクションで参照を消去し、コミット後にファイルを撤去する。中断で残ったファイルは起動時に回収する。
- 画像の専用処理は `python3 image_sanitizer.py <port>` で起動する。Python 3.12・Pillow 13.0.0（JPEG・PNG・WebP 対応）で検証した。実データの形式を宣言と照合し、静止画像をデコードして方向を適用した後、画素から新規の画像を生成する。EXIF・GPS・XMP・ICC・テキストなど、元画像のメタデータは引き継がない。破損、未対応形式、アニメーション、および 1,200 万画素超を拒否する。
- 呼び出し側は既存の `open_service` と `open_auth` でストアを開き、専用ディレクトリと現在時刻を `enable_attachments` に渡してから `serve_attachments` を起動する。API と画像処理のリスナーはいずれもループバック。画像ディレクトリはサービスだけが書き込み、sigix には読み取りだけを許す。

sigix は [`1abdf6ea1724578acf195938321fd711697ea1f6`](https://github.com/goodnasubi/sigix/commit/1abdf6ea1724578acf195938321fd711697ea1f6) に固定する。公開 URL は `/attachments/<id>`。静的経路を次のように設定し、同じ画像ディレクトリを別経路の配信ルートに含めない。sigix が GET・HEAD ごとに呼ぶ `POST /static-auth` は API の公開経路に含めない。コミット済み参照がなければ配信は 404 になり、静的経路の応答には `Cache-Control: no-store` が付く。

```json
{
  "routes": [
    {
      "prefix": "/attachments/",
      "type": "static",
      "root": "/srv/buzz-attachments",
      "static_auth": "127.0.0.1:9000"
    },
    { "prefix": "/api/", "type": "proxy", "backends": ["127.0.0.1:9000"] }
  ]
}
```

### 本文上限と検証

画像 1 枚の上限は **1,048,576 バイト（1 MiB）**。登録要求は画像を直接本文に入れるため、フォームや Base64 の分の余裕は不要。再符号化後にも同じ上限を適用し、sigix の既定の応答本文上限で配信できるようにする。

| 区間 | 1,048,576 バイト | 1,048,577 バイト |
| --- | --- | --- |
| sigix → Buzz（登録用 PNG、評価器とネイティブ） | 201、登録成功 | 413、登録なし |
| aegis-waf の既定設定（PROXY v2 付き独立ループバック試験、評価器とネイティブ） | テスト上流が全本文を受信 | 413、上流に転送なし |
| shield-tls の既定設定（TLS 1.3 の独立ループバック試験、ネイティブ） | テスト上流が全本文を受信 | テスト上流が全本文を受信 |

aegis-waf は `e801bdca74ed8ff980dbd78fc3bead87e8677051`、shield-tls は `7eb2bf9b74f7c23b586f131fa473b88fda6932f3` で計測した。atlas-dns は名前解決を担い、shield-tls は HTTP 本文を解釈せずに中継する。実配備のタイムアウトや経路設定も含む通しの接続確認は段 7 で行う。配備先の実効本文上限が小さい場合は、この上限で画像を通せるよう入口の設定をそろえる必要がある。

```bash
SIGIL=/path/to/sigil ./tests/stage6.sh
```

Codex Cloud の検証には Sigil `7117089b86c2cb40951a53931f3a7b4acf1deaac` を使用した。段 6 のスクリプトは固定版の sigix を取得し、評価器とネイティブで同じ HTTP 試験を実行してから段 1〜5 の回帰試験を実行する。取得済みの sigix 作業ツリーは `SIGIX_SOURCE_ROOT` で渡せる。Python を切り替える場合は `PYTHON` を指定できる。試験は GPS EXIF 付きの JPEG・PNG・WebP、偽装・破損データ、上限の境界、未公開・削除済み URL の拒否、キャッシュ禁止、別主体からの参照拒否、冪等再送、期限切れ画像と中断時の残存ファイルの回収を確認する。

## 段 7 通しの配備（ADR 0082 決定 10）

ADR 0082 決定 9・10 に基づき、全 API を束ねる常駐 HTTP サーバー（`agora_http.sigil`・`agora_server.sigil`）と非同期の Argus 観測送出（`agora_observe.sigil`）を実装し、`atlas-dns → shield-tls → aegis-waf → sigix → sigil-agora-post` および `argus-observe` を固定版の契約で実接続して通し確認した。

### 固定した依存の版

| 部品 | 固定コミット（40 桁 SHA） | 役割 |
| --- | --- | --- |
| `sigil` | `7117089b86c2cb40951a53931f3a7b4acf1deaac` | コンパイラ・実行時 |
| `sigil-atlas-dns` | `38d9459f75c2ce46607a7958decd9a805fb5e641` | 権威 DNS（UDP/TCP・管理 API） |
| `sigil-shield-tls` | `7eb2bf9b74f7c23b586f131fa473b88fda6932f3` | TLS 1.3 終端・PROXY protocol v2 送出（`shield_relay_server.sigil`） |
| `sigil-aegis-waf` | `e801bdca74ed8ff980dbd78fc3bead87e8677051` | PROXY v2 受付・SNI/Host 照合・WAF 検査・本文 1 MiB 上限 |
| `sigix` | `1abdf6ea1724578acf195938321fd711697ea1f6` | PROXY v2 受付・`/api/` プロキシ・`/attachments/` 静的認可配信 |
| `sigil-argus-observe` | `113aeed4932d841d752d752e77dc767ed6b4c886` | ログ・メトリクス収集・死活監視（`heartbeat_ping`） |
| `sigil-db` | `9483e36f08c35bfc62b3beeb008a531887506037` | 永続ストア（Buzz・atlas-dns・argus-observe） |
| `sigil-stash-kv` | `860185225ca88beea5a1d45e6ebde94cc4c4162d` | `sigil-rune-auth` の依存 |
| `sigil-rune-auth` | `1aa36a7b571dd6ef1c211edb9514d6398c7d593d` | 利用者・永続セッション認証 |
| `sigil-herald-queue` | `c02dd0db5c52d3f5fe455d975c9c11d824b4de42` | 外部通知キュー（段 5 回帰） |
| `sigil-raven-mail` | `c78e06f7e2a5494f1dd6d13f6849bd7cd3021339` | メール配送（段 5 回帰） |

### HTTP 入口と観測（`agora_http.sigil`・`agora_observe.sigil`・`agora_server.sigil`）

- **API 入口**: 投稿・返信（`POST /api/posts`、`GET`/`DELETE /api/posts/{id}`、`GET /api/posts/{id}/replies`、`POST /api/posts/{id}/hide`）、フォロー（`PUT`/`DELETE /api/users/{sub}/follow`、`GET /api/users/{sub}/following`・`followers`）、ブロック（`PUT`/`DELETE /api/users/{sub}/block`、`GET /api/blocks`）、タイムライン（`GET /api/timeline/home`、`GET /api/users/{sub}/posts`）、反応（`PUT`/`DELETE /api/posts/{id}/like`）、通知（`GET /api/notifications`、`POST /api/notifications/read`）、添付画像（`POST /api/attachments`）、死活応答（`GET /api/health`・内部 `GET /healthz`）、sigix 向け内部認可（`POST /static-auth`）。
- **CSRF・権限**: `AGORA_ORIGIN` を指定すると、すべての更新系（`POST`/`PUT`/`DELETE`、内部 `/static-auth` を除く）で `Origin` の完全一致を強制する（不一致は 403）。JSON 更新系は `Content-Type: application/json` を必須とする（415）。`sigix` の公開経路には `/attachments/` と `/api/` だけを載せ、`POST /static-auth` は外部から到達できない（404）。頻度制限超過時は `Retry-After` ヘッダー付きの 429 を返す。
- **Argus 観測（`component: "sigil-agora-post"`）**: 有界キューから背景タスクで `POST /ingest` へ NDJSON バッチを送出する。
  - 稼働状態: `heartbeat_ping`（Gauge `1.0`）を 2 秒間隔で送出し、Argus の `/api/components` で `healthy` を維持する。
  - 主要指標: `agora_requests_total`（`route`, `status`）、`agora_request_duration_seconds`（5 境界ヒストグラム）、`agora_errors_total`（`route`, `status`）、`agora_rate_limited_total`（`action`）、`agora_telemetry_dropped_total`。
  - 個人情報非出力（ADR 0082「脅威と対策」）: ログとメトリクスには有限な経路・状態・理由分類と投稿 ID・主体 ID の先頭 8 桁 hex（`sub_short`）だけを出し、本文・ハンドル・表示名・メールアドレス・EXIF/位置情報・セッショントークンは一切出さない。通し試験で Argus の実データと全プロセスログに対する非含有を自動検証している。

### 配備手順（起動順序と設定）

下流から入口へ向かって次の順で起動する（停止時は逆順）。すべての内部通信はループバック（`127.0.0.1`）に閉じ、画像ディレクトリは Buzz のみに書き込み権限、sigix には読み取り権限だけを与える。TLS 秘密鍵（PKCS#8・ECDSA P-256）の権限は `0600` に限る（`0o077` が立つと `shield-tls` は起動を拒否する）。

1. **`argus-observe`**: `ARGUS_TEST_DB=/srv/argus-db` 等を指定してループバック待受（例 `127.0.0.1:7490`）で起動する。
2. **`image_sanitizer.py`**: `python3 image_sanitizer.py 9001`（ループバック待受、Pillow 13.0.0）。
3. **`agora-server`**:
   ```sh
   AGORA_DATA_DIR=/srv/buzz \
   AGORA_PORT=9000 \
   AGORA_SANITIZER_PORT=9001 \
   AGORA_ARGUS_PORT=7490 \
   AGORA_ORIGIN=https://app.buzz.example \
   AGORA_PBKDF2_ITERATIONS=600000 \
   ./agora-server
   ```
4. **`sigix`**: `proxy_protocol: true`、`trusted_proxies: ["127.0.0.1"]`、`max_response_body: 1048576` を指定し、経路は `/attachments/`（`static_auth: "127.0.0.1:9000"`）と `/api/`（`proxy`）のみとする。
   ```json
   {
     "listen": "127.0.0.1:8081",
     "max_response_body": 1048576,
     "connect_timeout_ms": 2000,
     "read_timeout_ms": 30000,
     "proxy_protocol": true,
     "trusted_proxies": ["127.0.0.1"],
     "routes": [
       { "prefix": "/attachments/", "type": "static", "root": "/srv/buzz/images", "static_auth": "127.0.0.1:9000" },
       { "prefix": "/api/", "type": "proxy", "backends": ["127.0.0.1:9000"] }
     ]
   }
   ```
5. **`aegis-waf`**: `AEGIS_PORT=8080 AEGIS_UPSTREAM_PORT=8081 AEGIS_ARGUS_PORT=7490` に加えて経路定義（`AEGIS_ROUTES`）と、主体別頻度制限の検証・通常運用を妨げない IP レート上限（例: `AEGIS_KEY_RATE=100 AEGIS_KEY_BURST=200`）を設定して起動する。
6. **`shield-tls`**:
   ```sh
   ./shield-tls '[--listen,127.0.0.1:8443,--upstream,127.0.0.1:8080,--cert,/etc/shield/chain.pem,--key,/etc/shield/key.pem,--name,app.buzz.example,--max-handshaking=32,--max-handshaking-per-source=32,--max-connections-per-source=64,--handshake-timeout=60,--idle-timeout=60]'
   ```
7. **`atlas-dns`**: `ATLAS_BEARER_KEY_HEX`・`ATLAS_DNS_PORT`・`ATLAS_ADMIN_PORT`・`ATLAS_ARGUS_PORT` を指定して起動し、認証付き管理 API（`PUT /api/v1/zones/buzz.example`）で `app.buzz.example` の A レコードを登録する。

### 実測結果

測定環境: Antigravity Remote Agents（Linux 6.18.65 x86_64、Intel Xeon 2.30 GHz 2 vCPU、Sigil `7117089b86c2` ネイティブバイナリ、Python 3.12 / Pillow 13.0.0、2026-12-07 JST 計測）。

#### 1. 入口の本文上限（通し経路での再確認）

| 区間 | 1,048,576 バイト（1 MiB） | 1,048,577 バイト（1 MiB + 1） |
| --- | --- | --- |
| `atlas-dns → shield-tls → aegis-waf → sigix → Buzz` | `201`（登録・公開・EXIF 除去後配信 `200`） | 入口で拒否（TLS 早期切断、ファイル未登録） |
| `aegis-waf → sigix → Buzz`（PROXY v2 直結） | `201` | `413`（上流転送なし、ファイル未登録） |

#### 2. 主体別の頻度制限（実経路通し）

- 条件: 投稿の既定上限 `30 件 / 3,600 秒`、`atlas-dns → shield-tls → aegis-waf → sigix → Buzz` の全区間経由。
- 結果: 利用者 `carol` は 30 件目まで `201`、31 件目で **`429`**（`Retry-After: 3581`、連続 30 接続＋拒否 1 回の所要時間 `15.581 秒`）。直後に同一接続元 IP から別主体 `bob` が送信した投稿は **`201`** で受理され、Argus 側で `agora_rate_limited_total` と `rate_limited` ログを確認した。

#### 3. 同時閲覧・投稿・フォロー時の資源予算

| 経路・条件 | 並行数 / 総要求数 | 経過時間 | p50 / p95 / max | CPU 時間（秒） |
| --- | --- | ---: | ---: | --- |
| 全区間 TLS（閲覧 6・投稿 6・フォロー 6） | 6 / 18 | 7.782 秒 | 1,644.27 / 5,648.74 / 5,648.74 ms | shield `7.42`・agora `0.89`・aegis `0.06`・sigix `0.03` |
| WAF→sigix→Buzz（閲覧 24・投稿 12・フォロー 12） | 8 / 48 | 2.017 秒 | 304.14 / 456.86 / 481.85 ms | agora `1.84`・sigix `0.09`・aegis `0.06` |

同時実行後の各プロセス使用メモリ（`VmRSS` / `VmHWM`）とデータ容量:

| 部品 | VmRSS | VmHWM（ピーク） |
| --- | ---: | ---: |
| `agora-server` | 3,952 KiB | 6,480 KiB |
| `sigix` | 2,276 KiB | 4,764 KiB |
| `aegis-waf` | 1,776 KiB | 5,492 KiB |
| `shield-tls` | 2,760 KiB | 2,760 KiB |
| `atlas-dns` | 3,492 KiB | 3,580 KiB |
| `argus-observe` | 4,720 KiB | 7,432 KiB |
| `image_sanitizer.py` | 21,320 KiB | 24,436 KiB |
| Buzz データディレクトリ合計 | — | 2,572,566 バイト |

#### 4. タイムラインの応答時間

- 条件: フォロー数 **2,000 件**（上限値）、直近 7 日窓内 **2,000 投稿**、7 日窓外 **2,000 投稿**、主体別タイムライン対象主体（主体 2）の投稿数 **101 件**（窓内 100・窓外 1）、取得件数 `limit=20`（カーソル 2 ページ目の重複なし・`Cache-Control: private, no-store` も確認）。

| 対象・経路 | 標本数 | min | p50 | p95 | max |
| --- | ---: | ---: | ---: | ---: | ---: |
| ホーム（`GET /api/timeline/home?limit=20`・全区間 TLS） | 5 | 1,220.36 ms | 1,225.91 ms | 1,263.41 ms | 1,263.41 ms |
| ホーム（`GET /api/timeline/home?limit=20`・WAF→sigix→Buzz） | 10 | 860.44 ms | 895.92 ms | 938.99 ms | 938.99 ms |
| 主体別（`GET /api/users/{sub}/posts?limit=20`・全区間 TLS） | 5 | 443.55 ms | 452.05 ms | 470.37 ms | 470.37 ms |
| 主体別（`GET /api/users/{sub}/posts?limit=20`・WAF→sigix→Buzz） | 10 | 52.10 ms | 53.53 ms | 56.54 ms | 56.54 ms |

### 障害時の振る舞いと復旧手順

全依存部品の停止・再起動を通し経路上で検証した。

| 停止した部品 | 停止中の振る舞い | 復旧手順と確認結果 |
| --- | --- | --- |
| `argus-observe` | Buzz の通常 API は影響なく `200` を継続（欠落は `agora_telemetry_dropped_total` に計上） | 同じ待受ポート・DB で再起動。WAL リプレイ（本計測で `68.952 秒`）完了後、`/api/components` で `sigil-agora-post` が自動的に `healthy` へ復帰 |
| `image_sanitizer.py` | 添付登録（`POST /api/attachments`）のみ安全側 `503`、既存の閲覧・テキスト投稿は `200` | `image_sanitizer.py` を再起動すると直ちに添付登録が `201` へ復帰 |
| `agora-server` | `sigix` 経由の API は `502`、`/attachments/*` は fail-closed の `404`（`Cache-Control: no-store`） | `agora-server` を再起動すると DB と添付参照が復元し、API・タイムライン・`/attachments/*` とも `200` へ復帰（`CommitUnknown` で停止した場合も同様に再起動で WAL から確定状態へ復旧） |
| `sigix` | `aegis-waf` 経由で `502` | `sigix` を再起動すると直ちに `200` へ復帰 |
| `aegis-waf` | `shield-tls` 経由で固定の `502 Bad Gateway` | `aegis-waf` を再起動すると直ちに `200` へ復帰 |

### 判明した制約

1. **`shield-tls` のハンドシェイク直列化と接続ごとの TLS 費用**: `shield-tls` は既定 `--max-crypto-tasks=1` で ECDSA P-256 署名と鍵交換を直列実行し、`aegis-waf` は 1 接続 1 要求で接続を閉じるため、全要求で TLS 1.3 ハンドシェイク（約 0.35〜0.45 秒 CPU）が発生する。並行接続が多い環境では `--handshake-timeout` を広めに取る必要がある（本試験は 60 秒）。
2. **`shield-tls` 経由での 1 MiB 超過時の早期切断**: `aegis-waf` が 1,048,577 バイトの要求を本文受信途中で `413` 拒否して閉じる際、`shield-tls` の単一ループ直列中継の制約（`sigil-shield-tls` README 既知の制約）により、クライアントへ HTTP `413` が届く前に TLS 接続が閉じることがある（登録は確実に拒否され、ファイルは作られない）。
3. **`argus-observe` 再起動時の WAL リプレイ時間**: チェックポイント前の WAL が蓄積した状態で `argus-observe` を再起動すると、`open_hub` の WAL リプレイと保持容量走査に数十秒（本計測で 68.95 秒）を要する。運用時は `sigil-db` の `checkpoint_database` を定期的に実行し、再起動時間を抑える必要がある。
4. **頻度制限の窓の保持**: Buzz の主体別頻度制限の窓はプロセス内メモリに保持しており、`agora-server` の再起動で空になる（段 2〜4 の仕様どおり）。
5. **ホームタイムラインの取得コスト**: フォロー 2,000 件・窓内 2,000 投稿の条件で `aegis-waf → sigix → Buzz` の p50 は約 896 ms だった。窓内投稿が数万件規模へ増える場合は、ADR 0082 決定 3 の方針どおり別 ADR で索引または fan-out on write への切り替えを検討する。

### 再現コマンド

```bash
SIGIL=/path/to/sigil ./tests/stage7.sh
```

固定した全 10 依存リポジトリの完全コミット SHA を検証（環境変数または兄弟ディレクトリが一致すれば流用、無ければ GitHub から固定取得）し、`fmt --check`・`check`・単体確認（評価器・ネイティブ）・全部品ネイティブビルド・段 7 通し試験（`tests/stage7.py`）・段 1〜6 回帰試験（`tests/stage6.sh`）を実行する。段 7 のみ単独で再実行する場合は `AGORA_STAGE7_SKIP_REGRESSION=1` を付けられる。

