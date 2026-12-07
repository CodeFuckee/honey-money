"""止盈策略对比（tp_compare，2026-12-07 五十一轮）测试。

覆盖：
- simulate_tp_variant 锚定：fixed_tp 模式与引擎 simulate_multi 同参结果
  逐字段全等（gross/disc/nom 全口径 × amount/pl_ladder_stop/dd_ladder
  ——防「自造口径漂移」，与移动止盈共享同一条买入/清算路径）；
- 移动止盈语义：激活线武装、峰值跟踪、回撤触发日精确性、未武装不触发、
  回撤不足不触发、跨轮峰值重置、pl_ladder_stop 停投期无买入扰动；
- 参数校验：fixed_tp 与 activation/retrace 互斥（双给/双缺都 ValueError）；
- compute_tp_compare：14 策略行结构、双窗口、best 标注取 disc XIRR 最大
  （0.5pp 容差并列）、不止盈 rounds=0、固定30% 有轮次；
- 端点：路由注册、死 DSN → 200 down（降级契约同族）。
"""

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.dca_backtest import FeeSchedule, simulate_multi  # noqa: E402
from app.tp_compare import (GRID_ACT, GRID_RET, STAGED_DEFS,  # noqa: E402
                            compute_tp_compare, simulate_staged,
                            simulate_tp_variant)

DEAD_DSN = "postgresql://nobody:x@127.0.0.1:59999/none"
NOM_FEE = FeeSchedule(sub_rate=0.015,
                      redeem_tiers=((7, 0.015), (365, 0.005), (730, 0.0025)))
DISC_FEE = FeeSchedule(sub_rate=0.015 * 0.1,   # 申购一折（行内统计口径）
                       redeem_tiers=((7, 0.015), (365, 0.005), (730, 0.0025)))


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


def _anchor_growth():
    """多轮锚定序列：跌 15%（pl_ladder 加码）→ 涨过 +30%（止盈）→ 再跌
    → 再涨，制造多轮与多档赎回费持有期。"""
    g = np.zeros(200)
    g[20:35] = -0.01    # 浮亏 ≥10% → 1.5×
    g[35:65] = 0.02     # 拉升穿 +30% 固定线
    g[65:85] = -0.015   # 深跌再攒仓
    g[85:125] = 0.02    # 再穿线
    g[125:200] = 0.0
    return g


class TestFixedTpAnchor:
    """锚定：fixed_tp 模式 ≡ 引擎 simulate_multi 同参（防口径漂移）。"""

    def test_anchor_pl_ladder_stop_gross(self):
        g = _anchor_growth()
        dates, adj = _series(g)
        ref = simulate_multi(dates, adj, None, (0.30,),
                             method="pl_ladder_stop")[0.30]
        mine = simulate_tp_variant(dates, adj, None, method="pl_ladder_stop",
                                   fixed_tp=0.30)
        assert mine == ref
        assert ref["rounds"] >= 2   # 序列确实制造了多轮（锚定非平凡）

    def test_anchor_pl_ladder_stop_nom_fee(self):
        g = _anchor_growth()
        dates, adj = _series(g)
        ref = simulate_multi(dates, adj, NOM_FEE, (0.30,),
                             method="pl_ladder_stop")[0.30]
        assert simulate_tp_variant(dates, adj, NOM_FEE,
                                   method="pl_ladder_stop",
                                   fixed_tp=0.30) == ref

    def test_anchor_dd_ladder_gross(self):
        """通用档位分派锚：dd_ladder 下 fixed_tp 模式同样与引擎全等。"""
        g = _anchor_growth()
        dates, adj = _series(g)
        ref = simulate_multi(dates, adj, None, (0.30,),
                             method="dd_ladder")[0.30]
        assert simulate_tp_variant(dates, adj, None, method="dd_ladder",
                                   fixed_tp=0.30) == ref

    def test_anchor_never_tp_buy_path(self):
        """activation=∞（永不武装 ≡ 不止盈）：买入路径与引擎 tp=1e9 全等
        ——证明 trailing 分支的 pl_ladder_stop 档位分派逐位复刻引擎。"""
        g = _anchor_growth()
        dates, adj = _series(g)
        ref = simulate_multi(dates, adj, None, (1e9,),
                             method="pl_ladder_stop")[1e9]
        assert simulate_tp_variant(dates, adj, None, method="pl_ladder_stop",
                                   activation=1e9, retrace=0.10) == ref


