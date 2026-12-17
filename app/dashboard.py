from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd
import streamlit as st

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from tw_deal_radar.content_helper import (  # noqa: E402
    generate_short_video_script,
    generate_social_deal_post,
)
from tw_deal_radar.db import DealRadarDB  # noqa: E402
from tw_deal_radar.notifier_line import (  # noqa: E402
    format_line_alert_text,
    send_line_push_message,
)
from tw_deal_radar.profit_engine import (  # noqa: E402
    compare_channels,
    solve_max_purchase_price,
    solve_min_sell_price,
)

st.set_page_config(
    page_title="TW-DealRadar｜台灣電商雙軌選品與套利情報系統",
    page_icon="📡",
    layout="wide",
)


@st.cache_resource
def get_db() -> DealRadarDB:
    db = DealRadarDB()
    if not db.list_products(active_only=False):
        db.seed_from_json()
    return db


db = get_db()

st.title("📡 TW-DealRadar｜台灣電商雙軌選品與套利情報系統")
st.caption(
    "整合 2026/12/11 台灣蝦皮新費率（方案一 6.5% vs 方案二 $65）、7-11 賣貨便／LINE 團購對照、酷澎 WOW 雙價追蹤與零庫存分潤選題。"
)

with st.sidebar:
    st.header("⚙️ 全域監控情境")
    is_promo_day = st.toggle("蝦皮大促日模式（未開長期蝦幣 +4%）", value=False)
    category_filter = st.multiselect(
        "篩選品類",
        options=["cookware", "consumable", "storage", "kids_kitchen", "other"],
        default=["cookware", "consumable", "storage", "kids_kitchen"],
    )
    st.divider()
    if st.button("🔄 重新匯入 / 補齊 30 款種子 SKU"):
        res = db.seed_from_json()
        st.success(f"新增 {res['inserted']} 款，已略過 {res['skipped']} 款")
        st.rerun()

evaluated_all = db.evaluate_all_skus(is_promo_day=is_promo_day)
evaluated = [
    x for x in evaluated_all if x["product"]["category"] in category_filter
]

tab1, tab2, tab3, tab4 = st.tabs(
    [
        "🏆 雙軌 TOP20 總覽與 LINE 推播",
        "🧮 2026 四通路即時試算器",
        "📦 SKU 持久化資料庫與快速補登",
        "🎬 Track C 分潤文案 & 短影音腳本",
    ]
)

with tab1:
    track_ab = [
        x
        for x in evaluated
        if x["decision"].track in ("TRACK_A_SHOPEE", "TRACK_A_MYSHIP", "TRACK_B_BUNDLE")
    ]
    track_c = [x for x in evaluated if x["decision"].track == "TRACK_C_AFFILIATE"]
    watchlist = [x for x in evaluated if x["decision"].track in ("WATCHLIST", "CHEAPER_ELSEWHERE")]

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("追蹤 SKU 總數", f"{len(evaluated)} 款")
    c2.metric("🟢/🟡 實貨＆組合套利候選", f"{len(track_ab)} 款")
    c3.metric("🔵 零庫存分潤＆短影音選題", f"{len(track_c)} 款")
    c4.metric("⚪ 觀察名單（待降價）", f"{len(watchlist)} 款")

    st.subheader("🟢/🟡 Track A & B：實貨／賣貨便／組合包套利榜")
    if track_ab:
        rows_ab = []
        for x in track_ab[:20]:
            p = x["product"]
            d = x["decision"]
            b = d.bundle_3x_shopee
            rows_ab.append(
                {
                    "評分": d.score,
                    "分流建議": d.badge,
                    "品牌": p["brand"],
                    "商品名稱": p["name"],
                    "酷澎參考進貨": int(x["effective_buy_price"]),
                    "保守參考售價": int(d.shopee_plan1.gross_sell_price),
                    "蝦皮方案一淨利": round(d.shopee_plan1.net_profit, 1),
                    "蝦皮淨利率%": round(d.shopee_plan1.net_margin * 100, 1),
                    "賣貨便淨利": round(d.myship_711.net_profit, 1),
                    "賣貨便淨利率%": round(d.myship_711.net_margin * 100, 1),
                    "3件組蝦皮淨利": round(b.net_profit, 1) if b else None,
                    "推薦通路": d.recommended_channel,
                }
            )
        st.dataframe(pd.DataFrame(rows_ab), use_container_width=True, hide_index=True)
    else:
        st.info("目前篩選條件下無達標 Track A/B 商品。")

    st.subheader("🔵 Track C：零庫存聯盟分潤＆短影音導購榜")
    if track_c:
        rows_c = []
        for x in track_c[:20]:
            p = x["product"]
            s = x["snapshot"]
            d = x["decision"]
            rows_c.append(
                {
                    "評分": d.score,
                    "品牌": p["brand"],
                    "商品名稱": p["name"],
                    "一般價": s.get("normal_price"),
                    "WOW/現價": x["effective_buy_price"],
                    "近月購買": s.get("monthly_buyers"),
                    "評價數": s.get("review_count"),
                    "已售%": s.get("sold_ratio"),
                    "分流說明": d.reason,
                }
            )
        st.dataframe(pd.DataFrame(rows_c), use_container_width=True, hide_index=True)
    else:
        st.info("目前無 Track C 候選商品。")

    st.divider()
    st.subheader("📲 LINE Messaging API 推播預覽與發送")
    preview_text = format_line_alert_text(evaluated)
    st.text_area("推播訊息預覽（已自動過濾雜訊）", value=preview_text, height=220)
    col_l1, col_l2 = st.columns([1, 3])
    with col_l1:
        if st.button("🚀 立即發送至 LINE"):
            try:
                resp = send_line_push_message(text=preview_text, dry_run=False)
                if resp.get("ok"):
                    st.success("已成功透過 LINE Messaging API 發送！")
                else:
                    st.error(f"發送失敗：{resp}")
            except ValueError as err:
                st.warning(str(err))

