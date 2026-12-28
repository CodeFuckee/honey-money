"""定投计划页 E2E（2026-12-02 三十五轮：个人指导页 /data/dca-plan）。

用例表（确认门 1：自主开发模式并入最终前端过目）：
- E2E-505 P0 页面渲染：侧栏「定投计划」→ 行动卡（下期扣款日/预估金额/倍数/
  当前回撤）、当前轮状态卡、口径副标题；
- E2E-506 P1 深链接参数：/data/dca-plan?code=110030&tp=0.3&base=2000
  → 请求携带全部自定义参数；
- E2E-508 P1 基础金额只在设置弹窗可改（三十五轮追修，六十二轮改）：页面无可
  编辑的计划参数控件、摘要行只读回显；弹窗填 2000 保存 → 请求带 base=2000；
- E2E-509 P1 止盈轮均月投入倍数（2026-12-02 三十五轮追修）：有止盈轮次时
  状态卡显示「止盈轮均月投入 1.50×」（轮内总投入÷扣款期数÷基础金额），
  无止盈轮次时该项显示 —；
- E2E-511 P1 运行回测按钮（2026-12-02 三十六轮）：点击「运行回测」→
  POST /api/funds/dca/backtest-fund 带 code/method/tp → 成功提示含
  「回测完成」与轮次/收益摘要，完成后重查计划；
- E2E-512 P1 删除/恢复买入期次（2026-12-02 三十七轮）：行内「删除」→
  POST delete-buy 带 code/date → 期次从表移除、进入「已手动删除的期次」
  提示；点「恢复」→ POST restore-buy → 期次回到表内；
- E2E-513 P0 手动添加定投记录并删除（2026-12-03 三十九轮）：点「+ 添加记录」
  → 弹窗预填日期与金额 → 提交 POST manual-buy → 表内出现带「手动」徽章行并
  替代同月自动记录；点该行「删除」→ POST delete-manual-buy → 该行移除且不进
  「已手动删除的期次」；
- E2E-514 P1 添加待净值手动记录（2026-12-03 三十九轮）：日期晚于最新净值日 →
  表内标「手动」「待净值」、净值/份额显 —、行动卡切「已完成 ✓」；
- E2E-515 P2 非法表单校验拦截（2026-12-03 三十九轮）：空日期/金额为 0 时
  阻止提交并显校验提示，不发无效请求；
- E2E-516 P0 止盈点在设置弹窗切换落库与重开记忆（2026-12-03 四十轮，六十二轮
  改）：弹窗切止盈点 20%→25% → POST /api/funds/dca/plan/config → 页头摘要与
  参考卡同步 25%，切走再从侧栏重进、整页刷新仍自动回显 25%；
- E2E-517 P1 URL 深链接 ?tp= 优先于落库默认值（2026-12-03 四十轮）：库内保存
  25%，深链接 ?tp=0.3 访问时优先按 30% 请求且不覆写库值；
- E2E-518 P0 搜索切换定投基金并保存完整参数（2026-12-03 四十一轮）：点「设置计划」
  → 搜索 110030 并点选 → 修改方式/止盈点/基础金额/扣款日/起始日 → 保存并生效
  → POST /config 含 set_active=True → 页面更新为新基金与新参数，整页无参数刷新仍记住；
- E2E-519 P1 基金搜索空态与非法金额校验拦截（2026-12-03 四十一轮）：无结果关键词
  显「未找到匹配基金」；基础金额填 50（<100）被拦截不发 POST /config；
- E2E-520 P0 净值与回测/回撤锚点卡（2026-12-03 四十二轮）：展示最新单位/累计
  净值、回测复权净值与复权因子、历史最高复权净值与峰值出现日期及当前回撤、
  回测起点基准净值与起点日期；
- E2E-521 P0 净值走势弹窗三线图（2026-12-03 四十三轮）：点「净值走势」→
  请求 /api/funds/{code}/navs → 弹窗渲染单位/累计/回测复权三线 ECharts 图与
  净值日数副标题，切换基金后弹窗随新基金刷新。
- E2E-528 P0 期望月投反推不自反馈（2026-12-06 五十轮；六十二轮随页头参数条
  移除作废，弹窗版回归见 E2E-547）：原为页头键入期望月投后的横跳回归；同批
  作废的页头专属用例还有 E2E-524 / 525 / 532（弹窗版 526 / 527 与 544 保留口径）。
- E2E-534 P0 当前浮盈显示 3 位小数（2026-12-23 五十九轮）：状态卡「当前浮盈」
  固定 3 位小数（+12.346% / -0.720% / +5.000% 补零；无持仓仍显 —），涨跌
  着色不变；相邻回归：同卡「距止盈线」与行动卡「关注浮盈」维持 1 位小数。
- E2E-535 P0 设置弹窗实际申购费率（2026-12-23 六十轮）：填 0.12 保存 →
  POST /config 带 sub_rate=0.0012；重开预填 0.12、不改不下发；清空 → null
  清除；填 6（>5%）校验拦截不发请求；卡头费率文案随落库值切换。
- E2E-536 P1 买入记录卡头生效申购费率（2026-12-23 六十轮）：自定义/零费率/
  类型近似三态文案，点费率打开设置弹窗，旧后端无字段不显示。
- E2E-537 P0 分区与折叠区顺序（七十轮改）：页头 → 主卡（当前轮 → 行动）→
  买卖记录折叠区 → 规则口径折叠区 → 历史参考折叠区（模拟参考 → 策略对比）；
  三条折叠区默认收起（首屏只剩主卡），展开后区内顺序不变；计划参数条保持
  移除，页头三个页级按钮。
- E2E-538 P1 当前浮盈主数与距止盈线进度条（六十一轮）：进度 = 浮盈 ÷ 止盈线
  钳制 0~100%（+5% / 线 20% → 25%；浮亏 → 0%；无持仓不渲染进度条）。
- E2E-539 P1 对比表行高亮与净值图联动（六十一轮）：「最优」行淡绿底；当前图
  所选行（窗口 + 策略同时匹配）高亮，点另一窗口的表行后高亮跟随切换。
- E2E-540 P0 计划接口降级不再空白（六十一轮）：后端回 {status:'down', detail}
  → 降级卡显示 detail；网关 502 非 JSON → 异常降级卡；两种降级下「设置计划」
  「净值走势」弹窗仍可打开（弹窗移到页根）。
- E2E-541 P1 表格分页器按需显示 + 说明默认折叠（六十一轮）：买入记录 ≤12 行、
  止盈记录 ≤8 行不出分页器，超出行数才出；规则口径与策略说明两个 details
  默认折叠、点击可展开。
- E2E-542 P1 窄容器折行（六十一轮，容器查询）：宽容器对比表并排、当前轮左右
  排；内容宽 ≤1060 对比表上下叠放；≤860 当前轮上下排；手机宽无横向溢出。
- E2E-543 P1 止盈策略对比加载占位（六十一轮）：对比请求未回包期间显示
  「正在加载止盈策略对比…」（生产实测约 4 秒才回），回包后占位消失、卡片就位。
- E2E-544 P0 设置弹窗并列期望月投钉住值与推算值（2026-12-24 六十二轮）：字段
  预填钉住值，推算对照给出 基础×倍数、倍数来源、差额与「采用推算值」；页面
  不再出现期望月投；纯查看不落库。
- E2E-545 P0 不改期望月投直接保存不覆写钉住值（六十二轮）：倍数漂移后只改
  费率 / 基础金额保存 → target 仍为原钉住值；点「采用推算值」后才落推算值，
  且采用不反推基础金额。
- E2E-546 P1 未钉住的计划期望月投跟随 基础×倍数（六十二轮）：基础改 2000 →
  字段 1500→3000；编辑期间零写请求；保存带 target=3000。
- E2E-547 P0 弹窗内期望月投联动不自反馈（六十二轮，五十轮回归的弹窗版）：
  键入后反推一次即停、跨防抖周期不漂移；清空失焦回到 基础×倍数。
- 七十轮（2026-12-28）版式改版批量影响：买入/止盈两表收进「买卖记录」折叠区
  （data-plan-records）、参考六格与策略对比收进「历史参考与研究」折叠区
  （data-plan-research）、规则口径同 ps-fold 语言（data-plan-rules 保留），
  三区默认收起、首屏只剩主卡。受影响用例均在打开折叠区后断言：
  505（记录+研究）/ 512~515（记录）/ 539 / 541 / 542 / 543（研究）。
运行：python -m pytest tests/e2e/test_dca_plan_page.py
"""

import datetime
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
    "nav_info": {
        "date": "2026-12-01", "unit_nav": 2.5070, "accum_nav": 2.9120,
        "adj_nav": 2.9064, "adj_factor": 1.1593,
        "peak_adj_nav": 3.7213, "peak_unit_nav": 3.2100,
        "peak_date": "2021-02-10", "drawdown": -0.2190,
        "base_date": "2013-10-29", "base_adj_nav": 1.0000,
        "base_unit_nav": 1.0000,
    },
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
    saved = {"base": 1000.0}

    def handler(route):
        if route.request.method == "POST" and \
                route.request.url.endswith("/config"):
            import json as _json
            body = _json.loads(route.request.post_data or "{}")
            calls.append(("config", body))
            if body.get("base") is not None:
                saved["base"] = float(body["base"])
            route.fulfill(status=200, content_type="application/json",
                          body=_json.dumps({"status": "up",
                                            "code": body["code"],
                                            "base": saved["base"]}))
            return
        calls.append(route.request.url)
        b = dict(PLAN_BODY)
        b["plan"] = {**PLAN_BODY["plan"], "base": saved["base"]}
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps(b))

    page.route("**/api/funds/dca/plan*", handler)
    page.route("**/api/funds/dca/plan/config", handler)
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
    "next_buy": {"date": "2027-05-10", "nav_date": "2027-04-30",
                 "nav": 2.6, "drawdown": -0.219, "mult": 2.0,
                 "amount": 2000.0},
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


def _plan_body(deleted=None, manuals=None, base_body=None):
    import copy
    b = copy.deepcopy(base_body or PLAN_BODY_FULL)
    manual_months = {m["date"][:7] for m in (manuals or [])}
    if deleted:
        b["buys"] = [x for x in b["buys"] if x["date"] not in deleted]
        b["deleted_buys"] = sorted(deleted)
    if manuals:
        # 同月手动替代自动记录（与引擎语义一致）
        b["buys"] = [x for x in b["buys"]
                     if x["date"][:7] not in manual_months]
        end_d = b["window"]["end"]
        base_amt = b["plan"]["base"] or 1000.0
        for m in manuals:
            is_pend = m["date"] > end_d
            b["buys"].append({
                "date": m["date"],
                "nav": None if is_pend else 2.75,
                "mult": round(m["amount"] / base_amt, 2),
                "amount": m["amount"],
                "shares": None if is_pend else round(m["amount"] / 2.75, 4),
                "manual": True,
                "id": m["id"],
                "pending": is_pend,
                "input_date": m["date"],
            })
        b["buys"].sort(key=lambda x: (x["date"], 1 if x.get("manual") else 0,
                                      x.get("id") or 0))
        b["manual_buys"] = list(manuals)
        if b.get("pending_buy") and b["pending_buy"]["month"] in manual_months:
            b["pending_buy"] = None
        elif (b.get("pending_buy")
              and b["plan"]["start"][:7] in manual_months):
            b["pending_buy"] = None
    # 四十九轮：自动买入金额随基础金额等比缩放（生产引擎语义——重放时
    # buys 按当前 base 重算，轮均倍数对基础金额不变），否则期望月投反推
    # 会因「倍数随 base 漂移」在 mock 上发散（真实后端无此问题）
    factor = (b["plan"]["base"] or 1000.0) / 1000.0
    if abs(factor - 1.0) > 1e-9:
        for x in b["buys"]:
            if not x.get("manual"):
                x["amount"] = round(x["amount"] * factor, 2)
                if x.get("shares") is not None:
                    x["shares"] = round(x["shares"] * factor, 4)
        for t in b.get("tps", []):
            t["invested"] = round(t["invested"] * factor, 2)
            t["net_profit"] = round(t["net_profit"] * factor, 2)
            t["sub_fee"] = round(t["sub_fee"] * factor, 2)
            t["redeem_fee"] = round(t["redeem_fee"] * factor, 2)
        if b.get("next_buy") and b["next_buy"].get("amount") is not None:
            b["next_buy"]["amount"] = round(b["next_buy"]["amount"] * factor, 2)
    return b


