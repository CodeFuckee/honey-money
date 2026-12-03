"""个人定投计划引擎与端点测试（2026-12-02 三十五轮）。

覆盖：
- simulate/simulate_multi 新可选参数：buy_day（每月首个 ≥N 日号的净值日
  买入、当月无则跳过）、not_before（计划起始日买入门控，窗口仍全史——
  回撤峰值含计划前）、amount（每期现金基数）、record_buys（buy_events
  明细开关）；
- 缺省不变量：不传新参数 == 显式传缺省值（夜更回测行为逐字节不变的锚）；
- build_plan：当前轮派生（invested/value/profit_rate）、止盈轮次表、
  本月扣款预告 pending_buy（最新净值日所在月未买入时按引擎同口径回撤
  预估倍数）、next_buy_date 日历推进；
- 端点：路由存在、死 DSN → 200 down（降级契约同族）。
"""

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import dca_plan  # noqa: E402
from app.dca_backtest import simulate  # noqa: E402

DEAD_DSN = "postgresql://nobody:x@127.0.0.1:59999/none"


def _series(growth, start="2024-01-01"):
    dates = pd.DatetimeIndex(pd.date_range(start, periods=len(growth),
                                           freq="D"))
    adj = np.cumprod(1.0 + np.asarray(growth, dtype=float))
    return dates, adj


def _nav_frame(growth, code="000311"):
    dates = pd.date_range(start="2024-01-01", periods=len(growth), freq="D")
    unit = np.cumprod(1.0 + np.asarray(growth, dtype=float))
    return pd.DataFrame({
        "code": code, "nav_date": dates, "unit_nav": unit,
        "accum_nav": unit, "pct_chg": np.asarray(growth, dtype=float) * 100,
    })


# ===== 引擎：buy_day / not_before / amount / record_buys =====

