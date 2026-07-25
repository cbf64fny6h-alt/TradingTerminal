"""Credential-free BingX WebSocket market data exposed as local SSE.

The native application never connects its web view directly to the exchange.
This module opens BingX's public market-data WebSocket from the private Python
backend, validates and normalizes the messages, and emits JSON objects that the
same-origin UI can consume with ``EventSource``.

Official BingX WebSocket references checked on 2026-07-18:

* USDT-M perpetual: ``wss://open-api-swap.bingx.com/swap-market``
* Spot: ``wss://open-api-ws.bingx.com/market``
* subscription: ``{"id", "reqType": "sub", "dataType"}``
* application messages are GZIP compressed and require ``Ping``/``Pong``

Spot minute intervals use ``1min``/``3min``/... on WebSocket while the
terminal's public contract remains ``1m``/``3m``/... for both markets.
"""

from __future__ import annotations

import asyncio
import json
import math
import time
import uuid
import zlib
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol

from websockets.asyncio.client import connect as websocket_connect

from .charts import (
    SOURCE_HEADER_VALUE,
    VALID_INTERVALS,
    Candle,
    ChartResponseError,
    Market,
    normalize_chart_symbol,
)


FUTURES_WEBSOCKET_URL = "wss://open-api-swap.bingx.com/swap-market"
SPOT_WEBSOCKET_URL = "wss://open-api-ws.bingx.com/market"
MAX_WIRE_BYTES = 1 * 1024 * 1024
MAX_MESSAGE_BYTES = 2 * 1024 * 1024
DEFAULT_RECEIVE_TIMEOUT = 25.0
DEFAULT_INITIAL_BACKOFF = 1.0
DEFAULT_MAX_BACKOFF = 20.0

_SPOT_INTERVALS = {
    "1m": "1min",
    "3m": "3min",
    "5m": "5min",
    "15m": "15min",
    "30m": "30min",
    "1h": "60min",
    "2h": "2hour",
    "4h": "4hour",
    "6h": "6hour",
    "8h": "8hour",
    "12h": "12hour",
    "1d": "1day",
    "3d": "3day",
    "1w": "1week",
    "1M": "1mon",
}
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
_SPOT_CANDLE_TIMEZONE = timezone(timedelta(hours=8))


class MarketStreamError(RuntimeError):
    """A safe, non-credential-bearing streaming failure."""


class MarketStreamProtocolError(MarketStreamError):
    """BingX sent a malformed or inconsistent WebSocket message."""


class _WebSocket(Protocol):
    async def recv(self) -> str | bytes: ...

    async def send(self, message: str | bytes) -> None: ...

    async def close(
        self, code: int = 1000, reason: str = ""
    ) -> None: ...


