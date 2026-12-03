"""定投止盈回测页·多止盈点对比 E2E：mock /api/funds/dca/tp* 三端点。

用例表（确认门 1：自主开发模式并入最终前端过目，同 test_fund_dca_page 尾注约定）：
- E2E-424 P0 阈值切换主流程：点搜索栏「15%」→ 列表请求 /api/funds/dca/tp?tp=0.15，
  副标题止盈线变 15%，表格渲染 tp 端点行；
- E2E-425 对比区块渲染：八档表格（5%~40%）+ SVG 折线，默认 20% 行高亮；
- E2E-426 对比行点击切换：点「30%」行 → 列表请求 tp=0.30，高亮行转移；
- E2E-427 弹窗阈值跟随：15% 下点行「详情」→ 请求 /api/funds/dca/tp/{code}/rounds
  且带 tp=0.15，弹窗副标题显示止盈线 15%；
- E2E-428 回默认走旧端点：切 15% 再切回 20% → 最后列表请求为 /api/funds/dca
  （旧端点，无 tp 查询参数）；
- E2E-429 深链接：/data/fund-dca?tp=0.25 → 首个列表请求即带 tp=0.25；
- E2E-430 费率口径联动：切「不含费」→ 对比请求带 fee=gross。
- E2E-431 弹窗内档位切换：弹窗按钮组切 15% → tp rounds 请求 + 统计/表跟随，
  页面级阈值不变（弹窗局部状态）；
- E2E-432 全档位止盈点叠加：净值曲线 scatter series 仅含有轮次档位（15%/20%）、
  颜色互不相同（__dcaRoundsChart 钩子断言 option）；
- E2E-433 弹窗总收益率/年化卡：显示当前档位+费率口径的 w10 值，切档位/费率跟随；
- E2E-434 弹窗费率切换：切 gross → rounds 请求带 fee=gross、卡值取原列，
  页面级费率按钮不受波及（弹窗局部状态）。
- E2E-495 统计卡总收益五卡（2026-11-27）：总收益中位/收益 P25/P75/P90/
  总收益为正 按 stats pr_* 渲染；
- E2E-496 对比表总收益四列（2026-11-27）：中位/平均总收益率、中位/平均
  总收益额 按行渲染（额千分位+元）；
- E2E-497 排行表总收益率/总收益额列（2026-11-27）：行值渲染、额=率×投入。
- E2E-498 策略×止盈点总收益额矩阵（2026-11-27 二十六轮）：8 行渲染、格
  中位+平均两行、当前口径格高亮、点格/行头联动切方式与止盈点。
- E2E-499 矩阵最优/最差标注（2026-11-27 二十七轮）：红框最优/绿框最差、
  实线=中位总收益额维度、虚线=平均总收益额维度、双标叠加断言。
- E2E-500 对比表已落袋两列（2026-11-28 二十八轮）：中位/平均已落袋收益
  表头+行值（千分位+元）+ 口径注脚（不含浮盈浮亏、从未止盈记 0）。
- E2E-501 矩阵已落袋行（2026-11-28 二十八轮）：每格第三行落袋中位 +
  悬停 title 含落袋中位/平均。
- E2E-502 弹窗已落袋收益卡（2026-12-01 三十轮）：「最近一次止盈后」卡组
  第五卡，初始 nom·20% 显 4,000 元；弹窗费率切 gross → 5,000 元、档位切
  15% → 4,000 元（随弹窗局部 tp/fee 切换）。
- E2E-503 网关 504 友好文案（2026-12-01 生产事件回归）：排行端点回 504
  HTML 错误页 → 空态显「服务返回异常（HTTP 504…）」而非 SyntaxError 原文。
运行：python -m pytest tests/e2e/test_fund_dca_tp_page.py
"""

import json
import re
from urllib.parse import parse_qs, urlparse

import pytest
from playwright.sync_api import expect

from test_fund_dca_page import LIST_BODY, mock_dca, open_dca

