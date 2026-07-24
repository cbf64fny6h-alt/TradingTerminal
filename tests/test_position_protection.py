import hashlib
import hmac
import io
import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from pydantic import ValidationError

from trading_app.bingx import BingXClient
from trading_app.config import ConfigStore
from trading_app.credentials import MemoryCredentialStore
from trading_app.models import AppConfig, TradingMode
from trading_app.paper import PaperBroker, PaperBrokerError
from trading_app.schemas import PositionProtectionInput
from trading_app.service import TerminalService, TerminalServiceError
from trading_app.storage import AuditStore


class _Response(io.BytesIO):
    def __init__(self, payload: dict) -> None:
        super().__init__(json.dumps(payload).encode("utf-8"))
        self.status = 200

    def getcode(self) -> int:
        return self.status


class _Recorder:
    def __init__(self, payloads: list[dict]) -> None:
        self.payloads = payloads
        self.requests = []

    def __call__(self, request, *, timeout):
        self.requests.append((request, timeout))
        return _Response(self.payloads[len(self.requests) - 1])


class _Market:
    def futures_mark_price(self, _symbol: str) -> Decimal:
        return Decimal("100")

    def spot_price(self, _symbol: str) -> Decimal:
        return Decimal("100")


class _ProtectionBingX:
    environment = "prod-vst"

    def __init__(self) -> None:
        self.positions = [
            {
                "positionId": "202",
                "symbol": "BTC-USDT",
                "positionAmt": "0.5",
                "positionSide": "LONG",
            }
        ]
        self.open_orders = [
            {
                "orderID": "301",
                "positionId": "202",
                "symbol": "BTC-USDT",
                "side": "SELL",
                "positionSide": "LONG",
                "type": "STOP_MARKET",
            }
        ]
        self.created = []
        self.replaced = []

    def validate_credentials(self):
        return {
            "enableReading": True,
            "enableFutures": True,
            "enableWithdrawals": False,
        }

    def list_positions(self, symbol=None):
        normalized = None if symbol is None else symbol.replace("-", "")
        return [
            item
            for item in self.positions
            if normalized is None
            or item["symbol"].replace("-", "") == normalized
        ]

    def list_open_orders(self, symbol=None, *, market="futures", order_type=None):
        normalized = None if symbol is None else symbol.replace("-", "")
        return [
            item
            for item in self.open_orders
            if (normalized is None or item["symbol"].replace("-", "") == normalized)
            and (order_type is None or item["type"] == order_type)
        ]

    def create_futures_protection_order(self, position, **kwargs):
        self.created.append((position, kwargs))
        return {"orderID": "401", "positionId": position["positionId"]}

    def replace_futures_protection_order(self, position, **kwargs):
        self.replaced.append((position, kwargs))
        return {
            "cancelResult": "SUCCESS",
            "newOrderResult": "SUCCESS",
            "cancelOrderId": kwargs["cancel_order_id"],
            "newOrderId": "402",
        }


class PositionProtectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        root = Path(self.temporary.name)
        self.config_store = ConfigStore(root / "config.json")
        self.audit_store = AuditStore(root / "audit.sqlite3")
        self.paper = PaperBroker()

    def tearDown(self) -> None:
        self.audit_store.close()
        self.temporary.cleanup()

    def service(self, mode: TradingMode = TradingMode.PAPER) -> TerminalService:
        self.config_store.save(AppConfig(mode=mode))
        stores = {
            selected: MemoryCredentialStore()
            for selected in ("paper", "testnet", "live")
        }
        return TerminalService(
            config_store=self.config_store,
            audit_store=self.audit_store,
            cryptet_credentials=MemoryCredentialStore(),
            bingx_store_factory=lambda selected: stores[selected],
            public_market=_Market(),
            paper_broker=self.paper,
        )

    def test_schema_requires_at_least_one_level_and_normalizes_symbol(self) -> None:
        payload = PositionProtectionInput(
            symbol="btc-usdt", stop_loss=95
        )
        self.assertEqual(payload.symbol, "BTCUSDT")
        with self.assertRaises(ValidationError):
            PositionProtectionInput(symbol="BTCUSDT")
        with self.assertRaises(ValidationError):
            PositionProtectionInput(symbol="BTCUSDT", take_profit=True)

    def test_paper_order_can_open_without_levels_and_add_them_later(self) -> None:
        service = self.service()
        order = service.place_futures_order(
            symbol="BTCUSDT",
            side="Long",
            order_type="Market",
            margin_usdt=1,
            leverage=2,
            margin_mode="Isolated",
            price=None,
            stop_loss=None,
            take_profit=None,
            confirmation=None,
        )
        position_id = service.positions()[0]["id"]
        balance_before = self.paper.snapshot().balance

        action = service.update_position_protection(
            position_id,
            symbol="BTCUSDT",
            stop_loss=95,
            take_profit=110,
            confirmation=None,
        )

        position = service.positions()[0]
        self.assertEqual(order["status"], "filled")
        self.assertEqual(action["status"], "protected")
        self.assertEqual(position["sl"], "95")
        self.assertEqual(position["tp"], "110")
        self.assertEqual(self.paper.snapshot().balance, balance_before)
        self.paper.update_price("BTCUSDT", "110")
        self.assertEqual(service.positions(), [])

    def test_paper_protection_requires_exact_open_id_and_pair(self) -> None:
        broker = PaperBroker()
        broker.submit_manual_futures_order(
            "BTCUSDT",
            "Long",
            "Market",
            margin_usdt=1,
            leverage=2,
            mark_price=100,
        )
        position_id = broker.snapshot().positions[0].id

        with self.assertRaisesRegex(PaperBrokerError, "id and pair"):
            broker.set_position_protection(
                position_id, pair="ETHUSDT", stop_loss=95
            )
        with self.assertRaisesRegex(PaperBrokerError, "above entry"):
            broker.set_position_protection(
                position_id, pair="BTCUSDT", take_profit=99
            )

    def test_testnet_replaces_exact_stop_and_creates_missing_take_profit(
        self,
    ) -> None:
        service = self.service(TradingMode.TESTNET)
        client = _ProtectionBingX()

        with patch.object(service, "_exchange_client", return_value=client):
            result = service.update_position_protection(
                "202",
                symbol="BTCUSDT",
                stop_loss=95,
                take_profit=110,
                confirmation=None,
            )

        self.assertEqual(result["status"], "protected")
        self.assertEqual(client.replaced[0][1]["cancel_order_id"], "301")
        self.assertEqual(
            client.replaced[0][1]["protection_type"], "STOP_MARKET"
        )
        self.assertEqual(
            client.created[0][1]["protection_type"],
            "TAKE_PROFIT_MARKET",
        )

    def test_live_update_requires_uppercase_confirmation_before_client(
        self,
    ) -> None:
        service = self.service(TradingMode.LIVE)
        with patch.object(
            service,
            "_exchange_client",
            side_effect=AssertionError("must not create a client"),
        ):
            with self.assertRaisesRegex(TerminalServiceError, "LIVE"):
                service.update_position_protection(
                    "202",
                    symbol="BTCUSDT",
                    stop_loss=95,
                    take_profit=None,
                    confirmation="live",
                )

    def test_unaddressed_existing_protection_is_not_replaced_or_duplicated(
        self,
    ) -> None:
        service = self.service(TradingMode.TESTNET)
        client = _ProtectionBingX()
        client.open_orders[0].pop("positionId")
        client.open_orders[0]["id"] = "202"

        with patch.object(service, "_exchange_client", return_value=client):
            with self.assertRaisesRegex(TerminalServiceError, "positionId"):
                service.update_position_protection(
                    "202",
                    symbol="BTCUSDT",
                    stop_loss=95,
                    take_profit=None,
                    confirmation=None,
                )

        self.assertEqual(client.created, [])
        self.assertEqual(client.replaced, [])

    def test_bingx_protection_requests_are_full_position_and_exact(self) -> None:
        recorder = _Recorder(
            [
                {
                    "code": 0,
                    "data": {
                        "order": {
                            "orderID": "401",
                            "positionId": "202",
                            "symbol": "BTC-USDT",
                            "type": "STOP_MARKET",
                        }
                    },
                },
                {
                    "code": 0,
                    "data": {
                        "cancelResult": "SUCCESS",
                        "newOrderResult": "SUCCESS",
                        "cancelOrderId": "401",
                        "newOrderId": "402",
                    },
                },
            ]
        )
        client = BingXClient(
            "key", "secret", opener=recorder, clock_ms=lambda: 111
        )
        position = {
            "positionId": "202",
            "symbol": "BTC-USDT",
            "positionAmt": "0.5",
            "positionSide": "LONG",
        }

        client.create_futures_protection_order(
            position, protection_type="STOP_MARKET", stop_price="95"
        )
        client.replace_futures_protection_order(
            position,
            cancel_order_id="401",
            protection_type="STOP_MARKET",
            stop_price="96",
        )

        first_request, _ = recorder.requests[0]
        first = dict(
            part.split("=", 1)
            for part in first_request.data.decode("utf-8").split("&")
        )
        signature = first.pop("signature")
        canonical = "&".join(f"{key}={first[key]}" for key in sorted(first))
        expected = hmac.new(
            b"secret", canonical.encode(), hashlib.sha256
        ).hexdigest()
        self.assertEqual(signature, expected)
        self.assertEqual(first["positionId"], "202")
        self.assertEqual(first["positionSide"], "LONG")
        self.assertEqual(first["side"], "SELL")
        self.assertEqual(first["type"], "STOP_MARKET")
        self.assertEqual(first["closePosition"], "true")
        self.assertNotIn("quantity", first)

        second_request, _ = recorder.requests[1]
        second_body = second_request.data.decode("utf-8")
        self.assertIn(
            "/openApi/swap/v1/trade/cancelReplace",
            second_request.full_url,
        )
        self.assertIn("cancelOrderId=401", second_body)
        self.assertIn("cancelReplaceMode=STOP_ON_FAILURE", second_body)
        self.assertIn("positionId=202", second_body)


if __name__ == "__main__":
    unittest.main()
