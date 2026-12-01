"""「截止上次止盈日（已落袋）」统计测试（全史窗口，2026-12-01 三十二轮口径更正）。

口径（2026-12-01 用户明确：「止盈后收益率」是自开始定投到「上次止盈日」的
收益率和年化，不含上次止盈日之后正在进行中的当前轮浮盈浮亏）：
- 全史窗口：上次止盈日在全史回测里取，统计区段 = 开始定投 → 上次止盈日
  全部已止盈轮次（与「已落袋收益」完全同口径，满足
  cur_profit_rate ≡ realized / cur_invested）；
- 未止盈基金（rounds=0）四组字段全 None，前端显示 —（已落袋收益恒 0 元）；
- 末日恰止盈（last_tp == dates[-1]）：无残余当前轮 → cur_invested ≡ invested、
  cur_profit_rate ≡ profit_rate、cur_xirr ≡ xirr；
- 止盈后独立性：上次止盈日之后净值大涨大跌，均不影响已落袋投入/收益率/年化；
- 年化 XIRR 同窗口口径：开始定投至上次止盈日跨度 <90 天（MIN_SPAN_DAYS）置 None；
- 费用口径：last_tp / cur_invested / cur_profit_rate / cur_xirr 三口径各一份
  （外扣费率不同使止盈触发日与轮次位移，各口径独立累计）；
- 存储：fund_dca_tp_result 含全组 12 列（DDL 幂等迁移）；
- API：排行端点 SELECT/_LIST_COLS/排序白名单（full_cur_xirr /
  full_cur_profit_rate 随费用口径），summary 端点行内附同组字段
  （弹窗按 tp/fee 切换取值）。
"""

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient

from app.main import create_app  # noqa: E402

from test_fund_dca_tp import FakeConn  # noqa: E402

CUR_COLS = ["full_last_tp", "full_last_tp_disc", "full_last_tp_nom",
            "full_cur_invested", "full_cur_invested_disc",
            "full_cur_invested_nom",
            "full_cur_profit_rate", "full_cur_profit_rate_disc",
            "full_cur_profit_rate_nom",
            "full_cur_xirr", "full_cur_xirr_disc", "full_cur_xirr_nom"]

DEAD_DSN = "postgresql://nobody:x@127.0.0.1:59999/none"


@pytest.fixture
def client():
    return TestClient(create_app())


def _series(growth, start="2024-01-01"):
    """日频复权净值序列：growth 为每日增长率列表。"""
    dates = pd.DatetimeIndex(pd.date_range(start, periods=len(growth),
                                           freq="D"))
    adj = np.cumprod(1.0 + np.asarray(growth, dtype=float))
    return dates, adj


# ===== 引擎：_finalize_tp_state 截止上次止盈日（已落袋）字段 =====

def _inputs():
    """两基金 420 天合成序列（成长先锋 + 恒平）。"""
    dates = pd.date_range("2024-01-01", periods=420, freq="D")
    navs = []
    a = np.cumprod(1.0 + np.full(420, 0.0025))
    for i, d in enumerate(dates):
        navs.append(("000001", d, round(float(a[i]), 6),
                     round(float(a[i]), 6), 0.25))
        navs.append(("000002", d, 1.0, 1.0, 0.0))
    nav = pd.DataFrame(navs, columns=["code", "nav_date", "unit_nav",
                                      "accum_nav", "pct_chg"])
    basic = pd.DataFrame(
        {"name": {"000001": "成长先锋混合A", "000002": "稳如磐石混合A"},
         "fund_type": {"000001": "混合型-偏股", "000002": "混合型-偏股"},
         "delisted": {"000001": False, "000002": False}})
    scale_map = {"000001": {"scale_yi": 12.5, "scale_date": "2026-09-30"},
                 "000002": {"scale_yi": 3.2, "scale_date": "2026-09-30"}}
    return nav, basic, scale_map


