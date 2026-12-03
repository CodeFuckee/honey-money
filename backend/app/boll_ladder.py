"""A 股全市场 BOLL 梯度回测引擎（下轨梯买 + 中轨突破加仓 + 上轨清仓）。

策略规格（2026-12-03 grill-me 两轮需求面试定案）：
- 指标：MID = MA(close, window)，UPPER/LOWER = MID ± alpha × STD(close, window)
  （默认 20/2.0；STD=0 恒定序列不触发，防除零）；
- 状态机（单股独立资金，每轮以空仓时资金为本轮基数）：
  1. 下轨第 1 梯（w_low1）：空仓 & 收盘 < LOWER → 买入（唯一建仓触发）；
  2. 下轨第 2 梯（w_low2，须 w_low1>0）：已持第 1 梯 & 尚未加中轨仓 &
     收盘 < LOWER & 相对上次下轨成交价再跌满 drop_step_pct → 买入（阴跌节流）；
  3. 中轨突破加仓（w_mid）：
     - 梯度方案（w_low1>0）：仅持仓 & 本轮未加过 & 上穿 MID（昨收≤昨 MID 且今收>今 MID）
       & 当日未触上轨 → 加仓（空仓不建仓）；
     - 纯突破基线（w_low1=w_low2=0, w_mid=1）：空仓上穿 MID → 直接开仓 100%；
  4. 卖出（优先级高于一切买入）：持仓 & 收盘 ≥ UPPER → 全部清仓；
  5. 可选止损（stop_loss_pct>0）：持仓 & 收盘相对加权持仓均价跌幅达阈值 → 清仓复位。
- 撮合：next_open（T 日收盘信号 → T+1 开盘成交，默认）/ close 对照；
  成交价 fallback 到当日收盘（脏开盘价容错）；开/平仓各按单边费率
  （买佣 commission；卖佣+印花税 sell_tax）。
- 每轮独立核算 → 轮次收益列表 → 全市场池聚合单笔期望 EV、胜率、盈亏比。

与 backtest_full 同构的后台任务编排（进程内 asyncio + PG 双表）：
- boll_ladder_run（任务元数据/进度/过滤/参数/方案）+ boll_ladder_summary
  （方案 × 聚合指标）+ boll_ladder_row（方案 × 个股指标行，分页/排序/搜索）；
- 同参指纹 spec_hash 历史回看（不做行级复用——单遍多方案引擎快，
  复用跨方案行级映射复杂度不值）；单股复盘详情按需现算（不落库省体积）；
- 启动清单（startup.py）与 NAS 空闲守门（busy_check.py）联动防部署误杀。

模块级 store 函数与 _connect/_load_bars_chunk/_lookup_stock_name 均可
monkeypatch（测试离线替换，同 backtest_full 约定）。
"""

import asyncio
import datetime as dt
import hashlib
import json
import math

import numpy as np
import pandas as pd
import psycopg

from . import config
from .backtest.data import load_history

CHUNK = 300             # 每批加载股票数（同 backtest_full）
INIT_CASH = 100_000.0   # 单股独立初始资金（股数取整，一手 100 股）
LOT = 100               # A 股一手股数
SORTABLE = ("total_return", "annual_return", "volatility", "downside_vol",
            "max_drawdown", "max_dd_days", "sharpe", "calmar", "exposure",
            "rounds_count", "win_rate", "buyhold_return", "code")
DELISTED_MODES = ("all", "only", "exclude")
_RANGE_DAYS = {"1y": 365, "3y": 365 * 3, "5y": 365 * 5}

DEFAULT_FILTERS = {"exclude_st": True, "min_bars": 60,
                   "include_delisted": True,
                   "min_market_cap": 0.0, "max_market_cap": 0.0,
                   "max_lot_cost": 0.0}

DEFAULT_SCHEMES = [
    {"id": "low_only",      "name": "纯下轨 100%（基线）",
     "w_low1": 1.0, "w_low2": 0.0, "w_mid": 0.0},
    {"id": "mid_only",      "name": "纯中轨突破 100%（基线）",
     "w_low1": 0.0, "w_low2": 0.0, "w_mid": 1.0},
    {"id": "low70_mid30",   "name": "偏抄底 70/30",
     "w_low1": 0.7, "w_low2": 0.0, "w_mid": 0.3},
    {"id": "low50_mid50",   "name": "均衡 50/50",
     "w_low1": 0.5, "w_low2": 0.0, "w_mid": 0.5},
    {"id": "low30_mid70",   "name": "偏突破 30/70",
     "w_low1": 0.3, "w_low2": 0.0, "w_mid": 0.7},
    {"id": "low20_20_mid60", "name": "两梯抄底 20+20 + 中轨 60",
     "w_low1": 0.2, "w_low2": 0.2, "w_mid": 0.6},
]

_CANCEL_FLAGS: set[int] = set()
_TASKS: dict[int, asyncio.Task] = {}

_DDL = """
CREATE TABLE IF NOT EXISTS boll_ladder_run (
  id SERIAL PRIMARY KEY,
  range_key TEXT NOT NULL,
  boll_window INT NOT NULL,
  alpha DOUBLE PRECISION NOT NULL,
  drop_step_pct DOUBLE PRECISION NOT NULL,
  stop_loss_pct DOUBLE PRECISION NOT NULL DEFAULT 0,
  exec_mode TEXT NOT NULL DEFAULT 'next_open',
  commission DOUBLE PRECISION NOT NULL DEFAULT 2.5e-4,
  sell_tax DOUBLE PRECISION NOT NULL DEFAULT 5e-4,
  adjust BOOLEAN NOT NULL DEFAULT TRUE,
  filters JSONB NOT NULL DEFAULT '{}',
  schemes JSONB NOT NULL DEFAULT '[]',
  status TEXT NOT NULL,
  total INT NOT NULL DEFAULT 0,
  skipped INT NOT NULL DEFAULT 0,
  done INT NOT NULL DEFAULT 0,
  failed INT NOT NULL DEFAULT 0,
  benchmark JSONB,
  error TEXT,
  spec_hash TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  finished_at TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS boll_ladder_summary (
  run_id INT NOT NULL REFERENCES boll_ladder_run(id) ON DELETE CASCADE,
  scheme_id TEXT NOT NULL,
  scheme_name TEXT NOT NULL DEFAULT '',
  w_low1 DOUBLE PRECISION NOT NULL,
  w_low2 DOUBLE PRECISION NOT NULL,
  w_mid DOUBLE PRECISION NOT NULL,
  stock_count INT NOT NULL DEFAULT 0,
  total_rounds INT NOT NULL DEFAULT 0,
  expectancy DOUBLE PRECISION,
  win_rate DOUBLE PRECISION,
  avg_win DOUBLE PRECISION,
  avg_loss DOUBLE PRECISION,
  profit_loss_ratio DOUBLE PRECISION,
  median_round_return DOUBLE PRECISION,
  avg_hold_days DOUBLE PRECISION,
  stop_loss_ratio DOUBLE PRECISION,
  mean_total_return DOUBLE PRECISION,
  median_total_return DOUBLE PRECISION,
  p25_total_return DOUBLE PRECISION,
  p75_total_return DOUBLE PRECISION,
  positive_stock_pct DOUBLE PRECISION,
  beat_buyhold_pct DOUBLE PRECISION,
  mean_annual_return DOUBLE PRECISION,
  median_annual_return DOUBLE PRECISION,
  mean_volatility DOUBLE PRECISION,
  median_volatility DOUBLE PRECISION,
  mean_downside_vol DOUBLE PRECISION,
  mean_max_drawdown DOUBLE PRECISION,
  median_max_drawdown DOUBLE PRECISION,
  p90_max_drawdown DOUBLE PRECISION,
  median_max_dd_days DOUBLE PRECISION,
  mean_sharpe DOUBLE PRECISION,
  mean_calmar DOUBLE PRECISION,
  mean_exposure DOUBLE PRECISION,
  delisted JSONB,
  PRIMARY KEY (run_id, scheme_id)
);
CREATE TABLE IF NOT EXISTS boll_ladder_row (
  run_id INT NOT NULL REFERENCES boll_ladder_run(id) ON DELETE CASCADE,
  scheme_id TEXT NOT NULL,
  code TEXT NOT NULL,
  name TEXT NOT NULL DEFAULT '',
  delisted BOOLEAN NOT NULL DEFAULT FALSE,
  status TEXT NOT NULL,
  total_return DOUBLE PRECISION,
  annual_return DOUBLE PRECISION,
  volatility DOUBLE PRECISION,
  downside_vol DOUBLE PRECISION,
  max_drawdown DOUBLE PRECISION,
  max_dd_days INT,
  sharpe DOUBLE PRECISION,
  calmar DOUBLE PRECISION,
  exposure DOUBLE PRECISION,
  rounds_count INT,
  win_rate DOUBLE PRECISION,
  expectancy DOUBLE PRECISION,
  buyhold_return DOUBLE PRECISION,
  reason TEXT,
  PRIMARY KEY (run_id, scheme_id, code)
);
CREATE INDEX IF NOT EXISTS idx_bl_row_scheme
  ON boll_ladder_row(run_id, scheme_id);
CREATE INDEX IF NOT EXISTS idx_bl_run_spec
  ON boll_ladder_run(spec_hash, status);
"""

