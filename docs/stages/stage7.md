> この文書は、README の短い入口化（2026-12-26）に伴い、旧 README の「段 7 通しの配備（ADR 0082 決定 10）」節を内容を変えずに移したものです。見出しの階層だけを調整しています。入口は [README](../../README.md)、文書の索引は [docs/README.md](../README.md) を参照してください。

# 段 7 通しの配備（ADR 0082 決定 10）

ADR 0082 決定 9・10 に基づき、全 API を束ねる常駐 HTTP サーバー（`agora_http.sigil`・`agora_server.sigil`）と非同期の Argus 観測送出（`agora_observe.sigil`）を実装し、`atlas-dns → shield-tls → aegis-waf → sigix → sigil-agora-post` および `argus-observe` を固定版の契約で実接続して通し確認した。

## 固定した依存の版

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

## HTTP 入口と観測（`agora_http.sigil`・`agora_observe.sigil`・`agora_server.sigil`）

- **API 入口**: 投稿・返信（`POST /api/posts`、`GET`/`DELETE /api/posts/{id}`、`GET /api/posts/{id}/replies`、`POST /api/posts/{id}/hide`）、フォロー（`PUT`/`DELETE /api/users/{sub}/follow`、`GET /api/users/{sub}/following`・`followers`）、ブロック（`PUT`/`DELETE /api/users/{sub}/block`、`GET /api/blocks`）、タイムライン（`GET /api/timeline/home`、`GET /api/users/{sub}/posts`）、反応（`PUT`/`DELETE /api/posts/{id}/like`）、通知（`GET /api/notifications`、`POST /api/notifications/read`）、添付画像（`POST /api/attachments`）、死活応答（`GET /api/health`・内部 `GET /healthz`）、sigix 向け内部認可（`POST /static-auth`）。
- **CSRF・権限**: `AGORA_ORIGIN` を指定すると、すべての更新系（`POST`/`PUT`/`DELETE`、内部 `/static-auth` を除く）で `Origin` の完全一致を強制する（不一致は 403）。JSON 更新系は `Content-Type: application/json` を必須とする（415）。`sigix` の公開経路には `/attachments/` と `/api/` だけを載せ、`POST /static-auth` は外部から到達できない（404）。頻度制限超過時は `Retry-After` ヘッダー付きの 429 を返す。
- **Argus 観測（`component: "sigil-agora-post"`）**: 有界キューから背景タスクで `POST /ingest` へ NDJSON バッチを送出する。
  - 稼働状態: `heartbeat_ping`（Gauge `1.0`）を 2 秒間隔で送出し、Argus の `/api/components` で `healthy` を維持する。
  - 主要指標: `agora_requests_total`（`route`, `status`）、`agora_request_duration_seconds`（5 境界ヒストグラム）、`agora_errors_total`（`route`, `status`）、`agora_rate_limited_total`（`action`）、`agora_telemetry_dropped_total`。
  - 個人情報非出力（ADR 0082「脅威と対策」）: ログとメトリクスには有限な経路・状態・理由分類と投稿 ID・主体 ID の先頭 8 桁 hex（`sub_short`）だけを出し、本文・ハンドル・表示名・メールアドレス・EXIF/位置情報・セッショントークンは一切出さない。通し試験で Argus の実データと全プロセスログに対する非含有を自動検証している。

## 配備手順（起動順序と設定）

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

## 実測結果

測定環境: Antigravity Remote Agents（Linux 6.18.65 x86_64、Intel Xeon 2.30 GHz 2 vCPU、Sigil `7117089b86c2` ネイティブバイナリ、Python 3.12 / Pillow 13.0.0、2026-12-07 JST 計測）。

### 1. 入口の本文上限（通し経路での再確認）

| 区間 | 1,048,576 バイト（1 MiB） | 1,048,577 バイト（1 MiB + 1） |
| --- | --- | --- |
| `atlas-dns → shield-tls → aegis-waf → sigix → Buzz` | `201`（登録・公開・EXIF 除去後配信 `200`） | 入口で拒否（TLS 早期切断、ファイル未登録） |
| `aegis-waf → sigix → Buzz`（PROXY v2 直結） | `201` | `413`（上流転送なし、ファイル未登録） |

### 2. 主体別の頻度制限（実経路通し）

- 条件: 投稿の既定上限 `30 件 / 3,600 秒`、`atlas-dns → shield-tls → aegis-waf → sigix → Buzz` の全区間経由。
- 結果: 利用者 `carol` は 30 件目まで `201`、31 件目で **`429`**（`Retry-After: 3581`、連続 30 接続＋拒否 1 回の所要時間 `15.581 秒`）。直後に同一接続元 IP から別主体 `bob` が送信した投稿は **`201`** で受理され、Argus 側で `agora_rate_limited_total` と `rate_limited` ログを確認した。

### 3. 同時閲覧・投稿・フォロー時の資源予算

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

### 4. タイムラインの応答時間