class TestSimulateCurrentRound:
    """simulate / simulate_multi 输出的「开始定投→上次止盈日」四字段。"""

    def test_realized_fields_after_single_tp_and_post_tp_independence(self):
        """单轮止盈后（第 120 天 +25% 触发 20% 止盈，含 1/2/3/4 月 4 期共 4000 元）：
        - last_tp = 止盈日、cur_invested = 4000（只计已止盈轮次，不含止盈后月投）；
        - cur_profit_rate == realized / cur_invested == 0.25；
        - cur_xirr 精确等于 xirr(d <= last_tp)（防原 309 行重复追加 end_value
          导致年化翻倍 bug 回潮）；
        - 止盈后末日暴跌 -50% 与暴涨 +100% 两组序列，已落袋三字段逐位一致
          （严格不含当前持仓浮盈浮亏）。"""
        from app import dca_backtest as mod
        g_drop = np.zeros(240)
        g_drop[120] = 0.25   # 2024-04-30（1/1、2/1、3/1、4/1 共 4 期）止盈
        g_drop[-1] = -0.50   # 止盈后残余轮暴跌
        g_boom = g_drop.copy()
        g_boom[-1] = 0.15    # 止盈后残余轮上涨（未触发第二轮 20% 止盈）

        dates, adj_drop = _series(g_drop)
        _, adj_boom = _series(g_boom)
        r_drop = mod.simulate(dates, adj_drop)
        r_boom = mod.simulate(dates, adj_boom)

        assert r_drop["rounds"] == 1
        assert r_drop["last_tp"] == "2024-04-30"
        assert r_drop["cur_invested"] == pytest.approx(4000.0)
        assert r_drop["realized"] == pytest.approx(1000.0)
        assert r_drop["cur_profit_rate"] == pytest.approx(0.25)
        # 精确 XIRR 锚：只含 d <= last_tp 的现金流（绝不重复计入 end_value）
        last_tp_ts = pd.Timestamp(r_drop["last_tp"])
        expected_xirr = mod.xirr(
            [(d, a) for d, a in r_drop["flows"] if d <= last_tp_ts])
        assert r_drop["cur_xirr"] == pytest.approx(expected_xirr, rel=1e-6)
        # 止盈后独立性锚：残余轮暴跌 vs 上涨，已落袋三字段完全不变
        for k in ("last_tp", "cur_invested", "cur_profit_rate", "cur_xirr",
                  "realized"):
            assert r_drop[k] == pytest.approx(r_boom[k]) \
                if isinstance(r_drop[k], float) else r_drop[k] == r_boom[k]

    def test_multi_round_accumulates_all_completed_rounds(self):
        """多轮止盈：cur_invested = Σ全部已止盈轮次投入，cur_profit_rate =
        realized / cur_invested，cur_xirr = xirr(d <= last_tp)。"""
        from app import dca_backtest as mod
        dates, adj = _series(np.full(420, 0.0025))
        res = mod.simulate(dates, adj)
        assert res["rounds"] >= 2
        ev_inv = sum(ev[5] for ev in res["round_events"])
        ev_net = sum(ev[8] for ev in res["round_events"])
        assert res["cur_invested"] == pytest.approx(ev_inv, abs=0.02)
        assert res["realized"] == pytest.approx(ev_net, abs=0.05)
        assert res["cur_profit_rate"] == pytest.approx(
            res["realized"] / res["cur_invested"], abs=1e-4)
        last_tp_ts = pd.Timestamp(res["last_tp"])
        expected_xirr = mod.xirr(
            [(d, a) for d, a in res["flows"] if d <= last_tp_ts])
        assert res["cur_xirr"] == pytest.approx(expected_xirr, rel=1e-6)

    def test_cur_fields_none_when_no_tp(self):
        """从未止盈：四字段全 None（已落袋收益恒 0）。"""
        from app import dca_backtest as mod
        dates, adj = _series(np.zeros(200))
        res = mod.simulate(dates, adj)
        assert res["rounds"] == 0
        assert res["last_tp"] is None
        assert res["cur_invested"] is None
        assert res["cur_profit_rate"] is None
        assert res["cur_xirr"] is None
        assert res["realized"] == 0.0

    def test_cur_fields_equal_full_when_tp_on_last_day(self):
        """末日恰止盈：无进行中残余轮 → cur_invested ≡ invested、
        cur_profit_rate ≡ profit_rate、cur_xirr ≡ xirr（精确等价不变量）。"""
        from app import dca_backtest as mod
        g = np.zeros(200)
        g[-1] = 0.25
        dates, adj = _series(g)
        res = mod.simulate(dates, adj)
        assert res["rounds"] == 1
        assert res["last_tp"] == str(dates[-1].date())
        assert res["cur_invested"] == pytest.approx(res["invested"])
        assert res["cur_profit_rate"] == pytest.approx(res["profit_rate"])
        assert res["cur_xirr"] == pytest.approx(res["xirr"])

    def test_cur_xirr_none_when_short_span(self):
        """开始定投到上次止盈日不足 90 天：XIRR 置 None（MIN_SPAN_DAYS 同口径），
        已落袋投入与止盈后收益率照常给出。"""
        from app import dca_backtest as mod
        g = np.zeros(240)
        g[14] = 0.25      # 第 14 天（01-15）即止盈，跨度仅 14 天 < 90 天
        dates, adj = _series(g)
        res = mod.simulate(dates, adj)
        assert res["rounds"] == 1
        assert res["cur_invested"] == pytest.approx(1000.0)
        assert res["cur_profit_rate"] == pytest.approx(0.25)
        assert res["cur_xirr"] is None

    def test_cur_fee_variants(self):
        """含费三口径：申赎费折损 → nom 止盈后收益率低于 gross；
        且三口径各自满足 cur_profit_rate == realized / cur_invested。"""
        from app import dca_backtest as mod
        g = np.zeros(240)
        g[120] = 0.25     # 跨度 120 天 ≥ 90，三口径均产出年化
        dates, adj = _series(g)
        fee = mod.fee_schedules_for("测试混合A", "混合型-偏股")
        res_g = mod.simulate(dates, adj, fee=None)
        res_d = mod.simulate(dates, adj, fee["disc"])
        res_n = mod.simulate(dates, adj, fee["nom"])
        for res in (res_g, res_d, res_n):
            assert set(res) >= {"last_tp", "cur_invested",
                                "cur_profit_rate", "cur_xirr"}
            assert res["cur_profit_rate"] == pytest.approx(
                res["realized"] / res["cur_invested"], abs=1e-4)
        assert res_n["cur_profit_rate"] < res_g["cur_profit_rate"]
        assert res_n["cur_xirr"] is not None
        assert res_n["cur_xirr"] < res_g["cur_xirr"]


