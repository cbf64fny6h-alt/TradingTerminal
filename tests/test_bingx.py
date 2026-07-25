import hashlib
import hmac
import io
import json
import unittest
from decimal import Decimal
from urllib.error import URLError
from urllib.parse import parse_qs, urlsplit

from trading_app.bingx import (
    TESTNET_BASE_URL,
    TESTNET_FALLBACK_BASE_URL,
    BingXAPIError,
    BingXClient,
    BingXNetworkError,
    BingXResponseError,
    build_canonical_parameters,
    hmac_sha256,
)


class _Response(io.BytesIO):
    def __init__(self, payload: dict, status: int = 200) -> None:
        super().__init__(json.dumps(payload).encode("utf-8"))
        self.status = status

    def getcode(self) -> int:
        return self.status


class _Recorder:
    def __init__(self, payload: dict) -> None:
        self.payload = payload
        self.requests = []

    def __call__(self, request, *, timeout):
        self.requests.append((request, timeout))
        return _Response(self.payload)


def _headers(request) -> dict[str, str]:
    return {key.casefold(): value for key, value in request.header_items()}


class BingXSigningTests(unittest.TestCase):
    def test_canonical_parameters_are_sorted_and_unencoded(self) -> None:
        canonical = build_canonical_parameters(
            {
                "z": None,
                "side": "BUY",
                "enabled": True,
                "quantity": Decimal("1.2300"),
                "batch": [{"symbol": "BTC-USDT"}],
            }
        )
        self.assertEqual(
            canonical,
            'batch=[{"symbol":"BTC-USDT"}]&enabled=true&quantity=1.2300&side=BUY',
        )

        expected = hmac.new(
            b"test-secret", canonical.encode("utf-8"), hashlib.sha256
        ).hexdigest()
        self.assertEqual(hmac_sha256("test-secret", canonical), expected)

    def test_canonical_parameters_reject_parameter_injection(self) -> None:
        with self.assertRaises(ValueError):
            build_canonical_parameters({"symbol": "BTC-USDT&side=SELL"})
        with self.assertRaises(ValueError):
            build_canonical_parameters({"symbol=other": "BTC-USDT"})

    def test_signed_get_maps_environment_headers_and_signature(self) -> None:
        recorder = _Recorder(
            {
                "code": 0,
                "data": {
                    "enableReading": True,
                    "enableFutures": True,
                },
            }
        )
        client = BingXClient(
            "unit-api-key",
            "unit-api-secret",
            testnet=True,
            opener=recorder,
            clock_ms=lambda: 1_700_000_000_123,
        )

        result = client.validate_credentials()

        self.assertTrue(result["enableReading"])
        self.assertEqual(len(recorder.requests), 1)
        request, timeout = recorder.requests[0]
        canonical = "recvWindow=5000&timestamp=1700000000123"
        signature = hmac.new(
            b"unit-api-secret", canonical.encode(), hashlib.sha256
        ).hexdigest()
        self.assertEqual(
            request.full_url,
            f"{TESTNET_BASE_URL}/openApi/v1/account/apiPermissions?"
            f"{canonical}&signature={signature}",
        )
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(timeout, 10.0)
        headers = _headers(request)
        self.assertEqual(headers["x-bx-apikey"], "unit-api-key")
        self.assertEqual(headers["x-source-key"], "BX-AI-SKILL")
        self.assertNotIn("unit-api-secret", repr(client))
        self.assertNotIn("unit-api-key", repr(client))

    def test_futures_limit_order_maps_body_and_attached_risk_orders(self) -> None:
        recorder = _Recorder(
            {"code": 0, "data": {"order": {"orderID": "90071992547409931"}}}
        )
        client = BingXClient(
            "key",
            "secret",
            opener=recorder,
            clock_ms=lambda: 111,
        )

        result = client.create_futures_order(
            "btc/usdt",
            "buy",
            order_type="limit",
            price="100.25",
            notional_usdt="25",
            client_order_id="ct_0123456789abcdef",
            position_side="long",
            take_profit="110",
            stop_loss="95",
        )

        self.assertEqual(result, {"orderID": "90071992547409931"})
        request, _ = recorder.requests[0]
        self.assertEqual(
            request.full_url,
            f"{TESTNET_BASE_URL}/openApi/swap/v2/trade/order",
        )
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(
            _headers(request)["content-type"],
            "application/x-www-form-urlencoded",
        )
        body = request.data.decode("utf-8")
        parameters = dict(part.split("=", 1) for part in body.split("&"))
        signature = parameters.pop("signature")
        canonical = "&".join(f"{key}={parameters[key]}" for key in sorted(parameters))
        expected = hmac.new(b"secret", canonical.encode(), hashlib.sha256).hexdigest()
        self.assertEqual(signature, expected)
        self.assertEqual(parameters["symbol"], "BTC-USDT")
        self.assertEqual(parameters["side"], "BUY")
        self.assertEqual(parameters["positionSide"], "LONG")
        self.assertEqual(parameters["type"], "LIMIT")
        self.assertEqual(parameters["quoteOrderQty"], "25")
        self.assertEqual(parameters["price"], "100.25")
        self.assertEqual(parameters["timeInForce"], "GTC")
        self.assertNotIn("reduceOnly", parameters)
        self.assertEqual(
            json.loads(parameters["takeProfit"]),
            {
                "type": "TAKE_PROFIT_MARKET",
                "stopPrice": 110,
                "workingType": "MARK_PRICE",
            },
        )
        self.assertEqual(
            json.loads(parameters["stopLoss"]),
            {
                "type": "STOP_MARKET",
                "stopPrice": 95,
                "workingType": "MARK_PRICE",
            },
        )

    def test_network_failure_falls_back_to_second_vst_domain(self) -> None:
        requests = []

        def opener(request, *, timeout):
            requests.append(request.full_url)
            if request.full_url.startswith(TESTNET_BASE_URL):
                raise URLError("offline in unit test")
            return _Response({"code": 0, "data": {"symbol": "BTC-USDT"}})

        client = BingXClient("key", "secret", opener=opener)
        ticker = client.get_ticker("BTCUSDT")

        self.assertEqual(ticker["symbol"], "BTC-USDT")
        self.assertEqual(len(requests), 2)
        self.assertTrue(requests[0].startswith(TESTNET_BASE_URL))
        self.assertTrue(requests[1].startswith(TESTNET_FALLBACK_BASE_URL))

    def test_signed_get_failover_uses_fresh_timestamp_and_signature(self) -> None:
        requests = []
        timestamps = iter((1_700_000_000_111, 1_700_000_010_222))

        def opener(request, *, timeout):
            requests.append(request)
            if request.full_url.startswith(TESTNET_BASE_URL):
                raise URLError("primary timed out")
            return _Response(
                {
                    "code": 0,
                    "data": {
                        "enableReading": True,
                        "enableFutures": True,
                    },
                }
            )

        client = BingXClient(
            "key",
            "secret",
            opener=opener,
            clock_ms=lambda: next(timestamps),
        )

        result = client.validate_credentials()

        self.assertTrue(result["enableReading"])
        self.assertEqual(len(requests), 2)
        self.assertTrue(requests[0].full_url.startswith(TESTNET_BASE_URL))
        self.assertTrue(
            requests[1].full_url.startswith(TESTNET_FALLBACK_BASE_URL)
        )
        parsed_queries = [
            parse_qs(urlsplit(request.full_url).query) for request in requests
        ]
        self.assertEqual(
            [query["timestamp"] for query in parsed_queries],
            [["1700000000111"], ["1700000010222"]],
        )
        for query in parsed_queries:
            canonical = (
                f"recvWindow={query['recvWindow'][0]}"
                f"&timestamp={query['timestamp'][0]}"
            )
            expected_signature = hmac.new(
                b"secret",
                canonical.encode("utf-8"),
                hashlib.sha256,
            ).hexdigest()
            self.assertEqual(query["signature"], [expected_signature])
        self.assertNotEqual(
            parsed_queries[0]["signature"],
            parsed_queries[1]["signature"],
        )

    def test_income_history_maps_daily_loss_window(self) -> None:
        recorder = _Recorder(
            {
                "code": 0,
                "data": [
                    {
                        "incomeType": "REALIZED_PNL",
                        "income": "-12.50",
                        "asset": "USDT",
                    }
                ],
            }
        )
        client = BingXClient(
            "key", "secret", opener=recorder, clock_ms=lambda: 1_700_000_000_123
        )

        result = client.list_income(
            start_time=1_699_913_600_000,
            end_time=1_700_000_000_000,
            limit=1000,
        )

        self.assertEqual(result[0]["income"], "-12.50")
        request, _ = recorder.requests[0]
        self.assertIn("/openApi/swap/v2/user/income?", request.full_url)
        self.assertIn("limit=1000", request.full_url)
        self.assertIn("startTime=1699913600000", request.full_url)
        self.assertIn("endTime=1700000000000", request.full_url)
        self.assertIn("recvWindow=5000", request.full_url)
        self.assertIn("timestamp=1700000000123", request.full_url)
        self.assertIn("signature=", request.full_url)

        with self.assertRaises(ValueError):
            client.list_income(limit=1001)

    def test_api_error_redacts_key_secret_and_signature(self) -> None:
        digest = "a" * 64
        recorder = _Recorder(
            {
                "code": 100001,
                "msg": (
                    "bad api-visible-key secret-visible-value "
                    f"signature={digest}"
                ),
            }
        )
        client = BingXClient(
            "api-visible-key",
            "secret-visible-value",
            opener=recorder,
            clock_ms=lambda: 111,
        )

        with self.assertRaises(BingXAPIError) as caught:
            client.validate_credentials()

        message = str(caught.exception)
        self.assertNotIn("api-visible-key", message)
        self.assertNotIn("secret-visible-value", message)
        self.assertNotIn(digest, message)
        self.assertIn("[redacted]", message)

    def test_close_position_maps_one_way_and_hedge_safely(self) -> None:
        class RecordingClient(BingXClient):
            def __init__(self):
                super().__init__("key", "secret", opener=lambda *_a, **_kw: None)
                self.calls = []

            def create_futures_order(self, *args, **kwargs):
                self.calls.append((args, kwargs))
                return {"ok": True}

        client = RecordingClient()
        client.close_position(
            {
                "symbol": "BTC-USDT",
                "positionSide": "BOTH",
                "positionAmt": "0.5",
                "availableAmt": "0.4",
            },
            hedge_mode=False,
            client_order_id="close_one_way",
        )
        args, kwargs = client.calls[-1]
        self.assertEqual(args[:4], ("BTC-USDT", "SELL", "0.4", "MARKET"))
        self.assertTrue(kwargs["reduce_only"])
        self.assertEqual(kwargs["position_side"], "BOTH")

        client.close_position(
            {
                "symbol": "ETH-USDT",
                "positionSide": "SHORT",
                "positionAmt": "1",
                "availableAmt": "0.75",
            },
            hedge_mode=True,
            client_order_id="close_hedge",
        )
        args, kwargs = client.calls[-1]
        self.assertEqual(args[:4], ("ETH-USDT", "BUY", "0.75", "MARKET"))
        self.assertFalse(kwargs["reduce_only"])
        self.assertEqual(kwargs["position_side"], "SHORT")

    def test_exact_order_cancel_and_position_id_close_request_mapping(self) -> None:
        cancel_recorder = _Recorder(
            {
                "code": 0,
                "data": {
                    "orderID": "90071992547409931",
                    "clientOrderId": "ct_exact_deadline",
                    "status": "CANCELED",
                },
            }
        )
        cancel_client = BingXClient(
            "key", "secret", opener=cancel_recorder, clock_ms=lambda: 111
        )

        cancel_result = cancel_client.cancel_futures_order(
            "BTCUSDT", client_order_id="ct_exact_deadline"
        )

        self.assertEqual(cancel_result["orderID"], "90071992547409931")
        cancel_request, _ = cancel_recorder.requests[0]
        self.assertEqual(cancel_request.get_method(), "DELETE")
        self.assertIn("/openApi/swap/v2/trade/order?", cancel_request.full_url)
        self.assertIn("clientOrderId=ct_exact_deadline", cancel_request.full_url)
        self.assertIn("symbol=BTC-USDT", cancel_request.full_url)
        self.assertIn("signature=", cancel_request.full_url)

        close_recorder = _Recorder(
            {
                "code": 0,
                "data": {
                    "positionId": "position_123",
                    "orderId": "close-order-1",
                },
            }
        )
        close_client = BingXClient(
            "key", "secret", opener=close_recorder, clock_ms=lambda: 222
        )

        close_result = close_client.close_position_by_id("position_123")

        self.assertEqual(close_result["positionId"], "position_123")
        close_request, _ = close_recorder.requests[0]
        self.assertEqual(close_request.get_method(), "POST")
        self.assertEqual(
            close_request.full_url,
            f"{TESTNET_BASE_URL}/openApi/swap/v1/trade/closePosition",
        )
        close_body = close_request.data.decode("utf-8")
        self.assertIn("positionId=position_123", close_body)
        self.assertIn("signature=", close_body)

    def test_spot_cancel_maps_exact_numeric_order_id(self) -> None:
        recorder = _Recorder(
            {
                "code": 0,
                "data": {
                    "orderId": "90071992547409931",
                    "status": "CANCELED",
                },
            }
        )
        client = BingXClient(
            "key", "secret", opener=recorder, clock_ms=lambda: 333
        )

        result = client.cancel_spot_order(
            "BTCUSDT", order_id="90071992547409931"
        )

        self.assertEqual(result["orderId"], "90071992547409931")
        request, _ = recorder.requests[0]
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(
            request.full_url,
            f"{TESTNET_BASE_URL}/openApi/spot/v1/trade/cancel",
        )
        body = request.data.decode("utf-8")
        self.assertIn("orderId=90071992547409931", body)
        self.assertIn("symbol=BTC-USDT", body)
        self.assertIn("signature=", body)

        query_recorder = _Recorder(
            {
                "code": 0,
                "data": {
                    "orderId": "42",
                    "clientOrderID": "spot_exact_1",
                    "status": "NEW",
                },
            }
        )
        query_client = BingXClient(
            "key", "secret", opener=query_recorder, clock_ms=lambda: 334
        )
        queried = query_client.query_spot_order(
            "BTCUSDT", client_order_id="spot_exact_1"
        )
        self.assertEqual(queried["orderId"], "42")
        query_request, _ = query_recorder.requests[0]
        self.assertIn(
            "/openApi/spot/v1/trade/query?", query_request.full_url
        )
        self.assertIn("clientOrderID=spot_exact_1", query_request.full_url)

    def test_account_balance_response_shapes_and_endpoints(self) -> None:
        payloads = [
            {
                "code": 0,
                "data": {
                    "balance": {
                        "asset": "USDT",
                        "balance": "100",
                        "equity": "101",
                    }
                },
            },
            {
                "code": 0,
                "data": {
                    "balances": [
                        {"asset": "USDT", "free": "20", "locked": "5"}
                    ]
                },
            },
            {
                "code": 0,
                "data": [
                    {"accountType": "spot", "usdtBalance": "25"}
                ],
            },
        ]
        requests = []

        def opener(request, *, timeout):
            requests.append(request)
            return _Response(payloads[len(requests) - 1])

        client = BingXClient("key", "secret", opener=opener, clock_ms=lambda: 444)

        futures = client.list_futures_balances()
        spot = client.list_spot_balances()
        overview = client.list_account_asset_overview()

        self.assertEqual(futures[0]["equity"], "101")
        self.assertEqual(spot[0]["free"], "20")
        self.assertEqual(overview[0]["usdtBalance"], "25")
        self.assertIn("/openApi/swap/v3/user/balance?", requests[0].full_url)
        self.assertIn("/openApi/spot/v1/account/balance?", requests[1].full_url)
        self.assertIn(
            "/openApi/account/v1/allAccountBalance?", requests[2].full_url
        )

    def test_futures_commission_rate_is_read_only_and_normalized(self) -> None:
        recorder = _Recorder(
            {
                "code": 0,
                "data": {
                    "commission": {
                        "makerCommissionRate": "0.0002000",
                        "takerCommissionRate": 0.0005,
                    }
                },
            }
        )
        client = BingXClient(
            "key",
            "secret",
            opener=recorder,
            clock_ms=lambda: 555,
        )

        result = client.get_futures_commission_rate()

        self.assertEqual(
            result,
            {
                "market": "futures",
                "maker_rate": "0.0002",
                "taker_rate": "0.0005",
                "source": "bingx-account",
            },
        )
        request, _ = recorder.requests[0]
        self.assertEqual(request.get_method(), "GET")
        self.assertIn(
            "/openApi/swap/v2/user/commissionRate?",
            request.full_url,
        )
        query = request.full_url.split("?", 1)[1]
        keys = {item.split("=", 1)[0] for item in query.split("&")}
        self.assertEqual(keys, {"recvWindow", "timestamp", "signature"})
        self.assertIsNone(request.data)

    def test_spot_commission_rate_normalizes_and_verifies_symbol(self) -> None:
        recorder = _Recorder(
            {
                "code": 0,
                "data": {
                    "symbol": "BTC-USDT",
                    "makerCommissionRate": "0.0010",
                    "takerCommissionRate": "0.001000",
                },
            }
        )
        client = BingXClient(
            "key",
            "secret",
            opener=recorder,
            clock_ms=lambda: 556,
        )

        result = client.get_spot_commission_rate("btc/usdt")

        self.assertEqual(
            result,
            {
                "market": "spot",
                "symbol": "BTC-USDT",
                "maker_rate": "0.001",
                "taker_rate": "0.001",
                "source": "bingx-account",
            },
        )
        request, _ = recorder.requests[0]
        self.assertEqual(request.get_method(), "GET")
        self.assertIn(
            "/openApi/spot/v1/user/commissionRate?",
            request.full_url,
        )
        self.assertIn("symbol=BTC-USDT", request.full_url)
        self.assertIsNone(request.data)

        mismatched = BingXClient(
            "key",
            "secret",
            opener=_Recorder(
                {
                    "code": 0,
                    "data": {
                        "symbol": "ETH-USDT",
                        "makerCommissionRate": "0.001",
                        "takerCommissionRate": "0.001",
                    },
                }
            ),
        )
        with self.assertRaises(BingXResponseError):
            mismatched.get_spot_commission_rate("BTCUSDT")

    def test_commission_rates_reject_malformed_or_unsafe_responses(self) -> None:
        invalid_futures_payloads = (
            {"code": 0, "data": {}},
            {
                "code": 0,
                "data": {
                    "commission": {
                        "makerCommissionRate": "-0.001",
                        "takerCommissionRate": "0.001",
                    }
                },
            },
            {
                "code": 0,
                "data": {
                    "commission": {
                        "makerCommissionRate": "NaN",
                        "takerCommissionRate": "0.001",
                    }
                },
            },
            {
                "code": 0,
                "data": {
                    "commission": {
                        "makerCommissionRate": "0.001",
                        "takerCommissionRate": float("inf"),
                    }
                },
            },
        )
        for payload in invalid_futures_payloads:
            with self.subTest(payload=payload):
                client = BingXClient(
                    "key",
                    "secret",
                    opener=_Recorder(payload),
                )
                with self.assertRaises(BingXResponseError):
                    client.get_futures_commission_rate()

        invalid_spot_payloads = (
            {"code": 0, "data": []},
            {
                "code": 0,
                "data": {
                    "makerCommissionRate": "0.001",
                    "takerCommissionRate": "0.001",
                },
            },
            {
                "code": 0,
                "data": {
                    "symbol": "BTC-USDT",
                    "makerCommissionRate": True,
                    "takerCommissionRate": "0.001",
                },
            },
        )
        for payload in invalid_spot_payloads:
            with self.subTest(payload=payload):
                client = BingXClient(
                    "key",
                    "secret",
                    opener=_Recorder(payload),
                )
                with self.assertRaises(BingXResponseError):
                    client.get_spot_commission_rate("BTCUSDT")

    def test_write_network_failure_is_not_replayed_on_fallback(self) -> None:
        requests = []

        def opener(request, *, timeout):
            requests.append(request.full_url)
            raise URLError("response lost")

        client = BingXClient("key", "secret", opener=opener)

        with self.assertRaises(BingXNetworkError):
            client.create_spot_order(
                "BTCUSDT",
                "BUY",
                quote_order_qty="50",
                client_order_id="spot_no_replay",
            )

        self.assertEqual(len(requests), 1)
        self.assertTrue(requests[0].startswith(TESTNET_BASE_URL))

    def test_delete_network_failure_is_not_replayed_on_fallback(self) -> None:
        requests = []

        def opener(request, *, timeout):
            requests.append(request)
            raise URLError("delete response lost")

        client = BingXClient(
            "key",
            "secret",
            opener=opener,
            clock_ms=lambda: 1_700_000_000_123,
        )

        with self.assertRaises(BingXNetworkError):
            client.cancel_futures_order(
                "BTCUSDT",
                client_order_id="delete_no_replay",
            )

        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0].get_method(), "DELETE")
        self.assertTrue(requests[0].full_url.startswith(TESTNET_BASE_URL))
        self.assertFalse(
            requests[0].full_url.startswith(TESTNET_FALLBACK_BASE_URL)
        )

    def test_mutation_responses_require_verifiable_identity_and_status(self) -> None:
        empty_client = BingXClient(
            "key",
            "secret",
            opener=_Recorder({"code": 0, "data": {}}),
        )
        with self.assertRaises(BingXResponseError):
            empty_client.create_futures_order(
                "BTCUSDT",
                "BUY",
                notional_usdt="25",
                client_order_id="futures_exact",
            )

        cancel_client = BingXClient(
            "key",
            "secret",
            opener=_Recorder(
                {
                    "code": 0,
                    "data": {"orderId": "42", "status": "NEW"},
                }
            ),
        )
        with self.assertRaises(BingXResponseError):
            cancel_client.cancel_spot_order("BTCUSDT", order_id="42")

        close_client = BingXClient(
            "key",
            "secret",
            opener=_Recorder(
                {"code": 0, "data": {"positionId": "position_1"}}
            ),
        )
        with self.assertRaises(BingXResponseError):
            close_client.close_position_by_id("position_1")

        malformed_query = BingXClient(
            "key",
            "secret",
            opener=_Recorder(
                {"code": 0, "data": {"status": "NEW"}}
            ),
        )
        with self.assertRaises(BingXResponseError):
            malformed_query.query_spot_order(
                "BTCUSDT", client_order_id="spot_missing_identity"
            )

    def test_quantity_rounding_never_increases_exposure(self) -> None:
        self.assertEqual(BingXClient.round_quantity("1.2399", 2), "1.23")
        with self.assertRaises(ValueError):
            BingXClient.round_quantity("0.001", 2)


if __name__ == "__main__":
    unittest.main()
