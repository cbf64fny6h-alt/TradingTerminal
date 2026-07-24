import asyncio
import json
import unittest
from decimal import Decimal

from trading_app.api import create_app
from trading_app.charts import (
    FundingSnapshot,
    Market,
    MarketSymbol,
    OrderBookLevel,
    OrderBookSnapshot,
)


class _Terminal:
    def start(self):
        pass

    def stop(self):
        pass

    def trading_costs(self, symbol, market):
        return {
            "symbol": symbol,
            "market": market,
            "maker_rate": None,
            "taker_rate": None,
            "source": "paper-public-fallback",
            "account_specific": False,
            "mode": "paper",
        }


class _Charts:
    def order_book(self, symbol, *, market, limit):
        return OrderBookSnapshot(
            symbol="BTC-USDT",
            market=Market.parse(market),
            bids=(OrderBookLevel("100", "2"),),
            asks=(OrderBookLevel("101", "3"),),
            timestamp=1_700_000_000_000,
        )

    def funding(self, symbol):
        return FundingSnapshot(
            symbol="BTC-USDT",
            funding_rate=Decimal("0.0001"),
            next_funding_time=1_700_001_000_000,
            timestamp=1_700_000_000_000,
            mark_price=Decimal("100"),
        )

    def list_symbols(self, *, market):
        return [
            MarketSymbol(
                symbol="BTC-USDT",
                market=Market.parse(market),
                active=True,
                base_asset="BTC",
                quote_asset="USDT",
                maker_fee_rate=Decimal("0.0002"),
                taker_fee_rate=Decimal("0.0005"),
            )
        ]


async def _get_json(app, path, query):
    messages = []
    sent = False

    async def receive():
        nonlocal sent
        if sent:
            return {"type": "http.disconnect"}
        sent = True
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        messages.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": query.encode(),
        "root_path": "",
        "headers": [(b"host", b"testserver")],
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
    }
    await app(scope, receive, send)
    start = next(item for item in messages if item["type"] == "http.response.start")
    body = b"".join(
        item.get("body", b"")
        for item in messages
        if item["type"] == "http.response.body"
    )
    return start["status"], json.loads(body)


class Release060MarketAPITests(unittest.TestCase):
    def setUp(self):
        self.app = create_app(_Terminal(), chart_data_client=_Charts())

    def test_depth_and_funding_routes_return_normalized_snapshots(self):
        depth_status, depth = asyncio.run(
            _get_json(
                self.app,
                "/api/market/depth",
                "symbol=BTCUSDT&market=futures&limit=20",
            )
        )
        funding_status, funding = asyncio.run(
            _get_json(
                self.app,
                "/api/market/funding",
                "symbol=BTCUSDT",
            )
        )

        self.assertEqual(depth_status, 200)
        self.assertEqual(depth["best_bid"], 100.0)
        self.assertEqual(depth["spread"], 1.0)
        self.assertEqual(funding_status, 200)
        self.assertEqual(funding["funding_rate_percent"], 0.01)

    def test_cost_route_uses_labelled_public_fallback_in_paper(self):
        status, result = asyncio.run(
            _get_json(
                self.app,
                "/api/trading/costs",
                "symbol=BTCUSDT&market=futures",
            )
        )

        self.assertEqual(status, 200)
        self.assertEqual(result["maker_rate"], "0.0002")
        self.assertEqual(result["taker_rate"], "0.0005")
        self.assertEqual(result["source"], "bingx-contract-default")
        self.assertFalse(result["account_specific"])


if __name__ == "__main__":
    unittest.main()
