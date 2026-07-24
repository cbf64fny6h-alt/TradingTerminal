import unittest
import asyncio
import json

from trading_app.api import create_app


class _TerminalStub:
    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass

    def status(self) -> dict:
        return {
            "source": {"state": "idle"},
            "exchange": {"mode": "paper"},
            "automation": {"enabled": False, "kill_switch": False},
        }

    def stop_automation(self) -> None:
        pass


class _TerminalV05Stub(_TerminalStub):
    def __init__(self) -> None:
        self.calls = []

    def get_profile(self):
        return {
            "first_name": "Иван",
            "last_name": "Иванов",
            "avatar": {"configured": False, "url": None},
        }

    def update_profile(self, **kwargs):
        self.calls.append(("profile", kwargs))
        return self.get_profile()

    def account_summary(self):
        return {
            "mode": "paper",
            "currency": "USDT",
            "total_equity": "10000",
            "today_change_percent": "0",
        }

    def place_spot_order(self, **kwargs):
        self.calls.append(("spot", kwargs))
        return {"id": "paper-spot-1"}

    def cancel_order(self, order_id, **kwargs):
        self.calls.append(("cancel", order_id, kwargs))
        return {"id": order_id, "status": "canceled"}

    def close_position(self, position_id, **kwargs):
        self.calls.append(("close", position_id, kwargs))
        return {"id": position_id, "status": "closed"}


class LocalAPISecurityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.token = "a" * 64
        self.bootstrap_token = "b" * 64
        self.app = create_app(
            _TerminalStub(),
            session_token=self.token,
            bootstrap_token=self.bootstrap_token,
        )

    @staticmethod
    async def _request(
        app,
        method: str,
        path: str,
        headers=None,
        body: bytes = b"",
        query: str = "",
    ):
        messages = []
        request_sent = False

        async def receive():
            nonlocal request_sent
            if request_sent:
                return {"type": "http.disconnect"}
            request_sent = True
            return {"type": "http.request", "body": body, "more_body": False}

        async def send(message):
            messages.append(message)

        provided_headers = {
            key.lower(): value for key, value in (headers or {}).items()
        }
        encoded_headers = []
        if "host" not in provided_headers:
            encoded_headers.append((b"host", b"testserver"))
        for key, value in (headers or {}).items():
            encoded_headers.append((key.lower().encode(), value.encode()))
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
        start = next(message for message in messages if message["type"] == "http.response.start")
        body = b"".join(
            message.get("body", b"")
            for message in messages
            if message["type"] == "http.response.body"
        )
        response_headers = {
            key.decode().lower(): value.decode()
            for key, value in start.get("headers", [])
        }
        return start["status"], response_headers, body

    def test_packaged_app_requires_session_token(self) -> None:
        status, _, body = asyncio.run(
            self._request(self.app, "GET", "/api/status")
        )
        self.assertEqual(status, 403)
        self.assertNotIn(self.token.encode(), body)

    def test_bootstrap_nonce_is_exchanged_for_cookie_and_stripped(self) -> None:
        """Режим разработки: браузер не может поставить заголовок сам.

        Одноразовый nonce принимается из строки запроса, обменивается на
        httpOnly-cookie, после чего адрес очищается через redirect — чтобы
        секрет не оседал в истории браузера и в заголовке Referer.
        """

        status, headers, _ = asyncio.run(
            self._request(
                self.app,
                "GET",
                "/",
                query=f"bootstrap={self.bootstrap_token}",
            )
        )

        self.assertEqual(status, 303)
        # Redirect ведёт на тот же путь уже без токена.
        self.assertNotIn("bootstrap=", headers["location"])
        cookie = headers["set-cookie"]
        self.assertIn(f"cryptet_terminal_session={self.token}", cookie)
        self.assertNotIn(self.bootstrap_token, cookie)
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=strict", cookie)

    def test_bootstrap_nonce_is_single_use(self) -> None:
        first_status, _, _ = asyncio.run(
            self._request(
                self.app,
                "GET",
                "/",
                query=f"bootstrap={self.bootstrap_token}",
            )
        )
        replay_status, _, _ = asyncio.run(
            self._request(
                self.app,
                "GET",
                "/",
                query=f"bootstrap={self.bootstrap_token}",
            )
        )
        self.assertEqual(first_status, 303)
        self.assertEqual(replay_status, 403)

    def test_bootstrap_nonce_is_atomically_single_use(self) -> None:
        async def request_twice():
            return await asyncio.gather(
                self._request(
                    self.app,
                    "GET",
                    "/",
                    query=f"bootstrap={self.bootstrap_token}",
                ),
                self._request(
                    self.app,
                    "GET",
                    "/",
                    query=f"bootstrap={self.bootstrap_token}",
                ),
            )

        responses = asyncio.run(request_twice())
        self.assertEqual(
            sorted(response[0] for response in responses),
            [303, 403],
        )

    def test_bootstrap_nonce_is_never_accepted_on_the_api_surface(self) -> None:
        # На /api/* токен в URL не работает: там его негде безопасно спрятать.
        status, _, _ = asyncio.run(
            self._request(
                self.app,
                "GET",
                "/api/status",
                query=f"bootstrap={self.bootstrap_token}",
            )
        )
        self.assertEqual(status, 403)

    def test_session_bearer_is_never_accepted_in_query_string(self) -> None:
        status, _, _ = asyncio.run(
            self._request(
                self.app,
                "GET",
                "/",
                query=f"session={self.token}",
            )
        )
        self.assertEqual(status, 403)

    def test_wrong_bootstrap_nonce_is_rejected(self) -> None:
        status, _, _ = asyncio.run(
            self._request(
                self.app, "GET", "/", query=f"bootstrap={'c' * 64}"
            )
        )
        self.assertEqual(status, 403)

    def test_bootstrap_nonce_does_not_authorize_a_mutation(self) -> None:
        # Обмен разрешён только для GET: POST с токеном в URL был бы удобной
        # мишенью для чужой ссылки, открытой в браузере пользователя.
        status, _, _ = asyncio.run(
            self._request(
                self.app,
                "POST",
                "/api/poll",
                headers={"X-Terminal-Request": "1"},
                query=f"bootstrap={self.bootstrap_token}",
            )
        )
        self.assertEqual(status, 403)

    def test_bootstrap_header_sets_http_only_session_cookie(self) -> None:
        bootstrap_status, headers, _ = asyncio.run(
            self._request(
                self.app,
                "GET",
                "/",
                headers={"X-Terminal-Session": self.token},
            )
        )
        cookie = headers.get("set-cookie", "")
        status, _, _ = asyncio.run(
            self._request(
                self.app,
                "GET",
                "/api/status",
                headers={"Cookie": cookie.split(";", 1)[0]},
            )
        )
        self.assertEqual(bootstrap_status, 200)
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=strict", cookie)
        self.assertEqual(status, 200)

    def test_mutations_still_require_terminal_request_header(self) -> None:
        status, _, _ = asyncio.run(
            self._request(
                self.app,
                "POST",
                "/api/automation/stop",
                headers={"X-Terminal-Session": self.token},
            )
        )
        self.assertEqual(status, 403)

    def test_security_headers_cover_ui_api_and_rejections(self) -> None:
        requests = (
            ("GET", "/", {"X-Terminal-Session": self.token}, 200),
            ("GET", "/api/status", {"X-Terminal-Session": self.token}, 200),
            ("GET", "/api/status", None, 403),
        )
        for method, path, headers, expected_status in requests:
            with self.subTest(path=path, expected_status=expected_status):
                status, response_headers, _ = asyncio.run(
                    self._request(self.app, method, path, headers=headers)
                )
                self.assertEqual(status, expected_status)
                self.assertEqual(
                    response_headers.get("x-content-type-options"), "nosniff"
                )
                self.assertEqual(
                    response_headers.get("referrer-policy"), "no-referrer"
                )
                self.assertEqual(
                    response_headers.get("x-frame-options"), "DENY"
                )
                self.assertEqual(
                    response_headers.get("cross-origin-opener-policy"),
                    "same-origin",
                )
                self.assertEqual(
                    response_headers.get("cross-origin-resource-policy"),
                    "same-origin",
                )
                self.assertEqual(
                    response_headers.get(
                        "x-permitted-cross-domain-policies"
                    ),
                    "none",
                )
                self.assertEqual(
                    response_headers.get("permissions-policy"),
                    "camera=(), geolocation=(), microphone=(), payment=(), usb=()",
                )

    def test_csp_allows_terminal_assets_and_blocks_external_capabilities(
        self,
    ) -> None:
        status, headers, _ = asyncio.run(
            self._request(
                self.app,
                "GET",
                "/",
                headers={"X-Terminal-Session": self.token},
            )
        )
        self.assertEqual(status, 200)
        directives = {
            parts[0]: parts[1:]
            for directive in headers["content-security-policy"].split(";")
            if (parts := directive.strip().split())
        }
        self.assertEqual(directives["default-src"], ["'none'"])
        self.assertEqual(directives["script-src"], ["'self'"])
        self.assertEqual(directives["style-src"], ["'self'"])
        self.assertEqual(directives["font-src"], ["'self'"])
        self.assertEqual(directives["connect-src"], ["'self'"])
        self.assertEqual(directives["img-src"], ["'self'", "data:"])
        for name in (
            "frame-src",
            "child-src",
            "worker-src",
            "object-src",
            "base-uri",
            "form-action",
            "frame-ancestors",
        ):
            self.assertEqual(directives[name], ["'none'"])
        self.assertNotIn("http:", headers["content-security-policy"])
        self.assertNotIn("https:", headers["content-security-policy"])
        self.assertNotIn("*", headers["content-security-policy"])

    def test_external_host_is_rejected(self) -> None:
        status, headers, _ = asyncio.run(
            self._request(
                self.app,
                "GET",
                "/",
                headers={
                    "Host": "terminal.attacker.invalid",
                    "X-Terminal-Session": self.token,
                },
            )
        )
        self.assertEqual(status, 403)
        self.assertIn("content-security-policy", headers)

    def test_external_origin_is_rejected_for_mutation(self) -> None:
        status, _, _ = asyncio.run(
            self._request(
                self.app,
                "POST",
                "/api/automation/stop",
                headers={
                    "X-Terminal-Session": self.token,
                    "X-Terminal-Request": "1",
                    "Origin": "https://terminal.attacker.invalid",
                },
            )
        )
        self.assertEqual(status, 403)

    def test_v05_profile_summary_actions_and_spot_amount_contract(self) -> None:
        terminal = _TerminalV05Stub()
        app = create_app(terminal, session_token=self.token)
        read_headers = {"X-Terminal-Session": self.token}
        mutation_headers = {
            **read_headers,
            "X-Terminal-Request": "1",
            "Content-Type": "application/json",
        }

        profile_status, _, profile_body = asyncio.run(
            self._request(app, "GET", "/api/profile", headers=read_headers)
        )
        summary_status, _, summary_body = asyncio.run(
            self._request(
                app, "GET", "/api/account/summary", headers=read_headers
            )
        )
        update_status, _, _ = asyncio.run(
            self._request(
                app,
                "PUT",
                "/api/profile",
                headers=mutation_headers,
                body=json.dumps(
                    {"first_name": "Иван", "last_name": "Иванов"}
                ).encode(),
            )
        )
        spot_status, _, _ = asyncio.run(
            self._request(
                app,
                "POST",
                "/api/spot/order",
                headers=mutation_headers,
                body=json.dumps(
                    {
                        "symbol": "BTCUSDT",
                        "side": "Buy",
                        "order_type": "Market",
                        "quote_order_qty": 50,
                    }
                ).encode(),
            )
        )
        cancel_status, _, _ = asyncio.run(
            self._request(
                app,
                "POST",
                "/api/orders/123/cancel",
                headers=mutation_headers,
                body=json.dumps(
                    {"symbol": "BTCUSDT", "market": "spot"}
                ).encode(),
            )
        )
        close_status, _, _ = asyncio.run(
            self._request(
                app,
                "POST",
                "/api/positions/456/close",
                headers=mutation_headers,
                body=json.dumps({"symbol": "BTCUSDT"}).encode(),
            )
        )

        self.assertEqual(profile_status, 200)
        self.assertEqual(json.loads(profile_body)["first_name"], "Иван")
        self.assertEqual(summary_status, 200)
        self.assertEqual(json.loads(summary_body)["total_equity"], "10000")
        self.assertEqual(
            (update_status, spot_status, cancel_status, close_status),
            (200, 200, 200, 200),
        )
        spot_call = next(call for call in terminal.calls if call[0] == "spot")
        self.assertIsNone(spot_call[1]["qty"])
        self.assertEqual(spot_call[1]["quote_order_qty"], 50)

    def test_local_origin_and_mutation_header_are_accepted(self) -> None:
        status, _, _ = asyncio.run(
            self._request(
                self.app,
                "POST",
                "/api/automation/stop",
                headers={
                    "X-Terminal-Session": self.token,
                    "X-Terminal-Request": "1",
                    "Origin": "http://testserver",
                },
            )
        )
        self.assertEqual(status, 200)

    def test_short_session_token_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            create_app(_TerminalStub(), session_token="short")

    def test_short_bootstrap_token_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            create_app(
                _TerminalStub(),
                session_token=self.token,
                bootstrap_token="short",
            )

    def test_bootstrap_token_requires_distinct_session_token(self) -> None:
        with self.assertRaises(ValueError):
            create_app(
                _TerminalStub(),
                session_token=self.token,
                bootstrap_token=self.token,
            )

    def test_bootstrap_token_requires_a_session_token(self) -> None:
        with self.assertRaises(ValueError):
            create_app(
                _TerminalStub(),
                bootstrap_token=self.bootstrap_token,
            )


if __name__ == "__main__":
    unittest.main()
