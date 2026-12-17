"""每日多平台省錢懶人包匯出器（支援主站分頁 web/digest.json ＋ 獨立手機分享頁 web/digest.html ＋ 歷史刊期）。"""
from __future__ import annotations

import html
import json
import os
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional

from .ai_editor import edit_deals_with_ai
from .config import PROJECT_ROOT
from .db import DealRadarDB
from .link_guard import apply_links_to_digest_items
from .multi_sources import collect_multi_platform_deals
from .price_verifier import verify_digest_deals

DEFAULT_WEB_DIR = PROJECT_ROOT / "web"
SITE_ROOT = os.getenv("TW_DEAL_SITE_URL", "https://tw-deal-radar.pages.dev").rstrip("/")
PUBLIC_SITE_URL = f"{SITE_ROOT}/digest.html"


def issue_url(date_str: str) -> str:
    """每期固定網址（分享到 LINE／Threads 後內容不會隔天變掉，也方便搜尋引擎收錄）。"""
    return f"{SITE_ROOT}/d/{date_str}.html"

CATEGORY_META = [
    ("featured", "01", "💥", "精選", "今日超值精選"),
    ("coupon", "02", "🎟️", "優惠券", "優惠券・買一送一"),
    ("flash_sale", "03", "⚡", "限時特價", "限時特價與下殺"),
    ("points", "04", "🎁", "免費・點數", "點數與免費好康"),
    ("price_drop", "05", "📉", "跨平台低價", "酷澎套利・電商低價"),
]


def compute_profit_summary(items: list[dict[str, Any]]) -> dict[str, Any]:
    arb_items = [it for it in items if (it.get("est_net_profit") or 0) >= 60]
    top_profit = max((float(it.get("est_net_profit") or 0) for it in items), default=0.0)
    # 僅統計跨網核實為真低價（或 2026 精算套利）的商品價差與折數，避免第 2 杯 $10 誤算成 1.8 折
    verified_ecom = [
        it for it in items
        if it.get("verification_status") == "verified_cheaper" or (it.get("est_net_profit") or 0) >= 60
    ]
    top_spread = max((float(it.get("spread_amount") or 0) for it in verified_ecom), default=0.0)
    best_disc = max((float(it.get("discount_pct") or 0) for it in verified_ecom), default=0.0)
    zhe = round((100.0 - best_disc) / 10.0, 1) if 0 < best_disc < 100 else None
    return {
        "arbitrage_count": len(arb_items),
        "top_net_profit": int(round(top_profit)),
        "top_spread_amount": int(round(top_spread)),
        "best_discount_pct": round(best_disc, 1),
        "best_discount_zh": f"{zhe:g} 折" if zhe and zhe > 0 else "",
        "new_today_count": sum(1 for it in items if it.get("is_new_today")),
    }


def tag_new_today(items: list[dict[str, Any]], arch_dir: Path, today_date: str, lookback_days: int = 3) -> list[dict[str, Any]]:
    """比對最近 N 天歷史刊期，標記哪些是今日全新上榜的情報（is_new_today）。"""
    seen_urls: set[str] = set()
    seen_titles: set[str] = set()
    if arch_dir.exists():
        past_files = sorted(
            [p for p in arch_dir.glob("*.json") if p.name != "index.json" and p.stem != today_date],
            reverse=True,
        )[:lookback_days]
        for pf in past_files:
            try:
                old_dg = json.loads(pf.read_text(encoding="utf-8"))
                for oit in old_dg.get("items") or []:
                    u = (oit.get("url") or "").strip()
                    if u:
                        seen_urls.add(u)
                    nt = re.sub(r"\W+", "", (oit.get("title") or "")).lower()[:18]
                    if nt:
                        seen_titles.add(nt)
            except Exception:
                continue

    out = []
    for it in items:
        c = dict(it)
        u = (c.get("url") or "").strip()
        nt = re.sub(r"\W+", "", (c.get("title") or "")).lower()[:18]
        is_old = (bool(u) and u in seen_urls) or (bool(nt) and nt in seen_titles)
        c["is_new_today"] = not is_old
        out.append(c)
    return out


def build_line_digest_text(digest: dict[str, Any], share_url: str = PUBLIC_SITE_URL) -> str:
    items = digest.get("items") or []
    summary = digest.get("profit_summary") or compute_profit_summary(items)
    arb = sorted([it for it in items if (it.get("est_net_profit") or 0) >= 60],
                 key=lambda x: float(x.get("est_net_profit") or 0), reverse=True)
    top_spread = sorted([it for it in items if it not in arb],
                        key=lambda x: (float(x.get("spread_amount") or 0), float(x.get("score") or 0)), reverse=True)
    lines = [
        f"🔥【{digest.get('title', '省錢懶人包')}｜{digest.get('issue_label', '')}】",
        f"參考 {digest.get('raw_count', 0)} 則 → 收錄 {len(items)} 則｜"
        f"可套利 {summary['arbitrage_count']} 筆・最高淨利 +${summary['top_net_profit']:,}・最大價差省 ${summary['top_spread_amount']:,}",
    ]
    if digest.get("editor_note"):
        lines.append(f"💡 {digest['editor_note']}")
    if arb:
        lines.append("")
        lines.append("💰 今日實貨／組合套利精選：")
        for idx, it in enumerate(arb[:3], 1):
            np = int(it["est_net_profit"])
            nm = it.get("est_net_margin_pct") or 0
            ch = it.get("best_channel") or ""
            lines.append(f"{idx}. [{it['merchant']}] {it['title']} → 淨賺 +${np:,}（{nm:.0f}%｜{ch}）")
    lines.append("")
    lines.append("💥 今日最大價差／必搶優惠：")
    for idx, it in enumerate(top_spread[:4], 1):
        sp = it.get("spread_amount")
        zh = it.get("discount_zh")
        if sp and sp > 0:
            tag = f"【{it.get('price_highlight', '')}｜現省 ${int(sp):,}" + (f"・{zh}" if zh else "") + "】"
        elif it.get("price_highlight"):
            tag = f"【{it['price_highlight']}】"
        else:
            tag = ""
        lines.append(f"{idx}. [{it['merchant']}] {it['title']} {tag}")
    lines.append("")
    lines.append(f"👉 完整 {len(items)} 則懶人包＋利潤排行：\n{share_url}")
    lines.append("※ 本頁記錄刊出時的價格與條件，部分連結含分潤。")
    return "\n".join(lines)


