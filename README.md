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
3. **300 款持久化 SKU 資料庫（SQLite）**：
   - 內建來自前期研究整理的 **30 款黃金種子 SKU**（四大品牌鍋具＋高複購清潔耗材＋收納／親子小物），以型號／GTIN 正規化，杜絕含蓋／不含蓋與多規格混價。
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
cd /Users/LINEGO/.gemini/antigravity/scratch/tw-deal-radar
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
# 若要啟用 Playwright 自動開啟酷澎公開頁：
# playwright install chromium
```

### 2. 初始化資料庫（匯入 30 款黃金種子 SKU）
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
├── data/seed_skus.json           # 30 款種子 SKU 主檔與初始基準價格
├── src/tw_deal_radar/
│   ├── config.py                 # 2026/12/11 蝦皮/賣貨便/團購費率設定
│   ├── db.py                     # SQLite 資料庫與時間序列分析查詢
│   ├── profit_engine.py          # 多通路淨利引擎、組合包反推、雙軌分流器
│   ├── coupang_parser.py         # 酷澎雙價解析器 & Playwright 抓取 PoC
│   ├── notifier_line.py          # LINE Messaging API 推播與去重
│   ├── content_helper.py         # Track C 短影音腳本與社群推播文案產生器
│   └── cli.py                    # CLI 入口指令
└── tests/                        # 完整單元測試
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
2. 在 **Settings → Secrets and variables → Actions** 新增 `LINE_CHANNEL_ACCESS_TOKEN` 與 `LINE_TARGET_ID`，`.github/workflows/scheduled-line-alert.yml` 將自動於台灣時間每日 **12:05 與 19:05**（酷澎 WOW 閃購時段）發送雙軌快報至您的 LINE！

## 執行測試

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```
