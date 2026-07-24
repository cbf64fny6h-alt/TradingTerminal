"""Сквозная проверка бесплатного (не-Premium) пути копирования сигналов.

Этот модуль намеренно НЕ подменяет ни парсер RSS, ни парсер страницы сигнала:
подставляется только сетевой слой (``fetcher``).  Благодаря этому тест ловит
регрессии во всей цепочке «сайт → разбор → риск-проверки → заявка», а не только
в оркестрации.

Проверяется главное обещание Paper-режима: терминал работает без подписки
CryptET Premium, а цены входа/TP/SL в созданной позиции совпадают с теми, что
опубликованы на странице сигнала.
"""

from __future__ import annotations

import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from trading_app.config import ConfigStore
from trading_app.credentials import MemoryCredentialStore
from trading_app.cryptet import CryptETClient
from trading_app.models import (
    AppConfig,
    OrderSide,
    PairConfig,
    RiskConfig,
    Side,
    TradingMode,
    utc_now,
)
from trading_app.paper import PaperBroker
from trading_app.service import TerminalService
from trading_app.storage import AuditStore


SIGNAL_URL = "https://cryptet.com/ru/signals/one/btc_usdt/777"


def _encode_price(value: str) -> str:
    """Обратная функция к подстановке CryptET — только для фикстур."""

    table = "09-+25.,487 631"
    return "".join(
        chr(66 + index + table.index(char)) for index, char in enumerate(value)
    )


class _Market:
    """Публичный рынок BingX с фиксированной ценой (без сети)."""

    def __init__(self, price: str = "100") -> None:
        self.price = Decimal(price)

    def futures_mark_price(self, _symbol: str) -> Decimal:
        return self.price

    def spot_price(self, _symbol: str) -> Decimal:
        return self.price


class PublicSignalFlowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        directory = Path(self.temporary.name)
        self.config_store = ConfigStore(directory / "config.json")
        self.audit_store = AuditStore(directory / "audit.sqlite3")
        # Хранилище Premium остаётся ПУСТЫМ: имитируем пользователя без подписки.
        self.cryptet_store = MemoryCredentialStore()
        self.market = _Market()
        self.paper = PaperBroker()

    def tearDown(self) -> None:
        self.audit_store.close()
        self.temporary.cleanup()

    def _service(self) -> TerminalService:
        config = AppConfig(
            mode=TradingMode.PAPER,
            global_leverage=5,
            global_order_usdt=Decimal("50"),
            pairs={"BTCUSDT": PairConfig(enabled=True)},
            risk=RiskConfig(
                max_position_usdt=Decimal("100"),
                max_total_exposure_usdt=Decimal("300"),
                max_leverage=10,
                # Цена сигнала (100) совпадает с ценой рынка, но лимит держим
                # осмысленным, чтобы проскальзывание реально проверялось.
                max_slippage_percent=Decimal("1"),
            ),
        )
        self.config_store.save(config)
        return TerminalService(
            config_store=self.config_store,
            audit_store=self.audit_store,
            cryptet_credentials=self.cryptet_store,
            bingx_store_factory=lambda mode: MemoryCredentialStore(),
            public_market=self.market,
            paper_broker=self.paper,
        )

    @staticmethod
    def _public_source(
        *, entry: str, tp: str, sl: str, side_class: str = "buy"
    ) -> CryptETClient:
        """Реальный CryptETClient поверх фикстуры RSS + страницы сигнала."""

        now = utc_now()
        valid_from_ms = int((now - timedelta(seconds=10)).timestamp() * 1000)
        close_at_ms = int((now + timedelta(hours=1)).timestamp() * 1000)

        rss = """<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0"><channel>
          <item>
            <title>BTC / USDT</title>
            <link>/ru/signals/one/btc_usdt/777</link>
          </item>
        </channel></rss>"""

        page = f"""
        <html>
          <head><meta property="og:url" content="{SIGNAL_URL}"></head>
          <body>
            <section class="signal-card {side_class}">
              <h1>BTC / USDT</h1>
              <div class="signal-row">Покупайте за
                <script>f('{_encode_price(entry)}')</script></div>
              <div class="signal-row">Take profit
                <script>f('{_encode_price(tp)}')</script></div>
              <div class="signal-row">Stop loss
                <script>f('{_encode_price(sl)}')</script></div>
              <div class="signal-row">From
                <script>hhmm({valid_from_ms})</script></div>
              <div class="signal-row">Till
                <script>hhmm({close_at_ms})</script></div>
            </section>
          </body>
        </html>
        """

        pages = {CryptETClient().rss_url: rss, SIGNAL_URL: page}

        def fetcher(url: str) -> str:
            try:
                return pages[url]
            except KeyError:  # pragma: no cover - защита от опечатки в фикстуре
                raise AssertionError(f"неожиданный запрос к {url}") from None

        return CryptETClient(fetcher=fetcher)

    def _arm_pair(self) -> None:
        """Включить копирование пары так, чтобы новый сигнал был принят."""

        self.audit_store.set_copy_arm(
            "BTCUSDT",
            enabled=True,
            armed_after=(utc_now() - timedelta(minutes=5)).isoformat(),
            baseline_source_id="https://cryptet.com/ru/signals/one/btc_usdt/000",
        )

    def test_paper_copies_a_free_signal_without_premium_credentials(self) -> None:
        service = self._service()
        self._arm_pair()

        # Ключевая проверка запроса: без Premium автоторговля обязана стартовать.
        self.assertFalse(self.cryptet_store.has_credentials())
        service.start_automation()

        source = self._public_source(entry="100", tp="110", sl="90")
        with patch("trading_app.service.CryptETClient", return_value=source):
            service.poll_once()

        stored = self.audit_store.list_signals()
        self.assertEqual(len(stored), 1, "публичный сигнал не был получен")
        self.assertEqual(stored[0]["status"], "submitted")
        self.assertEqual(stored[0]["pair"], "BTCUSDT")

        # Источник помечен как публичный, а не Premium.
        status = service.status()
        self.assertEqual(status["source"]["state"], "online")
        self.assertFalse(status["source"]["configured"])
        self.assertFalse(status["source"]["premium"])

        # Заявка ушла в Paper с ценой входа со страницы сигнала.
        snapshot = self.paper.snapshot()
        self.assertEqual(len(snapshot.orders), 1)
        order = snapshot.orders[0]
        self.assertEqual(order.pair, "BTCUSDT")
        self.assertEqual(order.side, OrderSide.BUY)
        self.assertEqual(order.price, Decimal("100"))

        # После исполнения защитные цены должны дойти до позиции без искажений.
        self.paper.update_price("BTCUSDT", Decimal("100"))
        position = self.paper.snapshot().positions[0]
        self.assertEqual(position.side, Side.LONG)
        self.assertEqual(position.tp, Decimal("110"))
        self.assertEqual(position.sl, Decimal("90"))

    def test_signal_prices_and_config_sizing_reach_the_order_unchanged(
        self,
    ) -> None:
        """Цены берутся с сайта, а объём и плечо — из настроек пользователя."""

        service = self._service()
        self._arm_pair()
        service.start_automation()

        source = self._public_source(entry="100", tp="125", sl="80")
        with patch("trading_app.service.CryptETClient", return_value=source):
            service.poll_once()

        order = self.paper.snapshot().orders[0]
        # Цена входа — ровно то, что опубликовано на странице.
        self.assertEqual(order.price, Decimal("100"))
        # Плечо приходит из конфигурации терминала, а не с сайта: сайт не
        # управляет размером риска пользователя.
        self.assertEqual(order.leverage, 5)
        # Количество = номинал из настроек / цена входа сигнала (50 / 100).
        self.assertEqual(order.quantity, Decimal("0.5"))

        self.paper.update_price("BTCUSDT", Decimal("100"))
        position = self.paper.snapshot().positions[0]
        self.assertEqual(position.tp, Decimal("125"))
        self.assertEqual(position.sl, Decimal("80"))
        self.assertEqual(position.leverage, 5)

    def test_short_signal_keeps_its_direction_and_protective_prices(self) -> None:
        service = self._service()
        self._arm_pair()
        service.start_automation()

        # Для шорта на сайте tp < entry < sl — порядок не должен «перевернуться».
        source = self._public_source(
            entry="100", tp="90", sl="110", side_class="sell"
        )
        with patch("trading_app.service.CryptETClient", return_value=source):
            service.poll_once()

        order = self.paper.snapshot().orders[0]
        self.assertEqual(order.side, OrderSide.SELL)

        self.paper.update_price("BTCUSDT", Decimal("100"))
        position = self.paper.snapshot().positions[0]
        self.assertEqual(position.side, Side.SHORT)
        self.assertEqual(position.tp, Decimal("90"))
        self.assertEqual(position.sl, Decimal("110"))

    def test_disarmed_pair_is_observed_but_never_copied(self) -> None:
        """Без включённой монеты сигнал только наблюдается."""

        service = self._service()
        service.start_automation()

        source = self._public_source(entry="100", tp="110", sl="90")
        with patch("trading_app.service.CryptETClient", return_value=source):
            service.poll_once()

        stored = self.audit_store.list_signals()
        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[0]["status"], "observed")
        self.assertEqual(self.paper.snapshot().orders, ())


if __name__ == "__main__":
    unittest.main()
