# Changelog

遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，语义化版本。
（注：本仓库 2026-09-28 重建，v0.1.0 之前的本地历史未迁移。）

## [Unreleased]

### Added
- **BOLL 梯度回测页（2026-12-03 四十二轮，`/data/boll-ladder`）**：全市场 A 股
  「下轨梯买 + 上穿中轨加仓 + 上轨清仓」策略回测与多方案横向对比——
  - **策略规则**（单股独立资金、T 日收盘信号 → T+1 开盘成交、整手取整、
    单边费率：买佣+卖佣/印花税）：空仓破 BOLL 下轨买「下轨1」（`w_low1`）；
    已持仓再跌满节流阈值（`drop_step_pct`，默认 5%）买「下轨2」（每轮至多
    一次）；持仓后收盘上穿中轨加「中轨」仓（`w_mid`，每轮一次，当日不触
    上轨）；收盘触及上轨一次性清仓；可选止损（相对加权持仓均价，默认关）；
    纯中轨方案（下轨权重全 0）空仓上穿中轨直接开仓；
  - **默认 6 组配比矩阵 + 自定义增删**（≤12 组，权重和=1 校验）：纯下轨
    100%、纯中轨 100%、70/30、50/50、30/70、两梯 20+20/60；
  - **整体期望与风险指标聚合**（全市场轮次池 + 个股账户分布）：单笔期望
    EV、胜率、盈亏比、平均持有天数、止损占比；均值/中位总收益、正收益
    占比、跑赢买入持有占比；均值/下行波动率、均值/中位/P90 最大回撤、
    中位回撤天数、夏普、卡玛、仓位利用率；退市股对照组（防幸存者偏差）；
    每列最优自动高亮；期望柱状图 + 收益×回撤×波动散点双图；
  - **页面**（侧栏「定投止盈回测」下方，独立组件 `BollLadderView.vue`）：
    参数配置（区间/BOLL 窗口/α/节流/止损/撮合模式/复权/股票池过滤）、
    启动-进度-取消（3s 轮询）、历史 run 回看（`?run=` 深链接）、个股明细
    （服务端分页/排序/搜索/退市过滤/CSV 导出）、单股复盘弹窗（K 线收盘 +
    BOLL 三轨 + 买卖点标记 + 净值/回撤曲线 + 逐轮收益 chips，按需现算
    不落库）；
  - **工程**：新增 `backend/app/boll_ladder.py`（纯 NumPy 单遍多方案引擎，
    BOLL 只算一次逐方案复用）+ `boll_ladder_api.py`（8 端点，排序白名单/
    降级 200 约定）+ 三张 PG 表（`boll_ladder_run/_summary/_row`，进
    startup 清单）+ NAS 部署守门接入（运行中延后重建 backend）+ 与
    backtest_full 复用 universe 过滤与复权链路；
  - **踩坑**：`window` 是 PostgreSQL 保留字（WINDOW 子句），裸列名建表在
    生产库必炸而 FakeConn 形状锚抓不到（真库冒烟当场抓到）——SQL 层改
    `boll_window`、API 契约字段名保持 `window`（SELECT 别名映射），并加
    防回归形状锚；
  - 测试：后端 31 例（指标手算/状态机/整手/期望恒等式/API 契约/启动清单/
    守门/保留字锚）+ E2E 10 例（`tests/e2e/test_boll_ladder_page.py`，
    确认门流程产出，报告见 `tests/e2e/reports/boll_ladder_page_2026-12-03.md`）；
    后端全量 1128 passed、E2E 全量 223 例。

### Fixed
- **回测落库合并事务持 DDL 排他锁致定投计划页及排行读查询卡死（2026-12-03
  四十轮生产实证修复）**：
  - **根因**：`scheduler.py` 三处大表合并事务（分阶段单方法第 308 行 / 增量
    第 421–422 行 / 单策略全量第 579 行）开头调 `ensure_tp_tables` /
    `ensure_tp_schema` + `ensure_fp_schema`（内含 `ALTER TABLE ... ADD COLUMN
    IF NOT EXISTS`）后未立即提交，PostgreSQL 即使列已存在仍持有
    `fund_dca_tp_result`/`fund_dca_tp_rounds` 的 `AccessExclusiveLock` 贯穿
    7~10 分钟大批量 `DELETE + INSERT`；同时 `dca_plan.py` 查可选「历史模拟参考」
    未设 `lock_timeout`/`statement_timeout`，导致 `/api/funds/dca/plan` 全页挂起
    超时（生产实证 6 个请求卡 539s）；
  - **修复**：① `scheduler.py` 全部 3 处 DDL 后立即 `conn.commit()` 释放排他锁，
    后续数据合并仅持 `RowExclusiveLock`（MVCC 不阻塞前端 `SELECT`）；②
    `dca_plan.py` 参考卡查询加 `SET LOCAL lock_timeout = '1500ms'` 与
    `SET LOCAL statement_timeout = '3000ms'`，锁表时 1.5s 内优雅降级为不显参考卡，
    不拖死主页面。+2 后端回归测试（参考卡锁超时降级 + scheduler 3 处 DDL
    commit 回归锚）。
- **分布式派发鲁棒性两处（2026-12-02 四轮金丝雀灰度实测暴露）**：生产灰度
  canary（任务 10 pl_ladder_stop）跑出两个真实缺陷并当场修复——
  ① **消费者侧块失败改为 attempts 重派而非一票否决**：mdc worker 经
  ZeroTier 拉块遇单次 `ConnectionTimeout`，监督器原实现「任一 failed 即
  cancel 全场 + RuntimeError」把整场 58 块全废弃（canceled 53 块实证）；
  改为 `mark_chunk_failed` 按 attempts 分流——未超 `BACKTEST_CHUNK_MAX_
  ATTEMPTS` 上限回队列重派（error 标注 requeued after failure），超限才
  终败中止（与过期重派的 attempts 语义对齐）；
  ② **监督轮询瞬态容错窗口**：网络抖动期间 supervisor 自身的 PG 轮询
  异常会直接崩掉整场并留下僵尸运行行（run 202 死亡模式），新增
  `BACKTEST_POLL_TOLERANCE`（缺省 150 次 × 3s ≈ 7.5 分钟）连续失败容忍
  窗口，窗口内 log 降级重试、心跳同时段失败由过期重派接手，恢复后自动
  续跑；超窗才放弃。
  新增 5 例测试（失败重派/终败分流/易主不误记/轮询瞬断容忍/超窗放弃），
  全量 1049 passed（6ac6d458）。

### Added
- **计划页新增「净值走势」按钮与大弹窗三线图（2026-12-03 四十三轮）**：用户
  需求点击按钮查看选取基金的净值历史走势。前端 `App.vue` 页头「设置计划」
  旁新增「净值走势」按钮，弹出大尺寸弹窗（100vw-10vh × 90vh）：ECharts 三线
  图（蓝色单位净值 / 粉色累计净值 / 绿色虚线回测复权净值——分红再投资口径，
  前端按引擎 `build_growth` 同款算法实时链乘：优先 `pct_chg`，缺失/离谱时
  `(unit+分红)/前日 unit` 兜底）；副标题展示净值日数与起止日期并解释口径；
  支持缩放滑块、axis 联动 tooltip、窗口 resize，关闭即释放实例；随「设置
  计划」切换基金自动跟随。纯前端特性，复用既有 `/api/funds/{code}/navs`
  端点（后端零改动）。+1 E2E（E2E-521：三线 series 与复权链乘断言、切换
  基金后弹窗跟随刷新），全量 21/21 计划页 E2E 通过。
- **计划页新增「净值与回测/回撤锚点」4 格卡（2026-12-03 四十二轮）**：用户
  需求在定投计划页展示最新净值、回测净值及各自对应时间：
  - **后端 `dca_plan.py`**：`build_plan()` 内存中基于已加载全史净值派生
    `nav_info`（零额外 SQL；`_finite_nav` 清洗 NaN/Inf/0 防御），含最新
    单位/累计净值及披露日、回测复权净值及复权因子（`adj_nav ÷ unit_nav`）、
    全史最高复权净值（回撤锚点）与峰值出现日期及当前回撤、以及回测全史
    首日基准日期与净值；
  - **前端 `App.vue`**：行动卡下方新增 4 格 `[data-nav-info]` 卡片，清晰
    对照 APP 单位净值、回测复权净值与复权因子、历史峰值及出现日期、回测
    起点基准。
  +3 后端单测（含分红复权因子与峰值日期、单调上涨 0 回撤、NaN/0 单位净值
  防御）+1 E2E（E2E-520 4 格内容与日期断言），全量 1097 后端测试 + 15/15
  计划页 E2E 通过。
- **计划页支持设置定投基金并按基金持久化完整计划参数（2026-12-03 四十一轮）**：
  用户需求定投计划页增加设置需要定投的基金（单基金切换并落库记住，支持按代码/名称
  搜索点选，按基金一并保存基础金额/扣款日/起始日/方式/止盈点）：
  - **后端 `dca_plan.py`**：既有 `fund_dca_plan_prefs` 表幂等补列 `method /
    base / buy_day / start_date`（放宽 `tp` 可空，兼容四十轮存量表）；当前默认
    激活基金代码存既有 `app_settings['dca_plan_active_code']`（缺省 `000311`）；
    `GET /api/funds/dca/plan` 全参数均可省略，按「URL 显式传参 > 激活基金及
    该基金落库偏好 > 默认值」解析（并同时兼容 `day` 与 `buy_day` 两个参数名，
    响应新增 `active_code` / `saved_prefs`）；`POST /api/funds/dca/plan/config`
    平滑扩展为支持 `{code, tp?, method?, base?, buy_day?, start?, set_active?}`
    `COALESCE` 局部更新（`set_active=True` 时校验基金存在于 `fund_basic`），
    各字段严格 400 校验；
  - **前端 `App.vue`**：标题区清晰展示当前基金代码与名称；页头工具栏新增
    「设置计划」按钮与弹窗（复用 `/api/funds?q=...&show_qdii=1&limit=10` 实时搜索
    点选含 QDII 基金，一并配置方式/止盈点/基础金额/扣款日/起始日）；页头快捷
    止盈点与基础金额改动同步自动落库；无参数打开/刷新自动恢复激活基金与全部
    落库参数，URL 深链接仍优先覆写不改库值。
  +6 后端单测（完整配置与设激活基金、局部更新不冲既有字段、未知基金 400 拒绝、
  全字段校验、无参读库与 URL 覆写优先级、`day` 别名与空 `code` 兼容）+2 E2E
  （E2E-518 搜索切基金保存并刷新记忆、E2E-519 搜索空态与非法金额拦截），全量
  1094 后端测试 + 14/14 计划页 E2E 通过。
- **计划页支持页头设置止盈点并落库持久化（2026-12-03 四十轮）**：用户需求
  定投计划页增加止盈点设置，并记住上次设定：
  - **后端 `dca_plan.py`**：新表 `fund_dca_plan_prefs (code PK, tp, updated_at)`
    幂等建表，按基金 `code` 持久化八档白名单止盈点（`5%~40%`）；新增
    `POST /api/funds/dca/plan/config`（6 位 code + `TP_THRESHOLDS` 400 校验，
    UPSERT 入库，死 DSN 降级 200 down）；`GET /api/funds/dca/plan` 的 `tp`
    默认改为 `""`——未传时自动读取落库止盈点（无记录回落 20%），URL 显式传
    `?tp=` 时优先 URL 且不覆写库值，响应新增 `saved_tp`；
  - **前端 `App.vue`**：页头工具栏新增「止盈点」八档选择器（`5%~40%`），
    切换即调 `/config` 落库并联动重算当前轮状态、止盈记录、历史模拟参考卡与
    「运行回测」按钮；后续直接点侧栏打开或整页刷新自动恢复已保存止盈点。
  +5 后端单测（UPSERT/建表、400 校验、死 DSN 降级、路由注册、缺省读库与 URL
  覆写优先级）+2 E2E（E2E-516 切换落库+切页/刷新记忆、E2E-517 深链接 `?tp=`
  优先不覆写），全量 1088 后端测试 + 12/12 计划页 E2E 通过。
- **计划页手动添加定投记录（2026-12-03 三十九轮）**：用户需求 `/data/dca-plan`
  增加手动添加定投记录功能。落地：
  - **引擎 `dca_backtest.py`**：`simulate`/`simulate_multi` 新增可选参数
    `manual_buys`（`[{"id", "date", "amount"}]`）——一律纳入计划重放（不限
    `not_before`、不受 `skip_buy_dates` 跳过），非交易日经 `searchsorted`
    顺延至下一净值日确认并保留原录入日 `input_date`，同月/同日允许多笔，
    按当日复权净值与计划费率折算份额并参与止盈检查；所在月份替代当月自动
    推演扣款（同步消耗当月与起始月 kickoff 资格）；晚于最新净值日（T+1
    滞后/未来日）仅消耗月份、份额待净值入库后生效；None/空列表行为逐字节
    不变；
  - **后端 `dca_plan.py`**：新表 `fund_dca_plan_manual_buys
    (id BIGSERIAL PK, code, buy_date, amount, created_at)` + `(code, buy_date,
    id)` 索引，幂等 `CREATE TABLE IF NOT EXISTS`（归属基金 code、跨方式/止盈线
    共享）；新增 `POST /api/funds/dca/plan/manual-buy`（6 位 code / ISO date
    / `0 < amount ≤ 10,000,000` 400 校验）与
    `POST /api/funds/dca/plan/delete-manual-buy`（按 id 幂等删除，不进已删
    自动期次表）；`build_plan` 合并已确认与「待净值」手动行（带 `manual`/
    `id`/`pending`/`input_date`），待净值行不计当前轮市值但取消本月待扣预告
    并推进 `next_buy_date`；
  - **前端 `App.vue`**：买入记录卡片标题栏右侧新增「+ 添加记录」按钮与弹窗
    （仅日期+金额，默认东八区今日 + 本期预估金额或基础金额，带前端校验）；
    表格 `dataKey` 升级 `rowKey` 支持同日多笔，手动行显示蓝色「手动」徽章、
    未出净值行显示黄色「待净值」徽章（净值/份额显 `—`），行内「删除」直接
    移除手动记录。
  +17 后端测试（同月替代/kickoff 消耗/早于 start 纳入/同月同日多笔/非交易日
  顺延/覆盖删除日/止盈触发/缺省不变量/待净值态/建表/400 校验/死 DSN 降级）
  +3 E2E（E2E-513 手动添加替换同月并删除 / E2E-514 待净值态与预告收敛 /
  E2E-515 非法表单校验拦截），全量 1080 后端测试 + 10/10 计划页 E2E 通过。
- **计划页「历史模拟参考」卡补历史口径「止盈轮均月投入」（2026-12-02
  三十八轮）**：用户澄清要的是历史回测数据上的「止盈轮均月投入」（而非
  计划已完成轮次的——那个在首次止盈前合理显 —）。`dca_plan.py` 的
  `_REFERENCE_SQL` 相关子查询实时聚合轮次表（fund_dca_tp_rounds，该基金
  同方法同止盈线 disc 轮次）：每轮 月均投入 = invested × 30.44 ÷
  round_days，轮间平均（NULLIF 防 0 天轮除零）→ reference 新键
  avg_round_monthly（disc 元/月）；前端参考卡 5→6 格显示「X 元（Y.XX×）」
  （倍数 ÷ 回测基础 1,000 元/月）。实测 000311（回撤加码·20%·disc）：
  3 轮轮均月投入 1,391 元 = 1.39× 基础。+1 后端形状测试 +E2E 参考卡断言
  （状态卡/参考卡同名标签按卡片范围消歧）。
- **计划页买入期次手动删除/恢复（2026-12-02 三十七轮）**：用户需求「我
  今天还没买入，这个买入记录不正确，增加一个手动删除买入记录的功能」。
  计划页原为纯推演（按规则重放，默认用户完全照计划执行），实际漏扣/顺延
  时记录会失真。落地：
  - **引擎 `dca_backtest.py`**：simulate/simulate_multi 新增 `skip_buy_dates`
    （手动删除的买入日期集合）——该日不买入但**消耗当月**（下期 = 下月
    buy_day，不会顺延到本月更晚的净值日，删了 12-02 不会在 12-11 冒出来）；
    skip 起始期（kickoff）时 kickoff 资格一并消耗；None=行为逐字节不变；
  - **后端 `dca_plan.py`**：新表 `fund_dca_plan_deleted_buys (code, buy_date)`
    「这一期没买」的事实标记（与方式/止盈线无关）+ 幂等 ensure；
    `POST /api/funds/dca/plan/delete-buy|restore-buy`（code/date 校验，
    400 同族）；fetch 时加载删除集 → build_plan 经 skip_buy_dates 重放
    （状态/轮次/预告/下一扣款日全部随删除重算）+ 响应回显 deleted_buys；
  - **前端**：买入记录表行内「删除」按钮、表尾「已手动删除的期次」
  恢复入口（删除可逆）。
  +7 后端测试（skip 消耗当月不顺延/kickoff 消耗/缺省不变量/build_plan
  删起始月预告指向下期/删轮中期 invested 减少/删除-恢复端点/幂等 DDL）
  +1 E2E（E2E-512 删除→表减一期进删除提示→恢复回表）。
- **计划页「运行回测」按钮——单基金 × 指定策略 × 指定止盈线立即回测落库
  （2026-12-02 三十六轮）**：用户需求「增加一个按钮，可以运行指定基金指定
  策略，指定止盈线的回测」。落地：
  - **存储 `dca_store.py`**：新增 `merge_tp_fund_tp`——DELETE 精确到
    (code, method, tp)（按 code 整删会误伤同基金其他策略/止盈线的行），
    结果+轮次同域替换，间隔汇总列按 code 先清后重算（其他域轮次仍在表内
    由 _APPLY 重还原）；不触 fund_dca_tp_meta（全表级戳归日更所有）。
    修复：新常量曾误名 _APPLY_GAP_TP_CODED 遮蔽数组版原常量（会让
    merge_tp_rounds 的轮次间隔重算 SQL 变形），已改名 _APPLY_GAP_TP_CODE_SCOPED；
  - **后端 `dca_plan.py`**：`POST /api/funds/dca/backtest-fund`
    {code, method, tp}——复用 run_backtest_tp 全字段行构造（单基金全史窗口、
    三费率口径、w10+full 双窗口），alive 按全局 45 天窗口口径回填，
    秒级同步返回摘要（轮次/已落袋/总收益率/年化）；日更运行中拒绝
    （409 语义同单策略按钮，防与夜更写事务互撞）；code/method/tp 白名单
    400 校验；降级契约同族；
  - **前端**：计划页工具栏「运行回测」按钮（运行中禁用）——成功提示
    「回测完成（Xs）· N 轮止盈 · 已落袋 X 元 · 总收益率/年化——排行/对比/
    参考已刷新」并自动重查计划（reference/状态随新数据刷新），失败显
    失败原因。按钮即计划当前参数（code/method/tp），换参数即换回测目标。
  +5 后端测试（合并函数 DELETE 域锚/INSERT 落位/路由死 DSN 降级/400 校验
  三例/注册不遗漏）+1 E2E（E2E-511：点击运行回测 → POST 带
  code/method/tp → 成功提示含轮次/已落袋/收益率）。
- **个人定投计划指导页「/data/dca-plan」（2026-12-02 三十五轮）**：用户需求
  「开始使用回撤加码策略定投景顺长城沪深300指数增强A（000311），今天是第
  一期，单独做一个页面指导定投，每月 10 号扣款」。落地三层：
  - **引擎 `dca_backtest.py`**：simulate/simulate_multi 加四个可选参数
    （全部缺省 = 夜更回测行为逐字节不变，缺省不变量测试锚定）——
    `buy_day` 每月扣款日（每月首个日号 ≥N 的净值日，10 号遇非交易日顺延；
    当月无则跳过）、`not_before` 计划起始日（窗口仍全史——回撤档的历史
    峰值含计划前，首期倍数按「距全史高点回撤」计算）+ **kickoff 语义**
    （首期 = 起始日后首个净值日、不受 buy_day 约束——「今天第 1 期 +
    之后每月 10 号」；无 not_before 时 kickoff 恒关闭）、`amount` 每期
    现金基数、`record_buys` 每期买入明细开关；
  - **后端 `dca_plan.py`**：`GET /api/funds/dca/plan`（code/method/tp/
    base/day/start 全参数化，费率口径 disc=A 类一折）——响应当前轮进行中
    状态（轮次/已投/市值/浮盈/距止盈线）、本月扣款预告 pending_buy（最新
    净值日早于扣款日时按引擎同口径回撤预估倍数，以扣款日实际为准）、
    next_buy_date（首期=起始日、其后每月 buy_day 号）、每期买入明细、
    止盈轮次表、reference 参考行（该基金同方法同止盈线的全史回测快照，
    独立连接查）；降级契约同族（200 down）。修复：build_plan 纯计算层
    漏盖 status 章 → fetch 层 up 判断提前返回丢参考行（实测后补
    `"status": "up"` + 防回潮测试）；
  - **前端**：侧栏新增「定投计划」（/data/dca-plan）——行动卡（下期扣款
    日/预估金额与倍数/当前回撤）、当前轮状态卡（轮次/已投/市值/浮盈/
    距止盈线/本轮开始/上次止盈/已落袋）、每期买入记录表（含所属轮次）、
    止盈记录表、历史模拟参考卡（注脚标明窗口不同仅供参考）；默认即本人
    计划（000311 · 回撤加码 · 20% · 1000 元 · 每月 10 号 · 2026-12-02
    起投），参数可用 URL 调整并进 URL 同步 watch。
  **追修（同日）**：计划页页头新增「每期基础金额」输入框（100~100 万，
  防抖 400ms 重查、URL 同步）——基础金额不再固定 1000/仅 URL 可调；
  +1 E2E（E2E-508：填 2000 → 请求带 base=2000 且 URL 同步）。
  **追修 2（同日）**：计划页状态卡新增「止盈轮均月投入」倍数卡（常显，
  3→4 列）——已完成止盈轮次中每轮「轮内总投入 ÷ 轮内扣款期数」的月均
  投入 ÷ 基础金额的平均值（反映回撤加码在整轮持有期的平均投入强度，
  1.0×=整轮按基础金额；无止盈轮次显 — 与「尚无止盈轮次」提示）；纯前端
  从 buys/tps 派生（dcaPlanRoundStats computed），修复 :style 表达式
  混入静态片段的模板编译错误；+2 E2E（E2E-509 有轮次渲染 1.50×/
  E2E-510 无轮次显 —）。

  +14 后端测试（buy_day/not_before/kickoff/amount/record_buys/缺省不变量/
  build_plan 状态派生/预告/端点降级/漏盖 status 防回潮）+2 E2E
  （E2E-505 页面渲染、E2E-506 深链接参数）；后端全量 1044 passed、
  E2E 全量 199 passed。
- **基金定投夜更回测机遇式分布式计算（PG 即队列，2026-12-02 三十五轮）**：
  夜更/单策略全量回测在 NAS 4C 弱机上每夜数小时 → 分片任务经 PG 队列
  派发给局域网/ZeroTier 在线设备（笔记本/Windows 台式机/mdc/Win11），
  合计 ~25-30 消费进程，预期 ~30-50 分钟；机遇式参与——谁在线谁分担，
  远程全下线时 NAS 本地兜底独立跑完（行为=纯本地路径）。正确性三闸门：
  ① **engine 等值门控**——认领 SQL 只匹配与协调者一致的引擎版本串
  （`engine_version(min_span_days)`），代码陈旧的 worker 领不到任何块；
  ② **暂存隔离**——结果行写 UNLOGGED 暂存表（run_key 命名空间），协调者
  每方法单事务服务端 `DELETE 域内 + INSERT SELECT` 合并，中断夜=无合并无
  盖戳（与本地路径中断语义逐位一致），顺带根治 11-18 台账的 1.2GB 子进程
  pickle 回传峰值；③ **过期重派**——失联块（合盖/被杀，15 分钟无心跳）回
  队列重派（≤3 次），超限终败中止本方法次晚重算。
  - **新增 `backend/app/dca_distributed.py`**：队列+四暂存表 DDL（结果暂存
    列清单由 `_TP_COLS` 动态构建防扩列漂移）、原子认领（`FOR UPDATE SKIP
    LOCKED` + 认领即提交）、心跳/过期重派/终败取消、暂存合并（与
    `dca_store.merge_*` 逐语义对齐的暂存数据源版）；
  - **`dca_backtest.py`**：`_backtest_chunk_worker` 拆纯计算核心（既有测试
    继续覆盖）+ 派发缝分布式分支 `_run_chunk_tasks_distributed`（缺省关闭
    `BACKTEST_DISTRIBUTED≠1` 时既有行为逐字节保持）；两条路径（分阶段逐
    方法全量 + 脏检测日更）与三处合并点（分阶段循环/脏路径/单策略 job）
    全部接入；
  - **`backend/app/distributed_worker.py`**：远程设备 worker 入口
    （`python -m app.distributed_worker`，认领→计算→写暂存→标完成循环，
    SIGTERM 块边界优雅退出，`--once/--grace` 冒烟）；**轻依赖
    `requirements-worker.txt`**（pandas<3/numpy/scipy/psycopg，基金引擎
    不碰 vectorbt 栈，Windows 装 venv 无障碍）；
  - **`scripts/distributed/`**：Linux/Windows 引导脚本 + systemd 模板实例
    + 每晚 21:30 更新定时器（夜更前拉齐代码，陈旧当晚自动缺席）+ 接入
    README（各设备实例数建议：笔记本 10 / mdc 6 上限 / Windows 台式 3~4 /
    Win11 2~3，生产机留余量）；
  - **本地小优化**：`fund_dca_tp_rounds` 补 method 前导索引（每方法 DELETE
    与 gap GROUP BY 原先全表扫 9.4M 行 ×8 方法/夜）、`_load_scale` 按块
    过滤（原每块全表 27,599 行 ×~460 块重复 IO）；
  - 验证：新增 32 例离线测试（队列 SQL 形状锚/引擎门控/过期重派/暂存合并
    防漂移锚/引擎分支），全量 1030 passed；临时 PG 集成冒烟——30 只 ×450
    日合成净值（含逼出止盈轮次的注入段），legacy 与分布式两路径经各自
    merge 序列落库后 **逐值一致（result=240 / rounds=1179 / alive=240）**，
    远程 `distributed_worker` 子进程走真实入口与引擎门控。灰度路径：合并
    部署（分布式关闭=零行为变化）→ 笔记本 worker 白天手动单策略全量比对
    → 翻开 NAS `BACKTEST_DISTRIBUTED=1` 接入夜更 → 逐台接入其余设备。

