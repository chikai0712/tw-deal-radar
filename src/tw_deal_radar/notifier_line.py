from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any, Optional

LINE_PUSH_ENDPOINT = "https://api.line.me/v2/bot/message/push"


def format_line_alert_text(evaluated_items: list[dict[str, Any]], max_items: int = 8) -> str:
    """將雙軌評估結果整理為精簡、無雜訊的 LINE 推播快報。"""
    track_ab = [
        x
        for x in evaluated_items
        if x["decision"].track in ("TRACK_A_SHOPEE", "TRACK_A_MYSHIP", "TRACK_B_BUNDLE")
    ][: max_items // 2 + 1]
    track_c = [
        x for x in evaluated_items if x["decision"].track == "TRACK_C_AFFILIATE"
    ][: max_items // 2]

    new_lows = find_new_all_time_lows(evaluated_items)[:max_items // 2]

    lines = ["📡 TW-DealRadar 雙軌選品快報（2026新費率基準）", ""]

    if new_lows:
        lines.append("【📉 突破歷史低價】")
        for idx, item in enumerate(new_lows, 1):
            p = item["product"]
            st = item["stats"]
            buy = item["effective_buy_price"]
            lines.append(
                f"{idx}. {p['brand']} {p['name']}：NT${buy:.0f}"
                f"（30日中位 NT${st['median_30d_price']:.0f}，共 {st['snapshot_count']} 筆紀錄）"
            )
        lines.append("")

    if track_ab:
        lines.append("【🟢/🟡 實貨＆組合包套利警報】")
        for idx, item in enumerate(track_ab, 1):
            p = item["product"]
            d = item["decision"]
            buy = item["effective_buy_price"]
            sp = d.shopee_plan1
            ms = d.myship_711
            lines.append(f"{idx}. {d.badge}｜{p['brand']} {p['name']}")
            lines.append(
                f"   進貨 NT${buy:.0f} → 參考售 NT${sp.gross_sell_price:.0f}"
                f"｜蝦皮淨利 NT${sp.net_profit:.0f}({sp.net_margin*100:.1f}%)"
                f"｜賣貨便 NT${ms.net_profit:.0f}({ms.net_margin*100:.1f}%)"
            )
            if d.bundle_3x_shopee and d.track == "TRACK_B_BUNDLE":
                b = d.bundle_3x_shopee
                lines.append(
                    f"   👉 3件組建議售 NT${b.gross_sell_price:.0f} → 蝦皮淨利 NT${b.net_profit:.0f}({b.net_margin*100:.1f}%)"
                )
            if p.get("coupang_url"):
                lines.append(f"   🔗 {p['coupang_url']}")
        lines.append("")

    if track_c:
        lines.append("【🔵 零庫存分潤＆短影音選題】")
        for idx, item in enumerate(track_c, 1):
            p = item["product"]
            d = item["decision"]
            buy = item["effective_buy_price"]
            lines.append(f"{idx}. {p['brand']} {p['name']}（現價 NT${buy:.0f}）")
            lines.append(f"   亮點：{d.reason}")
            if p.get("coupang_url"):
                lines.append(f"   🔗 {p['coupang_url']}")
        lines.append("")

    if not track_ab and not track_c and not new_lows:
        lines.append("目前無達標商品（零雜訊模式：正式排程將略過本次推播）。")

    lines.append("⚠️ 進貨前請務必確認非首購結帳價、庫存 ≥ 3 件與蝦皮同款近30日實測成交價。")
    return "\n".join(lines)[:4800]


def find_new_all_time_lows(
    evaluated_items: list[dict[str, Any]],
    min_snapshots: int = 7,
    min_drop_vs_median: float = 0.05,
) -> list[dict[str, Any]]:
    """今日進價 ≤ 歷史最低、且比 30 日中位數低 5% 以上（需至少 7 筆歷史，避免剛開始累積就亂報）。"""
    out = []
    for x in evaluated_items:
        st = x.get("stats") or {}
        buy = float(x.get("effective_buy_price") or 0)
        low = st.get("all_time_low_price")
        med = st.get("median_30d_price")
        if x["decision"].track in ("EXCLUDE_FIRST_ORDER", "CHEAPER_ELSEWHERE"):
            continue
        if (st.get("snapshot_count") or 0) < min_snapshots or not low or not med or buy <= 0:
            continue
        if buy <= float(low) and buy <= float(med) * (1 - min_drop_vs_median):
            out.append(x)
    out.sort(key=lambda x: float(x["effective_buy_price"]) / float(x["stats"]["median_30d_price"]))
    return out


def has_actionable_items(evaluated_items: list[dict[str, Any]]) -> bool:
    tracks = {x["decision"].track for x in evaluated_items}
    if tracks & {"TRACK_A_SHOPEE", "TRACK_A_MYSHIP", "TRACK_B_BUNDLE", "TRACK_C_AFFILIATE"}:
        return True
    return bool(find_new_all_time_lows(evaluated_items))


def build_line_push_payload(target_id: str, text: str) -> dict[str, Any]:
    return {
        "to": target_id,
        "messages": [
            {
                "type": "text",
                "text": text,
            }
        ],
    }


def send_line_push_message(
    text: str,
    channel_access_token: Optional[str] = None,
    target_id: Optional[str] = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """
    使用 LINE Messaging API Push Message 發送通知（取代已停用的 LINE Notify）。
    """
    token = channel_access_token or os.getenv("LINE_CHANNEL_ACCESS_TOKEN", "").strip()
    to_id = target_id or os.getenv("LINE_TARGET_ID", "").strip()
    payload = build_line_push_payload(to_id or "<LINE_TARGET_ID>", text)

    if dry_run:
        return {"ok": True, "dry_run": True, "payload": payload}

    if not token or not to_id:
        raise ValueError(
            "缺少 LINE_CHANNEL_ACCESS_TOKEN 或 LINE_TARGET_ID，請先於 .env 設定或使用 --dry-run 預覽。"
        )

    req = urllib.request.Request(
        LINE_PUSH_ENDPOINT,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            body = resp.read().decode("utf-8")
            return {"ok": True, "status": resp.status, "response": body}
    except urllib.error.HTTPError as err:
        detail = err.read().decode("utf-8", errors="ignore")
        return {"ok": False, "status": err.code, "error": detail}
