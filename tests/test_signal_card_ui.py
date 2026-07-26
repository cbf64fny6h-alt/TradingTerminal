import os
import shutil
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"


class SignalCardUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.html = (WEB / "index.html").read_text(encoding="utf-8")
        cls.javascript = (WEB / "app.js").read_text(encoding="utf-8")
        cls.styles = (WEB / "styles.css").read_text(encoding="utf-8")

    def test_signal_card_module_loads_before_the_application(self) -> None:
        module_marker = 'src="/signal_cards.js?v=0.9.0-build16"'
        application_marker = 'src="/app.js?v=0.9.0-build16"'

        self.assertIn(module_marker, self.html)
        self.assertIn(application_marker, self.html)
        self.assertLess(
            self.html.index(module_marker),
            self.html.index(application_marker),
        )
        self.assertTrue((WEB / "signal_cards.js").is_file())

    def test_signal_board_and_cards_expose_the_required_controls(self) -> None:
        self.assertIn(
            'id="copySignalGrid" role="list"',
            self.html,
        )
        for fragment in (
            'role="listitem"',
            'role="switch"',
            'aria-checked="${enabled}"',
            'aria-expanded="${flipped}"',
            'data-copy-card-flip=',
            'data-copy-switch=',
            'data-copy-force-close=',
            "Цена входа",
            "Stop Loss",
            "Take Profit",
            "CryptET",
            "Терминал",
            "Маржа",
            "Номинал",
            "Плечо",
            "Количество",
            "Mark / gross PnL*",
        ):
            self.assertIn(fragment, self.javascript)

    def test_card_timer_uses_the_persisted_signal_deadline(self) -> None:
        for fragment in (
            "signalCardMath.expiresAt(signal)",
            "signalCardMath.remainingMs(signal)",
            "signalCardMath.SIGNAL_LIFETIME_MS",
            'data-copy-countdown="${expiresAt === null ? \'\' : expiresAt}"',
            "window.setInterval(updateCopyCountdowns, 1_000)",
            "4 часа<br>с момента получения",
        ):
            self.assertIn(fragment, self.javascript)

    def test_force_close_is_exact_and_separate_from_copy_switching(self) -> None:
        for fragment in (
            "event.stopPropagation();",
            "openCopyForceClose(forceClose);",
            "source_id: pending.source_id",
            "api('/copy/signals/force-close', { method: 'POST', body })",
            "loadCopySignalCards(), loadCopyActivity(), loadSignals(), loadPositions(), "
            "loadOrders(), loadBalances(), loadAccountSummary()",
            "Отключение монеты остановит только будущие входы",
        ):
            self.assertIn(fragment, self.javascript)

    def test_card_selection_opens_market_data_while_copying_is_off(self) -> None:
        select_start = self.javascript.index(
            "async function selectCopyTab(symbol, sourceId = undefined)"
        )
        select_end = self.javascript.index(
            "\n  function renderCopyWorkspace()",
            select_start,
        )
        select_source = self.javascript[select_start:select_end]

        self.assertIn(
            "const normalized = normalizeSymbol(symbol);",
            select_source,
        )
        self.assertIn("if (!normalized) return;", select_source)
        self.assertNotIn("isCopyEnabled", select_source)
        self.assertNotIn("setCopyCoin", select_source)
        self.assertNotIn("toggleCopyCoin", select_source)
        for fragment in (
            "state.activeCopySymbol = normalized;",
            "await loadCopyCandles();",
            "loadCopyHistory(normalized)",
            "CryptET · просмотр сигнала · копирование выключено",
        ):
            self.assertIn(fragment, select_source)

        self.assertIn(
            'aria-label="Показать график ${escapeHtml(meta.coin)}" '
            'data-copy-card-select="${escapeHtml(meta.symbol)}"',
            self.javascript,
        )
        self.assertIn(
            "Включите переключатель, чтобы поставить следующий сигнал "
            "на контроль.",
            self.javascript,
        )
        self.assertIn(
            "selectCopyTab(symbol).catch(() => {});",
            self.javascript,
        )

    def test_card_rendering_resists_stale_snapshots_and_duplicate_switches(
        self,
    ) -> None:
        for fragment in (
            "signalCardMath.newestSignal(recordSignal, fallback)",
            "const exactRecord = recordSourceId && recordSourceId === sourceId",
            "const arm = copyArm(meta.symbol) || firstDefined(record",
            "pendingCopyArmSymbols: new Set()",
            "if (state.pendingCopyArmSymbols.has(symbol)) return;",
            "remaining_seconds: _remainingSeconds",
            "remainingSeconds: _remainingSecondsCamel",
            "symbolReplacement",
            "formatOptionalNumber(fillPrice)",
            "formatOptionalNumber(markPrice)",
        ):
            self.assertIn(fragment, self.javascript)

    def test_all_terminal_reasons_are_explained_on_the_card(self) -> None:
        for reason in (
            "take_profit",
            "stop_loss",
            "provider_executed",
            "signal_timeout",
            "operator",
        ):
            self.assertIn(f"{reason}:", self.javascript)
        self.assertIn("*gross без комиссий и funding", self.javascript)

    def test_cards_are_rounded_flippable_and_motion_safe(self) -> None:
        for fragment in (
            ".copy-signal-card {",
            "perspective: 1100px;",
            ".copy-signal-card-face {",
            "border-radius: 17px;",
            "backface-visibility: hidden;",
            ".copy-signal-card.is-flipped .copy-signal-card-inner "
            "{",
            "transition: visibility 0s linear .23s;",
            ".copy-signal-card.is-flipped .copy-signal-card-front",
            ".copy-signal-card:not(.is-flipped) .copy-signal-card-back",
            "visibility: hidden;",
            ".copy-signal-switch {",
            "top: 13px;",
            "right: 13px;",
            ".copy-signal-force-close {",
            "margin-top: auto;",
            "grid-template-columns: repeat(3, minmax(270px, 1fr));",
            "grid-auto-rows: 344px;",
            "height: 344px;",
            ".copy-trading-layout {",
            ".copy-activity-panel {",
            "@media (max-width: 1360px)",
            "@container copy-signal-screen (max-width: 1215px)",
            "@media (prefers-reduced-motion: reduce)",
        ):
            self.assertIn(fragment, self.styles)

    def test_signal_cards_are_paged_in_nine_card_grids(self) -> None:
        for fragment in (
            'id="copySignalPager"',
            'id="copySignalPagePrevious"',
            'id="copySignalPageNext"',
        ):
            self.assertIn(fragment, self.html)
        for fragment in (
            "const COPY_SIGNAL_PAGE_SIZE = 9;",
            "Math.ceil(allSymbols.length / COPY_SIGNAL_PAGE_SIZE)",
            "allSymbols.slice(pageStart, pageStart + COPY_SIGNAL_PAGE_SIZE)",
            "page: state.copySignalPage",
        ):
            self.assertIn(fragment, self.javascript)
        self.assertIn("min-height: 1078px;", self.styles)
        self.assertIn("align-content: start;", self.styles)

    def test_copy_screen_has_one_overview_and_risk_controls_live_in_settings(
        self,
    ) -> None:
        copy_screen = self.html[
            self.html.index('id="copyScreen"'):
            self.html.index('id="settingsScreen"')
        ]
        settings_screen = self.html[
            self.html.index('id="settingsScreen"'):
            self.html.index('id="journalScreen"')
        ]
        for fragment in (
            'id="copyOverviewPanel"',
            'id="globalLeverage"',
            'id="globalOrderUsdt"',
            'id="copyMasterButton"',
            'id="copyStopButton"',
            "Начать копирование",
            "Закончить копирование",
        ):
            self.assertIn(fragment, copy_screen)
        self.assertNotIn('id="riskMaxPosition"', copy_screen)
        self.assertNotIn("Риск-менеджмент", copy_screen)
        for fragment in (
            'class="card settings-card risk-card settings-risk-card"',
            'id="riskMaxPosition"',
            'id="saveRiskButton"',
        ):
            self.assertIn(fragment, settings_screen)

    def test_activity_panel_has_three_accessible_tabs_and_exact_history_details(
        self,
    ) -> None:
        for fragment in (
            'id="copyActivityTabs" role="tablist"',
            'role="tab" aria-selected="true" '
            'aria-controls="copyActivityPositionsPanel"',
            'aria-controls="copyActivityOrdersPanel"',
            'aria-controls="copyActivityHistoryPanel"',
            'role="tabpanel" aria-labelledby="copyActivityPositionsTab"',
            'role="tabpanel" aria-labelledby="copyActivityOrdersTab"',
            'role="tabpanel" aria-labelledby="copyActivityHistoryTab"',
            'id="copyActivityPositionsCount"',
            'id="copyActivityOrdersCount"',
            'id="copyActivityHistoryCount"',
        ):
            self.assertIn(fragment, self.html)
        for fragment in (
            "api('/copy/activity?limit=500'",
            "activeCopySourceId: null",
            "data-copy-activity-source-id",
            "data-copy-history-toggle",
            "copyActivityModeMarkup(item)",
            "execution_mode",
            "Точка входа",
            "Точка выхода",
            "Продолжительность",
            "duration_seconds",
            "expandedCopyHistorySignals",
            "selectCopySignal(sourceId, symbol)",
        ):
            self.assertIn(fragment, self.javascript)

    def test_activity_history_is_not_deduplicated_by_symbol_or_guessed_from_signal_time(
        self,
    ) -> None:
        activity_start = self.javascript.index(
            "function fallbackCopyActivityFromCards()"
        )
        activity_end = self.javascript.index(
            "\n  function copyActivityForceButton",
            activity_start,
        )
        activity_source = self.javascript[activity_start:activity_end]
        self.assertIn("for (const record of state.copySignalCards)", activity_source)
        self.assertIn("source_id: sourceId", activity_source)
        self.assertIn("positionId && openedAt && closedAt", activity_source)
        self.assertNotIn("received_at", activity_source)
        self.assertNotIn("valid_from", activity_source)
        self.assertNotIn("position_linked_at", activity_source)

    def test_activity_duration_is_never_guessed_from_observation_timestamps(
        self,
    ) -> None:
        duration_start = self.javascript.index(
            "function formatCopyDuration(value)"
        )
        duration_end = self.javascript.index(
            "\n  function copyClosureLabel",
            duration_start,
        )
        duration_source = self.javascript[duration_start:duration_end]
        self.assertIn("nullableNumber(value)", duration_source)
        self.assertNotIn("parseDate", duration_source)
        self.assertNotIn("openedAt", duration_source)
        self.assertNotIn("closedAt", duration_source)
        self.assertIn(
            "Точное время входа или выхода не подтверждено биржей",
            self.javascript,
        )

    def test_activity_disclosure_reuses_same_symbol_stream_and_restores_focus(
        self,
    ) -> None:
        selector_start = self.javascript.index(
            "async function selectCopySignal(sourceId, symbol)"
        )
        selector_end = self.javascript.index(
            "\n  function copySignalCardMarkup",
            selector_start,
        )
        selector_source = self.javascript[selector_start:selector_end]
        self.assertIn(
            "const sameSymbol = state.activeCopySymbol === normalized;",
            selector_source,
        )
        self.assertIn("if (sameSymbol)", selector_source)
        self.assertIn("redrawCopyChart();", selector_source)
        self.assertIn(
            'data-copy-activity-focus="force:${escapeHtml(sourceId)}"',
            self.javascript,
        )
        self.assertIn(
            "node.dataset.copyActivityFocus === focusedIdentity",
            self.javascript,
        )

    def test_pure_signal_card_regression_vectors(self) -> None:
        node = os.environ.get("NODE_BINARY") or shutil.which("node")
        if not node:
            self.skipTest("Node.js is unavailable")

        completed = subprocess.run(
            [node, str(ROOT / "tests" / "test_signal_cards.js")],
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
        self.assertIn("signal card vectors: OK", completed.stdout)


if __name__ == "__main__":
    unittest.main()
