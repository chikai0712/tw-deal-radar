# 分潤連結短網址壓縮指南（Threads 500 字回覆整合方案）

## 為什麼需要短網址？

當一則 Threads 貼文推薦 6 款商品（momo / Yahoo / 淘寶等）並套用通路王／聯盟網重導向模板後，因網址內含大量 URL 編碼中文字元，單條分潤連結常達 220～320 字；6 條連結就超過 1,435 字，加上商品名稱、分潤揭露與跨境海關實名揭露會達 1,757 字，遠超 Threads 單則回覆 500 字上限。

本專案已整合**可插拔的短網址壓縮架構**（`src/tw_deal_radar/url_shortener.py`），並內建 **Cloudflare Pages Functions + Workers KV 自架端點**（`functions/r/[code].js`、`functions/api/shorten.js`），直接沿用現有 `https://tw-deal-radar.pages.dev` 網站架構。

---

## 短網址服務可靠性評估對比（2026 實測與查證）

| 方案 / Provider | 單條短鏈長度 | 免費額度 | 連結到期 | 中間廣告頁 | Threads / Meta 封鎖風險 | 營運與參數保留實測 | 建議定位 |
|---|---|---|---|---|---|---|---|
| **`cloudflare_worker`（自架 Pages Functions + KV）** | 40 字（`pages.dev`）<br>~24 字（自訂短網域） | 10 萬次讀取/日<br>1,000 次寫入/日<br>1 GB KV 空間 | **永不過期** | 無（純 HTTP 302） | **極低**（自有網域、不受他人濫用連坐） | 本專案已部署 `tw-deal-radar.pages.dev`，零新增主機成本 | **長期唯一推薦（首選）** |
| **`short_io`（Short.io API）** | ~24 字（需自訂網域） | 終身 1,000 條連結<br>5 萬次點擊/月<br>最多 5 自訂網域 | 免費版不過期 | 無 | **低**（須綁自訂網域） | 成熟商業服務、REST API 完整；日發 6 條約 5.5 個月用完免費額度 | 備援方案（適合已有短網域但不自架 KV） |
| **`dub`（Dub.co API）** | ~24 字（自訂網域） | 每月僅 **25 條** | 免費版不過期 | 無 | **低**（自訂網域） | 額度過小（日發 6 條 4 天即滿） | 不適合高頻導購免費使用 |
| **Rebrandly** | ~24 字 | 每月僅 **10 條** | 免費版不過期 | 無 | 中～低 | 額度過小且免費版不支援外部自訂根網域 | 不推薦 |
| **Bitly（免費版）** | ~22 字 | 每月僅 **5 條** | 不過期 | **有強制廣告預覽頁** | 高 | 廣告插頁嚴重傷害導購轉換與分潤跳轉 | **絕對不採用** |
| **`tinyurl`（免 Key 端點）** | 28 字 | 無明文上限（有軟性限流） | 原則永不過期 | 無（實測 HTTP 301） | **中**（共用泛用網域，偶遭 Meta 誤殺或降權） | 2026-12-27 實測 momo 320 字 / Yahoo 290 字 / 淘寶 322 字皆 **HTTP 301、100% 完整保留編碼參數** | **僅作臨時過渡方案**（強烈建議儘快切至自架 Cloudflare） |
| **`is_gd`（免 Key 端點）** | 20 字 | 嚴格 IP 限流 | 原則不過期 | 無（實測 HTTP 301） | **高**（Meta 歷史封鎖率明顯高於 TinyURL） | 實測 301 完整保留參數，但 Meta 常直接拒發 | 僅作緊急備用，不建議用於 Threads |
| **`v.gd` / `da.gd`** | 18～20 字 | 無 SLA | — | `v.gd` 實測回傳 **HTTP 200 預覽插頁** | 高 | `v.gd` 破壞直跳；`da.gd` 為小型社群維護，營運風險高 | **不採用**（程式刻意不內建） |

---

## 6 款商品 Threads 回覆字數試算驗證

1. **單元測試範本實測**（2 momo + 2 Yahoo + 2 淘寶含 URL 編碼中文分潤連結 1,956 字 ＋ 商品簡稱 ＋ 分潤／跨境揭露 163 字）：
   - **壓縮前**：**2,119 字**（遠超 500 字上限）
   - **自架 `cloudflare_worker`（預設 `tw-deal-radar.pages.dev/r/xxxxxx`，40 字/條）**：**403 字**（現省 1,716 字，距 500 字尚餘 97 字）
   - **自架 `cloudflare_worker`（自訂短網域如 `go.deal.tw/r/xxxxxx`，27 字/條）**：**325 字**（現省 1,794 字，尚餘 175 字）
   - **過渡用 `tinyurl`（28 字/條）**：**331 字**（現省 1,788 字，尚餘 169 字）
