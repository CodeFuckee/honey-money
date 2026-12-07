"""任意起点胜率实验引擎（纯函数，scripts/start_sweep_import.py 与单测共用）。

回答之问（2026-12-07 定案，实验设计见知识库
25-projects/honey-money/2026-12-07-start-point-win-rate-experiment-design.md，
执行序位次 = 断缴篇后、养老篇前）：「随便哪天开始定投，结局差多少？」
——起点月份 × 持有时长的盈利概率全景图。与既有工作不重叠的边界：
dip-timing-validation（2026-11-16）是「从多深的回撤起步」×止盈速度；
本实验是「任意日历起点」×不止盈持有到期的盈利概率。

口径约定：
- 策略 = 月定投 1000（method=amount，与主表一致），**不止盈**——从起点月
  首个净值日起每月首投，拿满 H 年后全仓赎回（按笔持有天数阶梯赎回费，
  _net_redeem 同源）；自变量只有起点与 H，退出规则固定，不与 Vol.2
  止盈线六档对比混淆；
- 费率 = nom（含费申购名义，与主表/六档对比一致）；
- 全史口径（每基金全部可得净值）：近10年窗口下「持有10年」只有一个起点，
  起点维度会退化——主网格必须全史；起点早的格子只有老基金，成分随起点
  漂移是固有属性，逐格 n 标注（n < GRAY_MIN 灰格不进热力图）；
- 起点月有效条件：满期月 end_ym = 起点+12H 月有净值日（searchsorted 取
  满期月前的最后一个净值日清算，数据在满期月断档的基金该组合跳过），
  即「数据右端拿满 H 年」——在市宇宙幸存者偏差如实声明；
- 胜率 = P(基金级 XIRR > 0)（同一 H 内起点间可比；跨 H 展示用 XIRR，
  absolute 收益只在案例卡出现——trailing-tp 复盘教训）；
- XIRR < min_span_days（90 天）置 None 的行不计入任何聚合。

月级快速模拟与引擎逐字段等价：无止盈 amount 月投的全部事件只有
「每月首个净值日买入 + 期末清算」，日频循环可折叠为月级（锚定单测：
与 simulate_tp_variant(fixed_tp=1e9) 及 simulate_multi 同窗结果
invested/profit_rate/xirr 逐字段全等——450 万 run 的可行性全靠它）。

结论速览（2026-12-07 全池 15,508 只 / 明细 179.6 万行 / 992 格，数据右端
2026-12-04，nom 含费）：持有 1 年胜率 52.6%（中位 XIRR 1.37%）→ 3 年
63.2%（4.28%）→ 5 年 71.2%（4.82%）→ 10 年 **90.1%（6.56%，双顶）**
——「起点几乎不重要、拿多久才是胜负手」。但满期赎回的时点也会翻盘：
最惨 5 年起点 2019-09 胜率仅 17.7%（n=3,707，满期日恰在 924 行情爆发
前夜的大底），而「2024-09 起拿 1 年」胜率 98.6%；10 年档即便最惨起点
（2014-09）也有 60.6%。历史回测，不构成投资建议。
"""

import numpy as np
import pandas as pd

from . import dca_backtest
from .dca_backtest import AMOUNT, _net_redeem, xirr

HORIZONS = (1, 3, 5, 10)   # 持有时长（年）
GRAY_MIN = 300             # 单元格 n 低于此值灰格（不进热力图/最惨起点）
FEE_NAME = "nom"           # 展示与统计费率口径


