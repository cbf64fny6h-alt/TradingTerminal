import tempfile
import unittest
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from pydantic import ValidationError

from trading_app.bingx import BingXClient, BingXResponseError
from trading_app.config import ConfigStore
from trading_app.credentials import MemoryCredentialStore
from trading_app.models import AppConfig, Side, TradingMode
from trading_app.paper import PaperBroker
from trading_app.schemas import FuturesOrderInput
from trading_app.service import (
    TerminalService,
    TerminalServiceError,
    create_default_service,
)
from trading_app.storage import AuditStore


START = datetime(2026, 7, 19, 12, 0, tzinfo=UTC)


class _Market:
    def __init__(self, price: str = "100") -> None:
        self.price = Decimal(price)

    def futures_mark_price(self, _symbol: str) -> Decimal:
        return self.price


class _LiveSeparateClient:
    environment = "production"

    def __init__(
        self,
        *,
        hedge_mode: bool,
        asset_mode: str,
        positions: list[dict] | None = None,
        orders: list[dict] | None = None,
        margin_type: str = "SEPARATE_ISOLATED",
    ) -> None:
        self.hedge_mode = hedge_mode
        self.asset_mode = asset_mode
        self.positions = list(positions or [])
        self.orders = list(orders or [])
        self.margin_type = margin_type
        self.position_mode_calls = 0
        self.asset_mode_calls = 0
        self.margin_query_calls: list[str] = []
        self.margin_set_calls: list[tuple[str, str]] = []
        self.leverage_calls: list[tuple[str, int, str]] = []
        self.order_calls: list[tuple[tuple, dict]] = []

    def validate_credentials(self) -> dict:
        return {
            "enableReading": True,
            "enableFutures": True,
            "enableWithdrawals": False,
        }

    def list_positions(self, _symbol=None) -> list[dict]:
        return list(self.positions)

    def list_open_orders(
        self, _symbol=None, *, market="futures", order_type=None
    ) -> list[dict]:
        if market != "futures":
            return []
        return list(self.orders)

    def query_position_mode(self) -> bool:
        self.position_mode_calls += 1
        return self.hedge_mode

    def query_asset_mode(self) -> str:
        self.asset_mode_calls += 1
        return self.asset_mode

    def query_margin_type(self, symbol: str) -> str:
        self.margin_query_calls.append(symbol)
        return self.margin_type

    def set_margin_type(self, symbol: str, margin_type: str) -> dict:
        self.margin_set_calls.append((symbol, margin_type))
        return {"marginType": margin_type}

    def set_leverage(
        self, symbol: str, leverage: int, *, side: str = "BOTH"
    ) -> dict:
        self.leverage_calls.append((symbol, leverage, side))
        return {"leverage": leverage}

    def create_futures_order(self, *args, **kwargs) -> dict:
        self.order_calls.append((args, kwargs))
        return {
            "orderID": "90071992547409931",
            "symbol": "BTC-USDT",
            "status": "NEW",
        }


class _FillHistoryClient:
    environment = "production"

    def __init__(self, fills: list[dict]) -> None:
        self.fills = fills
        self.calls: list[dict] = []

    def list_futures_fills(self, symbol: str, **kwargs) -> list[dict]:
        self.calls.append({"symbol": symbol, **kwargs})
        return list(self.fills)


