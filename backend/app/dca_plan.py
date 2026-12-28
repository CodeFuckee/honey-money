"""个人定投计划指导页（/api/funds/dca/plan，2026-12-02 三十五轮）。

按「计划起始日 not_before + 每月 buy_day 号扣款」用引擎状态机原规则重放
（回撤加码/盈亏阶梯等全部 DCA_METHODS 同一套分派逻辑，单一事实源）：

- **窗口用基金全史**：回撤加码档的「历史最高（含当日）」峰值必须含计划
  起始之前——用户语义是「距这只基金的历史高点回撤多少」，不是「距计划
  开始后高点」；买入门控 not_before=计划起始日保证起始日之前不买入；
- 费率口径 disc（A 类申购一折，三方平台实际成交口径）；可按基金配置
  实际申购费率（fund_dca_plan_prefs.sub_rate，六十轮：000311 名义 1.20%
  × 一折 = 0.12%，类型近似 1.5% 会多扣约 2 元）；
- 复权链走净值口径（六十轮 build_growth nav_based）：持有市值 = 申购净额
  ÷ 成交日单位净值 × 最新单位净值，与天天基金「确认份额 × 最新净值」
  同式——缺行区间不再只计末一日涨跌，日增长率两位小数舍入不再累积；
- 本月未到扣款日/最新净值日早于 buy_day → pending_buy 预告：按最新净值
  的回撤/当前轮浮盈预估倍数与金额，**以扣款日实际回撤/浮盈为准**
  （七十三轮：预估器扩为引擎分派完整镜像——回撤梯度/盈亏梯度/等额等
  份额恒 1×、mult=0 停投）；
- 本月已消耗 → next_buy 下期预告（七十三轮）：已完成态行动串
  「下期预估金额」的数据源，口径与 pending_buy 完全一致；
- 「当前轮进行中」状态（本轮已投/市值/浮盈/距止盈线）由 flows/buy_events
  派生——引擎 cur_* 已是已落袋口径（三十二轮），计划页展示的是进行中轮次；
  市值取引擎 cur_market_value（**扣赎回费前**，与止盈触发线、天天基金
  持有收益同口径；赎回费只在真实赎回时才发生）；
- 手动买入记录的日期 = **申购日（下单日，按该日净值成交）**，不是份额
  确认日（T+1）——15:00 前下单按当日净值、15:00 后按下一交易日净值。

降级契约同族：PG 不可达/基金无数据 → 200 status=down（不抛）。
"""

import datetime as dt
import math
import re
import time

import pandas as pd
import psycopg
from fastapi import HTTPException

from . import config, dca_store, settings_store, tp_compare
from .dca_api import _parse_method, _parse_tp, _safe
from .dca_backtest import (DD_LADDERS, DCA_METHODS, PROFIT_LADDERS,
                           PL_LOSS_LADDERS, TAKE_PROFIT,
                           TP_THRESHOLDS,
                           FeeSchedule,
                           _load_basic, _load_nav, _load_scale,
                           fee_schedules_for, prep_window, run_backtest_tp,
                           simulate)

_PLAN_FEE = "disc"   # A 类申购一折：个人定投的实际成交口径
_DEFAULT_PLAN_CODE = "000311"
_DEFAULT_PLAN_METHOD = "dd_ladder"
_DEFAULT_PLAN_BASE = 1000.0
_DEFAULT_PLAN_DAY = 10
_DEFAULT_PLAN_START = "2026-12-02"
_ACTIVE_CODE_KEY = settings_store.KEY_DCA_PLAN_ACTIVE_CODE

# 手动删除的买入期次（2026-12-02 三十七轮）：「这一期没买」的事实标记，
# 与方式/止盈线无关（没买就是没买）；计划重放时跳过该期并消耗当月。
_DELETED_DDL = """
CREATE TABLE IF NOT EXISTS fund_dca_plan_deleted_buys (
  code       VARCHAR(10) NOT NULL,
  buy_date   DATE NOT NULL,
  deleted_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (code, buy_date)
);
"""


# 手动添加的买入记录（2026-12-03 三十九轮）：「这一天实际买了这么多钱」
# 的事实记录，与方式/止盈线无关，同月/同日允许多笔；计划重放一律纳入
# （不限 start），并替代当月自动推演扣款；晚于最新净值日标「待净值」。
_MANUAL_DDL = """
CREATE TABLE IF NOT EXISTS fund_dca_plan_manual_buys (
  id         BIGSERIAL PRIMARY KEY,
  code       VARCHAR(10) NOT NULL,
  buy_date   DATE NOT NULL,
  amount     DOUBLE PRECISION NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_fund_dca_plan_manual_buys_code_date
  ON fund_dca_plan_manual_buys (code, buy_date, id);
"""


def _ensure_deleted_table(conn):
    """幂等建表（首次使用时调用）。"""
    with conn.cursor() as cur:
        cur.execute(_DELETED_DDL)


def _ensure_manual_table(conn):
    """幂等建手动买入表（首次使用时调用）。"""
    with conn.cursor() as cur:
        cur.execute(_MANUAL_DDL)


def _ensure_prefs_table(conn):
    """幂等建计划偏好表并补列（首次使用时调用）。"""
    with conn.cursor() as cur:
        cur.execute(_PREFS_DDL)


def _load_prefs(conn, code: str) -> dict | None:
    """读取该基金已保存的计划偏好（无记录 None；兼容单列旧桩）。"""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT tp, method, base, buy_day, start_date, target, sub_rate "
            "FROM fund_dca_plan_prefs WHERE code = %s",
            (code,))
        row = cur.fetchone()
    if not row:
        return None
    tp_v = float(row[0]) if row[0] is not None else None
    method_v = (str(row[1]).strip().lower()
                if len(row) > 1 and row[1] else None)
    base_v = float(row[2]) if len(row) > 2 and row[2] is not None else None
    day_v = int(row[3]) if len(row) > 3 and row[3] is not None else None
    start_raw = row[4] if len(row) > 4 else None
    start_v = (start_raw.isoformat() if hasattr(start_raw, "isoformat")
               else (str(start_raw)[:10] if start_raw else None))
    target_v = float(row[5]) if len(row) > 5 and row[5] is not None else None
    sub_v = (float(row[6])
             if len(row) > 6 and row[6] is not None else None)
    return {"tp": tp_v, "method": method_v, "base": base_v,
            "buy_day": day_v, "start": start_v, "target": target_v,
            "sub_rate": sub_v}


