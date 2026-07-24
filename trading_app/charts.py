"""Public BingX chart data and dependency-free technical indicators.

This module is intentionally credential-free.  It only calls BingX public
market-data endpoints and can therefore be used before the operator configures
an API key.  Prices and volumes are kept as :class:`~decimal.Decimal` values
until ``to_api_dict()`` is called for chart rendering.

``AVL`` is *Average Value Line*: the session-cumulative, volume-weighted
typical price ``(high + low + close) / 3``.  Its accumulator resets at
00:00 UTC, matching the day-based overlay used by the requested terminal.

Official BingX endpoints checked on 2026-07-18:

* ``GET /openApi/swap/v2/quote/contracts``
* ``GET /openApi/swap/v3/quote/klines``
* ``GET /openApi/spot/v1/common/symbols``
* ``GET /openApi/spot/v2/market/kline``
"""

from __future__ import annotations

import json
import math
import re
import socket
import ssl
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation, localcontext
from enum import Enum
from typing import Any, Callable, Iterable, Mapping, Sequence
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import (
    HTTPRedirectHandler,
    HTTPSHandler,
    Request,
    build_opener,
)


LIVE_BASE_URL = "https://open-api.bingx.com"
LIVE_FALLBACK_BASE_URL = "https://open-api.bingx.pro"
TESTNET_BASE_URL = "https://open-api-vst.bingx.com"
TESTNET_FALLBACK_BASE_URL = "https://open-api-vst.bingx.pro"

SOURCE_HEADER_VALUE = "BX-AI-SKILL"
DEFAULT_TIMEOUT = 8.0
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
MAX_CANDLE_LIMIT = 1_440

VALID_INTERVALS = frozenset(
    {
        "1m",
        "3m",
        "5m",
        "15m",
        "30m",
        "1h",
        "2h",
        "4h",
        "6h",
        "8h",
        "12h",
        "1d",
        "3d",
        "1w",
        "1M",
    }
)

_INTERVAL_MILLISECONDS = {
    "1m": 60_000,
    "3m": 3 * 60_000,
    "5m": 5 * 60_000,
    "15m": 15 * 60_000,
    "30m": 30 * 60_000,
    "1h": 60 * 60_000,
    "2h": 2 * 60 * 60_000,
    "4h": 4 * 60 * 60_000,
    "6h": 6 * 60 * 60_000,
    "8h": 8 * 60 * 60_000,
    "12h": 12 * 60 * 60_000,
    "1d": 24 * 60 * 60_000,
    "3d": 3 * 24 * 60 * 60_000,
    "1w": 7 * 24 * 60 * 60_000,
}

_SYMBOL = re.compile(r"[A-Z0-9]{1,20}-[A-Z0-9]{2,12}\Z")
_SAFE_API_PATH = re.compile(r"/openApi/[A-Za-z0-9/_-]+\Z")
OpenFunction = Callable[..., Any]


class ChartDataError(RuntimeError):
    """Base class for chart-data failures safe to show in the terminal."""


class ChartNetworkError(ChartDataError):
    """All configured BingX public domains were unreachable."""


class ChartHTTPError(ChartDataError):
    """BingX returned a non-success HTTP status."""

    def __init__(self, status: int) -> None:
        self.status = int(status)
        super().__init__(f"BingX market-data HTTP error {self.status}")


class ChartAPIError(ChartDataError):
    """BingX returned a valid JSON business error."""

    def __init__(self, code: int | str, message: str) -> None:
        self.code = code
        self.message = _safe_message(message)
        super().__init__(f"BingX market-data error {code}: {self.message}")


class ChartResponseError(ChartDataError):
    """BingX returned malformed or internally inconsistent market data."""


class Market(str, Enum):
    """Market family used by the terminal charts."""

    FUTURES = "futures"
    SPOT = "spot"

    @classmethod
    def parse(cls, value: "Market | str") -> "Market":
        if isinstance(value, cls):
            return value
        normalized = str(value).strip().casefold()
        if normalized in {"futures", "future", "swap", "perpetual", "linear"}:
            return cls.FUTURES
        if normalized == "spot":
            return cls.SPOT
        raise ValueError("market must be futures or spot")


def normalize_chart_symbol(
    symbol: str, *, market: Market | str = Market.FUTURES
) -> str:
    """Normalize common pair forms to BingX's ``BTC-USDT`` representation."""

    market_name = Market.parse(market)
    value = str(symbol).strip().upper()
    if any(character in value for character in "\r\n\x00&=?#"):
        raise ValueError("symbol contains an unsafe character")
    value = value.replace("/", "-").replace("_", "-").replace(" ", "")
    if "-" not in value:
        for quote in ("USDT", "USDC", "BTC", "ETH"):
            if value.endswith(quote) and len(value) > len(quote):
                value = f"{value[:-len(quote)]}-{quote}"
                break
    if not _SYMBOL.fullmatch(value):
        raise ValueError("symbol must look like BTC-USDT")
    if market_name is Market.FUTURES and not value.endswith("-USDT"):
        raise ValueError("USDT-M futures symbol must end with -USDT")
    return value


def compact_symbol(symbol: str, *, market: Market | str = Market.FUTURES) -> str:
    """Return the terminal's compact symbol form, for example ``BTCUSDT``."""

    return normalize_chart_symbol(symbol, market=market).replace("-", "")