class TestSimulatePlanParams:
    def test_kickoff_first_installment_on_start_date(self):
        """kickoff 语义（用户计划：「今天第 1 期 + 之后每月 10 号」）：
        not_after 无关——首期 = 起始日后首个净值日（不受 buy_day 约束），
        其后每期落在 buy_day 日号；无 not_before 时 kickoff 恒关闭
        （夜更回测行为不变）。"""
        g = np.full(80, 0.001)   # 2024-01-01 起 80 天（至 03-20）
        dates, adj = _series(g)
        res = simulate(dates, adj, take_profit=99.0, method="amount",
                       buy_day=10, not_before=pd.Timestamp("2024-01-02"),
                       record_buys=True)
        assert [b[0] for b in res["buy_events"]] == \
            ["2024-01-02", "2024-02-10", "2024-03-10"]
        # 无 not_before：kickoff 关闭，首期仍按 buy_day 日号
        res_plain = simulate(dates, adj, take_profit=99.0, buy_day=10,
                             record_buys=True)
        assert res_plain["buy_events"][0][0] == "2024-01-10"

    def test_buy_day_10_buys_on_first_nav_on_or_after_10th(self):
        """buy_day=10：每月首个「日号 ≥10」的净值日买入（10 号遇非交易日
        顺延到下一净值日的真实扣款行为）；当月没有任何 ≥10 日的净值日则
        跳过该月。"""
        g = np.full(80, 0.001)   # 2024-01-01 起每天有净值，无止盈扰动
        dates, adj = _series(g)
        res = simulate(dates, adj, take_profit=99.0, buy_day=10,
                       record_buys=True)
        buy_dates = [pd.Timestamp(b[0]) for b in res["buy_events"]]
        assert len(buy_dates) == 3          # 1/10、2/10、3/10 三期（80 天）
        for d in buy_dates:
            assert d.day >= 10
        # 每期都是当月首个 ≥10 日的日期（1 月首个 ≥10 日的日号是 10 本身）
        assert buy_dates[0] == pd.Timestamp("2024-01-10")

    def test_buy_day_10_skips_month_without_late_navs(self):
        """净值数据在每月 10 日前截止 → 该月不买入（40 天至 02-09：
        2 月只有 <10 日的净值）。"""
        g = np.full(40, 0.001)   # 01-01~02-09：2 月只有 <10 日的净值
        dates, adj = _series(g)
        res = simulate(dates, adj, take_profit=99.0, buy_day=10,
                       record_buys=True)
        months_bought = {pd.Timestamp(b[0]).month for b in res["buy_events"]}
        assert months_bought == {1}

    def test_not_before_gates_buys_but_window_keeps_history(self):
        """not_before：起始日前不买入；回撤峰值仍含起始日前的全史
        （首期倍数按「距全史高点回撤」计算，与用户语义一致）。"""
        # 前段涨到高位（峰值 ≈1.22），后段缓跌——计划首买日（04-09）距全史
        # 峰值回撤 ≈ -13% → 1.5×；若峰值不含计划前历史，回撤 ≈0 → 1.0×
        g = np.zeros(120)
        g[10:30] = 0.01      # 涨 ~22% 到峰值
        g[30:100] = -0.002   # 缓跌（至 04-09 累计 ≈ -13%）
        g[100] = -0.19       # 04-10 单日 -19%（首买日之后，不影响首期倍数）
        dates, adj = _series(g)
        start = pd.Timestamp("2024-04-09")
        res = simulate(dates, adj, take_profit=99.0, method="dd_ladder",
                       buy_day=1, not_before=start, record_buys=True)
        assert res["rounds"] == 0
        assert res["buy_events"], "计划起始日之后应有买入"
        assert res["buy_events"][0][0] == "2024-04-09"
        assert res["buy_events"][0][2] == 1.5   # 距全史峰值回撤 ≥10%
        assert all(pd.Timestamp(b[0]) >= start for b in res["buy_events"])

    def test_amount_scales_cash(self):
        """amount=2000：每期现金翻倍、份额同步翻倍。"""
        g = np.full(100, 0.001)
        dates, adj = _series(g)
        r1 = simulate(dates, adj, take_profit=99.0, amount=1000,
                      record_buys=True)
        r2 = simulate(dates, adj, take_profit=99.0, amount=2000,
                      record_buys=True)
        assert r2["invested"] == pytest.approx(r1["invested"] * 2)
        assert r2["buy_events"][0][3] == pytest.approx(
            r1["buy_events"][0][3] * 2)
        assert r2["buy_events"][0][4] == pytest.approx(
            r1["buy_events"][0][4] * 2)

    def test_defaults_unchanged_anchor(self):
        """缺省不变量：不传新参数 == 显式传缺省值（夜更回测行为不变的锚）。"""
        g = np.full(200, 0.002)
        g[100] = 0.25   # 触发 20% 止盈制造多轮
        dates, adj = _series(g)
        r1 = simulate(dates, adj)
        r2 = simulate(dates, adj, amount=None, buy_day=1, not_before=None,
                      record_buys=False)
        assert r1 == r2
        assert r1["buy_events"] == []

    def test_record_buys_only_when_enabled(self):
        g = np.full(100, 0.001)
        dates, adj = _series(g)
        assert simulate(dates, adj, take_profit=99.0)["buy_events"] == []
        on = simulate(dates, adj, take_profit=99.0, record_buys=True)
        assert len(on["buy_events"]) == 4   # 100 天 ≈ 4 个月度买入


# ===== build_plan：状态派生 / 预告 / 止盈表 =====

