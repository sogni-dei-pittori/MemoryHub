# 注册「登录后自动启动 Memory Hub」的 Windows 计划任务
# 不依赖 nssm 之类的第三方工具，也不需要管理员权限。
#
# 用法（在项目根目录）：
#   powershell -ExecutionPolicy Bypass -File deploy\windows\install-autostart.ps1
# 可选参数：
#   -ProjectDir D:\code\memory_hub   项目不在默认位置时指定
#   -TaskName MemoryHub              任务名冲突时改名
param(
    [string]$TaskName = "MemoryHub",
    [string]$ProjectDir = ""
)

$ErrorActionPreference = "Stop"

# 默认按脚本位置推断项目根：deploy\windows -> deploy -> 项目根
if (-not $ProjectDir) {
    $ProjectDir = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
}

$python = Join-Path $ProjectDir ".venv\Scripts\python.exe"
$main   = Join-Path $ProjectDir "main.py"

if (-not (Test-Path $main)) {
    throw "找不到入口文件：$main`n用 -ProjectDir 指定项目根目录"
}
if (-not (Test-Path $python)) {
    # 没建虚拟环境就退回系统 PATH 里的 python，但依赖必须已经装在那个解释器里
    $fallback = (Get-Command python -ErrorAction SilentlyContinue).Source
    if (-not $fallback) {
        throw "既没有 $python，PATH 里也找不到 python。先执行 python -m venv .venv 和 pip install -r requirements.txt"
    }
    Write-Host "提示：未找到项目内虚拟环境，改用 $fallback" -ForegroundColor Yellow
    $python = $fallback
}

# 优先用 pythonw：完全没有控制台窗口，误关窗口也不会把服务带走。
# main.py 检测到 stdout 为空时会自己把日志写进 data/logs/memory-hub.log。
# 个别环境没有 pythonw（如 Microsoft Store 版），退回隐藏窗口的 powershell 包装。
$pythonw = Join-Path (Split-Path -Parent $python) "pythonw.exe"
if (Test-Path $pythonw) {
    $action = New-ScheduledTaskAction -Execute $pythonw `
        -Argument ('"' + $main + '"') -WorkingDirectory $ProjectDir
    $runnerLabel = "$pythonw（无窗口）"
} else {
    $inner = "& '$python' '$main'; exit `$LASTEXITCODE"
    $action = New-ScheduledTaskAction -Execute "powershell.exe" `
        -Argument ('-NoProfile -WindowStyle Hidden -Command "' + $inner + '"') `
        -WorkingDirectory $ProjectDir
    $runnerLabel = "$python（隐藏窗口）"
}

# 当前用户登录时启动：服务以该身份运行，才能读写自己的 data 目录和网盘目录
$user = "$env:USERDOMAIN\$env:USERNAME"
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user

$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -MultipleInstances IgnoreNew `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero)

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $action `
    -Trigger $trigger `
    -Settings $settings `
    -Description "Memory Hub 个人知识库：登录后自动启动" `
    -Force | Out-Null

Start-ScheduledTask -TaskName $TaskName
Start-Sleep -Seconds 3

$info = Get-ScheduledTaskInfo -TaskName $TaskName
Write-Host "已注册计划任务：$TaskName"
Write-Host "  程序：$runnerLabel"
Write-Host "  目录：$ProjectDir"
Write-Host "  状态：$((Get-ScheduledTask -TaskName $TaskName).State)"
if ($info.LastTaskResult -ne 0 -and $info.LastTaskResult -ne 267009) {
    Write-Host "  注意：上次运行返回 $($info.LastTaskResult)，多半是端口被占用或依赖没装好。" -ForegroundColor Yellow
    Write-Host "        先手动执行一次：cd $ProjectDir; & '$python' main.py" -ForegroundColor Yellow
}
Write-Host ""
Write-Host "端口和监听地址在 config.yaml 里改；日志在 data\logs\memory-hub.log。"