def _finite_decimal(
    value: Any, name: str, *, positive: bool = False, nonnegative: bool = False
) -> Decimal:
    if isinstance(value, bool):
        raise ChartResponseError(f"{name} must be numeric")
    try:
        result = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ChartResponseError(f"{name} must be numeric") from exc
    if not result.is_finite():
        raise ChartResponseError(f"{name} must be finite")
    if positive and result <= 0:
        raise ChartResponseError(f"{name} must be greater than zero")
    if nonnegative and result < 0:
        raise ChartResponseError(f"{name} cannot be negative")
    return result


def _optional_decimal(
    value: Any,
    name: str,
    *,
    positive: bool = False,
    nonnegative: bool = False,
) -> Decimal | None:
    if value is None or value == "":
        return None
    return _finite_decimal(
        value, name, positive=positive, nonnegative=nonnegative
    )


def _response_int(value: Any, name: str, *, minimum: int = 0) -> int:
    if isinstance(value, bool):
        raise ChartResponseError(f"{name} must be an integer")
    try:
        result = int(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ChartResponseError(f"{name} must be an integer") from exc
    if str(value).strip() not in {str(result), f"{result}.0"}:
        raise ChartResponseError(f"{name} must be an integer")
    if result < minimum:
        raise ChartResponseError(f"{name} is below its minimum")
    return result


def _input_int(value: Any, name: str, *, minimum: int, maximum: int) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be an integer")
    try:
        result = int(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{name} must be an integer") from exc
    if str(value).strip() not in {str(result), f"{result}.0"}:
        raise ValueError(f"{name} must be an integer")
    if not minimum <= result <= maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}")
    return result


def _period(value: Any, name: str) -> int:
    return _input_int(value, name, minimum=1, maximum=10_000)


def _api_number(value: Decimal | None) -> float | None:
    """Convert a finite display value to a JSON-native number."""

    if value is None:
        return None
    result = float(value)
    if not math.isfinite(result):
        raise ChartResponseError("numeric chart value is outside JSON range")
    return result


@dataclass(frozen=True, slots=True)
class Candle:
    """One validated OHLCV candlestick in ascending chart time."""

    open_time: int
    close_time: int
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal
    quote_volume: Decimal | None = None

    def __post_init__(self) -> None:
        open_time = _response_int(self.open_time, "open_time", minimum=1)
        close_time = _response_int(self.close_time, "close_time", minimum=1)
        if close_time < open_time:
            raise ChartResponseError("candle close_time precedes open_time")
        open_price = _finite_decimal(self.open, "open", positive=True)
        high = _finite_decimal(self.high, "high", positive=True)
        low = _finite_decimal(self.low, "low", positive=True)
        close = _finite_decimal(self.close, "close", positive=True)
        volume = _finite_decimal(self.volume, "volume", nonnegative=True)
        quote_volume = _optional_decimal(
            self.quote_volume, "quote_volume", nonnegative=True
        )
        if low > high:
            raise ChartResponseError("candle low exceeds high")
        if high < max(open_price, close) or low > min(open_price, close):
            raise ChartResponseError("candle OHLC values are inconsistent")
        object.__setattr__(self, "open_time", open_time)
        object.__setattr__(self, "close_time", close_time)
        object.__setattr__(self, "open", open_price)
        object.__setattr__(self, "high", high)
        object.__setattr__(self, "low", low)
        object.__setattr__(self, "close", close)
        object.__setattr__(self, "volume", volume)
        object.__setattr__(self, "quote_volume", quote_volume)

    @property
    def chart_time(self) -> int:
        """Unix seconds expected by browser-style candlestick chart widgets."""

        return self.open_time // 1_000

    def to_api_dict(self) -> dict[str, int | float | None]:
        """Return a JSON-native chart point without using prices for execution."""

        return {
            "time": self.chart_time,
            "open_time": self.open_time,
            "close_time": self.close_time,
            "open": _api_number(self.open),
            "high": _api_number(self.high),
            "low": _api_number(self.low),
            "close": _api_number(self.close),
            "volume": _api_number(self.volume),
            "quote_volume": _api_number(self.quote_volume),
        }


@dataclass(frozen=True, slots=True)
class MarketSymbol:
    """Validated public trading-pair metadata."""

    symbol: str
    market: Market
    active: bool
    base_asset: str
    quote_asset: str
    price_precision: int | None = None
    quantity_precision: int | None = None
    tick_size: Decimal | None = None
    step_size: Decimal | None = None
    min_quantity: Decimal | None = None
    min_notional: Decimal | None = None
    max_long_leverage: int | None = None
    max_short_leverage: int | None = None
    maker_fee_rate: Decimal | None = None
    taker_fee_rate: Decimal | None = None

    @property
    def compact(self) -> str:
        return self.symbol.replace("-", "")

    def to_api_dict(self) -> dict[str, Any]:
        """Return stable metadata suitable for the left-hand pair list."""

        return {
            "symbol": self.compact,
            "exchange_symbol": self.symbol,
            "market": self.market.value,
            "active": self.active,
            "base_asset": self.base_asset,
            "quote_asset": self.quote_asset,
            "price_precision": self.price_precision,
            "quantity_precision": self.quantity_precision,
            "tick_size": _api_number(self.tick_size),
            "step_size": _api_number(self.step_size),
            "min_quantity": _api_number(self.min_quantity),
            "min_notional": _api_number(self.min_notional),
            "max_long_leverage": self.max_long_leverage,
            "max_short_leverage": self.max_short_leverage,
            "maker_fee_rate": _api_number(self.maker_fee_rate),
            "taker_fee_rate": _api_number(self.taker_fee_rate),
        }


@dataclass(frozen=True, slots=True)
class OrderBookLevel:
    """One validated public order-book level."""

    price: Decimal
    quantity: Decimal

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "price", _finite_decimal(self.price, "depth price", positive=True)
        )
        object.__setattr__(
            self,
            "quantity",
            _finite_decimal(self.quantity, "depth quantity", positive=True),
        )

    def to_api_list(self) -> list[float]:
        return [_api_number(self.price), _api_number(self.quantity)]  # type: ignore[list-item]


