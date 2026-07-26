from __future__ import annotations

import asyncio
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from trading_app.api import create_app
from trading_app.config import ConfigStore
from trading_app.credentials import MemoryCredentialStore
from trading_app.models import AppConfig, Side, Signal, TradingMode
from trading_app.paper import PaperBroker
from trading_app.service import TerminalService
from trading_app.storage import AuditStore


class _Market:
    def futures_mark_price(self, _symbol: str) -> Decimal:
        return Decimal("100")

    def spot_price(self, _symbol: str) -> Decimal:
        return Decimal("100")


class _ExactOrderClient:
    def __init__(self, order: dict, fills: list[dict] | None = None) -> None:
        self.order = dict(order)
        self.fills = list(fills or [])

    def query_futures_order(
        self, _symbol: str, *, order_id=None, client_order_id=None
    ) -> dict:
        return dict(self.order)

    def list_futures_fills(self, _symbol: str, **kwargs) -> list[dict]:
        order_id = str(kwargs.get("order_id") or "")
        return [
            dict(item)
            for item in self.fills
            if str(item.get("orderID") or item.get("orderId") or "")
            == order_id
        ]


class CopyActivityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        root = Path(self.temporary.name)
        self.config_store = ConfigStore(root / "config.json")
        self.audit = AuditStore(root / "audit.sqlite3")
        self.paper = PaperBroker(fee_bps="0")

    def tearDown(self) -> None:
        self.audit.close()
        self.temporary.cleanup()

    def _service(
        self, mode: TradingMode = TradingMode.PAPER
    ) -> TerminalService:
        self.config_store.save(AppConfig(mode=mode))
        return TerminalService(
            config_store=self.config_store,
            audit_store=self.audit,
            cryptet_credentials=MemoryCredentialStore(),
            bingx_store_factory=lambda _mode: MemoryCredentialStore(),
            public_market=_Market(),
            paper_broker=self.paper,
        )

    @staticmethod
    def _signal(
        source_id: str,
        pair: str,
        *,
        entry: str = "100",
        now: datetime,
    ) -> Signal:
        return Signal(
            pair=pair,
            side=Side.LONG,
            entry=Decimal(entry),
            tp=Decimal("110"),
            sl=Decimal("80"),
            valid_from=now - timedelta(seconds=5),
            close_at=now + timedelta(hours=1),
            source_id=source_id,
            source_url=source_id,
        )

    def _store_signal(self, signal: Signal, status: str = "submitted") -> None:
        self.audit.add_signal(
            signal.source_id,
            signal.pair,
            signal.to_dict(),
            status=status,
        )

    def test_paper_activity_separates_open_pending_and_real_history(self) -> None:
        service = self._service()
        base = datetime.now(UTC)

        open_signal = self._signal("open-btc", "BTCUSDT", now=base)
        self._store_signal(open_signal)
        open_order = self.paper.submit_signal(
            open_signal, notional="25", leverage=3, at=base
        )
        self.paper.update_price("BTCUSDT", "100", at=base)
        self.audit.update_signal_execution(
            open_signal.source_id,
            execution_mode="paper",
            client_order_id=open_order.id,
            exchange_order_id=open_order.id,
        )

        pending_signal = self._signal(
            "pending-eth", "ETHUSDT", entry="90", now=base
        )
        self._store_signal(pending_signal)
        pending_order = self.paper.submit_signal(
            pending_signal,
            notional="25",
            leverage=2,
            at=base + timedelta(seconds=1),
        )
        self.paper.update_price(
            "ETHUSDT", "100", at=base + timedelta(seconds=1)
        )
        self.audit.update_signal_execution(
            pending_signal.source_id,
            execution_mode="paper",
            client_order_id=pending_order.id,
            exchange_order_id=pending_order.id,
        )

        closed_signal = self._signal("closed-sol", "SOLUSDT", now=base)
        self._store_signal(closed_signal)
        closed_order = self.paper.submit_signal(
            closed_signal,
            notional="25",
            leverage=2,
            at=base + timedelta(seconds=2),
        )
        self.paper.update_price(
            "SOLUSDT", "100", at=base + timedelta(seconds=2)
        )
        self.audit.update_signal_execution(
            closed_signal.source_id,
            execution_mode="paper",
            client_order_id=closed_order.id,
            exchange_order_id=closed_order.id,
        )
        self.paper.update_price(
            "SOLUSDT", "110", at=base + timedelta(seconds=12)
        )

        rejected = self._signal("rejected-xrp", "XRPUSDT", now=base)
        rejected_payload = rejected.to_dict()
        rejected_payload.update(
            {
                "closure_reason": "operator",
                "closed_at": (base + timedelta(seconds=20)).isoformat(),
                "close_price": "100",
                "realized_pnl": "0",
            }
        )
        self.audit.add_signal(
            rejected.source_id,
            rejected.pair,
            rejected_payload,
            status="rejected",
        )
        self.audit.update_signal_execution(
            rejected.source_id,
            execution_mode="paper",
            position_id="never-opened",
            opened_at=base.isoformat(),
        )

        service._reconcile_copied_signal_lifecycles(service.get_config())
        activity = service.copy_activity()
        exact_open_position = next(
            position
            for position in self.paper.snapshot().positions
            if position.source_id == open_signal.source_id
        )

        self.assertEqual(
            [item["source_id"] for item in activity["positions"]],
            ["open-btc"],
        )
        self.assertEqual(
            [item["source_id"] for item in activity["orders"]],
            ["pending-eth"],
        )
        self.assertEqual(
            [item["source_id"] for item in activity["history"]],
            ["closed-sol"],
        )
        position = activity["positions"][0]
        self.assertEqual(position["position_id"], exact_open_position.id)
        self.assertEqual(position["entry_price"], "100")
        self.assertEqual(position["leverage"], 3)
        self.assertEqual(position["execution_mode"], "paper")
        self.assertTrue(position["can_force_close"])
        order = activity["orders"][0]
        self.assertEqual(order["order_id"], pending_order.id)
        self.assertEqual(order["status"], "new")
        self.assertEqual(order["price"], "90")
        self.assertTrue(order["can_force_close"])
        history = activity["history"][0]
        self.assertEqual(history["entry"], "100")
        self.assertEqual(history["exit"], "110")
        self.assertEqual(history["duration_seconds"], 10)
        self.assertEqual(history["closure_reason"], "take_profit")
        self.assertEqual(history["pnl_basis"], "net_after_trading_fees")

        stored_open = self.audit.get_signal(open_signal.source_id)
        stored_closed = self.audit.get_signal(closed_signal.source_id)
        assert stored_open is not None and stored_closed is not None
        self.assertEqual(stored_open["opened_at"], base.isoformat())
        self.assertEqual(stored_open["entry_filled_at"], base.isoformat())
        self.assertEqual(
            stored_closed["opened_at"],
            (base + timedelta(seconds=2)).isoformat(),
        )

    def test_history_keeps_two_exact_positions_for_the_same_symbol(self) -> None:
        service = self._service()
        base = datetime(2026, 7, 26, 9, 0, tzinfo=UTC)
        for index in (1, 2):
            signal = self._signal(
                f"btc-history-{index}", "BTCUSDT", now=base
            )
            self._store_signal(signal)
            opened = base + timedelta(minutes=index)
            closed = opened + timedelta(seconds=30 + index)
            self.audit.update_signal_execution(
                signal.source_id,
                execution_mode="paper",
                client_order_id=f"order-{index}",
                exchange_order_id=f"order-{index}",
                position_id=f"position-{index}",
                entry_fill_price=str(100 + index),
                opened_at=opened.isoformat(),
                entry_filled_at=opened.isoformat(),
            )
            self.audit.transition_signal_terminal(
                signal.source_id,
                status="closed",
                closure_reason="operator",
                closed_at=closed.isoformat(),
                close_price=str(101 + index),
                realized_pnl=str(index),
            )

        history = service.copy_activity()["history"]

        self.assertEqual(len(history), 2)
        self.assertEqual(
            {item["source_id"] for item in history},
            {"btc-history-1", "btc-history-2"},
        )
        self.assertEqual(
            {item["position_id"] for item in history},
            {"position-1", "position-2"},
        )
        self.assertEqual(
            {item["duration_seconds"] for item in history},
            {31, 32},
        )

    def test_activity_queries_are_not_displaced_by_newer_signal_noise(self) -> None:
        service = self._service()
        base = datetime.now(UTC)
        open_signal = self._signal("older-open", "BTCUSDT", now=base)
        self._store_signal(open_signal)
        order = self.paper.submit_signal(
            open_signal, notional="25", leverage=2, at=base
        )
        self.paper.update_price("BTCUSDT", "100", at=base)
        self.audit.update_signal_execution(
            open_signal.source_id,
            execution_mode="paper",
            client_order_id=order.id,
            exchange_order_id=order.id,
        )
        service._reconcile_copied_signal_lifecycles(service.get_config())

        closed_signal = self._signal("older-closed", "ETHUSDT", now=base)
        self._store_signal(closed_signal)
        opened = base + timedelta(seconds=1)
        self.audit.update_signal_execution(
            closed_signal.source_id,
            execution_mode="paper",
            client_order_id="older-close-order",
            exchange_order_id="older-close-order",
            position_id="older-close-position",
            entry_fill_price="100",
            opened_at=opened.isoformat(),
            entry_filled_at=opened.isoformat(),
            exit_filled_at=(opened + timedelta(seconds=5)).isoformat(),
        )
        self.audit.transition_signal_terminal(
            closed_signal.source_id,
            status="closed",
            closure_reason="operator",
            closed_at=(opened + timedelta(seconds=6)).isoformat(),
            close_price="101",
            realized_pnl="1",
        )

        noise_payload = self._signal(
            "noise-template", "SOLUSDT", now=base
        ).to_dict()
        for index in range(520):
            self.audit.add_signal(
                f"noise-{index}",
                "SOLUSDT",
                noise_payload,
                status="observed" if index % 2 == 0 else "rejected",
            )
        invalid_terminal_payload = {
            **noise_payload,
            "execution_mode": "paper",
        }
        for index in range(520):
            self.audit.add_signal(
                f"invalid-terminal-noise-{index}",
                "SOLUSDT",
                {
                    **invalid_terminal_payload,
                    "position_id": f"never-opened-{index}",
                },
                status="expired",
            )

        activity = service.copy_activity(limit=10)

        self.assertIn(
            "older-open",
            {item["source_id"] for item in activity["positions"]},
        )
        self.assertIn(
            "older-closed",
            {item["source_id"] for item in activity["history"]},
        )

    def test_live_duration_requires_exact_exit_fill_timestamp(self) -> None:
        service = self._service(TradingMode.TESTNET)
        base = datetime(2026, 7, 26, 11, 0, tzinfo=UTC)
        signal = self._signal("live-history", "BTCUSDT", now=base)
        self._store_signal(signal)
        self.audit.update_signal_execution(
            signal.source_id,
            execution_mode="testnet",
            client_order_id="live-history-client",
            exchange_order_id="live-history-order",
            position_id="live-history-position",
            entry_fill_price="100",
            opened_at=base.isoformat(),
            entry_filled_at=(base + timedelta(seconds=2)).isoformat(),
        )
        self.audit.transition_signal_terminal(
            signal.source_id,
            status="closed",
            closure_reason="operator",
            closed_at=(base + timedelta(seconds=90)).isoformat(),
            close_price="101",
            realized_pnl="1",
        )

        without_exit_fill = service.copy_activity()["history"][0]

        self.assertIsNone(without_exit_fill["exit_filled_at"])
        self.assertIsNone(without_exit_fill["duration_seconds"])
        self.audit.update_signal_execution(
            signal.source_id,
            exit_filled_at=(base + timedelta(seconds=20)).isoformat(),
        )

        with_exit_fill = service.copy_activity()["history"][0]

        self.assertEqual(
            with_exit_fill["exit_filled_at"],
            (base + timedelta(seconds=20)).isoformat(),
        )
        self.assertEqual(with_exit_fill["duration_seconds"], 20)
        self.assertEqual(
            with_exit_fill["closed_at"],
            (base + timedelta(seconds=90)).isoformat(),
        )

    def test_copy_activity_does_not_reconcile_or_write_audit_state(self) -> None:
        service = self._service()
        base = datetime.now(UTC)
        signal = self._signal("projection-only", "BTCUSDT", now=base)
        self._store_signal(signal)
        order = self.paper.submit_signal(
            signal, notional="25", leverage=2, at=base
        )
        self.paper.update_price("BTCUSDT", "100", at=base)
        position = next(
            item
            for item in self.paper.snapshot().positions
            if item.source_id == signal.source_id
        )
        self.audit.update_signal_execution(
            signal.source_id,
            execution_mode="paper",
            client_order_id=order.id,
            exchange_order_id=order.id,
            position_id=position.id,
        )
        before = self.audit.get_signal(signal.source_id)

        with patch.object(
            self.audit,
            "update_signal_execution",
            side_effect=AssertionError("GET projection attempted a write"),
        ):
            activity = service.copy_activity()
        after = self.audit.get_signal(signal.source_id)

        self.assertEqual(
            [item["source_id"] for item in activity["positions"]],
            ["projection-only"],
        )
        self.assertEqual(before, after)

    def test_live_open_time_requires_exact_raw_order_or_fill_time(self) -> None:
        service = self._service(TradingMode.TESTNET)
        base = datetime.now(UTC)
        signal = self._signal("live-time", "BTCUSDT", now=base)
        self._store_signal(signal)
        self.audit.update_signal_execution(
            signal.source_id,
            execution_mode="testnet",
            client_order_id="client-live-time",
            exchange_order_id="order-live-time",
            position_id="position-live-time",
        )
        no_time = _ExactOrderClient(
            {
                "orderID": "order-live-time",
                "clientOrderID": "client-live-time",
                "positionID": "position-live-time",
                "status": "FILLED",
                "avgPrice": "100",
                "executedQty": "0.25",
                "updateTime": 1_721_390_399_000,
            }
        )

        service._reconcile_position_ids([], client=no_time)
        missing = self.audit.get_signal(signal.source_id)
        assert missing is not None
        self.assertIsNone(missing.get("opened_at"))
        self.assertIsNone(missing.get("entry_filled_at"))
        self.assertNotEqual(
            missing.get("opened_at"), missing.get("received_at")
        )
        self.assertNotEqual(
            missing.get("opened_at"), missing.get("position_linked_at")
        )

        first_fill_ms = 1_721_390_400_000
        final_fill_ms = first_fill_ms + 2_000
        exact = _ExactOrderClient(
            {
                "orderID": "order-live-time",
                "clientOrderID": "client-live-time",
                "positionID": "position-live-time",
                "status": "FILLED",
                "avgPrice": "100",
                "executedQty": "0.25",
                "updateTime": final_fill_ms + 500,
            },
            [
                {
                    "orderID": "order-live-time",
                    "positionID": "position-live-time",
                    "time": first_fill_ms,
                },
                {
                    "orderID": "order-live-time",
                    "positionID": "position-live-time",
                    "time": final_fill_ms,
                },
            ],
        )

        service._reconcile_position_ids([], client=exact)
        stored = self.audit.get_signal(signal.source_id)
        assert stored is not None
        self.assertEqual(
            stored["opened_at"],
            datetime.fromtimestamp(
                first_fill_ms / 1000, tz=UTC
            ).isoformat(),
        )
        self.assertEqual(
            stored["entry_filled_at"],
            datetime.fromtimestamp(
                final_fill_ms / 1000, tz=UTC
            ).isoformat(),
        )

    def test_live_activity_uses_only_exact_ids_and_pending_orders(self) -> None:
        service = self._service(TradingMode.TESTNET)
        base = datetime(2026, 7, 26, 10, 0, tzinfo=UTC)
        position_signal = self._signal(
            "live-position", "BTCUSDT", now=base
        )
        pending_signal = self._signal(
            "live-pending", "ETHUSDT", now=base
        )
        filled_signal = self._signal(
            "live-filled-order", "SOLUSDT", now=base
        )
        mismatched_signal = self._signal(
            "live-mismatched-order", "XRPUSDT", now=base
        )
        for signal in (
            position_signal,
            pending_signal,
            filled_signal,
            mismatched_signal,
        ):
            self._store_signal(signal)
        self.audit.update_signal_execution(
            position_signal.source_id,
            execution_mode="testnet",
            position_id="position-exact",
            exchange_order_id="entry-position",
            opened_at=base.isoformat(),
            entry_filled_at=base.isoformat(),
        )
        self.audit.update_signal_execution(
            pending_signal.source_id,
            execution_mode="testnet",
            exchange_order_id="order-pending",
            client_order_id="client-pending",
        )
        self.audit.update_signal_execution(
            filled_signal.source_id,
            execution_mode="testnet",
            exchange_order_id="order-filled",
            client_order_id="client-filled",
        )
        self.audit.update_signal_execution(
            mismatched_signal.source_id,
            execution_mode="testnet",
            exchange_order_id="order-mismatched",
            client_order_id="client-expected",
        )
        with service._lock:
            service._positions_cache = [
                {
                    "positionID": "position-exact",
                    "symbol": "BTC-USDT",
                    "positionSide": "LONG",
                    "positionAmt": "0.25",
                    "avgPrice": "100",
                    "markPrice": "102",
                    "leverage": "4",
                    "marginType": "isolated",
                    "unrealizedProfit": "0.5",
                },
                {
                    "positionID": "position-unrelated",
                    "symbol": "BTC-USDT",
                    "positionSide": "SHORT",
                    "positionAmt": "-1",
                },
            ]
            service._orders_cache = [
                {
                    "orderID": "order-pending",
                    "clientOrderID": "client-pending",
                    "symbol": "ETH-USDT",
                    "side": "BUY",
                    "status": "NEW",
                    "price": "90",
                    "origQty": "1",
                    "createTime": 1_721_390_400_000,
                    "updateTime": 1_721_390_401_000,
                },
                {
                    "orderID": "order-filled",
                    "clientOrderID": "client-filled",
                    "symbol": "SOL-USDT",
                    "side": "BUY",
                    "status": "FILLED",
                    "price": "100",
                    "origQty": "1",
                },
                {
                    "orderID": "order-mismatched",
                    "clientOrderID": "client-wrong",
                    "symbol": "XRP-USDT",
                    "side": "BUY",
                    "status": "NEW",
                    "price": "1",
                    "origQty": "10",
                },
            ]

        activity = service.copy_activity()

        self.assertEqual(
            [item["position_id"] for item in activity["positions"]],
            ["position-exact"],
        )
        self.assertEqual(
            [item["order_id"] for item in activity["orders"]],
            ["order-pending"],
        )
        self.assertEqual(activity["positions"][0]["side"], "long")
        self.assertEqual(activity["orders"][0]["side"], "buy")
        self.assertEqual(
            activity["orders"][0]["execution_mode"], "testnet"
        )


class CopyActivityAPIContractTests(unittest.TestCase):
    def test_get_activity_returns_the_normalized_envelope(self) -> None:
        class _Stub:
            def __init__(self) -> None:
                self.limits: list[int] = []

            def status(self) -> dict:
                return {"server_time": "2026-07-26T12:00:00+00:00"}

            def copy_activity(self, limit: int = 100) -> dict:
                self.limits.append(limit)
                return {
                    "positions": [{"source_id": "open"}],
                    "orders": [{"source_id": "pending"}],
                    "history": [{"source_id": "closed"}],
                }

        terminal = _Stub()
        app = create_app(terminal, session_token="s" * 64)
        route = next(
            item
            for item in app.routes
            if getattr(item, "path", None) == "/api/copy/activity"
        )

        payload = asyncio.run(route.endpoint(limit=37))

        self.assertEqual(route.methods, {"GET"})
        self.assertEqual(terminal.limits, [37])
        self.assertEqual(
            payload,
            {
                "server_time": "2026-07-26T12:00:00+00:00",
                "positions": [{"source_id": "open"}],
                "orders": [{"source_id": "pending"}],
                "history": [{"source_id": "closed"}],
            },
        )


if __name__ == "__main__":
    unittest.main()
