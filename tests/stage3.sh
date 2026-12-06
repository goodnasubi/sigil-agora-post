#!/usr/bin/env bash
# 段 3 と段 1・2 の回帰試験を、同じ依存で評価器とネイティブの双方で実行する。
set -euo pipefail
exec "$(dirname -- "${BASH_SOURCE[0]}")/stage2.sh" stage3
