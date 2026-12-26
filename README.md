# TW-DealRadar｜台灣電商雙軌選品與套利情報系統（MVP）

針對 **「酷澎（含 WOW 會員雙價）／momo／Yahoo／蝦皮／7-11 賣貨便」** 設計的雙軌套利與分潤監控專案，徹底取代無法保存歷史資料、受限搜尋快取且忽略 2026 新費率的 ChatGPT 排程。

## 核心特色

1. **2026/12/11 台灣蝦皮最新費率精準引擎**：
   - 內建 **蝦皮方案一（免運專案 6.5%）** vs **方案二（系統預設每單固定 NT$65）** 自動試算與防虧警示。
   - 支援 **大促日加收 4%**、**金流處理費 2.5%（含買家運費基數）**、**較長備貨加收**、**鍋具材積包材分級**、**WOW 月費攤提**與**信用卡回饋疊加**。
   - 同步對照 **7-11 賣貨便** 與 **LINE 社群團購**，快速判斷是否該避開蝦皮高抽成。
2. **雙軌自動化分流（Track A / B / C）**：
   - 🟢 **Track A（實貨套利）**：真實淨利率 ≥ 20%、單件淨利 ≥ NT$60，區分蝦皮可行與賣貨便／團購可行。
   - 🟡 **Track B（組合包套利）**：百元以下廚房耗材自動試算 3～5 件組合包，避開低客單費率陷阱。
   - 🔵 **Track C（零庫存聯盟分潤＆短影音選題）**：針對高銷量、限購、閃購但套利空間不足的商品，自動產出社群快報與 30 秒短影音腳本草稿（含合規利益揭露警語）。
3. **60 款 SKU 資料庫（SQLite）＋每日價格快照進版控**：
   - 內建 **60 款種子 SKU**（四大品牌鍋具＋高複購清潔耗材＋收納／親子小物），以型號／GTIN 正規化，杜絕含蓋／不含蓋與多規格混價。
   - 每日進價與他網低價寫入 `data/price_history.csv`（跟著 Git 走），任何環境建置時回灌，30 日中位數與歷史低價才算得出來。
   - 自動追蹤歷史最低價、近 30 日中位數價格、真實降幅與評價增量。
4. **酷澎未登入公開雙價解析器 + 瀏覽器一鍵補登**：
   - 依 PoC 驗證結果，解析酷澎公開商品頁的 `normal_price`、`wow_price`、`is_first_order`、`sold_ratio`、`monthly_buyers` 與 `review_count`。
   - 附帶 `bookmarklet/quick_capture.js`，人工滑蝦皮成交頁或酷澎頁面時 1 秒複製結構化 JSON 匯入資料庫。
5. **LINE Messaging API 即時警報**：
   - 採用現行可用的 **LINE Messaging API（Push Message）**（註：LINE Notify 已於 2025/03 停用），僅在達標或突破歷史低價時推播，不再發送「本輪無資料」雜訊。

> ⚠️ **合規提醒**：若後續串接 Coupang Partners API，請遵守官方「只查不存」條款——API 僅用於即時查詢與產生分潤短網址，**切勿將 Partners API 回傳寫入長期比價資料庫**；且嚴禁自買自賺，推廣社群須事先於後台登錄並加註利益揭露聲明。

---

## 快速開始（5 分鐘跑起來）

### 1. 建立虛擬環境並安裝依賴
```bash
cd ~/tw-deal-radar
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
# 若要啟用 Playwright 自動開啟酷澎公開頁：
# playwright install chromium
```

### 2. 初始化資料庫（匯入 60 款種子 SKU）
```bash
PYTHONPATH=src python3 -m tw_deal_radar.cli init-db
```

### 3. 在終端機產出雙軌評估報表（不需安裝額外套件即可執行）
```bash
PYTHONPATH=src python3 -m tw_deal_radar.cli report
```

### 4. 啟動 Streamlit 互動式儀表板
```bash
PYTHONPATH=src streamlit run app/dashboard.py
```