2. **套用今日實案估算**（原 6 條分潤連結 1,435 字 ＋ 非網址文字 322 字 ＝ **1,757 字**）：
   - **自架 `cloudflare_worker`（預設 `tw-deal-radar.pages.dev/r/xxxxxx`，40 字 × 6 ＝ 240 字）**：`240 + 322 = 562 字`（商品標題精簡約 65 字即可 ≤ 500 字；或改用自訂短網域）
   - **自架 `cloudflare_worker`（自訂短網域 27 字 × 6 ＝ 162 字）**：`162 + 322 = 484 字`（原封不動直接 ≤ 500 字）
   - **過渡用 `tinyurl`（28 字 × 6 ＝ 168 字）**：`168 + 322 = 490 字`（原封不動直接 ≤ 500 字）

---

## 安全護欄（與既有 0 分潤阻擋／核准鎖完全相容）

1. **僅壓縮已驗證分潤連結**：`AffiliateUrlShortener` 呼叫任何 provider 前必先執行 `is_affiliate_url()`，非分潤原連結一律拒絕壓縮，**絕不將 0 分潤網址包成短網址來繞過 Stage 4（exit 4）防護**。
2. **本機持久化快取與稽核對照表（`data/short_links.json`，已列 `.gitignore`）**：
   - 完整紀錄 `short_url <-> original_affiliate_url` 與 `provider`，同連結不重複呼叫 API，切換 provider 時仍保留舊短鏈對照供稽核與日後遷移。
   - Stage 4（`4_publish.py`）稽核短網址時，必須命中對照表且其 `original_url` 重新通過 `is_affiliate_url()` 檢核才算有效分潤連結；任何未登錄或指向非分潤網址的短鏈仍會被 **exit 4** 阻擋。
3. **不破壞 `--confirm-draft-sha` 核准鎖**：
   - 短網址壓縮必須在 CK 審閱全文前完成（於 `shorten_draft_links.py` 或 `4_publish.py --shorten-drafts` dry-run 階段執行，產出壓縮後的 `draft_sha` 供 CK 確認）。
   - 若誤在 `--approve` 時同時帶入 `--shorten-drafts`，`4_publish.py` 直接以 **exit 3** 阻擋，杜絕核准後竄改草稿。
4. **Fail-safe 安全降級**：驗證回傳為合法且確實縮短的 HTTP(S) 網址；遇 API 異常自動重試後降級回原分潤連結並輸出明確錯誤，絕不靜默塞入壞連結。

---

## 自架 Cloudflare Pages Functions + KV 啟用步驟（5 分鐘）

本 repo 已內建 `functions/r/[code].js`（302 跳轉）與 `functions/api/shorten.js`（認證縮鏈 API），合併上 `main` 後 Cloudflare Pages 會自動部署，只需在 Cloudflare Dashboard 補上兩項綁定：

1. **建立 KV Namespace**：Cloudflare Dashboard → **Storage & Databases → Workers KV** → Create namespace（例如 `tw_deal_radar_short_links`）。
2. **綁定至 Pages 專案**：**Workers & Pages → `tw-deal-radar` → Settings → Bindings** → Add KV namespace：
   - Variable name：`SHORT_LINKS`
   - Namespace：`tw_deal_radar_short_links`
3. **設定加密 API Secret**：**Settings → Variables and Secrets** → Add Secret：
   - Name：`SHORTENER_API_KEY`（產生一組 32 字以上隨機字串，例如 `openssl rand -hex 24`）
   - （選填）若有自訂短網域，新增 Variable：`SHORT_BASE_URL` = `https://go.yourdomain.tw`
4. **本機 `.env` 設定**（不進 Git）：
   ```dotenv
   URL_SHORTENER_PROVIDER=cloudflare_worker
   URL_SHORTENER_ENDPOINT=https://tw-deal-radar.pages.dev/api/shorten
   URL_SHORTENER_API_KEY=<與 Cloudflare 相同的隨機密鑰>
   ```

---

## 常用指令

```bash
# 1. 在送審前壓縮草稿夾內已驗證的分潤連結（先加 --dry-run 可預覽字數）
python3 scripts/pipeline/shorten_draft_links.py drafts/2026-12-27 --dry-run
python3 scripts/pipeline/shorten_draft_links.py drafts/2026-12-27

# 2. 或在 Stage 4 dry-run 預覽階段一次完成壓縮＋合規檢核＋產生新版 draft_sha
python3 scripts/pipeline/4_publish.py --date 2026-12-27 --shorten-drafts --push-threads

# 3. 亦可在 Stage 2 針對 Top N 已套用分潤的商品預先壓縮（保留原 affiliate_url，另產 short_url / publish_url）
python3 scripts/pipeline/2_calc_metrics.py --date 2026-12-27 --shorten-urls
```
