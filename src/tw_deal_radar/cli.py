from __future__ import annotations

import argparse
from datetime import datetime
import json
import sys
from pathlib import Path

from .coupang_parser import fetch_coupang_public_page
from .db import DealRadarDB
from .digest_exporter import build_and_export_digest, rerender_digest_pages
from .notifier_line import format_line_alert_text, send_line_push_message
from .price_sync import (
    DEFAULT_PRICE_UPDATES_CSV,
    import_prices_from_csv,
    sync_competing_market_prices,
    sync_live_coupang_products,
)
from .profit_engine import compare_channels
from .link_guard import write_missing_affiliate_template
from .notifier_line import has_actionable_items
from .price_history import load_history_into_db, record_daily_history
from .web_exporter import export_web_data


def cmd_init_db(args: argparse.Namespace) -> int:
    db = DealRadarDB(Path(args.db) if args.db else None)
    stats = db.seed_from_json()
    print(
        f"✅ 資料庫初始化完成：{db.db_path}\n"
        f"   新增種子 SKU：{stats['inserted']} 款｜已存在略過：{stats['skipped']} 款｜種子總數：{stats['total_in_seed']} 款"
    )
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    db = DealRadarDB(Path(args.db) if args.db else None)
    items = db.evaluate_all_skus(is_promo_day=args.promo_day)
    if not items:
        print("資料庫尚無可評估商品，請先執行 init-db。")
        return 1

    print(
        f"\n📊 TW-DealRadar 雙軌選品評估報表（共 {len(items)} 款｜"
        f"{'大促日 +4%' if args.promo_day else '一般日'}｜2026/12/11 新費率基準）\n"
    )
    header = (
        f"{'評分':>5}  {'分流判定':<24}  {'SKU':<22}  {'進貨價':>6}  "
        f"{'蝦皮方案一淨利':>14}  {'賣貨便淨利':>12}  {'上限(蝦/賣)':>11}"
    )
    print(header)
    print("-" * len(header))

    for item in items[: args.top]:
        p = item["product"]
        d = item["decision"]
        sp = d.shopee_plan1
        ms = d.myship_711
        buy = item["effective_buy_price"]
        print(
            f"{d.score:5.1f}  {d.badge:<22}  {p['sku_id']:<22}  "
            f"${buy:5.0f}  ${sp.net_profit:6.0f} ({sp.net_margin*100:5.1f}%)  "
            f"${ms.net_profit:5.0f} ({ms.net_margin*100:4.1f}%)  "
            f"${d.max_buy_price_shopee_20pct:.0f}/${d.max_buy_price_myship_20pct:.0f}"
        )
    print()
    return 0


def cmd_calc(args: argparse.Namespace) -> int:
    res_map = compare_channels(
        purchase_price=args.buy,
        sell_price=args.sell,
        package_size_tier=args.tier,
        bundle_qty=args.qty,
        is_promo_day=args.promo_day,
    )
    print(
        f"\n🧮 2026 多通路利潤試算｜進貨 NT${args.buy:.0f} × {args.qty} 件 → 售價 NT${args.sell:.0f}（{args.tier}）\n"
    )
    for key, r in res_map.items():
        print(
            f"- {r.channel_display}\n"
            f"    有效進貨: NT${r.effective_purchase_cost:.1f} | "
            f"平台費: NT${r.total_platform_fees:.1f} ({r.platform_fee_ratio*100:.1f}%) | "
            f"包材+其他: NT${r.total_other_costs:.1f}\n"
            f"    👉 預估淨利: NT${r.net_profit:.1f}（淨利率 {r.net_margin*100:.1f}%｜ROI {r.roi_on_cost*100:.1f}%）"
        )
        for w in r.warnings:
            print(f"    ⚠️  {w}")
    return 0


def cmd_check_url(args: argparse.Namespace) -> int:
    snap = fetch_coupang_public_page(args.url)
    print(json.dumps(snap.to_dict(), ensure_ascii=False, indent=2))
    return 0


def cmd_notify_test(args: argparse.Namespace) -> int:
    db = DealRadarDB(Path(args.db) if args.db else None)
    items = db.evaluate_all_skus(is_promo_day=args.promo_day)
    text = format_line_alert_text(items)
    if not args.dry_run and not has_actionable_items(items) and not getattr(args, "force", False):
        print("ℹ️ 本輪無達標或突破歷史低價商品，零雜訊模式略過推播（加 --force 可強制發送）。")
        return 0
    resp = send_line_push_message(text=text, dry_run=args.dry_run)
    if args.dry_run:
        print("=== LINE Messaging API Dry-Run 預覽 ===")
        print(text)
    else:
        print(json.dumps(resp, ensure_ascii=False, indent=2))
    return 0


