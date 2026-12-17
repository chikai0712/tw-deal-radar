from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field, replace
from typing import Optional

from .config import (
    CHANNEL_FEE_PRESETS,
    DEFAULT_CARD_CASHBACK_RATE,
    DEFAULT_WOW_MONTHLY_FEE,
    DEFAULT_WOW_MONTHLY_ORDERS,
    PACKAGING_COST_BY_TIER,
    ChannelFeeConfig,
)


@dataclass
class ProfitInput:
    purchase_price: float
    sell_price: float
    channel: str = "shopee_plan1"
    package_size_tier: str = "convenience_store"
    packaging_cost: Optional[float] = None
    coupon_discount: float = 0.0
    card_cashback_rate: float = DEFAULT_CARD_CASHBACK_RATE
    wow_monthly_fee: float = DEFAULT_WOW_MONTHLY_FEE
    wow_monthly_orders: int = DEFAULT_WOW_MONTHLY_ORDERS
    use_wow_membership: bool = True
    is_promo_day: bool = False
    has_long_term_coins: bool = False
    pre_order_days: int = 0
    buyer_shipping_fee: Optional[float] = None
    use_shopee_invoice: bool = False
    commission_rate_override: Optional[float] = None
    return_buffer_rate_override: Optional[float] = None
    tax_rate: float = 0.0
    bundle_qty: int = 1


@dataclass
class ProfitResult:
    channel: str
    channel_display: str
    bundle_qty: int
    gross_sell_price: float
    effective_purchase_cost: float
    commission_fee: float
    promo_surcharge_fee: float
    shipping_program_fee: float
    payment_fee: float
    pre_order_fee: float
    invoice_fee: float
    total_platform_fees: float
    platform_fee_ratio: float
    packaging_cost: float
    return_buffer: float
    tax_cost: float
    wow_fee_allocated: float
    total_other_costs: float
    net_profit: float
    net_margin: float
    roi_on_cost: float
    warnings: list[str]

    def to_dict(self) -> dict:
        return asdict(self)


