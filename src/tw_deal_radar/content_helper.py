from __future__ import annotations

from typing import Any


def generate_social_deal_post(
    item: dict[str, Any],
    affiliate_url: str = "",
    *,
    short_url: str = "",
) -> str:
    """為 Track C 商品自動生成 Threads / LINE 社群撿便宜導購貼文（含合規利益揭露）。"""
    p = item["product"]
    snap = item["snapshot"]
    bench = item["benchmark"]
    buy = item["effective_buy_price"]
    normal = snap.get("normal_price") or buy
    link = (
        short_url.strip()
        or affiliate_url.strip()
        or p.get("coupang_url")
        or "[貼上您的 Coupang Partners / 蝦皮分潤短網址]"
    )

    discount_note = ""
    if normal > buy:
        save = normal - buy
        pct = (save / normal) * 100
        discount_note = f"比平常省下 NT${save:.0f}（直接折 {pct:.0f}%）"
    elif bench.get("benchmark_price") and bench["benchmark_price"] > buy:
        save = bench["benchmark_price"] - buy
        discount_note = f"比他網參考價便宜約 NT${save:.0f}"

    buyers_note = (
        f"🔥 近一個月已有 {snap['monthly_buyers']}+ 人入手"
        if snap.get("monthly_buyers")
        else "🔥 近期高關注度居家好物"
    )
    sold_note = f"（目前限時活動已售 {snap['sold_ratio']}%！）" if snap.get("sold_ratio") else ""

    lines = [
        f"【廚房省錢雷達】{p['brand']} {p['name']} 下殺 NT${buy:.0f}！",
        "",
        f"規格：{p.get('spec_normalized') or '請以商品頁為準'}",
        f"{buyers_note}{sold_note}",
    ]
    if discount_note:
        lines.append(f"💰 價差亮點：{discount_note}")
    lines.extend(
        [
            "",
            "為什麼推這款？",
            f"👉 {item['decision'].reason}",
            "",
            f"🛒 傳送門：{link}",
            "（實際結帳價與優惠依當下頁面顯示為準，建議先確認是否需 WOW 會員）",
            "",
            "#合作 #分潤連結 #廚房好物 #省錢情報 #居家收納",
        ]
    )
    return "\n".join(lines)


def generate_short_video_script(item: dict[str, Any]) -> str:
    """為 Track C 商品生成 30 秒短影音（Reels / Shorts / TikTok）實測分鏡腳本。"""
    p = item["product"]
    buy = item["effective_buy_price"]
    category = p.get("category", "other")

    if category == "cookware":
        demo_action = "實拍開火煎蛋不沾測試＋掂重量＋展示鍋底厚度與是否適用 IH 爐"
        pain_point = "買平底鍋最怕用三個月就沾鍋，或買到超貴溢價款"
    elif category == "consumable":
        demo_action = "實拍單片/單張成本拆算＋去油汙/吸水力/耐用度 5 秒實測對比"
        pain_point = "這種每天都要用的廚房耗材，原來大家一直在買貴的"
    else:
        demo_action = "實拍安裝前雜亂流理台 vs 安裝後 3 秒收納空間 Before/After"
        pain_point = "小廚房流理台永遠不夠放？不用百元就能多出一倍空間"

    return (
        f"【30秒短影音腳本｜{p['brand']} {p['name']}】\n\n"
        f"0-3秒（視覺鉤子 Hook）：\n"
        f"  畫面：手舉商品＋螢幕大字「NT${buy:.0f} 值得買嗎？」\n"
        f"  口白：「{pain_point}！今天幫大家實測這款 {p['brand']} {p['name']}！」\n\n"
        f"3-15秒（痛點與實測畫面）：\n"
        f"  畫面：{demo_action}\n"
        f"  口白：「重點規格是 {p.get('spec_normalized') or '標準規格'}，實際用起來最明顯的差異在……」\n\n"
        f"15-24秒（跨平台價格拆解）：\n"
        f"  畫面：秀出比價截圖（現價 NT${buy:.0f} vs 他網參考 NT${item['benchmark']['benchmark_price']:.0f}）\n"
        f"  口白：「我幫大家比過各平台，這波壓到 NT${buy:.0f} 算近期甜價，提醒大家別被首購價誤導，要看一般／WOW 結帳價！」\n\n"
        f"24-30秒（導購 CTA＋利益揭露）：\n"
        f"  畫面：手指下方連結／置頂留言\n"
        f"  口白：「購買連結放主頁／留言區（含分潤推廣），想看我實測哪款廚具留言告訴我！」"
    )
