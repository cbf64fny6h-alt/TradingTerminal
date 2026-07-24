import asyncio
import gzip
import json
import unittest

from trading_app.api import create_app
from trading_app.charts import VALID_INTERVALS
from trading_app.market_stream import (
    FUTURES_WEBSOCKET_URL,
    SPOT_WEBSOCKET_URL,
    BingXMarketStream,
    MarketStreamProtocolError,
    MarketSubscription,
    decode_wire_message,
    encode_sse_event,
    parse_market_message,
)


def _compressed(value) -> bytes:
    text = value if isinstance(value, str) else json.dumps(value)
    return gzip.compress(text.encode("utf-8"))


class _Socket:
    def __init__(self, messages=()) -> None:
        self.messages = list(messages)
        self.sent = []
        self.closed = False
        self.wait_forever = asyncio.Event()

    async def recv(self):
        if self.messages:
            return self.messages.pop(0)
        await self.wait_forever.wait()
        raise OSError("closed")

    async def send(self, message):
        self.sent.append(message)

    async def close(self, code=1000, reason=""):
        self.closed = True
        self.wait_forever.set()


class _Connection:
    def __init__(self, socket=None, error=None) -> None:
        self.socket = socket
        self.error = error

    async def __aenter__(self):
        if self.error is not None:
            raise self.error
        return self.socket

    async def __aexit__(self, exc_type, exc, traceback):
        if self.socket is not None:
            await self.socket.close()


class _Connector:
    def __init__(self, *connections) -> None:
        self.connections = list(connections)
        self.calls = []

    def __call__(self, endpoint, **kwargs):
        self.calls.append((endpoint, kwargs))
        if not self.connections:
            raise AssertionError("unexpected reconnect")
        return self.connections.pop(0)


class _TerminalStub:
    started = False
    stopped = False

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True

    def status(self):
        return {}


class _FiniteStream:
    closed = False

    @staticmethod
    def subscription(symbol, interval, *, market):
        return MarketSubscription.create(symbol, interval, market=market)

    async def events(self, subscription):
        yield {
            "type": "status",
            "status": "connected",
            "symbol": subscription.compact_symbol,
        }

    async def close(self):
        self.closed = True


