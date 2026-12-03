# E2E 测试报告（定投止盈回测页止盈收益率/年化矩阵 /data/fund-dca，2026-12-03）

- 运行环境：`.venv/bin/python -m pytest tests/e2e/test_fund_dca_tp_page.py -v`，
  Playwright chromium headless；`servers` fixture 本地拉起 uvicorn（坏 DSN 59999）+
  vite preview（先 `npm run build` 再起服务），`mock_dca`/`mock_tp` route 桩隔离。
- 结果统计：总 21 条（20 存量 + 1 新增）| 通过 21 | 失败 0 | 跳过 0 | 耗时 ~26s
- 失败分析（逐条）：无。开发中 E2E-498/499 两处既有断言按 `.tp-matrix tbody tr` 全局
  选择器统计行数/取格（现在两张矩阵共 16 行）触发计数翻倍失败，归因为**测试脚本选择器
  未随 DOM 结构演进收窄**，改为 `table.tp-matrix.first` 限定第一张（总收益额）表后复测通过。
- 覆盖评估：计划新增 1 条（E2E-522）全部执行——「止盈收益率与年化对比」矩阵渲染
  （每格中位/平均止盈收益率 + 止盈收益年化中位三行、`_mx_cell` 钉值 10.0%/平均 8.0%/年化 18.0%）
  及同款交互（点 30% 列头 → 排行请求带 tp=0.3）；既有 20 条全部通过无回归。
  后端零改动（复用 `/api/funds/dca/tp/matrix` 既有 `median_profit_rate/mean_profit_rate/
  median_xirr/mean_xirr` 字段）。
- 稳定性评估：连跑稳定无 flaky；全量回归后端 1097 passed + 计划页/路由/定投页联合 E2E 42 条全绿。
- 结论：无头自测连跑全绿，本地预览过目与确认门 2 已获用户确认，达到通过标准，套件就绪。
