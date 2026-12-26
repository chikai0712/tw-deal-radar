#!/usr/bin/env python3
"""Stage 3 (0-Token 純腳本)：硬性台灣導購合規風控過濾（醫療禁詞／大陸用語／防假折數／分潤揭露）。

通過回傳 exit code 0；有任一違規回傳 exit code 2，並印出結構化 JSON 違規清單。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from tw_deal_radar.compliance_linter import lint_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="0-Token Stage 3: 台灣導購文案硬性風控檢查")
    parser.add_argument("target", nargs="?", default=str(ROOT / "drafts"), help="要檢查的檔案或資料夾（預設 drafts/）")
    parser.add_argument("--no-disclosure-check", action="store_true", help="略過分潤利益揭露聲明檢查（內部草稿用）")
    parser.add_argument("--no-price-evidence-check", action="store_true", help="略過跨平台比價依據檢查")
    args = parser.parse_args(argv)

    target = Path(args.target)
    if not target.exists():
        print(json.dumps({"ok": False, "passed": False, "error": f"找不到檢查目標：{target}"}, ensure_ascii=False))
        return 1

    report = lint_path(
        target,
        require_disclosure=not args.no_disclosure_check,
        require_price_evidence=not args.no_price_evidence_check,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
