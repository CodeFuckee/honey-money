"""止盈策略对比（2026-12-07 五十一轮；五十五轮起含分批止盈家族）：
单基金同一定投方式下「固定 30% 止盈 vs 移动止盈/回撤止盈 12 参数组合
vs 分批止盈 4 变体 vs 不止盈」实时对比。

移动止盈语义（背景与单基金实测见知识库
25-projects/honey-money/trailing-tp-000311-comparison.md）：
- 当轮持仓浮盈 pr（= 市值/已投入 - 1，与引擎止盈触发线同口径）的峰值
  ≥ 激活线后武装；武装后 pr 从当轮峰值回撤 ≥ 回撤线（百分点）即全仓
  赎回、开启新一轮；
- 买入行为与固定止盈完全同一条状态机路径（DCA_METHODS 全部档位分派
  逐位复刻 simulate_multi：share 等份额 / 回撤梯度 / 浮盈·盈亏阶梯），
  唯一差异在退出规则——对比口径干净；pr ≥0 后（pl_ladder 系停投）
  invested 冻结，峰值纯由净值驱动、无买入扰动；
- 不止盈基线零新语义：fixed_tp=1e9（与 scratch/tp_hold_baseline 同套路）。

分批止盈语义（背景与单基金实测见知识库
25-projects/honey-money/staged-tp-000311-comparison.md，五十五轮入引擎）：
- 阶梯表 tranches=((阈值, 卖出比例), …, (阈值N, 1.0))：pr ≥ 阈值按比例
  赎回该档份额，末档全仓清仓开新一轮；各档每轮至多触发一次；比例赎回
  不改 pr（value/invested 同比缩水）→ 跳空穿多档当日依序全触发；
- 部分赎回成本/申费按份额比例扣减；rounds 只计清仓轮、partials 单记；
- 锚定：单档 (0.30, 1.0) ≡ simulate_multi(tp=0.30) 逐字段全等
  （test_tp_compare.py::TestStagedTp）。

口径：展示费率 disc（A 类申购一折，与计划页 _PLAN_FEE 同源），三费率
全算、best 按 disc XIRR 最大标注（BEST_TOL=0.5pp 容差并列「基本打平」）。

分层：
- simulate_tp_variant：固定/移动止盈纯状态机（fixed_tp 与
  activation/retrace 互斥）；
- simulate_staged：分批止盈纯状态机；
- compute_tp_compare：纯计算编排（离线可跑，单测直接喂合成净值）；
- fetch_tp_compare：DB 编排（降级契约同族：PG 不可达/基金无数据/净值
  不足 → 200 status=down，不抛）。
路由挂 dca_plan.register_dca_plan_route（GET /api/funds/dca/tp-compare）。
"""

import time

import numpy as np
import pandas as pd
import psycopg

from .dca_api import _safe
from .dca_backtest import (AMOUNT, DCA_METHODS, MIN_SPAN_DAYS, PL_LOSS_LADDERS,
                           PROFIT_LADDERS, DD_LADDERS, WINDOW_10Y,
                           _finalize_tp_state, _load_basic, _load_nav,
                           _net_redeem, _new_tp_state, fee_schedules_for,
                           prep_window)

# 移动止盈参数网格（2026-12-07 用户确认的完整 14 行展示口径）：
# 激活线 10%~30% × 回撤线 5/10/15pp（回撤线 < 激活线，保证武装出场不亏）
GRID_ACT = (0.10, 0.15, 0.20, 0.25, 0.30)
GRID_RET = (0.05, 0.10, 0.15)
BEST_TOL = 0.005     # best 并列容差（0.5pp = 「基本打平」）
DEFAULT_METHOD = "pl_ladder_stop"   # 盈亏阶梯即停（用户指定的对比口径）
COMPARE_FEE = "disc"   # 展示费率（行内统计与 best 均按此口径）
# 分批止盈家族（五十五轮，用户确认的 4 变体；两档制与三档制各二——
# 单基金实测（staged-tp-000311-comparison.md）：20%½/35%清 是近10年全场
# 冠军，三档制右尾吃不满、贴线档位对费用敏感）
STAGED_DEFS = (
    ("staged_20_35", "分批(20%½/35%清)",
     ((0.20, 0.5), (0.35, 1.0))),
    ("staged_25_40", "分批(25%½/40%清)",
     ((0.25, 0.5), (0.40, 1.0))),
    ("staged_203050", "分批(20%⅓/30%⅓/50%清)",
     ((0.20, 1 / 3), (0.30, 1 / 3), (0.50, 1.0))),
    ("staged_152540", "分批(15%⅓/25%⅓/40%清)",
     ((0.15, 1 / 3), (0.25, 1 / 3), (0.40, 1.0))),
)