def calculate_profit(inp: ProfitInput) -> ProfitResult:
    """依據 2026/12/11 台灣電商費率精準計算單筆（或組合包）淨利與淨利率。"""
    if inp.channel not in CHANNEL_FEE_PRESETS:
        raise ValueError(f"Unsupported channel: {inp.channel}")
    if inp.sell_price <= 0:
        raise ValueError("sell_price must be positive")
    if inp.purchase_price < 0:
        raise ValueError("purchase_price must be non-negative")
    if inp.bundle_qty < 1:
        raise ValueError("bundle_qty must be >= 1")

    cfg: ChannelFeeConfig = CHANNEL_FEE_PRESETS[inp.channel]
    warnings: list[str] = []

    gross_sell = float(inp.sell_price)
    total_buy_raw = float(inp.purchase_price) * inp.bundle_qty
    cashback = total_buy_raw * max(0.0, inp.card_cashback_rate)
    effective_buy = max(0.0, total_buy_raw - inp.coupon_discount - cashback)

    wow_alloc = (
        round(inp.wow_monthly_fee / max(1, inp.wow_monthly_orders), 2)
        if inp.use_wow_membership
        else 0.0
    )

    comm_rate = (
        inp.commission_rate_override
        if inp.commission_rate_override is not None
        else cfg.commission_rate
    )
    commission_fee = gross_sell * comm_rate

    promo_surcharge_fee = 0.0
    if inp.is_promo_day and not inp.has_long_term_coins and cfg.promo_surcharge_rate > 0:
        promo_surcharge_fee = gross_sell * cfg.promo_surcharge_rate
        warnings.append("大促日未開長期蝦幣回饋，額外加收 4% 成交手續費")

    # 2026/12/11 蝦皮免運及進階賣家專案：方案一 6.5% vs 方案二固定 $65（訂單 < $99 才按 6.5%）
    if cfg.shipping_program_flat > 0:
        if gross_sell >= cfg.shipping_flat_min_order:
            shipping_program_fee = cfg.shipping_program_flat
            if gross_sell < 1000:
                warnings.append(
                    f"高風險警示：客單價 NT${gross_sell:.0f} 套用方案二固定 $65，比方案一(6.5% = ${gross_sell * 0.065:.1f}) 更貴！"
                )
        else:
            shipping_program_fee = gross_sell * cfg.shipping_program_rate
    else:
        shipping_program_fee = gross_sell * cfg.shipping_program_rate

    buyer_shipping = (
        inp.buyer_shipping_fee
        if inp.buyer_shipping_fee is not None
        else cfg.default_buyer_shipping
    )
    payment_base = gross_sell + (buyer_shipping if cfg.payment_includes_shipping else 0.0)
    payment_fee = payment_base * cfg.payment_fee_rate + cfg.payment_fee_flat

    # 較長備貨加收（蝦皮 2 天 +2%，3 天以上 +3%）
    pre_order_fee = 0.0
    if inp.channel.startswith("shopee_") and inp.pre_order_days >= 2:
        rate = 0.02 if inp.pre_order_days == 2 else 0.03
        pre_order_fee = gross_sell * rate
        warnings.append(f"較長備貨({inp.pre_order_days}天)加收 {rate * 100:.0f}% 服務費")

    invoice_fee = 2.5 if (inp.channel.startswith("shopee_") and inp.use_shopee_invoice) else 0.0

    total_platform_fees = (
        commission_fee
        + promo_surcharge_fee
        + shipping_program_fee
        + payment_fee
        + pre_order_fee
        + invoice_fee
    )
    platform_fee_ratio = total_platform_fees / gross_sell

    default_pkg = PACKAGING_COST_BY_TIER.get(inp.package_size_tier, 20.0)
    pkg_cost = float(inp.packaging_cost) if inp.packaging_cost is not None else default_pkg
    if inp.package_size_tier == "home_delivery" and inp.channel == "myship_711":
        warnings.append("大型鍋具可能超過超商 45x30x30cm 材積限制，賣貨便出貨前務必確認箱規")

    ret_rate = (
        inp.return_buffer_rate_override
        if inp.return_buffer_rate_override is not None
        else cfg.return_buffer_rate
    )
    return_buffer = gross_sell * ret_rate
    tax_cost = gross_sell * max(0.0, inp.tax_rate)

    total_other_costs = pkg_cost + return_buffer + tax_cost + wow_alloc
    net_profit = gross_sell - effective_buy - total_platform_fees - total_other_costs
    net_margin = net_profit / gross_sell
    roi = (net_profit / effective_buy) if effective_buy > 0 else 0.0

    if net_profit <= 0:
        warnings.append("淨利為負或打平，切勿以目前價格進貨轉售")

    return ProfitResult(
        channel=inp.channel,
        channel_display=cfg.display_name,
        bundle_qty=inp.bundle_qty,
        gross_sell_price=round(gross_sell, 2),
        effective_purchase_cost=round(effective_buy, 2),
        commission_fee=round(commission_fee, 2),
        promo_surcharge_fee=round(promo_surcharge_fee, 2),
        shipping_program_fee=round(shipping_program_fee, 2),
        payment_fee=round(payment_fee, 2),
        pre_order_fee=round(pre_order_fee, 2),
        invoice_fee=round(invoice_fee, 2),
        total_platform_fees=round(total_platform_fees, 2),
        platform_fee_ratio=round(platform_fee_ratio, 4),
        packaging_cost=round(pkg_cost, 2),
        return_buffer=round(return_buffer, 2),
        tax_cost=round(tax_cost, 2),
        wow_fee_allocated=round(wow_alloc, 2),
        total_other_costs=round(total_other_costs, 2),
        net_profit=round(net_profit, 2),
        net_margin=round(net_margin, 4),
        roi_on_cost=round(roi, 4),
        warnings=warnings,
    )


