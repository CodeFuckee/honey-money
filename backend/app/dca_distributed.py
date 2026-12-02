"""分布式回测队列与暂存（PG 即队列，2026-12-02）。

夜更/单策略全量回测的分片任务分发与结果汇聚。协调者（NAS worker 进程内的
回测执行体）把分片任务写进 backtest_chunk_queue；计算方——NAS 本地进程池
子进程（dca_backtest._local_queue_consumer）与各设备上的分布式 worker
（backend/app/distributed_worker.py）——以「认领→计算→写暂存→标完成」
循环消费**同一个队列**。机遇式参与：谁在线谁分担；远程全下线时 NAS 本地
消费者独立跑完全部块（兜底＝本地路径行为）。

正确性三闸门（缺一不可，顺序即防线深度）：
1. engine 等值门控——认领 SQL 只匹配与协调者同串的引擎版本
   engine_version(min_span_days)（代码口径常量 sha1 + 设置页期限），代码
   陈旧的 worker 领不到任何块，绝不产生错版本结果；远程设备由
   scripts/distributed 的更新定时器在夜更前 git pull（陈旧当晚自动缺席）。
2. 暂存隔离——结果行先落 UNLOGGED 暂存表（run_key 命名空间；陈旧写入者
   的行带旧 run_key，永不进合并），协调者在「每方法单事务」里 DELETE 域内
   旧行 + INSERT SELECT 暂存：读侧原子切换，中断夜＝无合并无盖戳（与本地
   路径中断语义逐位一致）；每块写暂存与标完成同事务，崩溃回滚＝块未完成，
   会被过期重派重算（幂等：重写前先 DELETE 本 chunk_id 旧行）。
3. 过期重派——认领后 BACKTEST_CHUNK_STALE_SEC（缺省 900s）无心跳的块回
   队列（attempts ≤ BACKTEST_CHUNK_MAX_ATTEMPTS 缺省 3），超限即终败中止
   本方法（不合并，调度器记 aborted，次晚重算——同本地路径失败语义）。

网络拓扑适配：块数据由计算方经既有 _load_nav（COPY 按块索引读）从 NAS PG
拉取（250 只/块 ≈ 30MB，家庭 LAN 秒级、ZeroTier 数十秒，被分钟级块计算
流水线掩盖）；结果回传走暂存批量写，协调者合并为服务端 INSERT SELECT——
百万行级轮次不再经进程 pickle 回传（顺带根治 2026-11-18 台账的 1.2GB
pickle 峰值）。

协调者入口见 dca_backtest._run_chunk_tasks_distributed（分片派发缝的分布式
分支）；本模块只管队列/暂存/合并的存储语义。
"""

import json
import os

import psycopg

from .dca_backtest import DCA_METHODS
from .dca_store import (_APPLY_GAP_TP_CODED, _APPLY_GAP_TP_METHOD, _COLS,
                        _DATE_COLS, _FLOAT_COLS, _INT_COLS,
                        _RESET_GAP_TP_CODED, _RESET_GAP_TP_METHOD,
                        _RISK_COLS, _RISK_SCORE_BACKFILL, _TIMING_COLS,
                        _TP_COLS, _TP_META_UPSERT, _TP_ROUNDS_COLS)

# 时机行 ON CONFLICT 子句——必须与 dca_store._TIMING_UPSERT 的冲突分支逐字
# 一致（2026-11-30 生产事故形态：纯 INSERT 撞 pkey 回滚整合并事务）。
_TIMING_ON_CONFLICT_SQL = ("ON CONFLICT (code) DO UPDATE SET "
                           "dd_current = EXCLUDED.dd_current, "
                           "days_since_peak = EXCLUDED.days_since_peak, "
                           "dip_band = EXCLUDED.dip_band")


# ===== 环境开关与参数（与 BACKTEST_WORKERS 同款 env 约定） =====


def distributed_enabled() -> bool:
    """协调者侧总开关：BACKTEST_DISTRIBUTED=1 时分片走队列派发。
    缺省关闭——关闭时引擎/调度器代码路径与引入前逐字节一致（灰度根基）。"""
    return os.environ.get("BACKTEST_DISTRIBUTED", "") == "1"