def _load_active_code(conn) -> str:
    """读取当前默认定投基金代码（app_settings 缺省回落 000311）。"""
    settings_store.ensure_settings_schema(conn)
    raw = settings_store.get_setting(conn, _ACTIVE_CODE_KEY)
    code = str(raw or "").strip()
    return code if re.fullmatch(r"\d{6}", code) else _DEFAULT_PLAN_CODE


def _load_deleted(conn, code: str) -> list[str]:
    """该基金全部已删除的买入日期（ISO 串升序）。"""
    with conn.cursor() as cur:
        cur.execute("SELECT buy_date FROM fund_dca_plan_deleted_buys "
                    "WHERE code = %s ORDER BY buy_date", (code,))
        return [r[0].isoformat() for r in cur.fetchall()]


def _load_manual(conn, code: str) -> list[dict]:
    """该基金全部手动买入记录（日期升序、同日按 id 升序）。"""
    with conn.cursor() as cur:
        cur.execute("SELECT id, buy_date, amount "
                    "FROM fund_dca_plan_manual_buys "
                    "WHERE code = %s ORDER BY buy_date, id", (code,))
        return [{"id": int(r[0]),
                 "date": (r[1].isoformat() if hasattr(r[1], "isoformat")
                          else str(r[1])[:10]),
                 "amount": round(float(r[2]), 2)}
                for r in cur.fetchall()]


# 计划偏好表（2026-12-03 四十~四十一轮）：按基金 code 保存止盈线与
# 定投方式/基础金额/扣款日/起始日（幂等补列，兼容四十轮仅含 tp 的存量表）；
# 当前默认激活基金代码存于 app_settings['dca_plan_active_code']。
_PREFS_DDL = """
CREATE TABLE IF NOT EXISTS fund_dca_plan_prefs (
  code       VARCHAR(10) PRIMARY KEY,
  tp         DOUBLE PRECISION,
  method     VARCHAR(24),
  base       DOUBLE PRECISION,
  buy_day    INTEGER,
  start_date DATE,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE fund_dca_plan_prefs ALTER COLUMN tp DROP NOT NULL;
ALTER TABLE fund_dca_plan_prefs ADD COLUMN IF NOT EXISTS method VARCHAR(24);
ALTER TABLE fund_dca_plan_prefs ADD COLUMN IF NOT EXISTS base DOUBLE PRECISION;
ALTER TABLE fund_dca_plan_prefs ADD COLUMN IF NOT EXISTS buy_day INTEGER;
ALTER TABLE fund_dca_plan_prefs ADD COLUMN IF NOT EXISTS start_date DATE;
-- 五十七轮：期望月投钉住值（用户显式固定，显示优先于 基础×倍数 派生——
-- 倍数会随止盈轮次完成/回测参考刷新而漂移，钉住后期望月投不再变化）
ALTER TABLE fund_dca_plan_prefs ADD COLUMN IF NOT EXISTS target DOUBLE PRECISION;
-- 六十轮：实际申购费率（小数；NULL=未配置，沿用类型近似——A 类名义费率一折）
ALTER TABLE fund_dca_plan_prefs ADD COLUMN IF NOT EXISTS sub_rate DOUBLE PRECISION;
"""

# 历史模拟参考行（三十七轮补「止盈轮均月投入」）：轮次表该基金同方法同
# 止盈线的 disc 口径轮次，每轮 月均投入 = invested × 30.44 ÷ round_days，
# 取轮间平均（NULLIF 防 0 天轮除零；无轮次 → NULL 前端显 —）。
# 纵深防御（四十轮）：可选参考卡绝不拖死主计划——锁表时 1.5s 内放弃
# （statement_timeout 3s 兜底极慢查询），失败仅参考卡不显示。
_REFERENCE_SQL = """
SELECT f.full_months, f.full_rounds, f.full_invested,
       f.full_profit_rate_disc, f.full_xirr_disc, f.full_realized_disc,
       f.gap_avg_days_disc,
       (SELECT round(avg(r.invested * 30.44 / NULLIF(r.round_days, 0))
                     ::numeric, 0)
          FROM fund_dca_tp_rounds r
         WHERE r.code = f.code AND r.method = f.method
           AND r.tp = f.tp AND r.fee = 'disc') AS avg_round_monthly_disc
  FROM fund_dca_tp_result f
 WHERE f.code = %s AND f.method = %s AND f.tp = %s
"""


def _finite_nav(val) -> float | None:
    """净值标量清洗：NaN/Inf/None → None，否则保留 4 位小数。"""
    if val is None:
        return None
    try:
        v = float(val)
    except (TypeError, ValueError):
        return None
    return round(v, 4) if math.isfinite(v) else None


def _mult_of(method: str, dd: float | None, pr: float | None = None,
             has_position: bool = False):
    """倍数预估（七十三轮扩为引擎分派的完整镜像）：口径与 simulate 买入
    分派逐位一致——①浮盈档优先（PROFIT_LADDERS，pr ≥ 阈值取最高档，
    仅持仓时有效）；②未触发落浮亏半边（PL_LOSS_LADDERS，pr ≤ 阈值取
    最深档）或回撤档（DD_LADDERS，dd ≤ 阈值取最深档）；③余者/等额/
    等份额 1×（与引擎 invested=0 无浮盈定义同口径）。mult=0 表示按规则
    当期停投（pl_ladder 系浮盈档），amount 侧置 None 由前端显「停投」。"""
    pr_ladder = PROFIT_LADDERS.get(method)
    pl_loss = PL_LOSS_LADDERS.get(method)
    ladder = DD_LADDERS.get(method)
    mult = None
    if pr_ladder and has_position and pr is not None:
        mult = next((mv for th, mv in reversed(pr_ladder) if pr >= th), None)
        if mult is None and pl_loss:
            mult = next((mv for th, mv in reversed(pl_loss) if pr <= th), None)
    if mult is None:
        mult = (next((mv for th, mv in reversed(ladder) if dd <= th), 1.0)
                if ladder else 1.0)
    return mult


