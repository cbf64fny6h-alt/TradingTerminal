import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from trading_app.service import (
    TerminalServiceError,
    create_default_service,
)


class _Market:
    def spot_price(self, _symbol: str) -> Decimal:
        return Decimal("100")

    def futures_mark_price(self, _symbol: str) -> Decimal:
        return Decimal("100")


class PaperSpotPersistenceTests(unittest.TestCase):
    def test_open_order_and_cancellation_survive_restart(self) -> None:
        with tempfile.TemporaryDirectory() as raw_directory:
            directory = Path(raw_directory)
            config_path = directory / "config.json"
            audit_path = directory / "audit.sqlite3"

            first = create_default_service(config_path, audit_path)
            first.public_market = _Market()
            try:
                created = first.place_spot_order(
                    symbol="BTCUSDT",
                    side="BUY",
                    order_type="LIMIT",
                    qty=None,
                    quote_order_qty=Decimal("50"),
                    price=Decimal("90"),
                    confirmation=None,
                )
            finally:
                first.audit_store.close()

            second = create_default_service(config_path, audit_path)
            second.public_market = _Market()
            try:
                restored = [
                    item
                    for item in second.orders()
                    if item.get("market_type") == "spot"
                ]
                self.assertEqual(len(restored), 1)
                self.assertEqual(restored[0]["id"], created["id"])
                self.assertEqual(restored[0]["status"], "new")
                second.cancel_order(
                    created["id"],
                    symbol="BTCUSDT",
                    market="spot",
                    confirmation=None,
                )
            finally:
                second.audit_store.close()

            third = create_default_service(config_path, audit_path)
            try:
                restored = [
                    item
                    for item in third.orders()
                    if item.get("market_type") == "spot"
                ]
                self.assertEqual(restored[0]["status"], "canceled")
                self.assertTrue(
                    (directory / "paper-spot-state.json").is_file()
                )
            finally:
                third.audit_store.close()

    def test_corrupt_spot_state_is_not_silently_reset(self) -> None:
        with tempfile.TemporaryDirectory() as raw_directory:
            directory = Path(raw_directory)
            (directory / "paper-spot-state.json").write_text(
                '{"schema":"wrong","orders":[]}',
                encoding="utf-8",
            )
            with self.assertRaisesRegex(
                TerminalServiceError, "повреждено"
            ):
                create_default_service(
                    directory / "config.json",
                    directory / "audit.sqlite3",
                )


if __name__ == "__main__":
    unittest.main()
