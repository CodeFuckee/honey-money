"""指数估值存储：index_valuation 表（index_code+trade_date 主键，幂等
upsert，五十六轮）。

估值分位止盈（tp_compare 估值行）的数据源：中证指数官网市盈率（整体法），
由指数日更任务（scheduler._run_index_job 估值段）写入；启动清单兜底建表
（教训 3：新表必须在启动清单）。当前注册沪深300（tp_compare 按基金名称
含「沪深300」映射），需要其他指数时在此扩展。
"""

_DDL = """
CREATE TABLE IF NOT EXISTS index_valuation (
  index_code   TEXT    NOT NULL,
  trade_date   DATE    NOT NULL,
  pe           NUMERIC NOT NULL,
  PRIMARY KEY (index_code, trade_date)
);
"""

# 注册估值指数：csindex 指数代码 → 名称（日更任务逐个拉取）。
INDEX_VALUATION_CODES = {"000300": "沪深300"}

_UPSERT = (
    "INSERT INTO index_valuation (index_code, trade_date, pe) "
    "VALUES (%s, %s, %s) ON CONFLICT (index_code, trade_date) DO UPDATE SET "
    "pe = EXCLUDED.pe"
)


def ensure_schema(conn) -> None:
    """建表（启动兜底 + 日更前置幂等调用）。"""
    with conn.cursor() as cur:
        cur.execute(_DDL)


def upsert_pe(conn, index_code: str, rows: list[tuple[str, float]]) -> int:
    """(YYYYMMDD, 市盈率) 批写（幂等覆盖同值），返回写入条数。"""
    if not rows:
        return 0
    params = [(index_code, r[0], r[1]) for r in rows]
    with conn.cursor() as cur:
        cur.executemany(_UPSERT, params)
    return len(params)


def last_date(conn, index_code: str):
    """该指数估值最近交易日（增量拉取起点）；空表 None。"""
    with conn.cursor() as cur:
        cur.execute("SELECT max(trade_date) FROM index_valuation "
                    "WHERE index_code = %s", (index_code,))
        row = cur.fetchone()
    return row[0] if row else None


def fetch_pe_series(conn, index_code: str) -> list[tuple]:
    """全史估值序列升序 [(date, float)]（tp_compare 分位序列用）。"""
    with conn.cursor() as cur:
        cur.execute("SELECT trade_date, pe FROM index_valuation "
                    "WHERE index_code = %s ORDER BY trade_date",
                    (index_code,))
        rows = cur.fetchall()
    return [(r[0], float(r[1])) for r in rows]