def build_plan(nav: pd.DataFrame, name: str, fund_type: str, *,
               method: str, tp: float, base: float, buy_day: int,
               start: str, skip_buy_dates=None,
               manual_buys=None, sub_rate: float | None = None) -> dict:
    """从净值帧构建定投计划状态（端点与单测共用的纯计算层）。

    nav 需含 code/nav_date/unit_nav/accum_nav/pct_chg（_load_nav 输出）；
    start 为计划起始日（ISO 串）；skip_buy_dates 为手动删除的买入日期
    （ISO 串集合，2026-12-02 三十七轮——该期不买入且消耗当月）；
    manual_buys 为手动添加的买入记录列表 [{"id", "date", "amount"}]
    （2026-12-03 三十九轮——一律纳入重放、替代当月自动扣款；晚于最新
    净值日的记录标 pending=True 暂不折份额、待净值入库后自动生效）；
    sub_rate 为用户配置的实际申购费率（小数，2026-12-23 六十轮——None
    沿用类型近似：A 类名义费率一折；0 是合法的显式配置）。

    复权链走净值口径（六十轮 prep_window nav_based）：持有市值 =
    申购净额 ÷ 成交日单位净值 × 最新单位净值，与天天基金「确认份额 ×
    最新净值」同式（回测页仍用日增长率连乘，不动）。
    返回见 fetch_dca_plan docstring。
    """
    dates, adj = prep_window(nav, None, nav_based=True)
    fee = fee_schedules_for(name, fund_type)[_PLAN_FEE]
    sub_rate_custom = sub_rate is not None
    if sub_rate_custom:
        fee = FeeSchedule(sub_rate=float(sub_rate),
                          redeem_tiers=fee.redeem_tiers)
    start_ts = pd.Timestamp(start)
    skip_set = ({pd.Timestamp(d).date() for d in skip_buy_dates}
                if skip_buy_dates else None)
    manual_norm = [
        {"id": mb.get("id"),
         "date": str(pd.Timestamp(mb["date"]).date()),
         "amount": round(float(mb["amount"]), 2)}
        for mb in (manual_buys or [])
    ]
    res = simulate(dates, adj, fee, take_profit=tp, method=method,
                   amount=base, buy_day=buy_day,
                   not_before=start_ts, record_buys=True,
                   skip_buy_dates=skip_set,
                   manual_buys=manual_norm or None)

    confirmed_buys = []
    for ev in res["buy_events"]:
        if len(ev) >= 7:
            d, n, m, a, s, mid, inp = ev[:7]
            confirmed_buys.append({
                "date": d, "nav": n, "mult": m, "amount": a, "shares": s,
                "manual": True, "id": mid, "pending": False,
                "input_date": inp,
            })
        else:
            d, n, m, a, s = ev
            confirmed_buys.append({
                "date": d, "nav": n, "mult": m, "amount": a, "shares": s,
                "manual": False, "id": None, "pending": False,
                "input_date": None,
            })
    end_date = dates[-1]
    end_d = end_date.date()
    pending_manuals = [
        {"date": mb["date"], "nav": None,
         "mult": round(mb["amount"] / base, 2),
         "amount": mb["amount"], "shares": None,
         "manual": True, "id": mb["id"], "pending": True,
         "input_date": mb["date"]}
        for mb in manual_norm
        if pd.Timestamp(mb["date"]).date() > end_d
    ]
    buys = sorted(confirmed_buys + pending_manuals,
                  key=lambda b: (b["date"], 1 if b["manual"] else 0,
                                 b["id"] or 0))
    tps = [{"date": ev[0], "round_days": ev[1], "gap_days": ev[2],
            "profit": ev[3], "nav": ev[4], "invested": ev[5],
            "sub_fee": ev[6], "redeem_fee": ev[7], "net_profit": ev[8]}
           for ev in res["round_events"]]

    # —— 当前轮进行中状态（flows 派生：上次止盈之后的已确认买入 + 期末市值）——
    # 市值取引擎 cur_market_value（扣赎回费前）——flows 末笔正现金流是扣赎回费
    # 后的清算净额，不能当「当前市值」（2026-12-23 用户实测：浮盈被低估一档
    # 赎回费，与天天基金持有收益对不上）
    last_tp_ts = pd.Timestamp(res["last_tp"]) if res["last_tp"] else None
    market_value = res["cur_market_value"]
    cur_invested = cur_value = cur_pr = None
    if last_tp_ts is not None:
        after = [(d, a) for d, a in res["flows"] if d > last_tp_ts]
        cur_invested = round(-sum(a for _, a in after if a < 0), 2)
        cur_value = (round(market_value, 2)
                     if market_value is not None else 0.0)
        if cur_invested > 0 and cur_value:
            cur_pr = round(cur_value / cur_invested - 1.0, 6)
    elif res["rounds"] == 0 and confirmed_buys:
        # 从未止盈：整段就是一个进行中轮次——期末持仓市值即当前市值
        negs = [-a for _, a in res["flows"] if a < 0]
        cur_invested = round(sum(negs), 2)
        cur_value = (round(market_value, 2)
                     if market_value is not None else 0.0)
        cur_pr = (round(cur_value / cur_invested - 1.0, 6)
                  if cur_invested > 0 and cur_value else None)

    # —— 本月扣款预告（活动月尚未买入、未被删除、且无手动记录时）——
    deleted_months = {pd.Timestamp(d).strftime("%Y-%m")
                      for d in (skip_buy_dates or [])}
    manual_months = {mb["date"][:7] for mb in manual_norm}
    bought_months = {b["date"][:7] for b in buys}
    consumed_months = deleted_months | manual_months | bought_months
    cur_month = end_date.strftime("%Y-%m")
    ref_month = max(cur_month, start[:7])
    pending = None
    if ref_month not in consumed_months:
        dd = float(adj[-1] / max(adj) - 1.0)   # 历史最高含当日（引擎同口径）
        has_pos = cur_invested is not None and cur_invested > 0
        mult = _mult_of(method, dd, cur_pr, has_pos)
        pending = {"month": cur_month,
                   "nav_date": str(end_date.date()),
                   "nav": round(float(adj[-1]), 4),
                   "drawdown": round(dd, 4),
                   "round_pr": (round(cur_pr, 6)
                                if (has_pos and cur_pr is not None
                                    and (PROFIT_LADDERS.get(method)
                                         or PL_LOSS_LADDERS.get(method)))
                                else None),
                   "mult": mult,
                   "amount": (round(base * mult, 2) if mult not in (None, 0)
                              else None)}

    # —— 下一个扣款日：活动月已扣款/已删/有手动记录 → 下月 buy_day 号；
    # 尚无任何买入且起始月未被消耗 → 计划首期（起始日）；
    # 起始月已被消耗 → 下月 buy_day 号（跳过已消耗的首期）——
    if not buys:
        if start[:7] in consumed_months:
            sy, sm = int(start[:4]), int(start[5:7])
            next_buy_date = (f"{sy + (sm == 12):04d}-{(sm % 12) + 1:02d}"
                             f"-{buy_day:02d}")
        else:
            next_buy_date = start
    else:
        y, mth = int(ref_month[:4]), int(ref_month[5:7])
        if (ref_month not in consumed_months
                and (ref_month > cur_month or end_date.day < buy_day)):
            if (ref_month == start[:7]
                    and not any(b["date"] >= start for b in buys)):
                next_buy_date = start
            else:
                next_buy_date = f"{y:04d}-{mth:02d}-{buy_day:02d}"
        else:
            next_y, next_m = y + (mth == 12), (mth % 12) + 1
            next_buy_date = f"{next_y:04d}-{next_m:02d}-{buy_day:02d}"

    # —— 下期扣款预估（2026-12-28 七十三轮：本月已消耗/无 pending 时给
    #     「下期该买多少」的参考。口径与 pending 一致：_mult_of 完整镜像
    #     引擎分派——回撤档 / 浮盈亏档（持仓口径，七十三轮扩展，等额等份额
    #     恒 1×）；mult=0 停投置 amount=None，前端显「停投」；预估均以
    #     扣款日实际回撤/浮盈为准）——
    next_buy = None
    if pending is None:
        dd = float(adj[-1] / max(adj) - 1.0)
        has_pos = cur_invested is not None and cur_invested > 0
        mult = _mult_of(method, dd, cur_pr, has_pos)
        next_buy = {"date": next_buy_date,
                    "nav_date": str(end_date.date()),
                    "nav": round(float(adj[-1]), 4),
                    "drawdown": round(dd, 4),
                    "round_pr": (round(cur_pr, 6)
                                 if (has_pos and cur_pr is not None
                                     and (PROFIT_LADDERS.get(method)
                                          or PL_LOSS_LADDERS.get(method)))
                                 else None),
                    "mult": mult,
                    "amount": (round(base * mult, 2) if mult not in (None, 0)
                               else None)}

    # —— 净值与回测/回撤锚点（四十二轮）：最新单位/累计/复权净值、复权因子、
    # 全史最高复权净值（回撤计算锚点）与峰值日期、以及全史首日基准 ——
    peak_idx = int(adj.argmax())
    latest_unit = _finite_nav(nav["unit_nav"].iloc[-1])
    latest_accum = _finite_nav(nav["accum_nav"].iloc[-1])
    latest_adj = round(float(adj[-1]), 4)
    adj_factor = (round(float(adj[-1]) / float(nav["unit_nav"].iloc[-1]), 4)
                  if latest_unit is not None and latest_unit > 0 else None)
    peak_adj = round(float(adj[peak_idx]), 4)
    peak_unit = _finite_nav(nav["unit_nav"].iloc[peak_idx])
    base_unit = _finite_nav(nav["unit_nav"].iloc[0])
    nav_info = {
        "date": str(end_date.date()),
        "unit_nav": latest_unit,
        "accum_nav": latest_accum,
        "adj_nav": latest_adj,
        "adj_factor": adj_factor,
        "peak_adj_nav": peak_adj,
        "peak_unit_nav": peak_unit,
        "peak_date": str(dates[peak_idx].date()),
        "drawdown": round(float(adj[-1] / adj[peak_idx] - 1.0), 4),
        "base_date": str(dates[0].date()),
        "base_adj_nav": round(float(adj[0]), 4),
        "base_unit_nav": base_unit,
    }

    return {
        "fund": {"code": nav["code"].iloc[0], "name": name,
                 "fund_type": fund_type},
        "window": {"start": str(dates[0].date()),
                   "end": str(end_date.date())},
        "nav_info": nav_info,
        "plan": {"method": method, "tp": tp, "base": base,
                 "buy_day": buy_day, "start": start, "fee": _PLAN_FEE,
                 # 生效申购费率（小数）与是否用户自定义（六十轮）
                 "sub_rate": fee.sub_rate,
                 "sub_rate_custom": sub_rate_custom},
        "state": {"rounds": res["rounds"],
                  "round_start": (str(pd.Timestamp(res["round_start"]).date())
                                  if res.get("round_start") is not None
                                  else None),
                  "invested": cur_invested, "value": cur_value,
                  "profit_rate": cur_pr,
                  "tp_gap": (round(tp - cur_pr, 6)
                             if cur_pr is not None else None),
                  "last_tp": res["last_tp"],
                  "realized": res["realized"],
                  "months_bought": len(buys)},
        "pending_buy": pending,
        "next_buy": next_buy,
        "next_buy_date": next_buy_date,
        "buys": buys,
        "tps": tps,
        "deleted_buys": sorted(skip_buy_dates) if skip_buy_dates else [],
        "manual_buys": manual_norm,
    }


