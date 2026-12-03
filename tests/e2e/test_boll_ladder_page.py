"""BOLL 梯度回测页 E2E：mock 页面 API（启动/进度/对比/明细/复盘/历史/取消）。

覆盖（确认门 1 用例表 2026-12-03）：
- E2E-BL-001 P0 页面加载渲染默认参数与 6 组方案
- E2E-BL-002 P0 启动回测→POST 契约→进度轮询→完成对比表
- E2E-BL-003 P0 方案对比表指标列与最优高亮
- E2E-BL-004 P0 个股明细：方案切换/搜索/退市/排序/分页请求契约
- E2E-BL-005 P1 单股复盘弹窗（指标卡+图+轮次）
- E2E-BL-006 P1 历史任务下拉回看
- E2E-BL-007 P1 运行中取消→终态文案
- E2E-BL-008 P2 方案权重校验拦截与恢复
- E2E-BL-009 P1 深链接 ?run= 恢复 + 侧栏入口 + 旧流程回归
- E2E-BL-010 P2 runs 列表 PG 不可达降级不崩

真实计算正确性由 backend/tests/test_boll_ladder.py（30 例）覆盖；
本文件只测用户可见行为与前后端请求契约，与 test_full_backtest.py 同款模式。
"""

import json
import re

import pytest
from playwright.sync_api import expect

FILTERS = {"exclude_st": True, "min_bars": 60, "include_delisted": True,
           "min_market_cap": 0.0, "max_market_cap": 0.0, "max_lot_cost": 0.0}
DEFAULT_SCHEMES = [
    {"id": "low_only", "name": "纯下轨 100%（基线）", "w_low1": 1.0, "w_low2": 0.0, "w_mid": 0.0},
    {"id": "mid_only", "name": "纯中轨突破 100%（基线）", "w_low1": 0.0, "w_low2": 0.0, "w_mid": 1.0},
    {"id": "low70_mid30", "name": "偏抄底 70/30", "w_low1": 0.7, "w_low2": 0.0, "w_mid": 0.3},
    {"id": "low50_mid50", "name": "均衡 50/50", "w_low1": 0.5, "w_low2": 0.0, "w_mid": 0.5},
    {"id": "low30_mid70", "name": "偏突破 30/70", "w_low1": 0.3, "w_low2": 0.0, "w_mid": 0.7},
    {"id": "low20_20_mid60", "name": "两梯抄底 20+20 + 中轨 60", "w_low1": 0.2, "w_low2": 0.2, "w_mid": 0.6},
]
DEFAULTS = {"range": "3y", "window": 20, "alpha": 2.0, "drop_step_pct": 0.05,
            "stop_loss_pct": 0.0, "exec_mode": "next_open",
            "commission": 2.5e-4, "sell_tax": 5e-4, "adjust": True,
            "filters": FILTERS, "schemes": DEFAULT_SCHEMES}


def _summary(sid, name, *, ev=0.01, win=0.5, plr=1.4, ret=0.08, mdd=0.22,
             vol=0.28, sharpe=0.35, calmar=0.4, rounds=3200, hold=18.0,
             stop=0.05, expo=0.31):
    return {
        "scheme_id": sid, "scheme_name": name,
        "w_low1": DEFAULT_SCHEMES[[s["id"] for s in DEFAULT_SCHEMES]
                                  .index(sid)]["w_low1"] if sid in
                 [s["id"] for s in DEFAULT_SCHEMES] else 0.5,
        "w_low2": 0.0, "w_mid": 0.5,
        "stock_count": 5234, "total_rounds": rounds,
        "expectancy": ev, "win_rate": win,
        "avg_win": 0.06, "avg_loss": 0.04, "profit_loss_ratio": plr,
        "median_round_return": 0.005, "avg_hold_days": hold,
        "stop_loss_ratio": stop,
        "mean_total_return": ret, "median_total_return": ret * 0.8,
        "p25_total_return": ret - 0.1, "p75_total_return": ret + 0.12,
        "positive_stock_pct": 0.52, "beat_buyhold_pct": 0.49,
        "mean_annual_return": ret * 0.6, "median_annual_return": ret * 0.5,
        "mean_volatility": vol, "median_volatility": vol * 0.95,
        "mean_downside_vol": vol * 0.6,
        "mean_max_drawdown": mdd, "median_max_drawdown": mdd * 0.9,
        "p90_max_drawdown": mdd + 0.1, "median_max_dd_days": 24.0,
        "mean_sharpe": sharpe, "mean_calmar": calmar,
        "mean_exposure": expo,
        "delisted": {"stock_count": 187, "mean_total_return": -0.31,
                     "median_total_return": -0.35, "total_rounds": 96,
                     "win_rate": 0.2},
    }


