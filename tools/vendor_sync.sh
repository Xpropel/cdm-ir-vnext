#!/usr/bin/env bash
# 还原 / 安装 dsh vendor（third_party/deepseek-harness，不入仓）。
# 钉扎记录：third_party/deepseek-harness.vendor.json
# 用法：
#   bash tools/vendor_sync.sh                # 缺树则按钉扎 ref 克隆；缺 node_modules 则 pnpm install
#   bash tools/vendor_sync.sh --ref <tag|sha>  # 覆盖钉扎 ref（钉扎未解决时必须显式给）
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOCK="$ROOT/third_party/deepseek-harness.vendor.json"
VENDOR="$ROOT/third_party/deepseek-harness"

[[ -f "$LOCK" ]] || { echo "缺少钉扎记录：$LOCK" >&2; exit 2; }

lock_field() {
  python3 -c 'import json,sys;d=json.load(open(sys.argv[1]));print(d["upstream"].get(sys.argv[2]) or "")' "$LOCK" "$1"
}
lock_fp() {
  python3 -c 'import json,sys;d=json.load(open(sys.argv[1]));print(d["local_fingerprint"].get(sys.argv[2],""))' "$LOCK" "$1"
}

URL="$(lock_field url)"
REF="$(lock_field pinned_ref)"
if [[ "${1:-}" == "--ref" ]]; then
  REF="${2:?--ref 需要一个 tag 或 commit}"
fi

if [[ ! -d "$VENDOR" ]]; then
  if [[ -z "$REF" ]]; then
    echo "vendor 树缺失且钉扎 ref 未解决（见 $LOCK 的 pin_status）。" >&2
    echo "请用 --ref <tag|sha> 显式指定，例如：bash tools/vendor_sync.sh --ref dsh-v0.1.0-rc.7" >&2
    exit 2
  fi
  echo "克隆 $URL @ $REF → $VENDOR"
  git clone --filter=blob:none "$URL" "$VENDOR"
  git -C "$VENDOR" checkout --detach "$REF"
fi

# 指纹核对：不一致只警告，不中断（本地树可能先于钉扎解决而存在）
expected="$(lock_fp pnpm-lock.yaml)"
if [[ -n "$expected" && -f "$VENDOR/pnpm-lock.yaml" ]]; then
  actual="sha256:$(shasum -a 256 "$VENDOR/pnpm-lock.yaml" | awk '{print $1}')"
  if [[ "$actual" != "$expected" ]]; then
    echo "警告：pnpm-lock.yaml 指纹与钉扎记录不一致（vendor 可能换过版本，请更新 $LOCK）" >&2
  fi
fi

if [[ ! -d "$VENDOR/node_modules" ]]; then
  command -v pnpm >/dev/null || { echo "需要 pnpm（npm i -g pnpm）" >&2; exit 2; }
  echo "安装 vendor 依赖（pnpm install --frozen-lockfile）"
  (cd "$VENDOR" && pnpm install --frozen-lockfile)
fi

echo "vendor 就绪：$VENDOR"