### Fixed
- **「止盈后收益率 / 止盈后年化」改「开始定投→上次止盈日」已落袋口径并修复年化
  重复计入 bug（2026-12-01 三十二轮）**：用户核查 110030 弹窗时指出「止盈后
  收益率」应是**自开始定投到上次止盈日**的收益率与年化（原 11-19 口径算的是
  上次止盈日之后仍在进行的当前轮，且 `_finalize_tp_state` 第 309 行对已含期末
  回款的 `st["flows"]` 重复追加了一次 `end_value`，把 `cur_xirr` 期末市值双倍
  计入，致使 110030 当前轮 6.3 年仅赚 +3.0% 却算出 +24.0% 虚假年化）。
  修复与统一口径：
  - **引擎 `dca_backtest.py`**：状态机逐费率独立累计 `realized_invested`
    （Σ已止盈轮次投入现金）；`_finalize_tp_state` 计算 `cur_invested =
    realized_invested`、`cur_profit_rate = realized / realized_invested`、
    `cur_xirr = xirr([f for f in flows if d <= last_tp])`（严格不含止盈后当前轮
    现金流与重复 `end_value`，起止跨度 `(last_tp - dates[0]).days < min_span_days`
    时置 None；末日恰止盈自然满足 `cur_* ≡ full_*` 精确等价；从未止盈全 None）；
    `run_backtest_tp` 输出 `full_cur_invested_disc/_nom` 三口径独立（外扣费率
    不同会导致止盈日与轮次漂移）；`ENGINE_VERSION_BASE` bump → `2026-12-01.1`
    触发夜更 staged 全量自动回填。以 110030（回撤加码·35%·含费名义，截至 2026-11-27）
    实证：3 轮已止盈，已落袋投入 139,000 元、已落袋收益 50,819 元、止盈后收益率
    **+36.6%**（50,818.73 / 139,000）、止盈后年化 **+26.1%**，五卡严丝合缝同口径；
  - **存储 & API**：`fund_dca_tp_result` 幂等补 `full_cur_invested_disc/_nom` 两列
    （生产已提前 `ADD COLUMN IF NOT EXISTS` 无痛到位），`_TP_LIST_SQL` 与
    `_TP_SUMMARY_SQL`（15→17 列）透出并 2 位圆整；
  - **前端 `App.vue`**：详情弹窗卡组第二卡「本轮已投入」改名「已落袋投入」并按
    费率口径取值，排行表两列/弹窗五卡/底部口径注脚同步更新为「开始定投→上次止盈日
    已落袋口径（不含当前持仓浮盈浮亏）」。
  - **测试**：`test_dca_current_round.py` 重写引擎锚（精确 `xirr(d <= last_tp)` 防
    重复追加回潮、止盈后暴跌/上涨独立性锚、多轮累计锚、末日恰止盈等价锚、含费三口径
    `realized/cur_invested == cur_profit_rate` 锚）+ `test_settings.py` /
    `test_dip_report.py` / `test_fund_dca_tp.py` / `test_dca_dirty.py` /
    `test_fund_dca_share.py` / E2E-448/449 同步；后端全量 **990 passed**（+1）、
    E2E 全量 **196 passed**。
- **爬虫统计卡大表扫描拖垮全站查询——「数据库不可达：SyntaxError」假故障
  与切换策略分钟级卡顿（2026-12-01 三十一轮）**：用户报告基金表格页显示
  「数据库不可达：SyntaxError: Unexpected token '<', "<html> <h"…」，且
  切换定投方式后要重算很久。根因两段叠加：① `/api/crawl/stats`（爬虫数据
  卡）对 daily_bar（生产 1,800 万行 / 3GB，且建表以来从未 VACUUM/ANALYZE、
  可见性地图为空使索引只扫描退化堆扫）连打三条大扫描（count(*) /
  count(DISTINCT code) / GROUP BY source），单次调用实测 96s；仪表盘每次
  进入页面与 visibilitychange 切回标签都打一遍，把 PG 共享缓冲（2GB）
  整个冲掉，全站查询跟着遭殃——定投排行 30s 起、缓存全冷时超 nginx 300s
  反代超时 → nginx 回 504 HTML 错误页 → 前端裸 `await r.json()` 崩出
  SyntaxError 塞进 detail → 直显「数据库不可达：SyntaxError…」（库是
  好的，真因是网关超时，文案误导）。修复四件套：**① DDL** crawler store
  补 `(source, code)` 覆盖索引（GROUP BY source 走 index-only，部署时
  ensure 幂等自建；曾试把三计数合并 GROUPING SETS 单扫——count(DISTINCT)
  进排序聚合组内 temp 溢出 EXPLAIN 实测 34s 反而更慢，已弃用并留测试
  形状锚防回潮）；**② 后端 TTL 缓存** crawl_stats 成功结果进程内缓存
  10 分钟（高频重进页面不再触库），失败时旧缓存顶上（stale 优于转圈）
  且不缓存失败（仪表盘退避重试恢复后即取新值）；**③ 后端超时兜底** SET
  LOCAL statement_timeout 30s——超时即放弃走缓存/降级，绝不无限占用连接
  与 IO；**④ 前端友好文案** App.vue 新增 apiJson/apiErrMsg——网关 HTML
  错误页折算为「服务返回异常（HTTP 504，可能为网关超时或服务重启）」、
  fetch 网络层失败折算为「网络请求失败（后端不可达）」，覆盖定投排行/
  对比/矩阵/散点/起点条件/断缴实验/弹窗轮次/基金图表与明细/行情对比/
  股票明细等全部「数据库不可达：」渲染位（教学页 504 事件同款先例）。
  生产止血（不经部署即时生效）：ANALYZE daily_bar(10s)/fund_nav(94s) +
  VACUUM ANALYZE daily_bar(451s) + (source, code) 索引并发建（64s）——
  旧代码未动的情况下 /api/crawl/stats 96s→4.9s、定投排行 30s→0.38s、
  散点→1.2s；新代码本地实测统计卡第二次调用 2.9ms（缓存命中）。
  +5 后端测试（SQL 形状锚：timeout 先行+三轻查询+禁 GROUPING SETS 回潮/
  TTL 缓存命中与过期/失败旧缓存顶上不缓存失败/QueryCanceled 降级）
  +1 E2E（E2E-503：排行端点回 504 HTML → 空态显「服务返回异常」含 504、
  断言不含 SyntaxError）；后端全量 989 passed（+5）、E2E 全量 196
  passed（+1）。

### Added
- **基金定投表运作年限区间参数同步进 URL（2026-12-01 三十三轮）**：用户需求
  「基金表格里的运作年限参数，添加到 url 的 param 中，避免刷新导致参数丢失」。
  原搜索栏「运作 ≥ N 年」（`age`）已进 URL，但区间筛选面板「运作年限（年）」
  （`age_min`/`age_max`）未同步且 `dcaScale`/`dcaTp`/`dcaMode` 漏入防抖 watch。
  落地：`buildQuery`/`applyUrl` 支持 `age_min`/`age_max`（0~99 含小数合法性校验，
  非法值静默忽略；`applyDcaRangeFilters`/`resetDcaRangeFilters` 同步立即写 URL
  防秒刷丢失），`watch` 补齐 `dcaScale`/`dcaTp`/`dcaMode`/`dcaRangeFiltersActive`。
  +1 E2E（E2E-504：应用 `age_min=5&age_max=15` 进 URL → 刷新保留 URL、回填
  输入框并带参请求 → 重置清除）；前端构建通过、E2E 全量 197 passed（+1）。
- **基金明细弹窗新增「已落袋收益」卡（2026-12-01 三十轮）**：用户需求
  「基金明细弹窗中，增加显示已落袋收益」。定投详情弹窗「最近一次止盈后」
  卡组 4→5 列新增第五卡——已落袋收益（全史口径：截止最近止盈点已止盈
  轮次的净落袋合计，回款−投入含申赎费，不含当前持仓浮盈浮亏，从未止盈
  记 0 元），随弹窗局部止盈点/费率切换取值（summaryFeeVal 同款取值链，
  与上次止盈日/本轮已投入/止盈后收益率/止盈后年化四卡同组）。落地：
  summary 端点行补 `full_realized/_disc/_nom` 三键（引擎直出列已在库，
  零重算零回填；金额 2 位圆整）+ 前端第五卡。卡组与下方轮次表口径区分
  （title 注明：轮次表净收益合计是近10年窗口已了结轮次，本卡是全史窗口）。
  +1 后端测试（summary 行映射三键 + SQL 形状锚，stub 12→15 元组）+1 E2E
  （E2E-502：初始 nom·20% 显 4,000 元、弹窗费率切 gross → 5,000 元、
  档位切 15% → 4,000 元）+ test_dip_report SeqConn 桩 12→15 元组改锚；
  后端全量 984 passed（+1）、E2E 全量 195 passed（+1）。
- **已落袋收益指标上线——对比表两列 + 策略×止盈点矩阵落袋行（2026-11-28
  二十八轮）**：用户需求「所有策略和止盈点增加一个截止到最近的止盈点的
  收益，不需要统计浮盈和浮亏」。口径定案：已落袋收益 = 截止最近止盈点
  已止盈轮次的净落袋合计（回款−投入，含申赎费），不含当前持仓浮盈浮亏，
  从未止盈记 0 元，随费用口径切换逐口径独立回测。落地：① 引擎
  `_finalize_tp_state` 输出 `realized`（状态机本就逐费率独立累计），结果
  表 `fund_dca_tp_result` 新增 `full_realized/_disc/_nom` 三列
  （ENGINE_VERSION_BASE bump → 夜更 23:00 自动 staged 全量逐方法回填，
  算完即合并即盖戳）；② 止盈点对比表新增「中位已落袋」「平均已落袋」
  两列（快照表幂等扩列两列 + `_TP_AGG_BLOCK` 11→13 列/块，偏移
  0/13/26，快照与现算同精度金额 2 位圆整）；③ 策略×止盈点矩阵每格
  第三行「落袋 X 元」+ 悬停 title 含落袋中位/平均；④ 口径注脚与副标题
  说明。设计要点：**realized 必须引擎直出、不能 SQL 事后派生**——外扣
  费率不同 → 累积份额不同 → 止盈触发日漂移 → 各费率口径轮次数可以不同
  （引擎级等价性测试实证 gross 14 轮 vs nom 13 轮），而
  `full_cur_invested` 只落 gross 一份，任何派生式对 disc/nom 都有系统性
  误差（tp=0.05 实测差 5.9%）；引擎级测试锚定 `full_realized{sfx} ≡
  Σ已止盈轮次 net_profit` 且从未止盈恒 0。回填节奏：部署后数据列先显
  —（旧行 NULL，快照/现算透传），当晚 23:00 起 staged 全量逐方法回填
  （每方法约 1 小时、全部 8 方式约一晚）、每夜 rebuild_tp_compare 自愈。
  附带修复既有降级契约缺口：矩阵端点快照查询失败（缺列/缺表）后同一
  psycopg 连接事务 aborted，不回滚则现算回落全部 InFailedSqlTransaction
  → 整端点 down（预览实证），现先 `conn.rollback()` 再回落。
  +7 后端测试（引擎 realized≡轮次净收益等价与口径漂移实证锚/结果表
  DDL+_TP_COLS 三键/快照表两列幂等/快照与现算行映射/现算 SQL 形状/
  矩阵缺格占位/快照失败回滚回落）+2 E2E（E2E-500 对比表两列与注脚、
  E2E-501 矩阵落袋行与悬停）；后端全量 982 passed（+7）、E2E 全量
  194 passed（+2）。

### Fixed
- **merge_timing 唯一键冲突——夜更回测自 2026-11-26 起整体失败、生产回测
  数据停更 4 天（2026-11-30 二十九轮修复）**：手动触发全量回填已落袋
  收益时暴露（crawl_run #187，与前四晚 #173/#178/#182/#186 同错）——
  `dca_store.merge_timing` 对「本次重算基金的时机行」用纯 INSERT，而
  这些行在表里已存在（上一轮刷新写入；staged 全量更覆盖全部 alive
  基金）→ 撞 `fund_dip_timing_pkey`（code=000001）→ 所在方法合并事务
  （tp 行合并+时机+风险+盖戳同一事务）整体回滚 → staged 全量首方法
  amount 每晚 23:40 准时崩掉、后续 7 个方法从不执行。后果：fund_dca_
  tp_result 停在 11-26、fund_risk_metrics 停在 11-22、fund_dip_timing
  停在 11-20——页面照常渲染旧数据、API 不报错，停更 4 天无人察觉（本
  轮为落袋收益回填触发全量才发现）。修复：merge_timing 改走
  `INSERT … ON CONFLICT (code) DO UPDATE SET`（幂等可重放，原地更新
  重算基金行；computed_at 仍由尾部 UPDATE 统一刷，保留行语义不变；
  import_timing 全表 DELETE+INSERT 路径不变）。为什么测试没拦住：桩
  不执行 SQL，纯 INSERT 在空表夹具下永远通过——补 `test_merge_timing_
  upserts_existing_rows` SQL 形状锚（ON CONFLICT (code) DO UPDATE +
  三列 EXCLUDED 赋值 + computed_at 不进 EXCLUDED）防回潮。后端全量
  983 passed（+1）。
- **deploy-catchup-nas 补部署覆盖面缺 frontend/mcp（2026-11-27 二十五轮
  追修）**：二十三轮立起的每小时 catchup 兜底流水线此前只补
  backend+worker——deploy-nas 构建超时失败时 frontend 停在旧镜像直到下次
  push 触发成功（本轮实证：二十五轮 deploy-nas 被 NAS IO 高载拖到
  DeadlineExceeded ×2，catchup 补了 backend 但 frontend 停二十四轮
  3 小时，旧 JS 读 pr_* 键 × 新后端 amt_* 键 → 统计卡总收益组全 —
  被用户抓包）。修复：空闲分支补部署扩为 backend+worker+frontend+mcp
  （无状态 web 层重建不碰任务容器）；CRAWL_BUSY/FULL_BUSY 忙时分支维持
  保守跳过不动 web 层。另核验链新指纹：frontend bundle 应含
  「总收益额中位/amt_median/invested_median」（index-COX7BqgA.js）。

### Changed
- **单策略进度分母回落全市场 26832——直查 SQL 类型错误，三次反馈「假修」的真凶
  （2026-11-26 二十一轮）**：用户三次反馈「进度分母/在市数不是权益类+运作年限过滤
  后的宇宙」。根因终于实证：`fund_nav.nav_date` 是 **DATE 列**，PG 中
  `max(nav_date) - min(nav_date)` 得**整数天**，十八轮直查 SQL 却拿它与
  `make_interval(days => %s)`（interval）比较——`integer >= interval` 无此操作符
  → **直查 SQL 在真实库 100% 抛 UndefinedFunction** → 被 `except Exception` 吞掉
  → 静默回落全市场分母。fp 表空期间（六连中断未落指纹）单策略每次都走直查分支
  → 每次都是 26832。三轮「假修」的共同教训：十五/十八轮修复均通过 mock 测试
  （假游标**不执行 SQL**，类型错误根本不会暴露），真实库路径从未验证。修复：
  `(max(n.nav_date)::date - min(n.nav_date)::date) >= %s`（整数天语义固定，不依赖
  列类型）；+1 **SQL 形状锚测试**（断言 ::date cast 存在、make_interval 禁止回潮、
  参数为 8 类白名单+运作期限下限）——此类错误单测锚不住执行期，锚文本 + 真库
  冒烟双保险。真库验证：修复版直查 365 天窗口宇宙 **13,472 只**（与十七轮 fp 路径
  13,441 同量级吻合），90 天窗口 15,090。行级排除（worker 权威兜底）一直生效，
  本次修的是分母显示与分片浪费。后端全量 1041 passed（+1）。

### Changed
- **统计卡总收益组改绝对金额显示 + 新增「投入中位」卡（2026-11-27 二十五轮）**：
  用户反馈「这里显示的是绝对金额，而不是百分比，同时增加显示定投周期一共投入的
  资金」。排行区统计卡总收益组五卡→六卡：总收益额中位/收益额 P25/P75/P90
  （率分位改**金额分位**——`ORDER BY full_profit_rate{后缀} * full_invested`
  逐基金排序，每基金投入不同（月数/加码档位）故金额分位不可由率分位换算）+
  总收益为正（金额为正≡率为正，值不变）+ **投入中位**（`full_invested`
  分位，定投周期一共投入的市场级参照：月数×每期金额，加码方式随档位变化，
  费率无关不随费用口径缩放）。金额参照自洽：等额 20% 档生产实测 总收益额
  中位 5,960 元 ≡ 对比表同档中位总收益额（同宇宙同口径）、投入中位 60,000
  元（月数中位 60 × 1,000）。静态模式 dcaStaticView 同语义重算（amts=
  率×行内投入 排序）；stats 键改名 pr_p25/pr_median/pr_p75/pr_p90→
  amt_p25/amt_median/amt_p75/amt_p90 + invested_median（pr_positive_share
  保留）。改锚 2 后端测试（统计卡 SQL 形状金额表达式与投入中位聚合/
  响应键 amt_*+invested_median）+E2E-495 改锚（金额钉值 3,600/900/9,000/
  26,000/36,000 元）+E2E-401 改锚（统计卡 12→13、nom 缩放金额 5,520 元、
  mock _list_body_for 金额键随率缩放而 invested_median 不缩放——费率无关）；
  后端全量 970 passed、E2E 全量 190 passed。
- **旧口径表/端点退役，排行视图单一数据源（2026-11-26 二十二轮）**：等额 +
  20%（默认）视图不再走旧端点 `GET /api/funds/dca`——tp 表与旧表数值同源
  却双表双写双维护，退役后排行/统计卡/弹窗全部恒走 `fund_dca_tp_*` 单一
  数据源（行结构多 tp/method 维度，tp=0.20 档即旧口径）。旧端点路由删除、
  旧表 `fund_dca_result`/`fund_dca_rounds` DROP、旧引擎路径
  `run_backtest`/`run_full_backtest` 与 CSV 离线脚本入口退役；前端两处
  端点分岔删除（loadDca/openDcaRounds 恒走 tp 端点）；旧路径测试
  `test_fund_dca.py`（1045 行）退役、E2E 按单一数据源重锚（E2E-447/449
  等），tp=0.20 ≡ 旧引擎等价锚由 tp 表同源数据守护
  （test_dca_current_round）。

### Added
- **矩阵表最优/最差格子标注（2026-11-27 二十七轮）**：用户需求「在策略×止盈点
  总收益额对比表格上标注年化和中位表现最好和最差的格子，好的用红色，坏的用
  绿色」（红好绿坏沿用涨跌配色），后经用户反馈虚线维度由「年化中位」改为
  **「平均总收益额」**。最终规则：**实线框=中位总收益额维度、虚线框=平均
  总收益额维度，红框=该维度全表最优、绿框=最差**（outline 描边不挤格宽，
  不与当前口径绿色高亮冲突；图例着色入表头 hint）。实现：matrix 端点 cell
  补年化中位/均值透传（快照 r[3]/r[4]、现算 r[2]/r[3] 圆整，端点字段完备性
  保留——标注不再使用）；前端全表 argmax/argmin computed（并列取首个、
  空值跳过），类 tp-mx-best/worst-med/avg；生产实测标注：盈亏阶梯 35%
  红实线（中位 8,383 元最优）、回撤加码 40% 红虚线（平均 17,503 元最优——
  加码放大投入平均落袋最高）、等份额 5% 绿框双最差（781 元——成本摊平最差
  配 5% 费耗）。+2 后端断言（matrix 快照/现算两路年化键透传）+1 E2E
  （E2E-499：图例文字、mock 中位单调增×平均反序错列设计断言 amount 行首格
  双标（中位最差绿实线+平均最优红虚线）与尾格双标；E2E-498 平均钉值随 mock
  反序修正 8,100→9,000 元）；后端全量 975 passed、E2E 全量 191 passed
  （data_page 一用例全量并发瞬态失败，单跑+全文件复验均绿，与本改动无关）。
- **策略×止盈点 总收益额矩阵表（2026-11-27 二十六轮）**：用户需求「增加一个
  表格，对比不同策略，不同止盈点的情况下，总收益的情况（绝对金额）」。
  止盈点对比区块内新增 8 方式 × 8 档矩阵表（行=定投方式、列=5%~40% 八档、
  格两行=中位总收益额主/平均总收益额副，悬停看中位与平均总收益率及样本数）。
  新端点 `GET /api/funds/dca/tp/matrix?fee=`：快照 `fund_dca_tp_compare`
  满 8×8 优先（单条 SQL 拉 equity=TRUE 切片毫秒级组装，零新增聚合——快照
  即 method×fee×tp 维度聚合表）；不满整表回落现算（循环每方式执行 compare
  同款 `GROUP BY tp` 聚合）；行序=DCA_METHODS、格序=TP_THRESHOLDS、
  fee 白名单同 compare、降级契约同族。前端：矩阵只随费用口径变化（不挂
  mode/tp watch——本身即全方式全档）；行头点击切方式（tp 保持）、列头点击
  切止盈点、格点击一次设定两者并统一加载（避免两次联动请求竞态）；当前
  口径行/列/格三重高亮（.tp-mx-active）；静态模式不渲染（随对比区块）。
  数据即开即有：快照 384 行四列全非空（二十四轮已重建）。交叉验证：等额
  行八档金额 ≡ 对比表逐档中位总收益额。+5 后端测试（快照组装 8×8 行序格序
  钉值/快照不满整表回落现算且每方式一遍聚合/现算格值圆整精度/降级契约/
  fee 白名单回落；桩 `_ListDispatchConn` 扩 rows 参数支持 fetchall 型端点）
  +1 E2E（E2E-498 矩阵渲染金额钉值+当前口径高亮+点格联动 method+tp+行头
  只切方式）+E2E-416 等四处散点分箱选择器补 `:not(.tp-matrix)` 排除链
  （新表 class 同族撞 `.dca-matrix` 泛配——全量红灯兜住后统一补排除）；
  后端全量 975 passed（+5）、E2E 全量 191 passed（+1）。
- **回测总收益统计：排行统计卡/排行表/止盈点对比三处上总收益率与总收益额
  （2026-11-27 二十四轮）**：用户需求「所有回测增加统计总收益，止盈点对比表格
  加中位总收益和平均总收益」。口径两全：**总收益率** = 全史窗口期末总市值/
  总投入-1（止盈重来含已落袋轮次，`full_profit_rate` 三费率口径早已逐基金落库，
  零引擎改动、无需重算）；**总收益额** = 总收益率 × 总投入（每月 1000 元口径，
  总投入与费率无关——外扣法折份额不折现金、加码方式投入随档位变化已含在行内
  `full_invested`，故三费率口径同式）。落地三处：①排行区统计卡 7→12 张
  （总收益中位/收益 P25/P75/P90/总收益为正，与年化分位同宇宙=年化非空在市基金，
  随费用口径切换，静态模式同语义重算）；②排行表年化列后新增「总收益率」「总收益额」
  可排序可勾选列（额为派生排序：`sort=full_profit_amt` 白名单放行，ORDER BY
  `full_profit_rate{口径后缀} * full_invested`，行内额=率×投入展示）；③止盈点对比表
  新增 中位/平均总收益率、中位/平均总收益额 四列（快照表 `fund_dca_tp_compare`
  幂等扩列四列、单遍聚合块 7→11 列三费用口径、门沿用年化非空宇宙锚不漂移，
  现算回落同口径；副标题「总收益率天然偏向高阈值不作对比依据」旧设计声明改写为
  「作参考不作主对比依据」——Vol.2 笔记时代的年化主对比口径不变，仅补参考信息）。
  快照旧行新列为 NULL → 前端显 —，夜更 `rebuild_tp_compare` 重建后自愈
  （或手动 `scripts/rebuild_tp_compare.py`）。+6 后端测试（快照行映射 34 元组
  三块偏移锚/DDL 幂等扩列/现算 SQL 形状锚含 FILTER 门不回潮/快照查询与透传四键/
  统计卡 SQL 形状与响应五键/金额排序白名单与表达式锚）+3 E2E（E2E-495 统计卡
  五卡/E2E-496 对比表四列/E2E-497 排行两列额=率×投入）+E2E-401 重锚
  （统计卡 7→12、行内涨跌配色 1→3）；后端全量 970 passed（+6）、E2E 全量
  190 passed（+3）。
- **第八种定投方式「盈亏阶梯即停」（pl_ladder_stop，2026-11-26 二十三轮）**：
  用户需求「回撤加码：浮亏≥10% 投 1.5 倍、≥20% 投 2 倍、浮盈>0% 投 0」——
  加码半边（浮亏 10%/20%，持仓口径）与盈亏阶梯 pl_ladder 完全同表（复用
  `PL_LOSS_LADDER`，pl_ladder_deep 复用减码半边的镜像先例），差异在减码
  半边：新即停表 `PL_PROFIT_LADDER_STOP = ((0.0, 0.0),)`——只要当轮浮盈
  ≥0（浮盈档沿家族 pr ≥ 阈值 匹配口径，恰打平也停投，与「>0%」的差异仅在
  浮点恰打平、生产不可观测）就整期停投（pl_ladder 是浮盈 ≥10% 才减半、
  ≥20% 才停投）——回本即收手，只在亏损期持续投入，盈利期空仓等待、回落
  亏损即复投；0× 停投期止盈检查照常运行（浮盈达止盈线同日清算），新轮
  首买 invested=0 浮盈无定义投 1×，无回撤分量。分派状态机表驱动零改动；
  API 白名单/fund_dca_tp_* 表/对比快照/单策略按钮/夜更分阶段续跑经
  DCA_METHODS 事实源自动跟随；engine_version 纳入 PL_PROFIT_LADDER_STOP
  （改档位自动全量）。前端排行 tab「盈亏阶梯即停」+?帮助面板第八项+设置页
  八选择器（缺省新策略）+文案七→八、全量预估 7~12h→8~14h（脏检测转全量
  分支十九轮漏改的 6~10h 一并修正）、单策略 1/7→1/8（含十九轮残留的
  1/6 两处与「五种」陈旧注释顺手修正）。+23 单测（新增
  test_fund_dca_pl_ladder_stop.py：八档钉值/常量契约/恒净值恰打平停投
  （gross）+含费浅亏 ≡ amount（fee）双口径边界面/四期手算全分支
  1×/1.5×/2×/0× 与 pl_ladder 5500 差异面/纯亏损序列与 pl_ladder 逐字段
  一致（加码半边同表锚）/浮亏浮盈档区间锚/停投不止盈头寸保留复投链/
  止盈重启/外扣费/止盈轮次可变投入 5000 vs dd_ladder_deep 5500/白名单
  路由/版本串敏感）+8 处既有钉值同步（DCA_METHODS 八元组×5、
  PL_LOSS_LADDERS 三键×2、分阶段续跑分母 6×6）+2 E2E（E2E-493 切换、
  E2E-494 深链接）+E2E-452 count 8/E2E-459 帮助面板/E2E-481 选择器
  count 8+缺省即停/E2E-474 小时文案同步/E2E-492 八项字典同步。后端全量
  964 passed（+23；二十二轮退役旧路径测试净 -100）、E2E 全量 187 passed
  （+2）。数据面：新策略排行/对比卡需等
  出数——夜更分阶段续跑按引擎版本变化自动只算新方法，或设置页单策略
  按钮立即出数；出数前显示 —，设置页「各策略最近全量成功」该项显「—」。