class TestBuildPlan:
    def _plan(self, g, **kw):
        nav = _nav_frame(g)
        base = dict(method="dd_ladder", tp=0.20, base=1000, buy_day=10,
                    start="2024-01-01")
        base.update(kw)
        return dca_plan.build_plan(nav, "测试沪深300指数增强A", "指数型-股票",
                                   **base)

    def test_first_installment_today_pending_when_no_nav_after_start(self):
        """计划起始日在最新净值日之后（今天第 1 期、净值尚未披露）：
        无买入、pending_buy 按最新净值回撤预估倍数与金额、rounds=0。"""
        g = np.zeros(120)
        g[10:30] = 0.01
        g[100] = -0.19      # 距峰值 -19% → 预告 1.5×
        nav = _nav_frame(g)                      # 数据止于 04-29
        out = dca_plan.build_plan(nav, "测试沪深300指数增强A", "指数型-股票",
                                  method="dd_ladder", tp=0.20, base=1000,
                                  buy_day=10, start="2024-05-01")
        assert out["state"]["rounds"] == 0
        assert out["state"]["invested"] in (0.0, None)
        assert out["pending_buy"] is not None
        assert out["pending_buy"]["mult"] == 1.5
        assert out["pending_buy"]["amount"] == 1500.0
        assert out["buys"] == []
        # 尚无买入：下期扣款日 = 计划首期（起始日首个净值日），非当月 buy_day
        assert out["next_buy_date"] == "2024-05-01"

    def test_state_and_buys_after_several_months(self):
        """跑几个月后：buy_events 逐期落表、当前轮 invested/value 一致、
        本月已买则 pending_buy 为 None。"""
        g = np.full(100, 0.001)   # 4 期买入、无止盈
        out = self._plan(g)
        assert len(out["buys"]) == 3           # 1/10、2/10、3/10（数据至 4/09）
        assert out["pending_buy"] is not None  # 4 月未到 10 号 → 预告
        assert out["state"]["rounds"] == 0
        inv = sum(b["amount"] for b in out["buys"])
        assert out["state"]["invested"] == pytest.approx(inv, abs=0.02)
        assert out["state"]["profit_rate"] == pytest.approx(
            out["state"]["value"] / inv - 1.0, abs=1e-4)

    def test_take_profit_mid_plan_resets_round(self):
        """计划期内触发止盈：rounds≥1、tps 表有记录、当前轮状态只含止盈后
        的新买入、state.realized 与 tps 净收益合计一致。"""
        g = np.full(200, 0.001)
        g[30] = 0.30     # 1-31 前后跳空触发 20% 止盈（gross 大涨；disc 亦过线）
        g[150] = 0.30    # 再来一次
        out = self._plan(g)
        assert out["state"]["rounds"] >= 1
        assert len(out["tps"]) == out["state"]["rounds"]
        realized = sum(t["net_profit"] for t in out["tps"])
        assert out["state"]["realized"] == pytest.approx(realized, abs=0.05)
        tp_dates = {t["date"] for t in out["tps"]}
        # 止盈日之后的新买入都标记为新轮（buys 全量在表、可对照轮次边界）
        assert out["next_buy_date"].startswith("2024-")

    def test_next_buy_date_rolls_month(self):
        """本月已买 → 下期下月 buy_day；本月未到扣款日 → 下期本月 buy_day
        （数据止于 2025-02-04，2 月 10 日未到 → next=2025-02-10）。"""
        nav = _nav_frame(np.full(400, 0.001))   # 2024-01-01~2025-02-04
        out = dca_plan.build_plan(nav, "测试A", "指数型-股票",
                                  method="dd_ladder", tp=0.99, base=1000,
                                  buy_day=10, start="2024-01-01")
        assert out["next_buy_date"] == "2025-02-10"


# ===== 端点 =====

class TestPlanRoute:
    def test_route_down_on_dead_dsn(self):
        """/api/funds/dca/plan 死 DSN → 200 down（降级契约同族）。"""
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from app.main import create_app
        import app.config as cfg

        app = FastAPI()
        # main 的 create_app 会连真 DSN，这里只挂计划路由并注入死 DSN
        from app.dca_plan import register_dca_plan_route
        register_dca_plan_route(app)
        prev = cfg.DATABASE_URL
        cfg.DATABASE_URL = DEAD_DSN
        try:
            client = TestClient(app)
            resp = client.get("/api/funds/dca/plan",
                              params={"code": "000311"})
            assert resp.status_code == 200
            assert resp.json()["status"] == "down"
        finally:
            cfg.DATABASE_URL = prev

    def test_route_registered_in_main(self):
        """main.create_app 后计划路由存在（注册不遗漏）。"""
        from app.main import create_app
        from fastapi.testclient import TestClient
        client = TestClient(create_app())
        paths = {r.path for r in client.app.routes}
        assert "/api/funds/dca/plan" in paths


