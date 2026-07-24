import asyncio
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path

from pydantic import ValidationError

from trading_app.api import create_app
from trading_app.schemas import UIPreferencesInput
from trading_app.service import TerminalServiceError, create_default_service
from trading_app.ui_preferences import (
    ManualLayoutPreferences,
    UIPreferences,
    UIPreferencesStore,
    UIPreferencesStoreError,
)


PREFERENCES = {
    "manual_symbol": "ETHUSDT",
    "manual_market": "spot",
    "manual_timeframe": "4h",
    "active_indicators": ["EMA", "BOLL", "SAR"],
    "sidebar_collapsed": True,
    "chart_refresh_ms": 5_000,
    "saved_manual_leverage": 125,
    "manual_layout": {
        "column_percent": 61,
        "row_percent": 69,
    },
}


class UIPreferencesStoreTests(unittest.TestCase):
    def test_defaults_and_owner_only_atomic_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as raw_directory:
            path = Path(raw_directory) / "ui-preferences.json"
            store = UIPreferencesStore(path)

            self.assertEqual(store.load(), UIPreferences())
            saved = store.save(PREFERENCES)

            self.assertEqual(saved.to_dict(), PREFERENCES)
            self.assertEqual(store.load(), saved)
            self.assertEqual(
                stat.S_IMODE(os.stat(path).st_mode),
                stat.S_IRUSR | stat.S_IWUSR,
            )
            payload = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(payload["schema"], "cryptet-ui-preferences")
            self.assertEqual(payload["version"], 2)
            self.assertEqual(payload["preferences"], PREFERENCES)
            self.assertEqual(
                list(path.parent.glob(".ui-preferences.json.*.tmp")),
                [],
            )

    def test_service_preferences_survive_a_full_restart(self) -> None:
        with tempfile.TemporaryDirectory() as raw_directory:
            directory = Path(raw_directory)
            config_path = directory / "config.json"
            audit_path = directory / "audit.sqlite3"

            first = create_default_service(config_path, audit_path)
            try:
                self.assertEqual(
                    first.get_ui_preferences(),
                    UIPreferences().to_dict(),
                )
                saved = first.update_ui_preferences(PREFERENCES)
                self.assertEqual(saved, PREFERENCES)
            finally:
                first.audit_store.close()

            second = create_default_service(config_path, audit_path)
            try:
                self.assertEqual(second.get_ui_preferences(), PREFERENCES)
                self.assertEqual(
                    second.ui_preferences_store.path,
                    directory / "ui-preferences.json",
                )
            finally:
                second.audit_store.close()

    def test_version_one_preferences_migrate_in_memory_and_save_as_v2(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as raw_directory:
            path = Path(raw_directory) / "ui-preferences.json"
            legacy_preferences = {
                key: value
                for key, value in PREFERENCES.items()
                if key != "manual_layout"
            }
            legacy_payload = {
                "schema": "cryptet-ui-preferences",
                "version": 1,
                "preferences": legacy_preferences,
            }
            original = json.dumps(
                legacy_payload,
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            ) + "\n"
            path.write_text(original, encoding="utf-8")
            store = UIPreferencesStore(path)

            loaded = store.load()

            self.assertEqual(
                loaded.to_dict()["manual_layout"],
                {"column_percent": 64, "row_percent": 66},
            )
            self.assertEqual(path.read_text(encoding="utf-8"), original)

            store.save(loaded)
            migrated = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(migrated["version"], 2)
            self.assertEqual(
                migrated["preferences"]["manual_layout"],
                {"column_percent": 64, "row_percent": 66},
            )

    def test_service_starts_from_v1_and_migrates_on_the_next_update(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as raw_directory:
            directory = Path(raw_directory)
            path = directory / "ui-preferences.json"
            legacy_preferences = {
                key: value
                for key, value in PREFERENCES.items()
                if key != "manual_layout"
            }
            original = json.dumps(
                {
                    "schema": "cryptet-ui-preferences",
                    "version": 1,
                    "preferences": legacy_preferences,
                },
                ensure_ascii=False,
                sort_keys=True,
            ).encode("utf-8")
            path.write_bytes(original)

            first = create_default_service(
                directory / "config.json",
                directory / "audit.sqlite3",
            )
            try:
                loaded = first.get_ui_preferences()
                self.assertEqual(
                    loaded["manual_layout"],
                    {"column_percent": 64, "row_percent": 66},
                )
                self.assertEqual(path.read_bytes(), original)
                first.update_ui_preferences(loaded)
            finally:
                first.audit_store.close()

            migrated = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(migrated["version"], 2)

            second = create_default_service(
                directory / "config.json",
                directory / "audit.sqlite3",
            )
            try:
                self.assertEqual(
                    second.get_ui_preferences()["manual_layout"],
                    {"column_percent": 64, "row_percent": 66},
                )
            finally:
                second.audit_store.close()

    def test_corruption_fails_closed_and_is_not_reset_at_startup(self) -> None:
        with tempfile.TemporaryDirectory() as raw_directory:
            directory = Path(raw_directory)
            preferences_path = directory / "ui-preferences.json"
            corrupt = b'{"schema":"wrong","preferences":{}}\n'
            preferences_path.write_bytes(corrupt)

            with self.assertRaisesRegex(
                TerminalServiceError,
                "повреждены.*не были сброшены",
            ):
                create_default_service(
                    directory / "config.json",
                    directory / "audit.sqlite3",
                )

            self.assertEqual(preferences_path.read_bytes(), corrupt)

    def test_unknown_version_and_malformed_legacy_document_fail_closed(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as raw_directory:
            path = Path(raw_directory) / "ui-preferences.json"
            legacy_preferences = {
                key: value
                for key, value in PREFERENCES.items()
                if key != "manual_layout"
            }
            cases = (
                {
                    "schema": "cryptet-ui-preferences",
                    "version": 3,
                    "preferences": PREFERENCES,
                },
                {
                    "schema": "cryptet-ui-preferences",
                    "version": 2.0,
                    "preferences": PREFERENCES,
                },
                {
                    "schema": "cryptet-ui-preferences",
                    "version": "2",
                    "preferences": PREFERENCES,
                },
                {
                    "schema": "cryptet-ui-preferences",
                    "version": True,
                    "preferences": legacy_preferences,
                },
                {
                    "schema": "cryptet-ui-preferences",
                    "version": 1,
                    "preferences": {
                        **legacy_preferences,
                        "manual_layout": PREFERENCES["manual_layout"],
                    },
                },
                {
                    "schema": "cryptet-ui-preferences",
                    "version": 2,
                    "preferences": legacy_preferences,
                },
            )
            for payload in cases:
                with self.subTest(payload=payload):
                    original = json.dumps(payload).encode("utf-8")
                    path.write_bytes(original)
                    with self.assertRaises(UIPreferencesStoreError):
                        UIPreferencesStore(path).load()
                    self.assertEqual(path.read_bytes(), original)

    def test_store_rejects_extra_fields_duplicates_and_wrong_types(self) -> None:
        with tempfile.TemporaryDirectory() as raw_directory:
            store = UIPreferencesStore(
                Path(raw_directory) / "ui-preferences.json"
            )
            cases = (
                {**PREFERENCES, "api_secret": "must-not-be-here"},
                {
                    **PREFERENCES,
                    "active_indicators": ["MA", "MA"],
                },
                {**PREFERENCES, "manual_symbol": "BTCUSD"},
                {**PREFERENCES, "sidebar_collapsed": 1},
                {**PREFERENCES, "chart_refresh_ms": True},
                {**PREFERENCES, "saved_manual_leverage": False},
                {
                    **PREFERENCES,
                    "manual_layout": {
                        "column_percent": True,
                        "row_percent": 69,
                    },
                },
                {
                    **PREFERENCES,
                    "manual_layout": {
                        "column_percent": 34,
                        "row_percent": 69,
                    },
                },
                {
                    **PREFERENCES,
                    "manual_layout": {
                        "column_percent": 61,
                        "row_percent": 76,
                    },
                },
            )
            for candidate in cases:
                with self.subTest(candidate=candidate):
                    with self.assertRaises(UIPreferencesStoreError):
                        store.save(candidate)
            self.assertFalse(store.path.exists())

    def test_store_revalidates_typed_preferences_before_writing(self) -> None:
        with tempfile.TemporaryDirectory() as raw_directory:
            store = UIPreferencesStore(
                Path(raw_directory) / "ui-preferences.json"
            )
            invalid = UIPreferences(
                manual_layout=ManualLayoutPreferences(
                    column_percent=99,
                    row_percent=-1,
                )
            )

            with self.assertRaises(UIPreferencesStoreError):
                store.save(invalid)

            self.assertFalse(store.path.exists())

    def test_pydantic_contract_normalizes_and_rejects_invalid_values(self) -> None:
        normalized = UIPreferencesInput.model_validate(
            {**PREFERENCES, "manual_symbol": "eth/usdt"}
        )
        self.assertEqual(normalized.manual_symbol, "ETHUSDT")

        cases = (
            {**PREFERENCES, "active_indicators": ["MA", "MA"]},
            {**PREFERENCES, "manual_market": "margin"},
            {**PREFERENCES, "manual_timeframe": "30m"},
            {**PREFERENCES, "chart_refresh_ms": 3_000},
            {**PREFERENCES, "saved_manual_leverage": 1_001},
            {**PREFERENCES, "sidebar_collapsed": "yes"},
            {
                **PREFERENCES,
                "manual_layout": {
                    "column_percent": False,
                    "row_percent": 69,
                },
            },
            {
                **PREFERENCES,
                "manual_layout": {
                    "column_percent": "61",
                    "row_percent": 69,
                },
            },
            {
                **PREFERENCES,
                "manual_layout": {
                    "column_percent": 61,
                    "row_percent": 69.0,
                },
            },
            {
                **PREFERENCES,
                "manual_layout": {
                    "column_percent": 76,
                    "row_percent": 69,
                },
            },
            {**PREFERENCES, "unexpected": True},
        )
        for candidate in cases:
            with self.subTest(candidate=candidate):
                with self.assertRaises(ValidationError):
                    UIPreferencesInput.model_validate(candidate)


class UIPreferencesAPITests(unittest.TestCase):
    @staticmethod
    async def _request(
        app,
        method: str,
        path: str,
        *,
        payload: dict | None = None,
        mutation_header: bool = False,
    ) -> tuple[int, dict]:
        body = (
            b""
            if payload is None
            else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        )
        messages = []
        request_sent = False

        async def receive():
            nonlocal request_sent
            if request_sent:
                return {"type": "http.disconnect"}
            request_sent = True
            return {
                "type": "http.request",
                "body": body,
                "more_body": False,
            }

        async def send(message):
            messages.append(message)

        headers = [(b"host", b"testserver")]
        if payload is not None:
            headers.append((b"content-type", b"application/json"))
        if mutation_header:
            headers.append((b"x-terminal-request", b"1"))
        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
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
        response_body = b"".join(
            message.get("body", b"")
            for message in messages
            if message["type"] == "http.response.body"
        )
        return start["status"], json.loads(response_body or b"{}")

    def test_get_put_validation_and_restart_contract(self) -> None:
        with tempfile.TemporaryDirectory() as raw_directory:
            directory = Path(raw_directory)
            config_path = directory / "config.json"
            audit_path = directory / "audit.sqlite3"
            service = create_default_service(config_path, audit_path)
            app = create_app(service)
            try:
                status, body = asyncio.run(
                    self._request(app, "GET", "/api/ui/preferences")
                )
                self.assertEqual(status, 200)
                self.assertEqual(body, UIPreferences().to_dict())

                status, body = asyncio.run(
                    self._request(
                        app,
                        "PUT",
                        "/api/ui/preferences",
                        payload={
                            **PREFERENCES,
                            "manual_symbol": "eth/usdt",
                        },
                        mutation_header=True,
                    )
                )
                self.assertEqual(status, 200)
                self.assertEqual(body, PREFERENCES)

                status, _ = asyncio.run(
                    self._request(
                        app,
                        "PUT",
                        "/api/ui/preferences",
                        payload={
                            **PREFERENCES,
                            "active_indicators": ["MA", "MA"],
                        },
                        mutation_header=True,
                    )
                )
                self.assertEqual(status, 422)

                status, _ = asyncio.run(
                    self._request(
                        app,
                        "PUT",
                        "/api/ui/preferences",
                        payload=PREFERENCES,
                    )
                )
                self.assertEqual(status, 403)
            finally:
                service.audit_store.close()

            restarted = create_default_service(config_path, audit_path)
            try:
                self.assertEqual(
                    restarted.get_ui_preferences(),
                    PREFERENCES,
                )
            finally:
                restarted.audit_store.close()


if __name__ == "__main__":
    unittest.main()
