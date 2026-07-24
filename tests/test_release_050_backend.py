import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from trading_app.bingx import BingXAPIError, BingXNetworkError
from trading_app.config import ConfigStore
from trading_app.credentials import MemoryCredentialStore
from trading_app.models import AppConfig, TradingMode
from trading_app.paper import PaperBroker
from trading_app.service import TerminalService, TerminalServiceError
from trading_app.storage import AuditStore


class _Market:
    def futures_mark_price(self, _symbol: str) -> Decimal:
        return Decimal("100")

    def spot_price(self, _symbol: str) -> Decimal:
        return Decimal("100")


class _AccountBingX:
    environment = "prod-vst"

    def __init__(self) -> None:
        self.open_orders = [
            {"orderId": "101", "symbol": "BTC-USDT", "status": "NEW"}
        ]
        self.spot_open_orders = []
        self.positions = [
            {
                "positionId": "202",
                "symbol": "BTC-USDT",
                "positionAmt": "0.5",
                "positionSide": "LONG",
            }
        ]
        self.cancel_futures_calls = []
        self.cancel_spot_calls = []
        self.close_calls = []
        self.spot_create_calls = []
        self.spot_create_error = None
        self.spot_query_error = None
        self.include_overview = True

    def list_account_asset_overview(self):
        if not self.include_overview:
            return []
        return [
            {"accountType": "spot", "usdtBalance": "50"},
            {"accountType": "USDTMPerp", "usdtBalance": "110"},
        ]

    def list_spot_balances(self):
        return [{"asset": "USDT", "free": "20", "locked": "5"}]

    def list_futures_balances(self):
        return [
            {
                "asset": "USDT",
                "balance": "100",
                "equity": "110",
                "unrealizedProfit": "10",
                "availableMargin": "80",
                "usedMargin": "30",
            }
        ]

    def list_open_orders(self, symbol=None, *, market="futures", order_type=None):
        source = self.spot_open_orders if market == "spot" else self.open_orders
        normalized = None if symbol is None else symbol.replace("-", "")
        return [
            item
            for item in source
            if normalized is None
            or str(item["symbol"]).replace("-", "") == normalized
        ]

    def cancel_futures_order(self, symbol, *, order_id=None, client_order_id=None):
        self.cancel_futures_calls.append((symbol, order_id, client_order_id))
        return {"orderId": order_id, "status": "CANCELED"}

    def cancel_spot_order(self, symbol, *, order_id=None, client_order_id=None):
        self.cancel_spot_calls.append((symbol, order_id, client_order_id))
        return {"orderId": order_id, "status": "CANCELED"}

    def list_positions(self, symbol=None):
        normalized = None if symbol is None else symbol.replace("-", "")
        return [
            item
            for item in self.positions
            if normalized is None
            or str(item["symbol"]).replace("-", "") == normalized
        ]

    def close_position_by_id(self, position_id):
        self.close_calls.append(position_id)
        return {"positionId": position_id}

    def validate_credentials(self):
        return {
            "enableReading": True,
            "enableSpotAndMarginTrading": True,
            "enableFutures": True,
            "enableWithdrawals": False,
        }

    def create_spot_order(self, *args, **kwargs):
        self.spot_create_calls.append((args, kwargs))
        if self.spot_create_error is not None:
            raise self.spot_create_error
        return {"orderId": "303"}

    def query_spot_order(self, *args, **kwargs):
        if self.spot_query_error is not None:
            raise self.spot_query_error
        return {"orderId": "303", "status": "NEW"}


