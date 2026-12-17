"""多引擎 AI 省錢懶人包主編（支援本機桌面 Claude / Codex CLI ＋ 雲端 Gemini / OpenAI API ＋ 規則降級）。

零額外 Python 依賴（純 stdlib subprocess + urllib.request）。
`provider="auto"` 自動偵測優先順序：
  1. 本機桌面 Claude Code CLI（`claude -p`，免額外 API 費）
  2. 本機桌面 OpenAI Codex CLI（`codex exec`，免額外 API 費）
  3. 雲端 Gemini API（環境變數 `GEMINI_API_KEY`）
  4. 雲端 OpenAI API（環境變數 `OPENAI_API_KEY`）
  5. 規則引擎降級（雲端排程未設金鑰時仍穩定產出）
"""
from __future__ import annotations

import glob
import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.request
from pathlib import Path
from typing import Any, Optional

VALID_CATEGORIES = ("featured", "coupon", "flash_sale", "points", "price_drop")

EDITOR_SYSTEM_PROMPT = """你是台灣人氣「省錢懶人包」的主編。請將以下從多平台（PTT 省錢／速食／超商板、PChome 限時瘋搶、ETMall 東森購物、台灣媒體優惠快訊、酷澎套利雷達、社群收件匣）蒐集的原始情報，去雜訊、去重複，整理成高質感、誠實、讀者立刻能用的繁體中文每日省錢懶人包。

編輯規則：
1. 嚴格過濾閒聊、重複貼文、過期或無具體優惠的資訊；相同優惠跨來源出現時合併為一則最完整的。
2. 每則務必輸出以下欄位：
   - merchant：商家／品牌名稱（如 7-11、全家、三商巧福、酷澎 Coupang、PChome 24h、ETMall 東森、GoShare、LINE Points）
   - source_platform：原始情報來源名稱
   - category：從 5 個值中擇一：
     * "featured"   今日超值精選（最殺／免費／必搶，選 5~7 則）
     * "coupon"     優惠券／代碼／買一送一／第二件折價
     * "flash_sale" 限時特價／電商下殺
     * "points"     點數／免費領／騎乘金／會員招待
     * "price_drop" 跨平台低價／酷澎套利精選
   - title：簡短清楚的主標題（14~36 字，去掉 [情報] 等多餘前綴）
   - price_highlight：醒目價格或點數亮點（如 "$119"、"免費"、"100 點"、"買一送一"、"$3,990"）
   - original_price：原價或對照價（如 "原價 $145"、"市價 $5,390"，無則填 ""）
   - badge_type："points"（點數／免費／騎乘金）| "percent"（折數／買一送一／第二件）| "price"（金額）
   - expiry：效期（如 "至 12/22"、"12/16-12/22"、"限時今日"，原文沒寫一律填 "效期未標示"）
   - conditions：關鍵使用條件、排除門市、限量名額或一句話推薦（18~55 字）
   - source_idx：務必填寫該情報在輸入陣列中的整數 `idx`（用以 100% 精準回填真實原始連結，嚴禁自行改寫或猜測官網首頁）
   - promo_code：若有優惠碼／折扣碼／兌換碼（例如 `50550`、`一起金GO盃`、`吉野家請你吃`），單獨抽出填在這裡；無則填 ""
   - url：必須原封不動複製該筆輸入資料的 `url`，絕不編造或自行改成首頁網址
   - score：划算程度 1~100 整數

請只輸出純 JSON 物件（不要任何 markdown 圍欄、不要任何前言或後記），結構：
{
  "editor_note": "今天最值得搶的亮點一句話總結（25~45 字，只能提實際收錄的優惠，不得誇大灌水原價）",
  "items": [ { ... } ]
}"""