- **设置页「各策略最近全量成功」显示（2026-11-26 二十一轮）**：用户需求——每
  策略显示最近全量回测成功日期，哪个策略数据还停在旧宇宙一眼可见。数据源两路
  并集取最新：①夜更分阶段合并的 `fund_dca_method_meta.computed_at` 新鲜度戳
  （二十轮）；②单策略按钮成功运行（crawl_run source='backtest_method' mode=
  策略、已收尾、未中断、非 skipped）。仅 DCA_METHODS 白名单计入，从未成功显
  「—」（悬停提示「从未完成全量回测」），悬停有日期项显示完整时间。新端点
  GET /api/settings/backtest-method-full-dates（down 降级 200 空形状，设置端
  点惯例）；前端设置页单策略运行区下方 7 项横排（有日期绿显、进设置页拉取一
  次）。+3 单测（并集取最新与白名单过滤/meta 缺行全 null/down 降级）+1 E2E
  （E2E-492 三态渲染与悬停）。后端全量 1040 passed（+3）、E2E 全量 185 passed
  （+1）。
- **日更逐方法分阶段 + 日更日历（2026-11-26 二十轮根治项）**：用户疑问「昨晚跑了
  所有策略为何在市数还是 15,000+」实证定位根因链——日更全量路径「全部算完→
  末尾一次性合并」（scheduler 原子性设计），crawl_run 147~165 六次全量全部
  中断于合并之前 → 五老策略数据停在排除规则上线前的 11-23（26,548 只含非权
  益），且指纹表 0 行 → 每晚判全量 → 再被中断的恶性循环。修复三层：①**逐
  方法分阶段**——fp 空/引擎变化判全量时改为逐方法「算完即合并即盖戳」（复用
  九轮单策略机器 `run_full_backtest_tp_method`：method 域全删重插 + 宇宙过滤
  + 进度通道），新增 `fund_dca_method_meta` 方法级新鲜度表（engine+window_end
  戳），中断只丢未完成方法、次晚自动跳过已新鲜方法续跑，全部新鲜后一次性落
  指纹回归分钟级脏检测快路径；无论夜窗多短，最多几个晚上必然收敛（旧行为下
  排后面的方法可能永远没机会被合并）。②**amount 首班次搭车旧口径/时机/风险
  行**（worker 本来就算、原实现丢弃——`with_side_tables` 参数保留产出，零额
  外计算），side tables 与 amount 新鲜度戳同事务绑定（中断不留半套）；
  `cutoff_iso` 参数下传 worker 让 alive 门控真实生效（否则时机行恒空）；
  `cur_fps` 参数让指纹聚合一次全流程复用（分支判定+引擎+收尾落库，免同夜
  重复 ~10 分钟 GROUP BY）。③**日更退让**——单策略回测排队/运行中（task_
  runtime 相位 + crawl_run 敞开行双保险）→ 本轮跳过并落 skipped 运行行
  （aborted=False 计划性让路，detail 携带原因），绝不与其 worker 池并发叠
  加内存（4GB NAS 全量编排已证脆弱；反向 409 守护已有）。④**日更日历**——
  新端点 GET /api/settings/backtest-calendar（crawl_run 按日聚合，同日多跑
  按 成功>中断>跳过 取日状态，runs 明细，days 钳 1~365，down 降级 200），
  设置页新增月份网格卡片（绿=成功/红=中断/黄=跳过，悬停看当天明细，‹ ›
  月份导航纯本地重排不回源，120 天窗口）。内存顺带缓解：编排父进程峰值
  220 万行 → 单方法 ~32 万行（8×）。Store.finish_run 加可选 detail 参数
  （向后兼容）。+18 单测（新鲜度表 DDL/upsert、side tables 搭车与 cutoff
  下传、cur_fps 复用、分阶段合并序/续跑跳过/引擎变化全重算/窗口推进重算/
  方法间协作停止保留前缀/FORCE_FULL 忽略新鲜度/退让 skipped 落行、日历
  聚合状态优先级/钳制/down 降级）+2 E2E（E2E-490 三态渲染+悬停明细、
  E2E-491 月份导航不回源）；既有脏路径接线测试适配新 job 契约。后端全量
  1037 passed（+18）、E2E 全量 184 passed（+2）。
- **第七种定投方式「盈亏阶梯深档」（pl_ladder_deep，2026-11-26 十九轮）**：用户需求
  「回撤加码」经两问澄清定案——浮亏按**持仓口径**（pr = 市值/已投入 - 1，与止盈
  触发线同口径；「回撤加码」名称已被价格口径 dd_ladder 家族占用，同名不同口径
  必须先问清），档位全按策略家族既有约定（≥ 边界、浮盈档优先、新轮首买 1×、
  停投期止盈检查照常）：**浮亏 ≥20% 投 1.5×、≥30% 投 2×，浮盈 ≥10% 投 0.5×、
  ≥20% 停投 0×**——减码半边与盈亏阶梯（pl_ladder）完全同表，加码半边阈值加深
  （10%/20% → 20%/30%，与 dd_ladder_deep 的价格回撤档数值相同但口径不同：
  持仓浮亏按均价摊薄恒不深于价格回撤，触发更晚更温和）。引擎侧单一事实源
  DCA_METHODS 扩员 + PL_LOSS_LADDER_DEEP 常量 + 双映射扩键 + 引擎版本串纳入
  新常量（分派状态机表驱动零改动，sim 逻辑无新分支）；API 白名单/存储表/对比
  快照/单策略回测按钮全部经事实源自动跟随，零改动。前端：排行 tab「盈亏阶梯
  深档」+ ? 帮助面板第七项 + 设置页选择器七项（缺省最新策略）+ 文案六→七、
  全量预估 6~10h → 7~12h、单策略 1/6 → 1/7。+22 单测（手算全分支/档位区间锚/
  持仓≠价格口径锚/止盈重启/费用/轮次可变投入/白名单路由/版本串敏感）+2 E2E
  （E2E-488 切换、E2E-489 深链接）+4 处旧钉值断言同步（DCA_METHODS 七元组 ×3、
  设置页选择器 count 7、E2E-459 帮助面板、E2E-474/481 文案）。后端全量
  1019 passed（+22）、E2E 全量 182 passed（+2）。数据面：新策略上线后等日更
  全量（引擎版本已变 → 自动全量重算含新方式）或设置页手动「运行单个策略
  全量回测」即出数。

### Fixed
- **对比卡表格单元格绑定残留 w10 旧键——平均年化/年化为正/曾止盈/平均轮次全「—」
  （2026-11-25 十七轮补丁）**：十七轮改了对比卡表头与折线/首格，但行内四个单元格
  仍绑 `w10_mean`/`w10_positive_share`/`w10_success_share`/`w10_avg_rounds` 旧键
  （键已随快照新列集消失 → 全「—」），行尾残留「中位年化·全史」单元格。修复：四格
  改绑 median/mean/positive_share/success_share/avg_rounds 新键，残留列单元格删除。
  E2E-425 断言（中位 7.0%）未受影响，随全量回归验证。
- **单策略回测宇宙过滤在 fp 表空时回落全市场分母（2026-11-25 十八轮）**：用户反馈
  分母仍显示 26831。根因（生产实证）：近几次全量日更被中断未落指纹 → `fund_dca_fp`
  空表 → 方法编排的宇宙过滤按设计回落全量分母。修复：fp 不可用时**直接查库判定
  宇宙**（fund_nav×fund_basic：权益 8 类白名单 + 全史窗口 ≥ 运作期限下限，与
  worker 层规则同语义；fund_nav 索引扫描约数分钟，仅过渡期发生——今晚日更落指纹
  后走 fp 快路径）；直查也失败才回落全 codes（worker 层行级排除兜底）。+2 单测
  （fp 空直查宇宙分母/直查失败回落全量）。后端全量 996 passed。
- **排队中显示上轮运行的「已运行」进度条（2026-11-25 十六轮）**：用户反馈排队
  状态出现「已运行 1 小时 2 分」的进度条。根因：进度条回落分支只看 `methodBusy`
  （排队也算忙），而 `last_started_at` 在运行收尾后仍指向**上一次运行**——排队
  中把上轮已运行时长错算给当前排队任务（真正该显示的只有「排队中（等待「X」
  完成）」行；无基金级进度属设计——引擎未启动）。修复：已运行时长与进度条
  回落分支都加 `phase === 'running'` 门控，排队阶段不渲染条。+1 E2E 断言
  （E2E-484 排队态无进度条）。
- **单策略回测进度分母未按宇宙过滤（2026-11-25 十五轮）**：用户反馈排除上线后
  单策略进度仍显示「0 / 26831」。根因：排除在 worker 计算层生效（被排除基金
  跳过不产行），但方法编排器的分片与进度分母仍按全市场 codes 计算。修复：
  ①方法编排启动时读 fp 表上轮指纹（fund_type+全史窗口）把被排除基金从分片
  与分母剔除（允许一天内陈旧——worker 层权威规则兜底；fp 未收录的新基金
  保留；fp 表缺失/读取失败回落全 codes 不丢基金）；②日更脏检测编排
  codes_dirty 同步剔除（stats["dirty"] 仍含全部 dirty——merge 按 code 范围
  DELETE 清历史行的路径不变）。+3 单测（被排除基金不进分片不分母、fp 表
  过滤+新基金保留、fp 缺失回落）。后端全量 996 passed（+3）。
- **触发回测后进度不自动刷新——停留页面点按钮不启动轮询定时器（2026-11-25 十二轮）**：
  用户反馈运行单策略回测看不到进度。根因：30 秒设置轮询与逐秒走表只在**进入页面**
  时按运行态开启（loadSettings），停留在页面点「运行」成功后定时器不启动——进度
  快照永不刷新，基金级进度永远不出现（须手动刷新页面）。修复：单策略与全市场两处
  触发成功后立即 startProgressTimer()。+1 E2E（E2E-485：触发后 36 秒内出现新
  GET /api/settings）。
- **单策略回测排队态可见性 + 静默失败修复（2026-11-25 十一轮）**：用户在部署完成前
  点击运行，method_task 经 task_runtime 跨进程入队后被**旧代码 NAS worker** 派发
  即崩（`KeyError: 'backtest_method'`，12ms 回 idle、无 crawl_run 行），前端只显示
  「排队中」且结束后静默清空。修复：①`GET /api/settings` method_task 快照增
  `blocking`（串行队列前方运行中任务名，排队提示）与 `last_error`（上次运行错误
  摘要）两字段；②前端排队行显示「排队中（等待「X」完成，完成后自动开始）」、
  空闲态显示红色失败原因与重试指引。+3 单测 +1 E2E（E2E-484）。
- **对比快照三费用块错位——rebuild 恒取 gross 块写满三口径标签（2026-11-25 首跑真机暴露）**：
  首版 `_tp_compare_row` 按旧的单费用查询形状切 `r[2..14]`，而单遍聚合一行
  实含 43 列（tp + gross×14 + disc×14 + nom×14）——disc/nom 的快照行全被
  写成 gross 块的值（生产全组合校验：2057 处不一致、恰好全部落在
  disc+nom、gross 逐值全对上）。单测漏过原因：AggCursor 桩行复刻了旧
  15 列形状，未复刻单遍真实行形。修复按块偏移取列（gross 0 / disc 14 /
  nom 28）+ 桩行改 43 列且三块取值互异 + 断言三口径各取各块。

### Added
- **回测年化统一全史口径——近10年指标全面退役（2026-11-25 十七轮）**：
  用户需求：所有回测去掉「年化·近十年」，只保留全史年化并改名「年化」。三问定案：
  全部视图切全史（排行/统计卡/对比卡/散点/排序/筛选）、近10年总收益率一并退役、
  后端聚合层同步清理（引擎与表结构的 w10 窗口机制保留——轮次明细/间隔/窗口列
  是止盈明细功能本体不受影响）。改动：①排行两端点列表 SQL 与 _LIST_COLS 删
  w10_xirr/w10_profit_rate 及三口径变体六列；默认排序与回落 full_xirr；
  _SORTABLE/_FEE_SORTABLE 去两键；统计卡 {xirr_col} 切 full_xirr；年化/总收益率
  区间筛选切全史列；散点 _FEE_XIRR_COL 切 full_xirr 系；弹窗 summary SQL 18→12
  列（删 w10 两指标三口径）+ 行映射/键集同步；②对比卡退役 w10 五分位与均值：
  快照表 DDL 新列集（median/mean/positive_share/success_share/avg_rounds/
  avg_gap_days）+ 旧列 DROP/新列 ADD 迁移；聚合门与分位源统一全史年化
  （FILTER (WHERE full_xirr_* IS NOT NULL)——原 {wx} 门退役，full_四项与主项
  合并去重）；每费用块 14→7 列（行映射块宽 14→7、块偏移 0/7/14）；API 快照读
  SQL/行映射（computed_at r[15]→r[8]）与现算 SQL/行映射同步，响应键改
  median/mean/positive_share/success_share/avg_rounds/avg_gap_days；③时机页
  列表/白名单/回落同步切全史；④前端：删「年化·近10年」「总收益率」列与弹窗
  「总收益率·近10年」「年化 XIRR·近10年」两卡，「年化·全史」改名「年化」，排序
  缺省与白名单、对比表头/折线/结论切 median/mean，散点徽标与口径说明文案同步；
  静态站散点导出无需改（无 w10 引用）。w10_xirr 语义提示：宇宙排除（十四轮）
  后所有在市基金窗口 ≥ 运作期限下限，全史年化非空率≈100%，统计卡「在市」口径
  数值连续。+后端测试全面钉值更新（由并行代理完成：5 文件 59 处引用，含 6 处
  「退役列不得残留」缺失断言；快照桩行 43→22 元组、summary 桩行 18→12 列）；
  后端全量 996 passed + E2E 全量 180 passed（E2E-404 列头改「年化」精确匹配、
  E2E-433 改退役锚、+74.0%/-12.2% 等值断言切 full 键）。
- **回测宇宙排除——非权益类与年轻基金彻底退出回测（2026-11-25 十四轮）**：
  用户需求：年轻基金（窗口 < 运作期限下限）与非权益类基金不再「仅年化置空」，
  而是**不产生任何回测结果行**。四问定案：非权益口径=权益类 8 类白名单
  （EQUITY_TYPES 同源，商品/债券/FOF/货币/Reits/偏债全排除）；年轻线沿用
  「运作期限下限」设置（一开关双语义：年化门槛+排除线）；排行页基金类型
  开关**移除**（排除后权益/全市场两池合一）；时机表/波动指标表**不排除**
  （行情派生视图，数据页/时机页维持全市场）。实现：引擎 `BACKTEST_UNIVERSE_TYPES`
  + `fund_excluded()` 规则函数挂 `run_backtest_tp`/`run_backtest` 编排层
  （脚本离线路径与 worker 共享）；脏检测编排从指纹直接判定（fund_type+窗口，
  无需加载明细）增 stats `universe_count`/`excluded_count`；被排除基金历史行
  由「规则变化必 bump 引擎版本 → 自动全量 → merge 全删重插」自动清理，无专门
  清理机制；dca_api `EQUITY_TYPES` 改为引擎常量别名（事实源单一）。前端移除
  基金类型开关（模板/深链接/URL 同步/列表对比散点请求 equity 参数/静态散点
  过滤守卫），文案改「权益类在市基金」。全市场回测宇宙 26,831 → 约 12,200 只
  （权益 15,553 − 年轻重叠），重算耗时约减半。+9 单测（白名单钉值/规则四态/
  边界 364 vs 365 与年化门槛同 ≥ 约定/版本串敏感/编排层排除/宇宙统计/别名
  单一事实源）+2 E2E 改锚（E2E-456 开关移除锚、E2E-419~423 五条退役合一条
  移除锚；E2E-454 三组总开关）；后端全量 993 passed（+9）+ E2E 全量
  180 passed。
- **单策略回测进度条（2026-11-25 十三轮）**：用户反馈只有「1000 / 26831」文字计数
  没有进度条。补全市场回测同款进度条：真实分母优先（已完成/需回测基金数，fill
  按比例渲染 + 百分比 + 已运行时长），指纹比对阶段尚无基金级信号时回落预估条
  （≈80 分钟 = 全量 1/6）并标注。+2 E2E（E2E-486 真实分母条 1000/26831≈3.7%、
  E2E-487 指纹阶段回落条）。
- **回测进度条改基金级真实进度——已完成基金数/需回测基金总数（2026-11-25 十轮）**：
  用户需求：进度条按「已完成回测的基金数量 ÷ 所有需要回测的基金数量」。此前的
  推算进度（已运行时长/预估耗时）是分块并行重算落定前明确预留的过渡态
  （ce2c8488 设计约束「引擎 spawn 子进程计算期间无库上进度信号，基金级真实
  进度待分块重算稳定后接入」），本轮补上：①引擎 `_run_chunk_tasks` 加
  `on_done` 完成回调（串行/池两路同语义，池路 as_completed 逐块回调、结果
  顺序仍与 map 一致、异常原样抛回）；②两编排器（脏检测版/单策略版）加
  `progress` 参数——重算集确定后先报 (0, 需回测总数)，每块完成累加报
  (累计基金数, 总数)，**分母=本次需要回测的基金数**（脏检测=dirty 集、
  强制全量/单策略=全市场）；③跨进程回传：引擎在外层 spawn 池内，闭包不可
  pickle → `task_runtime.write_progress(dsn, task_id, done, total)` 模块级
  函数（调度器经 functools.partial 绑定 dsn/task_id 下传，自带连接写
  task_runtime.progress JSONB，失败仅打印绝不影响计算）；④job 层不再写
  (0,1)/(1,1) 占位——引擎独占进度生命周期（指纹比对阶段无行、末块写满格、
  merge 段保持 100% 至 finish 清除）；⑤GET /api/settings 两个任务快照透出
  `progress_done`/`progress_total`（无行/形状不符一律 None）；⑥前端进度条
  真实分母优先渲染（「已完成 N / M 只基金（x%· 基金级实际进度）· 已运行
  y」），无进度行时回落时间推算并标注「指纹比对阶段尚无基金级进度」，单策略
  运行行同加计数。既有进度限频写（5s 粒度）与 30 秒自动刷新沿用。+13 单测
  （on_done 回调缝四态：串行逐块/池路保序/异常抛回/无回调零改动；两编排器
  进度序列单调性与无参零改动；两 job 接线——partial 跨 spawn 池 + 进度
  落库真写 task_runtime + **坑：scheduler.psycopg 与 task_runtime.psycopg
  是同一全局模块对象，双补丁互相覆盖，须单补丁按调用序路由**；settings
  进度字段四态）+1 E2E（E2E-483 真实分母渲染 12345/26548≈46.5%）；后端
  981 passed（+13）+ E2E 全量 180 passed（+1）。
- **设置页「运行单个策略全量回测」按钮——单策略全市场独立出数（2026-11-25 九轮）**：
  起因=pl_ladder 上线后要等日更全量（全市场 6 方法数小时）才有数据。用户三问
  定案：六种策略全可选（选择器，缺省最新加的策略）/运行记录进任务系统/日更
  运行中直接 409。实现：①预置手动任务「单策略全量回测」（source=
  'backtest_method' 15 字符恰好入 VARCHAR(16)，mode 列携带目标策略——设置
  端点改写后触发，无调度时刻默认禁用，SOURCE_NAMES 注册「单策略回测」）；
  ②引擎 `run_full_backtest_tp_method(dsn, method)`——复用脏检测版分片并行
  机制（`_backtest_chunk_worker` 加 methods 元组参数，缺省全方式逐位兼容），
  只算选定 method 的全市场 8 档 × 3 费率；end_ts=全市场 max(nav_date) 索引
  尾扫（指纹聚合要 ~10 分钟，此处不需要）；alive 由本结果集窗口末派生
  cutoff 重盖；③存储 `merge_tp_rows_method`/`merge_tp_rounds_method`
  （method 域 DELETE+INSERT，间隔列 method 域 RESET/APPLY）+
  `refresh_alive_method`（旧口径表与其他 method 行严格不动）+
  `ensure_tp_tables`（从 ensure_tp_schema 拆出的纯 TP 建表——风险表建表与
  横截面分位回填归日更所有）；④调度器 `_run_backtest_method_job`：crawl_run
  以 source='backtest_method' 落行（与日更快照判定互不污染——日更快照按
  source='backtest' 全局过滤）；**刻意不写指纹表**（fund_dca_fp 引擎串归
  日更所有，局部运行改写会让日更误判引擎未变而跳过其余方法陈旧行——引擎
  陈旧判定留给日更兜底全量，正确性优先接受一次重复计算）、不产旧口径/时机/
  风险行（与 method 无关）、不做 Pages 发布（旧口径表未动）；对比快照独立
  事务整表重建（失败只告警，API 回落现算）；⑤settings API：GET 增
  method_task 快照（task_id/mode/phase/running——快照异常降级 None 不拖垮
  整个 GET）+ POST /api/settings/backtest-method-run（method 白名单 400/
  日更运行中 409/方法任务排队运行中 409/改 mode 后返回 task_id 供前端复用
  任务系统 POST /api/tasks/{id}/run——零新触发逻辑）；⑥前端设置页：六策略
  选择器（data-method-target，悬停带口径说明）+ 确认框（约 10 分钟~2 小时
  ≈ 全量 1/6，仅替换该策略）+ 运行中/排队中禁用与状态行 + 上次单策略回测
  用时。+16 单测（seed 幂等/merge 方法版序列与 meta 不触/worker methods
  参数单方法+缺省全方式/编排器内联与派发缝 methods 元组/job 合并序列与
  DML 域禁止触碰清单+非法 method aborted/分派路由；settings 快照四态+
  端点六分支）+3 E2E（E2E-481 主流程六枚选择器/切换/确认框文案/双 POST
  契约/按钮禁用；E2E-482 取消不发包+前置 409 不触发任务+运行中禁用）；
  后端 968 passed（+16）+ E2E 全量 179 passed（+3）。
- **第 6 种定投方式「盈亏阶梯」pl_ladder——持仓浮亏加码+浮盈减码停投（2026-11-25）**：
  用户定案口径（四问澄清：持仓口径/≥ 边界/第 6 方式全量接入/显示名）：当轮持仓
  浮盈亏 pr = 市值/已投入 - 1（与止盈触发线同口径）双向调节——浮亏 ≥10% 投
  1.5×、≥20% 投 2×（≤ 阈值取最深档，越亏越买摊成本）；浮盈 ≥10% 投 0.5×、
  ≥20% 投 0×（当期完全停投：无份额无现金流，止盈检查照常运行——恰避 tp=0.20
  止盈前追高，停投后次期 invested=0 浮盈无定义回 1× 正常起步）；余者（|pr|<10%）
  投 1×。与「浮盈阶梯」的本质差异：亏损半边也用持仓浮亏而非价格回撤（低位摊薄
  过的持仓跌得浅、加码更温和——单测用「价格回撤 -34% 但持仓浮亏 -19.3% 只取
  1.5×」锚定），且 ≥20% 彻底停投（浮盈阶梯 0.25×）；无回撤分量（DD_LADDERS
  无此键）。实现：`DCA_METHODS` 加第 6 员 + `PL_LOSS_LADDER`/`PL_PROFIT_LADDER`
  （浮盈半边复用 PROFIT_LADDERS 分派、浮亏半边 PL_LOSS_LADDERS 新分派）+
  simulate_multi 买入块重构（sh=None 哨兵——0× 期跳过买入但月份仍计入、
  round_start 留待实际首买；既有 5 方式行为逐位不变）、engine_version 纳入三
  新常量（改档位自动全量）；API method 白名单/存储 method 列（VARCHAR(16) 9 字符
  兼容）/compare 快照重建均随 DCA_METHODS 单一事实源自动扩展（6×2×3×8=288 组合）。
  前端排行页 tab「盈亏阶梯」+ ? 面板完整说明。+22 单测（手算全分支/浮亏浮盈档
  区间/持仓-回撤口径分辨/止盈重启全链：停投+同日清算+新轮 1× 起步/外扣费/恒定
  净值 ≡ amount 零回归锚/白名单路由/版本串常量敏感）+2 E2E（E2E-479 切换请求带
  method=pl_ladder、E2E-480 深链接；方式按钮钉值 5→6）；后端 916 passed（+22）、
  E2E 全量 178 passed；真机只读冒烟（易方达消费/白酒/华夏成长）：近 10 年 XIRR
  六方式横排可分辨（pl_ladder -3.28%/-13.48%/+9.47%）、逐期倍数集合 {0.5,1,1.5}
  合法、停投期生效。引擎版本串变化 → 次日日更自动全量重算（全市场 6 方法）。
- **止盈点对比聚合预计算快照——切换定投方式对比卡从秒级等待变毫秒级（2026-11-25）**：
  起因=回测页切换「定投方式」后「止盈点对比：止盈线设多少更划算？」卡片
  要过一会才更新——`/api/funds/dca/tp/compare` 原先每请求现算聚合
  （fund_dca_tp_result 百万行级 percentile_cont 分位，NAS 生产实测
  ~2.2s/次；一次切换排行/对比/散点三请求并发，感知 2~4s；且前端等待期
  不清空旧口径的表+折线、仅右上角小字「重算中…」，感知为「旧图挂半天才
  换」）。改造：①新表 `fund_dca_tp_compare`（method × equity × fee × tp
  全组合一行恒带三费用口径，5×2×3×8=240 行小表，DDL 幂等自带）；
  ②`dca_store.rebuild_tp_compare` 单遍聚合（每 (method, equity) 一条 SQL
  同时产出三费用口径 42 列，整表 DELETE+INSERT 同事务）——**口径锚点=
  2026-11-25 生产真机对跑逐值一致**：旧查询 WHERE「年化非空」宇宙作用于
  全部聚合列，年化 NULL（窗口过短）的行其轮次/间隔列仍非空不能混入，
  单遍版每个聚合必须带 `FILTER (WHERE w10_xirr_* IS NOT NULL)`，无过滤
  写法已被真机数据证伪（成功率/平均轮次/平均间隔全部偏移，如 tp=5%
  成功率 0.926→0.900）后才修正；③API `fetch_dca_tp_compare` 快照优先、
  缺表/该组合不满八档回落现算聚合（响应新增 source=snapshot/live 与
  computed_at 键，前端零改动向后兼容，部署早期自动全量回落零风险）；
  ④日更任务（scheduler._run_backtest_job）导入提交后顺带重建快照——
  **独立事务 + 失败只告警**：派生聚合异常绝不回滚日更导入（保存点方案
  弃用同因），缺行时 API 回落现算、夜间任务次日自愈；⑤手动补口脚本
  `scripts/rebuild_tp_compare.py`（脚本路径改了结果表后免等夜更立即刷新）。
  +5 单测（store：全组合重建序列/FILTER 口径锚点/双池参数/同精度圆整/
  空表整表替换；API：快照命中不落现算 SQL、不满八档回落、缺表回落）
  后端全量 pytest 零失败 + E2E 全量 exit 0。
