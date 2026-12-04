# E2E 测试报告（定投计划页净值历史走势弹窗 /data/dca-plan，2026-12-03）

- 运行环境：`.venv/bin/python -m pytest tests/e2e/test_dca_plan_page.py tests/e2e/test_routing.py -v`，
  Playwright chromium headless；`servers` fixture 本地拉起 uvicorn（坏 DSN 59999）+
  vite preview（先 `npm run build` 再起服务），使用 `page.route` 桩模拟 `/api/funds/{code}/navs`、
  `/api/funds?q=`、`/api/funds/dca/plan*` 与 `/api/funds/dca/plan/config`（不污染生产库）。
- 结果统计：总 21 条（20 存量 + 1 新增）| 通过 21 | 失败 0 | 跳过 0 | 耗时 ~30.9s
- 失败分析（逐条）：无。开发过程中先后抓出 3 处问题，归因与处置：
  | 阶段 | 失败现象 | 归因 | 处置 |
  |---|---|---|---|
  | 首轮自测 | 复权首日断言 `1.0` 实际 `1.01` | 测试脚本缺陷（桩数据首日 `pct_chg=1.0` 本就应链乘为 1.01，与引擎同款口径） | 修正断言为 `pytest.approx(1.01)` |
  | 首轮自测 | 「设置计划」搜索下拉空 | 测试脚本缺陷（`**/api/funds?*` glob 抢吞 `dca/plan` 子路径） | fixture 改用尾缀通配 `**/api/funds?q=*` 并升级 `mock_plan_full` 支持激活基金切换 |
  | 一次联跑 | `test_routing.py` 2 例侧栏点击超时 | 环境问题（并发 Chromium 渲染进程 148% CPU 机器负载尖峰） | 复跑即过，未改动 |
- 覆盖评估：计划新增 1 条（E2E-521）全部执行——P0 校验「净值走势」按钮 → `GET /api/funds/000311/navs` →
  弹窗渲染 ECharts 三线（单位/累计/回测复权，`__dcaNavChart` 钩子断言 series 名称与首日复权链乘值）、
  60 净值日副标题，且切到 110030 后弹窗随新基金刷新（navs 请求序 `["000311","110030"]`）；
  既有 E2E-505~520 及 `test_routing.py` 5 条全部通过无回归。后端无改动（复用既有
  `/api/funds/{code}/navs` 端点，本功能为纯前端特性）。
- 稳定性评估：连跑多轮，仅 1 次机器负载尖峰引起的侧栏点击超时（复跑即过，与本轮改动无关）；
  功能用例本身 0 flaky。
- 结论：无头自测多轮连跑全绿，本地预览过目与确认门 2 已获用户确认，达到通过标准，套件就绪。（本报告为四十三轮净值走势弹窗用例；四十四/四十五轮后续用例见各自报告与知识库分册）
