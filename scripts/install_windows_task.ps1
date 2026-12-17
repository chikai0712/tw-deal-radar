# 在 Windows「工作排程器」註冊 TW-DealRadar 排程：每天 09:00 起每 3 小時一次（09/12/15/18/21）
#
# 用法（在 repo 根目錄、一般權限的 PowerShell 執行即可）：
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install_windows_task.ps1
# 自訂：
#   ... -StartTime 09:00 -EveryHours 3 -Runs 5
# 移除：
#   Unregister-ScheduledTask -TaskName "TW-DealRadar" -Confirm:$false

param(
    [string]$TaskName = "TW-DealRadar",
    [string]$StartTime = "09:00",
    [int]$EveryHours = 3,
    [int]$Runs = 5          # 09、12、15、18、21 共 5 次；改 8 即 24 小時不間斷
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$Runner = Join-Path $RepoRoot "scripts\run_windows_daily.ps1"
$LogFile = Join-Path $RepoRoot "logs\scheduled.log"
New-Item -ItemType Directory -Force -Path (Join-Path $RepoRoot "logs") | Out-Null

# 用 cmd 包一層，把每次輸出附加寫進 logs\scheduled.log 方便追查
$cmdLine = "/c powershell -NoProfile -ExecutionPolicy Bypass -File `"$Runner`" -Push >> `"$LogFile`" 2>&1"
$action = New-ScheduledTaskAction -Execute "cmd.exe" -Argument $cmdLine -WorkingDirectory $RepoRoot

$trigger = New-ScheduledTaskTrigger -Daily -At $StartTime
$repeat = New-ScheduledTaskTrigger -Once -At $StartTime `
    -RepetitionInterval (New-TimeSpan -Hours $EveryHours) `
    -RepetitionDuration (New-TimeSpan -Hours ($EveryHours * ($Runs - 1) + 1))
$trigger.Repetition = $repeat.Repetition

$settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -WakeToRun `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Hours 2)

# 以目前登入的使用者身分執行（才讀得到你的 git 憑證與 Claude CLI 登入狀態）
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
    -Principal $principal -Description "TW-DealRadar：比價同步＋AI 懶人包，推送 main 觸發 Cloudflare Pages" -Force | Out-Null

$info = Get-ScheduledTask -TaskName $TaskName | Get-ScheduledTaskInfo
Write-Host "✅ 已註冊排程「$TaskName」：每天 $StartTime 起每 $EveryHours 小時一次，共 $Runs 次"
Write-Host "   下次執行：$($info.NextRunTime)"
Write-Host "   紀錄檔：$LogFile"
Write-Host "   立即測試：Start-ScheduledTask -TaskName `"$TaskName`""
