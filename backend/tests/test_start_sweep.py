"""任意起点胜率实验（start_sweep，2026-12-07 五十二轮）测试。

覆盖：
- 月级快速模拟锚定：run_fund_sweep 全网格每一行与
  simulate_tp_variant(fixed_tp=1e9) 同窗结果 invested/final_value/
  profit_rate/xirr/months_buys 逐字段全等（nom 费率调度、跨多档赎回费
  持有期、跨月首买入；fee=None 无费口径同锚）——防「自造口径漂移」，
  与 tp_compare 锚定同一严格度；
- simulate_multi 不止盈基线复锚（同窗单 H 对照）；
- window_bounds 边界：数据右端不满 H 年 → None（该组合无行）；
  满期月整月断档 → 回退满期月前最后一个净值日；
- simulate_window_monthly 直测：span < MIN_SPAN_DAYS → xirr/win=None；
- aggregate_cells：胜率/中位/分位数学、win=None 行剔除、灰格
  （n < gray_min）不进最惨起点、曲线池化口径；
- 端点：路由注册进 create_app；死 DSN → 200 down（降级契约同族）。
"""

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.dca_backtest import (FeeSchedule, prep_window,     # noqa: E402
                              simulate_multi)
from app.start_sweep import (GRAY_MIN, HORIZONS, aggregate_cells,  # noqa: E402
                             run_fund_sweep, simulate_window_monthly,
                             window_bounds, ym_add, ym_array)
from app.tp_compare import simulate_tp_variant               # noqa: E402

DEAD_DSN = "postgresql://nobody:x@127.0.0.1:59999/none"
NOM_FEE = FeeSchedule(sub_rate=0.015,
                      redeem_tiers=((7, 0.015), (365, 0.005), (730, 0.0025)))

# 锚定序列（固定种子）：8 年日频，牛熊交替——跨多个赎回费档与月首边界
_RNG = np.random.default_rng(20261207)


def _growth(n=2100):
    drift = np.where((_RNG.random(n) < 0.02), -0.02, 0.0)   # 偶发跳空下跌
    return 0.0002 + 0.0004 * np.sin(np.arange(n) / 60.0) + drift \
        + _RNG.normal(0, 0.008, n)


def _nav_frame(growth, code="000001"):
    dates = pd.date_range(start="2019-01-02", periods=len(growth), freq="D")
    unit = np.cumprod(1.0 + np.asarray(growth, dtype=float))
    return pd.DataFrame({"code": code, "nav_date": dates, "unit_nav": unit,
                         "accum_nav": unit,
                         "pct_chg": np.asarray(growth, dtype=float) * 100})


# ===== 月级快速模拟锚定 =====

class TestAnchor:
    def test_full_grid_anchor_vs_tp_variant_hold(self):
        """全网格每行 ≡ simulate_tp_variant(fixed_tp=1e9) 同窗逐字段。"""
        g = _growth()
        nav = _nav_frame(g)
        prep = prep_window(nav, None)
        assert prep is not None
        dates, adj = prep
        rows = run_fund_sweep(dates, adj, NOM_FEE)
        assert rows, "网格不应为空"
        ym_arr = ym_array(dates)
        ym_first = {}
        for i, ym in enumerate(ym_arr):
            ym_first.setdefault(int(ym), i)
        assert {r["h"] for r in rows}.issubset(set(HORIZONS))
        for r in rows:
            s_idx, e_idx = window_bounds(ym_first, ym_arr, r["start_ym"],
                                         r["h"])
            ds, as_ = dates[s_idx:e_idx + 1], adj[s_idx:e_idx + 1]
            ref = simulate_tp_variant(ds, as_, NOM_FEE, method="amount",
                                      fixed_tp=1e9)
            assert r["months_buys"] == ref["months"]
            assert r["invested"] == ref["invested"]
            assert r["final_value"] == ref["final_value"]
            assert r["profit_rate"] == pytest.approx(ref["profit_rate"],
                                                     abs=0, rel=1e-12)
            assert r["xirr"] == pytest.approx(ref["xirr"], abs=0, rel=1e-10)
            assert r["win"] == (ref["xirr"] > 0)

    def test_anchor_vs_simulate_multi_hold(self):
        """单 H 对照 ≡ 引擎 simulate_multi 不止盈基线（tp_hold 同源）。"""
        g = _growth(1300)
        prep = prep_window(_nav_frame(g), None)
        dates, adj = prep
        ym_arr = ym_array(dates)
        ym_first = {}
        for i, ym in enumerate(ym_arr):
            ym_first.setdefault(int(ym), i)
        ym_s, h = sorted(ym_first)[0], 3
        s_idx, e_idx = window_bounds(ym_first, ym_arr, ym_s, h)
        ref = simulate_multi(dates[s_idx:e_idx + 1], adj[s_idx:e_idx + 1],
                             NOM_FEE, [1e9], method="amount")[1e9]
        rows = [r for r in run_fund_sweep(dates, adj, NOM_FEE, horizons=(h,))
                if r["start_ym"] == ym_s]
        assert len(rows) == 1
        r = rows[0]
        assert r["invested"] == ref["invested"]
        assert r["final_value"] == ref["final_value"]
        assert r["xirr"] == pytest.approx(ref["xirr"], abs=0, rel=1e-10)

    def test_anchor_no_fee(self):
        """fee=None 无费口径同锚（断缴实验 gross 口径兼容）。"""
        g = _growth(900)
        prep = prep_window(_nav_frame(g), None)
        dates, adj = prep
        rows = run_fund_sweep(dates, adj, None, horizons=(1,))
        assert rows
        ym_arr = ym_array(dates)
        ym_first = {}
        for i, ym in enumerate(ym_arr):
            ym_first.setdefault(int(ym), i)
        for r in rows[:20]:
            s_idx, e_idx = window_bounds(ym_first, ym_arr, r["start_ym"], 1)
            ref = simulate_tp_variant(dates[s_idx:e_idx + 1],
                                      adj[s_idx:e_idx + 1], None,
                                      method="amount", fixed_tp=1e9)
            assert r["invested"] == ref["invested"]
            assert r["final_value"] == ref["final_value"]
            assert r["xirr"] == pytest.approx(ref["xirr"], abs=0, rel=1e-10)


