import copy
import json
import os
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from trading_app.models import OrderStatus, Side, Signal
from trading_app.paper import PaperBroker, PaperBrokerError
from trading_app.paper_store import AtomicJSONPaperStore, PaperStoreError


START = datetime(2026, 7, 19, 12, 0, tzinfo=UTC)


class _ControllableStore:
    def __init__(self) -> None:
        self.payload = None
        self.fail_writes = False

    def load(self):
        return copy.deepcopy(self.payload)

    def save(self, payload) -> None:
        if self.fail_writes:
            raise OSError("simulated disk failure")
        self.payload = copy.deepcopy(dict(payload))


def signal(source_id: str, *, pair: str = "BTCUSDT") -> Signal:
    return Signal(
        pair=pair,
        side=Side.LONG,
        entry=Decimal("100"),
        tp=Decimal("110"),
        sl=Decimal("90"),
        valid_from=START,
        close_at=START + timedelta(hours=1),
        source_id=source_id,
    )


class PaperCommissionTests(unittest.TestCase):
    def test_zero_move_round_trip_debits_both_commissions_immediately(self) -> None:
        broker = PaperBroker(initial_balance="10000")

        broker.submit_manual_futures_order(
            "BTCUSDT",
            Side.LONG,
            "market",
            margin_usdt="100",
            leverage=1,
            mark_price="100",
            at=START,
        )
        opened = broker.snapshot()
        self.assertEqual(opened.balance, Decimal("9999.9500"))
        self.assertEqual(opened.equity, Decimal("9999.9500"))
        self.assertEqual(opened.realized_pnl, Decimal("-0.0500"))
        self.assertEqual(opened.fees_paid, Decimal("0.0500"))

        position = opened.positions[0]
        closed = broker.close_position(
            position.id,
            price="100",
            at=START + timedelta(seconds=1),
        )
        final = broker.snapshot()
        self.assertEqual(closed.realized_pnl, Decimal("-0.1000"))
        self.assertEqual(final.realized_pnl, Decimal("-0.1000"))
        self.assertEqual(final.fees_paid, Decimal("0.1000"))
        self.assertEqual(final.balance, Decimal("9999.9000"))
        self.assertEqual(final.equity, Decimal("9999.9000"))

    def test_manual_orders_can_share_pair_but_signal_dedupe_remains(self) -> None:
        broker = PaperBroker(fee_bps="0")
        for side in (Side.LONG, Side.SHORT):
            broker.submit_manual_futures_order(
                "BTCUSDT",
                side,
                "market",
                margin_usdt="10",
                leverage=2,
                mark_price="100",
                at=START,
            )

        state = broker.snapshot()
        self.assertEqual(len(state.positions), 2)
        self.assertEqual(len({item.id for item in state.positions}), 2)
        with self.assertRaisesRegex(PaperBrokerError, "несколько позиций"):
            broker.close_position("BTCUSDT", price="100", at=START)

        first_signal = broker.submit_signal(
            signal("signal-1"), quantity="1", at=START
        )
        with self.assertRaisesRegex(PaperBrokerError, "active order"):
            broker.submit_signal(signal("signal-2"), quantity="1", at=START)
        broker.cancel_order(first_signal.id, at=START + timedelta(seconds=1))
        with self.assertRaisesRegex(PaperBrokerError, "already been submitted"):
            broker.submit_signal(signal("signal-1"), quantity="1", at=START)


class PaperPersistenceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.path = Path(self.temporary.name) / "paper-state.json"
        self.store = AtomicJSONPaperStore(self.path)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def test_store_atomic_round_trip_and_private_permissions(self) -> None:
        payload = {"schema": "test", "nested": {"value": "данные"}}
        self.store.save(payload)

        self.assertEqual(self.store.load(), payload)
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)
        self.assertEqual(
            list(self.path.parent.glob(f".{self.path.name}.*.tmp")), []
        )

    def test_restart_restores_orders_positions_plans_events_and_sequence(
        self,
    ) -> None:
        first = PaperBroker(
            initial_balance="2500",
            fee_bps="7",
            state_store=self.store,
        )
        pending = first.submit_manual_futures_order(
            "BTCUSDT",
            Side.LONG,
            "limit",
            margin_usdt="50",
            leverage=5,
            mark_price="100",
            limit_price="95",
            take_profit="110",
            stop_loss="90",
            at=START,
        )
        first.submit_manual_futures_order(
            "ETHUSDT",
            Side.SHORT,
            "market",
            margin_usdt="25",
            leverage=3,
            mark_price="50",
            at=START,
        )
        first.update_price(
            "ETHUSDT", "49", at=START + timedelta(seconds=1)
        )
        before = first.export_state()

        restored = PaperBroker(
            initial_balance="1",
            fee_bps="0",
            state_store=self.store,
        )
        self.assertEqual(restored.export_state(), before)
        restored_state = restored.snapshot()
        self.assertEqual(restored_state.initial_balance, Decimal("2500"))
        self.assertEqual(restored.fee_bps, Decimal("7"))
        self.assertEqual(restored_state.prices["ETHUSDT"], Decimal("49"))

        events = restored.update_price(
            "BTCUSDT", "95", at=START + timedelta(seconds=2)
        )
        self.assertEqual([event.kind for event in events], ["order_filled"])
        filled = next(
            order for order in restored.snapshot().orders if order.id == pending.id
        )
        self.assertEqual(filled.status, OrderStatus.FILLED)
        btc_position = next(
            position
            for position in restored.snapshot().positions
            if position.pair == "BTCUSDT"
        )
        self.assertEqual(btc_position.tp, Decimal("110"))
        self.assertEqual(btc_position.sl, Decimal("90"))

        later = restored.submit_manual_futures_order(
            "SOLUSDT",
            Side.LONG,
            "market",
            margin_usdt="10",
            leverage=1,
            mark_price="20",
            at=START + timedelta(seconds=3),
        )
        existing_ids = {
            item["id"] for item in before["orders"]
        } | {item["id"] for item in before["positions"]}
        self.assertNotIn(later.id, existing_ids)

    def test_signal_metadata_and_seen_ids_survive_restart(self) -> None:
        first = PaperBroker(state_store=self.store)
        order = first.submit_signal(
            signal("persistent-signal"), quantity="1", at=START
        )
        first.cancel_order(order.id, at=START + timedelta(seconds=1))

        restored = PaperBroker(state_store=self.store)
        with self.assertRaisesRegex(PaperBrokerError, "already been submitted"):
            restored.submit_signal(
                signal("persistent-signal"), quantity="1", at=START
            )

    def test_failed_commit_rolls_memory_back_to_last_durable_state(
        self,
    ) -> None:
        store = _ControllableStore()
        broker = PaperBroker(state_store=store)
        broker.submit_manual_futures_order(
            "BTCUSDT",
            Side.LONG,
            "market",
            margin_usdt="100",
            leverage=1,
            mark_price="100",
            at=START,
        )
        committed = broker.export_state()
        committed_disk = copy.deepcopy(store.payload)

        store.fail_writes = True
        with self.assertRaisesRegex(
            PaperBrokerError, "Не удалось сохранить"
        ):
            broker.submit_manual_futures_order(
                "ETHUSDT",
                Side.SHORT,
                "market",
                margin_usdt="50",
                leverage=2,
                mark_price="50",
                at=START + timedelta(seconds=1),
            )

        self.assertEqual(broker.export_state(), committed)
        self.assertEqual(store.payload, committed_disk)
        self.assertEqual(
            {item.pair for item in broker.snapshot().positions},
            {"BTCUSDT"},
        )

        store.fail_writes = False
        restarted = PaperBroker(state_store=store)
        self.assertEqual(restarted.export_state(), committed)

    def test_malformed_json_is_reported_without_factory_reset(self) -> None:
        self.path.write_text("{broken", encoding="utf-8")

        with self.assertRaises(PaperStoreError):
            self.store.load()
        with self.assertRaisesRegex(PaperBrokerError, "не были сброшены"):
            PaperBroker(state_store=self.store)
        self.assertEqual(self.path.read_text(encoding="utf-8"), "{broken")

    def test_structurally_corrupt_checkpoint_is_rejected(self) -> None:
        self.path.write_text(
            json.dumps(
                {
                    "schema": "cryptet-paper-state",
                    "version": 1,
                    "initial_balance": "10000",
                    "fee_bps": "5",
                    "realized_pnl": "0",
                    "sequence": 0,
                    "orders": "not-a-list",
                }
            ),
            encoding="utf-8",
        )

        with self.assertRaisesRegex(PaperBrokerError, "orders must be a list"):
            PaperBroker(state_store=self.store)


if __name__ == "__main__":
    unittest.main()
