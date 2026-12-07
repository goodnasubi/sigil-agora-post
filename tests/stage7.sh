#!/usr/bin/env bash
# 実装段 7: 通しの配備（ADR 0082 決定 10）の再現可能な検証スクリプト。
# atlas-dns → shield-tls → aegis-waf → sigix → sigil-agora-post と argus-observe を
# 固定した版の契約で実接続し、観測・個人情報非出力・実測・障害復旧と段 1〜6 の回帰を確認する。
#
#   SIGIL=/path/to/sigil ./tests/stage7.sh
#
# 取得済みの作業ツリーは環境変数（または兄弟ディレクトリ）から自動検出して固定 SHA を検証する:
#   SIGIL_DB_CORE, SIGIL_STASH_KV, RUNE_AUTH_ROOT, HERALD_QUEUE_ROOT, RAVEN_MAIL_ROOT,
#   SIGIX_SOURCE_ROOT, ATLAS_DNS_ROOT, SHIELD_TLS_ROOT, AEGIS_WAF_ROOT, ARGUS_OBSERVE_ROOT
set -euo pipefail

sigil=$(realpath -- "$(command -v "${SIGIL:-sigil}")")
python=${PYTHON:-python3}

sigil_db_sha=9483e36f08c35bfc62b3beeb008a531887506037
stash_sha=860185225ca88beea5a1d45e6ebde94cc4c4162d
rune_auth_sha=1aa36a7b571dd6ef1c211edb9514d6398c7d593d
herald_sha=c02dd0db5c52d3f5fe455d975c9c11d824b4de42
raven_sha=c78e06f7e2a5494f1dd6d13f6849bd7cd3021339
sigix_sha=1abdf6ea1724578acf195938321fd711697ea1f6
atlas_sha=38d9459f75c2ce46607a7958decd9a805fb5e641
shield_sha=7eb2bf9b74f7c23b586f131fa473b88fda6932f3
aegis_sha=e801bdca74ed8ff980dbd78fc3bead87e8677051
argus_sha=113aeed4932d841d752d752e77dc767ed6b4c886

repo_root=$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
parent_dir=$(CDPATH='' cd -- "$repo_root/.." && pwd)

# ループバック UDP の事前確認（atlas-dns の実接続に必須）
if [[ "${AGORA_STAGE7_SKIP_UDP_PREFLIGHT:-0}" != 1 ]]; then
  if ! "$python" - <<'PY'
import socket, sys
try:
    r = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    r.bind(("127.0.0.1", 0))
    r.settimeout(2)
    w = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    w.sendto(b"ping", ("127.0.0.1", r.getsockname()[1]))
    if r.recvfrom(16)[0] != b"ping":
        raise OSError("unexpected payload")
except OSError as e:
    print(f"stage7: ループバック UDP 送信不可: {e!r}", file=sys.stderr)
    sys.exit(1)
PY
  then
    echo "stage7: この環境では UDP ループバック送信が許可されていないため atlas-dns 実接続を完走できない。" >&2
    exit 3
  fi
fi

scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
trap 'exit 1' HUP INT TERM

fetch_pinned() {
  local url=$1 sha=$2 dir=$3
  git init -q "$dir"
  git -C "$dir" fetch --no-tags --depth=1 "$url" "$sha"
  git -C "$dir" checkout -q --detach FETCH_HEAD
  test "$(git -C "$dir" rev-parse HEAD)" = "$sha"
  test -z "$(git -C "$dir" status --porcelain --untracked-files=all)"
}

pinned() {
  local var=$1 url=$2 sha=$3 name=$4
  local dir=${!var:-}
  if [[ -z $dir && -d "$parent_dir/$name/.git" ]]; then
    if [[ "$(git -C "$parent_dir/$name" rev-parse HEAD 2>/dev/null || true)" == "$sha" ]] \
       && [[ -z "$(git -C "$parent_dir/$name" status --porcelain --untracked-files=all 2>/dev/null || true)" ]]; then
      dir="$parent_dir/$name"
    fi
  fi
  if [[ -z $dir ]]; then
    dir="$scratch/$name"
    fetch_pinned "$url" "$sha" "$dir"
  fi
  test "$(git -C "$dir" rev-parse HEAD)" = "$sha"
  test -z "$(git -C "$dir" status --porcelain --untracked-files=all)"
  printf '%s\n' "$dir"
}

