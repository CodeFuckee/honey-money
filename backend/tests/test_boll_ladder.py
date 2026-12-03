"""A 股全市场 BOLL 梯度回测（下轨梯买 + 中轨突破加仓 + 上轨清仓）离线测试套件。

按 TDD 测试先行原则编写，覆盖：
- 梯度方案校验（默认 6 组 / 自定义 / 各类非法权重边界）
- BOLL 轨道计算（恒定序列防除零 / 窗口不足 / 精确手算）
- 单股梯度状态机（纯下轨 / 纯中轨 / 抄底+中轨 / 两梯再跌 X% 节流 /
  上轨卖出优先于中轨加仓 / 空仓不触发中轨加仓 / 可选止损复位 /
  next_open 无未来函数 / 精确单边印花税 / 期末未平仓 / 脏开盘价容错）
- 单遍多方案与全市场聚合（单笔数学期望 EV 恒等式 / 波动率 / 下行波动率 /
  最大回撤与 P90 / 最长修复天数 / 卡玛比率 / 仓位利用率 / 退市股对照组）
- 指纹、SQL 形状锚、API 契约（创建/409并发/400校验/详情/分页排序搜索/
  单股复盘/取消/CSV导出/PG 不可达降级 200）
- 启动清单（startup.py）与 NAS 空闲守门（scripts/nas/busy_check.py）联动
"""

import asyncio
import datetime as dt
import importlib.util
import json
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import boll_ladder as bl  # noqa: E402
from app import startup  # noqa: E402
from app.main import create_app  # noqa: E402


# ------------------------------------------------------------ 测试辅助 ----

def _dates(n: int, start: str = "2024-01-02") -> list[str]:
    return [d.strftime("%Y-%m-%d") for d in pd.bdate_range(start, periods=n)]


def _make_ohlc(closes: list[float], opens: list[float] | None = None,
               start: str = "2024-01-02"):
    n = len(closes)
    dates = _dates(n, start=start)
    c = np.asarray(closes, dtype=float)
    o = np.asarray(opens if opens is not None else closes, dtype=float)
    h = np.maximum(o, c) * 1.01
    l = np.minimum(o, c) * 0.99
    return dates, o, h, l, c


def _scheme(sid="s1", name="测试", w1=0.5, w2=0.0, wm=0.5):
    return {"id": sid, "name": name, "w_low1": w1, "w_low2": w2, "w_mid": wm}


# -------------------------------------------------------- 1. 方案校验 ----

class TestValidateSchemes:
    def test_default_schemes_valid_and_six_items(self):
        res = bl.validate_schemes(bl.DEFAULT_SCHEMES)
        assert len(res) == 6
        ids = [s["id"] for s in res]
        assert ids == [
            "low_only", "mid_only", "low70_mid30",
            "low50_mid50", "low30_mid70", "low20_20_mid60",
        ]
        for s in res:
            assert math.isclose(s["w_low1"] + s["w_low2"] + s["w_mid"], 1.0, abs_tol=1e-6)

    def test_rejects_empty_or_non_list(self):
        with pytest.raises(ValueError, match="至少"):
            bl.validate_schemes([])
        with pytest.raises(ValueError):
            bl.validate_schemes(None)

    def test_rejects_too_many_schemes(self):
        many = [_scheme(sid=f"s{i}", name=f"方案{i}") for i in range(13)]
        with pytest.raises(ValueError, match="最多"):
            bl.validate_schemes(many)

    def test_rejects_negative_or_nan_or_sum_not_one(self):
        with pytest.raises(ValueError, match="非负"):
            bl.validate_schemes([_scheme(w1=-0.1, w2=0.0, wm=1.1)])
        with pytest.raises(ValueError, match="有限"):
            bl.validate_schemes([_scheme(w1=float("nan"), w2=0.0, wm=1.0)])
        with pytest.raises(ValueError, match="之和"):
            bl.validate_schemes([_scheme(w1=0.4, w2=0.0, wm=0.4)])

    def test_rejects_tier2_without_tier1(self):
        with pytest.raises(ValueError, match="第 1 梯"):
            bl.validate_schemes([_scheme(w1=0.0, w2=0.3, wm=0.7)])

    def test_rejects_duplicate_ids_or_blank_id(self):
        with pytest.raises(ValueError, match="重复"):
            bl.validate_schemes([_scheme(sid="dup"), _scheme(sid="dup", name="另一个")])
        with pytest.raises(ValueError, match="标识"):
            bl.validate_schemes([_scheme(sid="   ")])


# -------------------------------------------------------- 2. BOLL 指标 ----

class TestComputeBoll:
    def test_flat_series_sd_zero_no_nan_after_window(self):
        c = np.full(30, 10.0)
        mid, upper, lower, sd = bl.compute_boll(c, window=20, alpha=2.0)
        assert np.all(np.isnan(mid[:19]))
        assert np.allclose(mid[19:], 10.0)
        assert np.allclose(sd[19:], 0.0)
        assert np.allclose(upper[19:], 10.0)
        assert np.allclose(lower[19:], 10.0)

    def test_matches_manual_rolling_mean_and_sample_std(self):
        c = np.array([10.0, 12.0, 11.0, 13.0, 15.0, 14.0])
        mid, upper, lower, sd = bl.compute_boll(c, window=4, alpha=2.0)
        assert np.isnan(mid[2])
        exp_m = np.mean([10.0, 12.0, 11.0, 13.0])
        exp_s = np.std([10.0, 12.0, 11.0, 13.0], ddof=1)
        assert math.isclose(mid[3], exp_m, rel_tol=1e-9)
        assert math.isclose(sd[3], exp_s, rel_tol=1e-9)
        assert math.isclose(upper[3], exp_m + 2.0 * exp_s, rel_tol=1e-9)
        assert math.isclose(lower[3], exp_m - 2.0 * exp_s, rel_tol=1e-9)

    def test_short_series_returns_all_nan_safely(self):
        c = np.array([10.0, 11.0, 12.0])
        mid, upper, lower, sd = bl.compute_boll(c, window=20, alpha=2.0)
        assert np.all(np.isnan(mid)) and np.all(np.isnan(sd))


