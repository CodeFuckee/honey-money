# 分布式回测 worker 引导脚本（Windows：GitLab runner 台式机 / Win11 工作电脑，
# 2026-12-02）。需 Python 3.10+（3.12 最佳，与生产镜像同版本）在 PATH。
#
# 用法（PowerShell）：
#   $env:HONEY_DSN = "postgresql://honey_money:<口令>@10.0.0.169:5433/honey_money"
#   $env:HONEY_WORKER_NAME = "win-desktop"
#   .\bootstrap_worker.ps1 [-Dest "$HOME\codes\honey-money-worker"] [-Instances 3]
#
# -Instances N：注册 N 个「开机自启」计划任务（每任务=一个消费进程；Windows
# 台式机建议 3~4，Win11 工作电脑建议 2~3——办公机留余量）。
# 每晚 21:30 的更新任务（git pull + 依赖同步 + 重启实例）一并注册。
param(
    [string]$Dest = "$HOME\codes\honey-money-worker",
    [int]$Instances = 0
)
$ErrorActionPreference = "Stop"

if (-not $env:HONEY_DSN) { throw "请先 `$env:HONEY_DSN 设 NAS PG 连接串" }
$GitUrl = if ($env:GIT_URL) { $env:GIT_URL } else { "https://github.com/CodeFuckee/honey-money.git" }
$Branch = if ($env:BRANCH) { $env:BRANCH } else { "main" }
$WorkerName = if ($env:HONEY_WORKER_NAME) { $env:HONEY_WORKER_NAME } else { $env:COMPUTERNAME }
$PipMirror = if ($env:PIP_MIRROR) { $env:PIP_MIRROR } else { "https://mirrors.aliyun.com/pypi/simple/" }

Write-Host "==> 仓库：$Dest（$GitUrl @$Branch）"
if (Test-Path "$Dest\.git") {
    git -C $Dest fetch origin $Branch
    git -C $Dest reset --hard "origin/$Branch"
} else {
    git clone --depth 1 -b $Branch $GitUrl $Dest
}

Write-Host "==> venv + 轻依赖（requirements-worker.txt，无 vectorbt）"
python -m venv "$Dest\.venv"
& "$Dest\.venv\Scripts\python.exe" -m pip install -q -i $PipMirror -U pip
& "$Dest\.venv\Scripts\python.exe" -m pip install -q -i $PipMirror -r "$Dest\backend\requirements-worker.txt"

Write-Host "==> worker.env（仅当前用户可读）"
$EnvFile = "$Dest\worker.env"
@"
HONEY_WORKER_DSN=$($env:HONEY_DSN)
HONEY_WORKER_NAME=$WorkerName
"@ | Out-File -Encoding utf8 $EnvFile

$Py = "$Dest\.venv\Scripts\python.exe"
$RunArgs = "-m app.distributed_worker --dsn `"$($env:HONEY_DSN)`" --name $WorkerName"

if ($Instances -ge 1) {
    Write-Host "==> 注册计划任务：honey-worker-1..$Instances（开机自启）+ honey-worker-update（21:30 更新重启）"
    for ($i = 1; $i -le $Instances; $i++) {
        $action = New-ScheduledTaskAction -Execute $Py -Argument $RunArgs `
            -WorkingDirectory "$Dest\backend"
        $trigger = New-ScheduledTaskTrigger -AtStartup
        Register-ScheduledTask -TaskName "honey-worker-$i" -Action $action `
            -Trigger $trigger -Force | Out-Null
        Start-ScheduledTask -TaskName "honey-worker-$i"
    }
    $updAction = New-ScheduledTaskAction -Execute "powershell" `
        -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$Dest\scripts\distributed\update_worker.ps1`" -Dest `"$Dest`"" `
        -WorkingDirectory "$Dest"
    $updTrigger = New-ScheduledTaskTrigger -Daily -At "21:30"
    Register-ScheduledTask -TaskName "honey-worker-update" -Action $updAction `
        -Trigger $updTrigger -Force | Out-Null
    Write-Host "==> 完成：Get-ScheduledTask honey-worker* 查看状态"
} else {
    Write-Host "==> 手动运行（backend 目录）："
    Write-Host "  $Py $RunArgs"
    Write-Host "  （冒烟：加 --once --grace 15；常驻建议 -Instances 注册计划任务）"
}