def stale_seconds() -> int:
    """认领后无心跳多少秒判定 worker 失联（笔记本合盖/进程被杀）。"""
    raw = os.environ.get("BACKTEST_CHUNK_STALE_SEC", "")
    return int(raw) if raw.isdigit() and int(raw) >= 30 else 900


def max_attempts() -> int:
    """单块最大尝试次数（含首次认领）；超限终败中止本方法。"""
    raw = os.environ.get("BACKTEST_CHUNK_MAX_ATTEMPTS", "")
    return int(raw) if raw.isdigit() and int(raw) >= 1 else 3


class ChunkLostError(RuntimeError):
    """标完成时块已不归本 worker（过期重派他手/取消）——本结果作废，
    暂存写入随事务回滚；消费方静默转下一块，不算失败。"""


# ===== DDL =====
# 队列表：分片任务事实源。status ∈ queued/running/done/failed/canceled。
QUEUE_DDL = """
CREATE TABLE IF NOT EXISTS backtest_chunk_queue (
  id              BIGSERIAL PRIMARY KEY,
  run_key         TEXT NOT NULL,
  seq             INTEGER NOT NULL,
  methods         TEXT[] NOT NULL,
  codes           TEXT[] NOT NULL,
  engine          TEXT NOT NULL,
  min_span_days   INTEGER NOT NULL,
  cutoff_iso      TEXT,
  computed_at_iso TEXT,
  end_ts_iso      TEXT,
  status          TEXT NOT NULL DEFAULT 'queued',
  claimed_by      TEXT,
  claimed_at      TIMESTAMPTZ,
  attempts        INTEGER NOT NULL DEFAULT 0,
  error           TEXT,
  created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_backtest_chunk_queue_claim
  ON backtest_chunk_queue (engine, status, id);
CREATE INDEX IF NOT EXISTS idx_backtest_chunk_queue_run
  ON backtest_chunk_queue (run_key, status);
"""

_STG_PREFIX_COLS = ("  run_key  TEXT NOT NULL,\n"
                    "  chunk_id BIGINT NOT NULL,\n")


def _stg_col_type(col: str, *,
                  dates: set[str], ints: set[str], floats: set[str],
                  texts: dict[str, str]) -> str:
    if col in texts:
        return texts[col]
    if col in dates:
        return "DATE"
    if col in ints:
        return "INTEGER"
    if col in floats:
        return "DOUBLE PRECISION"
    return "DOUBLE PRECISION"      # gap_* 等浮点列兜底


def _stg_result_ddl() -> str:
    """结果暂存表列清单由 dca_store._COLS 动态构建——结果列扩列（如
    2026-12-01 三十二轮加已落袋三列）时暂存自动跟随，杜绝双清单漂移。
    类型映射复用 _DATE_COLS/_INT_COLS/_FLOAT_COLS。"""
    lines = []
    for c in _TP_COLS:
        t = _stg_col_type(
            c, dates=_DATE_COLS, ints=_INT_COLS, floats=_FLOAT_COLS,
            texts={"tp": "DOUBLE PRECISION NOT NULL",
                   "method": "VARCHAR(16) NOT NULL",
                   "code": "VARCHAR(10) NOT NULL",
                   "name": "VARCHAR(128) NOT NULL",
                   "fund_type": "VARCHAR(64)",
                   "alive": "BOOLEAN NOT NULL DEFAULT FALSE"})
        lines.append(f"  {c} {t}")
    return ("CREATE UNLOGGED TABLE IF NOT EXISTS fund_dca_tp_result_stg (\n"
            + _STG_PREFIX_COLS + ",\n".join(lines) + "\n);\n"
            "CREATE INDEX IF NOT EXISTS idx_stg_result_run "
            "ON fund_dca_tp_result_stg (run_key, method);\n")


def _stg_rounds_ddl() -> str:
    lines = []
    for c in _TP_ROUNDS_COLS:
        t = _stg_col_type(
            c, dates={"tp_date"}, ints={"seq", "round_days", "gap_days"},
            floats=set(),
            texts={"code": "VARCHAR(10)", "method": "VARCHAR(16)",
                   "fee": "VARCHAR(8)"})
        lines.append(f"  {c} {t}")
    return ("CREATE UNLOGGED TABLE IF NOT EXISTS fund_dca_tp_rounds_stg (\n"
            + _STG_PREFIX_COLS + ",\n".join(lines) + "\n);\n"
            "CREATE INDEX IF NOT EXISTS idx_stg_rounds_run "
            "ON fund_dca_tp_rounds_stg (run_key, method);\n")


