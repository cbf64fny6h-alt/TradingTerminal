from __future__ import annotations

import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from trading_app.config import ConfigStore
from trading_app.cryptet import SignalLifecycle
from trading_app.credentials import MemoryCredentialStore
from trading_app.models import (
    AppConfig,
    PositionStatus,
    Side,
    Signal,
    TradingMode,
)
from trading_app.paper import PaperBroker
from trading_app.paper_store import AtomicJSONPaperStore
from trading_app.service import TerminalService, TerminalServiceError
from trading_app.storage import AuditStore


class _Market:
    def futures_mark_price(self, _symbol: str) -> Decimal:
        return Decimal("100")

    def spot_price(self, _symbol: str) -> Decimal:
        return Decimal("100")


class _LifecycleSource:
    def __init__(self, lifecycle: SignalLifecycle) -> None:
        self.lifecycle = lifecycle

    def fetch_signal_lifecycle(self, _url: str) -> SignalLifecycle:
        return self.lifecycle


class _ExactBingX:
    environment = "prod-vst"

    def __init__(self) -> None:
        self.order = {
            "orderID": "1001",
            "status": "FILLED",
            "executedQty": "1",
        }
        self.positions: list[dict] = []
        self.fills: list[dict] = []
        self.close_by_id_calls: list[str] = []
        self.queried_order_ids: list[str] = []
        self.orders_by_id: dict[str, dict] = {}

    def cancel_futures_order(
        self, _symbol, *, order_id=None, client_order_id=None
    ):
        return {"orderID": order_id or client_order_id}

    def query_futures_order(
        self, _symbol, *, order_id=None, client_order_id=None
    ):
        if order_id is not None:
            self.queried_order_ids.append(str(order_id))
            if str(order_id) in self.orders_by_id:
                return dict(self.orders_by_id[str(order_id)])
        return dict(self.order)

    def list_futures_fills(self, _symbol, **kwargs):
        order_id = kwargs.get("order_id")
        if order_id is None:
            return list(self.fills)
        return [
            item
            for item in self.fills
            if str(item.get("orderID") or item.get("orderId") or "")
            == str(order_id)
        ]

    def list_positions(self, _symbol=None):
        return list(self.positions)

    def close_position_by_id(self, position_id):
        value = str(position_id)
        self.close_by_id_calls.append(value)
        self.positions = [
            item
            for item in self.positions
            if str(
                item.get("positionID")
                or item.get("positionId")
                or ""
            )
            != value
        ]
        return {"positionID": value}


class _UnresolvedKillBingX:
    environment = "prod-vst"

    def __init__(self, position: dict) -> None:
        self.position = dict(position)

    def cancel_all_orders(self, **_kwargs):
        return {"success": [], "failed": []}

    def list_open_orders(self, **_kwargs):
        return []

    def list_positions(self, _symbol=None):
        return [dict(self.position)]

    def query_position_mode(self):
        return False

    def close_position(self, _position, *, hedge_mode=None):
        # Accepted response, but the following read still exposes the position.
        return {"orderID": "close-accepted"}


class SignalLifecycleRegressionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        root = Path(self.temporary.name)
        self.audit = AuditStore(root / "audit.sqlite3")
        self.config_store = ConfigStore(root / "config.json")

    def tearDown(self) -> None:
        self.audit.close()
        self.temporary.cleanup()

    def _service(
        self,
        mode: TradingMode = TradingMode.PAPER,
        *,
        paper: PaperBroker | None = None,
    ) -> TerminalService:
        self.config_store.save(AppConfig(mode=mode))
        return TerminalService(
            config_store=self.config_store,
            audit_store=self.audit,
            cryptet_credentials=MemoryCredentialStore(),
            bingx_store_factory=lambda _mode: MemoryCredentialStore(),
            public_market=_Market(),
            paper_broker=paper or PaperBroker(fee_bps="0"),
        )

    @staticmethod
    def _signal(
        source_id: str,
        *,
        pair: str = "BTCUSDT",
        close_at: datetime | None = None,
    ) -> Signal:
        now = datetime.now(UTC)
        return Signal(
            pair=pair,
            side=Side.LONG,
            entry=Decimal("100"),
            tp=Decimal("110"),
            sl=Decimal("90"),
            valid_from=now - timedelta(seconds=5),
            close_at=close_at or now + timedelta(minutes=30),
            source_id=source_id,
            source_url=source_id,
        )

    def _record_live(
        self,
        source_id: str,
        *,
        position_id: str | None = None,
    ) -> dict:
        signal = self._signal(source_id)
        self.audit.add_signal(
            source_id, signal.pair, signal.to_dict(), status="submitted"
        )
        self.audit.update_signal_execution(
            source_id,
            execution_mode="testnet",
            client_order_id=f"ct_{source_id[-8:]}",
            exchange_order_id="1001",
            position_id=position_id,
        )
        item = self.audit.get_signal(source_id)
        assert item is not None
        return item

    def _record_open_paper(
        self, source_id: str
    ) -> tuple[TerminalService, PaperBroker, Signal]:
        broker = PaperBroker(fee_bps="0")
        service = self._service(paper=broker)
        provider_signal = self._signal(source_id)
        self.audit.add_signal(
            source_id,
            provider_signal.pair,
            provider_signal.to_dict(),
            status="submitted",
        )
        stored = self.audit.get_signal(source_id)
        assert stored is not None
        execution_signal = Signal(
            pair=provider_signal.pair,
            side=provider_signal.side,
            entry=provider_signal.entry,
            tp=provider_signal.tp,
            sl=provider_signal.sl,
            valid_from=provider_signal.valid_from,
            close_at=datetime.fromisoformat(stored["terminal_expires_at"]),
            source_id=source_id,
            source_url=source_id,
        )
        order = broker.submit_signal(
            execution_signal,
            notional="25",
            leverage=2,
            at=datetime.now(UTC),
        )
        broker.update_price("BTCUSDT", "100", at=datetime.now(UTC))
        position = broker.snapshot().positions[0]
        self.audit.update_signal_execution(
            source_id,
            execution_mode="paper",
            client_order_id=order.id,
            exchange_order_id=order.id,
            position_id=position.id,
        )
        return service, broker, provider_signal

    def test_provider_identity_or_pair_mismatch_is_ignored(self) -> None:
        for suffix, lifecycle in (
            (
                "identity",
                SignalLifecycle(
                    source_id="https://cryptet.com/ru/signals/one/btc_usdt/other",
                    source_url="https://cryptet.com/ru/signals/one/btc_usdt/other",
                    state="executed",
                    pair="BTCUSDT",
                ),
            ),
            (
                "pair",
                SignalLifecycle(
                    source_id="https://cryptet.com/ru/signals/one/btc_usdt/pair",
                    source_url="https://cryptet.com/ru/signals/one/btc_usdt/pair",
                    state="executed",
                    pair="ETHUSDT",
                ),
            ),
        ):
            with self.subTest(suffix=suffix):
                source_id = (
                    f"https://cryptet.com/ru/signals/one/btc_usdt/{suffix}"
                )
                service, broker, _ = self._record_open_paper(source_id)
                service._monitor_provider_states(
                    _LifecycleSource(lifecycle),
                    None,
                    service.get_config(),
                )
                stored = self.audit.get_signal(source_id)
                self.assertEqual(stored["status"], "submitted")
                self.assertIsNone(stored.get("provider_state"))
                self.assertEqual(
                    broker.snapshot().positions[-1].status,
                    PositionStatus.OPEN,
                )
                # Finish this subcase so the next exact pair is allowed.
                service.force_close_signal(source_id)

    def test_position_id_alias_is_closed_and_post_verified_exactly(self) -> None:
        source_id = "alias-position"
        service = self._service(TradingMode.TESTNET)
        item = self._record_live(source_id, position_id="position-42")
        client = _ExactBingX()
        client.order["positionID"] = "position-42"
        client.positions = [
            {
                "positionID": "position-42",
                "symbol": "BTC-USDT",
                "positionSide": "LONG",
                "positionAmt": "1",
            }
        ]

        with patch.object(service, "_exchange_client", return_value=client):
            self.assertTrue(
                service._settle_copied_signal(
                    item, service.get_config(), "executed"
                )
            )

        self.assertEqual(client.close_by_id_calls, ["position-42"])
        self.assertEqual(
            self.audit.get_signal(source_id)["closure_reason"],
            "provider_executed",
        )

    def test_filled_entry_waits_for_exact_position_visibility(self) -> None:
        source_id = "eventual-position"
        service = self._service(TradingMode.TESTNET)
        item = self._record_live(source_id)
        client = _ExactBingX()

        with patch.object(service, "_exchange_client", return_value=client):
            self.assertFalse(
                service._settle_copied_signal(
                    item, service.get_config(), "executed"
                )
            )
            client.fills = [
                {
                    "orderID": "1001",
                    "positionID": "late-position",
                    "side": "BUY",
                    "price": "100",
                    "qty": "1",
                }
            ]
            current = self.audit.get_signal(source_id)
            self.assertFalse(
                service._settle_copied_signal(
                    current, service.get_config(), "executed"
                )
            )

        pending = self.audit.get_signal(source_id)
        self.assertEqual(pending["status"], "submitted")
        self.assertEqual(pending["position_id"], "late-position")
        self.assertIsNone(pending.get("closure_reason"))

    def _assert_protective_close(
        self, order_type: str, expected_reason: str
    ) -> None:
        source_id = f"protective-{expected_reason}"
        service = self._service(TradingMode.TESTNET)
        self._record_live(source_id, position_id="position-protected")
        client = _ExactBingX()
        client.order = {
            "orderID": "close-900",
            "status": "FILLED",
            "type": order_type,
        }
        client.orders_by_id = {
            "close-800": {
                "orderID": "close-800",
                "status": "FILLED",
                "type": "TAKE_PROFIT_MARKET",
            },
            "close-900": dict(client.order),
        }
        client.fills = [
            {
                "orderID": "close-800",
                "positionID": "position-protected",
                "side": "SELL",
                "price": "99",
                "qty": "0.5",
                "realizedPnl": "0.50",
                "time": 1_721_390_400_000,
            },
            {
                "orderID": "close-900",
                "positionID": "position-protected",
                "side": "SELL",
                "price": "100",
                "qty": "1",
                "realizedPnl": "1.25",
                "time": 1_721_390_400_100,
            },
            {
                "orderID": "close-900",
                "positionID": "position-protected",
                "side": "SELL",
                "price": "102",
                "qty": "3",
                "realizedPnl": "3.25",
                "time": 1_721_390_400_200,
            },
        ]

        with patch.object(service, "_exchange_client", return_value=client):
            service._reconcile_copied_signal_lifecycles(
                service.get_config()
            )

        stored = self.audit.get_signal(source_id)
        self.assertEqual(stored["closure_reason"], expected_reason)
        self.assertEqual(stored["close_price"], "101.5")
        self.assertEqual(stored["realized_pnl"], "5.00")
        self.assertEqual(
            stored["exit_filled_at"],
            datetime.fromtimestamp(
                1_721_390_400_200 / 1000, tz=UTC
            ).isoformat(),
        )
        self.assertNotEqual(stored["closed_at"], stored["exit_filled_at"])
        self.assertIn("close-900", client.queried_order_ids)

    def test_take_profit_type_is_queried_and_multifills_are_aggregated(
        self,
    ) -> None:
        self._assert_protective_close(
            "TAKE_PROFIT_MARKET", "take_profit"
        )

    def test_stop_loss_type_is_queried_and_multifills_are_aggregated(
        self,
    ) -> None:
        self._assert_protective_close("STOP_MARKET", "stop_loss")

    def test_legacy_paper_deadline_is_rebound_to_receipt_plus_four_hours(
        self,
    ) -> None:
        root = Path(self.temporary.name)
        paper_store = AtomicJSONPaperStore(root / "legacy-paper.json")
        received = datetime.now(UTC)
        source_id = "legacy-paper-deadline"
        legacy_signal = Signal(
            pair="BTCUSDT",
            side=Side.LONG,
            entry=Decimal("100"),
            tp=Decimal("110"),
            sl=Decimal("90"),
            valid_from=received - timedelta(seconds=5),
            close_at=received + timedelta(minutes=30),
            source_id=source_id,
            source_url=source_id,
        )
        with patch("trading_app.storage.datetime", wraps=datetime) as clock:
            clock.now.return_value = received
            self.audit.add_signal(
                source_id,
                legacy_signal.pair,
                legacy_signal.to_dict(),
                status="submitted",
            )
        first = PaperBroker(fee_bps="0", state_store=paper_store)
        order = first.submit_signal(
            legacy_signal,
            notional="25",
            leverage=2,
            at=received,
        )
        first.update_price("BTCUSDT", "100", at=received)
        position = first.snapshot().positions[0]
        self.audit.update_signal_execution(
            source_id,
            execution_mode="paper",
            client_order_id=order.id,
            exchange_order_id=order.id,
            position_id=position.id,
        )

        restored = PaperBroker(fee_bps="0", state_store=paper_store)
        service = self._service(paper=restored)
        restored.update_price(
            "BTCUSDT", "100", at=received + timedelta(minutes=31)
        )
        self.assertEqual(
            restored.snapshot().positions[0].status,
            PositionStatus.OPEN,
        )
        restored.update_price(
            "BTCUSDT", "100", at=received + timedelta(hours=4)
        )
        card = service.copy_signal_cards()[0]
        self.assertEqual(card["closure_reason"], "signal_timeout")
        self.assertEqual(
            restored.snapshot().positions[0].status,
            PositionStatus.CLOSED,
        )

    def test_kill_switch_does_not_terminalize_unverified_position(self) -> None:
        source_id = "kill-unverified"
        service = self._service(TradingMode.TESTNET)
        self._record_live(source_id, position_id="still-open")
        client = _UnresolvedKillBingX(
            {
                "positionID": "still-open",
                "symbol": "BTC-USDT",
                "positionSide": "LONG",
                "positionAmt": "1",
            }
        )

        with patch.object(service, "_exchange_client", return_value=client):
            with self.assertRaises(TerminalServiceError):
                service.kill_switch(
                    cancel_orders=True,
                    close_positions=True,
                )

        stored = self.audit.get_signal(source_id)
        self.assertEqual(stored["status"], "submitted")
        self.assertIsNone(stored.get("closure_reason"))


if __name__ == "__main__":
    unittest.main()