SUMMARIES = [
    _summary("low_only", "纯下轨 100%（基线）", ev=0.006, ret=0.05, mdd=0.26,
             vol=0.30, sharpe=0.22, calmar=0.2, expo=0.24),
    _summary("mid_only", "纯中轨突破 100%（基线）", ev=0.012, ret=0.11,
             mdd=0.19, vol=0.26, sharpe=0.48, calmar=0.6, expo=0.44),
    _summary("low70_mid30", "偏抄底 70/30", ev=0.009, ret=0.07, mdd=0.24),
    _summary("low50_mid50", "均衡 50/50", ev=0.010, ret=0.09, mdd=0.22),
    _summary("low30_mid70", "偏突破 30/70", ev=0.011, ret=0.10, mdd=0.20),
    _summary("low20_20_mid60", "两梯抄底 20+20 + 中轨 60", ev=0.011,
             ret=0.10, mdd=0.20, hold=22.0),
    # 均衡 50/50 设为期望最优（验证高亮在中间行也能命中）
]
SUMMARIES[3]["expectancy"] = 0.015

RUN_DONE = {
    "id": 7, "range": "3y", "window": 20, "alpha": 2.0,
    "drop_step_pct": 0.05, "stop_loss_pct": 0.0, "exec_mode": "next_open",
    "commission": 2.5e-4, "sell_tax": 5e-4, "adjust": True,
    "filters": FILTERS, "schemes": DEFAULT_SCHEMES, "status": "done",
    "total": 5234, "done": 5234, "failed": 12, "skipped": 33,
    "benchmark": {"stock_count": 5234, "mean_total_return": 0.04,
                  "median_total_return": 0.01, "mean_max_drawdown": 0.35},
    "error": None,
    "created_at": "2026-12-03T10:00:00", "finished_at": "2026-12-03T10:06:00",
}
RUN_RUNNING = {**RUN_DONE, "status": "running", "done": 2100, "failed": 3,
               "skipped": 33, "finished_at": None}
RUN_CANCELED = {**RUN_DONE, "id": 8, "status": "canceled", "done": 2100,
                "finished_at": "2026-12-03T10:02:00"}
RUNS_LIST = [
    {"id": 7, "range": "3y", "window": 20, "alpha": 2.0, "stop_loss_pct": 0.0,
     "exec_mode": "next_open", "schemes": DEFAULT_SCHEMES, "status": "done",
     "total": 5234, "done": 5234, "failed": 12, "skipped": 33, "error": None,
     "created_at": "2026-12-03T10:00:00",
     "finished_at": "2026-12-03T10:06:00"},
]

ROWS = {"total": 108, "rows": [
    {"code": "600519", "name": "贵州茅台", "delisted": False, "status": "ok",
     "total_return": 0.26, "annual_return": 0.08, "volatility": 0.24,
     "downside_vol": 0.15, "max_drawdown": 0.18, "max_dd_days": 21,
     "sharpe": 0.85, "calmar": 0.44, "exposure": 0.31, "rounds_count": 9,
     "win_rate": 0.67, "expectancy": 0.03, "buyhold_return": 0.10,
     "reason": None},
    {"code": "000001", "name": "平安银行", "delisted": False, "status": "ok",
     "total_return": 0.05, "annual_return": 0.02, "volatility": 0.28,
     "downside_vol": 0.18, "max_drawdown": 0.09, "max_dd_days": 12,
     "sharpe": 0.4, "calmar": 0.22, "exposure": 0.28, "rounds_count": 7,
     "win_rate": 0.57, "expectancy": 0.01, "buyhold_return": 0.01,
     "reason": None},
    {"code": "000003", "name": "PT金田Ａ", "delisted": True, "status": "ok",
     "total_return": -0.62, "annual_return": -0.09, "volatility": 0.55,
     "downside_vol": 0.44, "max_drawdown": 0.95, "max_dd_days": 180,
     "sharpe": -0.5, "calmar": -0.1, "exposure": 0.62, "rounds_count": 3,
     "win_rate": 0.0, "expectancy": -0.21, "buyhold_return": -0.62,
     "reason": None},
]}
ROWS_EMPTY = {"total": 0, "rows": []}

