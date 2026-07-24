"""Read-only BingX price client used by the local paper engine."""

from __future__ import annotations

import json
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request
from decimal import Decimal, InvalidOperation


class PublicMarketError(RuntimeError):
    pass


class BingXPublicMarket:
    BASE_URL = "https://open-api.bingx.com"

    def __init__(self, *, timeout: float = 8.0) -> None:
        self.timeout = timeout
        self._opener = urllib.request.build_opener(
            urllib.request.HTTPSHandler(context=ssl.create_default_context())
        )

    @staticmethod
    def normalize_symbol(symbol: str) -> str:
        clean = symbol.upper().replace("/", "").replace("_", "").replace("-", "")
        if not clean.endswith("USDT") or not clean.isalnum() or len(clean) > 20:
            raise ValueError("Поддерживаются пары вида BTCUSDT")
        return f"{clean[:-4]}-USDT"

    def _get(self, path: str, symbol: str) -> object:
        query = urllib.parse.urlencode({"symbol": self.normalize_symbol(symbol)})
        request = urllib.request.Request(
            f"{self.BASE_URL}{path}?{query}",
            headers={
                "Accept": "application/json",
                "User-Agent": "CryptET-Local-Terminal/0.1",
            },
            method="GET",
        )
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                payload = json.loads(response.read(1_000_000).decode("utf-8"))
        except (urllib.error.URLError, socket.timeout, TimeoutError, OSError) as error:
            raise PublicMarketError(
                f"Не удалось получить цену BingX ({type(error).__name__})"
            ) from None
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise PublicMarketError("BingX вернул некорректный ответ") from None
        if not isinstance(payload, dict) or payload.get("code") not in {0, "0"}:
            raise PublicMarketError("BingX отклонил запрос котировки")
        return payload.get("data")

    @staticmethod
    def _price(value: object) -> Decimal:
        try:
            result = Decimal(str(value))
        except (InvalidOperation, ValueError):
            raise PublicMarketError("В ответе BingX отсутствует цена") from None
        if not result.is_finite() or result <= 0:
            raise PublicMarketError("BingX вернул некорректную цену")
        return result

    def futures_mark_price(self, symbol: str) -> Decimal:
        data = self._get("/openApi/swap/v2/quote/premiumIndex", symbol)
        if not isinstance(data, dict):
            raise PublicMarketError("BingX вернул некорректную фьючерсную цену")
        return self._price(data.get("markPrice"))

    def spot_price(self, symbol: str) -> Decimal:
        data = self._get("/openApi/spot/v2/ticker/price", symbol)
        if isinstance(data, list) and data:
            first = data[0]
            if isinstance(first, dict):
                if "price" in first:
                    return self._price(first.get("price"))
                trades = first.get("trades")
                if isinstance(trades, list) and trades and isinstance(trades[0], dict):
                    return self._price(trades[0].get("price"))
        raise PublicMarketError("BingX вернул некорректную спотовую цену")