class MarketSubscriptionTests(unittest.TestCase):
    def test_futures_and_spot_use_official_channels(self) -> None:
        futures = MarketSubscription.create(
            "btcusdt", "1m", market="futures"
        )
        spot = MarketSubscription.create(
            "BTC/USDT", "1m", market="spot"
        )

        self.assertEqual(futures.endpoint, FUTURES_WEBSOCKET_URL)
        self.assertEqual(futures.kline_channel, "BTC-USDT@kline_1m")
        self.assertEqual(spot.endpoint, SPOT_WEBSOCKET_URL)
        self.assertEqual(spot.kline_channel, "BTC-USDT@kline_1min")
        self.assertEqual(spot.interval, "1m")
        self.assertEqual(spot.ticker_channel, "BTC-USDT@ticker")

    def test_every_ui_interval_maps_to_the_live_spot_channel_name(
        self,
    ) -> None:
        expected = {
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
        self.assertEqual(set(expected), set(VALID_INTERVALS))

        for public_interval, websocket_interval in expected.items():
            with self.subTest(interval=public_interval):
                subscription = MarketSubscription.create(
                    "BTCUSDT", public_interval, market="spot"
                )
                self.assertEqual(
                    subscription.websocket_interval,
                    websocket_interval,
                )
                self.assertEqual(
                    subscription.kline_channel,
                    f"BTC-USDT@kline_{websocket_interval}",
                )
                self.assertEqual(
                    subscription.interval, public_interval
                )

    def test_subscription_rejects_untrusted_parameters(self) -> None:
        for symbol, interval, market in (
            ("BTC-USDT?listenKey=secret", "1m", "futures"),
            ("BTC-USDT", "10m", "futures"),
            ("BTC-USDT", "1m", "options"),
        ):
            with self.subTest(
                symbol=symbol, interval=interval, market=market
            ):
                with self.assertRaises(ValueError):
                    MarketSubscription.create(
                        symbol, interval, market=market
                    )


class MarketMessageTests(unittest.TestCase):
    def test_gzip_message_is_decoded(self) -> None:
        self.assertEqual(
            decode_wire_message(_compressed({"code": 0})),
            '{"code": 0}',
        )
        with self.assertRaises(MarketStreamProtocolError):
            decode_wire_message(b"not gzip")
        with self.assertRaises(MarketStreamProtocolError):
            decode_wire_message(_compressed({"code": 0}) + b"trailing")
        with self.assertRaises(MarketStreamProtocolError):
            decode_wire_message(_compressed({"code": 0})[:-2])

    def test_live_compact_futures_candle_shape_is_supported(self) -> None:
        subscription = MarketSubscription.create(
            "BTCUSDT", "1m", market="futures"
        )
        payload = {
            "code": 0,
            "dataType": "BTC-USDT@kline_1m",
            "s": "BTC-USDT",
            "data": [
                {
                    "T": 1_784_400_060_000,
                    "o": "118200.1",
                    "h": "118250.2",
                    "l": "118190.0",
                    "c": "118240.5",
                    "v": "12.75",
                }
            ],
        }

        result = parse_market_message(
            json.dumps(payload), subscription, now_ms=1_784_400_070_000
        )

        self.assertEqual(result["type"], "candle")
        self.assertEqual(result["symbol"], "BTCUSDT")
        candle = result["candle"]
        self.assertEqual(candle["open_time"], 1_784_400_060_000)
        self.assertEqual(candle["close_time"], 1_784_400_119_999)
        self.assertEqual(candle["time"], 1_784_400_060)
        self.assertEqual(candle["close"], 118240.5)

    def test_documented_spot_kline_shape_is_supported(self) -> None:
        subscription = MarketSubscription.create(
            "ETHUSDT", "15m", market="spot"
        )
        payload = {
            "code": 0,
            "success": True,
            "dataType": "ETH-USDT@kline_15min",
            "data": {
                "e": "kline",
                "s": "ETH-USDT",
                "K": {
                    "t": 1_700_000_000_000,
                    "T": 1_700_000_899_999,
                    "s": "ETH-USDT",
                    "o": "3000",
                    "h": "3010",
                    "l": "2990",
                    "c": "3005",
                    "v": "20",
                    "q": "60100",
                },
            },
        }

        result = parse_market_message(
            json.dumps(payload), subscription, now_ms=1_700_000_100_000
        )

        self.assertEqual(result["market"], "spot")
        self.assertEqual(result["interval"], "15m")
        self.assertEqual(result["candle"]["quote_volume"], 60100.0)

    def test_spot_monthly_gateway_close_time_is_normalized(self) -> None:
        subscription = MarketSubscription.create(
            "BTCUSDT", "1M", market="spot"
        )
        payload = {
            "code": 0,
            "dataType": "BTC-USDT@kline_1mon",
            "data": {
                "s": "BTC-USDT",
                "K": {
                    # 2026-07-01 00:00 at the spot stream's UTC+8
                    # candle boundary.
                    "t": 1_782_835_200_000,
                    # Live gateway quirk: this is only t + 59_999.
                    "T": 1_782_835_259_999,
                    "s": "BTC-USDT",
                    "o": "58387.671",
                    "h": "65593.42",
                    "l": "57806.33",
                    "c": "64515.25",
                    "v": "39767.95",
                    "q": "2494829265.83",
                },
            },
        }

        result = parse_market_message(
            json.dumps(payload), subscription, now_ms=1
        )

        self.assertEqual(
            result["candle"]["close_time"],
            # 2026-08-01 00:00 UTC+8, minus one millisecond.
            1_785_513_599_999,
        )

    def test_ticker_is_normalized_without_strings_or_nan(self) -> None:
        subscription = MarketSubscription.create(
            "SOLUSDT", "5m", market="futures"
        )
        payload = {
            "code": 0,
            "dataType": "SOL-USDT@ticker",
            "data": {
                "s": "SOL-USDT",
                "T": 1_700_000_000_123,
                "c": "180.5",
                "h": "185",
                "l": "175",
                "v": "100000",
                "p": "-2.5",
                "P": "-1.365",
            },
        }

        result = parse_market_message(
            json.dumps(payload), subscription, now_ms=1
        )

        self.assertEqual(
            result["ticker"],
            {
                "event_time": 1_700_000_000_123,
                "last": 180.5,
                "high_24h": 185.0,
                "low_24h": 175.0,
                "volume_24h": 100000.0,
                "price_change": -2.5,
                "price_change_percent": -1.365,
            },
        )

    def test_live_spot_ticker_percent_and_event_time_are_supported(self) -> None:
        subscription = MarketSubscription.create(
            "BTCUSDT", "1m", market="spot"
        )
        payload = {
            "code": 0,
            "timestamp": 1_784_400_544_967,
            "dataType": "BTC-USDT@ticker",
            "data": {
                "e": "24hTicker",
                "E": 1_784_400_544_966,
                "s": "BTC-USDT",
                "p": 171.11,
                "P": "0.27%",
                "h": 64661.83,
                "l": 63888.84,
                "c": 64502.57,
                "v": 992.35,
            },
        }

        result = parse_market_message(
            json.dumps(payload), subscription, now_ms=1
        )

        self.assertEqual(
            result["ticker"]["event_time"], 1_784_400_544_966
        )
        self.assertEqual(result["ticker"]["price_change_percent"], 0.27)

    def test_ack_is_ignored_and_wrong_symbol_is_rejected(self) -> None:
        subscription = MarketSubscription.create(
            "BTCUSDT", "1m", market="futures"
        )
        self.assertIsNone(
            parse_market_message(
                '{"id":"subscription","code":0,"msg":""}',
                subscription,
            )
        )
        wrong = {
            "code": 0,
            "dataType": subscription.kline_channel,
            "s": "ETH-USDT",
            "data": [
                {
                    "T": 1_700_000_000_000,
                    "o": "1",
                    "h": "2",
                    "l": "0.5",
                    "c": "1.5",
                    "v": "1",
                }
            ],
        }
        with self.assertRaises(MarketStreamProtocolError):
            parse_market_message(json.dumps(wrong), subscription)


class BingXMarketStreamTests(unittest.TestCase):
    def test_reconnect_heartbeat_and_public_subscriptions(self) -> None:
        async def scenario():
            socket = _Socket(
                [
                    _compressed("Ping"),
                    _compressed(
                        {
                            "code": 0,
                            "dataType": "BTC-USDT@kline_1m",
                            "s": "BTC-USDT",
                            "data": [
                                {
                                    "T": 1_700_000_000_000,
                                    "o": "100",
                                    "h": "102",
                                    "l": "99",
                                    "c": "101",
                                    "v": "3",
                                }
                            ],
                        }
                    ),
                ]
            )
            connector = _Connector(
                _Connection(error=OSError("offline")),
                _Connection(socket=socket),
            )
            sleeps = []

            async def sleep(delay):
                sleeps.append(delay)

            stream = BingXMarketStream(
                connector=connector,
                sleeper=sleep,
                receive_timeout=2,
                initial_backoff=1,
                max_backoff=8,
            )
            subscription = stream.subscription(
                "BTCUSDT", "1m", market="futures"
            )
            received = []
            generator = stream.events(subscription)
            try:
                while True:
                    event = await anext(generator)
                    received.append(event)
                    if event["type"] == "candle":
                        break
            finally:
                await generator.aclose()

            self.assertEqual(sleeps, [1.0])
            self.assertEqual(
                [item["status"] for item in received if item["type"] == "status"],
                [
                    "connecting",
                    "reconnecting",
                    "connecting",
                    "connected",
                ],
            )
            self.assertEqual(received[-1]["sequence"], 1)
            self.assertEqual(socket.sent[-1], "Pong")
            subscriptions = [
                json.loads(message)["dataType"]
                for message in socket.sent[:-1]
            ]
            self.assertEqual(
                subscriptions,
                [
                    "BTC-USDT@kline_1m",
                    "BTC-USDT@ticker",
                ],
            )
            endpoint, options = connector.calls[-1]
            self.assertEqual(endpoint, FUTURES_WEBSOCKET_URL)
            self.assertEqual(
                options["additional_headers"],
                {"X-SOURCE-KEY": "BX-AI-SKILL"},
            )
            self.assertNotIn("X-BX-APIKEY", options["additional_headers"])
            self.assertIsNone(options["ping_interval"])

        asyncio.run(scenario())

    def test_close_terminates_active_socket(self) -> None:
        async def scenario():
            socket = _Socket()
            stream = BingXMarketStream(
                connector=_Connector(_Connection(socket=socket)),
                receive_timeout=2,
            )
            generator = stream.events(
                stream.subscription("BTCUSDT", "1m")
            )
            self.assertEqual((await anext(generator))["status"], "connecting")
            self.assertEqual((await anext(generator))["status"], "connected")
            pending = asyncio.create_task(anext(generator))
            await asyncio.sleep(0)
            await stream.close()
            with self.assertRaises(StopAsyncIteration):
                await pending
            self.assertTrue(socket.closed)

        asyncio.run(scenario())

    def test_sse_frame_has_named_event_and_strict_json(self) -> None:
        encoded = encode_sse_event(
            {"type": "ticker", "symbol": "BTCUSDT", "last": 100.5}
        )
        self.assertTrue(encoded.startswith(b"event: ticker\n"))
        self.assertIn(b'"last":100.5', encoded)
        self.assertTrue(encoded.endswith(b"\n\n"))


class MarketStreamAPITests(unittest.TestCase):
    @staticmethod
    async def _request(app, *, token=None):
        messages = []
        request_sent = False

        async def receive():
            nonlocal request_sent
            if not request_sent:
                request_sent = True
                return {
                    "type": "http.request",
                    "body": b"",
                    "more_body": False,
                }
            await asyncio.sleep(0)
            return {"type": "http.disconnect"}

        async def send(message):
            messages.append(message)

        headers = [(b"host", b"testserver")]
        if token:
            headers.append((b"x-terminal-session", token.encode()))
        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/api/market/stream",
            "raw_path": b"/api/market/stream",
            "query_string": (
                b"symbol=BTCUSDT&interval=1m&market=futures"
            ),
            "root_path": "",
            "headers": headers,
            "client": ("127.0.0.1", 12345),
            "server": ("testserver", 80),
        }
        await app(scope, receive, send)
        start = next(
            message
            for message in messages
            if message["type"] == "http.response.start"
        )
        response_headers = {
            key.decode().lower(): value.decode()
            for key, value in start.get("headers", [])
        }
        return start["status"], response_headers

    def test_stream_is_same_origin_session_protected_sse(self) -> None:
        token = "z" * 64
        stream = _FiniteStream()
        app = create_app(
            _TerminalStub(),
            session_token=token,
            market_stream=stream,
        )

        denied, _ = asyncio.run(self._request(app))
        accepted, headers = asyncio.run(
            self._request(app, token=token)
        )

        self.assertEqual(denied, 403)
        self.assertEqual(accepted, 200)
        self.assertTrue(
            headers["content-type"].startswith("text/event-stream")
        )
        self.assertEqual(headers["cache-control"], "no-store")
        self.assertEqual(headers["x-accel-buffering"], "no")
        self.assertIn(
            "connect-src 'self'",
            headers["content-security-policy"],
        )

    def test_app_shutdown_closes_market_stream_before_backend(self) -> None:
        async def scenario():
            terminal = _TerminalStub()
            stream = _FiniteStream()
            app = create_app(terminal, market_stream=stream)
            async with app.router.lifespan_context(app):
                self.assertTrue(terminal.started)
                self.assertFalse(stream.closed)
            self.assertTrue(stream.closed)
            self.assertTrue(terminal.stopped)

        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()