# ---------------------------------------------------- 3. 梯度状态机 ----

class TestSimulateBollLadder:
    def test_flat_series_zero_trades_zero_vol_zero_mdd(self):
        dates, o, _, _, c = _make_ohlc([10.0] * 40)
        mid, upper, lower, sd = bl.compute_boll(c, window=5, alpha=2.0)
        res = bl.simulate_boll_ladder(
            dates, o, c, mid, upper, lower, sd,
            scheme=_scheme(w1=0.5, w2=0.0, wm=0.5))
        assert res["rounds_count"] == 0
        assert res["total_return"] == 0.0
        assert res["volatility"] == 0.0
        assert res["downside_vol"] == 0.0
        assert res["max_drawdown"] == 0.0
        assert res["max_dd_days"] == 0
        assert res["exposure"] == 0.0
        assert res["expectancy"] is None

    def test_short_or_empty_series_safe(self):
        dates, o, _, _, c = _make_ohlc([10.0, 11.0])
        mid, upper, lower, sd = bl.compute_boll(c, window=20, alpha=2.0)
        res = bl.simulate_boll_ladder(
            dates, o, c, mid, upper, lower, sd,
            scheme=_scheme(w1=1.0, w2=0.0, wm=0.0))
        assert res["rounds_count"] == 0
        assert res["total_return"] == 0.0

    def test_pure_lower_exact_fee_and_next_open_hand_calc(self):
        """纯下轨 100%：手算验证 next_open 次日开盘成交与精确单边印花税。"""
        # 构造 window=5, alpha=1.5：前 5 日震荡建立均值~10、标准差>0，
        # 第 5 日暴跌破下轨，第 6 日开盘价 8.0 买入；
        # 第 8 日大涨破上轨，第 9 日开盘价 12.0 卖出；第 10 日结束。
        closes = [10.0, 10.2, 9.8, 10.1, 9.9,  7.0,  8.5,  9.5, 14.0, 12.0]
        opens  = [10.0, 10.0, 10.0, 10.0, 10.0, 9.5,  8.0,  8.6, 10.0, 12.0]
        dates, o, _, _, c = _make_ohlc(closes, opens)
        mid, upper, lower, sd = bl.compute_boll(c, window=5, alpha=1.5)
        # 确认第 5 日收盘破下轨，第 8 日收盘破上轨
        assert c[5] < lower[5]
        assert c[8] >= upper[8]

        comm, tax = 0.001, 0.002
        res = bl.simulate_boll_ladder(
            dates, o, c, mid, upper, lower, sd,
            scheme=_scheme(sid="low_only", w1=1.0, w2=0.0, wm=0.0),
            exec_mode="next_open", commission=comm, sell_tax=tax,
            include_series=True)
        # 买：含费成本价 8.0×1.001=8.008，预算 10 万 → 124.87 手 → 整手 124 手=12400 股，
        # 实际支出 12400×8.008=99,299.2，剩余现金 700.8 留存账户；
        # 卖：12400 × 12.0 × (1 - 0.001 - 0.002)，期末=留存现金+卖出净得
        lots = math.floor(100_000.0 / (8.0 * (1 + comm)) / 100)
        leftover = 100_000.0 - lots * 100 * 8.0 * (1 + comm)
        exp_end = leftover + lots * 100 * 12.0 * (1 - comm - tax)
        exp_ret = exp_end / 100_000.0 - 1.0
        assert res["rounds_count"] == 1
        assert math.isclose(res["total_return"], exp_ret, rel_tol=1e-6)
        # 轮次期望=投入口径（卖出净得/实际投入-1），与账户总收益（含留存
        # 现金拖累）口径不同、数值略高——两者各自正确
        exp_round = lots * 100 * 12.0 * (1 - comm - tax) / (lots * 100 * 8.0 * (1 + comm)) - 1.0
        assert math.isclose(res["expectancy"], exp_round, rel_tol=1e-6)
        assert res["win_rate"] == 1.0
        assert res["has_open_position"] is False
        # 事件时间点必须是次日（idx 6 买、idx 9 卖），绝非当日（无未来函数）
        ev_dates = [(e["kind"], e["date"], e["price"]) for e in res["events"]]
        assert ev_dates == [
            ("low1", dates[6], 8.0),
            ("sell_upper", dates[9], 12.0),
        ]

    def test_close_exec_mode_differs_from_next_open(self):
        closes = [10.0, 10.2, 9.8, 10.1, 9.9,  7.0,  8.5,  9.5, 14.0, 12.0]
        opens  = [10.0, 10.0, 10.0, 10.0, 10.0, 9.5,  8.0,  8.6, 10.0, 12.0]
        dates, o, _, _, c = _make_ohlc(closes, opens)
        mid, upper, lower, sd = bl.compute_boll(c, window=5, alpha=1.5)
        r_open = bl.simulate_boll_ladder(
            dates, o, c, mid, upper, lower, sd,
            scheme=_scheme(w1=1.0, w2=0.0, wm=0.0), exec_mode="next_open")
        r_close = bl.simulate_boll_ladder(
            dates, o, c, mid, upper, lower, sd,
            scheme=_scheme(w1=1.0, w2=0.0, wm=0.0), exec_mode="close")
        # close 模式在 7.0 买、14.0 卖（+100%）；next_open 在 8.0 买、12.0 卖（+50%）
        assert r_close["total_return"] > r_open["total_return"] + 0.3

    def test_two_tier_lower_drop_step_throttle(self):
        """连续贴下轨阴跌：未跌满 drop_step_pct 不买第 2 梯；跌满后买且仅买一次。"""
        # 用已知人工轨道直接精准控制边界条件
        n = 10
        dates = _dates(n)
        o = np.array([10.0, 10.0, 10.0, 9.8, 9.6, 9.3, 8.8, 8.0, 11.0, 12.0])
        c = np.array([10.0, 10.0,  9.5, 9.4, 9.3, 9.0, 8.2, 7.5, 12.0, 12.0])
        mid   = np.full(n, 10.5)
        sd    = np.full(n, 0.4)
        upper = np.full(n, 11.5)
        lower = np.full(n, 9.6)
        # idx=2 close=9.5 < lower(9.6) → 触发 low1，idx=3 open=9.8 成交 (last_low_price=9.8)
        # idx=3 close=9.4 < lower，跌幅 (9.8-9.4)/9.8 = 4.08% < 5% → 不触发 low2
        # idx=4 close=9.3 < lower，跌幅 (9.8-9.3)/9.8 = 5.10% >= 5% → 触发 low2，idx=5 open=9.3 成交
        # idx=5/6/7 继续暴跌破下轨 → 已完成 low2，不再加第 3 梯
        # idx=8 close=12.0 >= upper(11.5) → 触发上轨卖，idx=9 open=12.0 清仓
        res = bl.simulate_boll_ladder(
            dates, o, c, mid, upper, lower, sd,
            scheme=_scheme(sid="t2", w1=0.2, w2=0.2, wm=0.6),
            drop_step_pct=0.05, exec_mode="next_open",
            commission=0.0, sell_tax=0.0, include_series=True)
        kinds = [(e["kind"], e["date"]) for e in res["events"]]
        assert kinds == [
            ("low1", dates[3]),
            ("low2", dates[5]),
            ("sell_upper", dates[9]),
        ]
        # 权重×当前剩余现金 + 整手取整：low1 预算 20000 → 20 手（19,600），
        # 余 80,400；low2 预算 80400×0.2=16,080 → 17 手（15,810），余 64,590；
        # idx=8 直接破上轨（卖出优先于中轨加仓），idx=9 开盘 12.0 清仓
        b1 = math.floor(20_000.0 / 9.8 / 100) * 100
        b2 = math.floor((100_000.0 - b1 * 9.8) * 0.2 / 9.3 / 100) * 100
        exp_cash = (100_000.0 - b1 * 9.8 - b2 * 9.3) + (b1 + b2) * 12.0
        assert math.isclose(res["total_return"], exp_cash / 100_000.0 - 1.0, rel_tol=1e-6)

    def test_mid_breakout_requires_existing_position_for_gradient_scheme(self):
        """梯度方案(w_low1>0)：空仓上穿中轨不买；持仓后上穿中轨加仓且仅加一次。"""
        n = 10
        dates = _dates(n)
        # idx=1→2 空仓上穿 mid(10.0)（9.8→10.3）→ 不买！
        # idx=3 破下轨(9.0) → 买 low1 (idx=4 open=8.5)
        # idx=5 上穿 mid(10.0)（idx=4 close=9.5 <= 10.0, idx=5 close=10.4 > 10.0 且 < upper=11.0）→ 加 mid (idx=6 open=10.5)
        # idx=6 回落 9.9, idx=7 再上穿 10.4 → 本轮已加过 mid，不重复加！
        # idx=8 破上轨 11.5 → idx=9 open=11.8 清仓
        o = np.array([9.8, 9.8, 10.3, 9.0, 8.5, 9.6, 10.5, 10.0, 10.6, 11.8])
        c = np.array([9.8, 9.8, 10.3, 8.6, 9.5, 10.4,  9.9, 10.4, 11.5, 11.8])
        mid   = np.full(n, 10.0)
        sd    = np.full(n, 0.5)
        upper = np.full(n, 11.0)
        lower = np.full(n, 9.0)

        res = bl.simulate_boll_ladder(
            dates, o, c, mid, upper, lower, sd,
            scheme=_scheme(sid="g5050", w1=0.5, w2=0.0, wm=0.5),
            exec_mode="next_open", commission=0.0, sell_tax=0.0,
            include_series=True)
        assert [(e["kind"], e["date"]) for e in res["events"]] == [
            ("low1", dates[4]),
            ("mid", dates[6]),
            ("sell_upper", dates[9]),
        ]
        # 整手取整：low1 预算 50000@8.5 → 58 手（余 50,700）；mid 预算
        # 50700×0.5=25,350@10.5 → 24 手（余 25,500）；idx=9 开盘 11.8 清仓
        s1 = math.floor(50_000.0 / 8.5 / 100) * 100
        s2 = math.floor((100_000.0 - s1 * 8.5) * 0.5 / 10.5 / 100) * 100
        exp_end = (100_000.0 - s1 * 8.5 - s2 * 10.5) + (s1 + s2) * 11.8
        assert math.isclose(res["total_return"], exp_end / 100_000.0 - 1.0, rel_tol=1e-6)

    def test_pure_mid_baseline_opens_from_flat_on_mid_cross(self):
        """纯中轨突破基线(w_low1=0, w_low2=0, w_mid=1.0)：空仓上穿中轨直接开仓。"""
        n = 7
        dates = _dates(n)
        o = np.array([9.5, 9.5, 10.2, 10.4, 10.6, 11.5, 11.6])
        c = np.array([9.5, 9.8, 10.3, 10.5, 11.2, 11.5, 11.6])
        mid   = np.full(n, 10.0)
        sd    = np.full(n, 0.5)
        upper = np.full(n, 11.0)
        lower = np.full(n, 9.0)
        res = bl.simulate_boll_ladder(
            dates, o, c, mid, upper, lower, sd,
            scheme=_scheme(sid="mid_only", w1=0.0, w2=0.0, wm=1.0),
            exec_mode="next_open", commission=0.0, sell_tax=0.0,
            include_series=True)
        assert [(e["kind"], e["date"]) for e in res["events"]] == [
            ("mid", dates[3]),        # idx=2 上穿 mid → idx=3 open=10.4 买
            ("sell_upper", dates[5]), # idx=4 close=11.2>=upper → idx=5 open=11.5 卖
        ]
        # 整手取整：9600 股@10.4=99,840（余 160），卖 9600×11.5=110,400
        s = math.floor(100_000.0 / 10.4 / 100) * 100
        exp_end = (100_000.0 - s * 10.4) + s * 11.5
        assert math.isclose(res["total_return"], exp_end / 100_000.0 - 1.0, rel_tol=1e-6)

    def test_stop_loss_triggers_on_avg_cost_and_resets_round(self):
        """止损按加权持仓均价触发，清仓后状态机完整复位可开启下一轮。"""
        n = 11
        dates = _dates(n)
        # 第1轮：idx=1 破下轨 → idx=2 open=10.0 买；idx=3 close=8.4 (-16% <= -15%) → idx=4 open=8.0 止损
        # 第2轮：idx=6 再破下轨 → idx=7 open=7.0 买；idx=8 close=12.0 >= upper → idx=9 open=12.0 上轨卖
        o = np.array([10.0, 9.5, 10.0, 9.5, 8.0, 9.5, 8.0, 7.0, 10.0, 12.0, 12.0])
        c = np.array([10.0, 8.8,  9.5, 8.4, 9.5, 9.5, 7.5, 9.5, 12.0, 12.0, 12.0])
        mid   = np.full(n, 10.0)
        sd    = np.full(n, 0.5)
        upper = np.full(n, 11.0)
        lower = np.full(n, 9.0)

        res_no_sl = bl.simulate_boll_ladder(
            dates, o, c, mid, upper, lower, sd,
            scheme=_scheme(w1=1.0, w2=0.0, wm=0.0),
            stop_loss_pct=0.0, exec_mode="next_open", commission=0.0, sell_tax=0.0)
        res_sl = bl.simulate_boll_ladder(
            dates, o, c, mid, upper, lower, sd,
            scheme=_scheme(w1=1.0, w2=0.0, wm=0.0),
            stop_loss_pct=0.15, exec_mode="next_open", commission=0.0, sell_tax=0.0,
            include_series=True)
        assert res_no_sl["stop_loss_count"] == 0 and res_no_sl["rounds_count"] == 1
        assert res_sl["stop_loss_count"] == 1 and res_sl["rounds_count"] == 2
        assert [(e["kind"], e["date"]) for e in res_sl["events"]] == [
            ("low1", dates[2]),
            ("stop_loss", dates[4]),
            ("low1", dates[7]),
            ("sell_upper", dates[9]),
        ]

    def test_open_position_at_end_reflected_in_equity_not_closed_rounds(self):
        n = 6
        dates = _dates(n)
        o = np.array([10.0, 9.0, 8.0, 8.0, 7.5, 7.0])
        c = np.array([10.0, 8.5, 8.0, 7.8, 7.2, 6.0])
        mid, upper, lower, sd = np.full(n, 10.0), np.full(n, 11.0), np.full(n, 9.0), np.full(n, 0.5)
        res = bl.simulate_boll_ladder(
            dates, o, c, mid, upper, lower, sd,
            scheme=_scheme(w1=0.5, w2=0.0, wm=0.5),
            exec_mode="next_open", commission=0.0, sell_tax=0.0)
        # 50% 现金 + 50% 买在 8.0（整手 62 手=6200 股）跌到 6.0 → 约 -12.4%
        assert res["rounds_count"] == 0
        assert res["has_open_position"] is True
        s = math.floor(50_000.0 / 8.0 / 100) * 100
        exp_end = (100_000.0 - s * 8.0) + s * 6.0
        assert math.isclose(res["total_return"], exp_end / 100_000.0 - 1.0, rel_tol=1e-6)
        assert res["max_drawdown"] > 0.12
        assert res["exposure"] > 0.0

    def test_bad_open_price_falls_back_to_close_no_nan(self):
        n = 6
        dates = _dates(n)
        o = np.array([10.0, 10.0, np.nan, 0.0, 11.5, 11.5])
        c = np.array([10.0,  8.5,   8.0,  9.5, 12.0, 12.0])
        mid, upper, lower, sd = np.full(n, 10.0), np.full(n, 11.0), np.full(n, 9.0), np.full(n, 0.5)
        res = bl.simulate_boll_ladder(
            dates, o, c, mid, upper, lower, sd,
            scheme=_scheme(w1=1.0, w2=0.0, wm=0.0),
            exec_mode="next_open", commission=0.0, sell_tax=0.0,
            include_series=True)
        # idx=2 open=NaN → 回落到 close=8.0；idx=5 open=11.5 卖
        assert res["rounds_count"] == 1
        assert math.isclose(res["total_return"], 11.5 / 8.0 - 1.0, rel_tol=1e-6)
        # 严格 JSON 可序列化（无 NaN/Inf）
        json.dumps(res, allow_nan=False)

    def test_delisted_trailing_nan_never_poisons_outputs(self):
        """退市股尾部 NaN 收盘（bugs 台账 2026-10-12 同款数据形态，run 2
        生产实证 NaN bug）：buyhold_return/benchmark/equity 逐位无 NaN，
        benchmark 用末有效价口径、持仓无价日按最后有效收盘估值。"""
        n = 12
        dates = _dates(n)
        c = [10.0, 9.5, 9.0, 8.6, 9.5, 10.4, 9.9, 10.4, 11.5,
             np.nan, np.nan, np.nan]          # idx=9 起退市无价
        o = np.array([9.8, 9.8, 10.3, 9.0, 8.5, 9.6, 10.5, 10.0, 10.6,
                      np.nan, np.nan, np.nan])
        closes = np.array(c, dtype=float)
        mid, upper, lower, sd = (np.full(n, 10.0), np.full(n, 11.0),
                                 np.full(n, 9.0), np.full(n, 0.5))
        res = bl.simulate_boll_ladder(
            dates, o, closes, mid, upper, lower, sd,
            scheme=_scheme(w1=0.5, w2=0.0, wm=0.5),
            exec_mode="next_open", commission=0.0, sell_tax=0.0)
        # buyhold 用末有效价（idx=8 close=11.5 / 首有效 10.0）
        assert math.isclose(res["buyhold_return"], 11.5 / 10.0 - 1.0,
                            rel_tol=1e-9)
        json.dumps(res, allow_nan=False)

        out = bl.run_stock_all_schemes(
            dates, o, closes, schemes=bl.DEFAULT_SCHEMES[:1],
            window=5, alpha=2.0, drop_step_pct=0.05, stop_loss_pct=0.0)
        json.dumps(out, allow_nan=False)   # benchmark 无 NaN（退市尾部截断）
        assert out["benchmark"]["total_return"] is not None

    def test_json_safe_strips_nan_recursively(self):
        dirty = {"a": float("nan"), "b": [1.0, float("inf"), {"c": float("nan")}],
                 "d": "x", "e": None}
        cleaned = bl._json_safe(dirty)
        assert cleaned["a"] is None
        assert cleaned["b"][1] is None and cleaned["b"][2]["c"] is None
        assert cleaned["d"] == "x" and cleaned["e"] is None
        json.dumps(cleaned, allow_nan=False)


