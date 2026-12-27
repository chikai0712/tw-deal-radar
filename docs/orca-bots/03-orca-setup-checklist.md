# TW-DealRadar 5-Bot 黃金五人組 Orca 建立與啟用清單

## 五人零重疊分工（`Deal Radar Team`）

| Bot 名稱 | 底層代理 | 職責 | 讀寫邊界 |
|---|---|---|---|
| `deal-chief` | Claude | 總控、初選 Top 5–10 鉤子品、Needs you 審核主窗口 | 只寫 `data/picks/`、`reports/` |
| `deal-pricer` | Antigravity | 跨平台最低價核實（查 BigGo / Feebee / momo / PChome / Yahoo / 蝦皮 / 酷澎，踢假特價或改導向最低價分潤通路） | 只寫 `data/picks/` 核價欄位、`reports/price-audit-*.md` |
| `deal-creative` | Antigravity | 爆款創意切角、A/B 鉤子、去廣告味台灣口語 Threads（`---REPLY---`）／LINE／短影音草稿 | 只寫 `drafts/` |
| `deal-runner` | Claude | 跑 `scripts/pipeline/1~5`、資料健檢、合規守門、核准後發布 | 只跑腳本；不改程式、不寫文案 |
| `deal-builder` | Antigravity | 修爬蟲、改篩選公式、補測試開 PR | 只寫 `src/`、`scripts/`、`tests/`、`web/` |

## 在 Orca 建立步驟（空殼只要 30 秒）

1. 在側邊欄 **`Deal Radar Team`** 資料夾內補建 3 隻空殼 Bot（只填名字即可）：
   - `deal-pricer`（代理程式設為 **Antigravity**，善用網頁搜尋查各大平台即時價）
   - `deal-creative`（代理程式設為 **Antigravity**）
   - `deal-runner`（代理程式設為 **Claude**，⚠️ 權限建議設為 **請求核准 Ask for approval**）
2. 點側邊欄 **Bots** 右上 `+` → **建立群組**：
   - 名稱：`導購戰情室`
   - 成員：`deal-chief`、`deal-pricer`、`deal-creative`、`deal-runner`、`deal-builder`
   - 預設回覆：選 `deal-chief`
3. 建完空殼後寫入各 Bot 的 `~/.orca/bots/<name>/SOUL.md`，更新排程，並執行 `brain orca-export --push` 同步到私有 GitHub 備份。