def compare_channels(
    purchase_price: float,
    sell_price: float,
    package_size_tier: str = "convenience_store",
    bundle_qty: int = 1,
    is_promo_day: bool = False,
    card_cashback_rate: float = DEFAULT_CARD_CASHBACK_RATE,
    use_wow_membership: bool = True,
) -> dict[str, ProfitResult]:
    """一次比較蝦皮方案一、方案二、7-11賣貨便、LINE團購四種通路淨利。"""
    results: dict[str, ProfitResult] = {}
    for ch in ("shopee_plan1", "shopee_plan2", "myship_711", "line_group"):
        results[ch] = calculate_profit(
            ProfitInput(
                purchase_price=purchase_price,
                sell_price=sell_price,
                channel=ch,
                package_size_tier=package_size_tier,
                bundle_qty=bundle_qty,
                is_promo_day=is_promo_day,
                card_cashback_rate=card_cashback_rate,
                use_wow_membership=use_wow_membership,
            )
        )
    return results


def solve_max_purchase_price(
    sell_price: float,
    target_net_margin: float = 0.20,
    channel: str = "shopee_plan1",
    package_size_tier: str = "convenience_store",
    is_promo_day: bool = False,
    card_cashback_rate: float = DEFAULT_CARD_CASHBACK_RATE,
) -> float:
    """給定目標轉售價與目標淨利率，反推最高可進貨單價（未扣回饋前標價）。"""
    zero_cost_res = calculate_profit(
        ProfitInput(
            purchase_price=0.0,
            sell_price=sell_price,
            channel=channel,
            package_size_tier=package_size_tier,
            is_promo_day=is_promo_day,
            card_cashback_rate=0.0,
        )
    )
    max_effective_cost = zero_cost_res.net_profit - (sell_price * target_net_margin)
    if max_effective_cost <= 0:
        return 0.0
    max_raw_price = max_effective_cost / max(0.01, (1.0 - card_cashback_rate))
    return math.floor(max_raw_price)


def solve_min_sell_price(
    purchase_price: float,
    target_net_margin: float = 0.25,
    channel: str = "shopee_plan1",
    package_size_tier: str = "convenience_store",
    bundle_qty: int = 1,
    is_promo_day: bool = False,
    card_cashback_rate: float = DEFAULT_CARD_CASHBACK_RATE,
) -> int:
    """給定進貨價與目標淨利率，以二分搜尋反推最低整數轉售價（準確處理分段費率）。"""
    low = max(1, int(purchase_price * bundle_qty))
    high = max(low + 100, int(purchase_price * bundle_qty * 6) + 500)
    ans = high
    while low <= high:
        mid = (low + high) // 2
        res = calculate_profit(
            ProfitInput(
                purchase_price=purchase_price,
                sell_price=float(mid),
                channel=channel,
                package_size_tier=package_size_tier,
                bundle_qty=bundle_qty,
                is_promo_day=is_promo_day,
                card_cashback_rate=card_cashback_rate,
            )
        )
        if res.net_margin >= target_net_margin:
            ans = mid
            high = mid - 1
        else:
            low = mid + 1
    return ans


@dataclass
class RoutingDecision:
    track: str
    badge: str
    score: float
    reason: str
    recommended_channel: str
    shopee_plan1: ProfitResult
    myship_711: ProfitResult
    bundle_3x_shopee: Optional[ProfitResult]
    max_buy_price_shopee_20pct: float
    max_buy_price_myship_20pct: float
    flags: list[str] = field(default_factory=list)


# 原價超過進價 3 倍 → 視為灌水原價，不採計「原價折扣」動能
MSRP_SUSPECT_RATIO = 3.0
# 他網公開價比我們的進價還低 3% 以上 → 不該從這裡進貨
CHEAPER_ELSEWHERE_RATIO = 0.97