def cmd_build_web(args: argparse.Namespace) -> int:
    db = DealRadarDB(Path(args.db) if args.db else None)
    db.seed_from_json()
    if DEFAULT_PRICE_UPDATES_CSV.exists():
        import_prices_from_csv(db, DEFAULT_PRICE_UPDATES_CSV)
    hres = load_history_into_db(db)
    if hres["inserted"]:
        print(f"✅ 已回灌歷史價格快照 {hres['inserted']} 筆（data/price_history.csv）")
    if getattr(args, "sync_market", False):
        mres = sync_competing_market_prices(db, limit=getattr(args, "market_limit", 60))
        print(
            f"✅ 已即時同步他網低價（PChome {mres['matched_pchome']} / ETMall {mres['matched_etmall']}）："
            f"更新 {mres['updated']}/{mres['attempted']} 款 SKU"
        )
    if getattr(args, "record_history", False):
        rec = record_daily_history(db)
        print(f"✅ 已寫入今日價格快照 {rec['written']} 款（累積 {rec['days']} 天／{rec['total_rows']} 筆）")
    res = export_web_data(db, Path(args.out) if args.out else None)
    print(f"✅ 已匯出靜態站資料：{res['output_path']}（共 {res['sku_count']} 款 SKU）")
    if getattr(args, "with_digest", False):
        err_file = Path("logs") / "last_digest_error.txt"
        try:
            dres = build_and_export_digest(
                db=db,
                provider=getattr(args, "provider", "auto"),
            )
        except Exception as err:  # AI 登入過期、網路中斷等：保留上一版懶人包，價格資料照常發布
            err_file.parent.mkdir(parents=True, exist_ok=True)
            err_file.write_text(f"{datetime.now().isoformat(timespec='seconds')} {type(err).__name__}: {err}\n", encoding="utf-8")
            print(
                f"⚠️ 懶人包本次未更新（保留上一版）：{type(err).__name__}: {str(err)[:200]}\n"
                "   若是 claude-cli 登入過期，請在這台電腦執行 claude 重新登入（或改用 claude setup-token）。"
            )
            return 0
        if err_file.exists():
            err_file.unlink()
        print(
            f"✅ 已同步更新懶人包：{dres['digest_json']} & {dres['digest_html']}"
            f"（參考 {dres['raw_count']} 則 → 收錄 {dres['item_count']} 則｜引擎：{dres['engine']}）"
        )
    return 0


def cmd_render_pages(args: argparse.Namespace) -> int:
    res = rerender_digest_pages()
    if not res.get("ok"):
        print(f"❌ {res.get('reason')}")
        return 1
    ls = res["links"]
    print(
        f"✅ 已重產 {res['date']} 懶人包頁面（含 /d/ 每期頁、sitemap{'、OG 圖' if res['og'] else ''}）｜補產過往刊期 {res['backfilled']} 頁\n"
        f"   連結守門：修正 {ls['fixed']}｜移除可疑 {ls['dropped_links']}｜分潤 {ls['affiliate']}｜去重 {ls['deduped']}"
    )
    return 0


def cmd_affiliate_todo(args: argparse.Namespace) -> int:
    from .web_exporter import DEFAULT_WEB_DIR

    urls: list[tuple[str, str]] = []
    data_path = DEFAULT_WEB_DIR / "data.json"
    digest_path = DEFAULT_WEB_DIR / "digest.json"
    if data_path.exists():
        for it in json.loads(data_path.read_text(encoding="utf-8")).get("items", []):
            urls.append((it.get("source_url") or it.get("coupang_url") or "", f"SKU {it.get('sku_id', '')}"))
    if digest_path.exists():
        for it in json.loads(digest_path.read_text(encoding="utf-8")).get("items", []):
            urls.append((it.get("url") or "", f"懶人包 {it.get('title', '')}"))
    res = write_missing_affiliate_template(urls)
    print(
        f"✅ data/affiliate_links.csv：新增待填 {res['added']} 筆｜共 {res['total']} 筆｜已填分潤連結 {res['filled']} 筆\n"
        "   請到酷澎 Partners／蝦皮分潤後台產生短網址，貼進 affiliate_url 欄位後重跑 build-web。"
    )
    return 0