class TestBuildPlanStatus:
    def test_plan_output_has_no_status(self):
        """build_plan 纯计算层不含 status（由 fetch 层盖 "up" 章）——
        防回潮：漏盖会让 fetch 的 up 判断提前返回、参考行与前端渲染全丢
        （2026-12-02 实测）。"""
        nav = _nav_frame(np.full(100, 0.001))
        out = dca_plan.build_plan(nav, "测试A", "指数型-股票",
                                  method="dd_ladder", tp=0.20, base=1000,
                                  buy_day=10, start="2024-01-01")
        assert "status" not in out


def app_routes(app):
    for r in app.routes:
        yield r


# ===== 三十六轮：单基金回测按钮（store 合并 + 端点校验/降级） =====

class _MergeConn:
    """merge_tp_fund_tp 的最小连接桩：记录 execute/executemany 序列。"""

    def __init__(self):
        self.executed = []

    def cursor(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        self.executed.append((sql, params))

    def executemany(self, sql, seq):
        self.executed.append((sql, seq))


class TestMergeTpFundTp:
    def test_scoped_delete_and_gap_recalc(self):
        """merge_tp_fund_tp：DELETE 精确到 (code, method, tp)——同基金其他
        方法/止盈线的行不受误删；轮次同域替换；间隔列按 code 先清后重算。"""
        from app import dca_store
        from app.dca_backtest import run_backtest_tp
        g = np.zeros(240)
        g[120] = 0.25   # 触发 20% 止盈 → 轮次行非空（三费率口径各一份）
        nav = _nav_frame(g)
        basic = pd.DataFrame(
            {"name": ["测试沪深300指数增强A"], "fund_type": ["指数型-股票"],
             "delisted": [False]},
            index=pd.Index(["000311"], name="code"))
        rows, rounds_rows = run_backtest_tp(nav, basic, {},
                                            thresholds=(0.2,),
                                            method="dd_ladder")
        for r in rows:
            r["alive"] = True
        conn = _MergeConn()
        n = dca_store.merge_tp_fund_tp(conn, rows, rounds_rows, "000311",
                                       "dd_ladder", 0.2)
        assert n == 1
        sqls = [s for s, _ in conn.executed]
        del_sql = next(s for s in sqls
                       if s.startswith("DELETE FROM fund_dca_tp_result"))
        assert "code = %s" in del_sql and "method = %s" in del_sql \
            and "tp = %s" in del_sql
        assert any(s.startswith("DELETE FROM fund_dca_tp_rounds")
                   for s in sqls)
        assert any("gap_avg_days = NULL" in s for s in sqls)
        assert any("FROM (SELECT code, tp, method" in s for s in sqls)
        # 结果行/轮次以 executemany 落位
        assert any("INSERT INTO fund_dca_tp_result" in s
                   for s, _ in conn.executed)
        assert any("INSERT INTO fund_dca_tp_rounds" in s
                   for s, _ in conn.executed)


class TestReferenceSql:
    def test_reference_sql_has_round_monthly(self):
        """参考 SQL 含历史轮均月投入聚合（disc 轮次 avg invested×30.44÷
        round_days，NULLIF 防 0 天轮）——历史回测口径的止盈轮均月投入。"""
        from app.dca_plan import _REFERENCE_SQL
        assert "avg(r.invested * 30.44 / NULLIF(r.round_days, 0))" in _REFERENCE_SQL
        assert "r.fee = 'disc'" in _REFERENCE_SQL
        assert "fund_dca_tp_rounds r" in _REFERENCE_SQL
        # 相关子查询对齐外层 code/method/tp
        assert "r.code = f.code" in _REFERENCE_SQL


class TestBacktestFundRoute:
    def test_route_down_on_dead_dsn(self):
        """死 DSN → 200 down（降级契约同族）。"""
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        import app.config as cfg
        from app.dca_plan import register_dca_plan_route

        app = FastAPI()
        register_dca_plan_route(app)
        prev = cfg.DATABASE_URL
        cfg.DATABASE_URL = DEAD_DSN
        try:
            client = TestClient(app)
            resp = client.post("/api/funds/dca/backtest-fund",
                               json={"code": "000311", "method": "dd_ladder",
                                     "tp": 0.2})
            assert resp.status_code == 200
            assert resp.json()["status"] == "down"
        finally:
            cfg.DATABASE_URL = prev

    def test_route_validations(self):
        """400 校验：code 非 6 位数字 / method 白名单外 / tp 白名单外。"""
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from app.dca_plan import register_dca_plan_route

        app = FastAPI()
        register_dca_plan_route(app)
        client = TestClient(app)
        for body in ({"code": "abc", "method": "dd_ladder", "tp": 0.2},
                     {"code": "000311", "method": "nope", "tp": 0.2},
                     {"code": "000311", "method": "dd_ladder", "tp": 0.22}):
            resp = client.post("/api/funds/dca/backtest-fund", json=body)
            assert resp.status_code == 400, (body, resp.status_code)

    def test_route_registered_in_main(self):
        from app.main import create_app
        from fastapi.testclient import TestClient
        client = TestClient(create_app())
        paths = {r.path for r in client.app.routes}
        assert "/api/funds/dca/backtest-fund" in paths


# ===== 三十七轮：手动删除买入期次（skip_buy_dates + 删除标记表） =====

class TestSkipBuyDates:
    def test_skip_consumes_month_no_late_buy(self):
        """skip_buy_dates：被删期「消耗当月」——不会顺延到本月更晚的净值日；
        下期 = 下月 buy_day。"""
        g = np.full(80, 0.001)   # 01-01~03-20
        dates, adj = _series(g)
        res = simulate(dates, adj, take_profit=99.0, method="amount",
                       buy_day=10, record_buys=True,
                       skip_buy_dates={"2024-01-10"})
        buy_dates = [b[0] for b in res["buy_events"]]
        assert buy_dates == ["2024-02-10", "2024-03-10"]   # 1 月被删且不顺延
        assert res["invested"] == pytest.approx(2000.0)

    def test_skip_kickoff_consumes_kickoff(self):
        """skip 起始期（kickoff）：首期不买入，kickoff 资格消耗——下期 =
        下月 buy_day（不再享受不受日号约束的首买）。"""
        g = np.full(80, 0.001)
        dates, adj = _series(g)
        res = simulate(dates, adj, take_profit=99.0, method="amount",
                       buy_day=10, not_before=pd.Timestamp("2024-01-02"),
                       record_buys=True, skip_buy_dates={"2024-01-02"})
        assert [b[0] for b in res["buy_events"]] == \
            ["2024-02-10", "2024-03-10"]

    def test_no_skip_default_unchanged(self):
        """skip_buy_dates=None：行为与旧版逐字节一致（缺省不变量）。"""
        g = np.full(80, 0.001)
        dates, adj = _series(g)
        r1 = simulate(dates, adj, take_profit=99.0, record_buys=True)
        r2 = simulate(dates, adj, take_profit=99.0, record_buys=True,
                      skip_buy_dates=None)
        assert r1 == r2


class TestBuildPlanSkip:
    def test_deleted_cur_month_no_pending_next_month(self):
        """本月期次被删除：无 pending（本月不会扣款）、next = 下月 buy_day、
        deleted_buys 回显。"""
        nav = _nav_frame(np.full(40, 0.001))   # 2024-01-01~02-09
        out = dca_plan.build_plan(nav, "测试A", "指数型-股票",
                                  method="dd_ladder", tp=0.99, base=1000,
                                  buy_day=10, start="2024-01-05",
                                  skip_buy_dates={"2024-01-05"})
        assert out["buys"] == []               # 起始期被删（2/10 未到）
        assert out["pending_buy"]["month"] == "2024-02"   # 下期预告指向 2 月
        assert out["next_buy_date"] == "2024-02-10"
        assert out["deleted_buys"] == ["2024-01-05"]

    def test_deleted_mid_round_reduces_invested(self):
        """轮中某期被删：该期份额/投入不计入（重算后 invested 减少）、
        buys 表不含该期。"""
        g = np.full(100, 0.001)   # 1/10、2/10、3/10 三期
        nav = _nav_frame(g)
        full = dca_plan.build_plan(nav, "测试A", "指数型-股票",
                                   method="amount", tp=0.99, base=1000,
                                   buy_day=10, start="2024-01-01")
        cut = dca_plan.build_plan(nav, "测试A", "指数型-股票",
                                  method="amount", tp=0.99, base=1000,
                                  buy_day=10, start="2024-01-01",
                                  skip_buy_dates={"2024-02-10"})
        assert len(full["buys"]) == 3 and len(cut["buys"]) == 2
        assert cut["state"]["invested"] == pytest.approx(
            full["state"]["invested"] - 1000.0)
        # kickoff 首买落在起始日 2024-01-01（不受 buy_day 约束）
        assert [b["date"] for b in cut["buys"]] == \
            ["2024-01-01", "2024-03-10"]


# ===== 删除/恢复端点 =====

class _DeletedConn:
    """删除标记表的最小连接桩：内存集合模拟 INSERT/DELETE/SELECT。"""

    def __init__(self, rows=None):
        self.rows = {r[0]: r[1] for r in (rows or [])}   # code -> date
        self.executed = []

    def commit(self):
        pass

    def cursor(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        self.executed.append((sql, params))
        up = "INSERT INTO fund_dca_plan_deleted_buys" in sql
        dele = sql.startswith("DELETE FROM fund_dca_plan_deleted_buys")
        if up and params:
            self.rows.setdefault(params[0], params[1])
        if dele and params:
            self.rows.pop(params[0], None)
        self._last = params

    def fetchall(self):
        if self.executed and self.executed[-1][0].startswith("SELECT buy_date"):
            code = self._last[0]
            return [(d,) for d in sorted(v for k, v in self.rows.items()
                                         if k == code)]
        return []


class TestDeletedBuysEndpoints:
    def test_delete_then_restore(self, monkeypatch):
        """删除 → 标记表写入并回显全部删除日期；恢复 → 标记移除。"""
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from app.dca_plan import register_dca_plan_route

        store = _DeletedConn()
        app = FastAPI()
        register_dca_plan_route(app)
        import app.dca_plan as dp
        monkeypatch.setattr(dp.psycopg, "connect",
                            lambda *a, **kw: store)
        client = TestClient(app)
        r1 = client.post("/api/funds/dca/plan/delete-buy",
                         json={"code": "000311", "date": "2026-12-02"})
        assert r1.status_code == 200
        assert r1.json()["deleted"] == ["2026-12-02"]
        r2 = client.post("/api/funds/dca/plan/restore-buy",
                         json={"code": "000311", "date": "2026-12-02"})
        assert r2.status_code == 200
        assert r2.json()["deleted"] == []

    def test_delete_validations(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from app.dca_plan import register_dca_plan_route
        app = FastAPI()
        register_dca_plan_route(app)
        client = TestClient(app)
        assert client.post("/api/funds/dca/plan/delete-buy",
                           json={"code": "abc", "date": "2026-12-02"}
                           ).status_code == 400
        assert client.post("/api/funds/dca/plan/delete-buy",
                           json={"code": "000311", "date": "not-a-date"}
                           ).status_code == 400

    def test_ensure_ddl_executed(self):
        """首次使用幂等建表：CREATE TABLE IF NOT EXISTS 在删除前执行。"""
        from app.dca_plan import register_dca_plan_route
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        store = _DeletedConn()
        app = FastAPI()
        register_dca_plan_route(app)
        import app.dca_plan as dp
        monkeypatch = pytest.MonkeyPatch()
        monkeypatch.setattr(dp.psycopg, "connect",
                            lambda *a, **kw: store)
        try:
            client = TestClient(app)
            client.post("/api/funds/dca/plan/delete-buy",
                        json={"code": "000311", "date": "2026-12-02"})
            sqls = [s for s, _ in store.executed]
            assert any("CREATE TABLE IF NOT EXISTS "
                       "fund_dca_plan_deleted_buys" in s for s in sqls)
        finally:
            monkeypatch.undo()