def build_threads_digest_text(digest: dict[str, Any], share_url: str = PUBLIC_SITE_URL) -> str:
    items = digest.get("items") or []
    top = [it for it in items if it.get("category") == "featured"][:4] or items[:4]
    lines = [
        f"{digest.get('issue_label', '')} 省錢懶人包出刊！",
        f"今天從 {digest.get('raw_count', 0)} 則多平台情報幫大家精選 {len(items)} 則真正划算的：",
        "",
    ]
    for it in top:
        hl = f" → {it['price_highlight']}" if it.get("price_highlight") else ""
        lines.append(f"・{it['merchant']}：{it['title']}{hl}")
    lines.append("")
    lines.append(f"完整版跟原連結在這裡 👉 {share_url}")
    lines.append("#省錢情報 #台灣優惠 #懶人包 #酷澎 #超商優惠")
    return "\n".join(lines)


def _esc(val: Any) -> str:
    return html.escape(str(val or ""), quote=True)


def _render_profit_box(it: dict[str, Any]) -> str:
    net_p = it.get("est_net_profit")
    net_m = it.get("est_net_margin_pct")
    best_ch = _esc(it.get("best_channel") or "")
    buy_p = it.get("buy_price")
    ref_p = it.get("ref_price")
    spread = it.get("spread_amount")
    disc = it.get("discount_pct")
    zh = _esc(it.get("discount_zh") or "")
    hl = _esc(it.get("price_highlight") or "")
    orig = _esc(it.get("original_price") or "")

    comps = it.get("market_comparisons") or []
    comps_html = ""
    if comps:
        comp_str = " · ".join(f"{_esc(x['store'])} ${int(x['price']):,}" for x in comps[:4])
        comps_html = f'<div class="pbox-comps">✅ 跨網實測比價：{comp_str}</div>'

    # 1. 套利型（精算淨利 >= 60）
    if net_p is not None and float(net_p) >= 60:
        margin_html = f'<span class="pbox-pill-arb">淨利率 {float(net_m):.1f}%</span>' if net_m is not None else ""
        ch_html = f'<span class="pbox-ch">{best_ch}</span>' if best_ch else ""
        flow_html = (
            f'<div class="pbox-sub">進貨 ${int(buy_p):,} → 市場賣 ${int(ref_p):,}（價差 ${int(ref_p - buy_p):,}）</div>'
            if (buy_p and ref_p) else ""
        )
        return (
            '<div class="pbox pbox-arb">'
            f'<div class="pbox-top"><span class="pbox-big-arb">💰 預估淨利 +${int(net_p):,}</span>'
            f'{margin_html}{ch_html}</div>'
            f'{flow_html}{comps_html}'
            '</div>'
        )

    # 2. 有明確價差／折數的電商特價（僅顯示經跨網核實後的真實價差）
    if spread is not None and float(spread) > 0:
        pct = min(95, max(8, int(round(float(disc or 0)))))
        disc_part = f"（{zh}）" if zh else (f"（-{int(round(float(disc)))}%）" if disc else "")
        save_badge = f"🔥 比他站省 ${int(spread):,}{disc_part}"
        orig_txt = f"<s>{orig}</s>" if orig else (f"<s>他站最低 ${int(ref_p):,}</s>" if ref_p else "")
        main_p = hl or (f"${int(buy_p):,}" if buy_p else "")
        return (
            '<div class="pbox pbox-deal">'
            f'<div class="pbox-top"><span class="pbox-big-deal">{main_p}</span>'
            f'<span class="pbox-save">{save_badge}</span></div>'
            f'<div class="pbox-sub">{orig_txt}</div>'
            f'<div class="pbox-bar"><div class="pbox-bar-fill" style="width:{pct}%"></div></div>'
            f'{comps_html}'
            '</div>'
        )

    # 3. 免費／點數／買一送一，或未核實他站市價的商品（只顯示實價，絕不吹灌水原價）
    if hl:
        if it.get("badge_type") == "points":
            return f'<div class="pbox pbox-pts"><span class="pbox-big-pts">🎁 {hl}</span><span class="pbox-sub-inline">零成本／高回饋</span></div>'
        if it.get("verification_status") == "unverified":
            return f'<div class="pbox pbox-pts"><span class="pbox-big-deal">{hl}</span><span class="pbox-sub-inline">尚未跨網核實他站市價（不採計賣家自訂原價）</span></div>'
        orig_inline = f' <span class="pbox-sub-inline">（{orig}）</span>' if orig else ""
        return f'<div class="pbox pbox-pts"><span class="pbox-big-deal">{hl}</span>{orig_inline}{comps_html}</div>'
    return ""


def _meta_description(digest: dict[str, Any]) -> str:
    items = digest.get("items") or []
    s = digest.get("profit_summary") or compute_profit_summary(items)
    bits = [f"{digest.get('issue_label', '')} 台灣省錢懶人包：精選 {len(items)} 則優惠"]
    if s.get("arbitrage_count"):
        bits.append(f"可套利 {s['arbitrage_count']} 筆")
    if s.get("top_spread_amount"):
        bits.append(f"最大現省 ${int(s['top_spread_amount']):,}")
    if s.get("best_discount_zh"):
        bits.append(f"最殺 {s['best_discount_zh']}")
    heads = "、".join((it.get("merchant") or "")[:8] for it in items[:4] if it.get("merchant"))
    tail = f"。含 {heads} 等，全部先跨平台比價再收錄。" if heads else "。全部先跨平台比價再收錄。"
    return ("｜".join(bits) + tail)[:155]


