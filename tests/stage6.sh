#!/usr/bin/env bash
# 段 6 の添付画像と段 1〜5 の回帰を評価器・ネイティブの双方で確認する。
set -euo pipefail
exec "$(dirname -- "${BASH_SOURCE[0]}")/stage2.sh" stage6