### 5. 設定 LINE Messaging API 推播（選用）
1. 前往 [LINE Developers Console](https://developers.line.biz/) 建立一個 Messaging API Channel。
2. 取得 **Channel Access Token (long-lived)** 與您的 **User ID / Group ID**。
3. 複製環境設定檔並填入：
   ```bash
   cp .env.example .env
   ```
4. 測試推播（加上 `--dry-run` 可先在終端機預覽訊息不實際發送）：
   ```bash
   PYTHONPATH=src python3 -m tw_deal_radar.cli notify-test --dry-run
   ```

---

## 專案目錄結構

```text
tw-deal-radar/
├── app/dashboard.py              # Streamlit 雙軌儀表板 & 2026 費率試算器
├── bookmarklet/quick_capture.js  # 瀏覽器一鍵擷取酷澎/蝦皮價格小工具
├── config/affiliate.example.json # 聯盟分潤轉鏈與自訂網域範本（實際 config/affiliate.json 不進 Git）
├── data/seed_skus.json           # 60 款種子 SKU 主檔與初始基準價格
├── data/price_history.csv        # 每日價格快照（排程寫入，進版控）
├── data/affiliate_links.csv      # 原始網址 → 分潤短網址對照表（手動貼上）
├── docs/orca-bots/               # Orca 2-Bot（deal-builder / deal-chief）SOUL.md 與開箱清單
├── functions/api/click.js        # Cloudflare Pages Function：外連點擊統計
├── scripts/pipeline/             # 0-Token 五階段純腳本管線（1_fetch ~ 5_parse + run_precheck.sh）
├── src/tw_deal_radar/
│   ├── affiliate.py              # 多平台分潤轉鏈（支援 domain_templates 零改碼擴充）與佣金精算
│   ├── platform_scrapers.py      # 5 大電商公開搜尋解析器（PChome/momo/Yahoo/ETMall/Shopee API）
│   ├── compliance_linter.py      # 台灣導購硬性風控檢查（醫療詞/大陸用語/反灌水原價/分潤警語）
│   ├── report_parser.py          # 蝦皮／酷澎 CSV 週報精算（含跨店整車歸因比例）
│   ├── price_verifier.py         # 跨平台真實市價核實引擎（攔截灌水原價與他站更貴假特價）
│   ├── link_guard.py             # 網域白名單、錯字修正、搜尋關鍵字清理、分潤連結套用
│   ├── price_history.py          # 每日價格快照寫入與回灌
│   ├── og_image.py               # 每期分享預覽圖（1200×630）
│   ├── config.py                 # 2026/12/11 蝦皮/賣貨便/團購費率設定
│   ├── db.py                     # SQLite 資料庫與時間序列分析查詢
│   ├── profit_engine.py          # 多通路淨利引擎、組合包反推、雙軌分流器
│   ├── coupang_parser.py         # 酷澎雙價解析器 & Playwright 抓取 PoC
│   ├── notifier_line.py          # LINE Messaging API 推播與去重
│   ├── content_helper.py         # Track C 短影音腳本與社群推播文案產生器
│   └── cli.py                    # CLI 入口指令
└── tests/                        # 完整單元測試（39 項）
```

## 對外雲端部署指南（Cloudflare Pages / Netlify / Render / GitHub Pages）

本專案已同時備妥 **純靜態互動網頁版（`web/`，不休眠、免費、手機秒開）** 與 **完整 Python Streamlit 版（`app/dashboard.py`）**，所有敏感金鑰（`LINE_CHANNEL_ACCESS_TOKEN`、`LINE_TARGET_ID`）一律透過平台環境變數或 GitHub Secrets 注入，**不會進程式碼**。

### Step 0：先將本機專案推上 GitHub Public Repo
1. 在 GitHub 建立一個空倉庫（例如 `tw-deal-radar`，設為 **Public**）。
2. 在本機專案目錄執行：
   ```bash
   git remote add origin https://github.com/<你的GitHub帳號>/tw-deal-radar.git
   git push -u origin main
   ```

### 方式一：Cloudflare Pages（最推薦｜全球 CDN、無限流量、不休眠）
1. 登入 Cloudflare Dashboard → **Workers & Pages** → **Create** → **Pages** → **Connect to Git**，選取 `tw-deal-radar`。
2. 填入建置設定（與 `wrangler.toml` 一致）：
   - **Build command**: `PYTHONPATH=src python3 -m tw_deal_radar.cli build-web`
   - **Build output directory**: `web`
3. 按下 Deploy，約 30 秒即取得對外網址 `https://tw-deal-radar.pages.dev`！

### 方式二：Netlify（拖曳即可上線或連 GitHub 自動部署）
- 專案根目錄已內建 `netlify.toml`。登入 Netlify → **Add new site** → **Import an existing project** → 選擇 GitHub Repo 即可自動偵測並部署（或直接將本機 `web/` 資料夾拖曳到 Netlify Drop 立即上線）。

### 方式三：Render（部署完整 Python Streamlit 儀表板）
- 專案根目錄已內建 `render.yaml`。登入 Render → **New +** → **Blueprint** → 連結 GitHub Repo，填入 `LINE_CHANNEL_ACCESS_TOKEN` 與 `LINE_TARGET_ID` 即可啟動雲端 Streamlit 網站。

### 方式四：GitHub Pages + GitHub Actions 定時 LINE 推播
1. 在 GitHub Repo 的 **Settings → Pages → Source** 選擇 **GitHub Actions**，推上 `main` 即自動發佈至 `https://<你的帳號>.github.io/tw-deal-radar/`。
2. 在 **Settings → Secrets and variables → Actions** 新增 `LINE_CHANNEL_ACCESS_TOKEN` 與 `LINE_TARGET_ID`，`.github/workflows/scheduled-line-alert.yml` 將自動於台灣時間每日 **12:05 與 19:05**（酷澎 WOW 閃購時段）發送雙軌快報至您的 LINE（只有達標或突破歷史低價時才發）。

## Windows 排程機（取代 Mac）

一次性設定（在 Windows 那台）：

1. 安裝 **Git for Windows**（含 Git Credential Manager）、**Python 3.10+**（勾選 Add to PATH）、**Claude Code**（`claude` 指令要能用，並先在終端機執行一次 `claude` 完成登入）。
2. 取得程式並安裝套件：
   ```powershell
   git clone https://github.com/chikai0712/tw-deal-radar.git $HOME\tw-deal-radar
   cd $HOME\tw-deal-radar
   py -3 -m pip install Pillow
   ```
3. 先手動跑一次（不推送）確認沒問題，再帶 `-Push` 跑一次確認推得上去：
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\run_windows_daily.ps1
   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\run_windows_daily.ps1 -Push
   ```
4. 註冊排程（每天 09:00 起每 3 小時，09/12/15/18/21）：
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install_windows_task.ps1
   ```
   紀錄檔在 `logs\scheduled.log`；要 24 小時不間斷改用 `-Runs 8`。排程以你的帳號執行，需保持登入（鎖定畫面可以），電腦睡眠時會被喚醒執行。

> 換到 Windows 後，請停用 Mac 的 launchd 排程，避免兩台同時推送：
> `launchctl bootout gui/$(id -u) ~/Library/LaunchAgents/com.ckchiu.tw-deal-radar.daily.plist`

## 每日發布流程（唯一寫入者：一台排程機）

```
09/12/15/18/21  Windows 工作排程器 → scripts\run_windows_daily.ps1 -Push
              （或 Mac：scripts/run_local_daily.sh --push）
        ├─ 自動切回 main（有未提交修改就中止，不動你的工作）
        ├─ build-web --sync-market --record-history --with-digest --provider claude-cli
        │     他網比價 → 價格快照 → 多平台情報 → 跨網核實 → 桌面 Claude 編輯 → 連結守門
        └─ commit web/ + data/price_history.csv → push origin main → Cloudflare Pages 自動更新
12:05 / 19:05  GitHub Actions：只讀 main 的資料發 LINE 推播（不 commit，不會覆蓋懶人包）
```

* 懶人包每期都有固定網址：`/d/YYYY-MM-DD.html`（LINE／Threads 文案會帶這個網址），並自動產生 `sitemap.xml`、`robots.txt` 與分享預覽圖 `og/YYYY-MM-DD.png`。
* 不重新抓資料、只重產頁面：`PYTHONPATH=src python3 -m tw_deal_radar.cli render-pages`

## Orca 自動化運作流程（0-Token 五階段腳本 ＋ 2-Bot 分工 ＋ 真人拍板）

核心原則：**確定性抓價、精算、比價防呆、合規過濾、報表統計一律走純 Python 腳本（0 Token、不會算錯）；需要商業判斷與台灣口語語感的事才喚醒 AI。**

### 一、每日 08:05 自動流程

```text
08:05  [0-Token 純腳本守門] scripts/pipeline/run_precheck.sh
       ├─ 1_fetch_deals.py   抓多平台情報（PTT/PChome/ETMall/新聞/酷澎 SKU/inbox）
       │                     ＋分潤平台關鍵字抓取（Yahoo/momo/Shopee；403 自動降級不中斷）
       │                     → 輸出 data/raw/YYYY-MM-DD.json
       └─ 2_calc_metrics.py  跨平台實測比價（嚴禁使用賣家灌水原價，自動剔除他站更貴假特價）
                             ＋套用 config/affiliate.json 分潤轉鏈＋精算 2026 淨利與預估佣金
                             → 輸出 Top 30 至 data/scored/latest.json
          │
          ├─ 無新資料或價格無異動 ──▶ exit 10（Orca --precheck 直接略過，0 Token！）
          └─ 有新異動 ──▶ 喚醒 deal-chief（Claude）
                              ├─ 從 Top 30 挑出 5–10 款鉤子品 → data/picks/YYYY-MM-DD.json
                              ├─ 撰寫去廣告味台灣口語文案（Threads/LINE/短影音）→ drafts/YYYY-MM-DD/
                              ├─ 強制執行 3_lint_compliance.py（擋醫療詞/大陸用語/無依據折數/缺分潤警語）
                              └─ 全部通過（exit 0）→ 整理審核表送進 Orca Needs you 等真人拍板

09:00  【真人主理人 5 分鐘審核】勾選要發的商品、確認文案 → 回覆核准

核准後  [0-Token 發布] deal-chief 執行 4_publish.py --date YYYY-MM-DD --approve
       ├─ 發布前強制再跑一次 3_lint_compliance.py 複檢
       ├─ 重建靜態站 web/data.json（推 GitHub 自動更新 Cloudflare Pages）
       ├─ 打包今日待發稿至 drafts/published/YYYY-MM-DD/
       └─ （選加 --push-line）透過 LINE Messaging API 推播社群
```

### 二、每週日 20:00 分潤週報閉環

1. 將蝦皮分潤／酷澎後台下載的週報 CSV 放入 `data/reports_in/`（已加入 `.gitignore` 不進 Git）。
2. Orca 排程 `--precheck` 檢查 `data/reports_in/*.csv`（無新檔則 **0 Token 略過**）。
3. 有檔案時先跑 `scripts/pipeline/5_parse_reports.py` 精算總訂單、GMV、佣金、各品類轉單率與**跨店整車歸因比例**（寫入 `data/stats/weekly.json`），再喚醒 `deal-chief` 產出策略建議，移交 `deal-builder` 更新篩選公式並開 PR。

### 三、兩隻 Orca Bot 權責邊界（詳見 `docs/orca-bots/`）

| Bot 名稱 | 底層代理 | 職責 | 讀寫邊界 |
|---|---|---|---|
| **`deal-builder`** | Antigravity（或 Codex） | 維運純腳本、修壞掉的爬蟲、更新篩選公式、跑單元測試開 PR | **只寫** `src/`、`scripts/`、`tests/`、`web/`；絕不寫行銷文案 |
| **`deal-chief`** | Claude | 讀 Top 30 選鉤子品、寫台灣口語文案、跑合規自檢、送 Needs you、核准後發布 | **只讀** `data/scored/`、`data/stats/`；**只寫** `data/picks/`、`drafts/`；絕不手算折扣或改 `scripts/` |

### 四、本機 5 階段腳本手動指令速查

```bash
# Stage 1：抓取多平台資料（可於 data/affiliate_keywords.txt 自訂每行一個關鍵字）
python3 scripts/pipeline/1_fetch_deals.py --date 2026-12-27

# Stage 2：跨平台反灌水比價＋分潤轉鏈＋Top 30 精算（加 --precheck 無異動回傳 exit 10）
python3 scripts/pipeline/2_calc_metrics.py --date 2026-12-27

# Stage 3：硬性台灣合規與防假折數檢查（有違規回傳 exit 2）
python3 scripts/pipeline/3_lint_compliance.py drafts/2026-12-27

# Stage 4：發布（預設 dry-run；加 --approve 才正式寫入，可加 --push-line / --push-threads）
python3 scripts/pipeline/4_publish.py --date 2026-12-27 --push-threads
python3 scripts/pipeline/4_publish.py --date 2026-12-27 --approve --push-threads

# 檢查目前生效的 Threads 帳號 handle（支援 .env 獨立帳號或 --threads-env 共用 ai-video-studio/.env.local）
python3 scripts/pipeline/4_publish.py --threads-whoami

# Stage 5：彙整 data/reports_in/*.csv 產出每週分潤與跨店歸因統計
python3 scripts/pipeline/5_parse_reports.py
```

---

## 自動分潤轉鏈設定（`config/affiliate.json`）

本機私密設定檔 `config/affiliate.json` 已被 `.gitignore` 排除，**絕不會進 Git**。

1. 複製範本建立本機設定檔：
   ```bash
   cp config/affiliate.example.json config/affiliate.json
   ```
2. 填入各平台追蹤模板（支援 `{url}` 與 `{url_encoded}`）：
   - **通路王（iChannels）Deep Link（新中央轉址）**：
     - 到通路王後台「推廣工具 → 網址自動轉換器」取得 `var oeya_member = "你的K值";`。
     - 模板格式：`https://product.mchannles.com/redirect_wa.php?k=你的K值&tourl={url_encoded}`
     - ⚠️ 只填入**已實測確認回傳 HTTP 302** 的合作品牌，**勿填入 `"default"`** 以免非合作網站變成「無效廣告」。
     - ⚠️ 通路王部分舊轉址網域（如 `oeya.com.tw`）已失效／遭停放，產生單品或首頁短鏈時統一使用 `product.mchannles.com`、`ibanana.biz`、`shoppingfun.co`、`easymall.co` 等仍在運作的轉址主機。
   - **聯盟網（Affiliates.One）**：
     - 品牌審核通過後，從自訂連結取得 `https://vbtrax.com/track/clicks/<編號>/<專屬碼>?subid_1=twdealradar&t={url_encoded}` 填入對應平台（如 `pchome`、`etmall`、`coupang`）。
   - **任意新品牌零改碼擴充**：
     - 直接在 `config/affiliate.json` 的 `"domain_templates"` 加一行 `"品牌網域": "模板"`（例如 `"imyfone.com"`、`"mi.com"`、`"taobao.com"`），不需修改程式碼即可自動轉鏈。
   - **僅支援首頁入口的品牌（如通路王酷澎首頁短鏈、NordVPN）**：
     - 存入 `"brand_home_links"` 供 `deal-chief` 撰寫文案時引用。
   - **蝦皮官方 Open API（選填）**：
     - 在 `.env` 填入 `SHOPEE_APP_ID` 與 `SHOPEE_APP_SECRET` 即可直接抓高佣商品與官方追蹤短網址。

---

## 換電腦從 GitHub 一鍵還原（搭配私有 `brain` 倉庫）

所有 Orca Bot 的 `SOUL.md`、`MEMORY.md`、代理程式設定、已註冊 GitHub 專案清單與 0-Token `--precheck` 排程，皆透過私有 `brain` 倉庫同步（自動正規化 `$HOME` 路徑並強制掃描阻擋任何密鑰外洩）：

```bash
# 舊電腦隨時更新備份並推上 GitHub
brain orca-export --push

# 新電腦登入 GitHub (gh auth login) 與安裝 Orca 後一鍵還原
git clone https://github.com/chikai0712/brain.git ~/brain
~/brain/install.sh
~/brain/scripts/orca_restore.sh
```

> 還原後再把本機私密檔（`config/affiliate.json`、`.env`）從加密備份補回即可開工。

---

## 分潤連結對照表（手動模式：酷澎 Partners／蝦皮分潤）

1. `PYTHONPATH=src python3 -m tw_deal_radar.cli affiliate-todo`：把還沒有分潤連結的酷澎／蝦皮／momo／Yahoo 網址補進 `data/affiliate_links.csv`。
2. 到各平台分潤後台產生短網址，貼進 `affiliate_url` 欄位並 commit。
3. 下次建置時，網站與懶人包的外連會自動改用分潤連結，並加上 `rel="sponsored"`。

程式不存放任何分潤金鑰，也不把 Partners API 回傳寫進比價資料庫（符合「只查不存」）。

## 流量與點擊統計

* **瀏覽量**：Cloudflare Dashboard → Workers & Pages → tw-deal-radar → Metrics → 啟用 **Web Analytics**（免程式碼、無 cookie）。
* **外連點擊**：前端會把點擊送到 `/api/click`。在 Pages 專案 Settings → Bindings 新增 **Analytics Engine**，變數名稱 `CLICKS`，即可用 SQL 查「哪則優惠最多人點」；未綁定時只寫到 Functions 日誌，不影響連結。

## 資料品質守門

* **他網更便宜**：他網公開價比進價低 3% 以上 → 改判「⚪ 他網更便宜」，不再列入套利。
* **原價疑灌水**：原價超過進價 3 倍 → 折扣不列入評分，並標示 ⚠️。
* **連結守門**：修正常見網域錯字（如 `ppt.cc` → `ptt.cc`）、不在白名單的網域直接移除連結、蝦皮／飛比搜尋關鍵字去掉價格日期等雜訊、同網址同標題去重。

## 執行測試

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```