with tab2:
    st.subheader("🧮 2026/12/11 台灣四通路精準試算器")
    st.warning(
        "提醒：2026/12/11 起台灣蝦皮預設採用「免運方案二（每單固定 $65）」；若販售客單價低於 NT$1,000 商品，請務必確認後台已切換至「方案一（6.5%）」！"
    )

    col_a, col_b, col_c = st.columns(3)
    with col_a:
        calc_buy = st.number_input("單件進貨價（酷澎 WOW/一般價）", min_value=1.0, value=699.0, step=10.0)
        calc_qty = st.number_input("組合件數（1=單賣，3=3件組）", min_value=1, max_value=10, value=1)
        calc_sell = st.number_input("預計轉售總價（NT$）", min_value=1.0, value=1099.0, step=10.0)
    with col_b:
        calc_tier = st.selectbox(
            "材積與包材分級",
            options=["convenience_store", "home_delivery"],
            format_func=lambda x: "超商／店到店小材積（包材估 $15）"
            if x == "convenience_store"
            else "大型鍋具宅配材積（紙箱+氣泡紙估 $45）",
            index=1,
        )
        calc_card = st.slider("信用卡／回饋疊加率（%）", 0.0, 10.0, 3.0, 0.5) / 100.0
        calc_wow = st.checkbox("納入酷澎 WOW 月費攤提（$59 / 30單）", value=True)
    with col_c:
        calc_promo = st.checkbox("套用蝦皮大促日加收 +4%", value=is_promo_day)
        max_buy_sp = solve_max_purchase_price(
            sell_price=calc_sell,
            target_net_margin=0.20,
            channel="shopee_plan1",
            package_size_tier=calc_tier,
            is_promo_day=calc_promo,
            card_cashback_rate=calc_card,
        )
        min_sell_sp = solve_min_sell_price(
            purchase_price=calc_buy,
            target_net_margin=0.25,
            channel="shopee_plan1",
            package_size_tier=calc_tier,
            bundle_qty=int(calc_qty),
            is_promo_day=calc_promo,
            card_cashback_rate=calc_card,
        )
        st.metric("達 20% 淨利上限進貨價（蝦皮方案一）", f"NT${max_buy_sp:.0f}")
        st.metric("達 25% 淨利最低建議售價（蝦皮方案一）", f"NT${min_sell_sp:.0f}")

    comp = compare_channels(
        purchase_price=calc_buy,
        sell_price=calc_sell,
        package_size_tier=calc_tier,
        bundle_qty=int(calc_qty),
        is_promo_day=calc_promo,
        card_cashback_rate=calc_card,
        use_wow_membership=calc_wow,
    )
    comp_rows = []
    for r in comp.values():
        comp_rows.append(
            {
                "通路方案": r.channel_display,
                "有效進貨成本": r.effective_purchase_cost,
                "平台總費用": r.total_platform_fees,
                "平台費率%": round(r.platform_fee_ratio * 100, 1),
                "包材與其他成本": r.total_other_costs,
                "預估淨利 (NT$)": r.net_profit,
                "預估淨利率 (%)": round(r.net_margin * 100, 1),
                "成本投報率 ROI (%)": round(r.roi_on_cost * 100, 1),
                "警示": "；".join(r.warnings),
            }
        )
    st.dataframe(pd.DataFrame(comp_rows), use_container_width=True, hide_index=True)