def find_desktop_cli(name: str) -> Optional[str]:
    """尋找本機桌面 AI CLI（含 Homebrew 與 NVM 路徑，確保 launchd/非互動 shell 也能找到）。"""
    found = shutil.which(name)
    if found and (os.name != "nt" or found.lower().endswith(".exe")):
        return found
    home = Path.home()
    if os.name == "nt":
        # Windows：優先原生 .exe（Claude Code 原生安裝器放在 %USERPROFILE%\.local\bin），
        # 再找 npm 全域安裝的 .cmd；.exe 不經 cmd.exe 轉譯，參數（空字串、JSON）最不容易被吃掉
        appdata = os.environ.get("APPDATA", str(home / "AppData" / "Roaming"))
        localapp = os.environ.get("LOCALAPPDATA", str(home / "AppData" / "Local"))
        win_candidates = [
            str(home / ".local" / "bin" / f"{name}.exe"),
            str(Path(localapp) / "Programs" / name / f"{name}.exe"),
            str(Path(appdata) / "npm" / f"{name}.cmd"),
            str(Path(appdata) / "npm" / f"{name}.exe"),
        ]
        for path in win_candidates:
            if os.path.isfile(path):
                return path
        return shutil.which(name)
    candidates = [
        f"/opt/homebrew/bin/{name}",
        f"/usr/local/bin/{name}",
        str(home / ".local" / "bin" / name),
    ]
    candidates.extend(sorted(glob.glob(str(home / ".nvm" / "versions" / "node" / "*" / "bin" / name)), reverse=True))
    for path in candidates:
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return None


def _build_prompt(raw_items: list[dict[str, Any]], target_pick: int) -> str:
    compact = []
    for i, it in enumerate(raw_items, 1):
        compact.append({
            "idx": i,
            "source": it.get("source_platform", ""),
            "merchant": it.get("merchant", ""),
            "title": it.get("title", ""),
            "price": it.get("price_text", ""),
            "orig": it.get("orig_price_text", ""),
            "expiry": it.get("expiry", ""),
            "pop": it.get("popularity", 0),
            "url": it.get("url", ""),
            "detail": (it.get("raw_text") or "")[:180],
        })
    return (
        f"{EDITOR_SYSTEM_PROMPT}\n\n"
        f"以下是今日從多個台灣平台蒐集的 {len(compact)} 則候選情報。"
        f"請精選出最值得收錄的約 {target_pick} 則（最少 12 則、最多 {target_pick + 4} 則），"
        f"確保超商／速食／電商限時特價／點數免費／酷澎套利雷達都有代表性好康：\n\n"
        + json.dumps(compact, ensure_ascii=False)
    )


def _extract_json_obj(text: str) -> dict[str, Any]:
    s = (text or "").strip()
    if s.startswith("```"):
        s = re.sub(r"^```(?:json)?\s*", "", s)
        s = re.sub(r"\s*```$", "", s)
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", s, re.S)
        if not m:
            raise ValueError(f"AI 回傳非 JSON 格式：{s[:200]}")
        return json.loads(m.group(0))


def _call_claude_cli(prompt: str, cli_path: str, timeout: int = 180) -> dict[str, Any]:
    env = os.environ.copy()
    cli_dir = str(Path(cli_path).parent)
    env["PATH"] = os.pathsep.join([cli_dir, "/opt/homebrew/bin", "/usr/local/bin", env.get("PATH", "")])
    model = os.getenv("CLAUDE_CLI_MODEL", "haiku").strip()
    cmd = [
        cli_path,
        "-p",
        "--model",
        model,
        "--output-format",
        "text",
        "--tools",
        "",
        "--no-session-persistence",
        "--strict-mcp-config",
        "--mcp-config",
        '{"mcpServers":{}}',
    ]
    proc = subprocess.run(
        cmd,
        input=prompt,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=env,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"claude-cli 失敗 (code={proc.returncode}): {(proc.stderr or proc.stdout)[:300]}")
    return _extract_json_obj(proc.stdout)


def _call_codex_cli(prompt: str, cli_path: str, timeout: int = 180) -> dict[str, Any]:
    env = os.environ.copy()
    cli_dir = str(Path(cli_path).parent)
    env["PATH"] = os.pathsep.join([cli_dir, "/opt/homebrew/bin", "/usr/local/bin", env.get("PATH", "")])
    with tempfile.NamedTemporaryFile(suffix=".txt", delete=False) as tf:
        out_path = tf.name
    try:
        proc = subprocess.run(
            [cli_path, "exec", "--skip-git-repo-check", "--sandbox", "read-only", "-o", out_path, "-"],
            input=prompt,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=env,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"codex-cli 失敗 (code={proc.returncode}): {(proc.stderr or proc.stdout)[:300]}")
        content = Path(out_path).read_text(encoding="utf-8") if Path(out_path).exists() else proc.stdout
        return _extract_json_obj(content or proc.stdout)
    finally:
        try:
            os.unlink(out_path)
        except OSError:
            pass