def fetch_dca_plan(dsn: str, code: str | None = None, *,
                   method: str | None = None,
                   tp: float | None = None,
                   base: float | None = None,
                   buy_day: int | None = None,
                   start: str | None = None) -> dict:
    """单基金定投计划状态（个人指导页数据源）。

    参数均可省略（None/空串）：code 缺省读 app_settings['dca_plan_active_code']
    （无记录回落 000311）；其余每项按「显式传参 > fund_dca_plan_prefs
    落库值 > 默认值」解析。费率口径 disc（A 类一折）。

    响应（status=up）：fund/window/plan/state/pending_buy/next_buy/
    next_buy_date/buys/tps/deleted_buys/manual_buys/saved_tp/saved_prefs/
    active_code + reference（该基金同方法同止盈线的全史回测快照行，缺行或
    锁超时 null）。next_buy 仅在本月已消耗（pending_buy=None）时非空——
    已完成态行动串「下期预估金额」的数据源，口径与 pending_buy 一致。
    降级契约同族：PG 不可达/无基金数据 → 200 status=down。
    """
    explicit_code = str(code).strip() if code is not None and str(code).strip() else None
    explicit_method = (_parse_method(method)
                       if method is not None and str(method).strip() else None)
    explicit_tp = _parse_tp(tp) if tp is not None else None
    explicit_base = None
    if base is not None and str(base).strip() != "":
        try:
            explicit_base = min(max(float(base), 100.0), 1_000_000.0)
        except (TypeError, ValueError):
            explicit_base = _DEFAULT_PLAN_BASE
    explicit_day = None
    if buy_day is not None and str(buy_day).strip() != "":
        try:
            explicit_day = min(max(int(buy_day), 1), 28)
        except (TypeError, ValueError):
            explicit_day = _DEFAULT_PLAN_DAY
    explicit_start = None
    if start is not None and str(start).strip() != "":
        try:
            explicit_start = str(dt.date.fromisoformat(str(start).strip()))
        except (TypeError, ValueError):
            explicit_start = None

    today_cst = str(dt.datetime.now(dt.timezone(
        dt.timedelta(hours=8))).date())

    def run():
        with psycopg.connect(dsn, connect_timeout=3) as conn:
            _ensure_deleted_table(conn)
            _ensure_manual_table(conn)
            _ensure_prefs_table(conn)
            active_code = _load_active_code(conn)
            code_val = explicit_code if explicit_code is not None else active_code
            deleted = _load_deleted(conn, code_val)
            manual = _load_manual(conn, code_val)
            prefs = _load_prefs(conn, code_val)
            basic = _load_basic(conn, [code_val])
            if code_val not in basic.index:
                return {"status": "down",
                        "detail": f"未找到基金 {code_val or '（空）'}"}
            nav = _load_nav(conn, [code_val])
        if len(nav) < 2:
            return {"status": "down",
                    "detail": f"基金 {code_val} 净值数据不足"}
        saved_tp = (_parse_tp(prefs["tp"])
                    if prefs and prefs.get("tp") is not None else None)
        eff_method = (explicit_method if explicit_method is not None
                      else (prefs["method"]
                            if prefs and prefs.get("method") in DCA_METHODS
                            else _DEFAULT_PLAN_METHOD))
        eff_tp = (explicit_tp if explicit_tp is not None
                  else (saved_tp if saved_tp is not None else TAKE_PROFIT))
        eff_base = (explicit_base if explicit_base is not None
                    else (min(max(float(prefs["base"]), 100.0), 1_000_000.0)
                          if prefs and prefs.get("base") is not None
                          else _DEFAULT_PLAN_BASE))
        eff_day = (explicit_day if explicit_day is not None
                   else (min(max(int(prefs["buy_day"]), 1), 28)
                         if prefs and prefs.get("buy_day") is not None
                         else _DEFAULT_PLAN_DAY))
        eff_start = (explicit_start if explicit_start is not None
                     else (prefs["start"]
                           if prefs and prefs.get("start")
                           else (_DEFAULT_PLAN_START
                                 if code_val == _DEFAULT_PLAN_CODE
                                 else today_cst)))
        row = basic.loc[code_val]
        out = build_plan(nav, row["name"], row["fund_type"],
                         method=eff_method, tp=eff_tp, base=eff_base,
                         buy_day=eff_day, start=eff_start,
                         skip_buy_dates=deleted, manual_buys=manual,
                         sub_rate=(prefs["sub_rate"]
                                   if prefs and prefs.get("sub_rate")
                                   is not None else None))
        out["status"] = "up"
        out["deleted_buys"] = deleted
        out["manual_buys"] = manual
        out["saved_tp"] = saved_tp
        out["saved_prefs"] = prefs
        out["active_code"] = active_code
        out["reference"] = None
        return out

    out = _safe(run, {"status": "down", "detail": "pg unreachable"})
    if out.get("status") != "up":
        return out
    eff_code = out["fund"]["code"]
    eff_method = out["plan"]["method"]
    eff_tp = out["plan"]["tp"]
    # 参考行单独查（缺表/缺行/锁超时不影响计划主状态；独立连接防 aborted 传染，
    # SET LOCAL lock_timeout/statement_timeout 防回测落库锁表拖死计划页）
    try:
        with psycopg.connect(dsn, connect_timeout=3) as conn:
            with conn.cursor() as cur:
                cur.execute("SET LOCAL lock_timeout = '1500ms'")
                cur.execute("SET LOCAL statement_timeout = '3000ms'")
                cur.execute(_REFERENCE_SQL,
                            (eff_code, eff_method, eff_tp))
                ref = cur.fetchone()
        if ref:
            out["reference"] = {
                "months": ref[0], "rounds": ref[1], "invested": ref[2],
                "profit_rate": (round(ref[3], 4) if ref[3] is not None
                                else None),
                "xirr": (round(ref[4], 4) if ref[4] is not None else None),
                "realized": (round(ref[5], 2) if ref[5] is not None
                             else None),
                "gap_avg_days": ref[6],
                # 历史轮均月投入（disc 元/月，三十七轮用户需求：历史回测
                # 口径的「止盈轮均月投入 ÷ 基础金额」参照）
                "avg_round_monthly": (int(ref[7]) if ref[7] is not None
                                      else None)}
    except Exception:
        out["reference"] = None   # 参考行缺失不影响计划主状态
    return out