Connector = Callable[..., AbstractAsyncContextManager[_WebSocket]]
Sleeper = Callable[[float], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class MarketSubscription:
    """A fully validated public BingX subscription."""

    symbol: str
    compact_symbol: str
    market: Market
    interval: str
    websocket_interval: str
    endpoint: str
    kline_channel: str
    ticker_channel: str

    @classmethod
    def create(
        cls,
        symbol: str,
        interval: str,
        *,
        market: Market | str = Market.FUTURES,
    ) -> "MarketSubscription":
        market_name = Market.parse(market)
        exchange_symbol = normalize_chart_symbol(symbol, market=market_name)
        normalized_interval = str(interval).strip()
        if normalized_interval not in VALID_INTERVALS:
            raise ValueError(
                "unsupported candle interval; expected one of: "
                f"{', '.join(sorted(VALID_INTERVALS))}"
            )
        websocket_interval = (
            _SPOT_INTERVALS.get(normalized_interval, normalized_interval)
            if market_name is Market.SPOT
            else normalized_interval
        )
        endpoint = (
            SPOT_WEBSOCKET_URL
            if market_name is Market.SPOT
            else FUTURES_WEBSOCKET_URL
        )
        return cls(
            symbol=exchange_symbol,
            compact_symbol=exchange_symbol.replace("-", ""),
            market=market_name,
            interval=normalized_interval,
            websocket_interval=websocket_interval,
            endpoint=endpoint,
            kline_channel=(
                f"{exchange_symbol}@kline_{websocket_interval}"
            ),
            ticker_channel=f"{exchange_symbol}@ticker",
        )


def _bounded_gzip_decode(raw: bytes) -> str:
    if len(raw) > MAX_WIRE_BYTES:
        raise MarketStreamProtocolError(
            "BingX WebSocket frame exceeded the safe size limit"
        )
    try:
        decompressor = zlib.decompressobj(16 + zlib.MAX_WBITS)
        decoded = decompressor.decompress(raw, MAX_MESSAGE_BYTES + 1)
        if (
            len(decoded) > MAX_MESSAGE_BYTES
            or decompressor.unconsumed_tail
        ):
            raise MarketStreamProtocolError(
                "BingX WebSocket message exceeded the safe size limit"
            )
        if not decompressor.eof:
            raise MarketStreamProtocolError(
                "BingX WebSocket message was truncated"
            )
        if decompressor.unused_data:
            raise MarketStreamProtocolError(
                "BingX WebSocket message contained trailing data"
            )
        decoded += decompressor.flush(
            MAX_MESSAGE_BYTES + 1 - len(decoded)
        )
        if len(decoded) > MAX_MESSAGE_BYTES:
            raise MarketStreamProtocolError(
                "BingX WebSocket message exceeded the safe size limit"
            )
        return decoded.decode("utf-8")
    except MarketStreamProtocolError:
        raise
    except (UnicodeDecodeError, zlib.error) as exc:
        raise MarketStreamProtocolError(
            "BingX WebSocket message was not valid GZIP UTF-8"
        ) from exc


def decode_wire_message(raw: str | bytes) -> str:
    """Decode one BingX application message with bounded expansion."""

    if isinstance(raw, bytes):
        return _bounded_gzip_decode(raw)
    if not isinstance(raw, str):
        raise MarketStreamProtocolError(
            "BingX WebSocket message had an unsupported frame type"
        )
    # BingX documents binary GZIP frames.  Tolerate a small text heartbeat so
    # a server-side heartbeat format migration doesn't create a reconnect loop.
    if len(raw.encode("utf-8")) > 64 or "ping" not in raw.casefold():
        raise MarketStreamProtocolError(
            "BingX WebSocket sent an unexpected text frame"
        )
    return raw


def _is_heartbeat(text: str, market: Market) -> bool:
    normalized = text.strip()
    if normalized == "Ping":
        return True
    return market is Market.SPOT and "ping" in normalized.casefold()


def _mapping(value: Any, name: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise MarketStreamProtocolError(f"{name} must be an object")
    return value


def _first_mapping(value: Any, name: str) -> Mapping[str, Any]:
    if isinstance(value, Mapping):
        return value
    if (
        isinstance(value, list)
        and value
        and isinstance(value[0], Mapping)
    ):
        return value[0]
    raise MarketStreamProtocolError(f"{name} must contain an object")


def _decimal(
    value: Any,
    name: str,
    *,
    positive: bool = False,
    nonnegative: bool = False,
) -> Decimal:
    if isinstance(value, bool):
        raise MarketStreamProtocolError(f"{name} must be numeric")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise MarketStreamProtocolError(f"{name} must be numeric") from exc
    if not result.is_finite():
        raise MarketStreamProtocolError(f"{name} must be finite")
    if positive and result <= 0:
        raise MarketStreamProtocolError(f"{name} must be greater than zero")
    if nonnegative and result < 0:
        raise MarketStreamProtocolError(f"{name} cannot be negative")
    return result


def _api_number(value: Decimal) -> float:
    result = float(value)
    if not math.isfinite(result):
        raise MarketStreamProtocolError(
            "BingX WebSocket numeric value was outside JSON range"
        )
    return result


def _percentage(value: Any, name: str) -> Decimal:
    normalized = str(value).strip()
    if normalized.endswith("%"):
        normalized = normalized[:-1].strip()
    return _decimal(normalized, name)


def _timestamp(value: Any, name: str) -> int:
    if isinstance(value, bool):
        raise MarketStreamProtocolError(f"{name} must be an integer")
    try:
        result = int(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise MarketStreamProtocolError(f"{name} must be an integer") from exc
    if str(value).strip() not in {str(result), f"{result}.0"} or result <= 0:
        raise MarketStreamProtocolError(f"{name} must be a positive integer")
    return result


def _next_month(open_time: int, market: Market) -> int:
    candle_timezone = (
        _SPOT_CANDLE_TIMEZONE if market is Market.SPOT else UTC
    )
    current = datetime.fromtimestamp(
        open_time / 1_000, candle_timezone
    )
    if current.month == 12:
        following = current.replace(
            year=current.year + 1,
            month=1,
            day=1,
            hour=0,
            minute=0,
            second=0,
            microsecond=0,
        )
    else:
        following = current.replace(
            month=current.month + 1,
            day=1,
            hour=0,
            minute=0,
            second=0,
            microsecond=0,
        )
    return int(following.timestamp() * 1_000)


def _derived_close_time(
    open_time: int, interval: str, *, market: Market
) -> int:
    if interval == "1M":
        return _next_month(open_time, market) - 1
    duration = _INTERVAL_MILLISECONDS.get(interval)
    if duration is None:
        raise MarketStreamProtocolError("unsupported WebSocket interval")
    return open_time + duration - 1


def _extract_kline(
    payload: Mapping[str, Any],
    subscription: MarketSubscription,
) -> Mapping[str, Any]:
    data = payload.get("data")
    if isinstance(data, Mapping) and isinstance(data.get("K"), Mapping):
        return _mapping(data["K"], "data.K")
    # The live USDT-M stream currently returns a compact array:
    # {"s":"BTC-USDT","data":[{"T", "o", "h", "l", "c", "v"}]}.
    # Its T is the candle's aligned open boundary.
    return _first_mapping(data, "data")


def _parse_candle(
    payload: Mapping[str, Any],
    subscription: MarketSubscription,
) -> dict[str, Any]:
    kline = _extract_kline(payload, subscription)
    message_symbol = str(
        kline.get("s")
        or payload.get("s")
        or (
            payload.get("data", {}).get("s")
            if isinstance(payload.get("data"), Mapping)
            else ""
        )
    ).strip().upper()
    if message_symbol and message_symbol != subscription.symbol:
        raise MarketStreamProtocolError(
            "BingX WebSocket candle symbol did not match subscription"
        )

    if kline.get("t") is not None:
        open_time = _timestamp(kline.get("t"), "kline open time")
        derived_close_time = _derived_close_time(
            open_time,
            subscription.interval,
            market=subscription.market,
        )
        # The live spot ``1mon`` channel currently reports T=t+59_999
        # despite returning a full monthly OHLCV candle. Normalize that
        # gateway quirk to the actual next month boundary.
        close_time = (
            derived_close_time
            if subscription.interval == "1M"
            else _timestamp(
                kline.get("T")
                if kline.get("T") is not None
                else derived_close_time,
                "kline close time",
            )
        )
    else:
        # Observed compact futures messages only expose T; it is aligned to
        # the candle start, so derive the closing boundary from the interval.
        open_time = _timestamp(kline.get("T"), "kline time")
        close_time = _derived_close_time(
            open_time,
            subscription.interval,
            market=subscription.market,
        )

    try:
        candle = Candle(
            open_time=open_time,
            close_time=close_time,
            open=_decimal(kline.get("o"), "open", positive=True),
            high=_decimal(kline.get("h"), "high", positive=True),
            low=_decimal(kline.get("l"), "low", positive=True),
            close=_decimal(kline.get("c"), "close", positive=True),
            volume=_decimal(kline.get("v"), "volume", nonnegative=True),
            quote_volume=(
                None
                if kline.get("q") in (None, "")
                else _decimal(
                    kline.get("q"),
                    "quote volume",
                    nonnegative=True,
                )
            ),
        )
    except ChartResponseError as exc:
        raise MarketStreamProtocolError(str(exc)) from exc
    return candle.to_api_dict()


def _parse_ticker(
    payload: Mapping[str, Any],
    subscription: MarketSubscription,
    *,
    now_ms: int,
) -> dict[str, Any]:
    ticker = _first_mapping(payload.get("data"), "data")
    message_symbol = str(
        ticker.get("s") or payload.get("s") or ""
    ).strip().upper()
    if message_symbol and message_symbol != subscription.symbol:
        raise MarketStreamProtocolError(
            "BingX WebSocket ticker symbol did not match subscription"
        )

    timestamp_value = (
        ticker.get("T")
        or ticker.get("E")
        or ticker.get("C")
        or payload.get("timestamp")
    )
    event_time = (
        now_ms
        if timestamp_value in (None, "")
        else _timestamp(timestamp_value, "ticker time")
    )
    last = _decimal(ticker.get("c"), "last price", positive=True)
    high = _decimal(ticker.get("h"), "24h high", positive=True)
    low = _decimal(ticker.get("l"), "24h low", positive=True)
    volume = _decimal(ticker.get("v"), "24h volume", nonnegative=True)
    change = _decimal(ticker.get("p"), "price change")
    change_percent = _percentage(
        ticker.get("P"), "price change percent"
    )
    return {
        "event_time": event_time,
        "last": _api_number(last),
        "high_24h": _api_number(high),
        "low_24h": _api_number(low),
        "volume_24h": _api_number(volume),
        "price_change": _api_number(change),
        "price_change_percent": _api_number(change_percent),
    }


def parse_market_message(
    text: str,
    subscription: MarketSubscription,
    *,
    now_ms: int | None = None,
) -> dict[str, Any] | None:
    """Validate one decoded BingX message and normalize it for the UI."""

    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise MarketStreamProtocolError(
            "BingX WebSocket returned malformed JSON"
        ) from exc
    if not isinstance(payload, Mapping):
        raise MarketStreamProtocolError(
            "BingX WebSocket JSON root must be an object"
        )

    code = payload.get("code")
    if code not in (None, 0, "0"):
        raise MarketStreamProtocolError(
            "BingX WebSocket rejected the market subscription"
        )
    data_type = str(payload.get("dataType") or "")
    if not data_type or payload.get("data") in (None, "", [], {}):
        # Successful subscription acknowledgement.
        return None
    current_ms = int(time.time() * 1_000) if now_ms is None else int(now_ms)
    common = {
        "symbol": subscription.compact_symbol,
        "exchange_symbol": subscription.symbol,
        "market": subscription.market.value,
        "interval": subscription.interval,
        "received_at": current_ms,
    }
    if data_type == subscription.kline_channel:
        return {
            "type": "candle",
            **common,
            "candle": _parse_candle(payload, subscription),
        }
    if data_type == subscription.ticker_channel:
        return {
            "type": "ticker",
            **common,
            "ticker": _parse_ticker(
                payload, subscription, now_ms=current_ms
            ),
        }
    # A server may send an administrative message without a dataType or a
    # late message for a just-unsubscribed channel. It carries no chart data.
    return None


def encode_sse_event(event: Mapping[str, Any]) -> bytes:
    """Serialize an internal event as a safe Server-Sent Event frame."""

    event_type = str(event.get("type") or "message")
    if (
        not event_type
        or len(event_type) > 32
        or not all(
            character.isascii()
            and (character.isalnum() or character in "_-")
            for character in event_type
        )
    ):
        raise ValueError("invalid SSE event type")
    data = json.dumps(
        dict(event),
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    )
    return f"event: {event_type}\ndata: {data}\n\n".encode("utf-8")


class BingXMarketStream:
    """Reconnectable, credential-free BingX public WebSocket stream."""

    def __init__(
        self,
        *,
        connector: Connector | None = None,
        receive_timeout: float = DEFAULT_RECEIVE_TIMEOUT,
        initial_backoff: float = DEFAULT_INITIAL_BACKOFF,
        max_backoff: float = DEFAULT_MAX_BACKOFF,
        sleeper: Sleeper = asyncio.sleep,
    ) -> None:
        self._connector = connector or websocket_connect
        self._receive_timeout = float(receive_timeout)
        self._initial_backoff = float(initial_backoff)
        self._max_backoff = float(max_backoff)
        if not 1 <= self._receive_timeout <= 120:
            raise ValueError(
                "receive_timeout must be between 1 and 120 seconds"
            )
        if not 0 < self._initial_backoff <= self._max_backoff <= 120:
            raise ValueError("invalid reconnect backoff range")
        self._sleeper = sleeper
        self._stopped = asyncio.Event()
        self._active: set[_WebSocket] = set()

    @staticmethod
    def subscription(
        symbol: str,
        interval: str,
        *,
        market: Market | str = Market.FUTURES,
    ) -> MarketSubscription:
        return MarketSubscription.create(
            symbol, interval, market=market
        )

    def _open(self, subscription: MarketSubscription):
        return self._connector(
            subscription.endpoint,
            additional_headers={
                "X-SOURCE-KEY": SOURCE_HEADER_VALUE,
            },
            user_agent_header="CryptET-Terminal/0.8.1",
            compression=None,
            open_timeout=8,
            close_timeout=3,
            ping_interval=None,
            ping_timeout=None,
            max_size=MAX_WIRE_BYTES,
            max_queue=8,
        )

    async def _wait_or_stop(self, delay: float) -> None:
        sleep_task = asyncio.create_task(self._sleeper(delay))
        stop_task = asyncio.create_task(self._stopped.wait())
        done, pending = await asyncio.wait(
            {sleep_task, stop_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        for task in done:
            task.result()

    async def events(
        self, subscription: MarketSubscription
    ) -> AsyncIterator[dict[str, Any]]:
        """Yield normalized events until the local client disconnects."""

        failures = 0
        sequence = 0
        while not self._stopped.is_set():
            yield {
                "type": "status",
                "status": "connecting",
                "symbol": subscription.compact_symbol,
                "market": subscription.market.value,
                "interval": subscription.interval,
            }
            socket: _WebSocket | None = None
            try:
                async with self._open(subscription) as socket:
                    self._active.add(socket)
                    for channel in (
                        subscription.kline_channel,
                        subscription.ticker_channel,
                    ):
                        await socket.send(
                            json.dumps(
                                {
                                    "id": str(uuid.uuid4()),
                                    "reqType": "sub",
                                    "dataType": channel,
                                },
                                separators=(",", ":"),
                            )
                        )
                    yield {
                        "type": "status",
                        "status": "connected",
                        "symbol": subscription.compact_symbol,
                        "market": subscription.market.value,
                        "interval": subscription.interval,
                    }
                    while not self._stopped.is_set():
                        raw = await asyncio.wait_for(
                            socket.recv(),
                            timeout=self._receive_timeout,
                        )
                        text = decode_wire_message(raw)
                        if _is_heartbeat(text, subscription.market):
                            await socket.send("Pong")
                            continue
                        event = parse_market_message(
                            text, subscription
                        )
                        if event is None:
                            continue
                        failures = 0
                        sequence += 1
                        event["sequence"] = sequence
                        yield event
                if self._stopped.is_set():
                    return
                raise MarketStreamError(
                    "BingX WebSocket closed unexpectedly"
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if self._stopped.is_set():
                    return
                failures += 1
                delay = min(
                    self._max_backoff,
                    self._initial_backoff
                    * (2 ** min(failures - 1, 20)),
                )
                yield {
                    "type": "status",
                    "status": "reconnecting",
                    "symbol": subscription.compact_symbol,
                    "market": subscription.market.value,
                    "interval": subscription.interval,
                    "attempt": failures,
                    "retry_in": delay,
                    "reason": (
                        "upstream_protocol"
                        if isinstance(exc, MarketStreamProtocolError)
                        else "upstream_unavailable"
                    ),
                }
                await self._wait_or_stop(delay)
            finally:
                if socket is not None:
                    self._active.discard(socket)

    async def close(self) -> None:
        """Stop reconnect loops and close upstream sockets during app exit."""

        if self._stopped.is_set():
            return
        self._stopped.set()
        sockets = tuple(self._active)
        if sockets:
            await asyncio.gather(
                *(
                    socket.close(
                        code=1001,
                        reason="CryptET terminal is closing",
                    )
                    for socket in sockets
                ),
                return_exceptions=True,
            )
        self._active.clear()


async def sse_market_events(
    stream: BingXMarketStream,
    subscription: MarketSubscription,
) -> AsyncIterator[bytes]:
    """Convert normalized market events to a local ``text/event-stream``."""

    # Browsers use this delay if the loopback HTTP connection itself is lost.
    yield b"retry: 2000\n\n"
    async for event in stream.events(subscription):
        yield encode_sse_event(event)
