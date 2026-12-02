#!/usr/bin/env bash
# 分布式回测 worker 引导脚本（Linux：笔记本 / mdc 等，2026-12-02）。
#
# 用法：
#   HONEY_DSN=postgresql://honey_money:<口令>@10.0.0.169:5433/honey_money \
#   HONEY_WORKER_NAME=laptop \
#   ./bootstrap_worker.sh [目标目录] [--instances N]
#
#   目标目录缺省 ~/codes/honey-money-worker（独立工作副本，勿与开发目录混用）
#   --instances N：同时安装 N 个 systemd 模板实例（每实例=一个消费进程，
#                  核数建议：笔记本 10 / mdc 6 / 低核设备 2~4；mdc 是生产
#                  服务器必须留余量，勿拉满）
#
# 脚本只做：clone/pull 仓库 → venv + requirements-worker.txt（轻依赖，无
# vectorbt 栈）→ 写 worker.env（0600，DSN 不入库）→ 可选安装 systemd
# 实例与夜更前更新定时器。设备特定参数一律经环境变量传入（机器配置唯一
# 事实源 ~/.zcode/skills/_machine.md 的约定）。
set -euo pipefail

DEST="${1:-$HOME/codes/honey-money-worker}"
INSTANCES=0
[[ "${2:-}" == "--instances" ]] && INSTANCES="${3:-0}"

: "${HONEY_DSN:?请先 export HONEY_DSN（NAS PG 连接串）}"
GIT_URL="${GIT_URL:-https://github.com/CodeFuckee/honey-money.git}"
BRANCH="${BRANCH:-main}"
PYTHON_BIN="${PYTHON_BIN:-python3}"
PIP_MIRROR="${PIP_MIRROR:-https://mirrors.aliyun.com/pypi/simple/}"
WORKER_NAME="${HONEY_WORKER_NAME:-$(hostname)}"
SYSTEMD_UNIT_DIR="${SYSTEMD_UNIT_DIR:-$HOME/.config/systemd/user}"

echo "==> 仓库：$DEST（$GIT_URL @$BRANCH）"
if [[ -d "$DEST/.git" ]]; then
  git -C "$DEST" fetch origin "$BRANCH"
  git -C "$DEST" reset --hard "origin/$BRANCH"
else
  git clone --depth 1 -b "$BRANCH" "$GIT_URL" "$DEST"
fi

echo "==> venv + 轻依赖（requirements-worker.txt，无 vectorbt）"
"$PYTHON_BIN" -m venv "$DEST/.venv"
"$DEST/.venv/bin/pip" install -q -i "$PIP_MIRROR" -U pip
"$DEST/.venv/bin/pip" install -q -i "$PIP_MIRROR" \
  -r "$DEST/backend/requirements-worker.txt"

echo "==> worker.env（0600，不入仓库）"
ENV_FILE="$DEST/worker.env"
cat > "$ENV_FILE" <<EOF
HONEY_WORKER_DSN=$HONEY_DSN
HONEY_WORKER_NAME=$WORKER_NAME
EOF
chmod 600 "$ENV_FILE"

if [[ "$INSTANCES" -ge 1 ]]; then
  echo "==> 安装 systemd 用户实例 ×$INSTANCES + 夜更前更新定时器"
  mkdir -p "$SYSTEMD_UNIT_DIR"
  cp "$DEST/scripts/distributed/systemd/honey-worker@.service" "$SYSTEMD_UNIT_DIR/"
  cp "$DEST/scripts/distributed/systemd/honey-worker-update.service" \
     "$SYSTEMD_UNIT_DIR/"
  cp "$DEST/scripts/distributed/systemd/honey-worker-update.timer" \
     "$SYSTEMD_UNIT_DIR/"
  systemctl --user daemon-reload
  for i in $(seq 1 "$INSTANCES"); do
    systemctl --user enable --now "honey-worker@$i.service"
  done
  systemctl --user enable --now honey-worker-update.timer
  echo "==> 完成：systemctl --user status 'honey-worker@*' 查看状态"
  echo "    日志：journalctl --user -u 'honey-worker@1' -f"
else
  echo "==> 手动运行："
  echo "  set -a; source $ENV_FILE; set +a"
  echo "  $DEST/.venv/bin/python -m app.distributed_worker \\"
  echo "    --dsn \"\$HONEY_WORKER_DSN\" --name \"\$HONEY_WORKER_NAME\""
  echo "  （冒烟：加 --once --grace 15；常驻建议安装 systemd 实例）"
fi
