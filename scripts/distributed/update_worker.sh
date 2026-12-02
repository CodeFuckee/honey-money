#!/usr/bin/env bash
# worker 代码/依赖同步 + 重启全部实例（systemd 用户单元；21:30 定时触发）。
# 用法：update_worker.sh [目标目录]
set -euo pipefail

DEST="${1:-$HOME/codes/honey-money-worker}"
BRANCH="${BRANCH:-main}"
PIP_MIRROR="${PIP_MIRROR:-https://mirrors.aliyun.com/pypi/simple/}"

cd "$DEST"
OLD_HEAD=$(git rev-parse HEAD 2>/dev/null || echo none)
# fetch 失败（GitHub 抖动）必须跳过而非 reset 到陈旧引用造成降级——
# 陈旧 worker 由 engine 门控当夜自动缺席，降级反而是不必要的风险
git fetch origin "$BRANCH" || { echo "[update] fetch 失败，本轮跳过"; exit 0; }
git reset --hard "origin/$BRANCH"
NEW_HEAD=$(git rev-parse HEAD)

if [[ "$OLD_HEAD" != "$NEW_HEAD" ]]; then
  echo "[update] $OLD_HEAD → $NEW_HEAD"
  # pip 全量幂等（已满足即秒级跳过），不做增量判定
  .venv/bin/pip install -q -i "$PIP_MIRROR" \
    -r backend/requirements-worker.txt
  systemctl --user restart 'honey-worker@*.service' 2>/dev/null || true
  echo "[update] 依赖已同步，worker 实例已重启"
else
  echo "[update] 无新提交，实例不动（不打断在算的块）"
fi
