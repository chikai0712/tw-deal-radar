# TW-DealRadar Windows 排程腳本（等同 Mac 的 scripts/run_local_daily.sh）
#
# 1) 切到 main 並同步遠端（有未提交修改就中止，不動你的工作）
# 2) 他網比價 → 每日價格快照 → 多平台情報 → 跨網核實 → 桌面 Claude CLI 編輯懶人包
# 3) 加 -Push 時 commit web/ 與 data/price_history.csv 並推送 origin/main → Cloudflare Pages 自動更新
#
# 手動執行：  powershell -NoProfile -ExecutionPolicy Bypass -File scripts\run_windows_daily.ps1 -Push
# 排程安裝：  見 scripts\install_windows_task.ps1

param(
    [switch]$Push,
    [string]$Provider = $(if ($env:TW_DEAL_AI_PROVIDER) { $env:TW_DEAL_AI_PROVIDER } else { "claude-cli" }),
    [string]$Branch = $(if ($env:TW_DEAL_PUBLISH_BRANCH) { $env:TW_DEAL_PUBLISH_BRANCH } else { "main" })
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot
New-Item -ItemType Directory -Force -Path "logs" | Out-Null

# 中文與 emoji 輸出：強制 Python 與主控台走 UTF-8（Windows 預設 cp950 會讓 print 直接報錯）
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"
$env:PYTHONPATH = "src"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

# 排程環境的 PATH 常常比互動式終端機少：補上 Claude CLI、npm 全域、Python 常見位置
$extraPaths = @(@(
    "$env:USERPROFILE\.local\bin",
    "$env:APPDATA\npm",
    "$env:LOCALAPPDATA\Programs\Python\Python313",
    "$env:LOCALAPPDATA\Programs\Python\Python312",
    "$env:LOCALAPPDATA\Programs\Python\Python311",
    "$env:ProgramFiles\Git\cmd"
) | Where-Object { Test-Path $_ })
$env:PATH = ((@($extraPaths) + @($env:PATH)) -join ";")

function Ts { Get-Date -Format "yyyy-MM-dd HH:mm:ss" }
function Git-Run { & git @args; if ($LASTEXITCODE -ne 0) { throw "git $($args -join ' ') 失敗 (exit $LASTEXITCODE)" } }

# 找 Python：優先 py 啟動器，再找 python
$Py = $null
$PyArgs = @()
if (Get-Command py -ErrorAction SilentlyContinue) { $Py = "py"; $PyArgs = @("-3") }
elseif (Get-Command python -ErrorAction SilentlyContinue) { $Py = "python" }
else { throw "找不到 Python，請先安裝 Python 3.10 以上（安裝時勾選 Add to PATH）。" }

# --- 1) 確保在發布分支 -----------------------------------------------------------
$current = (& git rev-parse --abbrev-ref HEAD).Trim()
if ($current -ne $Branch) {
    $dirty = (& git status --porcelain --untracked-files=no)
    if ($dirty) {
        Write-Host "[$(Ts)] ❌ 目前在 $current 且有未提交修改，本次排程中止。請 commit/stash 後切回 $Branch。"
        exit 1
    }
    Write-Host "[$(Ts)] ↩️  目前在 $current，自動切回 $Branch。"
    Git-Run checkout $Branch
}
if ($Push) { Git-Run pull --rebase --autostash origin $Branch }

# --- 2) 產出 -----------------------------------------------------------------------
Write-Host "[$(Ts)] 開始他網比價同步 + 價格快照 + 多平台抓取 + 桌面 AI ($Provider) 編輯..."
& $Py @PyArgs -m tw_deal_radar.cli build-web --sync-market --record-history --with-digest --provider $Provider
if ($LASTEXITCODE -ne 0) { throw "build-web 失敗 (exit $LASTEXITCODE)" }

# --- 3) 發布 -----------------------------------------------------------------------
if ($Push) {
    Git-Run add web/ data/price_history.csv
    & git diff --cached --quiet
    if ($LASTEXITCODE -ne 0) {
        Git-Run commit -m "chore(data): scheduled market sync & desktop-AI digest ($(Get-Date -Format 'yyyy-MM-dd HH:mm'))"
        & git push origin "HEAD:$Branch"
        if ($LASTEXITCODE -ne 0) {
            Git-Run pull --rebase --autostash origin $Branch
            Git-Run push origin "HEAD:$Branch"
        }
        Write-Host "[$(Ts)] ✅ 已推送至 origin/$Branch，Cloudflare Pages 約 30 秒自動更新完成！"
    }
    else {
        Write-Host "[$(Ts)] ℹ️  無資料變更，略過推送。"
    }
}
