#!/usr/bin/env bash
# 段 5 と段 1〜4 の回帰試験を、固定した依存で評価器とネイティブの双方で実行する。
set -euo pipefail
exec "$(dirname -- "${BASH_SOURCE[0]}")/stage2.sh" stage5