_STG_TIMING_DDL = (
    "CREATE UNLOGGED TABLE IF NOT EXISTS fund_dip_timing_stg (\n"
    + _STG_PREFIX_COLS
    + "  code            VARCHAR(10),\n"
      "  dd_current      DOUBLE PRECISION,\n"
      "  days_since_peak INTEGER,\n"
      "  dip_band        VARCHAR(16),\n"
      "  computed_at     DATE\n"
    ");\n"
    "CREATE INDEX IF NOT EXISTS idx_stg_timing_run "
    "ON fund_dip_timing_stg (run_key);\n")


def _stg_risk_ddl() -> str:
    lines = []
    for c in _RISK_COLS:
        t = _stg_col_type(c, dates={"as_of"}, ints={"nav_count"},
                          floats=set(), texts={"code": "VARCHAR(10)"})
        lines.append(f"  {c} {t}")
    return ("CREATE UNLOGGED TABLE IF NOT EXISTS fund_risk_metrics_stg (\n"
            + _STG_PREFIX_COLS + ",\n".join(lines) + "\n);\n"
            "CREATE INDEX IF NOT EXISTS idx_stg_risk_run "
            "ON fund_risk_metrics_stg (run_key);\n")


_STG_TABLES = ("fund_dca_tp_result_stg", "fund_dca_tp_rounds_stg",
               "fund_dip_timing_stg", "fund_risk_metrics_stg")


def ensure_schema(conn) -> None:
    """队列 + 四暂存表幂等建表（挂 startup 清单——教训 2/3：新表必须进
    启动兜底，不能只挂在任务路径）。UNLOGGED 暂存不进 WAL：崩溃后内容
    不可信属预期（块重派重算），协调者每次派发前 TRUNCATE。"""
    with conn.cursor() as cur:
        cur.execute(QUEUE_DDL)
        cur.execute(_stg_result_ddl())
        cur.execute(_stg_rounds_ddl())
        cur.execute(_STG_TIMING_DDL)
        cur.execute(_stg_risk_ddl())


# ===== 协调者：派发生命周期 =====


def begin_run(conn, run_key: str) -> None:
    """新派发开场：清掉其他 run 的遗留队列行（含未完成的 running——上一代
    调度被杀的孤儿）并 TRUNCATE 暂存。全局任务串行（advisory 锁 +
    backtest/backtest_method 互斥）保证同一时刻只有一个回测 run 在派发，
    TRUNCATE 不会误伤并行 run。事务由调用方提交。"""
    with conn.cursor() as cur:
        cur.execute("DELETE FROM backtest_chunk_queue WHERE run_key <> %s",
                    (run_key,))
        cur.execute(f"TRUNCATE {', '.join(_STG_TABLES)}")


def rows_from_args(run_key: str, args_list: list[tuple],
                   engine: str) -> list[dict]:
    """分片 args 元组（_run_chunk_tasks 同形状）→ 队列行（纯函数，单测锚）。
    两种历史形状：脏路径 6 元组（methods 缺省全方式）；单策略 7 元组
    （methods 单方法元组）。"""
    rows = []
    for seq, a in enumerate(args_list):
        # 形状：(dsn, codes, min_span_days, cutoff_iso, computed_at_iso,
        #        end_ts_iso[, methods])
        rows.append({"run_key": run_key, "seq": seq,
                     "methods": (list(a[6]) if len(a) > 6
                                 else list(DCA_METHODS)),
                     "codes": list(a[1]), "engine": engine,
                     "min_span_days": int(a[2]), "cutoff_iso": a[3],
                     "computed_at_iso": a[4], "end_ts_iso": a[5]})
    return rows


_ENQUEUE_SQL = """
INSERT INTO backtest_chunk_queue
  (run_key, seq, methods, codes, engine, min_span_days,
   cutoff_iso, computed_at_iso, end_ts_iso)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
"""


def enqueue_chunks(conn, run_key: str, rows: list[dict]) -> int:
    """批量入队（run_key 内 seq 递增＝认领顺序＝入参顺序）。"""
    if not rows:
        return 0
    with conn.cursor() as cur:
        cur.executemany(_ENQUEUE_SQL, [
            (r["run_key"], r["seq"], r["methods"], r["codes"], r["engine"],
             r["min_span_days"], r["cutoff_iso"], r["computed_at_iso"],
             r["end_ts_iso"]) for r in rows])
    return len(rows)