- **任务执行独立 worker 容器——流水线重新部署不再打断回测/爬取任务（2026-11-24）**：
  起因=每次推送 main 触发部署都会重建 backend 容器、杀掉运行中的定投日更
  （此前已两次实证：日更被容器重启杀掉后 crawl_run 行敞开 16 小时）。
  架构改造：①新增 worker 容器（与 backend 同镜像，`python -m
  app.worker`——schema 兜底 + 遗留运行清理 + 调度常驻）独占任务执行，
  backend 只留 API（compose 设 `SCHEDULER_ENABLED=0`），重建 backend 与
  运行中任务从此互不干扰；②运行态落 PG 新表 task_runtime（每任务一行：
  phase/trigger_kind/enqueued_at/progress JSONB/last_result JSONB/
  stop_requested）——队列/进度/结果/停止指令跨进程，API 写指令行、worker
  轮询消费（停止 ≤5s 翻译成 asyncio.Event，executor 六种 job 零改动）；
  入队是条件 upsert（`ON CONFLICT … WHERE phase='idle'`，排队/运行中
  原子拒绝）；**队列跨 worker 重启存活**（内存队列时代重启即丢，顺带修掉）；
  ③启动兜底清单抽出 `app/startup.py`（backend 与 worker 共用单一事实源），
  遗留运行清理只在宿主调度器的进程跑——纯 API 模式的 backend 重启绝不碰
  crawl_run/task_runtime 运行行（worker 可能正在跑，误标即污染）；调度器
  5 个内存 dict 全部退役，TaskScheduler 经注入 runtime 读写（测试接缝
  scan_once/drain_once 保留）；④CI 空闲守门：deploy-nas 部署前查 PG
  （`scripts/nas/busy_check.py` 经 docker exec 喂进旧 backend 容器跑，
  容器无 psql）——任务运行中/排队 → worker+backend 延后重建；教学页
  全量回测（backtest_full，仍在 backend）运行中 → backend 延后重建；
  各等最多 10 分钟仍忙则只重建安全子集并显式提示，**流水线保持绿**；
  新增每小时 `deploy-catchup-nas` 定时流水线在空闲后补上被延后的服务
  （镜像没变化时 compose 判定无需重建=秒级空操作；需在 GitLab Schedules
  建 main 每小时计划）；⑤单进程开发模式（SCHEDULER_ENABLED=1）行为同
  拆分前，本地开发/E2E 不受影响；em_cookie/pages_workspace 卷同栈共享
  （Cookie API 写、worker 读）。+25 单测（task_runtime 存储 22：条件
  upsert/pop 置 running/启动清理只动 running 行保留排队/快照映射/Json
  参数/控制面 last_error 三态；调度器换 FakeRuntime 注入 + 停止指令经 PG
  轮询生效 2 + 队列跨重启存活 1；任务 API 换 task_control 假件等量适配）；
  提交树基线 894 → 919 全绿（本地工作树含并行会话在途文件时实测 941，
  同样零失败）+ E2E 全量 exit 0；API JSON 形状不变（前端零改动）。
- **设置页回测进度显示（2026-11-24）**：运行中呈现推算进度条——已运行时长/预估耗时（full 按 8 小时、dirty 按 10 分钟）百分比渲染 + 完成态显示「上次回测：起 ~ 止（用时 X）」；时间基准用 `GET /api/settings` 新增的 `server_now` 校正客户端时钟偏差（进度推算不受本机时钟漂移影响）；停留在设置页时每秒走表、每 30 秒自动拉取真实状态（离开页面停止定时器）。设计约束：引擎在 spawn 子进程内计算、期间无库上进度信号（并行分块重算仍在演进），本轮为推算进度 + 明确标注「按预估耗时推算，完成度以实际为准」；基金级真实进度待分块重算稳定后接入。+1 单测（server_now 存在且为含时区ISO 串）+2 E2E（E2E-477 运行中进度渲染 2h/8h≈25% 区间断言/478 完成态进度块消失+上次用时+dirty 确认框「约 10 分钟」）。
- **定投日更重算单机并行化——基金分片 × 进程池动态负载均衡（2026-11-24）**：
  `run_full_backtest_tp_dirty` 的重算分支改造为分片派发：脏基金按
  `BACKTEST_CHUNK_SIZE`（缺省 250 只）切块，`BACKTEST_WORKERS`（缺省
  min(4, cpu)，=1 串行内联）个 spawn 进程池 worker 按空闲领取——块小
  （~3.5 分钟/块）天然均衡长短历史的基金。worker 为模块级函数（spawn
  pickle 约束），自开 PG 连接只加载本分片 basic/scale/nav（IO 随分片摊
  掉，父进程不再全量加载），每块算全 5 方法 × 8 阈值 × 3 费率 + 时机/
  风险行。正确性锚点：①两个全局值由父进程从指纹派生后下发——`end_ts`
  =全市场 max 净值日（**必须显式传**：`run_backtest_tp` 缺省取传入 nav
  的最大日，分片后各块窗口右端会漂移）、computed_at/alive cutoff 按
  nav_count≥2 过滤同旧口径；②alive 由 worker 预标 + 父进程统一重盖双保
  险；③worker 产出行与顺序版逐字段一致（单测对照锚 + 真机 diff）。
  真机实测（随机 400 只，同锚参数两路对跑）：串行 401.9s → 8-worker
  （50 只 × 8 块）97.2s = **4.1×**（带背景负载的保守值，空载应更高），
  外推全市场脏重算（~2.4 万只）：本机 ~5.5h → **~1.2h**（8 worker）；
  NAS 4 worker ≈ 1/4。内存提示：NAS 8GB 如吃紧可 `BACKTEST_WORKERS=2
  BACKTEST_CHUNK_SIZE=100`。
  ④ 测试：+21（分片边界 6/worker 数与块大小 env 解析 7/派发缝合并与
  全局锚下传 2/worker 内联与顺序版逐字段一致 3/alive cutoff 门控 1/
  存量编排器用例锁串行）+ 后端 891 全绿 + E2E 全量无回归；真机冒烟
  六元组产出行逐字段 diff 一致。
- **设置页「立即运行全市场定投回测」按钮（2026-11-24）**：设置页新增
  手动触发入口——点击弹出确认对话框，运行时间提示**按指纹状态动态渲染**
  （`GET /api/settings` 新增 `backtest_task` 快照：预置「定投回测日更」
  任务 id / 运行中判定（crawl_run 末行 finished_at IS NULL）/ 增量-全量
  预估（fund_dca_fp 指纹 engine 串 vs `engine_version(min_span_days)`
  比对——运作期限设置或引擎任一变化即判全量，fp 表缺失兜底全量）；
  全量提示「约 6~10 小时」、增量提示「约 10 分钟 + 设置/引擎变更自动转
  全量」）；确认后复用任务系统触发端点 `POST /api/tasks/{id}/run`
  （advisory lock + 409 防重——已有回测排队/运行时错误提示）；运行中
  按钮禁用 + 状态行显示。触发与互斥零新后端逻辑（复用任务系统既有
  能力）。+6 单测（backtest_task 状态快照：任务定位/运行中/estimate
  dirty-full 四分支/fp 表缺失兜底/任务未播种）+3 E2E（E2E-474 主流程
  PUT 契约与时间文案/475 取消不发包+409 分支/476 运行中禁用）。
- **定投日更脏检测——基金级输入指纹，周末/零更新夜从小时级降到分钟级
  （2026-11-24）**：日更回测（5 方法 × 8 阈值全市场，本机实测 ~6h）改为
  `run_full_backtest_tp_dirty` 逐基金比对「输入指纹」——指纹 = nav 聚合
  （行数/首末净值日/三列 `::numeric` 精确和，数据源回头修正历史净值也能
  抓住）+ fund_basic（名称→C 类判定/类型→费率档/退市标记）+ fund_scale
  （规模季度更新），一条 GROUP BY 在 PG 侧聚合不拉明细；指纹没变的基金
  复用库中已有结果行，只重算有变基金。口径安全性锚定：复权链
  `cumprod(日增长率)` 逐行只依赖当天与前一天，追加新净值不改写历史复权点
  → 未变基金的全部结果行（含已关闭轮次）可安全复用。① 引擎：指纹 SQL
  `load_input_fingerprints` + 纯函数 `compute_dirty`（首跑/引擎变 → 全量）
  + 引擎版本串 `engine_version()` = `ENGINE_VERSION_BASE`（改算法逻辑手动
  bump）+ 计算常量哈希（方法清单/止盈档位/费率表/回撤梯度/浮盈阶梯调用时
  取全局，改即自动全量）+ 设置页 `min_span_days` 作 extra 纳入（DB 运行时
  配置不进代码常量，显式透传防脏数据）；`_timing_risk_rows` 从
  `run_full_backtest_tp` 抽出两路共用，旧编排零行为变化。② 存储：新表
  `fund_dca_fp`（挂启动清单）+ `merge_rows/merge_rounds/merge_tp_rows/
  merge_tp_rounds` 按 code 范围替换（间隔聚合范围化变体，绝不全表 RESET
  ——未变基金的间隔列保留，先例 dca_share_sample）+ `refresh_alive` 全表
  集合刷新（45 天窗口推进时跳过基金也翻转，活→死单向）+ `merge_timing`
  （死行 NOT EXISTS 清理 + 保留行时间戳统一刷）+ `merge_risk`（范围替换后
  重跑 `_RISK_SCORE_BACKFILL` 横截面回填，分位恒全样本一致）+
  `replace_fingerprints`；调度器切 merge 序列（单事务性质保持），meta
  fund_count 显式传全市场基金数，日志/params 增补 engine 与重算/跳过/清理
  计数；`BACKTEST_FORCE_FULL=1` 强制全量（清空 fund_dca_fp 同效）。
  ③ 行为：周末/节假日零更新夜 dirty=∅ → 零计算仅刷派生列，分钟级；
  工作日约九成基金有新净值重算（省 ~10-30%）；all_end 取全市场指纹
  max(末净值日)（排除单行基金，与旧口径 max(full_end) 逐位一致）。
  ④ 测试：+25 单测（引擎版本确定性/extra/常量敏感、compute_dirty 五情形、
  指纹表读写 round-trip、merge 系列 SQL 序列与范围化断言、alive 刷新/
  时机清理/回填必执行、编排器周末快路径零加载/部分重算只喂脏基金/引擎变
  全量/FORCE_FULL）+ 全量 E2E 无回归；README 结构说明同步。
- **应用设置页 + 回测运作期限下限可配置（2026-11-24）**：新增顶级「设置」页
  （/settings，侧栏第 6 项），可配置回测年化的基金运作期限下限
  `backtest_min_span_days`——参数化引擎常量 MIN_SPAN_DAYS 的两处判定
  （全窗口年化 + 止盈后当前轮年化，同值联动），背景是当日「+20 只次新基金
  87 天 <90 天线年化置空、统计卡在市数 15,024 vs 15,004」事件让
  MIN_SPAN_DAYS 首次浮出为用户可见口径（90 天线与净值披露滞后的完整排查
  见知识库）。① 存储：`app_settings` 键值表（key/value/updated_at，启动
  兜底建表独立失败域）；② 引擎：`simulate_multi`/`simulate`/
  `run_backtest`/`run_backtest_tp` 全链 `min_span_days` 参数化（缺省 None
  → 晚绑定读模块常量，既有 monkeypatch 测试零改动）；日更编排
  `run_full_backtest_tp` 与样本回填脚本启动时读设置一次、整轮统一，读
  失败记日志回落 90 天不崩（批量韧性）。③ API：`GET /api/settings`（PG
  不可达降级 200/down）+ `PUT /api/settings/backtest-min-span`（整数
  90~3650、默认 90、不可关闭；非法值 400 带 detail；用户定案四口径：两处
  统一/下次回测生效/90~3650/独立顶级页）。④ 前端：设置页数字输入+保存
  （非法值前端拦截不发包——E2E 抓出 `Number('')=0` 绕过守卫缺口并修复），
  定投回测页口径文案（回测窗口/轮次不足 N 天年化留空）动态绑定设置值；
  顶级导航计数 5→6 + **侧栏布局修复**：第 6 项顶破视口后 flex 收缩曾把
  数据源行 32px 压成 30.4px（像素断言抓出）——侧栏改纵向滚动+子项禁止
  收缩，行高恢复设计值。⑤ 测试：+45 单测（store DDL/缺行/坏值回退/校验
  边界、引擎 span 边界 87/88/90 与参数解锁/锁定、cur_xirr 联动、
  run_backtest_tp 透传、monkeypatch 兼容、日更读设置下传、路由 up/down/
  400 参数化）+3 E2E（E2E-471 主流程 PUT 契约、E2E-472 非法值双路径、
  E2E-473 深链+down 占位；编号避让并行会话金融危机史页的 464~470）。
- **金融危机史页（/data/crises，2026-11-24 八轮）**：历史上七次金融危机
  期间 A 股的表现——1997 亚洲金融危机（-30.6%）、2001 国有股减持熊市
  （-54.9%）、2008 全球金融危机（-72.0%，6124 至今未收复）、2015-16 股灾
  （-48.6%）、2018 贸易战（-30.0%）、2020 新冠（-14.4%，历次恢复最快）、
  2021-24 地产中概熊市（-27.3%，9·24 政策反转 2025 收复）。① 后端：
  新模块 `app/market_crises.py`（CRISES 七危机常量=区间锚点人工知识，
  经 scratch/crises_verify.py 按生产库真实收盘数据核实；slice_window/
  crisis_stats/crisis_points 纯函数：基线=起点日收盘、见底=窗口内最低
  收盘、恢复=见底后首次收复基线、耗时按交易日；`/api/market/crises`
  降级 200 约定——沪深300 表空/1997 与 2001 无沪深300 时代不降级，
  hs300_available 逐危机表达）。② 数据链路：`index_store.INDEX_SYMBOLS`
  增沪深300 sh000300，「指数日更」任务改遍历双指数（各自独立增量、
  逐指数提交、单指数失败回滚其事务不影响另一个；沪深300 空表首跑自动
  拉全史；本次上线前已一次性回填 5316 根 2005-01-04~2026-11-24）。
  ③ 前端：「金融危机史」子页——危机总览表（区间/最大跌幅/见底日/耗时/
  恢复/事件数，点击行切换、?c= 深链接）+ KPI 四卡 + ECharts 双口径
  走势图（上证红+沪深300 蓝、灰色虚线关键事件、见底/收复点缀线）+
  事件时间线；修复切到新子页时侧栏「数据」组 sub-active 高亮遗漏。
  ④ 测试：+30 单测（789 总：区间统计手算锚/并列取最早见底/恢复含等值/
  双线对齐并集与缺线 None/端点 up 与降级四路径/沪深300 注册/日更双指数
  各自 beg 与部分失败保留另一指数/progress 总数）+7 E2E（166 总：
  E2E-464 渲染/465 行切换+URL/466 双口径+时间线/467 深链接+刷新/
  468 降级占位/469 路由回归/470 单口径说明）。README 同步三处。
- **浮盈阶梯定投（profit_dd_ladder，2026-11-24 七轮）**：定投方式第五档
  ——贵时少买、深跌加码的双向调节（用户定案三口径：浮盈减码优先、
  回撤沿用「较历史最高当前回撤」、id=profit_dd_ladder/tab「浮盈阶梯」）。
  当轮浮盈（= 持仓市值/已投入 - 1，与止盈触发线同口径）≥10% 投 0.5 倍、
  ≥20% 投 0.25 倍（浮盈档优先，取最高浮盈档）；未触发浮盈档落深回撤档
  （回撤 ≥20% 投 1.5 倍、≥30% 投 2 倍），余者 1 倍；新轮首买 invested=0
  浮盈无定义直接看回撤档。① 引擎：`PROFIT_LADDER`/`PROFIT_LADDERS`
  常量 + `DD_LADDERS` 映射补 profit 项（回撤半边复用深梯度表，买入分支
  浮盈优先判定，其余方式行为逐位不变）；`DCA_METHODS` 五档（API 白名单/
  前端 tab 共用事实源自动跟随）。② 前端：tab 五枚 + ？面板/悬停 title
  补浮盈档口径，「四种」→「五种」。③ 样本脚本 --method choices 追加。
  ④ 测试：+16 单测 +2 白名单参数化（759 总：浮盈档钉值与 PROFIT_LADDERS
  映射、四期全分支手算 1000/250/500/1500=3250 vs 深梯度 4500 可分辨、
  优先级锚（浮盈 35% × 回撤 -25% 仍 0.25×）、浮盈/回撤档区间锚、新轮
  首买回撤档、止盈轮次 3250、恒净值≡等额、外扣费、rows 携带 method、
  事实源三处钉值同步五档）+2 E2E（E2E-462 切换带参+悬停口径、E2E-463
  深链接；E2E-452 tab 计数 4→5、E2E-459 ？面板五种关键词）。README 三处
  旧轮次文案（两档/三档）一并修正为五档现状。
- **深回撤加码定投（dd_ladder_deep，2026-11-23 六轮）**：定投方式第四档
  ——回撤梯度加码的保守梯度变体：买入日较历史最高回撤 ≥20% 投 1.5 倍、
  ≥30% 投 2 倍（余者 1 倍；用户定案）。比标准梯度（≥10% 1.5×/≥20% 2×）
  更保守：浅跌（-10%~-20%）不追投、只在深熊出手，回撤期现金压力更小、
  加码次数更少。① 引擎：`DD_LADDER_DEEP` 常量 + `DD_LADDERS` method→
  梯度表映射（simulate_multi 循环外取表一次分派，amount/share 为 None
  归 1×，行为逐位不变）；`DCA_METHODS` 四档（API method 白名单/前端 tab
  共用事实源自动跟随）。② 前端：定投方式 tab 四枚 + ？说明面板/悬停
  title 补深梯度口径，"三种方式"文案同步四种。③ 样本脚本 --method
  choices 追加。④ 测试：+8 单测（737 总：deep 档位钉值、手算锚 4500
  vs 标准梯度 5500 可分辨、档位区间锚（-19/-21/-29/-31%，恰阈值属浮点
  序判定不做断言）、恒净值≡等额、止盈轮次可变投入、rows 携带 method、
  API/散点白名单参数化、事实源一致性）+3 E2E（157 总：E2E-460 切换
  带参、E2E-461 深链接、tab 四枚唯一性守护 3→4）。
- **定投方式「?」说明与口径副标题精简（2026-11-23 五轮）**：定投方式组
  新增 ？ 图标——点击弹出说明面板（三种方式各带标题/一句话定位/完整口径，
  底部注明联动范围与实验卡快照声明，再点收起）；悬停各方式按钮 title
  显示**对应方式**的详细说明（原整组一条笼统提示改逐按钮）。头部口径
  副标题整行删除（「全市场公募基金… · 月定投… · 收益 ≥N% 全仓止盈重来
  · 年化=XIRR… · 数据截至…」），口径信息收进 ？ 面板与悬停提示。
  纯 Vue+CSS 实现（绝对定位面板）零新依赖。+1 E2E（? 弹层开合与三方式
  关键词、悬停 title、副标题删除锚）；4 处旧副标题断言更新。
- **回撤梯度加码定投（dd_ladder，2026-11-23 四轮）**：定投方式第三档——
  月度买入日按当日回撤分档加倍（较历史最高（含当日）回撤 ≥10% 投 1.5 倍、
  ≥20% 投 2 倍，DD_LADDER 契约锁定；≤-20% 2× 沿用熊市加倍实验 D 组
  口径——2026-11-19 全市场 9,576 只 68% 基金更优——中间档为自然梯度），
  每期现金 = 1000×倍数，费用/止盈/XIRR 状态机与等额共用。
  ① 引擎：DCA_METHODS 三档；simulate_multi 运行峰值逐日推进（无前视），
  档位取满足条件的最深一档（浅档优先会让深回撤错拿中间档，手算测试
  当场抓出修正）。② 存储：method 列 VARCHAR(8)→VARCHAR(16)（"dd_ladder"
  9 字符超初版长度，实跑 StringDataRightTruncation 踩出；幂等 ALTER 加宽
  + 守护测试）。③ 前端定投方式 tab 三枚（等额定投/等份额定投/回撤加码），
  副标题口径文案与开关 tooltip 更新。④ 样本回填脚本参数化 --method
  （share/dd_ladder）。⑤ 测试：+12 单测（729 总：恒净值/持续上行≡等额、
  四档手算锚、外扣同式、止盈轮次可变投入、三档钉值、DD_LADDER 契约、
  全量编排三 method、API/散点白名单）+2 E2E（58 总：切换主流程、深链接）。
- **四组口径总开关置顶 + 全量跟随（2026-11-23 三轮）**：止盈点/基金类型/
  费用口径三组与定投方式并到页面最前（标题下、统计卡上）成为总开关行，
  筛选面板与散点卡的重复按钮组移除（全页唯一控件位置）。补齐两条跟随
  链路：①散点/分箱跟随止盈点（原固定 20% 档）——scatter 端点加 tp 白名单
  参数，amount+20% 仍走旧表零回归，其余组合走 tp 表按档过滤；②止盈点
  对比卡跟随基金类型开关（原固定权益+商品池）——compare 请求带 equity，
  全市场时为全市场对照、副标题池文案同步。两实验卡标注更新为不随顶部
  三类切换。+2 单测（717 总）+3 E2E（四组置顶位置与唯一性断言、散点
  跟随止盈点、对比卡跟随基金类型）。
- **定投方式 tab 置顶 + 散点/分箱跟随切换（2026-11-23 二轮）**：按用户
  反馈把「定投方式」tab 组从筛选面板移到页面最前（标题下方、统计卡之上，
  页面级总开关）；切换后下方所有统计跟随——新增散点/分箱联动（原固定
  等额 20% 口径）：/api/funds/dca/scatter 加 method 白名单参数，等份额走
  fund_dca_tp_result 固定 tp=0.2 档、等额保持旧表零回归，前端切换时
  重拉散点，散点卡标题/结论徽标显示当前口径；起点条件回测与熊市断缴
  两实验卡（数据仅等额口径）标题标注「等额口径固定快照」。+3 单测
  （715 总）+2 E2E（tab 置顶位置断言、散点跟随与结论变化断言）。
- **等份额定投回测 + 页面「定投方式」tab 切换（2026-11-23）**：定投方式
  维度与止盈点并列——等额定投（amount，每期固定 1000 元）之外新增等份额
  定投（share，每期固定到手份额 = 1000/窗口首日复权净值，首期恰好 1000
  元；现金随净值波动——涨时花得多、跌时花得少，成本摊平效果最差的反面
  基准；含费为外扣法对偶：现金 = 份额×净值×(1+申购费率)）。
  ① 引擎 `dca_backtest.py`：`DCA_METHODS` 事实源；`simulate_multi`/
  `simulate`/`run_backtest_tp` 加 method 参数，止盈触发/轮次/XIRR 状态机
  两种方式共用（等份额仅 invested 每期可变）；`run_full_backtest_tp`
  日更双 method 循环（计算量 ≈ ×2），旧口径行仍由 amount+tp=0.20 派生。
  ② 存储 `dca_store.py`：fund_dca_tp_result/rounds 加 method 列（PK 纳入
  method）——存量表 ALTER 就地迁移不丢数据、无空窗（守 2026-10-26 教训），
  PK 守护式重建（pg_constraint 查含 method 才动）；间隔聚合按
  (code, tp, method) 分组；method 维度索引只建在迁移块之后（先建会
  UndefinedColumn，生产首跑踩过已修）；轮次 INSERT 列清单与引擎元组
  (code, method, tp, fee, seq, *ev) 对齐守护。
  ③ API `/tp` 四端点（列表/对比/轮次/汇总）加 method 白名单参数（乱值
  回落 amount），SQL 按 method 过滤、响应回显。
  ④ 前端：搜索栏新增「定投方式」seg 组（等额定投/等份额定投，
  data-mode 钩子，静态站隐藏）——排行/统计卡/止盈点对比卡/弹窗明细跟随
  （散点/分箱/定投时机仍固定等额 20% 口径）；等额+20% 仍走旧端点零回归；
  `?mode=share` 深链接白名单校验；弹窗标题与对比卡标题显示当前口径。
  ⑤ 样本回填 `scripts/dca_share_sample.py`（过目/演示用：只按
  method='share' AND 样本 codes 范围替换，不动全量日更路径）。
  ⑥ 测试：单测 27 用例（等额≡缺省锚/恒净值≡等额/含费 (1+费率) 比例
  不变性/涨跌手算/外扣对偶/轮次可变投入/迁移语句序列与顺序守护/API
  白名单与 SQL 过滤/DCA_METHODS 钉值）+ E2E 8 用例（切换主流程/对比
  跟随/弹窗跟随/回旧端点/深链接/非法忽略/方式×止盈组合/弹窗切换保留）。
- **519 vs 924 行情对比页（2026-11-20，复刻中信证券研报「wind全A 对比
  519 与 924 行情」图为动态版）**：同一指数序列按两政策日 T（1999-05-19 /
  2024-09-24）对齐的累计涨幅双线，T-280 ~ T+1040 交易日序偏移、T 日收盘
  基线 r(n)=close(T+n)/close(T)-1；研报原图为 wind全A（付费源不可得），
  本实现取上证指数同源（唯一免费覆盖 1998 前后的全史日更口径），页面注明。
  ① 存储 `app/index_store.py`：index_daily 表（symbol+trade_date 主键
  幂等 upsert），挂 main.py 启动初始化清单（教训 3 同防）。
  ② 任务：预置「指数日更」17:30 默认启用（source=index，东财指数 K 线
  免 Cookie、家宽直连；增量 beg=最近-10 自然日，空表全史），scheduler
  新增 `_run_index_job` 依赖注入式任务（client/store/connect 假件离线测试）。
  ③ API `/api/market/519-924`：`align_lines` 纯函数对齐（空/乱序/重复/
  非正收盘/T 缺失 ValueError → 端点 status=down 降级 200），响应含
  points 两线并集窗口 + t2_progress（924 线最新交易日/日期/累计涨幅）。
  ④ 前端「519 vs 924 行情」子页（/data/market-compare）：KPI 四卡
  （924 已走 T+N/当前累计、519 同期、两线区间峰值）+ ECharts 双线
  （T 虚线 + 0% 基准 + 悬停两线日期与涨幅 + 横轴 T±40 步进刻度 +
  双 y 轴：左轴 5·19/右轴 9·24 各自量纲满幅铺展，两轴等格数且共用
  零刻度以下格数 → 网格线逐条对齐、0% 同高，阶梯步长搜索最小浪费，
  轴标签按线着色，读数各看各轴——研报原图同款）
  + 四状态与口径注明；924 线随指数日更自动延长（当前 T+521 ≈ +22.4%，
  峰值 T+391 ≈ +48.2%，对照 5·19 峰值 T+496 ≈ +102.2%）。
  ⑤ 测试：后端 29 用例（对齐纯函数 11 + 端点 3 + 端点脉冲 2 + 日更任务 4 +
  存储 5 + 脉冲叠加 4）+ E2E 4 用例（图表渲染/KPI、口径行、降级占位、
  深链刷新回归）。
  ⑥ 脉冲行情叠加（2026-11-20 追问产出：除 519 外还有哪些 924 式行情——
  全史扫描两镜头：60 日形态相关 + 5 日爆发幅度，见知识库
  sse-924-like-policy-pulse-scan.md）：/api/market/519-924 新增 episodes
  （2000 年后 5 日爆发 ≥12% 的 10 次脉冲：T 日/事件标签/专属颜色/T 后
  120 个交易日对齐点，脉冲日缺失跳过不降级）；前端以细线异色叠加在
  右轴（与 924 同轴对比），5·19/9·24 主线加粗置顶，图例点击显隐，
  右轴量纲自动纳入脉冲极值，tooltip 汇总全部线读数。
