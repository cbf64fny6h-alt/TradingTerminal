import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"


class Release070UITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.html = (WEB / "index.html").read_text(encoding="utf-8")
        cls.javascript = (WEB / "app.js").read_text(encoding="utf-8")
        cls.styles = (WEB / "styles.css").read_text(encoding="utf-8")

    def test_orderbook_exposes_visible_bid_ask_pressure_and_units(self) -> None:
        for element_id in (
            "manualOrderBookPressure",
            "manualOrderBookSellerPercent",
            "manualOrderBookBuyerPercent",
            "manualOrderBookSellerBar",
            "manualOrderBookBuyerBar",
            "manualOrderBookQuantityLabel",
            "manualOrderBookTotalLabel",
        ):
            self.assertIn(f'id="{element_id}"', self.html)
        for fragment in (
            "function renderOrderBookPressure(",
            "const bidQuote =",
            "const askQuote =",
            "buyerPercent",
            "`Объём (${baseUnit})`",
            "'Накопл. (USDT)'",
        ):
            self.assertIn(fragment, self.javascript)
        self.assertIn(".orderbook-pressure-meter", self.styles)

    def test_ticket_and_protection_dialog_show_hypothetical_net_pnl(self) -> None:
        for element_id in (
            "manualStopLossPnl",
            "manualTakeProfitPnl",
            "protectionStopLossPnl",
            "protectionTakeProfitPnl",
        ):
            self.assertIn(f'id="{element_id}"', self.html)
        for fragment in (
            "function estimatedPnlAtPrice(",
            "function setRiskPnlPreview(",
            "commission = (entry * qty * entryRate) + (exit * qty * rates.taker)",
            "Funding не включён",
        ):
            self.assertIn(fragment, self.javascript)

    def test_position_sl_tp_hover_contains_hypothetical_pnl(self) -> None:
        self.assertIn("function positionProtectionLevelMarkup(", self.javascript)
        self.assertIn('data-tooltip="${escapeHtml(explanation)}"', self.javascript)
        self.assertIn("прогноз PnL", self.javascript)
        self.assertRegex(
            self.styles,
            r"\.position-protection-level\[data-tooltip\]:hover::after",
        )

    def test_chart_uses_factual_fills_for_bs_and_open_protection_lines(self) -> None:
        for fragment in (
            "/trades/history?symbol=${encodeURIComponent(symbol)}&limit=500",
            "function manualTradeMarkers(",
            "state.manualTradeHistory.map(",
            "marker.label === 'B'",
            "function manualProtectionLevels(",
            "levels: manualProtectionLevels()",
            "markers: manualTradeMarkers(windowed)",
        ):
            self.assertIn(fragment, self.javascript)
        self.assertIn("Only factual exchange/Paper fills", self.javascript)
        self.assertNotIn("submitted limit orders become B/S", self.javascript)

    def test_ui_preferences_and_truthful_paper_basis_persist(self) -> None:
        for fragment in (
            "await loadDurableUiPreferences()",
            "state.uiPreferencesLoaded = true",
            "if (!state.uiPreferencesLoaded)",
            "api('/ui/preferences')",
            "api('/ui/preferences', { method: 'PUT', body: payload })",
            "manual_symbol: state.manualSymbol",
            "manual_market: state.manualMarket",
            "manual_timeframe: state.manualTimeframe",
            "active_indicators: [...state.activeIndicators]",
            "sidebar_collapsed: state.sidebarCollapsed",
            "chart_refresh_ms: state.chartRefreshMs",
            "saved_manual_leverage: state.savedManualLeverage",
            "persistManualUiPreferences()",
            "paper_account_start",
            "С начала Paper-счёта",
            "change.toFixed(changeDigits)",
            "первоначального баланса сохранённого Paper-счёта",
            "fees_paid",
        ):
            self.assertIn(fragment, self.javascript)
        self.assertNotIn("paper_session_start", self.javascript)
        self.assertNotIn("localStorage", self.javascript)
        self.assertLess(
            self.javascript.index("await loadDurableUiPreferences()"),
            self.javascript.index("setupTerminal();"),
        )

    def test_chart_level_labels_reset_canvas_alignment(self) -> None:
        level_block = re.search(
            r"levels\.forEach\(\(level\) => \{(?P<body>.*?)"
            r"\n\s*\}\);\n\n\s*markers\.forEach",
            self.javascript,
            re.DOTALL,
        )
        self.assertIsNotNone(level_block)
        self.assertIn("ctx.textAlign = 'left';", level_block.group("body"))
        self.assertIn("ctx.textBaseline = 'middle';", level_block.group("body"))

    def test_separate_is_an_explicit_third_margin_mode(self) -> None:
        select = re.search(
            r'<select\b[^>]*id="manualMarginMode"[^>]*>(?P<body>.*?)</select>',
            self.html,
            re.DOTALL,
        )
        self.assertIsNotNone(select)
        for value in ("Isolated", "Cross", "Separate"):
            self.assertIn(f'value="{value}"', select.group("body"))
        self.assertIn("Раздельная изолированная", self.html + self.javascript)


if __name__ == "__main__":
    unittest.main()
