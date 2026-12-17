#!/bin/bash
# 本機 Mac 每日自動化腳本：
# 1) 以 PChome / ETMall 即時更新 60 款 SKU 他網低價並重建 web/data.json
# 2) 蒐集多平台優惠情報 + 呼叫桌面 Claude/Codex CLI（免額外 API 費）編輯 web/digest.json & web/digest.html
# 3) 若加 --push，先 pull --rebase 再自動推送觸發 Cloudflare Pages 更新
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p logs

NVM_LATEST="$(ls -d "$HOME"/.nvm/versions/node/*/bin 2>/dev/null | tail -n 1 || true)"
export PATH="${NVM_LATEST:+$NVM_LATEST:}/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:$PATH"

PROVIDER="${TW_DEAL_AI_PROVIDER:-claude-cli}"
echo "[$(date '+%Y-%m-%d %H:%M:%S')] 開始他網比價同步 + 多平台抓取 + 桌面 AI ($PROVIDER) 編輯..."
PYTHONPATH=src python3 -m tw_deal_radar.cli build-web --sync-market --with-digest --provider "$PROVIDER"

if [ "${1:-}" = "--push" ]; then
  git add web/data.json web/digest.json web/digest.html web/digest_archive/
  if ! git diff --cached --quiet; then
    git commit -m "chore(data): daily market sync & desktop-AI digest ($(date '+%Y-%m-%d %H:%M'))"
    git pull --rebase --autostash origin "$(git rev-parse --abbrev-ref HEAD)" || true
    git push
    echo "✅ 已推送至 GitHub，Cloudflare Pages 約 30 秒自動更新完成！"
  else
    echo "ℹ️  無資料變更，略過推送。"
  fi
fi
