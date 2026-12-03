# E2E 测试报告（定投计划页止盈点设置持久化 /data/dca-plan，2026-12-03）

- 运行环境：`.venv/bin/python -m pytest tests/e2e/test_dca_plan_page.py -v`，
  Playwright chromium headless；`servers` fixture 本地拉起 uvicorn（坏 DSN 59999）+
  vite preview（先 `npm run build` 再起服务），使用 `page.route` 桩模拟 `/api/funds/dca/plan*`
  与 `/api/funds/dca/plan/config`（不污染生产库）。
- 结果统计：总 12 条（10 存量 + 2 新增）| 通过 12 | 失败 0 | 跳过 0 | 耗时 ~20.0s
- 失败分析（逐条）：无。首轮自测 E2E-516 曾出现 1 次失败，归因与处置：
  | 用例 | 失败现象 | 归因 | 处置 |
  |---|---|---|---|
  | E2E-516 | `waiting for get_by_role("button", name="健康看板")` 超时 | 测试脚本缺陷（侧栏实际按钮文案为「金融危机史」等，无「健康看板」） | 改为切去「金融危机史」再切回「定投计划」，并额外追加整页刷新重载断言，复测通过 |
- 覆盖评估：计划新增 2 条全部执行——E2E-516（P0 页头止盈点 20%→25% 切换落库、文案与参考卡联动、切页重进与整页刷新仍自动记忆 25%）、
  E2E-517（P1 深链接 `?tp=0.3` 优先于库内保存值 25% 且不覆写库值）；既有 E2E-505~515 全部通过无回归。
  后端偏好表建表/UPSERT、400 参数校验、死 DSN 降级、参考卡 `lock_timeout`/`statement_timeout` 锁表优雅降级、
  以及 `scheduler.py` 全部 3 处 DDL 后立即 `conn.commit()` 回归锚由 `backend/tests/test_dca_plan.py` 7 个新增单测（共 51 个）覆盖。
- 稳定性评估：连跑两轮均 12/12 passed（27.6s / 20.0s），无 flaky。
- 结论：无头自测连跑两轮全绿，本地预览过目与确认门 2 已获用户确认，达到通过标准，套件就绪。
