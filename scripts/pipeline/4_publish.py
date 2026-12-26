#!/usr/bin/env python3
"""Stage 4 (0-Token 純腳本)：核准後一鍵發布（重建雷達站資料、合規覆核、LINE 推播、打包社群待發稿）。

安全護欄：
  - 預設為 `--dry-run` 預覽模式，必須明確加上 `--approve` 才會寫入正式發佈檔或呼叫 LINE Messaging API。
  - 發布前強制再跑一次 `3_lint_compliance` 檢查，任一違規直接阻斷發布！
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from tw_deal_radar.compliance_linter import lint_path
from tw_deal_radar.db import DealRadarDB
from tw_deal_radar.notifier_line import send_line_push_message
from tw_deal_radar.notifier_threads import (
    publish_threads_post_with_reply,
    split_threads_draft,
    threads_whoami,
)
from tw_deal_radar.web_exporter import export_web_data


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
    parser.add_argument("--push-line", action="store_true", help="搭配 --approve 同時呼叫 LINE Messaging API 推播")
    parser.add_argument("--push-threads", action="store_true", help="搭配 --approve 發布 Threads 主文＋自動第一則留言分潤連結")
    parser.add_argument("--threads-env", help="選填：共用其他專案的 .env.local 路徑（如 ai-video-studio/.env.local）")
    parser.add_argument("--threads-whoami", action="store_true", help="只檢查目前生效的 Threads 帳號 handle，不發布任何內容")
    parser.add_argument("--skip-web", action="store_true", help="不重建 web/data.json")
    args = parser.parse_args(argv)

    threads_fb = Path(args.threads_env).expanduser() if args.threads_env else None
    if args.threads_whoami:
        info = threads_whoami(fallback_env_file=threads_fb)
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return 0 if info.get("ok") else 1

    dry_run = not args.approve
    picks_path = Path(args.picks) if args.picks else (ROOT / "data" / "picks" / f"{args.date}.json")
    drafts_dir = Path(args.drafts_dir) if args.drafts_dir else (ROOT / "drafts" / args.date)

    # 1. 發布前強制合規複檢（有草稿才檢查；若違規直接阻斷）
    lint_report: dict[str, Any] = {"files_checked": 0, "passed": True, "total_errors": 0}
    if drafts_dir.exists():
        lint_report = lint_path(drafts_dir, require_disclosure=True, require_price_evidence=True)
        if not lint_report["passed"] and lint_report["files_checked"] > 0:
            print(
                json.dumps(
                    {
                        "ok": False,
                        "blocked_by": "compliance_linter",
                        "lint_report": lint_report,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 2

    summary: dict[str, Any] = {
        "ok": True,
        "date": args.date,
        "dry_run": dry_run,
        "picks_exists": picks_path.exists(),
        "drafts_checked": lint_report["files_checked"],
        "actions": [],
    }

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
    line_text = _find_line_draft(drafts_dir) if drafts_dir.exists() else ""
    if args.push_line and line_text:
        resp = send_line_push_message(text=line_text, dry_run=dry_run)
        summary["actions"].append({"action": "line_push", "dry_run": dry_run, "result": resp})
    elif args.push_line:
        summary["actions"].append({"action": "line_push", "status": "skipped_no_line_draft"})

    # 5. Threads Graph API 自動發文（防限流：主文＋第一則回覆放分潤連結）
    if args.push_threads:
        t_main, t_reply = _find_threads_draft(drafts_dir) if drafts_dir.exists() else ("", "")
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