- **熊市断缴实验数据通道（2026-11-19，scratch 全市场实验产品化：熊市态
  断缴 vs 坚持定投，同基金 A/B/C/D 四条时间线配对）**：① 引擎
  `app/bear_pause.py` 纯函数模块（risk_metrics 先例）——bear_state 迟滞带
  熊市态（复权回撤 ≤-20% 进入 / 收窄 >-10% 恢复，因果口径无前视）+
  simulate_arm 四组模拟（A 坚持 / B 断缴闲置·囤现金 0 收益 / C 断缴+恢复日
  一次性补投 / D 熊市加倍·钱包差按多投入 0 收益折算同额）+ 双口径
  （止盈 20% / 无止盈躺平）+ aggregate_market 市场级配对聚合（子样本
  全体/仅断缴/末回撤三分层 × 两口径的钱包差分位与「比坚持更薄」占比，
  钱包=止盈累计回款+期末市值+囤现金）；两个校验锚转正单测（A≡
  simulate_multi(tp=0.20, gross) 逐字段；永不入熊时 B/C/D≡A）。
  ② 存储：fund_bear_pause_fund / _market / _meta 三表（fund_dip_validation
  同族离线导入通道，重跑整表替换），ensure_bear_pause_schema 挂 main.py
  启动初始化清单（教训 3 同防）。③ 导入：scripts/bear_pause_import.py
  （权益池 8 类 + alive 45 天 + ≥36 个月 = 9,576 只 ∪ 案例基金，~3 分钟；
  2026-11-18 截数：曾断缴 94.2%、断缴闲置钱包差中位 −6,959 元/81.9% 更薄、
  恢复补投基本追平 +68 元、熊市加倍 +6,354 元/68% 基金更好）。④ API：
  /api/funds/dca/pause-experiment（市场级两层分拣 market[mode][subset] +
  meta + 案例基金）+ /api/funds/dca/bear-pause/{code}（单基金四组对照，
  未参与返回 fund=null 仍 up），降级 200 约定同旧端点。⑤ 前端：
  定投止盈回测子页新增「熊市断缴实验」市场级区块（KPI 四卡 + 子样本
  分层表 + 案例基金表可点行开弹窗 + 止盈20%/无止盈口径按钮组；固定
  gross 无费不随费率/权益开关联动）+ 详情弹窗新增「断缴对照」四卡
  （这只基金上四条时间线的期末钱包/投入/年化 + 断缴月数 note，打开时
  拉一次不随弹窗 tp/fee 切换）。⑥ 测试：后端 656 绿（+11：引擎双锚/
  断缴语义/扁平键/聚合分层与 D 同额折算 + 存储 DDL/三表整表替换 +
  路由降级/形状/分拣/命中未命中）；E2E 5 个新增全绿（E2E-450 区块渲染
  / 451 口径切换 / 452 弹窗断缴对照 / 452b 未参与隐藏 / 453 接口 down
  降级），定投相关存量 E2E 47 个无回归。
- **「最近一次止盈后」当前轮统计（2026-11-19 用户需求，grilling 确认：
  全史窗口 / 未止盈显示 — / 可排序 / 表格两列）**：最近一次止盈日全仓
  赎回后重新开始定投的进行中轮次收益——上次止盈日、本轮已投入、本轮
  总收益率（市值/投入-1，净赎回口径）与本轮年化 XIRR（止盈后月投为
  投入、当前市值为回收；轮次不足 90 天留空，同窗口 MIN_SPAN_DAYS 口径）。
  ① 引擎：`_finalize_tp_state` 产当前轮四字段（last_tp/cur_invested/
  cur_profit_rate/cur_xirr），新旧引擎行键集合一致（tp=0.20≡旧引擎锚点
  测试依赖）；止盈日随费用口径位移，last_tp/收益率/年化三口径各一份、
  invested 与费用无关一份。② 存储：fund_dca_result / fund_dca_tp_result
  各 +10 列（DDL 幂等 ALTER，旧部署日更前 ensure_tp_schema 自动补列）。
  ③ API：排行两端点透出十字段（SELECT/行映射/四舍五入/ISO 日期，
  `full_cur_xirr`/`full_cur_profit_rate` 进排序白名单随费用口径切后缀）；
  summary 端点行内同附（弹窗按 tp/fee 切换取值）。④ 前端：排行表新增
  「止盈后收益率/止盈后年化」可排序两列（列显隐开关内，列头 tooltip
  标明全史口径与近10年列不可直接对比），详情弹窗新增「止盈后当前轮」
  四卡（上次止盈日/本轮已投入/止盈后收益率/止盈后年化·全史，随弹窗
  止盈点与费率口径联动，未止盈显示 —），口径 note 同步。⑤ 测试：后端
  644 绿（+24：引擎当前轮确定性构造/费用三口径/未止盈/末日止盈/短窗
  年化置空 + 存储列对齐 + API 列映射/排序白名单/summary 形状，既有
  summary/风险连接断言随列扩展更新）；E2E 130 绿（+6：E2E-444 表格两列
  nom 口径渲染 / 445 未止盈显示 — / 446 切不含费取原列 / 447 列显隐 /
  448 弹窗四卡渲染 / 449 弹窗费率切换跟随）。数据回填：部署后日更
  （回测任务）自动重算落库，无需手动回填。
- **震荡分位（2026-11-18 用户需求「找净值曲线类似余弦函数、不断上上下下的
  基金」——综合波动分位量幅度不量形态，单边大起大落也会高分）**：全史
  净值 zigzag 摆动检测（净值自极值反向变动 ≥10% 才确认极值，「确认制」
  防趋势中未确认极值计数），完整往返记一轮；**震荡原始分 = 年均规则摆动
  轮数**（完整轮数 ÷ 净值年，净值日 252 口径）**× 规则度**（同向极值间隔
  变异系数 CV 的 1/(1+CV)，间隔越均匀越像余弦）；横截面 percent_rank 得
  `fund_risk_metrics.osc_pctile`（0~1，越高越震荡），原始值
  `osc_per_year` + 规则度 `osc_regularity` 同表落库（日更 import_risk 顺带，
  DDL 三新列 + 幂等 ALTER）。**最低样本门槛 250 净值日（≈1 年）**：年化
  轮数在极短样本上会被放大成虚高分（初版曾致 0.1 年新基金以 1 轮 ÷ 0.1 年
  = 10 轮/年 霸榜，开发期自我纠正），不足者显示 —。① 落库：
  scripts/backfill_osc.py 一次性回填工具（复用日更 _load_nav/prep_window，
  已对生产库回填 22886 只有值）；osc_pctile 横截面与 risk_score 同回填
  语句重算（启动兜底/日更同事务两条路径不变）。② 排行：两端点
  `osc_per_year`/`osc_pctile` 透出（白名单可排序）+ 基金列表同款；③ 前端：
  定投排行与数据页浏览各新增「震荡分位」可排序列（列显隐开关内）、两个
  详情弹窗新增震荡分位卡（含年均 X 轮/年原始值），口径 note 同步。④ 测试：
  后端 627 绿（+5：TestZigzagOscillation 合成正弦/单调/周期悬殊/短样本四
  形态锚定 + ROW_FIELDS 对齐，排序/回填形状断言随列追加更新）；E2E 123 绿
  （+2：震荡列渲染 78% 与 sort=osc_pctile 契约）。生产验证：榜首
  025499 东方阿尔法科技智选（1.2 年、年均 5.35 轮、震荡分位 100%），详情
  净值曲线肉眼可见规律起伏。
- **综合波动分位（2026-11-18 用户需求「三指标整合出一个指标进行排名」）**：
  年化波动率/下行波动率/最大回撤三项在**全市场同类基金**中的百分位排名
  （percent_rank）等权平均，round(4) 0~1 快照列 `fund_risk_metrics.risk_score`，
  **越低越稳**（三项都偏低=波动小回撤浅；三指标缺任一按可得项平均，全缺 NULL）。
  ① 落库：日更 `import_risk` 整表替换后同事务回填（新 SQL：三列各
  `percent_rank() OVER (PARTITION BY x IS NULL ORDER BY x)` 横截面 + 等权
  均值，幂等整表重算）；启动清单 `ensure_risk_schema`/`ensure_tp_schema`
  幂等 `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` + 兜底回填——**部署即得
  历史数据**（本次已在 NAS 生产库预回填 22853/22853 只，均值 0.498 居中）。
  ② 排行：/api/funds/dca 与 /tp 两端点透出 `risk_score` 列（_LIST_COLS 尾
  追加、dict(zip) 列数对齐）、排序白名单 `_SORTABLE`/`_RM_SORTABLE` 落
  `rm.risk_score`（费用口径无关）、round4 映射；详情 navs 响应 risk 字段
  附带（_FUND_RISK_SQL + rcols 同步）。③ 前端：定投排行新「综合波动分位」
  可排序列（列显隐开关内，仅 #header 插槽写法）、两个详情弹窗风险区同名
  指标卡（全市场 hint）、口径 note 补充。④ 测试：后端 622 绿（+9：
  TestDcaRiskScore 5 例 + TestRiskScoreBackfill 4 例；TestDcaRiskJoin 列序
  断言随列追加更新、TestFundNavsRisk 行补 risk_score）；E2E 121 绿（+5：
  test_dca_risk_score——表头不重复回归/综合列渲染与 — 占位/sort=risk_score
  契约/详情卡，test_sidebar_collapse 边距 20px 两态）。真实 PG 冒烟抓出
  `round(double precision, int)` 不存在（FakeConn 形状测试不可见），已
  `::numeric` 转型并在生产库回验。
- **桌面端侧栏折叠/展开（2026-11-18 用户需求「左侧边栏可以折叠展开」）**：
  标题栏汉堡按钮统一为侧栏开关——桌面端（>820px）点击把侧栏收窄为 56px
  图标窄条（带宽度过渡动画，导航/数据源图标仍可直接点击跳转，悬停显示
  文字提示，东财 Cookie 状态点保留），再点恢复 256px 展开；折叠状态写
  localStorage（`hm-sidebar-collapsed`），刷新/重开浏览器保持。数据源 4 个
  文字条目补窄条用线性图标（展开态不显示、外观不变）；窄条样式仅在
  `@min-width: 821px` 生效，移动端（≤820px）抽屉行为不变。测试：后端
  613 绿 + E2E 116 绿（+7：test_sidebar_collapse——默认展开/切换窄条/
  窄条仍可导航/刷新记住状态/快速连点状态一致/移动端抽屉不受影响/桌面
  折叠态不破坏移动端）。
- **定投页波动指标列 + 详情弹窗指标区（2026-11-18 用户需求，与数据页同源
  同口径）**：① 统一排行表格追加波动指标五列（可服务端排序）——年化波动率/
  下行波动率/最大回撤/夏普·近1年 + 波动率分位，加入列显示过滤 MultiSelect
  （默认全显），数据 LEFT JOIN fund_risk_metrics（日更快照，无指标行 —）；
  排序白名单新增六键落 rm 表（费用口径无关，同 scale_yi；白名单外回落
  w10_xirr 防注入），止盈点切换的 /api/funds/dca 与 /api/funds/dca/tp 两端点
  同步透出。② 「详情」弹窗新增风险指标卡排——近1年五指标卡（含当前 60 日
  滚动波动率及分位）+ 口径 note，数据复用弹窗已有的 navs 请求响应 risk 字段
  （零后端改动；静态快照模式不含 risk，显示待生成占位）。③ 排行脚注补波动
  口径说明（与回测口径独立的声明）。测试：后端 613 绿（+5：TestDcaRiskJoin
  两端点 JOIN/列对齐/rm 排序映射与防注入/fee 无关/round4 覆盖 + 既有时机列
  断言随列序更新）+ E2E 109 绿（+3：E2E-440 列渲染与 — 占位 / E2E-441
  sort=vol_1y 契约 / E2E-442 弹窗风险卡）。④ 顺手的日更内存优化：
  `run_full_backtest_tp` 结果组装完即释放 NAV DataFrame（del nav + gc，
  ~1.2GB）——返回值 pickle 传回父进程时 buffer 与结果集同时在内存，缓解
  子进程 RSS 峰值（背景见 Fixed 的 run 122 诊断）。

### Fixed
- **设置页/全站 502——frontend nginx 缓存 backend 旧 IP（2026-11-25 线上
  事故，任务独立 worker 后首例）**：nginx `proxy_pass http://backend:8000`
  静态主机名在启动时一次性解析并永久缓存；2026-11-25 凌晨补部署单独重建
  backend 容器（新 IP）后，frontend 未同批重建，nginx 仍指旧 IP → /api
  与 healthz 全量 502，设置页报「设置数据不可用：Unexpected token '<'」
  （响应是 nginx 502 HTML）。**根因是架构解耦的伴生缺口**：旧全量部署时代
  backend 总与 frontend 同批重建、DNS 永远新鲜；拆分后补部署可只重建
  backend——静态解析的缓存从此必然过期。修复：nginx.conf 改 **变量
  proxy_pass + Docker 内嵌 DNS resolver（127.0.0.11，valid=10s）**——
  运行时解析，backend 重建后 ≤10s 自动跟上，frontend 生命周期与 backend
  彻底无关。临时恢复走 nas-ops 强制重建 frontend（09:33 恢复）；临时
  操作暴露的运维缺口顺带修：nas-ops 作业此前从未演练过（manual job 需
  流水线到达 deploy 阶段才可 play）。诊断依据：容器内自探 backend
  `localhost:8000/api/infra` 健康（PG up）而 nginx 502，frontend 重建
  即愈——三层排障定位到转发层而非服务层。
- **指数日更东财被风控 → 新浪指数日线兜底（2026-11-24，519 vs 924 页 924 线
  停更修复）**：「指数日更」任务 11-23 起 `push2his.eastmoney.com` 对 NAS
  家宽 IP 风控（RemoteProtocolError 传输层重试用尽，与东财 Cookie 验证失败
  同源），当日 crawl_run 失败 aborted、`index_daily` 停在 11-20，519 vs 924
  页 924 线与金融危机史页双双停更。修复：`_run_index_job` 逐指数失败后落
  **新浪指数日线兜底**（`SinaClient.fetch_index_daily`——akshare
  `stock_zh_index_daily` kjs 全史接口，与股票同族、新浪站独立未被风控；
  `index_df_to_rows` 股→手 //100 与东财口径逐位对拍相等、amount 恒 0 表列
  兜底、衍生字段 None 占位 12 元组同布局），双源皆败才记 failures；东财
  正常时兜底懒建零开销、行为逐位不变。增量 beg 同段复用，部署后下一次运行
  自动补齐缺口日。+11 单测（800 总：兜底成功/双败/东财健康零调用/逐指数
  隔离、转换器布局与股→手对拍锚、兜底通道成功/失败/限速通道）。
- **部署空窗降级（2026-11-19 线上事故）**：多阈值表迁移 `ensure_tp_schema`
  此前只在日更回测任务里跑——「最近一次止盈后」新代码 SELECT 新列部署后、
  当日日更前生产 `/api/funds/dca*` 整页 down（UndefinedColumn，与
  2026-10-26 基金表漏初始化同根，教训3）。修复：`ensure_tp_schema` 加入
  启动初始化清单（幂等补列，部署即生效）；线上当即用容器内同款幂等迁移
  手动补列恢复（total 15450 行 up）。守护测试
  `test_startup_inits_tp_tables`（断言启动 DDL 含
  `ALTER TABLE fund_dca_tp_result ADD COLUMN IF NOT EXISTS full_cur_xirr`）。

### Added
- **基金波动率指标列 + 详情页指标区（2026-11-17 用户需求「评判波动率的
  指标列」）**：① 数据页「基金净值浏览」表格新增五个波动指标列（可服务端
  排序）——年化波动率/下行波动率/最大回撤/夏普·近1年 + 波动率分位，数据
  来自新表 `fund_risk_metrics`（日更快照，无指标行显示 —）。② 基金详情页
  新增风险指标区：近1年五指标卡（含当前 60 日滚动波动率及其全史分位）+
  近1年/近3年/近5年/全史四窗口对照表 + 口径 note（无快照显示「待生成」
  占位）。③ 指标口径：日收益率取复权日增长率（分红再投）、年化系数 √252
  （与回测 sharpe 同源）、无风险利率 0；窗口按净值日个数（1y=250/3y=750/
  5y=1250/all=全史），样本不足该窗口为 —；分位 = 当前 60 日滚动波动率在
  该基金自身全史滚动序列中的百分位（越低越平静）。④ 计算挂进「定投回测
  日更」管线：新增 `app/risk_metrics.py` 纯函数模块，`run_full_backtest_tp`
  单次 groupby 双产出时机行+风险行（风险行不限在市），`import_risk`
  DELETE+INSERT 整表替换，启动清单兜底建表。⑤ `/api/funds` 新增
  sort/order 参数（白名单 vol_1y/vol_down_1y/mdd_1y/sharpe_1y/vol_pctile，
  白名单外回落 code，恒 NULLS LAST + code 稳定序），分页段 LEFT JOIN
  指标表；`/api/funds/{code}/navs` 响应附带 risk 快照（缺表/缺行降级
  None）。测试：后端 608 绿（+26：risk_metrics 手算锚定 14 例、
  run_full_backtest_tp 编排 2 例、browse 列表 JOIN/排序白名单/navs risk
  透传与缺表降级 10 例）+ E2E 114 绿（+4：E2E-317 列渲染与 — 占位 /
  E2E-318 sort 参数 / E2E-319 详情指标区 / E2E-320 占位）。

### Changed
- **波动指标全史口径（2026-11-18 用户需求「不要只统计一年，要统计整个
  历史」）**：风险/波动指标的展示与综合分位由**近1年**窗口切换为**全史**
  窗口（rm 表 `*_all` 列，管线本就四窗口并算，本次仅换取数口径）。① 排行
  表格：定投页排行 + 数据页基金浏览的年化波动率/下行波动率/最大回撤/夏普
  四列改用全史值（列名不变、tooltip 标注全史），排序键同步
  `sort=vol_all/vol_down_all/mdd_all/sharpe_all`（两端点与基金列表白名单
  落 rm 表，round4/行键同步）；② 综合波动分位 `risk_score` 回填 SQL 改用
  全史三指标横截面 percent_rank——**覆盖面扩大**：全史窗口仅要求 ≥20 个
  收益样本（1y 要 250），生产库重算后新覆盖 3297 只运作不足 1 年的基金
  （26150/26150 全部评分，均值 0.498 居中）；③ 详情弹窗（定投页 + 数据页
  基金详情）指标卡 hint「近1年」→「全史」，**定投页详情新增窗口对照表**
  （近1/3/5年/全史四行，与数据页详情对齐），口径 note 同步标注变更。
  ④ 测试：后端 622 绿、E2E 121 绿——既有断言随口径更新（排序契约
  vol_1y→vol_all、详情卡数值、弹窗双表 tr 计数、navs risk mock 修复重复
  vol_all 键恢复 1y 键供对照表），test_risk_metrics（纯计算层）与 navs
  risk 全列透传不受影响（近1年等窗口数据仍随详情返回）。vol_pctile（当前
  60 日滚动 vs 自身全史）语义不变。
- **定投页筛选面板重排（2026-11-17 用户反馈「筛选区显乱」）**：原「整条
  大盒子搜索条 + 悬空口径按钮 + 独立区间筛选框」三块分组逻辑不一，重排为
  一个面板三行分组——行1 搜索与基础筛选（搜索框自带描边+focus 主蓝，
  年限/规模改「运作 ≥ N 年 / 规模 ≥ N 亿」前缀语义并去掉冗余占位符，
  列显示过滤右置）· 行2 口径切换带小标签（止盈点/基金类型/费用口径）·
  行3 区间筛选内嵌浅灰区块；行间独立 flex 窄屏各自换行不散架。顺带修
  PrimeVue 运行时主题注入盖掉 `.browse-input` 透明边框导致的「盒中盒」
  描边残留（三连类提高权重压回）。E2E 选择器契约不变（.funds-search/
  .timing-filter 类保留），103 例全绿。

- **定投页表格合并 + 列显示过滤 + 回撤桶筛选移除（2026-11-17 用户三项需求）**：
  ① 「定投时机」表与止盈排行表合并为一张统一表格——时机列（当前回撤/
  距前高，可服务端排序）由后端排行两端点（/api/funds/dca 与 /api/funds/dca/tp）
  LEFT JOIN fund_dip_timing 提供（行内附 dd_current/days_since_peak/dip_band，
  非在市基金为 NULL），原独立时机区块删除，五维度区间筛选面板迁至统一表格
  上方直接生效；timing 端点保留 API 兼容（前端不再调用）。② 新增列显示
  过滤：搜索栏 MultiSelect 勾选显隐列（类型/当前回撤/距前高/运作年限/规模/
  止盈间隔/止盈次数/总收益率/年化·近10年/年化·全史/回测区间，代码/名称/
  操作恒显，默认全显，纯客户端裁剪不影响服务端分页排序）。③ 回撤桶筛选
  按钮组（甜蜜点/-20~-25%/-30%+ 警戒/全部）删除——与区间筛选的当前回撤
  维度重复，保留区间筛选；URL tband 参数移除。测试：后端 582 绿（排行端点
  补 JOIN/时机列/区间筛选 SQL 形状与路由用例）+ E2E 103 绿
  （E2E-435~437 改写为合并表格用例：时机列渲染与 dd_current 排序、
  区间筛选作用于统一表格、列显隐切换）。

- **定投页体验三处调整（2026-11-17 截图反馈）**：① 定投时机「区间筛选」
  面板改为常显——去掉折叠按钮（展开/收起多余操作），"清除筛选"与
  "筛选已生效 · N 只"提示并入面板头；② 修复筛选面板冲出页面：固定五列
  网格被 InputNumber 默认 min-content 宽度撑破（auto-fit 之前列宽不可
  收缩），改响应式 `auto-fit` 网格（窄屏自动换行）+ 输入框 `min-width:0`
  /内部 input `width:100%` 可收缩；③ 三维散点区块从定投页顶部移至末尾
  （排行表之后、弹窗之前）——页面叙事顺序调整为指标卡 → 止盈点对比 →
  定投时机 → 起点条件回测 → 排行搜索 → 三维散点。测试：后端 571 绿 +
  E2E 27 绿（E2E-438 改为断言面板免点击直接可见可输入）。

### Added
- **定投时机区块：规模列 + 五维度区间筛选**：表格新增「规模(亿)」列
  （运作年限列后，可排序）；「区间筛选」按钮展开五组"最短~最长"区间
  输入——运作年限（年）/ 止盈间隔（天）/ 年化 / 当前回撤（%，正数幅度，
  后端取负与 dd_current 比较）/ 总收益率——应用后服务端过滤（参数化
  BETWEEN/>=/<=，部分筛选只生成单边条件；分页表格客户端筛当前页无意义），
  清除一键还原，显示"筛选已生效 · N 只"。timing 端点新增 10 个可选
  数值参数（age/gap/xirr/dd/pr × min/max）。测试：后端 571 绿（+2 例
  筛选 SQL 条件与参数化断言，含 dd 取负与部分筛选单边条件）+ E2E 104 绿
  （规模列渲染 / E2E-438 筛选交互与请求参数断言）。

### Fixed
- **定投详情弹窗四边边距统一（2026-11-18 用户反馈「弹窗四边距统一大小，
  左右两边太空」）**：每次止盈明细弹窗由固定 1000px 宽改为视口自适应
  `100vw-10vh × 90vh`——PrimeVue 弹窗在遮罩内居中且高度上限 90%（=90vh，
  上下边距 5vh），宽度跟随取 100vw-10vh 使左右边距同为 5vh，四边严格等距
  （1920×1080 下由 1000×902、左右各空 460px 变为 1812×972 铺满）。高度钉
  90vh 后内容不足部分由净值曲线区弹性吸收（.dca-rounds-body flex column，
  各区块 flex-shrink:0、图表 flex:1 min-height 300px；内容超出照常滚动），
  并补窗口 resize 时图表跟随重排；止盈线/费率两段按钮组内包一层
  .dca-rounds-segrow 保持同行（flex column 会把 inline-flex 子项块化换行，
  实测发现即修）。E2E-443 守护：四边 gap 与 5vh 误差 ≤2px + 两段按钮组
  同行（test_fund_dca_page::TestFundDcaPage::test_dialog_uniform_margins）。
- **定投页波动列表头文字双重渲染（2026-11-18 用户报告「同样的文字显示
  两次」）**：五个波动列 `<Column>` 同时带 `header="X"` 属性与 `#header`
  插槽，PrimeVue 两者都渲染（数据页只写插槽故正常）。去掉冗余属性、
  文字只留插槽并留注释防再犯；E2E 回归断言各表头文字只出现一次
  （test_dca_risk_score::TestHeaderNotDuplicated）。
- **内容区左右边距过宽（2026-11-18 用户反馈，侧栏折叠后更明显）**：
  `--content-pad` 左右 40px → 20px，折叠/展开两态一致；
  test_sidebar_collapse::TestContentSidePadding 两态断言守护。
- **昨晚（11-17）23:00 日更 run 122 失败诊断（环境性，非业务代码缺陷）**：
  run 122 跑 72 分钟后崩于 `ValueError: too many values to unpack (expected
  6, got 7)`——父进程以旧代码解包 6 元组、spawn 子进程从磁盘读到新代码
  （21bfbc45）返回 7 元组；且 03:01 的 run 124 由旧代码完整跑通但未写风险
  行（computed_at 停留在人工回填时刻）。两条证据共同指向 **NAS 上残留旧
  镜像 backend 容器在并行扫描调度**（`up -d --remove-orphans` 只清同
  project 孤儿，异 project 名旧容器清不到）。处置：① 代码侧无缺陷（唯一
  调用/解包点 7 元组一致，离线测试锁定）；② 顺手的峰值缓解见 Added ④；
  ③ 待 NAS 侧清理旧容器（运维行动项，详 bugs.md 台账）。
- **定投日更 NameError 崩溃修复（随波动指标接入发现）**：`run_full_backtest_tp`
  的时机行块被置于 `alive_by_code`/`all_end` 定义之前——引用未定义变量
  NameError 使日更回测任务整轮崩溃（9b181f39 引入时机视图时块位置插错），
  排行/时机表当日快照停止刷新。修复：alive/截止日计算移至时机行循环之前；
  顺带时机行与风险行合并为一次 groupby 遍历。测试：后端 608 绿
  （run_full_backtest_tp 全函数离线用例锁死顺序：7 元组返回、风险行产出、
  非在市基金时机行过滤）。
- **运作年限排序失效修复**：定投时机与排行两端点的排序白名单漏
  full_start/age_years（运作年限列 field/sortField），点击列头被静默回落
  年化排序（年限列顺序"乱"——实为年化升序行序）。修复后两种事件值均
  映射 `ORDER BY r.full_start`；排行端点 age_years 别名同源一并修掉。
  测试：后端 570 绿（+1 例排序别名两端点锚定）+ E2E 102 绿（E2E-436 补
  运作年限列头排序断言）。

