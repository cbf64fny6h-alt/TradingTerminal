import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"


def input_tag(html: str, element_id: str) -> str:
    match = re.search(
        rf"<input\b[^>]*\bid=[\"']{re.escape(element_id)}[\"'][^>]*>",
        html,
    )
    if match is None:
        raise AssertionError(f"input #{element_id} is missing")
    return match.group(0)


class Release060UITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.html = (WEB / "index.html").read_text(encoding="utf-8")
        cls.javascript = (WEB / "app.js").read_text(encoding="utf-8")
        cls.styles = (WEB / "styles.css").read_text(encoding="utf-8")

    def test_pair_picker_is_a_collapsible_dropdown_in_the_chart_header(self) -> None:
        button = re.search(
            r"<button\b[^>]*\bid=\"pairSelectorButton\"[^>]*>",
            self.html,
        )
        self.assertIsNotNone(button)
        self.assertIn('aria-haspopup="listbox"', button.group(0))
        self.assertIn('aria-controls="pairSelectorDropdown"', button.group(0))
        self.assertIn('aria-expanded="false"', button.group(0))

        dropdown = re.search(
            r"<div\b[^>]*\bid=\"pairSelectorDropdown\"[^>]*>",
            self.html,
        )
        self.assertIsNotNone(dropdown)
        self.assertRegex(dropdown.group(0), r"\bhidden\b")
        self.assertIn('id="manualPairList"', self.html)
        self.assertIn("togglePairSelector", self.javascript)
        self.assertIn("setPairSelectorOpen", self.javascript)

        manual_layout = re.search(
            r'<div\b[^>]*\bclass="manual-layout"[^>]*>'
            r'(?P<body>.*?)</div>\s*</section>',
            self.html,
            re.DOTALL,
        )
        self.assertIsNotNone(manual_layout)
        self.assertNotIn("watchlist-panel", manual_layout.group("body"))

    def test_manual_workspace_has_the_four_requested_blocks(self) -> None:
        for marker in (
            'class="chart-panel terminal-panel"',
            'class="order-ticket terminal-panel"',
            'id="manualOrderBook"',
            'id="manualTradingDataPanel"',
        ):
            self.assertIn(marker, self.html)

        self.assertRegex(
            self.styles,
            r"#manualScreen\s+\.manual-layout\s*\{[^}]*grid-template-areas:\s*"
            r"[\s\S]*?\"chart ticket\"\s*[\s\S]*?\"book positions\"",
        )
        for selector, area in (
            (r"#manualScreen\s+\.chart-panel", "chart"),
            (r"#manualScreen\s+\.order-ticket", "ticket"),
            (r"#manualScreen\s+\.orderbook-panel", "book"),
            (r"#manualScreen\s+\.positions-panel", "positions"),
        ):
            self.assertRegex(
                self.styles,
                rf"{selector}\s*\{{[^}}]*grid-area:\s*{area}\s*;",
            )

    def test_market_context_and_cost_elements_are_wired(self) -> None:
        for element_id in (
            "manualOrderBook",
            "manualOrderBookStatus",
            "manualOrderBookSymbol",
            "manualOrderBookAsks",
            "manualOrderBookBids",
            "manualOrderBookMid",
            "manualOrderBookSpread",
            "manualOrderBookDepth",
            "manualOrderBookUpdated",
            "manualFundingRate",
            "manualFundingTime",
            "manualCommissionPreview",
        ):
            self.assertIn(f'id="{element_id}"', self.html, element_id)

        for endpoint in (
            "/market/depth",
            "/market/funding",
            "/trading/costs",
        ):
            self.assertIn(endpoint, self.javascript)

    def test_initial_futures_order_does_not_require_stop_loss_or_take_profit(
        self,
    ) -> None:
        for element_id in ("manualStopLoss", "manualTakeProfit"):
            tag = input_tag(self.html, element_id)
            self.assertNotRegex(tag, r"\brequired\b", element_id)
            self.assertRegex(tag, r'placeholder="Можно позже"', element_id)

        self.assertIn(
            "...(stopLoss !== null ? { stop_loss: stopLoss } : {})",
            self.javascript,
        )
        self.assertIn(
            "...(takeProfit !== null ? { take_profit: takeProfit } : {})",
            self.javascript,
        )

    def test_open_position_protection_dialog_and_handlers_are_present(self) -> None:
        for element_id in (
            "protectionDialog",
            "protectionForm",
            "protectionPositionId",
            "protectionSymbol",
            "protectionStopLoss",
            "protectionTakeProfit",
            "protectionLiveConfirmation",
            "saveProtectionButton",
        ):
            self.assertIn(f'id="{element_id}"', self.html, element_id)

        for handler in (
            "function openProtectionDialog(",
            "async function submitProtection(",
            "function syncProtectionSummary(",
            "function stepProtectionInput(",
            "addEventListener('submit', submitProtection)",
            'data-trade-action="manage-protection"',
            "/positions/${encodeURIComponent(pending.id)}/protection",
        ):
            self.assertIn(handler, self.javascript)

    def test_cross_pair_position_math_never_uses_the_selected_chart_price(
        self,
    ) -> None:
        self.assertIn("function positionReferencePrice(", self.javascript)
        self.assertIn(
            "normalized === state.manualSymbol",
            self.javascript,
        )
        for unsafe in (
            ")) ?? currentMarketPrice();",
            "])) ?? currentMarketPrice();",
        ):
            self.assertNotIn(unsafe, self.javascript)
        self.assertIn("<th>Прогноз PnL</th>", self.html)
        self.assertIn("След. funding ≈", self.javascript)

    def test_leverage_limit_comes_from_the_selected_contract(self) -> None:
        leverage_function = re.search(
            r"function manualLeverageMaximum\b[^{]*\{(?P<body>.*?)"
            r"\n\s*\}\n\n\s*function\b",
            self.javascript,
            re.DOTALL,
        )
        self.assertIsNotNone(leverage_function)
        body = leverage_function.group("body")
        self.assertIn("max_long_leverage", body)
        self.assertIn("max_short_leverage", body)
        self.assertRegex(body, r"(?:currentInstrumentSpec|instrumentSpecFor)\(")

        self.assertIn("maximum: manualLeverageMaximum()", self.javascript)
        self.assertNotRegex(self.javascript, r"maximum\s*:\s*30\b")
        self.assertNotRegex(
            self.javascript,
            r"manualLeverage(?:Range)?'\)\.max\s*=\s*['\"]30['\"]",
        )


if __name__ == "__main__":
    unittest.main()