STOCK_DETAIL = {
    "code": "600519", "name": "贵州茅台", "scheme_id": "low50_mid50",
    "ohlc": [[f"2024-01-{d:02d}", 10.0 - d * 0.2, 9.9 - d * 0.2]
             for d in range(2, 12)],
    "boll": [[f"2024-01-{d:02d}", 10.0, 10.8, 9.2] for d in range(2, 12)],
    "equity": [[f"2024-01-{d:02d}", 1.0 + d * 0.01] for d in range(2, 12)],
    "drawdown": [[f"2024-01-{d:02d}", -0.01 * d] for d in range(2, 12)],
    "events": [
        {"kind": "low1", "date": "2024-01-04", "price": 9.5, "shares": 5200,
         "cash_after": 50700.0, "position_value": 49400.0},
        {"kind": "mid", "date": "2024-01-07", "price": 9.3, "shares": 2700,
         "cash_after": 25600.0, "position_value": 74520.0},
        {"kind": "sell_upper", "date": "2024-01-11", "price": 8.1,
         "shares": 0, "cash_after": 106800.0, "position_value": 0.0},
    ],
    "rounds_detail": [{"ret": 0.452, "days": 8}],
    "metrics": {"status": "ok", "total_return": 0.068, "annual_return": 0.31,
                "volatility": 0.24, "downside_vol": 0.15,
                "max_drawdown": 0.03, "max_dd_days": 3, "sharpe": 1.2,
                "calmar": 10.3, "exposure": 0.7, "rounds_count": 1,
                "win_rate": 1.0, "expectancy": 0.452,
                "buyhold_return": -0.19, "has_open_position": False},
}


def install_mocks(page, *, runs_list=None, run_states=None, rows_fn=None,
                  post_run_id=7, stock_detail=STOCK_DETAIL):
    """页面 API 全 mock：按路径分发（defaults 也 mock 保证用例自足）。

    run_states：详情端点按序消费的状态列表（耗尽后重复最后一个）——
    驱动「running→done」进度轮询。rows_fn：接受 URLSearchParams 返回行。
    """
    calls = {"post_run": [], "rows": [], "cancel": 0, "detail": 0}
    runs_list = RUNS_LIST if runs_list is None else runs_list
    run_states = [RUN_DONE] if run_states is None else run_states
    detail_counter = {"n": 0}

    def handler(route):
        url = route.request.url
        method = route.request.method
        if method == "GET" and url.endswith("/api/boll-ladder/defaults"):
            return route.fulfill(json=DEFAULTS)
        if method == "GET" and re.search(r"/runs/\d+/stock/", url):
            calls["detail"] += 1
            return route.fulfill(json=stock_detail)
        if method == "GET" and re.search(r"/runs/\d+/rows", url):
            calls["rows"].append(route.request.url)
            body = rows_fn(url) if rows_fn else ROWS
            return route.fulfill(json=body)
        if method == "POST" and re.search(r"/runs/\d+/cancel", url):
            calls["cancel"] += 1
            return route.fulfill(json={"ok": True})
        if method == "GET" and re.search(r"/runs/\d+$", url):
            state = run_states[min(detail_counter["n"], len(run_states) - 1)]
            detail_counter["n"] += 1
            return route.fulfill(json={**state, "summaries": SUMMARIES})
        if method == "GET" and url.endswith("/runs"):
            return route.fulfill(json={"status": "ok", "runs": runs_list})
        if method == "POST" and url.endswith("/runs"):
            calls["post_run"].append(route.request.post_data_json)
            return route.fulfill(json={"run_id": post_run_id})
        return route.fulfill(json={"status": "down", "detail": "unmocked"},
                             status=200)

    page.route(re.compile(r"/api/boll-ladder/"), handler)
    return calls


