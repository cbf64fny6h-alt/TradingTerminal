import unittest
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from trading_app.models import OrderStatus, PositionStatus, Side, Signal
from trading_app.paper import PaperBroker, PaperBrokerError


START = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


def _signal(
    *,
    source_id: str = "signal-long-1",
    pair: str = "BTCUSDT",
    side: Side = Side.LONG,
) -> Signal:
    if side is Side.LONG:
        entry, tp, sl = "100", "110", "90"
    else:
        entry, tp, sl = "100", "90", "110"
    return Signal(
        pair=pair,
        side=side,
        entry=Decimal(entry),
        tp=Decimal(tp),
        sl=Decimal(sl),
        valid_from=START,
        close_at=START + timedelta(hours=1),
        source_id=source_id,
    )


class PaperBrokerTests(unittest.TestCase):
    def test_manual_order_supports_contract_leverage_without_initial_protection(
        self,
    ) -> None:
        broker = PaperBroker(initial_balance="10000")

        order = broker.submit_manual_futures_order(
            "BTCUSDT",
            Side.LONG,
            "market",
            margin_usdt="50",
            leverage=125,
            mark_price="100",
            at=START,
        )

        self.assertEqual(order.leverage, 125)
        position = broker.snapshot().positions[0]
        self.assertIsNone(position.sl)
        self.assertIsNone(position.tp)

    def test_manual_order_cannot_exceed_available_paper_margin(self) -> None:
        broker = PaperBroker(initial_balance="100")

        with self.assertRaisesRegex(PaperBrokerError, "Недостаточно доступной маржи"):
            broker.submit_manual_futures_order(
                "BTCUSDT",
                Side.LONG,
                "market",
                margin_usdt="101",
                leverage=1,
                mark_price="100",
                at=START,
            )

    def test_long_limit_fill_then_take_profit_is_deterministic(self) -> None:
        broker = PaperBroker(initial_balance="10000", fee_bps="0")
        order = broker.submit_signal(
            _signal(), notional="100", leverage=3, at=START
        )

        self.assertEqual(order.quantity, Decimal("1"))
        self.assertEqual(broker.update_price("BTC-USDT", "105", at=START), ())
        fill_events = broker.update_price(
            "BTCUSDT", "100", at=START + timedelta(minutes=1)
        )
        self.assertEqual([event.kind for event in fill_events], ["order_filled"])
        close_events = broker.update_price(
            "BTCUSDT", "110", at=START + timedelta(minutes=2)
        )
        self.assertEqual([event.reason for event in close_events], ["take_profit"])

        state = broker.snapshot()
        self.assertEqual(state.orders[0].status, OrderStatus.FILLED)
        self.assertEqual(state.positions[0].status, PositionStatus.CLOSED)
        self.assertEqual(state.positions[0].realized_pnl, Decimal("10"))
        self.assertEqual(state.realized_pnl, Decimal("10"))
        self.assertEqual(state.balance, Decimal("10010"))
        self.assertEqual(state.equity, Decimal("10010"))

    def test_short_stop_loss_records_negative_pnl(self) -> None:
        broker = PaperBroker(fee_bps="0")
        broker.submit_signal(
            _signal(source_id="short-1", side=Side.SHORT),
            quantity="2",
            at=START,
        )
        broker.update_price("BTCUSDT", "100", at=START + timedelta(seconds=1))
        events = broker.update_price(
            "BTCUSDT", "110", at=START + timedelta(seconds=2)
        )

        self.assertEqual(events[0].reason, "stop_loss")
        self.assertEqual(events[0].pnl, Decimal("-20"))
        self.assertEqual(broker.snapshot().realized_pnl, Decimal("-20"))

    def test_unfilled_order_expires_at_provider_deadline(self) -> None:
        broker = PaperBroker()
        order = broker.submit_signal(_signal(), quantity="1", at=START)

        events = broker.update_price(
            "BTCUSDT", "101", at=START + timedelta(hours=1)
        )

        self.assertEqual([event.kind for event in events], ["order_expired"])
        self.assertEqual(events[0].reason, "signal_deadline")
        current = next(item for item in broker.snapshot().orders if item.id == order.id)
        self.assertEqual(current.status, OrderStatus.EXPIRED)

    def test_open_position_closes_at_provider_deadline(self) -> None:
        broker = PaperBroker(fee_bps="0")
        broker.submit_signal(_signal(), quantity="1", at=START)
        broker.update_price("BTCUSDT", "100", at=START + timedelta(seconds=1))

        events = broker.update_price(
            "BTCUSDT", "102", at=START + timedelta(hours=1)
        )

        self.assertEqual([event.kind for event in events], ["position_closed"])
        self.assertEqual(events[0].reason, "signal_deadline")
        self.assertEqual(events[0].pnl, Decimal("2"))

    def test_duplicate_signal_and_second_active_pair_are_rejected(self) -> None:
        broker = PaperBroker()
        first = broker.submit_signal(_signal(), quantity="1", at=START)

        with self.assertRaisesRegex(PaperBrokerError, "active order"):
            broker.submit_signal(
                _signal(source_id="different-source"), quantity="1", at=START
            )

        broker.cancel_order(first.id, at=START + timedelta(seconds=1))
        with self.assertRaisesRegex(PaperBrokerError, "already been submitted"):
            broker.submit_signal(_signal(), quantity="1", at=START)

    def test_submit_requires_exactly_one_sizing_method(self) -> None:
        broker = PaperBroker()
        with self.assertRaisesRegex(PaperBrokerError, "exactly one"):
            broker.submit_signal(_signal(), at=START)
        with self.assertRaisesRegex(PaperBrokerError, "exactly one"):
            broker.submit_signal(
                _signal(), quantity="1", notional="100", at=START
            )

    def test_snapshot_is_detached_from_broker_state(self) -> None:
        broker = PaperBroker()
        broker.submit_signal(_signal(), quantity="1", at=START)
        detached = broker.snapshot()
        detached.orders[0].status = OrderStatus.CANCELED

        self.assertEqual(broker.snapshot().orders[0].status, OrderStatus.NEW)


if __name__ == "__main__":
    unittest.main()
