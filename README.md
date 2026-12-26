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

各段の対応範囲・未対応・実測・制約の詳細は、内容を変えずに [docs/stages/](docs/stages/) へ移した。必要な段の文書だけを読めばよい（索引は [docs/README.md](docs/README.md)）。

| 段 | 内容 | 詳細 |
| --- | --- | --- |
| 第1段 | 契約と状態機械（`contract.sigil`） | [docs/stages/stage1.md](docs/stages/stage1.md) |
| 第2段 | 投稿とプロフィール | [docs/stages/stage2.md](docs/stages/stage2.md) |
| 第3段 | フォロー・ブロック・タイムライン | [docs/stages/stage3.md](docs/stages/stage3.md) |
| 第4段 | 反応と返信 | [docs/stages/stage4.md](docs/stages/stage4.md) |
| 第5段 | 通知（画面・メール要約） | [docs/stages/stage5.md](docs/stages/stage5.md) |
| 段 6 | 添付画像 | [docs/stages/stage6.md](docs/stages/stage6.md) |
| 段 7 | 通しの配備（HTTP 入口・観測・実測・復旧） | [docs/stages/stage7.md](docs/stages/stage7.md) |

## 安全・制約の要点

詳細と根拠は各段の文書が正本。入口では要点だけを示す。

- 初期範囲外: DM・検索・トレンド・収益化（後段で扱う）。
- 本文は NFC 正規化後 500 文字（Unicode コードポイント数）まで。投稿の編集は無い。削除は墓標化し、本文・添付・反応参照を消して親子関係だけを残す（[第1段](docs/stages/stage1.md)）。
- ブロック中は、どちらの向きでもフォロー・返信・反応を一様に拒否し、タイムライン・返信・通知からも除く（[第1段](docs/stages/stage1.md)・[第3段](docs/stages/stage3.md)）。
- 主体別の頻度制限がある（投稿 30 回 / 時など、段ごとに初期値を記録）。頻度制限の窓はプロセス内の状態で、再起動で空になる（[第2段](docs/stages/stage2.md)〜[第4段](docs/stages/stage4.md)、[段 7 の制約](docs/stages/stage7.md#判明した制約)）。
- 添付画像は JPEG・PNG・WebP、1 枚 1,048,576 バイト（1 MiB）まで。登録時に再符号化し、EXIF・GPS 等の元画像のメタデータは引き継がない。未参照の添付は 24 時間で参照できなくなる（[段 6](docs/stages/stage6.md)）。
- 内部通信はループバック（`127.0.0.1`）に閉じる。`POST /static-auth` は外部から到達できない経路に置く。更新系は `AGORA_ORIGIN` 指定時に `Origin` の完全一致を強制する（[段 7](docs/stages/stage7.md)）。
- ログとメトリクスには本文・ハンドル・表示名・メールアドレス・EXIF/位置情報・セッショントークンを出さない（[段 7](docs/stages/stage7.md)）。

## 使い方の最小手順

前提は Linux、Sigil（[goodnasubi/sigil](https://github.com/goodnasubi/sigil) から用意する）と C コンパイラ。段 6 以降の添付画像には Python 3.12・Pillow 13.0.0 で検証した `image_sanitizer.py` も使う。

常駐 HTTP サーバーを含む通しの配備（起動順序・設定・依存の固定版）は [段 7 の配備手順](docs/stages/stage7.md#配備手順起動順序と設定) が正本。入口側の経路は `atlas-dns → shield-tls → aegis-waf → sigix → sigil-agora-post` で、観測は `argus-observe` へ送る。段 6 の添付画像だけの接続（sigix の静的経路設定を含む）は [段 6](docs/stages/stage6.md) を参照する。

## 試験の回し方

`SIGIL` に Sigil バイナリのパスを渡して段ごとの試験を実行する。評価器とネイティブ実行の双方が期待出力と完全一致すると成功する（段により依存リポジトリの固定版取得を含む。取得済み作業ツリーの渡し方は各段の文書に記録）。

```sh
SIGIL=/path/to/sigil ./tests/stage1.sh
SIGIL=/path/to/sigil ./tests/stage2.sh
SIGIL=/path/to/sigil ./tests/stage3.sh
SIGIL=/path/to/sigil ./tests/stage4.sh
SIGIL=/path/to/sigil ./tests/stage5.sh
SIGIL=/path/to/sigil ./tests/stage6.sh
SIGIL=/path/to/sigil ./tests/stage7.sh
```

後段の試験は前段の回帰試験も走らせる（例: 段 7 は段 1〜6 の回帰を含む。段 7 のみ単独で再実行する場合は `AGORA_STAGE7_SKIP_REGRESSION=1`）。CI（`.github/workflows/ci.yml`）は第1段の契約試験を回し、確認に使う Sigil の固定版は `goodnasubi/sigil@94373979983a5b90f01035cfcafe40c1b6988ffb`（[第1段](docs/stages/stage1.md) の記載と同じ。変えるときは両方を合わせる）。

## 文書への案内

- [docs/README.md](docs/README.md): 文書の索引。読みたい話題から段の文書へ進む。
- [docs/stages/stage1.md](docs/stages/stage1.md)〜[docs/stages/stage7.md](docs/stages/stage7.md): 段ごとの対応範囲・未対応・実測・制約・再現コマンド。
- [docs/defect-discovery.md](docs/defect-discovery.md): 不具合発見スキル（写し。正本は sigil 側）。
- [llms.txt](llms.txt): AI エージェント向けの英語の入口。関係する段の文書だけを読むよう案内している。
- [ADR 0082](https://github.com/goodnasubi/sigil/blob/94373979983a5b90f01035cfcafe40c1b6988ffb/docs/decisions/0082-agora-post.md): 本部品の決定記録（sigil 側）。