# 认领：原子跳过已被他手锁定的行（SKIP LOCKED），engine 等值门控陈旧
# worker；attempts 在认领时累加。认领必须立即提交——消费者持连接计算数十
# 分钟，事务悬挂会阻塞心跳 UPDATE 并让崩溃回滚语义失效。
_CLAIM_SQL = """
UPDATE backtest_chunk_queue SET status = 'running',
  claimed_by = %s, claimed_at = now(), attempts = attempts + 1,
  updated_at = now()
WHERE id = (
  SELECT id FROM backtest_chunk_queue
  WHERE status = 'queued' AND engine = %s
  ORDER BY id
  FOR UPDATE SKIP LOCKED
  LIMIT 1
)
RETURNING id, run_key, seq, methods, codes, engine, min_span_days,
          cutoff_iso, computed_at_iso, end_ts_iso, attempts
"""


def claim_chunk(conn, worker_id: str, engine: str) -> dict | None:
    """认领下一块（引擎版本等值门控）。命中即提交（见 _CLAIM_SQL 注释）；
    无块返回 None（调用方按队列余量决定退出/等待）。"""
    with conn.cursor() as cur:
        cur.execute(_CLAIM_SQL, (worker_id, engine))
        row = cur.fetchone()
    conn.commit()
    if row is None:
        return None
    (cid, run_key, seq, methods, codes, _eng, min_span, cutoff, computed_at,
     end_ts, attempts) = row
    return {"id": cid, "run_key": run_key, "seq": seq,
            "methods": list(methods), "codes": list(codes),
            "engine": _eng, "min_span_days": int(min_span),
            "cutoff_iso": cutoff, "computed_at_iso": computed_at,
            "end_ts_iso": end_ts, "attempts": int(attempts)}


def heartbeat_chunk(conn, chunk_id: int, worker_id: str) -> bool:
    """续心跳（消费者计算期后台线程每 30s 一次；短事务自提交）。"""
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE backtest_chunk_queue SET claimed_at = now(), "
            "updated_at = now() WHERE id = %s AND claimed_by = %s "
            "AND status = 'running'", (chunk_id, worker_id))
        ok = cur.rowcount == 1
    conn.commit()
    return ok


def store_chunk_and_done(conn, run_key: str, chunk_id: int, worker_id: str,
                         tp_rows: list[dict], tp_rounds: list[tuple],
                         timing_rows: list[tuple],
                         risk_rows: list[tuple]) -> bool:
    """计算结果写暂存 + 标块完成——**单事务原子**：崩溃回滚＝块未完成（被
    重派重算）；标完成命中 0 行（块已被重派他手/取消）抛 ChunkLostError
    连同暂存写入一并回滚，晚到结果绝不污染。重试幂等：先 DELETE 本
    chunk_id 旧行（重派同 chunk_id 复算场景 last-writer-win，内容逐位一致）。"""
    with conn.transaction():
        with conn.cursor() as cur:
            for table in _STG_TABLES:
                cur.execute(f"DELETE FROM {table} WHERE chunk_id = %s",
                            (chunk_id,))
            if tp_rows:
                cols = ", ".join(["run_key", "chunk_id"] + list(_TP_COLS))
                marks = ", ".join(["%s"] * (2 + len(_TP_COLS)))
                cur.executemany(
                    f"INSERT INTO fund_dca_tp_result_stg ({cols}) "
                    f"VALUES ({marks})",
                    [(run_key, chunk_id) + tuple(r[c] for c in _TP_COLS)
                     for r in tp_rows])
            if tp_rounds:
                cols = ", ".join(["run_key", "chunk_id"]
                                 + list(_TP_ROUNDS_COLS))
                marks = ", ".join(["%s"] * (2 + len(_TP_ROUNDS_COLS)))
                cur.executemany(
                    f"INSERT INTO fund_dca_tp_rounds_stg ({cols}) "
                    f"VALUES ({marks})",
                    [(run_key, chunk_id) + tuple(r) for r in tp_rounds])
            if timing_rows:
                cols = ", ".join(["run_key", "chunk_id"] + list(_TIMING_COLS))
                marks = ", ".join(["%s"] * (2 + len(_TIMING_COLS)))
                cur.executemany(
                    f"INSERT INTO fund_dip_timing_stg ({cols}) "
                    f"VALUES ({marks})",
                    [(run_key, chunk_id) + tuple(r) for r in timing_rows])
            if risk_rows:
                cols = ", ".join(["run_key", "chunk_id"] + list(_RISK_COLS))
                marks = ", ".join(["%s"] * (2 + len(_RISK_COLS)))
                cur.executemany(
                    f"INSERT INTO fund_risk_metrics_stg ({cols}) "
                    f"VALUES ({marks})",
                    [(run_key, chunk_id) + tuple(r) for r in risk_rows])
            cur.execute(
                "UPDATE backtest_chunk_queue SET status = 'done', "
                "error = NULL, updated_at = now() "
                "WHERE id = %s AND claimed_by = %s AND status = 'running'",
                (chunk_id, worker_id))
            if cur.rowcount != 1:
                raise ChunkLostError(
                    f"chunk {chunk_id} 已不归 {worker_id}（重派/取消），"
                    f"暂存写入回滚")
    return True