_SCHEMA_MARKER = "CREATE TABLE IF NOT EXISTS boll_ladder_run"


def _connect():
    return psycopg.connect(config.DATABASE_URL)


# ------------------------------------------------------- 纯函数：方案 ----

def validate_schemes(schemes) -> list[dict]:
    """方案清单校验：1~12 组、id 唯一非空、权重非负有限、和=1、
    第 2 梯须依赖第 1 梯（w_low2>0 → w_low1>0）。非法 ValueError。"""
    if not isinstance(schemes, list) or not schemes:
        raise ValueError("至少需要 1 组梯度方案")
    if len(schemes) > 12:
        raise ValueError("最多 12 组梯度方案")
    out, seen = [], set()
    for s in schemes:
        if not isinstance(s, dict):
            raise ValueError("方案须为对象")
        sid = str(s.get("id") or "").strip()
        if not sid:
            raise ValueError("方案标识 id 不能为空")
        if sid in seen:
            raise ValueError(f"方案标识重复: {sid}")
        seen.add(sid)
        try:
            w1 = float(s.get("w_low1", 0.0))
            w2 = float(s.get("w_low2", 0.0))
            wm = float(s.get("w_mid", 0.0))
        except (TypeError, ValueError):
            raise ValueError("权重须为数字")
        for w in (w1, w2, wm):
            if not math.isfinite(w):
                raise ValueError("权重须为有限数字")
            if w < 0:
                raise ValueError("权重不可为负（须非负）")
        if abs(w1 + w2 + wm - 1.0) > 1e-6:
            raise ValueError("三档权重之和必须等于 1")
        if w2 > 0 and w1 <= 0:
            raise ValueError("第 2 梯必须依赖第 1 梯（w_low1>0）")
        out.append({"id": sid, "name": str(s.get("name") or sid),
                    "w_low1": w1, "w_low2": w2, "w_mid": wm})
    return out


def spec_hash(spec: dict) -> str:
    """同参指纹：影响结果字段 sha256 前 16 位（同 backtest_full 约定）。"""
    payload = {k: spec.get(k) for k in
               ("range", "window", "alpha", "drop_step_pct", "stop_loss_pct",
                "exec_mode", "commission", "sell_tax", "adjust",
                "filters", "schemes")}
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False,
                           default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()[:16]


# ------------------------------------------------------- 纯函数：指标 ----

def compute_boll(close: np.ndarray, window: int = 20,
                 alpha: float = 2.0) -> tuple:
    """BOLL 上中下轨与样本标准差（纯 NumPy，等价 pandas rolling(ddof=1)）。

    窗口不足处 NaN；样本 sd=0（恒定序列）时上下轨=中轨（不触发穿越）。
    返回 (mid, upper, lower, sd) 四条等长数组。
    """
    n = close.size
    mid = np.full(n, np.nan)
    sd = np.full(n, np.nan)
    if n >= window:
        win = np.lib.stride_tricks.sliding_window_view(close, window)
        mid[window - 1:] = win.mean(axis=1)
        sd[window - 1:] = win.std(axis=1, ddof=1)
    upper = mid + alpha * sd
    lower = mid - alpha * sd
    return mid, upper, lower, sd


# ------------------------------------------------- 纯函数：单股状态机 ----

def _safe_price(o: float, c: float) -> float | None:
    """成交价容错：开盘价缺失/非正回落收盘价（新浪源脏 0/NaN 行）；
    两候选都无效（停牌/退市日无价）返回 None=无法成交，调用方跳过。"""
    if o is not None and np.isfinite(o) and o > 0:
        return float(o)
    if c is not None and np.isfinite(c) and c > 0:
        return float(c)
    return None


