"""定投计划页 E2E（2026-12-02 三十五轮：个人指导页 /data/dca-plan）。

用例表（确认门 1：自主开发模式并入最终前端过目）：
- E2E-505 P0 页面渲染：侧栏「定投计划」→ 行动卡（下期扣款日/预估金额/倍数/
  当前回撤）、当前轮状态卡、口径副标题；
- E2E-506 P1 深链接参数：/data/dca-plan?code=110030&tp=0.3&base=2000
  → 请求携带全部自定义参数；
- E2E-508 P1 基础金额页头可改（2026-12-02 三十五轮追修）：输入框填 2000
  → 防抖后请求带 base=2000 且 URL 同步；
- E2E-509 P1 止盈轮均月投入倍数（2026-12-02 三十五轮追修）：有止盈轮次时
  状态卡显示「止盈轮均月投入 1.50×」（轮内总投入÷扣款期数÷基础金额），
  无止盈轮次时该项显示 —；
- E2E-511 P1 运行回测按钮（2026-12-02 三十六轮）：点击「运行回测」→
  POST /api/funds/dca/backtest-fund 带 code/method/tp → 成功提示含
  「回测完成」与轮次/收益摘要，完成后重查计划；
- E2E-512 P1 删除/恢复买入期次（2026-12-02 三十七轮）：行内「删除」→
  POST delete-buy 带 code/date → 期次从表移除、进入「已手动删除的期次」
  提示；点「恢复」→ POST restore-buy → 期次回到表内。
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
                  "realized": 46414.06, "gap_avg_days": 1107.67,
                  "avg_round_monthly": 1391},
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


# 已有止盈轮次的计划体：第 1 轮 3 期（2000+1000+1500=4500 → 月均 1500
# = 1.5× 基础）、2027-03-15 止盈；第 2 轮已投 1 期
PLAN_BODY_FULL = {
    "status": "up",
    "fund": {"code": "000311", "name": "景顺长城沪深300指数增强A",
             "fund_type": "指数型-股票"},
    "window": {"start": "2013-10-29", "end": "2027-04-30"},
    "plan": {"method": "dd_ladder", "tp": 0.2, "base": 1000.0,
             "buy_day": 10, "start": "2026-12-02", "fee": "disc"},
    "state": {"rounds": 1, "round_start": "2027-04-10", "invested": 1000.0,
              "value": 1050.0, "profit_rate": 0.05, "tp_gap": 0.15,
              "last_tp": "2027-03-15", "realized": 800.0,
              "months_bought": 4},
    "pending_buy": None,
    "next_buy_date": "2027-05-10",
    "buys": [
        {"date": "2026-12-02", "nav": 2.9064, "mult": 2.0, "amount": 2000.0,
         "shares": 687.5},
        {"date": "2027-01-11", "nav": 2.8, "mult": 1.0, "amount": 1000.0,
         "shares": 356.1},
        {"date": "2027-02-10", "nav": 2.7, "mult": 1.5, "amount": 1500.0,
         "shares": 554.5},
        {"date": "2027-04-12", "nav": 2.6, "mult": 1.0, "amount": 1000.0,
         "shares": 384.2},
    ],
    "tps": [{"date": "2027-03-15", "round_days": 103, "gap_days": 103,
             "profit": 0.213, "nav": 3.1, "invested": 4500.0,
             "sub_fee": 64.5, "redeem_fee": 15.8, "net_profit": 800.0}],
    "reference": {"months": 159, "rounds": 6, "invested": 246000.0,
                  "profit_rate": 0.1834, "xirr": 0.1228,
                  "realized": 46414.06, "gap_avg_days": 1107.67},
}


BACKTEST_BODY = {"status": "up", "code": "000311", "method": "dd_ladder",
                 "tp": 0.2, "merged_rows": 1, "elapsed_ms": 2100,
                 "summary": {"rounds": 6, "invested": 246000.0,
                             "profit_rate": 0.1834, "xirr": 0.1228,
                             "realized": 46414.06, "alive": True}}


def _plan_body(deleted=None):
    import copy
    b = copy.deepcopy(PLAN_BODY_FULL)
    if deleted:
        b["buys"] = [x for x in b["buys"] if x["date"] not in deleted]
        b["deleted_buys"] = sorted(deleted)
    return b


@pytest.fixture
def mock_plan_full(page):
    bt_calls = []
    deleted = set()

    def handler(route):
        if route.request.method == "POST":
            path = urlparse(route.request.url).path
            if path.endswith("delete-buy"):
                body = json.loads(route.request.post_data or "{}")
                deleted.add(body["date"])
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps({"status": "up",
                                               "code": body["code"],
                                               "deleted": sorted(deleted)}))
                return
            if path.endswith("restore-buy"):
                body = json.loads(route.request.post_data or "{}")
                deleted.discard(body["date"])
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps({"status": "up",
                                               "code": body["code"],
                                               "deleted": sorted(deleted)}))
                return
            bt_calls.append(route.request)
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(BACKTEST_BODY))
            return
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps(_plan_body(deleted)))

    # plan* 不匹配子路径（Playwright * 不跨 /），删除/恢复需显式注册
    page.route("**/api/funds/dca/plan*", handler)
    page.route("**/api/funds/dca/plan/delete-buy", handler)
    page.route("**/api/funds/dca/plan/restore-buy", handler)
    page.route("**/api/funds/dca/backtest-fund", handler)
    return bt_calls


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
        # 历史口径「止盈轮均月投入」：1,391 元（1.39×，÷回测基础 1,000 元）
        ref_item = page.locator(".card", has_text="历史模拟参考") \
            .locator(".dc-item", has_text="止盈轮均月投入")
        expect(ref_item).to_contain_text("1,391 元")
        expect(ref_item).to_contain_text("1.39×")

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

    def test_round_avg_monthly_multiple(self, servers, page,
                                        mock_plan_full):
        """E2E-509（三十五轮追修）：有止盈轮次时状态卡显示「止盈轮均月投入
        1.50×」（第 1 轮 4500 元/3 期 = 月均 1500 = 1.5× 基础）、月均 1,500
        元；买入表渲染 4 期含所属轮次；止盈记录 1 行。无止盈轮次（E2E-505
        夹具）时该项隐藏。"""
        _, frontend_port = servers
        _open_plan(page, frontend_port)
        item = page.locator(".dc-grid", has_text="本轮开始日") \
            .locator(".dc-item", has_text="止盈轮均月投入")
        expect(item).to_contain_text("1.50×")
        expect(item).to_contain_text("月均 1,500 元")
        rows = page.locator(".card", has_text="每期买入记录") \
            .locator("tbody tr")
        expect(rows.first).to_contain_text("2026-12-02")
        expect(rows.first).to_contain_text("第 1 轮")
        expect(rows.nth(3)).to_contain_text("第 2 轮")
        expect(page.locator(".card", has_text="止盈记录")
              ).to_contain_text("800 元")

    def test_round_avg_hidden_when_no_tp(self, servers, page, mock_plan):
        """无止盈轮次：该项常显但数值为 —（hint=尚无止盈轮次），首次止盈后
        才出数。"""
        _, frontend_port = servers
        _open_plan(page, frontend_port)
        item = page.locator(".dc-grid", has_text="本轮开始日") \
            .locator(".dc-item", has_text="止盈轮均月投入")
        expect(item).to_be_visible()
        expect(item).to_contain_text("—")
        expect(item).to_contain_text("尚无止盈轮次")

    def test_run_backtest_button(self, servers, page, mock_plan_full):
        """E2E-511（三十六轮）：点击「运行回测」→ POST backtest-fund 带
        code/method/tp → 成功提示「回测完成」含轮次与收益摘要，完成后重查
        计划（参考行随新数据刷新）。"""
        _, frontend_port = servers
        _open_plan(page, frontend_port)
        btn = page.get_by_role("button", name="运行回测")
        expect(btn).to_be_visible()
        btn.click()
        note = page.locator("p.note", has_text="回测完成")
        expect(note).to_contain_text("6 轮止盈", timeout=10_000)
        expect(note).to_contain_text("46,414 元")
        expect(note).to_contain_text("+18.3%")
        expect(note).to_contain_text("+12.3%")

    def test_delete_and_restore_buy(self, servers, page, mock_plan_full):
        """E2E-512（三十七轮）：行内「删除」→ POST delete-buy（带 code/date）
        → 该期从表移除并进入「已手动删除的期次」（含恢复按钮）；点「恢复」
        → POST restore-buy → 期次回到表内。"""
        _, frontend_port = servers
        _open_plan(page, frontend_port)
        rows = page.locator(".card", has_text="每期买入记录").locator("tbody tr")
        expect(rows).to_have_count(4)
        row = rows.first                       # 2026-12-02 第 1 轮
        expect(row).to_contain_text("2026-12-02")
        row.get_by_role("button", name="删除").click()
        # 重查后：表内 3 期、被删期进入「已手动删除的期次」提示
        expect(rows).to_have_count(3, timeout=10_000)
        expect(page.locator("p.note", has_text="已手动删除的期次")
              ).to_contain_text("2026-12-02")
        # 恢复：期次回到表内、提示消失
        page.locator("p.note", has_text="已手动删除的期次") \
            .get_by_role("button", name="恢复").click()
        expect(rows).to_have_count(4, timeout=10_000)
        expect(page.locator("p.note", has_text="已手动删除的期次")
              ).to_have_count(0)
