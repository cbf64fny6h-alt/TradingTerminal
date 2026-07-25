import asyncio
import json
import unittest

from trading_app.api import create_app


SIGNAL_ID = (
    "https://cryptet.com/ru/signals/one/btc_usdt/2026/07/25/1200"
)


class _SignalCardTerminalStub:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass

    def stop_automation(self) -> None:
        pass

    def status(self) -> dict:
        return {
            "source": {"state": "online"},
            "exchange": {"mode": "paper"},
            "automation": {"enabled": False, "kill_switch": False},
        }

    def copy_signal_cards(self, limit: int = 100) -> list[dict]:
        self.calls.append(("cards", limit))
        return [
            {
                "source_id": SIGNAL_ID,
                "pair": "BTCUSDT",
                "side": "long",
                "entry": "100",
                "tp": "110",
                "sl": "90",
                "received_at": "2026-07-25T12:00:00+00:00",
                "expires_at": "2026-07-25T16:00:00+00:00",
                "status": "submitted",
                "provider_state": "active",
                "closure_reason": None,
                "can_force_close": True,
                "position": {
                    "id": "paper-position-1",
                    "status": "open",
                    "entry_price": "100",
                    "mark_price": "101",
                    "quantity": "0.25",
                    "leverage": 3,
                    "margin_usdt": "8.33333333",
                    "unrealized_pnl": "0.25",
                },
            },
            {
                "source_id": f"{SIGNAL_ID}-unlinked",
                "pair": "BTCUSDT",
                "side": "long",
                "entry": "100",
                "tp": "110",
                "sl": "90",
                "received_at": "2026-07-25T12:01:00+00:00",
                "expires_at": "2026-07-25T16:01:00+00:00",
                "status": "submitted",
                "provider_state": "active",
                "closure_reason": None,
                "can_force_close": False,
                "order": None,
                "position": None,
                "execution": {
                    "client_order_id": None,
                    "exchange_order_id": None,
                    "position_id": None,
                },
            },
        ]

    # Keep the test compatible with a small service alias while the canonical
    # implementation name remains copy_signal_cards.
    signal_cards = copy_signal_cards

    def force_close_signal(
        self, source_id: str, confirmation: str | None = None
    ) -> dict:
        self.calls.append(("force-close", source_id, confirmation))
        return {
            "source_id": source_id,
            "status": "closed",
            "closure_reason": "operator",
            "position_id": "paper-position-1",
        }


class SignalCardAPIContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.token = "s" * 64
        self.terminal = _SignalCardTerminalStub()
        self.app = create_app(self.terminal, session_token=self.token)
        self.read_headers = {"X-Terminal-Session": self.token}
        self.mutation_headers = {
            **self.read_headers,
            "X-Terminal-Request": "1",
            "Content-Type": "application/json",
        }

    @staticmethod
    async def _request(
        app,
        method: str,
        path: str,
        *,
        headers: dict[str, str] | None = None,
        body: bytes = b"",
        query: str = "",
    ) -> tuple[int, dict[str, str], bytes]:
        messages: list[dict] = []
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

        encoded_headers = []
        provided = {key.lower() for key in (headers or {})}
        if "host" not in provided:
            encoded_headers.append((b"host", b"testserver"))
        encoded_headers.extend(
            (key.lower().encode(), value.encode())
            for key, value in (headers or {}).items()
        )
        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "query_string": query.encode(),
            "root_path": "",
            "headers": encoded_headers,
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
        response_headers = {
            key.decode().lower(): value.decode()
            for key, value in start.get("headers", [])
        }
        return start["status"], response_headers, response_body

    def test_cards_endpoint_exposes_signal_clock_and_position_contract(
        self,
    ) -> None:
        status, _, raw_body = asyncio.run(
            self._request(
                self.app,
                "GET",
                "/api/copy/signal-cards",
                headers=self.read_headers,
                query="limit=37",
            )
        )

        self.assertEqual(status, 200, raw_body.decode())
        payload = json.loads(raw_body)
        self.assertEqual(self.terminal.calls, [("cards", 37)])
        self.assertEqual(len(payload["items"]), 2)
        card = payload["items"][0]
        self.assertEqual(card["source_id"], SIGNAL_ID)
        self.assertEqual(card["expires_at"], "2026-07-25T16:00:00+00:00")
        self.assertEqual(
            {
                "pair": card["pair"],
                "side": card["side"],
                "entry": card["entry"],
                "tp": card["tp"],
                "sl": card["sl"],
            },
            {
                "pair": "BTCUSDT",
                "side": "long",
                "entry": "100",
                "tp": "110",
                "sl": "90",
            },
        )
        self.assertEqual(card["position"]["id"], "paper-position-1")
        self.assertEqual(card["position"]["status"], "open")
        self.assertIsNone(card["closure_reason"])
        self.assertTrue(card["can_force_close"])
        unlinked = payload["items"][1]
        self.assertEqual(unlinked["status"], "submitted")
        self.assertIsNone(unlinked["position"])
        self.assertIsNone(unlinked["execution"]["client_order_id"])
        self.assertFalse(unlinked["can_force_close"])

    def test_force_close_uses_json_source_id_and_forwards_confirmation(
        self,
    ) -> None:
        status, _, raw_body = asyncio.run(
            self._request(
                self.app,
                "POST",
                "/api/copy/signals/force-close",
                headers=self.mutation_headers,
                body=json.dumps(
                    {"source_id": SIGNAL_ID, "confirmation": "LIVE"}
                ).encode(),
            )
        )

        self.assertEqual(status, 200, raw_body.decode())
        self.assertEqual(
            self.terminal.calls,
            [("force-close", SIGNAL_ID, "LIVE")],
        )
        action = json.loads(raw_body).get("action") or json.loads(raw_body)
        self.assertEqual(action["source_id"], SIGNAL_ID)
        self.assertEqual(action["closure_reason"], "operator")

    def test_force_close_requires_session_and_mutation_header(self) -> None:
        request_body = json.dumps({"source_id": SIGNAL_ID}).encode()
        no_session, _, _ = asyncio.run(
            self._request(
                self.app,
                "POST",
                "/api/copy/signals/force-close",
                headers={
                    "X-Terminal-Request": "1",
                    "Content-Type": "application/json",
                },
                body=request_body,
            )
        )
        no_mutation_header, _, _ = asyncio.run(
            self._request(
                self.app,
                "POST",
                "/api/copy/signals/force-close",
                headers={
                    "X-Terminal-Session": self.token,
                    "Content-Type": "application/json",
                },
                body=request_body,
            )
        )

        self.assertEqual((no_session, no_mutation_header), (403, 403))
        self.assertEqual(self.terminal.calls, [])

    def test_force_close_rejects_missing_or_extra_contract_fields(self) -> None:
        statuses = []
        for body in (
            {},
            {"source_id": SIGNAL_ID, "unexpected": "unsafe"},
        ):
            status, _, _ = asyncio.run(
                self._request(
                    self.app,
                    "POST",
                    "/api/copy/signals/force-close",
                    headers=self.mutation_headers,
                    body=json.dumps(body).encode(),
                )
            )
            statuses.append(status)

        self.assertEqual(statuses, [422, 422])
        self.assertEqual(self.terminal.calls, [])


if __name__ == "__main__":
    unittest.main()
