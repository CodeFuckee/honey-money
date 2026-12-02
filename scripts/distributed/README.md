# 分布式回测 worker 接入指南（2026-12-02）

夜更/单策略全量回测的**机遇式分布式计算**：NAS 上的协调者把基金分片任务写进
PG 队列（`backtest_chunk_queue`），任何一台能直连 NAS PG（`10.0.0.169:5433`）
的设备跑本 worker 即可分摊计算。**谁在线谁参与，全下线时 NAS 本地兜底独立
跑完**——接入是加速项，不是正确性的必要条件。

## 正确性保障（为什么可以放心接）

1. **engine 等值门控**：认领 SQL 只匹配与协调者一致的引擎版本串（代码口径
   常量 sha1 + 设置页运作期限）。代码陈旧的 worker 领不到任何块，当夜自动
   缺席，绝不出错版本结果。
2. **暂存隔离**：结果行写 UNLOGGED 暂存表（run_key 命名空间），协调者每方法
   单事务服务端合并；中断夜＝无合并无盖戳，与本地路径中断语义一致。
3. **过期重派**：worker 失联（合盖/被杀）后其块 15 分钟无心跳即回队列重派
   （最多 3 次），超限终败中止本方法，次晚重算。
4. **只当消费者**：不取调度器 advisory 锁、不碰 task_runtime、不写最终表，
   与 NAS 调度零竞争。

## 各设备接入

NAS PG 口令从 NAS 上 `docker inspect postgresql` 取（不入仓库，写各设备
`worker.env`，0600）。**先决条件**：设备到 `10.0.0.169:5433` 网络可达
（家庭 LAN 直达；公司侧经 ZeroTier）。

| 设备 | 链路 | 建议实例数 | 脚本 |
| --- | --- | --- | --- |
| 本机笔记本（16 核） | 家庭 LAN，最快 | 10（白天醒着才参与） | `bootstrap_worker.sh` + systemd 用户实例 |
| Windows 台式机（runner） | 家庭 LAN | 3~4 | `bootstrap_worker.ps1` + 计划任务 |
| mdc 生产服务器 | ZeroTier（公司侧） | 6 上限（生产机留余量，勿拉满） | `bootstrap_worker.sh` + systemd |
| Win11 工作电脑 | ZeroTier（公司侧） | 2~3（办公机留余量） | `bootstrap_worker.ps1` + 计划任务 |

### Linux（笔记本 / mdc）

```bash
export HONEY_DSN="postgresql://honey_money:<口令>@10.0.0.169:5433/honey_money"
export HONEY_WORKER_NAME=laptop        # 或 mdc
~/codes/honey-money/scripts/distributed/bootstrap_worker.sh ~/codes/honey-money-worker --instances 10
```

### Windows（台式机 / Win11）

```powershell
$env:HONEY_DSN = "postgresql://honey_money:<口令>@10.0.0.169:5433/honey_money"
$env:HONEY_WORKER_NAME = "win-desktop"
.\scripts\distributed\bootstrap_worker.ps1 -Instances 3
```

### 冒烟（不常驻，跑一块就走）

```bash
.venv/bin/python -m app.distributed_worker --dsn "$HONEY_WORKER_DSN" \
  --name smoke --once --grace 15
```

`--once` 队列清空即退出；`--grace 15` 启动宽限（协调者入队晚于本进程时先等
15s 复查再判空退出）。

## 日常运维

- **更新**：systemd 装 `honey-worker-update.timer`（每晚 21:30 git pull +
  依赖同步 + 重启实例；无新提交不重启不打断在算的块）。Windows 由计划任务
  `honey-worker-update` 同语义。
- **临时退出**：`systemctl --user stop 'honey-worker@*.service'`（SIGTERM 在
  块边界优雅退出；在算的块由过期重派转他人）。
- **观测**：队列状态在 NAS PG
  `SELECT status, count(*) FROM backtest_chunk_queue GROUP BY status;`
  （`claimed_by` 显示块归属设备）；回测整体进度看任务页 / `crawl_run`。
- **协调开关**：NAS 侧 `BACKTEST_DISTRIBUTED=1`（worker 容器 env）启用协调者
  派发；关闭即回到纯本地行为。worker 参数：`BACKTEST_CHUNK_STALE_SEC`（失联
  判定，缺省 900s）、`BACKTEST_CHUNK_MAX_ATTEMPTS`（重派上限，缺省 3）。

## 网络影响说明

- 块数据由 worker 经 `_load_nav`（COPY 按块索引读）从 NAS PG 拉取，
  250 只/块 ≈ 30MB：家庭 LAN 秒级、ZeroTier 数十秒，被分钟级块计算流水线
  掩盖（计算 2~17 分钟 ≫ 拉取）。
- 结果回传走暂存批量写（每块数万行），协调者合并为服务端 INSERT SELECT——
  百万行级轮次不再过协调者内存/网络。
- 首次接入若 ZeroTier 实测为中继降速，先降实例数观测；后续优化方向是
  fp 键控 NAV 缓存（见方案笔记）。
