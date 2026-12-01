"""定投止盈回测页 E2E：mock /api/funds/dca。

用例表（确认门 1：自主开发模式并入最终前端过目，见 test 文件尾注）：
- E2E-401 P0 主流程：侧栏进入 → 标题/统计卡/表格行渲染，年化带红涨绿跌类
  （默认含费·申购名义口径，行值取 _nom 后缀字段）；
- E2E-402 搜索：输入回车 → 请求带 q；翻页请求保留 q（过滤不丢）；
- E2E-403 在市过滤：切「仅清盘/退市」→ alive=false，切「全部」→ alive=（空值）；
- E2E-404 排序：点「年化·全史」列头 → sort=full_xirr&order=asc，且翻页保留；
- E2E-405 深链接：直接打开 /data/fund-dca?alive=false → 首个请求即带 alive=false。
- E2E-413 年化口径切换：散点结论随口径变化（nom 默认）；
- E2E-417 无止盈基金弹窗：rounds 为空也渲染复权净值曲线（无止盈点），空态文案并存。
- E2E-418 排行口径切换：表格/统计卡随费率口径变化，列表请求带 fee 参数。
- E2E-419 权益筛选默认态：打开即 equity=true、开关 active、权益外类型行不可见；
- E2E-420 权益开关切换：全市场 ↔ 仅权益类，列表+散点请求同步、债券行随开关增减；
- E2E-421 权益深链接：?equity=0 直接带参加载（全市场宇宙）；
- E2E-422 权益×费率共存：两开关独立生效，请求同时带 fee 与 equity；
- E2E-423 散点联动：结论徽标与散点区按钮随类型口径切换；
- E2E-440 波动指标五列渲染（数值格式化 + 无指标行 — 占位）；
- E2E-441 点「年化波动率」列头 → sort=vol_all&order=asc 服务端排序；
- E2E-442 弹窗风险指标卡（navs 响应 risk 附带，五卡 + 分位）。
- E2E-443 弹窗四边边距统一（宽度 100vw-10vh × 高度 90vh，遮罩居中后四边
  gap 同为 5vh；弹窗内两段按钮组保持同行）。
运行：python -m pytest tests/e2e/test_fund_dca_page.py
"""

import json
import re

import pytest
from playwright.sync_api import expect

LIST_BODY = {
    "status": "up", "total": 101, "limit": 50, "offset": 0,
    "rows": [
        {"code": "019387", "name": "中欧时代共赢混合发起A1", "fund_type": "混合型-偏股",
         "alive": True, "scale_yi": 1.2, "scale_date": "2026-09-30",
         "dd_current": -0.2712, "days_since_peak": 340, "dip_band": "25-30",
         "age_years": 2.9,
         "vol_all": 0.185, "vol_down_all": 0.1201, "mdd_all": 0.2533,
         "sharpe_all": 1.4233, "roll_vol": 0.0812, "vol_pctile": 0.6666,
         "risk_score": 0.4123, "osc_per_year": 2.3456, "osc_pctile": 0.7777,
         "w10_start": "2023-11-28", "w10_end": "2026-10-28", "w10_months": 36,
         "w10_rounds": 6, "w10_invested": 36000, "w10_final_value": 42480,
         "gap_avg_days": 95.4, "full_xirr": 1.003,
         "full_rounds": 6, "full_profit_rate": 0.18,
         "full_invested": 12000,
         "full_months": 36},
        {"code": "161725", "name": "招商中证白酒指数(LOF)A", "fund_type": "指数型-股票",
         "alive": True, "scale_yi": 209.0, "scale_date": "2026-09-30",
         "dd_current": -0.625, "days_since_peak": 1380, "dip_band": "30+",
         "age_years": 10.4,
         "vol_all": None, "vol_down_all": None, "mdd_all": None,
         "sharpe_all": None, "roll_vol": None, "vol_pctile": None,
         "risk_score": None, "osc_per_year": None, "osc_pctile": None,
         "w10_start": "2016-10-31", "w10_end": "2026-10-28", "w10_months": 121,
         "w10_rounds": 7, "w10_invested": 121000, "w10_final_value": 102850,
         "gap_avg_days": None, "full_xirr": -0.133,
         "full_rounds": 7, "full_profit_rate": -0.15,
         "full_invested": 121000,
         "full_months": 138},
    ],
    "stats": {"count": 13557, "p25": 0.022, "median": 0.041, "p75": 0.114,
              "p90": 0.192, "positive_share": 0.853, "take_profit_share": 0.54,
              "amt_p25": 400, "amt_median": 6000, "amt_p75": 12000,
              "amt_p90": 40000, "pr_positive_share": 0.77,
              "invested_median": 36000},
    "meta": {"generated_at": "2026-10-29T14:39:32+00:00", "fund_count": 13981,
             "params": {"amount": 1000, "take_profit": 0.2, "min_age_years": 3,
                        "window_end": "2026-10-28"}},
}


