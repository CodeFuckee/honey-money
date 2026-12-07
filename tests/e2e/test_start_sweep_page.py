"""任意起点胜率页 E2E：mock /api/funds/dca/start-sweep（静态快照通道）。

用例表：
- E2E-532 P0（2026-12-07 热力图全红修复）：页面渲染 + 热力图
  visualMap.dimension === 2（多维 value [x,y,胜率%,n,med_xirr] 下缺省取
  最后一维 med_xirr 曾致整图全红）+ 灰格 n<300 过滤生效 + 最惨起点榜
  行数（4 档 × 前 3）。
- E2E-533 接口 down：status=down → 降级提示卡片，不渲染图表。

运行：python -m pytest tests/e2e/test_start_sweep_page.py
"""

import json

import pytest
from playwright.sync_api import expect

# 桩形状取自真实数据：起点 × 4 档；win_rate 有红（0.35）/橙（0.55）/
# 绿（0.90）三档色，末行 n<300 验证灰格过滤（2026-12-07 真库形状）
_STARTS = [(2018, m) for m in range(1, 7)]
_WR = {1: 0.35, 3: 0.55, 5: 0.65, 10: 0.90}


def _cell(ym, h, n=5000, wr=None):
    wr = _WR[h] if wr is None else wr
    return {"start_ym": ym, "h": h, "n": n, "win_rate": wr,
            "med_xirr": 0.03, "p25_xirr": -0.01, "p75_xirr": 0.07,
            "med_pr": 0.12}


SWEEP_BODY = {
    "status": "up",
    "meta": {"fund_count": 15508, "row_count": 1796000, "params": {
        "fee": "nom", "amount": 1000.0, "data_end": "2026-12-04",
        "gray_min": 300, "horizons": [1, 3, 5, 10],
        "universe": {"alive": 15538, "backtested": 15508}},
        "generated_at": "2026-12-07T10:00:00"},
    "cells": [_cell(y * 100 + m, h) for (y, m) in _STARTS
              for h in (1, 3, 5, 10)]
    + [_cell(200109, 1, n=100, wr=1.0)],          # n<300：灰格应被滤掉
    "curve": [{"h": h, "n": 30000, "win_rate": _WR[h],
               "med_xirr": 0.04, "med_pr": 0.15}
              for h in (1, 3, 5, 10)],
}


@pytest.fixture
def mock_sweep(page):
    def handler(route):
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps(SWEEP_BODY))
    page.route("**/api/funds/dca/start-sweep*", handler)


def _open(page, frontend_port):
    page.goto(f"http://127.0.0.1:{frontend_port}/data/start-sweep")
    page.wait_for_load_state("networkidle")


class TestStartSweepPage:

    def test_heatmap_visualmap_dimension(self, servers, page, mock_sweep):
        """E2E-532 P0：热力图渲染 + visualMap.dimension===2（全红 bug
        防回归锚——缺省映射最后一维 med_xirr 曾致整图钳红）+ 灰格过滤
        + 最惨起点榜 4 档 × 前 3。"""
        _, frontend_port = servers
        _open(page, frontend_port)
        expect(page.locator(".ss-head").first).to_contain_text("胜率热力图")
        heat = page.evaluate(
            "window.__startSweepHeat && window.__startSweepHeat.getOption()")
        assert heat, "热力图实例钩子缺失（renderCharts 未执行）"
        # 核心：颜色映射必须指向第 3 维（胜率%），而非缺省最后一维
        assert heat["visualMap"][0]["dimension"] == 2
        data = heat["series"][0]["data"]
        assert len(data) == 24, "灰格（n<300）未过滤：上色格数应为 6 起点×4 档"
        # 悬停值第 3 维 = 胜率百分数（0~100 量纲，与 visualMap 刻度一致）
        assert all(0 <= d["value"][2] <= 100 for d in data)
        # 最惨起点榜：4 个持有档各前 3 = 12 行
        expect(page.locator("table tbody tr")).to_have_count(12)

    def test_api_down_degrades(self, servers, page):
        """E2E-533：接口 down → 降级提示卡片，图表区不渲染。"""
        _, frontend_port = servers

        def handler(route):
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"status": "down",
                                           "detail": "数据尚未生成"}))
        page.route("**/api/funds/dca/start-sweep*", handler)
        _open(page, frontend_port)
        expect(page.locator(".ss-note").first).to_contain_text("数据尚未生成")
        assert page.evaluate("window.__startSweepHeat == null")