# -------------------------------------------- 4. 单遍多方案与市场聚合 ----

class TestRunStockAndAggregate:
    def test_run_stock_all_schemes_computes_benchmark_and_all_schemes(self):
        rng = np.random.default_rng(42)
        rets = rng.normal(0.0005, 0.025, 120)
        closes = (10.0 * np.cumprod(1.0 + rets)).tolist()
        dates, o, h, l, c = _make_ohlc(closes)
        out = bl.run_stock_all_schemes(
            dates, o, c, schemes=bl.DEFAULT_SCHEMES,
            window=20, alpha=2.0, drop_step_pct=0.05, stop_loss_pct=0.0,
            exec_mode="next_open")
        assert set(out["schemes"].keys()) == {s["id"] for s in bl.DEFAULT_SCHEMES}
        assert "benchmark" in out
        bm = out["benchmark"]
        assert bm["total_return"] is not None and bm["max_drawdown"] >= 0
        # 抽一个方案与直接单跑逐位一致
        mid, upper, lower, sd = bl.compute_boll(c, window=20, alpha=2.0)
        single = bl.simulate_boll_ladder(
            dates, o, c, mid, upper, lower, sd,
            scheme=bl.DEFAULT_SCHEMES[5], drop_step_pct=0.05, stop_loss_pct=0.0,
            exec_mode="next_open")
        assert math.isclose(
            out["schemes"]["low20_20_mid60"]["total_return"],
            single["total_return"], rel_tol=1e-12)

    def test_aggregate_scheme_expectancy_identity_and_delisted_group(self):
        """验证整体数学期望 EV = win_rate * avg_win - (1-win_rate) * avg_loss，
        以及 P90 回撤、卡玛、退市股子集汇总。"""
        stock_rows = [
            {
                "code": "000001", "delisted": False, "status": "ok",
                "total_return": 0.40, "annual_return": 0.20,
                "volatility": 0.18, "downside_vol": 0.10,
                "max_drawdown": 0.10, "max_dd_days": 20,
                "sharpe": 1.1, "calmar": 2.0, "exposure": 0.45,
                "buyhold_return": 0.25,
                "rounds_rets": [0.20, 0.10, -0.05],
                "rounds_days": [12, 18, 10],
                "stop_loss_count": 0,
            },
            {
                "code": "000002", "delisted": False, "status": "ok",
                "total_return": 0.10, "annual_return": 0.05,
                "volatility": 0.22, "downside_vol": 0.14,
                "max_drawdown": 0.20, "max_dd_days": 50,
                "sharpe": 0.3, "calmar": 0.25, "exposure": 0.55,
                "buyhold_return": 0.15,
                "rounds_rets": [0.15, -0.10],
                "rounds_days": [15, 25],
                "stop_loss_count": 1,
            },
            {
                "code": "000003", "delisted": True, "status": "ok",
                "total_return": -0.30, "annual_return": -0.15,
                "volatility": 0.35, "downside_vol": 0.28,
                "max_drawdown": 0.50, "max_dd_days": 120,
                "sharpe": -0.5, "calmar": -0.3, "exposure": 0.70,
                "buyhold_return": -0.80,
                "rounds_rets": [-0.20],
                "rounds_days": [30],
                "stop_loss_count": 1,
            },
        ]
        s = bl.aggregate_scheme_summary(bl.DEFAULT_SCHEMES[3], stock_rows)
        # 全部 6 笔轮次：[+0.20, +0.10, -0.05, +0.15, -0.10, -0.20]
        # 3 胜(均 +0.15) 3 负(均亏 0.1166667) → EV = (0.2+0.1-0.05+0.15-0.1-0.2)/6 = 0.1/6
        assert s["stock_count"] == 3
        assert s["total_rounds"] == 6
        assert math.isclose(s["win_rate"], 0.5, rel_tol=1e-6)
        assert math.isclose(s["avg_win"], 0.15, rel_tol=1e-6)
        assert math.isclose(s["avg_loss"], 0.35 / 3.0, rel_tol=1e-5)
        # 恒等式在 round(6) 存储口径下近似成立（abs 2e-6 内）；真值 0.1/6
        ev_formula = s["win_rate"] * s["avg_win"] - (1 - s["win_rate"]) * s["avg_loss"]
        assert abs(s["expectancy"] - ev_formula) < 2e-6
        assert abs(s["expectancy"] - 0.10 / 6.0) < 2e-6
        assert math.isclose(s["stop_loss_ratio"], 2 / 6.0, rel_tol=1e-6)
        assert math.isclose(s["beat_buyhold_pct"], 2 / 3.0, rel_tol=1e-6)
        assert math.isclose(s["positive_stock_pct"], 2 / 3.0, rel_tol=1e-6)
        assert math.isclose(s["median_total_return"], 0.10, rel_tol=1e-6)
        assert s["p90_max_drawdown"] >= 0.20
        assert s["delisted"]["stock_count"] == 1
        assert math.isclose(s["delisted"]["mean_total_return"], -0.30, rel_tol=1e-6)
        json.dumps(s, allow_nan=False)

    def test_aggregate_empty_rows_returns_safe_zeros(self):
        s = bl.aggregate_scheme_summary(bl.DEFAULT_SCHEMES[0], [])
        assert s["stock_count"] == 0
        assert s["total_rounds"] == 0
        assert s["expectancy"] is None
        assert s["mean_total_return"] is None

    def test_execute_run_worker_carries_rounds_into_summaries(self):
        """run 3 生产实证：worker 构造的落库行漏带 rounds_rets/rounds_days
        → 聚合层轮次池全空（EV/胜率 null）。回归锚：execute_run 全链路
        （mock universe/行情/落库）产出的 summaries 必须带非空轮次池。"""
        import asyncio

        # 恒定人工轨道（mock compute_boll）+ 已验证的触发序列（每 8 根
        # 一轮：破下轨买 → 上穿中轨加 → 破上轨清仓），确定性产生多轮次。
        # 该测试只验 worker→聚合接缝（轮次明细必须进 summaries），
        # 不依赖真实 BOLL 形态（真实锯齿波在滚动 2σ 带宽内反而穿不出）。
        one_round = [9.8, 8.6, 9.5, 10.4, 9.9, 10.4, 11.5, 9.8]
        closes = np.array(one_round * 4, dtype=float)
        n = closes.size
        opens = np.roll(closes, 1) * 0.995
        opens[0] = closes[0]
        opens = np.where(opens <= 0, closes * 0.99, opens)
        idx = pd.bdate_range("2024-01-02", periods=n)
        bars = {k: pd.DataFrame({"000001": v}, index=idx) for k, v in
                (("open", opens), ("high", closes * 1.02),
                 ("low", closes * 0.98), ("close", closes),
                 ("volume", np.full(n, 1e6)))}
        captured = {}

        async def scenario():
            saved = (bl._load_universe, bl._load_bars_chunk,
                     bl.insert_rows, bl.update_progress, bl.compute_boll)
            bl._load_universe = lambda rid, spec: (
                [{"code": "000001", "name": "平安银行", "delisted": False}], 0)
            bl._load_bars_chunk = lambda codes, spec: {"bars": bars,
                                                       "factors": None}
            const = (np.full(n, 10.0), np.full(n, 11.0),
                     np.full(n, 9.0), np.full(n, 0.5))
            bl.compute_boll = lambda c, window, alpha: const
            calls = []

            def fake_insert(run_id, rows, summaries, benchmark):
                calls.append(summaries)

            bl.insert_rows = fake_insert
            bl.update_progress = lambda rid, done, failed: None
            try:
                await bl.execute_run(9, {
                    "range": "1y", "window": 5, "alpha": 2.0,
                    "drop_step_pct": 0.05, "stop_loss_pct": 0.0,
                    "exec_mode": "next_open", "commission": 0.0,
                    "sell_tax": 0.0, "adjust": False,
                    "filters": bl.DEFAULT_FILTERS,
                    "schemes": bl.DEFAULT_SCHEMES[:1]})
            finally:
                (bl._load_universe, bl._load_bars_chunk,
                 bl.insert_rows, bl.update_progress,
                 bl.compute_boll) = saved
            assert calls, "insert_rows 未被调用"
            return calls[-1]

        summaries = asyncio.run(scenario())
        assert len(summaries) == 1
        s = summaries[0]
        assert s["stock_count"] == 1
        assert s["total_rounds"] > 0, "轮次池为空——worker 行漏带 rounds_rets"
        assert s["expectancy"] is not None
        assert s["win_rate"] is not None