def simulate_boll_ladder(dates: list[str], opens: np.ndarray,
                         closes: np.ndarray, mid: np.ndarray,
                         upper: np.ndarray, lower: np.ndarray,
                         sd: np.ndarray, *, scheme: dict,
                         drop_step_pct: float = 0.05,
                         stop_loss_pct: float = 0.0,
                         exec_mode: str = "next_open",
                         commission: float = 2.5e-4,
                         sell_tax: float = 5e-4,
                         include_series: bool = False) -> dict:
    """单股单方案梯度回测（教学契约：信号在 T 日收盘判定，T+1 开盘成交）。

    返回 {total_return, annual_return, volatility, downside_vol,
    max_drawdown, max_dd_days, sharpe, calmar, exposure, rounds_count,
    win_rate, expectancy, rounds_rets, rounds_days, stop_loss_count,
    has_open_position, buyhold_return, events?, equity?}。
    """
    n = closes.size
    w1, w2, wm = scheme["w_low1"], scheme["w_low2"], scheme["w_mid"]
    pure_mid = w1 <= 0 and w2 <= 0 and wm > 0

    cash = INIT_CASH
    shares = 0.0
    invested_cost = 0.0        # 本轮已投入现金（含费）
    last_low_price = None      # 上次下轨成交价（第 2 梯再跌 X% 节流锚）
    added_mid = False          # 本轮是否已加中轨仓
    low2_done = False          # 本轮是否已完成第 2 梯（一轮至多一次）
    events: list[dict] = []
    rounds_rets: list[float] = []
    rounds_days: list[int] = []
    stop_loss_count = 0
    round_start_idx = None
    equity_curve = np.empty(n)
    in_pos_flags = np.zeros(n, dtype=bool)

    def _buy(idx: int, weight: float, kind: str):
        nonlocal cash, shares, invested_cost, last_low_price, round_start_idx
        price = _safe_price(opens[idx], closes[idx]) \
            if exec_mode == "next_open" else \
            _safe_price(None, closes[idx])
        if price is None:
            return                      # 成交日无价（停牌/退市）→ 无法成交
        # 成本价按含费口径（真实现金支出）——止损锚与买入含费一致
        cost_price = price * (1.0 + commission)
        budget = round_start_idx is None and cash or cash  # 轮内现金即预算
        spend = cash * weight
        raw_shares = spend / cost_price
        lots = math.floor(raw_shares / LOT)
        if lots <= 0:
            return
        spend_actual = lots * LOT * cost_price
        if spend_actual > cash:
            spend_actual = cash
        shares += lots * LOT
        cash -= spend_actual
        invested_cost += spend_actual
        if kind in ("low1", "low2"):
            last_low_price = price
        if round_start_idx is None:
            round_start_idx = idx
        events.append({"kind": kind, "date": dates[idx],
                       "price": round(price, 4),
                       "shares": lots * LOT,
                       "cash_after": round(cash, 2),
                       "position_value": round(shares * price, 2)})

    def _sell_all(idx: int, kind: str):
        nonlocal cash, shares, invested_cost, last_low_price, added_mid
        nonlocal low2_done, stop_loss_count, rounds_rets, rounds_days
        nonlocal round_start_idx
        price = _safe_price(opens[idx], closes[idx]) \
            if exec_mode == "next_open" else \
            _safe_price(None, closes[idx])
        if price is None:
            return                      # 成交日无价 → 持仓保留待后续信号
        gross = shares * price * (1.0 - commission - sell_tax)
        if shares <= 0:
            return
        ret = gross / invested_cost - 1.0
        rounds_rets.append(ret)
        rounds_days.append(idx - round_start_idx + 1)
        if kind == "stop_loss":
            stop_loss_count += 1
        cash += gross
        shares = 0.0
        invested_cost = 0.0
        last_low_price = None
        added_mid = False
        low2_done = False
        round_start_idx = None
        events.append({"kind": kind, "date": dates[idx],
                       "price": round(price, 4),
                       "shares": 0,
                       "cash_after": round(cash, 2),
                       "position_value": 0.0})

    last_valid_px = float("nan")   # 估值锚：停牌/退市无价日按最后有效收盘标记
    for i in range(n):
        c_i = closes[i]
        if np.isfinite(c_i) and c_i > 0:
            last_valid_px = c_i
        else:
            equity_curve[i] = cash + shares * (last_valid_px
                                               if np.isfinite(last_valid_px)
                                               else 0.0)
            in_pos_flags[i] = shares > 0
            continue
        price_now = _safe_price(opens[i], c_i)   # None 时下方按收盘标记
        if price_now is None:
            price_now = c_i
        # ---- 信号（基于 T 日收盘与 T 日轨道，优先级：卖出 > 止损 > 中轨加仓 > 下轨买入）----
        sig = None
        if np.isfinite(mid[i]) and np.isfinite(upper[i]) and np.isfinite(lower[i]):
            in_position = shares > 0
            if in_position and c_i >= upper[i]:
                sig = "sell_upper"
            elif (in_position and stop_loss_pct > 0 and invested_cost > 0
                  and c_i <= (invested_cost / shares) * (1.0 - stop_loss_pct)):
                sig = "stop_loss"
            elif (i > 0 and np.isfinite(mid[i - 1])
                  and closes[i - 1] <= mid[i - 1] and c_i > mid[i]
                  and (in_position and not pure_mid and not added_mid
                       and c_i < upper[i]
                       or not in_position and pure_mid)):
                # 上穿中轨：梯度方案仅持仓后加仓（当日不触上轨）；
                # 纯突破基线空仓直接开仓
                sig = "mid"
            if sig is None and w1 > 0:
                if not in_position and c_i < lower[i]:
                    sig = "low1"
                elif (in_position and not low2_done and w2 > 0
                      and last_low_price and c_i < lower[i]
                      and c_i <= last_low_price * (1.0 - drop_step_pct)):
                    sig = "low2"
        # ---- 成交：next_open=T+1 开盘；close=信号当日收盘（教学对照）----
        if sig is not None:
            if exec_mode == "next_open":
                at_idx = i + 1
                if at_idx >= n:
                    sig = None          # 末日信号无处成交，自然作废
            else:
                at_idx = i
        if sig is not None:
            if sig == "sell_upper":
                _sell_all(at_idx, "sell_upper")
            elif sig == "stop_loss":
                _sell_all(at_idx, "stop_loss")
            elif sig == "mid":
                _buy(at_idx, wm, "mid")
                added_mid = True
            elif sig == "low1":
                _buy(at_idx, w1, "low1")
            elif sig == "low2":
                _buy(at_idx, w2, "low2")
                low2_done = True
        equity_curve[i] = cash + shares * c_i   # 逐日按收盘标记（mark-to-close）
        in_pos_flags[i] = shares > 0

    # 期末未平仓：浮动盈亏计入账户，但不计轮次（无平仓价）
    final_value = equity_curve[-1] if n else INIT_CASH
    total_return = final_value / INIT_CASH - 1.0

    days_span = max((dt.date.fromisoformat(dates[-1])
                     - dt.date.fromisoformat(dates[0])).days, 1) if n > 1 else 1
    annual_return = (1.0 + total_return) ** (365.0 / days_span) - 1.0 \
        if total_return > -1 else -1.0

    nav = equity_curve / INIT_CASH
    rets = np.diff(nav)
    sd_all = float(np.std(rets, ddof=1)) if rets.size > 1 else 0.0
    vol = sd_all * math.sqrt(252.0)
    downs = rets[rets < 0]
    vol_down = float(np.std(downs, ddof=1)) * math.sqrt(252.0) \
        if downs.size >= 2 else 0.0
    sharpe = float(np.mean(rets) / sd_all * math.sqrt(252.0)) \
        if sd_all > 0 else 0.0

    peak = np.maximum.accumulate(nav)
    dd = (peak - nav) / peak
    mdd = float(dd.max()) if n else 0.0
    # 最长回撤修复天数（从峰到收复峰的交易日跨度，未修复计到末尾）
    max_dd_days = 0
    cur_start = None
    for i in range(n):
        if dd[i] > 1e-12:
            if cur_start is None:
                cur_start = i
        else:
            if cur_start is not None:
                max_dd_days = max(max_dd_days, i - cur_start)
                cur_start = None
    if cur_start is not None:
        max_dd_days = max(max_dd_days, n - cur_start)

    calmar = annual_return / mdd if mdd > 1e-9 else None
    exposure = float(in_pos_flags.mean()) if n else 0.0
    # 买入持有对照：同 benchmark 口径用有效价段（closes[-1] 在退市股尾部
    # 是 NaN，会污染 buyhold_return 并在落库时炸 jsonb——run 2 生产实证）
    valid_px = closes[np.isfinite(closes) & (closes > 0)]
    bh_ret = float(valid_px[-1] / valid_px[0]) - 1.0 \
        if valid_px.size else None

    out = {
        "status": "ok",
        "total_return": round(total_return, 6),
        "annual_return": round(annual_return, 6),
        "volatility": round(vol, 6),
        "downside_vol": round(vol_down, 6),
        "max_drawdown": round(mdd, 6),
        "max_dd_days": int(max_dd_days),
        "sharpe": round(sharpe, 6),
        "calmar": round(calmar, 6) if calmar is not None else None,
        "exposure": round(exposure, 6),
        "rounds_count": len(rounds_rets),
        "win_rate": (round(sum(1 for r in rounds_rets if r > 0)
                           / len(rounds_rets), 6) if rounds_rets else None),
        "expectancy": (round(sum(rounds_rets) / len(rounds_rets), 6)
                       if rounds_rets else None),
        "rounds_rets": [round(r, 6) for r in rounds_rets],
        "rounds_days": rounds_days,
        "stop_loss_count": stop_loss_count,
        "has_open_position": shares > 0,
        "buyhold_return": round(bh_ret, 6) if bh_ret is not None else None,
    }
    if include_series:
        out["events"] = events
        out["equity"] = [[dates[i], round(float(nav[i]), 6)]
                         for i in range(n)]
        out["drawdown"] = [[dates[i], round(float(-dd[i]), 6)]
                           for i in range(n)]
    return out