@pytest.fixture
def mock_plan_full(page):
    bt_calls = []
    deleted = set()
    manuals = []
    next_id = [1]
    active = {"code": "000311"}
    prefs = {
        "000311": {"name": "景顺长城沪深300指数增强A", "method": "dd_ladder",
                   "tp": 0.20, "base": 1000.0, "buy_day": 10,
                   "start": "2026-12-02"},
        "110030": {"name": "易方达沪深300量化增强A", "method": "dd_ladder",
                   "tp": 0.20, "base": 1000.0, "buy_day": 10,
                   "start": "2026-12-02"},
    }

    def plan_payload():
        c = active["code"]
        p = prefs[c]
        b = _plan_body(deleted, manuals)
        b["fund"] = {"code": c, "name": p["name"], "fund_type": "指数型-股票"}
        return b

    def handler(route):
        if route.request.method == "GET" and "/api/funds?" in route.request.url:
            q = parse_qs(urlparse(route.request.url).query).get("q", [""])[0]
            hits = []
            if q and ("110030" in q or "易方达" in q):
                hits = [{"code": "110030", "name": "易方达沪深300量化增强A",
                         "fund_type": "指数型-股票"}]
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"status": "up", "total": len(hits),
                                           "funds": hits}))
            return
        if route.request.method == "POST":
            path = urlparse(route.request.url).path
            if path.endswith("/config"):
                body = json.loads(route.request.post_data or "{}")
                bt_calls.append(("config", body))
                c = body["code"]
                p = prefs.setdefault(c, {"name": c})
                for k in ("method", "tp", "base", "buy_day", "start"):
                    if body.get(k) is not None:
                        p[k] = body[k]
                if body.get("set_active"):
                    active["code"] = c
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps({"status": "up", "code": c,
                                               "active_code": active["code"],
                                               **p}))
                return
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
            if path.endswith("/delete-manual-buy"):
                body = json.loads(route.request.post_data or "{}")
                manuals[:] = [m for m in manuals if m["id"] != body["id"]]
                bt_calls.append(("delete-manual-buy", body))
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps({"status": "up",
                                               "code": body["code"],
                                               "manual_buys": manuals}))
                return
            if path.endswith("/config"):
                body = json.loads(route.request.post_data or "{}")
                bt_calls.append(("config", body))
                c = body["code"]
                p = prefs.setdefault(c, {"name": c})
                for k in ("method", "tp", "base", "buy_day", "start"):
                    if body.get(k) is not None:
                        p[k] = body[k]
                if body.get("set_active"):
                    active["code"] = c
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps({"status": "up", "code": c,
                                               "active_code": active["code"],
                                               **p}))
                return
            if path.endswith("/manual-buy"):
                body = json.loads(route.request.post_data or "{}")
                item = {"id": next_id[0], "date": body["date"],
                        "amount": float(body["amount"])}
                next_id[0] += 1
                manuals.append(item)
                bt_calls.append(("manual-buy", body))
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps({"status": "up",
                                               "code": body["code"],
                                               "item": item,
                                               "manual_buys": manuals}))
                return
            bt_calls.append(route.request)
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(BACKTEST_BODY))
            return
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps(plan_payload()))

    # plan* 不匹配子路径（Playwright * 不跨 /），删除/恢复/手动需显式注册；
    # /api/funds?q= 搜索（尾缀通配，避免 **/api/funds?* 抢先吞掉子路径）
    page.route("**/api/funds?q=*", handler)
    page.route("**/api/funds/dca/plan*", handler)
    page.route("**/api/funds/dca/plan/delete-buy", handler)
    page.route("**/api/funds/dca/plan/restore-buy", handler)
    page.route("**/api/funds/dca/plan/manual-buy", handler)
    page.route("**/api/funds/dca/plan/delete-manual-buy", handler)
    page.route("**/api/funds/dca/plan/config", handler)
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
        # 七十轮：记录与研究收进默认收起的折叠区，先展开再断言可见性
        page.locator("[data-plan-records] summary").click()
        page.locator("[data-plan-research] > summary").click()
        expect(page.locator(".dc-value.mono", has_text="2026-12-02")
              .first).to_be_visible()
        expect(page.locator(".dc-item", has_text="本期预估金额")
              ).to_contain_text("2,000 元")
        expect(page.locator(".dc-item", has_text="预估倍数")
              ).to_contain_text("2×")
        expect(page.locator(".dc-item", has_text="当前回撤").first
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

    def test_base_amount_editable_only_in_dialog(self, servers, page, mock_plan):
        """E2E-508（三十五轮追修，六十二轮改）：页头参数条移除——页面上没有可编辑
        的基础金额 / 期望月投 / 止盈点控件，摘要行只读回显落库的基础 1,000 元；
        改基础金额只能走「设置计划」弹窗：填 2000 保存 → POST /config 带
        base=2000 → 摘要行更新为 2,000 元。仅查看页面不产生任何写请求。"""
        _, frontend_port = servers
        _open_plan(page, frontend_port)
        head = page.get_by_role("heading", name="我的定投计划")
        expect(head).to_contain_text("基础 1,000 元", timeout=10_000)
        expect(head).to_contain_text("止盈 20%")
        expect(page.locator("[data-plan-params]")).to_have_count(0)
        expect(page.get_by_role("spinbutton", name="每期基础金额")).to_have_count(0)
        expect(page.get_by_role("spinbutton", name="期望月投")).to_have_count(0)
        expect(page.get_by_role("combobox", name="止盈点")).to_have_count(0)
        assert not [c for c in mock_plan if isinstance(c, tuple)], "仅查看不应落库"

        page.get_by_role("button", name="设置计划").click()
        dlg = page.get_by_role("dialog", name="定投计划设置")
        base_in = dlg.get_by_role("spinbutton", name="计划基础金额")
        base_in.fill("2000")
        base_in.press("Tab")
        dlg.get_by_role("button", name="保存并生效").click()
        expect(dlg).to_be_hidden(timeout=10_000)
        cfg = [c for c in mock_plan if isinstance(c, tuple) and c[0] == "config"]
        assert cfg and cfg[-1][1].get("base") == 2000, cfg
        expect(head).to_contain_text("基础 2,000 元", timeout=10_000)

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
        """无止盈轮次（四十六轮改）：该项按 1.0× 退化显示（hint=÷ 基础 …
        月均=基础），首次止盈后才出实际倍数。（六十七轮改：轮况摘要在
        「数据详情」抽屉内，先展开再断言可见。）"""
        _, frontend_port = servers
        _open_plan(page, frontend_port)
        page.locator("[data-plan-details] summary").click()
        item = page.locator(".dc-grid", has_text="本轮开始日") \
            .locator(".dc-item", has_text="止盈轮均月投入")
        expect(item).to_be_visible()
        expect(item).to_contain_text("1.00×")
        expect(item).to_contain_text("月均 1,000 元")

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
        page.locator("[data-plan-records] summary").click()   # 七十轮：表收进折叠区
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

    def test_manual_buy_add_replace_and_delete(self, servers, page,
                                               mock_plan_full):
        """E2E-513（三十九轮）：点「+ 添加记录」→ 弹窗预填日期与金额 →
        填 2027-02-15、1800 提交 → POST manual-buy → 弹窗关闭、成功提示显示、
        表内出现带「手动」徽章的 2027-02-15 行且原 2027-02-10 自动行被替代；
        点该手动行「删除」→ POST delete-manual-buy → 该行移除且不出现
        「已手动删除的期次」。"""
        _, frontend_port = servers
        _open_plan(page, frontend_port)
        page.locator("[data-plan-records] summary").click()   # 七十轮：表收进折叠区
        card = page.locator(".card", has_text="每期买入记录")
        rows = card.locator("tbody tr")
        expect(rows).to_have_count(4)

        card.get_by_role("button", name="+ 添加记录").click()
        dlg = page.get_by_role("dialog", name="手动添加定投记录")
        expect(dlg).to_be_visible()
        date_input = dlg.get_by_label("申购日（下单日）")
        amt_input = dlg.get_by_role("spinbutton", name="买入金额")
        expect(date_input).to_have_value(re.compile(r"^\d{4}-\d{2}-\d{2}$"))
        expect(amt_input).to_have_value("1000")

        date_input.fill("2027-02-15")
        amt_input.fill("1800")
        amt_input.press("Tab")
        dlg.get_by_role("button", name="确定添加").click()

        expect(dlg).to_be_hidden(timeout=10_000)
        expect(page.locator("p.note", has_text="已添加 2027-02-15 手动定投记录")
              ).to_be_visible()
        # 同月 2027-02-10 自动行被替代，总行数仍为 4
        expect(rows).to_have_count(4)
        expect(card).not_to_contain_text("2027-02-10")
        m_row = card.locator("tbody tr", has_text="2027-02-15")
        expect(m_row).to_contain_text("手动")
        expect(m_row).to_contain_text("1,800 元")
        assert any(isinstance(c, tuple) and c[0] == "manual-buy"
                   and c[1]["date"] == "2027-02-15"
                   and c[1]["amount"] == 1800
                   for c in mock_plan_full)

        # 删除该手动行：直接移除，不进入「已手动删除的期次」
        m_row.get_by_role("button", name="删除").click()
        expect(card.locator("tbody tr", has_text="2027-02-15")
              ).to_have_count(0, timeout=10_000)
        expect(page.locator("p.note", has_text="已手动删除的期次")
              ).to_have_count(0)
        assert any(isinstance(c, tuple) and c[0] == "delete-manual-buy"
                   and c[1]["id"] == 1
                   for c in mock_plan_full)

    def test_manual_buy_pending_nav(self, servers, page):
        """E2E-514（三十九轮）：添加晚于最新净值日（2026-12-01）的手动记录
        2026-12-03 → 表内显示「手动」「待净值」徽章，净值与份额显 —，
        行动卡切为「已完成 ✓」不再显示「本期预估金额」。"""
        _, frontend_port = servers
        manuals = []

        def handler(route):
            if route.request.method == "POST":
                body = json.loads(route.request.post_data or "{}")
                item = {"id": 1, "date": body["date"],
                        "amount": float(body["amount"])}
                manuals.append(item)
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps({"status": "up",
                                               "code": body["code"],
                                               "item": item,
                                               "manual_buys": manuals}))
                return
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(_plan_body(manuals=manuals,
                                                     base_body=PLAN_BODY)))

        page.route("**/api/funds/dca/plan*", handler)
        page.route("**/api/funds/dca/plan/manual-buy", handler)

        _open_plan(page, frontend_port)
        page.locator("[data-plan-records] summary").click()   # 七十轮：表收进折叠区
        card = page.locator(".card", has_text="每期买入记录")
        card.get_by_role("button", name="+ 添加记录").click()
        dlg = page.get_by_role("dialog", name="手动添加定投记录")
        # 有 pending_buy=2000 时金额自动预填 2000
        expect(dlg.get_by_role("spinbutton", name="买入金额")
              ).to_have_value("2000")
        dlg.get_by_label("申购日（下单日）").fill("2026-12-03")
        dlg.get_by_role("button", name="确定添加").click()

        expect(dlg).to_be_hidden(timeout=10_000)
        p_row = card.locator("tbody tr", has_text="2026-12-03")
        expect(p_row).to_contain_text("手动")
        expect(p_row).to_contain_text("待净值")
        expect(p_row).to_contain_text("2,000 元")
        # 净值列与份额列为 —
        expect(p_row.locator("td").nth(1)).to_have_text("—")
        expect(p_row.locator("td").nth(4)).to_have_text("—")
        # 行动卡不再显示待扣预告
        expect(page.locator(".dc-item", has_text="本期扣款")
              ).to_contain_text("已完成 ✓")
        expect(page.locator(".dc-item", has_text="本期预估金额")
              ).to_have_count(0)

    def test_manual_buy_validation_blocks_invalid(self, servers, page,
                                                  mock_plan_full):
        """E2E-515（三十九轮）：清空日期或金额为 0 时阻止提交、展示校验
        提示，不发无效请求。"""
        _, frontend_port = servers
        _open_plan(page, frontend_port)
        page.locator("[data-plan-records] summary").click()   # 七十轮：表收进折叠区
        card = page.locator(".card", has_text="每期买入记录")
        card.get_by_role("button", name="+ 添加记录").click()
        dlg = page.get_by_role("dialog", name="手动添加定投记录")

        # 空日期拦截
        dlg.get_by_label("申购日（下单日）").fill("")
        dlg.get_by_role("button", name="确定添加").click()
        expect(dlg).to_be_visible()
        expect(dlg.get_by_role("alert")).to_contain_text("申购日")

        # 金额为 0 拦截
        dlg.get_by_label("申购日（下单日）").fill("2027-02-15")
        amt_input = dlg.get_by_role("spinbutton", name="买入金额")
        amt_input.fill("0")
        amt_input.press("Tab")
        dlg.get_by_role("button", name="确定添加").click()
        expect(dlg).to_be_visible()
        expect(dlg.get_by_role("alert")).to_contain_text("大于 0")
        assert not any(isinstance(c, tuple) and c[0] == "manual-buy"
                       for c in mock_plan_full)

    def test_plan_tp_change_in_dialog_persists_and_reloads(self, servers, page):
        """E2E-516（四十轮，六十二轮改）：止盈点在「设置计划」弹窗里改——
        20%→25% → 保存并生效 → POST /config 带完整参数 → 提示、页头摘要与
        参考卡同步 25%；切去其他页再点侧栏「定投计划」重进（不带 ?tp=）、整页
        刷新，页头摘要仍显示 25%，重开弹窗仍回显 25%。"""
        _, frontend_port = servers
        saved = {"tp": 0.20}
        config_calls = []

        def handler(route):
            if route.request.method == "POST":
                body = json.loads(route.request.post_data or "{}")
                saved["tp"] = float(body["tp"])
                config_calls.append(body)
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps({"status": "up",
                                               "code": body["code"],
                                               "tp": saved["tp"]}))
                return
            qs = parse_qs(urlparse(route.request.url).query)
            eff_tp = float(qs["tp"][0]) if "tp" in qs else saved["tp"]
            b = _plan_body(base_body=PLAN_BODY_FULL)
            b["plan"]["tp"] = eff_tp
            b["saved_tp"] = saved["tp"]
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(b))

        page.route("**/api/funds/dca/plan*", handler)
        page.route("**/api/funds/dca/plan/config", handler)

        _open_plan(page, frontend_port)
        head = page.get_by_role("heading", name="我的定投计划")
        expect(head).to_contain_text("止盈 20%", timeout=10_000)
        page.get_by_role("button", name="设置计划").click()
        dlg = page.get_by_role("dialog", name="定投计划设置")
        sel = dlg.get_by_label("计划止盈点")
        expect(sel).to_have_value("0.2")
        sel.select_option("0.25")
        dlg.get_by_role("button", name="保存并生效").click()
        expect(dlg).to_be_hidden(timeout=10_000)
        expect(page.locator("p.note.ps-status", has_text="止盈 25%")
              ).to_be_visible(timeout=10_000)
        expect(page.locator(".card", has_text="历史模拟参考")
              ).to_contain_text("止盈 25%")
        expect(head).to_contain_text("止盈 25%")
        # 弹窗保存下发完整参数；该计划未钉住过期望月投 → 字段跟随 基础×倍数
        # （1000 × 轮均倍数 1.5 = 1500）
        assert config_calls == [{
            "code": "000311", "method": "dd_ladder", "tp": 0.25, "base": 1000,
            "buy_day": 10, "start": "2026-12-02", "set_active": True,
            "target": 1500,
        }]

        # 切走再点侧栏「定投计划」重进（无 ?tp=），仍回显已保存的 25%
        page.get_by_role("button", name="金融危机史").click()
        page.get_by_role("button", name="定投计划").click()
        expect(head).to_be_visible()
        expect(head).to_contain_text("止盈 25%", timeout=10_000)
        expect(page.locator(".card", has_text="历史模拟参考")
              ).to_contain_text("止盈 25%")
        page.get_by_role("button", name="设置计划").click()
        expect(page.get_by_role("dialog", name="定投计划设置")
              .get_by_label("计划止盈点")).to_have_value("0.25")
        page.get_by_role("button", name="取消").click()

        # 整页刷新无 ?tp= 重载，仍自动从服务端加载已保存的 25%
        page.goto(f"http://127.0.0.1:{frontend_port}/data/dca-plan")
        expect(head).to_be_visible()
        expect(head).to_contain_text("止盈 25%", timeout=10_000)

    def test_plan_tp_deeplink_overrides_saved(self, servers, page):
        """E2E-517（四十轮）：库内已保存 25%，通过深链接 ?tp=0.3 访问时
        优先按 30% 请求并展示 30%，且不触发 POST config 覆写库值。"""
        _, frontend_port = servers
        get_urls = []
        config_calls = []

        def handler(route):
            if route.request.method == "POST":
                config_calls.append(route.request.url)
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps({"status": "up"}))
                return
            get_urls.append(route.request.url)
            qs = parse_qs(urlparse(route.request.url).query)
            eff_tp = float(qs["tp"][0]) if "tp" in qs else 0.25
            b = _plan_body(base_body=PLAN_BODY_FULL)
            b["plan"]["tp"] = eff_tp
            b["saved_tp"] = 0.25
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(b))

        page.route("**/api/funds/dca/plan*", handler)
        page.route("**/api/funds/dca/plan/config", handler)

        page.goto(f"http://127.0.0.1:{frontend_port}/data/dca-plan"
                  "?code=000311&tp=0.3")
        expect(page.get_by_role("heading", name="我的定投计划")).to_be_visible()
        # 页头参数条已移除：深链接覆盖值显示在只读摘要里，不被库内的 25% 顶掉
        expect(page.get_by_role("heading", name="我的定投计划")
              ).to_contain_text("止盈 30%", timeout=10_000)
        expect(page.locator(".card", has_text="历史模拟参考")
              ).to_contain_text("止盈 30%")
        assert any("tp=0.3" in u for u in get_urls), get_urls
        assert config_calls == []

    def test_plan_config_switch_fund_and_persist(self, servers, page):
        """E2E-518（四十一轮）：点「设置计划」→ 搜索 110030 并点选 → 修改
        方式/止盈点/金额/扣款日/起始日 → 保存并生效 → POST /config 带
        set_active=True 与完整参数 → 页面切换至 110030；整页无参数刷新仍记住。"""
        _, frontend_port = servers
        state = {
            "active_code": "000311",
            "prefs": {
                "000311": {"name": "景顺长城沪深300指数增强A",
                           "method": "dd_ladder", "tp": 0.20,
                           "base": 1000.0, "buy_day": 10,
                           "start": "2026-12-02"},
                "110030": {"name": "易方达沪深300量化增强A",
                           "method": "dd_ladder", "tp": 0.20,
                           "base": 1000.0, "buy_day": 10,
                           "start": "2026-12-02"},
            },
        }
        config_calls = []
        search_urls = []

        def funds_handler(route):
            search_urls.append(route.request.url)
            q = parse_qs(urlparse(route.request.url).query).get("q", [""])[0]
            hits = []
            if "110030" in q or "易方达" in q:
                hits = [{"code": "110030", "name": "易方达沪深300量化增强A",
                         "fund_type": "指数型-股票"}]
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"status": "up", "total": len(hits),
                                           "funds": hits}))

        def plan_handler(route):
            if route.request.method == "POST":
                body = json.loads(route.request.post_data or "{}")
                config_calls.append(body)
                c = body["code"]
                p = state["prefs"].setdefault(c, {"name": c})
                for k in ("method", "tp", "base", "buy_day", "start"):
                    if body.get(k) is not None:
                        p[k] = body[k]
                if body.get("set_active"):
                    state["active_code"] = c
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps({"status": "up", "code": c,
                                               "active_code": state["active_code"],
                                               **p}))
                return
            c = state["active_code"]
            p = state["prefs"][c]
            b = _plan_body(base_body=PLAN_BODY_FULL)
            b["fund"]["code"] = c
            b["fund"]["name"] = p["name"]
            b["plan"].update({"method": p["method"], "tp": p["tp"],
                              "base": p["base"], "buy_day": p["buy_day"],
                              "start": p["start"]})
            b["active_code"] = c
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(b))

        page.route("**/api/funds?*", funds_handler)
        page.route("**/api/funds/dca/plan*", plan_handler)
        page.route("**/api/funds/dca/plan/config", plan_handler)

        _open_plan(page, frontend_port)
        expect(page.get_by_role("heading", name="我的定投计划")
              ).to_contain_text("000311")

        page.get_by_role("button", name="设置计划").click()
        dlg = page.get_by_role("dialog", name="定投计划设置")
        expect(dlg).to_be_visible()

        dlg.get_by_label("搜索基金").fill("110030")
        hit = dlg.locator(".fund-pick-item", has_text="易方达沪深300量化增强A")
        expect(hit).to_be_visible(timeout=5_000)
        hit.click()
        expect(dlg).to_contain_text("110030 易方达沪深300量化增强A")

        dlg.get_by_label("定投方式").select_option("pl_ladder")
        dlg.get_by_label("计划止盈点").select_option("0.25")
        base_in = dlg.get_by_role("spinbutton", name="计划基础金额")
        base_in.fill("2000")
        base_in.press("Tab")
        day_in = dlg.get_by_role("spinbutton", name="每月扣款日")
        day_in.fill("15")
        day_in.press("Tab")
        dlg.get_by_label("计划起始日").fill("2026-11-15")
        dlg.get_by_role("button", name="保存并生效").click()

        expect(dlg).to_be_hidden(timeout=10_000)
        expect(page.locator("p.note", has_text="已保存定投计划：110030")
              ).to_be_visible()
        expect(page.get_by_role("heading", name="我的定投计划")
              ).to_contain_text("110030 易方达沪深300量化增强A")
        expect(page.get_by_role("heading", name="我的定投计划")
              ).to_contain_text("每月 15 号")
        expect(page.get_by_role("heading", name="我的定投计划")
              ).to_contain_text("止盈 25%")
        expect(page.get_by_role("heading", name="我的定投计划")
              ).to_contain_text("基础 2,000 元")
        assert any("q=110030" in u for u in search_urls)
        assert config_calls == [{
            "code": "110030", "method": "pl_ladder", "tp": 0.25,
            "base": 2000, "buy_day": 15, "start": "2026-11-15",
            "set_active": True,
            # 未钉住过的计划：弹窗期望月投跟随 基础×倍数（新基础 2000 ×
            # 轮均倍数 1.5 = 3000），保存时首次钉住（五十七轮语义，六十二轮保留）
            "target": 3000,
        }]

        # 无参数整页刷新 /data/dca-plan，仍自动恢复 110030 及全部保存参数
        page.goto(f"http://127.0.0.1:{frontend_port}/data/dca-plan")
        expect(page.get_by_role("heading", name="我的定投计划")
              ).to_contain_text("110030 易方达沪深300量化增强A", timeout=10_000)
        expect(page.get_by_role("heading", name="我的定投计划")
              ).to_contain_text("基础 2,000 元", timeout=10_000)
        expect(page.get_by_role("heading", name="我的定投计划")
              ).to_contain_text("止盈 25%")

    def test_plan_config_search_empty_and_validation(self, servers, page):
        """E2E-519（四十一轮）：搜不存在关键词显「未找到匹配基金」；金额填 50
        被校验拦截、弹窗显错误提示且不发 POST /config。"""
        _, frontend_port = servers
        config_calls = []

        def funds_handler(route):
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"status": "up", "total": 0,
                                           "funds": []}))

        def plan_handler(route):
            if route.request.method == "POST":
                config_calls.append(route.request.url)
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps({"status": "up"}))
                return
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(PLAN_BODY))

        page.route("**/api/funds?*", funds_handler)
        page.route("**/api/funds/dca/plan*", plan_handler)
        page.route("**/api/funds/dca/plan/config", plan_handler)

        _open_plan(page, frontend_port)
        page.get_by_role("button", name="设置计划").click()
        dlg = page.get_by_role("dialog", name="定投计划设置")
        dlg.get_by_label("搜索基金").fill("zzzzzz")
        expect(dlg.locator(".fund-pick-empty", has_text="未找到匹配基金")
              ).to_be_visible(timeout=5_000)

        base_in = dlg.get_by_role("spinbutton", name="计划基础金额")
        base_in.fill("50")
        base_in.press("Tab")
        dlg.get_by_role("button", name="保存并生效").click()
        expect(dlg).to_be_visible()
        expect(dlg.get_by_role("alert")).to_contain_text("100")
        assert config_calls == []

    def test_nav_info_card_renders_latest_adj_peak_and_dates(self, servers,
                                                             page, mock_plan):
        """E2E-520（四十二轮；六十七轮改：锚点行移入「数据详情」抽屉，先展开
        再断言）：展示最新单位与累计净值+日期、回测复权净值+复权因子、
        历史峰值+峰值出现日期+当前回撤、以及回测起点基准+起点日期。"""
        _, frontend_port = servers
        _open_plan(page, frontend_port)
        page.locator("[data-plan-details] summary").click()
        card = page.locator("[data-nav-info]")
        expect(card).to_be_visible()
        c_unit = card.locator(".dc-item", has_text="最新单位净值")
        expect(c_unit).to_contain_text("2.5070")
        expect(c_unit).to_contain_text("2026-12-01")
        expect(c_unit).to_contain_text("2.9120")
        c_adj = card.locator(".dc-item", has_text="回测复权净值")
        expect(c_adj).to_contain_text("2.9064")
        expect(c_adj).to_contain_text("2026-12-01")
        expect(c_adj).to_contain_text("1.1593×")
        c_peak = card.locator(".dc-item", has_text="历史峰值")
        expect(c_peak).to_contain_text("3.7213")
        expect(c_peak).to_contain_text("2021-02-10")
        expect(c_peak).to_contain_text("-21.9%")
        c_base = card.locator(".dc-item", has_text="回测起点基准")
        expect(c_base).to_contain_text("1.0000")
        expect(c_base).to_contain_text("2013-10-29")

    def test_nav_history_chart_dialog_three_lines(self, servers, page,
                                                  mock_plan_full):
        """E2E-521（四十三轮）：点「净值走势」→ GET /api/funds/000311/navs →
        弹窗渲染 ECharts 三线图（单位/累计/回测复权）与净值日数副标题；
        切换基金到 110030 后再点按钮，弹窗随新基金刷新。"""
        _, frontend_port = servers
        nav_calls = []

        def navs_handler(route):
            code = route.request.url.split("/api/funds/")[1].split("/navs")[0]
            nav_calls.append(code)
            n = 60
            navs = [{"date": f"2024-{(i // 28) + 1:02d}-{(i % 28) + 1:02d}",
                     "unit_nav": round(1.0 + i * 0.01, 4),
                     "accum_nav": round(1.05 + i * 0.012, 4),
                     "pct_chg": 1.0, "unit_money": None, "source": "em"}
                    for i in range(n)]
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"status": "up", "code": code,
                                           "count": n, "navs": navs,
                                           "risk": None}))

        page.route("**/api/funds/*/navs*", navs_handler)

        _open_plan(page, frontend_port)
        console_errors = []
        page.on("console", lambda m: console_errors.append(m.text)
                if m.type == "error" else None)
        page.on("pageerror", lambda e: console_errors.append(str(e)))
        page.get_by_role("button", name="净值走势").click()
        dlg = page.get_by_role("dialog", name=re.compile("净值历史走势"))
        expect(dlg).to_be_visible(timeout=5_000)
        expect(dlg).to_contain_text("000311 景顺长城沪深300指数增强A")
        expect(dlg).to_contain_text("60 个净值日")
        chart = dlg.locator("[data-dca-nav-chart] canvas")
        expect(chart.first).to_be_visible(timeout=5_000)
        series = page.evaluate("window.__dcaNavChart?.getOption()?.series"
                               "?.map(s => s.name)")
        assert series == ["单位净值", "累计净值", "回测复权净值"], series
        adj_data = page.evaluate(
            "window.__dcaNavChart?.getOption()?.series[2]?.data")
        # 首日 pct_chg=1% 已按 1.01 链乘（引擎同款口径），非归一 1.0
        assert adj_data and len(adj_data) == 60
        assert adj_data[0] == pytest.approx(1.01, abs=1e-6)
        assert nav_calls == ["000311"]

        # 切换基金到 110030 后再点「净值走势」，弹窗随新基金刷新
        page.keyboard.press("Escape")
        page.get_by_role("button", name="设置计划").click()
        cfg_dlg = page.get_by_role("dialog", name="定投计划设置")
        cfg_dlg.get_by_label("搜索基金").fill("110030")
        hit = cfg_dlg.locator(".fund-pick-item", has_text="易方达沪深300量化增强A")
        expect(hit).to_be_visible(timeout=5_000)
        hit.click()
        cfg_dlg.get_by_role("button", name="保存并生效").click()
        expect(cfg_dlg).to_be_hidden(timeout=10_000)
        expect(page.get_by_role("heading", name="我的定投计划")
              ).to_contain_text("110030", timeout=10_000)

        page.get_by_role("button", name="净值走势").click()
        dlg2 = page.get_by_role("dialog", name=re.compile("净值历史走势"))
        expect(dlg2).to_be_visible(timeout=5_000)
        expect(dlg2).to_contain_text("110030 易方达沪深300量化增强A")
        assert nav_calls == ["000311", "110030"]

    def test_config_dialog_target_field_derives_base(self, servers, page,
                                                     mock_plan_full):
        """E2E-526（四十五轮追改）：「设置计划」弹窗内新增「期望月投（可选）」
        字段——填 3000 后基础金额自动反推为 2000（轮均倍数 1.5×），保存后
        POST /config 的 base 即 2000。"""
        _, frontend_port = servers
        _open_plan(page, frontend_port)
        page.get_by_role("button", name="设置计划").click()
        dlg = page.get_by_role("dialog", name="定投计划设置")
        expect(dlg).to_be_visible()
        expect(dlg).to_contain_text("反推倍数 1.5×（已完成止盈轮次）")

        target_in = dlg.get_by_role("spinbutton", name="期望月投金额")
        expect(target_in).to_be_enabled()
        target_in.click()
        target_in.type("3000", delay=40)
        base_in = dlg.get_by_role("spinbutton", name="计划基础金额")
        expect(base_in).to_have_value("2000", timeout=5_000)

        dlg.get_by_role("button", name="保存并生效").click()
        expect(dlg).to_be_hidden(timeout=10_000)
        cfg = [c for c in mock_plan_full
               if isinstance(c, tuple) and c[0] == "config"]
        assert cfg and cfg[-1][1].get("base") == 2000, cfg

    def test_config_dialog_target_enabled_without_rounds(self, servers, page,
                                                         mock_plan):
        """E2E-527（四十八轮改）：无止盈轮次时设置弹窗内的期望月投字段用
        历史回测轮均倍数反推（1.391×），说明文案含「历史回测」。键入 1391 →
        基础金额反推为 1000 → 保存后 POST /config 落库 base=1000。"""
        _, frontend_port = servers
        _open_plan(page, frontend_port)
        page.get_by_role("button", name="设置计划").click()
        dlg = page.get_by_role("dialog", name="定投计划设置")
        expect(dlg).to_be_visible()
        target_in = dlg.get_by_role("spinbutton", name="期望月投金额")
        expect(target_in).to_be_enabled(timeout=5_000)
        expect(dlg).to_contain_text("历史回测")
        # 四十六轮追修：模拟真实用户逐字键入（type 而非 fill），验证响应式
        # watch 驱动的反推（@change 事件在部分输入路径不可靠）
        target_in.click()
        target_in.type("1391", delay=60)
        base_in = dlg.get_by_role("spinbutton", name="计划基础金额")
        expect(base_in).to_have_value("1000", timeout=5_000)
        dlg.get_by_role("button", name="保存并生效").click()
        expect(dlg).to_be_hidden(timeout=10_000)
        cfg = [c for c in mock_plan
               if isinstance(c, tuple) and c[0] == "config"]
        assert cfg and cfg[-1][1].get("base") == 1000, cfg

    def test_config_dialog_shows_pin_and_derived(self, servers, page):
        """E2E-544（六十二轮）：「设置计划」弹窗并列展示期望月投的两个口径——
        字段预填钉住值（saved_prefs.target=2894），下方「按当前倍数推算」给出
        基础×倍数（1000 × 1.391 = 1391，倍数取自历史回测 1391 元 ÷ 1000 元）、
        标出差额「比上方填写值少 1,503 元」并提供「采用推算值」；页面上不再出现
        期望月投。纯查看不触发 POST /config。"""
        _, frontend_port = servers
        posts = []

        def plan_handler(route):
            if route.request.method == "POST":
                posts.append(route.request.post_data)
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps({"status": "up", "code": "000311"}))
                return
            b = _plan_body(base_body=PLAN_BODY)   # 无止盈轮次 → 倍数取自历史回测 1.391×
            b["saved_prefs"] = {"tp": 0.2, "method": "dd_ladder", "base": 1000.0,
                                "buy_day": 10, "start": "2026-12-02",
                                "target": 2894.0}
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(b))

        page.route("**/api/funds/dca/plan*", plan_handler)
        page.route("**/api/funds/dca/plan/config", plan_handler)

        _open_plan(page, frontend_port)
        head = page.get_by_role("heading", name="我的定投计划")
        expect(head).to_contain_text("基础 1,000 元", timeout=10_000)
        expect(head).not_to_contain_text("期望月投")
        expect(head).not_to_contain_text("2,894")

        page.get_by_role("button", name="设置计划").click()
        dlg = page.get_by_role("dialog", name="定投计划设置")
        expect(dlg).to_be_visible()
        target_in = dlg.get_by_role("spinbutton", name="期望月投金额")
        expect(target_in).to_be_enabled()
        expect(target_in).to_have_value("2894")
        ref = dlg.locator("[data-cfg-target-ref]")
        expect(ref.locator("[data-cfg-target-pin]")).to_have_text("已钉住 2,894 元")
        # 倍数写够小数位：toFixed(2) 会把 1.391 显示成 1.39×，按公式心算对不上
        # （整行精确匹配——带空格的否定断言会被空白规范化折成「1.39」而误命中）
        expect(ref.locator("[data-cfg-target-derived]")).to_have_text(
            re.compile(r"^基础 1,000 元 × 1\.391 ＝ 1,391 元$"))
        expect(dlg.locator("label[for=dca-cfg-target]")).to_contain_text(
            "反推倍数 1.391×（历史回测）")
        expect(ref).to_contain_text("同策略全史回测")
        expect(ref).to_contain_text("1,391 元 ÷ 回测基础 1,000 元")
        expect(ref.locator("[data-cfg-target-diff]")).to_contain_text(
            "比上方填写值少 1,503 元")
        expect(dlg.get_by_role("button", name="采用推算值")).to_be_visible()
        page.wait_for_timeout(700)
        assert posts == [], "仅打开弹窗查看不应落库"

    def test_config_dialog_untouched_save_keeps_pin(self, servers, page):
        """E2E-545（六十二轮，钉住值被静默改写的回归）：计划已钉住期望月投
        2894，而当前倍数已漂移到 1.391×（推算值 1391）——打开「设置计划」只改
        实际申购费率（期望月投一个字没动）保存 → POST /config 的 target 仍是
        2894（旧逻辑「没手改 → 钉派生预览」会把它改写成 1391）；只改基础金额
        保存，钉住值同样不动；点「采用推算值」后再保存才落推算值，且「采用」
        不反推、不改基础金额。"""
        _, frontend_port = servers
        state = {"target": 2894.0, "sub_rate": None, "base": 1000.0}
        posts = []

        def plan_handler(route):
            if route.request.method == "POST":
                body = json.loads(route.request.post_data or "{}")
                posts.append(body)
                for k in ("target", "base"):
                    if body.get(k) is not None:
                        state[k] = body[k]
                if "sub_rate" in body:
                    state["sub_rate"] = body["sub_rate"]
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps({"status": "up", "code": "000311"}))
                return
            b = _plan_body(base_body=PLAN_BODY)
            b["plan"]["base"] = state["base"]
            b["plan"]["sub_rate"] = (state["sub_rate"] if state["sub_rate"] is not None
                                     else 0.0015)
            b["plan"]["sub_rate_custom"] = state["sub_rate"] is not None
            b["saved_prefs"] = {"target": state["target"],
                                "sub_rate": state["sub_rate"]}
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(b))

        page.route("**/api/funds/dca/plan*", plan_handler)
        page.route("**/api/funds/dca/plan/config", plan_handler)
        full = {"code": "000311", "method": "dd_ladder", "tp": 0.2, "base": 1000,
                "buy_day": 10, "start": "2026-12-02", "set_active": True,
                "target": 2894}

        _open_plan(page, frontend_port)

        # ① 只改实际申购费率：期望月投没动 → target 仍是钉住的 2894
        page.get_by_role("button", name="设置计划").click()
        dlg = page.get_by_role("dialog", name="定投计划设置")
        target_in = dlg.get_by_role("spinbutton", name="期望月投金额")
        base_in = dlg.get_by_role("spinbutton", name="计划基础金额")
        expect(target_in).to_have_value("2894")
        sub_in = dlg.get_by_role("spinbutton", name="实际申购费率")
        sub_in.fill("0.12")
        sub_in.press("Tab")
        dlg.get_by_role("button", name="保存并生效").click()
        expect(dlg).to_be_hidden(timeout=10_000)
        assert len(posts) == 1, posts
        assert {k: v for k, v in posts[0].items() if k != "sub_rate"} == full, posts[0]
        assert abs(posts[0]["sub_rate"] - 0.0012) < 1e-9, posts[0]

        # ② 只改基础金额 1000 → 2000：有钉住值，字段不跟随（推算值 2782 只作对照）
        page.get_by_role("button", name="设置计划").click()
        expect(target_in).to_have_value("2894")
        base_in.fill("2000")
        base_in.press("Tab")
        expect(target_in).to_have_value("2894")
        ref = dlg.locator("[data-cfg-target-ref]")
        expect(ref.locator("[data-cfg-target-derived]")).to_contain_text(
            "基础 2,000 元 × 1.391")
        expect(ref.locator("[data-cfg-target-diff]")).to_contain_text(
            "比上方填写值少 112 元")        # 2782 − 2894
        dlg.get_by_role("button", name="保存并生效").click()
        expect(dlg).to_be_hidden(timeout=10_000)
        assert len(posts) == 2, posts
        assert posts[1] == {**full, "base": 2000}, posts[1]   # 不带 sub_rate（未改）

        # ③ 点「采用推算值」→ 字段 2782、基础金额仍是 2000（不反推）→ 保存落 2782
        page.get_by_role("button", name="设置计划").click()
        expect(base_in).to_have_value("2000")
        expect(target_in).to_have_value("2894")
        dlg.get_by_role("button", name="采用推算值").click()
        expect(target_in).to_have_value("2782")
        page.wait_for_timeout(900)                     # 若有反推回写，此时基础金额会变
        expect(base_in).to_have_value("2000")
        expect(ref.locator("[data-cfg-target-diff]")).to_have_text("与上方填写值一致")
        expect(dlg.get_by_role("button", name="采用推算值")).to_have_count(0)
        dlg.get_by_role("button", name="保存并生效").click()
        expect(dlg).to_be_hidden(timeout=10_000)
        assert len(posts) == 3, posts
        assert posts[2] == {**full, "base": 2000, "target": 2782}, posts[2]

        # ④ 重开：字段与「已钉住」都是新值 2782，推算对照一致
        page.get_by_role("button", name="设置计划").click()
        expect(target_in).to_have_value("2782")
        expect(ref.locator("[data-cfg-target-pin]")).to_have_text("已钉住 2,782 元")
        expect(ref.locator("[data-cfg-target-diff]")).to_have_text("与上方填写值一致")
        dlg.get_by_role("button", name="取消").click()

    def test_config_dialog_unpinned_target_follows_base(self, servers, page,
                                                         mock_plan_full):
        """E2E-546（六十二轮）：没有钉住值的计划，弹窗期望月投跟随
        基础×倍数（五十七轮语义保留）——初始 1000 × 1.5 = 1500、标「尚未钉住」；
        基础改 2000 → 字段自动变 3000；编辑期间不发任何写请求；保存 →
        POST /config 带 base=2000、target=3000（首次钉住）。"""
        _, frontend_port = servers
        _open_plan(page, frontend_port)
        page.get_by_role("button", name="设置计划").click()
        dlg = page.get_by_role("dialog", name="定投计划设置")
        target_in = dlg.get_by_role("spinbutton", name="期望月投金额")
        expect(target_in).to_have_value("1500")
        expect(dlg.locator("[data-cfg-target-pin]")).to_have_text("尚未钉住")
        base_in = dlg.get_by_role("spinbutton", name="计划基础金额")
        base_in.fill("2000")
        base_in.press("Tab")
        expect(target_in).to_have_value("3000")
        expect(dlg.locator("[data-cfg-target-diff]")).to_have_text(
            "与上方填写值一致")
        page.wait_for_timeout(600)
        assert not [c for c in mock_plan_full if isinstance(c, tuple)], \
            "弹窗内编辑不应落库"
        dlg.get_by_role("button", name="保存并生效").click()
        expect(dlg).to_be_hidden(timeout=10_000)
        cfg = [c for c in mock_plan_full
               if isinstance(c, tuple) and c[0] == "config"]
        assert cfg and cfg[-1][1]["base"] == 2000, cfg
        assert cfg[-1][1]["target"] == 3000, cfg

    def test_config_dialog_target_no_self_feedback(self, servers, page,
                                                    mock_plan):
        """E2E-547（六十二轮，五十轮自反馈回归的弹窗版）：弹窗内期望月投 ↔
        基础金额的联动只在用户输入那一刻做一次——键入 2000 → 基础反推为
        round(2000 ÷ 1.391) = 1438，之后静置多个防抖周期基础金额不得漂移
        （若由派生值再反推：1438 × 1.391 → 2000 → 反推 1439 … 步步漂）；
        点「采用推算值」只改字段、不动基础金额；清空字段失焦 → 回到
        基础×倍数；全程零写请求。"""
        _, frontend_port = servers
        _open_plan(page, frontend_port)
        page.get_by_role("button", name="设置计划").click()
        dlg = page.get_by_role("dialog", name="定投计划设置")
        target_in = dlg.get_by_role("spinbutton", name="期望月投金额")
        base_in = dlg.get_by_role("spinbutton", name="计划基础金额")
        diff = dlg.locator("[data-cfg-target-diff]")
        expect(target_in).to_have_value("1391")           # 1000 × 1.391

        # ① 键入 2000 → 反推一次即停
        target_in.click()
        target_in.type("2000", delay=40)
        expect(base_in).to_have_value("1438", timeout=5_000)
        page.wait_for_timeout(1_500)
        expect(base_in).to_have_value("1438")
        expect(target_in).to_have_value("2000")
        expect(diff).to_have_text("与上方填写值一致")     # 1438 × 1.391 = 2000

        # ② 手改后再改基础（explicit 态）：字段不动，推算值变，出现「采用推算值」
        base_in.click()
        base_in.fill("1930")
        base_in.press("Tab")
        expect(target_in).to_have_value("2000")
        expect(diff).to_contain_text("比上方填写值多 685 元")   # 2685 − 2000
        dlg.get_by_role("button", name="采用推算值").click()
        expect(target_in).to_have_value("2685")
        page.wait_for_timeout(1_200)                      # 若反推回写：基础会变 1931、1932…
        expect(base_in).to_have_value("1930")
        expect(diff).to_have_text("与上方填写值一致")

        # ③ 清空字段失焦 → 回到 follow：字段 = 基础×倍数，并重新跟随基础金额
        base_in.click()
        base_in.fill("1000")
        base_in.press("Tab")
        expect(target_in).to_have_value("2685")           # explicit：先不动
        expect(diff).to_contain_text("比上方填写值少 1,294 元")  # 2685 − 1391
        target_in.click()
        target_in.fill("")
        target_in.press("Tab")
        expect(target_in).to_have_value("1391")           # 1000 × 1.391
        base_in.click()
        base_in.fill("2000")
        base_in.press("Tab")
        expect(target_in).to_have_value("2782")           # 跟随：2000 × 1.391
        assert not [c for c in mock_plan if isinstance(c, tuple)], "不应落库"
        dlg.get_by_role("button", name="取消").click()

    def test_current_profit_rate_three_decimals(self, servers, page,
                                                mock_plan):
        """E2E-534（五十九轮）：状态卡「当前浮盈」固定显示 3 位小数——
        0.123456 → +12.346%（1 位小数只能看到 +12.3%）、-0.0072 → -0.720%
        （1 位小数会抹成 -0.7%）、0.05 → +5.000%（补零）、None → —；涨跌
        着色不变。相邻回归：同卡「距止盈线」与行动卡「关注浮盈」维持 1 位
        小数（本次只改「当前浮盈」）。"""
        _, frontend_port = servers
        state = {"profit_rate": 0.123456}

        def plan_handler(route):
            b = _plan_body()
            b["state"]["profit_rate"] = state["profit_rate"]
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(b))

        page.route("**/api/funds/dca/plan*", plan_handler)
        item = page.locator(".dc-item", has_text="当前浮盈")
        for rate, shown, cls in [(0.123456, "+12.346%", "chg-up"),
                                 (-0.0072, "-0.720%", "chg-down"),
                                 (0.05, "+5.000%", "chg-up")]:
            state["profit_rate"] = rate
            _open_plan(page, frontend_port)
            val = item.locator(".dc-value")
            expect(val).to_have_text(shown)
            expect(val.locator("span")).to_have_class(cls)
            if rate == 0.123456:
                # 相邻回归：其余浮盈相关字段维持 1 位小数
                expect(page.locator(".dc-item", has_text="距止盈线")
                       .locator(".dc-value")).to_have_text("+15.0%")
                expect(page.locator(".dc-item", has_text="关注浮盈")
                       .locator(".dc-value")).to_have_text("关注浮盈 +12.3%")
        # 无持仓（首期未扣款）仍显 —
        state["profit_rate"] = None
        _open_plan(page, frontend_port)
        expect(item.locator(".dc-value")).to_have_text("—")

    def test_next_buy_preview_in_done_state(self, servers, page,
                                            mock_plan_full):
        """E2E-548（七十三轮）：已完成态行动串补「下期预估金额」——本月已扣
        （pending_buy=None）时显示 next_buy.amount（ps-cell-key 蓝键值，口径
        同待扣款态：回撤档/当前轮浮盈档镜像引擎分派、以扣款日实际回撤/浮盈
        为准，title 带计算依据）；盈亏梯度停投（mult=0、amount=None）→ 显
        「停投」、退灰调、标题切浮盈口径；旧后端无 next_buy 字段 → 整格
        不渲染（兼容降级）。"""
        _, frontend_port = servers
        _open_plan(page, frontend_port)
        item = page.locator(".dc-item", has_text="下期预估金额")
        expect(item.locator(".dc-value")).to_have_text("2,000 元")
        expect(item.locator(".dc-label")).to_have_text("下期预估金额")
        assert "实际回撤" in (item.get_attribute("title") or "")
        assert "ps-cell-key" in (item.get_attribute("class") or "")
        # 同串其余事实在场：本期扣款已完成、止盈提醒
        expect(page.locator(".dc-item", has_text="本期扣款")
              ).to_contain_text("已完成 ✓")

        # 盈亏梯度停投（mult=0、round_pr 在场）→「停投」、非蓝调、浮盈口径标题
        state = {"mult": 0.0, "amount": None, "round_pr": 0.021}

        def plan_handler(route):
            b = _plan_body()
            b["next_buy"] = {**b["next_buy"], "mult": state["mult"],
                             "amount": state["amount"],
                             "round_pr": state["round_pr"]}
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(b))

        page.route("**/api/funds/dca/plan*", plan_handler)
        _open_plan(page, frontend_port)
        expect(item.locator(".dc-value")).to_have_text("停投")
        assert "实际浮盈" in (item.get_attribute("title") or "")
        assert "ps-cell-key" not in (item.get_attribute("class") or "")

        # 旧后端兼容：响应无 next_buy 字段 → 整格不渲染，不报错
        page.unroute("**/api/funds/dca/plan*")
        page.route("**/api/funds/dca/plan*", lambda route: route.fulfill(
            status=200, content_type="application/json",
            body=json.dumps({k: v for k, v in _plan_body().items()
                             if k != "next_buy"})))
        _open_plan(page, frontend_port)
        expect(page.locator(".dc-item", has_text="下期预估金额")
              ).to_have_count(0)
        expect(page.locator(".dc-item", has_text="本期扣款")
              ).to_contain_text("已完成 ✓")

    def test_config_dialog_actual_sub_rate(self, servers, page):
        """E2E-535（六十轮）：「设置计划」弹窗新增「实际申购费率（%，可选）」——
        未配置时留空；填 0.12 保存 → POST /config 带 sub_rate=0.0012（000311
        名义 1.20% 一折的实际成交费率）；重开弹窗预填 0.12、不改直接保存则
        请求不带 sub_rate（库内不动）；清空保存 → sub_rate=null 清除；填 6
        （>5%）被校验拦截、弹窗不关、不发请求。相邻回归：买入记录卡头的费率
        文案随落库值切换（0.12% ↔ 0.15% 按类型近似）。"""
        _, frontend_port = servers
        state = {"sub_rate": None}
        posts = []

        def plan_handler(route):
            if route.request.method == "POST":
                posts.append(json.loads(route.request.post_data or "{}"))
                if "sub_rate" in posts[-1]:
                    state["sub_rate"] = posts[-1]["sub_rate"]
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps({"status": "up", "code": "000311",
                                               "sub_rate": state["sub_rate"]}))
                return
            b = _plan_body()
            b["plan"]["sub_rate"] = (state["sub_rate"] if state["sub_rate"] is not None
                                     else 0.0015)
            b["plan"]["sub_rate_custom"] = state["sub_rate"] is not None
            b["saved_prefs"] = {"sub_rate": state["sub_rate"]}
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(b))

        page.route("**/api/funds/dca/plan*", plan_handler)
        page.route("**/api/funds/dca/plan/config", plan_handler)
        fee = page.locator("[data-sub-rate-link]")

        _open_plan(page, frontend_port)
        expect(fee).to_have_text("申购费 0.15%（按类型近似）")

        # ① 填实际费率 0.12% → 下发 sub_rate=0.0012 → 卡头显示 0.12%
        page.get_by_role("button", name="设置计划").click()
        dlg = page.get_by_role("dialog", name="定投计划设置")
        sub_in = dlg.get_by_role("spinbutton", name="实际申购费率")
        expect(sub_in).to_have_value("")
        expect(dlg.locator("[data-sub-rate-note]")).to_contain_text("填 0.12")
        sub_in.fill("0.12")
        sub_in.press("Tab")
        dlg.get_by_role("button", name="保存并生效").click()
        expect(dlg).to_be_hidden(timeout=10_000)
        assert len(posts) == 1 and abs(posts[0]["sub_rate"] - 0.0012) < 1e-9, posts
        expect(fee).to_have_text("申购费 0.12%", timeout=5_000)

        # ② 重开：预填落库值 0.12；不改直接保存 → 请求不带 sub_rate
        page.get_by_role("button", name="设置计划").click()
        expect(sub_in).to_have_value("0.12")
        dlg.get_by_role("button", name="保存并生效").click()
        expect(dlg).to_be_hidden(timeout=10_000)
        assert len(posts) == 2 and "sub_rate" not in posts[1], posts

        # ③ 清空保存 → sub_rate=null 清除 → 回到类型近似
        page.get_by_role("button", name="设置计划").click()
        sub_in.fill("")
        sub_in.press("Tab")
        dlg.get_by_role("button", name="保存并生效").click()
        expect(dlg).to_be_hidden(timeout=10_000)
        assert len(posts) == 3 and posts[2]["sub_rate"] is None, posts
        expect(fee).to_have_text("申购费 0.15%（按类型近似）", timeout=5_000)

        # ④ 越界（6% > 5%）：显式报错、弹窗不关、不发请求
        page.get_by_role("button", name="设置计划").click()
        sub_in.fill("6")
        sub_in.press("Tab")
        dlg.get_by_role("button", name="保存并生效").click()
        expect(dlg.locator("p.note[role=alert]")).to_contain_text(
            "实际申购费率须在 0 ~ 5 % 之间")
        expect(dlg).to_be_visible()
        assert len(posts) == 3, posts
        dlg.get_by_role("button", name="取消").click()

    def test_buys_header_shows_effective_sub_rate(self, servers, page):
        """E2E-536（六十轮）：买入记录卡头显示计划当前生效的申购费率——
        自定义显「申购费 0.12%」、零费率显「申购费 0%」、未配置显类型近似值并
        标注「（按类型近似）」；点费率链接打开「定投计划设置」弹窗；旧后端
        无 sub_rate 字段时不显示该链接。"""
        _, frontend_port = servers
        state = {"plan": {"sub_rate": 0.0015, "sub_rate_custom": False}}
        fee = page.locator("[data-sub-rate-link]")

        def plan_handler(route):
            b = _plan_body()
            b["plan"].update(state["plan"])
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(b))

        page.route("**/api/funds/dca/plan*", plan_handler)
        for plan_extra, shown in [
                ({"sub_rate": 0.0015, "sub_rate_custom": False},
                 "申购费 0.15%（按类型近似）"),
                ({"sub_rate": 0.0012, "sub_rate_custom": True}, "申购费 0.12%"),
                ({"sub_rate": 0.0, "sub_rate_custom": True}, "申购费 0%"),
                ({"sub_rate": 0.0008, "sub_rate_custom": True}, "申购费 0.08%")]:
            state["plan"] = plan_extra
            _open_plan(page, frontend_port)
            expect(fee).to_have_text(shown)
        # 卡头其余文案不变
        expect(page.locator(".card", has_text="每期买入记录").locator("h3")
              ).to_contain_text("4 期 · 第 2026-12-02 起投")
        # 点费率 → 打开设置弹窗（七十轮：卡收进折叠区，先展开）
        page.locator("[data-plan-records] > summary").click()
        fee.click()
        expect(page.get_by_role("dialog", name="定投计划设置")).to_be_visible()
        page.get_by_role("button", name="取消").click()
        # 旧后端（无 sub_rate 字段）：不显示费率链接
        state["plan"] = {}
        _open_plan(page, frontend_port)
        expect(fee).to_have_count(0)


