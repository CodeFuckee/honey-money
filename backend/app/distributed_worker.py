"""分布式回测 worker 独立入口：python -m app.distributed_worker。

部署形态（2026-12-02）：跑在 NAS 之外的参与设备上（家庭 LAN 笔记本/Windows
台式机、公司侧 mdc/Win11 工作电脑，经内网或 ZeroTier 直连 NAS PG
5433），以「认领→计算→写暂存→标完成」循环消费 backtest_chunk_queue，与
NAS 本地兜底消费者分摊夜更/单策略全量回测。机遇式参与：进程不在＝不参与，
队列由 NAS 本地消费者与过期重派兜底，worker 掉线绝不卡死夜更。

正确性契约（见 app/dca_distributed.py 模块文档三闸门）：
- engine 等值门控——认领前自行读取设置页运作期限并计算 engine_version，
  代码/口径与本 run 不一致的 worker 领不到任何块（陈旧设备当夜自动缺席，
  绝不出错版本结果）；设备侧由 scripts/distributed 的更新定时器在夜更前
  git pull + 依赖同步。
- 依赖极简——基金引擎不依赖 vectorbt 栈，requirements-worker.txt 仅
  pandas/numpy/scipy/psycopg/tzdata（Windows 装 venv 无障碍）。
- 只当消费者——不取 honey-money-crawler advisory 锁、不碰 task_runtime、
  不写最终表（合并归 NAS 协调者），与调度器零竞争。

SIGTERM/kill 即刻退出：若正持有块，claimed_at 不再续期 → 协调者按过期重派
（BACKTEST_CHUNK_STALE_SEC 缺省 900s）转他人；写暂存+标完成单事务，进程死
=回滚=块未完成，无半截数据。
"""

import argparse
import os
import signal
import socket
import sys
import threading
import time

import psycopg

from . import config


def main() -> None:
    ap = argparse.ArgumentParser(
        description="honey-money 分布式回测 worker（PG 即队列消费者）")
    ap.add_argument("--dsn", default=config.DATABASE_URL,
                    help="NAS PostgreSQL DSN（缺省取 DATABASE_URL env）")
    ap.add_argument("--name", default=socket.gethostname(),
                    help="worker 标识（队列 claimed_by 归属展示，缺省主机名）")
    ap.add_argument("--poll", type=float, default=2.0,
                    help="无块时轮询间隔秒（缺省 2.0）")
    ap.add_argument("--once", action="store_true",
                    help="冒烟模式：队列清空即退出（不常驻）")
    ap.add_argument("--grace", type=float, default=0.0,
                    help="--once 启动宽限秒：首次见空队列时先等这么久再复查"
                         "（协调者入队晚于本进程启动时用，缺省 0 即退）")
    args = ap.parse_args()

    from . import dca_backtest, dca_distributed, settings_store

    worker_id = f"worker:{args.name}:{os.getpid()}"
    stop = threading.Event()

    def _on_sig(signum, _frame) -> None:
        print(f"[{worker_id}] 收到信号 {signum}，本块算完/认领边界退出",
              flush=True)
        stop.set()

    signal.signal(signal.SIGTERM, _on_sig)
    signal.signal(signal.SIGINT, _on_sig)

    print(f"[{worker_id}] 分布式回测 worker 启动（dsn={_mask_dsn(args.dsn)} "
          f"poll={args.poll}s {'once' if args.once else 'daemon'}）",
          flush=True)
    done = 0
    grace_left = float(args.grace)
    while not stop.is_set():
        try:
            with psycopg.connect(args.dsn, connect_timeout=10) as conn:
                # 每轮认领前重读设置页口径并计算本进程引擎版本——与协调者
                # 同函数同参，版本不一致时领不到块（引擎门控，宁缺勿错）
                min_span = settings_store.get_min_span_days(
                    conn, default=dca_backtest.MIN_SPAN_DAYS)
                engine = dca_backtest.engine_version(min_span)
                chunk = dca_distributed.claim_chunk(conn, worker_id, engine)
                if chunk is None:
                    summary = dca_distributed.queue_summary(conn,
                                                            engine=engine)
                    conn.commit()
        except psycopg.OperationalError as exc:
            print(f"[{worker_id}] PG 连接失败，{args.poll}s 后重试: {exc}",
                  flush=True)
            stop.wait(args.poll)
            continue
        if chunk is None:
            queued = summary.get("queued", (0, 0))[0]
            running = summary.get("running", (0, 0))[0]
            if args.once and queued == 0 and running == 0:
                if grace_left > 0:
                    # 启动宽限：协调者可能尚未入队（本进程先起），等一轮复查
                    print(f"[{worker_id}] 队列暂空，宽限 {grace_left:.0f}s "
                          f"复查", flush=True)
                    stop.wait(grace_left)
                    grace_left = 0.0
                    continue
                print(f"[{worker_id}] 队列清空，--once 退出（累计完成 "
                      f"{done} 块）", flush=True)
                return
            stop.wait(args.poll)
            continue

        hb_stop = threading.Event()

        def _heartbeat() -> None:
            while not hb_stop.wait(30.0):
                try:
                    with psycopg.connect(args.dsn,
                                         connect_timeout=10) as hb_conn:
                        dca_distributed.heartbeat_chunk(hb_conn, chunk["id"],
                                                        worker_id)
                except Exception:              # noqa: BLE001 —— 失联兜底
                    pass                        # = 协调者过期重派

        threading.Thread(target=_heartbeat, daemon=True).start()
        codes_head = ",".join(chunk["codes"][:3])
        print(f"[{worker_id}] 认领 chunk#{chunk['seq']}（{len(chunk['codes'])}"
              f" 只 {codes_head}… / 方法 {'+'.join(chunk['methods'])} / "
              f"attempt {chunk['attempts']}）", flush=True)
        started = time.monotonic()
        try:
            dca_backtest.run_chunk_and_store(args.dsn, chunk, worker_id)
            done += 1
            print(f"[{worker_id}] chunk#{chunk['seq']} 完成（"
                  f"{time.monotonic() - started:.0f}s，累计 {done} 块）",
                  flush=True)
        except dca_distributed.ChunkLostError as exc:
            print(f"[{worker_id}] chunk#{chunk['seq']} 已易主（过期重派/"
                  f"取消），本结果作废: {exc}", flush=True)
        except Exception as exc:               # noqa: BLE001 —— 落失败转下一块
            print(f"[{worker_id}] chunk#{chunk['seq']} 失败: "
                  f"{type(exc).__name__}: {str(exc)[:200]}", flush=True)
            try:
                with psycopg.connect(args.dsn, connect_timeout=10) as fc:
                    dca_distributed.mark_chunk_failed(
                        fc, chunk["id"], worker_id, chunk["attempts"],
                        f"{type(exc).__name__}: {exc}")
            except Exception:                  # noqa: BLE001
                pass
        finally:
            hb_stop.set()
    print(f"[{worker_id}] 退出（累计完成 {done} 块）", flush=True)


def _mask_dsn(dsn: str) -> str:
    """日志里的 DSN 掩码口令（不泄漏凭据到日志文件）。"""
    if "@" in dsn:
        head, tail = dsn.split("@", 1)
        return head.split("://", 1)[0] + "://***@" + tail
    return dsn


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("[distributed_worker] 中断退出", flush=True)
        sys.exit(0)
