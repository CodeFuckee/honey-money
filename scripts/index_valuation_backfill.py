"""指数估值全史/增量回填（运维脚本，五十六轮）。

指数估值表 index_valuation 的数据源是指数日更任务的估值段；本脚本把它
提前到现在做完（新功能上线当天不等到日更窗口），或用于手工补数。
幂等：重复跑只是 upsert 覆盖同值；空表全史（PE 序列 2011-06-28 起）。

用法：DATABASE_URL=… .venv/bin/python scripts/index_valuation_backfill.py
"""

import asyncio
import datetime as dt
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

import psycopg  # noqa: E402

from app.crawler.csindex import CsindexClient  # noqa: E402
from app.crawler.rate import RateLimiter  # noqa: E402
from app.index_valuation import (INDEX_VALUATION_CODES,  # noqa: E402
                                 ensure_schema, last_date, upsert_pe)
from app.scheduler import httpx_async_client  # noqa: E402

DSN = os.environ.get(
    "DATABASE_URL",
    "postgresql://honey_money:honey_money@10.0.0.169:5433/honey_money")


async def main():
    rate = RateLimiter(initial_qps=0.5, min_qps=0.1, max_qps=1.0, jitter=0.3)
    client = CsindexClient(rate=rate, http=httpx_async_client(timeout=30.0))
    try:
        with psycopg.connect(DSN, connect_timeout=10) as conn:
            ensure_schema(conn)
            conn.commit()
            for index_code in INDEX_VALUATION_CODES:
                last = last_date(conn, index_code)
                beg = ((last - dt.timedelta(days=10)).strftime("%Y%m%d")
                       if last else "20050104")
                print(f"{index_code}: 回填前最近交易日 {last}，beg={beg}")
                rows = await client.fetch_index_perf(
                    index_code, beg=beg,
                    end=dt.date.today().strftime("%Y%m%d"))
                print(f"  接口返回 {len(rows)} 条"
                      + (f"，首条 {rows[0][0]} 末条 {rows[-1][0]}"
                         if rows else ""))
                n = upsert_pe(conn, index_code, rows)
                conn.commit()
                print(f"  写入 {n} 条 → 最近交易日 "
                      f"{last_date(conn, index_code)}")
    finally:
        await client.aclose()


if __name__ == "__main__":
    asyncio.run(main())