- 条件: フォロー数 **2,000 件**（上限値）、直近 7 日窓内 **2,000 投稿**、7 日窓外 **2,000 投稿**、主体別タイムライン対象主体（主体 2）の投稿数 **101 件**（窓内 100・窓外 1）、取得件数 `limit=20`（カーソル 2 ページ目の重複なし・`Cache-Control: private, no-store` も確認）。

| 対象・経路 | 標本数 | min | p50 | p95 | max |
| --- | ---: | ---: | ---: | ---: | ---: |
| ホーム（`GET /api/timeline/home?limit=20`・全区間 TLS） | 5 | 1,220.36 ms | 1,225.91 ms | 1,263.41 ms | 1,263.41 ms |
| ホーム（`GET /api/timeline/home?limit=20`・WAF→sigix→Buzz） | 10 | 860.44 ms | 895.92 ms | 938.99 ms | 938.99 ms |
| 主体別（`GET /api/users/{sub}/posts?limit=20`・全区間 TLS） | 5 | 443.55 ms | 452.05 ms | 470.37 ms | 470.37 ms |
| 主体別（`GET /api/users/{sub}/posts?limit=20`・WAF→sigix→Buzz） | 10 | 52.10 ms | 53.53 ms | 56.54 ms | 56.54 ms |

## 障害時の振る舞いと復旧手順

全依存部品の停止・再起動を通し経路上で検証した。

| 停止した部品 | 停止中の振る舞い | 復旧手順と確認結果 |
| --- | --- | --- |
| `argus-observe` | Buzz の通常 API は影響なく `200` を継続（欠落は `agora_telemetry_dropped_total` に計上） | 同じ待受ポート・DB で再起動。WAL リプレイ（本計測で `68.952 秒`）完了後、`/api/components` で `sigil-agora-post` が自動的に `healthy` へ復帰 |
| `image_sanitizer.py` | 添付登録（`POST /api/attachments`）のみ安全側 `503`、既存の閲覧・テキスト投稿は `200` | `image_sanitizer.py` を再起動すると直ちに添付登録が `201` へ復帰 |
| `agora-server` | `sigix` 経由の API は `502`、`/attachments/*` は fail-closed の `404`（`Cache-Control: no-store`） | `agora-server` を再起動すると DB と添付参照が復元し、API・タイムライン・`/attachments/*` とも `200` へ復帰（`CommitUnknown` で停止した場合も同様に再起動で WAL から確定状態へ復旧） |
| `sigix` | `aegis-waf` 経由で `502` | `sigix` を再起動すると直ちに `200` へ復帰 |
| `aegis-waf` | `shield-tls` 経由で固定の `502 Bad Gateway` | `aegis-waf` を再起動すると直ちに `200` へ復帰 |

## 判明した制約

1. **`shield-tls` のハンドシェイク直列化と接続ごとの TLS 費用**: `shield-tls` は既定 `--max-crypto-tasks=1` で ECDSA P-256 署名と鍵交換を直列実行し、`aegis-waf` は 1 接続 1 要求で接続を閉じるため、全要求で TLS 1.3 ハンドシェイク（約 0.35〜0.45 秒 CPU）が発生する。並行接続が多い環境では `--handshake-timeout` を広めに取る必要がある（本試験は 60 秒）。
2. **`shield-tls` 経由での 1 MiB 超過時の早期切断**: `aegis-waf` が 1,048,577 バイトの要求を本文受信途中で `413` 拒否して閉じる際、`shield-tls` の単一ループ直列中継の制約（`sigil-shield-tls` README 既知の制約）により、クライアントへ HTTP `413` が届く前に TLS 接続が閉じることがある（登録は確実に拒否され、ファイルは作られない）。
3. **`argus-observe` 再起動時の WAL リプレイ時間**: チェックポイント前の WAL が蓄積した状態で `argus-observe` を再起動すると、`open_hub` の WAL リプレイと保持容量走査に数十秒（本計測で 68.95 秒）を要する。運用時は `sigil-db` の `checkpoint_database` を定期的に実行し、再起動時間を抑える必要がある。
4. **頻度制限の窓の保持**: Buzz の主体別頻度制限の窓はプロセス内メモリに保持しており、`agora-server` の再起動で空になる（段 2〜4 の仕様どおり）。
5. **ホームタイムラインの取得コスト**: フォロー 2,000 件・窓内 2,000 投稿の条件で `aegis-waf → sigix → Buzz` の p50 は約 896 ms だった。窓内投稿が数万件規模へ増える場合は、ADR 0082 決定 3 の方針どおり別 ADR で索引または fan-out on write への切り替えを検討する。

## 再現コマンド

```bash
SIGIL=/path/to/sigil ./tests/stage7.sh
```

固定した全 10 依存リポジトリの完全コミット SHA を検証（環境変数または兄弟ディレクトリが一致すれば流用、無ければ GitHub から固定取得）し、`fmt --check`・`check`・単体確認（評価器・ネイティブ）・全部品ネイティブビルド・段 7 通し試験（`tests/stage7.py`）・段 1〜6 回帰試験（`tests/stage6.sh`）を実行する。段 7 のみ単独で再実行する場合は `AGORA_STAGE7_SKIP_REGRESSION=1` を付けられる。
