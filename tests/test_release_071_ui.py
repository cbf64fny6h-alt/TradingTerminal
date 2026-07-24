import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"


class Release071ChartTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.javascript = (WEB / "app.js").read_text(encoding="utf-8")
        cls.indicator_math = (
            WEB / "indicator_math.js"
        ).read_text(encoding="utf-8")

    def test_chart_scale_includes_every_enabled_indicator(self) -> None:
        for fragment in (
            "visibleIndicatorSeries.push(",
            "if (indicators.has('MA')) visibleIndicatorSeries.push(alignedSeries('ma'))",
            "if (indicators.has('EMA')) visibleIndicatorSeries.push(alignedSeries('ema'))",
            "if (indicators.has('AVL')) visibleIndicatorSeries.push(alignedSeries('avl'))",
            "if (indicators.has('SAR')) visibleIndicatorSeries.push(alignedSeries('sar'))",
            "lows.push(...indicatorValues)",
            "highs.push(...indicatorValues)",
            "canvas.dataset.indicatorValueCount",
        ):
            self.assertIn(fragment, self.javascript)

    def test_axis_labels_adapt_to_multiday_ranges(self) -> None:
        self.assertIn("function chartAxisLabel(", self.javascript)
        self.assertIn("visibleSpan >= 7 * 86_400_000", self.javascript)
        self.assertIn("visibleSpan >= 86_400_000", self.javascript)
        self.assertIn(
            "chartAxisLabel(candle.time, visibleSpan)",
            self.javascript,
        )

    def test_live_updates_cannot_overwrite_newer_stream_candles(self) -> None:
        for fragment in (
            "manualCandleRevision",
            "copyCandleRevision",
            "if (state.manualCandleRevision !== candleRevision) return",
            "if (state.copyCandleRevision !== candleRevision) return",
        ):
            self.assertIn(fragment, self.javascript)

    def test_initial_four_candle_poll_waits_for_full_history(self) -> None:
        ready_guard = self.javascript.index(
            "if (!state.marketSubscriptionsReady) return;"
        )
        initial_history = self.javascript.index(
            "loadManualCandles(),",
            self.javascript.index("async function initialize()"),
        )
        polling_start = self.javascript.index(
            "startPolling();",
            initial_history,
        )
        ready_enable = self.javascript.index(
            "state.marketSubscriptionsReady = true;",
            self.javascript.index("function startPolling()"),
        )
        self.assertLess(ready_guard, initial_history)
        self.assertLess(initial_history, polling_start)
        self.assertLess(ready_enable, polling_start)
        self.assertIn(
            "if (screen !== 'copy') restartMarketSubscription();",
            self.javascript,
        )

    def test_forward_gap_triggers_full_history_backfill(self) -> None:
        for fragment in (
            "function hasForwardCandleGap(",
            "function queueCandleGapBackfill(",
            "chartHistoryCount(request.interval)",
            "queueCandleGapBackfill('manual', request",
            "queueCandleGapBackfill('copy', request",
        ):
            self.assertIn(fragment, self.javascript)

    def test_candles_and_indicator_points_are_strictly_aligned(self) -> None:
        for fragment in (
            "item.high < Math.max(item.open, item.close)",
            "item.low > Math.min(item.open, item.close)",
            "item.volume < 0",
            "byTime.has(time)",
            "candleTimes.some((time) => !byTime.has(time))",
        ):
            self.assertIn(fragment, self.javascript)

    def test_avl_breaks_across_nulls_and_utc_sessions(self) -> None:
        self.assertIn("started = false;", self.javascript)
        self.assertIn(
            "new Date(candles[index].time).toISOString().slice(0, 10)",
            self.javascript,
        )

    def test_sar_reversal_checks_precede_extreme_updates(self) -> None:
        up_reversal = self.indicator_math.index("if (candle.low < candidate)")
        up_extreme = self.indicator_math.index(
            "} else if (candle.high > extreme)"
        )
        down_reversal = self.indicator_math.index(
            "if (candle.high > candidate)"
        )
        down_extreme = self.indicator_math.index(
            "} else if (candle.low < extreme)"
        )
        self.assertLess(up_reversal, up_extreme)
        self.assertLess(down_reversal, down_extreme)


if __name__ == "__main__":
    unittest.main()
