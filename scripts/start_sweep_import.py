"""任意起点胜率实验数据导入管线（权益池全量 → fund_start_sweep_* 四表）。

计算：app/start_sweep.py 纯函数引擎（口径见模块 docstring；实验设计与
执行序位次见知识库 25-projects/honey-money/
2026-12-07-start-point-win-rate-experiment-design.md）；存储：
app/dca_store.import_start_sweep（四表整表替换，基金级明细 ~450 万行
走 COPY）。
宇宙 = 权益 8 类白名单（dca_api.EQUITY_TYPES）+ alive 45 天；费率 = nom
（含费申购名义，fee_schedules_for 按基金名/类型调度）；全史口径。

用法（本机）：
  .venv/bin/python scripts/start_sweep_import.py [--limit N] [--dsn ...]
先 --limit 500 抽样验证耗时与分布形状，再放全池；只读 fund_nav/fund_basic，
写四张 fund_start_sweep_* 表。前端 /api/funds/dca/start-sweep 的数据源。
"""

import argparse
import io
import json
import sys
import time

import numpy as np
import pandas as pd
import psycopg

sys.path.insert(0, "backend")

from app import start_sweep                                    # noqa: E402
from app.dca_api import EQUITY_TYPES                           # noqa: E402
from app.dca_backtest import fee_schedules_for, prep_window    # noqa: E402
from app.dca_store import (ensure_start_sweep_schema,          # noqa: E402
                           import_start_sweep)

DSN = "postgresql://honey_money:honey_money@10.0.0.169:5433/honey_money"
ALIVE_DAYS = 45
CHUNK = 2000          # 净值分块拉取（控内存，处理完即弃）

t0 = time.time()
ap = argparse.ArgumentParser(description="任意起点胜率实验导入（只读净值，写四表）")
ap.add_argument("--dsn", default=DSN)
ap.add_argument("--limit", type=int, default=0, help="只处理前 N 只（抽样冒烟）")
args = ap.parse_args()

# ---- 宇宙：权益白名单 ∩ alive；顺带取名字/类型（nom 费率调度用） ----
with psycopg.connect(args.dsn, connect_timeout=10) as conn:
    uni = pd.read_sql(
        "SELECT n.code, max(n.nav_date) AS last_date "
        "FROM fund_nav n JOIN fund_basic b ON b.code = n.code "
        "WHERE b.fund_type = ANY(%s) GROUP BY n.code",
        conn, params=(list(EQUITY_TYPES),), dtype={"code": str})
    basic = pd.read_sql(
        "SELECT code, name, fund_type FROM fund_basic "
        "WHERE fund_type = ANY(%s)",
        conn, params=(list(EQUITY_TYPES),), dtype={"code": str}
    ).set_index("code")
pool = uni["code"].tolist()
cutoff = uni["last_date"].max() - pd.Timedelta(days=ALIVE_DAYS)
alive = uni.loc[uni["last_date"] >= cutoff, "code"].tolist()
data_end = str(pd.Timestamp(uni["last_date"].max()).date())
print(f"权益池 {len(pool):,} 只 / alive（{ALIVE_DAYS} 天）{len(alive):,} 只 / "
      f"数据右端 {data_end}", flush=True)
codes = alive[:args.limit] if args.limit else alive
print(f"本轮处理 {len(codes):,} 只， horizons={start_sweep.HORIZONS} / "
      f"费率={start_sweep.FEE_NAME} / 灰格阈 n<{start_sweep.GRAY_MIN}",
      flush=True)

