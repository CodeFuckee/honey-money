# E2E 测试报告（定投计划页手动添加定投记录 /data/dca-plan，2026-12-03）

- 运行环境：`.venv/bin/python -m pytest tests/e2e/test_dca_plan_page.py -v`，
  Playwright chromium headless；`servers` fixture 本地拉起 uvicorn（坏 DSN 59999）+
  vite preview（先 `npm run build` 再起服务），使用 `page.route` 桩模拟 `/api/funds/dca/plan*`、
  `/api/funds/dca/plan/manual-buy`、`/api/funds/dca/plan/delete-manual-buy` 等端点（不污染生产库）。
- 结果统计：总 10 条（7 存量 + 3 新增）| 通过 10 | 失败 0 | 跳过 0 | 耗时 ~18.2s
- 失败分析（逐条）：无。首轮自测 E2E-513 曾出现 1 次失败，归因与处置：
  | 用例 | 失败现象 | 归因 | 处置 |
  |---|---|---|---|
  | E2E-513 | `KeyError: 'date'` | 测试脚本缺陷（mock 路由 `path.endswith("manual-buy")` 先于 `delete-manual-buy` 匹配，误截获删除请求） | 改为先判断 `path.endswith("/delete-manual-buy")` 再判断 `"/manual-buy"`，复测通过 |
- 覆盖评估：计划新增 3 条全部执行——E2E-513（P0 手动添加、同月替代自动记录、徽章与删除不进已删列表）、
  E2E-514（P1 晚于最新净值日「待净值」态、金额预填 `pending_buy`、净值/份额显 `—`、行动卡切「已完成 ✓」）、
  E2E-515（P2 空日期与 0 金额前端校验拦截不发请求）；同时 7 条既有定投计划页用例（E2E-505~512）及 5 条路由用例（`test_routing.py`）全部通过无回归。
  后端引擎重放（同月替代、kickoff 消耗、早于 start 纳入、同日多笔、非交易日顺延、止盈触发、T+1 待净值、幂等建表与 400 校验）由 `backend/tests/test_dca_plan.py` 17 个新增单测（共 44 个）覆盖。
- 稳定性评估：连跑两轮均 10/10 passed（含路由联跑 15/15 passed），无 flaky、无随机超时。
- 结论：无头自测连跑两轮全绿，本地预览过目与确认门 2 已获用户确认，达到通过标准，套件就绪。