def render_head_meta(title: str, description: str, canonical: str, og_image: str = "") -> str:
    """SEO 與 LINE／Threads／FB 分享預覽卡片需要的 meta。"""
    t, d, c = _esc(title), _esc(description), _esc(canonical)
    img = _esc(og_image)
    tags = [
        f'<meta name="description" content="{d}" />',
        f'<link rel="canonical" href="{c}" />',
        '<meta property="og:type" content="article" />',
        '<meta property="og:site_name" content="TW-DealRadar" />',
        '<meta property="og:locale" content="zh_TW" />',
        f'<meta property="og:title" content="{t}" />',
        f'<meta property="og:description" content="{d}" />',
        f'<meta property="og:url" content="{c}" />',
        f'<meta name="twitter:card" content="{"summary_large_image" if img else "summary"}" />',
        f'<meta name="twitter:title" content="{t}" />',
        f'<meta name="twitter:description" content="{d}" />',
        '<meta name="theme-color" content="#c94732" />',
        '<link rel="manifest" href="/manifest.webmanifest" />',
    ]
    if img:
        tags += [
            f'<meta property="og:image" content="{img}" />',
            '<meta property="og:image:width" content="1200" />',
            '<meta property="og:image:height" content="630" />',
            f'<meta name="twitter:image" content="{img}" />',
        ]
    return "\n  ".join(tags)


