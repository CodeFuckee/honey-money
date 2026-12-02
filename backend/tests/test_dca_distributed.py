"""分布式回测队列测试（PG 即队列，2026-12-02）。

离线覆盖（FakeConn 抓 SQL 形状 + 纯函数语义 + 环境开关分支；真库端到端
一致性走独立集成冒烟——mock 掉 SQL 执行的用例抓不住 SQL 语义错，真库
冒烟必须保留，项目教训第四次）：
- 队列 SQL 形状锚：认领（FOR UPDATE SKIP LOCKED / engine 等值门控 /
  attempts 累加 / 认领即提交）、过期重派（attempts 分流 queued|failed）、
  汇总（cardinality(codes) 基金数）、begin_run 清场、终败取消；
- 暂存合并 SQL 形状锚：method 域替换（DELETE + INSERT SELECT + gap 重算）、
  code 范围替换（脏路径）、timing ON CONFLICT（2026-11-30 事故形态防线）、
  risk 横截面回填；
- 防漂移锚：暂存结果表列清单由 _TP_COLS 动态构建（结果列扩列暂存自动跟随），
  合并 INSERT SELECT 列清单与 _TP_COLS 逐位一致；
- 引擎分支：缺省关闭走本地路径（分布分支不可被触达）；开启 + ≥2 块走
  分布式（run_key/stats 契约）；开启 + 单块退化本地（len(args)>1 门槛）；
- 消费者：认领-计算-写暂存调用链、队列清空退出、ChunkLostError 静默。
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import dca_store  # noqa: E402

DEAD_DSN = "postgresql://nobody:x@127.0.0.1:59999/none"


def _fp(nav_count=420, max_date="2024-02-24", s_unit="1000.5",
        fund_type="混合型-偏股"):
    """指纹元组（同 load_input_fingerprints 输出形态，逐位可比）。"""
    return (nav_count, "2023-01-01", max_date, s_unit, "1000.5", "105.0",
            "成长先锋混合A", fund_type, False, "12.5", "2026-09-30")


def _chunk(methods=("amount",), code="000001", attempts=1, chunk_id=1):
    return {"id": chunk_id, "run_key": "rk", "seq": 0, "methods": list(methods),
            "codes": [code], "engine": "vT", "min_span_days": 90,
            "cutoff_iso": None, "computed_at_iso": None,
            "end_ts_iso": "e", "attempts": attempts}


class FakeCursor:
    def __init__(self, conn):
        self.conn = conn
        self.executed: list = []
        self.batch: list = []
        self._res: dict = {}
        self.rowcount = 0

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, query, params=None):
        self.executed.append((query, params))
        self.conn.executed.append((query, params))
        self._res = self.conn.respond(query, params) or {}
        self.rowcount = self._res.get("rowcount", 0)

    def executemany(self, query, seq):
        self.batch.append((query, list(seq)))

    def fetchone(self):
        return self._res.get("one")

    def fetchall(self):
        return self._res.get("all", [])


class _FakeTx:
    """conn.transaction() 兼容（psycopg3 事务块；Fake 只记进入/退出）。"""

    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        self.conn.transactions.append("begin")
        return self

    def __exit__(self, *exc):
        self.conn.transactions.append(
            "rollback" if exc[0] is not None else "commit")
        return False


class FakeConn:
    """respond(query, params) -> {"one": ..., "all": [...], "rowcount": n}
    逐查询应答；executed 汇集全部 execute；commits 记录显式提交（认领即
    提交锚）；cursors 保留实例（executemany 断言从 batch 取）。"""

    def __init__(self, respond=None):
        self.executed: list = []
        self.transactions: list = []
        self.commits: list = []
        self.cursors: list = []
        self._respond = respond or (lambda q, p: {})

    def respond(self, q, p):
        return self._respond(q, p)

    def cursor(self):
        cur = FakeCursor(self)
        self.cursors.append(cur)
        return cur

    def commit(self):
        self.commits.append(1)

    def transaction(self):
        return _FakeTx(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _patch_connect(monkeypatch, module, conn):
    def fake_connect(*a, **k):
        return conn
    monkeypatch.setattr(module.psycopg, "connect", fake_connect)


# ===== 环境开关与参数 =====


class TestDistSwitch:
    def test_default_off(self, monkeypatch):
        """缺省关闭——关闭时引擎/调度器路径与引入前逐字节一致（灰度根基）。"""
        from app import dca_backtest as mod, dca_distributed as dist
        monkeypatch.delenv("BACKTEST_DISTRIBUTED", raising=False)
        assert dist.distributed_enabled() is False
        assert mod._distributed_enabled() is False

    def test_env_on(self, monkeypatch):
        from app import dca_backtest as mod, dca_distributed as dist
        monkeypatch.setenv("BACKTEST_DISTRIBUTED", "1")
        assert dist.distributed_enabled() is True
        assert mod._distributed_enabled() is True

    def test_stale_and_attempts_clamped(self, monkeypatch):
        from app import dca_distributed as dist
        monkeypatch.delenv("BACKTEST_CHUNK_STALE_SEC", raising=False)
        monkeypatch.delenv("BACKTEST_CHUNK_MAX_ATTEMPTS", raising=False)
        assert dist.stale_seconds() == 900 and dist.max_attempts() == 3
        monkeypatch.setenv("BACKTEST_CHUNK_STALE_SEC", "600")
        assert dist.stale_seconds() == 600
        monkeypatch.setenv("BACKTEST_CHUNK_STALE_SEC", "10")   # <30 钳回缺省
        assert dist.stale_seconds() == 900
        monkeypatch.setenv("BACKTEST_CHUNK_MAX_ATTEMPTS", "abc")
        assert dist.max_attempts() == 3
        monkeypatch.setenv("BACKTEST_CHUNK_MAX_ATTEMPTS", "5")
        assert dist.max_attempts() == 5


# ===== 队列纯函数与 SQL 形状 =====


class TestRowsFromArgs:
    def test_dirty_six_tuple_defaults_all_methods(self):
        """脏路径 6 元组（无 methods）→ 缺省全方式（与 worker 签名缺省一致）。"""
        from app import dca_backtest as mod, dca_distributed as dist
        args = [("dsn", ("a", "b"), 90, "c", "ca", "e")]
        rows = dist.rows_from_args("rk", args, "vT")
        assert rows[0]["methods"] == list(mod.DCA_METHODS)
        assert rows[0]["seq"] == 0 and rows[0]["codes"] == ["a", "b"]
        assert rows[0]["engine"] == "vT" and rows[0]["min_span_days"] == 90

    def test_method_seven_tuple_single_method(self):
        """单策略 7 元组 → 单方法元组透传。"""
        from app import dca_distributed as dist
        args = [("dsn", ("x",), 365, None, None, "e", ("amount",))]
        rows = dist.rows_from_args("rk", args, "vT")
        assert rows[0]["methods"] == ["amount"]

    def test_seq_monotonic_order_preserved(self):
        from app import dca_distributed as dist
        args = [("dsn", (f"{i:06d}",), 90, None, None, "e", ("amount",))
                for i in range(3)]
        rows = dist.rows_from_args("rk", args, "vT")
        assert [r["seq"] for r in rows] == [0, 1, 2]


class TestQueueSqlShapes:
    def test_claim_sql_gates_and_commit(self):
        """认领：SKIP LOCKED 原子跳过 + engine 等值门控 + attempts 累加 +
        认领即提交（消费者持连接计算数十分钟，事务悬挂会阻塞心跳）。"""
        from app import dca_distributed as dist
        row = (7, "rk", 0, ["amount"], ["000001"], "vT", 90, None, None,
               "2024-02-24", 1)
        conn = FakeConn(lambda q, p: {"one": row} if "UPDATE" in q else {})
        out = dist.claim_chunk(conn, "worker:x", "vT")
        sql, params = conn.executed[0]
        assert "FOR UPDATE SKIP LOCKED" in sql
        assert "status = 'queued' AND engine = %s" in sql
        assert "attempts = attempts + 1" in sql
        assert "status = 'running'" in sql
        assert params == ("worker:x", "vT")
        assert len(conn.commits) == 1              # 认领即提交
        assert out["id"] == 7 and out["codes"] == ["000001"]
        assert out["run_key"] == "rk" and out["attempts"] == 1

    def test_claim_empty_returns_none(self):
        from app import dca_distributed as dist
        assert dist.claim_chunk(FakeConn(), "w", "vT") is None

    def test_requeue_stale_attempts_routing(self, monkeypatch):
        """过期重派：claimed_at 超时 + attempts 分流（未超限回 queued，
        超限落 failed 终败）。"""
        from app import dca_distributed as dist
        monkeypatch.setenv("BACKTEST_CHUNK_STALE_SEC", "600")
        monkeypatch.setenv("BACKTEST_CHUNK_MAX_ATTEMPTS", "3")
        conn = FakeConn(lambda q, p: {"all": [("queued",), ("failed",)]})
        counts = dist.requeue_stale(conn, "rk")
        sql, params = conn.executed[0]
        assert "make_interval(secs => %s)" in sql
        assert "CASE WHEN s.attempts >= %s THEN 'failed' ELSE 'queued' END" \
            in sql
        assert "status = 'running'" in sql and "run_key = %s" in sql
        assert params[:2] == (3, 3) and params[2] == "rk" and params[3] == 600
        assert counts == {"requeued": 1, "failed": 1}

    def test_summary_cardinality_and_filters(self):
        """汇总带 cardinality(codes)（done 基金数=进度分母）；run_key/engine
        至少其一；两个都缺 → ValueError。"""
        from app import dca_distributed as dist
        conn = FakeConn(lambda q, p: {"all": [("done", 2, 250),
                                              ("queued", 1, 120)]})
        out = dist.queue_summary(conn, run_key="rk")
        sql, params = conn.executed[0]
        assert "cardinality(codes)" in sql and "run_key = %s" in sql
        assert list(params) == ["rk"]
        assert out == {"done": (2, 250), "queued": (1, 120)}
        conn2 = FakeConn(lambda q, p: {"all": []})
        dist.queue_summary(conn2, engine="vT")
        assert "engine = %s" in conn2.executed[0][0]
        with pytest.raises(ValueError):
            dist.queue_summary(FakeConn())

    def test_begin_run_cleans_others_and_truncates_staging(self):
        """开场清场：删其他 run 队列行 + TRUNCATE 全部四张暂存表。"""
        from app import dca_distributed as dist
        conn = FakeConn()
        dist.begin_run(conn, "rk-new")
        del_sql, del_params = conn.executed[0]
        trunc_sql, _ = conn.executed[1]
        assert del_sql.startswith("DELETE FROM backtest_chunk_queue")
        assert "run_key <> %s" in del_sql and del_params == ("rk-new",)
        for table in ("fund_dca_tp_result_stg", "fund_dca_tp_rounds_stg",
                      "fund_dip_timing_stg", "fund_risk_metrics_stg"):
            assert table in trunc_sql
        assert trunc_sql.startswith("TRUNCATE")

    def test_cancel_run_only_unfinished(self):
        from app import dca_distributed as dist
        conn = FakeConn()
        dist.cancel_run(conn, "rk")
        sql, params = conn.executed[0]
        assert "status IN ('queued', 'running')" in sql
        assert params == ("rk",)

    def test_enqueue_batch_columns(self):
        from app import dca_distributed as dist
        conn = FakeConn()
        rows = [{"run_key": "rk", "seq": 0, "methods": ["amount"],
                 "codes": ["a"], "engine": "vT", "min_span_days": 90,
                 "cutoff_iso": None, "computed_at_iso": None,
                 "end_ts_iso": "e"}]
        assert dist.enqueue_chunks(conn, "rk", rows) == 1
        assert dist.enqueue_chunks(conn, "rk", []) == 0    # 空入队不执行
        sql, batch = conn.cursors[0].batch[0]
        assert "INSERT INTO backtest_chunk_queue" in sql
        flat = " ".join(sql.split())
        assert "(run_key, seq, methods, codes, engine, min_span_days," in flat
        assert batch == [("rk", 0, ["amount"], ["a"], "vT", 90, None,
                          None, "e")]


class TestMarkChunkFailed:
    def test_failure_requeues_below_attempt_cap(self, monkeypatch):
        """瞬态失败（attempts<上限）→ 回队列重派而非终败——2026-12-02 四轮
        金丝雀教训：mdc 单次连接超时即全场取消过于严苛。"""
        from app import dca_distributed as dist
        monkeypatch.setenv("BACKTEST_CHUNK_MAX_ATTEMPTS", "3")
        conn = FakeConn(lambda q, p: {"rowcount": 1})
        assert dist.mark_chunk_failed(conn, 7, "w", attempts=1,
                                      error="ConnectionTimeout: x") is True
        sql, params = conn.executed[0]
        assert "status = %s" in sql and "claimed_by = NULL" in sql
        assert params[0] == "queued"
        assert params[1].startswith("requeued after failure: ")

    def test_failure_terminal_at_attempt_cap(self, monkeypatch):
        """attempts≥上限 → 终败 failed（协调者据此中止本方法）。"""
        from app import dca_distributed as dist
        monkeypatch.setenv("BACKTEST_CHUNK_MAX_ATTEMPTS", "3")
        conn = FakeConn(lambda q, p: {"rowcount": 1})
        assert dist.mark_chunk_failed(conn, 7, "w", attempts=3,
                                      error="boom") is True
        sql, params = conn.executed[0]
        assert "status = %s" in sql
        assert params[0] == "failed"

    def test_failure_lost_chunk_returns_false(self):
        """块已易主（重派他手/取消）→ 命中 0 行返回 False，不误记失败。"""
        from app import dca_distributed as dist
        conn = FakeConn(lambda q, p: {"rowcount": 0})
        assert dist.mark_chunk_failed(conn, 7, "w", attempts=1,
                                      error="x") is False


class TestSupervisorPollTolerance:
    def test_poll_transient_error_tolerated(self, monkeypatch):
        """监督轮询瞬态 PG 异常在容忍窗口内不中止整场（run 202 死亡模式
        修复锚）：首拍抛 OperationalError → 次拍恢复 → 正常完成。"""
        from app import dca_backtest as mod
        import app.dca_distributed as dist
        import psycopg
        monkeypatch.setattr(dist, "begin_run", lambda c, rk: None)
        monkeypatch.setattr(dist, "enqueue_chunks",
                            lambda c, rk, rows: len(rows))
        monkeypatch.setattr(dist, "requeue_stale",
                            lambda c, rk: {"requeued": 0, "failed": 0})
        monkeypatch.setattr(dist, "cancel_run", lambda c, rk: 0)
        calls = {"n": 0}

        def flaky_summary(conn_, run_key=None, engine=None):
            calls["n"] += 1
            if calls["n"] == 1:
                raise psycopg.OperationalError("connection timeout expired")
            return {"done": (2, 2), "queued": (0, 0), "running": (0, 0)}

        monkeypatch.setattr(dist, "queue_summary", flaky_summary)
        monkeypatch.setattr(mod, "_DISTRIBUTED_POLL_SECONDS", 0.01)
        monkeypatch.setattr(mod, "_local_queue_consumer",
                            lambda dsn, engine, poll_seconds=2.0: 1)
        _patch_connect(monkeypatch, mod, FakeConn())
        args = [(DEAD_DSN, ("a",), 90, None, None, "e", ("amount",)),
                (DEAD_DSN, ("b",), 90, None, None, "e", ("amount",))]
        out = mod._run_chunk_tasks_distributed(
            "rk-tol", args, 1, total_funds=2, log=lambda *a, **k: None)
        assert out["chunks"] == 2        # 瞬断后整场完成而非废弃

    def test_poll_exhausted_tolerance_aborts(self, monkeypatch):
        """连续失败超过容忍窗口 → 放弃重试抛出（不无限挂死）。"""
        from app import dca_backtest as mod
        import app.dca_distributed as dist
        import psycopg
        monkeypatch.setattr(dist, "begin_run", lambda c, rk: None)
        monkeypatch.setattr(dist, "enqueue_chunks",
                            lambda c, rk, rows: len(rows))
        monkeypatch.setattr(dist, "requeue_stale",
                            lambda c, rk: {"requeued": 0, "failed": 0})
        monkeypatch.setattr(dist, "cancel_run", lambda c, rk: 0)
        monkeypatch.setattr(dist, "queue_summary",
                            lambda conn_, run_key=None, engine=None:
                            (_ for _ in ()).throw(
                                psycopg.OperationalError("down")))
        monkeypatch.setattr(mod, "_DISTRIBUTED_POLL_SECONDS", 0.01)
        monkeypatch.setattr(mod, "_POLL_TOLERANCE", 2)
        monkeypatch.setattr(mod, "_local_queue_consumer",
                            lambda dsn, engine, poll_seconds=2.0: 0)
        _patch_connect(monkeypatch, mod, FakeConn())
        args = [(DEAD_DSN, ("a",), 90, None, None, "e", ("amount",))]
        with pytest.raises(psycopg.OperationalError):
            mod._run_chunk_tasks_distributed(
                "rk-x", args, 1, total_funds=1, log=lambda *a, **k: None)


class TestStoreChunkShapes:
    def test_store_chunk_and_done_single_transaction(self):
        """写暂存 + 标完成同事务；标完成命中 0 行抛 ChunkLostError 且随
        事务回滚（晚到结果绝不污染）。"""
        from app import dca_distributed as dist
        tp_row = {c: None for c in dca_store._TP_COLS}
        tp_row.update({"tp": 0.2, "method": "amount", "code": "000001",
                       "name": "x", "alive": False})
        conn = FakeConn(lambda q, p: {"one": (0,), "rowcount": 0}
                        if "status = 'done'" in q else {})
        with pytest.raises(dist.ChunkLostError):
            dist.store_chunk_and_done(conn, "rk", 7, "w",
                                      [tp_row], [], [], [])
        assert conn.transactions[-1] == "rollback"   # 同事务回滚
        # 命中 1 行：提交且四暂存 DELETE 先行（重试幂等）
        conn2 = FakeConn(lambda q, p: {"one": (1,), "rowcount": 1}
                         if "status = 'done'" in q else {})
        rounds = tuple([None] * 13)
        dist.store_chunk_and_done(conn2, "rk", 7, "w", [tp_row],
                                  [rounds], [], [])
        assert conn2.transactions[-1] == "commit"
        deletes = [q for q, _ in conn2.executed
                   if q.startswith("DELETE FROM")]
        assert len(deletes) == 4      # 四张暂存表按 chunk_id 清旧行


# ===== 暂存合并 SQL 形状（与 dca_store.merge_* 逐语义对齐锚） =====


class TestMergeFromStgShapes:
    def test_method_replace_and_gap_recalc(self):
        from app import dca_distributed as dist
        conn = FakeConn()
        dist.merge_tp_rows_method_stg(conn, "rk", "amount")
        q1, q2 = conn.executed[0][0], conn.executed[1][0]
        assert q1 == "DELETE FROM fund_dca_tp_result WHERE method = %s"
        assert "INSERT INTO fund_dca_tp_result" in q2
        assert "FROM fund_dca_tp_result_stg" in q2
        assert "run_key = %s AND method = %s" in q2
        # 列清单与 _TP_COLS 逐位一致（防漂移锚）
        cols = q2.split("(", 1)[1].split(")", 1)[0]
        assert cols == ", ".join(dca_store._TP_COLS)

    def test_rounds_method_replace_includes_gap_sql(self):
        from app import dca_distributed as dist
        conn = FakeConn()
        dist.merge_tp_rounds_method_stg(conn, "rk", "amount")
        queries = [q for q, _ in conn.executed]
        assert queries[0] == "DELETE FROM fund_dca_tp_rounds WHERE method = %s"
        assert any("FROM fund_dca_tp_rounds_stg" in q for q in queries)
        assert dca_store._RESET_GAP_TP_METHOD in queries
        assert dca_store._APPLY_GAP_TP_METHOD in queries

    def test_rows_by_codes_with_meta(self):
        """脏路径：code 范围 DELETE + INSERT SELECT + meta upsert。"""
        from app import dca_distributed as dist
        conn = FakeConn()
        dist.merge_tp_rows_stg(conn, "rk", ["a", "b"], fund_count=5,
                               params={"engine": "vT"})
        q1, q2, q3 = (e[0] for e in conn.executed[:3])
        assert "DELETE FROM fund_dca_tp_result WHERE code = ANY(%s)" in q1
        assert "FROM fund_dca_tp_result_stg" in q2
        assert "run_key = %s" in q2
        assert "fund_dca_tp_meta" in q3

    def test_rounds_by_codes_coded_gap(self):
        from app import dca_distributed as dist
        conn = FakeConn()
        dist.merge_tp_rounds_stg(conn, "rk", ["a"])
        queries = [q for q, _ in conn.executed]
        assert "DELETE FROM fund_dca_tp_rounds WHERE code = ANY(%s)" \
            in queries[0]
        assert dca_store._RESET_GAP_TP_CODED in queries
        assert dca_store._APPLY_GAP_TP_CODED in queries

    def test_timing_stg_on_conflict_and_not_alive_cleanup(self):
        """时机：先清已不在市行 + ON CONFLICT 原地更新（2026-11-30 生产
        事故形态防线）+ computed_at 统一刷。"""
        from app import dca_distributed as dist
        conn = FakeConn()
        dist.merge_timing_stg(conn, "rk", computed_at="2024-02-24")
        queries = [q for q, _ in conn.executed]
        assert any("NOT EXISTS" in q and "r.alive" in q for q in queries)
        ins = next(q for q in queries
                   if q.startswith("INSERT INTO fund_dip_timing"))
        assert "FROM fund_dip_timing_stg WHERE run_key = %s" in ins
        assert "ON CONFLICT (code) DO UPDATE SET" in ins
        assert any(q.startswith("UPDATE fund_dip_timing SET computed_at")
                   for q in queries)

    def test_risk_stg_backfill(self):
        from app import dca_distributed as dist
        conn = FakeConn()
        dist.merge_risk_stg(conn, "rk")
        queries = [q for q, _ in conn.executed]
        assert any("DELETE FROM fund_risk_metrics WHERE code IN "
                   "(SELECT code FROM fund_risk_metrics_stg" in q
                   for q in queries)
        assert any(q.startswith("INSERT") and "FROM fund_risk_metrics_stg"
                   in q for q in queries)
        assert dca_store._RISK_SCORE_BACKFILL in queries

    def test_stg_stats_with_and_without_method(self):
        from app import dca_distributed as dist

        def resp(q, p):
            if "count(*)" in q:
                return {"one": (3,)}
            return {"one": ("2024-02-24",)}

        conn = FakeConn(resp)
        out = dist.stg_stats(conn, "rk")
        assert out["rounds"] == 3 and out["window_end"] == "2024-02-24"
        assert all(len(p) == 1 for _, p in conn.executed)
        conn2 = FakeConn(resp)
        out2 = dist.stg_stats(conn2, "rk", "amount")
        # result/rounds/window_end 带 method 过滤；timing/risk 暂存表无
        # method 列，恒按 run 域单参数
        assert " AND method = %s" in conn2.executed[0][0]
        param_lens = [len(p) for _, p in conn2.executed]
        assert param_lens == [2, 2, 1, 1, 2]

    def test_stg_result_ddl_follows_tp_cols(self):
        """防漂移锚：结果暂存表 DDL 列清单由 _TP_COLS 构建——结果列扩列
        （如三十二轮加已落袋三列）时暂存自动跟随，双清单永不漂移。"""
        from app import dca_distributed as dist
        ddl = dist._stg_result_ddl()
        for col in dca_store._TP_COLS:
            assert f"  {col} " in ddl, f"暂存 DDL 缺列 {col}"
        assert "UNLOGGED" in ddl
        for key in ("run_key", "chunk_id"):
            assert f"{key} " in ddl


# ===== 引擎分支：缺省关 / 开启+多块 / 开启+单块 =====


def _stub_engine_common(monkeypatch, mod):
    """引擎函数共同打桩：指纹/引擎串（vOLD≠vTEST 保证走重算分支）。"""
    fps = {"000001": _fp(), "000002": _fp(s_unit="3.2")}
    monkeypatch.setattr(mod, "engine_version", lambda *a: "vTEST")
    monkeypatch.setattr(mod, "load_input_fingerprints", lambda conn: fps)
    monkeypatch.setattr(dca_store, "load_fingerprints",
                        lambda conn: (fps, "vOLD"))
    return fps


class TestEngineDistBranch:
    def test_off_default_uses_local_path(self, monkeypatch):
        """缺省关闭：分布分支不可触达，派发走 _run_chunk_tasks（既有行为）。"""
        from app import dca_backtest as mod
        monkeypatch.delenv("BACKTEST_DISTRIBUTED", raising=False)
        monkeypatch.setenv("BACKTEST_CHUNK_SIZE", "1")
        _stub_engine_common(monkeypatch, mod)
        monkeypatch.setattr(mod, "_load_codes",
                            lambda conn: ["000001", "000002"])

        def boom(*a, **k):
            raise AssertionError("分布式分支在关闭状态被触达")

        monkeypatch.setattr(mod, "_run_chunk_tasks_distributed", boom)
        called = {"n": 0}

        def fake_dispatch(args, workers, on_done=None):
            called["n"] += 1
            return [([], [], [], []) for _ in args]

        monkeypatch.setattr(mod, "_run_chunk_tasks", fake_dispatch)
        _patch_connect(monkeypatch, mod,
                       FakeConn(lambda q, p: {"one": ("2024-02-24",)}))
        tp_rows, tp_rounds, stats = mod.run_full_backtest_tp_method(
            DEAD_DSN, "amount")
        assert called["n"] == 1 and stats.get("distributed") is None
        assert "run_key" not in stats

    def test_on_multi_chunk_goes_distributed(self, monkeypatch):
        """开启 + ≥2 块：走分布式派发，stats 带 run_key/distributed，行列表
        为空（行在暂存），window_end 取自 stg_stats。"""
        from app import dca_backtest as mod
        import app.dca_distributed as dist
        monkeypatch.setenv("BACKTEST_DISTRIBUTED", "1")
        monkeypatch.setenv("BACKTEST_CHUNK_SIZE", "1")
        _stub_engine_common(monkeypatch, mod)
        monkeypatch.setattr(mod, "_load_codes",
                            lambda conn: ["000001", "000002"])
        captured = {}

        def fake_dist_dispatch(run_key, args, workers, *, total_funds,
                               progress=None, log=print):
            captured.update({"run_key": run_key, "n_args": len(args),
                             "workers": workers,
                             "total_funds": total_funds})
            return {"chunks": len(args), "done_local": 0}

        monkeypatch.setattr(mod, "_run_chunk_tasks_distributed",
                            fake_dist_dispatch)
        monkeypatch.setattr(dist, "stg_stats",
                            lambda conn, rk, method=None:
                            {"results": 2, "rounds": 5, "timing": 1,
                             "risk": 1, "window_end": "2024-02-24"})
        _patch_connect(monkeypatch, mod,
                       FakeConn(lambda q, p: {"one": ("2024-02-24",)}))
        tp_rows, tp_rounds, stats = mod.run_full_backtest_tp_method(
            DEAD_DSN, "amount")
        assert tp_rows == [] and tp_rounds == []
        assert stats["distributed"] is True
        assert stats["run_key"] == captured["run_key"]
        assert stats["tp_round_count"] == 5
        assert stats["window_end"] == "2024-02-24"
        assert stats["fund_count"] == 2
        assert captured["n_args"] == 2 and captured["total_funds"] == 2
        assert captured["run_key"].startswith("method-amount-")

    def test_on_single_chunk_falls_back_local(self, monkeypatch):
        """开启 + 单块：len(args)>1 门槛退化本地（派发开销不划算，与
        _run_chunk_tasks 单块内联同语义）。"""
        from app import dca_backtest as mod
        monkeypatch.setenv("BACKTEST_DISTRIBUTED", "1")
        monkeypatch.setenv("BACKTEST_CHUNK_SIZE", "250")   # 2 只 → 1 块
        _stub_engine_common(monkeypatch, mod)
        monkeypatch.setattr(mod, "_load_codes",
                            lambda conn: ["000001", "000002"])

        def boom(*a, **k):
            raise AssertionError("单块不应走分布式派发")

        monkeypatch.setattr(mod, "_run_chunk_tasks_distributed", boom)
        monkeypatch.setattr(mod, "_run_chunk_tasks",
                            lambda args, workers, on_done=None:
                            [([], [], [], []) for _ in args])
        _patch_connect(monkeypatch, mod,
                       FakeConn(lambda q, p: {"one": ("2024-02-24",)}))
        _, _, stats = mod.run_full_backtest_tp_method(DEAD_DSN, "amount")
        assert stats.get("distributed") is None

    def test_dirty_on_goes_distributed(self, monkeypatch):
        """脏路径开启：run_key 前缀 dirty-，stats 带暂存行数，行列表为空。"""
        from app import dca_backtest as mod
        import app.dca_distributed as dist
        monkeypatch.setenv("BACKTEST_DISTRIBUTED", "1")
        monkeypatch.setenv("BACKTEST_CHUNK_SIZE", "1")
        _stub_engine_common(monkeypatch, mod)
        captured = {}

        def fake_dist_dispatch(run_key, args, workers, *, total_funds,
                               progress=None, log=print):
            captured.update({"run_key": run_key, "n_args": len(args)})
            return {"chunks": len(args), "done_local": 0}

        monkeypatch.setattr(mod, "_run_chunk_tasks_distributed",
                            fake_dist_dispatch)
        monkeypatch.setattr(dist, "stg_stats",
                            lambda conn, rk, method=None:
                            {"results": 2, "rounds": 9, "timing": 2,
                             "risk": 2, "window_end": "2024-02-24"})
        _patch_connect(monkeypatch, mod, FakeConn())
        out = mod.run_full_backtest_tp_dirty(DEAD_DSN)
        tp_rows, tp_rounds, timing_rows, risk_rows, stats, _fps = out
        assert tp_rows == [] and tp_rounds == []
        assert timing_rows == [] and risk_rows == []
        assert stats["distributed"] is True
        assert captured["run_key"].startswith("dirty-")
        assert stats["tp_round_count"] == 9
        assert stats["timing_count"] == 2 and stats["risk_count"] == 2


# ===== 消费者与派发器 =====


class TestConsumerAndDispatcher:
    def test_run_chunk_and_store_passes_chunk_fields(self, monkeypatch):
        """run_chunk_and_store：认领 dict 字段按位传核心，结果交暂存写入。"""
        from app import dca_backtest as mod
        import app.dca_distributed as dist
        chunk = _chunk()
        captured = {}

        def fake_core(dsn, codes, span, cutoff, computed_at, end_ts,
                      methods):
            captured["core"] = (dsn, tuple(codes), span, cutoff, computed_at,
                                end_ts, tuple(methods))
            return ([{"k": 1}], [("r", 1)], [("t", 1)], [("s", 1)])

        def fake_store(conn, run_key, chunk_id, worker_id, tp, rounds,
                       timing, risk):
            captured["store"] = (run_key, chunk_id, worker_id, len(tp),
                                 len(rounds), len(timing), len(risk))

        monkeypatch.setattr(mod, "_backtest_chunk_core", fake_core)
        monkeypatch.setattr(dist, "store_chunk_and_done", fake_store)
        _patch_connect(monkeypatch, mod, FakeConn())
        mod.run_chunk_and_store(DEAD_DSN, chunk, "w1")
        assert captured["core"] == (DEAD_DSN, ("000001",), 90, None, None,
                                    "e", ("amount",))
        assert captured["store"] == ("rk", 1, "w1", 1, 1, 1, 1)

    def test_local_consumer_exits_when_queue_empty(self, monkeypatch):
        """消费者：首块完成 → 队列清空（queued=0 且 running=0）→ 退出返回
        完成块数。"""
        from app import dca_backtest as mod
        import app.dca_distributed as dist
        calls = {"claim": 0, "stored": 0}

        def fake_claim(conn, worker_id, engine):
            calls["claim"] += 1
            return _chunk() if calls["claim"] == 1 else None

        monkeypatch.setattr(dist, "claim_chunk", fake_claim)
        monkeypatch.setattr(dist, "queue_summary",
                            lambda conn, run_key=None, engine=None:
                            {"done": (1, 1)})       # queued/running 皆 0

        def fake_store_chunk(dsn, ch, worker_id):
            calls["stored"] += 1

        monkeypatch.setattr(mod, "run_chunk_and_store", fake_store_chunk)
        _patch_connect(monkeypatch, mod, FakeConn())
        n = mod._local_queue_consumer(DEAD_DSN, "vT", poll_seconds=0.01)
        assert n == 1 and calls["stored"] == 1

    def test_local_consumer_waits_while_remote_running(self, monkeypatch):
        """穿透路径回归锚（2026-12-02 五轮金丝雀终点线炸场根因）：认领为空
        但仍有 running 块（远端在算）→ 等待重试而非拿 chunk=None 穿透进
        计算；远端完成后继续领块到队列清空。"""
        from app import dca_backtest as mod
        import app.dca_distributed as dist
        state = {"claims": 0}
        chunks = [_chunk(chunk_id=1, code="000001"), _chunk(chunk_id=2, code="000002")]

        def fake_claim(conn, worker_id, engine):
            state["claims"] += 1
            if state["claims"] in (1, 3):
                return chunks[0] if state["claims"] == 1 else chunks[1]
            return None                      # 第 2 次：空但 remote running
        monkeypatch.setattr(dist, "claim_chunk", fake_claim)
        summaries = iter([
            {"done": (0, 0), "running": (1, 250)},   # 第 2 次认领空→等待
            {"done": (1, 250), "running": (0, 0)},   # 第 4 次认领空→退出
        ])
        monkeypatch.setattr(dist, "queue_summary",
                            lambda conn, run_key=None, engine=None:
                            next(summaries))
        monkeypatch.setattr(mod, "run_chunk_and_store",
                            lambda dsn, ch, wid: None)
        _patch_connect(monkeypatch, mod, FakeConn())
        n = mod._local_queue_consumer(DEAD_DSN, "vT", poll_seconds=0.01)
        assert n == 2                        # 等待后继续领到第 2 块

    def test_local_consumer_silent_on_chunk_lost(self, monkeypatch):
        """ChunkLostError（块被重派他手）：静默转下一块，不计失败不崩。"""
        from app import dca_backtest as mod
        import app.dca_distributed as dist
        state = {"claimed": False}

        def fake_claim(conn, worker_id, engine):
            if state["claimed"]:
                return None
            return _chunk(attempts=2)

        monkeypatch.setattr(dist, "claim_chunk", fake_claim)
        monkeypatch.setattr(dist, "queue_summary",
                            lambda conn, run_key=None, engine=None:
                            {"done": (1, 1)})

        def fake_store_chunk(dsn, ch, worker_id):
            state["claimed"] = True
            raise dist.ChunkLostError("chunk 已易主")

        monkeypatch.setattr(mod, "run_chunk_and_store", fake_store_chunk)
        _patch_connect(monkeypatch, mod, FakeConn())
        n = mod._local_queue_consumer(DEAD_DSN, "vT", poll_seconds=0.01)
        assert n == 0                       # 未计完成但不崩

    def test_dispatcher_inline_worker_and_supervise(self, monkeypatch):
        """派发器（workers=1 内联路径，离线可跑）：入队→监督轮询→全部 done
        退出；进度按 done 基金数上报。"""
        from app import dca_backtest as mod
        import app.dca_distributed as dist
        progress_events: list = []

        monkeypatch.setattr(dist, "begin_run", lambda c, rk: None)
        monkeypatch.setattr(dist, "enqueue_chunks",
                            lambda c, rk, rows: len(rows))
        monkeypatch.setattr(dist, "requeue_stale",
                            lambda c, rk: {"requeued": 1, "failed": 0})
        monkeypatch.setattr(dist, "cancel_run", lambda c, rk: 0)

        summaries = iter([
            {"done": (0, 0), "queued": (2, 2), "running": (0, 0)},
            {"done": (1, 1), "queued": (1, 1), "running": (0, 0)},
            {"done": (2, 2), "queued": (0, 0), "running": (0, 0)},
        ])
        monkeypatch.setattr(dist, "queue_summary",
                            lambda conn, run_key=None, engine=None:
                            next(summaries))
        monkeypatch.setattr(mod, "_DISTRIBUTED_POLL_SECONDS", 0.01)
        monkeypatch.setattr(mod, "_local_queue_consumer",
                            lambda dsn, engine, poll_seconds=2.0: 1)
        _patch_connect(monkeypatch, mod, FakeConn())
        args = [(DEAD_DSN, ("a",), 90, None, None, "e", ("amount",)),
                (DEAD_DSN, ("b",), 90, None, None, "e", ("amount",))]
        out = mod._run_chunk_tasks_distributed(
            "rk-t", args, 1, total_funds=2,
            progress=lambda d, t: progress_events.append((d, t)),
            log=lambda *a, **k: None)
        assert out["chunks"] == 2 and out["done_local"] == 1
        # 首拍报 (0, total) 基线，其后按完成基金数上报（与本地 on_done 通道同语义）
        assert progress_events == [(0, 2), (1, 2), (2, 2)]

    def test_dispatcher_raises_on_terminal_failure(self, monkeypatch):
        """终败裁决：failed>0 → 取消余块 + RuntimeError（不合并，同本地
        失败语义）。"""
        from app import dca_backtest as mod
        import app.dca_distributed as dist
        monkeypatch.setattr(dist, "begin_run", lambda c, rk: None)
        monkeypatch.setattr(dist, "enqueue_chunks",
                            lambda c, rk, rows: len(rows))
        monkeypatch.setattr(dist, "requeue_stale",
                            lambda c, rk: {"requeued": 0, "failed": 1})
        canceled = {"rk": None}

        def fake_cancel(conn_, rk):
            canceled["rk"] = rk
            return 1
        monkeypatch.setattr(dist, "cancel_run", fake_cancel)
        monkeypatch.setattr(dist, "queue_summary",
                            lambda conn_, run_key=None, engine=None:
                            {"done": (0, 0), "failed": (1, 1),
                             "queued": (1, 1)})
        monkeypatch.setattr(mod, "_DISTRIBUTED_POLL_SECONDS", 0.01)
        monkeypatch.setattr(mod, "_local_queue_consumer",
                            lambda dsn, engine, poll_seconds=2.0: 0)
        _patch_connect(monkeypatch, mod, FakeConn())
        args = [(DEAD_DSN, ("a",), 90, None, None, "e", ("amount",)),
                (DEAD_DSN, ("b",), 90, None, None, "e", ("amount",))]
        with pytest.raises(RuntimeError, match="终败"):
            mod._run_chunk_tasks_distributed(
                "rk-f", args, 1, total_funds=2, log=lambda *a, **k: None)
        assert canceled["rk"] == "rk-f"     # 余块已取消（消费者得以及时退出）


# ===== startup 清单注册（教训 2/3：新表必须进启动兜底） =====


class TestStartupRegistration:
    def test_queue_schema_registered(self):
        """启动清单含「回测分片队列与暂存表」且指向 dca_distributed.ensure_schema。"""
        import inspect
        from app import dca_distributed as dist, startup
        assert callable(dist.ensure_schema)
        src = inspect.getsource(startup.run_schema_inits)
        assert "回测分片队列与暂存表" in src
        assert "dca_distributed.ensure_schema" in src