def classify_opportunity(
    purchase_price: float,
    benchmark_sell_price: float,
    package_size_tier: str = "convenience_store",
    is_first_order: bool = False,
    normal_price: Optional[float] = None,
    median_30d_price: Optional[float] = None,
    sold_ratio: Optional[int] = None,
    monthly_buyers: Optional[int] = None,
    competing_low_price: Optional[float] = None,
    is_promo_day: bool = False,
    competing_low_channel: str = "",
) -> RoutingDecision:
    """雙軌決策＋資料品質守門：灌水原價不計折扣動能、他網更便宜時改判觀察並提示改從他網進貨。"""
    flags: list[str] = []
    msrp_suspect = bool(normal_price and purchase_price > 0 and normal_price > purchase_price * MSRP_SUSPECT_RATIO)
    if msrp_suspect:
        flags.append("MSRP_SUSPECT")

    dec = _classify_opportunity_core(
        purchase_price=purchase_price,
        benchmark_sell_price=benchmark_sell_price,
        package_size_tier=package_size_tier,
        is_first_order=is_first_order,
        normal_price=None if msrp_suspect else normal_price,
        median_30d_price=median_30d_price,
        sold_ratio=sold_ratio,
        monthly_buyers=monthly_buyers,
        competing_low_price=competing_low_price,
        is_promo_day=is_promo_day,
    )

    cheaper = bool(
        competing_low_price
        and competing_low_price > 0
        and competing_low_price < purchase_price * CHEAPER_ELSEWHERE_RATIO
    )
    if cheaper and dec.track != "EXCLUDE_FIRST_ORDER":
        flags.append("CHEAPER_ELSEWHERE")
        ch = (competing_low_channel or "他網").split(" (")[0]
        gap = purchase_price - float(competing_low_price or 0)
        dec = replace(
            dec,
            track="CHEAPER_ELSEWHERE",
            badge="⚪ 他網更便宜（暫不進貨）",
            score=round(min(dec.score, 30.0) * 0.5, 1),
            reason=(
                f"{ch} 公開價 NT${float(competing_low_price or 0):.0f} 比目前進價 NT${purchase_price:.0f} 便宜 NT${gap:.0f}；"
                f"若要分潤請改推 {ch}，若要囤貨請改從 {ch} 進貨後重算。"
            ),
            recommended_channel=f"改推／改從 {ch} 進貨",
        )
    return replace(dec, flags=flags)