# ===== 边界 =====

class TestBounds:
    def _ym_arr(self, dates):
        return ym_array(dates)

    def test_insufficient_history_skipped(self):
        """数据右端不满 H 年 → 无行（H=10 在 8 年数据上全跳过）。"""
        prep = prep_window(_nav_frame(_growth(2100)), None)
        dates, adj = prep
        rows = run_fund_sweep(dates, adj, NOM_FEE)
        assert not any(r["h"] == 10 for r in rows)
        assert any(r["h"] == 1 for r in rows)

    def test_gap_at_end_month_falls_back(self):
        """满期月整月断档 → 清仓回退到满期月前最后一个净值日。"""
        nav = _nav_frame(_growth(900))
        nav = nav[~((nav["nav_date"] >= "2020-01-01")
                    & (nav["nav_date"] <= "2020-01-31"))]   # 满期月整月断档
        prep = prep_window(nav, None)
        dates, adj = prep
        ym_arr = self._ym_arr(dates)
        ym_first = {}
        for i, ym in enumerate(ym_arr):
            ym_first.setdefault(int(ym), i)
        start_ym = sorted(ym_first)[0]      # 2019-01 → 满期月 2020-01 断档
        b = window_bounds(ym_first, ym_arr, start_ym, 1)
        assert b is not None
        s_idx, e_idx = b
        assert int(ym_arr[e_idx]) == ym_add(start_ym, 11)   # 回退到 2019-12
        # 且与引擎同窗锚定仍逐字段一致
        ref = simulate_tp_variant(dates[s_idx:e_idx + 1],
                                  adj[s_idx:e_idx + 1], NOM_FEE,
                                  method="amount", fixed_tp=1e9)
        rows = [r for r in run_fund_sweep(dates, adj, NOM_FEE, horizons=(1,))
                if r["start_ym"] == start_ym]
        assert rows and rows[0]["xirr"] == pytest.approx(ref["xirr"],
                                                         abs=0, rel=1e-10)

    def test_missing_months_skip_buys(self):
        """中途整月停牌 → 跳买不补投，months_buys 与引擎同窗一致。"""
        nav = _nav_frame(_growth(1200))
        nav = nav[~((nav["nav_date"] >= "2020-06-01")
                    & (nav["nav_date"] <= "2020-06-30"))]
        prep = prep_window(nav, None)
        dates, adj = prep
        rows = run_fund_sweep(dates, adj, NOM_FEE, horizons=(3,))
        assert rows
        r = rows[0]
        assert r["start_ym"] == 201901 and r["months_buys"] == 35  # 36−停牌月
        ym_arr = ym_array(dates)
        ym_first = {}
        for i, ym in enumerate(ym_arr):
            ym_first.setdefault(int(ym), i)
        s_idx, e_idx = window_bounds(ym_first, ym_arr, r["start_ym"], 3)
        ref = simulate_tp_variant(dates[s_idx:e_idx + 1],
                                  adj[s_idx:e_idx + 1], NOM_FEE,
                                  method="amount", fixed_tp=1e9)
        assert r["months_buys"] == ref["months"]
        assert r["xirr"] == pytest.approx(ref["xirr"], abs=0, rel=1e-10)

    def test_span_below_min_xirr_none(self):
        """窗口 < MIN_SPAN_DAYS → xirr/win=None（直测单窗口模拟）。"""
        dates = pd.DatetimeIndex(pd.date_range("2024-01-01", periods=40,
                                               freq="D"))
        adj = np.cumprod(1.0 + 0.001 * np.ones(40))
        buy_idx = [0, 20]
        res = simulate_window_monthly(dates, adj, NOM_FEE, buy_idx,
                                      len(dates) - 1)
        assert res["xirr"] is None and res["win"] is None
        assert res["invested"] == 2000.0