# ---- 分块拉净值 → 逐基金全网格模拟 ----
fund_rows = []
n_done = 0
t1 = time.time()
for cs in range(0, len(codes), CHUNK):
    chunk = codes[cs:cs + CHUNK]
    arr = "{" + ",".join(chunk) + "}"
    buf = io.BytesIO()
    with psycopg.connect(args.dsn, connect_timeout=10) as conn:
        with conn.cursor() as cur:
            with cur.copy(
                "COPY (SELECT code, nav_date, unit_nav, accum_nav, pct_chg "
                f"FROM fund_nav WHERE code = ANY('{arr}'::text[]) "
                "ORDER BY code, nav_date) TO STDOUT (FORMAT csv, HEADER)"
            ) as cp:
                for c in cp:
                    buf.write(c)
    buf.seek(0)
    nav = pd.read_csv(buf, dtype={"code": "category"},
                      parse_dates=["nav_date"])
    del buf
    for code, g in nav.groupby("code", observed=True, sort=True):
        prep = prep_window(g, None)
        if prep is None:
            continue
        dates, adj = prep
        brow = basic.loc[code] if code in basic.index else {}
        fee = fee_schedules_for(brow.get("name", ""),
                                brow.get("fund_type", ""))["nom"]
        for r in start_sweep.run_fund_sweep(dates, adj, fee):
            fund_rows.append((code, r["start_ym"], r["h"], r["months_buys"],
                              r["invested"], r["final_value"],
                              r["profit_rate"], r["xirr"], r["win"]))
        n_done += 1
    print(f"  已处理 {n_done:,}/{len(codes):,} 只 / 明细 {len(fund_rows):,} 行"
          f" / {time.time()-t1:.0f}s", flush=True)

if n_done == 0:
    sys.exit("无有效样本，检查过滤条件")

# ---- 市场级聚合（引擎 aggregate_cells；win=None 行自动剔除） ----
flat = [{"start_ym": r[1], "h": r[2], "profit_rate": r[6], "xirr": r[7],
         "win": r[8]} for r in fund_rows]
agg = start_sweep.aggregate_cells(flat)
cell_rows = [tuple(c[k] for k in
                   ("start_ym", "h", "n", "win_rate", "med_xirr",
                    "p25_xirr", "p75_xirr", "med_pr")) for c in agg["cells"]]
curve_rows = [tuple(c[k] for k in ("h", "n", "win_rate", "med_xirr",
                                   "med_pr")) for c in agg["curve"]]

params = {
    "fund_count": n_done,
    "horizons": list(start_sweep.HORIZONS),
    "fee": start_sweep.FEE_NAME,
    "amount": start_sweep.AMOUNT,
    "gray_min": start_sweep.GRAY_MIN,
    "min_span_days": 90,
    "window": "全史（每基金全部可得净值；近10年下持有10年起点维度退化）",
    "exit_rule": "拿满 H 年全仓赎回（按笔持有天数阶梯赎回费），不止盈",
    "win_rule": "基金级 XIRR > 0；窗口 <90 天 XIRR=None 不计入聚合",
    "universe": {"equity_pool": len(pool), "alive": len(alive),
                 "backtested": n_done},
    "data_end": data_end,
    "survivorship_note": "在市宇宙幸存者偏差如实声明；起点早的格子只有老基金，逐格 n 标注",
    "engine_note": "月级快速模拟 ≡ simulate_tp_variant(fixed_tp=1e9) 逐字段等价（单测锚定）",
}

# ---- 落库（四表整表替换，单事务） ----
with psycopg.connect(args.dsn, connect_timeout=10) as conn:
    ensure_start_sweep_schema(conn)          # 幂等建表
    nf, nagg = import_start_sweep(conn, fund_rows, cell_rows, curve_rows,
                                  params=params)
    conn.commit()
print(f"落库 fund_start_sweep_fund {nf:,} 行 / cell {len(cell_rows):,} + "
      f"curve {len(curve_rows)} / 总耗时 {time.time()-t0:.0f}s", flush=True)
print("胜率-时长曲线（全起点合并）:", flush=True)
for c in agg["curve"]:
    print(f"  持有{c['h']:>2}年：n={c['n']:,}  胜率={c['win_rate']:.1%}  "
          f"中位XIRR={c['med_xirr']:.2%}", flush=True)
json.dump(params, sys.stdout, ensure_ascii=False, default=str)
print(flush=True)