# ===== 编排：run_backtest_tp 结果行携带全史截止止盈日字段 =====

def _nav_frame(growth, code="000001"):
    dates = pd.date_range("2024-01-01", periods=len(growth), freq="D")
    unit = np.cumprod(1.0 + np.asarray(growth, dtype=float))
    return pd.DataFrame({
        "code": code, "nav_date": dates, "unit_nav": unit,
        "accum_nav": unit, "pct_chg": np.asarray(growth, dtype=float) * 100,
    })


class TestRunBacktestCurFields:
    def test_rows_carry_full_cur_fields_tp_engine(self):
        """引擎行带全套 full_cur_* 九字段（invested/profit_rate/xirr 各三口径）
        + full_last_tp* 三字段共 12 列。"""
        from app import dca_backtest as mod
        nav, basic, scale_map = _inputs()
        rows, _rounds = mod.run_backtest_tp(nav, basic, scale_map,
                                            method="amount")
        cur_keys = [k for k in rows[0] if k.startswith("full_cur_")]
        assert len(cur_keys) == 9
        row20 = next(r for r in rows if r["tp"] == 0.20)
        assert row20["tp"] == 0.20
        for col in CUR_COLS:
            assert col in row20, col

    def test_flat_fund_rows_none(self):
        """从未止盈基金：行内 12 字段全 None（存储写 NULL，前端显示 —）。"""
        from app import dca_backtest as mod
        nav = _nav_frame(np.zeros(200))
        basic = pd.DataFrame({"name": ["测试混合A"], "fund_type": ["混合型-偏股"],
                              "delisted": [False]},
                             index=pd.Index(["000001"], name="code"))
        rows, _ = mod.run_backtest_tp(nav, basic, {}, thresholds=(0.20,))
        row = rows[0]
        for col in CUR_COLS:
            assert row[col] is None, col