def ym_add(ym: int, k: int) -> int:
    """YYYYMM 整数加 k 个月（k 可负）。"""
    y, m = divmod(ym, 100)
    t = y * 12 + (m - 1) + k
    return (t // 12) * 100 + (t % 12) + 1


def ym_array(dates: pd.DatetimeIndex) -> np.ndarray:
    """逐日 YYYYMM 整数（datetime64[M] 月计数自 1970-01 起算 → 年*100+月）。"""
    mo = dates.to_numpy().astype("datetime64[M]").astype(np.int64)
    return ((1970 + mo // 12) * 100 + mo % 12 + 1).astype(np.int64)


def window_bounds(ym_first: dict, ym_arr: np.ndarray, ym_s: int, h: int):
    """窗口边界：起点月首日下标 s_idx 与满期清算日下标 e_idx（含）。

    买入月 = [ym_s, ym_s+12h-1]；清算日 = 满期月（ym_s+12h）之前的最后
    一个净值日。数据右端不满 H 年（ym_arr[e_idx] < 末买月）或首月无数据
    返回 None——该组合跳过。"""
    s_idx = ym_first.get(ym_s)
    if s_idx is None:
        return None
    e_idx = int(np.searchsorted(ym_arr, ym_add(ym_s, 12 * h), side="left")) - 1
    if e_idx <= s_idx:
        return None
    if int(ym_arr[e_idx]) < ym_add(ym_s, 12 * h - 1):
        return None          # 数据右端不满 H 年（连末买月都拿不到）
    return s_idx, e_idx


def simulate_window_monthly(dates: pd.DatetimeIndex, adj: np.ndarray,
                            fee, buy_idx: list, e_idx: int) -> dict:
    """单窗口月级模拟（与 simulate_tp_variant(fixed_tp=1e9) 逐字段等价）。

    无止盈 amount 月投的全部事件 = 每月首个净值日买入 + 期末清算：
    日频循环折叠为月级（外扣申购费/按笔阶梯赎回费与引擎同源）。"""
    lots = []
    flows = []
    for bi in buy_idx:
        net = (AMOUNT / (1.0 + fee.sub_rate)) if fee is not None else AMOUNT
        lots.append((bi, net / adj[bi]))
        flows.append((dates[bi], -AMOUNT))
    net_end = _net_redeem(lots, dates, e_idx, adj[e_idx], fee)
    flows.append((dates[e_idx], net_end))
    invested = AMOUNT * len(buy_idx)
    span = (dates[e_idx] - dates[buy_idx[0]]).days
    xs = (xirr(flows)
          if span >= dca_backtest.MIN_SPAN_DAYS else None)
    return {"months_buys": len(buy_idx), "invested": round(invested, 2),
            "final_value": round(net_end, 2),
            "profit_rate": (net_end - invested) / invested,
            "xirr": xs, "win": (xs > 0 if xs is not None else None)}


def run_fund_sweep(dates: pd.DatetimeIndex, adj: np.ndarray, fee,
                   horizons=HORIZONS) -> list[dict]:
    """单基金全网格：逐起点月 × 逐 H 的窗口定投模拟（行键与
    fund_start_sweep_fund 列一致，code 由调用方补）。"""
    ym_arr = ym_array(dates)                          # YYYYMM int，升序
    ym_first = {}
    for i, ym in enumerate(ym_arr):                   # 升序 → 首现即月首
        if ym not in ym_first:
            ym_first[int(ym)] = i
    rows = []
    for ym_s in ym_first:
        for h in horizons:
            bounds = window_bounds(ym_first, ym_arr, ym_s, h)
            if bounds is None:
                continue
            s_idx, e_idx = bounds
            buy_idx = []
            for k in range(12 * h):
                bi = ym_first.get(ym_add(ym_s, k))
                if bi is not None:
                    buy_idx.append(bi)
            if not buy_idx:
                continue
            r = simulate_window_monthly(dates, adj, fee, buy_idx, e_idx)
            r.update({"start_ym": int(ym_s), "h": h})
            rows.append(r)
    return rows


def aggregate_cells(rows: list[dict], gray_min: int = GRAY_MIN) -> dict:
    """市场级聚合：热力图格子 / 胜率-时长曲线 / 最惨起点（键与
    fund_start_sweep_cell / fund_start_sweep_curve 列一致）。win=None
    （窗口 < min_span_days）不计入；最惨起点只取 n ≥ gray_min 的格子。"""
    by = {}
    for r in rows:
        if r["win"] is None:
            continue
        by.setdefault((r["start_ym"], r["h"]), []).append(r)
    cells = []
    for (ym, h), rs in sorted(by.items()):
        xs = np.asarray([r["xirr"] for r in rs], dtype=float)
        wins = np.asarray([r["win"] for r in rs], dtype=float)
        prs = np.asarray([r["profit_rate"] for r in rs], dtype=float)
        cells.append({"start_ym": ym, "h": h, "n": len(rs),
                      "win_rate": round(float(wins.mean()), 4),
                      "med_xirr": round(float(np.median(xs)), 6),
                      "p25_xirr": round(float(np.quantile(xs, 0.25)), 6),
                      "p75_xirr": round(float(np.quantile(xs, 0.75)), 6),
                      "med_pr": round(float(np.median(prs)), 6)})
    curve = []
    for h in HORIZONS:
        rs = [r for r in rows if r["h"] == h]      # win=None 已被 cells 侧
        xs = np.asarray([r["xirr"] for r in rs if r["win"] is not None],
                        dtype=float)
        wins = np.asarray([r["win"] for r in rs if r["win"] is not None],
                          dtype=float)
        if len(rs) == 0 or len(xs) == 0:
            continue
        curve.append({"h": h, "n": len(xs),
                      "win_rate": round(float(wins.mean()), 4),
                      "med_xirr": round(float(np.median(xs)), 6),
                      "med_pr": round(float(np.median(
                          [r["profit_rate"] for r in rs
                           if r["win"] is not None])), 6)})
    worst = []
    for h in HORIZONS:
        cs = sorted((c for c in cells if c["h"] == h and c["n"] >= gray_min),
                    key=lambda c: c["win_rate"])[:3]
        worst.extend(cs)
    return {"cells": cells, "curve": curve, "worst": worst}