def open_page(page, frontend_port):
    page.goto(f"http://127.0.0.1:{frontend_port}/data/boll-ladder")
    # 15s：全套跑时前序用例的 3s 轮询/多图渲染会挤占资源，5s 默认偶发超限
    expect(page.get_by_role("heading", name="BOLL 梯度回测")
           ).to_be_visible(timeout=15000)


class TestBollLadderPage:
    def test_e2e_bl_001_defaults_and_schemes_render(self, servers, page):
        """E2E-BL-001 P0 页面加载：默认参数与 6 组方案渲染。"""
        _, frontend_port = servers
        install_mocks(page)
        open_page(page, frontend_port)
        expect(page.locator(".boll-fields label", has_text="回测区间")
               ).to_be_visible()
        expect(page.locator(".boll-scheme-row")).to_have_count(6, timeout=10000)
        expect(page.locator(".boll-scheme-row").first.locator("input")
               .first).to_have_value("纯下轨 100%（基线）")
        expect(page.locator(".boll-scheme-row").nth(5).locator("input")
               .first).to_have_value("两梯抄底 20+20 + 中轨 60")
        expect(page.get_by_role("button", name="启动全市场回测")).to_be_enabled()

    def test_e2e_bl_002_start_progress_done_flow(self, servers, page):
        """E2E-BL-002 P0 启动→POST 契约→进度→完成对比表。"""
        _, frontend_port = servers
        calls = install_mocks(page, run_states=[RUN_RUNNING, RUN_DONE])
        open_page(page, frontend_port)
        page.once("dialog", lambda d: d.accept())
        page.get_by_role("button", name="启动全市场回测").click()
        # POST 契约：6 方案 + 参数
        assert calls["post_run"], "启动 POST 未发生"
        body = calls["post_run"][0]
        assert len(body["schemes"]) == 6
        assert body["window"] == 20 and body["range"] == "3y"
        assert body["exec_mode"] == "next_open"
        assert body["filters"]["include_delisted"] is True
        # 运行中：进度条出现
        expect(page.locator(".boll-progress-fill")).to_be_visible(timeout=8000)
        expect(page.locator(".toolbar", has_text="运行中")).to_be_visible()
        # 轮询至 done（第二次详情返回 done）：对比表出现
        expect(page.get_by_text("方案横向对比")).to_be_visible(timeout=12000)

    def test_e2e_bl_003_comparison_table_and_best_highlight(self, servers, page):
        """E2E-BL-003 P0 对比表指标列 + 最优高亮 + 基准行。"""
        _, frontend_port = servers
        install_mocks(page)
        open_page(page, frontend_port)
        page.locator(".boll-history .p-select").click()
        page.locator(".p-select-option", has_text="#7").first.click()
        expect(page.get_by_text("方案横向对比")).to_be_visible()
        for col in ("单笔期望 EV", "胜率", "盈亏比", "均值最大回撤",
                    "P90 回撤", "卡玛", "仓位利用率"):
            expect(page.locator(f"th", has_text=col).first).to_be_visible()
        # 最优高亮：每列各自取最优（mock 中多列落在不同方案）→ 全表 ≥1 处；
        # 均衡 50/50（期望 0.015 全场最大）所在行必有高亮格
        expect(page.locator(".boll-best").first).to_be_visible()
        best_in_row = page.locator("tr", has_text="均衡 50/50").locator(".boll-best")
        expect(best_in_row.first).to_be_visible()
        # 基准行与退市对照组文案
        expect(page.locator(".boll-benchmark")).to_contain_text("买入持有基准")
        expect(page.locator(".boll-benchmark")).to_contain_text("4.00%")
        expect(page.get_by_text("退市股对照组")).to_be_visible()
        # 期望柱状图 + 收益×回撤×波动散点双图均真实渲染 canvas
        expect(page.locator(".boll-chart canvas")).to_have_count(2)

    def test_e2e_bl_004_rows_contract_scheme_switch_search_sort(self, servers, page):
        """E2E-BL-004 P0 个股明细：方案切换/搜索/退市/排序/分页契约。"""
        _, frontend_port = servers
        calls = install_mocks(page)
        open_page(page, frontend_port)
        page.locator(".boll-history .p-select").click()
        page.locator(".p-select-option", has_text="#7").first.click()
        expect(page.get_by_text("方案横向对比")).to_be_visible()
        # 明细自动加载第一方案（前三行渲染）
        expect(page.locator(".boll-filters")).to_be_visible()
        expect(page.get_by_text("贵州茅台")).to_be_visible()
        # 搜索契约
        page.locator(".boll-filters input").first.fill("茅台")
        page.locator(".boll-filters input").first.press("Enter")
        page.wait_for_timeout(300)
        assert "q=%E8%8C%85%E5%8F%B0" in calls["rows"][-1]
        # 退市过滤契约
        page.locator(".boll-filters .p-select").click()
        page.locator(".p-select-option", has_text="仅退市").click()
        page.wait_for_timeout(300)
        assert "delisted=only" in calls["rows"][-1]
        # 方案切换契约：点对比表「两梯抄底」方案名 → rows 请求切 scheme
        page.locator("button.boll-link", has_text="两梯抄底 20+20 + 中轨 60").click()
        page.wait_for_timeout(300)
        assert "scheme=low20_20_mid60" in calls["rows"][-1]
        # 升序排序契约（run 3 后用户实测回归：desc 空串曾被 FastAPI bool
        # 拒绝 422 →「加载失败 [object Object]」）——点明细表「买入持有」
        # 列头（对比表无此列，避免「总收益」子串误中「均值总收益」）两次：
        # 第一次 asc(desc=0)、第二次 desc(desc=1)，表格始终正常渲染
        page.locator("th", has_text="买入持有").first.click()
        page.wait_for_timeout(400)
        expect(page.locator("tr", has_text="贵州茅台").first).to_be_visible()
        assert "sort=buyhold_return" in calls["rows"][-1]
        assert "desc=0" in calls["rows"][-1]
        page.locator("th", has_text="买入持有").first.click()
        page.wait_for_timeout(400)
        expect(page.locator("tr", has_text="贵州茅台").first).to_be_visible()
        assert "desc=1" in calls["rows"][-1]

    def test_e2e_bl_005_stock_detail_dialog(self, servers, page):
        """E2E-BL-005 P1 单股复盘弹窗：指标卡 + 双图 + 轮次 chip。"""
        _, frontend_port = servers
        calls = install_mocks(page)
        open_page(page, frontend_port)
        page.locator(".boll-history .p-select").click()
        page.locator(".p-select-option", has_text="#7").first.click()
        expect(page.get_by_text("方案横向对比")).to_be_visible()
        page.get_by_role("button", name="复盘").first.click()
        dialog = page.locator(".p-dialog")
        expect(dialog).to_be_visible()
        expect(dialog).to_contain_text("600519 贵州茅台")
        expect(dialog).to_contain_text("轮次 1")
        expect(dialog).to_contain_text("胜率 100.00%")
        # 双图 canvas 就绪 + 数据真实进入渲染配置
        expect(dialog.locator("canvas").first).to_be_visible()
        canvas_n = dialog.locator("canvas").count()
        assert canvas_n >= 2, f"复盘弹窗应至少两张图，实际 {canvas_n}"
        # 轮次 chip：+45.2% · 8天
        expect(dialog.locator(".boll-round-chip").first
               ).to_contain_text("45.2%")
        expect(dialog.locator(".boll-round-chip").first).to_contain_text("8天")
        assert calls["detail"] == 1

    def test_e2e_bl_006_history_dropdown_view(self, servers, page):
        """E2E-BL-006 P1 历史下拉回看已完成任务。"""
        _, frontend_port = servers
        install_mocks(page)
        open_page(page, frontend_port)
        expect(page.locator(".boll-history")).to_be_visible(timeout=10000)
        page.locator(".boll-history .p-select").click()
        page.locator(".p-select-option", has_text="#7").first.click()
        expect(page.get_by_text("方案横向对比")).to_be_visible()
        expect(page.locator(".tag-note").first).to_contain_text("#7")

    def test_e2e_bl_007_cancel_running_task(self, servers, page):
        """E2E-BL-007 P1 运行中取消 → 终态文案。"""
        _, frontend_port = servers
        run_states = [RUN_RUNNING, RUN_CANCELED]   # 首查 running；取消后 canceled
        calls = install_mocks(page, run_states=run_states)
        open_page(page, frontend_port)
        page.once("dialog", lambda d: d.accept())
        page.get_by_role("button", name="启动全市场回测").click()
        expect(page.locator(".boll-progress-fill")).to_be_visible(timeout=8000)
        page.once("dialog", lambda d: d.accept())
        page.get_by_role("button", name="取消任务").click()
        assert calls["cancel"] == 1
        expect(page.get_by_text("任务终态：canceled")).to_be_visible(timeout=8000)

    def test_e2e_bl_008_scheme_weight_validation_blocks_start(self, servers, page):
        """E2E-BL-008 P2 权重和≠1：行内报错 + 启动禁用；改回恢复。"""
        _, frontend_port = servers
        install_mocks(page)
        open_page(page, frontend_port)
        row = page.locator(".boll-scheme-row").first   # 纯下轨 1/0/0
        mid_input = row.locator(".p-inputnumber input").nth(2)
        mid_input.fill("0.3")
        mid_input.press("Tab")
        expect(page.locator(".boll-scheme-err").first
               ).to_contain_text("三档权重之和须为 100%")
        expect(page.get_by_role("button", name="启动全市场回测")
               ).to_be_disabled()
        mid_input.fill("0")
        mid_input.press("Tab")
        expect(page.locator(".boll-scheme-err")).to_have_count(0)
        expect(page.get_by_role("button", name="启动全市场回测")
               ).to_be_enabled()

    def test_e2e_bl_009_deep_link_and_sidebar_regression(self, servers, page):
        """E2E-BL-009 P1 深链接 ?run= 恢复 + 侧栏入口 + 旧流程回归。"""
        _, frontend_port = servers
        install_mocks(page)
        page.goto(f"http://127.0.0.1:{frontend_port}/data/boll-ladder?run=7")
        expect(page.get_by_role("heading", name="BOLL 梯度回测")
               ).to_be_visible()
        expect(page.get_by_text("方案横向对比")).to_be_visible()
        # 侧栏入口存在且「数据」保持 sub-active
        sidebar_btn = page.locator(".sidebar .src-item",
                                   has_text="BOLL 梯度回测")
        expect(sidebar_btn).to_be_visible()
        expect(sidebar_btn).to_have_class(re.compile("active"))
        expect(page.locator(".nav-item.sub-active", has_text="数据")
               ).to_be_visible()
        # 旧流程回归：定投止盈回测页正常打开（PG down 走降级不崩）
        page.get_by_role("button", name="定投止盈回测").click()
        expect(page.get_by_role("heading", name="定投止盈回测")
               ).to_be_visible()

    def test_e2e_bl_010_runs_down_degrades_gracefully(self, servers, page):
        """E2E-BL-010 P2 runs 列表 down：错误文案可见、页面不崩、启动可用。"""
        _, frontend_port = servers

        def handler(route):
            url = route.request.url
            if url.endswith("/api/boll-ladder/defaults"):
                return route.fulfill(json=DEFAULTS)
            if url.endswith("/api/boll-ladder/runs"):
                return route.fulfill(json={"status": "down",
                                           "detail": "RuntimeError: pg down",
                                           "runs": []})
            return route.fulfill(json={"status": "down", "detail": "x"},
                                 status=200)

        page.route(re.compile(r"/api/boll-ladder/"), handler)
        open_page(page, frontend_port)
        expect(page.locator(".boll-error")).to_contain_text("pg down")
        expect(page.get_by_role("button", name="启动全市场回测")
               ).to_be_enabled()