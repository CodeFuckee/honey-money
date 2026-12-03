"""BOLL 梯度回测 API：页面「启动全市场回测 / 回看 / 明细 / 单股复盘」后端。

POST   /api/boll-ladder/runs                  创建任务（非法方案 400；已有 running 409）
GET    /api/boll-ladder/defaults              默认参数与 6 组方案（前端初始化）
GET    /api/boll-ladder/runs                  历史 run 列表（回看）
GET    /api/boll-ladder/runs/{id}             run 详情（进度 + 方案聚合表）
GET    /api/boll-ladder/runs/{id}/rows        方案×个股明细分页（排序白名单/搜索/退市过滤）
GET    /api/boll-ladder/runs/{id}/stock/{code}  单股复盘（按 run 参数现算 K 线/BOLL/事件）
POST   /api/boll-ladder/runs/{id}/cancel      取消
GET    /api/boll-ladder/runs/{id}/export      CSV 导出（按方案）

store 调用一律经 `bl.` 模块属性访问（测试 monkeypatch 接缝，同 backtest_full_api）。
降级约定：列表/详情 PG 不可达 → 200 + status=down（同 /api/infra）。
"""

from typing import Literal

from fastapi import FastAPI, HTTPException, Query, Response
from pydantic import BaseModel, Field, field_validator

from . import boll_ladder as bl
from . import config


class SchemeIn(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    name: str = Field(default="", max_length=64)
    w_low1: float = Field(ge=0, le=1)
    w_low2: float = Field(ge=0, le=1)
    w_mid: float = Field(ge=0, le=1)


class BollLadderIn(BaseModel):
    range: Literal["1y", "3y", "5y", "all"] = "3y"
    window: int = Field(default=20, ge=2, le=250)
    alpha: float = Field(default=2.0, ge=0.1, le=10)
    drop_step_pct: float = Field(default=0.05, ge=0.01, le=0.5)
    stop_loss_pct: float = Field(default=0.0, ge=0, le=0.9)
    exec_mode: Literal["close", "next_open"] = "next_open"
    commission: float = Field(default=2.5e-4, ge=0, le=0.01)
    sell_tax: float = Field(default=5e-4, ge=0, le=0.01)
    adjust: bool = True
    filters: dict = Field(default_factory=dict)
    schemes: list[SchemeIn] = Field(default_factory=list)

    @field_validator("filters")
    @classmethod
    def _filters_json_safe(cls, v):
        return {k: val for k, val in (v or {}).items() if val is not None}


def register_boll_ladder_routes(app: FastAPI) -> None:
    @app.get("/api/boll-ladder/defaults")
    def boll_defaults():
        """默认参数与方案（前端初始化数据源，常量直出零 IO）。"""
        return {
            "range": "3y", "window": 20, "alpha": 2.0,
            "drop_step_pct": 0.05, "stop_loss_pct": 0.0,
            "exec_mode": "next_open",
            "commission": 2.5e-4, "sell_tax": 5e-4, "adjust": True,
            "filters": bl.DEFAULT_FILTERS, "schemes": bl.DEFAULT_SCHEMES,
        }

    @app.post("/api/boll-ladder/runs")
    async def create_boll_run(body: BollLadderIn):
        try:
            schemes = bl.validate_schemes(
                [s.model_dump() for s in body.schemes]
                if body.schemes else bl.DEFAULT_SCHEMES)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        if bl.has_running_run():
            raise HTTPException(409, "已有 BOLL 梯度回测任务在运行，请等待完成或取消")
        spec = {
            "range": body.range, "window": body.window, "alpha": body.alpha,
            "drop_step_pct": body.drop_step_pct,
            "stop_loss_pct": body.stop_loss_pct,
            "exec_mode": body.exec_mode,
            "commission": body.commission, "sell_tax": body.sell_tax,
            "adjust": body.adjust,
            "filters": {**bl.DEFAULT_FILTERS, **body.filters},
            "schemes": schemes,
        }
        run_id = bl.create_run(spec)
        bl.start_run_job(run_id, spec)
        return {"run_id": run_id}

    @app.get("/api/boll-ladder/runs")
    def boll_runs():
        try:
            return {"status": "ok", "runs": bl.list_runs()}
        except Exception as exc:                    # PG 不可达：降级而非 5xx
            return {"status": "down",
                    "detail": f"{type(exc).__name__}: {str(exc)[:120]}",
                    "runs": []}

    @app.get("/api/boll-ladder/runs/{run_id}")
    def boll_run_detail(run_id: int):
        try:
            run = bl.get_run(run_id)
        except Exception as exc:
            return {"status": "down",
                    "detail": f"{type(exc).__name__}: {str(exc)[:120]}"}
        if run is None:
            raise HTTPException(404, "任务不存在")
        run["summaries"] = bl.get_summaries(run_id)
        return run

    @app.get("/api/boll-ladder/runs/{run_id}/rows")
    def boll_run_rows(run_id: int, scheme: str = Query(min_length=1),
                      sort: str = "total_return", desc: bool = True,
                      page: int = 0, size: int = Query(default=50, ge=1, le=200),
                      delisted: str = Query(default="all"), q: str = ""):
        if bl.get_run(run_id) is None:
            raise HTTPException(404, "任务不存在")
        if sort not in bl.SORTABLE:
            sort = "total_return"               # 白名单外静默回落防注入
        if delisted not in bl.DELISTED_MODES:
            delisted = "all"
        return bl.get_rows(run_id, scheme, sort, desc, page, size,
                           delisted, q.strip())

    @app.get("/api/boll-ladder/runs/{run_id}/stock/{code}")
    def boll_stock_detail(run_id: int, code: str,
                          scheme: str = Query(min_length=1)):
        try:
            detail = bl.stock_detail(run_id, code.strip(), scheme)
        except Exception as exc:
            return {"status": "down",
                    "detail": f"{type(exc).__name__}: {str(exc)[:120]}"}
        if detail is None:
            raise HTTPException(404, "任务/方案/行情不存在")
        return detail

    @app.post("/api/boll-ladder/runs/{run_id}/cancel")
    def boll_run_cancel(run_id: int):
        if bl.get_run(run_id) is None:
            raise HTTPException(404, "任务不存在")
        bl.request_cancel(run_id)
        return {"ok": True}

    @app.get("/api/boll-ladder/runs/{run_id}/export")
    def boll_run_export(run_id: int, scheme: str = Query(min_length=1)):
        if bl.get_run(run_id) is None:
            raise HTTPException(404, "任务不存在")
        csv_text = bl.export_csv(run_id, scheme)
        return Response(
            content="\ufeff" + csv_text,          # BOM：Excel 直开不乱码
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition":
                     f"attachment; filename=boll_ladder_run{run_id}_{scheme}.csv"})
