import threading
import tempfile
import unittest
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, patch

from trading_app.bingx import BingXNetworkError
from trading_app.config import ConfigStore
from trading_app.credentials import MemoryCredentialStore
from trading_app.cryptet import SignalLifecycle, SignalReference
from trading_app.cryptet_premium import (
    CryptETAuthError,
    CryptETSessionStatus,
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
from trading_app.service import (
    TerminalService,
    TerminalServiceError,
    _source_client_id,
)
from trading_app.storage import AuditStore


class _Market:
    def __init__(self, futures: str = "100", spot: str = "101") -> None:
        self.futures = Decimal(futures)
        self.spot = Decimal(spot)
        self.futures_calls = []
        self.spot_calls = []
        self.on_futures = None

    def futures_mark_price(self, symbol: str) -> Decimal:
        self.futures_calls.append(symbol)
        if self.on_futures is not None:
            callback, self.on_futures = self.on_futures, None
            callback()
        return self.futures

    def spot_price(self, symbol: str) -> Decimal:
        self.spot_calls.append(symbol)
        return self.spot


class _FakeBingX:
    environment = "prod-vst"

    def __init__(self) -> None:
        self.positions = []
        self.open_orders = []
        self.income = []
        self.created_orders = []
        self.leverage_calls = []
        self.cancel_one_calls = []
        self.cancel_all_calls = []
        self.close_calls = []
        self.close_by_id_calls = []
        self.remove_position_on_close_by_id = False
        self.cancel_response = {"success": [], "failed": []}
        self.spot_cancel_response = {"orders": []}
        self.create_error = None
        self.hedge_mode = False
        self.validation_callback = None
        self.query_result = {
            "status": "CANCELED",
            "executedQty": "0",
            "orderID": "90071992547409931",
        }
        self.fills = []

    def validate_credentials(self):
        if self.validation_callback is not None:
            callback, self.validation_callback = self.validation_callback, None
            callback()
        return {
            "enableReading": True,
            "enableSpotAndMarginTrading": True,
            "enableFutures": True,
            "enableWithdrawals": False,
        }

    def list_income(self, **_kwargs):
        return list(self.income)

    def list_positions(self, symbol=None):
        if symbol is None:
            return list(self.positions)
        normalized = symbol.replace("-", "")
        return [
            item
            for item in self.positions
            if str(item.get("symbol", "")).replace("-", "") == normalized
        ]

    def list_open_orders(self, symbol=None, *, market="futures", order_type=None):
        self.last_open_orders_market = market
        if symbol is None:
            return list(self.open_orders)
        normalized = symbol.replace("-", "")
        return [
            item
            for item in self.open_orders
            if str(item.get("symbol", "")).replace("-", "") == normalized
        ]

    def query_position_mode(self):
        return self.hedge_mode

    def set_leverage(self, symbol, leverage, *, side="BOTH"):
        self.leverage_calls.append((symbol, leverage, side))
        return {"ok": True}

    def create_futures_order(self, *args, **kwargs):
        self.created_orders.append((args, kwargs))
        if self.create_error is not None:
            raise self.create_error
        return {"orderID": "90071992547409931"}

    def query_futures_order(
        self, _symbol, *, order_id=None, client_order_id=None
    ):
        return dict(self.query_result)

    def list_futures_fills(self, _symbol, **_kwargs):
        return list(self.fills)

    def cancel_all_orders(self, symbol=None, *, market="futures", order_type=None):
        self.cancel_all_calls.append((symbol, market, order_type))
        return (
            self.spot_cancel_response
            if market == "spot"
            else self.cancel_response
        )

    def cancel_futures_order(self, symbol, *, order_id=None, client_order_id=None):
        self.cancel_one_calls.append((symbol, order_id, client_order_id))
        return {"orderID": "cancelled"}

    def close_position(self, position, *, hedge_mode=None):
        self.close_calls.append((position, hedge_mode))
        return {"orderID": "close"}

    def close_position_by_id(self, position_id):
        self.close_by_id_calls.append(position_id)
        if self.remove_position_on_close_by_id:
            self.positions = [
                item
                for item in self.positions
                if str(item.get("positionId") or "") != str(position_id)
            ]
        return {"positionId": position_id}


def _active_signal(
    *,
    pair: str = "BTCUSDT",
    source_id: str = "https://cryptet.com/ru/signals/one/btc_usdt/1",
    valid_from=None,
) -> Signal:
    now = utc_now()
    return Signal(
        pair=pair,
        side=Side.LONG,
        entry=Decimal("100"),
        tp=Decimal("110"),
        sl=Decimal("90"),
        valid_from=valid_from or now - timedelta(seconds=5),
        close_at=now + timedelta(minutes=10),
        source_id=source_id,
    )


class TerminalServiceSafetyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        directory = Path(self.temporary.name)
        self.config_store = ConfigStore(directory / "config.json")
        self.audit_store = AuditStore(directory / "audit.sqlite3")
        self.cryptet_store = MemoryCredentialStore()
        self.bingx_stores = {
            mode: MemoryCredentialStore() for mode in ("paper", "testnet", "live")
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

    def _record_signal(self, signal: Signal) -> None:
        self.audit_store.add_signal(
            signal.source_id,
            signal.pair,
            signal.to_dict(),
            status="received",
        )

    def _enable_paper_automation(self, service: TerminalService) -> None:
        self.cryptet_store.set_credentials("premium-user", "premium-password")
        service.start_automation()

    def _configure_testnet_credentials(self) -> None:
        self.cryptet_store.set_credentials("premium-user", "premium-password")
        self.bingx_stores["testnet"].set_credentials("api-key", "api-secret")

    def test_paper_signal_passes_risk_pipeline_without_exchange_client(self) -> None:
        service = self._service()
        self._enable_paper_automation(service)
        signal = _active_signal()
        self._record_signal(signal)

        service._execute_signal(signal, service.get_config())

        stored = self.audit_store.list_signals()[0]
        self.assertEqual(stored["status"], "submitted")
        self.assertIsNone(stored["error"])
        self.assertEqual(len(service.orders()), 1)
        self.assertEqual(len(service.positions()), 1)
        self.assertEqual(self.market.futures_calls, ["BTCUSDT"])

    def test_slippage_guard_rejects_before_any_paper_order(self) -> None:
        self.market.futures = Decimal("101")
        service = self._service()
        signal = _active_signal()
        self._record_signal(signal)

        service._execute_signal(signal, service.get_config())

        stored = self.audit_store.list_signals()[0]
        self.assertEqual(stored["status"], "rejected")
        self.assertIn("Отклонение цены", stored["error"])
        self.assertEqual(service.orders(), [])
        self.assertEqual(service.positions(), [])

    def test_disabled_pair_rejects_without_price_lookup(self) -> None:
        config = AppConfig(pairs={"BTCUSDT": PairConfig(enabled=False)})
        service = self._service(config)
        signal = _active_signal()
        self._record_signal(signal)

        service._execute_signal(signal, service.get_config())

        stored = self.audit_store.list_signals()[0]
        self.assertEqual(stored["status"], "rejected")
        self.assertIn("Пара отключена", stored["error"])
        self.assertEqual(self.market.futures_calls, [])

    def test_stale_signal_rejects_without_price_lookup(self) -> None:
        service = self._service()
        signal = _active_signal(valid_from=utc_now() - timedelta(minutes=4))
        self._record_signal(signal)

        service._execute_signal(signal, service.get_config())

        stored = self.audit_store.list_signals()[0]
        self.assertEqual(stored["status"], "rejected")
        self.assertIn("Сигнал устарел", stored["error"])
        self.assertEqual(self.market.futures_calls, [])

    def test_daily_loss_guard_blocks_next_signal(self) -> None:
        risk = RiskConfig(max_daily_loss_usdt=Decimal("5"))
        config = AppConfig(
            pairs={"BTCUSDT": PairConfig(), "ETHUSDT": PairConfig()},
            risk=risk,
        )
        service = self._service(config)
        now = utc_now()
        losing = Signal(
            pair="BTCUSDT",
            side=Side.LONG,
            entry=Decimal("100"),
            tp=Decimal("110"),
            sl=Decimal("90"),
            valid_from=now - timedelta(minutes=1),
            close_at=now + timedelta(minutes=10),
            source_id="closed-loss",
        )
        self.paper.submit_signal(losing, quantity="1", at=now - timedelta(seconds=5))
        self.paper.update_price("BTCUSDT", "100", at=now - timedelta(seconds=4))
        self.paper.update_price("BTCUSDT", "90", at=now - timedelta(seconds=3))
        next_signal = _active_signal(
            pair="ETHUSDT",
            source_id="https://cryptet.com/ru/signals/one/eth_usdt/2",
        )
        self._record_signal(next_signal)

        service._execute_signal(next_signal, service.get_config())

        stored = self.audit_store.list_signals()[0]
        self.assertEqual(stored["status"], "rejected")
        self.assertIn("лимит дневного убытка", stored["error"])
        self.assertEqual(self.market.futures_calls, [])

    def test_paper_open_position_counts_toward_total_exposure(self) -> None:
        config = AppConfig(
            global_order_usdt=Decimal("60"),
            pairs={"BTCUSDT": PairConfig(), "ETHUSDT": PairConfig()},
            risk=RiskConfig(
                max_position_usdt=Decimal("100"),
                max_total_exposure_usdt=Decimal("100"),
            ),
        )
        service = self._service(config)
        self._enable_paper_automation(service)
        first = _active_signal()
        second = _active_signal(
            pair="ETHUSDT",
            source_id="https://cryptet.com/ru/signals/one/eth_usdt/2",
        )
        self._record_signal(first)
        self._record_signal(second)

        service._execute_signal(first, service.get_config())
        service._execute_signal(second, service.get_config())

        signals = {item["source_id"]: item for item in self.audit_store.list_signals()}
        self.assertEqual(signals[first.source_id]["status"], "submitted")
        self.assertEqual(signals[second.source_id]["status"], "rejected")
        self.assertIn("общей экспозиции", signals[second.source_id]["error"])
        self.assertEqual(self.market.futures_calls, ["BTCUSDT"])

    def test_automation_defaults_off_and_starts_on_public_source_in_paper(
        self,
    ) -> None:
        # Paper обкатывается на бесплатных сигналах: подписка CryptET Premium
        # для запуска не нужна, автоторговля всё равно выключена по умолчанию.
        service = self._service()
        self.assertFalse(service.status()["automation"]["enabled"])

        service.start_automation()
        self.assertTrue(service.status()["automation"]["enabled"])

        started = [
            item
            for item in self.audit_store.list_events()
            if item["kind"] == "automation"
        ][0]
        self.assertIn("публичный источник", started["message"])

    def test_paper_automation_reports_premium_source_when_configured(self) -> None:
        service = self._service()
        self.cryptet_store.set_credentials("premium-user", "premium-password")

        service.start_automation()
        self.assertTrue(service.status()["automation"]["enabled"])

        started = [
            item
            for item in self.audit_store.list_events()
            if item["kind"] == "automation"
        ][0]
        self.assertIn("вход проверится при опросе", started["message"])

    def test_live_automation_still_requires_premium_account(self) -> None:
        # Реальные деньги остаются на прежнем контракте: без Premium не стартуем.
        service = self._service(AppConfig(mode=TradingMode.LIVE))
        self.bingx_stores["live"].set_credentials("api-key", "api-secret")

        with self.assertRaisesRegex(TerminalServiceError, "CryptET Premium"):
            service.start_automation("LIVE")
        self.assertFalse(service.status()["automation"]["enabled"])

    def test_live_automation_requires_exact_confirmation_and_both_keys(self) -> None:
        service = self._service(AppConfig(mode=TradingMode.LIVE))
        self.cryptet_store.set_credentials("premium-user", "premium-password")
        self.bingx_stores["live"].set_credentials("api-key", "api-secret")

        with self.assertRaisesRegex(TerminalServiceError, "LIVE"):
            service.start_automation("live")
        self.assertFalse(service.status()["automation"]["enabled"])

        class ReadOnlyValidationClient:
            environment = "prod-live"

            @staticmethod
            def validate_credentials():
                return {
                    "enableReading": True,
                    "enableFutures": True,
                    "enableWithdrawals": False,
                }

        # Starting non-paper automation intentionally performs a real read-only
        # key check and a fresh CryptET login.  Replace both network clients in
        # this unit test.
        premium_session = MagicMock()
        premium_session.authenticate.return_value = CryptETSessionStatus(
            authenticated=True,
            premium=None,
            message="Вход выполнен",
        )
        with (
            patch.object(
                service, "_exchange_client", return_value=ReadOnlyValidationClient()
            ),
            patch(
                "trading_app.service.CryptETPremiumSession",
                return_value=premium_session,
            ),
        ):
            service.start_automation("LIVE")
        self.assertTrue(service.status()["automation"]["enabled"])
        premium_session.authenticate.assert_called_once_with()

    def test_live_source_failure_invalidates_parallel_start(self) -> None:
        service = self._service(AppConfig(mode=TradingMode.LIVE))
        self.cryptet_store.set_credentials("premium-user", "premium-password")
        self.bingx_stores["live"].set_credentials("api-key", "api-secret")
        validation_started = threading.Event()
        allow_validation_to_finish = threading.Event()
        fake_exchange = _FakeBingX()

        def pause_bingx_validation() -> None:
            validation_started.set()
            allow_validation_to_finish.wait()

        fake_exchange.validation_callback = pause_bingx_validation
        premium_session = MagicMock()
        premium_session.authenticate.return_value = CryptETSessionStatus(
            authenticated=True,
            premium=None,
            message="Вход выполнен",
        )
        start_errors = []

        def start_live() -> None:
            try:
                service.start_automation("LIVE")
            except Exception as error:
                start_errors.append(error)

        with (
            patch.object(service, "_exchange_client", return_value=fake_exchange),
            patch(
                "trading_app.service.CryptETPremiumSession",
                return_value=premium_session,
            ),
        ):
            start_thread = threading.Thread(target=start_live)
            start_thread.start()
            try:
                self.assertTrue(validation_started.wait(timeout=2))
                service._fail_closed_live_source(
                    CryptETAuthError("Сессия CryptET истекла")
                )
            finally:
                allow_validation_to_finish.set()
                start_thread.join(timeout=2)

        self.assertFalse(start_thread.is_alive())
        self.assertEqual(len(start_errors), 1)
        self.assertIsInstance(start_errors[0], TerminalServiceError)
        self.assertIn("изменилось во время проверки", str(start_errors[0]))
        self.assertFalse(service.status()["automation"]["enabled"])

    def test_live_invalid_premium_login_never_arms_or_uses_public_source(
        self,
    ) -> None:
        service = self._service(AppConfig(mode=TradingMode.LIVE))
        self.cryptet_store.set_credentials("premium-user", "wrong-password")
        self.bingx_stores["live"].set_credentials("api-key", "api-secret")
        fake_exchange = _FakeBingX()
        public_source = MagicMock()
        premium_session = MagicMock()
        premium_session.authenticate.side_effect = CryptETAuthError(
            "CryptET не принял логин или пароль"
        )

        with (
            patch.object(service, "_exchange_client", return_value=fake_exchange),
            patch(
                "trading_app.service.CryptETPremiumSession",
                return_value=premium_session,
            ),
            patch("trading_app.service.CryptETClient", return_value=public_source),
        ):
            with self.assertRaisesRegex(TerminalServiceError, "проверить вход"):
                service.start_automation("LIVE")

        self.assertFalse(service.status()["automation"]["enabled"])
        public_source.discover_references.assert_not_called()
        self.assertEqual(fake_exchange.created_orders, [])

    def test_live_expired_premium_session_disables_copy_without_public_fallback(
        self,
    ) -> None:
        service = self._service(AppConfig(mode=TradingMode.LIVE))
        self.cryptet_store.set_credentials("premium-user", "premium-password")
        self.bingx_stores["live"].set_credentials("api-key", "api-secret")
        self.audit_store.set_copy_arm(
            "BTCUSDT",
            enabled=True,
            armed_after=(utc_now() - timedelta(minutes=5)).isoformat(),
            baseline_source_id="old-live-signal",
        )
        signal = _active_signal()
        reference = SignalReference(
            url=signal.source_id,
            source_id=signal.source_id,
            published_at=signal.valid_from,
        )
        public_source = MagicMock()
        public_source.discover_references.return_value = [reference]
        public_source.fetch_signal.return_value = signal
        fake_exchange = _FakeBingX()
        due = Signal(
            pair="ETHUSDT",
            side=Side.LONG,
            entry=Decimal("100"),
            tp=Decimal("110"),
            sl=Decimal("90"),
            valid_from=utc_now() - timedelta(minutes=2),
            close_at=utc_now() - timedelta(minutes=1),
            source_id="live-deadline-during-source-failure",
        )
        # The terminal owns a four-hour deadline from trusted receipt time;
        # provider ``close_at`` is no longer the execution clock.
        with patch("trading_app.storage.datetime", wraps=datetime) as clock:
            clock.now.return_value = utc_now() - timedelta(
                hours=4, minutes=1
            )
            self.audit_store.add_signal(
                due.source_id,
                due.pair,
                due.to_dict(),
                status="submitted",
            )
        self.audit_store.update_signal_execution(
            due.source_id,
            execution_mode="live",
            client_order_id="ct_live_deadline",
        )
        tracked = Signal(
            pair="SOLUSDT",
            side=Side.LONG,
            entry=Decimal("100"),
            tp=Decimal("110"),
            sl=Decimal("90"),
            valid_from=utc_now() - timedelta(minutes=1),
            close_at=utc_now() + timedelta(minutes=10),
            source_id="live-lifecycle-during-source-failure",
        )
        self.audit_store.add_signal(
            tracked.source_id,
            tracked.pair,
            tracked.to_dict(),
            status="submitted",
        )
        self.audit_store.update_signal_execution(
            tracked.source_id,
            execution_mode="live",
            client_order_id="ct_live_lifecycle",
        )
        public_source.fetch_signal_lifecycle.return_value = SignalLifecycle(
            source_id=tracked.source_id,
            source_url=tracked.source_id,
            state="active",
            pair=tracked.pair,
        )
        premium_session = MagicMock()
        premium_session.authenticate.return_value = CryptETSessionStatus(
            authenticated=True,
            premium=None,
            message="Вход выполнен",
        )
        premium_session.get_html.side_effect = CryptETAuthError(
            "Сессия CryptET истекла"
        )

        with (
            patch.object(service, "_exchange_client", return_value=fake_exchange),
            patch(
                "trading_app.service.CryptETPremiumSession",
                return_value=premium_session,
            ),
            patch("trading_app.service.CryptETClient", return_value=public_source),
        ):
            service.start_automation("LIVE")
            self.assertTrue(service.status()["automation"]["enabled"])
            service.poll_once()

        status = service.status()
        self.assertFalse(status["automation"]["enabled"])
        self.assertEqual(status["source"]["state"], "error")
        self.assertIsNone(status["source"]["premium"])
        public_source.discover_references.assert_not_called()
        public_source.fetch_signal.assert_not_called()
        public_source.fetch_signal_lifecycle.assert_called_once_with(
            tracked.source_id
        )
        self.assertEqual(fake_exchange.created_orders, [])
        self.assertEqual(
            fake_exchange.cancel_one_calls,
            [("ETHUSDT", None, "ct_live_deadline")],
        )
        self.assertEqual(
            [
                item["source_id"]
                for item in self.audit_store.list_signals_by_status("expired")
            ],
            [due.source_id],
        )
        self.assertFalse(
            any(
                item["source_id"] == signal.source_id
                for item in self.audit_store.list_signals()
            )
        )
        self.assertTrue(
            any(
                event["kind"] == "automation"
                and "Live выключена" in event["message"]
                for event in self.audit_store.list_events()
            )
        )

    def test_testnet_without_premium_still_copies_from_public_source(self) -> None:
        service = self._service(AppConfig(mode=TradingMode.TESTNET))
        self.bingx_stores["testnet"].set_credentials("api-key", "api-secret")
        self.audit_store.set_copy_arm(
            "BTCUSDT",
            enabled=True,
            armed_after=(utc_now() - timedelta(minutes=5)).isoformat(),
            baseline_source_id="old-testnet-signal",
        )
        signal = _active_signal()
        reference = SignalReference(
            url=signal.source_id,
            source_id=signal.source_id,
            published_at=signal.valid_from,
        )
        public_source = MagicMock()
        public_source.discover_references.return_value = [reference]
        public_source.fetch_signal.return_value = signal
        public_source.fetch_signal_lifecycle.return_value = SignalLifecycle(
            source_id=signal.source_id,
            source_url=signal.source_id,
            state="active",
            pair=signal.pair,
        )
        fake_exchange = _FakeBingX()

        with (
            patch.object(service, "_exchange_client", return_value=fake_exchange),
            patch("trading_app.service.CryptETClient", return_value=public_source),
        ):
            service.start_automation()
            service.poll_once()

        public_source.discover_references.assert_called_once_with(limit=50)
        self.assertTrue(service.status()["automation"]["enabled"])
        self.assertFalse(service.status()["source"]["premium"])
        self.assertEqual(len(fake_exchange.created_orders), 1)
        self.assertEqual(self.audit_store.list_signals()[0]["status"], "submitted")

    def test_start_does_not_override_kill_during_credential_validation(self) -> None:
        service = self._service(AppConfig(mode=TradingMode.TESTNET))
        fake = _FakeBingX()
        self._configure_testnet_credentials()
        fake.validation_callback = lambda: service.kill_switch(
            cancel_orders=False, close_positions=False
        )

        with patch.object(service, "_exchange_client", return_value=fake):
            with self.assertRaisesRegex(TerminalServiceError, "[Сс]остояние.*изменилось"):
                service.start_automation()

        automation = service.status()["automation"]
        self.assertFalse(automation["enabled"])
        self.assertTrue(automation["kill_switch"])

    def test_live_validation_rejects_withdrawal_enabled_key(self) -> None:
        service = self._service(AppConfig(mode=TradingMode.LIVE))
        self.bingx_stores["live"].set_credentials("api-key", "api-secret")

        class WithdrawalEnabledClient:
            environment = "prod-live"

            @staticmethod
            def validate_credentials():
                return {
                    "enableReading": True,
                    "enableFutures": True,
                    "enableWithdrawals": True,
                }

        with patch.object(
            service, "_exchange_client", return_value=WithdrawalEnabledClient()
        ):
            with self.assertRaisesRegex(TerminalServiceError, "вывода средств"):
                service.validate_bingx_credentials()

    def test_paper_kill_switch_closes_position_and_disables_automation(self) -> None:
        service = self._service()
        self.cryptet_store.set_credentials("premium-user", "premium-password")
        service.start_automation()
        signal = _active_signal()
        self._record_signal(signal)
        service._execute_signal(signal, service.get_config())

        result = service.kill_switch(cancel_orders=True, close_positions=True)

        self.assertEqual(result, {"cancelled": 0, "closed": 1})
        self.assertEqual(service.positions(), [])
        status = service.status()["automation"]
        self.assertFalse(status["enabled"])
        self.assertTrue(status["kill_switch"])

    def test_mode_change_requires_full_kill_of_current_reservations(self) -> None:
        service = self._service()
        self._enable_paper_automation(service)
        signal = _active_signal()
        self._record_signal(signal)
        service._execute_signal(signal, service.get_config())

        with self.assertRaisesRegex(TerminalServiceError, "Перед сменой режима"):
            service.update_config(AppConfig(mode=TradingMode.TESTNET))

        service.kill_switch(cancel_orders=True, close_positions=True)
        saved = service.update_config(AppConfig(mode=TradingMode.TESTNET))

        self.assertIs(saved.mode, TradingMode.TESTNET)
        closed = self.audit_store.list_signals_by_status("closed")
        self.assertEqual([item["source_id"] for item in closed], [signal.source_id])
        self.assertEqual(closed[0]["closure_reason"], "operator")

    def test_paper_manual_spot_order_never_builds_bingx_client(self) -> None:
        service = self._service()

        result = service.place_spot_order(
            symbol="BTCUSDT",
            side="buy",
            order_type="market",
            qty=0.01,
            price=None,
            confirmation=None,
        )

        self.assertEqual(result["status"], "filled")
        self.assertEqual(result["market_type"], "spot")
        self.assertEqual(self.market.spot_calls, ["BTCUSDT"])
        self.assertFalse(self.bingx_stores["paper"].has_credentials())

    def test_source_client_ids_are_stable_short_and_collision_resistant(self) -> None:
        first_source = "https://cryptet.com/ru/signals/one/btc_usdt/123456"
        second_source = "https://cryptet.com/ru/signals/one/eth_usdt/123456"

        first = _source_client_id(first_source)
        second = _source_client_id(second_source)

        self.assertEqual(first, _source_client_id(first_source))
        self.assertNotEqual(first, second)
        self.assertTrue(first.startswith("ct_"))
        self.assertLessEqual(len(first), 40)

    def test_submitted_reservation_blocks_exposure_before_cache_refresh(self) -> None:
        config = AppConfig(
            mode=TradingMode.TESTNET,
            global_order_usdt=Decimal("60"),
            pairs={"BTCUSDT": PairConfig(), "ETHUSDT": PairConfig()},
            risk=RiskConfig(
                max_position_usdt=Decimal("100"),
                max_total_exposure_usdt=Decimal("100"),
            ),
        )
        service = self._service(config)
        fake = _FakeBingX()
        self._configure_testnet_credentials()
        first = _active_signal()
        second = _active_signal(
            pair="ETHUSDT",
            source_id="https://cryptet.com/ru/signals/one/eth_usdt/2",
        )
        self._record_signal(first)
        self._record_signal(second)

        with patch.object(service, "_exchange_client", return_value=fake):
            service.start_automation()
            service._execute_signal(first, service.get_config())
            # The fake exchange deliberately exposes no open order yet.  The
            # durable local reservation alone must block excess exposure.
            service._execute_signal(second, service.get_config())

        signals = {item["source_id"]: item for item in self.audit_store.list_signals()}
        self.assertEqual(signals[first.source_id]["status"], "submitted")
        self.assertEqual(
            Decimal(signals[first.source_id]["reserved_notional"]), Decimal("60")
        )
        self.assertEqual(
            signals[first.source_id]["exchange_order_id"], "90071992547409931"
        )
        self.assertEqual(signals[second.source_id]["status"], "rejected")
        self.assertIn("общей экспозиции", signals[second.source_id]["error"])
        self.assertEqual(len(fake.created_orders), 1)

    def test_ambiguous_network_result_keeps_reservation_and_blocks_pair(self) -> None:
        service = self._service(AppConfig(mode=TradingMode.TESTNET))
        fake = _FakeBingX()
        fake.create_error = BingXNetworkError("simulated lost response")
        self._configure_testnet_credentials()
        first = _active_signal()
        second = _active_signal(
            source_id="https://cryptet.com/ru/signals/one/btc_usdt/2"
        )
        self._record_signal(first)
        self._record_signal(second)

        with patch.object(service, "_exchange_client", return_value=fake):
            service.start_automation()
            service._execute_signal(first, service.get_config())
            service._execute_signal(second, service.get_config())

        signals = {item["source_id"]: item for item in self.audit_store.list_signals()}
        self.assertEqual(signals[first.source_id]["status"], "uncertain")
        self.assertEqual(
            Decimal(signals[first.source_id]["reserved_notional"]), Decimal("25")
        )
        self.assertTrue(signals[first.source_id]["client_order_id"].startswith("ct_"))
        self.assertEqual(signals[second.source_id]["status"], "rejected")
        self.assertIn("активная резервация", signals[second.source_id]["error"])
        self.assertEqual(len(fake.created_orders), 1)
        self.assertEqual(self.audit_store.list_events()[0]["kind"], "risk_reject")
        self.assertTrue(
            any(event["kind"] == "order_uncertain" for event in self.audit_store.list_events())
        )

    def test_kill_between_price_check_and_submit_prevents_paper_order(self) -> None:
        service = self._service()
        self._enable_paper_automation(service)
        signal = _active_signal()
        self._record_signal(signal)
        self.market.on_futures = lambda: service.kill_switch(
            cancel_orders=False, close_positions=False
        )

        service._execute_signal(signal, service.get_config())

        stored = self.audit_store.list_signals()[0]
        self.assertEqual(stored["status"], "rejected")
        self.assertIn("остановлена до отправки", stored["error"])
        self.assertEqual(service.orders(), [])
        self.assertTrue(service.status()["automation"]["kill_switch"])

    def test_partial_bingx_kill_still_closes_positions_and_reports_failure(self) -> None:
        service = self._service(AppConfig(mode=TradingMode.TESTNET))
        fake = _FakeBingX()
        fake.cancel_response = {
            "success": [{"orderID": "1"}],
            "failed": [{"orderID": "2", "code": 109400}],
        }
        fake.positions = [
            {
                "symbol": "BTC-USDT",
                "positionSide": "BOTH",
                "positionAmt": "1",
                "availableAmt": "1",
            }
        ]
        self._configure_testnet_credentials()

        with patch.object(service, "_exchange_client", return_value=fake):
            with self.assertRaisesRegex(TerminalServiceError, "частично"):
                service.kill_switch(cancel_orders=True, close_positions=True)

        self.assertEqual(
            fake.cancel_all_calls,
            [(None, "futures", None), (None, "spot", None)],
        )
        self.assertEqual(len(fake.close_calls), 1)
        event = self.audit_store.list_events()[0]
        self.assertEqual(event["kind"], "kill_switch")
        self.assertEqual(event["details"]["cancelled"], 1)
        self.assertEqual(event["details"]["closed"], 1)
        self.assertEqual(event["details"]["failed_operations"], 2)
        self.assertTrue(service.status()["automation"]["kill_switch"])

    def test_deadline_uses_unbounded_history_and_exact_client_order_cancel(self) -> None:
        service = self._service(AppConfig(mode=TradingMode.TESTNET))
        fake = _FakeBingX()
        now = utc_now()
        due = Signal(
            pair="BTCUSDT",
            side=Side.LONG,
            entry=Decimal("100"),
            tp=Decimal("110"),
            sl=Decimal("90"),
            valid_from=now - timedelta(minutes=2),
            close_at=now - timedelta(minutes=1),
            source_id="old-due-signal",
        )
        with patch("trading_app.storage.datetime", wraps=datetime) as clock:
            clock.now.return_value = now - timedelta(hours=4, minutes=1)
            self.audit_store.add_signal(
                due.source_id, due.pair, due.to_dict(), status="submitted"
            )
        self.audit_store.update_signal_execution(
            due.source_id,
            reserved_notional="25",
            execution_mode="testnet",
            client_order_id="ct_exact_deadline",
        )
        # More than the old display window of 200 newer records must not hide
        # the oldest provider deadline.
        future = (now + timedelta(hours=1)).isoformat()
        for index in range(205):
            self.audit_store.add_signal(
                f"future-{index}",
                "ETHUSDT",
                {
                    "side": "long",
                    "close_at": future,
                    "execution_mode": "testnet",
                },
                status="submitted",
            )

        with patch.object(service, "_exchange_client", return_value=fake):
            service._enforce_deadlines(service.get_config())

        self.assertEqual(
            fake.cancel_one_calls,
            [("BTCUSDT", None, "ct_exact_deadline")],
        )
        self.assertEqual(fake.cancel_all_calls, [])
        stored = {
            item["source_id"]: item
            for item in self.audit_store.list_signals_by_status("expired")
        }
        self.assertEqual(stored[due.source_id]["status"], "expired")

    def test_deadline_closes_only_persisted_position_id(self) -> None:
        service = self._service(AppConfig(mode=TradingMode.TESTNET))
        fake = _FakeBingX()
        fake.remove_position_on_close_by_id = True
        fake.positions = [
            {
                "positionId": "robot-position",
                "symbol": "BTC-USDT",
                "positionSide": "LONG",
                "positionAmt": "1",
                "availableAmt": "1",
            },
            {
                "positionId": "unrelated-position",
                "symbol": "BTC-USDT",
                "positionSide": "LONG",
                "positionAmt": "2",
                "availableAmt": "2",
            },
        ]
        now = utc_now()
        due = Signal(
            pair="BTCUSDT",
            side=Side.LONG,
            entry=Decimal("100"),
            tp=Decimal("110"),
            sl=Decimal("90"),
            valid_from=now - timedelta(minutes=2),
            close_at=now - timedelta(minutes=1),
            source_id="position-deadline",
        )
        with patch("trading_app.storage.datetime", wraps=datetime) as clock:
            clock.now.return_value = now - timedelta(hours=4, minutes=1)
            self.audit_store.add_signal(
                due.source_id, due.pair, due.to_dict(), status="submitted"
            )
        self.audit_store.update_signal_execution(
            due.source_id,
            execution_mode="testnet",
            client_order_id="ct_position_deadline",
            position_id="robot-position",
        )

        with patch.object(service, "_exchange_client", return_value=fake):
            service._enforce_deadlines(service.get_config())

        self.assertEqual(fake.close_by_id_calls, ["robot-position"])
        self.assertEqual(fake.close_calls, [])
        self.assertEqual(
            [item["positionId"] for item in fake.positions],
            ["unrelated-position"],
        )
        self.assertEqual(
            self.audit_store.list_signals_by_status("expired")[0]["source_id"],
            due.source_id,
        )

    def test_deadline_remains_outstanding_until_bingx_confirms_position_gone(
        self,
    ) -> None:
        service = self._service(AppConfig(mode=TradingMode.TESTNET))
        fake = _FakeBingX()
        fake.positions = [
            {
                "positionId": "still-open-position",
                "symbol": "BTC-USDT",
                "positionSide": "LONG",
                "positionAmt": "1",
                "availableAmt": "1",
            }
        ]
        now = utc_now()
        due = Signal(
            pair="BTCUSDT",
            side=Side.LONG,
            entry=Decimal("100"),
            tp=Decimal("110"),
            sl=Decimal("90"),
            valid_from=now - timedelta(minutes=2),
            close_at=now - timedelta(minutes=1),
            source_id="position-close-not-yet-confirmed",
        )
        with patch("trading_app.storage.datetime", wraps=datetime) as clock:
            clock.now.return_value = now - timedelta(hours=4, minutes=1)
            self.audit_store.add_signal(
                due.source_id, due.pair, due.to_dict(), status="submitted"
            )
        self.audit_store.update_signal_execution(
            due.source_id,
            execution_mode="testnet",
            client_order_id="ct_still_open",
            position_id="still-open-position",
        )

        with patch.object(service, "_exchange_client", return_value=fake):
            service._enforce_deadlines(service.get_config())

        self.assertEqual(fake.close_by_id_calls, ["still-open-position"])
        self.assertEqual(
            [item["positionId"] for item in fake.positions],
            ["still-open-position"],
        )
        stored = self.audit_store.get_signal(due.source_id)
        self.assertIsNotNone(stored)
        self.assertEqual(stored["status"], "submitted")
        self.assertIsNone(stored.get("closure_reason"))
        settlement_events = [
            item
            for item in self.audit_store.list_events()
            if item["kind"] == "signal_settlement"
        ]
        self.assertEqual(len(settlement_events), 1)

    def test_deadline_never_mutates_cross_environment_or_unknown_record(self) -> None:
        service = self._service(AppConfig(mode=TradingMode.TESTNET))
        fake = _FakeBingX()
        now = utc_now()
        close_at = (now - timedelta(minutes=1)).isoformat()
        for source_id, execution_mode in (
            ("paper-due", "paper"),
            ("unknown-due", None),
        ):
            payload = {
                "side": "long",
                "close_at": close_at,
            }
            if execution_mode is not None:
                payload["execution_mode"] = execution_mode
            self.audit_store.add_signal(
                source_id,
                "BTCUSDT",
                payload,
                status="submitted",
            )

        with patch.object(service, "_exchange_client", return_value=fake):
            service._enforce_deadlines(service.get_config())

        self.assertEqual(fake.cancel_one_calls, [])
        self.assertEqual(fake.cancel_all_calls, [])
        self.assertEqual(fake.close_calls, [])
        self.assertEqual(fake.close_by_id_calls, [])
        self.assertEqual(
            {item["source_id"] for item in self.audit_store.list_signals_by_status("submitted")},
            {"paper-due", "unknown-due"},
        )


if __name__ == "__main__":
    unittest.main()