def run_stock_all_schemes(dates: list[str], opens: np.ndarray,
                          closes: np.ndarray, *, schemes: list[dict],
                          window: int = 20, alpha: float = 2.0,
                          drop_step_pct: float = 0.05,
                          stop_loss_pct: float = 0.0,
                          exec_mode: str = "next_open",
                          commission: float = 2.5e-4,
                          sell_tax: float = 5e-4,
                          include_series: bool = False) -> dict:
    """单股 × 多方案单遍计算：BOLL 只算一次，逐方案复用同轨道。

    返回 {"schemes": {sid: simulate 结果}, "benchmark": {...}}。
    """
    mid, upper, lower, sd = compute_boll(closes, window=window, alpha=alpha)
    out = {"schemes": {}}
    for s in schemes:
        out["schemes"][s["id"]] = simulate_boll_ladder(
            dates, opens, closes, mid, upper, lower, sd, scheme=s,
            drop_step_pct=drop_step_pct, stop_loss_pct=stop_loss_pct,
            exec_mode=exec_mode, commission=commission, sell_tax=sell_tax,
            include_series=include_series)
    # 买入持有基准（首有效收盘买入）。统计只用有效价段——退市股尾部 NaN
    # 直接截断（退市后无价，存续期止于末有效日）：closes[-1] 是 NaN 时
    # 会污染 bh/dd/std 并在落库时被 PG jsonb 拒绝（run 2 生产实证 NaN bug）
    valid = np.isfinite(closes) & (closes > 0)
    if valid.any():
        first = closes[valid][0]
        px = closes[valid]
        bh = px[-1] / first - 1.0
        nav = px / first
        peak = np.maximum.accumulate(nav)
        dd = (peak - nav) / peak
        r = np.diff(nav)
        sd_r = float(np.std(r, ddof=1)) if r.size > 1 else 0.0
        out["benchmark"] = {
            "total_return": round(float(bh), 6),
            "max_drawdown": round(float(dd.max()), 6),
            "volatility": round(sd_r * math.sqrt(252.0), 6),
        }
    else:
        out["benchmark"] = {"total_return": None, "max_drawdown": None,
                            "volatility": None}
    return out


# --------------------------------------------------- 全市场聚合指标 ----