def render_standalone_digest_html(
    digest: dict[str, Any],
    archive_list: list[dict[str, Any]],
    canonical_url: Optional[str] = None,
    og_image_url: str = "",
) -> str:
    """產出獨立手機版暖米色報紙風懶人包網頁（web/digest.html，強調利潤與價差重點）。"""
    title = _esc(digest.get("title") or "TW-DealRadar 省錢懶人包")
    issue_label = _esc(digest.get("issue_label") or "")
    window_text = _esc(digest.get("window_text") or "")
    raw_count = int(digest.get("raw_count") or 0)
    items = digest.get("items") or []
    summary = digest.get("profit_summary") or compute_profit_summary(items)
    editor_note = _esc(digest.get("editor_note") or "")
    disclosure = _esc(digest.get("disclosure") or "本頁記錄刊出時的價格與條件，部分連結含分潤。")
    engine_label = _esc(f"{digest.get('engine', '')} ({digest.get('model', '')})")
    source_stats = digest.get("source_stats") or {}

    by_cat: dict[str, list[dict[str, Any]]] = {code: [] for code, *_ in CATEGORY_META}
    sources: list[str] = []
    for it in items:
        c = it.get("category") or "flash_sale"
        by_cat.setdefault(c, []).append(it)
        s = it.get("source_platform") or ""
        if s and s not in sources:
            sources.append(s)

    tabs = [f'<button class="tab-btn active" data-tab="all">全部 <span class="tab-cnt">{len(items)}</span></button>']
    for code, _, emoji, short_name, _ in CATEGORY_META:
        cnt = len(by_cat.get(code) or [])
        if cnt:
            tabs.append(f'<button class="tab-btn" data-tab="{code}">{emoji} {short_name} <span class="tab-cnt">{cnt}</span></button>')

    src_btns = ['<button class="src-btn active" data-src="all">全部來源</button>']
    for s in sources:
        src_btns.append(f'<button class="src-btn" data-src="{_esc(s)}">{_esc(s)}</button>')

    sections = []
    for code, num, emoji, _, heading in CATEGORY_META:
        cat_items = by_cat.get(code) or []
        if not cat_items:
            continue
        cards = []
        for it in cat_items:
            pbox = _render_profit_box(it)
            url = _esc(it.get("affiliate_url") or it.get("url") or "")
            rel = "sponsored noopener" if it.get("affiliate_url") else "noopener noreferrer"
            label = f"（{_esc(it['link_label'])}）" if it.get("link_label") else ""
            link_html = (
                f'<a class="card-link" href="{url}" target="_blank" rel="{rel}" data-track="digest-page" '
                f'data-track-id="{_esc(it.get("title", ""))}">立即查看{label} ↗</a>'
                if url else '<span class="card-link muted">現場活動・無網址</span>'
            )
            extra_links = []
            if it.get("shopee_search_url"):
                extra_links.append(f'<a class="card-sub-link" href="{_esc(it["shopee_search_url"])}" target="_blank" rel="noopener noreferrer">🔍 蝦皮</a>')
            if it.get("feebee_search_url"):
                extra_links.append(f'<a class="card-sub-link" href="{_esc(it["feebee_search_url"])}" target="_blank" rel="noopener noreferrer">🔍 飛比</a>')
            promo_code = (it.get("promo_code") or "").strip()
            promo_btn = (
                f'<button type="button" class="promo-copy-btn" data-code="{_esc(promo_code)}">📋 複製代碼：{_esc(promo_code)}</button>'
                if promo_code else ""
            )
            cond = _esc(it.get("conditions") or "")
            tag = _esc(it.get("action_tag") or "")
            new_badge = '<span class="new-badge">🆕 新上榜</span>' if it.get("is_new_today") else ""
            is_arb = "1" if (it.get("est_net_profit") or 0) >= 60 else "0"
            search_hay = _esc(f"{it.get('merchant','')} {it.get('title','')} {it.get('conditions','')} {promo_code}".lower())
            cards.append(f"""
        <article class="deal-card" data-category="{_esc(code)}" data-source="{_esc(it.get('source_platform', ''))}" data-arb="{is_arb}" data-search="{search_hay}">
          <div class="card-meta">
            {new_badge}
            {f'<span class="act-tag">{tag}</span>' if tag else ''}
            <span class="merchant-pill">{_esc(it.get('merchant', ''))}</span>
            <span class="expiry-text">{_esc(it.get('expiry', '效期未標示'))}</span>
            <span class="source-chip">{_esc(it.get('source_platform', ''))}</span>
          </div>
          <h3 class="card-title">{_esc(it.get('title', ''))}</h3>
          {pbox}
          {promo_btn}
          {f'<p class="card-cond">{cond}</p>' if cond else ''}
          <div class="card-foot">{link_html}<div class="foot-right">{''.join(extra_links)}</div></div>
        </article>""")
        sections.append(f"""
      <section class="deal-section" data-section="{code}">
        <div class="section-head">
          <span class="sec-num">{num}</span>
          <h2>{emoji} {heading}</h2>
          <span class="sec-count">{len(cat_items)} 則</span>
        </div>
        <div class="card-list">{''.join(cards)}</div>
      </section>""")

    stats_line = " · ".join(f"{_esc(k)} {v}" for k, v in source_stats.items() if v)
    arch_links = "".join(
        f'<a class="arch-item" href="/d/{_esc(a["date"])}.html">{_esc(a["issue_label"])}（{a["count"]} 則）</a>'
        for a in archive_list[:20]
    )
    canonical = canonical_url or issue_url(str(digest.get("date") or ""))
    head_meta = render_head_meta(
        f"{digest.get('title') or 'TW-DealRadar 省錢懶人包'}｜{digest.get('issue_label') or ''}",
        _meta_description(digest),
        canonical,
        og_image_url,
    )

    return f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{title}｜{issue_label}</title>
  {head_meta}
  <style>
    :root {{
      --bg:#f8f3ea; --paper:#fffdf8; --ink:#2b241d; --muted:#766a5e;
      --line:#e4dacb; --accent:#c94732; --accent-soft:#fdebe7;
      --gold:#f7d469; --gold-ink:#5a3e00; --arb:#0f7a4b; --arb-bg:#e8f8f0;
    }}
    * {{ box-sizing:border-box; }}
    body {{
      margin:0; background:var(--bg); color:var(--ink);
      font-family:-apple-system,BlinkMacSystemFont,"PingFang TC","Noto Sans TC","Microsoft JhengHei",sans-serif;
      line-height:1.55;
    }}
    .wrap {{ max-width:580px; margin:0 auto; padding:16px 14px 48px; }}
    .masthead {{
      background:var(--paper); border:1.5px solid var(--ink); border-radius:16px;
      padding:16px; box-shadow:3px 3px 0 rgba(43,36,29,.12);
    }}
    .mast-top {{ display:flex; justify-content:space-between; align-items:center; gap:8px; flex-wrap:wrap; }}
    .mast-title {{ margin:0; font-size:22px; font-weight:800; }}
    .back-link {{ font-size:12px; color:var(--accent); text-decoration:none; font-weight:700; }}
    .issue-row {{ display:flex; align-items:center; gap:8px; margin-top:8px; flex-wrap:wrap; }}
    .issue-badge {{
      background:var(--gold); color:var(--gold-ink); border:1px solid #d4a72c;
      font-weight:700; font-size:13px; padding:2px 10px; border-radius:7px;
    }}
    .kpi-strip {{ display:grid; grid-template-columns:repeat(4,1fr); gap:8px; margin-top:12px; }}
    @media (max-width:480px) {{ .kpi-strip {{ grid-template-columns:repeat(2,1fr); }} }}
    .kpi-tile {{ background:#fbf6ec; border:1px solid var(--line); border-radius:10px; padding:8px 10px; }}
    .kpi-tile span {{ display:block; font-size:11px; color:var(--muted); }}
    .kpi-tile strong {{ font-size:16px; font-weight:800; color:var(--ink); }}
    .kpi-tile.arb {{ background:var(--arb-bg); border-color:#9de0be; }}
    .kpi-tile.arb strong {{ color:var(--arb); }}
    .kpi-tile.deal {{ background:var(--accent-soft); border-color:#f4b8ae; }}
    .kpi-tile.deal strong {{ color:var(--accent); }}
    .archive-wrap {{ position:relative; }}
    .archive-btn {{
      background:#f3ece0; border:1px solid var(--line); color:var(--muted);
      font-size:12px; padding:3px 10px; border-radius:7px; cursor:pointer;
    }}
    .archive-menu {{
      display:none; position:absolute; top:112%; left:0; min-width:200px;
      background:var(--paper); border:1.5px solid var(--ink); border-radius:10px;
      padding:6px; z-index:30; box-shadow:0 8px 20px rgba(0,0,0,.12);
    }}
    .archive-menu.open {{ display:block; }}
    .arch-item {{
      display:block; width:100%; text-align:left; background:none; border:0; text-decoration:none;
      padding:6px 10px; font-size:13px; color:var(--ink); border-radius:6px; cursor:pointer;
    }}
    .arch-item:hover {{ background:var(--accent-soft); }}
    .meta-lines {{ margin-top:10px; font-size:12.5px; color:var(--muted); }}
    .meta-lines strong {{ color:var(--ink); }}
    .editor-note {{
      margin:10px 0 0; padding:8px 10px; background:#fbf6ec;
      border-left:3px solid var(--accent); border-radius:4px; font-size:13px;
    }}
    .tabs {{ display:flex; gap:6px; overflow-x:auto; padding:12px 0 6px; scrollbar-width:none; }}
    .tabs::-webkit-scrollbar,.src-bar::-webkit-scrollbar {{ display:none; }}
    .tab-btn {{
      flex:0 0 auto; background:var(--paper); border:1.5px solid var(--line);
      color:var(--ink); font-size:13px; font-weight:600; padding:7px 12px;
      border-radius:11px; cursor:pointer;
    }}
    .tab-btn.active {{ background:var(--accent-soft); border-color:var(--accent); color:var(--accent); }}
    .tab-cnt {{ font-size:11px; opacity:.78; margin-left:2px; }}
    .src-bar {{ display:flex; gap:6px; overflow-x:auto; padding:4px 0 8px; scrollbar-width:none; }}
    .src-btn {{
      flex:0 0 auto; background:transparent; border:1px solid var(--line);
      color:var(--muted); font-size:11.5px; padding:3px 9px; border-radius:999px; cursor:pointer;
    }}
    .src-btn.active {{ background:var(--ink); border-color:var(--ink); color:#fff; }}
    .disclosure {{ font-size:11.5px; color:var(--muted); margin:2px 2px 12px; }}
    .deal-section {{ margin-bottom:20px; }}
    .section-head {{ display:flex; align-items:center; gap:8px; margin:0 0 10px; }}
    .sec-num {{
      font-size:12px; font-weight:800; border:1.5px solid var(--ink);
      border-radius:6px; padding:1px 6px; background:var(--paper);
    }}
    .section-head h2 {{ margin:0; font-size:16.5px; font-weight:800; }}
    .sec-count {{ margin-left:auto; font-size:12px; color:var(--muted); }}
    .card-list {{ display:flex; flex-direction:column; gap:10px; }}
    .deal-card {{
      background:var(--paper); border:1.2px solid #d9cdbc; border-radius:14px;
      padding:13px 14px; box-shadow:0 2px 6px rgba(43,36,29,.04);
    }}
    .card-meta {{ display:flex; align-items:center; gap:6px; flex-wrap:wrap; font-size:12px; margin-bottom:6px; }}
    .act-tag {{ font-size:11px; font-weight:800; background:#2b241d; color:#fff; padding:2px 7px; border-radius:6px; }}
    .merchant-pill {{ font-weight:700; }}
    .expiry-text {{ color:var(--muted); }}
    .source-chip {{
      margin-left:auto; font-size:11px; color:var(--muted);
      background:#f4eee3; padding:1px 7px; border-radius:999px;
    }}
    .card-title {{ margin:2px 0 8px; font-size:15.5px; font-weight:700; line-height:1.4; }}
    .pbox {{ border-radius:10px; padding:9px 11px; margin:6px 0 8px; }}
    .pbox-arb {{ background:var(--arb-bg); border:1.5px solid #68c99a; border-left:4px solid var(--arb); }}
    .pbox-deal {{ background:#fff3f0; border:1.2px solid #f4c1b8; border-left:4px solid var(--accent); }}
    .pbox-pts {{ background:#fef8e3; border:1.2px solid #ebd182; border-left:4px solid #d4a72c; }}
    .pbox-top {{ display:flex; align-items:center; gap:8px; flex-wrap:wrap; }}
    .pbox-big-arb {{ color:var(--arb); font-size:18px; font-weight:900; }}
    .pbox-pill-arb {{ background:var(--arb); color:#fff; font-size:11.5px; font-weight:800; padding:2px 8px; border-radius:999px; }}
    .pbox-ch {{ background:#fff; border:1px solid #8bd4af; color:var(--arb); font-size:11px; font-weight:700; padding:1px 7px; border-radius:6px; }}
    .pbox-big-deal {{ color:var(--accent); font-size:18px; font-weight:900; }}
    .pbox-save {{ background:var(--accent); color:#fff; font-size:12px; font-weight:800; padding:2px 8px; border-radius:7px; }}
    .pbox-big-pts {{ color:var(--gold-ink); font-size:16px; font-weight:900; }}
    .pbox-sub {{ font-size:12.5px; color:#4f463d; margin-top:4px; font-weight:600; }}
    .pbox-sub-inline {{ font-size:12px; color:var(--muted); margin-left:6px; }}
    .pbox-bar {{ height:5px; background:#f5dbd5; border-radius:999px; overflow:hidden; margin-top:6px; }}
    .pbox-bar-fill {{ height:100%; background:linear-gradient(90deg,#e76f51,#c94732); border-radius:999px; }}
    .pbox-comps {{ margin-top:6px; font-size:11.5px; color:#165b3a; background:rgba(15,122,75,.08); padding:4px 8px; border-radius:6px; font-weight:600; }}
    .card-cond {{ margin:4px 0 8px; font-size:13px; color:#5a5046; }}
    .new-badge {{ font-size:10.5px; font-weight:800; background:#e0f2fe; color:#0369a1; border:1px solid #7dd3fc; padding:1px 6px; border-radius:6px; }}
    .promo-copy-btn {{ display:inline-block; margin:2px 0 7px; background:#fff7ed; color:#9a3412; border:1.2px dashed #ea580c; border-radius:8px; padding:4px 10px; font-size:12px; font-weight:800; cursor:pointer; }}
    .promo-copy-btn:hover {{ background:#ffedd5; }}
    .card-foot {{ display:flex; justify-content:space-between; align-items:center; gap:8px; padding-top:6px; border-top:1px dashed var(--line); }}
    .foot-right {{ display:flex; gap:8px; }}
    .card-sub-link {{ color:#5a5046; font-size:12px; font-weight:700; text-decoration:none; background:#f3ece0; padding:2px 7px; border-radius:6px; }}
    .search-box {{ width:100%; margin-top:10px; padding:8px 12px; border:1.2px solid var(--line); border-radius:10px; background:var(--paper); font-size:13px; color:var(--ink); }}
    .card-link {{ color:var(--accent); font-size:13px; font-weight:700; text-decoration:none; }}
    .card-link.muted {{ color:var(--muted); font-weight:500; }}
    .footer {{ margin-top:24px; text-align:center; font-size:11.5px; color:var(--muted); }}
    .hidden {{ display:none !important; }}
  </style>
</head>
<body>
  <div class="wrap">
    <header class="masthead">
      <div class="mast-top">
        <h1 class="mast-title">{title}</h1>
        <a class="back-link" href="index.html">📡 返回雙軌套利雷達 ↗</a>
      </div>
      <div class="issue-row">
        <span class="issue-badge">{issue_label}</span>
        <div class="archive-wrap">
          <button class="archive-btn" id="archBtn" type="button">過往刊期 ▾</button>
          <div class="archive-menu" id="archMenu">{arch_links}</div>
        </div>
        <span style="font-size:11px;color:var(--muted);margin-left:auto;">{engine_label}</span>
      </div>
      <div class="kpi-strip">
        <div class="kpi-tile arb"><span>🟢 可套利精選</span><strong>{summary['arbitrage_count']} 筆</strong></div>
        <div class="kpi-tile arb"><span>💰 單件最高淨利</span><strong>+${summary['top_net_profit']:,}</strong></div>
        <div class="kpi-tile deal"><span>🔥 最大現省價差</span><strong>${summary['top_spread_amount']:,}</strong></div>
        <div class="kpi-tile deal"><span>📉 最殺折數</span><strong>{_esc(summary['best_discount_zh'] or '—')}</strong></div>
      </div>
      <div class="meta-lines">
        <div>資料區間：{window_text}</div>
        <div>參考 <strong>{raw_count}</strong> 則情報・本期收錄 <strong>{len(items)}</strong> 則</div>
        {f'<div style="font-size:11.5px;margin-top:2px;">來源：{stats_line}</div>' if stats_line else ''}
      </div>
      {f'<p class="editor-note">{editor_note}</p>' if editor_note else ''}
    </header>

    <input class="search-box" id="searchBox" type="search" placeholder="🔍 搜尋商品、品牌、優惠碼、信用卡..." />
    <nav class="tabs">{''.join(tabs)}</nav>
    <div class="src-bar">{''.join(src_btns)}</div>
    <div class="disclosure">{disclosure}</div>
    <main>{''.join(sections)}</main>
    <footer class="footer">TW-DealRadar 多平台 AI 省錢懶人包</footer>
  </div>
  <script>
    const archBtn = document.getElementById('archBtn');
    const archMenu = document.getElementById('archMenu');
    archBtn?.addEventListener('click', (e) => {{ e.stopPropagation(); archMenu.classList.toggle('open'); }});
    document.addEventListener('click', () => archMenu?.classList.remove('open'));
    let curTab = 'all', curSrc = 'all', curQ = '';
    function applyFilter() {{
      document.querySelectorAll('.deal-section').forEach(sec => {{
        const tabOk = curTab === 'all' || sec.dataset.section === curTab;
        let vis = 0;
        sec.querySelectorAll('.deal-card').forEach(c => {{
          const srcOk = curSrc === 'all' || c.dataset.source === curSrc;
          const qOk = !curQ || (c.dataset.search || '').includes(curQ);
          const show = tabOk && srcOk && qOk;
          c.classList.toggle('hidden', !show);
          if (show) vis++;
        }});
        sec.classList.toggle('hidden', vis === 0);
      }});
    }}
    document.getElementById('searchBox')?.addEventListener('input', (e) => {{
      curQ = (e.target.value || '').trim().toLowerCase();
      applyFilter();
    }});
    document.querySelectorAll('.promo-copy-btn').forEach(btn => btn.addEventListener('click', () => {{
      const code = btn.dataset.code || '';
      navigator.clipboard?.writeText(code);
      const old = btn.textContent;
      btn.textContent = '✅ 已複製：' + code;
      setTimeout(() => {{ btn.textContent = old; }}, 1400);
    }}));
    document.querySelectorAll('.tab-btn').forEach(b => b.addEventListener('click', () => {{
      document.querySelectorAll('.tab-btn').forEach(x => x.classList.remove('active'));
      b.classList.add('active'); curTab = b.dataset.tab; applyFilter();
    }}));
    document.addEventListener('click', (e) => {{
      const a = e.target.closest && e.target.closest('a[data-track]');
      if (!a || !navigator.sendBeacon) return;
      try {{
        navigator.sendBeacon('/api/click', new Blob([JSON.stringify({{kind: a.dataset.track, id: a.dataset.trackId || '', url: a.href, page: location.pathname}})], {{type: 'application/json'}}));
      }} catch (err) {{}}
    }}, true);
    document.querySelectorAll('.src-btn').forEach(b => b.addEventListener('click', () => {{
      document.querySelectorAll('.src-btn').forEach(x => x.classList.remove('active'));
      b.classList.add('active'); curSrc = b.dataset.src; applyFilter();
    }}));
  </script>
</body>
</html>
"""


def backfill_issue_pages(web_dir: Path, archive_list: list[dict[str, Any]]) -> int:
    """替過往刊期補產 /d/YYYY-MM-DD.html（只補缺的，不覆蓋已存在的頁面）。"""
    arch_dir = web_dir / "digest_archive"
    issue_dir = web_dir / "d"
    issue_dir.mkdir(parents=True, exist_ok=True)
    made = 0
    for a in archive_list:
        d = a.get("date") or ""
        out = issue_dir / f"{d}.html"
        src = arch_dir / f"{d}.json"
        if not d or out.exists() or not src.exists():
            continue
        try:
            dg = json.loads(src.read_text(encoding="utf-8"))
        except Exception:
            continue
        og = f"{SITE_ROOT}/og/{d}.png" if (web_dir / "og" / f"{d}.png").exists() else ""
        out.write_text(render_standalone_digest_html(dg, archive_list, canonical_url=issue_url(d), og_image_url=og), encoding="utf-8")
        made += 1
    return made


def write_sitemap(web_dir: Path, archive_list: list[dict[str, Any]]) -> None:
    urls = [(f"{SITE_ROOT}/", None), (PUBLIC_SITE_URL, None)]
    urls += [(issue_url(a["date"]), a["date"]) for a in archive_list if a.get("date")]
    body = "".join(
        f"  <url><loc>{html.escape(u)}</loc>{f'<lastmod>{d}</lastmod>' if d else ''}</url>\n" for u, d in urls
    )
    (web_dir / "sitemap.xml").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n' + body + "</urlset>\n",
        encoding="utf-8",
    )
    (web_dir / "robots.txt").write_text(
        f"User-agent: *\nAllow: /\nDisallow: /api/\nSitemap: {SITE_ROOT}/sitemap.xml\n", encoding="utf-8"
    )


def write_og_image(digest: dict[str, Any], out_path: Path) -> Optional[Path]:
    try:
        from .og_image import render_digest_og_image
    except Exception:
        return None
    try:
        return render_digest_og_image(digest, out_path)
    except Exception as err:  # 產圖失敗不應擋住懶人包發布
        print(f"  [OG 圖] 略過：{err}")
        return None


def rerender_digest_pages(web_dir: Optional[Path] = None) -> dict[str, Any]:
    """不重新抓資料：用現有 web/digest.json 重跑連結守門，重產 digest.html、/d/ 每期頁、OG 圖與 sitemap。"""
    target_dir = Path(web_dir) if web_dir else DEFAULT_WEB_DIR
    dg_path = target_dir / "digest.json"
    if not dg_path.exists():
        return {"ok": False, "reason": "web/digest.json 不存在"}
    digest = json.loads(dg_path.read_text(encoding="utf-8"))
    date_str = str(digest.get("date") or "")
    link_stats = apply_links_to_digest_items(digest.get("items") or [])
    digest["profit_summary"] = compute_profit_summary(digest.get("items") or [])
    digest["share_url"] = issue_url(date_str)
    digest["line_post"] = build_line_digest_text(digest, share_url=digest["share_url"])
    digest["threads_post"] = build_threads_digest_text(digest, share_url=digest["share_url"])
    payload = json.dumps(digest, ensure_ascii=False, indent=2)
    dg_path.write_text(payload, encoding="utf-8")
    arch_dir = target_dir / "digest_archive"
    arch_dir.mkdir(parents=True, exist_ok=True)
    if date_str:
        (arch_dir / f"{date_str}.json").write_text(payload, encoding="utf-8")
    idx_path = arch_dir / "index.json"
    archive_list = json.loads(idx_path.read_text(encoding="utf-8")) if idx_path.exists() else []
    for a in archive_list:
        if a.get("date") == date_str:
            a["count"] = len(digest.get("items") or [])

    og_url = ""
    og_path = write_og_image(digest, target_dir / "og" / f"{date_str}.png")
    if og_path:
        og_url = f"{SITE_ROOT}/og/{date_str}.png"
        (target_dir / "og" / "latest.png").write_bytes(Path(og_path).read_bytes())
    page_html = render_standalone_digest_html(digest, archive_list, canonical_url=issue_url(date_str), og_image_url=og_url)
    (target_dir / "digest.html").write_text(page_html, encoding="utf-8")
    (target_dir / "d").mkdir(parents=True, exist_ok=True)
    (target_dir / "d" / f"{date_str}.html").write_text(page_html, encoding="utf-8")
    idx_path.write_text(json.dumps(archive_list, ensure_ascii=False, indent=2), encoding="utf-8")
    backfilled = backfill_issue_pages(target_dir, archive_list)
    write_sitemap(target_dir, archive_list)
    return {"ok": True, "date": date_str, "links": link_stats, "backfilled": backfilled, "og": bool(og_path)}


def build_and_export_digest(
    db: Optional[DealRadarDB] = None,
    web_dir: Optional[Path] = None,
    provider: str = "auto",
    only_sources: Optional[list[str]] = None,
    max_input: int = 85,
    target_pick: int = 26,
    verify_prices: bool = True,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    target_dir = Path(web_dir) if web_dir else DEFAULT_WEB_DIR
    arch_dir = target_dir / "digest_archive"
    target_dir.mkdir(parents=True, exist_ok=True)
    arch_dir.mkdir(parents=True, exist_ok=True)

    now = now or datetime.now().astimezone()
    window_start = now - timedelta(hours=24)
    date_str = now.strftime("%Y-%m-%d")
    issue_label = f"{now.month}/{now.day} 刊"

    raw_items, source_stats = collect_multi_platform_deals(db=db, only_sources=only_sources)
    verify_stats: dict[str, Any] = {
        "verified_cheaper": 0,
        "rejected_fake_or_overpriced": 0,
        "unverified_kept_without_msrp": 0,
        "rejected_samples": [],
    }

    # 先對原始電商候選進行跨網比價核實，把灌水假特價在送進 AI 前就擋掉（避免主編總結提到假特價！）
    pre_items = raw_items
    if verify_prices and raw_items:
        ecom_cands = [r for r in raw_items if r.get("buy_price") and float(r["buy_price"]) >= 50]
        other_cands = [r for r in raw_items if not (r.get("buy_price") and float(r["buy_price"]) >= 50)]
        if ecom_cands:
            print(f"  [前置比價核實] 先對 {len(ecom_cands)} 筆電商候選跨網查驗真實市價（蝦皮/momo/Yahoo/PChome/酷澎）...")
            verified_ecom, pre_stats = verify_digest_deals(ecom_cands, drop_fake_deals=True)
            # 同步更新 raw_text 讓 AI 只看到跨網核實後的真實價差，不再看到灌水原價
            for ve in verified_ecom:
                if ve.get("verification_status") == "verified_cheaper":
                    comps = " / ".join(f"{c['store']}${c['price']}" for c in (ve.get("market_comparisons") or [])[:3])
                    ve["orig_price_text"] = ve.get("original_price") or ""
                    ve["raw_text"] = (
                        f"{ve.get('merchant','')} {ve.get('title','')} 現價 ${int(ve['buy_price']):,}，"
                        f"跨網實測最低（比{ve.get('original_price','')}真省 ${int(ve.get('spread_amount') or 0):,}，"
                        f"比價：{comps}）"
                    )
                elif ve.get("verification_status") == "unverified" and ve.get("est_net_profit") is None:
                    ve["orig_price_text"] = ""
                    ve["raw_text"] = f"{ve.get('merchant','')} {ve.get('title','')} 現價 ${int(ve['buy_price']):,}（尚未跨網核實他站市價）"
            pre_items = verified_ecom + other_cands
            verify_stats = pre_stats
            print(
                f"  [前置比價核實] 通過 {pre_stats['verified_cheaper']} 筆｜"
                f"前置攔截假特價／他站更貴 {pre_stats['rejected_fake_or_overpriced']} 筆"
            )

    edited = edit_deals_with_ai(
        pre_items,
        provider=provider,
        max_input=max_input,
        target_pick=target_pick,
    )
    final_items = edited["items"]

    # 後置補驗：針對 AI 從 PTT/媒體內文新抽出的電商單價項目再補驗一次
    if verify_prices and final_items:
        need_post = [it for it in final_items if not it.get("verification_status")]
        already_done = [it for it in final_items if it.get("verification_status")]
        if need_post:
            post_kept, post_stats = verify_digest_deals(need_post, drop_fake_deals=True)
            final_items = already_done + post_kept
            verify_stats["verified_cheaper"] += post_stats["verified_cheaper"]
            verify_stats["rejected_fake_or_overpriced"] += post_stats["rejected_fake_or_overpriced"]
            verify_stats["unverified_kept_without_msrp"] += post_stats["unverified_kept_without_msrp"]
            verify_stats["rejected_samples"] = (verify_stats["rejected_samples"] + post_stats["rejected_samples"])[:10]

    # 連結守門：修網域錯字（如 ppt.cc → ptt.cc）、非白名單網域清空、清理蝦皮搜尋關鍵字、套分潤連結、去重
    link_stats = apply_links_to_digest_items(final_items)
    if any(link_stats.values()):
        print(
            f"  [連結守門] 修正 {link_stats['fixed']}｜移除可疑連結 {link_stats['dropped_links']}｜"
            f"套用分潤 {link_stats['affiliate']}｜去重 {link_stats['deduped']}"
        )

    # 跨日比對最近 3 天歷史刊期，標記「🆕 今日新上榜」
    final_items = tag_new_today(final_items, arch_dir=arch_dir, today_date=date_str, lookback_days=3)

    digest: dict[str, Any] = {
        "title": "TW-DealRadar 省錢懶人包",
        "date": date_str,
        "issue_label": issue_label,
        "generated_at": now.isoformat(timespec="seconds"),
        "window_text": f"{window_start:%m/%d %H:%M} – {now:%m/%d %H:%M}",
        "raw_count": len(raw_items),
        "source_stats": source_stats,
        "verification_stats": verify_stats,
        "engine": edited["engine"],
        "model": edited["model"],
        "editor_note": edited.get("editor_note") or "",
        "disclosure": "本頁所有電商價差皆先經跨平台實測比價（蝦皮/momo/PChome/Yahoo/酷澎）後再由 AI 編輯，絕不採計賣家灌水原價；部分連結含分潤。",
        "profit_summary": compute_profit_summary(final_items),
        "items": final_items,
    }
    digest["share_url"] = issue_url(date_str)
    digest["line_post"] = build_line_digest_text(digest, share_url=digest["share_url"])
    digest["threads_post"] = build_threads_digest_text(digest, share_url=digest["share_url"])

    # 更新過往刊期索引
    idx_path = arch_dir / "index.json"
    archive_list: list[dict[str, Any]] = []
    if idx_path.exists():
        try:
            archive_list = json.loads(idx_path.read_text(encoding="utf-8"))
        except Exception:
            archive_list = []
    archive_list = [a for a in archive_list if a.get("date") != date_str]
    archive_list.insert(0, {
        "date": date_str,
        "issue_label": issue_label,
        "count": len(digest["items"]),
        "raw_count": digest["raw_count"],
        "engine": digest["engine"],
    })
    archive_list = archive_list[:60]

    # 寫入 web/digest.json、歷史歸檔與獨立 web/digest.html
    digest_json_path = target_dir / "digest.json"
    arch_json_path = arch_dir / f"{date_str}.json"
    digest_html_path = target_dir / "digest.html"

    digest_payload = json.dumps(digest, ensure_ascii=False, indent=2)
    digest_json_path.write_text(digest_payload, encoding="utf-8")
    arch_json_path.write_text(digest_payload, encoding="utf-8")
    idx_path.write_text(json.dumps(archive_list, ensure_ascii=False, indent=2), encoding="utf-8")
    og_url = ""
    og_path = write_og_image(digest, target_dir / "og" / f"{date_str}.png")
    if og_path:
        og_url = f"{SITE_ROOT}/og/{date_str}.png"
        (target_dir / "og" / "latest.png").write_bytes(Path(og_path).read_bytes())
    page_html = render_standalone_digest_html(digest, archive_list, canonical_url=issue_url(date_str), og_image_url=og_url)
    digest_html_path.write_text(page_html, encoding="utf-8")
    issue_dir = target_dir / "d"
    issue_dir.mkdir(parents=True, exist_ok=True)
    (issue_dir / f"{date_str}.html").write_text(page_html, encoding="utf-8")
    backfill_issue_pages(target_dir, archive_list)
    write_sitemap(target_dir, archive_list)

    return {
        "digest_json": str(digest_json_path),
        "digest_html": str(digest_html_path),
        "archive_json": str(arch_json_path),
        "raw_count": digest["raw_count"],
        "item_count": len(digest["items"]),
        "engine": digest["engine"],
        "model": digest["model"],
        "source_stats": source_stats,
        "line_post": digest["line_post"],
    }