# -------------------------------------------- 5. 指纹、SQL 与 API 契约 ----

class TestSpecHashAndApi:
    def test_spec_hash_sensitive_to_all_strategy_params(self):
        base = {
            "range": "3y", "window": 20, "alpha": 2.0, "drop_step_pct": 0.05,
            "stop_loss_pct": 0.0, "exec_mode": "next_open",
            "commission": 2.5e-4, "sell_tax": 5e-4, "adjust": True,
            "filters": bl.DEFAULT_FILTERS, "schemes": bl.DEFAULT_SCHEMES,
        }
        h0 = bl.spec_hash(base)
        assert bl.spec_hash({**base, "window": 15}) != h0
        assert bl.spec_hash({**base, "alpha": 2.5}) != h0
        assert bl.spec_hash({**base, "drop_step_pct": 0.08}) != h0
        assert bl.spec_hash({**base, "stop_loss_pct": 0.15}) != h0
        assert bl.spec_hash({**base, "schemes": bl.DEFAULT_SCHEMES[:2]}) != h0

    def test_defaults_endpoint(self):
        client = TestClient(create_app())
        r = client.get("/api/boll-ladder/defaults")
        assert r.status_code == 200
        body = r.json()
        assert len(body["schemes"]) == 6
        assert body["window"] == 20 and body["alpha"] == 2.0
        assert body["drop_step_pct"] == 0.05 and body["stop_loss_pct"] == 0.0
        assert body["filters"]["exclude_st"] is True
        assert body["filters"]["include_delisted"] is True

    def test_create_run_validation_and_conflict(self, monkeypatch):
        client = TestClient(create_app())
        # 非法方案权重之和 != 1 → 400
        bad = client.post("/api/boll-ladder/runs", json={
            "schemes": [{"id": "x", "name": "坏", "w_low1": 0.3, "w_low2": 0.0, "w_mid": 0.3}],
        })
        assert bad.status_code == 400

        # 已有 running 任务 → 409
        monkeypatch.setattr(bl, "has_running_run", lambda: True)
        dup = client.post("/api/boll-ladder/runs", json={})
        assert dup.status_code == 409

        # 正常创建
        started = []
        monkeypatch.setattr(bl, "has_running_run", lambda: False)
        monkeypatch.setattr(bl, "create_run", lambda spec: 42)
        monkeypatch.setattr(bl, "start_run_job", lambda rid, spec: started.append((rid, spec)))
        ok = client.post("/api/boll-ladder/runs", json={"range": "5y", "window": 20, "alpha": 2.0})
        assert ok.status_code == 200
        assert ok.json() == {"run_id": 42}
        assert len(started) == 1 and started[0][0] == 42

    def test_runs_list_degrades_gracefully_when_pg_down(self, monkeypatch):
        client = TestClient(create_app())
        monkeypatch.setattr(bl, "list_runs", lambda: (_ for _ in ()).throw(RuntimeError("pg down")))
        r = client.get("/api/boll-ladder/runs")
        assert r.status_code == 200
        body = r.json()
        assert body["status"] == "down" and body["runs"] == []

    def test_run_detail_rows_cancel_export_and_404(self, monkeypatch):
        client = TestClient(create_app())
        monkeypatch.setattr(bl, "get_run", lambda rid: None)
        assert client.get("/api/boll-ladder/runs/999").status_code == 404
        assert client.get(
            "/api/boll-ladder/runs/999/rows?scheme=low_only").status_code == 404
        assert client.post("/api/boll-ladder/runs/999/cancel").status_code == 404
        assert client.get(
            "/api/boll-ladder/runs/999/export?scheme=low_only").status_code == 404

        fake_run = {
            "id": 7, "status": "done", "range": "3y", "window": 20, "alpha": 2.0,
            "drop_step_pct": 0.05, "stop_loss_pct": 0.0, "exec_mode": "next_open",
            "commission": 2.5e-4, "sell_tax": 5e-4, "adjust": True,
            "filters": bl.DEFAULT_FILTERS, "schemes": bl.DEFAULT_SCHEMES,
            "total": 100, "skipped": 10, "done": 100, "failed": 0,
            "benchmark": {"stock_count": 100, "mean_total_return": 0.12},
        }
        monkeypatch.setattr(bl, "get_run", lambda rid: fake_run if rid == 7 else None)
        monkeypatch.setattr(bl, "get_summaries", lambda rid: [{"scheme_id": "low50_mid50", "expectancy": 0.04}])
        detail = client.get("/api/boll-ladder/runs/7")
        assert detail.status_code == 200
        assert detail.json()["summaries"][0]["scheme_id"] == "low50_mid50"

        captured = {}
        def fake_rows(rid, scheme_id, sort, desc, page, size, delisted, q):
            captured.update(locals())
            return {"total": 1, "rows": [{"code": "600519", "name": "贵州茅台", "total_return": 0.35}]}
        monkeypatch.setattr(bl, "get_rows", fake_rows)
        r = client.get("/api/boll-ladder/runs/7/rows?scheme=low50_mid50&sort=bad_sql;drop&q=茅台")
        assert r.status_code == 200
        assert captured["sort"] == "total_return"   # 白名单外静默回落防注入
        assert captured["q"] == "茅台"

        canceled = []
        monkeypatch.setattr(bl, "request_cancel", lambda rid: canceled.append(rid) or True)
        assert client.post("/api/boll-ladder/runs/7/cancel").json() == {"ok": True}
        assert canceled == [7]

        monkeypatch.setattr(bl, "export_csv", lambda rid, scheme_id: "code,name\n600519,贵州茅台\n")
        exp = client.get("/api/boll-ladder/runs/7/export?scheme=low50_mid50")
        assert exp.status_code == 200
        assert exp.content.startswith(b"\xef\xbb\xbfcode,name")

    def test_stock_detail_replays_single_stock_on_demand(self, monkeypatch):
        client = TestClient(create_app())
        fake_run = {
            "id": 7, "status": "done", "range": "3y", "window": 5, "alpha": 1.5,
            "drop_step_pct": 0.05, "stop_loss_pct": 0.0, "exec_mode": "next_open",
            "commission": 2.5e-4, "sell_tax": 5e-4, "adjust": False,
            "filters": bl.DEFAULT_FILTERS, "schemes": bl.DEFAULT_SCHEMES,
        }
        monkeypatch.setattr(bl, "get_run", lambda rid: fake_run if rid == 7 else None)
        idx = pd.bdate_range("2024-01-02", periods=10)
        closes = [10.0, 10.2, 9.8, 10.1, 9.9, 7.0, 8.5, 9.5, 14.0, 12.0]
        opens  = [10.0, 10.0, 10.0, 10.0, 10.0, 9.5, 8.0, 8.6, 10.0, 12.0]
        bars = {
            "open": pd.DataFrame({"600519": opens}, index=idx),
            "high": pd.DataFrame({"600519": [x * 1.02 for x in closes]}, index=idx),
            "low": pd.DataFrame({"600519": [x * 0.98 for x in closes]}, index=idx),
            "close": pd.DataFrame({"600519": closes}, index=idx),
            "volume": pd.DataFrame({"600519": [1000] * 10}, index=idx),
        }
        monkeypatch.setattr(bl, "_load_bars_chunk", lambda codes, spec: {"bars": bars, "factors": None})
        monkeypatch.setattr(bl, "_lookup_stock_name", lambda code: "贵州茅台")
        r = client.get("/api/boll-ladder/runs/7/stock/600519?scheme=low_only")
        assert r.status_code == 200
        body = r.json()
        assert body["code"] == "600519" and body["name"] == "贵州茅台"
        assert body["scheme_id"] == "low_only"
        assert len(body["ohlc"]) == 10
        assert len(body["boll"]) == 10
        assert len(body["equity"]) == 10
        assert len(body["events"]) == 2
        assert len(body["rounds_detail"]) == 1


