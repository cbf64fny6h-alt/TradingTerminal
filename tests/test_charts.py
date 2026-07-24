import io
import json
import unittest
from datetime import UTC, datetime
from decimal import Decimal
from urllib.error import URLError

from trading_app.charts import (
    LIVE_BASE_URL,
    LIVE_FALLBACK_BASE_URL,
    BingXChartClient,
    Candle,
    ChartAPIError,
    ChartResponseError,
    Market,
    average_value_line,
    bollinger_bands,
    calculate_indicators,
    exponential_moving_average,
    normalize_chart_symbol,
    parabolic_sar,
    simple_moving_average,
)


class _Response(io.BytesIO):
    def __init__(self, payload, status: int = 200) -> None:
        raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        super().__init__(raw)
        self.status = status

    def getcode(self) -> int:
        return self.status


class _Recorder:
    def __init__(self, payload) -> None:
        self.payload = payload
        self.requests = []

    def __call__(self, request, *, timeout):
        self.requests.append((request, timeout))
        return _Response(self.payload)


def _headers(request) -> dict[str, str]:
    return {key.casefold(): value for key, value in request.header_items()}


def _candle(
    index: int,
    *,
    open_price: str,
    high: str,
    low: str,
    close: str,
    volume: str = "10",
) -> Candle:
    open_time = 1_700_000_000_000 + index * 60_000
    return Candle(
        open_time=open_time,
        close_time=open_time + 59_999,
        open=Decimal(open_price),
        high=Decimal(high),
        low=Decimal(low),
        close=Decimal(close),
        volume=Decimal(volume),
        quote_volume=Decimal(volume) * Decimal(close),
    )


