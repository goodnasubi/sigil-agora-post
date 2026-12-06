#!/usr/bin/env bash
# 段 4 と段 1〜3 の回帰試験を、同じ依存で評価器とネイティブの双方で実行する。
set -euo pipefail
exec "$(dirname -- "${BASH_SOURCE[0]}")/stage2.sh" stage4