### Added
- **「起点条件回测」区块（不同起点开始定投的结果差异，假设验证统计上页）**：
  数据源 scratch/dip_validation.py 扩展（samples 新增起点年份维度）落库新表
  `fund_dip_validation`（60 行：三组对照 SYS/NODIP/DIP + 深回撤深度桶
  20-25/25-30/30+ + SYS 起点年份 2002~2025，× 15%/20% 两档止盈线；整表
  替换写入 `import_dip_validation`，重跑后刷新）。新端点
  `/api/funds/dca/dip-report`（全表读出按 grp+bucket 形态分拣 groups/
  buckets/years 三段，降级 200 约定）。定投页新区块（定投时机下方）：
  三段统计表（起点位置三组对照 / 深度梯度 / 起点年份），每行样本数、首轮
  止盈天数分位、3 年内成功率、首轮年化分位（无费口径，静态快照，重跑
  刷新，不随页面口径变化，静态模式隐藏）。核心数字（20% 线）：随机基线
  650 天/58.8%/28.6%，非深回撤 797/48.8%/22.6%，深回撤 738/58.7%/25.6%；
  深度梯度 -25~-30% 甜蜜点 582/63.2%/32.0%、-30%+ 866/55.9%/21.4%。
  测试：后端 568 绿（+5 例：验证表存储/端点降级/维度分拣）+ E2E 102 绿
  （E2E-437 区块渲染）。落库过程 4 轮脚本坑全部检查点机制兜底（键名映射/
  Path 导入/桶名未规范化——最后从 samples pickle 缓存秒级恢复）。
- **「定投时机」视图（当前回撤桶 × 历史止盈素质，回答"现在开始定投谁在最好位置"）**：- **「定投时机」视图（当前回撤桶 × 历史止盈素质，回答"现在开始定投谁在最好位置"）**：
  依据同日完成的假设验证（权益池 10,851 只、98 万起点历史模拟，见知识库
  dip-timing-validation）——从 -25%~-30% 回撤开始定投首轮止盈最快/成功率与
  年化最高（20% 线：582 天/63.2%/32.0% vs 随机基线 650 天/58.8%/28.6%），
  >30% 超深回撤群反而变差（起不来风险）。实现：引擎 `compute_dip_timing`
  纯函数（复权口径当前回撤/距前高/回撤桶 none/20-25/25-30/30+）→ 日更
  顺带写新表 `fund_dip_timing`（调度器同事务）→ 新端点
  `/api/funds/dca/timing`（JOIN 时机表 × fund_dca_tp_result 素质字段，
  band/tp/fee/equity/排序白名单，降级 200 约定）→ 定投页新区块（默认甜蜜点
  桶，band 按钮组，素质列随页面止盈点+费率口径，服务端排序分页，详情复用
  止盈明细弹窗，URL tband 参数，静态模式隐藏）。timing 表已手动首填
  （26,498 只 alive：甜蜜点 1,720 / 30%+ 警戒 7,872 / none 14,945），今晚起
  日更自动刷新。测试：后端 563 绿（+10 例：纯函数桶边界/存储/端点）+ E2E
  101 绿（E2E-435 默认甜蜜点渲染 / E2E-436 桶切换+排序+详情复用；顺带修复
  timing 素质字段排序列前缀误挂 timing 表的产品 bug——单测加强为
  `ORDER BY r.` 前缀断言）。
- **止盈明细弹窗移除常驻统计口径说明文字**- **运作年限两处显示**：定投时机表格新增「运作年限」列（距前高列后，
  按 full_start 服务端排序）；止盈明细弹窗 header 尾缀「（运作 X 年）」
  （summary 数据加载后回填）。timing/summary 两端点补 full_start 并服务端
  计算 age_years（口径同排行端点：参考日=数据集最新净值日）。测试：后端
  569 绿（+1 例 summary full_start，timing/summary 既有单测断言同步补齐）+
  E2E 102 绿（E2E-435 年限列断言 / E2E-427 弹窗 header 断言）。
- **止盈明细弹窗移除常驻统计口径说明文字**：弹窗顶部直接呈现止盈点/费率
  两组切换按钮（口径状态以按钮 active 表达），不再显示「统计口径：近 10 年
  窗口 · 止盈线 X% · 费用口径……」整段常驻文字；E2E-427/431 的文字断言
  同步迁移为按钮 active 状态断言（语义等价）。

### Changed
- **止盈明细弹窗：费率口径切换 + 总收益率/年化卡**：① 弹窗内新增费率口径
  按钮组（不含费/含费·申购一折/含费·申购名义，初始随页面口径）——弹窗局部
  状态，轮次表/费用字段/图上全档位止盈点按新口径重拉（份额折损使轮次位移），
  不波及页面费率开关；② 统计卡 4→6 张，新增「总收益率·近10年」「年化 XIRR·
  近10年」——数据源为新端点 `/api/funds/dca/tp/{code}/summary`（单基金全阈值
  汇总，每阈值一行恒带三口径字段，前端按弹窗费率取列、切口径/档位零重拉；
  新增 fetch_dca_tp_summary + 2 例单测：降级形状/SQL 形状与行映射）。
  测试：后端 553 绿 + E2E 99 绿（新增 E2E-433 卡值随档位+费率切换 /
  E2E-434 弹窗费率局部独立性）。- **止盈明细弹窗增强：弹窗内档位切换 + 全档位止盈点彩色叠加**：① 弹窗副标题下
  新增 5%~40% 按钮组（初始跟随页面当前阈值），切换后弹窗内统计卡/轮次表/图上
  高亮跟随——**弹窗局部状态**，不波及页面排行阈值；② 净值曲线同时叠加全部有
  轮次档位的止盈三角（Okabe-Ito 色盲安全色板按档位着色：5% 橙/10% 天蓝/15% 绿/
  20% 朱红/25% 粉/30% 蓝/35% 灰/40% 黑），当前查看档位实心放大、其余淡显，
  图例按档位显示，悬停展示「档位 · 第 N 次止盈/日期/收益率/距上次」。
  后端零改动（各档 tp_nav 已在轮次表，前端 8 并发取全档位）；静态冻结站自动
  回落单档。新增 `window.__dcaRoundsChart` E2E 钩子。测试：E2E 97 绿
  （新增 E2E-431 弹窗切换与页面级独立性 / E2E-432 多档位 series 与异色断言；
  顺带修正 E2E-427 过时断言「最后一个 rounds 请求」→「存在当前档位请求」、
  mock navs 补止盈日）。- **多止盈点市场级回测对比（5%~40% 八档，「哪个止盈点更好」有数可查）**：
  grilling 定案（2026-11-15）——市场级对比而非逐基金寻优（全史挑最优阈值
  是曲线拟合）；主判定指标为**年化 XIRR（资金加权）**，总收益率保留展示
  列（总收益率跨阈值不可比，系统性偏向高阈值/拿得久）；对比统计口径为
  **权益类+商品池**（权益 8 类白名单 + QDII-商品/商品；债基货基波动小到
  任何阈值都难触发，进平均会稀释阈值间差异），回测本身仍跑全市场。
  数据链路：`dca_backtest.simulate_multi` 单遍多阈值状态机（每档独立
  状态机、月度买入/日频触发线与单档 `simulate` 完全同逻辑，tp=0.20 档
  与旧引擎**逐字段一致**——单测锚定，旧表由该档派生）；日更入口换为
  `run_full_backtest_tp`（PG 拉数一次 → 八档同扫 → 同事务双写旧表
  + 新表 `fund_dca_tp_result / fund_dca_tp_rounds / fund_dca_tp_meta`
  （与旧表同构 + tp 维度、完全隔离，静态站冻结定案下旧导出代码零改动）；
  八档独立状态机总计算量 ≈ 单阈值日更 ×6——本机 16 核单进程实测计算
  55 分钟 + 写库 146s（1.13M 轮次行），NAS 夜窗 23:00 起跑预留 2.5-3.5h）。
  上线前生产库实测：派生旧口径 vs 生产旧表 26,622 行 × 33 列逐字段零差异、
  20% 档轮次 102,797 行与 fund_dca_rounds 精确一致（双口径交叉验证）。API 三端点（降级约定同旧，
  白名单外回落 0.2）：`/api/funds/dca/tp`（排行切换，行结构同旧端点 +
  tp 列）、`/api/funds/dca/tp/compare`（八档聚合：中位/均值年化、正收益
  占比、止盈成功率、平均轮次与间隔，w10+全史双窗口）、
  `/api/funds/dca/tp/{code}/rounds`（单基金单阈值轮次明细）。
  前端：搜索栏止盈点按钮组（默认 20% 走旧端点零回归；切换后排行/统计卡/
  弹窗明细跟随阈值）+「止盈点对比」区块（八档表格 + 手写 SVG 中位年化
  折线，点击行/圆点切换排行阈值；散点/分箱固定 20% 口径并有说明）；
  弹窗副标题/空态文案动态跟随阈值；URL 同步 `tp` 参数。静态模式整体
  隐藏新功能（冻结站点无多阈值数据）。测试：后端 549 全绿（新增 23 例：
  simulate_multi≡simulate 等价、tp=0.20≡旧引擎一致、六新表 SQL 形状、
  三端点降级/白名单回落）+ E2E 95（新增 E2E-424~430 七例：切换主流程/
  对比区块/行点切换/弹窗跟随/回默认走旧端点/深链接/费率联动；顺带修复
  深链接 `tp` 参数被 parseRoute 守卫丢弃的产品 bug）。
- **静态站冻结（只停推送、代码保留）**：多阈值数据仅入数据库与 App 页面；
  本机 cron 的 `publish_snapshot.sh` 日更推送已注释停用（crontab 内注
  明冻结缘由），Pages/zai.site 冻结在最后快照（页面自带数据日期自标注）；
  `pages_export`/`pages_publish` 及其测试原样保留，旧表日更照写，静态
  通道随时可复活。NAS 侧调度器 `PAGES_REPO_URL` 待 SSH 解封后核销
  （若已配置需从 NAS `.env` 去除）。
- **定投排行新增「仅权益类 / 全市场」筛选（默认仅权益类）**：搜索栏与散点区
  各有开关，排行/统计卡/散点/分箱全联动（与费率口径开关同模式），URL 同步
  `equity` 参数、深链接可还原。权益类口径（2026-11-15 确认）= 股票型 /
  混合型-偏股 / 混合型-灵活 / 混合型-平衡 / 指数型-股票 / 指数型-海外股票 /
  QDII-普通股票 / QDII-混合偏股 共 8 类（后端 `EQUITY_TYPES` 白名单，
  `fund_type = ANY` 参数化过滤；债券/FOF/货币/偏债/商品/REITs 不在内）。
  数据链路：`/api/funds/dca` 与 `/api/funds/dca/scatter` 新增 `equity` 参数
  （列表/count/stats/散点/分箱同步过滤，响应回显 `equity`，true/1 之外
  一律按全市场处理）；回测快照无需重跑（查询期过滤）。静态站快照恒导
  全市场（`pages_export` 显式 `equity=False`），前端静态模式按行内
  `fund_type` 客户端过滤、散点分箱 JS 重算（与后端 `compute_bands` 同口径）。
  测试：后端 526 全绿（新增 TestDcaEquity 12 例 + 导出全市场断言 1 例）+
  E2E 88（新增 E2E-419~423 五例：默认态/切换/深链接/口径共存/散点联动）。
- **定投排行表格支持费率口径切换**：此前费率口径（不含费 / 含费·申购一折 /
  含费·申购名义）只作用于散点图与止盈明细弹窗，排行榜表格与统计卡永远显示
  不含费口径。现在排行/统计卡/散点/详情共用同一 `dcaFeeMode` 开关（搜索栏
  与散点区各有按钮组，默认含费·申购名义），表格五个口径相关列（止盈次数 /
  止盈间隔 / 总收益率 / 年化·近10年 / 年化·全史）与 7 张统计卡随口径切换。
  数据链路：回测新入库 `w10/full_rounds_disc/nom` 与 `w10/full_profit_rate_disc/nom`
  8 列（disc/nom 场景此前已算出但被丢弃）、`gap_avg_days_disc/nom` 2 列由轮次表
  按口径聚合（`_APPLY_GAP` 扩为 FILTER 三口径）；`/api/funds/dca` 新增 `fee`
  参数（白名单外回落 gross）——SELECT 恒带三口径字段、fee 只切换 ORDER BY 与
  统计列（含费排序按当口径年化），响应回显 `fee`；静态快照 `dca.json` 行自动
  携带全部口径字段，前端客户端切换零请求。旧行结构向后兼容：后缀字段缺失时
  前端回落原字段展示（旧静态快照不重导也不出现空列）。测试：后端 513 全绿
  （新增 TestDcaListFee 7 例 + 回测行字段 2 例 + 三口径 gap 聚合断言）+
  E2E 83（新增 E2E-418 排行口径切换）。

### Changed
- **止盈明细弹窗净值曲线全量可用（静态站 + 无止盈基金两个缺口补齐）**：
  ① 从未止盈的基金弹窗也渲染复权净值折线——此前曲线仅在存在止盈轮次时
  绘制，无止盈基金只见「没有止盈记录」空态；现在曲线照常绘制（无止盈点
  与图例），空态文案与曲线说明并存。② 静态站（GitHub Pages / zai.site）
  明细弹窗补齐净值曲线——此前静态模式无净值数据、曲线一律隐藏；新增
  `pages_export.export_navs` 按基金导出近 10 年复权净值折线
  （`site-data/funds/dca/navs/{code}.json`，26,619 只；日期存窗口首日
  天偏移、净值存 ×1e4 整数压缩体积，降采样 ~300 点并保底含全部止盈日
  与轮次止盈点精确对齐，单文件 ~4KB），日更导出顺带执行（全量 +7.5
  分钟），前端静态模式读快照、动态模式读 `/api/funds/{code}/navs`，
  统一为「数据到齐即渲染、无净值不成线才隐藏」。曲线口径与回测一致
  （pct_chg 分红再投、窗口起点=1）；静态 rounds 取文件 404 或 200 非
  JSON（本地 vite preview 的 SPA 回退页）统一按「无文件=从未止盈」处理。
  测试：后端 503 + E2E 82 全绿（新增 E2E-417：无止盈基金弹窗仍渲染曲线）。

### Added
- **定投回测日更定时任务（纯代码，无 agent 介入）**：回测计算核心从
  scripts/fund_dca_backtest.py 迁入 backend/app/dca_backtest.py（脚本与
  调度器共用同一实现，脚本变薄 CSV 驱动）；调度器执行器新增 backtest
  分支——子进程全量重算 2.6 万只（spawn 隔离，纯 CPU 不占 API 进程，
  约 20-30 分钟）→ 事务直写 fund_dca_result/fund_dca_rounds → crawl_run
  记录（start/finish 含异常落档）。预置任务「定投回测日更」
  （backtest/daily，23:00，**默认启用**——串行队列天然排在基金净值日更
  21:00 之后；净值爬取失败时按最新可得数据运行并在日志告警，次日自愈；
  中途 kill 无脏数据，次日计划照常）。规模数据首次落 PG：新增 fund_scale
  表（scripts/data/fund_scale.csv 经 `python -m app.dca_backtest
  --import-scale` 一次性导入 27,599 行，日更回测改从 PG 读规模，
  后端容器不再依赖 scripts/data）。tasks_api 白名单扩展 backtest/daily，
  任务页补来源标签与风险说明。测试：编排（alive/三口径轮次）1 例 +
  全量回归 500 后端 + 81 E2E；脚本子集回归（规模≥500亿：11 只/73 轮）。

- **GitHub Pages 静态快照站（定投止盈回测独立页面）**：https://codefuckee.github.io/honey-money/ 。
  前端新增静态模式（VITE_STATIC=1 构建）：排行全量行一次加载、搜索/年限/
  规模过滤与排序分页全部客户端化，统计卡按同语义重算（跟随 alive/age/scale
  不随搜索词）；散点按口径映射静态文件，每轮明细取单基金三口径合并 JSON
  （无文件=从未止盈），净值曲线与 URL 同步在静态模式停用（Pages 子路径
  防刷新 404），导航仅保留回测页并显示快照日期。新增
  scripts/export_static_api.py（有库环境导出排行/散点/三口径轮次到
  site-data/，13,274 个文件 ~72MB）与 .github/workflows/pages.yml
  （VITE_BASE 子路径构建 + 注入数据 + deploy-pages）。

- **回测详情下钻：每轮止盈明细增强 + 排行「详情」按钮 + 分箱格点击基金清单**：
  ① 轮次事件从 4 字段扩到 9 字段（+止盈日复权净值/本轮投入/申购费/赎回费/
  本轮净收益），三场景轮次全量入库（102,851 轮 = gross 35,136 / disc
  34,882 / nom 32,833；含费口径触发略晚、轮数略少属预期），轮次表检测到
  v1 结构（无 fee 列）自动弃表重建；② 排行表新增「详情」按钮（点行打开
  保留），弹窗新增四张汇总卡（轮数/累计投入/累计净收益/费用合计）与
  11 列明细（止盈净值/费用/逐轮累计净收益），费用口径跟随页面三档切换；
  ③ 均值/中位分箱格可点击——弹出格内基金清单（client 端过滤散点点集，
  与服务端分箱同界，无新增请求），清单内可再下钻该基金止盈明细。
  测试：脚本 round_events 字段 2、store 解析/迁移/gross 聚合锚点、
  API fee 参数与 totals 3、E2E 详情按钮/弹窗新列/格点击下钻 3。

- **定投止盈回测纳入申赎费用（三口径建模）**：原口径忽略申赎费用、年化偏乐观。
  现按基金类型 + A/C 类估典型费率档：申购费外扣法（按买入折份额，A 类
  权益 1.5%/债券 0.8%，C 类与货币 0），赎回费按每笔份额持有天数套阶梯
  （权益类 <7 天 1.5%、7 天~1 年 0.5%、1~2 年 0.25%、之后免；债券与 C 类
  7 天后免）；管理/托管/销售服务费已在净值内不重复计。回测跑三场景——
  gross 不含费（原口径）/ disc 申购一折 / nom 申购名义（赎回费一致不折扣），
  CSV/结果表新增 4 列（*_xirr_disc / *_xirr_nom 双窗口）。散点接口
  /api/funds/dca/scatter 增加 fee 参数（白名单外回落 nom），前端三维散点
  区块新增三档口径切换（默认含费·申购名义——保守上界，用户指定），结论卡
  徽标与口径说明同步；分箱统计拆均值/中位双表（中位不受极端值拉扯，
  各自独立 ≥300 样本最优格高亮，随口径联动）；
  切换带「重算中」加载提示与迟到响应竞态守卫（seq 序号，只采纳最后一次
  切换的结果）。全市场 26528 只已按新口径重跑入库：年化拖累一折中位
  0.05pp、名义中位 0.22pp，含费与不含费排序相关性 0.996（定性结论不变）。
  单测 20 例（费用管线/外扣法/阶梯边界/惩罚性赎回费/XIRR 排序与闭式解/
  货币类三口径一致等）+ store 导入 2 例 + scatter fee 参数 4 例 + E2E-413
  口径切换 1 例。

### Changed
- **定投止盈回测页「结论」区块重排**：原整段长句结论（①②③ 嵌在
  250+ 字散文里）信息密度过高、分箱表右侧大片留白。改为左右双栏——
  左侧结论卡结构化为三条数据条（年限维度 / 规模维度 / ★组合最优格，
  标签+大号数值+一句注解，正负年化红涨绿跌着色、样本口径收进徽标），
  最优格用绿色底与矩阵表高亮格呼应；右侧分箱矩阵表自带标题徽标
  （格内=基金数/平均年化），宽屏并排、窄屏自动堆叠；口径说明统一沉底。
  矩阵与止盈明细里的涨跌 span（chg-up/chg-down 类原有无色定义）在
  .dca-matrix 作用域内补红涨绿跌配色。E2E-411 断言文案全部保留，全绿。

### Fixed
- **基金页过滤控件显示异常**：两个长文案切换按钮在搜索栏（主题钉死
  480px 宽）里被挤压竖排三行且超框。重设计为短标签胶囊筛选 chip（状态
  用圆点+配色、aria-pressed、禁换行），基金页搜索栏宽度放开自适应换行；
  顺带修退市下拉空白框（空串值被 PrimeVue 当未选择渲染 \xa0，股票页
  同款同样中招——补 placeholder）。

### Added
- **止盈明细弹窗新增「净值曲线 + 止盈卖点标注」**：点行弹窗顶部绘制复权净值
  曲线（与回测同口径：pct_chg 链乘、分红再投、窗口起点=1），每轮止盈以
  红色三角钉在卖出位置，悬停看该轮间隔/收益率；数据复用
  /api/funds/{code}/navs（近 2600 净值日，覆盖 10 年窗口），轮次与净值
  两路请求到齐任一后即渲染（watch 兜底防竞态）。踩坑：ScatterChart /
  LegendComponent 未注册进 echarts.use → **散点系列与图例静默消失**
  （无报错，custom series 坐标系坑的姊妹篇——import ≠ 注册，echarts
  静默丢弃未注册系列/组件）。E2E 弹窗用例补净值 mock + canvas 断言。

- **每次止盈的时间间隔（明细 + 汇总）**：回测引擎记录每轮止盈事件
  （止盈日/距上次止盈/本轮持有/实际收益率含跳空越过），全市场 35,136 轮
  入 fund_dca_rounds 表（随 app.dca_store 导入刷新 + 聚合列
  gap_avg/min/max_days 回填 fund_dca_result）；排行表新增「止盈间隔」列
  （≈N 月/次，可排序），点任意行弹窗展示该基金每轮止盈明细
  （/api/funds/dca/{code}/rounds）。量化不同基金的波动节奏：永赢半导体
  4 轮间隔 43~110 天 vs 华夏成长单轮持有 1207 天。backend +4 至 468
  全绿，E2E +1 至 77 全绿（弹窗选择器踩坑：Vue DOM API 建表不自动插
  tbody、PrimeVue 弹窗头非 heading 角色）。

- **回测页三维化：全市场宇宙 + 年限/规模筛选 + 可旋转三维散点**（定投止盈
  回测页第二轮演进）。① 宇宙扩到全市场：回测脚本与导入器支持
  `--min-scale-yi` / `--min-age-years` 门槛（快照默认全市场 26,484 只，
  不再写死 ≥1 亿）；② 页面筛选参数化：「运作年限 >N 年」「规模 >N 亿」
  整数/小数输入框（0 或留空=全部，400ms 防抖即时生效，URL 同步），
  API 对应 `min_age`/`min_scale`（排序白名单同款防注入，统计卡跟随筛选）；
  ③ 新增「年限 × 规模 × 年化」**可旋转三维散点**：每只在市基金一个点落在
  自身坐标（规模对数轴），原生 canvas 自绘引擎（拖拽旋转/滚轮缩放/悬停
  基金明细，25k 点逐帧重投影 ~5ms）——不用 echarts-gl（与 echarts 6
  tree-shaking 导入不兼容）；④ 年限段 × 规模段分箱统计矩阵（每基金按自身
  坐标只计入唯一格子）+ 由分箱自动生成的结论卡。踩坑记录：echarts custom
  series 缺 `coordinateSystem` 声明会**静默空渲染**（painter 无层、无报错）；
  CustomChart/GraphicComponent 未进 `echarts.use` 同症状；PrimeVue
  InputNumber 清空后回车不发 change（对输入值防抖 watch 兜底）。
  backend +9 至 464 全绿，E2E +5 至 76 全绿；生产库已导入全市场快照。

- **定投止盈回测页（/data/fund-dca）**：全市场资产规模 ≥1 亿公募基金的
  「月定投 + 收益 ≥20% 全仓止盈」离线回测结果展示。链路：根目录 scripts/
  fund_dca_backtest.py 全市场逐基金模拟（复权口径=东财日增长率链乘，实测
  已含分红再投；年化用 XIRR 资金加权，按现金流正负分半边求根防 IRR 多根
  漏解）→ backend `python -m app.dca_store <csv>` 导入 fund_dca_result
  快照（13,981 只，alive 按最后净值日 45 天新鲜度计算）→ `/api/funds/dca`
  （搜索/在市过滤/排序白名单/分页 + 在市全集分位统计卡数据 + 口径 meta，
  降级 200 约定）→ 前端子页（统计卡 7 张 + 服务端排序排行表，搜索/过滤/
  排序/页码同步 URL）。建表入 lifespan 清单；重跑回测后一条导入命令刷新
  页面。回测配套把全市场基金规模抓齐入库（东财 gmbd/pingzhongdata 双通道）
  并修复两处数据缺口：场内 ETF 整体无净值（+199 万行）、全量爬取失败基金
  的快照-only 假历史（+913 万行）。backend +12 至 455 全绿，E2E +6 至 71
  全绿。

- **基金列表默认隐藏 QDII 基金**：fund_type 含"QDII"（净值披露滞后
  1~2 天）默认隐藏，`show_qdii=1` 显示；数据页第三个胶囊 chip「QDII」，
  与退市下拉/后端份额/货币基金叠加组合，URL 状态持久。backend +3 至
  443 全绿，E2E +1。

- **基金列表默认隐藏货币基金**：与后端收费开关同款交互——fund_type
  含"货币"（摊余成本法货基净值恒 1、无单位净值走势，列表常驻全是空列）
  默认隐藏，`show_money=1` 显示；数据页「货币基金：已隐藏/显示中」
  切换按钮，与后端收费开关并排可叠加，URL 状态持久；COALESCE 使
  快照增量的 NULL 类型新基金不受隐藏影响。backend +3 至 440 全绿，
  E2E +1。

- **基金列表默认隐藏后端收费份额**：后端收费份额（东财命名固定带
  "(后端)"，全集 190 只，源上普遍无独立净值数据）列表常驻意义小——
  `/api/funds` 默认隐藏、`show_backend=1` 显示；数据页基金子页搜索栏
  新增「后端收费：已隐藏/显示中」切换按钮（URL 状态持久）。实现上谓词
  用 `position('后端' in name) = 0` 而非 `LIKE '%..%'`——psycopg3 会对
  带参 SQL 内联的字面量 % 做格式化、中文首字节撞 UnicodeDecodeError
  （真库实测暴露，测试假连接抓不住）。backend +3 至 437 全绿，E2E +1。

- **基金快照增量爬虫（fund+incremental）**：基金源增量从「逐只全史重拉」
  （与全量同耗 8 小时）改为当日净值快照通道——Fund_JJJZ_Data 当前列表
  243 页一次拉全市场最新已披露净值（实测 22,404 只/223 秒/2QPS/成功率
  100%），任务页预置「基金每日增量」每日 21:00（默认禁用）。日期按槽位
  日历对齐解析：今日槽→今日、空则昨日槽→昨日真实日期、QDII 等滞后基金
  双槽自动留空跳过（实测未发布时段 300 样本今日槽全空）——**绝不落错误
  日期的行**；upsert 全 COALESCE 保全（快照稀疏列不抹全量已入数据，如
  白天跑的增量缺增长率、由全量任务补齐）。快照不含货币列表，退市标记
  仍由全量任务刷新。同批补齐上轮未推送的基金列表退市过滤（fund_basic
  .delisted 在市标记=净值列表∪货币列表差集，修货基误标；数据页三态
  过滤下拉）与源上无数据代码（301/404 后端份额类）0 行跳过不算失败。
  backend +10 至 434 全绿，E2E 全绿。