def _classify_opportunity_core(
    purchase_price: float,
    benchmark_sell_price: float,
    package_size_tier: str = "convenience_store",
    is_first_order: bool = False,
    normal_price: Optional[float] = None,
    median_30d_price: Optional[float] = None,
    sold_ratio: Optional[int] = None,
    monthly_buyers: Optional[int] = None,
    competing_low_price: Optional[float] = None,
    is_promo_day: bool = False,
) -> RoutingDecision:
    """
    雙軌決策引擎：依據 2026 多通路真實淨利與市場動能，自動分流商品。
    - Track A (實貨套利 / 私域賣貨便套利)
    - Track B (百元耗材 3 件組套利)
    - Track C (零庫存聯盟分潤與短影音導購題材)
    """
    # 保守取 benchmark 與他網公開低價的折衷，避免忽略雙 12 壓價風險
    effective_sell_price = benchmark_sell_price
    if competing_low_price and competing_low_price > 0 and competing_low_price < benchmark_sell_price:
        # 若他網公開價明顯更低，將參考售價往低價靠攏 70% 避免高估
        effective_sell_price = round(
            competing_low_price + (benchmark_sell_price - competing_low_price) * 0.3, 0
        )

    shopee_res = calculate_profit(
        ProfitInput(
            purchase_price=purchase_price,
            sell_price=effective_sell_price,
            channel="shopee_plan1",
            package_size_tier=package_size_tier,
            is_promo_day=is_promo_day,
        )
    )
    myship_res = calculate_profit(
        ProfitInput(
            purchase_price=purchase_price,
            sell_price=effective_sell_price,
            channel="myship_711",
            package_size_tier=package_size_tier,
        )
    )

    bundle_3x: Optional[ProfitResult] = None
    if purchase_price <= 150:
        bundle_sell = round(effective_sell_price * 2.85, 0)  # 3 件組略給 95 折吸引力
        bundle_3x = calculate_profit(
            ProfitInput(
                purchase_price=purchase_price,
                sell_price=bundle_sell,
                channel="shopee_plan1",
                package_size_tier="convenience_store",
                bundle_qty=3,
                is_promo_day=is_promo_day,
            )
        )

    max_buy_shopee = solve_max_purchase_price(
        sell_price=effective_sell_price,
        target_net_margin=0.20,
        channel="shopee_plan1",
        package_size_tier=package_size_tier,
        is_promo_day=is_promo_day,
    )
    max_buy_myship = solve_max_purchase_price(
        sell_price=effective_sell_price,
        target_net_margin=0.20,
        channel="myship_711",
        package_size_tier=package_size_tier,
    )

    # 計算額外折扣與歷史降幅訊號
    wow_discount_rate = 0.0
    if normal_price and normal_price > purchase_price:
        wow_discount_rate = (normal_price - purchase_price) / normal_price

    drop_vs_median = 0.0
    if median_30d_price and median_30d_price > purchase_price:
        drop_vs_median = (median_30d_price - purchase_price) / median_30d_price

    # 動能加權分（0~40 分）
    momentum_score = 0.0
    if monthly_buyers and monthly_buyers >= 300:
        momentum_score += 18.0
    elif monthly_buyers and monthly_buyers >= 100:
        momentum_score += 10.0
    if sold_ratio and sold_ratio >= 70:
        momentum_score += 12.0
    if wow_discount_rate >= 0.15:
        momentum_score += 10.0
    if drop_vs_median >= 0.15:
        momentum_score += 15.0

    # 規則 1：首購限定直接排除實貨套利
    if is_first_order:
        return RoutingDecision(
            track="EXCLUDE_FIRST_ORDER",
            badge="🔴 排除（首購限定）",
            score=round(momentum_score * 0.5, 1),
            reason="此為酷澎首購／WOW 加入禮限定價，不可重複進貨；僅可作為新客分潤文參考。",
            recommended_channel="無（僅限新客分潤）",
            shopee_plan1=shopee_res,
            myship_711=myship_res,
            bundle_3x_shopee=bundle_3x,
            max_buy_price_shopee_20pct=max_buy_shopee,
            max_buy_price_myship_20pct=max_buy_myship,
        )

    # 規則 2：Track A（蝦皮方案一實貨套利）
    if (
        shopee_res.net_margin >= 0.20
        and shopee_res.net_profit >= 60
        and effective_sell_price >= 299
    ):
        score = min(100.0, round(shopee_res.net_margin * 150 + momentum_score, 1))
        return RoutingDecision(
            track="TRACK_A_SHOPEE",
            badge="🟢 Track A：蝦皮實貨套利",
            score=score,
            reason=(
                f"蝦皮方案一預估淨利 NT${shopee_res.net_profit:.0f}（{shopee_res.net_margin*100:.1f}%），"
                f"若轉賣貨便淨利可再提升至 NT${myship_res.net_profit:.0f}（{myship_res.net_margin*100:.1f}%）。"
            ),
            recommended_channel="蝦皮方案一 + 賣貨便雙開",
            shopee_plan1=shopee_res,
            myship_711=myship_res,
            bundle_3x_shopee=bundle_3x,
            max_buy_price_shopee_20pct=max_buy_shopee,
            max_buy_price_myship_20pct=max_buy_myship,
        )

    # 規則 3：Track B（低價耗材 3 件組套利）
    if (
        bundle_3x is not None
        and bundle_3x.net_margin >= 0.22
        and bundle_3x.net_profit >= 55
        and bundle_3x.gross_sell_price >= 249
    ):
        score = min(95.0, round(bundle_3x.net_margin * 130 + momentum_score, 1))
        return RoutingDecision(
            track="TRACK_B_BUNDLE",
            badge="🟡 Track B：3件組套利",
            score=score,
            reason=(
                f"單賣受低客單費率與包材擠壓（單賣蝦皮淨利 NT${shopee_res.net_profit:.0f}），"
                f"改採 3 件組（NT${bundle_3x.gross_sell_price:.0f}）淨利跳升至 "
                f"NT${bundle_3x.net_profit:.0f}（{bundle_3x.net_margin*100:.1f}%）。"
            ),
            recommended_channel="蝦皮方案一(3件組) / 賣貨便團購",
            shopee_plan1=shopee_res,
            myship_711=myship_res,
            bundle_3x_shopee=bundle_3x,
            max_buy_price_shopee_20pct=max_buy_shopee,
            max_buy_price_myship_20pct=max_buy_myship,
        )

    # 規則 4：Track A-Private（蝦皮抽成吃光，但 7-11 賣貨便／LINE 團購有肉）
    if myship_res.net_margin >= 0.22 and myship_res.net_profit >= 60:
        score = min(90.0, round(myship_res.net_margin * 120 + momentum_score, 1))
        return RoutingDecision(
            track="TRACK_A_MYSHIP",
            badge="🟢 Track A：賣貨便／LINE團購套利",
            score=score,
            reason=(
                f"蝦皮 2026 新費率吃掉利潤（僅 {shopee_res.net_margin*100:.1f}%），"
                f"但改走 7-11 賣貨便／LINE 團購預估淨利達 NT${myship_res.net_profit:.0f}"
                f"（{myship_res.net_margin*100:.1f}%）。"
            ),
            recommended_channel="7-11 賣貨便 / LINE 團購",
            shopee_plan1=shopee_res,
            myship_711=myship_res,
            bundle_3x_shopee=bundle_3x,
            max_buy_price_shopee_20pct=max_buy_shopee,
            max_buy_price_myship_20pct=max_buy_myship,
        )

    # 規則 5：Track C（零庫存聯盟分潤與短影音導購）
    if (
        wow_discount_rate >= 0.12
        or drop_vs_median >= 0.12
        or (monthly_buyers is not None and monthly_buyers >= 150)
        or (sold_ratio is not None and sold_ratio >= 70)
    ):
        score = min(90.0, round(40.0 + momentum_score + wow_discount_rate * 80, 1))
        signals = []
        if wow_discount_rate >= 0.12:
            signals.append(f"價差/折扣 {wow_discount_rate*100:.1f}%")
        if drop_vs_median >= 0.12:
            signals.append(f"低於30日中位數 {drop_vs_median*100:.1f}%")
        if monthly_buyers and monthly_buyers >= 150:
            signals.append(f"近月購 {monthly_buyers}+")
        if sold_ratio and sold_ratio >= 70:
            signals.append(f"活動已售 {sold_ratio}%")
        return RoutingDecision(
            track="TRACK_C_AFFILIATE",
            badge="🔵 Track C：零庫存分潤／短影音選題",
            score=score,
            reason=(
                f"實貨轉售淨利偏薄（蝦皮 {shopee_res.net_margin*100:.1f}%），但具備高導購動能"
                f"（{'、'.join(signals)}），建議轉為 Coupang Partners / 蝦皮分潤＋短影音實測！"
            ),
            recommended_channel="酷澎分潤 / 蝦皮分潤 / Threads & Reels",
            shopee_plan1=shopee_res,
            myship_711=myship_res,
            bundle_3x_shopee=bundle_3x,
            max_buy_price_shopee_20pct=max_buy_shopee,
            max_buy_price_myship_20pct=max_buy_myship,
        )

    # 規則 6：持續觀察
    return RoutingDecision(
        track="WATCHLIST",
        badge="⚪ 觀察名單（待降價）",
        score=round(max(0.0, shopee_res.net_margin * 60 + momentum_score * 0.5), 1),
        reason=(
            f"目前進貨價 NT${purchase_price:.0f} 尚未達套利門檻；"
            f"建議設定低價警報：蝦皮可行 ≤ NT${max_buy_shopee:.0f}、賣貨便可行 ≤ NT${max_buy_myship:.0f}。"
        ),
        recommended_channel="等待降價觸發警報",
        shopee_plan1=shopee_res,
        myship_711=myship_res,
        bundle_3x_shopee=bundle_3x,
        max_buy_price_shopee_20pct=max_buy_shopee,
        max_buy_price_myship_20pct=max_buy_myship,
    )
