import tempfile
import threading
import unittest
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from trading_app.config import ConfigStore
from trading_app.bingx import BingXClient, BingXNetworkError
from trading_app.credentials import MemoryCredentialStore
from trading_app.cryptet import (
    CryptETNetworkError,
    SignalLifecycle,
    SignalReference,
    parse_signal_lifecycle_html,
    parse_signal_references_html,
)
from trading_app.models import (
    AppConfig,
    PairConfig,
    RiskConfig,
    Side,
    Signal,
    TradingMode,
    utc_now,
)
from trading_app.paper import PaperBroker
from trading_app.schemas import TerminalConfig
from trading_app.service import TerminalService, TerminalServiceError
from trading_app.storage import AuditStore


class _Market:
    def __init__(self, price: str = "100") -> None:
        self.price = Decimal(price)

    def futures_mark_price(self, _symbol: str) -> Decimal:
        return self.price

    def spot_price(self, _symbol: str) -> Decimal:
        return self.price


class _DiscoveryClient:
    def __init__(
        self,
        references: list[SignalReference] | None = None,
        *,
        error: Exception | None = None,
        lifecycle: SignalLifecycle | None = None,
    ) -> None:
        self.references = list(references or [])
        self.error = error
        self.lifecycle = lifecycle
        self.lifecycle_calls: list[str] = []

    def discover_references(self, *, limit: int | None = None):
        if self.error is not None:
            raise self.error
        return self.references if limit is None else self.references[:limit]

    def fetch_signal_lifecycle(self, url: str) -> SignalLifecycle:
        self.lifecycle_calls.append(url)
        if self.lifecycle is None:
            raise AssertionError("unexpected lifecycle request")
        return self.lifecycle


class _SettlementBingX:
    environment = "prod-vst"

    def __init__(self) -> None:
        self.positions: list[dict] = []
        self.open_orders: list[dict] = []
        self.cancel_calls: list[tuple[str, str | None]] = []
        self.close_calls: list[dict] = []
        self.close_by_id_calls: list[str] = []

    def cancel_futures_order(
        self, symbol: str, *, order_id=None, client_order_id=None
    ):
        self.cancel_calls.append((symbol, client_order_id))
        return {"orderID": order_id or client_order_id}

    def list_open_orders(self, symbol=None, *, market="futures", order_type=None):
        normalized = None if symbol is None else symbol.replace("-", "")
        return [
            item
            for item in self.open_orders
            if normalized is None
            or str(item.get("symbol", "")).replace("-", "") == normalized
        ]

    def list_positions(self, symbol=None):
        normalized = None if symbol is None else symbol.replace("-", "")
        return [
            item
            for item in self.positions
            if normalized is None
            or str(item.get("symbol", "")).replace("-", "") == normalized
        ]

    def close_position(self, position, *, hedge_mode=None):
        self.close_calls.append(position)
        return {"orderID": "close"}

    def close_position_by_id(self, position_id: str):
        self.close_by_id_calls.append(position_id)
        return {"positionId": position_id}


class _ManualBingX:
    environment = "prod-vst"

    def __init__(self, *, create_error: Exception | None = None) -> None:
        self.create_error = create_error
        self.created_orders: list[tuple[tuple, dict]] = []
        self.queried_client_ids: list[str] = []
        self.query_result: dict = {"status": "NEW", "orderId": "exchange-1"}

    def validate_credentials(self):
        return {
            "enableReading": True,
            "enableFutures": True,
            "enableWithdrawals": False,
        }

    def list_income(self, **_kwargs):
        return []

    def list_positions(self, _symbol=None):
        return []

    def list_open_orders(self, _symbol=None, *, market="futures", order_type=None):
        return []

    def query_position_mode(self):
        return False

    def set_margin_type(self, _symbol, _margin_type):
        return {"ok": True}

    def set_leverage(self, _symbol, _leverage, *, side="BOTH"):
        return {"ok": True}

    def create_futures_order(self, *args, **kwargs):
        self.created_orders.append((args, kwargs))
        if self.create_error is not None:
            raise self.create_error
        return {"orderID": "exchange-1"}

    def query_futures_order(
        self, _symbol, *, order_id=None, client_order_id=None
    ):
        if client_order_id is not None:
            self.queried_client_ids.append(client_order_id)
        return dict(self.query_result)


