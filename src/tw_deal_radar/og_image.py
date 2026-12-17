"""每期懶人包的分享預覽圖（1200×630，LINE／Threads／FB 貼連結時顯示）。

需要 Pillow 與一套中文字型；任一缺少時回傳 None，懶人包照常發布、只是沒有預覽圖。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

FONT_CANDIDATES = [
    "/System/Library/Fonts/PingFang.ttc",  # macOS
    "/System/Library/Fonts/STHeiti Medium.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",  # Linux（Debian/Ubuntu）
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc",
    "C:/Windows/Fonts/msjhbd.ttc",
]

W, H = 1200, 630
BG = (248, 243, 234)
INK = (43, 36, 29)
MUTED = (118, 106, 94)
ACCENT = (201, 71, 50)
ARB = (15, 122, 75)
CARD = (255, 253, 248)
LINE = (228, 218, 203)


def _find_font() -> Optional[str]:
    for p in FONT_CANDIDATES:
        if Path(p).exists():
            return p
    return None


def _font(path: str, size: int):
    from PIL import ImageFont

    # .ttc 字型集合：依序嘗試前幾個字面，任一可用即採用
    for idx in (0, 1, 2):
        try:
            return ImageFont.truetype(path, size=size, index=idx)
        except Exception:
            continue
    return ImageFont.truetype(path, size=size)


def render_digest_og_image(digest: dict[str, Any], out_path: Path) -> Optional[Path]:
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return None
    font_path = _find_font()
    if not font_path:
        return None

    items = digest.get("items") or []
    s = digest.get("profit_summary") or {}
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    f_brand = _font(font_path, 34)
    f_title = _font(font_path, 64)
    f_kpi = _font(font_path, 58)
    f_lbl = _font(font_path, 26)
    f_small = _font(font_path, 24)

    d.rectangle([0, 0, W, 14], fill=ACCENT)
    d.text((64, 52), "TW-DealRadar", font=f_brand, fill=ACCENT)
    d.text((64, 104), f"{digest.get('issue_label', '')} 省錢懶人包", font=f_title, fill=INK)
    d.text((64, 192), f"精選 {len(items)} 則・全部先跨平台比價再收錄", font=f_lbl, fill=MUTED)

    kpis = [
        ("可套利精選", f"{int(s.get('arbitrage_count') or 0)} 筆", ARB),
        ("單件最高淨利", f"+${int(s.get('top_net_profit') or 0):,}", ARB),
        ("最大現省價差", f"${int(s.get('top_spread_amount') or 0):,}", ACCENT),
        ("最殺折數", str(s.get("best_discount_zh") or "—"), ACCENT),
    ]
    box_w, gap, top = 252, 24, 262
    for i, (lbl, val, color) in enumerate(kpis):
        x = 64 + i * (box_w + gap)
        d.rounded_rectangle([x, top, x + box_w, top + 170], radius=22, fill=CARD, outline=LINE, width=3)
        d.text((x + 24, top + 26), lbl, font=f_lbl, fill=MUTED)
        d.text((x + 24, top + 74), val, font=f_kpi, fill=color)

    merchants: list[str] = []
    for it in items:
        m = (it.get("merchant") or "").strip()
        if m and m not in merchants:
            merchants.append(m)
    if merchants:
        line = "本期：" + "・".join(merchants[:6])
        while d.textlength(line, font=f_small) > W - 128 and "・" in line:
            line = line[: line.rfind("・")]
        d.text((64, 476), line, font=f_small, fill=INK)
    d.text((64, 548), "tw-deal-radar.pages.dev", font=f_small, fill=MUTED)

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, "PNG")
    return out_path