class TestTrailingSemantics:
    """移动止盈语义：武装 / 峰值 / 回撤触发 / 跨轮重置。"""

    def test_arms_after_activation_and_exits_on_retrace(self):
        """涨穿激活线武装 → 从峰值回撤满回撤线当日全仓清仓；
        触发日 = 峰值后第一个 pr ≤ 峰值-回撤线 的净值日。"""
        g = np.zeros(75)
        g[31:62] = 0.01    # 2月连涨 31 天：pr 峰值 = 1.01^31-1 ≈ 37.9%（武装）
        g[62:75] = -0.01   # 3月连跌：pr ≤ 峰值-10pp（≈27.9%）即触发
        dates, adj = _series(g)
        res, exits = simulate_tp_variant(
            dates, adj, None, method="pl_ladder_stop",
            activation=0.15, retrace=0.10, keep_extras=True)
        assert res["rounds"] == 1
        assert len(exits) == 1
        exit_date, exit_pr, peak_pr = exits[0]
        assert peak_pr == pytest.approx(1.01 ** 31 - 1, abs=5e-5)  # 4 位小数
        assert exit_pr <= peak_pr - 0.10 + 1e-9
        i_exit = list(dates).index(pd.Timestamp(exit_date))
        i_peak = int(np.argmax(adj))
        assert i_peak < i_exit <= 74            # 峰值后的下跌段触发
        pr_prev = adj[i_exit - 1] / adj[0] - 1  # 前一日尚未满足（首个触发日）
        assert pr_prev > peak_pr - 0.10 + 1e-12
        assert res["round_events"][0][1] == (   # 持有天数 = 触发日-轮起点
            pd.Timestamp(exit_date) - dates[0]).days

    def test_never_arms_below_activation(self):
        """峰值浮盈 < 激活线：随后暴涨暴跌也不清仓（未武装不触发）。"""
        g = np.zeros(60)
        g[31:51] = 0.005    # pr 峰值 ≈ 10.5% < 激活 15%
        g[51:60] = -0.02    # 暴跌也不触发
        dates, adj = _series(g)
        res, exits = simulate_tp_variant(
            dates, adj, None, method="pl_ladder_stop",
            activation=0.15, retrace=0.10, keep_extras=True)
        assert res["rounds"] == 0
        assert exits == []
        assert res["realized"] == 0.0

    def test_no_exit_when_retrace_never_reached(self):
        """武装后回撤不足回撤线：不清仓、拿到期末（期末清算入 flows）。"""
        g = np.zeros(60)
        g[31:46] = 0.01     # 峰值 ≈ 16.1%（≥ 激活 15%，武装）
        g[46:60] = -0.005   # 回撤 ≈ -6.9% < 10pp
        dates, adj = _series(g)
        res, exits = simulate_tp_variant(
            dates, adj, None, method="pl_ladder_stop",
            activation=0.15, retrace=0.10, keep_extras=True)
        assert res["rounds"] == 0
        assert exits == []

    def test_peak_resets_across_rounds(self):
        """两峰两谷：第二峰独立武装（峰值重置），共 2 轮。"""
        g = np.zeros(160)
        g[31:59] = 0.01     # 第一峰（2月）≈ 33.1%
        g[59:80] = -0.01    # 第一谷：触发清仓
        g[80:91] = 0.0      # 3月下旬横盘；4/1 新轮首买
        g[91:116] = 0.01    # 第二峰（4月，新轮低位起涨）≈ 28.2%
        g[116:135] = -0.01  # 第二谷：再触发
        dates, adj = _series(g)
        res, exits = simulate_tp_variant(
            dates, adj, None, method="pl_ladder_stop",
            activation=0.15, retrace=0.10, keep_extras=True)
        assert res["rounds"] == 2
        assert len(exits) == 2
        assert exits[0][2] == pytest.approx(1.01 ** 28 - 1, abs=5e-5)
        assert exits[1][2] < exits[0][2]        # 第二轮峰值独立、更低
        # 两轮触发日都在各自的下跌段
        assert pd.Timestamp(exits[0][0]) < pd.Timestamp("2024-04-01")
        assert pd.Timestamp(exits[1][0]) >= pd.Timestamp("2024-04-01")

    def test_stop_rule_no_buys_during_profit(self):
        """pl_ladder_stop 语义在 trailing 分支不变形：首轮买入后浮盈 ≥0
        整期停投——整段上涨只有 1 笔买入现金流。"""
        g = np.zeros(75)
        g[31:62] = 0.01
        g[62:75] = -0.01
        dates, adj = _series(g)
        res = simulate_tp_variant(dates, adj, None, method="pl_ladder_stop",
                                  activation=0.15, retrace=0.10)
        buys = [f for f in res["flows"] if f[1] < 0]
        assert len(buys) == 1
        assert buys[0][0] == dates[0]

    def test_param_validation(self):
        dates, adj = _series(np.zeros(40))
        with pytest.raises(ValueError):
            simulate_tp_variant(dates, adj, None, fixed_tp=0.30,
                                activation=0.15, retrace=0.10)
        with pytest.raises(ValueError):
            simulate_tp_variant(dates, adj, None)
        with pytest.raises(ValueError):
            simulate_tp_variant(dates, adj, None, activation=0.15)