# 多阈值排行行（结构同旧端点 + tp 一列）；mock tp=0.15，端点回显实际 tp
TP_LIST_BODY = {
    "status": "up", "tp": 0.15, "total": 101, "limit": 50, "offset": 0,
    "rows": [
        {"tp": 0.15, "code": "019387", "name": "中欧时代共赢混合发起A1",
         "fund_type": "混合型-偏股", "alive": True, "scale_yi": 1.2,
         "scale_date": "2026-09-30", "age_years": 2.9,
         "w10_start": "2023-11-28", "w10_end": "2026-10-28", "w10_months": 36,
         "w10_rounds": 11, "w10_invested": 36000, "w10_final_value": 42120,
         "w10_profit_rate": 0.17, "w10_xirr": 0.92, "gap_avg_days": 82.1,
         "full_xirr": 0.92, "full_rounds": 11, "full_profit_rate": 0.17,
         "full_invested": 36000,
         "full_months": 36, "dd_current": -0.2712, "days_since_peak": 340,
         "dip_band": "25-30"},
        {"tp": 0.15, "code": "161725", "name": "招商中证白酒指数(LOF)A",
         "fund_type": "指数型-股票", "alive": True, "scale_yi": 209.0,
         "scale_date": "2026-09-30", "age_years": 10.4,
         "w10_start": "2016-10-31", "w10_end": "2026-10-28", "w10_months": 121,
         "w10_rounds": 13, "w10_invested": 121000, "w10_final_value": 114950,
         "w10_profit_rate": -0.05, "w10_xirr": -0.048, "gap_avg_days": None,
         "full_xirr": -0.041, "full_rounds": 13, "full_profit_rate": -0.05,
         "full_invested": 121000,
         "full_months": 138},
    ],
    "stats": {"count": 13557, "p25": 0.03, "median": 0.055, "p75": 0.12,
              "p90": 0.2, "positive_share": 0.86, "take_profit_share": 0.71,
              "amt_p25": 900, "amt_median": 3600, "amt_p75": 9000,
              "amt_p90": 26000, "pr_positive_share": 0.78,
              "invested_median": 36000},
    "meta": {"generated_at": "2026-11-15T02:00:00+00:00", "fund_count": 13557,
             "params": {"amount": 1000, "thresholds": [0.05, 0.1, 0.15, 0.2,
                                                       0.25, 0.3],
                        "window_end": "2026-11-13"}},
}


def _cmp_row(tp: float, med: float) -> dict:
    return {"tp": tp, "count": 8000,
            "median": med, "mean": round(med * 0.95, 4),
            "positive_share": 0.8,
            "success_share": round(0.95 - tp, 4), "avg_rounds": 12.5,
            "avg_gap_days": round(60 + tp * 300, 1),
            "median_profit_rate": round(med + 0.02, 4),
            "mean_profit_rate": round(med + 0.015, 4),
            "median_profit_amt": round(9000 + tp * 40000, 2),
            "mean_profit_amt": round(8800 + tp * 38000, 2),
            "median_realized_amt": round(3000 + tp * 20000, 2),
            "mean_realized_amt": round(2900 + tp * 19000, 2)}


# 六档中位年化：非单调形状（5% 费耗拖累、30% 够不着），折线才有可读性
TP_COMPARE_BODY = {
    "status": "up", "fee": "nom", "equity": True,
    "thresholds": [0.05, 0.1, 0.15, 0.2, 0.25, 0.3, 0.35, 0.4],
    "rows": [_cmp_row(0.05, 0.040), _cmp_row(0.10, 0.055),
             _cmp_row(0.15, 0.065), _cmp_row(0.20, 0.070),
             _cmp_row(0.25, 0.068), _cmp_row(0.30, 0.062),
             _cmp_row(0.35, 0.058), _cmp_row(0.40, 0.050)],
}

# 策略×止盈点 总收益额矩阵（二十六轮）：8 方式 × 8 档，格=中位/平均金额
DCA_METHOD_KEYS = ["amount", "share", "dd_ladder", "dd_ladder_deep",
                   "profit_dd_ladder", "pl_ladder", "pl_ladder_deep",
                   "pl_ladder_stop"]
TP_THRESHOLDS_8 = [0.05, 0.1, 0.15, 0.2, 0.25, 0.3, 0.35, 0.4]


def _mx_cell(tp, i):
    # 平均总收益额反序（5% 列最高 → i=0）：与中位金额最优列（i=7）错开，
    # 使 amount 行首格双标（中位金额最差绿实线 + 平均金额最优红虚线）
    return {"tp": tp, "count": 14000,
            "median_xirr": 0.18 - i * 0.012,
            "mean_xirr": 0.15 - i * 0.01,
            "median_profit_rate": 0.10 + i * 0.01,
            "mean_profit_rate": 0.08 + i * 0.008,
            "median_profit_amt": 5000 + i * 1200,
            "mean_profit_amt": 12000 - i * 1000,
            "median_realized_amt": 2000 + i * 300,
            "mean_realized_amt": 1800 + i * 250}


TP_MATRIX_BODY = {
    "status": "up", "fee": "nom", "source": "snapshot",
    "computed_at": "2026-11-27T12:00:00+00:00",
    "thresholds": TP_THRESHOLDS_8,
    "methods": DCA_METHOD_KEYS,
    "rows": [{"method": m,
              "cells": [_mx_cell(t, i) for i, t in enumerate(TP_THRESHOLDS_8)]}
             for m in DCA_METHOD_KEYS],
}

TP_ROUNDS_BODY = {
    "status": "up", "code": "019387", "fee": "nom", "tp": 0.15,
    "rounds": [
        {"seq": 1, "tp_date": "2024-03-05", "round_days": 68, "gap_days": 68,
         "profit": 0.163, "tp_nav": 1.163, "invested": 3000.0,
         "sub_fee": 4.43, "redeem_fee": 15.0, "net_profit": 460.2},
    ],
    "totals": {"rounds": 1, "invested": 3000.0, "net_profit": 460.2,
               "sub_fee": 4.43, "redeem_fee": 15.0},
}

