"""每日多平台省錢懶人包匯出器（支援主站分頁 web/digest.json ＋ 獨立手機分享頁 web/digest.html ＋ 歷史刊期）。"""
from __future__ import annotations

import html
import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional

from .ai_editor import edit_deals_with_ai
from .config import PROJECT_ROOT
from .db import DealRadarDB
from .multi_sources import collect_multi_platform_deals

DEFAULT_WEB_DIR = PROJECT_ROOT / "web"
PUBLIC_SITE_URL = "https://tw-deal-radar.pages.dev/digest.html"

CATEGORY_META = [
    ("featured", "01", "💥", "精選", "今日超值精選"),
    ("coupon", "02", "🎟️", "優惠券", "優惠券・買一送一"),
    ("flash_sale", "03", "⚡", "限時特價", "限時特價與下殺"),
    ("points", "04", "🎁", "免費・點數", "點數與免費好康"),
    ("price_drop", "05", "📉", "跨平台低價", "酷澎套利・電商低價"),
]


def build_line_digest_text(digest: dict[str, Any], share_url: str = PUBLIC_SITE_URL) -> str:
    items = digest.get("items") or []
    top = [it for it in items if it.get("category") == "featured"] or items[:6]
    lines = [
        f"🔥【{digest.get('title', '省錢懶人包')}｜{digest.get('issue_label', '')}】",
        f"參考 {digest.get('raw_count', 0)} 則多平台情報，今日精選 {len(items)} 則！",
    ]
    if digest.get("editor_note"):
        lines.append(f"💡 {digest['editor_note']}")
    lines.append("")
    lines.append("💥 今日超值精選搶先看：")
    for idx, it in enumerate(top[:6], 1):
        hl = f"【{it['price_highlight']}】" if it.get("price_highlight") else ""
        exp = f"（{it['expiry']}）" if it.get("expiry") and it["expiry"] != "效期未標示" else ""
        lines.append(f"{idx}. [{it['merchant']}] {it['title']} {hl}{exp}")
    lines.append("")
    lines.append(f"👉 完整 {len(items)} 則懶人包＋原連結：\n{share_url}")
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


