#!/usr/bin/env python3
"""Stage 5 (0-Token 純腳本)：吃進蝦皮／酷澎分潤 CSV 報表，產出 data/stats/weekly.json。

計算各品類點擊率、轉單率、總收益與「跨店整車歸因比例」（cross_shop_order_ratio / cross_shop_commission_ratio）。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from tw_deal_radar.report_parser import aggregate_weekly_reports


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="0-Token Stage 5: 彙整每週蝦皮／酷澎聯盟分潤 CSV 報表")
    parser.add_argument("inputs", nargs="*", help="CSV 檔案路徑（省略則自動掃描 data/reports_in/*.csv）")
    parser.add_argument("--in-dir", default=str(ROOT / "data" / "reports_in"), help="預設報表輸入資料夾")
    parser.add_argument("--out", default=str(ROOT / "data" / "stats" / "weekly.json"), help="輸出週報 JSON 路徑")
    parser.add_argument("--period", help="自訂週期標籤（例如 2026-W52）")
    args = parser.parse_args(argv)

    csv_paths: list[Path] = []
    if args.inputs:
        csv_paths = [Path(p) for p in args.inputs]
    else:
        in_dir = Path(args.in_dir)
        if in_dir.exists():
            csv_paths = sorted(in_dir.glob("*.csv"))

    stats = aggregate_weekly_reports(csv_paths, period_label=args.period)
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")

    print(
        json.dumps(
            {
                "ok": True,
                "output": str(out_path),
                "source_files": stats["source_files"],
                "summary": stats["summary"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
