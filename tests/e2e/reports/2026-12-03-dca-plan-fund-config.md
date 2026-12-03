# E2E 测试报告（定投计划页设置定投基金与全参数持久化 /data/dca-plan，2026-12-03）

- 运行环境：`.venv/bin/python -m pytest tests/e2e/test_dca_plan_page.py tests/e2e/test_routing.py -v`，
  Playwright chromium headless；`servers` fixture 本地拉起 uvicorn（坏 DSN 59999）+
  vite preview（先 `npm run build` 再起服务），使用 `page.route` 桩模拟 `/api/funds?*`、
  `/api/funds/dca/plan*` 与 `/api/funds/dca/plan/config`（不污染生产库）。
- 结果统计：总 14 条（12 存量 + 2 新增）| 通过 14 | 失败 0 | 跳过 0 | 耗时 ~21.6s
- 失败分析（逐条）：无。首轮自测 E2E-508 曾抓出 1 处产品缺陷，归因与处置：
  | 用例 | 失败现象 | 归因 | 处置 |
  |---|---|---|---|
  | E2E-508 | URL 未同步 `base=2000` | **产品缺陷**（`loadDcaPlan` 回填服务端响应时无条件覆写 `dcaPlanBase`，把用户刚输入的覆写值冲回服务端原值） | `loadDcaPlan` 改为仅回填未覆写字段（`!ov.<field>`），重构建复测通过 |
- 覆盖评估：计划新增 2 条全部执行——E2E-518（P0 「设置计划」弹窗搜索点选 110030 基金、改全量参数保存落库 `set_active=True`、页面与标题切换、无参数整页刷新仍自动记住 110030 与参数）、
  E2E-519（P1 无结果关键词显「未找到匹配基金」空态、非法基础金额 50 校验拦截不发请求）；既有 E2E-505~517 及 `test_routing.py` 5 条全部通过无回归（注：E2E-508 初始断言随产品行为演进由「初始请求带 base=1000」调整为「初始输入框按服务端回显 1000」，以支持无参数打开加载落库配置）。
  后端 `fund_dca_plan_prefs` 幂等补列、`app_settings` 激活基金读写、局部更新 `COALESCE` 不冲既有字段、未知基金 400 拒绝、400 参数校验及 `day`/`buy_day` 兼容由 `backend/tests/test_dca_plan.py` 6 个新增单测（共 57 个）覆盖。
- 稳定性评估：连跑两轮均 14/14 passed（含路由联跑 19/19 passed），无 flaky。
- 结论：无头自测连跑两轮全绿，本地预览过目与确认门 2 已获用户确认，达到通过标准，套件就绪。
