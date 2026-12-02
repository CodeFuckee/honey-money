"""NAS 部署守门 busy_check.py 聚合逻辑测试（2026-12-02 三十四轮 fail-closed）。

背景：夜更回测自压 PG 很重，守门查询（docker exec 进 backend 容器跑本脚本）
恰在此时最易失败；原实现「异常视为空闲」导致误闲重建直接杀掉夜更
（11-30/12-01 连续两晚 03:00 定时补部署杀夜更于第 6/8 个方法）。
改为：查询失败（None）按忙处理；表不存在（UndefinedTable）仍为确认空闲。

脚本经 docker exec `python - < busy_check.py` 执行（__main__）+ 被 CI 解析
一行两列输出，本地测试经 importlib 按路径加载，保持与生产同一文件。
"""

import importlib.util
import sys
from pathlib import Path

import psycopg
import pytest

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "nas" / "busy_check.py"
_spec = importlib.util.spec_from_file_location("nas_busy_check", _SCRIPT)
mod = importlib.util.module_from_spec(_spec)
sys.modules["nas_busy_check"] = mod
_spec.loader.exec_module(mod)


class TestBusyAggregate:
    """busy() 聚合：True 优先、None（查询失败）按忙、全 False 空闲。"""

    def test_all_confirmed_idle(self):
        assert mod.busy([False, False]) == 0
        assert mod.busy([False]) == 0

    def test_any_true_is_busy(self):
        assert mod.busy([True, False]) == 1
        assert mod.busy([False, True]) == 1

    def test_none_means_busy(self):
        """查询失败（None）按忙——防误闲重建杀夜更（两晚实证）。"""
        assert mod.busy([None, False]) == 1
        assert mod.busy([False, None]) == 1
        assert mod.busy([None]) == 1

    def test_true_overrides_none(self):
        assert mod.busy([True, None]) == 1

    def test_output_format_two_integers(self):
        """CI awk '{print $1}/$2}' 解析一行两列整数，格式不得变。"""
        import io
        import contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            print(mod.busy([False, False]), mod.busy([False]))
        assert buf.getvalue().strip() == "0 0"


class TestQFailureMapping:
    """q()：连接失败 → None（按忙）；UndefinedTable → False（确认空闲）。"""

    def test_connect_failure_returns_none(self, monkeypatch):
        def boom(*a, **kw):
            raise ConnectionError("pg gone")
        monkeypatch.setattr(mod.psycopg, "connect", boom)
        monkeypatch.setenv("DATABASE_URL", "postgresql://nobody:x@127.0.0.1:59999/none")
        assert mod.q("SELECT 1") is None
        assert mod.busy([mod.q("SELECT 1")]) == 1

    def test_undefined_table_returns_false(self, monkeypatch):
        def raise_undefined(*a, **kw):
            raise psycopg.errors.UndefinedTable("no such table")
        monkeypatch.setattr(mod.psycopg, "connect", raise_undefined)
        monkeypatch.setenv("DATABASE_URL", "postgresql://nobody:x@127.0.0.1:59999/none")
        assert mod.q("SELECT 1 FROM task_runtime") is False
        assert mod.busy([mod.q("SELECT 1")]) == 0

    def test_real_db_down_is_busy(self):
        """真连死 DSN：既有 q() 行为回归——连接失败必须按忙（不得回退成空闲）。"""
        monkeypatch_dsn = "postgresql://nobody:x@127.0.0.1:59999/none"
        monkeypatch = pytest.MonkeyPatch()
        monkeypatch.setenv("DATABASE_URL", monkeypatch_dsn)
        try:
            assert mod.busy([mod.q("SELECT 1")]) == 1
        finally:
            monkeypatch.undo()