class BingXIndependentPositionContractTests(unittest.TestCase):
    def test_set_and_query_separate_margin_and_account_modes(self) -> None:
        class RecordingClient(BingXClient):
            def __init__(self) -> None:
                super().__init__(
                    "key", "secret", opener=lambda *_args, **_kwargs: None
                )
                self.calls: list[tuple[str, str, dict]] = []

            def _signed_request(self, method, path, params=None):
                self.calls.append((method, path, dict(params or {})))
                if path.endswith("/marginType") and method == "GET":
                    return {"marginType": "SEPARATE_ISOLATED"}
                if path.endswith("/positionSide/dual"):
                    return {"dualSidePosition": "true"}
                if path.endswith("/assetMode"):
                    return {"assetMode": "singleAssetMode"}
                return {"marginType": "SEPARATE_ISOLATED"}

        client = RecordingClient()

        self.assertEqual(
            client.set_margin_type("btc/usdt", "separate_isolated"),
            {"marginType": "SEPARATE_ISOLATED"},
        )
        self.assertEqual(
            client.query_margin_type("BTCUSDT"), "SEPARATE_ISOLATED"
        )
        self.assertTrue(client.query_position_mode())
        self.assertEqual(client.query_asset_mode(), "singleAssetMode")
        self.assertEqual(
            client.calls,
            [
                (
                    "POST",
                    "/openApi/swap/v2/trade/marginType",
                    {
                        "symbol": "BTC-USDT",
                        "marginType": "SEPARATE_ISOLATED",
                    },
                ),
                (
                    "GET",
                    "/openApi/swap/v2/trade/marginType",
                    {"symbol": "BTC-USDT"},
                ),
                (
                    "GET",
                    "/openApi/swap/v1/positionSide/dual",
                    {},
                ),
                (
                    "GET",
                    "/openApi/swap/v1/trade/assetMode",
                    {},
                ),
            ],
        )

    def test_account_mode_queries_reject_unknown_response_values(self) -> None:
        class InvalidClient(BingXClient):
            def __init__(self) -> None:
                super().__init__(
                    "key", "secret", opener=lambda *_args, **_kwargs: None
                )
                self.payload = {}

            def _signed_request(self, _method, _path, _params=None):
                return dict(self.payload)

        client = InvalidClient()
        for method, payload in (
            ("query_margin_type", {"marginType": "PORTFOLIO"}),
            ("query_position_mode", {"dualSidePosition": "yes"}),
            ("query_asset_mode", {"assetMode": "unknown"}),
        ):
            with self.subTest(method=method):
                client.payload = payload
                with self.assertRaises(BingXResponseError):
                    getattr(client, method)(
                        "BTCUSDT" if method == "query_margin_type" else None
                    ) if method == "query_margin_type" else getattr(
                        client, method
                    )()

    def test_paginated_fill_history_preserves_exchange_ids_fee_and_pnl(
        self,
    ) -> None:
        fill = {
            "tradeId": "900719925474099312345",
            "orderId": "900719925474099398765",
            "positionId": "position-exact-42",
            "symbol": "BTC-USDT",
            "side": "BUY",
            "positionSide": "LONG",
            "price": "61000.125",
            "qty": "0.002",
            "commission": "-0.061000125",
            "realizedPnl": "-1.25",
            "time": 1_721_390_400_123,
        }

        class FillClient(BingXClient):
            def __init__(self) -> None:
                super().__init__(
                    "key", "secret", opener=lambda *_args, **_kwargs: None
                )
                self.calls: list[tuple[str, str, dict]] = []

            def _signed_request(self, method, path, params=None):
                self.calls.append((method, path, dict(params or {})))
                return {"fill_orders": [dict(fill)]}

        client = FillClient()
        result = client.list_futures_fills(
            "btc/usdt",
            start_ts=1_721_300_000_000,
            end_ts=1_721_400_000_000,
            order_id="900719925474099398765",
            page_index=2,
            page_size=250,
        )

        self.assertEqual(result, [fill])
        self.assertEqual(
            client.calls,
            [
                (
                    "GET",
                    "/openApi/swap/v2/trade/fillHistory",
                    {
                        "symbol": "BTC-USDT",
                        "currency": "USDT",
                        "startTs": 1_721_300_000_000,
                        "endTs": 1_721_400_000_000,
                        "pageIndex": 2,
                        "pageSize": 250,
                        "orderId": 900719925474099398765,
                    },
                )
            ],
        )