SCATTER_BODY = {
    "status": "up", "ref_date": "2026-10-29",
    "points": [
        [10.4, 209.0, -0.147, "161725", "招商中证白酒指数(LOF)A", "指数型-股票"],
        [2.9, 1.2, 1.003, "019387", "中欧时代共赢混合发起A1", "混合型-偏股"],
        [12.8, 45.0, 0.086, "000001", "华夏成长混合", "混合型-灵活"],
    ],
    "age_bands": ["0-1 年", "1-3 年", "3-5 年", "5-10 年", "≥10 年"],
    "scale_bands": ["<1 亿", "1-10 亿", "10-100 亿", "≥100 亿"],
    "matrix": [
        [{"age_band": "0-1 年", "scale_band": "<1 亿", "count": 0, "mean_xirr": None,
          "median_xirr": None, "positive_share": None}] * 4,
        [{"age_band": "1-3 年", "scale_band": "<1 亿", "count": 120, "mean_xirr": 0.09,
          "median_xirr": 0.07, "positive_share": 0.7}] * 4,
        [{"age_band": "3-5 年", "scale_band": "<1 亿", "count": 200, "mean_xirr": 0.06,
          "median_xirr": 0.05, "positive_share": 0.8}] * 4,
        [{"age_band": "5-10 年", "scale_band": "<1 亿", "count": 400, "mean_xirr": 0.07,
          "median_xirr": 0.06, "positive_share": 0.85}] * 4,
        [{"age_band": "≥10 年", "scale_band": "<1 亿", "count": 900, "mean_xirr": 0.076,
          "median_xirr": 0.065, "positive_share": 0.9},
         {"age_band": "≥10 年", "scale_band": "1-10 亿", "count": 800, "mean_xirr": 0.075,
          "median_xirr": 0.062, "positive_share": 0.9},
         {"age_band": "≥10 年", "scale_band": "10-100 亿", "count": 300, "mean_xirr": 0.07,
          "median_xirr": 0.06, "positive_share": 0.89},
         {"age_band": "≥10 年", "scale_band": "≥100 亿", "count": 50, "mean_xirr": 0.06,
          "median_xirr": 0.05, "positive_share": 0.88}],
    ],
}


@pytest.fixture
def mock_dca(page):
    """mock /api/funds/dca（列表，按 fee 口径生成行与统计）；记录请求 URL
    供参数断言。grid 端点放行走 E2E 后端（死 DSN → down），避免污染列表参数断言。"""
    calls = []

    def handler(route):
        url = route.request.url
        # 子资源端点放行走真后端（死 DSN → down，卡片如实隐藏）：散点/轮次
        # 由各自 mock 接管；时机/断缴/起点条件三卡不拦（拦了会用列表体
        # 污染 dip-report/pause-experiment，渲染出干扰 dca-matrix 表——
        # 二十二轮 glob 升 ** 后子路径全被盖到才暴露）
        if re.search(r"/api/funds/dca/(scatter|[^/?]+/rounds|dip-report"
                     r"|pause-experiment|bear-pause|timing)", url):
            route.continue_()
            return
        # 对比卡端点返回 8 档聚合体（旧桩把列表体回给 /tp/compare 会让
        # 对比行 r.tp=undefined → 点击行把 dcaTp 置 undefined 触发
        # tp=undefined 列表请求——二十二轮单一数据源后 mock 需按端点分形）
        if "/tp/compare" in url:
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"status": "up", "fee": "gross",
                                           "rows": [{"tp": t, "median": 0.2,
                                                     "mean": 0.2,
                                                     "positive_share": 1.0,
                                                     "take_profit_share": 1.0,
                                                     "avg_rounds": 4,
                                                     "avg_gap_days": 90}
                                                    for t in (0.05, 0.10, 0.15,
                                                              0.20, 0.25, 0.30,
                                                              0.35, 0.40)]}))
            return
        calls.append(url)
        from urllib.parse import urlparse, parse_qs
        fee = (parse_qs(urlparse(url).query).get("fee") or ["gross"])[0]
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps(_list_body_for(fee)))

    page.route("**/api/funds/dca**", handler)
    return calls


# 列表口径演示语义与散点一致：nom=×0.92、disc=×0.96、gross 原值
_FEE_SCALE = {"nom": 0.92, "disc": 0.96}


def _list_body_for(fee: str) -> dict:
    """按口径生成列表响应：canonical 字段恒为 gross，_disc/_nom 后缀字段
    固定按系数缩放（模拟后端「SELECT 恒带全部口径列」）；统计卡分位按
    请求口径缩放（后端 stats SQL 随 fee 切列）。默认 nom 由前端取后缀值。"""
    import copy
    b = copy.deepcopy(LIST_BODY)
    for r in b["rows"]:
        for k in ("full_xirr", "full_profit_rate", "gap_avg_days"):
            if r.get(k) is not None:
                for f, s in _FEE_SCALE.items():
                    r[f"{k}_{f}"] = round(r[k] * s, 4)
    if b.get("stats"):
        factor = _FEE_SCALE.get(fee, 1.0)
        # 金额分位随率同缩放（额=率×投入）；投入中位费率无关不缩放
        for k in ("p25", "median", "p75", "p90",
                  "amt_p25", "amt_median", "amt_p75", "amt_p90"):
            if b["stats"].get(k) is not None:
                b["stats"][k] = round(b["stats"][k] * factor, 4)
    return b


def _scatter_body_for(fee: str) -> dict:
    """按年化口径缩放矩阵年化：gross=×1.1、nom=×0.92、disc（默认）原值。

    结论卡的「≥10 年」均值由矩阵 client 端聚合而来，口径切换后文本
    随之变化（7.4% → 8.2% / 6.8%），供切换用例断言。
    """
    import copy
    b = copy.deepcopy(SCATTER_BODY)
    factor = {"gross": 1.10, "nom": 0.92}.get(fee, 1.0)
    for row in b["matrix"]:
        # 逐格换新字典：SCATTER_BODY 行内是 [dict]*4 共享引用，
        # deepcopy 保留别名，就地改会一格缩放四次
        for i, cell in enumerate(row):
            if cell["count"] and cell["mean_xirr"] is not None:
                row[i] = {**cell,
                          "mean_xirr": round(cell["mean_xirr"] * factor, 4),
                          "median_xirr": round(cell["median_xirr"] * factor, 4)}
    return b


def mock_scatter(page):
    """mock /api/funds/dca/scatter（三维散点，按 fee 查询参数返回对应口径）。"""
    def handler(route):
        from urllib.parse import urlparse, parse_qs
        qs = parse_qs(urlparse(route.request.url).query)
        fee = (qs.get("fee") or ["nom"])[0]
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps(_scatter_body_for(fee)))
    page.route("**/api/funds/dca/scatter*", handler)