def cmd_sync_market(args: argparse.Namespace) -> int:
    db = DealRadarDB(Path(args.db) if args.db else None)
    db.seed_from_json()
    if DEFAULT_PRICE_UPDATES_CSV.exists():
        import_prices_from_csv(db, DEFAULT_PRICE_UPDATES_CSV)
    res = sync_competing_market_prices(db, limit=args.limit, delay_seconds=args.delay)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    if args.rebuild_web:
        web_res = export_web_data(db)
        print(f"✅ 已同步更新靜態站：{web_res['output_path']}（共 {web_res['sku_count']} 款 SKU）")
    return 0


def cmd_build_digest(args: argparse.Namespace) -> int:
    db = DealRadarDB(Path(args.db) if args.db else None)
    db.seed_from_json()
    if DEFAULT_PRICE_UPDATES_CSV.exists():
        import_prices_from_csv(db, DEFAULT_PRICE_UPDATES_CSV)
    res = build_and_export_digest(
        db=db,
        web_dir=Path(args.web_dir) if args.web_dir else None,
        provider=args.provider,
        only_sources=args.sources,
        max_input=args.max_input,
        target_pick=args.target_pick,
    )
    print(
        f"✅ 已產出多平台省錢懶人包（引擎：{res['engine']} / {res['model']}）\n"
        f"   參考 {res['raw_count']} 則 → 收錄 {res['item_count']} 則\n"
        f"   JSON：{res['digest_json']}\n"
        f"   手機特刊：{res['digest_html']}"
    )
    if args.notify:
        resp = send_line_push_message(text=res["line_post"], dry_run=args.dry_run)
        if args.dry_run:
            print("\n=== LINE 懶人包推播預覽 ===\n" + res["line_post"])
        else:
            print(json.dumps(resp, ensure_ascii=False, indent=2))
    return 0


def cmd_import_prices(args: argparse.Namespace) -> int:
    db = DealRadarDB(Path(args.db) if args.db else None)
    db.seed_from_json()
    res = import_prices_from_csv(db, Path(args.csv) if args.csv else None)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    if args.rebuild_web and res.get("ok"):
        web_res = export_web_data(db)
        print(f"✅ 已同步更新靜態站：{web_res['output_path']}（共 {web_res['sku_count']} 款 SKU）")
    return 0 if res.get("ok") else 1