# ===== 五十一轮：止盈策略对比卡（GET /api/funds/dca/tp-compare） =====

_TRAIL_GRID = [(10, 5), (15, 5), (15, 10), (20, 5), (20, 10), (20, 15),
               (25, 5), (25, 10), (25, 15), (30, 5), (30, 10), (30, 15)]

_STAGED_KEYS = [("staged_20_35", "分批(20%½/35%清)"),
                ("staged_25_40", "分批(25%½/40%清)"),
                ("staged_203050", "分批(20%⅓/30%⅓/50%清)"),
                ("staged_152540", "分批(15%⅓/25%⅓/40%清)")]


def _tp_row(rounds, hold, realized, xirr_disc, exits=None):
    return {"rounds": rounds, "avg_hold_days": hold, "invested": 71000.0,
            "realized": realized, "profit_rate": 0.2575,
            "xirr_gross": xirr_disc + 0.002, "xirr_disc": xirr_disc,
            "xirr_nom": xirr_disc - 0.002, "last_tp": "2026-04-29",
            "exits": exits or []}


def _ex_c(date, nav, pr, net, hold):
    """清仓止盈点（kind=clear）。"""
    return {"date": date, "hold_days": hold, "pr": pr, "nav": nav,
            "invested": 71000.0, "net": net, "kind": "clear"}