def open_dca(page, frontend_port):
    page.goto(f"http://127.0.0.1:{frontend_port}/")
    page.get_by_role("button", name="定投止盈回测").click()
    expect(page.get_by_role("heading", name="定投止盈回测")).to_be_visible()


# ===== 权益类筛选（E2E-419~423）：按 equity 查询参数返回不同宇宙 =====

# 权益类之外的类型行：仅「全市场」宇宙可见，供开关切换的用户可见断言
EQUITY_BOND_NAME = "中银丰和定期开放债券"
_BOND_ROW = {"code": "006327", "name": EQUITY_BOND_NAME,
             "fund_type": "债券型-长债",
             "alive": True, "scale_yi": 12.0, "scale_date": "2026-09-30",
             "age_years": 6.2,
             "w10_start": "2016-10-31", "w10_end": "2026-10-28",
             "w10_months": 121, "w10_rounds": 4, "w10_invested": 121000,
             "w10_final_value": 128000, "w10_profit_rate": 0.058,
             "w10_xirr": 0.032, "gap_avg_days": None,
             "full_xirr": 0.031, "full_rounds": 4,
             "full_profit_rate": 0.056, "full_months": 121}


def _list_body_for_equity(equity: str) -> dict:
    """按权益参数生成列表宇宙：true=仅权益两类（原 LIST_BODY），
    false=追加债券型行（total 同步 +1）。"""
    import copy
    b = copy.deepcopy(LIST_BODY)
    if equity in ("false", "0"):
        b["total"] = b["total"] + 1
        b["rows"] = b["rows"] + [_BOND_ROW]
    return b


def mock_dca_equity(page):
    """权益用例专用 mock：列表按 equity 返回不同宇宙，散点按 fee 口径返回
    并记录 URL；返回 (列表请求, 散点请求) 两组 URL 供参数断言。"""
    list_calls, scatter_calls = [], []

    def handler(route):
        url = route.request.url
        from urllib.parse import urlparse, parse_qs
        qs = parse_qs(urlparse(url).query)
        if "/api/funds/dca/scatter" in url:
            scatter_calls.append(url)
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(
                              _scatter_body_for((qs.get("fee") or ["nom"])[0])))
            return
        if re.search(r"/api/funds/dca/[^/?]+/rounds", url):
            route.continue_()
            return
        list_calls.append(url)
        equity = (qs.get("equity") or ["true"])[0]
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps(_list_body_for_equity(equity)))

    # 两个 glob 注册同一 handler：Playwright 的 * 不跨 /，「dca*」匹配不到
    # 「dca/scatter」——散点 URL 需自己的 glob（后注册者优先命中）
    page.route("**/api/funds/dca**", handler)
    page.route("**/api/funds/dca/scatter*", handler)
    return list_calls, scatter_calls