def simulate_staged(dates: pd.DatetimeIndex, adj: np.ndarray, fee=None,
                    tranches=((0.20, 0.5), (0.35, 1.0)),
                    *, method: str = DEFAULT_METHOD,
                    min_span_days: int | None = None) -> dict:
    """单状态机：任意 DCA_METHODS 定投 + 分批止盈（引擎同构买入块）。

    阶梯表 tranches 逐档触发：pr（= 市值/已投入 - 1）≥ 阈值按比例赎回
    该档份额（份额/成本/申费同比例缩水，pr 不变→跳空穿多档当日依序全
    触发），末档 f=1.0 全仓清仓开新一轮（与引擎固定止盈同一清算路径，
    单档 (T,1.0) ≡ simulate_multi(tp=T) 逐字段全等——锚定测试钉死）。
    返回 _finalize_tp_state 同构结果 + "partials" 列表（(日期, 触发时
    pr, 卖出比例, 当日复权净值)——非清仓的部分止盈，rounds 只计清仓）。
    """
    if method not in DCA_METHODS:
        raise ValueError(f"unknown dca method: {method!r}")
    ladder = DD_LADDERS.get(method)
    pr_ladder = PROFIT_LADDERS.get(method)
    pl_loss = PL_LOSS_LADDERS.get(method)
    _is_share = method == "share"
    st = _new_tp_state(f"staged{tranches}")
    partials = []
    ti = 0          # 下一档下标（各档每轮至多触发一次）
    peak = -np.inf   # 回撤梯度用：历史最高（含当日）运行峰值
    unit_shares = AMOUNT / adj[0] if _is_share else None
    months = dates.to_numpy().astype("datetime64[M]")
    for i in range(len(dates)):
        a = adj[i]
        m = months[i]
        if a > peak:
            peak = a
        dd = a / peak - 1.0
        # —— 月度买入（档位分派与引擎 simulate_multi 逐位同构；与
        #    simulate_tp_variant 为锚定测试保护下的同构拷贝，改一处必改
        #    两处并跑 TestFixedTpAnchor/TestStagedTp 锚）——
        if m not in st["months"]:
            st["months"].add(m)
            sh = None
            if _is_share:
                cash = unit_shares * a * (1.0 if fee is None
                                          else 1.0 + fee.sub_rate)
                sh = unit_shares
                sub_fee = 0.0 if fee is None else cash - sh * a
            else:
                mult = None
                if pr_ladder and st["invested"] > 0:
                    pr_now = st["basis_units"] * a / st["invested"] - 1.0
                    mult = next((mv for th, mv in reversed(pr_ladder)
                                 if pr_now >= th), None)
                    if mult is None and pl_loss:
                        mult = next((mv for th, mv in reversed(pl_loss)
                                     if pr_now <= th), None)
                if mult is None:
                    mult = (next((mv for th, mv in reversed(ladder)
                                  if dd <= th), 1.0) if ladder else 1.0)
                if mult > 0:
                    cash = AMOUNT * mult
                    net_amount = (cash if fee is None
                                  else cash / (1.0 + fee.sub_rate))
                    sh = net_amount / a
                    sub_fee = cash - net_amount
            if sh is not None:
                if st["basis_units"] == 0.0:
                    st["round_start"] = dates[i]
                st["lots"].append((i, sh))
                st["basis_units"] += sh
                st["invested"] += cash
                st["round_sub_fee"] += sub_fee
                st["flows"].append((dates[i], -cash))
        # —— 分批止盈检查（日频、买入后同日口径；比例赎回不改 pr）——
        while st["basis_units"] > 0 and ti < len(tranches):
            th, f = tranches[ti]
            value = st["basis_units"] * a
            if value < st["invested"] * (1.0 + th):
                break
            f = min(float(f), 1.0)
            pr = value / st["invested"] - 1.0
            if f >= 1.0:   # 末档全仓清仓：与引擎固定止盈逐位同路径
                net = _net_redeem(st["lots"], dates, i, a, fee)
                redeem_fee = value - net
                st["realized"] += net - st["invested"]
                st["realized_invested"] += st["invested"]
                st["rounds"] += 1
                st["flows"].append((dates[i], net))
                gap = ((dates[i] - st["last_tp"]).days
                       if st["last_tp"] is not None
                       else (dates[i] - st["round_start"]).days)
                st["round_events"].append((
                    str(dates[i].date()),
                    ((dates[i] - st["round_start"]).days
                     if st["round_start"] is not None else None),
                    gap,
                    round(pr, 4),
                    round(a, 4),
                    round(st["invested"], 2),
                    round(st["round_sub_fee"], 2),
                    round(redeem_fee, 2),
                    round(net - st["invested"], 2),
                ))
                st["last_tp"] = dates[i]
                st["lots"] = []
                st["basis_units"] = 0.0
                st["invested"] = 0.0
                st["round_sub_fee"] = 0.0
                ti = 0
            else:          # 部分赎回：份额/成本/申费同比例缩水（pr 不变）
                sell_lots = [(bi, sh * f) for bi, sh in st["lots"]]
                net = _net_redeem(sell_lots, dates, i, a, fee)
                cost_f = st["invested"] * f
                st["realized"] += net - cost_f
                st["realized_invested"] += cost_f
                st["flows"].append((dates[i], net))
                partials.append((str(dates[i].date()), round(pr, 4),
                                 round(f, 4), round(a, 4)))
                keep = 1.0 - f
                st["lots"] = [(bi, sh * keep) for bi, sh in st["lots"]]
                st["basis_units"] *= keep
                st["invested"] -= cost_f
                st["round_sub_fee"] *= keep
                ti += 1
    return _finalize_tp_state(st, dates, adj, fee,
                              min_span_days=min_span_days) | \
        {"partials": partials}