def mark_chunk_failed(conn, chunk_id: int, worker_id: str, attempts: int,
                      error: str) -> bool:
    """块失败落状态（短事务自提交）：attempts < 上限 → 回队列重派（瞬态
    故障——ZeroTier 网络抖动/单块脏数据不该拖死整场，2026-12-02 四轮金丝雀
    实证 mdc 单连接超时即全场取消的教训）；≥上限 → 终败（协调者据此中止
    本方法）。命中 0 行＝块已易主，返回 False——失败归属新认领者，本
    worker 不计数。"""
    requeue = attempts < max_attempts()
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE backtest_chunk_queue SET status = %s, claimed_by = NULL,"
            " claimed_at = NULL, error = %s, updated_at = now() "
            "WHERE id = %s AND claimed_by = %s AND status = 'running'",
            ('queued' if requeue else 'failed',
             ('requeued after failure: ' if requeue else '') + error[:400],
             chunk_id, worker_id))
        ok = cur.rowcount == 1
    conn.commit()
    return ok


# 过期重派：claimed_at 超时的 running 块按 attempts 分流——未超上限回队列
# （他人可再领），超上限终败（协调者据此中止本方法，不合并）。心跳由消费
# 方后台线程维持；本语句幂等可反复调。
_REQUEUE_STALE_SQL = """
UPDATE backtest_chunk_queue q SET
  status    = CASE WHEN s.attempts >= %s THEN 'failed' ELSE 'queued' END,
  claimed_by = NULL,
  claimed_at = NULL,
  error      = CASE WHEN s.attempts >= %s
                    THEN 'heartbeat timeout (attempts exhausted)'
                    ELSE NULL END,
  updated_at = now()
FROM (
  SELECT id, attempts FROM backtest_chunk_queue
  WHERE run_key = %s AND status = 'running'
    AND claimed_at < now() - make_interval(secs => %s)
) s
WHERE q.id = s.id
RETURNING q.status
"""


def requeue_stale(conn, run_key: str) -> dict:
    """重派失联块，返回 {"requeued": n, "failed": m}。事务由调用方提交。"""
    with conn.cursor() as cur:
        cur.execute(_REQUEUE_STALE_SQL,
                    (max_attempts(), max_attempts(), run_key,
                     stale_seconds()))
        counts = {"requeued": 0, "failed": 0}
        for (status,) in cur.fetchall():
            counts["requeued" if status == "queued" else "failed"] += 1
    return counts


_QUEUE_SUMMARY_SQL = """
SELECT status, count(*), coalesce(sum(cardinality(codes)), 0)
FROM backtest_chunk_queue
WHERE {where}
GROUP BY status
"""


def queue_summary(conn, run_key: str | None = None,
                  engine: str | None = None) -> dict[str, tuple[int, int]]:
    """队列状态汇总：{status: (块数, 基金数)}。run_key 与 engine 至少给一个
    （run_key=协调者查本 run；engine=消费者判定「全局无活可干」退出时机）。"""
    conds, params = [], []
    if run_key is not None:
        conds.append("run_key = %s")
        params.append(run_key)
    if engine is not None:
        conds.append("engine = %s")
        params.append(engine)
    if not conds:
        raise ValueError("run_key 与 engine 至少提供一个")
    out: dict[str, tuple[int, int]] = {}
    with conn.cursor() as cur:
        cur.execute(_QUEUE_SUMMARY_SQL.format(where=" AND ".join(conds)),
                    params)
        for status, n, funds in cur.fetchall():
            out[str(status)] = (int(n), int(funds))
    return out