# ------------------------------------ 6. 启动清单 & 部署守门联动 ----

class TestStartupAndBusyCheckIntegration:
    """启动清单 & 部署守门联动。"""

    def test_ddl_avoids_reserved_word_column_names(self):
        """真库冒烟教训（2026-12-03 生产 PG 实证）：`window` 是 PG 保留字
        （WINDOW 子句关键字），裸列名建表必炸而 FakeConn 形状锚抓不到——
        SQL 层一律 boll_window，API/前端契约字段名保持 window（SELECT 别名）。"""
        for sql_stmt in (bl._DDL,):
            assert "  window INT" not in sql_stmt
            assert "boll_window INT" in sql_stmt
        import inspect
        src = inspect.getsource(bl.create_run)
        assert "boll_window" in src and " window," not in src
        src_get = inspect.getsource(bl.get_run)
        assert "boll_window AS window" in src_get

    def test_startup_inits_boll_ladder_tables(self):
        executed = []
        class FakeCur:
            def execute(self, sql, params=None):
                executed.append(str(sql))
                return self
            def fetchall(self):
                return []
            def fetchone(self):
                return None
        class FakeConn:
            def cursor(self):
                return FakeCur()
            def commit(self):
                pass
            def __enter__(self):
                return self
            def __exit__(self, *a):
                pass

        failures = startup.run_schema_inits(lambda dsn: FakeConn(), dsn="postgresql://x")
        joined = "\n".join(executed)
        assert "boll_ladder_run" in joined
        assert "boll_ladder_summary" in joined
        assert "boll_ladder_row" in joined
        assert "BOLL梯度回测表" not in failures

    def test_busy_check_watches_boll_ladder_run(self):
        script = Path(__file__).resolve().parents[2] / "scripts" / "nas" / "busy_check.py"
        text = script.read_text(encoding="utf-8")
        assert "boll_ladder_run" in text
