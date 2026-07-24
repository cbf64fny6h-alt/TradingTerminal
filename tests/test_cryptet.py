import unittest
from datetime import UTC, datetime
from decimal import Decimal

from urllib.request import Request

from trading_app.cryptet import (
    CryptETClient,
    CryptETRedirectHandler,
    CryptETNetworkError,
    CryptETParseError,
    parse_rss,
    parse_signal_html,
)
from trading_app.models import Side


def _encode_price(value: str) -> str:
    """Inverse of the current small CryptET substitution, for fixtures only."""

    table = "09-+25.,487 631"
    return "".join(chr(66 + index + table.index(char)) for index, char in enumerate(value))


def _signal_html(
    *,
    side_class: str = "buy",
    entry: str = "100",
    tp: str = "110",
    sl: str = "90",
    source_url: str = "https://cryptet.com/ru/signals/one/btc_usdt/42?utm=x",
) -> str:
    return f"""
    <html>
      <head><meta property="og:url" content="{source_url}"></head>
      <body>
        <section class="signal-card {side_class}">
          <h1>BTC / USDT</h1>
          <div class="signal-row">Покупайте за <script>f('{_encode_price(entry)}')</script></div>
          <div class="signal-row">Take profit <script>f('{_encode_price(tp)}')</script></div>
          <div class="signal-row">Stop loss <script>f('{_encode_price(sl)}')</script></div>
          <div class="signal-row">From <script>hhmm(1700000000000)</script></div>
          <div class="signal-row">Till <script>hhmm(1700003600000)</script></div>
        </section>
      </body>
    </html>
    """