- **数据页基金净值子页**：侧栏「数据源」组新增「基金净值」——`/api/funds`
  列表（两段式查询对齐股票列表：fund_basic 小表分页、当页 LATERAL 聚合
  fund_nav，列含代码/名称/类型/最新单位净值/日增长率/净值条数/最早与最新
  净值日，支持搜索分页）+ 点行进净值详情（`/api/funds/{code}/navs`，单位/
  累计净值双线 ECharts 走势图近 2500 净值日可缩放 + 分页明细表含分红原始
  串），深链接与返回保留列表状态，形态对齐个股详情。降级约定同 /api/stocks
  （始终 200，PG 不可达在 status 表达）。backend +5（列表两段式/倒序升序
  契约/路由降级/钳制）、E2E +2（列表渲染/详情图表明细返回）。

- **任务卡两处修复**：①启用的纯手动任务（无调度时刻，如退市股补爬）「下次
  执行」由误标「已禁用」改为显示「手动」（前端只看 next_run_at 判空所致，
  fixture 同步对齐真实后端契约：禁用任务不返回 next_run_at）；②执行体异常
  原因经 /api/tasks `last_error` 透出到任务卡红条（crawl_run 无记录类事故
  ——如基金建表缺失秒退——的排查入口；内存态重启即失）。

### Fixed
- **Store.init_schema 全新库必炸**：`ALTER TABLE stock_basic ADD COLUMN`
  排在 DDL 之前，表不存在时直接 UndefinedTable（fresh bootstrap 本地实测
  暴露；生产老库两序等价无影响）。建表挪到补列之前。
- **基金任务首次运行 UndefinedTable 秒退**：启动初始化清单漏列「基金表」，
  调度执行体不建表（CLI 路径才自带 init），fund_basic/fund_nav 从未创建；
  异常发生在 runner.start_run 之前故 crawl_run 无记录，表现为任务秒退、零
  爬取、历史空白（7323ca0）+ lifespan 回归测试（项目首个真正触发 lifespan
  的用例，TestClient with 上下文 + 假连接断言 DDL）。

### Added
- **基金历史净值爬虫任务（source=fund）**：爬虫任务系统新增第四种数据源——
  全部公募基金（东财全集 28,169 只，含已清盘与 A/C 份额，避免回测幸存者
  偏差）的全史净值，落新表 `fund_basic`（代码/名称/类型）与 `fund_nav`
  （主键 `(code, nav_date, source)`：单位/累计净值、日增长率、分红原始串）。
  数据通道为天天基金 `pingzhongdata/{code}.js` 单请求全史（实测 lsjz 分页
  接口单页上限 20 条、全史几百页/只不可用；免 Cookie 带 Referer 即可）；
  货币基金无净值走势记成功跳过。接入：任务 API source 校验、预置手动任务
  「基金历史净值」（默认禁用，同退市股模式）、调度器执行体分支 + 限速默认
  1 QPS AIMD（0.1~2.0，失败降速+熔停）、CLI `--source fund`、任务页数据源
  下拉「基金净值」选项 + 风险提示。实现上 CrawlRunner 新增 upsert 注入点
  （默认仍走 `upsert_daily_bars`，股票源零行为变化），并发/批休/熔停/停止/
  进度全套既有机制复用。backend 测试 +23（解析/客户端/存储/注入点/任务源
  注册）至 410 全绿，任务页 E2E +1（基金选项与风险提示）至 12 全绿。

- **全量回测选股域过滤（实验）：流通市值区间 + 一手成本上限**：过滤面板
  新增「选股域（实验）」行——流通市值下/上限（亿，默认 20~200）与一手价
  上限（元，默认 1000 即股价 ≤10 元），参考时点=**回测区间首日收盘
  （不复权）**：流通市值=首日收盘×区间内首个非空流通股本（新浪源专有字段，
  时变真实历史）；一手成本=首日收盘×100（A 股一手=100 股）。**退市股无
  流通股本数据 → 豁免市值维度、仅受一手价过滤**——修幸存者偏差的对照组
  不被数据缺失清空（实测 3y 口径入池 1611 只，其中退市股 86 只）。
  实现为 `filter_universe` 纯函数扩展（阈值 0=不限、junk 输入鲁棒归零、
  ref_metrics 缺失安全阀不静默清空池）+ 参考日指标 LATERAL 索引 SQL
  （0.3s 级；DISTINCT ON 写法需 60s+）+ API 默认值（DEFAULT_FILTERS
  三新键，覆盖可传 0）；MCP `run_full_backtest` filters 同步支持；前端
  URL 状态同步三新键（mnc/mxc/mlot）。顺带移除 `_load_universe` 内一段
  首查询即被覆盖的死代码（每次 run 白付一次全表扫描，~60s）。测试 +15
  （选股域 9 + 参考日映射/SQL 占位符回归 4 + API 默认/覆盖 2），E2E +1
  （参数传递契约）修 1（面板双行 strict mode），backend 387 + E2E 55 全绿。

### Fixed
- **MCP HTTP 远程接入 421**：FastMCP 对 localhost 构造自动启用 DNS rebinding
  保护（Host 白名单仅 localhost），agent 用 IP/域名直连被 421 拒（本地测试
  127.0.0.1 全绿、部署后远程接入才暴露）。显式关闭该保护（服务无鉴权仅内网、
  与 backend 同级，工具全为回测/查询类）；HTTP 冒烟测试改用非回环本机 IP
  直连防回归。
- **MCP run_backtest 多代码 500**：后端「多代码+单标的策略」存在信号单列 vs
  close 全列对齐的既有边界（教学页批量模式本就是逐只调用故从未踩到，MCP
  直连 REST 首次触发）。MCP 层多只改逐只调用并聚合摘要（单只失败记入失败
  清单不整体崩；momentum 横截面组合保持一次调用；单只保留完整格式含曲线
  与逐笔），测试 +3，全量 362 passed。

### Added
- **动量组合调仓频率可配（四期）+ 全市场段策略参数区**：momentum_weights
  新增 rebalance 参数（"month" 每月末=默认 / "week" 每周末，非法值按月
  处理），runner 白名单透传，UI/MCP/REST 全链路可配。修复三期 UI 缺口：
  全市场段此前不显示策略参数（组合回测只能用默认值），现补齐「策略参数 +
  回测区间 + 撮合模式」行（策略参数渲染新增 select 类型支持）。runs 列表
  接口补返 params 字段（此前仅详情可见）。真机：周度 67 笔 vs 月度 32 笔
  （收益 -20.52% vs -21.14%），同参指纹区分 rebalance。测试 +5（频率 4 +
  runner 透传 1 + spec_hash params 敏感锚点 1），全量 372 passed。

### Fixed
- **pkill 模式误伤**：`pkill -f "uvicorn app.main:app"` 会命中其他项目的
  uvicorn 容器进程（dashboard-api 被误杀一次，容器自愈）——后记入知识库，
  此后限定 .venv 绝对路径匹配。

### Added
- **MCP/全量回测三期：动量轮动全市场（组合级）**：`momentum` 在全市场
  走独立组合路径——过滤后 universe 按区间 K 线数截断（`filters.max_universe`
  默认 1000，防全市场宽表进 vectorbt 的内存膨胀），分批加载拼接宽表后
  一次组合回测（月末动量 top_k 等权轮动），落库恰 1 行 `_PORTFOLIO`
  （equity_snapshot=组合净值 + 等权买入持有基准线）——既有统计卡/排行表/
  Top 图/CSV/同参复用机制对该行自然生效（统计卡为 count=1 组合口径，
  Top 图直接返回组合快照不做逐股现算）。API 放开 momentum 400 拒绝；
  MCP `run_full_backtest` 同步放开；UI 全市场段对 momentum 放开（单股段
  仍禁用——无单标的形态）。真机：1000 只 1y 组合 ~6 分钟跑完（-21.1%，
  32 次调仓），同参复用秒级（整行复制）。测试 +5（组合落库/多批拼接/
  复用整行/截断护栏/top 特判）+ E2E-006 重写（momentum 全市场发起契约与
  组合结果展示），全量 367/54 passed。
- **MCP server 二期：HTTP 远程接入 + 单股回测 + 行情查询**：① `--http`
  切 streamable HTTP 传输（compose 新增 `mcp` 服务，宿主
  `${MCP_PORT:-28081}`，agent 经 `http://<NAS>:28081/mcp` 直连，无鉴权
  仅限内网）；② 新工具 `run_backtest`（指定代码同步回测，秒级，含
  momentum 轮动 ≥2 只；equity/drawdown 自动降采样 ≤120 点控上下文）；
  ③ `list_stocks`（搜索含退市过滤）、`get_stock_bars`（日K 前复权/来源
  可选）。工具总数 8。测试 +10（新工具单测 + 真实子进程 HTTP 传输冒烟，
  官方 streamable HTTP client 真连），全量 359；真机链路冒烟通过
  （HTTP 真调单股回测 -4.69%/8 笔、日K、搜索）。
- **MCP server：agent 调用全市场回测（第一期·双均线交叉）**：新增
  `backend/app/mcp_server.py`——独立 stdio MCP server（官方 mcp SDK v1，
  FastMCP），经 httpx 调现有 `/api/backtest/full/*` REST，主应用零改动。
  5 个工具对应后台任务全闭环：提交 `run_full_backtest`（ma_cross 等 5 个
  单股策略 + fast/slow 等参数 + 过滤器 + 同参复用开关）→ 轮询
  `get_backtest_run` → 取明细 `get_backtest_rows`，另有历史列表与取消。
  错误一律转含状态码与下一步指引的可读文本（409 冲突指向取消后重提）。
  目标后端 `HONEY_MONEY_BACKEND_URL` 可配（缺省 127.0.0.1:8000）。
  mcp 锁 `>=1.2,<2`（2.x FastMCP 改名暂不跟进）。测试 +13（工具层离线
  单测：body 形状/409 与网络错误转文本/白名单与钳制；真实子进程 stdio
  协议冒烟：握手+tools/list）；真机全链路冒烟通过（提交→轮询→协作式
  取消到终态→rows 取数）。
- **数据浏览页退市可视化与过滤**：股票列表新增「退市」列（`stock_basic.delisted`
  字段透出，退市股显示红色「已退市」标记、在市股「—」占位，老接口无该键也兼容）；
  搜索框旁新增退市状态下拉（全部/仅在市/仅退市），`/api/stocks` 新增 `delisted`
  三态参数（空=全部/`false`=仅在市/`true`=仅退市，非法值按全部处理），过滤在
  搜索/翻页/数据源子页下均保持。后端测试 +9、E2E +4（列表标记、参数透传、
  过滤态翻页不丢）。修复过程中发现：无别名 SQL 模板里写 `b.delisted` 会 42P01
  被 `_safe` 吞成「数据库不可达」，单测断言 SQL 文本不执行属假阳性盲区（项目
  第二次踩同型坑），已改全表名并加防回归锚点，真机冒烟（NAS 实库 361/5224/5585）
  纳入验证。

### Fixed
- **买入持有全量回测三只科创板恒失败**（688089/688143/688173，用户三次
  重跑均复现）：2024-11-06 三只 open=0（新浪源脏数据，全库仅此 3 行），
  vectorbt 撮合对非正价格抛 `order.price must be finite and greater than 0`；
  1y 窗口不覆盖该日故 0 失败。三层修复：① 生产库 3 行 open 置 NULL；
  ② `load_history` 加 `sanitize_prices`——OHLC ≤0 置 NaN 走引擎既有缺失
  容忍路径（不做 ffill：曾试把交易日不齐的真缺失填成假价格，被既有测试
  拦下）；③ `upsert_daily_bars` 入库清洗 ≤0/非法价置 NULL（防新增脏数据）。
  后端测试 +7（清洗纯函数/入库清洗/引擎联动含未清洗仍炸的防回归锚点）。
- **仪表盘「数据不可用」卡死与部署窗口盲区**（2026-10-14 部署后实测）：
  `deploy-nas` 只等 `compose up` 返回，uvicorn 跑完 lifespan 前约 1 分钟里
  nginx 502，仪表盘三路探测拿到 502 后失败即死、停在「不可用」直到手动
  刷新。双修：① 前端自愈——三路探测失败按 2/5/10/30s 退避自动重试（约
  2 分钟窗口），页面重新聚焦时自动重取，错误横幅文案改为部署/重启语义；
  ② CI 部署健康门——`compose up` 后轮询 `/healthz` 到 200 才算部署成功
  （60s 超时判失败），此后「流水线绿」严格等于「服务可访问」。健康门探测
  通道两次误判修复：runner 的 "shell" 实为容器化环境（curl 打 127.0.0.1/
  宿主 LAN IP 恒 000），最终改为 docker exec 在 frontend 容器内自探
  healthz（nginx→backend 反代链路，不依赖宿主网络拓扑）。E2E +1。

### Added
- **全量回测同参结果复用（大幅降低重复运算）**：run 落库 spec 指纹
  （sha256，键序无关、reuse 开关不参与），发起时默认查找同指纹且已完成的
  run——成功行（含曲线快照）整批服务端 SQL 复制并记 `source_run_id` 溯源，
  仅重算其失败股与新进过滤的股票；进度从复制数起跳。老 run 指纹启动时
  幂等回填（run 15/17 等历史任务立即成为可复用源）。前端新增「复用历史
  结果」开关（默认开），状态行显示「已复用 run #N 的 M 只结果」。
  修复 ensure_schema 新索引建在补列前导致老库初始化整批失败的部署级 bug。
  单测 +7（指纹/worker 复用编排/复制 SQL/回填）、E2E +1（开关契约与提示）。

### Fixed
- **全市场回测四代表股标签口径错误（净值误当收益率）**：`pickRepresentative`
  曾把曲线末点净值直接当收益率——净值 0.0047 的左江退被标成「最低(+0%)」，
  与统计卡「最差收益 -99.5%」矛盾。改为「净值末点 − 1」；标签精度 1 位小数
  与统计卡一致；Y 轴与悬浮提示同步改为收益率口径（起点 = 0%）；图例不再对
  已带标签的代表股曲线重复叠加代码前缀；挑选逻辑对小样本（不足 4 只）不再
  抛错。新增 E2E-010 回归用例，全套 52 全绿。

### Changed
- **教学页全市场段按钮对齐 + 移除历史运行下拉**：「发起全量/取消」按钮组
  与「跑回测」同位右对齐（右缘差 0px）；历史下拉按产品决定移除（刷新后
  自动接续运行中任务、回看最新结果的行为保留）；E2E 移除对应用例，全套 41。
- **教学页信息架构重构（治理三轮功能叠加的布局混乱与风格不一致）**：
  - 参数卡头部加「回测设置」标题与**分段切换器（单股 / 批量对比 / 全市场）**，
    三模式共享一套参数控件；全市场段专属过滤面板；主按钮跟随模式
    （跑回测 / 发起全量）；动量轮动锁定批量段（单股/全市场置灰带原因）；
  - 原理卡移入右列（贴近设置与结果），左列仅策略导航；
  - 结果区收敛为单一 result-frame 容器——标题/提示按模式切换，
    加载骨架 / 空态 / 结果三态同框架，消除加载空白与布局跳动；
    批量模式显式化（选 <2 只发起时提示，不再按选中数量隐式切换）；
  - 风格统一：杂散字号归 12px 台阶、标题字重 400→600、按钮图标统一
    内联线性 SVG（去 emoji 混用）、警示黄徽章改中性 tag-note、
    「最少K线数」输入框与标签顺序修正；
  - 测试：E2E 改造到目标结构并新增模式切换用例，全套 42 全绿；
    顺带修复图表容器在 loading 骨架期间不挂载导致图表初始化扑空。

### Added
- **全市场回测折线图显示全部股票**：运行时逐股落库降采样曲线快照
  （equity_snapshot JSONB ≤120 点/股，老库自动补列），新增
  `/runs/{id}/curves` 端点直读全部快照（GZip 压缩传输）——主图从
  Top 20 改为渲染全部股票（数千条细线半透明、无图例无悬浮、lttb 采样
  + 渐进渲染），退市图同理显示全部退市股；旧任务无快照自动回退 Top 20
  现算。真机验证：运行中主图 387→429 条曲线实时增长。E2E 适配，全套
  47 全绿；后端 +3，全量 300 全绿。
- **退市股总结区块增强——独立收益折线图 + 最好/最差统计卡**：退市股总结
  区块新增「退市股收益 Top 20 归一化净值叠加」折线图（/top 端点支持
  delisted 分组口径，独立 ECharts 实例，节流与主图同步），统计卡扩为
  六张（补最好收益/最差收益，红绿着色）；生产真机验证 102 只退市股
  曲线与统计正常。E2E +断言，全套 47 全绿；后端 +2，全量 297 全绿。
- **前端子路由 + URL 参数（刷新/分享恢复页面与参数）**：手写 History API
  路由（单组件架构不引 vue-router）——路径 ↔ 页面（/learn /stock /data/
  /data/sina /data/eastmoney /tasks /backtest，未知路径回仪表盘），查询串 ↔
  参数（教学页全套 strategy/mode/codes/pa/fst/mbars/adj/incd 等 + 个股详情
  code/adjust/source + 数据浏览 q/page）；导航点击 pushState、参数变化防抖
  replaceState 不灌历史、前进/后退恢复；nginx/vite preview 均有 SPA 回退，
  深链接刷新可用。E2E 新增 5 条，全套 47 全绿。
- **全市场回测结果逐股实时上屏**：运行期间结果区从「完成后一次性展示」改为
  增量渲染——排行表随 2s 轮询实时增长（排序/翻页可用）、统计卡实时滚动并在
  标题旁标注「已统计 N 只 · 实时更新」、Top20 叠加图节流重算（每新增 ≥25 只
  或 30 秒，完成后终算——后端现算 20 只回测有成本）；骨架只覆盖首只完成前，
  取消/中断的可见性不变。后端 run 详情在 running 态实时计算部分统计
  （完成态用落库终值不重算）；E2E 新增实时上屏用例（走刷新自动接续轮询的
  真实入口），全套 42 全绿；后端 +2，全量 284 全绿。
- **退市股历史补爬（修全量回测幸存者偏差）**：全量回测此前只用「当前在市」
  股票池——回测区间里中途退市的股票被系统性排除，整体收益统计偏高。
  - **数据通道**：清单 = 两所退市名单（akshare，沪 159 + 深 208，剔除暂停
    上市后恢复的在市代码后 **367 只**）；日线 = 新浪 `klc_kl.js` 全史接口 +
    py_mini_racer 跑 akshare 自带解码 JS——akshare 的 `stock_zh_a_daily`
    对退市股挂在第二步「流通股本」接口（demjson No value to decode），
    K线本体解码可用，本模块只取其第一步；真机验证 000003 PT金田A 全史
    2419 根（1991→2002）完整取回；
  - **字段降级**：退市股无成交额/流通股本/换手率 → 置 NULL（回测引擎只用
    OHLC+成交量）；复权因子大概率缺失 → 回测自动降级不复权（现有机制）；
  - **存储**：`stock_basic` 加 `delisted` 列（老库自动补列）；在市爬虫的
    upsert 携带 `delisted=FALSE`——暂停上市后恢复的股票标记自动纠正；
  - **触发**：CLI `--source delisted`（增量=只补无数据股票，重跑幂等）+
    任务页预置手动任务「退市股历史补爬」（退市名单变化慢，季度跑一次即可）；
  - **限速**：与主爬虫共用新浪限速通道（AIMD 1 QPS 起步 + jitter +
    批间休眠 + 连续失败熔停），全史历史不可变、重跑无增量成本；
  - **回测接入**：全市场段新增「含退市股」开关（默认勾选）；「剔除 ST/退」
    只作用在市股，不再误杀退市股；开关关闭即回到纯在市口径——两种口径的
    统计差异就是幸存者偏差的大小，可直接对比；
  - 测试：后端新增 10（名单解析/行转换/客户端流/SQL 形状/过滤语义/upsert
    标记），全量 279 全绿；E2E 增补开关默认态断言，全套 41 全绿。
- **教学页全量回测（同一策略 · 全市场 · 后台任务）**：「🌐 全量回测」一键对
  全市场股票（当前 5,223 只）用当前策略/参数/区间/成本跑后台回测——
  - **过滤面板**：剔除名称含 ST/退 + 区间内最少 K 线数（默认 60，挡次新股与
    长期停牌）；后复权口径可开关（关闭提速但跨除权失真）；
  - **执行**：后端进程内 asyncio worker，分批（300 只/批）加载行情逐股复用
    单股引擎与复权懒加载；全局互斥（同刻仅一个任务，重复发起 409）、可取消、
    实时进度（已完成 N/M）；后端重启把遗留 running 标 interrupted 可重跑；
  - **落库双表**：backtest_full_run（任务/进度/统计）+ backtest_full_row
    （每股指标行），全部历史 run 可回看对比；
  - **结果**：统计卡四项（参与股数/正收益占比/总收益中位数/跑赢买入持有占比）+
    收益 Top 20 归一化净值叠加图 + 排行表（六列点击排序、50/页分页、点代码
    填入单股回测）+ CSV 导出（带 BOM Excel 直开）；
  - 动量轮动为横截面组合策略，第一版不支持（按钮置灰提示）；
  - 测试：后端新增 24（过滤/统计纯函数 + worker 编排循环 + API 契约/互斥/
    取消），全量 263 全绿；E2E 新增 7（发起→进度→结果/排序翻页契约/失败行
    标注/历史回看/取消/动量置灰/409 提示），全套 41 全绿。
- **本地预览一键转发生产后端**：`npm run preview:prod`——vite preview 以
  `--mode prod-backend` 把 `/api`、`/healthz` 反代到生产（nas.example.com:28080），
  本地过目无需再起本地 uvicorn（本地后端未起时页面不再「后端 API 不可用」）；
  绑 0.0.0.0 供局域网设备访问，`--strictPort` 固定 4180。代理目标优先级：
  `BACKEND_URL` 环境变量 > prod-backend 模式 > 本机 `BACKEND_PORT`（缺省 8000，
  E2E 动态端口不受影响）。
- **教学页批量回测（多股横向对比）**：代码控件升级 PrimeVue AutoComplete
  multiple 多选标签（chips，保留可搜索能力，轮动股票池同步迁移多选）；
  自动适配模式——选 1 只走原单股回测，选 ≥2 只自动批量：前端并行逐股请求
  `/api/backtest`（并发 4，进度「已完成 N/M」），每股独立结果聚合为
  **对比表**（按总收益降序、失败股跳过并标注原因，不阻塞其余）+
  **归一化净值叠加图**（起点=1 同图对比）；结果仅存会话不落库。
  后端零改动（复用单股语义）；E2E 新增批量对比/失败跳过 2 用例。
- **复权因子接入 + 回测复权口径（消除除权假跳空失真）**：比亚迪 2025-07-29
  大比例送转除权案例中，不复权回测把除权当暴跌（-64.68% 假亏损，真实约 +5%）。
  - 因子数据：新表 `adjust_factor`（新浪后复权累计因子，与爬虫同源直连）；
    实测修正：akshare 因子接口返回**稀疏序列**（仅除权日有行，列名
    `hfq_factor`），缓存新鲜判定 = 因子末日 ≥ 最新行情日或 ≥ 最后一个疑似
    除权跳空日（否则每次回测都会误判过期重拉）；
    **懒加载+入库缓存**——回测/详情页需要时拉取（库内末日 ≥ 最新行情日直接用
    库，否则重拉捕捉新除权日），失败降级不复权 + 警示（可用性优先）；
  - **回测复权**：引擎在后复权价上计算（六大策略受益，收益=真实持有收益），
    交易明细买卖价 ÷ 当日因子换算回**真实历史价**展示，收益率=真实收益率；
    响应含 `adjust_applied`，教学页显示「已按后复权口径」徽标 / 未复权失真警示；
  - **详情页复权切换**：「不复权 | 前复权」分段（默认不复权），作用于 K 线图
    与明细表价格列；前复权口径最新价=真实价、涨跌幅/振幅按复权价重算；
    `/api/stocks/{code}/bars` 新增 `adjust=qfq` 参数与 `adjust_applied` 响应字段。
  - 测试：adjust 模块 8（缓存策略/合成公式/降级）+ 引擎复权 1（后复权无跳空+
    交易价换算真实价）+ bars/API 复权 5，后端共 237 全绿；E2E +3（复权徽标/
    详情页切换/qfq 请求），全套 33 条全绿。
- **教学页股票代码改为可搜索下拉**：PrimeVue AutoComplete（带下拉按钮），
  进页一次性拉取全市场清单（新增 `GET /api/stocks/basic`，仅 code+name），
  本地按代码/名称即时过滤（输入 600519 或「茅台」均可），选中真实存在的
  股票；手输任意代码仍允许（清单拉取失败的兜底）；详情页「用该股教学回测」
  联动带入不变。后端 2 用例（形状/降级），E2E 2 用例（搜索选中带码回测/
  下拉列清单），全套 218 后端 + 29 E2E 全绿。
- **量化教学页（六大经典回测策略 + vectorbt 回测引擎）**：教学页从占位重构为
  「经典回测策略教学」——买入持有/双均线交叉/通道突破（海龟）/布林带均值回归/
  网格交易/动量轮动（横截面多标的），每个策略 = 原理卡 + 教学点/常见坑 +
  参数面板 + 一键回测 + 结果可视化。
  - **回测引擎**（backend/app/backtest/，vectorbt 1.1.1 撮合 + 纯 pandas
    信号/指标层）：数据读 daily_bar 不复权日线；区间四档（近1/3/5年/全史）；
    **撮合模式可切换**——当日收盘（未来函数作弊模式）vs 次日开盘（正确），
    切换对比直观展示未来函数的收益作弊幅度；成本可调（佣金/卖出印花税，
    vectorbt 1.x 无卖出差分费用，印花税按双边均摊近似）；**pandas 锁 <3**
    （vectorbt 1.x 与 pandas 3 不兼容：numba 收到 object 数组）。
  - **API** POST /api/backtest：策略枚举 + 参数白名单（未知参数名丢弃防
    500）+ 轮动池 <2 只 400 + PG 不可达降级 200 + 区间无数据空态 message。
  - **前端**：策略导航/原理卡 + 参数面板 + 7 项指标卡（总收益/年化/最大回撤/
    夏普/胜率/盈亏比/交易次数）+ ECharts 净值曲线（策略 vs 买入持有对照）+
    回撤副图 + 交易明细表 + 疑似除权跳空警示（不复权局限明示）；个股详情页
    「用该股教学回测」入口带入代码。
  - 测试：后端新增 33（信号层合成数据手算/指标成本精确断言/数据与 API 契约/
    vectorbt 撮合成交价与双模式收益差）共 216 全绿；E2E 新增 test_learn_page
    5 用例，全套 26/26 两轮稳定。