def _ex_p(date, nav, pr, fraction):
    """部分止盈点（kind=partial，五十五轮分批止盈）。"""
    return {"date": date, "pr": pr, "nav": nav, "fraction": fraction,
            "kind": "partial"}


TP_COMPARE_BODY = {
    "status": "up", "code": "000311",
    "name": "景顺长城沪深300指数增强A", "fund_type": "指数型-股票",
    "method": "pl_ladder_stop", "fee": "disc",
    "window_end": "2026-12-04", "elapsed_ms": 812,
    "strategies": (
        [{"key": "fixed30", "label": "固定 30% 止盈", "kind": "fixed"}]
        + [{"key": f"trail_{a}_{r}",
            "label": f"移动(激活{a}%/回撤{r}pp)", "kind": "trailing"}
           for a, r in _TRAIL_GRID]
        + [{"key": k, "label": lb, "kind": "staged"}
           for k, lb in _STAGED_KEYS]
        + [{"key": "none", "label": "不止盈(拿到最后)", "kind": "none"}]),
    "windows": {
        "w10": {"label": "近10年", "start": "2016-12-04",
                "end": "2026-12-04",
                "best": ["fixed30"],
                "rows": dict(
                    [("fixed30", _tp_row(3, 1128.3, 19071.0, 0.1101, [
                        _ex_c("2017-11-13", 1.2922, 0.3072, 902.0, 343),
                        _ex_c("2020-07-03", 1.4440, 0.3006, 4031.0, 945)])),
                     ("none", _tp_row(0, None, 0.0, 0.0423))]
                    + [(k, _tp_row(1, 1309.0, 8113.0, 0.0722,
                                   [_ex_c("2020-07-06", 1.5201, 0.5500,
                                          1279.0, 1309),
                                    _ex_p("2017-08-28", 1.2260, 0.2022, 0.5),
                                    _ex_p("2017-11-13", 1.2922, 0.3072, 0.5)])
                        if k == "staged_20_35"
                        else (k, _tp_row(0, None, 0.0, 0.05 + i * 0.004)))
                       for i, (k, _lb) in enumerate(_STAGED_KEYS)]
                    + [(f"trail_{a}_{r}",
                        _tp_row(4, 865.0, 15697.0,
                                0.0655 + (a + r) / 2000,
                                [_ex_c("2018-02-09", 1.2226, 0.2368, 701.0, 431),
                                 _ex_c("2020-02-03", 1.2004, 0.0794, 1036.0, 704),
                                 _ex_c("2021-02-26", 1.7494, 0.3925, 964.0, 361)]
                                if (a, r) == (20, 10) else []))
                       for a, r in _TRAIL_GRID])},
        "full": {"label": "全史", "start": "2013-10-29", "end": "2026-12-04",
                 "best": ["trail_25_15", "trail_30_15"],
                 "rows": dict(
                     [("fixed30", _tp_row(5, 895.0, 25814.0, 0.1609, [
                         _ex_c("2017-11-13", 1.2922, 0.3072, 902.0, 343),
                         _ex_c("2020-07-03", 1.4440, 0.3006, 4031.0, 945),
                         _ex_c("2026-04-29", 1.6959, 0.3018, 14138.0, 2095)])),
                      ("none", _tp_row(0, None, 0.0, 0.0863))]
                     + [(k, _tp_row(2, 950.0, 15400.0, 0.1622,
                                    [_ex_c("2020-07-06", 1.5201, 0.5500,
                                           1279.0, 1309),
                                     _ex_c("2026-06-18", 1.8000, 0.5200,
                                           3600.0, 715),
                                     _ex_p("2017-08-28", 1.2260, 0.2022, 0.5),
                                     _ex_p("2017-11-13", 1.2922, 0.3072, 0.5),
                                     _ex_p("2026-01-06", 1.6400, 0.2640, 0.5)])
                        if k == "staged_20_35"
                        else (k, _tp_row(1, 900.0, 7000.0,
                                         0.14 + i * 0.003)))
                       for i, (k, _lb) in enumerate(_STAGED_KEYS)]
                     + [(f"trail_{a}_{r}",
                         _tp_row(4, 1166.0, 37324.0,
                                 0.2766 if r == 15 and a >= 25
                                 else 0.14 + (a + r) / 2000,
                                 [_ex_c("2021-02-26", 1.7494, 0.3925, 964.0, 361)]
                                 if (a, r) == (20, 10) else []))
                        for a, r in _TRAIL_GRID])},
    },
}