class Release050BackendTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        root = Path(self.temporary.name)
        self.config_store = ConfigStore(root / "config.json")
        self.audit_store = AuditStore(root / "audit.sqlite3")
        self.paper = PaperBroker()
        self.stores = {
            mode: MemoryCredentialStore()
            for mode in ("paper", "testnet", "live")
        }

    def tearDown(self) -> None:
        self.audit_store.close()
        self.temporary.cleanup()

    def service(self, mode: TradingMode = TradingMode.PAPER) -> TerminalService:
        self.config_store.save(AppConfig(mode=mode))
        return TerminalService(
            config_store=self.config_store,
            audit_store=self.audit_store,
            cryptet_credentials=MemoryCredentialStore(),
            bingx_store_factory=lambda selected: self.stores[selected],
            public_market=_Market(),
            paper_broker=self.paper,
        )

    def test_paper_summary_uses_equity_and_marks_persisted_account_basis(
        self,
    ) -> None:
        service = self.service()

        summary = service.account_summary()

        self.assertEqual(summary["futures"]["balance"], "10000")
        self.assertEqual(summary["futures"]["equity"], "10000")
        self.assertEqual(summary["total_equity"], "10000")
        self.assertEqual(summary["today_change_percent"], "0")
        self.assertEqual(summary["today_change_basis"], "paper_account_start")
        self.assertTrue(summary["partial"])

    def test_exchange_summary_combines_only_complete_equities(self) -> None:
        service = self.service(TradingMode.TESTNET)
        client = _AccountBingX()
        with patch.object(service, "_exchange_client", return_value=client):
            complete = service.account_summary()
            client.include_overview = False
            partial = service.account_summary()

        self.assertEqual(complete["spot"]["balance"], "25")
        self.assertEqual(complete["spot"]["equity"], "50")
        self.assertEqual(complete["futures"]["equity"], "110")
        self.assertEqual(complete["total_equity"], "160")
        self.assertFalse(complete["partial"])
        self.assertIsNone(complete["today_change_percent"])
        self.assertIsNone(partial["spot"]["equity"])
        self.assertIsNone(partial["total_equity"])
        self.assertTrue(partial["partial"])

    def test_live_cancel_and_close_require_exact_confirmation_before_client(self) -> None:
        service = self.service(TradingMode.LIVE)
        with patch.object(
            service,
            "_exchange_client",
            side_effect=AssertionError("must not create a client"),
        ):
            with self.assertRaisesRegex(TerminalServiceError, "LIVE"):
                service.cancel_order(
                    "101",
                    symbol="BTCUSDT",
                    market="futures",
                    confirmation=None,
                )
            with self.assertRaisesRegex(TerminalServiceError, "LIVE"):
                service.close_position(
                    "202",
                    symbol="BTCUSDT",
                    confirmation="live",
                )

    def test_testnet_cancel_and_close_match_current_resource_by_id_and_symbol(
        self,
    ) -> None:
        service = self.service(TradingMode.TESTNET)
        client = _AccountBingX()
        with patch.object(service, "_exchange_client", return_value=client):
            cancelled = service.cancel_order(
                "101",
                symbol="BTCUSDT",
                market="futures",
                confirmation=None,
            )
            closed = service.close_position(
                "202",
                symbol="BTCUSDT",
                confirmation=None,
            )
            with self.assertRaisesRegex(TerminalServiceError, "не найдена"):
                service.cancel_order(
                    "999",
                    symbol="BTCUSDT",
                    market="futures",
                    confirmation=None,
                )

        self.assertEqual(cancelled["status"], "canceled")
        self.assertEqual(closed["status"], "closed")
        self.assertEqual(client.cancel_futures_calls, [("BTCUSDT", "101", None)])
        self.assertEqual(client.close_calls, ["202"])

    def test_paper_cancel_order_and_close_position_by_exact_id(self) -> None:
        service = self.service()
        limit = service.place_futures_order(
            symbol="BTCUSDT",
            side="Long",
            order_type="Limit",
            margin_usdt=1,
            leverage=2,
            margin_mode="Isolated",
            price=90,
            stop_loss=80,
            take_profit=110,
            confirmation=None,
        )
        cancel_result = service.cancel_order(
            limit["id"],
            symbol="BTCUSDT",
            market="futures",
            confirmation=None,
        )
        market = service.place_futures_order(
            symbol="BTCUSDT",
            side="Long",
            order_type="Market",
            margin_usdt=1,
            leverage=2,
            margin_mode="Isolated",
            price=None,
            stop_loss=90,
            take_profit=110,
            confirmation=None,
        )
        position_id = service.positions()[0]["id"]
        close_result = service.close_position(
            position_id,
            symbol="BTCUSDT",
            confirmation=None,
        )

        self.assertEqual(cancel_result["status"], "canceled")
        self.assertEqual(market["status"], "filled")
        self.assertEqual(close_result["status"], "closed")
        self.assertEqual(service.positions(), [])

    def test_spot_quote_amount_is_derived_in_paper_and_forwarded_to_bingx(
        self,
    ) -> None:
        paper_service = self.service()
        paper_order = paper_service.place_spot_order(
            symbol="BTCUSDT",
            side="Buy",
            order_type="Market",
            qty=None,
            quote_order_qty=50,
            price=None,
            confirmation=None,
        )
        self.assertEqual(paper_order["quantity"], "0.5")
        self.assertEqual(paper_order["quote_order_qty"], "50")

        live_service = self.service(TradingMode.TESTNET)
        client = _AccountBingX()
        with patch.object(live_service, "_exchange_client", return_value=client):
            live_service.place_spot_order(
                symbol="BTCUSDT",
                side="Buy",
                order_type="Market",
                qty=None,
                quote_order_qty=50,
                price=None,
                confirmation=None,
            )
        _, kwargs = client.spot_create_calls[0]
        self.assertIsNone(kwargs["qty"])
        self.assertEqual(kwargs["quote_order_qty"], "50")

    def test_paper_spot_limit_can_be_cancelled_by_id(self) -> None:
        service = self.service()
        order = service.place_spot_order(
            symbol="BTCUSDT",
            side="Buy",
            order_type="Limit",
            qty=None,
            quote_order_qty=50,
            price=90,
            confirmation=None,
        )

        result = service.cancel_order(
            order["id"],
            symbol="BTCUSDT",
            market="spot",
            confirmation=None,
        )

        self.assertEqual(result["status"], "canceled")
        self.assertEqual(service.orders()[-1]["status"], "canceled")

    def test_spot_uncertain_intent_blocks_repeat_until_exact_reconcile(self) -> None:
        service = self.service(TradingMode.TESTNET)
        client = _AccountBingX()
        client.spot_create_error = BingXAPIError(
            101481, "duplicate clientOrderId after fallback"
        )
        client.spot_query_error = BingXNetworkError("still unavailable")
        with patch.object(service, "_exchange_client", return_value=client):
            with self.assertRaisesRegex(TerminalServiceError, "не подтверждён"):
                service.place_spot_order(
                    symbol="BTCUSDT",
                    side="Buy",
                    order_type="Market",
                    qty=None,
                    quote_order_qty=50,
                    price=None,
                    confirmation=None,
                )
            with self.assertRaisesRegex(TerminalServiceError, "неподтверждённым"):
                service.place_spot_order(
                    symbol="BTCUSDT",
                    side="Buy",
                    order_type="Market",
                    qty=None,
                    quote_order_qty=50,
                    price=None,
                    confirmation=None,
                )

        intents = self.audit_store.list_manual_order_intents()
        self.assertEqual(len(intents), 1)
        self.assertEqual(intents[0]["status"], "uncertain")
        self.assertEqual(intents[0]["market"], "spot")
        self.assertEqual(len(client.spot_create_calls), 1)

    def test_kill_switch_cancels_paper_spot_and_blocks_new_spot(self) -> None:
        service = self.service()
        service.place_spot_order(
            symbol="BTCUSDT",
            side="Buy",
            order_type="Limit",
            qty=None,
            quote_order_qty=50,
            price=90,
            confirmation=None,
        )

        result = service.kill_switch(
            cancel_orders=True,
            close_positions=False,
        )

        self.assertEqual(result["cancelled"], 1)
        self.assertEqual(service.orders()[-1]["status"], "canceled")
        with self.assertRaisesRegex(TerminalServiceError, "аварийная"):
            service.place_spot_order(
                symbol="BTCUSDT",
                side="Buy",
                order_type="Market",
                qty=None,
                quote_order_qty=50,
                price=None,
                confirmation=None,
            )

    def test_exchange_read_models_keep_large_ids_as_strings(self) -> None:
        service = self.service(TradingMode.TESTNET)
        large_order = 9_007_199_254_740_993
        large_position = 9_007_199_254_740_995
        with service._lock:
            service._orders_cache = [
                {
                    "orderId": large_order,
                    "symbol": "BTC-USDT",
                    "market_type": "futures",
                }
            ]
            service._spot_orders_cache = [
                {
                    "orderId": large_order,
                    "symbol": "ETH-USDT",
                    "market_type": "spot",
                }
            ]
            service._positions_cache = [
                {
                    "positionId": large_position,
                    "symbol": "BTC-USDT",
                    "positionAmt": "0.1",
                }
            ]

        orders = service.orders()
        positions = service.positions()

        self.assertEqual(orders[0]["id"], str(large_order))
        self.assertEqual(orders[0]["orderId"], str(large_order))
        self.assertEqual(orders[1]["id"], str(large_order))
        self.assertEqual(positions[0]["id"], str(large_position))
        self.assertEqual(positions[0]["positionId"], str(large_position))

    def test_mode_change_is_blocked_while_paper_spot_order_is_open(self) -> None:
        service = self.service()
        service.place_spot_order(
            symbol="BTCUSDT",
            side="Buy",
            order_type="Limit",
            qty=None,
            quote_order_qty=50,
            price=90,
            confirmation=None,
        )

        with self.assertRaisesRegex(TerminalServiceError, "kill switch"):
            service.update_config(AppConfig(mode=TradingMode.TESTNET))

        self.assertIs(service.get_config().mode, TradingMode.PAPER)

    def test_existing_key_cannot_be_replaced_or_deleted_with_live_resources(
        self,
    ) -> None:
        service = self.service(TradingMode.TESTNET)
        self.stores["testnet"].set_credentials("old-api-key", "old-secret")
        client = _AccountBingX()
        with patch.object(service, "_exchange_client", return_value=client):
            with self.assertRaisesRegex(TerminalServiceError, "kill switch"):
                service.save_bingx_credentials("new-api-key", "new-secret")
            with self.assertRaisesRegex(TerminalServiceError, "kill switch"):
                service.delete_bingx_credentials()

        self.assertEqual(
            self.stores["testnet"].get_credentials(),
            ("old-api-key", "old-secret"),
        )
        client.open_orders = []
        client.positions = []
        with patch.object(service, "_exchange_client", return_value=client):
            service.delete_bingx_credentials()
        self.assertFalse(self.stores["testnet"].has_credentials())

    def test_uncertain_intent_blocks_key_deletion_even_before_exchange_visibility(
        self,
    ) -> None:
        service = self.service(TradingMode.TESTNET)
        self.stores["testnet"].set_credentials("old-api-key", "old-secret")
        self.audit_store.add_manual_order_intent(
            "spot_uncertain",
            execution_mode="testnet",
            pair="BTCUSDT",
            client_order_id="spot_uncertain",
            reserved_notional="50",
            payload={"market": "spot"},
            status="uncertain",
        )
        client = _AccountBingX()
        client.open_orders = []
        client.positions = []

        with patch.object(service, "_exchange_client", return_value=client):
            with self.assertRaisesRegex(
                TerminalServiceError, "неподтверждённые"
            ):
                service.delete_bingx_credentials()

        self.assertTrue(self.stores["testnet"].has_credentials())


if __name__ == "__main__":
    unittest.main()