def _signal(
    source_id: str,
    *,
    pair: str = "BTCUSDT",
    valid_from: datetime | None = None,
) -> Signal:
    now = utc_now()
    return Signal(
        pair=pair,
        side=Side.LONG,
        entry=Decimal("100"),
        tp=Decimal("110"),
        sl=Decimal("90"),
        valid_from=valid_from or now - timedelta(seconds=10),
        close_at=now + timedelta(minutes=10),
        source_id=source_id,
        source_url=source_id,
    )


class TerminalUpgradeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        directory = Path(self.temporary.name)
        self.config_store = ConfigStore(directory / "config.json")
        self.audit_store = AuditStore(directory / "audit.sqlite3")
        self.cryptet_store = MemoryCredentialStore()
        self.bingx_stores = {
            mode: MemoryCredentialStore()
            for mode in ("paper", "testnet", "live")
        }
        self.market = _Market()
        self.paper = PaperBroker()

    def tearDown(self) -> None:
        self.audit_store.close()
        self.temporary.cleanup()

    def _service(self, config: AppConfig | None = None) -> TerminalService:
        if config is not None:
            self.config_store.save(config)
        return TerminalService(
            config_store=self.config_store,
            audit_store=self.audit_store,
            cryptet_credentials=self.cryptet_store,
            bingx_store_factory=lambda mode: self.bingx_stores[mode],
            public_market=self.market,
            paper_broker=self.paper,
        )

    def _record_submitted(self, signal: Signal, *, mode: str) -> None:
        self.audit_store.add_signal(
            signal.source_id,
            signal.pair,
            signal.to_dict(),
            status="submitted",
        )
        self.audit_store.update_signal_execution(
            signal.source_id,
            execution_mode=mode,
            client_order_id=f"client-{signal.pair.lower()}",
            reserved_notional="25",
        )

    def test_home_last_link_becomes_timestamped_stable_reference(self) -> None:
        published = datetime(2026, 1, 2, 3, 4, tzinfo=UTC)
        epoch_ms = int(published.timestamp() * 1000)
        markup = f"""
        <div class="signal-card">
          <a href="/ru/signals/last/btc_usdt">BTC / USDT</a>
          <script>hhmm({epoch_ms})</script>
        </div>
        """

        references = parse_signal_references_html(markup)

        self.assertEqual(len(references), 1)
        self.assertEqual(references[0].published_at, published)
        self.assertEqual(
            references[0].source_id,
            "https://cryptet.com/signals/one/btc_usdt/2026/01/02/0304",
        )

    def test_lifecycle_ignores_instruction_status_words_and_parses_result(self) -> None:
        active = parse_signal_lifecycle_html(
            """
            <div class="signal-card buy">
              BTC / USDT
              <div class="signal-row">Покупайте за 100</div>
              <div class="signal-row">Take profit 110</div>
              <div class="signal-row">Stop loss 90</div>
            </div>
            <h2>Инструкции</h2>
            После срока сигнал получает статус Исполнен или Отменен.
            """,
            source_url="https://cryptet.com/ru/signals/one/btc_usdt/2026/01/02/0304",
        )
        executed = parse_signal_lifecycle_html(
            """
            <div class="signal-card filled">
              BTC / USDT Исполнен
              <div class="signal-row">Куплено за 0.1658</div>
              <div class="signal-row">Продано за 0.1654</div>
              <div class="signal-row">Убыток -4</div>
            </div>
            """,
            source_url="https://cryptet.com/ru/signals/one/btc_usdt/2026/01/02/0304",
        )

        self.assertEqual(active.state, "active")
        self.assertEqual(executed.state, "executed")
        self.assertEqual(executed.entry_price, Decimal("0.1658"))
        self.assertEqual(executed.exit_price, Decimal("0.1654"))
        self.assertEqual(executed.result_points, Decimal("-4"))

    def test_arm_excludes_baseline_but_accepts_a_later_reference(self) -> None:
        service = self._service()
        current_id = (
            "https://cryptet.com/ru/signals/one/btc_usdt/2026/01/02/0304"
        )
        reference = SignalReference(
            url=current_id,
            source_id=current_id,
            published_at=utc_now(),
        )
        client = _DiscoveryClient([reference])

        with patch("trading_app.service.CryptETClient", return_value=client):
            arm = service.set_copy_arm("BTCUSDT", True)

        current = _signal(
            current_id, valid_from=utc_now() + timedelta(seconds=5)
        )
        next_signal = _signal(
            "https://cryptet.com/ru/signals/one/btc_usdt/2026/01/02/0310",
            valid_from=utc_now() + timedelta(seconds=5),
        )
        self.assertEqual(arm["baseline_source_id"], current_id)
        self.assertFalse(service._copy_signal_eligible(current))
        self.assertTrue(service._copy_signal_eligible(next_signal))

    def test_arm_treats_localized_and_canonical_urls_as_the_same_signal(
        self,
    ) -> None:
        service = self._service()
        self.audit_store.set_copy_arm(
            "BTCUSDT",
            enabled=True,
            armed_after=utc_now().isoformat(),
            baseline_source_id=(
                "https://cryptet.com/ru/signals/one/"
                "btc_usdt/2026/01/02/0304"
            ),
        )
        same_current_signal = _signal(
            "https://cryptet.com/signals/one/btc_usdt/2026/01/02/0304",
            valid_from=utc_now() + timedelta(seconds=5),
        )

        self.assertFalse(service._copy_signal_eligible(same_current_signal))

    def test_arm_fails_closed_when_current_reference_cannot_be_established(self) -> None:
        service = self._service()
        client = _DiscoveryClient(
            error=CryptETNetworkError("simulated discovery outage")
        )

        try:
            with patch("trading_app.service.CryptETClient", return_value=client):
                service.set_copy_arm("BTCUSDT", True)
        except TerminalServiceError:
            pass

        arm = self.audit_store.get_copy_arm("BTCUSDT")
        self.assertFalse(arm is not None and arm["enabled"])

    def test_known_signal_lifecycle_is_checked_even_when_discovery_is_down(self) -> None:
        service = self._service()
        signal = _signal(
            "https://cryptet.com/ru/signals/one/btc_usdt/2026/01/02/0304"
        )
        order = self.paper.submit_signal(
            signal,
            notional="25",
            leverage=3,
            at=utc_now(),
        )
        self._record_submitted(signal, mode="paper")
        lifecycle = SignalLifecycle(
            source_id=signal.source_id,
            source_url=signal.source_url,
            state="executed",
            pair=signal.pair,
        )
        client = _DiscoveryClient(
            error=CryptETNetworkError("simulated RSS outage"),
            lifecycle=lifecycle,
        )

        with patch("trading_app.service.CryptETClient", return_value=client):
            service._poll_source(service.get_config())

        stored = self.audit_store.list_signals_for_pair("BTCUSDT", 1)[0]
        paper_order = next(
            item for item in self.paper.snapshot().orders if item.id == order.id
        )
        self.assertEqual(client.lifecycle_calls, [signal.source_url])
        self.assertEqual(stored["status"], "provider_executed")
        self.assertEqual(paper_order.status.value, "canceled")

    def test_provider_cancelled_is_display_only_and_mutates_no_resource(self) -> None:
        service = self._service()
        copied = _signal("copied-source")
        copied_order = self.paper.submit_signal(
            copied, notional="25", leverage=2, at=utc_now()
        )
        unrelated_order = self.paper.submit_manual_futures_order(
            "ETHUSDT",
            Side.LONG,
            "limit",
            margin_usdt="10",
            leverage=2,
            mark_price="200",
            limit_price="190",
            at=utc_now(),
        )
        self._record_submitted(copied, mode="paper")
        lifecycle = SignalLifecycle(
            source_id=copied.source_id,
            source_url=copied.source_url,
            state="cancelled",
            pair=copied.pair,
        )
        service._monitor_provider_states(
            _DiscoveryClient(lifecycle=lifecycle),
            None,
            service.get_config(),
        )

        orders = {item.id: item for item in self.paper.snapshot().orders}
        self.assertEqual(orders[copied_order.id].status.value, "new")
        self.assertEqual(orders[unrelated_order.id].status.value, "new")
        stored = self.audit_store.list_signals_for_pair("BTCUSDT", 1)[0]
        self.assertEqual(stored["status"], "submitted")
        self.assertEqual(stored["provider_state"], "cancelled")

    def test_settlement_does_not_claim_an_unassociated_exchange_position(self) -> None:
        service = self._service(AppConfig(mode=TradingMode.TESTNET))
        signal = _signal("copied-without-position-id")
        self._record_submitted(signal, mode="testnet")
        stored = self.audit_store.list_signals_for_pair("BTCUSDT", 1)[0]
        fake = _SettlementBingX()
        fake.positions = [
            {
                "positionId": "manual-external-position",
                "symbol": "BTC-USDT",
                "positionSide": "LONG",
                "positionAmt": "1",
                "availableAmt": "1",
            }
        ]

        with patch.object(service, "_exchange_client", return_value=fake):
            service._settle_copied_signal(
                stored, service.get_config(), "executed"
            )

        self.assertEqual(fake.close_by_id_calls, [])
        self.assertEqual(fake.close_calls, [])
        self.assertEqual(
            self.audit_store.list_signals_for_pair("BTCUSDT", 1)[0]["status"],
            "submitted",
        )

    def test_manual_paper_market_order_uses_margin_times_leverage(self) -> None:
        service = self._service()

        result = service.place_futures_order(
            symbol="BTCUSDT",
            side="Long",
            order_type="Market",
            margin_usdt=10,
            leverage=3,
            margin_mode="Isolated",
            price=None,
            stop_loss=90,
            take_profit=110,
            confirmation=None,
        )

        position = service.positions()[0]
        self.assertEqual(result["status"], "filled")
        self.assertEqual(Decimal(position["quantity"]), Decimal("0.3"))
        self.assertEqual(position["leverage"], 3)
        self.assertEqual(position["margin_mode"], "isolated")
        self.assertEqual(Decimal(position["sl"]), Decimal("90"))
        self.assertEqual(Decimal(position["tp"]), Decimal("110"))

    def test_bingx_margin_mode_uses_documented_business_values(self) -> None:
        class RecordingClient(BingXClient):
            def __init__(self) -> None:
                super().__init__("key", "secret", opener=lambda *_a, **_kw: None)
                self.calls: list[tuple[str, str, dict]] = []

            def _signed_request(self, method, path, params=None):
                self.calls.append((method, path, dict(params or {})))
                return {"ok": True}

        client = RecordingClient()

        self.assertEqual(
            client.set_margin_type("btc/usdt", "isolated"), {"ok": True}
        )
        self.assertEqual(
            client.set_margin_type("btc/usdt", "crossed"), {"ok": True}
        )

        self.assertEqual(
            client.calls,
            [
                (
                    "POST",
                    "/openApi/swap/v2/trade/marginType",
                    {"symbol": "BTC-USDT", "marginType": "ISOLATED"},
                ),
                (
                    "POST",
                    "/openApi/swap/v2/trade/marginType",
                    {"symbol": "BTC-USDT", "marginType": "CROSSED"},
                ),
            ],
        )

    def test_poll_configuration_cannot_be_slower_than_once_per_minute(
        self,
    ) -> None:
        with self.assertRaises(ValueError):
            AppConfig(poll_interval_seconds=61)
        with self.assertRaises(ValueError):
            TerminalConfig(poll_interval_seconds=61)

    def test_manual_orders_are_not_limited_by_copy_trading_exposure(
        self,
    ) -> None:
        config = AppConfig(
            pairs={"BTCUSDT": PairConfig(), "ETHUSDT": PairConfig()},
            risk=RiskConfig(
                max_position_usdt=Decimal("60"),
                max_total_exposure_usdt=Decimal("100"),
                max_open_positions=2,
            ),
        )
        service = self._service(config)
        original_state = service._current_futures_state
        barrier = threading.Barrier(2)

        def simultaneous_snapshot(config, *, client):
            state = original_state(config, client=client)
            try:
                barrier.wait(timeout=0.5)
            except threading.BrokenBarrierError:
                pass
            return state

        successes: list[str] = []
        failures: list[Exception] = []
        result_lock = threading.Lock()

        def place(symbol: str) -> None:
            try:
                service.place_futures_order(
                    symbol=symbol,
                    side="Long",
                    order_type="Market",
                    margin_usdt=20,
                    leverage=3,
                    margin_mode="Isolated",
                    price=None,
                    stop_loss=90,
                    take_profit=110,
                    confirmation=None,
                )
            except Exception as error:
                with result_lock:
                    failures.append(error)
            else:
                with result_lock:
                    successes.append(symbol)

        with patch.object(
            service, "_current_futures_state", side_effect=simultaneous_snapshot
        ):
            threads = [
                threading.Thread(target=place, args=(symbol,))
                for symbol in ("BTCUSDT", "ETHUSDT")
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=3)

        self.assertTrue(all(not thread.is_alive() for thread in threads))
        self.assertCountEqual(successes, ["BTCUSDT", "ETHUSDT"])
        self.assertEqual(failures, [])
        self.assertEqual(len(service.positions()), 2)

    def test_kill_during_atomic_refresh_prevents_manual_order(self) -> None:
        service = self._service()
        original_state = service._current_futures_state
        call_count = 0

        def kill_on_atomic_refresh(config, *, client):
            nonlocal call_count
            call_count += 1
            state = original_state(config, client=client)
            if call_count == 2:
                service.kill_switch(
                    cancel_orders=False,
                    close_positions=False,
                )
            return state

        with patch.object(
            service,
            "_current_futures_state",
            side_effect=kill_on_atomic_refresh,
        ):
            with self.assertRaisesRegex(
                TerminalServiceError, "изменилось|аварийн|останов"
            ):
                service.place_futures_order(
                    symbol="BTCUSDT",
                    side="Long",
                    order_type="Market",
                    margin_usdt=10,
                    leverage=3,
                    margin_mode="Isolated",
                    price=None,
                    stop_loss=90,
                    take_profit=110,
                    confirmation=None,
                )

        self.assertEqual(service.orders(), [])
        self.assertEqual(service.positions(), [])

    def test_manual_order_racing_a_copy_signal_cannot_bypass_exposure(
        self,
    ) -> None:
        config = AppConfig(
            global_order_usdt=Decimal("60"),
            pairs={"BTCUSDT": PairConfig(), "ETHUSDT": PairConfig()},
            risk=RiskConfig(
                max_position_usdt=Decimal("60"),
                max_total_exposure_usdt=Decimal("100"),
                max_open_positions=2,
            ),
        )
        service = self._service(config)
        self.cryptet_store.set_credentials("premium-user", "premium-password")
        service.start_automation()
        signal = _signal("copy-race-source")
        self.audit_store.add_signal(
            signal.source_id,
            signal.pair,
            signal.to_dict(),
            status="received",
        )
        self.audit_store.set_copy_arm(
            signal.pair,
            enabled=True,
            armed_after=(signal.valid_from - timedelta(seconds=1)).isoformat(),
            baseline_source_id="older-source",
        )
        original_mark = self.market.futures_mark_price
        injected_manual_order = False

        def place_manual_before_copy_reserves(symbol: str) -> Decimal:
            nonlocal injected_manual_order
            if symbol == "BTCUSDT" and not injected_manual_order:
                injected_manual_order = True
                service.place_futures_order(
                    symbol="ETHUSDT",
                    side="Long",
                    order_type="Market",
                    margin_usdt=20,
                    leverage=3,
                    margin_mode="Isolated",
                    price=None,
                    stop_loss=90,
                    take_profit=110,
                    confirmation=None,
                )
            return original_mark(symbol)

        with patch.object(
            self.market,
            "futures_mark_price",
            side_effect=place_manual_before_copy_reserves,
        ):
            service._execute_signal(
                signal,
                service.get_config(),
                require_copy_arm=True,
            )

        stored = self.audit_store.list_signals_for_pair("BTCUSDT", 1)[0]
        self.assertEqual(stored["status"], "rejected")
        self.assertIn("экспозиц", stored["error"])
        self.assertEqual(
            [position["pair"] for position in service.positions()],
            ["ETHUSDT"],
        )

    def test_uncertain_manual_intent_survives_restart_and_blocks_retry(
        self,
    ) -> None:
        config = AppConfig(mode=TradingMode.TESTNET)
        service = self._service(config)
        self.bingx_stores["testnet"].set_credentials("api-key", "api-secret")
        lost_response = _ManualBingX(
            create_error=BingXNetworkError("simulated lost response")
        )

        with patch.object(
            service, "_exchange_client", return_value=lost_response
        ):
            with self.assertRaisesRegex(
                TerminalServiceError, "не подтверждён"
            ):
                service.place_futures_order(
                    symbol="BTCUSDT",
                    side="Long",
                    order_type="Market",
                    margin_usdt=10,
                    leverage=3,
                    margin_mode="Isolated",
                    price=None,
                    stop_loss=90,
                    take_profit=110,
                    confirmation=None,
                )

        intents = self.audit_store.list_manual_order_intents()
        self.assertEqual(len(intents), 1)
        self.assertEqual(intents[0]["status"], "uncertain")
        self.assertEqual(
            intents[0]["client_order_id"],
            lost_response.created_orders[0][1]["client_order_id"],
        )

        audit_path = self.audit_store.path
        self.audit_store.close()
        self.audit_store = AuditStore(audit_path)
        restarted = self._service()
        retry_client = _ManualBingX()
        with patch.object(
            restarted, "_exchange_client", return_value=retry_client
        ):
            with self.assertRaisesRegex(
                TerminalServiceError, "активная резервация"
            ):
                restarted.place_futures_order(
                    symbol="BTCUSDT",
                    side="Long",
                    order_type="Market",
                    margin_usdt=10,
                    leverage=3,
                    margin_mode="Isolated",
                    price=None,
                    stop_loss=90,
                    take_profit=110,
                    confirmation=None,
                )

        self.assertEqual(retry_client.created_orders, [])

    def test_uncertain_manual_intent_reconciles_by_exact_client_id(self) -> None:
        service = self._service(AppConfig(mode=TradingMode.TESTNET))
        self.audit_store.add_manual_order_intent(
            "manual_exact",
            execution_mode="testnet",
            pair="BTCUSDT",
            client_order_id="manual_exact",
            reserved_notional="30",
            payload={"side": "long"},
            status="uncertain",
        )
        fake = _ManualBingX()
        fake.query_result = {
            "status": "FILLED",
            "orderId": "exchange-accepted",
        }

        service._reconcile_manual_order_intents(fake)

        intent = self.audit_store.list_manual_order_intents()[0]
        self.assertEqual(fake.queried_client_ids, ["manual_exact"])
        self.assertEqual(intent["status"], "submitted")
        self.assertEqual(
            intent["result"]["orderId"], "exchange-accepted"
        )


if __name__ == "__main__":
    unittest.main()
