# E2E 测试报告（定投计划页净值与回测/回撤锚点卡 /data/dca-plan，2026-12-03）

- 运行环境：`.venv/bin/python -m pytest tests/e2e/test_dca_plan_page.py tests/e2e/test_routing.py -v`，
  Playwright chromium headless；`servers` fixture 本地拉起 uvicorn（坏 DSN 59999）+
  vite preview（先 `npm run build` 再起服务），使用 `page.route` 桩模拟 `/api/funds/dca/plan*`。
- 结果统计：总 15 条（14 存量 + 1 新增）| 通过 15 | 失败 0 | 跳过 0 | 耗时 ~23.8s
- 失败分析（逐条）：无。首轮自测 E2E-505 曾因同名标签「当前回撤」在行动卡与新净值锚点卡同时出现触发 Playwright strict mode 冲突，与既有「已落袋收益」同款 `.first` 消歧后复测通过。
- 覆盖评估：计划新增 1 条（E2E-520）全部执行——校验 `[data-nav-info]` 4 格展示最新单位/累计净值+日期、回测复权净值+复权因子、历史峰值+峰值出现日期+当前回撤、回测起点基准+起点日期；既有 E2E-505~519 及 `test_routing.py` 5 条全部通过无回归。
  后端 `build_plan()` 的 `nav_info` 派生（含分红复权因子、峰值日期精确计算、单调上涨 0 回撤、NaN/0 单位净值边界防御）由 `backend/tests/test_dca_plan.py` 3 个新增单测（共 60 个）覆盖。
- 稳定性评估：连跑两轮均 15/15 passed（含路由联跑 20/20 passed），无 flaky。
- 结论：无头自测连跑两轮全绿，本地预览过目与确认门 2 已获用户确认，达到通过标准，套件就绪。
