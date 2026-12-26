# TW-DealRadar 精簡 2-Bot Orca 建立與啟用清單

## 已完成（自動就緒）
- [x] `~/tw-deal-radar` 已加入 Orca 專案清單（Git Repo）
- [x] 已整併 `tw-price-compare` 的分潤轉鏈（`affiliate.py`）與 5 大電商解析器（`platform_scrapers.py`）
- [x] 已補齊 5 支 0-Token 純腳本（`scripts/pipeline/1_fetch_deals.py` ～ `5_parse_reports.py`＋`run_precheck.sh`）
- [x] 已內建 `unverified-list-price` 防灌水原價與台灣合規檢查（`compliance_linter.py`）

## 你只需做 30 秒空殼建立（建完回報，由 AI 幫你寫 SOUL.md 與設排程）

1. **建立資料夾**：側邊欄 **Bots** → `+` → **新增資料夾** → 命名 `Deal Radar Team`
2. **建立 2 隻 Bot（只填名字即可，其餘空白）**，建完拖進 `Deal Radar Team`：
   - `deal-builder`：
     - 建議模型：Codex（或 Claude）
     - 權限：預設即可（專案內修改一律開 PR）
     - 專案：綁定 `tw-deal-radar`
   - `deal-chief`：
     - 建議模型：Claude
     - 權限：⚠️ 建議設「**請求核准**（Ask for approval）」確保發布前必問你
     - 專案：綁定 `tw-deal-radar`
3. **（選用）建立聯動群組**：Bots → `+` → **建立群組** → 命名 `導購戰情室` → 加入 `deal-builder`、`deal-chief`

## 建好空殼後的 0-Token 每日排程（附 `--precheck`）

```bash
# 每日 08:05（台北時間）：先跑純腳本 run_precheck.sh，無新資料或無異動直接跳過（0 Token！）
orca automations create \
  --name "每日導購選品與文案草稿（0-Token Precheck）" \
  --bot deal-chief \
  --trigger "5 8 * * *" \
  --timezone "Asia/Taipei" \
  --precheck "bash /Users/ckchiu/tw-deal-radar/scripts/pipeline/run_precheck.sh" \
  --prompt "今日有新異動的精算商品已寫入 /Users/ckchiu/tw-deal-radar/data/scored/latest.json。請依 SOUL.md 流程：1) 挑出 Top 5-10 鉤子品存 data/picks/；2) 撰寫去廣告味台灣口語文案至 drafts/；3) 跑 3_lint_compliance.py 直到全數通過；4) 整理精簡審核表送 Needs you 等 CK 核准（未核准前絕不執行 4_publish.py --approve）。"
```