def run_fund_backtest(dsn: str, code: str, *, method: str,
                      tp: float) -> dict:
    """单基金 × 单方法 × 单止盈线立即回测并落库（计划页「运行回测」按钮）。

    复用 run_backtest_tp 全字段行构造（1 个止盈线 × 三费率口径 × 双窗口），
    经 merge_tp_fund_tp 精确 (code, method, tp) 就地替换——不触全表级
    meta、不影响同基金其他策略/止盈线的行。alive 按全局口径：该基金最新
    净值日距全库最新净值日 ≤45 天（_ALIVE_WINDOW_DAYS 同源常量）。
    日更运行中拒绝（409，防与夜更写事务互撞）；其余异常 200 down 同族。
    """
    method_val = _parse_method(method)
    tp_val = _parse_tp(tp)
    t0 = time.monotonic()

    def run():
        with psycopg.connect(dsn, connect_timeout=3) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT finished_at IS NULL FROM crawl_run "
                            "WHERE source = 'backtest' "
                            "ORDER BY id DESC LIMIT 1")
                row = cur.fetchone()
                if row and row[0]:
                    raise RuntimeError("回测日更运行中，请稍后再试")
                cur.execute("SELECT max(nav_date) FROM fund_nav")
                all_end = cur.fetchone()[0]
            basic = _load_basic(conn, [code])
            if code not in basic.index:
                return {"status": "down",
                        "detail": f"未找到基金 {code or '（空）'}"}
            nav = _load_nav(conn, [code])
            scale_map = _load_scale(conn)
        if len(nav) < 2:
            return {"status": "down",
                    "detail": f"基金 {code} 净值数据不足"}
        b = basic.loc[code]
        alive = (all_end is not None and nav["nav_date"].max() >=
                 pd.Timestamp(all_end) - pd.Timedelta(days=45))
        rows, rounds_rows = run_backtest_tp(
            nav, pd.DataFrame({"name": [b["name"]],
                               "fund_type": [b["fund_type"]],
                               "delisted": [bool(b["delisted"])]},
                              index=pd.Index([code], name="code")),
            {code: scale_map.get(code, {})}, thresholds=(tp_val,),
            method=method_val)
        for r in rows:
            r["alive"] = alive
        with psycopg.connect(dsn, connect_timeout=3) as conn:
            n_rows = dca_store.merge_tp_fund_tp(conn, rows, rounds_rows,
                                                code, method_val, tp_val)
            conn.commit()
        r0 = rows[0]
        return {"status": "up", "code": code, "method": method_val,
                "tp": tp_val, "merged_rows": n_rows,
                "elapsed_ms": round((time.monotonic() - t0) * 1000),
                "summary": {"rounds": r0.get("full_rounds"),
                            "invested": r0.get("full_invested"),
                            "profit_rate": (round(r0["full_profit_rate_disc"], 4)
                                            if r0.get("full_profit_rate_disc")
                                            is not None else None),
                            "xirr": (round(r0["full_xirr_disc"], 4)
                                     if r0.get("full_xirr_disc") is not None
                                     else None),
                            "realized": (round(r0["full_realized_disc"], 2)
                                         if r0.get("full_realized_disc")
                                         is not None else None),
                            "alive": alive}}

    return _safe(run, {"status": "down", "detail": "pg unreachable"})