def _call_gemini_api(prompt: str, api_key: str, model: str = "gemini-2.5-flash") -> dict[str, Any]:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
    payload = json.dumps({
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.2, "responseMimeType": "application/json"},
    }).encode("utf-8")
    req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=90) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return _extract_json_obj(data["candidates"][0]["content"]["parts"][0]["text"])


def _call_openai_api(prompt: str, api_key: str, model: str = "gpt-4o-mini", base_url: str = "https://api.openai.com/v1") -> dict[str, Any]:
    url = base_url.rstrip("/") + "/chat/completions"
    payload = json.dumps({
        "model": model,
        "temperature": 0.2,
        "response_format": {"type": "json_object"},
        "messages": [{"role": "user", "content": prompt}],
    }).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=90) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return _extract_json_obj(data["choices"][0]["message"]["content"])


def _normalize_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    cleaned: list[dict[str, Any]] = []
    seen: set[str] = set()
    for it in items:
        if not isinstance(it, dict):
            continue
        title = str(it.get("title") or "").strip()
        if not title:
            continue
        key = re.sub(r"\W+", "", title).lower()[:24]
        if key in seen:
            continue
        seen.add(key)
        cat = str(it.get("category") or "flash_sale").strip()
        if cat not in VALID_CATEGORIES:
            cat = "flash_sale"
        badge = str(it.get("badge_type") or "price").strip()
        if badge not in ("price", "points", "percent"):
            badge = "price"
        try:
            score = int(it.get("score") or 70)
        except (TypeError, ValueError):
            score = 70
        cleaned.append({
            "source_idx": it.get("source_idx"),
            "merchant": str(it.get("merchant") or it.get("source_platform") or "精選情報").strip()[:28],
            "source_platform": str(it.get("source_platform") or "多平台情報").strip()[:30],
            "category": cat,
            "title": title[:68],
            "price_highlight": str(it.get("price_highlight") or "").strip()[:24],
            "original_price": str(it.get("original_price") or "").strip()[:28],
            "badge_type": badge,
            "expiry": str(it.get("expiry") or "效期未標示").strip()[:28] or "效期未標示",
            "conditions": str(it.get("conditions") or "").strip()[:140],
            "promo_code": str(it.get("promo_code") or "").strip()[:24],
            "url": str(it.get("url") or "").strip(),
            "score": max(1, min(100, score)),
        })
    cleaned.sort(key=lambda x: x["score"], reverse=True)
    return cleaned


