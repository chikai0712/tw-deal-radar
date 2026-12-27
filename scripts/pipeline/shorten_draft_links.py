#!/usr/bin/env python3
"""發布前預處理（0-Token 純腳本）：壓縮草稿或選品 JSON 內已驗證的分潤連結。

用途：
  - 在文案送審與計算 draft_sha 前，把超長聯盟分潤追蹤連結壓縮為短網址，
    將 Threads 第一則回覆穩定壓進 500 字上限（保留空間給商品名稱＋跨境／分潤揭露）。
  - 嚴格只壓縮已通過 is_affiliate_url 驗證的分潤連結，絕不包裝 0 分潤原連結。
  - 所有短網址寫入本機對照表（data/short_links.json，不進 Git），供 Stage 4 發布前稽核。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from tw_deal_radar.affiliate import is_affiliate_url
from tw_deal_radar.notifier_threads import REPLY_SEPARATOR, THREADS_MAX_CHARS
from tw_deal_radar.url_shortener import AffiliateUrlShortener, load_shortener_config

DRAFT_TEXT_FILENAMES: tuple[str, ...] = (
    "threads.md",
    "threads.txt",
    "threads_post.txt",
    "threads_reply.txt",
    "threads_reply.md",
    "line.txt",
    "line.md",
    "line_push.txt",
    "line_post.txt",
)


def _compute_draft_sha(drafts_dir: Path) -> str:
    if not drafts_dir.exists() or not drafts_dir.is_dir():
        return ""
    files = sorted(
        p for p in drafts_dir.iterdir()
        if p.is_file() and p.suffix.lower() in (".md", ".txt")
    )
    if not files:
        return ""
    h = hashlib.sha256()
    for f in files:
        h.update(f.name.encode("utf-8"))
        h.update(b"\0")
        h.update(f.read_bytes())
        h.update(b"\0")
    return h.hexdigest()[:6]


def _threads_char_metrics(text: str) -> dict[str, Any]:
    raw = (text or "").strip()
    if REPLY_SEPARATOR in raw:
        main_part, reply_part = raw.split(REPLY_SEPARATOR, 1)
        main_s = main_part.strip()
        reply_s = reply_part.strip()
    else:
        main_s = raw
        reply_s = ""
    return {
        "main_chars": len(main_s),
        "reply_chars": len(reply_s),
        "main_fits_500": len(main_s) <= THREADS_MAX_CHARS,
        "reply_fits_500": len(reply_s) <= THREADS_MAX_CHARS,
    }


def compress_picks_json(
    json_path: Path,
    shortener: AffiliateUrlShortener,
    *,
    dry_run: bool = False,
    fail_safe: bool = True,
) -> dict[str, Any]:
    doc = json.loads(json_path.read_text(encoding="utf-8"))
    items = doc.get("items") if isinstance(doc, dict) else (doc if isinstance(doc, list) else [])
    shortened = 0
    cached = 0
    skipped_non_aff = 0
    failed = 0
    links: list[dict[str, Any]] = []

    for it in items:
        if not isinstance(it, dict):
            continue
        aff_url = str(it.get("affiliate_url") or "").strip()
        if not aff_url or not is_affiliate_url(aff_url, extra_hosts=shortener.config.extra_tracked_hosts):
            skipped_non_aff += 1
            continue
        res = shortener.shorten_affiliate_url(aff_url, fail_safe=fail_safe)
        it["short_url"] = res.short_url
        it["publish_url"] = res.final_url
        it["shortener_provider"] = res.provider
        it["shortener_error"] = res.error
        links.append(res.to_dict())
        if res.ok and res.short_url:
            shortened += 1
            if res.cached:
                cached += 1
        elif not res.ok:
            failed += 1

    if not dry_run:
        json_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")

    return {
        "ok": failed == 0 or fail_safe,
        "mode": "json",
        "target": str(json_path),
        "dry_run": dry_run,
        "provider": shortener.provider.name,
        "shortened_count": shortened,
        "cached_count": cached,
        "skipped_non_affiliate": skipped_non_aff,
        "failed_count": failed,
        "links": links,
    }


def compress_drafts_dir(
    drafts_dir: Path,
    shortener: AffiliateUrlShortener,
    *,
    dry_run: bool = False,
    fail_safe: bool = True,
) -> dict[str, Any]:
    files_out: list[dict[str, Any]] = []
    totals = {
        "shortened_count": 0,
        "cached_count": 0,
        "skipped_non_affiliate": 0,
        "failed_count": 0,
    }
    threads_summary: dict[str, Any] = {}

    for name in DRAFT_TEXT_FILENAMES:
        fpath = drafts_dir / name
        if not fpath.exists() or not fpath.is_file():
            continue
        raw = fpath.read_text(encoding="utf-8")
        before_threads = _threads_char_metrics(raw) if name.startswith("threads") else None
        updated, stats = shortener.shorten_affiliate_urls_in_text(raw, fail_safe=fail_safe)
        after_threads = _threads_char_metrics(updated) if name.startswith("threads") else None
        if not dry_run and updated != raw:
            fpath.write_text(updated, encoding="utf-8")

        totals["shortened_count"] += stats["shortened_count"]
        totals["cached_count"] += stats["cached_count"]
        totals["skipped_non_affiliate"] += stats["skipped_non_affiliate"]
        totals["failed_count"] += stats["failed_count"]

        entry: dict[str, Any] = {"file": name, **stats}
        if before_threads and after_threads:
            entry["threads_before"] = before_threads
            entry["threads_after"] = after_threads
            if name in ("threads.md", "threads.txt", "threads_post.txt"):
                threads_summary = {"before": before_threads, "after": after_threads}
        files_out.append(entry)

    return {
        "ok": totals["failed_count"] == 0 or fail_safe,
        "mode": "drafts_dir",
        "target": str(drafts_dir),
        "dry_run": dry_run,
        "provider": shortener.provider.name,
        "draft_sha": _compute_draft_sha(drafts_dir),
        "threads_chars": threads_summary,
        **totals,
        "files": files_out,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="0-Token 發布前預處理：壓縮草稿或選品 JSON 內的分潤連結")
    parser.add_argument("target", help="目標草稿資料夾（如 drafts/2026-12-27）或選品 JSON（如 data/picks/2026-12-27.json）")
    parser.add_argument("--provider", help="覆寫短網址 provider（none / cloudflare_worker / short_io / dub / tinyurl / is_gd）")
    parser.add_argument("--cache-path", help="本機短網址快取對照檔路徑（預設 data/short_links.json）")
    parser.add_argument("--dry-run", action="store_true", help="只預覽壓縮前後字數與對照，不寫回檔案")
    parser.add_argument("--strict", action="store_true", help="任一短網址呼叫失敗即中止並回傳非零退出碼")
    args = parser.parse_args(argv)

    target = Path(args.target)
    if not target.exists():
        print(json.dumps({"ok": False, "error": f"找不到目標路徑：{target}"}, ensure_ascii=False))
        return 1

    cfg = load_shortener_config(
        provider_override=args.provider,
        cache_path_override=Path(args.cache_path) if args.cache_path else None,
    )
    shortener = AffiliateUrlShortener(cfg)

    try:
        if target.is_file() and target.suffix.lower() == ".json":
            report = compress_picks_json(target, shortener, dry_run=args.dry_run, fail_safe=not args.strict)
        elif target.is_dir():
            report = compress_drafts_dir(target, shortener, dry_run=args.dry_run, fail_safe=not args.strict)
        else:
            raw = target.read_text(encoding="utf-8")
            updated, stats = shortener.shorten_affiliate_urls_in_text(raw, fail_safe=not args.strict)
            if not args.dry_run and updated != raw:
                target.write_text(updated, encoding="utf-8")
            report = {
                "ok": stats["failed_count"] == 0 or not args.strict,
                "mode": "file",
                "target": str(target),
                "dry_run": args.dry_run,
                **stats,
            }
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        return 1

    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