# ===== 存储：DDL 迁移与列清单 =====

class TestStoreCurColumns:
    def test_tp_ddl_has_cur_columns(self):
        """多阈值表同组 12 列（CREATE 内或 ALTER 幂等补列均可）。"""
        from app.dca_store import TP_DDL
        for col in CUR_COLS:
            assert col in TP_DDL, col

    def test_cols_classification(self):
        """INSERT 列清单含 12 字段；日期/浮点分类正确（CSV 导入类型转换）。"""
        from app.dca_store import _COLS, _DATE_COLS, _FLOAT_COLS
        for col in CUR_COLS:
            assert col in _COLS, col
        for col in ("full_last_tp", "full_last_tp_disc", "full_last_tp_nom"):
            assert col in _DATE_COLS, col
        for col in ("full_cur_invested", "full_cur_invested_disc",
                    "full_cur_invested_nom",
                    "full_cur_profit_rate",
                    "full_cur_profit_rate_disc", "full_cur_profit_rate_nom",
                    "full_cur_xirr", "full_cur_xirr_disc", "full_cur_xirr_nom"):
            assert col in _FLOAT_COLS, col
            assert col not in _DATE_COLS, col

    def test_tp_row_builder_and_insert_align(self):
        """引擎行 dict → tp 表 INSERT：12 字段值逐位落位。"""
        from app.dca_backtest import run_backtest_tp
        from app.dca_store import _TP_COLS, import_tp_rows
        g = np.zeros(240)
        g[120] = 0.25
        nav = _nav_frame(g)
        basic = pd.DataFrame({"name": ["测试混合A"], "fund_type": ["混合型-偏股"],
                              "delisted": [False]},
                             index=pd.Index(["000001"], name="code"))
        tp_rows, _ = run_backtest_tp(nav, basic, {}, thresholds=(0.20,))
        for r in tp_rows:            # 引擎行无 alive（日更路径回填），导入需齐列
            r["alive"] = True
        conn = FakeConn()
        import_tp_rows(conn, tp_rows, params={})
        sql, seq = conn.cursor_obj.batch[0]
        cols = sql.split("(", 1)[1].split(")", 1)[0].split(", ")
        assert cols == _TP_COLS
        i = cols.index("full_last_tp")
        assert seq[0][i] == "2024-04-30"
        inv_i = cols.index("full_cur_invested_nom")
        assert seq[0][inv_i] == pytest.approx(4000.0)


# ===== API：排行端点与 summary 端点 =====

class TestApiCurColumns:
    def test_cur_sortable_fee_suffix(self):
        """排序白名单：止盈后年化/收益率随费用口径带后缀落 r 表。"""
        from app.dca_api import _list_sort_col
        assert _list_sort_col("full_cur_xirr", "_nom") == "r.full_cur_xirr_nom"
        assert (_list_sort_col("full_cur_profit_rate", "")
                == "r.full_cur_profit_rate")
        assert (_list_sort_col("full_cur_profit_rate", "_disc")
                == "r.full_cur_profit_rate_disc")

    def test_tp_list_rows_contract_smoke(self):
        """tp 列表端点冒烟：真实 app 注册后 200；up 时行含 full_cur_* 键，
        down 按降级约定 200+空 rows（细粒度行圆整/ISO 契约锚在
        test_fund_dca_tp.py 路由测试）。"""
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        import app.dca_api as dca_mod

        app = FastAPI()
        dca_mod.register_fund_dca_routes(app)
        client = TestClient(app)
        resp = client.get("/api/funds/dca/tp",
                          params={"equity": "false", "method": "amount",
                                  "tp": "0.20"})
        assert resp.status_code == 200
        body = resp.json()
        if body.get("status") == "up" and body.get("rows"):
            r = body["rows"][0]
            assert "full_cur_xirr" in r and "full_last_tp" in r
        else:
            assert body.get("status") == "down"