class TestStagedTp:
    """分批止盈（五十五轮）：锚定 / 部分赎回语义 / 档位一次性 / 跳空穿档。"""

    def test_anchor_single_tranche_is_fixed_tp(self):
        """单档 (0.30, 1.0) 分批 ≡ 引擎固定止盈逐字段全等（gross+nom）。"""
        g = _anchor_growth()
        dates, adj = _series(g)
        for fee in (None, NOM_FEE):
            ref = simulate_multi(dates, adj, fee, (0.30,),
                                 method="pl_ladder_stop")[0.30]
            mine = simulate_staged(dates, adj, fee,
                                   tranches=((0.30, 1.0),))
            mine.pop("partials", None)
            assert mine == ref
            assert ref["rounds"] >= 2

    def test_partial_sell_halves_position_keeps_pr(self):
        """20% 档卖半仓：仓位/成本同比例缩水、pr 不变（不会连环触发）、
        档位每轮只触发一次；回落不重复卖。"""
        g = np.zeros(70)
        g[31:50] = 0.01    # 2月连涨：首日 pr≥20% 部分止盈
        g[50:60] = -0.01   # 回落：20% 档已消耗，不再卖
        g[60:70] = 0.0
        dates, adj = _series(g)
        res = simulate_staged(dates, adj, None,
                              tranches=((0.20, 0.5), (0.35, 1.0)))
        assert res["rounds"] == 0          # 未到 35% 清仓档
        assert len(res["partials"]) == 1   # 20% 档只触发一次
        d, pr, f, navv = res["partials"][0]
        assert f == 0.5
        assert pr == pytest.approx(1.01 ** 19 - 1, abs=5e-5)  # 首个 ≥20% 日
        # 部分止盈现金流 = 买入 + 半仓赎回 + 期末清算
        pos_flows = [fl for fl in res["flows"] if fl[1] > 0]
        assert len(pos_flows) == 2
        assert res["realized"] > 0         # 半仓落袋为正
        # realized 按 finalize 惯例圆整 2 位（引擎同款）
        assert res["realized"] == pytest.approx(
            pos_flows[0][1] - 500.0, abs=0.01)   # 落袋 − 半仓成本（无费）

    def test_gap_through_two_tranches_same_day(self):
        """单日跳空直接穿两档：当日依序部分止盈 + 清仓，rounds=1。"""
        g = np.zeros(60)
        g[31:45] = 0.005   # 爬到 ~7%
        g[45] = 0.28       # 单日暴涨穿 20% 与 35% 两档
        dates, adj = _series(g)
        res = simulate_staged(dates, adj, None,
                              tranches=((0.20, 0.5), (0.35, 1.0)))
        assert res["rounds"] == 1
        assert len(res["partials"]) == 1
        assert res["partials"][0][0] == res["round_events"][0][0]  # 同日
        assert res["last_tp"] is not None

    def test_clear_resets_tranche_index(self):
        """清仓开新一轮后档位表重置：新轮 20% 档可再次部分止盈。"""
        g = np.zeros(150)
        g[31:45] = 0.005
        g[45] = 0.28       # 第一轮：跳空穿两档清仓
        g[46:60] = 0.0     # 新轮 4/1 首买（invested=0 → 1×）
        g[91:110] = 0.01   # 第二轮涨到 ~20%+ 部分止盈
        dates, adj = _series(g)
        res = simulate_staged(dates, adj, None,
                              tranches=((0.20, 0.5), (0.35, 1.0)))
        assert res["rounds"] == 1
        assert len(res["partials"]) == 2   # 两轮各触发一次 20% 档
        assert res["partials"][0][0] != res["partials"][1][0]
        assert pd.Timestamp(res["partials"][1][0]) >= pd.Timestamp("2024-04-01")

    def test_staged_rows_exits_kinds(self):
        """compute 层 staged 行 exits 带 kind（clear=清仓轮、partial=部分
        止盈），clear 条数 = rounds。"""
        nav = _nav_frame(_anchor_growth())
        out = compute_tp_compare(nav, {"name": "测试A", "fund_type":
                                       "指数型-股票"},
                                 method="pl_ladder_stop")
        row = out["windows"]["full"]["rows"]["staged_20_35"]
        kinds = {e["kind"] for e in row["exits"]}
        assert kinds <= {"clear", "partial"}
        assert sum(1 for e in row["exits"]
                   if e["kind"] == "clear") == row["rounds"]
        for e in row["exits"]:
            if e["kind"] == "partial":
                assert e["fraction"] in (0.5,)
                assert e["nav"] > 0