# 20% 档独立形状（日期/轮次不同，供多档位叠加与切换断言区分）
TP_ROUNDS_20_BODY = {
    "status": "up", "code": "019387", "fee": "nom", "tp": 0.20,
    "rounds": [
        {"seq": 1, "tp_date": "2024-06-20", "round_days": 171, "gap_days": 171,
         "profit": 0.243, "tp_nav": 1.243, "invested": 6000.0,
         "sub_fee": 8.86, "redeem_fee": 30.0, "net_profit": 1420.4},
    ],
    "totals": {"rounds": 1, "invested": 6000.0, "net_profit": 1420.4,
               "sub_fee": 8.86, "redeem_fee": 30.0},
}

_EMPTY_ROUNDS = {"rounds": 0, "invested": 0, "net_profit": 0,
                 "sub_fee": 0, "redeem_fee": 0}


def _rounds_body_for(tp: float) -> dict:
    """按 tp 返回独立形状：15%/20% 各有 1 轮（多档位叠加断言），其余档空。"""
    if tp == 0.15:
        return TP_ROUNDS_BODY
    if tp == 0.20:
        return TP_ROUNDS_20_BODY
    return {"status": "up", "code": "019387", "fee": "nom", "tp": tp,
            "rounds": [], "totals": dict(_EMPTY_ROUNDS)}
# 单基金全阈值汇总（十七轮：w10 指标退役；三十轮补已落袋三键——gross
# 1000+tp×20000 / disc 900+tp×18000 / nom 800+tp×16000，各档互异可辨切换）
TP_SUMMARY_BODY = {
    "status": "up", "code": "019387",
    "rows": [
        {"tp": 0.05, "full_realized": 2000.0,
         "full_realized_disc": 1800.0, "full_realized_nom": 1600.0},
        {"tp": 0.10, "full_realized": 3000.0,
         "full_realized_disc": 2700.0, "full_realized_nom": 2400.0},
        {"tp": 0.15, "full_realized": 4000.0,
         "full_realized_disc": 3600.0, "full_realized_nom": 3200.0},
        {"tp": 0.20, "full_realized": 5000.0,
         "full_realized_disc": 4500.0, "full_realized_nom": 4000.0},
        {"tp": 0.25, "full_realized": 6000.0,
         "full_realized_disc": 5400.0, "full_realized_nom": 4800.0},
    ],
}
@pytest.fixture
def mock_tp(page):
    """mock /api/funds/dca/tp*（排行/对比/轮次三端点，记录请求 URL 供参数断言）。

    需在 mock_dca 之后注册：Playwright 后注册者优先匹配，tp URL 不会漏进
    旧端点桩（stub 的 dca* 通配同样盖到 tp 路径）。"""
    calls = []

    def handler(route):
        url = route.request.url
        calls.append(url)
        qs = parse_qs(urlparse(url).query)
        if re.search(r"/api/funds/dca/tp/[^/?]+/summary", url):
            body = {**TP_SUMMARY_BODY,
                    "rows": [{**r, "age_years": 10.4}
                             for r in TP_SUMMARY_BODY["rows"]]}
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(body))
        elif "/api/funds/dca/tp/compare" in url:
            body = {**TP_COMPARE_BODY,
                    "fee": (qs.get("fee") or ["nom"])[0]}
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(body))
        elif "/api/funds/dca/tp/matrix" in url:
            body = {**TP_MATRIX_BODY,
                    "fee": (qs.get("fee") or ["nom"])[0]}
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(body))
        elif re.search(r"/api/funds/dca/tp/[^/?]+/rounds", url):
            body = _rounds_body_for(float((qs.get("tp") or ["0.2"])[0]))
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(body))
        else:
            body = {**TP_LIST_BODY,
                    "tp": float((qs.get("tp") or ["0.2"])[0])}
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(body))

    page.route("**/api/funds/dca/tp**", handler)
    return calls


@pytest.fixture
def mock_rounds_navs(page):
    """弹窗依赖：轮次明细旧端点放行（mock_tp 已盖 tp 轮次）+ 净值曲线两桩。"""
    page.route("**/api/funds/dca/019387/rounds*", lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps({
            "status": "up", "code": "019387", "fee": "nom", "rounds": [],
            "totals": {"rounds": 0, "invested": 0, "net_profit": 0,
                       "sub_fee": 0, "redeem_fee": 0}})))
    page.route("**/api/funds/019387/navs*", lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps({
            "status": "up", "code": "019387", "navs": [
                {"date": "2023-11-28", "unit_nav": 1.0, "accum_nav": 1.0,
                 "pct_chg": 0, "unit_money": None, "source": "fund_em"},
                {"date": "2024-03-05", "unit_nav": 1.163, "accum_nav": 1.163,
                 "pct_chg": 1.0, "unit_money": None, "source": "fund_em"},
                {"date": "2024-06-20", "unit_nav": 1.243, "accum_nav": 1.243,
                 "pct_chg": 1.0, "unit_money": None, "source": "fund_em"},
                {"date": "2026-10-28", "unit_nav": 1.1, "accum_nav": 1.1,
                 "pct_chg": 0.2, "unit_money": None, "source": "fund_em"}]})))


