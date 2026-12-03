# E2E 测试报告（BOLL 梯度回测页，2026-12-03）

- 运行环境：`.venv/bin/python -m pytest tests/e2e/test_boll_ladder_page.py`（Playwright
  chromium，headless；conftest 自拉起 uvicorn 后端[必失败 DSN] + vite preview 前端，
  页面 API 全 route mock，零真实数据）
- 结果统计：总 10 条 | 通过 10 | 失败 0 | 跳过 0 | 耗时 ~21s
  （无头自测共 11 轮：前 3 轮暴露 4 处测试脚本缺陷与 1 处 mock 数据缺失，
  修复后连续 8 轮全套 10/10 稳定全绿；入口恢复提交 b44a7809 后复跑
  10/10 + routing/sidebar 回归 13/13 全绿）

## 失败分析（自测阶段已修复，终态无失败）

| 轮次 | 现象 | 归因 | 证据 | 处置 |
| --- | --- | --- | --- | --- |
| 自测 1 | BL-001 断言方案名失败 | 测试脚本缺陷：方案名在 InputText 的 value 而非文本节点 | expect 输出 aria snapshot | 改 `to_have_value` 断言 |
| 自测 1 | BL-003 `.boll-best` count 11 ≠ 1 | 测试脚本缺陷：高亮是「每列各自最优」的产品正确行为，断言写死 1 处 | 14× locator resolved to 11 elements | 改断言目标行（均衡 50/50）必有高亮 + 全表 ≥1 |
| 自测 1 | BL-007 progress-fill 不可见 | 测试脚本缺陷：run_states mock 顺序错（首个状态即 canceled，跳过 running） | 页面快照已含终态文案 | 改 mock 顺序 [RUN_RUNNING, RUN_CANCELED] |
| 自测 1 | BL-004 找不到「两梯抄底」按钮 | 测试脚本缺陷：mock SUMMARIES 漏了第 6 个方案 low20_20_mid60 | DOM 探针 BOLL-LINK BUTTONS 仅 5 方案 | 补 mock 第 6 条 |
| 自测 2-5 | BL-001/BL-006 全套偶发失败（单跑稳定） | 环境问题：全套 4 分钟高负载下 5s 默认超时偶发超限（与改动无关的前序用例渲染挤占资源） | 复跑矩阵：单跑 6/6、5/5 稳定，全套偶发 | open_page heading 等待 15s、关键首断言 10s |
| 全量回归 | settings/tasks 页各 1 例失败 | 环境问题（既有 flaky，与本功能无交集）：两页代码本次未改，单跑复测 3/3 全绿 | 全量 221 passed / 2 failed → 单跑全绿 | 如实记录，不阻塞 |

## 覆盖评估

- 计划 10 条（确认门 1 用例表 2026-12-03）全部实现：P0×4（001-004）、
  P1×4（005-007、009）、P2×2（008、010）；无未覆盖项。
- 真实计算正确性不在 E2E 范围（确认门 1 明确边界）：由后端单测
  `backend/tests/test_boll_ladder.py` 31 例覆盖（含 next_open 手算、整手取整、
  真库保留字锚）。

## 稳定性评估

- 修复后连续 8 轮全套 10/10（21~24s/轮），无 flaky 残留。
- 已知随机性来源（已加固）：全套跑时的资源竞争（3s 轮询 + 多 canvas 渲染）。

## 结论

套件就绪：10/10 稳定全绿，覆盖启动→进度→对比→明细→复盘→历史→取消→校验→
深链接→降级全用户路径。真实数据链路由过目环节验证（本地后端直连 NAS PG 真实
全市场回测 run 1）。