def simulate_tp_variant(dates: pd.DatetimeIndex, adj: np.ndarray,
                        fee=None, *, method: str = DEFAULT_METHOD,
                        fixed_tp: float | None = None,
                        activation: float | None = None,
                        retrace: float | None = None,
                        min_span_days: int | None = None,
                        keep_extras: bool = False):
    """单状态机：任意 DCA_METHODS 定投 + 固定/移动止盈（引擎同构）。

    fixed_tp 给定走固定线（市值 ≥ 已投入×(1+tp) 即清仓，与引擎同一
    比较、逐字节同路径）；否则走移动止盈（activation/retrace，必须
    成对给出）。缺省返回 _finalize_tp_state 同构结果；keep_extras=True
    额外返回 trail_exits 列表（(日期, 触发时 pr, 当轮峰值 pr)）。
    """
    if method not in DCA_METHODS:
        raise ValueError(f"unknown dca method: {method!r}")
    if fixed_tp is not None:
        if activation is not None or retrace is not None:
            raise ValueError("fixed_tp 与 activation/retrace 必须二选一")
    elif activation is None or retrace is None:
        raise ValueError("移动止盈需成对给出 activation 与 retrace")
    ladder = DD_LADDERS.get(method)   # 回撤梯度档位表（无此键为 None）
    pr_ladder = PROFIT_LADDERS.get(method)   # 浮盈档位表
    pl_loss = PL_LOSS_LADDERS.get(method)   # 盈亏阶梯浮亏半边
    st = _new_tp_state(fixed_tp if fixed_tp is not None
                       else f"trail({activation},{retrace})")
    trail_exits = []   # (日期, 触发时 pr, 当轮峰值 pr)——仅移动止盈记录
    peak_pr = -np.inf
    peak = -np.inf          # 回撤梯度用：历史最高（含当日）运行峰值
    months = dates.to_numpy().astype("datetime64[M]")
    for i in range(len(dates)):
        a = adj[i]
        m = months[i]
        if a > peak:
            peak = a
        dd = a / peak - 1.0
        # —— 月度买入（档位分派与引擎 simulate_multi 逐位同构）——
        if m not in st["months"]:
            st["months"].add(m)
            sh = None
            if method == "share":
                cash = (AMOUNT / adj[0]) * a * (1.0 if fee is None
                                                else 1.0 + fee.sub_rate)
                sh = AMOUNT / adj[0]
                sub_fee = 0.0 if fee is None else cash - sh * a
            else:
                # 浮盈档优先（profit_dd_ladder / pl_ladder 系），落空看
                # 盈亏浮亏半边，再落空看回撤梯度，余者 1×（invested=0
                # 新轮首买浮盈无定义直接 1×——与引擎同序）
                mult = None
                if pr_ladder and st["invested"] > 0:
                    pr_now = st["basis_units"] * a / st["invested"] - 1.0
                    mult = next((mv for th, mv in reversed(pr_ladder)
                                 if pr_now >= th), None)
                    if mult is None and pl_loss:
                        mult = next((mv for th, mv in reversed(pl_loss)
                                     if pr_now <= th), None)
                if mult is None:
                    mult = (next((mv for th, mv in reversed(ladder)
                                  if dd <= th), 1.0) if ladder else 1.0)
                if mult > 0:
                    cash = AMOUNT * mult
                    net_amount = (cash if fee is None
                                  else cash / (1.0 + fee.sub_rate))
                    sh = net_amount / a
                    sub_fee = cash - net_amount
            if sh is not None:
                if st["basis_units"] == 0.0:
                    st["round_start"] = dates[i]
                st["lots"].append((i, sh))
                st["basis_units"] += sh
                st["invested"] += cash
                st["round_sub_fee"] += sub_fee
                st["flows"].append((dates[i], -cash))
        # —— 止盈检查（日频、买入后同日口径，与引擎一致）——
        if st["basis_units"] > 0:
            value = st["basis_units"] * a
            if fixed_tp is not None:
                # 固定线用引擎原比较（市值 ≥ 投入×(1+tp)），避免除法
                # 浮点差异造成触发日漂移
                hit = value >= st["invested"] * (1.0 + fixed_tp)
            else:
                pr = value / st["invested"] - 1.0
                if pr > peak_pr:
                    peak_pr = pr
                hit = (peak_pr >= activation
                       and pr <= peak_pr - retrace)
            if hit:
                net = _net_redeem(st["lots"], dates, i, a, fee)
                redeem_fee = value - net
                st["realized"] += net - st["invested"]
                st["realized_invested"] += st["invested"]
                st["rounds"] += 1
                st["flows"].append((dates[i], net))
                gap = ((dates[i] - st["last_tp"]).days
                       if st["last_tp"] is not None
                       else (dates[i] - st["round_start"]).days)
                st["round_events"].append((
                    str(dates[i].date()),
                    ((dates[i] - st["round_start"]).days
                     if st["round_start"] is not None else None),
                    gap,
                    round(value / st["invested"] - 1.0, 4),
                    round(a, 4),
                    round(st["invested"], 2),
                    round(st["round_sub_fee"], 2),
                    round(redeem_fee, 2),
                    round(net - st["invested"], 2),
                ))
                if fixed_tp is None:
                    trail_exits.append((str(dates[i].date()),
                                        round(pr, 4), round(peak_pr, 4)))
                st["last_tp"] = dates[i]
                st["lots"] = []
                st["basis_units"] = 0.0
                st["invested"] = 0.0
                st["round_sub_fee"] = 0.0
                peak_pr = -np.inf
    res = _finalize_tp_state(st, dates, adj, fee,
                             min_span_days=min_span_days)
    return (res, trail_exits) if keep_extras else res


