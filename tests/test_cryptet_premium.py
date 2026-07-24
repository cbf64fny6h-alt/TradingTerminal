import unittest

from trading_app.cryptet_premium import CryptETPremiumSession


class CryptETPremiumSessionTests(unittest.TestCase):
    def test_rejects_non_cryptet_url_before_network(self) -> None:
        session = CryptETPremiumSession("user@example.com", "not-a-real-password")
        with self.assertRaises(ValueError):
            session.get_html("https://example.com/signals")

    def test_detects_free_delay_page(self) -> None:
        self.assertTrue(
            CryptETPremiumSession.is_delayed_page(
                '<a href="/ru/account/upgrade">Premium</a> Подождите 8 минут до открытия'
            )
        )
        self.assertFalse(
            CryptETPremiumSession.is_delayed_page(
                "Покупать 1879.6 Take profit 1891.9 Stop loss 1864.2"
            )
        )


if __name__ == "__main__":
    unittest.main()
