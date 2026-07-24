"""Проверка ручной фьючерсной заявки: маржа, плечо, SL и TP до вызова биржи.

Терминал принимает от пользователя МАРЖУ, а BingX ожидает НОМИНАЛ позиции.
Ошибка в этом пересчёте означала бы позицию не того размера, поэтому здесь
проверяется вся цепочка: параметры формы → расчёт → аргументы биржевого вызова.

Ниже подставляется биржевой клиент целиком, поэтому тест не ходит в сеть.
Формат самого HTTP-запроса (JSON takeProfit/stopLoss) проверяется отдельно в
``tests/test_bingx.py``.
"""

from __future__ import annotations

import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from trading_app.config import ConfigStore
from trading_app.credentials import MemoryCredentialStore
from trading_app.models import AppConfig, TradingMode
from trading_app.paper import PaperBroker
from trading_app.service import TerminalService, TerminalServiceError
from trading_app.storage import AuditStore


class _Market:
    """Марк-цена BingX без сети."""

    def __init__(self, price: str = "100") -> None:
        self.price = Decimal(price)

    def futures_mark_price(self, _symbol: str) -> Decimal:
        return self.price

    def spot_price(self, _symbol: str) -> Decimal:
        return self.price


class _RecordingClient:
    """Биржевой клиент, который только записывает полученные вызовы."""

    environment = "prod-vst"

    def __init__(self, *, hedge_mode: bool = False) -> None:
        self.hedge_mode = hedge_mode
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
        return []

    def list_open_orders(
        self, _symbol=None, *, market="futures", order_type=None
    ) -> list[dict]:
        return []

    def query_position_mode(self) -> bool:
        return self.hedge_mode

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


class ManualFuturesOrderPayloadTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        directory = Path(self.temporary.name)
        self.config_store = ConfigStore(directory / "config.json")
        self.audit_store = AuditStore(directory / "audit.sqlite3")
        self.stores = {
            mode: MemoryCredentialStore()
            for mode in ("paper", "testnet", "live")
        }

    def tearDown(self) -> None:
        self.audit_store.close()
        self.temporary.cleanup()

    def _service(self, mode: TradingMode = TradingMode.TESTNET):
        self.config_store.save(AppConfig(mode=mode))
        if mode is not TradingMode.PAPER:
            self.stores[mode.value].set_credentials("unit-key", "unit-secret")
        return TerminalService(
            config_store=self.config_store,
            audit_store=self.audit_store,
            bingx_store_factory=lambda selected: self.stores[selected],
            public_market=_Market(),
            paper_broker=PaperBroker(),
        )

    def _place(self, service, client, **overrides):
        parameters = {
            "symbol": "BTCUSDT",
            "side": "Long",
            "order_type": "Market",
            "margin_usdt": 20,
            "leverage": 5,
            "margin_mode": "isolated",
            "price": None,
            "stop_loss": 90,
            "take_profit": 130,
            "confirmation": None,
        }
        parameters.update(overrides)
        with patch.object(service, "_exchange_client", return_value=client):
            return service.place_futures_order(**parameters)

    def test_margin_times_leverage_becomes_the_exchange_notional(self) -> None:
        service = self._service()
        client = _RecordingClient()

        self._place(service, client)

        _, kwargs = client.order_calls[0]
        # 20 USDT маржи при плече 5 — это позиция на 100 USDT номинала.
        self.assertEqual(kwargs["notional_usdt"], "100")
        self.assertEqual(client.leverage_calls, [("BTCUSDT", 5, "BOTH")])
        self.assertEqual(client.margin_set_calls, [("BTCUSDT", "ISOLATED")])

    def test_stop_loss_and_take_profit_reach_the_exchange_call(self) -> None:
        service = self._service()
        client = _RecordingClient()

        self._place(service, client, stop_loss=85, take_profit=140)

        args, kwargs = client.order_calls[0]
        self.assertEqual(args[:2], ("BTCUSDT", "BUY"))
        self.assertEqual(kwargs["stop_loss"], "85")
        self.assertEqual(kwargs["take_profit"], "140")
        # Триггер по марк-цене: защита не должна срабатывать от фитиля стакана.
        self.assertEqual(kwargs["working_type"], "MARK_PRICE")

    def test_short_order_maps_to_sell_and_keeps_its_protective_prices(
        self,
    ) -> None:
        service = self._service()
        client = _RecordingClient()

        # Для шорта стоп выше входа, тейк ниже — обратно лонгу.
        self._place(
            service, client, side="Short", stop_loss=115, take_profit=70
        )

        args, kwargs = client.order_calls[0]
        self.assertEqual(args[:2], ("BTCUSDT", "SELL"))
        self.assertEqual(kwargs["stop_loss"], "115")
        self.assertEqual(kwargs["take_profit"], "70")

    def test_cross_mode_and_hedge_side_are_passed_through(self) -> None:
        service = self._service()
        client = _RecordingClient(hedge_mode=True)

        self._place(service, client, margin_mode="cross")

        _, kwargs = client.order_calls[0]
        self.assertEqual(client.margin_set_calls, [("BTCUSDT", "CROSSED")])
        # В hedge-режиме сторона позиции обязана быть явной.
        self.assertEqual(kwargs["position_side"], "LONG")
        self.assertEqual(client.leverage_calls, [("BTCUSDT", 5, "LONG")])

    def test_limit_order_sends_its_price(self) -> None:
        service = self._service()
        client = _RecordingClient()

        self._place(
            service,
            client,
            order_type="Limit",
            price=95,
            stop_loss=80,
            take_profit=120,
        )

        _, kwargs = client.order_calls[0]
        self.assertEqual(kwargs["order_type"], "LIMIT")
        self.assertEqual(kwargs["price"], "95")

    def test_order_without_protection_is_allowed(self) -> None:
        """SL и TP необязательны при входе — их можно добавить позже."""

        service = self._service()
        client = _RecordingClient()

        self._place(service, client, stop_loss=None, take_profit=None)

        _, kwargs = client.order_calls[0]
        self.assertIsNone(kwargs["stop_loss"])
        self.assertIsNone(kwargs["take_profit"])

    def test_protection_on_the_wrong_side_of_entry_is_rejected(self) -> None:
        """Стоп выше входа для лонга закрыл бы позицию сразу же."""

        service = self._service()
        client = _RecordingClient()

        with self.assertRaisesRegex(TerminalServiceError, "стоп-лосс"):
            self._place(service, client, stop_loss=120, take_profit=130)
        self.assertEqual(client.order_calls, [])

        with self.assertRaisesRegex(TerminalServiceError, "тейк-профит"):
            self._place(service, client, stop_loss=90, take_profit=80)
        self.assertEqual(client.order_calls, [])

    def test_live_mode_requires_the_exact_confirmation_word(self) -> None:
        service = self._service(mode=TradingMode.LIVE)
        client = _RecordingClient()

        with self.assertRaisesRegex(TerminalServiceError, "LIVE"):
            self._place(service, client, confirmation=None)
        self.assertEqual(client.order_calls, [])

        self._place(service, client, confirmation="LIVE")
        self.assertEqual(len(client.order_calls), 1)

    def test_leverage_above_the_exchange_range_is_rejected(self) -> None:
        service = self._service()
        client = _RecordingClient()

        with self.assertRaisesRegex(TerminalServiceError, "[Пп]лечо"):
            self._place(service, client, leverage=1001)
        self.assertEqual(client.order_calls, [])


if __name__ == "__main__":
    unittest.main()
