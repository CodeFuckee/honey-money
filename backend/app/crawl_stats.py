"""爬虫数据统计查询：前端「爬虫数据」卡片的数据源。

返回三类信息：已入库 K 线总数、股票覆盖进度（清单/已覆盖/待爬）、最近一次
运行汇总。语义与 infra 探测一致——PG 不可达是"状态"（down）而不是错误；
爬虫从未运行（表不存在）同样是正常状态（initialized=False，全 0）。

性能（2026-12-01 修复）：三个计数是三次大表扫描（count(*) /
count(DISTINCT code) / GROUP BY source），daily_bar 生产 1,800 万行 / 3GB
且建表以来从未 VACUUM/ANALYZE——可见性地图为空时索引只扫描退化为堆扫，
三连扫单次调用实测 96s；仪表盘每次进入页面（含切回标签页
visibilitychange）都打一遍，把 PG 共享缓冲（2GB）整个冲掉，全站查询跟着
遭殃（定投排行 30s 起、超出 nginx 300s 即 504 HTML → 前端崩出
SyntaxError 假「数据库不可达」）。修复四件套：① DDL 补 (source, code)
覆盖索引（GROUP BY source 走 index-only，生产已手动 ANALYZE+VACUUM 补课，
部署时 ensure 幂等自建）；② 进程内 TTL 缓存——成功结果 10 分钟复用，
仪表盘高频重进页面不再触库；③ SET LOCAL statement_timeout 30s 兜底——
超时即放弃走缓存/降级，绝不无限占用连接与 IO；④ 失败时旧缓存顶上
（展示性统计，stale 优于转圈）且不缓存失败（仪表盘退避重试恢复后即取新值）。
曾试把三计数合并为 GROUPING SETS 单扫——count(DISTINCT) 进排序聚合组内
溢出 temp（EXPLAIN 实测 18M 行写 98k 页 temp、34s）反而更慢，
维持三条各走索引的轻查询（生产实测 4.9s）。
"""

import time

import psycopg

_LAST_RUN_SQL = """
SELECT mode, started_at, finished_at, total_stocks, ok_stocks,
       failed_stocks, bars_upserted, source
FROM crawl_run ORDER BY id DESC LIMIT 1
"""

_COUNT_SQL = "SELECT count(*) FROM daily_bar"
_STOCKS_LISTED_SQL = "SELECT count(*) FROM stock_basic"
_COVERED_SQL = "SELECT count(DISTINCT code) FROM daily_bar"
_BY_SOURCE_SQL = "SELECT source, count(*) FROM daily_bar GROUP BY source"

# 只影响本连接本事务：统计卡查询合计超过 30s 即放弃（走缓存/降级），
# 不再无限占用连接与 IO（2026-12-01）
_STATS_TIMEOUT_SQL = "SET LOCAL statement_timeout = '30s'"

_CACHE_TTL_SECONDS = 600
# 进程内 TTL 缓存（模块级——统计卡是展示性数据，成功结果短周期复用）
_CACHE: dict = {"value": None, "at": 0.0}


def _zero() -> dict:
    return {"status": "up", "initialized": False, "daily_bars": 0,
            "stocks_listed": 0, "stocks_covered": 0, "stocks_pending": 0,
            "by_source": {}, "last_run": None}


def fetch_crawl_stats(dsn: str) -> dict:
    now = time.monotonic()
    cached = _CACHE["value"]
    if cached is not None and now - _CACHE["at"] < _CACHE_TTL_SECONDS:
        return cached
    try:
        with psycopg.connect(dsn, connect_timeout=3) as conn:
            with conn.cursor() as cur:
                cur.execute(_STATS_TIMEOUT_SQL)
                try:
                    cur.execute(_COUNT_SQL)
                    daily_bars = cur.fetchone()[0]
                    cur.execute(_STOCKS_LISTED_SQL)
                    stocks_listed = cur.fetchone()[0]
                    cur.execute(_COVERED_SQL)
                    stocks_covered = cur.fetchone()[0]
                    cur.execute(_BY_SOURCE_SQL)
                    by_source = {row[0]: row[1] for row in cur.fetchall()}
                    cur.execute(_LAST_RUN_SQL)
                    row = cur.fetchone()
                except psycopg.errors.UndefinedTable:
                    out = _zero()   # 爬虫未初始化：没有表 ≠ 服务故障
                    _CACHE.update(value=out, at=now)
                    return out
    except Exception as exc:
        # 超时/不可达：有旧缓存先顶上（不写入缓存，恢复后下轮刷新），
        # 无缓存按 down 降级，绝不抛
        if cached is not None:
            return cached
        return {"status": "down", "detail": f"{type(exc).__name__}: {str(exc)[:120]}"}

    last_run = None
    if row:
        last_run = {
            "mode": row[0], "started_at": row[1].isoformat() if row[1] else None,
            "finished_at": row[2].isoformat() if row[2] else None,
            "total_stocks": row[3], "ok_stocks": row[4],
            "failed_stocks": row[5], "bars_upserted": row[6],
            "source": row[7],
        }
    out = {"status": "up", "initialized": True, "daily_bars": daily_bars,
           "stocks_listed": stocks_listed, "stocks_covered": stocks_covered,
           "stocks_pending": max(0, stocks_listed - stocks_covered),
           "by_source": by_source, "last_run": last_run}
    _CACHE.update(value=out, at=now)
    return out
