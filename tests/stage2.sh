#!/usr/bin/env bash
# 実装段 2（投稿とプロフィール）の試験。評価器とネイティブの出力が期待どおりに一致することを確かめる。
# 段 1 の契約試験も続けて走らせ、実部品に接続した後も段 1 の契約が保たれることを確かめる。
#
#   SIGIL=/path/to/sigil ./tests/stage2.sh
#
# 依存（固定したコミット）は取得して検証する。取得済みの作業ツリーは環境変数で渡せる。
#   SIGIL_DB_CORE   sigil-db（db/ を含む）   SIGIL_STASH_KV  sigil-stash-kv（stash/ を含む）
#   RUNE_AUTH_ROOT  sigil-rune-auth（sigil/ を含む）
set -euo pipefail

sigil=${SIGIL:-sigil}
sigil_db_sha=9483e36f08c35bfc62b3beeb008a531887506037
stash_sha=860185225ca88beea5a1d45e6ebde94cc4c4162d
rune_auth_sha=1aa36a7b571dd6ef1c211edb9514d6398c7d593d
repo_root=$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
trap 'exit 1' HUP INT TERM

fetch_pinned() {
  local url=$1 sha=$2 dir=$3
  git init -q "$dir"
  git -C "$dir" fetch --no-tags --depth=1 "$url" "$sha"
  git -C "$dir" checkout --detach FETCH_HEAD
  test "$(git -C "$dir" rev-parse HEAD)" = "$sha"
  test -z "$(git -C "$dir" status --porcelain --untracked-files=all)"
}

pinned() {
  # pinned VAR URL SHA NAME: 環境変数が空なら取得し、どちらでも固定したコミットかを確かめる
  local var=$1 url=$2 sha=$3 name=$4
  local dir=${!var:-}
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

# コンパイラは --root の下のモジュールしか読まず、外へ出るシンボリックリンクも拒む。
# このリポジトリのモジュールと固定した依存を、作業用の root へ並べる。
root="$scratch/root"
mkdir -p "$root/stash" "$root/tests"
cp -R "$db_root/db" "$root/db"
cp "$stash_root"/stash/*.sigil "$root/stash/"
for module in rune_auth rune_users rune_sessions rune_sessions_persistent; do
  cp "$rune_root/sigil/$module.sigil" "$root/"
done
cp "$repo_root"/*.sigil "$root/"
cp "$repo_root"/tests/stage2.sigil "$root/tests/"
entry="$root/tests/stage2.sigil"

"$sigil" fmt --check "$repo_root/contract.sigil" "$repo_root/agora_service.sigil" "$repo_root/agora_auth.sigil" "$repo_root/tests/stage2.sigil"
"$sigil" check --root "$root" "$entry"
"$sigil" run --root "$root" "$entry" main > "$scratch/evaluator.out"
"$sigil" build --root "$root" "$entry" main -o "$scratch/stage2"
"$scratch/stage2" > "$scratch/native.out"

printf 'stage2 ok\n0\n' > "$scratch/expected.out"
diff -u "$scratch/expected.out" "$scratch/evaluator.out"
diff -u "$scratch/expected.out" "$scratch/native.out"
printf 'stage2 ok (evaluator and native)\n'

# 段 1 の契約が、段 2 の追加（公開コンストラクタ）の後も保たれている。
SIGIL="$sigil" "$repo_root/tests/stage1.sh"
