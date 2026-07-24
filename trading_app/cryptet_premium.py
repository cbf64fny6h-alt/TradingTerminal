"""Authenticated CryptET session used to read the user's Premium pages.

Credentials are supplied by the backend credential store and are never written
to this module's logs or persisted as cookies. The implementation follows the
site's ordinary HTML login form and does not bypass subscription checks.
"""

from __future__ import annotations

import http.cookiejar
import threading
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

from .cryptet import CryptETRedirectHandler


BASE_URL = "https://cryptet.com"
LOGIN_PAGE = f"{BASE_URL}/ru/login/index"
LOGIN_ACTION = f"{BASE_URL}/ru/login/login"


class CryptETAuthError(RuntimeError):
    """Raised when CryptET rejects or cannot complete authentication."""


class CryptETRequestError(RuntimeError):
    """Raised for a network or HTTP failure without exposing credentials."""


@dataclass(frozen=True, slots=True)
class CryptETSessionStatus:
    authenticated: bool
    premium: bool | None
    message: str


class CryptETPremiumSession:
    """A short-lived, in-memory cookie session for a paid CryptET account."""

    def __init__(self, login: str, password: str, *, timeout: float = 12.0) -> None:
        self._login = login
        self._password = password
        self.timeout = timeout
        self._cookie_jar = http.cookiejar.CookieJar()
        # Тот же ограничитель редиректов, что и у публичного клиента: сессионная
        # cookie не должна уехать на посторонний хост по ответу 302.
        self._opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self._cookie_jar),
            CryptETRedirectHandler(),
        )
        self._lock = threading.RLock()
        self._authenticated = False

    @staticmethod
    def _headers(*, referer: str | None = None) -> dict[str, str]:
        headers = {
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.5",
            "Cache-Control": "no-cache",
            "User-Agent": "CryptET-Local-Terminal/0.1 (+local user client)",
        }
        if referer:
            headers["Referer"] = referer
        return headers

    def _request(self, request: urllib.request.Request) -> tuple[str, str]:
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                content_type = response.headers.get_content_charset() or "utf-8"
                body = response.read(2_000_000).decode(content_type, errors="replace")
                return body, response.geturl()
        except urllib.error.HTTPError as error:
            raise CryptETRequestError(f"CryptET вернул HTTP {error.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            reason = getattr(error, "reason", None)
            safe_reason = type(reason or error).__name__
            raise CryptETRequestError(
                f"Не удалось связаться с CryptET ({safe_reason})"
            ) from None

    def authenticate(self) -> CryptETSessionStatus:
        with self._lock:
            self._cookie_jar.clear()
            login_request = urllib.request.Request(
                LOGIN_PAGE, headers=self._headers(), method="GET"
            )
            self._request(login_request)

            payload = urllib.parse.urlencode(
                {
                    "user_name": self._login,
                    "user_password": self._password,
                    "set_remember_me_cookie": "1",
                    "continue": "",
                    "hash": "",
                }
            ).encode("utf-8")
            request = urllib.request.Request(
                LOGIN_ACTION,
                data=payload,
                headers={
                    **self._headers(referer=LOGIN_PAGE),
                    "Content-Type": "application/x-www-form-urlencoded",
                },
                method="POST",
            )
            html, final_url = self._request(request)
            failed = (
                "/login/" in final_url
                or "name=\"user_password\"" in html
                or "Пожалуйста, войдите" in html
                or "Invalid username" in html
            )
            if failed:
                self._authenticated = False
                raise CryptETAuthError("CryptET не принял логин или пароль")

            self._authenticated = True
            return CryptETSessionStatus(
                authenticated=True,
                premium=None,
                message="Вход выполнен; Premium проверяется при чтении нового сигнала",
            )

    def get_html(self, url: str) -> str:
        """Fetch a CryptET page through the authenticated in-memory session."""

        parsed = urllib.parse.urlparse(url)
        if parsed.scheme != "https" or parsed.hostname not in {
            "cryptet.com",
            "www.cryptet.com",
        }:
            raise ValueError("Разрешены только HTTPS-страницы cryptet.com")
        with self._lock:
            if not self._authenticated:
                self.authenticate()
            request = urllib.request.Request(
                url,
                headers=self._headers(referer=f"{BASE_URL}/ru/"),
                method="GET",
            )
            html, final_url = self._request(request)
            if "/login/" in final_url or "name=\"user_password\"" in html:
                self._authenticated = False
                raise CryptETAuthError("Сессия CryptET истекла")
            return html

    @staticmethod
    def is_delayed_page(html: str) -> bool:
        lowered = html.lower()
        return (
            "до открытия" in lowered
            or "wait" in lowered and "premium" in lowered
            or "/account/upgrade" in lowered and "stop loss" not in lowered
        )
