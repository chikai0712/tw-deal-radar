from __future__ import annotations

import unittest

from tw_deal_radar.coupang_parser import parse_coupang_html


class TestCoupangParser(unittest.TestCase):
    def test_parse_b266s393_dual_price_public_page(self) -> None:
        sample_html = """
        <html>
          <head>
            <title>Tefal 法國特福 極巧系列鈦合金強化不沾鍋具三件組 B266S393</title>
            <script type="application/ld+json">
              {
                "@type": "Product",
                "name": "Tefal 特福極巧系列不沾鍋具三件組 B266S393",
                "gtin13": "03168430311039",
                "offers": {"@type": "Offer", "price": "799"},
                "aggregateRating": {"@type": "AggregateRating", "reviewCount": "1,317"}
              }
            </script>
          </head>
          <body>
            <div>參考價 NT$799</div>
            <div>WOW 會員限時優惠價 NT$699</div>
            <div>70% 已售出</div>
            <div>近一個月內有 600+ 人購買</div>
            <div>1,317 則商品評價</div>
          </body>
        </html>
        """
        snap = parse_coupang_html(
            sample_html,
            url="https://www.tw.coupang.com/products/164221396434950",
        )
        self.assertEqual(snap.product_id, "164221396434950")
        self.assertEqual(snap.gtin, "03168430311039")
        self.assertEqual(snap.normal_price, 799.0)
        self.assertEqual(snap.wow_price, 699.0)
        self.assertEqual(snap.wow_discount_amount, 100.0)
        self.assertAlmostEqual(snap.wow_discount_rate or 0.0, 0.1252, places=3)
        self.assertEqual(snap.sold_ratio, 70)
        self.assertEqual(snap.monthly_buyers, 600)
        self.assertEqual(snap.review_count, 1317)
        self.assertFalse(snap.is_first_order)
        self.assertTrue(snap.in_stock)

    def test_detect_first_order_and_out_of_stock(self) -> None:
        sample_html = """
        <html>
          <head><title>Tefal 極致黑艷 28cm</title></head>
          <body>
            <div>一般售價 $579</div>
            <div>首購限定價 $299</div>
            <div>暫時缺貨</div>
          </body>
        </html>
        """
        snap = parse_coupang_html(sample_html, url="https://www.tw.coupang.com/products/99999999")
        self.assertTrue(snap.is_first_order)
        self.assertFalse(snap.in_stock)


if __name__ == "__main__":
    unittest.main()