class CryptETParserTests(unittest.TestCase):
    def test_rss_repairs_named_entity_deduplicates_and_strips_tracking(self) -> None:
        feed = """<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0"><channel>
          <item>
            <title>BTC&nbsp;/USDT</title>
            <link>/ru/signals/one/btc_usdt/42?utm=feed</link>
            <pubDate>Tue, 14 Nov 2023 22:13:20 +0000</pubDate>
          </item>
          <item>
            <title>duplicate</title>
            <link>https://cryptet.com/ru/signals/one/btc_usdt/42?other=1</link>
          </item>
        </channel></rss>"""

        references = parse_rss(feed)

        self.assertEqual(len(references), 1)
        self.assertEqual(
            references[0].url,
            "https://cryptet.com/ru/signals/one/btc_usdt/42",
        )
        self.assertEqual(references[0].source_id, references[0].url)
        self.assertEqual(references[0].title, "BTC\N{NO-BREAK SPACE}/USDT")
        self.assertEqual(
            references[0].published_at,
            datetime(2023, 11, 14, 22, 13, 20, tzinfo=UTC),
        )

    def test_parses_encoded_long_signal_and_stable_canonical_id(self) -> None:
        signal = parse_signal_html(
            _signal_html(),
            source_url="https://cryptet.com/ru/signals/one/btc_usdt/fallback",
        )

        self.assertEqual(signal.pair, "BTCUSDT")
        self.assertIs(signal.side, Side.LONG)
        self.assertEqual(signal.entry, Decimal("100"))
        self.assertEqual(signal.tp, Decimal("110"))
        self.assertEqual(signal.sl, Decimal("90"))
        self.assertEqual(
            signal.valid_from, datetime.fromtimestamp(1_700_000_000, tz=UTC)
        )
        self.assertEqual(
            signal.close_at, datetime.fromtimestamp(1_700_003_600, tz=UTC)
        )
        self.assertEqual(
            signal.source_id,
            "https://cryptet.com/ru/signals/one/btc_usdt/42",
        )
        self.assertEqual(signal.source_url, signal.source_id)

    def test_parses_short_signal_with_visible_numeric_prices(self) -> None:
        markup = """
        <div class="signal-card sell">
          ETH_USDT
          <div class="signal-row">Sell at 100</div>
          <div class="signal-row">TP 90</div>
          <div class="signal-row">SL 110</div>
          <div class="signal-row">From<script>hhmm(1700000000)</script></div>
          <div class="signal-row">Till<script>hhmm(1700003600)</script></div>
        </div>
        """

        signal = parse_signal_html(
            markup,
            source_url="https://cryptet.com/ru/signals/one/eth_usdt/7",
        )

        self.assertEqual(signal.pair, "ETHUSDT")
        self.assertIs(signal.side, Side.SHORT)
        self.assertEqual((signal.entry, signal.tp, signal.sl), (Decimal("100"), Decimal("90"), Decimal("110")))

    def test_inconsistent_prices_are_rejected(self) -> None:
        with self.assertRaisesRegex(CryptETParseError, "inconsistent signal values"):
            parse_signal_html(_signal_html(tp="80", sl="90"))

    def test_missing_timestamps_are_rejected(self) -> None:
        with self.assertRaisesRegex(CryptETParseError, "timestamps are missing"):
            parse_signal_html(
                """
                <div class="signal-card buy">BTC/USDT
                  <div class="signal-row">Entry 100</div>
                  <div class="signal-row">TP 110</div>
                  <div class="signal-row">SL 90</div>
                </div>
                """
            )

    def test_fetch_latest_isolates_one_bad_signal_page(self) -> None:
        first = "https://cryptet.com/ru/signals/one/btc_usdt/1"
        second = "https://cryptet.com/ru/signals/one/eth_usdt/2"
        feed = f"""
        <rss><channel>
          <item><link>{first}</link></item>
          <item><link>{second}</link></item>
        </channel></rss>
        """
        fixtures = {
            "https://cryptet.com/ru/signals/rss": feed,
            first: _signal_html(source_url=first),
            second: "<html>signal is incomplete</html>",
        }
        client = CryptETClient(fetcher=lambda url: fixtures[url])

        result = client.fetch_latest(limit=2)

        self.assertEqual(len(result.signals), 1)
        self.assertEqual(result.signals[0].pair, "BTCUSDT")
        self.assertEqual(len(result.failures), 1)
        self.assertEqual(result.failures[0].url, second)
        self.assertEqual(result.failures[0].error_type, "CryptETParseError")

    def test_signal_url_is_restricted_to_cryptet_before_fetch(self) -> None:
        called = False

        def fetcher(_url):
            nonlocal called
            called = True
            return ""

        client = CryptETClient(fetcher=fetcher)
        with self.assertRaises(CryptETNetworkError):
            client.fetch_signal("https://example.com/signals/one/btc_usdt/1")
        self.assertFalse(called)


class CryptETRedirectHandlerTests(unittest.TestCase):
    """Редирект не должен уводить читатель сигналов с домена CryptET."""

    def _redirect_to(self, target: str):
        handler = CryptETRedirectHandler()
        request = Request("https://cryptet.com/ru/signals/one/btc_usdt/1")
        return handler.redirect_request(
            request, None, 302, "Found", {"location": target}, target
        )

    def test_same_host_redirect_is_followed(self) -> None:
        # Локализованный путь -> канонический: этот переход обязан работать.
        followed = self._redirect_to(
            "https://cryptet.com/signals/one/btc_usdt/1"
        )
        self.assertIsNotNone(followed)

    def test_www_host_redirect_is_followed(self) -> None:
        followed = self._redirect_to(
            "https://www.cryptet.com/ru/signals/one/btc_usdt/1"
        )
        self.assertIsNotNone(followed)

    def test_foreign_host_redirect_is_blocked(self) -> None:
        # Иначе проверка домена обходится одним ответом 302.
        self.assertIsNone(
            self._redirect_to("https://evil.example/signals/one/btc_usdt/1")
        )

    def test_downgrade_to_http_is_blocked(self) -> None:
        self.assertIsNone(
            self._redirect_to("http://cryptet.com/ru/signals/one/btc_usdt/1")
        )


if __name__ == "__main__":
    unittest.main()
