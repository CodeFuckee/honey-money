"""个人定投计划指导页（/api/funds/dca/plan，2026-12-02 三十五轮）。

按「计划起始日 not_before + 每月 buy_day 号扣款」用引擎状态机原规则重放
（回撤加码/盈亏阶梯等全部 DCA_METHODS 同一套分派逻辑，单一事实源）：

- **窗口用基金全史**：回撤加码档的「历史最高（含当日）」峰值必须含计划
  起始之前——用户语义是「距这只基金的历史高点回撤多少」，不是「距计划
  开始后高点」；买入门控 not_before=计划起始日保证起始日之前不买入；
- 费率口径 disc（A 类申购一折，三方平台实际成交口径）；
- 本月未到扣款日/最新净值日早于 buy_day → pending_buy 预告：按最新净值
  的回撤预估倍数与金额，**以扣款日实际回撤为准**（倍数只对回撤/浮盈亏
  梯度方式可预估，等额/等份额恒 1×）；
- 「当前轮进行中」状态（本轮已投/市值/浮盈/距止盈线）由 flows/buy_events
  派生——引擎 cur_* 已是已落袋口径（三十二轮），计划页展示的是进行中轮次。

降级契约同族：PG 不可达/基金无数据 → 200 status=down（不抛）。
"""

import datetime as dt
import math
import re
import time

import pandas as pd
import psycopg
from fastapi import HTTPException

from . import config, dca_store
from .dca_api import _parse_method, _parse_tp, _safe
from .dca_backtest import (DD_LADDERS, DCA_METHODS, TAKE_PROFIT,
                           TP_THRESHOLDS,
                           _load_basic, _load_nav, _load_scale,
                           fee_schedules_for, prep_window, run_backtest_tp,
                           simulate)

_PLAN_FEE = "disc"   # A 类申购一折：个人定投的实际成交口径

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
    """幂等建止盈点偏好表（首次使用时调用）。"""
    with conn.cursor() as cur:
        cur.execute(_PREFS_DDL)


def _load_saved_tp(conn, code: str) -> float | None:
    """该基金已保存的止盈点（无记录 None）。"""
    with conn.cursor() as cur:
        cur.execute("SELECT tp FROM fund_dca_plan_prefs WHERE code = %s",
                    (code,))
        row = cur.fetchone()
        return float(row[0]) if row else None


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