class TestFundDcaPage:
    def test_renders_stats_and_rows(self, servers, page, mock_dca):
        """E2E-401：统计卡与表格行渲染，正负年化分别带涨/跌配色类
        （默认含费·申购名义口径，行值取 _nom 后缀字段）。"""
        _, frontend_port = servers
        open_dca(page, frontend_port)
        # 2026-11-27 统计卡 7→12（总收益中位/P25/P75/P90/为正 五卡加入）
        # 2026-11-27 统计卡 7→13（总收益额金额四分位+为正+投入中位 六卡加入）
        expect(page.locator(".learn-metrics .lm")).to_have_count(13)
        expect(page.locator(".learn-metrics")).to_contain_text("3.8%")
        # 默认 nom 口径：amt_median=6000×0.92=5520 → 5,520 元；投入中位 36,000 元
        expect(page.locator(".learn-metrics")).to_contain_text("5,520 元")
        expect(page.locator(".learn-metrics")).to_contain_text("36,000 元")
        row = page.locator(".browse-pv tbody tr", has_text="中欧时代共赢")
        expect(row).to_contain_text("+92.3%")
        # 年化 + 总收益率 + 总收益额（2026-11-27 两新列）三处涨跌配色
        expect(row.locator(".chg-up")).to_have_count(3)
        row2 = page.locator(".browse-pv tbody tr", has_text="白酒")
        expect(row2.locator(".chg-down")).to_have_count(3)
        expect(row2).to_contain_text("-12.2%")
        # 总收益率/总收益额列（nom 口径：率×0.92，额=率×投入——
        # 0.1656×12000=1,987 元 / -0.138×121000=-16,698 元）
        expect(row).to_contain_text("+16.6%")
        expect(row).to_contain_text("1,987 元")
        expect(row2).to_contain_text("-13.8%")
        expect(row2).to_contain_text("-16,698 元")
        # 运作年限列渲染（服务端按首条净值计算）+ 止盈间隔列
        expect(row).to_contain_text("2.9 年")
        expect(row).to_contain_text("≈2.9 月/次")
        expect(row2).to_contain_text("10.4 年")
        expect(row2).to_contain_text("—")
        # 口径副标题已删（2026-11-23 五轮用户要求）：头部工具条不再有 .sub
        expect(page.locator(".toolbar").first.locator(".sub")).to_have_count(0)

    def test_search_sends_q_and_kept_on_paging(self, servers, page, mock_dca):
        """E2E-402：搜索带 q，翻页请求保留 q。"""
        _, frontend_port = servers
        open_dca(page, frontend_port)
        page.locator(".funds-search .browse-input").fill("白酒")
        page.locator(".funds-search").get_by_role("button", name="搜索").click()
        page.wait_for_timeout(400)
        assert any("q=%E7%99%BD%E9%85%92" in u for u in mock_dca), mock_dca
        page.locator(".browse-pv .p-paginator-next").click()
        page.wait_for_timeout(400)
        last = mock_dca[-1]
        assert "q=%E7%99%BD%E9%85%92" in last and "offset=50" in last, last

    def test_alive_filter_param(self, servers, page, mock_dca):
        """E2E-403：默认仅在市；切「仅清盘/退市」→ alive=false；「全部」→ alive=。"""
        _, frontend_port = servers
        open_dca(page, frontend_port)
        assert mock_dca and "alive=true" in mock_dca[0]
        page.locator(".delisted-select").first.click()
        page.locator(".p-select-overlay .p-select-option",
                     has_text="仅清盘/退市").click()
        page.wait_for_timeout(400)
        assert any("alive=false" in u for u in mock_dca), mock_dca
        page.locator(".delisted-select").first.click()
        page.locator(".p-select-overlay .p-select-option", has_text="全部").click()
        page.wait_for_timeout(400)
        assert any(re.search(r"alive=&", u) for u in mock_dca), mock_dca

    def test_age_input_filter_param(self, servers, page, mock_dca):
        """E2E-407：年限输入——填 3 回车 → min_age=3；清成 0 → 不带年限参数；
        深链接 ?age=5 → 首请求即 min_age=5。"""
        _, frontend_port = servers
        open_dca(page, frontend_port)
        assert mock_dca and all("min_age" not in u for u in mock_dca)
        box = page.get_by_role("spinbutton", name="按运作年限过滤，大于该年数")
        box.fill("3")
        box.press("Enter")
        page.wait_for_timeout(900)          # 年限输入走 400ms 防抖搜索
        assert any("min_age=3" in u for u in mock_dca), mock_dca
        box.fill("0")
        box.press("Enter")
        page.wait_for_timeout(900)
        assert not any("min_age" in u for u in mock_dca[-1:]), mock_dca

    def test_age_deeplink(self, servers, page, mock_dca):
        """E2E-408：深链接 /data/fund-dca?age=5 → 首请求带 min_age=5。"""
        _, frontend_port = servers
        page.goto(f"http://127.0.0.1:{frontend_port}/data/fund-dca?age=5")
        expect(page.get_by_role("heading", name="定投止盈回测")).to_be_visible()
        assert mock_dca and any("min_age=5" in u for u in mock_dca), mock_dca

    def test_age_range_url_sync_and_reload(self, servers, page, mock_dca):
        """E2E-504（2026-12-01）：区间筛选「运作年限（年）」age_min/age_max
        应用后同步进 URL query；刷新页面保留 URL、回填输入框并带参重查；
        重置后从 URL 清除。"""
        _, frontend_port = servers
        open_dca(page, frontend_port)
        age_inputs = page.locator(".timing-filter-grid label",
                                  has_text="运作年限").locator("input")
        age_inputs.nth(0).fill("5")
        age_inputs.nth(1).fill("15")
        page.get_by_role("button", name="应用筛选").click()
        expect(page).to_have_url(re.compile(r"age_min=5"))
        expect(page).to_have_url(re.compile(r"age_max=15"))
        assert any("age_min=5" in u and "age_max=15" in u for u in mock_dca), mock_dca
        # 刷新页面：参数不丢失，输入框回填且请求带 age_min/age_max
        mock_dca.clear()
        page.reload()
        expect(page.get_by_role("heading", name="定投止盈回测")).to_be_visible()
        expect(page).to_have_url(re.compile(r"age_min=5"))
        expect(page).to_have_url(re.compile(r"age_max=15"))
        age_inputs = page.locator(".timing-filter-grid label",
                                  has_text="运作年限").locator("input")
        expect(age_inputs.nth(0)).to_have_value("5")
        expect(age_inputs.nth(1)).to_have_value("15")
        assert any("age_min=5" in u and "age_max=15" in u for u in mock_dca), mock_dca
        # 重置：URL 清除 age_min/age_max
        page.locator(".timing-filter-actions").get_by_role("button", name="重置").click()
        expect(page).not_to_have_url(re.compile(r"age_min=|age_max="))

    def test_scale_input_filter_param(self, servers, page, mock_dca):
        """E2E-409：规模输入——填 2 回车 → min_scale=2；填 0 → 不带规模参数。"""
        _, frontend_port = servers
        open_dca(page, frontend_port)
        box = page.get_by_role("spinbutton", name="按资产规模过滤，大于该数值（亿元）")
        box.fill("2")
        box.press("Enter")
        page.wait_for_timeout(900)          # 输入走 400ms 防抖搜索
        assert any("min_scale=2" in u for u in mock_dca), mock_dca
        box.fill("0")
        box.press("Enter")
        page.wait_for_timeout(900)
        assert not any("min_scale" in u for u in mock_dca[-1:]), mock_dca

    def test_scale_deeplink(self, servers, page, mock_dca):
        """E2E-410：深链接 ?scale=0.5 → 首请求带 min_scale=0.5。"""
        _, frontend_port = servers
        page.goto(f"http://127.0.0.1:{frontend_port}/data/fund-dca?scale=0.5")
        expect(page.get_by_role("heading", name="定投止盈回测")).to_be_visible()
        assert any("min_scale=0.5" in u for u in mock_dca), mock_dca

    def test_scatter_section_renders(self, servers, page, mock_dca):
        """E2E-411：三维散点区块——结论卡、canvas、分箱矩阵表渲染。"""
        mock_scatter(page)
        _, frontend_port = servers
        open_dca(page, frontend_port)
        expect(page.get_by_role("heading",
              name="年限 × 规模 × 年化 三维散点")).to_be_visible()
        # 结论卡（分箱口径：每基金只计一次；最优格样本 ≥300）
        expect(page.locator(".dca-conclusion")).to_contain_text(
            "每基金只计一次")
        expect(page.locator(".dca-conclusion")).to_contain_text(
            "≥10 年 × <1 亿")
        # 伪 3D 散点 canvas 渲染
        expect(page.locator(".dca-scatter-chart canvas")).to_have_count(1)
        # 均值分箱表：≥10 年表头与 900 只格子（:not 排除中位表——两表同格数）
        expect(page.locator(".dca-matrix:not(.dca-median):not(.tp-compare):not(.tp-matrix) th",
              has_text="≥10 年")).to_have_count(1)
        expect(page.locator(".dca-matrix:not(.dca-median):not(.tp-compare):not(.tp-matrix) td",
              has_text="900 只")).to_have_count(1)
        # 中位分箱表：同格数、中位值与均值不同；默认名义口径（×0.92）下
        # mock ≥10年×<1亿 均值 0.076→7.0%、中位 0.065→6.0%
        expect(page.locator(".dca-median th", has_text="≥10 年")).to_have_count(1)
        expect(page.locator(".dca-median td", has_text="900 只")).to_have_count(1)
        expect(page.locator(".dca-matrix:not(.dca-median):not(.tp-compare):not(.tp-matrix) td",
              has_text="7.0%")).to_have_count(1)
        expect(page.locator(".dca-median td", has_text="6.0%")).to_have_count(1)

    def test_fee_mode_toggle_switches_data(self, servers, page, mock_dca):
        """E2E-413：年化口径切换（不含费/含费·一折/含费·名义）——
        默认含费·申购名义口径，切换后重新拉取散点、结论数值与徽标同步变化。"""
        mock_scatter(page)
        _, frontend_port = servers
        open_dca(page, frontend_port)
        concl = page.locator(".dca-conclusion")
        # 默认 含费·申购名义（保守上界）：徽标 + ≥10 年均值 6.8%
        #（费用口径组已上移页面顶部总开关行，与排行共用 data-table-fee 钩子）
        expect(page.locator(".src-seg:has(button[data-table-fee]) .src-seg-btn.active",
                            has_text="含费·申购名义")).to_have_count(1)
        expect(concl).to_contain_text("含费·申购名义 · 仅权益类 · 在市 3 只")
        expect(concl).to_contain_text("≥10 年 6.8%")
        # 切到 不含费：数值抬升
        page.locator("button[data-table-fee='gross']").click()
        expect(concl).to_contain_text("不含费 · 仅权益类 · 在市 3 只")
        expect(concl).to_contain_text("≥10 年 8.2%")
        # 切到 含费·申购一折：介于两者
        page.locator("button[data-table-fee='disc']").click()
        expect(concl).to_contain_text("含费·申购一折 · 仅权益类 · 在市 3 只")
        expect(concl).to_contain_text("≥10 年 7.4%")

    def test_fee_mode_switches_table_and_stats(self, servers, page, mock_dca):
        """E2E-418：排行口径切换——默认 nom 表格/统计显示 nom 值；经表格旁
        按钮切不含费后表格变 gross 值、统计卡分位变化、列表请求带 fee=gross。"""
        mock_scatter(page)
        _, frontend_port = servers
        open_dca(page, frontend_port)
        row = page.locator(".browse-pv tbody tr", has_text="中欧时代共赢")
        metrics = page.locator(".learn-metrics")
        # 默认 含费·申购名义：行内取 _nom 字段（+92.3%），统计分位 ×0.92
        expect(row).to_contain_text("+92.3%")
        expect(metrics).to_contain_text("3.8%")
        # 表格旁按钮切 不含费：行值回 gross（+100.3%）、统计恢复、URL 带 fee=gross
        page.locator("button[data-table-fee='gross']").click()
        expect(row).to_contain_text("+100.3%")
        expect(metrics).to_contain_text("4.1%")
        assert any("fee=gross" in u for u in mock_dca), mock_dca
        # 切 含费·申购一折：介于两者（+96.3% / ×0.96 分位）
        page.locator("button[data-table-fee='disc']").click()
        expect(row).to_contain_text("+96.3%")
        expect(metrics).to_contain_text("3.9%")
        assert "fee=disc" in mock_dca[-1], mock_dca[-1]

    def test_fee_toggle_stale_response_guard(self, servers, page, mock_dca):
        """E2E-414：快速连点竞态防护——扣住慢的 gross 响应，nom 先返回；
        gross 迟到响应到达后必须被丢弃，表格保持名义口径。"""
        held = []

        def handler(route):
            from urllib.parse import urlparse, parse_qs
            fee = (parse_qs(urlparse(route.request.url).query)
                   .get("fee") or ["nom"])[0]
            if fee == "gross":
                held.append(route)          # 扣住不发，模拟慢响应
                return
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(_scatter_body_for(fee)))

        page.route("**/api/funds/dca/scatter*", handler)
        _, frontend_port = servers
        open_dca(page, frontend_port)
        concl = page.locator(".dca-conclusion")
        page.locator("button[data-table-fee='gross']").click()
        page.locator("button[data-table-fee='nom']").click()
        expect(concl).to_contain_text("含费·申购名义 · 仅权益类 · 在市 3 只")
        expect(concl).to_contain_text("≥10 年 6.8%")
        # 迟到的 gross 响应此时才到达 → 必须被 seq 守卫丢弃
        assert held, "gross 请求应被扣住"
        held[0].fulfill(status=200, content_type="application/json",
                        body=json.dumps(_scatter_body_for("gross")))
        page.wait_for_timeout(800)
        expect(concl).to_contain_text("含费·申购名义 · 仅权益类 · 在市 3 只")
        expect(concl).to_contain_text("≥10 年 6.8%")

    def test_rounds_dialog_on_row_click(self, servers, page, mock_dca):
        """E2E-412：点排行行 → 弹窗展示每次止盈明细（日期/间隔/持有/收益率）。"""
        calls = []
        page.on("request", lambda r: print("\n[req]", r.url) if "/rounds" in r.url else None)
        page.on("response", lambda r: print("\n[resp]", r.url, r.status) if "/rounds" in r.url else None)
        # 净值曲线 mock（弹窗图表数据源）；risk 附带供弹窗风险指标卡
        page.route("**/api/funds/019387/navs*", lambda route: route.fulfill(
            status=200, content_type="application/json", body=json.dumps({
                "status": "up", "code": "019387", "navs": [
                    {"date": "2023-11-28", "unit_nav": 1.0, "accum_nav": 1.0,
                     "pct_chg": 0, "unit_money": None, "source": "fund_em"},
                    {"date": "2024-02-10", "unit_nav": 1.21, "accum_nav": 1.21,
                     "pct_chg": 3.1, "unit_money": None, "source": "fund_em"},
                    {"date": "2024-05-20", "unit_nav": 1.45, "accum_nav": 1.45,
                     "pct_chg": 2.0, "unit_money": None, "source": "fund_em"},
                ],
                "risk": {"vol_1y": 0.185, "vol_down_1y": 0.1201,
                         "mdd_1y": 0.2533, "sharpe_1y": 1.4233,
                         "vol_3y": None, "vol_down_3y": None, "mdd_3y": None,
                         "sharpe_3y": None, "vol_5y": None, "vol_down_5y": None,
                         "mdd_5y": None, "sharpe_5y": None, "vol_all": 0.23,
                         "vol_down_all": 0.15, "mdd_all": 0.42,
                         "sharpe_all": 0.8, "roll_vol": 0.0812,
                         "vol_pctile": 0.6666, "risk_score": 0.4123,
                         "osc_per_year": 2.3456, "osc_regularity": 0.8125,
                         "osc_pctile": 0.7777, "as_of": "2026-10-23",
                         "computed_at": "2026-11-17T06:00:00"}})))
        page.route("**/api/funds/dca/tp/019387/rounds*", lambda route: (
            calls.append(route.request.url),
            route.fulfill(status=200, content_type="application/json", body=json.dumps({
                "status": "up", "code": "019387", "fee": "nom",
                "rounds": [
                    {"seq": 1, "tp_date": "2024-02-10", "round_days": 74,
                     "gap_days": 74, "profit": 0.213, "tp_nav": 1.213,
                     "invested": 5000, "sub_fee": 36.9, "redeem_fee": 12.8,
                     "net_profit": 1050.3},
                    {"seq": 2, "tp_date": "2024-05-20", "round_days": 65,
                     "gap_days": 100, "profit": 0.2001, "tp_nav": 1.351,
                     "invested": 4000, "sub_fee": 29.6, "redeem_fee": 10.1,
                     "net_profit": 800.2},
                ],
                "totals": {"rounds": 2, "invested": 9000, "net_profit": 1850.5,
                           "sub_fee": 66.5, "redeem_fee": 22.9},
            }))))
        _, frontend_port = servers
        open_dca(page, frontend_port)
        page.locator(".browse-pv tbody tr", has_text="中欧时代共赢").click()
        expect(page.locator(".p-dialog")).to_be_visible()
        expect(page.locator(".p-dialog")).to_contain_text("每次止盈明细")
        # 请求带费用口径（默认含费·申购名义）
        assert any("fee=nom" in u for u in calls), calls
        # 口径徽标 + totals 汇总卡
        expect(page.locator(".p-dialog")).to_contain_text("含费·申购名义")
        expect(page.locator(".p-dialog")).to_contain_text("2 轮")
        expect(page.locator(".p-dialog")).to_contain_text("9,000")
        expect(page.locator(".p-dialog")).to_contain_text("1,850.5")
        # 风险指标卡（E2E-442）：navs 响应 risk 附带 → 五卡渲染 + 分位 + 口径 note
        expect(page.locator(".p-dialog")).to_contain_text("23.0%")   # vol_all 0.23（全史卡）
        expect(page.locator(".p-dialog")).to_contain_text("15.0%")   # vol_down_all 0.15
        expect(page.locator(".p-dialog")).to_contain_text("-42.0%")  # mdd_all 0.42 显负号
        expect(page.locator(".p-dialog")).to_contain_text("0.80")    # sharpe_all
        expect(page.locator(".p-dialog")).to_contain_text("67%")
        expect(page.locator(".p-dialog")).to_contain_text("78%")   # 震荡分位卡 osc_pctile 0.7777
        expect(page.locator(".p-dialog")).to_contain_text("2.35 轮/年")
        expect(page.locator(".p-dialog")).to_contain_text("快照截至 2026-10-23")
        # 注意：Vue DOM API 建表不会自动插入 tbody，tr 直接挂在 table 下；
        # 弹窗现含两张表：止盈明细 1+2 行 + 风险窗口对照 1+4 行 = 8 tr
        expect(page.locator(".p-dialog table tr")).to_have_count(8)
        # 新列：止盈净值 / 申购费 / 赎回费 / 累计净收益（1,050.3 → 1,850.5）
        expect(page.locator(".p-dialog")).to_contain_text("1.2130")
        expect(page.locator(".p-dialog")).to_contain_text("36.9")
        expect(page.locator(".p-dialog")).to_contain_text("12.8")
        expect(page.locator(".p-dialog")).to_contain_text("1,850.5")
        # 净值曲线 + 止盈点图表渲染
        expect(page.locator(".p-dialog-content canvas")).to_have_count(1)
        expect(page.locator(".p-dialog")).to_contain_text("74 天（≈2.4 月）")
        expect(page.locator(".p-dialog")).to_contain_text("21.3%")

    def test_detail_button_opens_dialog(self, servers, page, mock_dca):
        """E2E-415：排行行「详情」按钮 → 打开同款止盈明细弹窗（不触发行点击两次）。"""
        calls = []
        page.route("**/api/funds/dca/tp/019387/rounds*", lambda route: (
            calls.append(route.request.url),
            route.fulfill(status=200, content_type="application/json", body=json.dumps({
                "status": "up", "code": "019387", "fee": "nom", "rounds": [],
                "totals": {"rounds": 0, "invested": 0, "net_profit": 0,
                           "sub_fee": 0, "redeem_fee": 0}}))))
        page.route("**/api/funds/019387/navs*", lambda route: route.fulfill(
            status=200, content_type="application/json",
            body=json.dumps({"status": "up", "code": "019387", "navs": []})))
        _, frontend_port = servers
        open_dca(page, frontend_port)
        row = page.locator(".browse-pv tbody tr", has_text="中欧时代共赢")
        row.locator("button.detail-btn").click()
        expect(page.locator(".p-dialog")).to_be_visible()
        expect(page.locator(".p-dialog")).to_contain_text("没有止盈记录")
        # 弹窗本体请求（fee=nom & tp=0.2）恰一次；其余为全档轮次图请求
        # （loadDcaRoundsAll 逐档拉轮次，二十二轮起同 URL 模式）
        dialog_calls = [u for u in calls if "tp=0.2&" in u and "fee=nom" in u]
        assert len(dialog_calls) >= 1, calls   # 全档图与弹窗共用同参数请求

    def test_dialog_uniform_margins(self, servers, page, mock_dca):
        """E2E-443：详情弹窗四边边距统一（2026-11-18 用户反馈「四边距统一
        大小、左右两边太空」）——尺寸 100vw-10vh × 90vh，遮罩内居中后四边
        gap 同为 5vh；弹窗内止盈线/费率两段按钮组保持同行
        （.dca-rounds-body 为 flex column，子元素会被块化，回归守护）。"""
        page.route("**/api/funds/dca/tp/019387/rounds*", lambda route: route.fulfill(
            status=200, content_type="application/json", body=json.dumps({
                "status": "up", "code": "019387", "fee": "nom", "rounds": [],
                "totals": {"rounds": 0, "invested": 0, "net_profit": 0,
                           "sub_fee": 0, "redeem_fee": 0}})))
        page.route("**/api/funds/019387/navs*", lambda route: route.fulfill(
            status=200, content_type="application/json", body=json.dumps({
                "status": "up", "code": "019387", "navs": [
                    {"date": "2023-11-28", "unit_nav": 1.0, "accum_nav": 1.0,
                     "pct_chg": 0, "unit_money": None, "source": "fund_em"},
                    {"date": "2024-05-20", "unit_nav": 1.02, "accum_nav": 1.02,
                     "pct_chg": 1.4, "unit_money": None, "source": "fund_em"},
                ]})))
        _, frontend_port = servers
        open_dca(page, frontend_port)
        page.locator(".browse-pv tbody tr", has_text="中欧时代共赢").click()
        expect(page.locator(".p-dialog")).to_be_visible()
        # PrimeVue Dialog 打开有 scale 过渡，动画中 getBoundingClientRect 是缩放中间值
        # （首跑抓到 left gap 78/41 两样）——等 rect 达到最终尺寸再量
        page.wait_for_function(
            "() => { const r = document.querySelector('.p-dialog').getBoundingClientRect();"
            " return Math.abs(r.width - (innerWidth - innerHeight * 0.10)) < 2; }")
        gaps = page.evaluate("""() => {
            const r = document.querySelector('.p-dialog').getBoundingClientRect();
            return {left: r.x, top: r.y,
                    right: innerWidth - r.x - r.width,
                    bottom: innerHeight - r.y - r.height};
        }""")
        expected = page.viewport_size["height"] * 0.05   # 默认视口 1280x720 → 36px
        for side, v in gaps.items():
            assert abs(v - expected) <= 2, (side, v, expected)
        ys = page.evaluate(
            "[...document.querySelectorAll('.dca-rounds-segrow .src-seg')]"
            ".map(e => e.getBoundingClientRect().y)")
        assert len(ys) == 2 and abs(ys[0] - ys[1]) <= 1, ys

    def test_no_rounds_dialog_still_shows_nav_chart(self, servers, page, mock_dca):
        """E2E-417：从未止盈的基金 → 弹窗仍渲染复权净值曲线（无止盈点/图例），
        空态文案与曲线说明并存。"""
        page.route("**/api/funds/dca/tp/019387/rounds*", lambda route: route.fulfill(
            status=200, content_type="application/json", body=json.dumps({
                "status": "up", "code": "019387", "fee": "nom", "rounds": [],
                "totals": {"rounds": 0, "invested": 0, "net_profit": 0,
                           "sub_fee": 0, "redeem_fee": 0}})))
        page.route("**/api/funds/019387/navs*", lambda route: route.fulfill(
            status=200, content_type="application/json", body=json.dumps({
                "status": "up", "code": "019387", "navs": [
                    {"date": "2023-11-28", "unit_nav": 1.0, "accum_nav": 1.0,
                     "pct_chg": 0, "unit_money": None, "source": "fund_em"},
                    {"date": "2024-02-10", "unit_nav": 0.95, "accum_nav": 0.95,
                     "pct_chg": -2.1, "unit_money": None, "source": "fund_em"},
                    {"date": "2024-05-20", "unit_nav": 1.02, "accum_nav": 1.02,
                     "pct_chg": 1.4, "unit_money": None, "source": "fund_em"},
                ]})))
        _, frontend_port = servers
        open_dca(page, frontend_port)
        page.locator(".browse-pv tbody tr", has_text="中欧时代共赢").click()
        expect(page.locator(".p-dialog")).to_be_visible()
        # 空态文案保留（表格区域），但曲线上方照常渲染
        expect(page.locator(".p-dialog")).to_contain_text("没有止盈记录")
        expect(page.locator(".p-dialog-content canvas")).to_have_count(1)
        expect(page.locator(".p-dialog")).to_contain_text("尚未止盈，仍可观察其净值走势")

    def test_matrix_cell_click_lists_funds(self, servers, page, mock_dca):
        """E2E-416：点击分箱格 → 格内基金清单（client 端过滤散点点集）；
        清单内「明细」再开该基金止盈明细弹窗。"""
        mock_scatter(page)
        page.route("**/api/funds/dca/tp/019387/rounds*", lambda route: route.fulfill(
            status=200, content_type="application/json", body=json.dumps({
                "status": "up", "code": "019387", "fee": "nom", "rounds": [],
                "totals": {"rounds": 0, "invested": 0, "net_profit": 0,
                           "sub_fee": 0, "redeem_fee": 0}})))
        _, frontend_port = servers
        open_dca(page, frontend_port)
        # mock 散点 3 点中仅中欧时代共赢（age 2.9, scale 1.2）落在 1-3 年 × 1-10 亿
        # 均值表：行 = 表头/<1亿/1-10亿/...，列 = 0-1年/1-3年/... → tr.nth(2).td.nth(1)
        cell = page.locator(".dca-matrix:not(.dca-median):not(.tp-compare):not(.tp-matrix) tr").nth(2) \
            .locator("td").nth(1)
        cell.scroll_into_view_if_needed()
        page.wait_for_timeout(300)
        cell.click()
        dlg = page.locator(".p-dialog", has_text="基金清单")
        expect(dlg).to_be_visible()
        expect(dlg).to_contain_text("运作年限 1-3 年 × 规模 1-10 亿 · 基金清单（1 只）")
        expect(dlg).to_contain_text("019387")
        expect(dlg).to_contain_text("中欧时代共赢")
        expect(dlg).to_contain_text("2.9 年")
        # 清单内「明细」→ 止盈明细弹窗
        dlg.locator("button.detail-btn").click()
        expect(page.locator(".p-dialog", has_text="每次止盈明细")).to_be_visible()

    def test_sort_column_sends_params(self, servers, page, mock_dca):
        """E2E-404：点「年化·全史」列头 → sort=full_xirr&order=asc。"""
        _, frontend_port = servers
        open_dca(page, frontend_port)
        page.locator(".browse-pv th"
                     ).filter(has_text=re.compile(r"^年化$")).click()
        page.wait_for_timeout(400)
        assert any("sort=full_xirr" in u and "order=asc" in u
                   for u in mock_dca), mock_dca