- **个股历史行情详情页（数据页行点击进入）**：数据页/数据源子页的表格行
  可点击（hover 高亮 + 手型），进入该股详情子页——
  - **K 线图**：ECharts 6.1.0 按需引入（candlestick + bar + grid/tooltip/
    dataZoom，bundle 增量约 +350KB），红涨绿跌蜡烛 + 成交量副图（涨跌同色），
    固定近 250 个交易日，滚轮缩放/拖动平移/底部滑块；
  - **全字段明细表**：日期/开/收/高/低/涨跌额/涨跌幅/振幅/成交量(手)/成交额/
    换手率%（新浪源另带流通股本），最新日期在上，每页 50 独立分页可翻全史；
  - **来源切换**：详情页 新浪/东财 分段切换，`/api/stocks/{code}/bars` 新增
    `source` 参数（(code,trade_date,source) 主键下同一天不再混返两源；缺省
    不过滤兼容旧行为），SELECT 补 `outstanding_share` 字段（新浪专有）；
  - **导航与状态**：「← 返回列表」或侧栏「数据」返回，列表的搜索词/页码/
    来源 Tab 全保留（数据页 DataTable 改受控分页 `:first` 修复 v-if 卸载
    重挂后 PrimeVue 内部分页状态归零）；入口来自数据源子页时详情默认沿用
    该来源，否则默认新浪；降级沿用项目约定（源无数据空态 / PG down 文案）。
  - E2E 新增 test_stock_detail 5 用例（行点击/返回状态/来源切换与空态/
    明细分页/无 PG 降级）+ 后端 6 用例（source 过滤/兼容/outstanding_share/
    端点透传）。
- **爬虫任务管理（每日数据更新系统内自治调度）**：每日增量不再依赖外部计划
  任务（NAS DSM cron），由 backend 进程内调度循环自治执行；前端新增「任务」
  主 Tab（与 数据/回测/教学 并列）做任务全生命周期管理。
  - 调度器（`app/scheduler.py`，自研 asyncio 循环，零新依赖）：每日固定时刻
    （北京时间 `Asia/Shanghai`，不辨交易日——非交易日照常执行，增量断点机制
    保证空转无害）；**启动补跑**（到点时恰在重启/关机 → 启动时补跑一次，
    trigger=catch_up）；**全局串行 + 排队**（同一时刻只跑一个任务，防封限速
    按全局通道设计不容许并行加倍请求）；**PG advisory lock 跨进程互斥**
    （防手动 CLI 与调度任务并发写库、防未来多 worker 重复调度）；执行委托
    `CrawlRunner`（防封参数内置安全默认值不可配——限速/抖动/分批/熔停配置
    错误有实际封 IP 事故史）。`SCHEDULER_ENABLED=0` 可整体关闭。
  - 任务模型：可创建多任务，字段仅 数据源（sina/eastmoney）/模式
    （incremental/full）/执行时刻（HH:MM）；预置「新浪每日增量 18:00」默认
    禁用（开开关即用）；任务定义存 PG `crawl_task` 表（重启恢复），运行
    历史复用 `crawl_run` 并新增 `task_id`/`trigger_kind`（manual/schedule/
    catch_up——「今日已计划执行」只认后两者，手动触发不抑制当晚定时）；
    `CrawlRunner` 新增协作式 `stop_event`（停止派发、优雅落库、不算失败）。
  - API（`/api/tasks`）：查询始终 200（PG down 在 body 降级表达，同
    /api/infra 约定），写操作标准状态码（404/409/422）；CRUD + run/cancel/
    stop + 单任务历史；删除运行中任务拒绝（先停止再删）、排队中删除自动
    移出队列。
  - 前端「任务」页：任务卡片（名称/源 Tag/模式/时刻/相位徽章/启用开关/
    下次执行/上次结果）、运行中实时进度条（3s 轮询）、相位对应操作
    （空闲→立即执行、排队中→取消排队、运行中→停止）、历史表格、
    新建/编辑对话框（东财源与全量重爬展示风险提示文案）、删除二次确认。
    E2E 新增 test_tasks_page（mock /api/tasks，10 用例：导航/列表渲染/
    新建/编辑回填/启停/相位操作/历史/删除确认/风险提示/无 PG 降级）+
    后端 46 个单测（task_store/scheduler/tasks_api/runner 停止信号）。
- **数据源子页（按来源筛选，对应 Carbon 原型 ⑥⑦ 屏）**：侧栏「新浪财经」
  「东方财富」改为可点导航，进入数据浏览占位页的来源筛选变体：标题
  「数据浏览 · <来源>」、来源 Tag（新浪蓝 #0F62FE / 东财绿 #24A148 白字）、
  副题带来源统计（有爬虫数据时显示「<来源>源 K线 N 根」，无数据降级文案）；
  父项「数据」在子页保留选中高亮（灰底无箭头）。三主题通用。原型侧同步：
  新增 ⑥⑦ 两屏 + 数据源两行行高 40→32px 收紧（七屏统一）+ 清理画布角落
  6 条陈旧文本 + 修正 ⑤ 屏 chevron 残留在未选中「仪表盘」行。E2E 新增
  test_source_pages（子页选中态/Tag/行高/文字垂直居中/父项高亮）。
- **IBM Carbon 第三套界面风格**：风格切换扩为「苹果 / Fluent 2 / Carbon」三选，
  **按 Penpot 原型「honey-money · IBM Carbon 风格仪表盘」逐项落地**（Carbon v11
  productive 规范 + 原型校准色板）：深色 UI Shell 头 48px #161616（汉堡菜单 +
  品牌白字 + 副题浅灰 + 设置图标，切换控件入深色头）、侧栏 256px 白底 1px #E0E0E0
  右边框（48px 导航行、选中灰底 #E0E0E0 + 右缘 chevron、分组分隔线、12px 脚注）、
  内容区 #F4F4F4 + 28px 常规字重大标题、方角 1px 边框白卡（无阴影无毛玻璃）、
  状态徽章 点+12px 文字（#24A148/#DA1E28）、爬虫卡实心 Tag（蓝 #0F62FE /
  黄 #F1C21B / 红 #DA1E28）、8px 方角进度条（#E0E0E0 轨 / #0F62FE 填充）、
  蓝主按钮 96×40 白字方角（禁用 #C6C6C6）、错误态 #FFF1F1 内联通知（实心红
  圆叉图标 16px + 加粗标题 + 同行正文 14px）、错误降级卡红 Tag 居中、空态
  命令 chip 灰底带 `$` 前缀、数据页 DataTable（48px 表头 12/600 #525252 +
  1px 行线、40px 搜索框 1px #8D8D8D、虚线 K 线占位、蓝色 Placeholder Tag）、
  字体栈 IBM Plex Sans → 系统回退。index.html 首帧预处理支持 carbon。
  E2E 新增 Carbon 主题外壳断言（深色头/侧栏/方角/主按钮/表头/Tag/持久化）。
- **应用图标（favicon / PWA）**：按 Penpot「App Icon」设计（蜂蜜金渐变圆角块
  + 白蜂巢 + 三根上升K线）生成矢量 SVG + 16/32/180/192/512 PNG；接入
  `index.html`（SVG favicon + PNG 兜底 + apple-touch-icon + theme-color）与
  `manifest.webmanifest`（PWA 安装图标）。E2E 补图标/manifest 资产断言。
- **界面风格切换**：一键切换「苹果风格 / Fluent 2」（标题栏/工具栏分段控件，
  apple 与 fluent 各有一份、按主题显示），localStorage 持久化 + index.html
  首帧预处理（刷新不闪回）。全部样式 token 化（html[data-theme] 切 CSS 变量），
  苹果主题像素级保持原样；**Fluent 2 主题按 Penpot 原型「04 · Fluent 2 风格
  仪表盘」真稿逐项校准**：无标题栏、侧栏 260px 白底 + app item 与四项导航图标、
  导航浅灰行（#F0F0F0）+ 左侧品牌蓝竖条选中指示（4×16 #0F6CBD 居中）、状态徽章化
  （#107C10 绿/#C50F1F 红/#8A3707 棕/#0F6CBD 蓝 点+文字）、2px 细进度条
  （#E6E6E6/#0F6CBD）、K线来源改文字行（去 chips）、无边框双层阴影白卡
  radius 8、28px 常规字重大标题、内容区 #E8E9EA、错误条 #FDF3F4/#C50F1F。
  E2E 新增主题切换/持久化/徽章断言。第二轮全五屏对比修正：加载态整卡灰块
  骨架、错误态 #FAFAFA 降级卡 + 红字「数据不可用」、数据页单列
  （搜索 480 / 行情表 / K线图占位条 160）。

### Fixed
- **退市股补爬真机三连修**：① 任务页预置手动任务的 `NULL` 调度时间违反
  `schedule_time` NOT NULL——连带同事务的建表回滚（同款坑第二次），列放宽
  可空 + lifespan 三个初始化各自独立失败域；② 详情页 bars 无 source 分支
  拼出 `WHERE code = %s true` 语法错误（前端恒带 source 从未踩到，探针裸调
  暴露）；③ 退市补爬按任务源把 140 万行存成 `source='delisted'`（数据本来自
  新浪，按源过滤查不到）——落库改尊重客户端声明 + 历史源幂等迁移；
- **退市股尾部无价致 trade_stats float(None) 崩**：尾部 NaN 列的未平仓
  交易浮动盈亏为 null（JSON 安全约定的合法产物），统计时 `float(None)` 崩
  （在市股最后一行是真实价格从不触发；单股路径索引无尾部 NaN 也不触发）。
  未平仓盈亏不计入胜率/盈亏比，交易次数按全部交易计；引擎级回归 1 条；
- **全量回测逐股回测每股必挂（真机验证暴露）**：`_run_one_stock` 的
  `(bars.get("close") or {}).columns` 对 close **DataFrame** 求真值 →
  `ValueError: The truth value of a DataFrame is ambiguous`——生产首跑
  32 只全部 failed（单测此前 mock 掉了真 `_run_one_stock`，真实 OHLC
  宽表路径零覆盖）。改为 `close is None` 判空；补真实宽表 pack 的
  切片单列/缺码降级回归测试 2 条；生产复验 34 只完成 0 失败，
  指标行真实产出（买入持有收益≈基准，差值为佣金税费，自洽）。
- **全量回测必失败（IndeterminateDatatype: could not determine data type of
  parameter $1）**：`_load_universe` 的清单计数查询写成
  `(%s IS NULL OR trade_date >= %s)`——psycopg3 服务端绑定下生成
  `$1 IS NULL`，`$1` 无类型上下文，Postgres 解析期即报错（任何区间都挂，
  被 worker 兜底为「全量回测失败」横幅）。改为按分支拼装：全史无 WHERE、
  有起始日单参数 `trade_date >= %s`；新增 SQL 形状回归测试 2 条
  （单测兜不住真 SQL——形状测试专门盯「参数化 NULL 位」这一坑）。
- **仪表盘长时「正在检查各服务…」**：进入页面用 `Promise.all` 等三路探测
  （/healthz · /api/infra 探 PG/代理池 · /api/crawl/stats 大表统计）全部返回
  才渲染，最慢一路（PG 不可达要等超时）拖着整页骨架空转十几秒。改为三路
  独立请求各自结算——后端卡/PG/代理池/爬虫卡逐卡上屏，未返回的保持各自的
  加载骨架，探测失败按未连接降级（不再相互拖累）；E2E 新增渐进上屏用例
  （悬挂 /api/infra 断言其余卡先渲染）。
- **交易明细买入价/卖出价缺失**：vectorbt 1.1.1 的成交记录列名由
  Entry/Exit Price 改为 **Avg Entry/Avg Exit Price**，映射匹配不到导致
  价格字段缺失。映射兼容两代列名；未平仓的 NaT/NaN 转合法 null（前端显示
  「持有中/—」）；连带修复 exits=None（只入不出）时 next_open 分支的
  NoneType 崩溃。E2E/引擎回归：平仓交易价格必须 >0、序列化严格 JSON 无 NaN。
- **教学页「买入持有/网格/动量轮动」回测结果全 0（用户报 002594 比亚迪复现）**：
  引擎 target/weights 路径的无名 Series `to_frame()` 列名 0 被
  `reindex(columns=close.columns)` 整列丢弃——与此前 signals 路径同源的列错位坑
  在另两条路径漏修，零订单导致净值恒 1、指标全 0（基准对照正常，故图表看得到
  基准线）。修复列对齐并抽公共函数；补齐三条输入路径的引擎级回归测试
  （买入持有收益≈基准、网格多笔订单、轮动组合有收益），后端 221 全绿。
- **教学页回测图表空白（指标正常、仅轴网格无曲线）**：ECharts 按需引入时
  只注册了 Candlestick/Bar（详情页 K 线用），教学页净值/回撤的 line 系列类型
  未注册——setOption 静默忽略未知类型。补注册 LineChart；E2E 强化断言
  （经 window.__learnChart 钩子校验 3 个 series 数据真实进入渲染配置，
  杜绝「canvas 存在但曲线为空」的假阳性）。
- **教学页「跑回测」报 SyntaxError（HTML 响应）**：首次回测触发 numba JIT
  编译（部署后第一次可达数十秒），超过 nginx 反代默认 60s 读超时 → 504 HTML
  错误页被前端 json() 解析崩。三层修复：① nginx `/api/` 反代放宽
  read/send_timeout 至 300s；② backend 启动时后台预热 numba 编译（微型回测，
  部署后首次用户回测从数十秒降到秒级）；③ 前端对非 JSON 响应给出友好提示
  （E2E 回归：mock 504 HTML → 断言错误横幅而非崩溃）。
- **增量爬取的首根K线涨跌额/涨跌幅/振幅全空（2026-10-09 全市场 5208 根踩坑）**：
  增量断点 beg 恰作为 akshare start_date，返回数据从 beg 当天起——df_to_rows
  的「保留前收」递推拿不到任何前收行，每天增量新增的首根（=当天最新）三字段
  全 NULL（全量爬取不受影响，故 10-08 及以前完好）。修复：取数起点前移 15 个
  自然日缓冲（kjs 接口本就全量取回后过滤，零额外成本），缓冲行在 df_to_rows
  中被过滤但参与前收递推；回归测试守护「增量首根三字段必有值 + start_date
  必带缓冲」。历史空值行由 ops 一次性 SQL 回填（同源前交易日 close 现算），
  并清理 2 只股票的未来日期脏数据（603100/605589 的 10-12/10-13 假K线）。
- **任务页相位徽章与启用开关重叠（用户过目发现）**：相位徽章复用了仪表盘
  状态卡的 `.fbadge` 样式（`position: absolute` 右上角定位，`.dot` 同属该
  体系），在任务卡内脱离文档流、绝对定位到卡片右上角压住启用开关。任务页
  改用专属 `.phase-badge`（inline-flex 文档流内，独立 `.pdot` 圆点样式）
  与仪表盘徽章体系彻底解耦；E2E 回归断言徽章 `position=static` 且与开关
  边界框不相交（tests/e2e/test_tasks_page.py::test_phase_badge_not_overlapping_switch）。
- **数据源 Tab 过滤未生效**：侧栏「新浪财经/东方财富」子页此前只是换标题
  的同一份列表（后端无来源参数）。`/api/stocks` 新增 `source` 参数
  （EXISTS 按 (code,trade_date,source) 主键过滤，深库毫秒级），前端 Tab
  传参；空态区分"该来源暂无入库数据"。实测：sina=5,223 只、eastmoney=0 只
  （东财源尚未有数据入库，与爬虫运行史一致）。
- **数据浏览深分页慢查询（8~10s → 0.11s）**：列表 SQL 的 LATERAL 聚合
  作用于全表分页前（对大表 1,667 万行的 daily_bar 数千次聚合），改为两段式
  ——先在 stock_basic 小表分页，再仅对当页 ≤200 只聚合；daily_bar 补
  `(code)` 单列索引（init_schema 幂等创建）。
- **爬虫统计瞬时失败误报"数据不可用"**：大批量入库期间 /api/crawl/stats
  偶发超时被前端定格为不可用。改为自动指数退避重试（最多 3 次）+ 卡片文案
  区分"统计暂不可用（后台入库不受影响，重试中）"。
- **爬虫全 run 单事务（终极根因）**：全代码仅清单入库后一处 commit，逐股
  INSERT 的数百万行全在一个巨型事务里、跑完才提交——库内进度长期不可见
  （仪表盘不动）、锁持有到结束（并发实例全卡 init_schema）、崩溃全丢。
  runner 增加 `on_batch` 钩子，批次边界（默认每 300 只）conn.commit +
  `[commit]` 日志。回归：批边界回调序列断言。
- **新浪日线爬虫在 NAS 上永久停摆**：akshare 同步库内部 requests 不带超时，
  特定请求在 NAS 网络下挂起 → `to_thread` 永久阻塞 → 事件循环停摆 + PG
  事务悬空锁表（后续实例全部卡在 init_schema 等锁）。外层加
  `asyncio.wait_for` 60s 兜底，挂起降级为单股失败交熔停机制。
- **Carbon 侧栏数据源行文字贴顶/行距过大（用户过目发现）**：`src-item` 曾
  `display:block`，40px 行内文字贴顶不居中，且两行行距观感过大。改
  `display:flex; align-items:center` 并按原型行高 40→32px（与 Fluent 行为一致）。
- **数据页搜索框放大镜图标撑爆搜索框（三主题共用既有 bug，用户过目发现）**：
  `.mag` SVG 只有 viewBox 无显式宽高，被渲染成 1126×1126 巨图、搜索框跟着
  撑到 1150px 高。固定 16×16。全量体检页面所有 SVG 尺寸确认无同类漏网；
  E2E 补数据页图标/搜索框尺寸回归断言。
- **错误横幅警告图标撑满页面（三主题共用既有 bug）**：`.warn-icon` SVG 只有
  viewBox 无显式宽高，后端不可用横幅出现时被默认尺寸规则渲染成千像素巨图、
  挤垮整页布局（本地后端常在线 + E2E 后端在线，从未被看见）。给
  `.warn-icon`/`.err-filled` 固定 18×16 / 16×16。E2E 补拦截 /healthz 的
  图标尺寸回归断言。
- **苹果主题状态文字重复显示**：徽章（fbadge）内的文本节点在
  `display:contents` 下仍随文档流渲染，与大字状态各出现一次；文字包进
  `.fb-txt` 并在苹果主题隐藏，Fluent 徽章不受影响。E2E 补防重复回归断言。
- **流水线镜像拉取卡死（3370）**：本网络直连 Docker Hub/公共镜像加速全部
  挂起，NAS 构建镜像缓存被清理任务清掉后 `docker build` 拉基础镜像无限
  卡死。CI 在构建/部署前经国内镜像源轮换预取基础镜像并 retag 成规范名
  （Dockerfile/compose 保持官方名不动），backend-test 与 deploy-nas 增加
  40min 作业超时防挂死。
- **构建期包源龟速**：pypi.org 官方 CDN 实测 ~14KB/s、registry.npmjs.org
  ~135KB/s，akshare 全家桶根本装不完；Dockerfile 固定 pip 走阿里源、
  npm 走 npmmirror（实测 MB/s 级）。

### Changed
- **东财源默认锁 drip 节奏**：每 30 秒 1 请求（±30% 随机抖动 → 实际 21~39s），
  `min=max=initial=1/30` QPS 锁死，AIMD 不升不降（出口 IP 曾被封，宁慢勿封）；
  清单加载同节奏。新增 `--min-qps` 参数；新浪源节奏不变。测试锁默认值 +
  抖动间隔界 + AIMD 不变速三重守护。
- **代理池卡片显示在池数量（对齐原型）**：`/api/infra` 探活成功后加取
  `/count`（jhao104 协议 `[可用, 总数]`），响应新增 `count`/`count_useful`
  字段、detail 改为「host:port · 在池 N」（原先输出原始 JSON）；计数取不到
  静默降级 count=null。前端苹果主题状态位显示「已连接 · 在池 N」，Fluent
  徽章保持短文案、计数在详情行。后端补计数三用例（正常/404/坏格式）。
- **代理池切换为 NAS 公共实例**（容器 4→2）：删除编排内自带的
  proxy_pool/redis 服务，backend `PROXY_POOL_URL` 指向宿主公共代理池
  （`proxy-pool:2.4.1-aclfix`，5010，多项目共用，`.env` 可覆盖）；
  CI 预取清单与 nas-diag 端到端探活同步更新。
- **外壳适配 web 端**：移除标题栏 macOS 红绿灯三按钮；去掉"桌面壁纸 +
  浮动窗口"的四周留白/圆角/投影，改为全幅铺满视口（内容区内部滚动）。
  E2E 外壳断言同步更新（无红绿灯 + 窗口盒等于视口）。
- **前端按 macOS 风格 Penpot 原型重写**（App.vue 单文件，数据层逻辑不变）：
  macOS 窗口壳（渐变壁纸/红绿灯标题栏/半透明侧栏导航：仪表盘·数据·回测·教学）+
  毛玻璃卡片 + 四状态完备（加载骨架 / 空态微场景插画：显示器+爬虫机器人 SVG /
  错误横幅：矢量警告三角 / 降级虚线占位）；数据·回测·教学为 Placeholder v0.2+ 占位页。
- E2E 新增 macOS 外壳与导航切换断言（红绿灯/侧栏四项/占位页标记）。

### Added
- **新浪数据源**（默认源，`--source sina`）：akshare 新浪日线（kjs 全史，含
  换手率/流通股本）+ 自研清单分页；字段口径统一（volume 手、换手率百分数、
  振幅/涨跌幅基于前收现算）；清单完整性防护（空页重试 + 官方总数校验，
  截断即报错绝不静默漏爬）。
- **数据来源标注**：daily_bar 主键升级 (code, trade_date, source)，多源数据
  并存不覆盖，可直接 SQL 对比；crawl_run/crawl_stats/前端卡片均带来源。
- **防封四件套**（默认开启）：限速间隔随机抖动 ±30%、分批批间休眠
  （300 只/30s）、连续 15 只失败自动熔停保存退出、按源隔离断点续爬。
- 仪表盘新增「爬虫数据」卡片（K线总数/覆盖进度/待爬/来源分布/最近运行）
  + 后端 `GET /api/crawl/stats`；表未建显示"爬虫未运行"，PG 不可达优雅降级。
- 东财 A 股历史日线爬虫（backend/app/crawler/，CLI：`python -m app.crawler`）：
  - 沪深 A 股全量清单（clist 分页，实测 5561 只）+ 全史日线（push2his
    单请求全史，fqt=0 不复权）；
  - 按域名分通道动态限速：滑动窗口成功率 AIMD（升/降速）+ 连续失败熔断
    冷却（数字前缀子域归并同通道）；
  - 代理池经纪：jhao104/proxy_pool `/get/` 取代理、失败 `/delete/` 降分、
    成功复用、空池/池挂自动回退直连；`--proxy-mode direct|pool` 可切换；
  - PostgreSQL 落库：stock_basic / daily_bar（(code,trade_date) 主键幂等
    覆盖更新）/ crawl_run 运行汇总；断点续爬（库内每股最新日期 +1 续拉）；
  - 失败隔离：传输层失败换代理重试，单股最终失败仅记录不中断整体；
    退出码区分成败便于计划任务告警；
  - 测试：限速器/代理经纪/东财客户端/存储/编排/CLI 共 57 个离线用例
    （backend/tests/test_crawler_*.py，MockTransport/假时钟全离线）。

### Fixed
- **公网入口 API 响应缺 Cache-Control 致数据更新后口径落后（2026-11-24
  用户实测）**：用户经公网入口 `honey-money.home.chenkaidi.top:444`（阿里云
  SafeLine → 穿透 → NAS 生产）看到回撤加码 15,001 / 深回撤加码 15,002，
  而内网入口与 DB 已是 15,003——无痕浏览器复现排除浏览器侧，逐层实测
  （DB → backend → frontend nginx → 雷池内部分发层 8765）全部 15,003，
  唯一能持有旧响应的位置是**云 SafeLine 对无 Cache-Control 头的 GET
  响应的缓存**。修复：后端对 `/api/*` 全部响应加
  `Cache-Control: no-store`（中间件）；healthz 与静态资源不受影响
  （页面资源继续吃浏览器长缓存）。+2 单测（741 总：/api 带 no-store、
  healthz 不带）。存量已缓存条目需清一次（重启云 SafeLine 转发层或
  管理端清缓存）方对新请求生效。
- **XIRR 亏损栅格右端 -0.95 → -0.99（2026-11-24 用户定案）**：超深亏
  定投（如回撤加码下的 027757/028537，年化根落在 -0.95~-0.99）此前因
  求解栅格右端截断返回空值——统计卡把这两只从「年化非空」口径中剔除，
  三种加码方式的在市基金数与等额不一致（15,001/15,002 vs 15,003）。
  极端年化正是选股要避开的信号，空值反而掩盖风险。修复：亏损栅格追加
  -0.98/-0.99 两档（NPV 全程不变号的数学无根情形仍返回 None，保守域
  语义保留）；+2 单测（739 总：IRR≈-97% 手算锚——旧栅格返回 None、
  新栅格解出区间；无正回收无根→None 语义锚）。
- **样本回填脚本全量参数崩溃（2026-11-23 手动全量回放踩出）**：
  `run_backtest_tp` 进度日志（每 1000 只触发）以 `log(msg, flush=True)`
  调用回调，而 `scripts/dca_share_sample.py` 传入单参数
  `lambda m: print(m, flush=True)`——样本 400 只时永不触发（`n_funds
  % 1000`），样本放大到全市场 26,548 只后第 1000 只必然
  `TypeError: got an unexpected keyword argument 'flush'`（share 与
  dd_ladder 两个全量后台任务双双退出）。修复：log 回调改
  `lambda m, **k: print(m, **k)` 兼容任意 kwargs（log 契约 = print
  兼容 callable，日更路径默认 `log=print` 不受影响）。

### 决策记录（实测驱动）
- 东财 WAF 实测断连免费代理的机房 IP 段（19 个免费代理 0 成功），家宽直连
  低频可靠但单 IP 频控严格（短时密集请求触发分钟级封禁）→ 生产建议
  `--proxy-mode direct --initial-qps 1`；代理池保留给未来其他数据源。
- 传输层异常分类：ProxyError/ConnectError 归代理问题（换代理重试，不计通道
  降速）；RemoteProtocolError/Timeout 归目标层瞬时故障（换代理 + 降速）。

## [0.1.1] - 2026-09-28

### Changed
- PostgreSQL 改用 NAS 上既有容器（宿主 5433，库/用户 honey_money）：
  移除编排内 postgres 服务与 pg_data 卷，backend 经
  extra_hosts host.docker.internal:host-gateway 直连；DATABASE_URL 可用
  .env 覆盖。nas-diag 增加 /api/infra 端到端检查（PG+代理池状态）。

## [0.1.0] - 2026-09-28

### Added
- 工程化骨架（monorepo）：backend（FastAPI 最小 API：/healthz、/api/infra
  基础设施探测，PG/代理池不可达时优雅降级）+ frontend（Vue3+Vite 服务状态
  仪表盘，nginx 反代 /api）。
- docker-compose 五服务编排：frontend（唯一对外端口，默认 8080）/ backend /
  postgres:16（healthcheck + 持久卷）/ redis:7 / jhao104 代理池；.env.example。
- backend/.frontend 各自多阶段 Dockerfile 与 .dockerignore。
- GitLab CI：backend-test 流水线（pytest）。
- 测试：后端 6 个离线用例 + Playwright E2E 1 条（动态端口自拉双服务，
  覆盖页面渲染与优雅降级路径）。

### 决策记录
- PostgreSQL 完全替代 SQLite（storage 层后续用 SQLAlchemy 重写）。
- 单端口暴露策略：仅前端对外，其余服务内网互通。
- vite preview 在 Node 26/Windows 默认仅绑 IPv6 ::1，E2E 显式 --host 127.0.0.1。
