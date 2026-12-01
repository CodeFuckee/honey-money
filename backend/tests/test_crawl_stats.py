"""爬虫数据统计接口测试：up 路径 / 表未初始化 / PG 不可达 / TTL 缓存 / API 路由透传。

沿用 test_api.py 的离线模式：monkeypatch psycopg.connect 注入假连接。

查询序列（2026-12-01 修复后）：SET LOCAL statement_timeout →
count(*) daily_bar → count(*) stock_basic → count(DISTINCT code) →
GROUP BY source → 最近 run。三条大表计数各自走索引（(source, code) 覆盖
索引使 GROUP BY 走 index-only），不再依赖可见性地图退化的堆扫。
"""

import datetime as dt
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # backend/ 加入导入路径

from app import crawl_stats as stats_mod  # noqa: E402
from app.main import create_app  # noqa: E402


class FakeCursor:
    def __init__(self, results):
        self.results = list(results)   # 每次 execute 依次弹出一个结果
        self.queries: list[str] = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, query, params=None):
        self.queries.append(query)
        self._pending = self.results.pop(0) if self.results else None
        if isinstance(self._pending, Exception):
            raise self._pending

    def fetchone(self):
        return self._pending

    def fetchall(self):
        return self.fetchall_rows


class FakeConn:
    def __init__(self, results):
        self._cursor = FakeCursor(results)

    def cursor(self):
        return self._cursor

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.fixture(autouse=True)
def _clear_cache():
    """模块级 TTL 缓存在用例间清空，避免相互污染。"""
    stats_mod._CACHE.update(value=None, at=0.0)
    yield
    stats_mod._CACHE.update(value=None, at=0.0)


def _connect_returns(conn):
    return lambda *a, **kw: conn


_LAST_RUN_ROW = ("incremental", dt.datetime(2026, 9, 29, 21, 0, 0),
                 dt.datetime(2026, 9, 29, 21, 2, 30), 5_561, 5_560, 1,
                 5_560, "sina")


def _up_results():
    """execute 依次弹出：SET LOCAL 占位 / count / stock_basic / distinct /
    group 占位（数据走 fetchall）/ last_run。"""
    return [None, (2_500_000,), (5_561,), (1_200,), None, _LAST_RUN_ROW]


class TestFetchCrawlStats:
    def test_up_with_data(self, monkeypatch):
        """正常路径：各计数与最近 run 汇总正确，待爬 = 清单 - 已覆盖，按来源分组。"""
        conn = FakeConn(_up_results())
        conn._cursor.fetchall_rows = [("sina", 1_500_000), ("eastmoney", 1_000_000)]
        monkeypatch.setattr(stats_mod.psycopg, "connect", _connect_returns(conn))
        got = stats_mod.fetch_crawl_stats("dsn")
        assert got["status"] == "up"
        assert got["initialized"] is True
        assert got["daily_bars"] == 2_500_000
        assert got["stocks_listed"] == 5_561
        assert got["stocks_covered"] == 1_200
        assert got["stocks_pending"] == 4_361
        assert got["by_source"] == {"sina": 1_500_000, "eastmoney": 1_000_000}
        assert got["last_run"]["mode"] == "incremental"
        assert got["last_run"]["ok_stocks"] == 5_560
        assert got["last_run"]["failed_stocks"] == 1
        assert got["last_run"]["source"] == "sina"

    def test_sql_shape_timeout_first_and_light_queries(self, monkeypatch):
        """SQL 形状锚：先设 statement_timeout；三个大表计数保持独立轻查询
        （GROUP BY source 配 (source, code) 覆盖索引走 index-only），
        防回潮成重聚合单扫（GROUPING SETS + count(DISTINCT) 组内排序聚合
        temp 溢出实测 34s 更慢）。"""
        conn = FakeConn(_up_results())
        conn._cursor.fetchall_rows = [("sina", 1_500_000), ("eastmoney", 1_000_000)]
        monkeypatch.setattr(stats_mod.psycopg, "connect", _connect_returns(conn))
        stats_mod.fetch_crawl_stats("dsn")
        queries = conn._cursor.queries
        assert "statement_timeout" in queries[0]
        assert queries[1].startswith("SELECT count(*) FROM daily_bar")
        assert queries[2].startswith("SELECT count(*) FROM stock_basic")
        assert "DISTINCT code" in queries[3]
        assert "GROUP BY source" in queries[4]
        assert "GROUPING SETS" not in " ".join(queries)
        assert "crawl_run" in queries[5]

    def test_no_runs_last_run_null(self, monkeypatch):
        conn = FakeConn([None, (10,), (100,), (5,), None, None])
        conn._cursor.fetchall_rows = [("sina", 10)]
        monkeypatch.setattr(stats_mod.psycopg, "connect", _connect_returns(conn))
        got = stats_mod.fetch_crawl_stats("dsn")
        assert got["last_run"] is None
        assert got["stocks_pending"] == 95
        assert got["by_source"] == {"sina": 10}

    def test_pending_never_negative(self, monkeypatch):
        """清库后清单未刷新等场景：已覆盖 > 清单时待爬按 0 展示。"""
        conn = FakeConn([None, (10,), (5,), (8,), None, None])
        conn._cursor.fetchall_rows = []
        monkeypatch.setattr(stats_mod.psycopg, "connect", _connect_returns(conn))
        got = stats_mod.fetch_crawl_stats("dsn")
        assert got["stocks_pending"] == 0

    def test_tables_missing_reports_uninitialized(self, monkeypatch):
        """爬虫从未运行（表不存在）：status=up + initialized=False + 全 0，不是 down。"""
        from psycopg import errors
        conn = FakeConn([None, errors.UndefinedTable("daily_bar 不存在")])
        monkeypatch.setattr(stats_mod.psycopg, "connect", _connect_returns(conn))
        got = stats_mod.fetch_crawl_stats("dsn")
        assert got["status"] == "up"
        assert got["initialized"] is False
        assert got["daily_bars"] == 0
        assert got["stocks_pending"] == 0
        assert got["last_run"] is None

    def test_pg_down_degrades(self, monkeypatch):
        """PG 不可达：status=down 带原因，不抛异常。"""
        def boom(*a, **kw):
            raise ConnectionError("pg gone")
        monkeypatch.setattr(stats_mod.psycopg, "connect", boom)
        got = stats_mod.fetch_crawl_stats("bad-dsn")
        assert got["status"] == "down"
        assert got["detail"]