def cancel_run(conn, run_key: str) -> int:
    """取消 run 未完成块（终败传播；done 行保留供汇总）。事务由调用方
    提交。"""
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE backtest_chunk_queue SET status = 'canceled', "
            "updated_at = now() WHERE run_key = %s "
            "AND status IN ('queued', 'running')", (run_key,))
        n = cur.rowcount
    return n


# ===== 协调者：暂存合并（与 dca_store.merge_* 逐语义对齐的暂存数据源版） =====
# 合并仍在调用方的「每方法/每次日更单事务」内执行：DELETE 域内旧行 +
# INSERT SELECT 暂存——读侧原子切换、中断夜无合并无盖戳，与本地路径
# （executemany 版）外部可见行为逐位一致；差别仅在行的来源从进程内存变为
# 服务端暂存表（百万行级轮次不再过协调者内存/网络）。

_STG_RESULT_COLS_SQL = ", ".join(_TP_COLS)


def merge_tp_rows_method_stg(conn, run_key: str, method: str) -> int:
    """单策略结果按 method 域替换（暂存数据源版，对应
    dca_store.merge_tp_rows_method）。不触 meta。事务由调用方提交。"""
    with conn.cursor() as cur:
        cur.execute("DELETE FROM fund_dca_tp_result WHERE method = %s",
                    (method,))
        cur.execute(
            f"INSERT INTO fund_dca_tp_result ({_STG_RESULT_COLS_SQL}) "
            f"SELECT {_STG_RESULT_COLS_SQL} FROM fund_dca_tp_result_stg "
            "WHERE run_key = %s AND method = %s", (run_key, method))
        n = cur.rowcount
    return n


def merge_tp_rounds_method_stg(conn, run_key: str, method: str) -> int:
    """单策略轮次按 method 域替换 + method 域间隔汇总重算（暂存数据源版，
    对应 dca_store.merge_tp_rounds_method）。事务由调用方提交。"""
    cols = ", ".join(_TP_ROUNDS_COLS)
    with conn.cursor() as cur:
        cur.execute("DELETE FROM fund_dca_tp_rounds WHERE method = %s",
                    (method,))
        cur.execute(
            f"INSERT INTO fund_dca_tp_rounds ({cols}) SELECT {cols} "
            "FROM fund_dca_tp_rounds_stg WHERE run_key = %s AND method = %s",
            (run_key, method))
        n = cur.rowcount
        cur.execute(_RESET_GAP_TP_METHOD, (method,))
        cur.execute(_APPLY_GAP_TP_METHOD, (method,))
    return n


def stg_stats(conn, run_key: str, method: str | None = None) -> dict:
    """暂存区汇总（协调者合并前取数）：results/rounds/timing/risk 行数与
    window_end（=stg 结果 max(full_end)，与本地路径「行集 max full_end」
    同源同值——调度器据此派生 alive cutoff 走既有 refresh_alive_method）。
    method 给定时限定单方法域（分阶段路径；timing/risk 暂存表无 method
    列，恒按 run 域汇总——分阶段路径仅 amount 班次产出，run 域=方法域），
    None 汇总整个 run（脏路径）。事务由调用方提交。"""
    method_cond = " AND method = %s" if method else ""
    params_m = (run_key, method) if method else (run_key,)
    out: dict = {}
    with conn.cursor() as cur:
        for key, sql, params in (
                ("results", "SELECT count(*) FROM fund_dca_tp_result_stg "
                            "WHERE run_key = %s" + method_cond, params_m),
                ("rounds", "SELECT count(*) FROM fund_dca_tp_rounds_stg "
                           "WHERE run_key = %s" + method_cond, params_m),
                ("timing", "SELECT count(*) FROM fund_dip_timing_stg "
                           "WHERE run_key = %s", (run_key,)),
                ("risk", "SELECT count(*) FROM fund_risk_metrics_stg "
                         "WHERE run_key = %s", (run_key,)),
                ("window_end", "SELECT max(full_end) FROM "
                               "fund_dca_tp_result_stg WHERE run_key = %s"
                               + method_cond, params_m)):
            cur.execute(sql, params)
            out[key] = cur.fetchone()[0]
    out["window_end"] = (str(out["window_end"])
                         if out.get("window_end") is not None else None)
    return out


