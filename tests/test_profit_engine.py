from __future__ import annotations

import unittest

from tw_deal_radar.profit_engine import (
    ProfitInput,
    calculate_profit,
    classify_opportunity,
    compare_channels,
    solve_max_purchase_price,
    solve_min_sell_price,
)


class TestProfitEngine2026(unittest.TestCase):
    def test_shopee_plan2_trap_on_low_price_item(self) -> None:
        # 2026/12/11 新制：賣 $129 濾水網若套用系統預設方案二（固定 $65），淨利必定為負！
        res_p1 = calculate_profit(
            ProfitInput(purchase_price=60, sell_price=129, channel="shopee_plan1")
        )
        res_p2 = calculate_profit(
            ProfitInput(purchase_price=60, sell_price=129, channel="shopee_plan2")
        )
        self.assertGreater(res_p1.net_profit, 0)
        self.assertLess(res_p2.net_profit, 0)
        self.assertEqual(res_p2.shipping_program_fee, 65.0)
        self.assertTrue(any("方案二固定 $65" in w for w in res_p2.warnings))

    def test_promo_day_adds_4_percent_unless_long_term_coins(self) -> None:
        normal = calculate_profit(
            ProfitInput(purchase_price=699, sell_price=1199, channel="shopee_plan1", is_promo_day=False)
        )
        promo = calculate_profit(
            ProfitInput(
                purchase_price=699,
                sell_price=1199,
                channel="shopee_plan1",
                is_promo_day=True,
                has_long_term_coins=False,
            )
        )
        promo_with_coins = calculate_profit(
            ProfitInput(
                purchase_price=699,
                sell_price=1199,
                channel="shopee_plan1",
                is_promo_day=True,
                has_long_term_coins=True,
            )
        )
        self.assertAlmostEqual(promo.promo_surcharge_fee, round(1199 * 0.04, 2), places=2)
        self.assertAlmostEqual(normal.net_profit - promo.net_profit, round(1199 * 0.04, 2), places=1)
        self.assertEqual(promo_with_coins.promo_surcharge_fee, 0.0)

    def test_myship_711_beats_shopee_plan1(self) -> None:
        comp = compare_channels(purchase_price=699, sell_price=999, package_size_tier="home_delivery")
        self.assertGreater(comp["myship_711"].net_profit, comp["shopee_plan1"].net_profit)
        self.assertGreater(comp["line_group"].net_profit, comp["myship_711"].net_profit)

    def test_solve_min_sell_and_max_buy(self) -> None:
        min_sell = solve_min_sell_price(
            purchase_price=48,
            target_net_margin=0.25,
            channel="shopee_plan1",
            package_size_tier="convenience_store",
        )
        check = calculate_profit(
            ProfitInput(
                purchase_price=48,
                sell_price=float(min_sell),
                channel="shopee_plan1",
                package_size_tier="convenience_store",
            )
        )
        self.assertGreaterEqual(check.net_margin, 0.25)

        max_buy = solve_max_purchase_price(
            sell_price=999,
            target_net_margin=0.20,
            channel="shopee_plan1",
            package_size_tier="home_delivery",
        )
        check_buy = calculate_profit(
            ProfitInput(
                purchase_price=max_buy,
                sell_price=999,
                channel="shopee_plan1",
                package_size_tier="home_delivery",
            )
        )
        self.assertGreaterEqual(check_buy.net_margin, 0.20)

    def test_routing_first_order_excluded(self) -> None:
        dec = classify_opportunity(
            purchase_price=299,
            benchmark_sell_price=899,
            is_first_order=True,
        )
        self.assertEqual(dec.track, "EXCLUDE_FIRST_ORDER")

    def test_routing_bundle_3x_for_low_price_consumable(self) -> None:
        dec = classify_opportunity(
            purchase_price=49,
            benchmark_sell_price=119,
            package_size_tier="convenience_store",
            is_first_order=False,
        )
        self.assertEqual(dec.track, "TRACK_B_BUNDLE")
        self.assertIsNotNone(dec.bundle_3x_shopee)
        assert dec.bundle_3x_shopee is not None
        self.assertGreaterEqual(dec.bundle_3x_shopee.net_margin, 0.22)

    def test_routing_track_c_affiliate_for_b266s393_at_699(self) -> None:
        # B266S393 進 $699，momo/Yahoo 壓在 $880~$999，實貨淨利不足但熱度極高 -> Track C
        dec = classify_opportunity(
            purchase_price=699,
            benchmark_sell_price=999,
            competing_low_price=880,
            package_size_tier="home_delivery",
            normal_price=799,
            sold_ratio=70,
            monthly_buyers=600,
        )
        self.assertEqual(dec.track, "TRACK_C_AFFILIATE")


if __name__ == "__main__":
    unittest.main()