@dataclass(frozen=True, slots=True)
class OrderBookSnapshot:
    """Normalized public depth for one Spot or USDT-M market."""

    symbol: str
    market: Market
    bids: tuple[OrderBookLevel, ...]
    asks: tuple[OrderBookLevel, ...]
    timestamp: int | None = None

    def to_api_dict(self) -> dict[str, Any]:
        best_bid = self.bids[0].price if self.bids else None
        best_ask = self.asks[0].price if self.asks else None
        spread = (
            best_ask - best_bid
            if best_bid is not None and best_ask is not None
            else None
        )
        midpoint = (
            (best_ask + best_bid) / Decimal("2")
            if best_bid is not None and best_ask is not None
            else None
        )
        return {
            "symbol": self.symbol.replace("-", ""),
            "exchange_symbol": self.symbol,
            "market": self.market.value,
            "timestamp": self.timestamp,
            "bids": [item.to_api_list() for item in self.bids],
            "asks": [item.to_api_list() for item in self.asks],
            "best_bid": _api_number(best_bid),
            "best_ask": _api_number(best_ask),
            "spread": _api_number(spread),
            "midpoint": _api_number(midpoint),
        }


@dataclass(frozen=True, slots=True)
class FundingSnapshot:
    """Current USDT-M funding context returned by BingX premium index."""

    symbol: str
    funding_rate: Decimal
    next_funding_time: int | None
    timestamp: int | None
    mark_price: Decimal | None = None
    index_price: Decimal | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "funding_rate", _finite_decimal(self.funding_rate, "funding rate")
        )
        if self.next_funding_time is not None:
            object.__setattr__(
                self,
                "next_funding_time",
                _response_int(
                    self.next_funding_time, "next funding time", minimum=1
                ),
            )
        if self.timestamp is not None:
            object.__setattr__(
                self,
                "timestamp",
                _response_int(self.timestamp, "funding timestamp", minimum=1),
            )
        if self.mark_price is not None:
            object.__setattr__(
                self,
                "mark_price",
                _finite_decimal(self.mark_price, "mark price", positive=True),
            )
        if self.index_price is not None:
            object.__setattr__(
                self,
                "index_price",
                _finite_decimal(self.index_price, "index price", positive=True),
            )

    def to_api_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol.replace("-", ""),
            "exchange_symbol": self.symbol,
            "market": Market.FUTURES.value,
            "funding_rate": _api_number(self.funding_rate),
            "funding_rate_percent": _api_number(
                self.funding_rate * Decimal("100")
            ),
            "next_funding_time": self.next_funding_time,
            "timestamp": self.timestamp,
            "mark_price": _api_number(self.mark_price),
            "index_price": _api_number(self.index_price),
        }


@dataclass(frozen=True, slots=True)
class BollingerBands:
    """Aligned Bollinger Band series."""

    middle: tuple[Decimal | None, ...]
    upper: tuple[Decimal | None, ...]
    lower: tuple[Decimal | None, ...]


@dataclass(frozen=True, slots=True)
class IndicatorSet:
    """All requested terminal indicators aligned one-to-one with candles."""

    ma: tuple[Decimal | None, ...]
    ema: tuple[Decimal | None, ...]
    boll: BollingerBands
    sar: tuple[Decimal | None, ...]
    avl: tuple[Decimal | None, ...]

    def to_api_dict(
        self, candles: Sequence[Candle]
    ) -> dict[str, list[dict[str, int | float | None]]]:
        """Return sparse, timestamped points ready for chart series."""

        count = len(candles)
        series_lengths = {
            len(self.ma),
            len(self.ema),
            len(self.boll.middle),
            len(self.boll.upper),
            len(self.boll.lower),
            len(self.sar),
            len(self.avl),
        }
        if series_lengths != {count}:
            raise ValueError("indicator series must align with candles")

        def points(
            values: Sequence[Decimal | None],
        ) -> list[dict[str, int | float | None]]:
            return [
                {"time": candle.chart_time, "value": _api_number(value)}
                for candle, value in zip(candles, values, strict=True)
            ]

        return {
            "ma": points(self.ma),
            "ema": points(self.ema),
            "boll_middle": points(self.boll.middle),
            "boll_upper": points(self.boll.upper),
            "boll_lower": points(self.boll.lower),
            "sar": points(self.sar),
            "avl": points(self.avl),
        }


