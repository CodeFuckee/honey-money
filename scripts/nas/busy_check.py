"""NAS 部署守门的运行中任务查询（CI 侧 stdin 喂进 backend 容器执行）。

被 .gitlab-ci.yml 的 busy_query 调用：docker exec -i <backend 容器> python -
< 本文件。容器内有 psycopg 与 DATABASE_URL env，输出一行两列
「crawl_busy full_busy」（1/0），CI 据此决定重建哪些服务（见文件头注释）：
- crawl_busy=1（task_runtime 有排队/运行行，或 crawl_run 有未收尾行）
  → 延后重建 worker 与 backend（任务在 worker 进程里；backend 延后是
  守门上线初的迁移期安全——旧 backend 可能仍是调度宿主）
- full_busy=1（backtest_full_run 有 running/canceling 行）→ 延后重建
  backend（教学页全量回测仍在 backend 进程）

容错（2026-12-02 三十四轮改 fail-closed）：查询失败（PG 连不上/超时）按
**忙**处理——夜更回测自压 PG 很重，守门查询恰在此时最易失败；原「异常视
为空闲」会让误闲的重建直接杀掉夜更（11-30/12-01 连续两晚 03:00 定时补部署
误判空闲重建容器，夜更在第 6/8 个方法被杀），误忙只让 backend/worker 的
重建延后最多 1 小时（每小时 catchup 补上），代价小得多。表不存在
（守门上线初旧容器还没有 task_runtime）仍视为空闲——那是「确认无」而非
「查不到」。
本地自测：DATABASE_URL=postgresql://… python scripts/nas/busy_check.py
"""

import os

import psycopg


def q(sql: str):
    """True=有运行行；False=确认无（含表不存在）；None=查询失败按忙。"""
    try:
        with psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=5) as c:
            return c.execute(sql).fetchone() is not None
    except psycopg.errors.UndefinedTable:
        return False   # 守门上线初旧库没有新表 = 确认无运行行
    except Exception:
        return None


def busy(flags) -> int:
    """任一 True=忙；无 True 但有 None（查询失败）=按忙；全部 False=空闲。"""
    if any(v is True for v in flags):
        return 1
    return 1 if any(v is None for v in flags) else 0


_SQL_TASK_RUNTIME = ("SELECT 1 FROM task_runtime "
                     "WHERE phase IN ('queued','running')")
_SQL_CRAWL_RUN = "SELECT 1 FROM crawl_run WHERE finished_at IS NULL LIMIT 1"
_SQL_FULL_RUN = ("SELECT 1 FROM backtest_full_run "
                 "WHERE status IN ('running','canceling') LIMIT 1")
_SQL_BOLL_RUN = ("SELECT 1 FROM boll_ladder_run "
                 "WHERE status IN ('running','canceling') LIMIT 1")

if __name__ == "__main__":
    crawl = [q(_SQL_TASK_RUNTIME), q(_SQL_CRAWL_RUN)]
    # BOLL 梯度回测与教学页全量回测同在 backend 进程内跑——运行中同样
    # 延后重建 backend（表不存在的旧库视为确认空闲）
    full = [q(_SQL_FULL_RUN), q(_SQL_BOLL_RUN)]
    print(busy(crawl), busy(full))
