import unittest

from pydantic import ValidationError

from trading_app.schemas import FuturesOrderInput, SpotOrderInput, TerminalConfig


class TerminalConfigTests(unittest.TestCase):
    def test_rejects_leverage_above_risk_limit(self) -> None:
        with self.assertRaises(ValidationError):
            TerminalConfig(global_leverage=20, risk={"max_leverage": 10})

    def test_normalizes_pair_symbol(self) -> None:
        config = TerminalConfig(pairs={"btc/usdt": {"enabled": True}})
        self.assertIn("BTCUSDT", config.pairs)

    def test_rejects_order_notional_above_position_limit(self) -> None:
        with self.assertRaises(ValidationError):
            TerminalConfig(
                global_order_usdt=101,
                risk={"max_position_usdt": 100, "max_total_exposure_usdt": 300},
            )

    def test_spot_order_requires_exactly_one_quantity_mode(self) -> None:
        by_amount = SpotOrderInput(
            symbol="BTCUSDT",
            side="Buy",
            order_type="Market",
            quote_order_qty=50,
        )
        self.assertIsNone(by_amount.qty)
        self.assertEqual(by_amount.quote_order_qty, 50)
        for payload in (
            {},
            {"qty": 0.001, "quote_order_qty": 50},
            {"quote_order_qty": True},
        ):
            with self.subTest(payload=payload):
                with self.assertRaises(ValueError):
                    SpotOrderInput(
                        symbol="BTCUSDT",
                        side="Buy",
                        order_type="Market",
                        **payload,
                    )

    def test_futures_order_rejects_boolean_numeric_values(self) -> None:
        with self.assertRaises(ValueError):
            FuturesOrderInput(
                symbol="BTCUSDT",
                side="Long",
                order_type="Market",
                margin_usdt=True,
                leverage=True,
            )

    def test_manual_futures_order_allows_exchange_sizing_and_optional_protection(
        self,
    ) -> None:
        order = FuturesOrderInput(
            symbol="BTCUSDT",
            side="Long",
            order_type="Market",
            margin_usdt=2_000_000,
            leverage=125,
        )

        self.assertEqual(order.margin_usdt, 2_000_000)
        self.assertEqual(order.leverage, 125)
        self.assertIsNone(order.stop_loss)
        self.assertIsNone(order.take_profit)

    def test_manual_futures_order_rejects_non_finite_margin(self) -> None:
        with self.assertRaises(ValidationError):
            FuturesOrderInput(
                symbol="BTCUSDT",
                side="Long",
                order_type="Market",
                margin_usdt=float("inf"),
                leverage=1,
            )


if __name__ == "__main__":
    unittest.main()