def register_dca_plan_route(app):
    @app.get("/api/funds/dca/plan")
    def funds_dca_plan(code: str = "", method: str = "",
                       tp: str = "", base: str = "",
                       buy_day: str = "", day: str = "",
                       start: str = ""):
        """个人定投计划指导（三十五~四十一轮）：全部参数均可省略，按
        「显式传参 > 落库偏好/激活基金 > 默认值」解析；兼容 day 与 buy_day
        两参数名。降级契约同族（始终 200）。"""
        code_s = (code or "").strip()
        method_s = (method or "").strip().lower()
        tp_s = (tp or "").strip().lower()
        base_s = (base or "").strip()
        day_s = (buy_day or day or "").strip()
        start_s = (start or "").strip()
        day_val = None
        if day_s:
            try:
                day_val = int(day_s)
            except ValueError:
                day_val = None
        base_val = None
        if base_s:
            try:
                base_val = float(base_s)
            except ValueError:
                base_val = None
        return fetch_dca_plan(
            config.DATABASE_URL,
            code_s or None,
            method=_parse_method(method_s) if method_s else None,
            tp=_parse_tp(tp_s) if tp_s else None,
            base=base_val,
            buy_day=day_val,
            start=start_s or None)

    @app.get("/api/funds/dca/tp-compare")
    def funds_tp_compare(code: str = "", method: str = ""):
        """止盈策略对比（2026-12-07 五十一轮）：单基金同一定投方式下
        固定 30% vs 移动止盈/回撤止盈 12 参数组合 vs 不止盈，双窗口 ×
        三费率实时计算（tp_compare.fetch_tp_compare，降级契约同族）。
        code 缺省回落激活定投基金 → 默认 000311。"""
        try:
            code_s = (code or "").strip()
            method_s = (method or "").strip().lower()
            with psycopg.connect(config.DATABASE_URL,
                                 connect_timeout=3) as conn:
                eff_code = (code_s or _load_active_code(conn)
                            or _DEFAULT_PLAN_CODE)
            return tp_compare.fetch_tp_compare(
                config.DATABASE_URL, eff_code, method=method_s or None)
        except Exception:
            return {"status": "down", "detail": "pg unreachable"}

    @app.post("/api/funds/dca/backtest-fund")
    def post_fund_backtest(body: dict):
        """单基金回测立即运行（三十六轮）：body {code, method, tp}——
        只跑这只基金（全史窗口、三费率口径）并精确 (code, method, tp)
        就地替换落库，排行/对比/弹窗随之刷新；日更运行中 409。"""
        body = body or {}
        code = str(body.get("code") or "").strip()
        if not re.fullmatch(r"\d{6}", code):
            raise HTTPException(status_code=400, detail="code 须为 6 位数字")
        method_val = _parse_method(body.get("method"))
        if method_val != str(body.get("method") or "").strip().lower():
            raise HTTPException(status_code=400,
                                detail="method 须为 " + "/".join(DCA_METHODS))
        tp_raw = str(body.get("tp") or "")
        tp_val = _parse_tp(tp_raw)
        if abs(tp_val - (float(tp_raw) if tp_raw else -1)) > 1e-9:
            raise HTTPException(status_code=400,
                                detail="tp 须为 " +
                                       "/".join(f"{t:g}" for t in TP_THRESHOLDS))
        return run_fund_backtest(config.DATABASE_URL, code,
                                 method=method_val, tp=tp_val)

    @app.post("/api/funds/dca/plan/delete-buy")
    def post_delete_buy(body: dict):
        """标记某期买入为「未买/删除」（三十七轮）：body {code, date}——
        写入删除标记表；计划重放跳过该期（消耗当月），状态/轮次随之重算。
        与方式/止盈线无关（没买就是没买）。"""
        body = body or {}
        code = str(body.get("code") or "").strip()
        if not re.fullmatch(r"\d{6}", code):
            raise HTTPException(status_code=400, detail="code 须为 6 位数字")
        try:
            buy_date = dt.date.fromisoformat(str(body.get("date") or ""))
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="date 须为 ISO 日期")
        try:
            with psycopg.connect(config.DATABASE_URL, connect_timeout=3) as conn:
                _ensure_deleted_table(conn)
                with conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO fund_dca_plan_deleted_buys "
                        "(code, buy_date) VALUES (%s, %s) "
                        "ON CONFLICT (code, buy_date) DO NOTHING",
                        (code, buy_date))
                    conn.commit()
                deleted = _load_deleted(conn, code)
        except HTTPException:
            raise
        except Exception as exc:
            return {"status": "down", "detail": str(exc)}
        return {"status": "up", "code": code, "deleted": deleted}

    @app.post("/api/funds/dca/plan/restore-buy")
    def post_restore_buy(body: dict):
        """恢复被手动删除的买入期次（误删恢复/实际已补买）。"""
        body = body or {}
        code = str(body.get("code") or "").strip()
        if not re.fullmatch(r"\d{6}", code):
            raise HTTPException(status_code=400, detail="code 须为 6 位数字")
        try:
            buy_date = dt.date.fromisoformat(str(body.get("date") or ""))
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="date 须为 ISO 日期")
        try:
            with psycopg.connect(config.DATABASE_URL, connect_timeout=3) as conn:
                _ensure_deleted_table(conn)
                with conn.cursor() as cur:
                    cur.execute("DELETE FROM fund_dca_plan_deleted_buys "
                                "WHERE code = %s AND buy_date = %s",
                                (code, buy_date))
                    conn.commit()
                deleted = _load_deleted(conn, code)
        except HTTPException:
            raise
        except Exception as exc:
            return {"status": "down", "detail": str(exc)}
        return {"status": "up", "code": code, "deleted": deleted}

    @app.post("/api/funds/dca/plan/manual-buy")
    def post_manual_buy(body: dict):
        """手动添加定投买入记录（三十九轮）：body {code, date, amount}——
        写入手动买入表；计划重放按该日复权净值+计划费率折算份额（非交易日
        顺延至下一净值日、晚于最新净值日标待净值），并替代当月自动推演扣款。
        与方式/止盈线无关（买了这笔是事实），同月/同日允许多笔。"""
        body = body or {}
        code = str(body.get("code") or "").strip()
        if not re.fullmatch(r"\d{6}", code):
            raise HTTPException(status_code=400, detail="code 须为 6 位数字")
        try:
            buy_date = dt.date.fromisoformat(str(body.get("date") or ""))
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="date 须为 ISO 日期")
        raw_amt = body.get("amount")
        if isinstance(raw_amt, bool) or raw_amt is None:
            raise HTTPException(status_code=400, detail="amount 须为正数")
        try:
            amount = float(raw_amt)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="amount 须为正数")
        if not math.isfinite(amount) or amount <= 0 or amount > 10_000_000:
            raise HTTPException(status_code=400,
                                detail="amount 须在 (0, 10000000] 区间内")
        amount = round(amount, 2)
        try:
            with psycopg.connect(config.DATABASE_URL, connect_timeout=3) as conn:
                _ensure_manual_table(conn)
                with conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO fund_dca_plan_manual_buys "
                        "(code, buy_date, amount) VALUES (%s, %s, %s) "
                        "RETURNING id",
                        (code, buy_date, amount))
                    new_id = int(cur.fetchone()[0])
                    conn.commit()
                manual = _load_manual(conn, code)
        except HTTPException:
            raise
        except Exception as exc:
            return {"status": "down", "detail": str(exc)}
        return {"status": "up", "code": code,
                "item": {"id": new_id, "date": buy_date.isoformat(),
                         "amount": amount},
                "manual_buys": manual}

    @app.post("/api/funds/dca/plan/delete-manual-buy")
    def post_delete_manual_buy(body: dict):
        """删除一条手动添加的定投记录（按 id，幂等；不进入已删除自动期次表）。"""
        body = body or {}
        code = str(body.get("code") or "").strip()
        if not re.fullmatch(r"\d{6}", code):
            raise HTTPException(status_code=400, detail="code 须为 6 位数字")
        raw_id = body.get("id")
        if isinstance(raw_id, bool) or raw_id is None:
            raise HTTPException(status_code=400, detail="id 须为正整数")
        try:
            rec_id = int(raw_id)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="id 须为正整数")
        if rec_id <= 0 or str(rec_id) != str(raw_id).strip():
            raise HTTPException(status_code=400, detail="id 须为正整数")
        try:
            with psycopg.connect(config.DATABASE_URL, connect_timeout=3) as conn:
                _ensure_manual_table(conn)
                with conn.cursor() as cur:
                    cur.execute("DELETE FROM fund_dca_plan_manual_buys "
                                "WHERE id = %s AND code = %s",
                                (rec_id, code))
                    conn.commit()
                manual = _load_manual(conn, code)
        except HTTPException:
            raise
        except Exception as exc:
            return {"status": "down", "detail": str(exc)}
        return {"status": "up", "code": code, "manual_buys": manual}

    @app.post("/api/funds/dca/plan/config")
    def post_plan_config(body: dict):
        """持久化某只基金的定投计划配置并可选设为默认激活基金（四十~四十一轮）：
        body {code, tp?, method?, base?, buy_day?, start?, sub_rate?, set_active?}
        ——支持局部更新（未传字段保留库内原值），set_active=True 时校验基金
        存在并写入 app_settings['dca_plan_active_code']。sub_rate 为实际
        申购费率（小数 0~0.05，六十轮）：未传不动、显式 null 清除。"""
        body = body or {}
        code = str(body.get("code") or "").strip()
        if not re.fullmatch(r"\d{6}", code):
            raise HTTPException(status_code=400, detail="code 须为 6 位数字")

        tp_val = None
        if "tp" in body and body.get("tp") is not None:
            raw_tp = body.get("tp")
            if isinstance(raw_tp, bool):
                raise HTTPException(
                    status_code=400,
                    detail="tp 须为 " + "/".join(f"{t:g}" for t in TP_THRESHOLDS))
            try:
                tp_num = float(raw_tp)
            except (TypeError, ValueError):
                raise HTTPException(
                    status_code=400,
                    detail="tp 须为 " + "/".join(f"{t:g}" for t in TP_THRESHOLDS))
            tp_parsed = _parse_tp(tp_num)
            if not math.isfinite(tp_num) or abs(tp_parsed - tp_num) > 1e-9:
                raise HTTPException(
                    status_code=400,
                    detail="tp 须为 " + "/".join(f"{t:g}" for t in TP_THRESHOLDS))
            tp_val = tp_parsed

        method_val = None
        if "method" in body and body.get("method") is not None:
            m_raw = str(body.get("method") or "").strip().lower()
            if m_raw not in DCA_METHODS:
                raise HTTPException(
                    status_code=400,
                    detail="method 须为 " + "/".join(DCA_METHODS))
            method_val = m_raw

        base_val = None
        if "base" in body and body.get("base") is not None:
            raw_base = body.get("base")
            if isinstance(raw_base, bool):
                raise HTTPException(status_code=400,
                                    detail="base 须在 100~1000000 之间")
            try:
                b_num = float(raw_base)
            except (TypeError, ValueError):
                raise HTTPException(status_code=400,
                                    detail="base 须在 100~1000000 之间")
            if not math.isfinite(b_num) or b_num < 100.0 or b_num > 1_000_000.0:
                raise HTTPException(status_code=400,
                                    detail="base 须在 100~1000000 之间")
            base_val = round(b_num, 2)

        buy_day_val = None
        day_key = "buy_day" if "buy_day" in body else ("day" if "day" in body else None)
        if day_key and body.get(day_key) is not None:
            raw_day = body.get(day_key)
            if isinstance(raw_day, bool):
                raise HTTPException(status_code=400, detail="buy_day 须为 1~28 整数")
            try:
                d_num = int(raw_day)
            except (TypeError, ValueError):
                raise HTTPException(status_code=400, detail="buy_day 须为 1~28 整数")
            if (d_num < 1 or d_num > 28
                    or str(d_num) != str(raw_day).strip()):
                raise HTTPException(status_code=400, detail="buy_day 须为 1~28 整数")
            buy_day_val = d_num

        start_val = None
        if "start" in body and body.get("start") is not None:
            try:
                start_val = dt.date.fromisoformat(str(body.get("start")).strip())
            except (TypeError, ValueError):
                raise HTTPException(status_code=400, detail="start 须为 ISO 日期")

        target_val = None
        if "target" in body and body.get("target") is not None:
            raw_target = body.get("target")
            if isinstance(raw_target, bool):
                raise HTTPException(status_code=400,
                                    detail="target 须在 100~1000000 之间")
            try:
                tg_num = float(raw_target)
            except (TypeError, ValueError):
                raise HTTPException(status_code=400,
                                    detail="target 须在 100~1000000 之间")
            if not math.isfinite(tg_num) or tg_num < 100.0 or tg_num > 1_000_000.0:
                raise HTTPException(status_code=400,
                                    detail="target 须在 100~1000000 之间")
            target_val = round(tg_num, 2)

        # 实际申购费率（六十轮）：未传=不动；数值=落库（0 合法，上限 5%）；
        # 显式 null=清除（回到类型近似）
        sub_rate_val = None
        clear_sub_rate = False
        if "sub_rate" in body and body.get("sub_rate") is not None:
            raw_sr = body.get("sub_rate")
            if isinstance(raw_sr, bool):
                raise HTTPException(status_code=400,
                                    detail="sub_rate 须在 0~0.05 之间")
            try:
                sr_num = float(raw_sr)
            except (TypeError, ValueError):
                raise HTTPException(status_code=400,
                                    detail="sub_rate 须在 0~0.05 之间")
            if not math.isfinite(sr_num) or sr_num < 0.0 or sr_num > 0.05:
                raise HTTPException(status_code=400,
                                    detail="sub_rate 须在 0~0.05 之间")
            sub_rate_val = round(sr_num, 6)
        elif "sub_rate" in body:
            clear_sub_rate = True

        set_active = bool(body.get("set_active"))
        pref_vals = (tp_val, method_val, base_val, buy_day_val, start_val,
                     target_val)
        has_pref_field = any(v is not None for v in pref_vals)
        if (not has_pref_field and not clear_sub_rate
                and sub_rate_val is None and not set_active):
            raise HTTPException(status_code=400, detail="至少须提供一个配置项")

        try:
            with psycopg.connect(config.DATABASE_URL, connect_timeout=3) as conn:
                _ensure_prefs_table(conn)
                if set_active:
                    with conn.cursor() as cur:
                        cur.execute("SELECT 1 FROM fund_basic WHERE code = %s",
                                    (code,))
                        if cur.fetchone() is None:
                            raise HTTPException(
                                status_code=400,
                                detail=f"未找到基金 {code}")
                if has_pref_field or sub_rate_val is not None:
                    with conn.cursor() as cur:
                        cur.execute(
                            "INSERT INTO fund_dca_plan_prefs "
                            "(code, tp, method, base, buy_day, start_date, "
                            "target, sub_rate, updated_at) "
                            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, now()) "
                            "ON CONFLICT (code) DO UPDATE SET "
                            "tp = COALESCE(EXCLUDED.tp, fund_dca_plan_prefs.tp), "
                            "method = COALESCE(EXCLUDED.method, "
                            "fund_dca_plan_prefs.method), "
                            "base = COALESCE(EXCLUDED.base, "
                            "fund_dca_plan_prefs.base), "
                            "buy_day = COALESCE(EXCLUDED.buy_day, "
                            "fund_dca_plan_prefs.buy_day), "
                            "start_date = COALESCE(EXCLUDED.start_date, "
                            "fund_dca_plan_prefs.start_date), "
                            "target = COALESCE(EXCLUDED.target, "
                            "fund_dca_plan_prefs.target), "
                            "sub_rate = COALESCE(EXCLUDED.sub_rate, "
                            "fund_dca_plan_prefs.sub_rate), "
                            "updated_at = now()",
                            (code, tp_val, method_val, base_val,
                             buy_day_val, start_val, target_val,
                             sub_rate_val))
                if clear_sub_rate:
                    with conn.cursor() as cur:
                        cur.execute(
                            "UPDATE fund_dca_plan_prefs SET sub_rate = NULL, "
                            "updated_at = now() WHERE code = %s",
                            (code,))
                if set_active:
                    settings_store.ensure_settings_schema(conn)
                    settings_store.set_setting(conn, _ACTIVE_CODE_KEY, code)
                conn.commit()
                saved = _load_prefs(conn, code) or {}
                active_code = _load_active_code(conn)
        except HTTPException:
            raise
        except Exception as exc:
            return {"status": "down", "detail": str(exc)}
        out = {"status": "up", "code": code,
               "tp": saved.get("tp") if saved.get("tp") is not None else tp_val}
        if (set_active
                or any(saved.get(k) is not None for k in (
                    "method", "base", "buy_day", "start", "target"))
                or saved.get("sub_rate") is not None
                or "sub_rate" in body):
            out.update({
                "active_code": active_code,
                "method": saved.get("method"),
                "base": saved.get("base"),
                "buy_day": saved.get("buy_day"),
                "start": saved.get("start"),
                "target": saved.get("target"),
                "sub_rate": saved.get("sub_rate"),
            })
        return out

    return app