class BingXChartClientTests(unittest.TestCase):
    def test_futures_candles_map_endpoint_headers_and_sort_oldest_first(self) -> None:
        recorder = _Recorder(
            {
                "code": 0,
                "data": [
                    [
                        1_700_000_060_000,
                        "101",
                        "104",
                        "100",
                        "103",
                        "12.5",
                        1_700_000_119_999,
                        "1287.5",
                        20,
                        "8",
                        "824",
                    ],
                    [
                        1_700_000_000_000,
                        "100",
                        "102",
                        "99",
                        "101",
                        "10",
                        1_700_000_059_999,
                        "1010",
                        10,
                        "6",
                        "606",
                    ],
                ],
            }
        )
        client = BingXChartClient(opener=recorder)

        result = client.candles(
            "btc/usdt",
            "1m",
            limit=2,
            start_time=1_700_000_000_000,
            end_time=1_700_000_120_000,
        )

        self.assertEqual([item.open for item in result], [Decimal("100"), Decimal("101")])
        self.assertEqual(result[0].chart_time, 1_700_000_000)
        self.assertEqual(result[0].to_api_dict()["quote_volume"], 1010.0)
        request, timeout = recorder.requests[0]
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(timeout, 8.0)
        self.assertEqual(
            request.full_url,
            f"{LIVE_BASE_URL}/openApi/swap/v3/quote/klines?"
            "endTime=1700000120000&interval=1m&limit=2&"
            "startTime=1700000000000&symbol=BTC-USDT",
        )
        headers = _headers(request)
        self.assertEqual(headers["x-source-key"], "BX-AI-SKILL")
        self.assertNotIn("x-bx-apikey", headers)

    def test_spot_candles_use_public_spot_endpoint(self) -> None:
        recorder = _Recorder(
            {
                "code": "0",
                "data": [
                    [
                        1_700_000_000_000,
                        "1",
                        "2",
                        "0.5",
                        "1.5",
                        "4",
                        1_700_000_899_999,
                        "6",
                    ]
                ],
            }
        )
        client = BingXChartClient(opener=recorder)

        result = client.candles(
            "ETH_USDC", "15m", market=Market.SPOT, limit=1
        )

        self.assertEqual(result[0].close, Decimal("1.5"))
        self.assertEqual(
            recorder.requests[0][0].full_url,
            f"{LIVE_BASE_URL}/openApi/spot/v2/market/kline?"
            "interval=15m&limit=1&symbol=ETH-USDC",
        )

    def test_live_swap_object_shape_derives_close_time_without_fake_quote_volume(
        self,
    ) -> None:
        recorder = _Recorder(
            {
                "code": 0,
                "data": [
                    {
                        "open": "100",
                        "close": "101",
                        "high": "102",
                        "low": "99",
                        "volume": "12.5",
                        "time": 1_700_000_000_000,
                    }
                ],
            }
        )

        result = BingXChartClient(opener=recorder).candles(
            "BTCUSDT", "15m", limit=1
        )

        self.assertEqual(result[0].close_time, 1_700_000_899_999)
        self.assertIsNone(result[0].quote_volume)
        self.assertIsNone(result[0].to_api_dict()["quote_volume"])

    def test_network_failure_uses_fallback_domain(self) -> None:
        requests = []

        def opener(request, *, timeout):
            requests.append(request.full_url)
            if request.full_url.startswith(LIVE_BASE_URL):
                raise URLError("primary unavailable")
            return _Response({"code": 0, "data": []})

        client = BingXChartClient(opener=opener)
        result = client.candles("BTCUSDT", "1h", limit=10)

        self.assertEqual(result, [])
        self.assertEqual(len(requests), 2)
        self.assertTrue(requests[0].startswith(LIVE_BASE_URL))
        self.assertTrue(requests[1].startswith(LIVE_FALLBACK_BASE_URL))

    def test_business_error_does_not_retry_other_domain(self) -> None:
        recorder = _Recorder({"code": 100400, "msg": "invalid interval"})
        client = BingXChartClient(opener=recorder)

        with self.assertRaises(ChartAPIError) as caught:
            client.candles("BTCUSDT", "1m")

        self.assertEqual(caught.exception.code, 100400)
        self.assertEqual(len(recorder.requests), 1)

    def test_futures_and_spot_symbols_are_validated_and_filtered(self) -> None:
        futures_recorder = _Recorder(
            {
                "code": 0,
                "data": [
                    {
                        "symbol": "ETH-USDT",
                        "asset": "ETH",
                        "currency": "USDT",
                        "status": 1,
                        "apiStateOpen": "true",
                        "pricePrecision": 2,
                        "quantityPrecision": 3,
                        "tradeMinQuantity": "0.001",
                        "tradeMinUSDT": "2",
                        "maxLongLeverage": 100,
                        "maxShortLeverage": 75,
                        "makerFeeRate": "0.0002",
                        "takerFeeRate": "0.0005",
                    },
                    {
                        "symbol": "BTC-USDT",
                        "asset": "BTC",
                        "currency": "USDT",
                        "status": 1,
                        "apiStateOpen": "false",
                    },
                    {
                        "symbol": "BTC-USDC",
                        "asset": "BTC",
                        "currency": "USDC",
                        "status": 1,
                        "apiStateOpen": "true",
                    },
                ],
            }
        )
        futures = BingXChartClient(opener=futures_recorder).list_symbols()

        self.assertEqual([item.symbol for item in futures], ["ETH-USDT"])
        self.assertEqual(futures[0].min_notional, Decimal("2"))
        self.assertEqual(futures[0].to_api_dict()["symbol"], "ETHUSDT")
        self.assertEqual(futures[0].max_short_leverage, 75)
        self.assertEqual(futures[0].maker_fee_rate, Decimal("0.0002"))
        self.assertEqual(futures[0].to_api_dict()["taker_fee_rate"], 0.0005)

        spot_recorder = _Recorder(
            {
                "code": 0,
                "data": {
                    "symbols": [
                        {
                            "symbol": "BTC-USDT",
                            "status": 1,
                            "tickSize": "0.01",
                            "stepSize": "0.00001",
                            "minQty": "0.0001",
                            "minNotional": "1",
                        },
                        {
                            "symbol": "ETH-USDC",
                            "status": 1,
                            "tickSize": "0.01",
                            "stepSize": "0.0001",
                            "minQty": "0.001",
                            "minNotional": "1",
                        },
                    ]
                },
            }
        )
        spot = BingXChartClient(opener=spot_recorder).list_symbols(
            market="spot", quote_asset="USDC"
        )

        self.assertEqual([item.symbol for item in spot], ["ETH-USDC"])
        self.assertEqual(spot[0].tick_size, Decimal("0.01"))
        self.assertEqual(spot[0].market, Market.SPOT)

    def test_order_book_normalizes_both_markets_and_calculates_spread(self) -> None:
        futures_recorder = _Recorder(
            {
                "code": 0,
                "data": {
                    "bids": [["99", "2"], ["100", "1"]],
                    "asks": [["102", "3"], ["101", "4"]],
                    "T": 1_700_000_000_000,
                },
            }
        )
        futures = BingXChartClient(opener=futures_recorder).order_book(
            "BTCUSDT", limit=5
        )

        self.assertEqual(futures.bids[0].price, Decimal("100"))
        self.assertEqual(futures.asks[0].price, Decimal("101"))
        self.assertEqual(futures.to_api_dict()["spread"], 1.0)
        self.assertEqual(futures.to_api_dict()["midpoint"], 100.5)
        self.assertEqual(
            futures_recorder.requests[0][0].full_url,
            f"{LIVE_BASE_URL}/openApi/swap/v2/quote/depth?"
            "limit=5&symbol=BTC-USDT",
        )

        spot_recorder = _Recorder(
            {
                "code": 0,
                "data": {
                    "bids": [["1.1", "10"]],
                    "asks": [["1.2", "20"]],
                    "ts": 1_700_000_000_001,
                },
            }
        )
        spot = BingXChartClient(opener=spot_recorder).order_book(
            "XRPUSDT", market="spot", limit=12
        )
        self.assertEqual(spot.market, Market.SPOT)
        self.assertEqual(
            spot_recorder.requests[0][0].full_url,
            f"{LIVE_BASE_URL}/openApi/spot/v1/market/depth?"
            "limit=12&symbol=XRP-USDT",
        )

    def test_funding_snapshot_validates_identity_and_exposes_percent(self) -> None:
        recorder = _Recorder(
            {
                "code": 0,
                "data": {
                    "symbol": "BTC-USDT",
                    "markPrice": "100.5",
                    "indexPrice": "100.4",
                    "lastFundingRate": "0.0001",
                    "nextFundingTime": 1_700_001_000_000,
                    "time": 1_700_000_000_000,
                },
            }
        )

        result = BingXChartClient(opener=recorder).funding("BTCUSDT")

        self.assertEqual(result.funding_rate, Decimal("0.0001"))
        self.assertEqual(result.to_api_dict()["funding_rate_percent"], 0.01)
        self.assertEqual(result.mark_price, Decimal("100.5"))
        self.assertEqual(
            recorder.requests[0][0].full_url,
            f"{LIVE_BASE_URL}/openApi/swap/v2/quote/premiumIndex?"
            "symbol=BTC-USDT",
        )

        mismatched = _Recorder(
            {
                "code": 0,
                "data": {
                    "symbol": "ETH-USDT",
                    "lastFundingRate": "0.0001",
                },
            }
        )
        with self.assertRaises(ChartResponseError):
            BingXChartClient(opener=mismatched).funding("BTCUSDT")

    def test_invalid_or_duplicate_candles_are_rejected(self) -> None:
        malformed = _Recorder(
            {
                "code": 0,
                "data": [
                    [
                        1_700_000_000_000,
                        "100",
                        "99",
                        "90",
                        "98",
                        "1",
                        1_700_000_059_999,
                        "98",
                    ]
                ],
            }
        )
        with self.assertRaises(ChartResponseError):
            BingXChartClient(opener=malformed).candles("BTCUSDT", "1m")

        item = [
            1_700_000_000_000,
            "100",
            "101",
            "99",
            "100",
            "1",
            1_700_000_059_999,
            "100",
        ]
        duplicate = _Recorder({"code": 0, "data": [item, item]})
        with self.assertRaises(ChartResponseError):
            BingXChartClient(opener=duplicate).candles("BTCUSDT", "1m")

    def test_input_validation_happens_before_transport(self) -> None:
        recorder = _Recorder({"code": 0, "data": []})
        client = BingXChartClient(opener=recorder)

        with self.assertRaises(ValueError):
            client.candles("BTCUSDT&limit=1440", "1m")
        with self.assertRaises(ValueError):
            client.candles("BTCUSDT", "7m")
        with self.assertRaises(ValueError):
            client.candles("BTCUSDT", "1m", limit=1441)
        with self.assertRaises(ValueError):
            client.candles(
                "BTCUSDT",
                "1m",
                start_time=1_700_000_000_001,
                end_time=1_700_000_000_000,
            )
        self.assertEqual(recorder.requests, [])

    def test_candle_payload_matches_market_endpoint_contract(self) -> None:
        recorder = _Recorder(
            {
                "code": 0,
                "data": [
                    [
                        1_700_000_000_000,
                        "1",
                        "2",
                        "0.5",
                        "1.5",
                        "10",
                        1_700_000_059_999,
                        "15",
                    ],
                    [
                        1_700_000_060_000,
                        "1.5",
                        "2.5",
                        "1",
                        "2",
                        "20",
                        1_700_000_119_999,
                        "40",
                    ],
                ],
            }
        )
        client = BingXChartClient(opener=recorder)

        payload = client.candle_payload(
            "BTCUSDT",
            "1m",
            limit=2,
            ma_period=2,
            ema_period=2,
            boll_period=2,
        )

        self.assertEqual(payload["symbol"], "BTCUSDT")
        self.assertEqual(payload["exchange_symbol"], "BTC-USDT")
        self.assertEqual(len(payload["candles"]), 2)
        self.assertEqual(payload["items"], payload["candles"])
        self.assertEqual(payload["indicators"]["ma"][0]["value"], None)
        self.assertEqual(payload["indicators"]["ma"][1]["value"], 1.75)
        self.assertAlmostEqual(
            payload["indicators"]["avl"][1]["value"],
            1.6666666666666667,
        )
        self.assertNotIn("average_volume", payload["indicators"])
        self.assertEqual(
            payload["indicator_meta"]["avl"]["reset"], "00:00 UTC"
        )