def analyze_with_rules(raw_items: list[dict[str, Any]], target_pick: int = 26) -> dict[str, Any]:
    _DATE_RE = re.compile(r"(\d{1,2}/\d{1,2}\s*[~～-]\s*\d{1,2}/\d{1,2}|至\s*\d{1,2}/\d{1,2}|限時[^\s，,。]{1,12})")
    _PRICE_RE = re.compile(r"(\$\s*[\d,]+|[\d,]+\s*元|買一送一|第[二2][杯件][^\s，,。]{1,6}|免費|[\d,]+\s*點|騎乘金\s*\d+)")
    _MERCHANTS = (
        "7-11", "全家", "萊爾富", "星巴克", "85度C", "麥當勞", "肯德基", "必勝客",
        "漢堡王", "摩斯", "三商巧福", "福勝亭", "吉野家", "酷澎", "全聯", "好市多",
        "新光三越", "GoShare", "LINE Point", "PChome", "ETMall", "momo", "Yahoo", "蝦皮", "熊貓",
    )
    out: list[dict[str, Any]] = []
    for it in raw_items:
        title = re.sub(r"^\[(?:情報|省錢|優惠)\]\s*", "", (it.get("title") or "").strip())
        if not title:
            continue
        raw = it.get("raw_text") or title
        src = it.get("source_platform") or ""
        merchant = it.get("merchant") or ""
        if not merchant:
            for m in _MERCHANTS:
                if m.lower() in raw.lower():
                    merchant = m
                    break
        merchant = merchant or src.split("（")[0] or "精選情報"
        price_hl = it.get("price_text") or ""
        if not price_hl:
            pm = _PRICE_RE.search(title) or _PRICE_RE.search(raw)
            price_hl = pm.group(1) if pm else ""
        expiry = it.get("expiry") or ""
        if not expiry:
            dm = _DATE_RE.search(title) or _DATE_RE.search(raw)
            expiry = dm.group(1) if dm else "效期未標示"

        low = (title + " " + raw[:120]).lower()
        if "套利雷達" in src or "etmall" in low:
            cat, badge = "price_drop", "price"
        elif any(k in low for k in ("免費", "點數", "line point", "騎乘金", "領取", "招待")):
            cat, badge = "points", "points"
        elif any(k in low for k in ("優惠券", "代碼", "買一送一", "截圖", "第二杯", "半價")):
            cat, badge = "coupon", "percent"
        else:
            cat, badge = "flash_sale", "price"

        score = 60 + min(28, int(it.get("popularity") or 0) // 2)
        if it.get("discount_pct"):
            score += min(15, int(it["discount_pct"] // 3))
        if "免費" in title:
            score += 10

        lines = [ln.strip() for ln in raw.splitlines()[1:] if ln.strip() and not ln.strip().startswith("http")]
        cond = (" ".join(lines)[:90]) if lines else f"來源：{src}，實際條件與價格以原連結為準。"

        out.append({
            "merchant": merchant,
            "source_platform": src,
            "category": cat,
            "title": title,
            "price_highlight": price_hl,
            "original_price": it.get("orig_price_text") or "",
            "badge_type": badge,
            "expiry": expiry,
            "conditions": cond,
            "url": it.get("url") or "",
            "score": min(99, score),
        })

    picked = _normalize_items(out)[:target_pick]
    for it in picked[:min(6, len(picked))]:
        it["category"] = "featured"
    return {
        "engine": "rules",
        "model": "rule-based-v1",
        "editor_note": "今日由自動規則引擎彙整多平台優惠；本機執行可直呼桌面 Claude / Codex CLI 進行深度 AI 編輯。",
        "items": picked,
    }


def _balanced_sample(raw_items: list[dict[str, Any]], max_input: int) -> list[dict[str, Any]]:
    """跨來源輪流抽樣，避免單一平台（如 PChome 35 則）把其他平台擠出 AI 視窗。"""
    if len(raw_items) <= max_input:
        return list(raw_items)
    buckets: dict[str, list[dict[str, Any]]] = {}
    for it in raw_items:
        src = (it.get("source_platform") or "other").split("（")[0]
        buckets.setdefault(src, []).append(it)
    out: list[dict[str, Any]] = []
    keys = list(buckets.keys())
    idx = 0
    while len(out) < max_input and keys:
        next_keys = []
        for k in keys:
            if idx < len(buckets[k]):
                out.append(buckets[k][idx])
                if len(out) >= max_input:
                    break
                if idx + 1 < len(buckets[k]):
                    next_keys.append(k)
        keys = next_keys
        idx += 1
    return out


def _extract_price_num(text: str) -> Optional[float]:
    if not text:
        return None
    m = re.search(r"\$\s*([\d,]+(?:\.\d+)?)|([\d,]+(?:\.\d+)?)\s*元", str(text))
    if not m:
        return None
    raw = (m.group(1) or m.group(2) or "").replace(",", "")
    try:
        v = float(raw)
        return v if v > 0 else None
    except ValueError:
        return None


def _discount_zh(discount_pct: Optional[float]) -> str:
    """將省下百分比（例如 75% → 2.5 折）轉為台灣習慣的折數表示。"""
    if discount_pct is None or discount_pct <= 0 or discount_pct >= 100:
        return ""
    zhe = round((100.0 - discount_pct) / 10.0, 1)
    if zhe <= 0 or zhe >= 10:
        return ""
    return f"{zhe:g} 折"


_PROMO_CODE_RE = re.compile(
    r"(?:(?:輸入\s*)?(?:優惠碼|折扣碼|兌換碼|序號|代碼))\s*[:：為「『【(（\s]*([A-Za-z0-9\u4e00-\u9fff]{3,16})"
)
_PROMO_STOPWORDS = {"折扣", "優惠", "優惠碼", "折扣碼", "兌換碼", "序號", "代碼", "即可", "活動", "使用", "限定", "會員", "免費", "折價", "專區"}


def extract_promo_code(text: str) -> str:
    """從標題／內文精準抽取優惠碼／代碼（如 50550、一起金GO盃、吉野家請你吃）。"""
    for m in _PROMO_CODE_RE.finditer(text or ""):
        code = m.group(1).strip("）」』】.,;!? ")
        if len(code) < 3 or code in _PROMO_STOPWORDS:
            continue
        if any(code.startswith(sw) for sw in ("即可", "享", "領取", "消費", "滿")):
            continue
        return code
    return ""


def enrich_profit_metrics(
    items: list[dict[str, Any]],
    raw_items: list[dict[str, Any]],
    trimmed_items: Optional[list[dict[str, Any]]] = None,
    min_arbitrage_cards: int = 5,
) -> list[dict[str, Any]]:
    """
    1. 強制 URL 落地校驗（URL Grounding Gate）：徹底防堵 AI 幻覺網址與錯拼（如 ppt.cc）。
    2. 自動抽取優惠碼（promo_code）供前端一鍵複製。
    3. 補齊精確價差、折數與 2026 費率精算淨利，並確保高淨利套利 SKU 必被收錄。
    """
    by_idx: dict[int, dict[str, Any]] = {}
    for i, r in enumerate(trimmed_items or raw_items, 1):
        by_idx[i] = r

    valid_urls: set[str] = set()
    by_url: dict[str, dict[str, Any]] = {}
    by_title: list[tuple[str, dict[str, Any]]] = []
    radar_pool: list[dict[str, Any]] = []

    for r in raw_items:
        u = (r.get("url") or "").strip()
        au = (r.get("article_url") or "").strip()
        if u:
            valid_urls.add(u)
            by_url[u] = r
        if au:
            valid_urls.add(au)
            by_url.setdefault(au, r)
        nt = re.sub(r"\W+", "", (r.get("title") or "")).lower()
        if nt:
            by_title.append((nt, r))
        if r.get("est_net_profit") is not None:
            radar_pool.append(r)

    def _find_raw(it: dict[str, Any]) -> Optional[dict[str, Any]]:
        # 1) 優先用 source_idx 精準對應
        sidx = it.get("source_idx")
        try:
            if sidx is not None and int(sidx) in by_idx:
                return by_idx[int(sidx)]
        except (TypeError, ValueError):
            pass
        # 2) 用真實 URL 對應
        u = (it.get("url") or "").strip()
        if u and u in by_url:
            return by_url[u]
        # 3) 用標題關鍵字重疊對應
        nt = re.sub(r"\W+", "", (it.get("title") or "")).lower()
        if len(nt) >= 4:
            best_r = None
            best_overlap = 0
            for r_nt, r in by_title:
                if nt[:8] in r_nt or r_nt[:8] in nt:
                    return r
                # 計算 2-gram 重疊度找最相近原文
                t_bi = {nt[j:j + 2] for j in range(len(nt) - 1)}
                r_bi = {r_nt[j:j + 2] for j in range(len(r_nt) - 1)}
                ov = len(t_bi & r_bi)
                if ov > best_overlap and ov >= 3:
                    best_overlap = ov
                    best_r = r
            if best_r is not None:
                return best_r
        return None

    def _fill_one(it: dict[str, Any], raw: Optional[dict[str, Any]]) -> dict[str, Any]:
        c = dict(it)
        c.pop("source_idx", None)

        # URL Grounding Gate：絕不接受不在 raw_items 白名單內的 AI 編造／拼錯網址
        ai_url = (c.get("url") or "").strip()
        if ai_url not in valid_urls:
            if raw and (raw.get("url") or raw.get("article_url")):
                c["url"] = (raw.get("url") or raw.get("article_url") or "").strip()
            else:
                # 修正常見拼錯（ppt.cc -> ptt.cc）
                c["url"] = ai_url.replace("://www.ppt.cc/", "://www.ptt.cc/").replace("://ppt.cc/", "://www.ptt.cc/")
        if raw and raw.get("article_url") and not c.get("url"):
            c["url"] = raw["article_url"]

        # 補齊優惠碼
        if not c.get("promo_code"):
            c["promo_code"] = extract_promo_code(
                f"{c.get('title', '')} {c.get('conditions', '')} {(raw or {}).get('raw_text', '')[:250]}"
            )

        buy = (raw or {}).get("buy_price") or _extract_price_num(c.get("price_highlight", ""))
        ref = (raw or {}).get("ref_price") or _extract_price_num(c.get("original_price", ""))
        if buy is not None and ref is not None and ref <= buy:
            ref = None
        spread = (raw or {}).get("spread_amount")
        if spread is None and buy is not None and ref is not None and ref > buy:
            spread = round(ref - buy, 1)
        disc = (raw or {}).get("discount_pct")
        if disc is None and buy is not None and ref is not None and ref > buy:
            disc = round((1.0 - buy / ref) * 100.0, 1)

        net_profit = (raw or {}).get("est_net_profit")
        net_margin = (raw or {}).get("est_net_margin_pct")
        if net_profit is not None and float(net_profit) <= 0:
            net_profit = None
            net_margin = None
        best_ch = (raw or {}).get("best_channel") or ""
        action_tag = (raw or {}).get("action_tag") or ""

        if raw and raw.get("verification_status"):
            c["verification_status"] = raw["verification_status"]
        if raw and raw.get("market_comparisons"):
            c["market_comparisons"] = raw["market_comparisons"]
        if raw and raw.get("feebee_search_url"):
            c["feebee_search_url"] = raw["feebee_search_url"]
            c["shopee_search_url"] = raw.get("shopee_search_url", "")

        if not action_tag:
            low = f"{c.get('title', '')} {c.get('price_highlight', '')}".lower()
            if net_profit is not None and net_profit >= 60 and (net_margin or 0) >= 20:
                action_tag = "🟢 實貨可套利"
            elif c.get("badge_type") == "points" or "免費" in low:
                action_tag = "🎁 免費／點數"
            elif disc is not None and disc >= 50:
                action_tag = "🔥 破盤半價以下"
            elif spread is not None and spread >= 500:
                action_tag = "⚡ 明顯價差"
            elif "買一送一" in low or "買2送2" in low or c.get("category") == "coupon":
                action_tag = "🎟️ 買一送一／優惠券"
            elif disc is not None and disc >= 20:
                action_tag = "⚡ 限時下殺"
            else:
                action_tag = "📌 精選情報"

        c["buy_price"] = round(float(buy), 1) if buy is not None else None
        c["ref_price"] = round(float(ref), 1) if ref is not None else None
        c["spread_amount"] = round(float(spread), 0) if spread is not None and spread > 0 else None
        c["discount_pct"] = round(float(disc), 1) if disc is not None and disc > 0 else None
        c["discount_zh"] = _discount_zh(c["discount_pct"])
        c["est_net_profit"] = round(float(net_profit), 0) if net_profit is not None else None
        c["est_net_margin_pct"] = round(float(net_margin), 1) if net_margin is not None else None
        c["best_channel"] = best_ch
        c["action_tag"] = action_tag
        # 若前置比價已判定為 unverified 且非精算套利 SKU，絕不允許 AI 帶回未核實的灌水原價／現省金額
        if c.get("verification_status") == "unverified" and c.get("est_net_profit") is None:
            c["ref_price"] = None
            c["spread_amount"] = None
            c["discount_pct"] = None
            c["discount_zh"] = ""
            c["original_price"] = ""
        return c

    enriched = [_fill_one(it, _find_raw(it)) for it in items]

    # 確保高淨利套利 SKU（來自 2026 費率精算引擎）至少有 min_arbitrage_cards 筆出現在懶人包中
    existing_keys = {re.sub(r"\W+", "", (it.get("title") or "")).lower()[:16] for it in enriched}
    current_arb = sum(1 for it in enriched if (it.get("est_net_profit") or 0) >= 60)
    if current_arb < min_arbitrage_cards and radar_pool:
        radar_pool.sort(key=lambda r: (float(r.get("est_net_profit") or 0), float(r.get("est_net_margin_pct") or 0)), reverse=True)
        for r in radar_pool:
            if current_arb >= min_arbitrage_cards:
                break
            if float(r.get("est_net_profit") or 0) < 60:
                continue
            rk = re.sub(r"\W+", "", (r.get("title") or "")).lower()[:16]
            if rk in existing_keys:
                continue
            existing_keys.add(rk)
            card = _fill_one(
                {
                    "merchant": r.get("merchant") or "酷澎 Coupang",
                    "source_platform": r.get("source_platform") or "酷澎套利雷達",
                    "category": "price_drop",
                    "title": r.get("title") or "",
                    "price_highlight": r.get("price_text") or "",
                    "original_price": r.get("orig_price_text") or "",
                    "badge_type": "price",
                    "expiry": r.get("expiry") or "即時監控",
                    "conditions": f"最佳通路 {r.get('best_channel', '')}，進貨 {r.get('price_text', '')} → 市場賣 {r.get('orig_price_text', '')}。",
                    "url": r.get("url") or "",
                    "score": int(r.get("popularity") or 88),
                },
                r,
            )
            enriched.append(card)
            current_arb += 1

    return enriched


def edit_deals_with_ai(
    raw_items: list[dict[str, Any]],
    provider: str = "auto",
    max_input: int = 85,
    target_pick: int = 26,
) -> dict[str, Any]:
    trimmed = _balanced_sample(raw_items, max_input)
    if not trimmed:
        return {"engine": "empty", "model": "", "editor_note": "本期無可用情報。", "items": []}

    prompt = _build_prompt(trimmed, target_pick)
    prov = (provider or "auto").strip().lower()

    claude_bin = find_desktop_cli("claude")
    codex_bin = find_desktop_cli("codex")
    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    openai_key = os.getenv("OPENAI_API_KEY", "").strip()
    openai_base = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").strip()

    if prov == "auto":
        if claude_bin:
            prov = "claude-cli"
        elif codex_bin:
            prov = "codex-cli"
        elif gemini_key:
            prov = "gemini"
        elif openai_key:
            prov = "openai"
        else:
            prov = "rules"

    if prov == "claude-cli":
        if not claude_bin:
            raise RuntimeError("找不到本機桌面 Claude CLI（claude），請確認已安裝或改用其他 provider。")
        print(f"  [AI] 呼叫本機桌面 Claude CLI（{claude_bin}）分析 {len(trimmed)} 則情報...")
        parsed = _call_claude_cli(prompt, claude_bin)
        return {
            "engine": "claude-cli",
            "model": "Claude Desktop CLI",
            "editor_note": str(parsed.get("editor_note") or "").strip(),
            "items": enrich_profit_metrics(_normalize_items(parsed.get("items") or []), raw_items, trimmed_items=trimmed),
        }

    if prov == "codex-cli":
        if not codex_bin:
            raise RuntimeError("找不到本機桌面 Codex CLI（codex），請確認已安裝或改用其他 provider。")
        print(f"  [AI] 呼叫本機桌面 Codex CLI（{codex_bin}）分析 {len(trimmed)} 則情報...")
        parsed = _call_codex_cli(prompt, codex_bin)
        return {
            "engine": "codex-cli",
            "model": "Codex Desktop CLI",
            "editor_note": str(parsed.get("editor_note") or "").strip(),
            "items": enrich_profit_metrics(_normalize_items(parsed.get("items") or []), raw_items, trimmed_items=trimmed),
        }

    if prov == "gemini":
        if not gemini_key:
            raise RuntimeError("未設定 GEMINI_API_KEY。")
        model = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
        print(f"  [AI] 呼叫 Gemini API ({model}) 分析 {len(trimmed)} 則情報...")
        parsed = _call_gemini_api(prompt, gemini_key, model)
        return {
            "engine": "gemini",
            "model": model,
            "editor_note": str(parsed.get("editor_note") or "").strip(),
            "items": enrich_profit_metrics(_normalize_items(parsed.get("items") or []), raw_items, trimmed_items=trimmed),
        }

    if prov == "openai":
        if not openai_key:
            raise RuntimeError("未設定 OPENAI_API_KEY。")
        model = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
        print(f"  [AI] 呼叫 OpenAI API ({model}) 分析 {len(trimmed)} 則情報...")
        parsed = _call_openai_api(prompt, openai_key, model, openai_base)
        return {
            "engine": "openai",
            "model": model,
            "editor_note": str(parsed.get("editor_note") or "").strip(),
            "items": enrich_profit_metrics(_normalize_items(parsed.get("items") or []), raw_items, trimmed_items=trimmed),
        }

    print("  [AI] 使用規則引擎整理多平台情報。")
    res_r = analyze_with_rules(trimmed, target_pick)
    res_r["items"] = enrich_profit_metrics(res_r["items"], raw_items, trimmed_items=trimmed)
    return res_r