db_root=$(pinned SIGIL_DB_CORE https://github.com/goodnasubi/sigil-db.git "$sigil_db_sha" sigil-db)
stash_root=$(pinned SIGIL_STASH_KV https://github.com/goodnasubi/sigil-stash-kv.git "$stash_sha" sigil-stash-kv)
rune_root=$(pinned RUNE_AUTH_ROOT https://github.com/goodnasubi/sigil-rune-auth.git "$rune_auth_sha" sigil-rune-auth)
herald_root=$(pinned HERALD_QUEUE_ROOT https://github.com/goodnasubi/sigil-herald-queue.git "$herald_sha" sigil-herald-queue)
raven_root=$(pinned RAVEN_MAIL_ROOT https://github.com/goodnasubi/sigil-raven-mail.git "$raven_sha" sigil-raven-mail)
sigix_root=$(pinned SIGIX_SOURCE_ROOT https://github.com/goodnasubi/sigix.git "$sigix_sha" sigix)
atlas_root=$(pinned ATLAS_DNS_ROOT https://github.com/goodnasubi/sigil-atlas-dns.git "$atlas_sha" sigil-atlas-dns)
shield_root=$(pinned SHIELD_TLS_ROOT https://github.com/goodnasubi/sigil-shield-tls.git "$shield_sha" sigil-shield-tls)
aegis_root=$(pinned AEGIS_WAF_ROOT https://github.com/goodnasubi/sigil-aegis-waf.git "$aegis_sha" sigil-aegis-waf)
argus_root=$(pinned ARGUS_OBSERVE_ROOT https://github.com/goodnasubi/sigil-argus-observe.git "$argus_sha" sigil-argus-observe)

# 1. フォーマット検査（全 Sigil ファイル）
"$sigil" fmt --check \
  "$repo_root/contract.sigil" \
  "$repo_root/agora_service.sigil" \
  "$repo_root/agora_auth.sigil" \
  "$repo_root/agora_mail.sigil" \
  "$repo_root/agora_attachments_http.sigil" \
  "$repo_root/agora_observe.sigil" \
  "$repo_root/agora_http.sigil" \
  "$repo_root/agora_server.sigil" \
  "$repo_root/tests/stage7.sigil" \
  "$repo_root/tests/stage7_argus.sigil"

# 2. Buzz（段 7）の作業ルートを組み立てて型検査・単体確認・ネイティブビルド
buzz_root="$scratch/buzz-root"
mkdir -p "$buzz_root/stash" "$buzz_root/tests"
cp -R "$db_root/db" "$buzz_root/db"
cp "$stash_root"/stash/*.sigil "$buzz_root/stash/"
for module in rune_auth rune_users rune_sessions rune_sessions_persistent; do
  cp "$rune_root/sigil/$module.sigil" "$buzz_root/"
done
cp -R "$sigix_root/sigix" "$buzz_root/"
cp "$argus_root/argus_observe.sigil" "$buzz_root/"
cp \
  "$repo_root/contract.sigil" \
  "$repo_root/agora_service.sigil" \
  "$repo_root/agora_auth.sigil" \
  "$repo_root/agora_observe.sigil" \
  "$repo_root/agora_http.sigil" \
  "$repo_root/agora_server.sigil" \
  "$buzz_root/"
cp "$repo_root/tests/stage7.sigil" "$buzz_root/tests/"

"$sigil" check --root "$buzz_root" "$buzz_root/agora_server.sigil"
"$sigil" check --root "$buzz_root" "$buzz_root/tests/stage7.sigil"

bin_dir="$scratch/bin"
deps_dir="$scratch/deps"
mkdir -p "$bin_dir" "$deps_dir"

"$sigil" build --root "$buzz_root" "$buzz_root/agora_server.sigil" main -o "$bin_dir/agora-server"
"$sigil" build --root "$buzz_root" "$buzz_root/tests/stage7.sigil" prepare -o "$bin_dir/prepare"
"$sigil" build --root "$buzz_root" "$buzz_root/tests/stage7.sigil" seed_timeline -o "$bin_dir/seed_timeline"
"$sigil" build --root "$buzz_root" "$buzz_root/tests/stage7.sigil" unit_check -o "$bin_dir/unit_check"

# 単体契約を評価器・ネイティブの双方で確認
mkdir -p "$scratch/unit-eval-wd" "$scratch/unit-native-wd"
(cd "$scratch/unit-eval-wd" && "$sigil" run --root "$buzz_root" "$buzz_root/tests/stage7.sigil" unit_check) > "$scratch/unit-eval.out"
(cd "$scratch/unit-native-wd" && "$bin_dir/unit_check") > "$scratch/unit-native.out"
printf 'stage7 unit ok\n0\n' > "$scratch/unit-expected.out"
diff -u "$scratch/unit-expected.out" "$scratch/unit-eval.out"
diff -u "$scratch/unit-expected.out" "$scratch/unit-native.out"

# 3. 固定した各依存部品を実バイナリとしてビルド
# atlas-dns
atlas_build="$scratch/build-atlas"
mkdir -p "$atlas_build"
cp -R "$atlas_root/sigil"/* "$atlas_build/"
cp "$argus_root/argus_observe.sigil" "$atlas_build/"
cp -R "$db_root/db" "$atlas_build/db"
cp -R "$sigix_root/sigix" "$atlas_build/sigix"
"$sigil" build --root "$atlas_build" "$atlas_build/dns/atlas.sigil" main -o "$deps_dir/atlas-dns"

# shield-tls（段 8 の常駐中継 CLI）
"$sigil" build --root "$shield_root/sigil" "$shield_root/sigil/shield_relay_server.sigil" main -o "$deps_dir/shield-tls"

# aegis-waf
aegis_build="$scratch/build-aegis"
mkdir -p "$aegis_build"
cp "$aegis_root/sigil"/*.sigil "$aegis_build/"
cp "$shield_root/sigil/shield_proxy_v2.sigil" "$aegis_build/"
cp "$argus_root/argus_observe.sigil" "$aegis_build/"
"$sigil" build --root "$aegis_build" "$aegis_build/aegis_gateway.sigil" main -o "$deps_dir/aegis-waf"

# sigix
"$sigil" build --root "$sigix_root" "$sigix_root/main.sigil" main -o "$deps_dir/sigix"

# argus-observe（指定ポートでの再起動復旧試験対応）
argus_build="$scratch/build-argus"
mkdir -p "$argus_build"
cp "$argus_root"/*.sigil "$argus_build/"
cp -R "$db_root/db" "$argus_build/db"
cp "$repo_root/tests/stage7_argus.sigil" "$argus_build/"
"$sigil" check --root "$argus_build" "$argus_build/stage7_argus.sigil"
"$sigil" build --root "$argus_build" "$argus_build/stage7_argus.sigil" main -o "$deps_dir/argus-observe"

# 4. 段 7 の通し配備・観測・実測・障害復旧試験を実行
PYTHONDONTWRITEBYTECODE=1 "$python" "$repo_root/tests/stage7.py" \
  "$deps_dir" "$bin_dir/agora-server" "$bin_dir/prepare" "$bin_dir/seed_timeline"

# 5. 段 1〜6 の回帰試験
if [[ "${AGORA_STAGE7_SKIP_REGRESSION:-0}" != 1 ]]; then
  SIGIL="$sigil" \
  PYTHON="$python" \
  SIGIL_DB_CORE="$db_root" \
  SIGIL_STASH_KV="$stash_root" \
  RUNE_AUTH_ROOT="$rune_root" \
  HERALD_QUEUE_ROOT="$herald_root" \
  RAVEN_MAIL_ROOT="$raven_root" \
  SIGIX_SOURCE_ROOT="$sigix_root" \
    "$repo_root/tests/stage6.sh"
fi
