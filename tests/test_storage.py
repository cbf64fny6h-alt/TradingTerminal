import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from trading_app.storage import AuditStore


class AuditStoreTests(unittest.TestCase):
    def test_upgrade_tightens_existing_directory_before_sqlite_opens(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            data_directory = Path(directory) / "existing-data"
            data_directory.mkdir()
            data_directory.chmod(0o755)
            audit_path = data_directory / "audit.sqlite3"
            audit_path.touch()
            audit_path.chmod(0o644)
            permissions_at_connect = []

            original_connect = __import__("sqlite3").connect

            def observing_connect(*args, **kwargs):
                permissions_at_connect.append(
                    (
                        stat.S_IMODE(data_directory.stat().st_mode),
                        stat.S_IMODE(audit_path.stat().st_mode),
                    )
                )
                return original_connect(*args, **kwargs)

            with patch(
                "trading_app.storage.sqlite3.connect",
                side_effect=observing_connect,
            ):
                store = AuditStore(audit_path)

            self.assertEqual(permissions_at_connect, [(0o700, 0o600)])
            self.assertEqual(
                stat.S_IMODE(data_directory.stat().st_mode),
                stat.S_IRWXU,
            )
            for suffix in ("", "-wal", "-shm"):
                candidate = audit_path.with_name(audit_path.name + suffix)
                self.assertTrue(candidate.exists())
                self.assertEqual(
                    stat.S_IMODE(candidate.stat().st_mode),
                    stat.S_IRUSR | stat.S_IWUSR,
                )
            store.close()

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
