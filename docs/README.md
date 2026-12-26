# 文書の索引（sigil-agora-post）

入口は [README](../README.md)（何か・位置づけ・状態の要約・安全と制約の要点・使い方の最小手順・試験の回し方）。この索引は、話題から詳細文書へ進むための案内である。全文を順に読む必要はなく、関係する段の文書だけを読めばよい。

段ごとの文書は、2026-12-26 の README 短い入口化に伴い、旧 README の段別節を内容を変えずに移したもの（見出しの階層だけを調整）。対応範囲・未対応・実測・制約・再現コマンドの記録は各段の文書が正本である。

## 話題から引く

| 知りたいこと | 読む文書 |
| --- | --- |
| 投稿の本文上限・状態遷移・墓標・冪等・ブロックの効果・通知の重複抑制・ページ境界 | [stages/stage1.md](stages/stage1.md) |
| 保存（sigil-db）と認証（sigil-rune-auth）の接続、プロフィール、投稿の頻度制限 | [stages/stage2.md](stages/stage2.md) |
| フォロー・ブロック・ホーム／主体別タイムライン、取得コストと実測 | [stages/stage3.md](stages/stage3.md)（取得コストの申し送り記録は [stages/stage4.md](stages/stage4.md) の末尾） |
| いいね反応と件数照合、返信の平坦化、非表示、運用者の強制削除 | [stages/stage4.md](stages/stage4.md) |
| 画面の通知、メール要約の時間の窓、外部配送（herald-queue / raven-mail） | [stages/stage5.md](stages/stage5.md) |
| 添付画像の登録・公開・回収、画像の再符号化とメタデータ除去、本文上限の検証 | [stages/stage6.md](stages/stage6.md) |
| 通しの配備（起動順序・設定・依存の固定版）、HTTP 入口と観測、実測、障害時の復旧、判明した制約 | [stages/stage7.md](stages/stage7.md) |
| 不具合の探し方（レビューの読み方） | [defect-discovery.md](defect-discovery.md)（写し。正本は sigil 側） |
| AI エージェント向けの英語の入口 | [../llms.txt](../llms.txt) |
| 本部品の決定記録 | [ADR 0082](https://github.com/goodnasubi/sigil/blob/94373979983a5b90f01035cfcafe40c1b6988ffb/docs/decisions/0082-agora-post.md)（sigil 側） |

## 段の一覧

- [第1段の契約試験](stages/stage1.md): 契約と状態機械（`contract.sigil`）。
- [第2段の投稿とプロフィール](stages/stage2.md): 保存と認証を実部品へ接続。
- [第3段のフォロー・ブロック・タイムライン](stages/stage3.md): ソーシャルグラフと一覧。
- [第4段の反応と返信](stages/stage4.md): いいね・返信・非表示。
- [第5段の通知](stages/stage5.md): 画面の通知とメール要約の配送。
- [段 6 添付画像](stages/stage6.md): 登録・公開・回収と本文上限。
- [段 7 通しの配備](stages/stage7.md): 全 API の常駐 HTTP サーバー、観測、通し実測と復旧手順。