@pytest.fixture
def mock_tp_compare(page):
    """止盈策略对比接口桩：记录请求 URL，返回双窗口 18 策略 payload。"""
    calls = []

    def handler(route):
        calls.append(route.request.url)
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps(TP_COMPARE_BODY))

    page.route("**/api/funds/dca/tp-compare*", handler)
    return calls


class TestDcaTpCompareCard:
    def test_tp_compare_card_renders_tables_and_best(self, servers, page,
                                                     mock_plan,
                                                     mock_tp_compare):
        """E2E-529 P0（五十一轮；五十五轮起 18 行含分批止盈）：计划页
        「止盈策略对比」卡——双窗口表各 18 策略行、近10年最优高亮 1 行
        （固定 30%）、全史最优高亮 2 行
        （移动 25/15 与 30/15 打平）、结论注记含双方标签、请求带 code。"""
        _, frontend_port = servers
        _open_plan(page, frontend_port)
        page.locator("[data-plan-research] > summary").click()   # 七十轮：收进折叠区
        card = page.locator("[data-tp-compare]")
        expect(card).to_be_visible(timeout=5_000)
        expect(card).to_contain_text("止盈策略对比")
        expect(card).to_contain_text("000311 景顺长城沪深300指数增强A")
        expect(card).to_contain_text("盈亏阶梯即停")
        # 双表 × 14 行；最优标记：近10年 1 行、全史 2 行（容差并列）
        tables = card.locator("table")
        expect(tables).to_have_count(2)
        for i in range(2):
            expect(tables.nth(i).locator("tbody tr")).to_have_count(18)
        best_tags = card.locator("[data-tp-best]")
        expect(best_tags).to_have_count(3)
        w10_table = tables.nth(0)
        expect(w10_table.locator("tbody tr", has_text="固定 30% 止盈")
               ).to_contain_text("11.01%")
        expect(w10_table.locator("tbody tr", has_text="固定 30% 止盈")
               ).to_contain_text("最优")
        full_table = tables.nth(1)
        expect(full_table.locator("tbody tr",
                                  has_text="移动(激活25%/回撤15pp)")
               ).to_contain_text("最优")
        # 结论注记：双窗口各自标签 + 「没有全方位赢家」
        note = card.locator("[data-tp-note]")
        expect(note).to_contain_text("固定 30% 止盈")
        expect(note).to_contain_text("移动(激活25%/回撤15pp)")
        expect(note).to_contain_text("没有全方位赢家")
        # 请求带当前定投基金 code
        assert mock_tp_compare and "code=000311" in mock_tp_compare[0]

    def test_tp_compare_card_down_graceful(self, servers, page, mock_plan):
        """E2E-529 P1（五十一轮）：对比接口 down → 卡片降级文案，不阻断
        计划页其余区块、无 JS 报错。"""
        _, frontend_port = servers

        def down_handler(route):
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"status": "down",
                                           "detail": "pg unreachable"}))

        page.route("**/api/funds/dca/tp-compare*", down_handler)
        _open_plan(page, frontend_port)
        page.locator("[data-plan-research] > summary").click()   # 七十轮：收进折叠区
        console_errors = []
        page.on("console", lambda m: console_errors.append(m.text)
                if m.type == "error" else None)
        page.on("pageerror", lambda e: console_errors.append(str(e)))
        down = page.locator("[data-tp-compare-down]")
        expect(down).to_be_visible(timeout=5_000)
        expect(down).to_contain_text("止盈策略对比暂不可用")
        expect(down).to_contain_text("pg unreachable")
        # 其余计划区块不受影响（六十七轮改：锚点在详情抽屉内，展开后可见）
        page.locator("[data-plan-details] summary").click()
        expect(page.locator("[data-nav-info]")).to_be_visible()
        assert console_errors == []

    def test_tp_compare_chart_nav_line_and_exit_markers(self, servers, page,
                                                        mock_plan,
                                                        mock_tp_compare):
        """E2E-530 P0（五十三轮）：对比卡净值趋势图——复权净值线 +
        止盈点三角标记（默认固定30%·近10年 2 个标记）；点表格行切换
        策略（trail_20_10 → 3 个标记），切「全史」窗口数据随之变化；
        不止盈策略无标记。"""
        _, frontend_port = servers
        n_calls = []

        def navs_handler(route):
            n_calls.append(route.request.url)
            navs = []
            d = datetime.date(2016, 12, 5)
            i = 0
            while d <= datetime.date(2026, 12, 4):
                if d.weekday() < 5:   # 工作日净值序列
                    navs.append({"date": d.isoformat(),
                                 "unit_nav": round(1.0 + i * 0.001, 4),
                                 "accum_nav": round(1.05 + i * 0.0012, 4),
                                 "pct_chg": 0.1, "unit_money": None,
                                 "source": "em"})
                    i += 1
                d += datetime.timedelta(days=1)
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"status": "up", "code": "000311",
                                           "count": len(navs), "navs": navs,
                                           "risk": None}))

        page.route("**/api/funds/000311/navs*", navs_handler)
        _open_plan(page, frontend_port)
        page.locator("[data-plan-research] > summary").click()   # 七十轮：收进折叠区
        chart = page.locator("[data-tp-chart]")
        expect(chart.locator("canvas").first).to_be_visible(timeout=5_000)
        names = page.evaluate(
            "window.__tpCompareChart?.getOption()?.series?.map(s => s.name)")
        assert names == ["回测复权净值", "止盈点", "部分止盈"], names
        markers = page.evaluate(
            "window.__tpCompareChart?.getOption()?.series[1]?.data")
        assert len(markers) == 2, markers   # fixed30 w10 桩 2 个清仓点
        partials = page.evaluate(
            "window.__tpCompareChart?.getOption()?.series[2]?.data")
        assert len(partials) == 0, partials   # 固定止盈无部分止盈点
        x_len = page.evaluate(
            "window.__tpCompareChart?.getOption()?.series[0]?.data?.length")
        assert x_len and x_len > 2000   # 近10年窗口净值序列已切片渲染

        # 点表格行切策略：trail_20_10 → 3 个标记；不止盈 → 0 个
        w10 = page.locator("[data-tp-compare] table").nth(0)
        w10.locator("tbody tr",
                    has_text="移动(激活20%/回撤10pp)").first.click()
        page.wait_for_function(
            "window.__tpCompareChart?.getOption()?.series[1]?.data?.length === 3",
            timeout=5_000)
        w10.locator("tbody tr", has_text="不止盈").first.click()
        page.wait_for_function(
            "window.__tpCompareChart?.getOption()?.series[1]?.data?.length === 0",
            timeout=5_000)

        # 切「全史」窗口（策略仍是不止盈 → 0 标记），再在全史表点固定30%
        # → 全史 3 个标记 + 窗口按钮激活态
        page.locator('[data-tp-chart-wk="full"]').click()
        expect(page.locator('[data-tp-chart-wk="full"]')
               ).to_have_class(re.compile("active"))
        full_tbl = page.locator("[data-tp-compare] table").nth(1)
        full_tbl.locator("tbody tr", has_text="固定 30% 止盈").first.click()
        page.wait_for_function(
            "window.__tpCompareChart?.getOption()?.series[1]?.data?.length === 3",
            timeout=5_000)
        assert n_calls and "/navs" in n_calls[0]


    def test_tp_compare_chart_staged_partial_and_clear_markers(
            self, servers, page, mock_plan, mock_tp_compare):
        """E2E-531 P0（五十五轮）：分批止盈的净值图双标记——红色三角=
        清仓轮、橙色小三角=部分止盈；点分批行（staged_20_35）→ 清仓 1 +
        部分 2；卡内注明当前策略止盈点个数与部分止盈次数；不止盈双系列
        归零。"""
        _, frontend_port = servers

        def navs_handler(route):
            navs = []
            d = datetime.date(2016, 12, 5)
            i = 0
            while d <= datetime.date(2026, 12, 4):
                if d.weekday() < 5:
                    navs.append({"date": d.isoformat(),
                                 "unit_nav": round(1.0 + i * 0.001, 4),
                                 "accum_nav": round(1.05 + i * 0.0012, 4),
                                 "pct_chg": 0.1, "unit_money": None,
                                 "source": "em"})
                    i += 1
                d += datetime.timedelta(days=1)
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"status": "up", "code": "000311",
                                           "count": len(navs), "navs": navs,
                                           "risk": None}))

        page.route("**/api/funds/000311/navs*", navs_handler)
        _open_plan(page, frontend_port)
        page.locator("[data-plan-research] > summary").click()   # 七十轮：收进折叠区
        chart = page.locator("[data-tp-chart]")
        expect(chart.locator("canvas").first).to_be_visible(timeout=5_000)

        # 点近10年表分批行 → 清仓 1 个（红三角）+ 部分止盈 2 个（橙三角）
        w10 = page.locator("[data-tp-compare] table").nth(0)
        w10.locator("tbody tr", has_text="分批(20%½/35%清)").first.click()
        page.wait_for_function(
            "window.__tpCompareChart?.getOption()?.series[1]?.data?.length === 1",
            timeout=5_000)
        page.wait_for_function(
            "window.__tpCompareChart?.getOption()?.series[2]?.data?.length === 2",
            timeout=5_000)
        # 卡内注明：3 个止盈点（含部分止盈 2 次）
        note = page.locator("[data-tp-compare] [data-tp-chart-note]")
        expect(note).to_contain_text("3 个止盈点")
        expect(note).to_contain_text("部分止盈 2 次")

        # 不止盈行 → 双散点归零
        w10.locator("tbody tr", has_text="不止盈").first.click()
        page.wait_for_function(
            "window.__tpCompareChart?.getOption()?.series[1]?.data?.length === 0"
            " && window.__tpCompareChart?.getOption()?.series[2]?.data?.length === 0",
            timeout=5_000)


