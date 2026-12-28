"""个人定投计划引擎与端点测试（2026-12-02 三十五轮）。

覆盖：
- simulate/simulate_multi 新可选参数：buy_day（每月首个 ≥N 日号的净值日
  买入、当月无则跳过）、not_before（计划起始日买入门控，窗口仍全史——
  回撤峰值含计划前）、amount（每期现金基数）、record_buys（buy_events
  明细开关）；
- 缺省不变量：不传新参数 == 显式传缺省值（夜更回测行为逐字节不变的锚）；
- build_plan：当前轮派生（invested/value/profit_rate）、止盈轮次表、
  本月扣款预告 pending_buy（最新净值日所在月未买入时按引擎同口径回撤
  预估倍数）、下期扣款预估 next_buy（本月已消耗时，七十三轮）、
  next_buy_date 日历推进；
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

    def test_cur_market_value_is_pre_redeem_fee(self):
        """simulate 结果 cur_market_value = 期末持仓扣赎回费前市值（Σ份额×
        最新复权净值，与止盈触发线比较的左侧同一个量）；flows 末笔正现金流
        是 _net_redeem 扣赎回费后的清算净额，二者相差一个赎回费档；无持仓
        为 None（计划页「当前市值/当前浮盈」数据源，2026-12-23）。"""
        from app.dca_backtest import FeeSchedule, REDEEM_EQUITY
        g = np.full(100, 0.001)
        dates, adj = _series(g)
        fee = FeeSchedule(0.0015, REDEEM_EQUITY)
        res = simulate(dates, adj, fee, take_profit=99.0, buy_day=1,
                       record_buys=True)
        market = sum(b[4] for b in res["buy_events"]) * adj[-1]
        assert res["cur_market_value"] == pytest.approx(market, abs=0.01)
        # 期末各笔持有 8~99 天均落 0.5% 档：清算净额 = 市值 × (1 − 0.5%)
        assert res["flows"][-1][1] == pytest.approx(
            res["cur_market_value"] * (1.0 - 0.005), abs=0.02)
        assert res["cur_market_value"] > res["flows"][-1][1]
        # 无持仓（计划起始日晚于全部净值日）→ None
        empty = simulate(dates, adj, fee, take_profit=99.0, buy_day=1,
                         not_before=dates[-1] + pd.Timedelta(days=1))
        assert empty["cur_market_value"] is None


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

    def test_state_value_is_pre_redeem_fee_market_value(self):
        """复现 2026-12-23 用户实测：计划页「当前浮盈」比天天基金持有收益率
        低一档赎回费（生产 000311：页面 -1.41% vs 扣赎回费前 -0.92%）。
        state.value 须为扣赎回费前市值 = Σ份额 × 最新复权净值——与止盈
        触发线、页面「扣赎回费前」提示、天天基金持有收益同口径；原实现取
        flows 末笔正现金流（_net_redeem 扣赎回费后的净额），持有 7~365 天档
        浮盈被系统性低估 0.5pp、距止盈线虚大 0.5pp。"""
        g = np.full(100, 0.001)   # 3 期买入（1/10、2/10、3/10），持有均 <365 天 → 0.5% 档
        out = self._plan(g)
        adj_last = float(np.cumprod(1.0 + g)[-1])   # _nav_frame：复权净值 = 单位净值链
        gross = sum(b["shares"] for b in out["buys"]) * adj_last
        assert out["state"]["value"] == pytest.approx(gross, abs=0.02)
        inv = out["state"]["invested"]
        assert out["state"]["profit_rate"] == pytest.approx(
            gross / inv - 1.0, abs=1e-4)
        assert out["state"]["tp_gap"] == pytest.approx(
            out["plan"]["tp"] - out["state"]["profit_rate"], abs=1e-4)

    def test_state_value_pre_redeem_fee_in_round_after_take_profit(self):
        """止盈后重开的当前轮同样取扣赎回费前市值（上一轮清算净额已计入
        realized，不混入当前轮市值）。"""
        g = np.full(200, 0.001)
        g[30] = 0.30      # 1-31 触发 20% 止盈，2/10 起重开一轮
        out = self._plan(g)
        assert out["state"]["rounds"] >= 1
        last_tp = pd.Timestamp(out["state"]["last_tp"])
        adj_last = float(np.cumprod(1.0 + g)[-1])
        cur_shares = sum(b["shares"] for b in out["buys"]
                         if pd.Timestamp(b["date"]) > last_tp)
        assert cur_shares > 0
        assert out["state"]["value"] == pytest.approx(
            cur_shares * adj_last, abs=0.02)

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

    def test_next_buy_preview_when_month_consumed(self):
        """七十三轮：本月已消耗（pending_buy=None）→ next_buy 给「下期该买
        多少」参考——口径与 pending 一致、与引擎分派镜像（amount=base×mult、
        date=next_buy_date）；等额方式恒 1×；pending 在场时 next_buy=None
        不重复预告。"""
        g = np.full(105, 0.001)   # 数据至 2024-04-14：4/10 已买 → 本月已消耗
        out = self._plan(g, method="amount")
        assert out["pending_buy"] is None
        assert out["next_buy"]["date"] == "2024-05-10"
        assert out["next_buy"]["mult"] == 1.0           # 等额恒 1×（引擎同）
        assert out["next_buy"]["amount"] == pytest.approx(1000.0)
        assert out["next_buy"]["round_pr"] is None      # 非盈亏梯度方式不带浮盈口径
        assert -1.0 < out["next_buy"]["drawdown"] <= 0.0

        out = self._plan(g, method="dd_ladder")
        assert out["pending_buy"] is None
        assert out["next_buy"]["mult"] == 1.0           # 全程缓涨无回撤 → 1×
        assert out["next_buy"]["amount"] == pytest.approx(1000.0)
        assert out["next_buy"]["nav_date"] == "2024-04-14"

        out2 = self._plan(np.full(95, 0.001))           # 4 月未到 10 号 → 预告在场
        assert out2["pending_buy"] is not None
        assert out2["next_buy"] is None

    def test_mult_of_mirrors_engine_dispatch(self):
        """七十三轮：_mult_of 与 simulate 买入分派逐位镜像——回撤档/浮盈档
        优先/浮亏半边/等额等份额恒 1×/无持仓浮盈无定义落 1×。"""
        f = dca_plan._mult_of
        # 等额/等份额恒 1×
        assert f("amount", -0.25, 0.5, True) == 1.0
        assert f("share", None, None, False) == 1.0
        # 回撤梯度：dd ≤ 阈值取最深档；浮盈口径不参与
        assert f("dd_ladder", -0.05, 0.5, True) == 1.0
        assert f("dd_ladder", -0.15, None, False) == 1.5
        assert f("dd_ladder", -0.25, 0.5, True) == 2.0
        assert f("dd_ladder_deep", -0.25, 0.5, True) == 1.5
        assert f("profit_dd_ladder", -0.25, -0.5, True) == 1.5   # 深梯度 −25% → 1.5×
        # 盈亏阶梯：浮盈档 ≥ 阈值优先（pl_ladder_stop 浮盈 ≥0 即停投 mult=0）
        assert f("pl_ladder_stop", None, 0.02, True) == 0.0
        assert f("pl_ladder_stop", None, -0.05, True) == 1.0
        assert f("pl_ladder_stop", None, -0.15, True) == 1.5
        assert f("pl_ladder_stop", None, -0.25, True) == 2.0
        # 浮盈无定义（无持仓）→ 1×（引擎 invested=0 同口径）
        assert f("pl_ladder_stop", None, 0.02, False) == 1.0
        # pl_ladder_deep：加码半边深档 + 减码半边同 pl_ladder
        assert f("pl_ladder_deep", None, -0.25, True) == 1.5
        assert f("pl_ladder_deep", None, -0.35, True) == 2.0
        assert f("pl_ladder_deep", None, 0.10, True) == 0.5
        assert f("pl_ladder_deep", None, 0.25, True) == 0.0
        # pl_ladder 浮盈 ≥10% 减半、≥20% 停投
        assert f("pl_ladder", None, 0.15, True) == 0.5
        assert f("pl_ladder", None, 0.25, True) == 0.0
        assert f("pl_ladder", None, -0.15, True) == 1.5
        # profit_dd_ladder：浮盈档优先（≥ 取最高档）、未触发落深回撤档
        assert f("profit_dd_ladder", -0.25, 0.15, True) == 0.5
        assert f("profit_dd_ladder", -0.25, 0.25, True) == 0.25
        assert f("profit_dd_ladder", -0.25, 0.02, True) == 1.5    # 未触发浮盈档 → 落深回撤档

    def test_preview_profit_ladder_follows_round_pr(self):
        """build_plan 预告按盈亏梯度口径：缓涨期 pl_ladder_stop 浮盈 ≥0 →
        本期预告「停投」（mult=0、amount=None——按规则该月不扣款，无买入
        事件故 pending 一直在场、next_buy 不重复预告）；深跌期浮亏 ≥10% →
        加码档；无持仓首期浮盈无定义 → 1×；dd_ladder 不受浮盈口径影响。"""
        out = self._plan(np.full(105, 0.001), method="pl_ladder_stop")
        assert out["pending_buy"] is not None      # 4/10 按规则停投 → 无买入事件
        assert out["pending_buy"]["round_pr"] > 0
        assert out["pending_buy"]["mult"] == 0
        assert out["pending_buy"]["amount"] is None
        assert out["next_buy"] is None             # 预告在场时不重复下期预告
        out2 = self._plan(np.full(95, 0.001), method="pl_ladder_stop")
        assert out2["pending_buy"]["mult"] == 0    # 2/3 月停投消耗、4 月预告停投
        g = np.full(100, 0.001)
        g[40:] = -0.02
        out3 = self._plan(g, method="pl_ladder_stop")
        assert out3["pending_buy"]["round_pr"] is not None
        assert out3["pending_buy"]["round_pr"] < 0
        assert out3["pending_buy"]["mult"] in (1.5, 2.0)
        assert out3["pending_buy"]["amount"] > 1000.0
        out4 = self._plan(np.full(3, 0.001), method="pl_ladder_stop",
                          start="2024-05-01")   # 起始日在数据后 → 真无持仓
        assert out4["state"]["rounds"] == 0
        assert out4["pending_buy"]["mult"] == 1.0
        assert out4["pending_buy"]["amount"] == pytest.approx(1000.0)
        assert out4["pending_buy"]["round_pr"] is None
        out5 = self._plan(g, method="dd_ladder")
        assert out5["pending_buy"]["round_pr"] is None
        assert out5["pending_buy"]["mult"] == 2.0       # 回撤 ≥20% → 2×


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


# ===== 三十九轮：手动添加定投记录（manual_buys 引擎重放 + 建表/端点） =====

class TestManualBuysSimulate:
    def test_manual_buy_replaces_same_month_auto_buy(self):
        """某月有手动记录时替代当月自动扣款（消耗当月，不重复自动扣款），
        其他月份照常自动扣款；金额按手动录入折算份额。"""
        g = np.full(80, 0.001)   # 2024-01-01 ~ 03-20
        dates, adj = _series(g)
        res = simulate(
            dates, adj, take_profit=99.0, method="amount", amount=1000,
            buy_day=10, record_buys=True,
            manual_buys=[{"id": 1, "date": "2024-02-15", "amount": 1800.0}],
        )
        assert [b[0] for b in res["buy_events"]] == [
            "2024-01-10", "2024-02-15", "2024-03-10"
        ]
        # 第 2 笔为手动记录（长度 7 含 id 与 input_date，金额 1800）
        m_ev = res["buy_events"][1]
        assert len(m_ev) == 7
        assert m_ev[3] == pytest.approx(1800.0)
        assert m_ev[5] == 1
        assert m_ev[6] == "2024-02-15"
        assert res["invested"] == pytest.approx(3800.0)

    def test_manual_buy_in_start_month_consumes_kickoff(self):
        """起始月有手动记录：不触发起始日自动 kickoff，且消耗 kickoff 资格
        （次月落到 buy_day=10 而非次月 1 号）。"""
        g = np.full(80, 0.001)
        dates, adj = _series(g)
        res = simulate(
            dates, adj, take_profit=99.0, method="amount", amount=1000,
            buy_day=10, not_before=pd.Timestamp("2024-01-02"),
            record_buys=True,
            manual_buys=[{"id": 2, "date": "2024-01-05", "amount": 1500.0}],
        )
        assert [b[0] for b in res["buy_events"]] == [
            "2024-01-05", "2024-02-10", "2024-03-10"
        ]
        assert res["invested"] == pytest.approx(3500.0)

    def test_manual_buy_before_start_included_in_replay(self):
        """早于计划起始日 start 的手动记录一律纳入计划重放，且不消耗 start
        所在月的 kickoff 首买资格。"""
        g = np.full(100, 0.001)   # 2024-01-01 ~ 04-09
        dates, adj = _series(g)
        res = simulate(
            dates, adj, take_profit=99.0, method="amount", amount=1000,
            buy_day=10, not_before=pd.Timestamp("2024-03-02"),
            record_buys=True,
            manual_buys=[{"id": 3, "date": "2024-01-15", "amount": 2500.0}],
        )
        assert [b[0] for b in res["buy_events"]] == [
            "2024-01-15", "2024-03-02"
        ]
        assert res["invested"] == pytest.approx(3500.0)

    def test_manual_buy_multiple_same_month_and_same_day(self):
        """同月及同日允许多笔手动记录，每笔独立折算并计入投入与份额。"""
        g = np.full(65, 0.001)   # 2024-01-01 ~ 03-05
        dates, adj = _series(g)
        res = simulate(
            dates, adj, take_profit=99.0, method="amount", amount=1000,
            buy_day=10, record_buys=True,
            manual_buys=[
                {"id": 10, "date": "2024-02-05", "amount": 1200.0},
                {"id": 11, "date": "2024-02-05", "amount": 800.0},
                {"id": 12, "date": "2024-02-20", "amount": 500.0},
            ],
        )
        feb_events = [b for b in res["buy_events"] if b[0].startswith("2024-02")]
        assert len(feb_events) == 3
        assert [b[5] for b in feb_events] == [10, 11, 12]
        assert sum(b[3] for b in feb_events) == pytest.approx(2500.0)
        # 1 月仍自动买 1000，2 月 3 笔手动合计 2500，总投入 3500
        assert res["invested"] == pytest.approx(3500.0)

    def test_manual_buy_non_trading_day_rolls_to_next_nav(self):
        """非交易日（周末/节假日无净值）顺延至下一个净值日确认，保留
        input_date 为原录入日。"""
        # 仅工作日净值（2024-01-01 周一起 20 个工作日）
        dates = pd.DatetimeIndex(pd.bdate_range("2024-01-01", periods=25))
        adj = np.cumprod(1.0 + np.full(len(dates), 0.001))
        # 2024-01-06 是周六 → 应顺延到 2024-01-08（周一）
        res = simulate(
            dates, adj, take_profit=99.0, method="amount", amount=1000,
            buy_day=10, record_buys=True,
            manual_buys=[{"id": 5, "date": "2024-01-06", "amount": 2000.0}],
        )
        assert len(res["buy_events"]) == 1
        ev = res["buy_events"][0]
        assert ev[0] == "2024-01-08"
        assert ev[5] == 5
        assert ev[6] == "2024-01-06"
        assert ev[3] == pytest.approx(2000.0)

    def test_manual_buy_overrides_skip_date_same_day(self):
        """同日既在 skip_buy_dates 又有手动记录：仅跳过自动推演，手动记录照常生效。"""
        g = np.full(40, 0.001)
        dates, adj = _series(g)
        res = simulate(
            dates, adj, take_profit=99.0, method="amount", amount=1000,
            buy_day=10, record_buys=True,
            skip_buy_dates={"2024-01-10"},
            manual_buys=[{"id": 6, "date": "2024-01-10", "amount": 2200.0}],
        )
        assert len(res["buy_events"]) == 1
        assert res["buy_events"][0][0] == "2024-01-10"
        assert res["buy_events"][0][3] == pytest.approx(2200.0)

    def test_manual_buy_triggers_take_profit(self):
        """手动买入计入持仓与现金流，上涨达止盈线时正常触发止盈。"""
        g = np.zeros(40)
        g[25] = 0.25   # 单日大涨 25% 越过 20% 止盈线
        dates, adj = _series(g)
        res = simulate(
            dates, adj, take_profit=0.20, method="amount", amount=1000,
            buy_day=10, not_before=pd.Timestamp("2024-02-01"),
            record_buys=True,
            manual_buys=[{"id": 8, "date": "2024-01-05", "amount": 2000.0}],
        )
        assert res["rounds"] == 1
        assert res["round_events"][0][5] == pytest.approx(2000.0)
        assert res["realized"] == pytest.approx(500.0, abs=0.1)

    def test_manual_buys_none_or_empty_unchanged(self):
        """缺省不变量：manual_buys=None 或 [] 与不传参数逐字节一致。"""
        g = np.full(120, 0.002)
        g[60] = 0.25
        dates, adj = _series(g)
        r0 = simulate(dates, adj, record_buys=True)
        r1 = simulate(dates, adj, record_buys=True, manual_buys=None)
        r2 = simulate(dates, adj, record_buys=True, manual_buys=[])
        assert r0 == r1 == r2


class TestBuildPlanManual:
    def test_pending_manual_buy_after_latest_nav(self):
        """晚于最新净值日的手动记录（T+1 滞后）：展示在 buys 并标
        manual=True, pending=True, nav=None, shares=None；消耗当月，
        pending_buy 置 None，next_buy_date 推进到下月 buy_day。"""
        nav = _nav_frame(np.full(120, 0.001))   # 2024-01-01 ~ 2024-04-29
        out = dca_plan.build_plan(
            nav, "测试沪深300指数增强A", "指数型-股票",
            method="dd_ladder", tp=0.20, base=1000, buy_day=10,
            start="2024-05-01",
            manual_buys=[{"id": 7, "date": "2024-05-05", "amount": 2000.0}],
        )
        assert len(out["buys"]) == 1
        b = out["buys"][0]
        assert b["date"] == "2024-05-05"
        assert b["amount"] == pytest.approx(2000.0)
        assert b["nav"] is None
        assert b["shares"] is None
        assert b["manual"] is True
        assert b["pending"] is True
        assert b["id"] == 7
        assert out["pending_buy"] is None
        assert out["next_buy_date"] == "2024-06-10"
        assert out["state"]["invested"] in (0.0, None)

    def test_pending_manual_buy_replaces_cur_month_auto(self):
        """最新净值在月中（如 01-20），用户补录本月更晚日期（01-25 待净值）：
        消耗 1 月，不生成 01-05 的自动 kickoff 买入，buys 仅含待净值手动行。"""
        nav = _nav_frame(np.full(20, 0.001))   # 2024-01-01 ~ 2024-01-20
        out = dca_plan.build_plan(
            nav, "测试A", "指数型-股票",
            method="amount", tp=0.99, base=1000, buy_day=10,
            start="2024-01-05",
            manual_buys=[{"id": 9, "date": "2024-01-25", "amount": 1500.0}],
        )
        assert len(out["buys"]) == 1
        assert out["buys"][0]["date"] == "2024-01-25"
        assert out["buys"][0]["pending"] is True
        assert out["buys"][0]["manual"] is True
        assert out["pending_buy"] is None
        assert out["next_buy_date"] == "2024-02-10"

    def test_confirmed_manual_buy_in_build_plan(self):
        """已有净值的手动记录在 build_plan 中标 manual=True, pending=False，
        折算份额并计入当前轮 invested/value，manual_buys 列表回显。"""
        nav = _nav_frame(np.full(100, 0.001))   # 2024-01-01 ~ 04-09
        out = dca_plan.build_plan(
            nav, "测试A", "指数型-股票",
            method="amount", tp=0.99, base=1000, buy_day=10,
            start="2024-01-01",
            manual_buys=[{"id": 4, "date": "2024-02-15", "amount": 2000.0}],
        )
        assert [b["date"] for b in out["buys"]] == [
            "2024-01-01", "2024-02-15", "2024-03-10"
        ]
        m_row = out["buys"][1]
        assert m_row["manual"] is True
        assert m_row["pending"] is False
        assert m_row["id"] == 4
        assert m_row["nav"] is not None and m_row["shares"] > 0
        assert out["buys"][0]["manual"] is False
        assert out["state"]["invested"] == pytest.approx(4000.0, abs=0.02)
        assert out["manual_buys"] == [
            {"id": 4, "date": "2024-02-15", "amount": 2000.0}
        ]

    def test_manual_buy_priced_on_order_date_nav(self):
        """手动记录的日期 = 申购日（下单日）：按该日净值成交折份额，不是
        次日份额确认日的净值（2026-12-23 用户实测：记录填了确认日 12-14，
        引擎按 12-14 净值 2.4640 折算，与 12-11 净值 2.4590 的真实成交
        差 0.2pp——弹窗文案同轮改为「申购日（下单日）」防复发）。"""
        g = np.full(30, 0.005)              # 每日 +0.5%：隔日净值差异显著
        nav = _nav_frame(g)                 # 2024-01-01 ~ 01-30
        adj = np.cumprod(1.0 + g)
        out = dca_plan.build_plan(
            nav, "测试沪深300指数增强A", "指数型-股票",
            method="amount", tp=0.99, base=1000, buy_day=10,
            start="2024-01-01",
            manual_buys=[{"id": 1, "date": "2024-01-15", "amount": 7042.0}],
        )
        row = next(b for b in out["buys"] if b["id"] == 1)
        assert row["date"] == "2024-01-15"
        assert row["nav"] == pytest.approx(float(adj[14]), abs=1e-4)   # 申购日净值
        expected = 7042.0 / 1.0015 / adj[14]       # 按申购日净值成交
        assert row["shares"] == pytest.approx(expected, rel=1e-4)
        next_day = 7042.0 / 1.0015 / adj[15]       # 若误用次日（份额确认日）净值
        assert abs(row["shares"] - next_day) > expected * 0.004

    def test_weekend_manual_buy_preserves_input_date(self):
        """非交易日手动买入在 build_plan 中顺延至下一净值日并保留 input_date。"""
        dates = pd.bdate_range("2024-01-01", periods=25)
        unit = np.cumprod(1.0 + np.full(len(dates), 0.001))
        nav = pd.DataFrame({
            "code": "000311", "nav_date": dates, "unit_nav": unit,
            "accum_nav": unit, "pct_chg": np.full(len(dates), 0.1),
        })
        out = dca_plan.build_plan(
            nav, "测试A", "指数型-股票",
            method="amount", tp=0.99, base=1000, buy_day=10,
            start="2024-01-01",
            manual_buys=[{"id": 12, "date": "2024-01-06", "amount": 1500.0}],
        )
        assert len(out["buys"]) == 1
        assert out["buys"][0]["date"] == "2024-01-08"
        assert out["buys"][0]["input_date"] == "2024-01-06"
        assert out["buys"][0]["manual"] is True
        assert out["buys"][0]["pending"] is False


class _ManualConn:
    """手动买入表的最小连接桩：内存列表模拟 INSERT RETURNING / DELETE / SELECT。"""

    def __init__(self):
        self.rows = []   # list of (id, code, buy_date, amount)
        self.next_id = 1
        self.executed = []
        self._fetch_one = None
        self._fetch_all = []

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
        self._fetch_one = None
        self._fetch_all = []
        if "INSERT INTO fund_dca_plan_manual_buys" in sql and params:
            rid = self.next_id
            self.next_id += 1
            self.rows.append((rid, params[0], params[1], float(params[2])))
            self._fetch_one = (rid,)
        elif sql.startswith("DELETE FROM fund_dca_plan_manual_buys") and params:
            rid, code = params
            self.rows = [r for r in self.rows
                         if not (r[0] == rid and r[1] == code)]
        elif ("FROM fund_dca_plan_manual_buys" in sql
              and sql.lstrip().startswith("SELECT")):
            code = params[0]
            matched = [r for r in self.rows if r[1] == code]
            matched.sort(key=lambda r: (r[2], r[0]))
            self._fetch_all = [(r[0], r[2], r[3]) for r in matched]

    def fetchone(self):
        return self._fetch_one

    def fetchall(self):
        return self._fetch_all


class TestManualBuysEndpoints:
    def test_add_then_delete_manual_buy(self, monkeypatch):
        """POST manual-buy 写入并回显全部手动记录；POST delete-manual-buy
        按 id 移除且重复删幂等。"""
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        import app.dca_plan as dp

        store = _ManualConn()
        app = FastAPI()
        dp.register_dca_plan_route(app)
        monkeypatch.setattr(dp.psycopg, "connect", lambda *a, **kw: store)
        client = TestClient(app)

        r1 = client.post("/api/funds/dca/plan/manual-buy",
                         json={"code": "000311", "date": "2026-12-03",
                               "amount": 1800})
        assert r1.status_code == 200
        b1 = r1.json()
        assert b1["status"] == "up"
        assert b1["item"] == {"id": 1, "date": "2026-12-03", "amount": 1800.0}
        assert b1["manual_buys"] == [b1["item"]]

        # 同日再加一笔（支持同日多笔）
        r2 = client.post("/api/funds/dca/plan/manual-buy",
                         json={"code": "000311", "date": "2026-12-03",
                               "amount": 500})
        assert r2.status_code == 200
        assert len(r2.json()["manual_buys"]) == 2

        # 删除第一笔
        r3 = client.post("/api/funds/dca/plan/delete-manual-buy",
                         json={"code": "000311", "id": 1})
        assert r3.status_code == 200
        assert r3.json()["manual_buys"] == [
            {"id": 2, "date": "2026-12-03", "amount": 500.0}
        ]
        # 重复删除幂等
        r4 = client.post("/api/funds/dca/plan/delete-manual-buy",
                         json={"code": "000311", "id": 1})
        assert r4.status_code == 200
        assert len(r4.json()["manual_buys"]) == 1

    def test_manual_buy_validations(self):
        """400 校验：非法 code/date/amount（0、负数、超大、NaN、非数）及删除
        非法 id。"""
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from app.dca_plan import register_dca_plan_route

        app = FastAPI()
        register_dca_plan_route(app)
        client = TestClient(app)
        for body in (
            {"code": "abc", "date": "2026-12-03", "amount": 1000},
            {"code": "000311", "date": "", "amount": 1000},
            {"code": "000311", "date": "not-a-date", "amount": 1000},
            {"code": "000311", "date": "2026-12-03", "amount": 0},
            {"code": "000311", "date": "2026-12-03", "amount": -500},
            {"code": "000311", "date": "2026-12-03", "amount": 100_000_001},
            {"code": "000311", "date": "2026-12-03", "amount": "abc"},
            {"code": "000311", "date": "2026-12-03"},
        ):
            r = client.post("/api/funds/dca/plan/manual-buy", json=body)
            assert r.status_code == 400, (body, r.status_code)

        for body in (
            {"code": "abc", "id": 1},
            {"code": "000311", "id": 0},
            {"code": "000311", "id": -3},
            {"code": "000311", "id": "abc"},
            {"code": "000311", "id": True},
            {"code": "000311"},
        ):
            r = client.post("/api/funds/dca/plan/delete-manual-buy", json=body)
            assert r.status_code == 400, (body, r.status_code)

    def test_manual_buy_ensure_ddl_executed(self, monkeypatch):
        """首次使用幂等建表：CREATE TABLE IF NOT EXISTS 在写入前执行。"""
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        import app.dca_plan as dp

        store = _ManualConn()
        app = FastAPI()
        dp.register_dca_plan_route(app)
        monkeypatch.setattr(dp.psycopg, "connect", lambda *a, **kw: store)
        client = TestClient(app)
        client.post("/api/funds/dca/plan/manual-buy",
                    json={"code": "000311", "date": "2026-12-03",
                          "amount": 1000})
        sqls = [s for s, _ in store.executed]
        assert any("CREATE TABLE IF NOT EXISTS fund_dca_plan_manual_buys" in s
                   for s in sqls)

    def test_manual_buy_dead_dsn_returns_200_down(self):
        """死 DSN → 200 status=down（降级契约同族）。"""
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
            r1 = client.post("/api/funds/dca/plan/manual-buy",
                             json={"code": "000311", "date": "2026-12-03",
                                   "amount": 1000})
            assert r1.status_code == 200
            assert r1.json()["status"] == "down"
            r2 = client.post("/api/funds/dca/plan/delete-manual-buy",
                             json={"code": "000311", "id": 1})
            assert r2.status_code == 200
            assert r2.json()["status"] == "down"
        finally:
            cfg.DATABASE_URL = prev

    def test_manual_buy_routes_registered_in_main(self):
        from app.main import create_app
        from fastapi.testclient import TestClient
        client = TestClient(create_app())
        paths = {r.path for r in client.app.routes}
        assert "/api/funds/dca/plan/manual-buy" in paths
        assert "/api/funds/dca/plan/delete-manual-buy" in paths


# ===== 四十轮：止盈点设置持久化（fund_dca_plan_prefs）+ 锁表根治 =====

class _PrefsConn:
    """止盈点偏好表的最小连接桩：模拟 UPSERT/SELECT 与超时设置记录。"""

    def __init__(self, initial=None, fail_reference=False):
        self.prefs = dict(initial or {})   # code -> tp
        self.fail_reference = fail_reference
        self.executed = []
        self._fetch_one = None
        self._fetch_all = []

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
        self._fetch_one = None
        self._fetch_all = []
        if "INSERT INTO fund_dca_plan_prefs" in sql and params:
            self.prefs[params[0]] = float(params[1])
        elif ("FROM fund_dca_plan_prefs" in sql
              and sql.lstrip().startswith("SELECT")):
            code = params[0]
            if code in self.prefs:
                self._fetch_one = (self.prefs[code],)
        elif "FROM fund_dca_tp_result" in sql:
            if self.fail_reference:
                raise RuntimeError("canceling statement due to lock timeout")
            self._fetch_one = (120, 4, 120000.0, 0.21, 0.13, 25000.0, 800.0,
                               1350)

    def fetchone(self):
        return self._fetch_one

    def fetchall(self):
        return self._fetch_all


class TestPlanTpPrefsAndLockGuards:
    def test_save_and_update_tp_pref(self, monkeypatch):
        """POST /api/funds/dca/plan/config 幂等建表并按 code UPSERT 止盈点。"""
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        import app.dca_plan as dp

        store = _PrefsConn()
        app = FastAPI()
        dp.register_dca_plan_route(app)
        monkeypatch.setattr(dp.psycopg, "connect", lambda *a, **kw: store)
        client = TestClient(app)

        r1 = client.post("/api/funds/dca/plan/config",
                         json={"code": "000311", "tp": 0.25})
        assert r1.status_code == 200
        assert r1.json() == {"status": "up", "code": "000311", "tp": 0.25}
        assert store.prefs["000311"] == pytest.approx(0.25)

        r2 = client.post("/api/funds/dca/plan/config",
                         json={"code": "000311", "tp": 0.3})
        assert r2.status_code == 200
        assert r2.json()["tp"] == pytest.approx(0.30)
        assert store.prefs["000311"] == pytest.approx(0.30)
        sqls = [s for s, _ in store.executed]
        assert any("CREATE TABLE IF NOT EXISTS fund_dca_plan_prefs" in s
                   for s in sqls)
        assert any("ON CONFLICT (code) DO UPDATE" in s for s in sqls)

    def test_config_validations(self):
        """400 校验：非 6 位 code、白名单外 tp、非数/布尔/缺失。"""
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from app.dca_plan import register_dca_plan_route

        app = FastAPI()
        register_dca_plan_route(app)
        client = TestClient(app)
        for body in (
            {"code": "abc", "tp": 0.2},
            {"code": "00031", "tp": 0.2},
            {"code": "000311", "tp": 0.22},
            {"code": "000311", "tp": 0},
            {"code": "000311", "tp": -0.1},
            {"code": "000311", "tp": 0.5},
            {"code": "000311", "tp": "abc"},
            {"code": "000311", "tp": True},
            {"code": "000311"},
        ):
            r = client.post("/api/funds/dca/plan/config", json=body)
            assert r.status_code == 400, (body, r.status_code)

    def test_config_dead_dsn_returns_200_down(self):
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
            r = client.post("/api/funds/dca/plan/config",
                            json={"code": "000311", "tp": 0.25})
            assert r.status_code == 200
            assert r.json()["status"] == "down"
        finally:
            cfg.DATABASE_URL = prev

    def test_config_route_registered_in_main(self):
        from app.main import create_app
        from fastapi.testclient import TestClient
        client = TestClient(create_app())
        paths = {r.path for r in client.app.routes}
        assert "/api/funds/dca/plan/config" in paths

    def test_fetch_uses_saved_tp_and_url_overrides(self, monkeypatch):
        """GET 缺省 tp="" 时读取落库止盈点（无记录回落 0.20）；显式传 tp 时
        优先使用显式值且不覆写库值。"""
        import app.dca_plan as dp

        store = _PrefsConn(initial={"000311": 0.25})
        nav = _nav_frame(np.full(100, 0.001))
        basic = pd.DataFrame(
            {"name": ["测试沪深300指数增强A"], "fund_type": ["指数型-股票"],
             "delisted": [False]},
            index=pd.Index(["000311"], name="code"))
        monkeypatch.setattr(dp.psycopg, "connect", lambda *a, **kw: store)
        monkeypatch.setattr(dp, "_load_basic", lambda conn, codes: basic)
        monkeypatch.setattr(dp, "_load_nav", lambda conn, codes: nav)

        # 未显式传 tp → 生效落库 0.25，saved_tp=0.25
        out_saved = dp.fetch_dca_plan("dsn", "000311", tp=None,
                                      start="2024-01-01")
        assert out_saved["status"] == "up"
        assert out_saved["plan"]["tp"] == pytest.approx(0.25)
        assert out_saved["saved_tp"] == pytest.approx(0.25)

        # 显式传 tp=0.30 → 优先 0.30，且库内仍保留 0.25
        out_override = dp.fetch_dca_plan("dsn", "000311", tp=0.30,
                                         start="2024-01-01")
        assert out_override["plan"]["tp"] == pytest.approx(0.30)
        assert out_override["saved_tp"] == pytest.approx(0.25)
        assert store.prefs["000311"] == pytest.approx(0.25)

        # 无落库记录且未传 tp → 回落默认 0.20
        store.prefs.clear()
        out_default = dp.fetch_dca_plan("dsn", "000311", tp=None,
                                        start="2024-01-01")
        assert out_default["plan"]["tp"] == pytest.approx(0.20)
        assert out_default["saved_tp"] is None

    def test_reference_query_sets_lock_timeout_and_degrades(self, monkeypatch):
        """可选参考卡查询必设 lock_timeout 与 statement_timeout；遇锁超时时
        仅 reference=None，主计划状态正常返回 status=up 不被拖死。"""
        import app.dca_plan as dp

        store = _PrefsConn(fail_reference=True)
        nav = _nav_frame(np.full(100, 0.001))
        basic = pd.DataFrame(
            {"name": ["测试沪深300指数增强A"], "fund_type": ["指数型-股票"],
             "delisted": [False]},
            index=pd.Index(["000311"], name="code"))
        monkeypatch.setattr(dp.psycopg, "connect", lambda *a, **kw: store)
        monkeypatch.setattr(dp, "_load_basic", lambda conn, codes: basic)
        monkeypatch.setattr(dp, "_load_nav", lambda conn, codes: nav)

        out = dp.fetch_dca_plan("dsn", "000311", tp=0.20, start="2024-01-01")
        assert out["status"] == "up"
        assert out["reference"] is None
        assert len(out["buys"]) == 3
        sqls = [s for s, _ in store.executed]
        assert any("SET LOCAL lock_timeout" in s for s in sqls)
        assert any("SET LOCAL statement_timeout" in s for s in sqls)

    def test_scheduler_commits_ddl_before_merge(self):
        """回归锚（2026-12-03 生产锁表事故）：scheduler.py 全部 3 处大表合并
        事务中，ensure_tp_tables / ensure_tp_schema 之后必须先 conn.commit()
        释放 ALTER TABLE 的 AccessExclusiveLock，再进入大表 merge。"""
        src = (Path(__file__).resolve().parents[1] / "app" / "scheduler.py"
               ).read_text(encoding="utf-8")
        lines = src.splitlines()
        checked = 0
        for i, line in enumerate(lines):
            if ("dca_store.ensure_tp_tables(conn)" in line
                    or "dca_store.ensure_tp_schema(conn)" in line):
                # 紧随其后（最多隔 2 行含 ensure_fp_schema）必须先 commit 再 merge
                window = "\n".join(lines[i + 1:i + 4])
                assert "conn.commit()" in window, (
                    f"scheduler.py:{i + 1} DDL 后未立即 conn.commit() 释放锁"
                )
                checked += 1
        assert checked == 3


# ===== 四十一轮：定投基金设置与全参数持久化（active_code + prefs 扩列） =====

class _FullPrefsConn:
    """完整计划配置连接桩：支持 app_settings、fund_basic 存在校验与
    fund_dca_plan_prefs 的 COALESCE 部分更新。"""

    def __init__(self, prefs=None, settings=None, valid_codes=None):
        self.prefs = {k: dict(v) for k, v in (prefs or {}).items()}
        self.settings = dict(settings or {})
        self.valid_codes = set(valid_codes or {"000311", "110030"})
        self.executed = []
        self._fetch_one = None
        self._fetch_all = []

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
        self._fetch_one = None
        self._fetch_all = []
        s = sql.lstrip()
        if "FROM fund_basic" in sql and "SELECT 1" in s and params:
            self._fetch_one = (1,) if params[0] in self.valid_codes else None
        elif "INSERT INTO app_settings" in sql and params:
            self.settings[params[0]] = str(params[1])
        elif "FROM app_settings" in sql and s.startswith("SELECT") and params:
            val = self.settings.get(params[0])
            self._fetch_one = (val,) if val is not None else None
        elif "INSERT INTO fund_dca_plan_prefs" in sql and params:
            code, tp, method, base, buy_day, start_date, target = params[:7]
            sub_rate = params[7] if len(params) > 7 else None
            old = self.prefs.get(code, {})
            self.prefs[code] = {
                "tp": tp if tp is not None else old.get("tp", 0.2),
                "method": method if method is not None else old.get("method"),
                "base": base if base is not None else old.get("base"),
                "buy_day": buy_day if buy_day is not None else old.get("buy_day"),
                "start_date": (start_date if start_date is not None
                               else old.get("start_date")),
                "target": (target if target is not None
                           else old.get("target")),
                # 六十轮：sub_rate（实际申购费率）——未传时 COALESCE 保留旧值
                "sub_rate": (sub_rate if sub_rate is not None
                             else old.get("sub_rate")),
            }
        elif ("UPDATE fund_dca_plan_prefs" in sql
                and "sub_rate = NULL" in sql and params):
            self.prefs.setdefault(params[0], {})["sub_rate"] = None
        elif "FROM fund_dca_plan_prefs" in sql and s.startswith("SELECT") and params:
            p = self.prefs.get(params[0])
            if p is not None:
                self._fetch_one = (
                    p.get("tp"), p.get("method"), p.get("base"),
                    p.get("buy_day"), p.get("start_date"), p.get("target"),
                    p.get("sub_rate"),
                )

    def fetchone(self):
        return self._fetch_one

    def fetchall(self):
        return self._fetch_all


class TestPlanFundAndFullPrefs:
    def test_save_full_plan_config_and_set_active(self, monkeypatch):
        """POST /config 保存完整计划参数并设当前默认基金（set_active=True）。"""
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        import app.dca_plan as dp

        store = _FullPrefsConn()
        app = FastAPI()
        dp.register_dca_plan_route(app)
        monkeypatch.setattr(dp.psycopg, "connect", lambda *a, **kw: store)
        client = TestClient(app)

        r = client.post("/api/funds/dca/plan/config", json={
            "code": "110030", "method": "pl_ladder", "tp": 0.25,
            "base": 2000, "buy_day": 15, "start": "2026-11-15",
            "set_active": True,
        })
        assert r.status_code == 200
        body = r.json()
        assert body["status"] == "up"
        assert body["code"] == "110030"
        assert body["active_code"] == "110030"
        assert body["method"] == "pl_ladder"
        assert body["tp"] == pytest.approx(0.25)
        assert body["base"] == pytest.approx(2000.0)
        assert body["buy_day"] == 15
        assert body["start"] == "2026-11-15"
        assert store.settings.get("dca_plan_active_code") == "110030"
        sqls = "\n".join(s for s, _ in store.executed)
        assert "ADD COLUMN IF NOT EXISTS method" in sqls
        assert "ADD COLUMN IF NOT EXISTS base" in sqls
        assert "ADD COLUMN IF NOT EXISTS buy_day" in sqls
        assert "ADD COLUMN IF NOT EXISTS start_date" in sqls
        assert "ADD COLUMN IF NOT EXISTS target" in sqls

    def test_save_target_pin_and_partial_preserve(self, monkeypatch):
        """五十七轮：target（期望月投钉住值）随 POST /config 落库——
        单独传 {code, target} 可写入并在响应/saved_prefs 回读；只传别的
        字段时 COALESCE 保留既有钉住值不覆盖。"""
        import datetime as dt
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        import app.dca_plan as dp

        store = _FullPrefsConn(prefs={
            "000311": {"tp": 0.3, "method": "pl_ladder_stop", "base": 7042.0,
                       "buy_day": 10,
                       "start_date": dt.date(2026, 12, 10), "target": 2894.0},
        })
        app = FastAPI()
        dp.register_dca_plan_route(app)
        monkeypatch.setattr(dp.psycopg, "connect", lambda *a, **kw: store)
        client = TestClient(app)

        # 单独更新 target（基础金额不动）
        r = client.post("/api/funds/dca/plan/config",
                        json={"code": "000311", "target": 3000})
        assert r.status_code == 200
        body = r.json()
        assert body["target"] == pytest.approx(3000.0)
        assert body["base"] == pytest.approx(7042.0)
        assert store.prefs["000311"]["target"] == pytest.approx(3000.0)
        assert store.prefs["000311"]["base"] == pytest.approx(7042.0)
        # 传参不含 target → COALESCE 保留钉住值
        r2 = client.post("/api/funds/dca/plan/config",
                         json={"code": "000311", "base": 8000})
        assert r2.status_code == 200
        assert r2.json()["target"] == pytest.approx(3000.0)
        assert store.prefs["000311"]["target"] == pytest.approx(3000.0)
        assert store.prefs["000311"]["base"] == pytest.approx(8000.0)

    def test_fetch_saved_prefs_includes_target(self, monkeypatch):
        """GET /plan 的 saved_prefs 透传 target（前端钉住显示数据源）。"""
        import datetime as dt
        import app.dca_plan as dp

        store = _FullPrefsConn(
            prefs={
                "110030": {"tp": 0.25, "method": "pl_ladder", "base": 2000.0,
                           "buy_day": 15, "start_date": dt.date(2024, 1, 15),
                           "target": 2894.0},
            },
            settings={"dca_plan_active_code": "110030"},
        )
        nav_110030 = _nav_frame(np.full(100, 0.001), code="110030")
        basic = pd.DataFrame(
            {"name": ["易方达沪深300量化增强A"], "fund_type": ["指数型-股票"],
             "delisted": [False]},
            index=pd.Index(["110030"], name="code"))
        monkeypatch.setattr(dp.psycopg, "connect", lambda *a, **kw: store)
        monkeypatch.setattr(dp, "_load_nav",
                            lambda conn, codes: nav_110030)
        monkeypatch.setattr(dp, "_load_basic", lambda conn, codes: basic)
        out = dp.fetch_dca_plan("dsn", "110030")
        assert out["status"] == "up"
        assert out["saved_prefs"]["target"] == pytest.approx(2894.0)

    def test_partial_config_preserves_existing_fields(self, monkeypatch):
        """只传 {code, tp} 局部更新止盈点时，不覆盖该基金已存的其他计划参数。"""
        import datetime as dt
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        import app.dca_plan as dp

        store = _FullPrefsConn(prefs={
            "110030": {"tp": 0.25, "method": "pl_ladder", "base": 2000.0,
                       "buy_day": 15, "start_date": dt.date(2026, 11, 15)},
        })
        app = FastAPI()
        dp.register_dca_plan_route(app)
        monkeypatch.setattr(dp.psycopg, "connect", lambda *a, **kw: store)
        client = TestClient(app)

        r = client.post("/api/funds/dca/plan/config",
                        json={"code": "110030", "tp": 0.30})
        assert r.status_code == 200
        assert store.prefs["110030"]["tp"] == pytest.approx(0.30)
        assert store.prefs["110030"]["method"] == "pl_ladder"
        assert store.prefs["110030"]["base"] == pytest.approx(2000.0)
        assert store.prefs["110030"]["buy_day"] == 15
        assert store.prefs["110030"]["start_date"] == dt.date(2026, 11, 15)
        sqls = "\n".join(s for s, _ in store.executed)
        assert "COALESCE(EXCLUDED.method" in sqls

    def test_config_rejects_unknown_fund_when_set_active(self, monkeypatch):
        """set_active=True 但基金不在 fund_basic 中 → 400 拒绝，避免切到坏代码。"""
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        import app.dca_plan as dp

        store = _FullPrefsConn(valid_codes={"000311"})
        app = FastAPI()
        dp.register_dca_plan_route(app)
        monkeypatch.setattr(dp.psycopg, "connect", lambda *a, **kw: store)
        client = TestClient(app)

        r = client.post("/api/funds/dca/plan/config",
                        json={"code": "999999", "tp": 0.2, "set_active": True})
        assert r.status_code == 400
        assert "999999" in r.json()["detail"]

    def test_config_extended_validations(self):
        """新增参数校验：非法 method / base / buy_day / start / 空改动均 400。"""
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from app.dca_plan import register_dca_plan_route

        app = FastAPI()
        register_dca_plan_route(app)
        client = TestClient(app)
        for body in (
            {"code": "000311", "tp": 0.2, "method": "nope"},
            {"code": "000311", "tp": 0.2, "base": 50},
            {"code": "000311", "tp": 0.2, "base": 2_000_000},
            {"code": "000311", "tp": 0.2, "base": True},
            {"code": "000311", "tp": 0.2, "buy_day": 0},
            {"code": "000311", "tp": 0.2, "buy_day": 29},
            {"code": "000311", "tp": 0.2, "buy_day": True},
            {"code": "000311", "tp": 0.2, "start": "2026-99-99"},
            {"code": "000311", "tp": 0.2, "target": 50},
            {"code": "000311", "tp": 0.2, "target": 2_000_000},
            {"code": "000311", "tp": 0.2, "target": True},
            {"code": "000311", "tp": 0.2, "target": "abc"},
            {"code": "000311"},
        ):
            r = client.post("/api/funds/dca/plan/config", json=body)
            assert r.status_code == 400, (body, r.status_code)

    def test_fetch_uses_active_code_and_saved_full_prefs(self, monkeypatch):
        """全部参数省略时：从 app_settings 读激活基金 + 从 fund_dca_plan_prefs
        读该基金完整配置；显式传参时优先 URL 覆盖且不改库值。"""
        import datetime as dt
        import app.dca_plan as dp

        store = _FullPrefsConn(
            prefs={
                "110030": {"tp": 0.25, "method": "pl_ladder", "base": 2000.0,
                           "buy_day": 15, "start_date": dt.date(2024, 1, 15)},
            },
            settings={"dca_plan_active_code": "110030"},
        )
        nav_110030 = _nav_frame(np.full(100, 0.001), code="110030")
        nav_000311 = _nav_frame(np.full(100, 0.001), code="000311")
        basic = pd.DataFrame(
            {"name": ["易方达沪深300量化增强A", "景顺长城沪深300指数增强A"],
             "fund_type": ["指数型-股票", "指数型-股票"],
             "delisted": [False, False]},
            index=pd.Index(["110030", "000311"], name="code"))
        monkeypatch.setattr(dp.psycopg, "connect", lambda *a, **kw: store)
        monkeypatch.setattr(dp, "_load_basic", lambda conn, codes: basic.loc[
            [c for c in codes if c in basic.index]])
        monkeypatch.setattr(
            dp, "_load_nav",
            lambda conn, codes: nav_110030 if codes[0] == "110030" else nav_000311)

        out = dp.fetch_dca_plan("dsn", None)
        assert out["status"] == "up"
        assert out["fund"]["code"] == "110030"
        assert out["active_code"] == "110030"
        assert out["plan"]["method"] == "pl_ladder"
        assert out["plan"]["tp"] == pytest.approx(0.25)
        assert out["plan"]["base"] == pytest.approx(2000.0)
        assert out["plan"]["buy_day"] == 15
        assert out["plan"]["start"] == "2024-01-15"
        assert out["saved_prefs"]["base"] == pytest.approx(2000.0)

        # URL 显式覆盖 code 与 buy_day：不改库内 active_code
        out2 = dp.fetch_dca_plan("dsn", "000311", buy_day=20)
        assert out2["fund"]["code"] == "000311"
        assert out2["plan"]["buy_day"] == 20
        assert out2["active_code"] == "110030"

    def test_route_accepts_day_alias_and_empty_code(self, monkeypatch):
        """GET /api/funds/dca/plan 省略 code 不报 422，且兼容前端传 ?day=15。"""
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        import app.dca_plan as dp

        captured = {}
        def fake_fetch(dsn, code, **kw):
            captured["code"] = code
            captured.update(kw)
            return {"status": "down", "detail": "stub"}

        monkeypatch.setattr(dp, "fetch_dca_plan", fake_fetch)
        app = FastAPI()
        dp.register_dca_plan_route(app)
        client = TestClient(app)
        r = client.get("/api/funds/dca/plan", params={"day": "15"})
        assert r.status_code == 200
        assert captured["code"] is None
        assert captured["buy_day"] == 15


# ===== 四十二轮：净值与回测/回撤锚点（nav_info） =====

class TestBuildPlanNavInfo:
    def test_nav_info_latest_peak_factor_and_dates(self):
        """build_plan 派生 nav_info：含最新单位/累计/复权净值与复权因子、
        全史峰值复权净值与峰值出现日期、当前回撤、以及全史首日基准。"""
        # 构造 40 日净值：第 15 日冲顶，其后回落；单位净值模拟分红折半以检验复权因子
        g = np.zeros(40)
        g[1:16] = 0.02       # 2024-01-16 达到峰值
        g[16:] = -0.01       # 之后连续回落
        dates = pd.date_range("2024-01-01", periods=40, freq="D")
        adj = np.cumprod(1.0 + g)
        unit = adj * 0.8     # 模拟分红后单位净值 < 复权净值 → 复权因子 = 1.25
        accum = adj * 0.95
        nav = pd.DataFrame({
            "code": "000311", "nav_date": dates, "unit_nav": unit,
            "accum_nav": accum, "pct_chg": g * 100.0,
        })
        out = dca_plan.build_plan(
            nav, "测试A", "指数型-股票",
            method="dd_ladder", tp=0.20, base=1000, buy_day=10,
            start="2024-01-01",
        )
        info = out["nav_info"]
        assert info["date"] == "2024-02-09"
        assert info["unit_nav"] == pytest.approx(round(float(unit[-1]), 4))
        assert info["accum_nav"] == pytest.approx(round(float(accum[-1]), 4))
        assert info["adj_nav"] == pytest.approx(round(float(adj[-1]), 4))
        assert info["adj_factor"] == pytest.approx(1.25, abs=1e-3)
        assert info["peak_date"] == "2024-01-16"
        assert info["peak_adj_nav"] == pytest.approx(round(float(adj[15]), 4))
        assert info["peak_unit_nav"] == pytest.approx(round(float(unit[15]), 4))
        assert info["drawdown"] == pytest.approx(
            round(float(adj[-1] / adj[15] - 1.0), 4))
        assert info["base_date"] == "2024-01-01"
        assert info["base_adj_nav"] == pytest.approx(round(float(adj[0]), 4))
        assert info["base_unit_nav"] == pytest.approx(round(float(unit[0]), 4))

    def test_nav_info_peak_is_latest_day_zero_drawdown(self):
        """单调上涨：峰值日即最新交易日，当前回撤恒为 0.0。"""
        nav = _nav_frame(np.full(30, 0.005))
        out = dca_plan.build_plan(
            nav, "测试A", "指数型-股票",
            method="dd_ladder", tp=0.20, base=1000, buy_day=10,
            start="2024-01-01",
        )
        info = out["nav_info"]
        assert info["peak_date"] == info["date"]
        assert info["drawdown"] == 0.0
        assert info["peak_adj_nav"] == info["adj_nav"]

    def test_nav_info_handles_nan_or_zero_unit_nav(self):
        """边界防御：末行 unit_nav 为 NaN 或 0、accum_nav 为 NaN 时，
        不抛错也不产出 NaN/Inf，unit_nav/adj_factor 优雅返回 None。"""
        nav = _nav_frame(np.full(20, 0.002))
        nav.loc[nav.index[-1], "unit_nav"] = np.nan
        nav.loc[nav.index[-1], "accum_nav"] = np.nan
        out = dca_plan.build_plan(
            nav, "测试A", "指数型-股票",
            method="dd_ladder", tp=0.20, base=1000, buy_day=10,
            start="2024-01-01",
        )
        info = out["nav_info"]
        assert info["unit_nav"] is None
        assert info["accum_nav"] is None
        assert info["adj_factor"] is None
        assert info["adj_nav"] is not None


# ===== 六十轮：计划页复权链改净值口径（与天天基金「份额×最新净值」逐分对账） =====

def _rows_frame(rows, code="000311"):
    """按显式行构造净值帧：rows=[(date, unit_nav, accum_nav, pct_chg%)]——
    允许行间不一致（缺行、日增长率两位小数舍入、拆分/分红）以复现对账场景。"""
    return pd.DataFrame({
        "code": code,
        "nav_date": pd.to_datetime([r[0] for r in rows]),
        "unit_nav": [float(r[1]) for r in rows],
        "accum_nav": [float(r[2]) for r in rows],
        "pct_chg": [r[3] for r in rows],
    })


# 000311 线上真实行（2026-12-23 取自生产 /api/funds/000311/navs）：12-21 缺行
# （当日实涨 +0.04%），日增长率只有两位小数（如 12-14 实涨 +0.2033% 记作 0.20）
_TIANTIAN_ROWS = [
    ("2026-12-10", 2.470, 2.810, 0.61),
    ("2026-12-11", 2.459, 2.799, -0.45),     # 申购日：按当日净值 2.4590 成交
    ("2026-12-14", 2.464, 2.804, 0.20),
    ("2026-12-15", 2.462, 2.802, -0.08),
    ("2026-12-16", 2.465, 2.805, 0.12),
    ("2026-12-17", 2.466, 2.806, 0.04),
    ("2026-12-18", 2.464, 2.804, -0.08),
    ("2026-12-22", 2.446, 2.786, -0.77),     # 12-21 缺行
]


def _tiantian_plan(**kw):
    """复现用户实测：000311 于 2026-12-11 申购 7042 元，持有至 12-22。"""
    return dca_plan.build_plan(
        _rows_frame(_TIANTIAN_ROWS), "景顺长城沪深300指数增强A", "指数型-股票",
        method="pl_ladder_stop", tp=0.3, base=7042.0, buy_day=10,
        start="2026-12-10",
        manual_buys=[{"id": 1, "date": "2026-12-11", "amount": 7042.0}],
        **kw)


class TestPlanNavBasedChain:
    """计划页复权链改「单位净值+分红」口径（六十轮）。核心不变量：持有期
    无分红时 市值 = 本金 ÷ (1+申购费率) ÷ 成交日单位净值 × 最新单位净值
    ——与天天基金「确认份额 × 最新净值」同式，缺行与两位小数舍入都不偏离。"""

    def test_holding_value_equals_shares_times_latest_unit_nav(self):
        out = _tiantian_plan()
        expect = round(7042.0 / 1.0015 / 2.459 * 2.446, 2)
        assert out["state"]["value"] == pytest.approx(expect, abs=0.01)
        # 浮盈率 6 位精度（页面显示 3 位小数，需 0.001pp 分辨率）
        pr = expect / 7042.0 - 1.0
        assert out["state"]["profit_rate"] == pytest.approx(pr, abs=1e-6)
        assert out["state"]["tp_gap"] == pytest.approx(0.3 - pr, abs=1e-6)

    def test_gap_interval_uses_multi_day_total_return(self):
        """中间缺一行（01-04 实涨 +1%）：区间收益应是跨缺行的多日总收益，
        不是末行那个「相对缺行日」的日增长率。"""
        from app.dca_backtest import build_growth
        rows = [("2024-01-02", 1.0, 1.0, 0.0),            # 周二
                ("2024-01-03", 1.02, 1.02, 2.0),          # 周三
                ("2024-01-05", 1.035351, 1.035351, 0.5)]  # 周五（周四缺行）
        g = build_growth(_rows_frame(rows), nav_based=True)
        assert g[2] == pytest.approx(1.035351 / 1.02 - 1.0, abs=1e-12)
        out = dca_plan.build_plan(
            _rows_frame(rows), "测试A", "指数型-股票",
            method="dd_ladder", tp=0.20, base=1000, buy_day=10,
            start="2024-01-02")
        assert out["state"]["value"] == pytest.approx(
            round(1000.0 / 1.0015 * 1.035351, 2), abs=0.01)

    def test_split_day_keeps_official_pct_chg(self):
        """份额拆分日：单位净值与累计净值同步腰斩、官方日增长率正常——净值
        口径大幅下跌且远低于官方，必须沿用官方日增长率，不得把拆分当成下跌。"""
        from app.dca_backtest import build_growth
        rows = [("2024-01-02", 2.0, 2.5, 0.0),
                ("2024-01-03", 1.01, 1.25, 0.5),   # 1:2 拆分，当日实涨 0.5%
                ("2024-01-04", 1.02, 1.25, 0.99)]
        g = build_growth(_rows_frame(rows), nav_based=True)
        assert g[1] == pytest.approx(0.005)
        assert g[2] == pytest.approx(1.02 / 1.01 - 1.0, abs=1e-9)

    def test_merge_day_keeps_official_pct_chg(self):
        """份额合并/反向折算日：净值口径大幅上涨（>30%）远高于官方 → 官方。"""
        from app.dca_backtest import build_growth
        rows = [("2024-01-02", 1.00, 1.00, 0.0),
                ("2024-01-03", 1.35, 1.35, 0.4),   # 1.35 份并为 1 份，当日 +0.4%
                ("2024-01-04", 1.36, 1.36, 0.74)]
        g = build_growth(_rows_frame(rows), nav_based=True)
        assert g[1] == pytest.approx(0.004)
        assert g[2] == pytest.approx(1.36 / 1.35 - 1.0, abs=1e-9)

    def test_multi_day_drop_is_not_a_split(self):
        """跨缺行的多日真实下跌（2026-11-17 实测：缺 11-16 行，两日 −8.8%，
        末行日增率 −2.87%）不是拆分——取两日总收益。"""
        from app.dca_backtest import build_growth
        rows = [("2026-11-13", 2.7470, 3.1000, 0.30),   # 周五
                ("2026-11-17", 2.5050, 2.8580, -2.87)]  # 周二（周一缺行）
        g = build_growth(_rows_frame(rows), nav_based=True)
        assert g[1] == pytest.approx(2.5050 / 2.7470 - 1.0, abs=1e-12)

    def test_dividend_day_uses_total_return(self):
        """分红日：单位净值回落、累计净值不变 → 区间收益含分红（不是下跌）。"""
        from app.dca_backtest import build_growth
        days = pd.bdate_range("2024-01-02", periods=12)
        rows = [(d, 1.5, 1.5, 0.0) for d in days[:10].strftime("%Y-%m-%d")]
        rows += [(days[10].strftime("%Y-%m-%d"), 1.21, 1.5, 0.0),   # 每份派 0.29，当日总收益 0
                 (days[11].strftime("%Y-%m-%d"), 1.23, 1.5, 1.65)]
        g = build_growth(_rows_frame(rows), nav_based=True)
        assert g[10] == pytest.approx(0.0, abs=1e-12)
        assert g[11] == pytest.approx(1.23 / 1.21 - 1.0, abs=1e-9)

    def test_placeholder_zero_pct_uses_unit_ratio(self):
        """官方日增率为 0 占位（QDII 遇外国节假日/周更基金）而单位净值在动：
        净值口径自愈；日增长率链会把这天涨跌永久丢掉。"""
        from app.dca_backtest import build_growth
        days = pd.bdate_range("2024-01-02", periods=6)
        rows = [(d, 1.0, 1.0, 0.0) for d in days[:4].strftime("%Y-%m-%d")]
        rows += [(days[4].strftime("%Y-%m-%d"), 1.016, 1.0, 0.0)]   # 实涨 1.6%，官方 0.00
        g = build_growth(_rows_frame(rows), nav_based=True)
        assert g[4] == pytest.approx(0.016, abs=1e-12)

    def test_irregular_accum_fund_keeps_official_pct_except_gaps(self):
        """历史上做过拆分的基金（实测 000030：东财累计净值按拆分前份额计，
        accum ≈ 1.85×unit + c）——Δ(accum−unit) 每天在变，「分红」是假的：
        相邻日仍用官方日增率；只在跨多日区间改用纯单位净值比。"""
        from app.dca_backtest import build_growth
        rng = np.random.default_rng(60)
        days = pd.bdate_range("2024-01-02", periods=70)
        steps = rng.normal(0.0, 0.01, len(days))
        unit = np.round(1.2 * np.cumprod(1.0 + steps), 4)
        pct = np.round(np.r_[0.0, unit[1:] / unit[:-1] - 1.0] * 100.0, 2)
        accum = np.round(1.85 * unit + 0.0013, 4)
        d64 = days.values.astype("datetime64[D]")
        i = next(k for k in range(30, 40)
                 if np.busday_count(d64[k], d64[k + 2]) == 2)
        keep = np.ones(len(days), dtype=bool)
        keep[i + 1] = False        # 抽掉一行：i → i+2 跨两个工作日
        df = _rows_frame([(str(d)[:10], u, a, p) for d, u, a, p in zip(
            days[keep], unit[keep], accum[keep], pct[keep])])
        g = build_growth(df, nav_based=True)
        official = pct[keep] / 100.0
        official[i + 1] = unit[i + 2] / unit[i] - 1.0
        assert np.allclose(g, official, atol=1e-12)
        # 对照：若误按「单位净值+假分红」，相邻上涨日会多算约 (r−1)×涨幅
        # （实测 2024-09-30 000030：官方 +8.35% 被算成 +15.46%）
        u, a = unit[keep], accum[keep]
        j = 1 + int(np.argmax(official[1:16]))
        bogus = ((u[j] + max((a[j] - u[j]) - (a[j - 1] - u[j - 1]), 0.0))
                 / u[j - 1] - 1.0)
        assert g[j] == pytest.approx(official[j], abs=1e-12)
        assert bogus - g[j] > 0.002

    def test_accum_missing_keeps_pct_chain(self):
        """累计净值缺失 → 分红无从判断，退回日增长率链（与默认模式一致）。"""
        from app.dca_backtest import build_growth
        df = _rows_frame([(d, u, np.nan, p) for d, u, _a, p in _TIANTIAN_ROWS])
        assert np.allclose(build_growth(df, nav_based=True),
                           build_growth(df))

    def test_default_mode_unchanged(self):
        """回测链路（默认模式）逐位不变：仍按日增长率连乘（夜更回测锚）。"""
        from app.dca_backtest import build_growth, prep_window
        df = _rows_frame(_TIANTIAN_ROWS)
        pct = df["pct_chg"].to_numpy(dtype=float) / 100.0
        assert np.allclose(build_growth(df), pct)
        assert np.allclose(build_growth(df, nav_based=False), pct)
        _dates, adj = prep_window(df, None)
        assert np.allclose(adj, np.cumprod(1.0 + pct))


class TestPlanSubRate:
    """计划可配实际申购费率（六十轮）：000311 名义 1.20% × 一折 = 0.12%，
    类型近似（指数 1.5% × 0.1 = 0.15%）多扣约 2 元；不配置时沿用近似。"""

    def test_sub_rate_override_matches_tiantian(self):
        """天天基金成交记录：7042 元、12-11 净值 2.4590、申购费 8.44（外扣法
        0.12%）、确认份额 2860.33；12-22 净值 2.4460 → 市值 6996.37、-0.648%。

        计划页按复权净值折算份额、不做「份额保留两位小数」的登记截断，
        市值 6996.38（多 1 分），浮盈率同为 -0.648%。"""
        out = _tiantian_plan(sub_rate=0.0012)
        tt_value = round(2860.33 * 2.446, 2)          # 6996.37
        assert abs(out["state"]["value"] - tt_value) <= 0.02
        assert out["state"]["value"] == pytest.approx(
            round(7042.0 / 1.0012 / 2.459 * 2.446, 2), abs=0.01)
        assert out["state"]["profit_rate"] == pytest.approx(
            tt_value / 7042.0 - 1.0, abs=5e-6)
        assert round(out["state"]["profit_rate"] * 100, 3) == -0.648
        assert out["plan"]["sub_rate"] == pytest.approx(0.0012)
        assert out["plan"]["sub_rate_custom"] is True

    def test_default_type_approximation_unchanged(self):
        out = _tiantian_plan()
        assert out["plan"]["sub_rate"] == pytest.approx(0.0015)
        assert out["plan"]["sub_rate_custom"] is False
        assert out["state"]["value"] == pytest.approx(
            round(7042.0 / 1.0015 / 2.459 * 2.446, 2), abs=0.01)

    def test_zero_sub_rate_is_an_explicit_override(self):
        """0 是合法配置（零申购费渠道），不能当成「未配置」。"""
        out = _tiantian_plan(sub_rate=0.0)
        assert out["plan"]["sub_rate"] == 0.0
        assert out["plan"]["sub_rate_custom"] is True
        assert out["state"]["value"] == pytest.approx(
            round(7042.0 / 2.459 * 2.446, 2), abs=0.01)

    def test_fetch_uses_saved_sub_rate(self, monkeypatch):
        """GET /plan 按落库 sub_rate 重放，saved_prefs / plan 一并透传。"""
        import datetime as dt
        import app.dca_plan as dp

        store = _FullPrefsConn(
            prefs={"000311": {"tp": 0.3, "method": "pl_ladder_stop",
                              "base": 7042.0, "buy_day": 10,
                              "start_date": dt.date(2026, 12, 10),
                              "sub_rate": 0.0012}},
            settings={"dca_plan_active_code": "000311"})
        basic = pd.DataFrame(
            {"name": ["景顺长城沪深300指数增强A"],
             "fund_type": ["指数型-股票"], "delisted": [False]},
            index=pd.Index(["000311"], name="code"))
        monkeypatch.setattr(dp.psycopg, "connect", lambda *a, **kw: store)
        monkeypatch.setattr(dp, "_load_nav",
                            lambda conn, codes: _rows_frame(_TIANTIAN_ROWS))
        monkeypatch.setattr(dp, "_load_basic",
                            lambda conn, codes: basic.loc[
                                [c for c in codes if c in basic.index]])
        monkeypatch.setattr(dp, "_load_manual", lambda conn, code: [
            {"id": 1, "date": "2026-12-11", "amount": 7042.0}])
        out = dp.fetch_dca_plan("dsn")
        assert out["status"] == "up", out
        assert out["plan"]["sub_rate"] == pytest.approx(0.0012)
        assert out["plan"]["sub_rate_custom"] is True
        assert out["saved_prefs"]["sub_rate"] == pytest.approx(0.0012)
        assert abs(out["state"]["value"] - round(2860.33 * 2.446, 2)) <= 0.02

    def test_fetch_without_saved_sub_rate_uses_type_approximation(self,
                                                                   monkeypatch):
        """未配置 sub_rate（旧桩 6 列/值为 None）→ plan.sub_rate 为类型近似、
        sub_rate_custom=False，响应字段齐全。"""
        import datetime as dt
        import app.dca_plan as dp

        for sub in ("absent", None):
            prefs = {"tp": 0.3, "method": "pl_ladder_stop", "base": 7042.0,
                     "buy_day": 10, "start_date": dt.date(2026, 12, 10)}
            if sub != "absent":
                prefs["sub_rate"] = sub
            store = _FullPrefsConn(
                prefs={"000311": prefs},
                settings={"dca_plan_active_code": "000311"})
            basic = pd.DataFrame(
                {"name": ["景顺长城沪深300指数增强A"],
                 "fund_type": ["指数型-股票"], "delisted": [False]},
                index=pd.Index(["000311"], name="code"))
            monkeypatch.setattr(dp.psycopg, "connect", lambda *a, **kw: store)
            monkeypatch.setattr(dp, "_load_nav",
                                lambda conn, codes: _rows_frame(_TIANTIAN_ROWS))
            monkeypatch.setattr(dp, "_load_basic", lambda conn, codes: basic)
            out = dp.fetch_dca_plan("dsn")
            assert out["status"] == "up", out
            assert out["plan"]["sub_rate"] == pytest.approx(0.0015)
            assert out["plan"]["sub_rate_custom"] is False
            assert out["saved_prefs"]["sub_rate"] is None

    def test_config_saves_preserves_and_clears_sub_rate(self, monkeypatch):
        """POST /config：单独传 sub_rate 落库；不传保留；显式 null 清除。"""
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        import app.dca_plan as dp

        store = _FullPrefsConn(prefs={
            "000311": {"tp": 0.3, "method": "pl_ladder_stop", "base": 7042.0,
                       "buy_day": 10}})
        app = FastAPI()
        dp.register_dca_plan_route(app)
        monkeypatch.setattr(dp.psycopg, "connect", lambda *a, **kw: store)
        client = TestClient(app)

        r = client.post("/api/funds/dca/plan/config",
                        json={"code": "000311", "sub_rate": 0.0012})
        assert r.status_code == 200
        assert r.json()["sub_rate"] == pytest.approx(0.0012)
        assert store.prefs["000311"]["sub_rate"] == pytest.approx(0.0012)

        r2 = client.post("/api/funds/dca/plan/config",
                         json={"code": "000311", "base": 8000})
        assert r2.status_code == 200
        assert r2.json()["sub_rate"] == pytest.approx(0.0012)
        assert store.prefs["000311"]["base"] == pytest.approx(8000.0)

        r3 = client.post("/api/funds/dca/plan/config",
                         json={"code": "000311", "sub_rate": None})
        assert r3.status_code == 200
        assert r3.json()["sub_rate"] is None
        assert store.prefs["000311"]["sub_rate"] is None

    def test_config_rejects_invalid_sub_rate(self, monkeypatch):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from app.dca_plan import register_dca_plan_route

        app = FastAPI()
        register_dca_plan_route(app)
        client = TestClient(app)
        for body in ({"code": "000311", "sub_rate": True},
                     {"code": "000311", "sub_rate": "abc"},
                     {"code": "000311", "sub_rate": -0.001},
                     {"code": "000311", "sub_rate": 0.2}):
            r = client.post("/api/funds/dca/plan/config", json=body)
            assert r.status_code == 400, (body, r.status_code)




