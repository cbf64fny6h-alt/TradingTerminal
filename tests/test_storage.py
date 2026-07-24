import tempfile
import unittest
from pathlib import Path

from trading_app.storage import AuditStore


class AuditStoreTests(unittest.TestCase):
    def test_signal_is_idempotent_and_events_are_returned_newest_first(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = AuditStore(Path(directory) / "audit.sqlite3")
            self.assertTrue(
                store.add_signal(
                    "signal-1",
                    "BTCUSDT",
                    {"side": "Buy", "entry": "50000"},
                )
            )
            self.assertFalse(
                store.add_signal(
                    "signal-1",
                    "BTCUSDT",
                    {"side": "Buy", "entry": "50000"},
                )
            )
            store.update_signal_status("signal-1", "executed")
            self.assertEqual(store.list_signals()[0]["status"], "executed")

            first = store.add_event("info", "startup", "started")
            second = store.add_event("warning", "source", "delayed", {"seconds": 8})
            events = store.list_events()
            self.assertEqual([event["id"] for event in events], [second, first])
            self.assertEqual(events[0]["details"], {"seconds": 8})
            store.close()

    def test_outstanding_signal_query_has_execution_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = AuditStore(Path(directory) / "audit.sqlite3")
            store.add_signal(
                "submitted-1",
                "BTCUSDT",
                {"side": "long", "close_at": "2026-01-01T12:00:00+00:00"},
                status="submitted",
            )
            store.add_signal(
                "rejected-1",
                "ETHUSDT",
                {"side": "long", "close_at": "2026-01-01T12:00:00+00:00"},
                status="rejected",
            )
            store.update_signal_execution(
                "submitted-1",
                reserved_notional="25",
                execution_mode="testnet",
                client_order_id="ct_abc",
                exchange_order_id="90071992547409931",
            )

            outstanding = store.list_signals_by_status("submitted")

            self.assertEqual(len(outstanding), 1)
            self.assertEqual(outstanding[0]["source_id"], "submitted-1")
            self.assertEqual(outstanding[0]["reserved_notional"], "25")
            self.assertEqual(outstanding[0]["execution_mode"], "testnet")
            self.assertEqual(outstanding[0]["client_order_id"], "ct_abc")
            self.assertEqual(
                outstanding[0]["exchange_order_id"], "90071992547409931"
            )
            store.close()


if __name__ == "__main__":
    unittest.main()