# ===== 聚合 =====

class TestAggregate:
    def _rows(self):
        rows = []
        for i in range(320):      # n=320 ≥ gray_min 的格子
            rows.append({"start_ym": 202001, "h": 1,
                         "profit_rate": 0.1, "xirr": 0.05 + i * 1e-5,
                         "win": i < 280})
        for i in range(10):       # n=10 < gray_min 的格子（灰格）
            rows.append({"start_ym": 202101, "h": 1,
                         "profit_rate": -0.2, "xirr": -0.1, "win": False})
        rows.append({"start_ym": 202201, "h": 1, "profit_rate": 0.05,
                     "xirr": None, "win": None})      # 剔除行
        for i in range(400):
            rows.append({"start_ym": 202301, "h": 3,
                         "profit_rate": 0.3, "xirr": 0.08, "win": True})
        return rows

    def test_cells_math_and_none_excluded(self):
        agg = aggregate_cells(self._rows(), gray_min=50)
        cells = {(c["start_ym"], c["h"]): c for c in agg["cells"]}
        assert set(cells) == {(202001, 1), (202101, 1), (202301, 3)}
        c = cells[(202001, 1)]
        assert c["n"] == 320
        assert c["win_rate"] == pytest.approx(280 / 320, abs=1e-6)
        # 存储契约：xirr/pr 聚合值 round 6dp
        assert c["med_xirr"] == pytest.approx(0.051595, abs=1e-9)
        assert c["p25_xirr"] <= c["med_xirr"] <= c["p75_xirr"]

    def test_worst_excludes_gray_cells(self):
        agg = aggregate_cells(self._rows(), gray_min=50)
        worst_h1 = [w for w in agg["worst"] if w["h"] == 1]
        assert all(w["start_ym"] == 202001 for w in worst_h1)   # 灰格不入
        assert worst_h1[0]["win_rate"] == pytest.approx(280 / 320, abs=1e-6)
        assert (202101, 1) not in {(w["start_ym"], w["h"])
                                   for w in agg["worst"]}

    def test_curve_pooled_per_horizon(self):
        agg = aggregate_cells(self._rows(), gray_min=50)
        curve = {c["h"]: c for c in agg["curve"]}
        assert set(curve) == {1, 3}
        assert curve[1]["n"] == 330            # 320 + 10，剔除 win=None 行
        assert curve[1]["win_rate"] == pytest.approx(280 / 330, abs=5e-5)
        assert curve[3]["win_rate"] == 1.0

    def test_default_gray_min_300(self):
        agg = aggregate_cells(self._rows())    # 缺省 GRAY_MIN=300
        worst_h1 = [w for w in agg["worst"] if w["h"] == 1]
        assert all(w["start_ym"] == 202001 for w in worst_h1)


# ===== 端点 =====

class TestStartSweepRoute:
    def test_route_registered_in_main(self):
        from app.main import create_app
        from fastapi.testclient import TestClient
        client = TestClient(create_app())
        paths = {r.path for r in client.app.routes}
        assert "/api/funds/dca/start-sweep" in paths

    def test_route_down_on_dead_dsn(self):
        """/api/funds/dca/start-sweep 死 DSN → 200 down（降级契约同族）。"""
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        import app.config as cfg
        from app.dca_api import register_fund_dca_routes

        app = FastAPI()
        register_fund_dca_routes(app)
        prev = cfg.DATABASE_URL
        cfg.DATABASE_URL = DEAD_DSN
        try:
            client = TestClient(app)
            resp = client.get("/api/funds/dca/start-sweep")
            assert resp.status_code == 200
            body = resp.json()
            assert body["status"] == "down"
            assert body.get("detail")
        finally:
            cfg.DATABASE_URL = prev