def merge_timing_stg(conn, run_key: str, *, computed_at) -> int:
    """时机表暂存合并（对应 dca_store.merge_timing）：①清理已不在市行
    ②upsert 暂存行（ON CONFLICT 幂等，见 _TIMING_ON_CONFLICT_SQL 注释）
    ③保留行 computed_at 统一刷。须在 refresh_alive 之后调用。事务由调用方
    提交。"""
    cols = ", ".join(_TIMING_COLS)
    with conn.cursor() as cur:
        cur.execute("DELETE FROM fund_dip_timing t WHERE NOT EXISTS ("
                    "SELECT 1 FROM fund_dca_tp_result r "
                    "WHERE r.code = t.code AND r.alive)")
        cur.execute(
            f"INSERT INTO fund_dip_timing ({cols}) SELECT {cols} "
            f"FROM fund_dip_timing_stg WHERE run_key = %s "
            + _TIMING_ON_CONFLICT_SQL, (run_key,))
        n = cur.rowcount
        cur.execute("UPDATE fund_dip_timing SET computed_at = %s",
                    (computed_at,))
    return n


def merge_risk_stg(conn, run_key: str) -> int:
    """波动指标暂存合并（对应 dca_store.merge_risk）：DELETE 暂存涉及的
    code 域 + INSERT SELECT + 全表横截面分位回填。事务由调用方提交。"""
    cols = ", ".join(_RISK_COLS)
    with conn.cursor() as cur:
        cur.execute(
            "DELETE FROM fund_risk_metrics WHERE code IN "
            "(SELECT code FROM fund_risk_metrics_stg WHERE run_key = %s)",
            (run_key,))
        cur.execute(
            f"INSERT INTO fund_risk_metrics ({cols}) SELECT {cols} "
            "FROM fund_risk_metrics_stg WHERE run_key = %s", (run_key,))
        n = cur.rowcount
        cur.execute(_RISK_SCORE_BACKFILL)
    return n


# ===== 日更脏路径：按 code 范围的暂存合并 =====


def merge_tp_rows_stg(conn, run_key: str, codes: list[str], *,
                      fund_count: int, params: dict | None = None) -> int:
    """多阈值结果按 code 范围替换 + meta upsert（暂存数据源版，对应
    dca_store.merge_tp_rows）。事务由调用方提交。"""
    arr = "{" + ",".join(codes) + "}"
    with conn.cursor() as cur:
        if codes:
            cur.execute("DELETE FROM fund_dca_tp_result WHERE code = ANY(%s)",
                        (arr,))
        cur.execute(
            f"INSERT INTO fund_dca_tp_result ({_STG_RESULT_COLS_SQL}) "
            f"SELECT {_STG_RESULT_COLS_SQL} FROM fund_dca_tp_result_stg "
            "WHERE run_key = %s", (run_key,))
        n = cur.rowcount
        cur.execute(_TP_META_UPSERT,
                    (fund_count, json.dumps(params or {}, ensure_ascii=False)))
    return n


def merge_tp_rounds_stg(conn, run_key: str, codes: list[str]) -> int:
    """多阈值轮次按 code 范围替换 + 范围内基金间隔汇总重算（暂存数据源版，
    对应 dca_store.merge_tp_rounds）。事务由调用方提交。"""
    cols = ", ".join(_TP_ROUNDS_COLS)
    arr = "{" + ",".join(codes) + "}"
    with conn.cursor() as cur:
        if codes:
            cur.execute("DELETE FROM fund_dca_tp_rounds WHERE code = ANY(%s)",
                        (arr,))
        cur.execute(
            f"INSERT INTO fund_dca_tp_rounds ({cols}) SELECT {cols} "
            "FROM fund_dca_tp_rounds_stg WHERE run_key = %s", (run_key,))
        n = cur.rowcount
        cur.execute(_RESET_GAP_TP_CODED, (arr,))
        cur.execute(_APPLY_GAP_TP_CODED, (arr,))
    return n