# ===== 六十一轮（2026-12-24）：版式重排——四层分区 / 止盈进度条 / 对比表行高亮 /
# 降级卡与页根弹窗 / 分页器按需显示 / 容器查询折行 =====

def _precedes(page, a, b):
    """选择器 a 命中的首个元素在 DOM 顺序上是否先于 b（同在页内才可比）。"""
    return page.evaluate(
        "([a, b]) => { const x = document.querySelector(a),"
        " y = document.querySelector(b);"
        " return !!x && !!y"
        " && !!(x.compareDocumentPosition(y) & Node.DOCUMENT_POSITION_FOLLOWING) }",
        [a, b])


# 分页用例追加的 9 个买入日（原夹具 4 行 + 9 行 = 13 行）
_EXTRA_BUY_DATES = ["2027-06-10", "2027-07-12", "2027-08-10", "2027-09-10",
                    "2027-10-12", "2027-11-10", "2027-12-10", "2028-01-10",
                    "2028-02-10"]


def _top(page, selector):
    box = page.locator(selector).first.bounding_box()
    assert box, f"{selector} 未渲染"
    return box["y"]


class TestDcaPlanLayout:
    def test_three_layer_zones_in_task_order(self, servers, page, mock_plan_full,
                                             mock_tp_compare):
        """E2E-537（六十一轮，六十二/六十三/七十轮改）：页头 → 计划实况（主卡：
        当前轮 → 本期行动 → 买卖记录折叠区 → 规则口径折叠区）→ 历史参考（研究
        折叠区：模拟参考 → 策略对比）。七十轮起三条折叠区默认收起——首屏只剩
        主卡一个焦点；展开后区内顺序不变。计划参数条保持移除：页面上没有可
        编辑的计划参数控件，页头摘要只读回显基础金额与止盈点。"""
        _, frontend_port = servers
        _open_plan(page, frontend_port)
        root = page.locator(".dca-plan-page")
        expect(root).to_be_visible()

        # 三条折叠区默认收起（七十轮：记录 / 规则 / 研究都不与主卡抢首屏）
        for hook in ("[data-plan-records]", "[data-plan-rules]",
                     "[data-plan-research]"):
            expect(page.locator(hook)).not_to_have_attribute("open", "")

        # 三层：DOM 顺序与视觉顺序一致
        layers = [".ps-head", '[data-plan-zone="live"]', '[data-plan-zone="ref"]']
        for a, b in zip(layers, layers[1:]):
            assert _precedes(page, a, b), f"{a} 应先于 {b}"
            assert _top(page, a) < _top(page, b), f"{a} 应在 {b} 上方"
        # 实况区内：当前轮 → 行动 → 买卖记录折叠条 → 规则口径折叠条
        live = ['[data-plan-round]', '[data-plan-action]', '[data-plan-records]',
                '[data-plan-rules]']
        for a, b in zip(live, live[1:]):
            assert _precedes(page, a, b), f"{a} 应先于 {b}"
            assert _top(page, a) < _top(page, b), f"{a} 应在 {b} 上方"
        # 折叠条摘要带计数（期数/轮数随数据走）与研究区定位语
        expect(page.locator("[data-plan-records] .ps-fold-meta")
              ).to_contain_text("每期买入 4 期 · 止盈 1 轮")
        expect(page.locator("[data-plan-research] .ps-fold-meta")
              ).to_contain_text("不构成操作建议")

        # 展开记录区：买入在前、止盈在后；展开研究区：模拟参考在策略对比前
        page.locator("[data-plan-records] summary").click()
        assert _top(page, "[data-plan-buys]") < _top(page, "[data-plan-tps]")
        page.locator("[data-plan-research] > summary").click()
        assert _precedes(page, "[data-plan-ref]", "[data-tp-compare]")
        assert _top(page, "[data-plan-ref]") < _top(page, "[data-tp-compare]")

        # 计划参数条已移除：基础金额 / 期望月投 / 止盈点只能在「设置计划」弹窗里改
        expect(page.locator("[data-plan-params]")).to_have_count(0)
        expect(page.get_by_role("spinbutton", name="每期基础金额")).to_have_count(0)
        expect(page.get_by_role("spinbutton", name="期望月投")).to_have_count(0)
        expect(page.get_by_role("combobox", name="止盈点")).to_have_count(0)
        head = page.locator(".ps-head")
        expect(head.get_by_role("button", name="净值走势")).to_be_visible()
        expect(head.get_by_role("button", name="运行回测")).to_be_visible()
        expect(head.get_by_role("button", name="设置计划")).to_have_class(
            re.compile(r"\bbtn-primary\b"))
        expect(head.get_by_role("button")).to_have_count(3)
        expect(head.locator("input, select")).to_have_count(0)
        # 计划摘要（只读）仍属于标题：基金、基础金额、每月几号、止盈点、起投日、净值截至日
        title = head.get_by_role("heading", name="我的定投计划")
        for text in ("000311 景顺长城沪深300指数增强A", "基础 1,000 元", "每月 10 号",
                     "止盈 20%", "2026-12-02 起投"):
            expect(title).to_contain_text(text)
        expect(page.locator("[data-plan-nav-end]")).to_contain_text(
            "净值数据截至 2027-04-30")

    def test_tp_progress_track_follows_profit_and_line(self, servers, page):
        """E2E-538：进度条填充比例 = 当前浮盈 ÷ 止盈线，钳制 0~100%；只画既有
        两个数字的刻度，不改口径；无持仓不渲染。"""
        _, frontend_port = servers
        state = {"profit_rate": 0.05, "tp": 0.20}

        def plan_handler(route):
            b = _plan_body()
            b["state"]["profit_rate"] = state["profit_rate"]
            b["plan"]["tp"] = state["tp"]
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(b))

        page.route("**/api/funds/dca/plan*", plan_handler)
        hero = page.locator("[data-plan-round] .ps-hero")
        # 七十一轮：进度条移出 hero 窄列、横贯全卡——挂在 data-plan-round 层
        rnd = page.locator("[data-plan-round]")
        # 填充比例写在自定义属性 --tp-p（0~1）上，经 scaleX 绘制（过渡不触发布局）
        fill = rnd.locator(".ps-tp-fill")

        def ratio():
            return fill.evaluate("e => parseFloat(e.style.getPropertyValue('--tp-p'))")

        # +5% / 线 20% → 25%
        _open_plan(page, frontend_port)
        expect(hero.locator(".dc-value")).to_have_text("+5.000%")
        expect(fill).to_have_css("transform", re.compile(r"^matrix\("))
        got = ratio()
        assert abs(got - 0.25) < 1e-9, got
        assert "20%" in rnd.locator(".ps-tp-ends").inner_text()
        # 浮亏 → 钳到 0（不是负数）
        state["profit_rate"] = -0.0072
        _open_plan(page, frontend_port)
        expect(hero.locator(".dc-value")).to_have_text("-0.720%")
        assert ratio() == 0
        # 12.3456% / 线 20% → 61.728%
        state["profit_rate"] = 0.123456
        _open_plan(page, frontend_port)
        expect(hero.locator(".dc-value")).to_have_text("+12.346%")
        got = ratio()
        assert abs(got - 0.61728) < 1e-9, got
        # 已越线 → 钳到 100%
        state["profit_rate"] = 0.35
        _open_plan(page, frontend_port)
        assert ratio() == 1
        # 无持仓（首期未扣款）→ 不渲染进度条，占位「—」
        state["profit_rate"] = None
        _open_plan(page, frontend_port)
        expect(hero.locator(".dc-value")).to_have_text("—")
        expect(page.locator(".ps-tp-track")).to_have_count(0)

    def test_tp_compare_row_highlight_follows_chart(self, servers, page,
                                                    mock_plan, mock_tp_compare):
        """E2E-539：默认图看「近10年 · 固定 30% 止盈」→ 近10年表该行高亮、全史表
        无高亮；点全史表某行 → 高亮切到全史表该行、近10年表清空；「最优」行带
        最优样式（近10年 1 行、全史 2 行）。"""
        _, frontend_port = servers
        # 净值序列桩（工作日净值）——图表要等 /navs 就绪才渲染
        navs = []
        d = datetime.date(2016, 12, 5)
        i = 0
        while d <= datetime.date(2026, 12, 4):
            if d.weekday() < 5:
                navs.append({"date": d.isoformat(), "unit_nav": round(1 + i * 0.001, 4),
                             "accum_nav": round(1.05 + i * 0.0012, 4), "pct_chg": 0.1,
                             "unit_money": None, "source": "em"})
                i += 1
            d += datetime.timedelta(days=1)
        page.route("**/api/funds/000311/navs*",
                   lambda r: r.fulfill(status=200, content_type="application/json",
                                       body=json.dumps({"status": "up", "code": "000311",
                                                        "count": len(navs), "navs": navs,
                                                        "risk": None})))
        _open_plan(page, frontend_port)
        # 七十轮：策略对比收进默认收起的研究折叠区——先展开（触发净值图按
        # 真实尺寸重绘）再断言画布与行高亮
        page.locator("[data-plan-research] > summary").click()
        expect(page.locator("[data-tp-chart] canvas").first).to_be_visible(timeout=5_000)
        tables = page.locator("[data-tp-compare] table")
        w10, full = tables.nth(0), tables.nth(1)
        active = "tr.ps-row-active"
        expect(w10.locator(active)).to_have_count(1)
        expect(w10.locator(active)).to_contain_text("固定 30% 止盈")
        expect(full.locator(active)).to_have_count(0)
        expect(w10.locator("tr.ps-row-best")).to_have_count(1)
        expect(full.locator("tr.ps-row-best")).to_have_count(2)
        # 行高亮不改变「最优」标记与行数
        expect(page.locator("[data-tp-best]")).to_have_count(3)
        expect(full.locator("tbody tr")).to_have_count(18)

        # 点全史表「移动(激活20%/回撤10pp)」（全史窗口桩里 1 个清仓止盈点）→ 高亮切换
        full.locator("tbody tr", has_text="移动(激活20%/回撤10pp)").first.click()
        page.wait_for_function(
            "window.__tpCompareChart?.getOption()?.series[1]?.data?.length === 1",
            timeout=5_000)
        expect(w10.locator(active)).to_have_count(0)
        expect(full.locator(active)).to_have_count(1)
        expect(full.locator(active)).to_contain_text("移动(激活20%/回撤10pp)")
        # 该行不是全史最优：只有高亮、没有最优样式
        expect(full.locator("tr.ps-row-best.ps-row-active")).to_have_count(0)
        # 再点全史表的最优行「移动(激活25%/回撤15pp)」（桩里无止盈点）→ 两个样式类并存
        full.locator("tbody tr", has_text="移动(激活25%/回撤15pp)").first.click()
        page.wait_for_function(
            "window.__tpCompareChart?.getOption()?.series[1]?.data?.length === 0",
            timeout=5_000)
        expect(full.locator("tr.ps-row-best.ps-row-active")).to_have_count(1)
        expect(full.locator(active)).to_contain_text("移动(激活25%/回撤15pp)")

    def test_plan_down_payload_renders_card_and_dialogs_work(self, servers, page):
        """E2E-540：后端降级契约「始终 200」——计划接口回 {status:'down', detail}
        时显示降级卡（改版前页头下一片空白）；网关 502 回非 JSON 时显示异常降级
        卡。两种降级下「设置计划」「净值走势」都能打开（弹窗移到页根）。"""
        _, frontend_port = servers
        mode = {"kind": "payload"}
        navs = [{"date": "2024-01-02", "unit_nav": 1.0, "accum_nav": 1.0,
                 "pct_chg": 0.0, "unit_money": None, "source": "em"}]

        def plan_handler(route):
            if mode["kind"] == "payload":
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps({"status": "down",
                                               "detail": "pg unreachable"}))
            else:
                route.fulfill(status=502, content_type="text/html",
                              body="<html>bad gateway</html>")

        page.route("**/api/funds/dca/plan*", plan_handler)
        page.route("**/api/funds/*/navs*",
                   lambda r: r.fulfill(status=200, content_type="application/json",
                                       body=json.dumps({"status": "up", "count": 1,
                                                        "navs": navs, "risk": None})))

        _open_plan(page, frontend_port)
        down = page.locator("[data-plan-down]")
        expect(down).to_be_visible()
        expect(down).to_contain_text("pg unreachable")
        expect(page.locator("[data-plan-action]")).to_have_count(0)   # 正常态卡片不渲染
        page.get_by_role("button", name="设置计划").click()
        dlg = page.get_by_role("dialog", name="定投计划设置")
        expect(dlg).to_be_visible()
        dlg.get_by_role("button", name="取消").click()
        expect(dlg).to_be_hidden()
        page.get_by_role("button", name="净值走势").click()
        expect(page.get_by_role("dialog", name=re.compile("净值历史走势"))
               ).to_be_visible()
        page.keyboard.press("Escape")
        expect(page.get_by_role("dialog", name=re.compile("净值历史走势"))
               ).to_be_hidden()

        # 网关 502 + 非 JSON：apiJson 抛错 → 异常降级卡（无 data-plan-down 标记）
        mode["kind"] = "gateway"
        page.goto(f"http://127.0.0.1:{frontend_port}/data/dca-plan")
        expect(page.locator(".dca-plan-page .ps-state").first
               ).to_contain_text("服务返回异常（HTTP 502", timeout=10_000)
        expect(page.locator("[data-plan-down]")).to_have_count(0)
        expect(page.locator("[data-plan-action]")).to_have_count(0)

    def test_paginator_on_demand_and_collapsed_notes(self, servers, page,
                                                     mock_plan_full,
                                                     mock_tp_compare):
        """E2E-541：买入记录 4 行、止盈记录 1 行 → 两张表都不出分页器；买入记录
        13 行 → 出分页器。规则口径与策略说明默认折叠，点开可见全文。"""
        _, frontend_port = servers
        _open_plan(page, frontend_port)
        page.locator("[data-plan-research] > summary").click()   # 七十轮：研究收进折叠区
        buys = page.locator("[data-plan-buys]")
        expect(buys.locator("tbody tr")).to_have_count(4)
        assert len(_plan_body()["buys"]) + len(_EXTRA_BUY_DATES) == 13
        expect(buys.locator(".p-paginator")).to_have_count(0)
        expect(page.locator("[data-plan-tps] .p-paginator")).to_have_count(0)

        rules = page.locator("[data-plan-rules]")
        expect(rules).not_to_have_attribute("open", "")
        expect(rules.locator("dl")).not_to_be_visible()
        rules.locator("summary").click()
        expect(rules).to_have_attribute("open", "")
        expect(rules.locator("dt")).to_have_count(6)
        expect(rules).to_contain_text("= 基础金额 × 当日倍数")
        expect(rules).to_contain_text("浮盈达止盈线 20% 当日全仓止盈")
        expect(rules).to_contain_text("净值数据截至 2027-04-30")
        # 策略对比：结论常显，策略定义默认折叠
        tp = page.locator("[data-tp-compare]")
        expect(tp.locator("[data-tp-note]")).to_be_visible()
        details = tp.locator("details")
        expect(details).not_to_have_attribute("open", "")
        details.locator("summary").click()
        expect(details.locator("p.note")).to_be_visible()
        expect(details).to_contain_text("移动止盈 = 当轮浮盈峰值")

        # 买入记录超过一页（12 行）→ 分页器出现
        def many_handler(route):
            b = _plan_body()
            # 原 4 行 + 9 行 = 13 行（跨过一页 12 行）；日期均为合法交易日写法
            extra = [{"date": d, "nav": 2.6, "mult": 1.0, "amount": 1000.0,
                      "shares": 384.2} for d in _EXTRA_BUY_DATES]
            b["buys"] = sorted(b["buys"] + extra, key=lambda x: x["date"])
            b["window"]["end"] = _EXTRA_BUY_DATES[-1]
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(b))

        page.unroute("**/api/funds/dca/plan*")
        page.route("**/api/funds/dca/plan*", many_handler)
        page.get_by_role("button", name="金融危机史").click()
        page.get_by_role("button", name="定投计划").click()
        expect(page.get_by_role("heading", name="我的定投计划")).to_be_visible()
        buys = page.locator("[data-plan-buys]")
        expect(buys.locator("tbody tr")).to_have_count(12)
        expect(buys.locator(".p-paginator")).to_have_count(1)

    def test_responsive_breakpoints_by_container_width(self, servers, page,
                                                       mock_plan_full,
                                                       mock_tp_compare):
        """E2E-542：容器查询按页根内容宽折行——1600 宽（内容宽 1304）对比表并排、
        当前轮三格同一行；1280 宽（内容宽 984）对比表上下叠放、当前轮仍同一行；
        1100 宽（内容宽 804）当前轮三格竖排；390 宽（手机）单列且无横向溢出。
        （七十一轮：当前轮从 flex 改 3 列 grid，折行断言改为 grid 轨道数。）"""
        _, frontend_port = servers
        round_body = page.locator(".ps-round-body")

        def grid_cols():
            return round_body.evaluate(
                "e => getComputedStyle(e).gridTemplateColumns.split(' ').length")

        page.set_viewport_size({"width": 1600, "height": 900})
        _open_plan(page, frontend_port)
        page.locator("[data-plan-research] > summary").click()   # 七十轮：研究收进折叠区
        tables = page.locator("[data-tp-compare] table")
        expect(tables).to_have_count(2)
        y0, y1 = (t.bounding_box()["y"] for t in tables.all())
        assert abs(y1 - y0) < 2, (y0, y1)                     # 并排：顶边同高
        assert (tables.nth(1).bounding_box()["x"]
                > tables.nth(0).bounding_box()["x"])
        assert grid_cols() == 3, grid_cols()                  # 三格共享一行
        y_hero = page.locator(".ps-round-body .ps-hero").bounding_box()["y"]
        y_gap = round_body.locator("> .ps-cell").nth(1).bounding_box()["y"]
        assert abs(y_hero - y_gap) < 2, (y_hero, y_gap)

        page.set_viewport_size({"width": 1280, "height": 900})
        page.wait_for_timeout(300)
        assert (tables.nth(1).bounding_box()["y"]
                > tables.nth(0).bounding_box()["y"] + 100)    # 叠放
        assert grid_cols() == 3, grid_cols()

        page.set_viewport_size({"width": 1100, "height": 900})
        page.wait_for_timeout(300)
        assert grid_cols() == 1, grid_cols()                  # 三格竖排
        y_hero = page.locator(".ps-round-body .ps-hero").bounding_box()["y"]
        y_gap = round_body.locator("> .ps-cell").nth(1).bounding_box()["y"]
        assert y_gap > y_hero + 50, (y_hero, y_gap)

        page.set_viewport_size({"width": 390, "height": 844})
        page.wait_for_timeout(300)
        assert grid_cols() == 1, grid_cols()
        assert page.evaluate(
            "() => { const c = document.querySelector('.content');"
            " return c.scrollWidth <= c.clientWidth + 1 }"), "手机宽出现横向溢出"
        expect(page.get_by_role("heading", name="我的定投计划")
              ).to_contain_text("基础 1,000 元")     # 摘要只读，手机宽同样可见
        expect(page.get_by_role("button", name="设置计划")).to_be_visible()

    def test_tp_compare_loading_placeholder(self, servers, page, mock_plan):
        """E2E-543：止盈策略对比请求未回包期间显示加载占位（生产实测该查询约 4 秒
        才回，此前这段时间「历史参考」分区下页尾空白）；回包后占位消失、卡片就位。"""
        _, frontend_port = servers
        held = []

        def hold(route):
            held.append(route)                 # 扣住不回：请求保持挂起

        page.route("**/api/funds/dca/tp-compare*", hold)
        _open_plan(page, frontend_port)
        page.locator("[data-plan-research] > summary").click()   # 七十轮：研究收进折叠区
        loading = page.locator("[data-tp-compare-loading]")
        expect(loading).to_be_visible()
        expect(loading).to_contain_text("正在加载止盈策略对比")
        expect(page.locator("[data-tp-compare]")).to_have_count(0)
        expect(page.locator("[data-tp-compare-down]")).to_have_count(0)
        for _ in range(50):                    # 等路由桩真正扣住请求
            if held:
                break
            page.wait_for_timeout(100)
        assert held, "对比请求未被路由桩扣住"
        for route in held:
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(TP_COMPARE_BODY))
        expect(loading).to_have_count(0)
        expect(page.locator("[data-tp-compare]")).to_be_visible()
        expect(page.locator("[data-tp-compare] table")).to_have_count(2)