def _strategy_defs() -> list[dict]:
    """18 策略定义（固定 30% + 移动 12 组合 + 分批 4 变体 + 不止盈），
    键序即展示序。"""
    defs = [{"key": "fixed30", "label": "固定 30% 止盈", "kind": "fixed"}]
    for a in GRID_ACT:
        for r in GRID_RET:
            if r < a:
                defs.append({
                    "key": f"trail_{int(a * 100)}_{int(r * 100)}",
                    "label": f"移动(激活{a:.0%}/回撤{r * 100:.0f}pp)",
                    "kind": "trailing", "activation": a, "retrace": r})
    for key, label, tranches in STAGED_DEFS:
        defs.append({"key": key, "label": label, "kind": "staged",
                     "tranches": tranches})
    defs.append({"key": "none", "label": "不止盈(拿到最后)", "kind": "none"})
    return defs


def _run_strategy(prep, fee_map: dict, d: dict, method: str,
                  min_span_days: int | None) -> dict:
    """单策略单窗口：三费率口径各跑一遍，行内统计按 COMPARE_FEE 口径。"""
    dates, adj = prep
    kw = ({"activation": d["activation"], "retrace": d["retrace"]}
          if d["kind"] == "trailing"
          else {"tranches": d["tranches"]} if d["kind"] == "staged"
          else {"fixed_tp": 0.30 if d["kind"] == "fixed" else 1e9})
    row = {}
    for fn in ("gross", "disc", "nom"):
        res = (simulate_staged(dates, adj, fee_map[fn], method=method,
                               min_span_days=min_span_days, **kw)
               if d["kind"] == "staged"
               else simulate_tp_variant(dates, adj, fee_map[fn], method=method,
                                        min_span_days=min_span_days, **kw))
        row[f"xirr_{fn}"] = res["xirr"]
        if fn == COMPARE_FEE:
            ev = res["round_events"]
            # 净值趋势图止盈点（五十三轮）：disc 口径 round_events 的
            # 精简投影——前端画散点标记与 tooltip（nav 与复权净值同链
            # 同刻度）；五十五轮起带 kind（staged 另含 partial 部分止盈）
            exits = [{"date": e[0], "hold_days": e[1], "pr": e[3],
                      "nav": e[4], "invested": e[5], "net": e[8],
                      "kind": "clear"} for e in ev]
            if d["kind"] == "staged":
                exits += [{"date": p[0], "pr": p[1], "fraction": p[2],
                           "nav": p[3], "kind": "partial"}
                          for p in res.get("partials", ())]
                exits.sort(key=lambda x: x["date"])
            row.update({
                "rounds": res["rounds"],
                "avg_hold_days": (round(sum(e[1] for e in ev) / len(ev), 1)
                                  if ev else None),
                "invested": res["invested"],
                "realized": res["realized"],
                "profit_rate": res["profit_rate"],
                "last_tp": res["last_tp"],
                "exits": exits,
            })
    return row


