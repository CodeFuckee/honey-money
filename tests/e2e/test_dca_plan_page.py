"""定投计划页 E2E（2026-12-02 三十五轮：个人指导页 /data/dca-plan）。

用例表（确认门 1：自主开发模式并入最终前端过目）：
- E2E-505 P0 页面渲染：侧栏「定投计划」→ 行动卡（下期扣款日/预估金额/倍数/
  当前回撤）、当前轮状态卡、口径副标题；
- E2E-506 P1 深链接参数：/data/dca-plan?code=110030&tp=0.3&base=2000
  → 请求携带全部自定义参数；
- E2E-508 P1 基础金额页头可改（2026-12-02 三十五轮追修）：输入框填 2000
  → 防抖后请求带 base=2000 且 URL 同步。
运行：python -m pytest tests/e2e/test_dca_plan_page.py
"""

import json
import re
from urllib.parse import parse_qs, urlparse

import pytest
from playwright.sync_api import expect

# 计划接口桩（生产真实形态：首期未扣、按最新净值回撤预估 2×、参考行在库）
PLAN_BODY = {
    "status": "up",
    "fund": {"code": "000311", "name": "景顺长城沪深300指数增强A",
             "fund_type": "指数型-股票"},
    "window": {"start": "2013-10-29", "end": "2026-12-01"},
    "plan": {"method": "dd_ladder", "tp": 0.2, "base": 1000.0,
             "buy_day": 10, "start": "2026-12-02", "fee": "disc"},
    "state": {"rounds": 0, "round_start": None, "invested": None,
              "value": None, "profit_rate": None, "tp_gap": None,
              "last_tp": None, "realized": 0.0, "months_bought": 0},
    "pending_buy": {"month": "2026-12", "nav_date": "2026-12-01",
                    "nav": 2.9064, "drawdown": -0.219, "mult": 2.0,
                    "amount": 2000.0},
    "next_buy_date": "2026-12-02",
    "buys": [],
    "tps": [],
    "reference": {"months": 159, "rounds": 6, "invested": 246000.0,
                  "profit_rate": 0.1834, "xirr": 0.1228,
                  "realized": 46414.06, "gap_avg_days": 1107.67},
}


@pytest.fixture
def mock_plan(page):
    calls = []

    def handler(route):
        calls.append(route.request.url)
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps(PLAN_BODY))

    page.route("**/api/funds/dca/plan*", handler)
    return calls


def _open_plan(page, frontend_port):
    page.goto(f"http://127.0.0.1:{frontend_port}/")
    page.get_by_role("button", name="定投计划").click()
    expect(page.get_by_role("heading", name="我的定投计划")).to_be_visible()


class TestDcaPlanPage:
    def test_page_renders_action_and_reference(self, servers, page,
                                               mock_plan):
        """E2E-505：行动卡（下期扣款日=今天第 1 期、预估 2,000 元·2×、
        当前回撤 -21.9%）、当前轮状态卡、每期买入空态、历史模拟参考。"""
        _, frontend_port = servers
        _open_plan(page, frontend_port)
        expect(page.locator(".dc-value.mono", has_text="2026-12-02")
              .first).to_be_visible()
        expect(page.locator(".dc-item", has_text="本期预估金额")
              ).to_contain_text("2,000 元")
        expect(page.locator(".dc-item", has_text="预估倍数")
              ).to_contain_text("2×")
        expect(page.locator(".dc-item", has_text="当前回撤")
              ).to_contain_text("-21.9%")
        expect(page.locator(".dc-item", has_text="计划轮次")
              ).to_contain_text("1")
        expect(page.locator(".dc-item", has_text="已落袋收益").first
              ).to_contain_text("0 元")   # 计划窗口（参考卡为全史 46,414 元）
        # 每期买入空态（首期未扣款）与历史模拟参考
        expect(page.locator("p.note", has_text="首期扣款后显示买入记录")
              ).to_be_visible()
        expect(page.locator(".dc-item", has_text="总收益率")
              ).to_contain_text("+18.3%")
        expect(page.locator(".dc-item", has_text="年化 XIRR")
              ).to_contain_text("+12.3%")

    def test_deeplink_params(self, servers, page, mock_plan):
        """E2E-506：深链接 /data/dca-plan?code=110030&tp=0.3&base=2000
        &day=15&start=2026-11-15 → 请求携带全部自定义参数。"""
        _, frontend_port = servers
        page.goto(f"http://127.0.0.1:{frontend_port}/data/dca-plan"
                  "?code=110030&method=dd_ladder&tp=0.3&base=2000"
                  "&day=15&start=2026-11-15")
        expect(page.get_by_role("heading", name="我的定投计划")
              ).to_be_visible()
        assert mock_plan, "计划接口应被请求"
        qs = parse_qs(urlparse(mock_plan[-1]).query)
        assert qs["code"] == ["110030"]
        assert qs["method"] == ["dd_ladder"]
        assert qs["tp"] == ["0.3"]
        assert qs["base"] == ["2000"]
        assert qs["day"] == ["15"]
        assert qs["start"] == ["2026-11-15"]

    def test_base_amount_input_on_page(self, servers, page, mock_plan):
        """E2E-508（三十五轮追修）：页头「每期基础金额」输入框填 2000 →
        防抖后请求带 base=2000，URL 同步 base=2000。"""
        _, frontend_port = servers
        _open_plan(page, frontend_port)
        assert any("base=1000" in u for u in mock_plan), mock_plan
        box = page.get_by_role("spinbutton", name="每期基础金额")
        box.fill("2000")
        box.press("Enter")                  # PrimeVue InputNumber 回车提交
        page.wait_for_timeout(900)          # 400ms 防抖 + 请求余量
        assert any("base=2000" in u for u in mock_plan), mock_plan
        expect(page).to_have_url(re.compile(r"base=2000"))