class TestTtlCache:
    def test_second_call_within_ttl_hits_cache(self, monkeypatch):
        """TTL 内第二次调用不触库（仪表盘每次进页/切回标签都打一次——
        1,800 万行表 10 分钟内复用同一份成功结果）。"""
        conn = FakeConn(_up_results())
        conn._cursor.fetchall_rows = [("sina", 1_500_000), ("eastmoney", 1_000_000)]
        calls = {"n": 0}

        def counting_connect(*a, **kw):
            calls["n"] += 1
            return conn
        monkeypatch.setattr(stats_mod.psycopg, "connect", counting_connect)
        first = stats_mod.fetch_crawl_stats("dsn")
        second = stats_mod.fetch_crawl_stats("dsn")
        assert calls["n"] == 1
        assert second is first

    def test_ttl_expiry_refreshes(self, monkeypatch):
        """TTL 过期后重新查库取新值。"""
        conn = FakeConn(_up_results())
        conn._cursor.fetchall_rows = [("sina", 1_500_000), ("eastmoney", 1_000_000)]
        monkeypatch.setattr(stats_mod.psycopg, "connect", _connect_returns(conn))
        stats_mod.fetch_crawl_stats("dsn")
        stats_mod._CACHE["at"] -= stats_mod._CACHE_TTL_SECONDS + 1
        fresh_conn = FakeConn([None, (7,), (10,), (2,), None, None])
        fresh_conn._cursor.fetchall_rows = [("sina", 7)]
        monkeypatch.setattr(stats_mod.psycopg, "connect", _connect_returns(fresh_conn))
        got = stats_mod.fetch_crawl_stats("dsn")
        assert got["daily_bars"] == 7
        assert got["stocks_listed"] == 10

    def test_failure_serves_stale_cache_without_caching(self, monkeypatch):
        """失败时旧缓存顶上（stale 优于转圈），且不把失败写进缓存——
        仪表盘退避重试恢复后能拿到新值。"""
        conn = FakeConn(_up_results())
        conn._cursor.fetchall_rows = [("sina", 1_500_000), ("eastmoney", 1_000_000)]
        monkeypatch.setattr(stats_mod.psycopg, "connect", _connect_returns(conn))
        good = stats_mod.fetch_crawl_stats("dsn")
        stats_mod._CACHE["at"] -= stats_mod._CACHE_TTL_SECONDS + 1   # 过期
        state = {"boom": True}

        def flaky_connect(*a, **kw):
            if state["boom"]:
                raise ConnectionError("pg gone")
            good_conn = FakeConn([None, (9,), (10,), (3,), None, None])
            good_conn._cursor.fetchall_rows = [("sina", 9)]
            return good_conn
        monkeypatch.setattr(stats_mod.psycopg, "connect", flaky_connect)
        stale = stats_mod.fetch_crawl_stats("dsn")
        assert stale is good           # 旧缓存原样顶上
        state["boom"] = False
        recovered = stats_mod.fetch_crawl_stats("dsn")
        assert recovered["daily_bars"] == 9   # 恢复后拿新值（失败未被缓存）

    def test_timeout_exception_degrades_to_down(self, monkeypatch):
        """statement_timeout（QueryCanceled）同样走缓存/降级路径，不抛出。"""
        from psycopg import errors
        conn = FakeConn([None, errors.QueryCanceled("statement timeout")])
        monkeypatch.setattr(stats_mod.psycopg, "connect", _connect_returns(conn))
        got = stats_mod.fetch_crawl_stats("dsn")
        assert got["status"] == "down"
        assert "QueryCanceled" in got["detail"]


class TestApiRoute:
    def test_route_passes_through(self, monkeypatch):
        """/api/crawl/stats 返回 200 并透传统计结构。"""
        monkeypatch.setattr(
            "app.main.fetch_crawl_stats",
            lambda dsn: {"status": "up", "initialized": False, "daily_bars": 0,
                         "stocks_listed": 0, "stocks_covered": 0, "stocks_pending": 0,
                         "by_source": {}, "last_run": None},
        )
        client = TestClient(create_app())
        resp = client.get("/api/crawl/stats")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "up"
        assert set(body) == {"status", "initialized", "daily_bars", "stocks_listed",
                             "stocks_covered", "stocks_pending", "by_source", "last_run"}