def aggregate_scheme_summary(scheme: dict, rows: list[dict]) -> dict:
    """方案级全市场聚合：交易轮次期望池 + 个股账户分布（收益/波动/回撤）。

    rows 为该方案所有个股的结果行（含轮次明细列表）。空样本安全零值。
    """
    ok = [r for r in rows if r.get("status") == "ok"]
    all_rets = [r for x in ok for r in (x.get("rounds_rets") or [])]
    wins = [r for r in all_rets if r > 0]
    losses = [abs(r) for r in all_rets if r < 0]
    n_rounds = len(all_rets)
    avg_win = sum(wins) / len(wins) if wins else None
    avg_loss = sum(losses) / len(losses) if losses else None
    win_rate = len(wins) / n_rounds if n_rounds else None
    expectancy = (win_rate * avg_win - (1 - win_rate) * avg_loss
                  if n_rounds and avg_win is not None and avg_loss is not None
                  else (sum(all_rets) / n_rounds if n_rounds else None))

    def _stats(vals, pct=None):
        vals = sorted(v for v in vals if v is not None)
        if not vals:
            return None
        n = len(vals)
        med = vals[n // 2] if n % 2 else (vals[n // 2 - 1] + vals[n // 2]) / 2
        out = {"mean": sum(vals) / n, "median": med}
        if pct is not None:
            out["p25"] = vals[max(int(n * 0.25) - 1, 0)]
            out["p75"] = vals[min(int(n * 0.75), n - 1)]
            out["p90"] = vals[min(int(n * 0.90), n - 1)]
        return out

    rets_s = _stats([r.get("total_return") for r in ok], pct=True)
    ann_s = _stats([r.get("annual_return") for r in ok])
    vol_s = _stats([r.get("volatility") for r in ok])
    dvol_s = _stats([r.get("downside_vol") for r in ok])
    mdd_s = _stats([r.get("max_drawdown") for r in ok], pct=True)
    dday_s = _stats([r.get("max_dd_days") for r in ok])
    sharpe_s = _stats([r.get("sharpe") for r in ok])
    calmar_s = _stats([r.get("calmar") for r in ok])
    expo_s = _stats([r.get("exposure") for r in ok])
    hold_days = [d for x in ok for d in (x.get("rounds_days") or [])]
    n_stops = sum(x.get("stop_loss_count") or 0 for x in ok)

    delisted_rows = [r for r in ok if r.get("delisted")]
    delisted_stats = None
    if delisted_rows:
        dl_rets = _stats([r.get("total_return") for r in delisted_rows])
        n_rounds_dl = sum(len(x.get("rounds_rets") or [])
                          for x in delisted_rows)
        dl_wins = sum(1 for x in delisted_rows
                      for r in (x.get("rounds_rets") or []) if r > 0)
        delisted_stats = {
            "stock_count": len(delisted_rows),
            "mean_total_return": round(dl_rets["mean"], 6) if dl_rets else None,
            "median_total_return": (round(dl_rets["median"], 6)
                                    if dl_rets else None),
            "total_rounds": n_rounds_dl,
            "win_rate": (round(dl_wins / n_rounds_dl, 6)
                         if n_rounds_dl else None),
        }

    beat = sum(1 for r in ok
               if r.get("buyhold_return") is not None
               and r.get("total_return") is not None
               and r["total_return"] > r["buyhold_return"])
    beat_den = sum(1 for r in ok if r.get("buyhold_return") is not None)

    summary = {
        "scheme_id": scheme["id"], "scheme_name": scheme.get("name") or "",
        "w_low1": scheme["w_low1"], "w_low2": scheme["w_low2"],
        "w_mid": scheme["w_mid"],
        "stock_count": len(ok),
        "total_rounds": n_rounds,
        "expectancy": round(expectancy, 6) if expectancy is not None else None,
        "win_rate": round(win_rate, 6) if win_rate is not None else None,
        "avg_win": round(avg_win, 6) if avg_win is not None else None,
        "avg_loss": round(avg_loss, 6) if avg_loss is not None else None,
        "profit_loss_ratio": (round(avg_win / avg_loss, 6)
                              if avg_win is not None and avg_loss
                              else None),
        "median_round_return": None,
        "avg_hold_days": (round(sum(hold_days) / len(hold_days), 2)
                          if hold_days else None),
        "stop_loss_ratio": round(n_stops / n_rounds, 6) if n_rounds else None,
        "mean_total_return": (round(rets_s["mean"], 6) if rets_s else None),
        "median_total_return": (round(rets_s["median"], 6) if rets_s else None),
        "p25_total_return": (round(rets_s["p25"], 6)
                             if rets_s and "p25" in rets_s else None),
        "p75_total_return": (round(rets_s["p75"], 6)
                             if rets_s and "p75" in rets_s else None),
        "positive_stock_pct": (round(sum(1 for r in ok
                                         if (r.get("total_return") or 0) > 0)
                                      / len(ok), 6) if ok else None),
        "beat_buyhold_pct": (round(beat / beat_den, 6) if beat_den else None),
        "mean_annual_return": (round(ann_s["mean"], 6) if ann_s else None),
        "median_annual_return": (round(ann_s["median"], 6) if ann_s else None),
        "mean_volatility": round(vol_s["mean"], 6) if vol_s else None,
        "median_volatility": (round(vol_s["median"], 6) if vol_s else None),
        "mean_downside_vol": (round(dvol_s["mean"], 6) if dvol_s else None),
        "mean_max_drawdown": (round(mdd_s["mean"], 6) if mdd_s else None),
        "median_max_drawdown": (round(mdd_s["median"], 6)
                                if mdd_s else None),
        "p90_max_drawdown": (round(mdd_s["p90"], 6)
                             if mdd_s and "p90" in mdd_s else None),
        "median_max_dd_days": (round(dday_s["median"], 2)
                               if dday_s else None),
        "mean_sharpe": round(sharpe_s["mean"], 6) if sharpe_s else None,
        "mean_calmar": round(calmar_s["mean"], 6) if calmar_s else None,
        "mean_exposure": round(expo_s["mean"], 6) if expo_s else None,
        "delisted": delisted_stats,
    }
    if all_rets:
        srt = sorted(all_rets)
        m = srt[n_rounds // 2] if n_rounds % 2 else \
            (srt[n_rounds // 2 - 1] + srt[n_rounds // 2]) / 2
        summary["median_round_return"] = round(m, 6)
    return summary


# ------------------------------------------------------------ store ----

def _json_safe(obj):
    """递归清洗 NaN/Inf → None（PG jsonb 拒绝 NaN 字面量；防线——上游任何
    未预见的 NaN 通道降级为 null 而非炸整场 run，run 2 生产实证）。"""
    if isinstance(obj, dict):
        return {k: _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_json_safe(v) for v in obj]
    if isinstance(obj, float) and not math.isfinite(obj):
        return None
    return obj


def ensure_schema(conn) -> None:
    conn.cursor().execute(_DDL)


def has_running_run() -> bool:
    with _connect() as conn:
        row = conn.cursor().execute(
            "SELECT 1 FROM boll_ladder_run WHERE status IN "
            "('running','canceling') LIMIT 1").fetchone()
    return row is not None


def create_run(spec: dict) -> int:
    with _connect() as conn:
        cur = conn.cursor().execute(
            """INSERT INTO boll_ladder_run
               (range_key, boll_window, alpha, drop_step_pct, stop_loss_pct,
                exec_mode, commission, sell_tax, adjust, filters, schemes,
                status, spec_hash)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'running',%s)
               RETURNING id""",
            (spec["range"], spec["window"], spec["alpha"],
             spec["drop_step_pct"], spec["stop_loss_pct"],
             spec["exec_mode"], spec["commission"], spec["sell_tax"],
             spec["adjust"], json.dumps(spec["filters"]),
             json.dumps(spec["schemes"]), spec_hash(spec)))
        run_id = cur.fetchone()[0]
        conn.commit()
    return run_id


def get_run(run_id: int) -> dict | None:
    with _connect() as conn:
        cur = conn.cursor().execute(
            "SELECT id, range_key, boll_window AS window, alpha,"
            " drop_step_pct, stop_loss_pct, exec_mode, commission,"
            " sell_tax, adjust, filters, schemes, status, total, skipped,"
            " done, failed, benchmark, error, created_at, finished_at"
            " FROM boll_ladder_run WHERE id=%s", (run_id,))
        row = cur.fetchone()
    if row is None:
        return None
    keys = ("id", "range", "window", "alpha", "drop_step_pct",
            "stop_loss_pct", "exec_mode", "commission", "sell_tax",
            "adjust", "filters", "schemes", "status", "total", "skipped",
            "done", "failed", "benchmark", "error", "created_at",
            "finished_at")
    d = dict(zip(keys, row))
    for k in ("filters", "schemes", "benchmark"):
        d[k] = json.loads(d[k]) if isinstance(d[k], str) else d[k]
    return d


def list_runs() -> list[dict]:
    with _connect() as conn:
        rows = conn.cursor().execute(
            "SELECT id, range_key, boll_window AS window, alpha,"
            " stop_loss_pct, exec_mode, schemes, status, total, skipped,"
            " done, failed, error, created_at, finished_at"
            " FROM boll_ladder_run ORDER BY id DESC LIMIT 50").fetchall()
    keys = ("id", "range", "window", "alpha", "stop_loss_pct",
            "exec_mode", "schemes", "status", "total", "skipped", "done",
            "failed", "error", "created_at", "finished_at")
    out = []
    for r in rows:
        d = dict(zip(keys, r))
        if isinstance(d["schemes"], str):
            d["schemes"] = json.loads(d["schemes"])
        out.append(d)
    return out


def set_run_totals(run_id: int, total: int, skipped: int) -> None:
    with _connect() as conn:
        conn.cursor().execute(
            "UPDATE boll_ladder_run SET total=%s, skipped=%s WHERE id=%s",
            (total, skipped, run_id))
        conn.commit()


def update_progress(run_id: int, done: int, failed: int) -> None:
    with _connect() as conn:
        conn.cursor().execute(
            "UPDATE boll_ladder_run SET done=%s, failed=%s WHERE id=%s",
            (done, failed, run_id))
        conn.commit()


def insert_rows(run_id: int, rows: list[dict], summaries: list[dict],
                benchmark: dict | None = None) -> None:
    """整批落库：方案×个股行 + 方案级聚合 + 基准（逐方案批内一次连接）。"""
    if not rows and not summaries:
        return
    with _connect() as conn:
        cur = conn.cursor()
        if rows:
            cur.executemany(
                """INSERT INTO boll_ladder_row
                   (run_id, scheme_id, code, name, delisted, status,
                    total_return, annual_return, volatility, downside_vol,
                    max_drawdown, max_dd_days, sharpe, calmar, exposure,
                    rounds_count, win_rate, expectancy, buyhold_return,
                    reason)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,
                           %s,%s,%s,%s,%s)
                   ON CONFLICT (run_id, scheme_id, code) DO NOTHING""",
                [(run_id, r["scheme_id"], r["code"], r["name"],
                  bool(r.get("delisted")), r["status"], r["total_return"],
                  r["annual_return"], r["volatility"], r["downside_vol"],
                  r["max_drawdown"], r["max_dd_days"], r["sharpe"],
                  r["calmar"], r["exposure"], r["rounds_count"],
                  r["win_rate"], r["expectancy"], r["buyhold_return"],
                  r.get("reason")) for r in rows])
        if summaries:
            cur.executemany(
                """INSERT INTO boll_ladder_summary
                   (run_id, scheme_id, scheme_name, w_low1, w_low2, w_mid,
                    stock_count, total_rounds, expectancy, win_rate,
                    avg_win, avg_loss, profit_loss_ratio,
                    median_round_return, avg_hold_days, stop_loss_ratio,
                    mean_total_return, median_total_return,
                    p25_total_return, p75_total_return,
                    positive_stock_pct, beat_buyhold_pct,
                    mean_annual_return, median_annual_return,
                    mean_volatility, median_volatility,
                    mean_downside_vol, mean_max_drawdown,
                    median_max_drawdown, p90_max_drawdown,
                    median_max_dd_days, mean_sharpe, mean_calmar,
                    mean_exposure, delisted)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,
                           %s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,
                           %s,%s,%s,%s,%s)
                   ON CONFLICT (run_id, scheme_id) DO UPDATE SET
                     scheme_name=EXCLUDED.scheme_name,
                     stock_count=EXCLUDED.stock_count,
                     total_rounds=EXCLUDED.total_rounds,
                     expectancy=EXCLUDED.expectancy""",
                [(run_id, s["scheme_id"], s["scheme_name"], s["w_low1"],
                  s["w_low2"], s["w_mid"], s["stock_count"],
                  s["total_rounds"], s["expectancy"], s["win_rate"],
                  s["avg_win"], s["avg_loss"], s["profit_loss_ratio"],
                  s["median_round_return"], s["avg_hold_days"],
                  s["stop_loss_ratio"], s["mean_total_return"],
                  s["median_total_return"], s["p25_total_return"],
                  s["p75_total_return"], s["positive_stock_pct"],
                  s["beat_buyhold_pct"], s["mean_annual_return"],
                  s["median_annual_return"], s["mean_volatility"],
                  s["median_volatility"], s["mean_downside_vol"],
                  s["mean_max_drawdown"], s["median_max_drawdown"],
                  s["p90_max_drawdown"], s["median_max_dd_days"],
                  s["mean_sharpe"], s["mean_calmar"], s["mean_exposure"],
                  json.dumps(_json_safe(s["delisted"])) if s["delisted"] else None)
                 for s in summaries])
        if benchmark is not None:
            cur.execute("UPDATE boll_ladder_run SET benchmark=%s"
                        " WHERE id=%s",
                        (json.dumps(_json_safe(benchmark)), run_id))
        conn.commit()


def finish_run(run_id: int, status: str,
               benchmark: dict | None = None, error: str | None = None) -> None:
    with _connect() as conn:
        conn.cursor().execute(
            "UPDATE boll_ladder_run SET status=%s, benchmark="
            "COALESCE(%s, benchmark), error=%s, finished_at=now()"
            " WHERE id=%s",
            (status, json.dumps(_json_safe(benchmark)) if benchmark else None,
             error, run_id))
        conn.commit()
    _CANCEL_FLAGS.discard(run_id)


def request_cancel(run_id: int) -> bool:
    if get_run(run_id) is None:
        return False
    _CANCEL_FLAGS.add(run_id)
    return True


def get_summaries(run_id: int) -> list[dict]:
    with _connect() as conn:
        rows = conn.cursor().execute(
            "SELECT scheme_id, scheme_name, w_low1, w_low2, w_mid,"
            " stock_count, total_rounds, expectancy, win_rate, avg_win,"
            " avg_loss, profit_loss_ratio, median_round_return,"
            " avg_hold_days, stop_loss_ratio, mean_total_return,"
            " median_total_return, p25_total_return, p75_total_return,"
            " positive_stock_pct, beat_buyhold_pct, mean_annual_return,"
            " median_annual_return, mean_volatility, median_volatility,"
            " mean_downside_vol, mean_max_drawdown, median_max_drawdown,"
            " p90_max_drawdown, median_max_dd_days, mean_sharpe,"
            " mean_calmar, mean_exposure, delisted"
            " FROM boll_ladder_summary WHERE run_id=%s", (run_id,)).fetchall()
    keys = ("scheme_id", "scheme_name", "w_low1", "w_low2", "w_mid",
            "stock_count", "total_rounds", "expectancy", "win_rate",
            "avg_win", "avg_loss", "profit_loss_ratio",
            "median_round_return", "avg_hold_days", "stop_loss_ratio",
            "mean_total_return", "median_total_return", "p25_total_return",
            "p75_total_return", "positive_stock_pct", "beat_buyhold_pct",
            "mean_annual_return", "median_annual_return",
            "mean_volatility", "median_volatility", "mean_downside_vol",
            "mean_max_drawdown", "median_max_drawdown", "p90_max_drawdown",
            "median_max_dd_days", "mean_sharpe", "mean_calmar",
            "mean_exposure", "delisted")
    out = []
    for r in rows:
        d = dict(zip(keys, r))
        if isinstance(d["delisted"], str):
            d["delisted"] = json.loads(d["delisted"])
        out.append(d)
    return out


def get_rows(run_id: int, scheme_id: str, sort: str = "total_return",
             desc: bool = True, page: int = 0, size: int = 50,
             delisted: str = "all", q: str = "") -> dict:
    """方案×个股明细分页（排序白名单防注入 + 名称/代码模糊搜索 + 退市过滤）。"""
    if sort not in SORTABLE:
        sort = "total_return"
    order = f"{sort} DESC NULLS LAST" if desc else f"{sort} ASC NULLS LAST"
    if sort != "code":
        order += ", code ASC"
    join = where = ""
    params: list = [run_id, scheme_id]
    if delisted in ("only", "exclude"):
        where += " AND r.delisted = %s"
        params.append(delisted == "only")
    if q:
        where += " AND (r.code ILIKE %s OR r.name ILIKE %s)"
        pat = f"%{q}%"
        params.extend([pat, pat])
    with _connect() as conn:
        cur = conn.cursor()
        total = cur.execute(
            f"SELECT count(*) FROM boll_ladder_row r WHERE r.run_id=%s"
            f" AND r.scheme_id=%s{where}", params).fetchone()[0]
        rows = cur.execute(
            f"""SELECT r.code, r.name, r.delisted, r.status, r.total_return,
                       r.annual_return, r.volatility, r.downside_vol,
                       r.max_drawdown, r.max_dd_days, r.sharpe, r.calmar,
                       r.exposure, r.rounds_count, r.win_rate,
                       r.expectancy, r.buyhold_return, r.reason
                FROM boll_ladder_row r WHERE r.run_id=%s AND r.scheme_id=%s
                {where} ORDER BY {order} LIMIT %s OFFSET %s""",
            params + [size, page * size]).fetchall()
    keys = ("code", "name", "delisted", "status", "total_return",
            "annual_return", "volatility", "downside_vol", "max_drawdown",
            "max_dd_days", "sharpe", "calmar", "exposure", "rounds_count",
            "win_rate", "expectancy", "buyhold_return", "reason")
    return {"total": total, "rows": [dict(zip(keys, r)) for r in rows]}


def export_csv(run_id: int, scheme_id: str) -> str:
    import csv
    import io
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["code", "name", "delisted", "status", "total_return",
                     "annual_return", "volatility", "downside_vol",
                     "max_drawdown", "max_dd_days", "sharpe", "calmar",
                     "exposure", "rounds_count", "win_rate", "expectancy",
                     "buyhold_return", "reason"])
    with _connect() as conn:
        rows = conn.cursor().execute(
            "SELECT code, name, delisted, status, total_return,"
            " annual_return, volatility, downside_vol, max_drawdown,"
            " max_dd_days, sharpe, calmar, exposure, rounds_count,"
            " win_rate, expectancy, buyhold_return, reason"
            " FROM boll_ladder_row WHERE run_id=%s AND scheme_id=%s"
            " ORDER BY code", (run_id, scheme_id)).fetchall()
    for r in rows:
        writer.writerow(["" if v is None else v for v in r])
    return buf.getvalue()


# --------------------------------------------------- 单股复盘（现算） ----

def _lookup_stock_name(code: str) -> str:
    with _connect() as conn:
        row = conn.cursor().execute(
            "SELECT name FROM stock_basic WHERE code=%s", (code,)).fetchone()
    return row[0] if row else code


def stock_detail(run_id: int, code: str, scheme_id: str) -> dict | None:
    """单股复盘详情：按 run 参数现算 OHLC/BOLL/净值/事件/逐轮明细。

    不落库（5500 股 × N 方案日级曲线体积不可承受），详情页按需现算秒级。
    """
    run = get_run(run_id)
    if run is None:
        return None
    scheme = next((s for s in run["schemes"] if s["id"] == scheme_id), None)
    if scheme is None:
        return None
    start = _range_start(run["range"])
    pack = _load_bars_chunk([code], run)
    bars = pack.get("bars") or {}
    close = bars.get("close")
    if close is None or code not in close.columns:
        return None
    dates = [d.strftime("%Y-%m-%d") for d in close.index]
    closes = close[code].to_numpy(dtype=float)
    opens = bars["open"][code].to_numpy(dtype=float)
    mid, upper, lower, sd = compute_boll(
        closes, window=run["window"], alpha=run["alpha"])
    res = simulate_boll_ladder(
        dates, opens, closes, mid, upper, lower, sd, scheme=scheme,
        drop_step_pct=run["drop_step_pct"],
        stop_loss_pct=run["stop_loss_pct"], exec_mode=run["exec_mode"],
        commission=run["commission"], sell_tax=run["sell_tax"],
        include_series=True)
    return {
        "code": code, "name": _lookup_stock_name(code),
        "scheme_id": scheme_id,
        "ohlc": [[dates[i], (round(float(opens[i]), 4)
                             if np.isfinite(opens[i]) and opens[i] > 0
                             else None),
                  round(float(closes[i]), 4)]
                 for i in range(len(dates))],
        "boll": [[dates[i],
                  round(float(mid[i]), 4) if np.isfinite(mid[i]) else None,
                  round(float(upper[i]), 4) if np.isfinite(upper[i]) else None,
                  round(float(lower[i]), 4) if np.isfinite(lower[i]) else None]
                 for i in range(len(dates))],
        "equity": res["equity"], "drawdown": res["drawdown"],
        "events": res["events"],
        "rounds_detail": [
            {"ret": r, "days": res["rounds_days"][i]}
            for i, r in enumerate(res["rounds_rets"])],
        "metrics": {k: v for k, v in res.items()
                    if k not in ("equity", "drawdown", "events",
                                 "rounds_rets", "rounds_days")},
    }


# ------------------------------------------------------- range/universe ----

def _range_start(range_key: str) -> str | None:
    today = dt.date.today()
    return (today - dt.timedelta(days=_RANGE_DAYS.get(range_key, 1095))
            ).isoformat() if range_key != "all" else None


# 复用 backtest_full 的 universe 过滤（同一套 ST/退市/K线数/选股域语义）
def _filter_universe(stocks, counts, **kw):
    from .backtest_full import filter_universe
    return filter_universe(stocks, counts, **kw)


def _ref_metrics(start: str | None) -> dict:
    from .backtest_full import _range_ref_metrics
    return _range_ref_metrics(start)


def _load_universe(run_id: int, spec: dict) -> tuple[list[dict], int]:
    start = _range_start(spec["range"])
    filters = spec.get("filters") or {}
    include_delisted = bool(filters.get("include_delisted", True))
    with _connect() as conn:
        cur = conn.cursor()
        if include_delisted:
            rows = cur.execute(
                "SELECT code, name, delisted FROM stock_basic "
                "ORDER BY code").fetchall()
        else:
            rows = cur.execute(
                "SELECT code, name, delisted FROM stock_basic "
                "WHERE delisted = FALSE ORDER BY code").fetchall()
        stocks = [{"code": c, "name": n, "delisted": bool(d)}
                  for c, n, d in rows]
        if start is None:
            counts = dict(cur.execute(
                "SELECT code, count(DISTINCT trade_date) FROM daily_bar"
                " GROUP BY code").fetchall())
        else:
            counts = dict(cur.execute(
                "SELECT code, count(DISTINCT trade_date) FROM daily_bar"
                " WHERE trade_date >= %s GROUP BY code", (start,)))
    ref_metrics = _ref_metrics(start)
    kept, skipped = _filter_universe(
        stocks, counts,
        exclude_st=bool(filters.get("exclude_st", True)),
        min_bars=int(filters.get("min_bars", 60)),
        include_delisted=include_delisted,
        ref_metrics=ref_metrics,
        min_market_cap=filters.get("min_market_cap", 0),
        max_market_cap=filters.get("max_market_cap", 0),
        max_lot_cost=filters.get("max_lot_cost", 0))
    set_run_totals(run_id, total=len(kept), skipped=skipped)
    return kept, skipped


def _load_bars_chunk(codes: list[str], spec: dict) -> dict:
    """加载一批行情（复用 backtest_full 同款复权链路）。"""
    from .backtest_full import _load_bars_chunk as _lbc
    return _lbc(codes, {"range": spec["range"],
                        "adjust": spec.get("adjust", True)})


# --------------------------------------------------------- worker ----

def start_run_job(run_id: int, spec: dict) -> None:
    _TASKS[run_id] = asyncio.create_task(execute_run(run_id, spec))


def _canceled(run_id: int) -> bool:
    return run_id in _CANCEL_FLAGS


async def execute_run(run_id: int, spec: dict) -> None:
    """后台任务主体：universe 过滤 → 分批加载 → 单遍多方案 → 聚合落库。

    内存策略：逐股逐方案行立即插入缓冲，按 CHUNK 批 flush 落库——
    5500 股 × 6 方案行 ≈ 33k 行可全量缓冲后一次写（内存 ~20MB），
    简化失败语义（中途崩=无行，重跑即得）。
    """
    try:
        universe, _ = await asyncio.to_thread(_load_universe, run_id, spec)
        schemes = spec["schemes"]
        row_buf: list[dict] = []
        bench_acc = {"stock_count": 0, "total_returns": [], "mdds": []}
        done = failed = 0

        def _flush():
            if row_buf:
                summaries = [aggregate_scheme_summary(
                    s, [r for r in row_buf if r["scheme_id"] == s["id"]])
                    for s in schemes]
                # 聚合须基于全量行——flush 时只写行、聚合留到最后
                insert_rows(run_id, row_buf, [], None)
                row_buf.clear()

        for i in range(0, len(universe), CHUNK):
            if _canceled(run_id):
                finish_run(run_id, "canceled")
                return
            chunk = universe[i:i + CHUNK]
            pack = await asyncio.to_thread(
                _load_bars_chunk, [s["code"] for s in chunk], spec)
            bars = pack.get("bars") or {}
            close = bars.get("close")
            for s in chunk:
                code, name = s["code"], s["name"]
                if close is None or code not in close.columns:
                    failed += 1
                    for sch in schemes:
                        row_buf.append({
                            "scheme_id": sch["id"], "code": code,
                            "name": name, "delisted": s.get("delisted"),
                            "status": "failed", "total_return": None,
                            "annual_return": None, "volatility": None,
                            "downside_vol": None, "max_drawdown": None,
                            "max_dd_days": None, "sharpe": None,
                            "calmar": None, "exposure": None,
                            "rounds_count": None, "win_rate": None,
                            "expectancy": None, "buyhold_return": None,
                            "reason": "区间内无行情数据"})
                    continue
                dates = [d.strftime("%Y-%m-%d") for d in close.index]
                closes = close[code].to_numpy(dtype=float)
                opens = bars["open"][code].to_numpy(dtype=float)
                try:
                    out = run_stock_all_schemes(
                        dates, opens, closes, schemes=schemes,
                        window=spec["window"], alpha=spec["alpha"],
                        drop_step_pct=spec["drop_step_pct"],
                        stop_loss_pct=spec["stop_loss_pct"],
                        exec_mode=spec["exec_mode"],
                        commission=spec["commission"],
                        sell_tax=spec["sell_tax"])
                except Exception as exc:
                    failed += 1
                    for sch in schemes:
                        row_buf.append({
                            "scheme_id": sch["id"], "code": code,
                            "name": name, "delisted": s.get("delisted"),
                            "status": "failed", "total_return": None,
                            "annual_return": None, "volatility": None,
                            "downside_vol": None, "max_drawdown": None,
                            "max_dd_days": None, "sharpe": None,
                            "calmar": None, "exposure": None,
                            "rounds_count": None, "win_rate": None,
                            "expectancy": None, "buyhold_return": None,
                            "reason": f"{type(exc).__name__}: {str(exc)[:80]}"})
                    continue
                for sch in schemes:
                    m = out["schemes"][sch["id"]]
                    row_buf.append({
                        "scheme_id": sch["id"], "code": code, "name": name,
                        "delisted": s.get("delisted"), "status": "ok",
                        "total_return": m["total_return"],
                        "annual_return": m["annual_return"],
                        "volatility": m["volatility"],
                        "downside_vol": m["downside_vol"],
                        "max_drawdown": m["max_drawdown"],
                        "max_dd_days": m["max_dd_days"],
                        "sharpe": m["sharpe"], "calmar": m["calmar"],
                        "exposure": m["exposure"],
                        "rounds_count": m["rounds_count"],
                        "win_rate": m["win_rate"],
                        "expectancy": m["expectancy"],
                        "buyhold_return": m["buyhold_return"],
                        # 轮次明细仅内存传递供 aggregate_scheme_summary
                        # 聚合轮次池（EV/胜率）——不落库（insert_rows 取
                        # 具名列，多余 key 无影响）；run 3 生产实证漏带
                        # 该字段致轮次池全空
                        "rounds_rets": m["rounds_rets"],
                        "rounds_days": m["rounds_days"],
                        "stop_loss_count": m["stop_loss_count"],
                        "reason": None})
                bm = out["benchmark"]
                if bm["total_return"] is not None:
                    bench_acc["stock_count"] += 1
                    bench_acc["total_returns"].append(bm["total_return"])
                    bench_acc["mdds"].append(bm["max_drawdown"])
                done += 1
            await asyncio.to_thread(update_progress, run_id, done, failed)
            await asyncio.sleep(0)

        if _canceled(run_id):
            finish_run(run_id, "canceled")
            return
        await asyncio.to_thread(insert_rows, run_id, row_buf, [], None)
        summaries = []
        for sch in schemes:
            summaries.append(aggregate_scheme_summary(
                sch, [r for r in row_buf if r["scheme_id"] == sch["id"]]))
        bench = None
        if bench_acc["stock_count"]:
            tr = sorted(bench_acc["total_returns"])
            n = len(tr)
            bench = {
                "stock_count": n,
                "mean_total_return": round(sum(tr) / n, 6),
                "median_total_return": round(
                    tr[n // 2] if n % 2 else
                    (tr[n // 2 - 1] + tr[n // 2]) / 2, 6),
                "mean_max_drawdown": round(
                    sum(bench_acc["mdds"]) / n, 6),
            }
        await asyncio.to_thread(insert_rows, run_id, [], summaries, bench)
        finish_run(run_id, "done" if done else "failed",
                   benchmark=bench,
                   error=None if done else "区间内无可用行情数据")
    except Exception as exc:                    # 异常兜底置 failed 终态
        try:
            finish_run(run_id, "failed",
                       error=f"{type(exc).__name__}: {str(exc)[:200]}")
        except Exception:
            pass


def mark_interrupted_on_startup() -> None:
    """后端重启后把遗留 running 标 interrupted（同 backtest_full 约定）。"""
    with _connect() as conn:
        conn.cursor().execute(
            "UPDATE boll_ladder_run SET status='interrupted',"
            " finished_at=now() WHERE status IN ('running','canceling')")
        conn.commit()
