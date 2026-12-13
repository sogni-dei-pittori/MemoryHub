# 取消开机自启：删除 install-autostart.ps1 注册的计划任务
# 用法：powershell -ExecutionPolicy Bypass -File deploy\windows\uninstall-autostart.ps1
param(
    [string]$TaskName = "MemoryHub"
)

$ErrorActionPreference = "Stop"

$task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($null -eq $task) {
    Write-Host "没有名为 $TaskName 的计划任务，无需处理。"
    return
}

Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
Write-Host "已删除计划任务：$TaskName"