class _NoRedirectHandler(HTTPRedirectHandler):
    """Keep public market-data requests on the configured BingX domain."""

    def redirect_request(  # type: ignore[override]
        self,
        req: Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> None:
        return None


def _safe_message(value: Any) -> str:
    message = " ".join(str(value or "request failed").split())
    return message[:300]


def _validate_base_urls(base_urls: Iterable[str]) -> tuple[str, ...]:
    validated: list[str] = []
    for raw_url in base_urls:
        clean = str(raw_url).strip().rstrip("/")
        parts = urlsplit(clean)
        if (
            parts.scheme != "https"
            or not parts.hostname
            or parts.username
            or parts.password
            or parts.port not in (None, 443)
            or parts.path not in ("", "/")
            or parts.query
            or parts.fragment
        ):
            raise ValueError("BingX base URL must be an HTTPS origin")
        validated.append(clean)
    if not validated:
        raise ValueError("at least one BingX base URL is required")
    return tuple(validated)


class BingXChartClient:
    """Synchronous public market-data client with safe domain failover."""

    def __init__(
        self,
        *,
        testnet: bool = False,
        timeout: float = DEFAULT_TIMEOUT,
        opener: OpenFunction | None = None,
        base_urls: Iterable[str] | None = None,
    ) -> None:
        self.testnet = bool(testnet)
        self.timeout = float(timeout)
        if not 0 < self.timeout <= 60:
            raise ValueError("timeout must be greater than 0 and at most 60 seconds")
        defaults = (
            (TESTNET_BASE_URL, TESTNET_FALLBACK_BASE_URL)
            if self.testnet
            else (LIVE_BASE_URL, LIVE_FALLBACK_BASE_URL)
        )
        self.base_urls = _validate_base_urls(base_urls or defaults)
        if opener is None:
            context = ssl.create_default_context()
            self._open = build_opener(
                HTTPSHandler(context=context), _NoRedirectHandler()
            ).open
        else:
            self._open = opener

    @property
    def environment(self) -> str:
        return "prod-vst" if self.testnet else "prod-live"

    def __repr__(self) -> str:
        return f"BingXChartClient(environment={self.environment!r})"

    @staticmethod
    def _decode(raw: bytes, status: int) -> Any:
        if len(raw) > MAX_RESPONSE_BYTES:
            raise ChartResponseError("BingX response exceeded the safe size limit")
        try:
            payload = json.loads(raw.decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ChartResponseError("BingX returned malformed JSON") from exc
        if not isinstance(payload, Mapping):
            raise ChartResponseError("BingX response root must be a JSON object")
        code = payload.get("code")
        if code not in (None, 0, "0"):
            raise ChartAPIError(
                code,
                payload.get("msg") or payload.get("debugMsg") or "request failed",
            )
        if not 200 <= status < 300:
            raise ChartHTTPError(status)
        if "data" not in payload:
            raise ChartResponseError("BingX response is missing data")
        return payload["data"]

    def _send(self, request: Request) -> Any:
        response: Any | None = None
        try:
            response = self._open(request, timeout=self.timeout)
            raw = response.read(MAX_RESPONSE_BYTES + 1)
            if len(raw) > MAX_RESPONSE_BYTES:
                raise ChartResponseError(
                    "BingX response exceeded the safe size limit"
                )
            getcode = getattr(response, "getcode", None)
            status = int(
                getcode() if callable(getcode) else getattr(response, "status", 200)
            )
            return self._decode(raw, status)
        except HTTPError as exc:
            try:
                raw = exc.read(MAX_RESPONSE_BYTES + 1)
                if len(raw) <= MAX_RESPONSE_BYTES:
                    try:
                        return self._decode(raw, int(exc.code))
                    except ChartAPIError:
                        raise
                    except ChartResponseError:
                        pass
            finally:
                exc.close()
            raise ChartHTTPError(int(exc.code)) from None
        except ChartDataError:
            raise
        except (
            URLError,
            socket.timeout,
            TimeoutError,
            ConnectionError,
            ssl.SSLError,
            OSError,
        ) as exc:
            reason = _safe_message(getattr(exc, "reason", exc))
            raise ChartNetworkError(
                f"BingX market-data network request failed: {reason}"
            ) from None
        finally:
            if response is not None:
                close = getattr(response, "close", None)
                if callable(close):
                    close()

    def _get(self, path: str, params: Mapping[str, Any] | None = None) -> Any:
        if not _SAFE_API_PATH.fullmatch(path):
            raise ValueError("unsafe BingX API path")
        query = urlencode(
            sorted(
                (str(key), str(value))
                for key, value in (params or {}).items()
                if value is not None
            )
        )
        last_error: ChartNetworkError | None = None
        for base_url in self.base_urls:
            url = f"{base_url}{path}"
            if query:
                url = f"{url}?{query}"
            request = Request(
                url,
                headers={
                    "Accept": "application/json",
                    "User-Agent": "CryptET-Terminal/1.0",
                    "X-SOURCE-KEY": SOURCE_HEADER_VALUE,
                },
                method="GET",
            )
            try:
                return self._send(request)
            except ChartNetworkError as exc:
                last_error = exc
        assert last_error is not None
        raise last_error

    def list_symbols(
        self,
        *,
        market: Market | str = Market.FUTURES,
        quote_asset: str | None = "USDT",
        active_only: bool = True,
    ) -> list[MarketSymbol]:
        """Return validated pair metadata sorted by base and quote asset."""

        market_name = Market.parse(market)
        quote = None if quote_asset is None else str(quote_asset).strip().upper()
        if quote is not None and (
            not quote
            or len(quote) > 12
            or not quote.isalnum()
            or any(character in quote for character in "\r\n\x00")
        ):
            raise ValueError("quote_asset must be an alphanumeric asset code")

        if market_name is Market.FUTURES:
            raw = self._get("/openApi/swap/v2/quote/contracts")
            items = _list_container(raw, "contracts")
            if not all(isinstance(item, Mapping) for item in items):
                raise ChartResponseError(
                    "BingX symbol list contains an invalid item"
                )
            # This terminal executes USDT-M orders.  BingX currently mixes a
            # small number of USDC contracts into the same public endpoint;
            # do not advertise pairs the execution client cannot place.
            futures_items = [
                item
                for item in items
                if str(item.get("symbol", "")).strip().upper().endswith("-USDT")
                and (not active_only or _status(item.get("status")))
            ]
            parsed = [_parse_futures_symbol(item) for item in futures_items]
        else:
            raw = self._get("/openApi/spot/v1/common/symbols")
            items = _list_container(raw, "symbols")
            if not all(isinstance(item, Mapping) for item in items):
                raise ChartResponseError(
                    "BingX symbol list contains an invalid item"
                )
            parsed = []
            for item in items:
                listed = _status(item.get("status"))
                if active_only and not listed:
                    continue
                try:
                    parsed.append(_parse_spot_symbol(item))
                except ValueError as exc:
                    # BingX retains a few inactive legacy aliases containing an
                    # additional hyphen (for example ``QRDO-OLD-USDT``).  They
                    # cannot be sent to the current order API, so omit them
                    # from an all-status diagnostic list.  An invalid active
                    # symbol is a response-integrity error instead.
                    if listed:
                        raise ChartResponseError(
                            "BingX returned an invalid active spot symbol"
                        ) from exc

        filtered = [
            item
            for item in parsed
            if (quote is None or item.quote_asset == quote)
            and (item.active or not active_only)
        ]
        unique: dict[str, MarketSymbol] = {}
        for item in filtered:
            if item.symbol in unique:
                raise ChartResponseError(
                    f"BingX returned duplicate symbol {item.symbol}"
                )
            unique[item.symbol] = item
        return sorted(
            unique.values(),
            key=lambda item: (item.quote_asset, item.base_asset, item.symbol),
        )

    def order_book(
        self,
        symbol: str,
        *,
        market: Market | str = Market.FUTURES,
        limit: int = 20,
    ) -> OrderBookSnapshot:
        """Return validated public depth with best prices first."""

        market_name = Market.parse(market)
        exchange_symbol = normalize_chart_symbol(symbol, market=market_name)
        maximum = 1_000
        depth_limit = _input_int(
            limit, "limit", minimum=1, maximum=maximum
        )
        if market_name is Market.FUTURES and depth_limit not in {
            5,
            10,
            20,
            50,
            100,
            500,
            1_000,
        }:
            raise ValueError(
                "futures depth limit must be 5, 10, 20, 50, 100, 500 or 1000"
            )
        path = (
            "/openApi/swap/v2/quote/depth"
            if market_name is Market.FUTURES
            else "/openApi/spot/v1/market/depth"
        )
        raw = self._get(
            path, {"symbol": exchange_symbol, "limit": depth_limit}
        )
        if not isinstance(raw, Mapping):
            raise ChartResponseError("BingX order book must be an object")

        def levels(name: str) -> tuple[OrderBookLevel, ...]:
            values = raw.get(name)
            if not isinstance(values, list):
                raise ChartResponseError(
                    f"BingX order book is missing {name}"
                )
            parsed: list[OrderBookLevel] = []
            for value in values[:depth_limit]:
                if not isinstance(value, (list, tuple)) or len(value) < 2:
                    raise ChartResponseError(
                        f"BingX order book contains an invalid {name} level"
                    )
                parsed.append(OrderBookLevel(value[0], value[1]))
            parsed.sort(
                key=lambda item: item.price, reverse=name == "bids"
            )
            return tuple(parsed)

        timestamp_value = raw.get("T", raw.get("ts"))
        timestamp = (
            None
            if timestamp_value in (None, "")
            else _response_int(timestamp_value, "depth timestamp", minimum=1)
        )
        return OrderBookSnapshot(
            symbol=exchange_symbol,
            market=market_name,
            bids=levels("bids"),
            asks=levels("asks"),
            timestamp=timestamp,
        )

    def funding(self, symbol: str) -> FundingSnapshot:
        """Return the current perpetual funding rate and next settlement time."""

        exchange_symbol = normalize_chart_symbol(
            symbol, market=Market.FUTURES
        )
        raw = self._get(
            "/openApi/swap/v2/quote/premiumIndex",
            {"symbol": exchange_symbol},
        )
        if isinstance(raw, list):
            matches = [
                item
                for item in raw
                if isinstance(item, Mapping)
                and str(item.get("symbol", "")).upper() == exchange_symbol
            ]
            if len(matches) != 1:
                raise ChartResponseError(
                    "BingX premium index did not identify one symbol"
                )
            item = matches[0]
        elif isinstance(raw, Mapping):
            item = raw
        else:
            raise ChartResponseError("BingX premium index must be an object")
        returned_symbol = normalize_chart_symbol(
            str(item.get("symbol") or exchange_symbol),
            market=Market.FUTURES,
        )
        if returned_symbol != exchange_symbol:
            raise ChartResponseError(
                "BingX premium index identifies a different symbol"
            )
        rate = item.get("lastFundingRate", item.get("fundingRate"))
        if rate in (None, ""):
            raise ChartResponseError("BingX premium index has no funding rate")
        next_time = item.get("nextFundingTime")
        timestamp = item.get("time")
        return FundingSnapshot(
            symbol=exchange_symbol,
            funding_rate=rate,
            next_funding_time=None if next_time in (None, "") else next_time,
            timestamp=None if timestamp in (None, "") else timestamp,
            mark_price=_optional_decimal(
                item.get("markPrice"), "mark price", positive=True
            ),
            index_price=_optional_decimal(
                item.get("indexPrice"), "index price", positive=True
            ),
        )

    def candles(
        self,
        symbol: str,
        interval: str,
        *,
        market: Market | str = Market.FUTURES,
        limit: int = 500,
        start_time: int | None = None,
        end_time: int | None = None,
    ) -> list[Candle]:
        """Return strictly validated candles ordered oldest to newest."""

        market_name = Market.parse(market)
        exchange_symbol = normalize_chart_symbol(symbol, market=market_name)
        interval_name = str(interval).strip()
        if interval_name not in VALID_INTERVALS:
            raise ValueError(
                f"unsupported candle interval; expected one of: "
                f"{', '.join(sorted(VALID_INTERVALS))}"
            )
        candle_limit = _input_int(
            limit, "limit", minimum=1, maximum=MAX_CANDLE_LIMIT
        )
        normalized_start = _optional_timestamp(start_time, "start_time")
        normalized_end = _optional_timestamp(end_time, "end_time")
        if (
            normalized_start is not None
            and normalized_end is not None
            and normalized_end < normalized_start
        ):
            raise ValueError("end_time cannot precede start_time")

        path = (
            "/openApi/swap/v3/quote/klines"
            if market_name is Market.FUTURES
            else "/openApi/spot/v2/market/kline"
        )
        raw = self._get(
            path,
            {
                "symbol": exchange_symbol,
                "interval": interval_name,
                "limit": candle_limit,
                "startTime": normalized_start,
                "endTime": normalized_end,
            },
        )
        if not isinstance(raw, list):
            raise ChartResponseError("BingX candle data must be a list")
        candles = [_parse_candle(item, interval_name) for item in raw]
        candles.sort(key=lambda item: item.open_time)
        seen: set[int] = set()
        for candle in candles:
            if candle.open_time in seen:
                raise ChartResponseError(
                    f"BingX returned duplicate candle {candle.open_time}"
                )
            seen.add(candle.open_time)
        return candles

    def candle_payload(
        self,
        symbol: str,
        interval: str,
        *,
        market: Market | str = Market.FUTURES,
        limit: int = 500,
        start_time: int | None = None,
        end_time: int | None = None,
        include_indicators: bool = True,
        ma_period: int = 20,
        ema_period: int = 20,
        boll_period: int = 20,
        boll_deviations: Decimal | int | float | str = Decimal("2"),
        sar_step: Decimal | int | float | str = Decimal("0.02"),
        sar_max: Decimal | int | float | str = Decimal("0.2"),
    ) -> dict[str, Any]:
        """Build the response for ``GET /api/market/candles``.

        The method is an integration convenience; exchange access and
        calculations remain independently testable through ``candles()`` and
        ``calculate_indicators()``.
        """

        market_name = Market.parse(market)
        exchange_symbol = normalize_chart_symbol(symbol, market=market_name)
        items = self.candles(
            exchange_symbol,
            interval,
            market=market_name,
            limit=limit,
            start_time=start_time,
            end_time=end_time,
        )
        chart_items = [item.to_api_dict() for item in items]
        response: dict[str, Any] = {
            "symbol": exchange_symbol.replace("-", ""),
            "exchange_symbol": exchange_symbol,
            "market": market_name.value,
            "interval": str(interval).strip(),
            # ``items`` matches the terminal's generic collection reader.
            # ``candles`` is retained as an explicit domain alias.
            "items": chart_items,
            "candles": chart_items,
        }
        if include_indicators:
            calculated = calculate_indicators(
                items,
                ma_period=ma_period,
                ema_period=ema_period,
                boll_period=boll_period,
                boll_deviations=boll_deviations,
                sar_step=sar_step,
                sar_max=sar_max,
            )
            response["indicators"] = calculated.to_api_dict(items)
            response["indicator_meta"] = {
                "avl": {
                    "name": "Average Value Line",
                    "source": "typical_price",
                    "weight": "volume",
                    "reset": "00:00 UTC",
                }
            }
        return response


def _optional_timestamp(value: Any, name: str) -> int | None:
    if value is None:
        return None
    return _input_int(
        value, name, minimum=1, maximum=9_999_999_999_999
    )


def _list_container(data: Any, key: str) -> list[Any]:
    if isinstance(data, list):
        return data
    if isinstance(data, Mapping) and isinstance(data.get(key), list):
        return data[key]
    raise ChartResponseError(f"BingX response is missing the {key} list")


def _asset_pair(symbol: str, market: Market) -> tuple[str, str, str]:
    normalized = normalize_chart_symbol(symbol, market=market)
    base, quote = normalized.rsplit("-", 1)
    return normalized, base, quote


def _status(value: Any) -> bool:
    if value in (1, "1", True, "true", "TRUE"):
        return True
    if value in (0, "0", False, "false", "FALSE"):
        return False
    # Contract status is documented as 0/1, but BingX also returns positive
    # product-specific states (for example 25 for synthetic contracts).  Only
    # the documented value 1 is tradable; other non-negative states are kept
    # out of the active terminal pair list.
    try:
        numeric = int(value)
    except (TypeError, ValueError, OverflowError):
        numeric = -1
    if numeric >= 0 and str(value).strip() in {str(numeric), f"{numeric}.0"}:
        return numeric == 1
    raise ChartResponseError("symbol status is invalid")


def _optional_precision(value: Any, name: str) -> int | None:
    if value is None or value == "":
        return None
    return _response_int(value, name, minimum=0)


def _optional_positive_int(value: Any, name: str) -> int | None:
    if value is None or value == "":
        return None
    return _response_int(value, name, minimum=1)


def _parse_futures_symbol(item: Mapping[str, Any]) -> MarketSymbol:
    normalized, base, quote = _asset_pair(str(item.get("symbol", "")), Market.FUTURES)
    active = _status(item.get("status"))
    api_open = item.get("apiStateOpen")
    if api_open is not None:
        active = active and _status(api_open)
    return MarketSymbol(
        symbol=normalized,
        market=Market.FUTURES,
        active=active,
        base_asset=str(item.get("asset") or base).strip().upper(),
        quote_asset=str(item.get("currency") or quote).strip().upper(),
        price_precision=_optional_precision(
            item.get("pricePrecision"), "pricePrecision"
        ),
        quantity_precision=_optional_precision(
            item.get("quantityPrecision"), "quantityPrecision"
        ),
        min_quantity=_optional_decimal(
            item.get("tradeMinQuantity"),
            "tradeMinQuantity",
            positive=True,
        ),
        min_notional=_optional_decimal(
            item.get("tradeMinUSDT"), "tradeMinUSDT", positive=True
        ),
        max_long_leverage=_optional_positive_int(
            item.get("maxLongLeverage"), "maxLongLeverage"
        ),
        max_short_leverage=_optional_positive_int(
            item.get("maxShortLeverage"), "maxShortLeverage"
        ),
        maker_fee_rate=_optional_decimal(
            item.get("makerFeeRate"), "makerFeeRate", nonnegative=True
        ),
        taker_fee_rate=_optional_decimal(
            item.get("takerFeeRate"), "takerFeeRate", nonnegative=True
        ),
    )


def _parse_spot_symbol(item: Mapping[str, Any]) -> MarketSymbol:
    normalized, base, quote = _asset_pair(str(item.get("symbol", "")), Market.SPOT)
    active = _status(item.get("status"))
    for field in ("apiStateBuy", "apiStateSell"):
        if item.get(field) is not None:
            active = active and _status(item.get(field))
    return MarketSymbol(
        symbol=normalized,
        market=Market.SPOT,
        active=active,
        base_asset=base,
        quote_asset=quote,
        tick_size=_optional_decimal(item.get("tickSize"), "tickSize", positive=True),
        step_size=_optional_decimal(item.get("stepSize"), "stepSize", positive=True),
        min_quantity=_optional_decimal(
            item.get("minQty"), "minQty", nonnegative=True
        ),
        min_notional=_optional_decimal(
            item.get("minNotional"), "minNotional", positive=True
        ),
    )


def _derived_close_time(open_time: Any, interval: str) -> int:
    timestamp = _response_int(open_time, "open_time", minimum=1)
    if interval == "1M":
        try:
            opened = datetime.fromtimestamp(timestamp / 1_000, tz=UTC)
        except (ValueError, OverflowError, OSError) as exc:
            raise ChartResponseError("open_time is outside supported range") from exc
        next_month = (
            datetime(opened.year + 1, 1, 1, tzinfo=UTC)
            if opened.month == 12
            else datetime(opened.year, opened.month + 1, 1, tzinfo=UTC)
        )
        return int(next_month.timestamp() * 1_000) - 1
    duration = _INTERVAL_MILLISECONDS.get(interval)
    if duration is None:
        raise ChartResponseError("cannot derive candle close_time")
    return timestamp + duration - 1


def _parse_candle(value: Any, interval: str) -> Candle:
    # BingX Spot currently follows the documented array shape.  The live Swap
    # v3 endpoint returns compact objects instead, so both official shapes are
    # accepted and normalized to one strict model.
    if isinstance(value, Mapping):
        open_time = value.get("time", value.get("openTime"))
        close_time = value.get("closeTime")
        if close_time is None:
            close_time = _derived_close_time(open_time, interval)
        return Candle(
            open_time=open_time,
            open=value.get("open"),
            high=value.get("high"),
            low=value.get("low"),
            close=value.get("close"),
            volume=value.get("volume"),
            close_time=close_time,
            quote_volume=value.get("quoteVolume"),
        )
    if isinstance(value, (list, tuple)) and len(value) >= 8:
        return Candle(
            open_time=value[0],
            open=value[1],
            high=value[2],
            low=value[3],
            close=value[4],
            volume=value[5],
            close_time=value[6],
            quote_volume=value[7],
        )
    raise ChartResponseError("BingX returned an invalid candle item")


def simple_moving_average(
    values: Sequence[Decimal | int | float | str], period: int
) -> tuple[Decimal | None, ...]:
    """Return a same-length SMA series, using ``None`` during warm-up."""

    window = _period(period, "period")
    normalized = [
        _finite_decimal(value, "moving-average value") for value in values
    ]
    result: list[Decimal | None] = [None] * len(normalized)
    running = Decimal("0")
    for index, value in enumerate(normalized):
        running += value
        if index >= window:
            running -= normalized[index - window]
        if index + 1 >= window:
            result[index] = running / Decimal(window)
    return tuple(result)


def exponential_moving_average(
    values: Sequence[Decimal | int | float | str], period: int
) -> tuple[Decimal | None, ...]:
    """Return an EMA seeded with the first complete period's SMA."""

    window = _period(period, "period")
    normalized = [
        _finite_decimal(value, "moving-average value") for value in values
    ]
    result: list[Decimal | None] = [None] * len(normalized)
    if len(normalized) < window:
        return tuple(result)
    seed = sum(normalized[:window], Decimal("0")) / Decimal(window)
    result[window - 1] = seed
    multiplier = Decimal("2") / Decimal(window + 1)
    previous = seed
    for index in range(window, len(normalized)):
        previous = (normalized[index] - previous) * multiplier + previous
        result[index] = previous
    return tuple(result)


def bollinger_bands(
    values: Sequence[Decimal | int | float | str],
    period: int = 20,
    deviations: Decimal | int | float | str = Decimal("2"),
) -> BollingerBands:
    """Return population-standard-deviation Bollinger Bands."""

    window = _period(period, "period")
    multiplier = _finite_decimal(deviations, "deviations", positive=True)
    normalized = [_finite_decimal(value, "Bollinger value") for value in values]
    middle: list[Decimal | None] = [None] * len(normalized)
    upper: list[Decimal | None] = [None] * len(normalized)
    lower: list[Decimal | None] = [None] * len(normalized)
    for index in range(window - 1, len(normalized)):
        sample = normalized[index - window + 1 : index + 1]
        mean = sum(sample, Decimal("0")) / Decimal(window)
        variance = (
            sum(((value - mean) ** 2 for value in sample), Decimal("0"))
            / Decimal(window)
        )
        with localcontext() as context:
            context.prec = max(context.prec, 34)
            deviation = variance.sqrt() * multiplier
        middle[index] = mean
        upper[index] = mean + deviation
        lower[index] = mean - deviation
    return BollingerBands(tuple(middle), tuple(upper), tuple(lower))


def parabolic_sar(
    candles: Sequence[Candle],
    *,
    step: Decimal | int | float | str = Decimal("0.02"),
    maximum: Decimal | int | float | str = Decimal("0.2"),
) -> tuple[Decimal | None, ...]:
    """Return Wilder-style Parabolic SAR aligned with the input candles."""

    acceleration_step = _finite_decimal(step, "SAR step", positive=True)
    acceleration_max = _finite_decimal(maximum, "SAR maximum", positive=True)
    if acceleration_step > acceleration_max or acceleration_max > 1:
        raise ValueError("SAR requires 0 < step <= maximum <= 1")
    if not candles:
        return ()
    if len(candles) == 1:
        return (None,)

    rising = candles[1].close >= candles[0].close
    current = candles[0].low if rising else candles[0].high
    extreme = candles[0].high if rising else candles[0].low
    acceleration = acceleration_step
    result: list[Decimal | None] = [current]

    for index in range(1, len(candles)):
        candidate = current + acceleration * (extreme - current)
        if rising:
            candidate = min(candidate, candles[index - 1].low)
            if index > 1:
                candidate = min(candidate, candles[index - 2].low)
            if candles[index].low < candidate:
                rising = False
                candidate = extreme
                extreme = candles[index].low
                acceleration = acceleration_step
            elif candles[index].high > extreme:
                extreme = candles[index].high
                acceleration = min(
                    acceleration + acceleration_step, acceleration_max
                )
        else:
            candidate = max(candidate, candles[index - 1].high)
            if index > 1:
                candidate = max(candidate, candles[index - 2].high)
            if candles[index].high > candidate:
                rising = True
                candidate = extreme
                extreme = candles[index].high
                acceleration = acceleration_step
            elif candles[index].low < extreme:
                extreme = candles[index].low
                acceleration = min(
                    acceleration + acceleration_step, acceleration_max
                )
        current = candidate
        result.append(current)
    return tuple(result)


def average_value_line(
    candles: Sequence[Candle],
) -> tuple[Decimal | None, ...]:
    """Return the daily volume-weighted Average Value Line.

    For each candle, ``typical = (high + low + close) / 3`` and
    ``AVL = Σ(typical × volume) / Σ(volume)``.  Both cumulative sums reset when
    the candle's UTC date changes.  A zero-volume session has no defined
    average and therefore yields ``None`` until its first non-zero candle.
    """

    result: list[Decimal | None] = []
    session: tuple[int, int, int] | None = None
    weighted_value = Decimal("0")
    cumulative_volume = Decimal("0")
    for candle in candles:
        opened = datetime.fromtimestamp(candle.open_time // 1_000, tz=UTC)
        candle_session = (opened.year, opened.month, opened.day)
        if candle_session != session:
            session = candle_session
            weighted_value = Decimal("0")
            cumulative_volume = Decimal("0")
        typical = (candle.high + candle.low + candle.close) / Decimal("3")
        weighted_value += typical * candle.volume
        cumulative_volume += candle.volume
        result.append(
            weighted_value / cumulative_volume
            if cumulative_volume > 0
            else None
        )
    return tuple(result)


def calculate_indicators(
    candles: Sequence[Candle],
    *,
    ma_period: int = 20,
    ema_period: int = 20,
    boll_period: int = 20,
    boll_deviations: Decimal | int | float | str = Decimal("2"),
    sar_step: Decimal | int | float | str = Decimal("0.02"),
    sar_max: Decimal | int | float | str = Decimal("0.2"),
) -> IndicatorSet:
    """Calculate all five terminal indicators from one candle sequence."""

    closes = [candle.close for candle in candles]
    return IndicatorSet(
        ma=simple_moving_average(closes, ma_period),
        ema=exponential_moving_average(closes, ema_period),
        boll=bollinger_bands(closes, boll_period, boll_deviations),
        sar=parabolic_sar(candles, step=sar_step, maximum=sar_max),
        avl=average_value_line(candles),
    )


__all__ = [
    "BingXChartClient",
    "BollingerBands",
    "Candle",
    "ChartAPIError",
    "ChartDataError",
    "ChartHTTPError",
    "ChartNetworkError",
    "ChartResponseError",
    "IndicatorSet",
    "Market",
    "MarketSymbol",
    "FundingSnapshot",
    "OrderBookLevel",
    "OrderBookSnapshot",
    "VALID_INTERVALS",
    "average_value_line",
    "bollinger_bands",
    "calculate_indicators",
    "compact_symbol",
    "exponential_moving_average",
    "normalize_chart_symbol",
    "parabolic_sar",
    "simple_moving_average",
]