class TerminalBackendRelease070Tests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        directory = Path(self.temporary.name)
        self.config_store = ConfigStore(directory / "config.json")
        self.audit_store = AuditStore(directory / "audit.sqlite3")
        self.credential_stores = {
            mode: MemoryCredentialStore()
            for mode in ("paper", "testnet", "live")
        }

    def tearDown(self) -> None:
        self.audit_store.close()
        self.temporary.cleanup()

    def _service(
        self,
        *,
        mode: TradingMode = TradingMode.PAPER,
        paper: PaperBroker | None = None,
    ) -> TerminalService:
        self.config_store.save(AppConfig(mode=mode))
        if mode is not TradingMode.PAPER:
            self.credential_stores[mode.value].set_credentials(
                "unit-api-key", "unit-api-secret"
            )
        return TerminalService(
            config_store=self.config_store,
            audit_store=self.audit_store,
            bingx_store_factory=lambda selected: self.credential_stores[
                selected
            ],
            public_market=_Market(),
            paper_broker=paper or PaperBroker(),
        )

    def _place_separate(
        self, service: TerminalService, client: _LiveSeparateClient
    ) -> dict:
        with patch.object(service, "_exchange_client", return_value=client):
            return service.place_futures_order(
                symbol="BTCUSDT",
                side="Long",
                order_type="Market",
                margin_usdt=25,
                leverage=7,
                margin_mode="Separate",
                price=None,
                stop_loss=None,
                take_profit=None,
                confirmation="LIVE",
            )

    def test_multiple_manual_paper_positions_can_share_one_pair(self) -> None:
        service = self._service()

        for side in ("Long", "Short", "Long"):
            service.place_futures_order(
                symbol="BTCUSDT",
                side=side,
                order_type="Market",
                margin_usdt=10,
                leverage=2,
                margin_mode="Isolated",
                price=None,
                stop_loss=None,
                take_profit=None,
                confirmation=None,
            )

        positions = service.positions()
        self.assertEqual(len(positions), 3)
        self.assertEqual(len({position["id"] for position in positions}), 3)
        self.assertEqual(
            [position["side"] for position in positions],
            ["long", "short", "long"],
        )

    def test_paper_trade_history_maps_buy_sell_and_actual_fees(self) -> None:
        broker = PaperBroker(initial_balance="10000", fee_bps="5")
        service = self._service(paper=broker)
        service.place_futures_order(
            symbol="BTCUSDT",
            side="Long",
            order_type="Market",
            margin_usdt=100,
            leverage=1,
            margin_mode="Isolated",
            price=None,
            stop_loss=None,
            take_profit=None,
            confirmation=None,
        )
        position_id = service.positions()[0]["id"]
        broker.close_position(position_id, price="100", at=START)

        history = service.trade_history("BTCUSDT")

        self.assertEqual(
            [(item["action"], item["role"]) for item in history],
            [("B", "entry"), ("S", "exit")],
        )
        self.assertEqual(
            [Decimal(item["fee"]) for item in history],
            [Decimal("-0.0500"), Decimal("-0.0500")],
        )
        self.assertIsNone(history[0]["realized_pnl"])
        self.assertEqual(
            Decimal(history[1]["realized_pnl"]), Decimal("-0.1000")
        )
        self.assertEqual(
            {item["position_id"] for item in history}, {position_id}
        )

    def test_default_service_restores_paper_position_and_fee_balance(self) -> None:
        directory = Path(self.temporary.name) / "factory"
        config_path = directory / "config.json"
        audit_path = directory / "audit.sqlite3"
        first = create_default_service(config_path, audit_path)
        first.public_market = _Market()
        try:
            first.place_futures_order(
                symbol="BTCUSDT",
                side="Long",
                order_type="Market",
                margin_usdt=100,
                leverage=1,
                margin_mode="Isolated",
                price=None,
                stop_loss=None,
                take_profit=None,
                confirmation=None,
            )
            expected_position = first.positions()[0]
            expected_balance = first.account_summary()["futures"]["balance"]
        finally:
            first.audit_store.close()

        second = create_default_service(config_path, audit_path)
        try:
            self.assertTrue((directory / "paper-state.json").is_file())
            self.assertEqual(second.positions(), [expected_position])
            self.assertEqual(
                second.account_summary()["futures"]["balance"],
                expected_balance,
            )
            self.assertEqual(Decimal(expected_balance), Decimal("9999.9500"))
        finally:
            second.audit_store.close()

    def test_live_separate_fails_closed_without_hedge_mode(self) -> None:
        service = self._service(mode=TradingMode.LIVE)
        client = _LiveSeparateClient(
            hedge_mode=False, asset_mode="singleAssetMode"
        )

        with self.assertRaisesRegex(TerminalServiceError, "Hedge"):
            self._place_separate(service, client)

        self.assertEqual(client.position_mode_calls, 1)
        self.assertEqual(client.asset_mode_calls, 0)
        self.assertEqual(client.margin_set_calls, [])
        self.assertEqual(client.leverage_calls, [])
        self.assertEqual(client.order_calls, [])

    def test_live_separate_fails_closed_in_multi_assets_mode(self) -> None:
        service = self._service(mode=TradingMode.LIVE)
        client = _LiveSeparateClient(
            hedge_mode=True, asset_mode="multiAssetsMode"
        )

        with self.assertRaisesRegex(TerminalServiceError, "Single-Asset"):
            self._place_separate(service, client)

        self.assertEqual(client.position_mode_calls, 1)
        self.assertEqual(client.asset_mode_calls, 1)
        self.assertEqual(client.margin_set_calls, [])
        self.assertEqual(client.leverage_calls, [])
        self.assertEqual(client.order_calls, [])

    def test_live_separate_uses_exact_exchange_mode_and_hedge_side(self) -> None:
        service = self._service(mode=TradingMode.LIVE)
        client = _LiveSeparateClient(
            hedge_mode=True,
            asset_mode="singleAssetMode",
            margin_type="ISOLATED",
        )

        result = self._place_separate(service, client)

        self.assertEqual(result["id"], "90071992547409931")
        self.assertEqual(client.margin_query_calls, ["BTCUSDT"])
        self.assertEqual(
            client.margin_set_calls,
            [("BTCUSDT", "SEPARATE_ISOLATED")],
        )
        self.assertEqual(
            client.leverage_calls,
            [("BTCUSDT", 7, "LONG")],
        )
        self.assertEqual(len(client.order_calls), 1)
        args, kwargs = client.order_calls[0]
        self.assertEqual(args[:2], ("BTCUSDT", "BUY"))
        self.assertEqual(kwargs["position_side"], "LONG")
        self.assertEqual(kwargs["notional_usdt"], "175")
        self.assertFalse(kwargs.get("reduce_only", False))

    def test_live_existing_separate_position_skips_redundant_mode_write(
        self,
    ) -> None:
        service = self._service(mode=TradingMode.LIVE)
        client = _LiveSeparateClient(
            hedge_mode=True,
            asset_mode="singleAssetMode",
            margin_type="SEPARATE_ISOLATED",
            positions=[
                {
                    "positionId": "existing-position",
                    "symbol": "BTC-USDT",
                    "positionSide": "LONG",
                    "positionAmt": "0.01",
                    "availableAmt": "0.01",
                    "leverage": "7",
                }
            ],
        )

        result = self._place_separate(service, client)

        self.assertEqual(result["id"], "90071992547409931")
        self.assertEqual(client.margin_query_calls, ["BTCUSDT"])
        self.assertEqual(client.margin_set_calls, [])
        self.assertEqual(
            client.leverage_calls,
            [("BTCUSDT", 7, "LONG")],
        )
        self.assertEqual(len(client.order_calls), 1)

    def test_live_separate_does_not_convert_an_active_ordinary_position(
        self,
    ) -> None:
        service = self._service(mode=TradingMode.LIVE)
        client = _LiveSeparateClient(
            hedge_mode=True,
            asset_mode="singleAssetMode",
            margin_type="ISOLATED",
            positions=[
                {
                    "positionId": "ordinary-position",
                    "symbol": "BTC-USDT",
                    "positionSide": "LONG",
                    "positionAmt": "0.01",
                    "availableAmt": "0.01",
                    "leverage": "7",
                }
            ],
        )

        with self.assertRaisesRegex(
            TerminalServiceError, "обычная позиция|переход"
        ):
            self._place_separate(service, client)

        self.assertEqual(client.margin_query_calls, ["BTCUSDT"])
        self.assertEqual(client.margin_set_calls, [])
        self.assertEqual(client.leverage_calls, [])
        self.assertEqual(client.order_calls, [])

    def test_live_separate_leverage_is_scoped_to_hedge_side(self) -> None:
        service = self._service(mode=TradingMode.LIVE)
        client = _LiveSeparateClient(
            hedge_mode=True,
            asset_mode="singleAssetMode",
            margin_type="SEPARATE_ISOLATED",
            positions=[
                {
                    "positionId": "existing-short",
                    "symbol": "BTC-USDT",
                    "positionSide": "SHORT",
                    "positionAmt": "-0.01",
                    "availableAmt": "0.01",
                    "leverage": "3",
                }
            ],
        )

        result = self._place_separate(service, client)

        self.assertEqual(result["id"], "90071992547409931")
        self.assertEqual(
            client.leverage_calls,
            [("BTCUSDT", 7, "LONG")],
        )
        self.assertEqual(len(client.order_calls), 1)

    def test_live_separate_rejects_different_leverage_on_same_hedge_side(
        self,
    ) -> None:
        service = self._service(mode=TradingMode.LIVE)
        client = _LiveSeparateClient(
            hedge_mode=True,
            asset_mode="singleAssetMode",
            margin_type="SEPARATE_ISOLATED",
            positions=[
                {
                    "positionId": "existing-long",
                    "symbol": "BTC-USDT",
                    "positionSide": "LONG",
                    "positionAmt": "0.01",
                    "availableAmt": "0.01",
                    "leverage": "3",
                }
            ],
        )

        with self.assertRaisesRegex(TerminalServiceError, "одинаковое плечо"):
            self._place_separate(service, client)

        self.assertEqual(client.leverage_calls, [])
        self.assertEqual(client.order_calls, [])

    def test_live_separate_fails_closed_for_same_side_pending_order_leverage(
        self,
    ) -> None:
        service = self._service(mode=TradingMode.LIVE)
        client = _LiveSeparateClient(
            hedge_mode=True,
            asset_mode="singleAssetMode",
            margin_type="SEPARATE_ISOLATED",
            orders=[
                {
                    "orderID": "existing-limit",
                    "symbol": "BTC-USDT",
                    "positionSide": "LONG",
                    "side": "BUY",
                    "status": "NEW",
                }
            ],
        )

        with self.assertRaisesRegex(TerminalServiceError, "плеч"):
            self._place_separate(service, client)

        self.assertEqual(client.leverage_calls, [])
        self.assertEqual(client.order_calls, [])

    def test_live_separate_allows_unknown_pending_order_on_other_side(
        self,
    ) -> None:
        service = self._service(mode=TradingMode.LIVE)
        client = _LiveSeparateClient(
            hedge_mode=True,
            asset_mode="singleAssetMode",
            margin_type="SEPARATE_ISOLATED",
            orders=[
                {
                    "orderID": "existing-short-limit",
                    "symbol": "BTC-USDT",
                    "positionSide": "SHORT",
                    "side": "SELL",
                    "status": "NEW",
                }
            ],
        )

        result = self._place_separate(service, client)

        self.assertEqual(result["id"], "90071992547409931")
        self.assertEqual(
            client.leverage_calls,
            [("BTCUSDT", 7, "LONG")],
        )
        self.assertEqual(len(client.order_calls), 1)

    def test_live_separate_uses_durable_pending_intent_leverage(self) -> None:
        service = self._service(mode=TradingMode.LIVE)
        self.audit_store.add_manual_order_intent(
            "existing-intent",
            execution_mode="live",
            pair="BTCUSDT",
            client_order_id="existing-client",
            reserved_notional="30",
            payload={
                "side": "long",
                "order_type": "limit",
                "margin_usdt": "10",
                "leverage": 3,
                "margin_mode": "separate",
            },
        )
        self.audit_store.update_manual_order_intent(
            "existing-intent",
            "submitted",
            result={
                "orderID": "existing-limit",
                "clientOrderId": "existing-client",
                "status": "NEW",
            },
        )
        client = _LiveSeparateClient(
            hedge_mode=True,
            asset_mode="singleAssetMode",
            margin_type="SEPARATE_ISOLATED",
            orders=[
                {
                    "orderID": "existing-limit",
                    "clientOrderId": "existing-client",
                    "symbol": "BTC-USDT",
                    "positionSide": "LONG",
                    "side": "BUY",
                    "status": "NEW",
                }
            ],
        )

        with self.assertRaisesRegex(TerminalServiceError, "одинаковое плечо"):
            self._place_separate(service, client)

        self.assertEqual(client.leverage_calls, [])
        self.assertEqual(client.order_calls, [])

    def test_live_separate_allows_matching_durable_pending_leverage(
        self,
    ) -> None:
        service = self._service(mode=TradingMode.LIVE)
        self.audit_store.add_manual_order_intent(
            "matching-intent",
            execution_mode="live",
            pair="BTCUSDT",
            client_order_id="matching-client",
            reserved_notional="70",
            payload={
                "side": "long",
                "order_type": "limit",
                "margin_usdt": "10",
                "leverage": 7,
                "margin_mode": "separate",
            },
        )
        self.audit_store.update_manual_order_intent(
            "matching-intent",
            "submitted",
            result={
                "orderID": "matching-limit",
                "clientOrderId": "matching-client",
                "status": "NEW",
            },
        )
        client = _LiveSeparateClient(
            hedge_mode=True,
            asset_mode="singleAssetMode",
            margin_type="SEPARATE_ISOLATED",
            orders=[
                {
                    "orderID": "matching-limit",
                    "clientOrderId": "matching-client",
                    "symbol": "BTC-USDT",
                    "positionSide": "LONG",
                    "side": "BUY",
                    "status": "NEW",
                }
            ],
        )

        result = self._place_separate(service, client)

        self.assertEqual(result["id"], "90071992547409931")
        self.assertEqual(
            client.leverage_calls,
            [("BTCUSDT", 7, "LONG")],
        )
        self.assertEqual(len(client.order_calls), 1)

    def test_live_trade_history_preserves_ids_and_signed_fee(self) -> None:
        service = self._service(mode=TradingMode.LIVE)
        fill = {
            "tradeId": "900719925474099312345",
            "orderId": "900719925474099398765",
            "positionId": "position-exact-42",
            "symbol": "BTC-USDT",
            "side": "SELL",
            "positionSide": "LONG",
            "price": "61000.125",
            "qty": "0.002",
            "commission": "-0.061000125",
            "realizedPnl": "3.75",
            "time": 1_721_390_400_123,
        }
        client = _FillHistoryClient([fill])

        with patch.object(service, "_exchange_client", return_value=client):
            history = service.trade_history("btc/usdt", limit=25)

        self.assertEqual(len(history), 1)
        item = history[0]
        self.assertEqual(item["id"], fill["tradeId"])
        self.assertEqual(item["trade_id"], fill["tradeId"])
        self.assertEqual(item["order_id"], fill["orderId"])
        self.assertEqual(item["position_id"], fill["positionId"])
        self.assertEqual(item["action"], "S")
        self.assertEqual(item["role"], "exit")
        self.assertEqual(item["fee"], "-0.061000125")
        self.assertEqual(item["realized_pnl"], "3.75")
        self.assertEqual(item["time"], fill["time"])
        self.assertEqual(client.calls[0]["symbol"], "BTCUSDT")
        self.assertEqual(client.calls[0]["page_size"], 25)

    def test_schema_accepts_only_explicit_separate_label(self) -> None:
        payload = {
            "symbol": "BTCUSDT",
            "side": "Long",
            "order_type": "Market",
            "margin_usdt": 25,
            "leverage": 3,
        }
        model = FuturesOrderInput(**payload, margin_mode="Separate")
        self.assertEqual(model.margin_mode, "Separate")

        with self.assertRaises(ValidationError):
            FuturesOrderInput(
                **payload, margin_mode="SEPARATE_ISOLATED"
            )


if __name__ == "__main__":
    unittest.main()
