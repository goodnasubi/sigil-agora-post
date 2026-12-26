> この文書は、README の短い入口化（2026-12-26）に伴い、旧 README の「段 6 添付画像（ADR 0082 決定 10）」節を内容を変えずに移したものです。見出しの階層だけを調整しています。入口は [README](../../README.md)、文書の索引は [docs/README.md](../README.md) を参照してください。

# 段 6 添付画像（ADR 0082 決定 10）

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

## 本文上限と検証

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
