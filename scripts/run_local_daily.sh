#!/bin/bash
# 本機 Mac 每日自動化腳本（由 launchd com.ckchiu.tw-deal-radar.daily 於 18:50 執行）：
# 1) 切到 main 並同步遠端（避免在功能分支上產出、推錯分支）
# 2) 以 PChome / ETMall 即時更新 60 款 SKU 他網低價、寫入每日價格快照並重建 web/data.json
# 3) 蒐集多平台優惠情報 + 呼叫桌面 Claude/Codex CLI（免額外 API 費）編輯 web/digest.json & web/digest.html
# 4) 若加 --push，固定推送到 origin/main → 觸發 Cloudflare Pages 正式站更新
#
# 這是「唯一」會寫入 web/ 與 data/price_history.csv 的排程；GitHub Actions 只負責 LINE 推播，不再 commit。
set -euo pipefail

# 整段包成函式：bash 會先讀完整個檔案再執行，避免中途 git checkout 換掉本檔造成錯亂
main() {
cd "$(dirname "$0")/.."
mkdir -p logs

NVM_LATEST="$(ls -d "$HOME"/.nvm/versions/node/*/bin 2>/dev/null | tail -n 1 || true)"
export PATH="${NVM_LATEST:+$NVM_LATEST:}/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:$PATH"

PUBLISH_BRANCH="${TW_DEAL_PUBLISH_BRANCH:-main}"
PROVIDER="${TW_DEAL_AI_PROVIDER:-claude-cli}"
DO_PUSH="no"
if [ "${1:-}" = "--push" ]; then DO_PUSH="yes"; fi

ts() { date '+%Y-%m-%d %H:%M:%S'; }

# --- 1) 確保在發布分支上 -------------------------------------------------------
CURRENT_BRANCH="$(git rev-parse --abbrev-ref HEAD)"
if [ "$CURRENT_BRANCH" != "$PUBLISH_BRANCH" ]; then
  if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
    echo "[$(ts)] ❌ 目前在 $CURRENT_BRANCH 且有未提交的修改，為避免弄亂你的工作，本次排程中止。"
    echo "   請先 commit / stash 後切回 $PUBLISH_BRANCH，或設定 TW_DEAL_PUBLISH_BRANCH。"
    exit 1
  fi
  echo "[$(ts)] ↩️  目前在 $CURRENT_BRANCH，自動切回 $PUBLISH_BRANCH 再產出。"
  git checkout "$PUBLISH_BRANCH"
fi

if [ "$DO_PUSH" = "yes" ]; then
  git pull --rebase --autostash origin "$PUBLISH_BRANCH"
fi

# --- 2) 3) 產出 -----------------------------------------------------------------
echo "[$(ts)] 開始他網比價同步 + 價格快照 + 多平台抓取 + 桌面 AI ($PROVIDER) 編輯..."
PYTHONPATH=src python3 -m tw_deal_radar.cli build-web \
  --sync-market --record-history --with-digest --provider "$PROVIDER"

# --- 4) 發布 --------------------------------------------------------------------
if [ "$DO_PUSH" = "yes" ]; then
  git add web/ data/price_history.csv
  if ! git diff --cached --quiet; then
    git commit -m "chore(data): daily market sync & desktop-AI digest ($(date '+%Y-%m-%d %H:%M'))"
    # 若推送前遠端剛好有新 commit，rebase 一次後再推；失敗就讓排程報錯，不要默默吞掉
    git push origin "HEAD:$PUBLISH_BRANCH" || {
      git pull --rebase --autostash origin "$PUBLISH_BRANCH"
      git push origin "HEAD:$PUBLISH_BRANCH"
    }
    echo "[$(ts)] ✅ 已推送至 origin/$PUBLISH_BRANCH，Cloudflare Pages 約 30 秒自動更新完成！"
  else
    echo "[$(ts)] ℹ️  無資料變更，略過推送。"
  fi
fi
}

main "$@"
exit $?
