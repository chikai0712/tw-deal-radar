#!/usr/bin/env python3
"""Stage 4 (0-Token 純腳本)：核准後一鍵發布（重建雷達站資料、合規覆核、LINE 推播、打包社群待發稿）。

安全護欄：
  - 預設為 `--dry-run` 預覽模式，必須明確加上 `--approve` 才會寫入正式發佈檔或呼叫 LINE Messaging API。
  - 發布前強制再跑一次 `3_lint_compliance` 檢查，任一違規直接阻斷發布！
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
import urllib.parse
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from tw_deal_radar.affiliate import (
    ALREADY_TRACKED_HOSTS,
    EXTRA_TRACKED_HOSTS,
    is_affiliate_url,
)
from tw_deal_radar.compliance_linter import lint_path
from tw_deal_radar.db import DealRadarDB
from tw_deal_radar.notifier_line import send_line_push_message
from tw_deal_radar.notifier_threads import (
    REPLY_SEPARATOR,
    THREADS_MAX_CHARS,
    publish_threads_post_with_reply,
    split_threads_draft,
    threads_whoami,
)
from tw_deal_radar.url_shortener import (
    AffiliateUrlShortener,
    ShortLinkStore,
    load_shortener_config,
)
from tw_deal_radar.web_exporter import export_web_data

_URL_RE = re.compile(r"https?://[^\s<>\"'）)」】]+")
_EXTRA_ICHANNELS_HOSTS = EXTRA_TRACKED_HOSTS
_DRAFT_TEXT_FILENAMES: tuple[str, ...] = (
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


def compute_draft_sha(drafts_dir: Path) -> str:
    """對 drafts/<date>/ 所有文案檔算出 6 碼指紋，確保人類看過的原文與實際發布內容 100% 一致。"""
    if not drafts_dir.exists():
        return ""
    h = hashlib.sha256()
    files = sorted(
        p for p in drafts_dir.iterdir()
        if p.is_file() and p.suffix.lower() in (".md", ".txt")
    )
    if not files:
        return ""
    for f in files:
        h.update(f.name.encode("utf-8"))
        h.update(b"\0")
        h.update(f.read_bytes())
        h.update(b"\0")
    return h.hexdigest()[:6]


def inspect_affiliate_links(
    texts: list[str],
    *,
    short_link_store: ShortLinkStore | None = None,
    extra_tracked_hosts: tuple[str, ...] = (),
) -> dict[str, Any]:
    """統計待發文案中的總連結數與已掛分潤追蹤碼的連結數，避免發出 0 分潤導購文。

    安全規則：
      - 直接分潤網址（ALREADY_TRACKED_HOSTS + EXTRA_TRACKED_HOSTS）計為有效分潤連結。
      - 短網址僅在存在於本機對照表（short_link_store）且其對應之 original_url 重新通過
        is_affiliate_url 檢核時，才計為有效分潤連結，並輸出對照表供稽核。
      - 任何未登錄或指向非分潤原連結的短網址一律視為非分潤連結，絕不繞過 exit 4 防護。
    """
    all_urls: list[str] = []
    aff_urls: list[str] = []
    direct_aff_urls: list[str] = []
    shortened_aff_urls: list[str] = []
    resolved_short_links: list[dict[str, Any]] = []
    non_aff_urls: list[str] = []

    for txt in texts:
        for u in _URL_RE.findall(txt or ""):
            u_clean = u.rstrip(".,;)")
            if u_clean in all_urls:
                continue
            all_urls.append(u_clean)
            if is_affiliate_url(u_clean, extra_hosts=extra_tracked_hosts):
                aff_urls.append(u_clean)
                direct_aff_urls.append(u_clean)
            elif short_link_store is not None:
                resolved = short_link_store.resolve_verified_affiliate_short_url(
                    u_clean,
                    extra_tracked_hosts=extra_tracked_hosts,
                )
                if resolved:
                    aff_urls.append(u_clean)
                    shortened_aff_urls.append(u_clean)
                    resolved_short_links.append(resolved)
                else:
                    non_aff_urls.append(u_clean)
            else:
                non_aff_urls.append(u_clean)
    return {
        "total_urls": len(all_urls),
        "affiliate_urls_count": len(aff_urls),
        "direct_affiliate_urls_count": len(direct_aff_urls),
        "shortened_affiliate_urls_count": len(shortened_aff_urls),
        "non_affiliate_urls_count": len(non_aff_urls),
        "affiliate_urls": aff_urls,
        "resolved_short_links": resolved_short_links,
        "non_affiliate_urls": non_aff_urls,
    }


def _read_raw_threads_parts(drafts_dir: Path) -> tuple[str, str]:
    """讀取未截斷的 Threads 主文與回覆全文，供字數檢核使用。"""
    raw_main = ""
    for candidate in ("threads.md", "threads.txt", "threads_post.txt"):
        p = drafts_dir / candidate
        if p.exists():
            raw_main = p.read_text(encoding="utf-8").strip()
            break
    explicit_reply = ""
    for candidate in ("threads_reply.txt", "threads_reply.md"):
        p = drafts_dir / candidate
        if p.exists():
            explicit_reply = p.read_text(encoding="utf-8").strip()
            break
    if not raw_main:
        return "", ""
    if REPLY_SEPARATOR in raw_main:
        parts = raw_main.split(REPLY_SEPARATOR, 1)
        return parts[0].strip(), (explicit_reply or parts[1].strip())
    return raw_main, explicit_reply


def shorten_drafts_in_dir(
    drafts_dir: Path,
    shortener: AffiliateUrlShortener,
    *,
    dry_run_write: bool = False,
) -> dict[str, Any]:
    """在審核與發布前，將 drafts/<date>/ 內已驗證的分潤連結壓縮為短網址。"""
    files_report: list[dict[str, Any]] = []
    totals = {
        "provider": shortener.provider.name,
        "files_processed": 0,
        "shortened_count": 0,
        "cached_count": 0,
        "skipped_non_affiliate": 0,
        "failed_count": 0,
        "files": files_report,
    }
    if not drafts_dir.exists():
        return totals

    for name in _DRAFT_TEXT_FILENAMES:
        fpath = drafts_dir / name
        if not fpath.exists() or not fpath.is_file():
            continue
        raw = fpath.read_text(encoding="utf-8")
        updated, stats = shortener.shorten_affiliate_urls_in_text(raw, fail_safe=True)
        if not dry_run_write and updated != raw:
            fpath.write_text(updated, encoding="utf-8")
        totals["files_processed"] += 1
        totals["shortened_count"] += stats["shortened_count"]
        totals["cached_count"] += stats["cached_count"]
        totals["skipped_non_affiliate"] += stats["skipped_non_affiliate"]
        totals["failed_count"] += stats["failed_count"]
        files_report.append({"file": name, **stats})
    return totals


def _find_line_draft(drafts_dir: Path) -> str:
    for candidate in ("line.txt", "line.md", "line_push.txt", "line_post.txt"):
        p = drafts_dir / candidate
        if p.exists():
            return p.read_text(encoding="utf-8").strip()
    return ""


def _find_threads_draft(drafts_dir: Path) -> tuple[str, str]:
    raw_main = ""
    for candidate in ("threads.md", "threads.txt", "threads_post.txt"):
        p = drafts_dir / candidate
        if p.exists():
            raw_main = p.read_text(encoding="utf-8").strip()
            break
    explicit_reply = ""
    for candidate in ("threads_reply.txt", "threads_reply.md"):
        p = drafts_dir / candidate
        if p.exists():
            explicit_reply = p.read_text(encoding="utf-8").strip()
            break
    if not raw_main:
        return "", ""
    return split_threads_draft(raw_main, explicit_reply=explicit_reply)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="0-Token Stage 4: 核准後一鍵發布與打包")
    parser.add_argument("--date", default=datetime.now().strftime("%Y-%m-%d"), help="日期戳記 YYYY-MM-DD")
    parser.add_argument("--picks", help="已核准的選品 JSON（預設 data/picks/<date>.json）")
    parser.add_argument("--drafts-dir", help="待發草稿資料夾（預設 drafts/<date>）")
    parser.add_argument("--db", help="自訂 SQLite 資料庫路徑")
    parser.add_argument("--web-out", help="靜態站輸出 JSON 路徑（預設 web/data.json）")
    parser.add_argument("--approve", action="store_true", help="明確授權正式執行（未加此旗標一律 dry-run）")
    parser.add_argument("--confirm-draft-sha", default="", help="正式發布時必填：人類親眼確認完整文案後的 6 碼 draft_sha 指紋")
    parser.add_argument("--allow-no-affiliate", action="store_true", help="明確允許 0 條分潤連結的貼文外發（預設阻擋）")
    parser.add_argument("--push-line", action="store_true", help="搭配 --approve 同時呼叫 LINE Messaging API 推播")
    parser.add_argument("--push-threads", action="store_true", help="搭配 --approve 發布 Threads 主文＋自動第一則留言分潤連結")
    parser.add_argument("--threads-env", help="選填：共用其他專案的 .env.local 路徑（如 ai-video-studio/.env.local）")
    parser.add_argument("--threads-whoami", action="store_true", help="只檢查目前生效的 Threads 帳號 handle，不發布任何內容")
    parser.add_argument("--skip-web", action="store_true", help="不重建 web/data.json")
    parser.add_argument(
        "--shorten-drafts",
        action="store_true",
        help="發布前預處理（僅限 dry-run 預覽階段）：將草稿內已驗證的分潤連結壓縮為短網址並重算 draft_sha",
    )
    parser.add_argument(
        "--shortener-provider",
        help="覆寫短網址 provider（none / cloudflare_worker / short_io / dub / tinyurl / is_gd）",
    )
    parser.add_argument(
        "--short-links-cache",
        help="本機短網址對照表路徑（預設 data/short_links.json，用於快取與 0 分潤安全覆核）",
    )
    args = parser.parse_args(argv)

    threads_fb = Path(args.threads_env).expanduser() if args.threads_env else None
    if args.threads_whoami:
        info = threads_whoami(fallback_env_file=threads_fb)
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return 0 if info.get("ok") else 1

    dry_run = not args.approve
    if not dry_run and args.shorten_drafts:
        print(
            json.dumps(
                {
                    "ok": False,
                    "blocked_by": "shorten_drafts_forbidden_on_approve",
                    "message": "拒絕執行：正式發布（--approve）時禁止搭配 --shorten-drafts 現場改寫草稿，請先於 dry-run 階段壓縮連結並讓 CK 審閱新版 draft_sha。",
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 3

    picks_path = Path(args.picks) if args.picks else (ROOT / "data" / "picks" / f"{args.date}.json")
    drafts_dir = Path(args.drafts_dir) if args.drafts_dir else (ROOT / "drafts" / args.date)

    short_cfg = load_shortener_config(
        provider_override=args.shortener_provider,
        cache_path_override=Path(args.short_links_cache) if args.short_links_cache else None,
    )
    short_store = ShortLinkStore(short_cfg.cache_path)

    shorten_report: dict[str, Any] | None = None
    if args.shorten_drafts and drafts_dir.exists():
        shortener = AffiliateUrlShortener(short_cfg, store=short_store)
        shorten_report = shorten_drafts_in_dir(drafts_dir, shortener, dry_run_write=False)

    # 1. 發布前強制合規複檢（有草稿才檢查；若違規直接阻斷）
    draft_sha = compute_draft_sha(drafts_dir)
    line_text = _find_line_draft(drafts_dir) if drafts_dir.exists() else ""
    raw_t_main, raw_t_reply = _read_raw_threads_parts(drafts_dir) if drafts_dir.exists() else ("", "")
    t_main, t_reply = _find_threads_draft(drafts_dir) if drafts_dir.exists() else ("", "")
    aff_audit = inspect_affiliate_links(
        [line_text, raw_t_main, raw_t_reply],
        short_link_store=short_store,
        extra_tracked_hosts=short_cfg.extra_tracked_hosts,
    )
    threads_length_check = {
        "max_chars": THREADS_MAX_CHARS,
        "raw_main_chars": len(raw_t_main),
        "raw_reply_chars": len(raw_t_reply),
        "main_exceeds_limit": len(raw_t_main) > THREADS_MAX_CHARS,
        "reply_exceeds_limit": len(raw_t_reply) > THREADS_MAX_CHARS,
    }

    lint_report: dict[str, Any] = {"files_checked": 0, "passed": True, "total_errors": 0}
    if drafts_dir.exists():
        lint_report = lint_path(drafts_dir, require_disclosure=True, require_price_evidence=True)
        if not lint_report["passed"] and lint_report["files_checked"] > 0:
            print(
                json.dumps(
                    {
                        "ok": False,
                        "blocked_by": "compliance_linter",
                        "draft_sha": draft_sha,
                        "lint_report": lint_report,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 2

    # 1B. 硬鎖：正式發布（--approve）且有草稿時，必須驗證人類看過全文後的 6 碼確認碼
    if not dry_run and draft_sha:
        if args.confirm_draft_sha.strip().lower() != draft_sha.lower():
            print(
                json.dumps(
                    {
                        "ok": False,
                        "blocked_by": "missing_or_mismatched_draft_sha",
                        "expected_draft_sha": draft_sha,
                        "received_draft_sha": args.confirm_draft_sha,
                        "message": "拒絕發布：須先將完整待發文案秀給 CK 逐字確認，並由 CK 核准帶入正確的 --confirm-draft-sha 6 碼確認碼。",
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 3

    # 1C. 硬鎖：外發社群（--push-threads / --push-line）時，預設阻擋 0 條分潤連結的空包彈貼文
    if not dry_run and (args.push_threads or args.push_line) and not args.allow_no_affiliate:
        if aff_audit["affiliate_urls_count"] == 0:
            print(
                json.dumps(
                    {
                        "ok": False,
                        "blocked_by": "zero_affiliate_links",
                        "draft_sha": draft_sha,
                        "affiliate_audit": aff_audit,
                        "message": "拒絕發布：待發文案內含 0 條分潤追蹤連結！請先確認已套用通路王/聯盟網分潤連結（或明確加 --allow-no-affiliate 覆寫）。",
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 4

    summary: dict[str, Any] = {
        "ok": True,
        "date": args.date,
        "dry_run": dry_run,
        "draft_sha": draft_sha,
        "picks_exists": picks_path.exists(),
        "drafts_checked": lint_report["files_checked"],
        "affiliate_audit": aff_audit,
        "threads_length_check": threads_length_check,
        "actions": [],
    }
    if shorten_report is not None:
        summary["shorten_report"] = shorten_report

    # 2. 更新雷達靜態站資料
    if not args.skip_web:
        if dry_run:
            summary["actions"].append({"action": "export_web_data", "status": "dry_run"})
        else:
            db = DealRadarDB(Path(args.db) if args.db else None)
            db.seed_from_json()
            web_res = export_web_data(db, Path(args.web_out) if args.web_out else None)
            summary["actions"].append({"action": "export_web_data", "status": "done", "result": web_res})

    # 3. 同步匯出精選 picks 與發佈打包目錄
    bundle_dir = ROOT / "drafts" / "published" / args.date
    if picks_path.exists() or drafts_dir.exists():
        if dry_run:
            summary["actions"].append({"action": "bundle_drafts", "target": str(bundle_dir), "status": "dry_run"})
        else:
            bundle_dir.mkdir(parents=True, exist_ok=True)
            if picks_path.exists():
                shutil.copy2(picks_path, bundle_dir / "picks.json")
            if drafts_dir.exists():
                for f in drafts_dir.iterdir():
                    if f.is_file():
                        shutil.copy2(f, bundle_dir / f.name)
            summary["actions"].append({"action": "bundle_drafts", "target": str(bundle_dir), "status": "done"})

    # 4. LINE Messaging API 推播（僅在有文案且明確要求推播時）
    if args.push_line and line_text:
        resp = send_line_push_message(text=line_text, dry_run=dry_run)
        summary["actions"].append({"action": "line_push", "dry_run": dry_run, "result": resp})
    elif args.push_line:
        summary["actions"].append({"action": "line_push", "status": "skipped_no_line_draft"})

    # 5. Threads Graph API 自動發文（防限流：主文＋第一則回覆放分潤連結）
    if args.push_threads:
        if t_main:
            t_resp = publish_threads_post_with_reply(
                main_text=t_main,
                reply_text=t_reply,
                dry_run=dry_run,
                fallback_env_file=threads_fb,
            )
            summary["actions"].append({"action": "threads_push", "dry_run": dry_run, "result": t_resp})
            if not t_resp.get("ok"):
                summary["ok"] = False
        else:
            summary["actions"].append({"action": "threads_push", "status": "skipped_no_threads_draft"})

    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