# ===== compute_tp_compare =====

class TestComputeTpCompare:
    def test_eighteen_strategies_two_windows(self):
        """五十五轮起含分批止盈家族：14 + 4 staged = 18。"""
        nav = _nav_frame(_anchor_growth())
        out = compute_tp_compare(nav, {"name": "测试A", "fund_type":
                                       "指数型-股票"},
                                 method="pl_ladder_stop")
        assert out["status"] == "up"
        assert len(out["strategies"]) == 18
        kinds = {s["kind"] for s in out["strategies"]}
        assert kinds == {"fixed", "trailing", "staged", "none"}
        keys = {s["key"] for s in out["strategies"]}
        assert keys == {"fixed30", "none"} | {
            f"trail_{int(a * 100)}_{int(r * 100)}"
            for a in GRID_ACT for r in GRID_RET if r < a} | \
            {d[0] for d in STAGED_DEFS}
        assert set(out["windows"]) == {"w10", "full"}
        for w in out["windows"].values():
            assert set(w["rows"]) == keys
            assert w["best"] and set(w["best"]) <= keys

    def test_best_is_disc_xirr_argmax_with_tolerance(self):
        """best 取该窗口 disc XIRR 最大值（0.5pp 容差并列），
        且 best 行的 xirr_disc 确为全表最大。"""
        nav = _nav_frame(_anchor_growth())
        out = compute_tp_compare(nav, {"name": "测试A", "fund_type":
                                       "指数型-股票"},
                                 method="pl_ladder_stop")
        for w in out["windows"].values():
            xs = {k: r["xirr_disc"] for k, r in w["rows"].items()
                  if r["xirr_disc"] is not None}
            top = max(xs.values())
            assert {k for k, v in xs.items()
                    if v >= top - 0.005} == set(w["best"])
            assert w["rows"][w["best"][0]]["xirr_disc"] == top

    def test_none_rounds_zero_and_fixed30_has_rounds(self):
        nav = _nav_frame(_anchor_growth())
        out = compute_tp_compare(nav, {"name": "测试A", "fund_type":
                                       "指数型-股票"},
                                 method="pl_ladder_stop")
        assert out["windows"]["full"]["rows"]["none"]["rounds"] == 0
        assert out["windows"]["full"]["rows"]["fixed30"]["rounds"] >= 2
        # 均持有天数：有轮次时非空、无轮次为 None
        assert out["windows"]["full"]["rows"]["none"]["avg_hold_days"] is None
        assert out["windows"]["full"]["rows"]["fixed30"]["avg_hold_days"] > 0

    def test_fixed30_row_equals_engine(self):
        """行数字段与引擎直算一致：xirr_nom 对 nom 场景、行内统计对
        disc 场景（COMPARE_FEE）。"""
        g = _anchor_growth()
        nav = _nav_frame(g)
        out = compute_tp_compare(nav, {"name": "测试A", "fund_type":
                                       "指数型-股票"},
                                 method="pl_ladder_stop")
        row = out["windows"]["full"]["rows"]["fixed30"]
        _, adj = _series(g)
        dates = pd.DatetimeIndex(pd.to_datetime(nav["nav_date"]))
        ref_nom = simulate_multi(dates, adj, NOM_FEE, (0.30,),
                                 method="pl_ladder_stop")[0.30]
        ref_disc = simulate_multi(dates, adj, DISC_FEE, (0.30,),
                                  method="pl_ladder_stop")[0.30]
        assert row["xirr_nom"] == pytest.approx(ref_nom["xirr"])
        assert row["invested"] == pytest.approx(ref_disc["invested"])
        assert row["realized"] == pytest.approx(ref_disc["realized"])
        assert row["rounds"] == ref_disc["rounds"]

    def test_unknown_method_falls_back(self):
        nav = _nav_frame(_anchor_growth())
        out = compute_tp_compare(nav, {"name": "测试A", "fund_type":
                                       "指数型-股票"},
                                 method="no_such_method")
        assert out["status"] == "up"
        assert out["method"] == "pl_ladder_stop"

    def test_exits_match_engine_round_events(self):
        """exits（净值趋势图止盈点）= disc 口径 round_events 的精简投影：
        条数 = 轮次、字段与引擎逐位一致；不止盈 exits 为空。"""
        g = _anchor_growth()
        nav = _nav_frame(g)
        out = compute_tp_compare(nav, {"name": "测试A", "fund_type":
                                       "指数型-股票"},
                                 method="pl_ladder_stop")
        row = out["windows"]["full"]["rows"]["fixed30"]
        _, adj = _series(g)
        dates = pd.DatetimeIndex(pd.to_datetime(nav["nav_date"]))
        ref = simulate_multi(dates, adj, DISC_FEE, (0.30,),
                             method="pl_ladder_stop")[0.30]
        assert len(row["exits"]) == ref["rounds"] == row["rounds"]
        for ex, ev in zip(row["exits"], ref["round_events"]):
            assert ex["date"] == ev[0]
            assert ex["nav"] == ev[4]
            assert ex["pr"] == ev[3]
            assert ex["invested"] == ev[5]
            assert ex["net"] == ev[8]
            assert ex["hold_days"] == ev[1]
            assert ex["kind"] == "clear"
        assert out["windows"]["full"]["rows"]["none"]["exits"] == []
        # trailing 策略也有 exits（移动止盈触发点）
        assert len(out["windows"]["w10"]["rows"]["trail_20_10"]["exits"]) == \
            out["windows"]["w10"]["rows"]["trail_20_10"]["rounds"]

    def test_short_nav_down(self):
        nav = _nav_frame(np.full(1, 0.001))
        out = compute_tp_compare(nav, {"name": "测试A", "fund_type":
                                       "指数型-股票"},
                                 method="pl_ladder_stop")
        assert out["status"] == "down"


# ===== 端点 =====

class TestTpCompareRoute:
    def test_route_registered_in_main(self):
        from app.main import create_app
        from fastapi.testclient import TestClient
        client = TestClient(create_app())
        paths = {r.path for r in client.app.routes}
        assert "/api/funds/dca/tp-compare" in paths

    def test_route_down_on_dead_dsn(self):
        """/api/funds/dca/tp-compare 死 DSN → 200 down（降级契约同族）。"""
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
            resp = client.get("/api/funds/dca/tp-compare",
                              params={"code": "000311"})
            assert resp.status_code == 200
            body = resp.json()
            assert body["status"] == "down"
            assert body.get("detail")
        finally:
            cfg.DATABASE_URL = prev