def render_standalone_digest_html(digest: dict[str, Any], archive_list: list[dict[str, Any]]) -> str:
    """產出獨立手機版暖米色報紙風懶人包網頁（web/digest.html，適合公開導流 LINE/Threads）。"""
    title = _esc(digest.get("title") or "TW-DealRadar 省錢懶人包")
    issue_label = _esc(digest.get("issue_label") or "")
    window_text = _esc(digest.get("window_text") or "")
    raw_count = int(digest.get("raw_count") or 0)
    items = digest.get("items") or []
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
            hl = _esc(it.get("price_highlight") or "")
            orig = _esc(it.get("original_price") or "")
            price_html = ""
            if hl:
                if it.get("badge_type") == "points":
                    price_html = f'<span class="badge-points">{hl}</span>'
                else:
                    orig_html = f' <span class="orig-price">（{orig}）</span>' if orig else ""
                    price_html = f'<div class="price-row"><span class="price-main">{hl}</span>{orig_html}</div>'
            url = _esc(it.get("url") or "")
            link_html = (
                f'<a class="card-link" href="{url}" target="_blank" rel="noopener noreferrer">原連結 ↗</a>'
                if url else '<span class="card-link muted">現場活動・無網址</span>'
            )
            cond = _esc(it.get("conditions") or "")
            cards.append(f"""
        <article class="deal-card" data-category="{_esc(code)}" data-source="{_esc(it.get('source_platform', ''))}">
          <div class="card-meta">
            <span class="merchant-pill">{_esc(it.get('merchant', ''))}</span>
            <span class="expiry-text">{_esc(it.get('expiry', '效期未標示'))}</span>
            <span class="source-chip">{_esc(it.get('source_platform', ''))}</span>
          </div>
          <h3 class="card-title">{_esc(it.get('title', ''))}</h3>
          {price_html}
          {f'<p class="card-cond">{cond}</p>' if cond else ''}
          <div class="card-foot">{link_html}</div>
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
        f'<button type="button" class="arch-item" data-date="{_esc(a["date"])}">{_esc(a["issue_label"])}（{a["count"]} 則）</button>'
        for a in archive_list[:20]
    )

    return f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{title}｜{issue_label}</title>
  <style>
    :root {{
      --bg:#f8f3ea; --paper:#fffdf8; --ink:#2b241d; --muted:#766a5e;
      --line:#e4dacb; --accent:#c94732; --accent-soft:#fdebe7;
      --gold:#f7d469; --gold-ink:#5a3e00;
    }}
    * {{ box-sizing:border-box; }}
    body {{
      margin:0; background:var(--bg); color:var(--ink);
      font-family:-apple-system,BlinkMacSystemFont,"PingFang TC","Noto Sans TC","Microsoft JhengHei",sans-serif;
      line-height:1.55;
    }}
    .wrap {{ max-width:560px; margin:0 auto; padding:16px 14px 48px; }}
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
      display:block; width:100%; text-align:left; background:none; border:0;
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
    .card-meta {{ display:flex; align-items:center; gap:8px; flex-wrap:wrap; font-size:12px; margin-bottom:5px; }}
    .merchant-pill {{ font-weight:700; }}
    .expiry-text {{ color:var(--muted); }}
    .source-chip {{
      margin-left:auto; font-size:11px; color:var(--muted);
      background:#f4eee3; padding:1px 7px; border-radius:999px;
    }}
    .card-title {{ margin:2px 0 6px; font-size:15.5px; font-weight:700; line-height:1.4; }}
    .price-row {{ margin:4px 0 6px; }}
    .price-main {{ color:var(--accent); font-size:18px; font-weight:800; }}
    .orig-price {{ color:var(--muted); font-size:13px; }}
    .badge-points {{
      display:inline-block; background:var(--gold); color:var(--gold-ink);
      border:1px solid #d4a72c; font-weight:800; font-size:14px;
      padding:2px 10px; border-radius:7px; margin:3px 0 6px;
    }}
    .card-cond {{ margin:4px 0 8px; font-size:13px; color:#5a5046; }}
    .card-foot {{ display:flex; justify-content:space-between; padding-top:6px; border-top:1px dashed var(--line); }}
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
      <div class="meta-lines">
        <div>資料區間：{window_text}</div>
        <div>參考 <strong>{raw_count}</strong> 則情報・本期收錄 <strong>{len(items)}</strong> 則</div>
        {f'<div style="font-size:11.5px;margin-top:2px;">來源：{stats_line}</div>' if stats_line else ''}
      </div>
      {f'<p class="editor-note">{editor_note}</p>' if editor_note else ''}
    </header>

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
    let curTab = 'all', curSrc = 'all';
    function applyFilter() {{
      document.querySelectorAll('.deal-section').forEach(sec => {{
        const tabOk = curTab === 'all' || sec.dataset.section === curTab;
        let vis = 0;
        sec.querySelectorAll('.deal-card').forEach(c => {{
          const show = tabOk && (curSrc === 'all' || c.dataset.source === curSrc);
          c.classList.toggle('hidden', !show);
          if (show) vis++;
        }});
        sec.classList.toggle('hidden', vis === 0);
      }});
    }}
    document.querySelectorAll('.tab-btn').forEach(b => b.addEventListener('click', () => {{
      document.querySelectorAll('.tab-btn').forEach(x => x.classList.remove('active'));
      b.classList.add('active'); curTab = b.dataset.tab; applyFilter();
    }}));
    document.querySelectorAll('.src-btn').forEach(b => b.addEventListener('click', () => {{
      document.querySelectorAll('.src-btn').forEach(x => x.classList.remove('active'));
      b.classList.add('active'); curSrc = b.dataset.src; applyFilter();
    }}));
  </script>
</body>
</html>
"""


def build_and_export_digest(
    db: Optional[DealRadarDB] = None,
    web_dir: Optional[Path] = None,
    provider: str = "auto",
    only_sources: Optional[list[str]] = None,
    max_input: int = 85,
    target_pick: int = 26,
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
    edited = edit_deals_with_ai(
        raw_items,
        provider=provider,
        max_input=max_input,
        target_pick=target_pick,
    )

    digest: dict[str, Any] = {
        "title": "TW-DealRadar 省錢懶人包",
        "date": date_str,
        "issue_label": issue_label,
        "generated_at": now.isoformat(timespec="seconds"),
        "window_text": f"{window_start:%m/%d %H:%M} – {now:%m/%d %H:%M}",
        "raw_count": len(raw_items),
        "source_stats": source_stats,
        "engine": edited["engine"],
        "model": edited["model"],
        "editor_note": edited.get("editor_note") or "",
        "disclosure": "本頁記錄刊出時的價格與條件，部分連結含分潤。",
        "items": edited["items"],
    }
    digest["line_post"] = build_line_digest_text(digest)
    digest["threads_post"] = build_threads_digest_text(digest)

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
    digest_html_path.write_text(render_standalone_digest_html(digest, archive_list), encoding="utf-8")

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
