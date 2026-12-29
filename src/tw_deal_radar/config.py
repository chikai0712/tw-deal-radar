from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "deal_radar.db"
SEED_SKUS_PATH = PROJECT_ROOT / "data" / "seed_skus.json"

# Coupang Partners Deeplink API defaults (credentials must be set via local .env / env vars)
DEFAULT_COUPANG_API_BASE_URL = "https://api-gateway.tw.coupang.com"
COUPANG_DEEPLINK_API_PATH = "/v2/providers/affiliate_open_api/apis/openapi/v1/deeplink"
DEFAULT_COUPANG_DEEPLINK_CACHE_PATH = PROJECT_ROOT / "data" / "coupang_deeplinks.json"


def _load_dotenv_if_present() -> None:
    env_file = PROJECT_ROOT / ".env"
    if not env_file.exists():
        return
    for raw_line in env_file.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


_load_dotenv_if_present()


def get_db_path() -> Path:
    env_path = os.getenv("DEAL_RADAR_DB_PATH")
    if not env_path:
        return DEFAULT_DB_PATH
    p = Path(env_path)
    return p if p.is_absolute() else PROJECT_ROOT / p


def get_coupang_api_env() -> dict[str, str]:
    """Read Coupang Partners Deeplink API settings from environment variables.

    Canonical keys:
      - COUPANG_ACCESS_KEY (legacy fallback: COUPANG_PARTNERS_ACCESS_KEY)
      - COUPANG_SECRET_KEY (legacy fallback: COUPANG_PARTNERS_SECRET_KEY)
      - COUPANG_SUB_ID (optional)
      - COUPANG_API_BASE_URL (optional, default https://api-gateway.tw.coupang.com)
    """
    access_key = (
        os.getenv("COUPANG_ACCESS_KEY", "").strip()
        or os.getenv("COUPANG_PARTNERS_ACCESS_KEY", "").strip()
    )
    secret_key = (
        os.getenv("COUPANG_SECRET_KEY", "").strip()
        or os.getenv("COUPANG_PARTNERS_SECRET_KEY", "").strip()
    )
    sub_id = os.getenv("COUPANG_SUB_ID", "").strip()
    base_url = (
        os.getenv("COUPANG_API_BASE_URL", "").strip() or DEFAULT_COUPANG_API_BASE_URL
    ).rstrip("/")
    return {
        "access_key": access_key,
        "secret_key": secret_key,
        "sub_id": sub_id,
        "base_url": base_url,
    }


@dataclass(frozen=True)
class ChannelFeeConfig:
    """2026/12/11 台灣各銷售通路費率結構設定。"""

    channel: str
    display_name: str
    commission_rate: float = 0.0
    promo_surcharge_rate: float = 0.0
    shipping_program_rate: float = 0.0
    shipping_program_flat: float = 0.0
    shipping_flat_min_order: float = 99.0
    payment_fee_rate: float = 0.0
    payment_fee_flat: float = 0.0
    payment_includes_shipping: bool = False
    default_buyer_shipping: float = 0.0
    invoice_fee_flat: float = 0.0
    pre_order_fee_rate: float = 0.0
    return_buffer_rate: float = 0.02
    tax_rate: float = 0.0


# 2026/12/11 台灣蝦皮一般賣家（生活居家品類預設成交費 6%）與低費率替代通路預設表
CHANNEL_FEE_PRESETS: dict[str, ChannelFeeConfig] = {
    "shopee_plan1": ChannelFeeConfig(
        channel="shopee_plan1",
        display_name="蝦皮一般賣家（2026 方案一：免運 6.5%）",
        commission_rate=0.06,
        promo_surcharge_rate=0.04,  # 僅在 is_promo_day=True 且未開長期蝦幣時套用
        shipping_program_rate=0.065,
        shipping_program_flat=0.0,
        payment_fee_rate=0.025,
        payment_includes_shipping=True,
        default_buyer_shipping=45.0,
        invoice_fee_flat=0.0,
        return_buffer_rate=0.02,
    ),
    "shopee_plan2": ChannelFeeConfig(
        channel="shopee_plan2",
        display_name="蝦皮一般賣家（2026 方案二系統預設：每單固定 $65）",
        commission_rate=0.06,
        promo_surcharge_rate=0.04,
        shipping_program_rate=0.065,  # 訂單 < $99 時退回 6.5%
        shipping_program_flat=65.0,
        shipping_flat_min_order=99.0,
        payment_fee_rate=0.025,
        payment_includes_shipping=True,
        default_buyer_shipping=45.0,
        invoice_fee_flat=0.0,
        return_buffer_rate=0.02,
    ),
    "myship_711": ChannelFeeConfig(
        channel="myship_711",
        display_name="7-11 賣貨便（免平台成交費）",
        commission_rate=0.0,
        promo_surcharge_rate=0.0,
        shipping_program_rate=0.0,
        shipping_program_flat=0.0,
        payment_fee_rate=0.0,
        payment_fee_flat=10.0,  # 銀行匯款 / 帳務攤提估算
        payment_includes_shipping=False,
        default_buyer_shipping=38.0,
        return_buffer_rate=0.015,
    ),
    "line_group": ChannelFeeConfig(
        channel="line_group",
        display_name="LINE 社群團購 / 私域直售",
        commission_rate=0.0,
        promo_surcharge_rate=0.0,
        shipping_program_rate=0.0,
        shipping_program_flat=0.0,
        payment_fee_rate=0.0,
        payment_fee_flat=0.0,
        payment_includes_shipping=False,
        default_buyer_shipping=0.0,
        return_buffer_rate=0.01,
    ),
}

# 依商品材積自動套用合理包材費（28-32cm 長柄鍋具多數超超商 45cm 限制，紙箱+氣泡紙約 45 元）
PACKAGING_COST_BY_TIER: dict[str, float] = {
    "convenience_store": 15.0,
    "home_delivery": 45.0,
}

DEFAULT_WOW_MONTHLY_FEE = float(os.getenv("WOW_MONTHLY_FEE", "59"))
DEFAULT_WOW_MONTHLY_ORDERS = int(os.getenv("WOW_MONTHLY_ORDERS", "30"))
DEFAULT_CARD_CASHBACK_RATE = float(os.getenv("DEFAULT_CARD_CASHBACK_RATE", "0.03"))