class TestDcaTp:
    def test_tp_switcher_switch_and_request(self, servers, page, mock_dca,
                                            mock_tp, mock_rounds_navs):
        """E2E-424 P0：点「15%」→ tp 列表请求 + 副标题止盈线 15% + tp 行渲染。"""
        _, frontend_port = servers
        open_dca(page, frontend_port)
        page.locator('button[data-tp="0.15"]').click()
        expect(page.locator(".tp-compare tr.tp-row-active")
              ).to_contain_text("15%", timeout=10_000)
        assert "tp=0.15" in mock_tp[-1], mock_tp[-1]
        row = page.locator(".browse-pv tbody tr", has_text="019387")
        expect(row).to_contain_text("+92.0%")     # tp 行自己的年化
        expect(row).to_contain_text("11")          # 15% 阈值止盈次数

    def test_compare_block_renders(self, servers, page, mock_dca, mock_tp):
        """E2E-425：六档表格 + SVG 折线渲染，默认 20% 行高亮。"""
        _, frontend_port = servers
        open_dca(page, frontend_port)
        expect(page.locator(".tp-compare tbody tr")).to_have_count(8)
        for label in ("5%", "10%", "15%", "20%", "25%", "30%", "35%", "40%"):
            expect(page.locator(".tp-compare tbody tr td:first-child")
                  .filter(has_text=re.compile(rf"^{re.escape(label)}"))
                  ).to_be_visible()
        expect(page.locator(".tp-chart polyline")).to_have_count(1)
        expect(page.locator(".tp-chart circle")).to_have_count(8)
        expect(page.locator(".tp-compare tr.tp-row-active")
              ).to_contain_text("20%")
        expect(page.locator(".tp-compare")).to_contain_text("7.0%")

    def test_compare_row_click_switches(self, servers, page, mock_dca,
                                        mock_tp, mock_rounds_navs):
        """E2E-426：点对比表「30%」行 → 列表请求 tp=0.30，高亮转移。"""
        _, frontend_port = servers
        open_dca(page, frontend_port)
        page.locator(".tp-compare tbody tr", has_text="30%").click()
        expect(page.locator(".tp-compare tr.tp-row-active")
              ).to_contain_text("30%", timeout=10_000)
        assert "tp=0.3" in mock_tp[-1], mock_tp[-1]

    def test_rounds_modal_follows_tp(self, servers, page, mock_dca, mock_tp,
                                     mock_rounds_navs):
        """E2E-427：15% 下点「详情」→ tp 轮次请求带 tp=0.15，弹窗副标题 15%。"""
        _, frontend_port = servers
        open_dca(page, frontend_port)
        page.locator('button[data-tp="0.15"]').click()
        expect(page.locator(".tp-compare tr.tp-row-active")
              ).to_contain_text("15%", timeout=10_000)
        page.locator(".browse-pv tbody tr", has_text="019387") \
            .locator(".detail-btn").click()
        dlg = page.locator(".p-dialog", has_text="每次止盈明细")
        expect(dlg).to_be_visible()
        # 副标题口径文字已删（2026-11-16 用户要求），状态以按钮 active 表达
        expect(dlg.locator('button[data-modal-tp="0.15"]')
              ).to_have_class(re.compile("active"))
        expect(dlg).to_contain_text("运作 10.4 年")  # 弹窗 header 运作年限
        expect(dlg).to_contain_text("16.3%")       # 轮次市值口径收益
        rounds_calls = [u for u in mock_tp
                        if re.search(r"/api/funds/dca/tp/[^/?]+/rounds", u)]
        # 弹窗打开会并发拉全档位 rounds；只断言“存在当前档位请求”
        assert any("tp=0.15" in u for u in rounds_calls), mock_tp

    def test_switch_back_amount_uses_tp_endpoint(self, servers, page,
                                                 mock_dca, mock_tp):
        """E2E-428（二十二轮重锚）：切回等额 + 20% → 与其他组合一致走
        tp 端点（method=amount&tp=0.2——兼容分支已退役，单一数据源）。"""
        _, frontend_port = servers
        open_dca(page, frontend_port)
        page.locator('button[data-mode="share"]').click()
        expect(page.locator('button[data-mode="share"]')
              ).to_have_class(re.compile("active"), timeout=10_000)
        page.locator('button[data-mode="amount"]').click()
        expect(page.locator('button[data-mode="amount"]')
              ).to_have_class(re.compile("active"), timeout=10_000)
        list_calls = [u for u in mock_tp
                      if "/rounds" not in u and "/compare" not in u
                      and "/summary" not in u]
        assert list_calls and "method=amount" in list_calls[-1]
        assert "tp=0.2&" in list_calls[-1], list_calls
    def test_tp_deeplink(self, servers, page, mock_dca, mock_tp):
        """E2E-429：?tp=0.25 深链接 → 首个列表请求即带 tp=0.25。"""
        _, frontend_port = servers
        page.goto(f"http://127.0.0.1:{frontend_port}/data/fund-dca?tp=0.25")
        expect(page.get_by_role("heading", name="定投止盈回测")).to_be_visible()
        expect(page.locator(".tp-compare tr.tp-row-active")
              ).to_contain_text("25%", timeout=10_000)
        list_calls = [u for u in mock_tp
                      if "/rounds" not in u and "/compare" not in u]
        assert list_calls and "tp=0.25" in list_calls[0], mock_tp

    def test_fee_toggle_hits_compare(self, servers, page, mock_dca, mock_tp):
        """E2E-430：切「不含费」→ 对比请求带 fee=gross（口径联动对比区块）。"""
        _, frontend_port = servers
        open_dca(page, frontend_port)
        expect(page.locator(".tp-compare tbody tr")).to_have_count(8)
        page.locator('button[data-table-fee="gross"]').click()
        expect(page.locator(".tp-compare tr.tp-row-active")
              ).to_contain_text("20%", timeout=10_000)
        compare_calls = [u for u in mock_tp if "/compare" in u]
        assert compare_calls and "fee=gross" in compare_calls[-1], mock_tp

    def test_modal_tp_switcher_local(self, servers, page, mock_dca, mock_tp,
                                     mock_rounds_navs):
        """E2E-431：弹窗内按钮组切 15% → tp rounds 请求 + 表跟随；
        页面级阈值仍为 20%（弹窗局部状态独立）。"""
        _, frontend_port = servers
        open_dca(page, frontend_port)
        page.locator(".browse-pv tbody tr", has_text="019387") \
            .locator(".detail-btn").click()
        dlg = page.locator(".p-dialog", has_text="每次止盈明细")
        expect(dlg).to_be_visible()
        expect(dlg.locator('button[data-modal-tp="0.15"]')).to_be_visible()
        expect(dlg.locator('button[data-modal-tp="0.2"]')
              ).to_have_class(re.compile("active"))   # 初始 = 页面阈值
        dlg.locator('button[data-modal-tp="0.15"]').click()
        expect(dlg.locator('button[data-modal-tp="0.15"]')
              ).to_have_class(re.compile("active"), timeout=10_000)
        expect(dlg).to_contain_text("第 1 次")          # 15% 轮次表有数据
        rounds_calls = [u for u in mock_tp
                        if re.search(r"/api/funds/dca/tp/[^/?]+/rounds", u)]
        assert any("tp=0.15" in u for u in rounds_calls), mock_tp
        # 页面级阈值未被弹窗切换波及
        page_btn = page.locator('button[data-tp="0.2"]')
        expect(page_btn).to_have_class(re.compile("active"))

    def test_modal_chart_overlays_all_thresholds(self, servers, page,
                                                 mock_dca, mock_tp,
                                                 mock_rounds_navs):
        """E2E-432：净值曲线同时叠加全部有轮次档位的止盈三角且颜色互不相同
        （15%/20% mock 有数据 → scatter series = 2）。"""
        _, frontend_port = servers
        open_dca(page, frontend_port)
        page.locator(".browse-pv tbody tr", has_text="019387") \
            .locator(".detail-btn").click()
        dlg = page.locator(".p-dialog", has_text="每次止盈明细")
        expect(dlg).to_be_visible()
        # 全档位 rounds（8 并发）到达后重渲染：scatter series = 15%/20% 两档
        page.wait_for_function(
            "window.__dcaRoundsChart && "
            "window.__dcaRoundsChart.getOption().series"
            ".filter(s => s.type === 'scatter').length >= 2",
            timeout=15_000)
        info = page.evaluate(
            "(() => { const s = window.__dcaRoundsChart.getOption().series"
            ".filter(x => x.type === 'scatter');"
            "return { names: s.map(x => x.name),"
            "colors: s.map(x => x.itemStyle && x.itemStyle.color) }; })()")
        assert set(info["names"]) == {"15%", "20%"}, info
        assert len(info["colors"]) == 2 and info["colors"][0] != info["colors"][1], info

    def test_modal_summary_cards_follow_tp_and_fee(self, servers, page,
                                                   mock_dca, mock_tp,
                                                   mock_rounds_navs):
        """E2E-433（十七轮改锚）：弹窗近10年指标卡退役（总收益率·近10年/
        年化 XIRR·近10年 不再出现），止盈后收益率/止盈后年化卡跟随费率。"""
        _, frontend_port = servers
        open_dca(page, frontend_port)
        page.locator(".browse-pv tbody tr", has_text="019387") \
            .locator(".detail-btn").click()
        dlg = page.locator(".p-dialog", has_text="每次止盈明细")
        expect(dlg).to_be_visible()
        grid = dlg.locator(".dc-grid").first
        expect(grid).not_to_contain_text("总收益率·近10年")
        expect(grid).not_to_contain_text("年化 XIRR·近10年")
        # 切弹窗费率 gross → 止盈后卡仍跟随费率口径（full_cur 原列）
        dlg.locator('button[data-modal-fee="gross"]').click()
        expect(dlg.locator('button[data-modal-fee="gross"]')
              ).to_have_class(re.compile("active"), timeout=10_000)

    def test_modal_fee_switcher_local(self, servers, page, mock_dca, mock_tp,
                                      mock_rounds_navs):
        """E2E-434：弹窗内切 gross → rounds 请求带 fee=gross；
        页面级费率按钮（data-table-fee=nom）active 不变。"""
        _, frontend_port = servers
        open_dca(page, frontend_port)
        page.locator(".browse-pv tbody tr", has_text="019387") \
            .locator(".detail-btn").click()
        dlg = page.locator(".p-dialog", has_text="每次止盈明细")
        expect(dlg).to_be_visible()
        expect(dlg.locator('button[data-modal-fee="nom"]')
              ).to_have_class(re.compile("active"))
        dlg.locator('button[data-modal-fee="gross"]').click()
        expect(dlg.locator('button[data-modal-fee="gross"]')
              ).to_have_class(re.compile("active"), timeout=10_000)
        rounds_calls = [u for u in mock_tp
                        if re.search(r"/api/funds/dca/tp/[^/?]+/rounds", u)
                        and "fee=gross" in u]
        assert rounds_calls, mock_tp
        page_fee_btn = page.locator('button[data-table-fee="nom"]')
        expect(page_fee_btn).to_have_class(re.compile("active"))

    def test_stats_cards_profit_metrics(self, servers, page, mock_dca,
                                        mock_tp):
        """E2E-495（二十五轮改锚）：统计卡总收益**金额**卡（总收益额中位/
        收益额 P25/P75/P90/总收益为正）+ 投入中位卡，按 stats amt_* 与
        invested_median 渲染（2026-11-27）。"""
        _, frontend_port = servers
        open_dca(page, frontend_port)
        cards = page.locator(".learn-metrics .card.lm")
        expect(cards.filter(has_text="总收益额中位")).to_contain_text(
            "3,600 元", timeout=10_000)
        expect(cards.filter(has_text="收益额 P25")).to_contain_text("900 元")
        expect(cards.filter(has_text="收益额 P75")).to_contain_text("9,000 元")
        expect(cards.filter(has_text="收益额 P90")).to_contain_text("26,000 元")
        expect(cards.filter(has_text="总收益为正")).to_contain_text("78%")
        expect(cards.filter(has_text="投入中位")).to_contain_text("36,000 元")

    def test_compare_table_profit_columns(self, servers, page, mock_dca,
                                          mock_tp):
        """E2E-496：对比表总收益四列（中位/平均总收益率、中位/平均总收益额）
        表头与行值渲染；20% 行 额=9000+0.2×40000=17000 → 「17,000 元」。"""
        _, frontend_port = servers
        open_dca(page, frontend_port)
        head = page.locator(".tp-compare thead tr")
        for label in ("中位总收益率", "平均总收益率", "中位总收益额",
                      "平均总收益额"):
            expect(head).to_contain_text(label, timeout=10_000)
        row = page.locator(".tp-compare tbody tr", has_text="20%")
        expect(row).to_contain_text("9.0%")       # median_profit_rate=0.09
        expect(row).to_contain_text("8.5%")       # mean_profit_rate=0.085
        expect(row).to_contain_text("17,000 元")  # median_profit_amt
        expect(row).to_contain_text("16,400 元")  # mean_profit_amt
        # 旧行为不回退：年化列仍在
        expect(row).to_contain_text("7.0%")

    def test_rank_table_profit_rate_and_amount_columns(self, servers, page,
                                                       mock_dca, mock_tp):
        """E2E-497：排行表「总收益率」「总收益额」两列渲染，额=率×投入
        （019387：0.17×36000=6,120 元；负收益率显负额）。"""
        _, frontend_port = servers
        open_dca(page, frontend_port)
        row = page.locator(".browse-pv tbody tr", has_text="019387")
        expect(row).to_contain_text("17.0%", timeout=10_000)  # 总收益率
        expect(row).to_contain_text("6,120 元")               # 总收益额
        row2 = page.locator(".browse-pv tbody tr", has_text="161725")
        expect(row2).to_contain_text("-5.0%")
        expect(row2).to_contain_text("-6,050 元")             # -0.05×121000

    def test_matrix_table_renders_and_links(self, servers, page, mock_dca,
                                            mock_tp):
        """E2E-498：策略×止盈点总收益额矩阵（二十六轮）——8 行渲染、格两行
        金额（中位主/平均副）、当前口径格高亮；点格联动切方式+止盈点、
        点行头只切方式（tp 保持）。"""
        _, frontend_port = servers
        open_dca(page, frontend_port)
        # 四十四轮起有「总收益额」与「止盈收益率/年化」两张同构矩阵，行首表
        # 断言限定在第一张（总收益额）表内
        mx_tbl = page.locator("table.tp-matrix").first
        tb = mx_tbl.locator("tbody tr")
        expect(tb).to_have_count(8, timeout=10_000)
        # 等额定投行（首行）20% 格：中位 8,600 元 / 平均 9,000 元（反序
        # 12000−3×1000），当前口径高亮
        c20 = tb.nth(0).locator("td").nth(3)
        expect(c20).to_contain_text("8,600 元")
        expect(c20).to_contain_text("平均 9,000 元")
        expect(c20).to_have_class(re.compile("tp-mx-active"))
        # 点「盈亏阶梯即停」行 30% 格（td 序 5）→ 请求带 method+tp，高亮转移
        stop30 = tb.filter(has_text="盈亏阶梯即停").locator("td").nth(5)
        stop30.click()
        list_calls = [u for u in mock_tp
                      if "/rounds" not in u and "/compare" not in u
                      and "/matrix" not in u and "/summary" not in u]
        qs = parse_qs(urlparse(list_calls[-1]).query)
        assert qs["method"] == ["pl_ladder_stop"], list_calls[-1]
        assert qs["tp"] == ["0.3"], list_calls[-1]
        expect(stop30).to_have_class(re.compile("tp-mx-active"),
                                     timeout=10_000)
        # 行头点击：等份额定投 → 只切方式，tp 保持 0.3
        tb.filter(has_text="等份额定投").locator("th").first.click()
        list_calls = [u for u in mock_tp
                      if "/rounds" not in u and "/compare" not in u
                      and "/matrix" not in u and "/summary" not in u]
        qs = parse_qs(urlparse(list_calls[-1]).query)
        assert qs["method"] == ["share"], list_calls[-1]
        assert qs["tp"] == ["0.3"], list_calls[-1]

    def test_matrix_best_worst_marks(self, servers, page, mock_dca, mock_tp):
        """E2E-499（二十七轮）：矩阵标注全表最优/最差格——红框=最优、
        绿框=最差；实线=中位总收益额维度、虚线=平均总收益额维度；中位与
        平均最优错列时 amount 行首格双标（中位最差+平均最优）。"""
        _, frontend_port = servers
        open_dca(page, frontend_port)
        legend = page.locator("h3", has_text="策略 × 止盈点：总收益额对比")
        expect(legend).to_contain_text("红框=全表最优", timeout=10_000)
        expect(legend).to_contain_text("绿框=最差")
        # mock：中位金额单调增（40% 列最优 / 5% 列最差）、平均金额反序
        # （5% 列最优 / 40% 列最差）→ amount 行首格 = 中位最差（绿实线）+
        # 平均最优（红虚线）——四十四轮起限第一张（总收益额）表
        amt_tbl = page.locator("table.tp-matrix").first
        c5 = amt_tbl.locator("tbody tr").nth(0).locator("td").nth(0)
        expect(c5).to_have_class(re.compile("tp-mx-worst-med"))
        expect(c5).to_have_class(re.compile("tp-mx-best-avg"))
        # amount 行尾格（40%）= 中位最优（红实线）+ 平均最差（绿虚线）
        c40 = amt_tbl.locator("tbody tr").nth(0).locator("td").nth(7)
        expect(c40).to_have_class(re.compile("tp-mx-best-med"))
        expect(c40).to_have_class(re.compile("tp-mx-worst-avg"))

    def test_matrix_rate_and_xirr_table(self, servers, page, mock_dca,
                                        mock_tp):
        """E2E-522（四十四轮）：「止盈收益率与年化对比」矩阵表渲染——每格
        中位/平均止盈收益率与止盈收益年化中位三行，与总收益额矩阵同交互
        （点格子切换页面止盈点）。"""
        _, frontend_port = servers
        open_dca(page, frontend_port)
        tables = page.locator("table.tp-matrix")
        expect(tables).to_have_count(2)
        rate_tbl = page.locator("table.tp-matrix-rate")
        expect(rate_tbl).to_be_visible()
        first_cell = rate_tbl.locator("tbody tr").first.locator("td").first
        # _mx_cell(0.05, 0): median_profit_rate=0.10, mean=0.08, median_xirr=0.18
        expect(first_cell).to_contain_text("10.0%")
        expect(first_cell).to_contain_text("平均 8.0%")
        expect(first_cell).to_contain_text("年化 18.0%")
        # 同款交互：点 30% 列头 → 排行请求带 tp=0.3
        rate_tbl.locator("thead th", has_text="30%").first.click()
        page.wait_for_timeout(400)
        assert any("tp=0.3" in u for u in mock_tp), mock_tp[-3:]

    def test_matrix_rate_marks_use_rate_fields(self, servers, page,
                                               mock_dca, mock_tp):
        """E2E-523（四十四轮追修）：收益率矩阵红绿框按止盈收益率本身标注，
        不复用收益额维度——mock 中位/平均率单调增（40% 列最优、5% 列最差）
        与金额维度（5%/40% 反序）刻意错开，断言 rate 表首行标注落在
        40%（红实线）与 5%（绿实线），且平均率维度（=中位同列）不产生虚线框
        在错位格。"""
        _, frontend_port = servers
        open_dca(page, frontend_port)
        rate_tbl = page.locator("table.tp-matrix-rate")
        expect(rate_tbl).to_be_visible(timeout=10_000)
        c5 = rate_tbl.locator("tbody tr").nth(0).locator("td").nth(0)
        expect(c5).to_have_class(re.compile("tp-mx-worst-med"))
        expect(c5).to_have_class(re.compile("tp-mx-worst-avg"))
        expect(c5).not_to_have_class(re.compile("tp-mx-best"))
        c40 = rate_tbl.locator("tbody tr").nth(0).locator("td").nth(7)
        expect(c40).to_have_class(re.compile("tp-mx-best-med"))
        expect(c40).to_have_class(re.compile("tp-mx-best-avg"))
        expect(c40).not_to_have_class(re.compile("tp-mx-worst"))

    def test_compare_table_realized_columns(self, servers, page, mock_dca,
                                            mock_tp):
        """E2E-500（二十八轮）：对比表「中位已落袋」「平均已落袋」两列
        表头与行值渲染；20% 行 落袋额=3000+0.2×20000=7000 → 「7,000 元」
        （平均 2900+0.2×19000=6,700 元）；口径注脚说明不含浮盈浮亏。"""
        _, frontend_port = servers
        open_dca(page, frontend_port)
        head = page.locator(".tp-compare thead tr")
        expect(head).to_contain_text("中位已落袋", timeout=10_000)
        expect(head).to_contain_text("平均已落袋")
        row = page.locator(".tp-compare tbody tr", has_text="20%")
        expect(row).to_contain_text("7,000 元")
        expect(row).to_contain_text("6,700 元")
        expect(page.locator("p.note").filter(has_text="已落袋收益").first
              ).to_contain_text("不含当前持仓浮盈浮亏")   # 口径注脚
        # 旧行为不回退：总收益额列仍在
        expect(row).to_contain_text("17,000 元")

    def test_matrix_realized_line_and_hover(self, servers, page, mock_dca,
                                            mock_tp):
        """E2E-501（二十八轮）：矩阵每格第三行落袋中位（2000+3×300=2,900
        元）+ 悬停 title 含已落袋中位/平均（1800+3×250=2,550）。"""
        _, frontend_port = servers
        open_dca(page, frontend_port)
        c20 = page.locator(".tp-matrix tbody tr").nth(0).locator("td") \
            .nth(3)
        expect(c20.locator(".tp-mx-realized")).to_contain_text(
            "2,900 元", timeout=10_000)
        title = c20.get_attribute("title")
        assert title and "2,900" in title and "2,550" in title, title
        assert "已落袋" in title, title

    def test_modal_realized_card(self, servers, page, mock_dca, mock_tp,
                                 mock_rounds_navs):
        """E2E-502（三十轮）：弹窗「已落袋收益」卡——初始（nom·20%）显
        4,000 元；弹窗费率切 gross → 5,000 元、档位切 15% → 4,000 元
        （随弹窗局部 tp/fee 切换，summaryFeeVal 同款取值链）。"""
        _, frontend_port = servers
        open_dca(page, frontend_port)
        page.locator(".browse-pv tbody tr", has_text="019387") \
            .locator(".detail-btn").click()
        dlg = page.locator(".p-dialog", has_text="每次止盈明细")
        expect(dlg).to_be_visible()
        card = dlg.locator(".dc-item", has_text="已落袋收益")
        expect(card).to_contain_text("4,000 元", timeout=10_000)
        dlg.locator('button[data-modal-fee="gross"]').click()
        expect(card).to_contain_text("5,000 元", timeout=10_000)
        dlg.locator('button[data-modal-tp="0.15"]').click()
        expect(card).to_contain_text("4,000 元", timeout=10_000)

    def test_gateway_html_504_friendly_message(self, servers, page):
        """E2E-503（2026-12-01 生产事件回归）：nginx 300s 超时返回 504 HTML
        错误页时，排行空态显「服务返回异常（HTTP 504…）」友好文案，
        不再把 json() 的 SyntaxError 原文直显成「数据库不可达：SyntaxError…」
        （apiJson 统一折算；只拦 /tp 列表端点，其余端点走真后端不影响）。"""
        _, frontend_port = servers
        page.route(re.compile(r"/api/funds/dca/tp\?"), lambda route: route.fulfill(
            status=504, content_type="text/html",
            body="<html><head><title>504</title></head><body>nginx</body></html>"))
        open_dca(page, frontend_port)
        empty = page.locator(".browse-pv .browse-empty")
        expect(empty).to_contain_text("数据库不可达")
        expect(empty).to_contain_text("服务返回异常")
        expect(empty).to_contain_text("504")
        expect(empty).not_to_contain_text("SyntaxError")
