import os
import shutil
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"


class Release090UITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.html = (WEB / "index.html").read_text(encoding="utf-8")
        cls.javascript = (WEB / "app.js").read_text(encoding="utf-8")
        cls.styles = (WEB / "styles.css").read_text(encoding="utf-8")

    def test_frontend_modules_load_before_the_application(self) -> None:
        expected_scripts = (
            "/indicator_math.js?v=0.9.0-build16",
            "/workspace_layout.js?v=0.9.0-build16",
            "/candle_inspector.js?v=0.9.0-build16",
            "/candlestick_patterns.js?v=0.9.0-build16",
            "/signal_cards.js?v=0.9.0-build16",
            "/app.js?v=0.9.0-build16",
        )
        offsets = []
        for source in expected_scripts:
            path = WEB / source.split("?", 1)[0].lstrip("/")
            self.assertTrue(path.is_file(), path)
            marker = f'src="{source}"'
            self.assertIn(marker, self.html)
            offsets.append(self.html.index(marker))
        self.assertEqual(offsets, sorted(offsets))

    def test_workspace_has_accessible_column_row_and_center_handles(self) -> None:
        for element_id in (
            "manualLayout",
            "manualChartPanel",
            "manualOrderTicket",
            "manualOrderBook",
            "manualTradingDataPanel",
            "manualColumnResizeHandle",
            "manualRowResizeHandle",
            "manualCenterResizeHandle",
        ):
            self.assertIn(f'id="{element_id}"', self.html)
        self.assertIn('aria-orientation="vertical"', self.html)
        self.assertIn('aria-orientation="horizontal"', self.html)
        self.assertGreaterEqual(self.html.count('role="separator"'), 2)
        self.assertGreaterEqual(
            self.html.count("Двойной щелчок — сброс."),
            3,
        )
        for fragment in (
            "touch-action: none;",
            ".manual-layout.is-stacked .workspace-resize-handle",
            "body.is-resizing-column",
            "body.is-resizing-row",
            "body.is-resizing-both",
        ):
            self.assertIn(fragment, self.styles)

    def test_workspace_resizing_is_clamped_persistent_and_keyboard_ready(
        self,
    ) -> None:
        for fragment in (
            "function setupResizableManualWorkspace()",
            "setPointerCapture",
            "lostpointercapture",
            "ratiosFromPointer(",
            "effectiveManualLayout(",
            "layoutLimits(",
            "window.requestAnimationFrame(applyPendingPointer)",
            "persistManualUiPreferences()",
            "event.shiftKey ? 5 : 1",
            "event.key === 'Home'",
            "event.key === 'End'",
            "event.key === 'Enter'",
            "handle.addEventListener('dblclick'",
            "handle.addEventListener('keyup'",
            "window.addEventListener('pagehide'",
            "manual_layout: persistedManualLayout(state.manualLayout)",
            "setupResizableManualWorkspace();",
        ):
            self.assertIn(fragment, self.javascript)
        self.assertNotIn("localStorage", self.javascript)

    def test_candle_inspector_exposes_ohlc_change_and_pattern_help(self) -> None:
        for element_id in (
            "manualCandleInspector",
            "manualCandleTime",
            "manualCandleChange",
            "manualCandleOpen",
            "manualCandleHigh",
            "manualCandleLow",
            "manualCandleClose",
            "manualCandlePattern",
            "manualCandlePatternInfo",
            "manualCandlePatternHelp",
        ):
            self.assertIn(f'id="{element_id}"', self.html)
        self.assertIn('role="tooltip"', self.html)
        self.assertIn(
            'aria-describedby="manualCandlePatternHelp"',
            self.html,
        )
        for fragment in (
            'grid-template-areas:',
            '"open high"',
            '"close low"',
            ".candle-ohlc .is-open { grid-area: open; }",
            ".candle-ohlc .is-close { grid-area: close; }",
            ".candle-ohlc .is-high { grid-area: high; }",
            ".candle-ohlc .is-low { grid-area: low; }",
            ".candle-pattern-block:has(.candle-pattern-info:hover) .candle-pattern-help",
            ".candle-pattern-block:has(.candle-pattern-info:focus-visible) .candle-pattern-help",
            ".candle-inspector-heading span.is-positive",
            ".candle-inspector-heading span.is-negative",
        ):
            self.assertIn(fragment, self.styles)

    def test_hover_uses_plot_bounds_and_only_classifies_closed_candles(
        self,
    ) -> None:
        for fragment in (
            "function renderManualCandleInspector(",
            "function positionManualCandleInspector(",
            "function scheduleManualCandleInspectorSelection(",
            "function scheduleManualCandleInspectorClose(",
            "function clearManualCandleInspector(",
            "const hasFollowingCandle =",
            "const awaitingFinalUpdate =",
            "const forming = closeTime > Date.now() || awaitingFinalUpdate;",
            "Свеча формируется",
            "Ожидается финализация",
            "Нет выраженной модели",
            "detectCandlestickPattern(",
            "tickSize: activePriceStep()",
            "candleAnchorFromChart({",
            "computeInspectorPlacement({",
            "is-measuring-collapsed",
            "manualCandleInspectorPointerInside",
            "inspector?.addEventListener('pointerenter'",
            "inspector?.addEventListener('focusin'",
            "canvas.dataset.plotTop",
            "canvas.dataset.plotBottom",
            "x < left || x > right || y < top || y > bottom",
            "viewportNode.addEventListener('pointerleave'",
            "if (screen !== 'manual') clearManualCandleInspector();",
            "event.key.toLowerCase() === 'i'",
            "event.shiftKey",
            "$('manualCandlePatternInfo')?.focus()",
            "viewportNode.addEventListener('keydown'",
            "canvas.focus({ preventScroll: true });",
            "closeTime:",
            "['close_time', 'closeTime', 'close_at', 'closeAt']",
            "change.toFixed(changeDigits)",
            "Описание формы цены, не самостоятельный торговый сигнал.",
        ):
            self.assertIn(fragment, self.javascript)
        self.assertIn(".textContent =", self.javascript)

    def test_pure_frontend_regression_vectors(self) -> None:
        node = os.environ.get("NODE_BINARY") or shutil.which("node")
        if not node:
            self.skipTest("Node.js is unavailable")
        for script, success_marker in (
            ("test_workspace_layout.js", "workspace layout vectors: OK"),
            (
                "test_workspace_interactions.js",
                "workspace interaction vectors: OK",
            ),
            (
                "test_candle_inspector.js",
                "candle inspector vectors: OK",
            ),
            (
                "test_candlestick_patterns.js",
                "candlestick pattern vectors: OK",
            ),
        ):
            completed = subprocess.run(
                [node, str(ROOT / "tests" / script)],
                cwd=ROOT,
                capture_output=True,
                check=False,
                text=True,
                timeout=15,
            )
            self.assertEqual(
                completed.returncode,
                0,
                completed.stdout + completed.stderr,
            )
            self.assertIn(success_marker, completed.stdout)


if __name__ == "__main__":
    unittest.main()
