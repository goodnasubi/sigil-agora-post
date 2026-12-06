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

sigil=$(realpath -- "$(command -v "${SIGIL:-sigil}")")
sigil_db_sha=9483e36f08c35bfc62b3beeb008a531887506037
stash_sha=860185225ca88beea5a1d45e6ebde94cc4c4162d
rune_auth_sha=1aa36a7b571dd6ef1c211edb9514d6398c7d593d
herald_sha=c02dd0db5c52d3f5fe455d975c9c11d824b4de42
raven_sha=c78e06f7e2a5494f1dd6d13f6849bd7cd3021339
sigix_sha=1abdf6ea1724578acf195938321fd711697ea1f6
stage=${1:-stage2}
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
cp "$repo_root/contract.sigil" "$repo_root/agora_service.sigil" "$repo_root/agora_auth.sigil" "$root/"
cp "$repo_root"/tests/stage2.sigil "$root/tests/"
if [[ $stage == stage3 || $stage == stage4 || $stage == stage5 || $stage == stage6 ]]; then
  cp "$repo_root"/tests/stage3.sigil "$root/tests/"
fi
if [[ $stage == stage4 || $stage == stage5 || $stage == stage6 ]]; then
  cp "$repo_root"/tests/stage4.sigil "$root/tests/"
fi
if [[ $stage == stage5 || $stage == stage6 ]]; then
  herald_root=$(pinned HERALD_QUEUE_ROOT https://github.com/goodnasubi/sigil-herald-queue.git "$herald_sha" sigil-herald-queue)
  raven_root=$(pinned RAVEN_MAIL_ROOT https://github.com/goodnasubi/sigil-raven-mail.git "$raven_sha" sigil-raven-mail)
  for module in herald_queue herald_persistence; do
    cp "$herald_root/$module.sigil" "$root/"
  done
  for module in raven_limits raven_rfc5322 raven_message raven_envelope raven_records; do
    cp "$raven_root/sigil/$module.sigil" "$root/"
  done
  cp "$repo_root/agora_mail.sigil" "$root/"
  cp "$repo_root"/tests/stage5.sigil "$root/tests/"
fi

if [[ $stage == stage6 ]]; then
  sigix_root=$(pinned SIGIX_SOURCE_ROOT https://github.com/goodnasubi/sigix.git "$sigix_sha" sigix)
  cp -R "$sigix_root/sigix" "$root/"
  cp "$repo_root/agora_attachments_http.sigil" "$root/"
  cp "$repo_root/tests/stage6.sigil" "$root/tests/"
fi

run_stage() {
  local stage=$1 entry="$root/tests/$1.sigil"
  if [[ $stage == stage5 ]]; then
    "$sigil" fmt --check "$repo_root/contract.sigil" "$repo_root/agora_service.sigil" "$repo_root/agora_auth.sigil" "$repo_root/agora_mail.sigil" "$repo_root/tests/$stage.sigil"
  else
    "$sigil" fmt --check "$repo_root/contract.sigil" "$repo_root/agora_service.sigil" "$repo_root/agora_auth.sigil" "$repo_root/tests/$stage.sigil"
  fi
  "$sigil" check --root "$root" "$entry"
  "$sigil" build --root "$root" "$entry" main -o "$scratch/$stage"
  if [[ $stage == stage3 ]]; then
    "$sigil" build --root "$root" "$entry" seed_load -o "$scratch/seed_load"
    (cd "$scratch" && "$scratch/seed_load" > seed.out && diff -u <(printf 'load fixture ok\n0\n') seed.out)
    (cd "$scratch" && "$sigil" run --root "$root" "$entry" main > evaluator.out)
    mkdir "$scratch/native"
    mv "$scratch/stage3-load" "$scratch/native/"
    (cd "$scratch/native" && "$scratch/$stage" > "$scratch/native.out")
    for mode in evaluator native; do
      local report="$scratch/$mode.out"
      local label
      for label in "60 follows and 429 ns" "home first page ns"; do
        if [[ $(sed -n '1p' "$report") != "$label" ]] || ! sed -n '2p' "$report" | grep -Eq '^[1-9][0-9]*$'; then
          cat "$report" >&2
          return 1
        fi
        printf '%s (%s) %s\n' "$label" "$mode" "$(sed -n '2p' "$report")"
        sed -i '1,2d' "$report"
      done
    done
  elif [[ $stage == stage4 ]]; then
    # 試験は相対パスのデータベースを作るため、評価器とネイティブで別々の空のディレクトリで実行する。
    mkdir "$scratch/eval4" "$scratch/native4"
    (cd "$scratch/eval4" && "$sigil" run --root "$root" "$entry" main > "$scratch/evaluator.out")
    (cd "$scratch/native4" && "$scratch/$stage" > "$scratch/native.out")
  elif [[ $stage == stage5 ]]; then
    mkdir "$scratch/eval5" "$scratch/native5"
    (cd "$scratch/eval5" && "$sigil" run --root "$root" "$entry" main > "$scratch/evaluator.out")
    (cd "$scratch/native5" && "$scratch/$stage" > "$scratch/native.out")
    for mode in evaluator native; do
      local report="$scratch/$mode.out"
      local label="mail summarize dispatch ns"
      if [[ $(sed -n '1p' "$report") != "$label" ]] || ! sed -n '2p' "$report" | grep -Eq '^[1-9][0-9]*$'; then
        cat "$report" >&2
        return 1
      fi
      printf '%s (%s) %s\n' "$label" "$mode" "$(sed -n '2p' "$report")"
      sed -i '1,2d' "$report"
    done
  else
    "$sigil" run --root "$root" "$entry" main > "$scratch/evaluator.out"
    "$scratch/$stage" > "$scratch/native.out"
  fi
  printf '%s ok\n0\n' "$stage" > "$scratch/expected.out"
  diff -u "$scratch/expected.out" "$scratch/evaluator.out"
  diff -u "$scratch/expected.out" "$scratch/native.out"
  printf '%s ok (evaluator and native)\n' "$stage"
}

if [[ $stage == stage6 ]]; then
  "$sigil" fmt --check "$repo_root/agora_attachments_http.sigil" "$repo_root/tests/stage6.sigil"
  "$sigil" check --root "$root" "$root/tests/stage6.sigil"
  bin="$scratch/stage6-bin"
  mkdir "$bin"
  for entry in main prepare force_remove; do
    "$sigil" build --root "$root" "$root/tests/stage6.sigil" "$entry" -o "$bin/$entry"
  done
  "$sigil" build --root "$sigix_root" "$sigix_root/main.sigil" main -o "$bin/sigix"
  python=${PYTHON:-python3}
  for mode in evaluator native; do
    "$python" "$repo_root/tests/stage6.py" "$mode" "$sigil" "$root" "$sigix_root" "$bin"
  done
fi

if [[ $stage == stage5 || $stage == stage6 ]]; then
  run_stage stage5
fi
if [[ $stage == stage4 || $stage == stage5 || $stage == stage6 ]]; then
  run_stage stage4
fi
if [[ $stage == stage3 || $stage == stage4 || $stage == stage5 || $stage == stage6 ]]; then
  run_stage stage3
fi
run_stage stage2
SIGIL="$sigil" "$repo_root/tests/stage1.sh"