# 止盈点偏好表（2026-12-03 四十轮）：用户在该基金定投计划上保存的止盈线
# （TP_THRESHOLDS 八档白名单内）——直接从侧栏打开计划页时自动恢复上次设置。
_PREFS_DDL = """
CREATE TABLE IF NOT EXISTS fund_dca_plan_prefs (
  code       VARCHAR(10) PRIMARY KEY,
  tp         DOUBLE PRECISION NOT NULL,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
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


def _mult_of(method: str, dd: float | None):
    """回撤梯度方式的倍数预估（dd 为 None 或非梯度方式 → None）。"""
    ladder = DD_LADDERS.get(method)
    if ladder is None or dd is None:
        return None
    return next((mv for th, mv in reversed(ladder) if dd <= th), 1.0)


def build_plan(nav: pd.DataFrame, name: str, fund_type: str, *,
               method: str, tp: float, base: float, buy_day: int,
               start: str, skip_buy_dates=None,
               manual_buys=None) -> dict:
    """从净值帧构建定投计划状态（端点与单测共用的纯计算层）。

    nav 需含 code/nav_date/unit_nav/accum_nav/pct_chg（_load_nav 输出）；
    start 为计划起始日（ISO 串）；skip_buy_dates 为手动删除的买入日期
    （ISO 串集合，2026-12-02 三十七轮——该期不买入且消耗当月）；
    manual_buys 为手动添加的买入记录列表 [{"id", "date", "amount"}]
    （2026-12-03 三十九轮——一律纳入重放、替代当月自动扣款；晚于最新
    净值日的记录标 pending=True 暂不折份额、待净值入库后自动生效）。
    返回见 fetch_dca_plan docstring。
    """
    dates, adj = prep_window(nav, None)
    fee = fee_schedules_for(name, fund_type)[_PLAN_FEE]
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
    last_tp_ts = pd.Timestamp(res["last_tp"]) if res["last_tp"] else None
    cur_invested = cur_value = cur_pr = None
    if last_tp_ts is not None:
        after = [(d, a) for d, a in res["flows"] if d > last_tp_ts]
        cur_invested = round(-sum(a for _, a in after if a < 0), 2)
        pos = [a for _, a in after if a > 0]
        cur_value = round(pos[-1], 2) if pos else 0.0
        if cur_invested > 0 and cur_value:
            cur_pr = round(cur_value / cur_invested - 1.0, 4)
    elif res["rounds"] == 0 and confirmed_buys:
        # 从未止盈：整段就是一个进行中轮次——期末现金流即当前市值
        pos = [a for _, a in res["flows"] if a > 0]
        negs = [-a for _, a in res["flows"] if a < 0]
        cur_invested = round(sum(negs), 2)
        cur_value = round(pos[-1], 2) if pos else 0.0
        cur_pr = (round(cur_value / cur_invested - 1.0, 4)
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
        mult = _mult_of(method, dd)
        pending = {"month": cur_month,
                   "nav_date": str(end_date.date()),
                   "nav": round(float(adj[-1]), 4),
                   "drawdown": round(dd, 4),
                   "mult": mult,
                   "amount": (round(base * mult, 2) if mult is not None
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

    return {
        "fund": {"code": nav["code"].iloc[0], "name": name,
                 "fund_type": fund_type},
        "window": {"start": str(dates[0].date()),
                   "end": str(end_date.date())},
        "plan": {"method": method, "tp": tp, "base": base,
                 "buy_day": buy_day, "start": start, "fee": _PLAN_FEE},
        "state": {"rounds": res["rounds"],
                  "round_start": (str(pd.Timestamp(res["round_start"]).date())
                                  if res.get("round_start") is not None
                                  else None),
                  "invested": cur_invested, "value": cur_value,
                  "profit_rate": cur_pr,
                  "tp_gap": (round(tp - cur_pr, 4)
                             if cur_pr is not None else None),
                  "last_tp": res["last_tp"],
                  "realized": res["realized"],
                  "months_bought": len(buys)},
        "pending_buy": pending,
        "next_buy_date": next_buy_date,
        "buys": buys,
        "tps": tps,
        "deleted_buys": sorted(skip_buy_dates) if skip_buy_dates else [],
        "manual_buys": manual_norm,
    }


def fetch_dca_plan(dsn: str, code: str, *, method: str = "dd_ladder",
                   tp: float | None = None, base: float = 1000.0,
                   buy_day: int = 10, start: str | None = None) -> dict:
    """单基金定投计划状态（个人指导页数据源）。

    参数：code 六位基金代码；method 白名单（DCA_METHODS，缺省 dd_ladder
    回撤加码）；tp 白名单止盈线（None 时优先读取 fund_dca_plan_prefs
    已保存偏好，无记录回落 0.20；显式传入时优先 URL 覆写）；base 每期
    现金基数（100~100万，缺省 1000）；buy_day 每月扣款日（1~28，
    缺省 10）；start 计划起始日（ISO 日期串，缺省今天·东八区）。
    费率口径 disc（A 类一折）。

    响应（status=up）：fund/window/plan/state/pending_buy/next_buy_date/
    buys/tps/deleted_buys/manual_buys/saved_tp + reference（该基金同方法
    同止盈线的全史回测快照行，来自 fund_dca_tp_result，缺行或锁超时 null
    ——绝不阻塞计划主状态）。降级契约同族：PG 不可达/无基金数据 → 200 down。
    """
    method_val = _parse_method(method)
    explicit_tp = _parse_tp(tp) if tp is not None else None
    try:
        base_val = float(base)
    except (TypeError, ValueError):
        base_val = 1000.0
    base_val = min(max(base_val, 100.0), 1_000_000.0)
    try:
        buy_day_val = int(buy_day)
    except (TypeError, ValueError):
        buy_day_val = 10
    buy_day_val = min(max(buy_day_val, 1), 28)
    if not start:
        start = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).date()
    try:
        start_val = str(dt.date.fromisoformat(str(start)))
    except (TypeError, ValueError):
        start_val = str(dt.datetime.now(dt.timezone(
            dt.timedelta(hours=8))).date())
    code_val = str(code or "").strip()

    def run():
        with psycopg.connect(dsn, connect_timeout=3) as conn:
            _ensure_deleted_table(conn)
            _ensure_manual_table(conn)
            _ensure_prefs_table(conn)
            deleted = _load_deleted(conn, code_val)
            manual = _load_manual(conn, code_val)
            saved_tp_raw = _load_saved_tp(conn, code_val)
            basic = _load_basic(conn, [code_val])
            if code_val not in basic.index:
                return {"status": "down",
                        "detail": f"未找到基金 {code_val or '（空）'}"}
            nav = _load_nav(conn, [code_val])
        if len(nav) < 2:
            return {"status": "down",
                    "detail": f"基金 {code_val} 净值数据不足"}
        saved_tp = (_parse_tp(saved_tp_raw)
                    if saved_tp_raw is not None else None)
        eff_tp = (explicit_tp if explicit_tp is not None
                  else (saved_tp if saved_tp is not None else TAKE_PROFIT))
        row = basic.loc[code_val]
        out = build_plan(nav, row["name"], row["fund_type"],
                         method=method_val, tp=eff_tp, base=base_val,
                         buy_day=buy_day_val, start=start_val,
                         skip_buy_dates=deleted, manual_buys=manual)
        out["status"] = "up"
        out["deleted_buys"] = deleted
        out["manual_buys"] = manual
        out["saved_tp"] = saved_tp
        out["reference"] = None
        return out

    out = _safe(run, {"status": "down", "detail": "pg unreachable"})
    if out.get("status") != "up":
        return out
    eff_tp = out["plan"]["tp"]
    # 参考行单独查（缺表/缺行/锁超时不影响计划主状态；独立连接防 aborted 传染，
    # SET LOCAL lock_timeout/statement_timeout 防回测落库锁表拖死计划页）
    try:
        with psycopg.connect(dsn, connect_timeout=3) as conn:
            with conn.cursor() as cur:
                cur.execute("SET LOCAL lock_timeout = '1500ms'")
                cur.execute("SET LOCAL statement_timeout = '3000ms'")
                cur.execute(_REFERENCE_SQL,
                            (code_val, method_val, eff_tp))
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
    def funds_dca_plan(code: str, method: str = "dd_ladder",
                       tp: str = "", base: float = 1000.0,
                       buy_day: int = 10, start: str = ""):
        """个人定投计划指导（三十五~四十轮）：按计划起始日 + 每月 buy_day 号
        扣款用引擎原规则重放（窗口全史、回撤峰值含计划前；费率口径
        disc=A 类申购一折）。tp 省略/空串时读取落库偏好（无则 20%），
        显式传 tp 时优先 URL 覆写。降级契约同族（始终 200）。"""
        tp_s = (tp or "").strip().lower()
        return fetch_dca_plan(
            config.DATABASE_URL, code, method=_parse_method(method),
            tp=(_parse_tp(tp_s) if tp_s else None),
            base=base, buy_day=buy_day, start=start)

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
        """持久化某只基金的定投计划止盈点偏好（四十轮）：body {code, tp}——
        tp 须严格命中 TP_THRESHOLDS 八档白名单（0.05~0.40）；UPSERT 到
        fund_dca_plan_prefs，后续无 ?tp= 打开计划页自动恢复该止盈点。"""
        body = body or {}
        code = str(body.get("code") or "").strip()
        if not re.fullmatch(r"\d{6}", code):
            raise HTTPException(status_code=400, detail="code 须为 6 位数字")
        raw_tp = body.get("tp")
        if isinstance(raw_tp, bool) or raw_tp is None:
            raise HTTPException(
                status_code=400,
                detail="tp 须为 " + "/".join(f"{t:g}" for t in TP_THRESHOLDS))
        try:
            tp_num = float(raw_tp)
        except (TypeError, ValueError):
            raise HTTPException(
                status_code=400,
                detail="tp 须为 " + "/".join(f"{t:g}" for t in TP_THRESHOLDS))
        tp_val = _parse_tp(tp_num)
        if not math.isfinite(tp_num) or abs(tp_val - tp_num) > 1e-9:
            raise HTTPException(
                status_code=400,
                detail="tp 须为 " + "/".join(f"{t:g}" for t in TP_THRESHOLDS))
        try:
            with psycopg.connect(config.DATABASE_URL, connect_timeout=3) as conn:
                _ensure_prefs_table(conn)
                with conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO fund_dca_plan_prefs (code, tp, updated_at) "
                        "VALUES (%s, %s, now()) "
                        "ON CONFLICT (code) DO UPDATE SET "
                        "tp = EXCLUDED.tp, updated_at = now()",
                        (code, tp_val))
                    conn.commit()
        except HTTPException:
            raise
        except Exception as exc:
            return {"status": "down", "detail": str(exc)}
        return {"status": "up", "code": code, "tp": tp_val}

    return app
