from __future__ import annotations

import tempfile
import threading
import unittest
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from trading_app.config import ConfigStore
from trading_app.cryptet import SignalLifecycle, SignalReference
from trading_app.credentials import MemoryCredentialStore
from trading_app.models import PositionStatus, Side, Signal
from trading_app.paper import PaperBroker
from trading_app.paper_store import AtomicJSONPaperStore
from trading_app.service import TerminalService
from trading_app.storage import AuditStore, SIGNAL_LIFETIME


SOURCE_ID = (
    "https://cryptet.com/ru/signals/one/btc_usdt/2026/07/25/1200"
)


def _payload(**overrides) -> dict:
    payload = {
        "source_id": SOURCE_ID,
        "source_url": SOURCE_ID,
        "pair": "BTCUSDT",
        "side": "long",
        "entry": "100",
        "tp": "110",
        "sl": "90",
        "valid_from": "2026-07-25T11:59:55+00:00",
        # Provider "Till" remains audit evidence but is not the terminal clock.
        "close_at": "2026-07-25T12:30:00+00:00",
    }
    payload.update(overrides)
    return payload


def _parsed(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


class _Market:
    def __init__(self, price: str = "100") -> None:
        self.price = Decimal(price)

    def futures_mark_price(self, _symbol: str) -> Decimal:
        return self.price

    def spot_price(self, _symbol: str) -> Decimal:
        return self.price


class _RepeatedSignalSource:
    def __init__(self, signal: Signal) -> None:
        self.signal = signal
        self.reference = SignalReference(
            url=str(signal.source_url),
            source_id=signal.source_id,
            published_at=signal.valid_from,
        )
        self.fetch_signal_calls = 0
        self.lifecycle_calls = 0

    def discover_references(self, *, limit: int = 50):
        return [self.reference][:limit]

    def fetch_signal(self, url: str) -> Signal:
        if url != self.reference.url:
            raise AssertionError(f"unexpected signal URL: {url}")
        self.fetch_signal_calls += 1
        return self.signal

    def fetch_signal_lifecycle(self, url: str) -> SignalLifecycle:
        if url != self.reference.url:
            raise AssertionError(f"unexpected lifecycle URL: {url}")
        self.lifecycle_calls += 1
        return SignalLifecycle(
            source_id=self.signal.source_id,
            source_url=self.signal.source_url,
            state="active",
            pair=self.signal.pair,
        )


class SignalCardPersistenceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.path = Path(self.temporary.name) / "audit.sqlite3"
        self.store = AuditStore(self.path)

    def tearDown(self) -> None:
        self.store.close()
        self.temporary.cleanup()

    def _service(
        self,
        *,
        paper_broker: PaperBroker | None = None,
        market: _Market | None = None,
    ) -> TerminalService:
        return TerminalService(
            config_store=ConfigStore(
                Path(self.temporary.name) / "config.json"
            ),
            audit_store=self.store,
            cryptet_credentials=MemoryCredentialStore(),
            bingx_store_factory=lambda _mode: MemoryCredentialStore(),
            public_market=market or _Market(),
            paper_broker=paper_broker or PaperBroker(),
        )

    def _record_open_signal(
        self,
        *,
        source_id: str = SOURCE_ID,
        paper: PaperBroker | None = None,
    ) -> tuple[TerminalService, Signal, str, str]:
        broker = paper or PaperBroker(fee_bps="0")
        service = self._service(paper_broker=broker)
        now = datetime.now(UTC)
        provider_signal = Signal(
            pair="BTCUSDT",
            side=Side.LONG,
            entry=Decimal("100"),
            tp=Decimal("110"),
            sl=Decimal("90"),
            valid_from=now - timedelta(seconds=5),
            close_at=now + timedelta(minutes=30),
            source_id=source_id,
            source_url=source_id,
        )
        self.store.add_signal(
            source_id,
            provider_signal.pair,
            provider_signal.to_dict(),
            status="submitted",
        )
        stored = self.store.get_signal(source_id)
        assert stored is not None
        execution_signal = Signal(
            pair=provider_signal.pair,
            side=provider_signal.side,
            entry=provider_signal.entry,
            tp=provider_signal.tp,
            sl=provider_signal.sl,
            valid_from=provider_signal.valid_from,
            close_at=_parsed(stored["terminal_expires_at"]),
            source_id=provider_signal.source_id,
            source_url=provider_signal.source_url,
        )
        order = broker.submit_signal(
            execution_signal,
            notional="25",
            leverage=3,
            at=now,
        )
        broker.update_price("BTCUSDT", "100", at=now)
        position = next(
            item
            for item in broker.snapshot().positions
            if item.source_id == source_id
        )
        self.store.update_signal_execution(
            source_id,
            reserved_notional="25",
            execution_mode="paper",
            client_order_id=order.id,
            exchange_order_id=order.id,
            position_id=position.id,
            leverage=3,
            margin_mode="isolated",
            quantity=str(position.quantity),
            entry_fill_price=str(position.entry_price),
        )
        return service, execution_signal, order.id, position.id

    def test_trusted_deadline_is_exactly_four_hours_from_received_at(
        self,
    ) -> None:
        malicious_client_deadline = "2099-01-01T00:00:00+00:00"
        inserted = self.store.add_signal(
            SOURCE_ID,
            "BTCUSDT",
            _payload(terminal_expires_at=malicious_client_deadline),
            status="received",
        )

        self.assertTrue(inserted)
        item = self.store.get_signal(SOURCE_ID)
        self.assertIsNotNone(item)
        assert item is not None
        received = _parsed(item["received_at"])
        expires = _parsed(item["terminal_expires_at"])
        self.assertEqual(SIGNAL_LIFETIME, timedelta(hours=4))
        self.assertEqual(expires - received, timedelta(hours=4))
        self.assertNotEqual(item["terminal_expires_at"], malicious_client_deadline)
        self.assertEqual(
            item["close_at"],
            "2026-07-25T12:30:00+00:00",
            "CryptET Till should remain available only as provider evidence",
        )

    def test_duplicate_insert_never_resets_the_original_countdown(self) -> None:
        self.assertTrue(
            self.store.add_signal(
                SOURCE_ID, "BTCUSDT", _payload(), status="received"
            )
        )
        original = self.store.get_signal(SOURCE_ID)

        self.assertFalse(
            self.store.add_signal(
                SOURCE_ID,
                "BTCUSDT",
                _payload(entry="999", close_at="2099-01-01T00:00:00+00:00"),
                status="received",
            )
        )
        duplicate = self.store.get_signal(SOURCE_ID)

        self.assertEqual(duplicate["received_at"], original["received_at"])
        self.assertEqual(
            duplicate["terminal_expires_at"],
            original["terminal_expires_at"],
        )
        self.assertEqual(duplicate["entry"], "100")
        self.assertEqual(len(self.store.list_signals()), 1)

    def test_restart_retains_copy_arm_signal_and_original_deadline(self) -> None:
        self.store.add_signal(
            SOURCE_ID, "BTCUSDT", _payload(), status="submitted"
        )
        self.store.set_copy_arm(
            "BTCUSDT",
            enabled=True,
            armed_after="2026-07-25T11:59:00+00:00",
            baseline_source_id="previous-btc-signal",
        )
        before = self.store.get_signal(SOURCE_ID)
        self.store.close()

        self.store = AuditStore(self.path)
        after = self.store.get_signal(SOURCE_ID)
        arm = self.store.get_copy_arm("BTCUSDT")

        self.assertEqual(after, before)
        self.assertTrue(arm["enabled"])
        self.assertEqual(arm["baseline_source_id"], "previous-btc-signal")
        self.assertTrue(arm["skip_current"])

    def test_restart_keeps_arm_but_resets_master_and_next_signal_semantics(
        self,
    ) -> None:
        armed_after = datetime(2026, 7, 25, 12, 0, tzinfo=UTC)
        current_localized = (
            "https://cryptet.com/ru/signals/one/"
            "btc_usdt/2026/07/25/1200"
        )
        current_canonical = (
            "https://cryptet.com/signals/one/"
            "btc_usdt/2026/07/25/1200"
        )
        next_source = (
            "https://cryptet.com/ru/signals/one/"
            "btc_usdt/2026/07/25/1201"
        )
        self.store.set_copy_arm(
            "BTCUSDT",
            enabled=True,
            armed_after=armed_after.isoformat(),
            baseline_source_id=current_localized,
        )
        service = self._service()
        service.start_automation()
        self.assertTrue(service.status()["automation"]["enabled"])

        restarted = self._service()
        self.assertFalse(restarted.status()["automation"]["enabled"])
        arm = next(
            item
            for item in restarted.copy_arms()
            if item["symbol"] == "BTCUSDT"
        )
        self.assertTrue(arm["enabled"])
        self.assertEqual(arm["baseline_source_id"], current_localized)

        def candidate(source_id: str) -> Signal:
            return Signal(
                pair="BTCUSDT",
                side=Side.LONG,
                entry=Decimal("100"),
                tp=Decimal("110"),
                sl=Decimal("90"),
                valid_from=armed_after + timedelta(seconds=1),
                close_at=armed_after + timedelta(hours=1),
                source_id=source_id,
                source_url=source_id,
            )

        self.assertFalse(
            restarted._copy_signal_eligible(candidate(current_canonical)),
            "the card visible when arming must never be copied",
        )
        self.assertTrue(
            restarted._copy_signal_eligible(candidate(next_source)),
            "only a different signal after armed_after is eligible",
        )

    def test_first_terminal_reason_wins_and_survives_restart(self) -> None:
        self.store.add_signal(
            SOURCE_ID, "BTCUSDT", _payload(), status="submitted"
        )

        first = self.store.transition_signal_terminal(
            SOURCE_ID,
            status="closed",
            closure_reason="take_profit",
            closed_at="2026-07-25T13:00:00+00:00",
            close_price="110",
            realized_pnl="2.45",
        )
        later = self.store.transition_signal_terminal(
            SOURCE_ID,
            status="expired",
            closure_reason="signal_timeout",
            closed_at="2026-07-25T16:00:00+00:00",
            close_price="105",
            realized_pnl="1.20",
        )

        self.assertTrue(first)
        self.assertFalse(later)
        before = self.store.get_signal(SOURCE_ID)
        self.assertEqual(before["status"], "closed")
        self.assertEqual(before["closure_reason"], "take_profit")
        self.assertEqual(before["closed_at"], "2026-07-25T13:00:00+00:00")
        self.assertEqual(before["close_price"], "110")
        self.assertEqual(before["realized_pnl"], "2.45")

        self.store.close()
        self.store = AuditStore(self.path)
        self.assertEqual(self.store.get_signal(SOURCE_ID), before)

    def test_racing_terminal_factors_commit_exactly_one_reason(self) -> None:
        self.store.add_signal(
            SOURCE_ID, "BTCUSDT", _payload(), status="submitted"
        )
        barrier = threading.Barrier(3)
        results: list[tuple[str, bool]] = []
        result_lock = threading.Lock()

        def transition(reason: str, price: str) -> None:
            barrier.wait(timeout=2)
            won = self.store.transition_signal_terminal(
                SOURCE_ID,
                status="closed",
                closure_reason=reason,
                closed_at="2026-07-25T13:00:00+00:00",
                close_price=price,
            )
            with result_lock:
                results.append((reason, won))

        workers = [
            threading.Thread(
                target=transition, args=("take_profit", "110")
            ),
            threading.Thread(
                target=transition, args=("stop_loss", "90")
            ),
        ]
        for worker in workers:
            worker.start()
        barrier.wait(timeout=2)
        for worker in workers:
            worker.join(timeout=3)

        self.assertTrue(all(not worker.is_alive() for worker in workers))
        self.assertEqual(sum(int(won) for _, won in results), 1)
        winner = next(reason for reason, won in results if won)
        item = self.store.get_signal(SOURCE_ID)
        self.assertEqual(item["closure_reason"], winner)
        self.assertEqual(item["status"], "closed")

    def test_repeated_poll_creates_one_signal_order_position_and_event(
        self,
    ) -> None:
        service = self._service()
        now = datetime.now(UTC)
        signal = Signal(
            pair="BTCUSDT",
            side=Side.LONG,
            entry=Decimal("100"),
            tp=Decimal("110"),
            sl=Decimal("90"),
            valid_from=now - timedelta(seconds=5),
            close_at=now + timedelta(minutes=20),
            source_id=SOURCE_ID,
            source_url=SOURCE_ID,
        )
        source = _RepeatedSignalSource(signal)
        self.store.set_copy_arm(
            "BTCUSDT",
            enabled=True,
            armed_after=(signal.valid_from - timedelta(seconds=1)).isoformat(),
            baseline_source_id="previous-btc-signal",
        )
        service.start_automation()

        with patch("trading_app.service.CryptETClient", return_value=source):
            service.poll_once()
            service.poll_once()

        snapshot = service.paper.snapshot()
        self.assertEqual(source.fetch_signal_calls, 1)
        self.assertGreaterEqual(source.lifecycle_calls, 1)
        self.assertEqual(len(self.store.list_signals()), 1)
        self.assertEqual(len(snapshot.orders), 1)
        self.assertEqual(len(snapshot.positions), 1)
        signal_events = [
            event
            for event in self.store.list_events()
            if event["kind"] == "signal"
            and event["details"].get("source_id") == SOURCE_ID
        ]
        self.assertEqual(len(signal_events), 1)

    def test_card_maps_only_the_position_with_the_exact_source_id(self) -> None:
        service, _, _, copied_position_id = self._record_open_signal()
        service.paper.submit_manual_futures_order(
            "BTCUSDT",
            Side.SHORT,
            "market",
            margin_usdt="10",
            leverage=2,
            mark_price="100",
            at=datetime.now(UTC),
        )
        unrelated_position = next(
            position
            for position in service.paper.snapshot().positions
            if position.id != copied_position_id
        )

        card = service.copy_signal_cards()[0]

        self.assertEqual(card["source_id"], SOURCE_ID)
        self.assertEqual(card["position"]["id"], copied_position_id)
        self.assertNotEqual(card["position"]["id"], unrelated_position.id)
        self.assertEqual(card["execution"]["position_id"], copied_position_id)
        self.assertEqual(card["execution"]["leverage"], 3)
        self.assertEqual(card["execution"]["notional_usdt"], "25")
        self.assertEqual(card["execution"]["margin_usdt"], str(Decimal("25") / 3))
        self.assertTrue(card["can_force_close"])

    def test_submitted_status_without_exact_resource_cannot_force_close(
        self,
    ) -> None:
        self.store.add_signal(
            SOURCE_ID, "BTCUSDT", _payload(), status="submitted"
        )
        self.store.update_signal_execution(
            SOURCE_ID,
            reserved_notional="25",
            execution_mode="paper",
            leverage=3,
            margin_mode="isolated",
        )
        service = self._service()

        card = service.copy_signal_cards()[0]

        self.assertEqual(card["status"], "submitted")
        self.assertIsNone(card["order"])
        self.assertIsNone(card["position"])
        self.assertIsNone(card["execution"]["client_order_id"])
        self.assertIsNone(card["execution"]["position_id"])
        self.assertFalse(card["can_force_close"])

    def test_take_profit_is_projected_to_the_signal_once(self) -> None:
        service, _, _, position_id = self._record_open_signal()

        service.paper.update_price(
            "BTCUSDT", "110", at=datetime.now(UTC) + timedelta(seconds=1)
        )
        first = service.copy_signal_cards()[0]
        event_count = len(
            [
                item
                for item in self.store.list_events()
                if item["kind"] == "signal_closed"
            ]
        )
        second = service.copy_signal_cards()[0]

        self.assertEqual(first["status"], "closed")
        self.assertEqual(first["closure_reason"], "take_profit")
        self.assertEqual(first["close_price"], "110")
        self.assertEqual(first["position"]["id"], position_id)
        self.assertEqual(first["position"]["status"], "closed")
        self.assertFalse(first["can_force_close"])
        self.assertEqual(second["closure_reason"], "take_profit")
        self.assertEqual(
            len(
                [
                    item
                    for item in self.store.list_events()
                    if item["kind"] == "signal_closed"
                ]
            ),
            event_count,
        )

    def test_stop_loss_is_projected_to_the_signal(self) -> None:
        service, _, _, _ = self._record_open_signal()

        service.paper.update_price(
            "BTCUSDT", "90", at=datetime.now(UTC) + timedelta(seconds=1)
        )
        card = service.copy_signal_cards()[0]

        self.assertEqual(card["status"], "closed")
        self.assertEqual(card["closure_reason"], "stop_loss")
        self.assertEqual(card["close_price"], "90")
        self.assertFalse(card["can_force_close"])

    def test_provider_executed_closes_exact_resources_and_wins_later_races(
        self,
    ) -> None:
        service, _, _, position_id = self._record_open_signal()
        stored = self.store.get_signal(SOURCE_ID)
        assert stored is not None

        self.assertTrue(
            service._settle_copied_signal(
                stored, service.get_config(), "executed"
            )
        )
        after_first = service.copy_signal_cards()[0]
        close_events = [
            event
            for event in service.paper.snapshot().events
            if event.kind == "position_closed"
            and event.position_id == position_id
        ]
        self.assertTrue(
            service._settle_copied_signal(
                stored, service.get_config(), "signal_timeout"
            )
        )
        after_second = service.copy_signal_cards()[0]

        self.assertEqual(after_first["status"], "provider_executed")
        self.assertEqual(
            after_first["closure_reason"], "provider_executed"
        )
        self.assertEqual(after_second["closure_reason"], "provider_executed")
        self.assertEqual(len(close_events), 1)

    def test_four_hour_timeout_closes_the_exact_open_position(self) -> None:
        service, _, _, position_id = self._record_open_signal()
        item = self.store.get_signal(SOURCE_ID)
        assert item is not None
        expires_at = _parsed(item["terminal_expires_at"])

        with patch("trading_app.service.utc_now", return_value=expires_at):
            service._enforce_deadlines(service.get_config())
        card = service.copy_signal_cards()[0]
        position = next(
            item
            for item in service.paper.snapshot().positions
            if item.id == position_id
        )

        self.assertEqual(card["status"], "expired")
        self.assertEqual(card["closure_reason"], "signal_timeout")
        self.assertEqual(position.status, PositionStatus.CLOSED)
        self.assertFalse(card["can_force_close"])

    def test_operator_force_close_is_exact_and_idempotent(self) -> None:
        service, _, _, copied_position_id = self._record_open_signal()
        service.paper.submit_manual_futures_order(
            "BTCUSDT",
            Side.SHORT,
            "market",
            margin_usdt="10",
            leverage=2,
            mark_price="100",
            at=datetime.now(UTC),
        )
        manual_position = next(
            position
            for position in service.paper.snapshot().positions
            if position.id != copied_position_id
        )

        first = service.force_close_signal(SOURCE_ID)
        second = service.force_close_signal(SOURCE_ID)
        positions = {
            position.id: position
            for position in service.paper.snapshot().positions
        }

        self.assertEqual(first["closure_reason"], "operator")
        self.assertEqual(second["closure_reason"], "operator")
        self.assertEqual(
            positions[copied_position_id].status, PositionStatus.CLOSED
        )
        self.assertEqual(
            positions[manual_position.id].status, PositionStatus.OPEN
        )
        close_events = [
            event
            for event in service.paper.snapshot().events
            if event.kind == "position_closed"
            and event.position_id == copied_position_id
        ]
        self.assertEqual(len(close_events), 1)

    def test_full_card_and_deadline_survive_paper_restart(self) -> None:
        paper_store = AtomicJSONPaperStore(
            Path(self.temporary.name) / "paper-state.json"
        )
        first_broker = PaperBroker(fee_bps="0", state_store=paper_store)
        first, _, _, position_id = self._record_open_signal(
            paper=first_broker
        )
        self.store.set_copy_arm(
            "BTCUSDT",
            enabled=True,
            armed_after="2026-07-25T11:59:00+00:00",
            baseline_source_id="previous-btc-signal",
        )
        first.start_automation()
        before = first.copy_signal_cards()[0]
        self.store.close()

        self.store = AuditStore(self.path)
        second = self._service(
            paper_broker=PaperBroker(fee_bps="99", state_store=paper_store)
        )
        after = second.copy_signal_cards()[0]

        self.assertFalse(second.status()["automation"]["enabled"])
        self.assertEqual(after["expires_at"], before["expires_at"])
        self.assertEqual(after["position"]["id"], position_id)
        self.assertEqual(after["position"]["status"], "open")
        self.assertTrue(after["copy_arm"]["enabled"])


if __name__ == "__main__":
    unittest.main()
