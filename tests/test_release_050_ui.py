import re
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"


class Release050UITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.html = (WEB / "index.html").read_text(encoding="utf-8")
        cls.javascript = (WEB / "app.js").read_text(encoding="utf-8")
        cls.styles = (WEB / "styles.css").read_text(encoding="utf-8")

    def test_order_entry_starts_without_prefilled_numeric_values(self) -> None:
        for element_id in (
            "manualMargin",
            "manualLeverage",
            "manualLimitPrice",
            "manualStopLoss",
            "manualTakeProfit",
            "spotQty",
            "spotPrice",
        ):
            match = re.search(
                rf"<input\b[^>]*\bid=\"{re.escape(element_id)}\"[^>]*>",
                self.html,
            )
            self.assertIsNotNone(match, element_id)
            self.assertNotRegex(match.group(0), r"\bvalue\s*=", element_id)
        self.assertIn(
            "value === null || value === undefined || String(value).trim() === ''",
            self.javascript,
        )

    def test_manual_ticket_has_requested_controls_and_localization(self) -> None:
        for element_id in (
            "manualLeverageRange",
            "manualSaveLeverageAllButton",
            "manualLiquidationPreview",
            "manualLiquidationWarning",
            "spotAmountModeQuantity",
            "spotAmountModeQuote",
            "topbarEquityWidget",
        ):
            self.assertIn(f'id="{element_id}"', self.html)
        for label in (
            "Доступные торговые пары",
            "Лонг",
            "Шорт",
            "Изолированная",
            "Кросс",
            "Разместить заявку",
            "Закрыть ордер",
            "Отменить заявку",
        ):
            self.assertIn(label, self.html + self.javascript)

    def test_real_coin_assets_are_present_and_well_formed(self) -> None:
        for coin in ("btc", "eth", "sol", "xrp", "ada", "doge", "link", "ltc", "trx"):
            asset = WEB / "assets" / "coins" / f"{coin}.svg"
            self.assertTrue(asset.is_file(), asset)
            self.assertEqual(ET.parse(asset).getroot().tag.rsplit("}", 1)[-1], "svg")
            self.assertIn(f"/assets/coins/{coin}.svg", self.javascript)

    def test_chart_uses_bounded_gaps_and_visible_blue_sar_markers(self) -> None:
        self.assertIn(
            "const candleWidth = Math.max(1, xStep - candleGap);",
            self.javascript,
        )
        self.assertIn("ctx.fillStyle = '#4f8cff';", self.javascript)
        self.assertIn("ctx.arc(xForIndex(index), yForPrice(value), 2.25", self.javascript)
        self.assertNotIn("index % 2", self.javascript)

    def test_ui_calls_profile_summary_and_exact_trade_action_endpoints(self) -> None:
        for fragment in (
            "api('/profile')",
            "api('/account/summary')",
            "/positions/${encodeURIComponent(action.id)}/close",
            "/orders/${encodeURIComponent(action.id)}/cancel",
            "quote_order_qty",
        ):
            self.assertIn(fragment, self.javascript)


if __name__ == "__main__":
    unittest.main()
