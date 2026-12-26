#!/bin/bash
# Orca 排程 --precheck 專用腳本（0 Token）：
# 1) 執行 1_fetch_deals.py 抓取原始資料
# 2) 執行 2_calc_metrics.py --precheck 精算與跨平台防灌水比價核實
#    - 若今日有新商品或價格異動 → exit 0（Orca 接著喚醒 deal-chief）
#    - 若今日無異動或無達標商品 → exit 10（Orca 直接跳過 AI，0 Token 消耗！）
set -euo pipefail
cd "$(dirname "$0")/../.."

DATE="${1:-$(date '+%Y-%m-%d')}"
python3 scripts/pipeline/1_fetch_deals.py --date "$DATE"
python3 scripts/pipeline/2_calc_metrics.py --date "$DATE" --precheck