with tab3:
    st.subheader("📦 持久化 SKU 資料庫與半自動快速補登")
    sku_options = [x["product"]["sku_id"] for x in evaluated_all]
    selected_sku = st.selectbox("選擇要檢視／更新的 SKU", options=sku_options)

    col_left, col_right = st.columns([1.2, 1])
    with col_left:
        hist = db.get_sku_history(selected_sku)
        stats = db.get_sku_stats(selected_sku)
        st.write(
            f"**30 日中位數**：NT${stats['median_30d_price']} ｜ "
            f"**歷史最低（非首購）**：NT${stats['all_time_low_price']} ｜ "
            f"**快照總筆數**：{stats['snapshot_count']}"
        )
        if hist:
            st.dataframe(pd.DataFrame(hist), use_container_width=True, hide_index=True)

    with col_right:
        st.markdown("#### ✍️ 手動／書籤快速補登最新價與蝦皮成交基準")
        with st.form("quick_update_form"):
            new_normal = st.number_input("最新酷澎一般價", min_value=0.0, value=799.0, step=10.0)
            new_wow = st.number_input("最新酷澎 WOW 價", min_value=0.0, value=699.0, step=10.0)
            new_first = st.checkbox("此價格為首購限定（系統將自動標記排除）", value=False)
            new_sold_ratio = st.number_input("活動已售比例 %（無則留 0）", min_value=0, max_value=100, value=0)
            new_reviews = st.number_input("評價數（無則留 0）", min_value=0, value=0)
            new_shopee_bench = st.number_input(
                "更新蝦皮實測成交基準價（0 表示不更新基準）", min_value=0.0, value=0.0, step=10.0
            )
            submitted = st.form_submit_button("💾 寫入資料庫")
            if submitted:
                db.add_snapshot(
                    sku_id=selected_sku,
                    source="manual_dashboard",
                    normal_price=new_normal,
                    wow_price=new_wow,
                    promo_tag="首購限定" if new_first else "手動核實",
                    is_first_order=new_first,
                    sold_ratio=int(new_sold_ratio) if new_sold_ratio > 0 else None,
                    review_count=int(new_reviews) if new_reviews > 0 else None,
                )
                if new_shopee_bench > 0:
                    db.add_benchmark(
                        sku_id=selected_sku,
                        benchmark_price=new_shopee_bench,
                        channel="shopee",
                        verified=True,
                        notes="Dashboard 手動核實蝦皮實測成交價",
                    )
                st.success(f"已成功寫入 {selected_sku} 最新快照！")
                st.rerun()

        st.markdown("#### 📋 貼上瀏覽器書籤（Bookmarklet）擷取 JSON")
        raw_json = st.text_area("貼上 quick_capture.js 複製的 JSON", height=90)
        if st.button("匯入書籤 JSON"):
            try:
                payload = json.loads(raw_json)
                if payload.get("platform") == "coupang":
                    db.add_snapshot(
                        sku_id=selected_sku,
                        source="bookmarklet_coupang",
                        normal_price=payload.get("normal_price"),
                        wow_price=payload.get("wow_price") or payload.get("normal_price"),
                        is_first_order=bool(payload.get("is_first_order", False)),
                        review_count=payload.get("review_count"),
                        promo_tag="書籤一鍵擷取",
                    )
                    st.success("已將酷澎書籤快照寫入資料庫！")
                    st.rerun()
                elif payload.get("platform") == "shopee" and payload.get("price"):
                    db.add_benchmark(
                        sku_id=selected_sku,
                        benchmark_price=float(payload["price"]),
                        channel="shopee",
                        monthly_sold_est=payload.get("sold_count"),
                        verified=True,
                        notes=f"書籤一鍵擷取: {payload.get('title', '')[:40]}",
                    )
                    st.success("已將蝦皮成交基準寫入資料庫！")
                    st.rerun()
                else:
                    st.error("JSON 格式不符或缺少價格欄位。")
            except Exception as exc:
                st.error(f"解析失敗：{exc}")

with tab4:
    st.subheader("🎬 Track C：零庫存分潤貼文與 30 秒短影音腳本產生器")
    content_sku_map = {
        f"{x['product']['brand']} {x['product']['name']} ({x['decision'].badge})": x
        for x in evaluated_all
    }
    picked_label = st.selectbox("選擇要產出導購素材的商品", options=list(content_sku_map.keys()))
    affiliate_link = st.text_input(
        "貼上您的 Coupang Partners / 蝦皮分潤短網址（選填）",
        placeholder="https://coupa.ng/...",
    )
    picked_item = content_sku_map[picked_label]

    col_c1, col_c2 = st.columns(2)
    with col_c1:
        st.markdown("#### 📱 Threads / LINE 社群撿便宜貼文")
        post_text = generate_social_deal_post(picked_item, affiliate_url=affiliate_link)
        st.text_area("可直接複製發布（已含合規利益揭露標籤）", value=post_text, height=340)
    with col_c2:
        st.markdown("#### 🎥 30 秒 Reels / Shorts / TikTok 分鏡腳本")
        script_text = generate_short_video_script(picked_item)
        st.text_area("短影音實測腳本草稿", value=script_text, height=340)