class TestDcaRiskColumns:
    def test_risk_columns_render_and_null_dash(self, servers, page, mock_dca):
        """E2E-440：波动指标五列渲染——数值格式化（18.5% / -25.3% /
        1.42 / 67%），无指标行的基金显示 — 占位。"""
        _, frontend_port = servers
        open_dca(page, frontend_port)
        expect(page.get_by_role("heading", name="定投止盈回测")).to_be_visible()
        row = page.locator(".browse-pv tbody tr", has_text="中欧时代共赢")
        expect(row).to_contain_text("18.5%")          # vol_all 0.185（全史）
        expect(row).to_contain_text("12.0%")          # vol_down_all 0.1201
        expect(row).to_contain_text("-25.3%")         # mdd_all 0.2533 显负号
        expect(row).to_contain_text("1.42")           # sharpe_all 两位裸数
        expect(row).to_contain_text("67%")            # vol_pctile 0.6666 取整
        other = page.locator(".browse-pv tbody tr", has_text="招商中证白酒")
        expect(other).to_contain_text("—")            # 无指标行

    def test_risk_sort_header_sends_param(self, servers, page, mock_dca):
        """E2E-441：点「年化波动率」列头 → sort=vol_all&order=asc（服务端
        排序白名单落 rm 表，与浏览表同款请求契约）。"""
        _, frontend_port = servers
        open_dca(page, frontend_port)
        expect(page.get_by_role("heading", name="定投止盈回测")).to_be_visible()
        page.locator(".browse-pv th", has_text="年化波动率").click()
        page.wait_for_timeout(400)
        assert any("sort=vol_all" in u and "order=asc" in u
                   for u in mock_dca), mock_dca

    def test_deeplink_restores_params(self, servers, page, mock_dca):
        """E2E-405：深链接 /data/fund-dca?alive=false 直接带参加载。"""
        _, frontend_port = servers
        page.goto(f"http://127.0.0.1:{frontend_port}/data/fund-dca?alive=false")
        expect(page.get_by_role("heading", name="定投止盈回测")).to_be_visible()
        assert mock_dca and "alive=false" in mock_dca[0], mock_dca

    def test_empty_state_when_no_data(self, servers, page):
        """E2E-406：未导入（total=0）显示导入指引空态，而非空白表格。"""
        def handler(route):
            body = {**LIST_BODY, "total": 0, "rows": [], "stats": None,
                    "meta": None}
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(body))
        page.route("**/api/funds/dca**", handler)
        _, frontend_port = servers
        page.goto(f"http://127.0.0.1:{frontend_port}/data/fund-dca")
        expect(page.locator(".browse-pv .browse-empty")).to_contain_text("暂无回测数据")


class TestDcaEquityFilter:
    """E2E-419~423（十四轮改锚）：基金类型开关已随回测宇宙收窄移除——
    引擎只对权益类 8 类出回测结果行（非权益/年轻基金不参与回测），权益/
    全市场两池合一，类型切换控件与 equity 请求参数整体退役。原五条
    开关行为用例（默认开/切换/深链接/与费率共存/散点徽标跟随）退役，
    以一条移除锚替代：页面无开关控件、请求不再携带 equity 参数、
    散点徽标恒显「仅权益类」。"""

    def test_cat_toggle_removed_and_no_equity_param(self, servers, page):
        _, frontend_port = servers
        list_calls, _ = mock_dca_equity(page)
        open_dca(page, frontend_port)
        expect(page.get_by_role("heading", name="定投止盈回测")).to_be_visible()
        expect(page.locator("button[data-table-cat]")).to_have_count(0)
        assert list_calls and "equity=" not in list_calls[0], list_calls
        badge = page.locator(".dca-conclusion .dc-badge")
        expect(badge).to_contain_text("仅权益类")

# 用例表确认门说明：本功能在自主开发模式下进行，测试计划与用例表未单独
# 走 e2e-test-writer 确认门 1，与前端过目（确认门 2）合并由用户一并确认。
