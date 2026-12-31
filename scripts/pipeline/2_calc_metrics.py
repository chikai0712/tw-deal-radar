#!/usr/bin/env python3
"""Stage 2 (0-Token 純腳本)：純數學精算、跨平台防灌水比價核實、預估佣金與 Top 30 排序。

嚴格遵守 unverified-list-price 防呆原則：
  - 絕不照搬賣家自訂灌水原價計算「現省／折數」。
  - 透過 price_verifier 跨平台實測比價，他站更便宜自動淘汰，並保留比價依據（market_comparisons）。
  - 支援 `--precheck` 模式：與上次處理指紋比對，若今日無新增或價格異動則回傳 exit code 10，
    讓 Orca 排程直接略過不喚醒 AI（真正 0 Token）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from tw_deal_radar.affiliate import (
    estimate_commission,
    is_affiliate_url,
    load_affiliate_config,
    resolve_affiliate_url,
)
from tw_deal_radar.coupang_api import (
    CoupangDeeplinkClient,
    is_coupang_product_url,
    load_coupang_api_config,
)
from tw_deal_radar.link_guard import non_product_page_reason
from tw_deal_radar.price_verifier import verify_digest_deals
from tw_deal_radar.url_shortener import AffiliateUrlShortener, load_shortener_config


def _collect_pending_coupang_urls(raw_items: list[dict[str, Any]], aff_cfg: dict[str, Any]) -> list[str]:
    """Collect raw Coupang URLs not already resolved by higher-priority rules (already tracked / CSV / templates)."""
    pending: list[str] = []
    for item in raw_items:
        url = str(item.get("url") or "").strip()
        if not is_coupang_product_url(url):
            continue
        if resolve_affiliate_url(url, aff_cfg)["applied"]:
            continue
        pending.append(url)
    return pending


def _normalize_item(item: dict[str, Any], aff_cfg: dict[str, Any]) -> dict[str, Any]:
    out = dict(item)
    buy_price = out.get("buy_price")
    if buy_price is not None:
        try:
            buy_price = float(buy_price)
        except (TypeError, ValueError):
            buy_price = None
    out["buy_price"] = buy_price

    # 強制先清空任何未核實的賣家灌水原價宣稱（除非屬本機 2026 費率精算 SKU 庫）
    if out.get("est_net_profit") is None:
        out["discount_pct"] = None
        out["discount_zh"] = ""
        out["spread_amount"] = None
        out["original_price"] = ""

    url = str(out.get("url") or "")
    non_prod_reason = non_product_page_reason(url)
    if non_prod_reason:
        # 通用活動首頁／分類頁／搜尋頁絕不可套分潤、不可計佣金、不可標為 verified_cheaper
        out["verification_status"] = "invalid_non_product_url"
        out["non_product_url_reason"] = non_prod_reason
        out["est_net_profit"] = None
        out["est_net_margin_pct"] = None
        out["discount_pct"] = None
        out["discount_zh"] = ""
        out["spread_amount"] = None
        out["original_price"] = ""
        out["affiliate_url"] = ""
        out["affiliate_applied"] = False
        out["affiliate_source"] = ""
        out["affiliate_miss_reason"] = f"non_product_url:{non_prod_reason}"
        out["platform_key"] = ""
        out["theoretical_commission_rate"] = 0.0
        out["theoretical_commission_pct"] = 0.0
        out["theoretical_est_commission_ntd"] = 0.0
        out["commission_rate"] = 0.0
        out["commission_pct"] = 0.0
        out["est_commission_ntd"] = 0.0
        return out

    aff_res = resolve_affiliate_url(url, aff_cfg)
    is_aff = bool(aff_res["applied"])
    out["affiliate_url"] = aff_res["affiliate_url"]
    out["affiliate_applied"] = is_aff
    out["affiliate_source"] = aff_res["source"]
    out["affiliate_miss_reason"] = aff_res["miss_reason"]

    platform_hint = aff_res["platform_key"] or str(out.get("merchant") or out.get("source_platform") or url)
    comm = estimate_commission(
        price=buy_price,
        platform_or_url=platform_hint,
        explicit_rate=out.get("commission_rate"),
        commission_rates=aff_cfg.get("commission_rates"),
    )
    out["platform_key"] = comm["platform_key"]
    # 保留理論平台佣金供營運參考（例如評估補申請 PChome / 酷澎聯盟的潛在收益）
    out["theoretical_commission_rate"] = comm["commission_rate"]
    out["theoretical_commission_pct"] = comm["commission_pct"]
    out["theoretical_est_commission_ntd"] = comm["est_commission_ntd"]
    # 實際有效分潤欄位誠實反映 affiliate_applied：未套上分潤連結時一律為 0，絕不誤導排序與選品
    if is_aff:
        out["commission_rate"] = comm["commission_rate"]
        out["commission_pct"] = comm["commission_pct"]
        out["est_commission_ntd"] = comm["est_commission_ntd"]
    else:
        out["commission_rate"] = 0.0
        out["commission_pct"] = 0.0
        out["est_commission_ntd"] = 0.0
    return out


def _score_item(item: dict[str, Any]) -> float:
    """純數學綜合分數（0-Token）：優先實貨淨利、跨平台實測價差、實際有效分潤與熱度。"""
    score = 0.0
    net_profit = float(item.get("est_net_profit") or 0.0)
    spread = float(item.get("spread_amount") or 0.0)
    disc_pct = float(item.get("discount_pct") or 0.0)
    affiliate_applied = bool(item.get("affiliate_applied"))
    # 未實際套用分潤連結時，分潤加權一律為 0（絕不拿理論佣金幫 0 分潤商品灌分）
    eff_comm = float(item.get("est_commission_ntd") or 0.0) if affiliate_applied else 0.0
    push = float(item.get("push") or 0.0)
    status = item.get("verification_status") or ""

    if status == "verified_cheaper":
        score += 35.0
    elif status == "non_ecommerce":
        score += 15.0
    elif status == "unverified":
        score += 5.0

    score += min(40.0, max(0.0, net_profit) / 10.0)
    score += min(25.0, max(0.0, spread) / 40.0)
    score += min(15.0, max(0.0, disc_pct) * 0.6)
    score += min(15.0, max(0.0, eff_comm) / 5.0)
    score += min(15.0, max(0.0, push) * 0.2)
    # 通過核實且已套用專屬分潤追蹤鏈的商品優先浮上 Top 30（絕不放行假特價）
    if affiliate_applied and status == "verified_cheaper":
        score += 25.0
    elif affiliate_applied and status != "overpriced":
        score += 15.0
    return round(score, 2)


def _summarize_affiliate_stats(all_items: list[dict[str, Any]], top_items: list[dict[str, Any]]) -> dict[str, Any]:
    miss_reasons: dict[str, int] = {}
    for it in all_items:
        if not it.get("affiliate_applied"):
            reason = str(it.get("affiliate_miss_reason") or "unknown")
            miss_reasons[reason] = miss_reasons.get(reason, 0) + 1
    top_applied = sum(1 for it in top_items if it.get("affiliate_applied"))
    all_applied = sum(1 for it in all_items if it.get("affiliate_applied"))
    return {
        "total_applied": all_applied,
        "total_unapplied": len(all_items) - all_applied,
        "top_applied": top_applied,
        "top_unapplied": len(top_items) - top_applied,
        "unapplied_reasons": dict(sorted(miss_reasons.items(), key=lambda kv: (-kv[1], kv[0]))),
    }


def _compute_fingerprint(items: list[dict[str, Any]]) -> str:
    canonical = [
        {
            "merchant": it.get("merchant"),
            "title": it.get("title"),
            "buy_price": it.get("buy_price"),
            "ref_price": it.get("ref_price"),
            "status": it.get("verification_status"),
        }
        for it in items
    ]
    raw = json.dumps(canonical, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def score_deals(
    raw_items: list[dict[str, Any]],
    *,
    skip_verify: bool = False,
    min_score: float = 0.0,
    min_commission: float = 0.0,
    affiliate_only: bool = False,
    top_n: int = 30,
    aff_cfg: dict[str, Any] | None = None,
    shortener: AffiliateUrlShortener | None = None,
    shorten_urls: bool = False,
    coupang_client: CoupangDeeplinkClient | None = None,
    enable_coupang_api: bool = True,
) -> dict[str, Any]:
    cfg = aff_cfg or load_affiliate_config()
    working_cfg: dict[str, Any] = dict(cfg)

    # Batch-resolve pending Coupang product URLs via Coupang Partners Deeplink API (with cache & chunking)
    pending_cp_urls = _collect_pending_coupang_urls(raw_items, working_cfg)
    coupang_stats: dict[str, Any] = {
        "status": "disabled" if not enable_coupang_api else "no_candidates",
        "candidate_count": len(pending_cp_urls),
        "resolved_count": 0,
        "cache_hits": 0,
        "api_fetched": 0,
        "invalid_rejected": 0,
        "failed_count": 0,
        "batches_sent": 0,
        "retries_used": 0,
        "missing_env_keys": [],
        "errors": [],
    }
    if enable_coupang_api and pending_cp_urls:
        client = coupang_client or CoupangDeeplinkClient(load_coupang_api_config())
        cp_res = client.convert_urls(pending_cp_urls)
        coupang_stats = cp_res.to_stats_dict()
        merged_deeplinks = dict(working_cfg.get("coupang_deeplinks") or {})
        merged_deeplinks.update(cp_res.url_map)
        working_cfg["coupang_deeplinks"] = merged_deeplinks
        working_cfg["coupang_api_item_errors"] = dict(cp_res.item_errors)
        working_cfg["coupang_api_missing_keys"] = list(cp_res.missing_env_keys)

    normalized = [_normalize_item(it, working_cfg) for it in raw_items]

    if skip_verify:
        rejected_non_prod = [x for x in normalized if x.get("verification_status") == "invalid_non_product_url"]
        verified_items = [x for x in normalized if x.get("verification_status") != "invalid_non_product_url"]
        verify_stats = {
            "verified_cheaper": sum(1 for x in verified_items if x.get("verification_status") == "verified_cheaper"),
            "rejected_fake_or_overpriced": len(rejected_non_prod),
            "rejected_non_product_url": len(rejected_non_prod),
            "unverified_kept_without_msrp": sum(1 for x in verified_items if x.get("verification_status") != "verified_cheaper"),
            "rejected_samples": [
                {
                    "merchant": x.get("merchant"),
                    "title": x.get("title"),
                    "listed_price": x.get("buy_price"),
                    "status": "invalid_non_product_url",
                    "reason": x.get("non_product_url_reason") or "",
                    "url": x.get("url") or "",
                }
                for x in rejected_non_prod[:8]
            ],
            "skipped_live_verify": True,
        }
    else:
        verified_items, verify_stats = verify_digest_deals(normalized, drop_fake_deals=True)

    scored: list[dict[str, Any]] = []
    filtered_below_threshold = 0
    for it in verified_items:
        if it.get("verification_status") == "invalid_non_product_url" or non_product_page_reason(str(it.get("url") or "")):
            filtered_below_threshold += 1
            continue
        # 嚴格排除異常 0 元或負價電商資料
        bp = it.get("buy_price")
        if bp is not None and bp <= 0:
            filtered_below_threshold += 1
            continue
        if affiliate_only and not it.get("affiliate_applied"):
            filtered_below_threshold += 1
            continue
        it["calc_score"] = _score_item(it)
        if it["calc_score"] < min_score:
            filtered_below_threshold += 1
            continue
        eff_comm = float(it.get("est_commission_ntd") or 0.0) if it.get("affiliate_applied") else 0.0
        if min_commission > 0 and eff_comm < min_commission and (it.get("est_net_profit") or 0.0) < 60:
            filtered_below_threshold += 1
            continue
        scored.append(it)

    scored.sort(
        key=lambda x: (
            float(x.get("calc_score") or 0.0),
            1 if x.get("affiliate_applied") else 0,
            float(x.get("est_commission_ntd") or 0.0) if x.get("affiliate_applied") else 0.0,
            float(x.get("est_net_profit") or 0.0),
        ),
        reverse=True,
    )
    top_items = scored[:top_n]
    affiliate_stats = _summarize_affiliate_stats(verified_items, top_items)

    # Pre-publish URL compression: only compress verified affiliate URLs in Top N
    should_shorten = bool(
        shortener is not None
        and shortener.provider.name != "none"
        and (shorten_urls or shortener.config.enabled_in_stage2)
    )
    shortener_stats: dict[str, Any] = {
        "enabled": should_shorten,
        "provider": shortener.provider.name if shortener is not None else "none",
        "shortened_count": 0,
        "cached_count": 0,
        "skipped_non_affiliate": 0,
        "failed_count": 0,
    }
    extra_hosts = shortener.config.extra_tracked_hosts if shortener is not None else ()
    for it in top_items:
        aff_url = str(it.get("affiliate_url") or "")
        it["short_url"] = ""
        it["publish_url"] = aff_url or str(it.get("url") or "")
        it["shortener_provider"] = ""
        it["shortener_error"] = ""
        if not should_shorten or shortener is None:
            continue
        if not it.get("affiliate_applied") or not is_affiliate_url(aff_url, extra_hosts=extra_hosts):
            shortener_stats["skipped_non_affiliate"] += 1
            continue
        res = shortener.shorten_affiliate_url(aff_url, fail_safe=True)
        it["short_url"] = res.short_url
        it["publish_url"] = res.final_url
        it["shortener_provider"] = res.provider
        it["shortener_error"] = res.error
        if res.ok and res.short_url:
            shortener_stats["shortened_count"] += 1
            if res.cached:
                shortener_stats["cached_count"] += 1
        elif not res.ok:
            shortener_stats["failed_count"] += 1

    return {
        "input_count": len(raw_items),
        "kept_after_verify": len(verified_items),
        "filtered_below_threshold": filtered_below_threshold,
        "top_count": len(top_items),
        "verification_stats": verify_stats,
        "affiliate_stats": affiliate_stats,
        "coupang_deeplink_stats": coupang_stats,
        "shortener_stats": shortener_stats,
        "fingerprint": _compute_fingerprint(top_items),
        "items": top_items,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="0-Token Stage 2: 精算指標、跨平台防灌水比價與 Top 30 排序")
    parser.add_argument("--date", default=datetime.now().strftime("%Y-%m-%d"), help="日期戳記 YYYY-MM-DD")
    parser.add_argument("--input", help="輸入 raw JSON 路徑（預設 data/raw/<date>.json 或 latest.json）")
    parser.add_argument("--out-dir", default=str(ROOT / "data" / "scored"), help="輸出目錄（預設 data/scored）")
    parser.add_argument("--top", type=int, default=30, help="輸出前 N 筆候選給 AI 選品（預設 30）")
    parser.add_argument("--min-score", type=float, default=0.0, help="最低綜合分數門檻")
    parser.add_argument("--min-commission", type=float, default=0.0, help="最低實際有效預估佣金門檻（NT$）")
    parser.add_argument("--affiliate-only", action="store_true", help="僅保留已套用真實分潤連結的商品（affiliate_applied=true）")
    parser.add_argument("--skip-verify", action="store_true", help="略過線上跨網比價（離線測試用）")
    parser.add_argument("--precheck", action="store_true", help="Orca 排程前置檢查：無新資料／無異動時回傳 exit code 10 跳過 AI")
    parser.add_argument("--shorten-urls", action="store_true", help="對 Top N 已套用分潤的商品連結執行短網址壓縮（保留原 affiliate_url）")
    parser.add_argument("--shortener-provider", help="覆寫短網址 provider（none / cloudflare_worker / short_io / dub / tinyurl / is_gd）")
    parser.add_argument("--short-links-cache", help="自訂本機短網址快取對照檔路徑（預設 data/short_links.json）")
    parser.add_argument("--coupang-cache", help="自訂酷澎 Deeplink 快取檔路徑（預設 data/coupang_deeplinks.json）")
    parser.add_argument("--no-coupang-api", action="store_true", help="停用酷澎 Partners Deeplink API 批次轉鏈")
    args = parser.parse_args(argv)

    in_path = Path(args.input) if args.input else (ROOT / "data" / "raw" / f"{args.date}.json")
    if not in_path.exists():
        fallback = ROOT / "data" / "raw" / "latest.json"
        if fallback.exists():
            in_path = fallback
        else:
            print(json.dumps({"ok": False, "error": f"找不到原始資料檔：{in_path}"}, ensure_ascii=False))
            return 1

    raw_doc = json.loads(in_path.read_text(encoding="utf-8"))
    raw_items = raw_doc.get("items") or []

    short_cfg = load_shortener_config(
        provider_override=args.shortener_provider,
        cache_path_override=Path(args.short_links_cache) if args.short_links_cache else None,
    )
    shortener = AffiliateUrlShortener(short_cfg) if (args.shorten_urls or short_cfg.enabled_in_stage2) else None

    cp_client = None
    if not args.no_coupang_api and args.coupang_cache:
        cp_cfg = load_coupang_api_config(cache_path_override=Path(args.coupang_cache))
        cp_client = CoupangDeeplinkClient(cp_cfg)

    result = score_deals(
        raw_items,
        skip_verify=args.skip_verify,
        min_score=args.min_score,
        min_commission=args.min_commission,
        affiliate_only=bool(args.affiliate_only),
        top_n=args.top,
        shortener=shortener,
        shorten_urls=bool(args.shorten_urls),
        coupang_client=cp_client,
        enable_coupang_api=not args.no_coupang_api,
    )

    cp_stats = result["coupang_deeplink_stats"]
    if cp_stats["status"] == "missing_credentials":
        missing_str = ", ".join(cp_stats["missing_env_keys"])
        print(
            f"  [酷澎 Deeplink API] 略過自動轉鏈（{cp_stats['candidate_count']} 筆酷澎商品）："
            f"缺少環境變數 {missing_str}（請於本機 .env 設定後自動啟用）",
            file=sys.stderr,
        )
    elif cp_stats["status"] in ("failed", "partial"):
        err_detail = "; ".join(cp_stats["errors"][:3]) or "部分網址未取得合法分潤短鏈"
        print(
            f"  [酷澎 Deeplink API] 批次轉鏈降級（成功 {cp_stats['resolved_count']}/{cp_stats['candidate_count']}、"
            f"快取 {cp_stats['cache_hits']}、失敗 {cp_stats['failed_count']}）：{err_detail}",
            file=sys.stderr,
        )
    elif cp_stats["resolved_count"] > 0:
        print(
            f"  [酷澎 Deeplink API] 成功轉換 {cp_stats['resolved_count']} 筆酷澎分潤連結"
            f"（快取命中 {cp_stats['cache_hits']}、API 新轉 {cp_stats['api_fetched']}、批次 {cp_stats['batches_sent']}）",
            file=sys.stderr,
        )

    aff_stats = result["affiliate_stats"]
    if aff_stats["top_unapplied"] > 0:
        missing_parts = [
            f"{reason}={cnt}"
            for reason, cnt in aff_stats["unapplied_reasons"].items()
            if reason.startswith(("missing_template:", "coupang_deeplink_api_error:"))
        ]
        detail = f"（缺分潤模板或 API 錯誤：{', '.join(missing_parts)}）" if missing_parts else ""
        print(
            f"  [分潤診斷] Top {result['top_count']} 含 {aff_stats['top_applied']} 筆已套用分潤 / "
            f"{aff_stats['top_unapplied']} 筆未套用{detail}",
            file=sys.stderr,
        )

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / f"{args.date}.json"
    latest_file = out_dir / "latest.json"

    payload = {
        "date": args.date,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "source_raw": str(in_path),
        **result,
    }
    encoded = json.dumps(payload, ensure_ascii=False, indent=2)
    out_file.write_text(encoded, encoding="utf-8")
    latest_file.write_text(encoded, encoding="utf-8")

    changed = True
    hash_file = out_dir / ".last_precheck_hash"
    if args.precheck:
        prev_hash = hash_file.read_text(encoding="utf-8").strip() if hash_file.exists() else ""
        if result["top_count"] == 0 or prev_hash == result["fingerprint"]:
            changed = False
        else:
            hash_file.write_text(result["fingerprint"], encoding="utf-8")

    print(
        json.dumps(
            {
                "ok": True,
                "output": str(out_file),
                "top_count": result["top_count"],
                "affiliate_applied_in_top": aff_stats["top_applied"],
                "affiliate_stats": aff_stats,
                "coupang_deeplink_stats": cp_stats,
                "rejected_fake_or_overpriced": result["verification_stats"]["rejected_fake_or_overpriced"],
                "changed": changed,
                "fingerprint": result["fingerprint"][:12],
            },
            ensure_ascii=False,
        )
    )
    if args.precheck and not changed:
        return 10
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