def _best_keys(defs: list[dict], rows: dict) -> list[str]:
    """best = 展示费率 XIRR 最大（BEST_TOL 容差并列），按展示序输出。"""
    xs = {d["key"]: rows[d["key"]]["xirr_disc"] for d in defs}
    valid = {k: v for k, v in xs.items() if v is not None}
    if not valid:
        return []
    top = max(valid.values())
    return [d["key"] for d in defs
            if xs[d["key"]] is not None
            and xs[d["key"]] >= top - BEST_TOL]


def compute_tp_compare(nav: pd.DataFrame, basic_row, *,
                       method: str = DEFAULT_METHOD) -> dict:
    """纯计算编排：单基金双窗口 × 14 策略 × 三费率（离线可跑）。

    nav 需含 code/nav_date/pct_chg 列；basic_row 取 name/fund_type
    （dict 或 Series 均可）。窗口不足（<2 个净值日）→ status=down。
    method 不在 DCA_METHODS 时回落 DEFAULT_METHOD（非法参数不炸页面）。
    """
    if method not in DCA_METHODS:
        method = DEFAULT_METHOD
    if len(nav) < 2:
        return {"status": "down", "detail": "净值数据不足"}
    end_ts = pd.Timestamp(nav["nav_date"].max())
    full_p = prep_window(nav, None)
    w10_p = prep_window(nav, end_ts - WINDOW_10Y)
    if full_p is None or w10_p is None:
        return {"status": "down", "detail": "净值数据不足"}
    name = basic_row.get("name", "")
    fund_type = basic_row.get("fund_type", "")
    fee_map = fee_schedules_for(name, fund_type)
    defs = _strategy_defs()
    windows = {}
    for wkey, wlabel, prep in (("w10", "近10年", w10_p),
                               ("full", "全史", full_p)):
        rows = {d["key"]: _run_strategy(prep, fee_map, d, method,
                                        MIN_SPAN_DAYS)
                for d in defs}
        windows[wkey] = {
            "label": wlabel,
            "start": str(prep[0][0].date()),
            "end": str(prep[0][-1].date()),
            "rows": rows,
            "best": _best_keys(defs, rows),
        }
    return {"status": "up", "code": str(nav["code"].iloc[0]),
            "name": name, "fund_type": fund_type, "method": method,
            "fee": COMPARE_FEE, "window_end": str(end_ts.date()),
            "strategies": defs, "windows": windows}


def fetch_tp_compare(dsn: str, code: str, method: str | None = None) -> dict:
    """DB 编排：拉基金 basic/nav → compute_tp_compare（降级契约同族）。"""
    t0 = time.monotonic()

    def run():
        with psycopg.connect(dsn, connect_timeout=3) as conn:
            basic = _load_basic(conn, [code])
            if code not in basic.index:
                return {"status": "down",
                        "detail": f"未找到基金 {code or '（空）'}"}
            nav = _load_nav(conn, [code])
        out = compute_tp_compare(nav, basic.loc[code], method=method)
        if out.get("status") == "up":
            out["elapsed_ms"] = round((time.monotonic() - t0) * 1000)
        return out

    return _safe(run, {"status": "down", "detail": "pg unreachable"})