def cmd_sync_live(args: argparse.Namespace) -> int:
    db = DealRadarDB(Path(args.db) if args.db else None)
    db.seed_from_json()
    res = sync_live_coupang_products(
        db,
        mode=args.mode,
        limit=args.limit,
        delay_seconds=args.delay,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    if args.rebuild_web and res["updated"] > 0:
        web_res = export_web_data(db)
        print(f"✅ 已同步更新靜態站：{web_res['output_path']}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="tw-deal-radar", description="台灣電商雙軌選品與套利情報 CLI")
    parser.add_argument("--db", help="自訂 SQLite 資料庫路徑")
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init-db", help="建立 SQLite 資料庫並匯入 30 款黃金種子 SKU")
    p_init.set_defaults(func=cmd_init_db)

    p_rep = sub.add_parser("report", help="產出全庫雙軌評估排行榜")
    p_rep.add_argument("--top", type=int, default=20, help="顯示前 N 筆（預設 20）")
    p_rep.add_argument("--promo-day", action="store_true", help="以蝦皮大促日 (+4%%) 模式試算")
    p_rep.set_defaults(func=cmd_report)

    p_calc = sub.add_parser("calc", help="單品／組合包 2026 四通路即時試算")
    p_calc.add_argument("--buy", type=float, required=True, help="單件進貨價")
    p_calc.add_argument("--sell", type=float, required=True, help="預計轉售總價")
    p_calc.add_argument("--qty", type=int, default=1, help="組合件數（預設 1）")
    p_calc.add_argument(
        "--tier",
        choices=["convenience_store", "home_delivery"],
        default="convenience_store",
        help="材積包材等級",
    )
    p_calc.add_argument("--promo-day", action="store_true", help="蝦皮大促日 (+4%%)")
    p_calc.set_defaults(func=cmd_calc)

    p_url = sub.add_parser("check-url", help="使用 Playwright 測試抓取單一酷澎公開商品頁雙價")
    p_url.add_argument("url", help="酷澎商品頁 URL")
    p_url.set_defaults(func=cmd_check_url)

    p_line = sub.add_parser("notify-test", help="預覽或發送 LINE Messaging API 雙軌快報")
    p_line.add_argument("--dry-run", action="store_true", help="僅在終端機預覽訊息，不實際發送")
    p_line.add_argument("--promo-day", action="store_true", help="以蝦皮大促日 (+4%%) 模式試算")
    p_line.add_argument("--force", action="store_true", help="即使沒有達標商品也強制發送")
    p_line.set_defaults(func=cmd_notify_test)

    p_web = sub.add_parser("build-web", help="匯出 web/data.json 供 Cloudflare Pages / Netlify / GitHub Pages 部署")
    p_web.add_argument("--out", help="自訂輸出 JSON 路徑（預設 web/data.json）")
    p_web.add_argument("--sync-market", action="store_true", help="先以 PChome / ETMall 即時刷新 60 款 SKU 他網公開低價")
    p_web.add_argument("--market-limit", type=int, default=60, help="最多同步幾款 SKU（預設 60）")
    p_web.add_argument("--with-digest", action="store_true", help="同步抓取多平台情報並產出 web/digest.json 與 web/digest.html")
    p_web.add_argument(
        "--provider",
        choices=["auto", "claude-cli", "codex-cli", "gemini", "openai", "rules"],
        default="auto",
        help="搭配 --with-digest 時使用的 AI 引擎（預設 auto：優先本機桌面 Claude/Codex CLI）",
    )
    p_web.add_argument("--record-history", action="store_true", help="把今日進價與他網低價寫入 data/price_history.csv（每日排程用）")
    p_web.set_defaults(func=cmd_build_web)

    p_aff = sub.add_parser("affiliate-todo", help="把尚無分潤連結的酷澎／蝦皮／momo／Yahoo 網址補進 data/affiliate_links.csv 待填")
    p_aff.set_defaults(func=cmd_affiliate_todo)

    p_rp = sub.add_parser("render-pages", help="不重新抓資料，用現有 digest.json 重產懶人包頁、每期頁、OG 圖與 sitemap")
    p_rp.set_defaults(func=cmd_render_pages)

    p_mkt = sub.add_parser("sync-market", help="透過 PChome / ETMall 公開 API 即時更新 60 款 SKU 他網公開低價")
    p_mkt.add_argument("--limit", type=int, default=60, help="最多同步幾款 SKU（預設 60）")
    p_mkt.add_argument("--delay", type=float, default=0.25, help="每款查詢間隔秒數（預設 0.25）")
    p_mkt.add_argument("--rebuild-web", action="store_true", help="更新後同步重建 web/data.json")
    p_mkt.set_defaults(func=cmd_sync_market)

    p_dig = sub.add_parser("build-digest", help="蒐集多平台優惠並呼叫桌面 AI／雲端 API 產出每日省錢懶人包")
    p_dig.add_argument(
        "--provider",
        choices=["auto", "claude-cli", "codex-cli", "gemini", "openai", "rules"],
        default="auto",
        help="AI 引擎（預設 auto：優先呼叫本機桌面 Claude/Codex CLI）",
    )
    p_dig.add_argument("--sources", nargs="*", help="指定情報源：ptt_lifeismoney ptt_fastfood ptt_cvs ptt_creditcard ptt_hypermall pchome_onsale etmall google_news radar_skus inbox")
    p_dig.add_argument("--max-input", type=int, default=120, help="送交 AI 的最大候選情報數（預設 120）")
    p_dig.add_argument("--target-pick", type=int, default=26, help="目標收錄精選則數（預設 26）")
    p_dig.add_argument("--web-dir", help="自訂輸出目錄（預設 web/）")
    p_dig.add_argument("--notify", action="store_true", help="同時透過 LINE Messaging API 推播本期懶人包")
    p_dig.add_argument("--dry-run", action="store_true", help="搭配 --notify 僅預覽不實發")
    p_dig.set_defaults(func=cmd_build_digest)

    p_imp = sub.add_parser("import-prices", help="從 CSV 批次匯入最新實測價格與蝦皮成交基準")
    p_imp.add_argument("csv", nargs="?", help="CSV 路徑（預設 data/price_updates.csv）")
    p_imp.add_argument("--rebuild-web", action="store_true", help="匯入後同步重建 web/data.json")
    p_imp.set_defaults(func=cmd_import_prices)

    p_sync = sub.add_parser("sync-live", help="針對有直接商品頁 URL 的 SKU 嘗試同步最新公開雙價")
    p_sync.add_argument("--mode", choices=["http", "playwright"], default="http", help="抓取模式")
    p_sync.add_argument("--limit", type=int, default=10, help="最多抓取幾款 SKU")
    p_sync.add_argument("--delay", type=float, default=3.0, help="每筆抓取間隔秒數")
    p_sync.add_argument("--rebuild-web", action="store_true", help="若有更新同步重建 web/data.json")
    p_sync.set_defaults(func=cmd_sync_live)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