class IndicatorTests(unittest.TestCase):
    def test_moving_averages_align_with_warmup(self) -> None:
        values = [Decimal("1"), Decimal("2"), Decimal("3"), Decimal("4")]

        self.assertEqual(
            simple_moving_average(values, 3),
            (None, None, Decimal("2"), Decimal("3")),
        )
        self.assertEqual(
            exponential_moving_average(values, 3),
            (None, None, Decimal("2"), Decimal("3")),
        )

    def test_bollinger_bands_use_population_deviation(self) -> None:
        bands = bollinger_bands(
            [Decimal("1"), Decimal("2"), Decimal("3")], period=3
        )

        self.assertEqual(bands.middle, (None, None, Decimal("2")))
        self.assertAlmostEqual(float(bands.upper[2]), 3.632993161855452, places=12)
        self.assertAlmostEqual(float(bands.lower[2]), 0.367006838144548, places=12)

    def test_parabolic_sar_reverses_when_price_crosses_candidate(self) -> None:
        candles = [
            _candle(0, open_price="1", high="2", low="0.5", close="1.5"),
            _candle(1, open_price="1.5", high="3", low="1", close="2.5"),
            _candle(2, open_price="2.5", high="4", low="2", close="3.5"),
            _candle(3, open_price="2", high="2.5", low="0.25", close="0.5"),
        ]

        self.assertEqual(
            parabolic_sar(candles),
            (
                Decimal("0.5"),
                Decimal("0.5"),
                Decimal("0.5"),
                Decimal("4"),
            ),
        )

    def test_average_value_line_is_daily_volume_weighted_typical_price(
        self,
    ) -> None:
        day_one = int(datetime(2026, 7, 18, 23, 58, tzinfo=UTC).timestamp() * 1000)
        day_two = int(datetime(2026, 7, 19, 0, 0, tzinfo=UTC).timestamp() * 1000)
        candles = [
            Candle(
                open_time=day_one,
                close_time=day_one + 59_999,
                open=Decimal("9"),
                high=Decimal("12"),
                low=Decimal("6"),
                close=Decimal("9"),
                volume=Decimal("10"),
            ),
            Candle(
                open_time=day_one + 60_000,
                close_time=day_one + 119_999,
                open=Decimal("12"),
                high=Decimal("15"),
                low=Decimal("9"),
                close=Decimal("12"),
                volume=Decimal("20"),
            ),
            Candle(
                open_time=day_two,
                close_time=day_two + 59_999,
                open=Decimal("18"),
                high=Decimal("21"),
                low=Decimal("15"),
                close=Decimal("18"),
                volume=Decimal("5"),
            ),
            Candle(
                open_time=day_two + 60_000,
                close_time=day_two + 119_999,
                open=Decimal("100"),
                high=Decimal("101"),
                low=Decimal("99"),
                close=Decimal("100"),
                volume=Decimal("0"),
            ),
        ]

        self.assertEqual(
            average_value_line(candles),
            (
                Decimal("9"),
                Decimal("11"),
                Decimal("18"),
                Decimal("18"),
            ),
        )
        calculated = calculate_indicators(
            candles,
            ma_period=2,
            ema_period=2,
            boll_period=2,
        )
        self.assertEqual(calculated.avl, average_value_line(candles))
        self.assertEqual(len(calculated.sar), len(candles))

    def test_average_value_line_is_none_until_session_has_volume(self) -> None:
        candle = _candle(
            0,
            open_price="1",
            high="2",
            low="0.5",
            close="1.5",
            volume="0",
        )

        self.assertEqual(average_value_line([candle]), (None,))

    def test_indicator_parameters_are_bounded(self) -> None:
        with self.assertRaises(ValueError):
            simple_moving_average([Decimal("1")], 0)
        with self.assertRaises(ValueError):
            parabolic_sar([], step="0.3", maximum="0.2")

    def test_symbol_normalization_is_market_aware(self) -> None:
        self.assertEqual(normalize_chart_symbol("btc/usdt"), "BTC-USDT")
        self.assertEqual(
            normalize_chart_symbol("eth_usdc", market="spot"), "ETH-USDC"
        )
        with self.assertRaises(ValueError):
            normalize_chart_symbol("ETHUSDC", market="futures")


if __name__ == "__main__":
    unittest.main()
