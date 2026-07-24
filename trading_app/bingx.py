"""Small, dependency-free BingX OpenAPI client.

The client covers the operations needed by the terminal: manual Spot orders and
USDT-M perpetual futures.  It intentionally contains no logging so API keys,
signatures, and order parameters cannot accidentally be written to a log.

Official sources checked on 2026-07-16:

* https://bingx-api.github.io/docs/
* https://github.com/BingX-API/api-ai-skills/blob/main/skills/references/authentication.md
* https://github.com/BingX-API/api-ai-skills/blob/main/skills/references/base-urls.md
* https://github.com/BingX-API/api-ai-skills/blob/main/skills/swap-trade/api-reference.md
* https://github.com/BingX-API/api-ai-skills/blob/main/skills/swap-account/api-reference.md
* https://github.com/BingX-API/api-ai-skills/blob/main/skills/swap-market/api-reference.md
* https://github.com/BingX-API/api-ai-skills/blob/main/skills/spot-trade/api-reference.md
* https://github.com/BingX-API/api-ai-skills/blob/main/skills/spot-market/api-reference.md
* https://github.com/BingX-API/api-ai-skills/blob/main/skills/sub-account/api-reference.md

``testnet=True`` selects BingX's VST simulated environment (``prod-vst`` in
the official docs).  It is a paper-trading service, not a locally emulated
exchange.  It still needs a valid BingX API key created for that environment.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import socket
import ssl
import time
from decimal import Decimal, InvalidOperation, ROUND_DOWN
from typing import Any, Callable, Mapping
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import (
    HTTPRedirectHandler,
    HTTPSHandler,
    Request,
    build_opener,
)


LIVE_BASE_URL = "https://open-api.bingx.com"
LIVE_FALLBACK_BASE_URL = "https://open-api.bingx.pro"
TESTNET_BASE_URL = "https://open-api-vst.bingx.com"
TESTNET_FALLBACK_BASE_URL = "https://open-api-vst.bingx.pro"

# Names used in BingX's current environment documentation.
PROD_LIVE_BASE_URLS = (LIVE_BASE_URL, LIVE_FALLBACK_BASE_URL)
PROD_VST_BASE_URLS = (TESTNET_BASE_URL, TESTNET_FALLBACK_BASE_URL)

SOURCE_HEADER_VALUE = "BX-AI-SKILL"
DEFAULT_RECV_WINDOW = 5_000
DEFAULT_TIMEOUT = 10.0
MAX_RESPONSE_BYTES = 4 * 1024 * 1024

_FORBIDDEN_PARAMETER_CHARS = re.compile(r"[&=?#\r\n]")
_SIGNATURE_IN_TEXT = re.compile(r"(?i)(signature=)[0-9a-f]{64}")
_SPOT_CLIENT_ID = re.compile(r"[A-Za-z0-9_]{1,40}\Z")
_SYMBOL = re.compile(r"[A-Z0-9]{1,20}-[A-Z0-9]{2,12}\Z")

OpenFunction = Callable[..., Any]


class BingXError(Exception):
    """Base class for errors raised by this module."""


class BingXNetworkError(BingXError):
    """DNS, connection, TLS, or timeout failure on all usable domains."""


class BingXHTTPError(BingXError):
    """An HTTP response that could not be interpreted as a business error."""

    def __init__(self, status: int, message: str) -> None:
        self.status = int(status)
        self.message = message
        super().__init__(f"BingX HTTP {self.status}: {message}")


class BingXAPIError(BingXError):
    """A valid BingX response whose business ``code`` is non-zero."""

    def __init__(
        self, code: int | str, message: str, *, http_status: int | None = None
    ) -> None:
        self.code = code
        self.message = message
        self.http_status = http_status
        super().__init__(f"BingX API error {code}: {message}")


class BingXResponseError(BingXError):
    """Malformed, unexpectedly large, or otherwise unusable response."""


class _NoRedirectHandler(HTTPRedirectHandler):
    """Do not forward authenticated headers to a redirect target."""

    def redirect_request(  # type: ignore[override]
        self,
        req: Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> None:
        return None


def hmac_sha256(secret_key: str, canonical_parameters: str) -> str:
    """Return BingX's lowercase hexadecimal HMAC-SHA256 signature."""

    if not isinstance(secret_key, str) or not secret_key:
        raise ValueError("secret_key must not be empty")
    if not isinstance(canonical_parameters, str):
        raise TypeError("canonical_parameters must be a string")
    return hmac.new(
        secret_key.encode("utf-8"),
        canonical_parameters.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def _stringify_parameter(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError("numeric parameters must be finite")
        return format(value, "f")
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return str(value)


def build_canonical_parameters(params: Mapping[str, Any]) -> str:
    """Build the ASCII-key-sorted, unencoded BingX signing string.

    Parameter values containing query metacharacters are rejected before
    signing.  This follows BingX's current reference implementation and avoids
    signed-parameter pollution (for example, a symbol containing ``&side=``).
    ``None`` values are omitted.
    """

    normalized: dict[str, str] = {}
    for raw_key, raw_value in params.items():
        if raw_value is None:
            continue
        key = str(raw_key)
        value = _stringify_parameter(raw_value)
        if not key or _FORBIDDEN_PARAMETER_CHARS.search(key):
            raise ValueError("parameter name contains a forbidden character")
        if _FORBIDDEN_PARAMETER_CHARS.search(value):
            raise ValueError(f"parameter {key!r} contains a forbidden character")
        normalized[key] = value
    return "&".join(f"{key}={normalized[key]}" for key in sorted(normalized))


def sign_parameters(secret_key: str, params: Mapping[str, Any]) -> str:
    """Convenience wrapper for canonicalization plus HMAC signing."""

    return hmac_sha256(secret_key, build_canonical_parameters(params))


def _response_order_id(result: Mapping[str, Any]) -> str | None:
    value = result.get("orderID") or result.get("orderId") or result.get("id")
    return None if value in (None, "") else str(value)


def _response_client_order_id(result: Mapping[str, Any]) -> str | None:
    value = (
        result.get("clientOrderId")
        or result.get("clientOrderID")
        or result.get("newClientOrderId")
    )
    return None if value in (None, "") else str(value)


def _validate_order_response(
    result: dict[str, Any],
    *,
    operation: str,
    symbol: str,
    expected_client_order_id: str | None = None,
    expected_order_id: str | None = None,
    require_cancelled: bool = False,
    require_client_identity: bool = False,
    require_known_status: bool = False,
    reject_terminal_failure: bool = True,
) -> dict[str, Any]:
    response_order_id = _response_order_id(result)
    response_client_id = _response_client_order_id(result)
    if response_order_id is None and response_client_id is None:
        raise BingXResponseError(
            f"{operation} response has no verifiable order identity"
        )
    returned_symbol = result.get("symbol")
    if returned_symbol not in (None, ""):
        try:
            normalized_returned = _normalize_symbol(str(returned_symbol))
        except ValueError as exc:
            raise BingXResponseError(
                f"{operation} response has an invalid symbol"
            ) from exc
        if normalized_returned != symbol:
            raise BingXResponseError(
                f"{operation} response identifies a different symbol"
            )
    if expected_order_id is not None and response_order_id != str(
        expected_order_id
    ):
        raise BingXResponseError(
            f"{operation} response identifies a different order"
        )
    if expected_client_order_id is not None:
        if response_client_id is not None and response_client_id != str(
            expected_client_order_id
        ):
            raise BingXResponseError(
                f"{operation} response identifies a different client order"
            )
        if require_client_identity and response_client_id is None:
            raise BingXResponseError(
                f"{operation} response does not confirm the client order id"
            )
    status = re.sub(r"[^A-Z]", "", str(result.get("status") or "").upper())
    known_statuses = {
        "PENDING",
        "NEW",
        "PARTIALLYFILLED",
        "FILLED",
        "CANCELED",
        "CANCELLED",
        "FAILED",
        "REJECTED",
        "EXPIRED",
    }
    if require_known_status and status not in known_statuses:
        raise BingXResponseError(
            f"{operation} response has no recognized lifecycle status"
        )
    if require_cancelled and status not in {"CANCELED", "CANCELLED"}:
        raise BingXResponseError(
            f"{operation} response does not confirm cancellation"
        )
    if reject_terminal_failure and status in {"FAILED", "REJECTED", "EXPIRED"}:
        raise BingXResponseError(
            f"{operation} response reports a non-success order status"
        )
    return result


def _validate_position_close_response(
    result: dict[str, Any], expected_position_id: str
) -> dict[str, Any]:
    value = (
        result.get("positionID")
        or result.get("positionId")
        or result.get("position_id")
    )
    if value in (None, "") or str(value) != str(expected_position_id):
        raise BingXResponseError(
            "close position response does not confirm the requested position"
        )
    if _response_order_id(result) is None:
        raise BingXResponseError(
            "close position response has no closing order identity"
        )
    return result


def _validate_protection_order_response(
    result: dict[str, Any],
    *,
    symbol: str,
    position_id: str,
    order_type: str,
) -> dict[str, Any]:
    """Require a verifiable order and reject a mismatched position if echoed."""

    validated = _validate_order_response(
        result,
        operation="futures protection order",
        symbol=symbol,
    )
    returned_position_id = (
        validated.get("positionID")
        or validated.get("positionId")
        or validated.get("position_id")
    )
    if (
        returned_position_id not in (None, "")
        and str(returned_position_id) != str(position_id)
    ):
        raise BingXResponseError(
            "protection order response identifies a different position"
        )
    returned_type = str(validated.get("type") or "").strip().upper()
    if returned_type and returned_type != order_type:
        raise BingXResponseError(
            "protection order response identifies a different order type"
        )
    return validated


def _validate_protection_replace_response(
    result: dict[str, Any],
    *,
    expected_cancel_order_id: str,
) -> dict[str, Any]:
    cancel_result = re.sub(
        r"[^A-Z]", "", str(result.get("cancelResult") or "").upper()
    )
    new_order_result = re.sub(
        r"[^A-Z]", "", str(result.get("newOrderResult") or "").upper()
    )
    if cancel_result != "SUCCESS" or new_order_result != "SUCCESS":
        raise BingXResponseError(
            "BingX did not confirm atomic protection replacement"
        )
    returned_cancel_id = result.get("cancelOrderId")
    if (
        returned_cancel_id in (None, "")
        or str(returned_cancel_id) != str(expected_cancel_order_id)
    ):
        raise BingXResponseError(
            "protection replacement response identifies a different old order"
        )
    if result.get("newOrderId") in (None, ""):
        raise BingXResponseError(
            "protection replacement response has no new order identity"
        )
    return result


def _encode_query_values(params: Mapping[str, Any], signature: str | None = None) -> str:
    """Encode structured values exactly as required by BingX query endpoints."""

    pairs: list[str] = []
    for key in sorted(params):
        if params[key] is None:
            continue
        value = _stringify_parameter(params[key])
        # BingX explicitly requires value-only encoding for JSON array/object
        # parameters.  Other validated scalar values are sent unchanged.
        encoded = quote(value, safe="") if "[" in value or "{" in value else value
        pairs.append(f"{key}={encoded}")
    if signature is not None:
        pairs.append(f"signature={signature}")
    return "&".join(pairs)


def _positive_decimal_string(value: Any, name: str) -> str:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a positive number")
    try:
        number = Decimal(str(value).strip())
    except (InvalidOperation, ValueError, AttributeError) as exc:
        raise ValueError(f"{name} must be a positive number") from exc
    if not number.is_finite() or number <= 0:
        raise ValueError(f"{name} must be a positive finite number")
    return format(number, "f")


def _positive_int(value: Any, name: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a positive integer")
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a positive integer") from exc
    if number <= 0 or str(value).strip() not in {str(number), f"{number}.0"}:
        raise ValueError(f"{name} must be a positive integer")
    return number


def _enum(value: Any, name: str, allowed: set[str]) -> str:
    normalized = str(value).strip().upper()
    if normalized not in allowed:
        choices = ", ".join(sorted(allowed))
        raise ValueError(f"{name} must be one of: {choices}")
    return normalized


def _normalize_symbol(symbol: str, *, usdt_perpetual: bool = False) -> str:
    value = str(symbol).strip().upper().replace("/", "-").replace("_", "-")
    if "-" not in value and value.endswith("USDT") and len(value) > 4:
        value = f"{value[:-4]}-USDT"
    elif "-" not in value and value.endswith("USDC") and len(value) > 4:
        value = f"{value[:-4]}-USDC"
    if not _SYMBOL.fullmatch(value):
        raise ValueError("symbol must look like BTC-USDT")
    if usdt_perpetual and not value.endswith("-USDT"):
        raise ValueError("USDT-M perpetual symbol must end with -USDT")
    return value


def _commission_rate_string(value: Any, field: str) -> str:
    """Return one validated exchange commission rate without losing precision."""

    if isinstance(value, bool) or value is None:
        raise BingXResponseError(f"{field} is missing or invalid")
    try:
        rate = Decimal(str(value).strip())
    except (InvalidOperation, ValueError, AttributeError) as exc:
        raise BingXResponseError(f"{field} is missing or invalid") from exc
    if not rate.is_finite() or rate < 0:
        raise BingXResponseError(f"{field} must be a non-negative finite rate")
    # Strings are JSON-safe and preserve the account-specific rate exactly.
    # Decimal.normalize() also gives one stable representation when gateways
    # alternate between JSON numbers and numeric strings.
    return "0" if rate == 0 else str(rate.normalize())


def _new_client_order_id(prefix: str) -> str:
    return f"{prefix}_{int(time.time() * 1000):x}_{secrets.token_hex(5)}"[:40]


class BingXClient:
    """Synchronous BingX Spot and USDT-M perpetual REST client.

    The class is deliberately synchronous because callers already run exchange
    work outside the local HTTP server's event loop.  ``opener`` and ``clock_ms``
    are injectable so tests can exercise every request without network access.
    """

    def __init__(
        self,
        api_key: str,
        api_secret: str,
        *,
        testnet: bool = True,
        timeout: float = DEFAULT_TIMEOUT,
        recv_window: int = DEFAULT_RECV_WINDOW,
        opener: OpenFunction | None = None,
        clock_ms: Callable[[], int] | None = None,
    ) -> None:
        self._api_key = self._validate_credential(api_key, "api_key")
        self._api_secret = self._validate_credential(api_secret, "api_secret")
        self.testnet = bool(testnet)
        self.timeout = float(timeout)
        if not 0 < self.timeout <= 60:
            raise ValueError("timeout must be greater than 0 and at most 60 seconds")
        self.recv_window = int(recv_window)
        if not 1 <= self.recv_window <= 5_000:
            raise ValueError("recv_window must be between 1 and 5000 milliseconds")
        self._clock_ms = clock_ms or (lambda: int(time.time() * 1000))
        if opener is None:
            tls_context = ssl.create_default_context()
            safe_opener = build_opener(
                HTTPSHandler(context=tls_context), _NoRedirectHandler()
            )
            self._open = safe_opener.open
        else:
            self._open = opener

    @staticmethod
    def _validate_credential(value: str, name: str) -> str:
        if not isinstance(value, str):
            raise TypeError(f"{name} must be a string")
        clean = value.strip()
        if not clean or any(char in clean for char in "\r\n\x00"):
            raise ValueError(f"{name} is empty or contains an unsafe character")
        return clean

    @property
    def base_urls(self) -> tuple[str, str]:
        return PROD_VST_BASE_URLS if self.testnet else PROD_LIVE_BASE_URLS

    @property
    def environment(self) -> str:
        return "prod-vst" if self.testnet else "prod-live"

    def __repr__(self) -> str:
        # Credentials are intentionally absent from the representation.
        return f"BingXClient(environment={self.environment!r})"

    def _redact(self, text: Any) -> str:
        message = str(text)
        for secret in (self._api_secret, self._api_key):
            if secret:
                message = message.replace(secret, "[redacted]")
        message = _SIGNATURE_IN_TEXT.sub(r"\1[redacted]", message)
        return message[:500]

    def _decode_response(self, raw: bytes, status: int) -> Any:
        if len(raw) > MAX_RESPONSE_BYTES:
            raise BingXResponseError("BingX response exceeded the safe size limit")
        try:
            payload = json.loads(raw.decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise BingXResponseError("BingX returned malformed JSON") from exc
        if not isinstance(payload, dict):
            raise BingXResponseError("BingX response root must be a JSON object")

        code = payload.get("code")
        if code not in (None, 0, "0"):
            message = self._redact(
                payload.get("msg") or payload.get("debugMsg") or "request failed"
            )
            raise BingXAPIError(code, message, http_status=status)
        if "data" in payload:
            return payload["data"]
        # A few legacy account endpoints return the data object at the root.
        return payload

    def _read_limited(self, response: Any) -> bytes:
        raw = response.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise BingXResponseError("BingX response exceeded the safe size limit")
        return raw

    def _send(self, request: Request) -> Any:
        response: Any | None = None
        try:
            response = self._open(request, timeout=self.timeout)
            raw = self._read_limited(response)
            getcode = getattr(response, "getcode", None)
            status = int(getcode() if callable(getcode) else getattr(response, "status", 200))
            if not 200 <= status < 300:
                raise BingXHTTPError(status, "unexpected HTTP status")
            return self._decode_response(raw, status)
        except HTTPError as exc:
            try:
                raw = exc.read(MAX_RESPONSE_BYTES + 1)
                if len(raw) <= MAX_RESPONSE_BYTES:
                    try:
                        self._decode_response(raw, int(exc.code))
                    except BingXAPIError:
                        raise
                    except BingXResponseError:
                        pass
            finally:
                exc.close()
            raise BingXHTTPError(int(exc.code), self._redact(exc.reason)) from None
        except BingXError:
            raise
        except (URLError, socket.timeout, TimeoutError, ConnectionError, ssl.SSLError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise BingXNetworkError(
                f"BingX network request failed: {self._redact(reason)}"
            ) from None
        finally:
            if response is not None:
                close = getattr(response, "close", None)
                if callable(close):
                    close()

    def _request_with_failover(
        self,
        method: str,
        path: str,
        *,
        query: str = "",
        body: bytes | None = None,
        authenticated: bool,
        content_type: str | None = None,
        rebuild_query: Callable[[], str] | None = None,
    ) -> Any:
        # ``rebuild_query`` пересобирает строку запроса перед каждой попыткой.
        # Это нужно подписанным GET: подпись BingX включает ``timestamp``, а
        # сервер отвергает его, если он старше ``recvWindow`` (<= 5 c).  Таймаут
        # первого домена (до 60 c) заведомо больше этого окна, поэтому переносить
        # на резервный домен ту же готовую подпись бессмысленно — её отклонят.
        if not path.startswith("/openApi/") or "?" in path or "#" in path:
            raise ValueError("unsafe BingX API path")
        headers = {
            "Accept": "application/json",
            "User-Agent": "CryptET-Terminal/1.0",
            "X-SOURCE-KEY": SOURCE_HEADER_VALUE,
        }
        if authenticated:
            headers["X-BX-APIKEY"] = self._api_key
        if content_type:
            headers["Content-Type"] = content_type

        last_network_error: BingXNetworkError | None = None
        for base_url in self.base_urls:
            if rebuild_query is not None:
                # Свежие timestamp и подпись для каждой попытки.
                query = rebuild_query()
            url = f"{base_url}{path}"
            if query:
                url = f"{url}?{query}"
            request = Request(url, data=body, headers=headers, method=method)
            try:
                return self._send(request)
            except BingXNetworkError as exc:
                if method.upper() in {"POST", "DELETE"}:
                    # A write may already have reached BingX even when its
                    # response was lost.  Do not replay it on another domain;
                    # callers reconcile the stable client/resource ID instead.
                    raise
                last_network_error = exc
                continue
        assert last_network_error is not None
        raise last_network_error

    def _sign(
        self, params: Mapping[str, Any]
    ) -> tuple[dict[str, Any], str, str]:
        """Добавить recvWindow/timestamp и подписать набор параметров.

        Возвращает (параметры, каноническая строка, подпись).  Вызывается
        отдельно на каждую сетевую попытку, потому что ``timestamp`` живёт
        не дольше ``recvWindow``.
        """

        all_params = dict(params)
        all_params["recvWindow"] = self.recv_window
        all_params["timestamp"] = int(self._clock_ms())
        canonical = build_canonical_parameters(all_params)
        return all_params, canonical, hmac_sha256(self._api_secret, canonical)

    def _signed_request(
        self, method: str, path: str, params: Mapping[str, Any] | None = None
    ) -> Any:
        base_params = dict(params or {})
        upper_method = method.upper()
        if upper_method == "POST":
            # POST не переотправляется на резервный домен (запись могла уже
            # дойти до биржи), поэтому подпись считается ровно один раз.
            _, canonical, signature = self._sign(base_params)
            body = f"{canonical}&signature={signature}".encode("utf-8")
            return self._request_with_failover(
                upper_method,
                path,
                body=body,
                authenticated=True,
                content_type="application/x-www-form-urlencoded",
            )
        if upper_method not in {"GET", "DELETE"}:
            raise ValueError("signed BingX method must be GET, POST, or DELETE")

        def build_query() -> str:
            all_params, _, signature = self._sign(base_params)
            return _encode_query_values(all_params, signature)

        return self._request_with_failover(
            upper_method,
            path,
            authenticated=True,
            rebuild_query=build_query,
        )

    def _public_get(
        self, path: str, params: Mapping[str, Any] | None = None
    ) -> Any:
        safe_params = dict(params or {})
        # Reuse canonical validation even though public parameters are unsigned.
        build_canonical_parameters(safe_params)
        return self._request_with_failover(
            "GET",
            path,
            query=_encode_query_values(safe_params),
            authenticated=False,
        )

    @staticmethod
    def _dict_result(data: Any, operation: str) -> dict[str, Any]:
        if isinstance(data, dict):
            nested = data.get("order")
            if isinstance(nested, dict) and operation.endswith("order"):
                return nested
            return data
        raise BingXResponseError(f"unexpected {operation} response shape")

    @staticmethod
    def _list_result(data: Any, *container_keys: str) -> list[dict[str, Any]]:
        if isinstance(data, list):
            items = data
        elif isinstance(data, dict):
            items = None
            for key in container_keys:
                candidate = data.get(key)
                if isinstance(candidate, list):
                    items = candidate
                    break
            if items is None:
                raise BingXResponseError("expected a list in BingX response")
        else:
            raise BingXResponseError("expected a list in BingX response")
        if not all(isinstance(item, dict) for item in items):
            raise BingXResponseError("BingX list contains an invalid item")
        return items

    def validate_credentials(self) -> dict[str, Any]:
        """Validate the key and return its read/Spot/Futures permission flags.

        This is a read-only request; it never places a test order.  A successful
        response proves the key/secret signature pair is valid for the selected
        live or VST environment.
        """

        data = self._signed_request("GET", "/openApi/v1/account/apiPermissions")
        return self._dict_result(data, "credential validation")

    get_permissions = validate_credentials

    def get_ticker(self, symbol: str, *, market: str = "futures") -> dict[str, Any]:
        """Return the current 24-hour ticker for Spot or USDT-M futures."""

        market_name = str(market).strip().lower()
        if market_name in {"futures", "future", "swap", "linear", "perpetual"}:
            normalized = _normalize_symbol(symbol, usdt_perpetual=True)
            data = self._public_get(
                "/openApi/swap/v2/quote/ticker", {"symbol": normalized}
            )
        elif market_name == "spot":
            normalized = _normalize_symbol(symbol)
            data = self._public_get(
                "/openApi/spot/v1/ticker/24hr", {"symbol": normalized}
            )
        else:
            raise ValueError("market must be futures or spot")
        if isinstance(data, dict):
            return data
        for item in self._list_result(data):
            if item.get("symbol") == normalized:
                return item
        raise BingXResponseError(f"ticker for {normalized} was not returned")

    def get_contract_info(self, symbol: str) -> dict[str, Any]:
        """Return official quantity/price precision and limits for a contract."""

        normalized = _normalize_symbol(symbol, usdt_perpetual=True)
        data = self._public_get(
            "/openApi/swap/v2/quote/contracts", {"symbol": normalized}
        )
        if isinstance(data, dict) and data.get("symbol") == normalized:
            return data
        for item in self._list_result(data, "contracts"):
            if item.get("symbol") == normalized:
                return item
        raise BingXResponseError(f"contract info for {normalized} was not returned")

    @staticmethod
    def round_quantity(quantity: Any, quantity_precision: int) -> str:
        """Round a base-asset quantity down without ever increasing exposure."""

        precision = int(quantity_precision)
        if not 0 <= precision <= 18:
            raise ValueError("quantity_precision must be between 0 and 18")
        value = Decimal(_positive_decimal_string(quantity, "quantity"))
        quantum = Decimal(1).scaleb(-precision)
        rounded = value.quantize(quantum, rounding=ROUND_DOWN)
        if rounded <= 0:
            raise ValueError("quantity becomes zero at the contract precision")
        return format(rounded, "f")

    def prepare_quantity(self, symbol: str, quantity: Any) -> str:
        """Fetch contract rules, round down, and enforce ``tradeMinQuantity``."""

        contract = self.get_contract_info(symbol)
        rounded = self.round_quantity(quantity, int(contract["quantityPrecision"]))
        minimum = contract.get("tradeMinQuantity")
        if minimum is not None and Decimal(rounded) < Decimal(str(minimum)):
            raise ValueError(
                f"quantity is below BingX minimum tradeMinQuantity={minimum}"
            )
        return rounded

    def set_leverage(
        self, symbol: str, leverage: Any, *, side: str = "BOTH"
    ) -> dict[str, Any]:
        """Set leverage for one-way ``BOTH`` or hedge ``LONG``/``SHORT`` side."""

        params = {
            "symbol": _normalize_symbol(symbol, usdt_perpetual=True),
            "side": _enum(side, "side", {"BOTH", "LONG", "SHORT"}),
            "leverage": _positive_int(leverage, "leverage"),
        }
        data = self._signed_request(
            "POST", "/openApi/swap/v2/trade/leverage", params
        )
        return self._dict_result(data, "set leverage")

    def set_margin_type(self, symbol: str, margin_type: str) -> dict[str, Any]:
        """Switch the margin mode for one USDT-M contract.

        BingX's business value is ``CROSSED`` (not the UI label ``Cross``).
        ``SEPARATE_ISOLATED`` creates independently addressable positions; all
        subsequent closes and protection changes must use the exact
        ``positionId``.
        """

        params = {
            "symbol": _normalize_symbol(symbol, usdt_perpetual=True),
            "marginType": _enum(
                margin_type,
                "margin_type",
                {"ISOLATED", "CROSSED", "SEPARATE_ISOLATED"},
            ),
        }
        data = self._signed_request(
            "POST", "/openApi/swap/v2/trade/marginType", params
        )
        return self._dict_result(data, "set margin type")

    def query_margin_type(self, symbol: str) -> str:
        """Return the exchange margin-mode business value for one contract."""

        data = self._signed_request(
            "GET",
            "/openApi/swap/v2/trade/marginType",
            {"symbol": _normalize_symbol(symbol, usdt_perpetual=True)},
        )
        result = self._dict_result(data, "query margin type")
        value = str(result.get("marginType") or "").strip().upper()
        if value not in {"ISOLATED", "CROSSED", "SEPARATE_ISOLATED"}:
            raise BingXResponseError(
                "margin type response has no recognized marginType"
            )
        return value

    def query_position_mode(self) -> bool:
        """Return ``True`` for hedge mode and ``False`` for one-way mode."""

        data = self._signed_request(
            "GET", "/openApi/swap/v1/positionSide/dual"
        )
        result = self._dict_result(data, "query position mode")
        value = result.get("dualSidePosition")
        if isinstance(value, bool):
            return value
        if value in ("true", "True", 1, "1"):
            return True
        if value in ("false", "False", 0, "0"):
            return False
        raise BingXResponseError("position mode response has no boolean flag")

    def query_asset_mode(self) -> str:
        """Return ``singleAssetMode`` or ``multiAssetsMode``."""

        data = self._signed_request(
            "GET", "/openApi/swap/v1/trade/assetMode"
        )
        result = self._dict_result(data, "query asset mode")
        value = str(result.get("assetMode") or "").strip()
        if value not in {"singleAssetMode", "multiAssetsMode"}:
            raise BingXResponseError(
                "asset mode response has no recognized assetMode"
            )
        return value

    def create_futures_order(
        self,
        symbol: str,
        side: str,
        qty: Any | None = None,
        order_type: str = "MARKET",
        price: Any | None = None,
        reduce_only: bool = False,
        client_order_id: str | None = None,
        *,
        quote_order_qty: Any | None = None,
        notional_usdt: Any | None = None,
        position_side: str = "BOTH",
        take_profit: Any | None = None,
        stop_loss: Any | None = None,
        working_type: str = "MARK_PRICE",
        time_in_force: str = "GTC",
        quantity_precision: int | None = None,
    ) -> dict[str, Any]:
        """Place a USDT-M perpetual MARKET or LIMIT order.

        Pass exactly one of ``qty`` (base asset) or ``quote_order_qty`` /
        ``notional_usdt`` (USDT notional).  Supplying a stable,
        signal-derived ``client_order_id`` is strongly recommended for
        idempotency.  BingX accepts ``reduceOnly`` only in one-way (``BOTH``)
        mode; hedge-mode closing is expressed by side + positionSide instead.
        """

        normalized_type = _enum(order_type, "order_type", {"MARKET", "LIMIT"})
        normalized_side = _enum(side, "side", {"BUY", "SELL"})
        normalized_position_side = _enum(
            position_side, "position_side", {"BOTH", "LONG", "SHORT"}
        )
        if reduce_only and normalized_position_side != "BOTH":
            raise ValueError("BingX does not accept reduceOnly in hedge mode")
        if reduce_only and (take_profit is not None or stop_loss is not None):
            raise ValueError("take-profit/stop-loss cannot be attached to reduceOnly")

        if notional_usdt is not None:
            if quote_order_qty is not None:
                raise ValueError("use quote_order_qty or notional_usdt, not both")
            quote_order_qty = notional_usdt
        if (qty is None) == (quote_order_qty is None):
            raise ValueError("provide exactly one of qty or quote_order_qty")

        if normalized_type == "LIMIT" and price is None:
            raise ValueError("price is required for a LIMIT order")
        if normalized_type == "MARKET" and price is not None:
            raise ValueError("price must be omitted for a MARKET order")

        order_id = (
            str(client_order_id).strip()
            if client_order_id is not None
            else _new_client_order_id("fut")
        )
        if (
            not 1 <= len(order_id) <= 40
            or any(character.isspace() for character in order_id)
            or _FORBIDDEN_PARAMETER_CHARS.search(order_id)
        ):
            raise ValueError(
                "client_order_id must be 1-40 safe non-whitespace characters"
            )

        params: dict[str, Any] = {
            "symbol": _normalize_symbol(symbol, usdt_perpetual=True),
            "side": normalized_side,
            "positionSide": normalized_position_side,
            "type": normalized_type,
            "clientOrderId": order_id,
        }
        # BingX rejects the *presence* of reduceOnly in hedge mode, including a
        # false value.  Omit the optional field unless one-way reduction was
        # explicitly requested.
        if reduce_only:
            params["reduceOnly"] = True
        if qty is not None:
            if quantity_precision is None:
                params["quantity"] = _positive_decimal_string(qty, "qty")
            else:
                params["quantity"] = self.round_quantity(qty, quantity_precision)
        else:
            params["quoteOrderQty"] = _positive_decimal_string(
                quote_order_qty, "quote_order_qty"
            )
        if normalized_type == "LIMIT":
            params["price"] = _positive_decimal_string(price, "price")
            params["timeInForce"] = _enum(
                time_in_force, "time_in_force", {"GTC", "IOC", "FOK", "POSTONLY"}
            ).replace("POSTONLY", "PostOnly")

        trigger_source = _enum(
            working_type, "working_type", {"MARK_PRICE", "CONTRACT_PRICE"}
        )
        if take_profit is not None:
            trigger_price = _positive_decimal_string(take_profit, "take_profit")
            # This endpoint defines takeProfit/stopLoss as JSON *strings* whose
            # inner stopPrice field is float64.  Build the numeric literal from
            # a validated Decimal string so it is neither quoted nor rounded
            # through a binary float.
            params["takeProfit"] = (
                '{"type":"TAKE_PROFIT_MARKET","stopPrice":'
                f'{trigger_price},"workingType":"{trigger_source}"}}'
            )
        if stop_loss is not None:
            trigger_price = _positive_decimal_string(stop_loss, "stop_loss")
            params["stopLoss"] = (
                '{"type":"STOP_MARKET","stopPrice":'
                f'{trigger_price},"workingType":"{trigger_source}"}}'
            )

        data = self._signed_request(
            "POST", "/openApi/swap/v2/trade/order", params
        )
        result = self._dict_result(data, "futures order")
        return _validate_order_response(
            result,
            operation="futures order",
            symbol=str(params["symbol"]),
            expected_client_order_id=order_id,
        )

    place_futures_order = create_futures_order

    def close_position(
        self,
        position: Mapping[str, Any],
        *,
        qty: Any | None = None,
        client_order_id: str | None = None,
        hedge_mode: bool | None = None,
    ) -> dict[str, Any]:
        """Close a position object returned by :meth:`list_positions`.

        When ``hedge_mode`` is omitted the current account mode is queried
        first.  Hedge mode closes with the matching LONG/SHORT position side
        and no ``reduceOnly`` field; one-way mode uses ``BOTH`` plus
        ``reduceOnly=true``.  The helper never guesses a quantity larger than
        BingX's ``availableAmt``.
        """

        if not isinstance(position, Mapping):
            raise TypeError("position must be a mapping returned by BingX")
        symbol = _normalize_symbol(
            str(position.get("symbol", "")), usdt_perpetual=True
        )
        try:
            position_amount = Decimal(str(position.get("positionAmt", "0")))
        except InvalidOperation as exc:
            raise ValueError("positionAmt is not numeric") from exc
        if not position_amount.is_finite():
            raise ValueError("positionAmt must be finite")
        raw_position_side = _enum(
            position.get("positionSide", ""),
            "position.positionSide",
            {"BOTH", "LONG", "SHORT"},
        )
        if raw_position_side == "LONG":
            closing_side = "SELL"
        elif raw_position_side == "SHORT":
            closing_side = "BUY"
        elif position_amount > 0:
            closing_side = "SELL"
        elif position_amount < 0:
            closing_side = "BUY"
        else:
            raise ValueError("cannot infer side from an empty BOTH position")

        if qty is None:
            raw_quantity = position.get("availableAmt")
            if raw_quantity is None:
                raw_quantity = abs(position_amount)
        else:
            raw_quantity = qty
        close_qty = _positive_decimal_string(raw_quantity, "close quantity")

        is_hedge = self.query_position_mode() if hedge_mode is None else bool(hedge_mode)
        if is_hedge and raw_position_side == "BOTH":
            raise ValueError("hedge-mode position must identify LONG or SHORT side")
        return self.create_futures_order(
            symbol,
            closing_side,
            close_qty,
            "MARKET",
            reduce_only=not is_hedge,
            client_order_id=client_order_id or _new_client_order_id("close"),
            position_side=raw_position_side if is_hedge else "BOTH",
        )

    def close_position_by_id(self, position_id: Any) -> dict[str, Any]:
        """Close exactly one BingX futures position by its exchange identifier."""

        value = str(position_id).strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value):
            raise ValueError("position_id contains unsafe characters")
        data = self._signed_request(
            "POST", "/openApi/swap/v1/trade/closePosition", {"positionId": value}
        )
        result = self._dict_result(data, "close position")
        return _validate_position_close_response(result, value)

    @staticmethod
    def _futures_protection_parameters(
        position: Mapping[str, Any],
        *,
        protection_type: str,
        stop_price: Any,
        working_type: str,
    ) -> tuple[dict[str, Any], str]:
        """Build an exact full-position conditional close request."""

        if not isinstance(position, Mapping):
            raise TypeError("position must be a mapping returned by BingX")
        symbol = _normalize_symbol(
            str(position.get("symbol", "")), usdt_perpetual=True
        )
        raw_position_id = (
            position.get("positionID")
            or position.get("positionId")
            or position.get("id")
        )
        position_id = str(_positive_int(raw_position_id, "position_id"))
        position_side = _enum(
            position.get("positionSide", ""),
            "position.positionSide",
            {"BOTH", "LONG", "SHORT"},
        )
        raw_amount = position.get("positionAmt")
        if raw_amount in (None, ""):
            raw_amount = position.get("availableAmt")
        try:
            amount = Decimal(str(raw_amount))
        except (InvalidOperation, ValueError) as exc:
            raise ValueError("positionAmt is not numeric") from exc
        if not amount.is_finite() or amount == 0:
            raise ValueError("position is empty")
        if position_side == "LONG":
            closing_side = "SELL"
        elif position_side == "SHORT":
            closing_side = "BUY"
        else:
            closing_side = "SELL" if amount > 0 else "BUY"

        normalized_type = _enum(
            protection_type,
            "protection_type",
            {"STOP_MARKET", "TAKE_PROFIT_MARKET"},
        )
        params: dict[str, Any] = {
            "symbol": symbol,
            "side": closing_side,
            "positionSide": position_side,
            "type": normalized_type,
            "stopPrice": _positive_decimal_string(stop_price, "stop_price"),
            "workingType": _enum(
                working_type,
                "working_type",
                {"MARK_PRICE", "CONTRACT_PRICE"},
            ),
            # BingX documents closePosition for full-size STOP_MARKET /
            # TAKE_PROFIT_MARKET orders and positionId for exact separate
            # isolated addressing.  Sending both avoids deriving a mutable
            # quantity and prevents affecting another isolated position.
            "closePosition": True,
            "positionId": int(position_id),
        }
        return params, position_id

    def create_futures_protection_order(
        self,
        position: Mapping[str, Any],
        *,
        protection_type: str,
        stop_price: Any,
        working_type: str = "MARK_PRICE",
    ) -> dict[str, Any]:
        """Place one SL or TP conditional close for an exact open position."""

        params, position_id = self._futures_protection_parameters(
            position,
            protection_type=protection_type,
            stop_price=stop_price,
            working_type=working_type,
        )
        data = self._signed_request(
            "POST", "/openApi/swap/v2/trade/order", params
        )
        result = self._dict_result(data, "futures protection order")
        return _validate_protection_order_response(
            result,
            symbol=str(params["symbol"]),
            position_id=position_id,
            order_type=str(params["type"]),
        )

    def replace_futures_protection_order(
        self,
        position: Mapping[str, Any],
        *,
        cancel_order_id: Any,
        protection_type: str,
        stop_price: Any,
        working_type: str = "MARK_PRICE",
    ) -> dict[str, Any]:
        """Atomically replace one exact BingX SL/TP order."""

        params, _position_id = self._futures_protection_parameters(
            position,
            protection_type=protection_type,
            stop_price=stop_price,
            working_type=working_type,
        )
        safe_cancel_order_id = _positive_int(
            cancel_order_id, "cancel_order_id"
        )
        params.update(
            {
                "cancelOrderId": safe_cancel_order_id,
                "cancelReplaceMode": "STOP_ON_FAILURE",
            }
        )
        data = self._signed_request(
            "POST", "/openApi/swap/v1/trade/cancelReplace", params
        )
        result = self._dict_result(data, "replace futures protection")
        return _validate_protection_replace_response(
            result,
            expected_cancel_order_id=str(safe_cancel_order_id),
        )

    def create_spot_order(
        self,
        symbol: str,
        side: str,
        qty: Any | None = None,
        order_type: str = "MARKET",
        price: Any | None = None,
        client_order_id: str | None = None,
        *,
        quote_order_qty: Any | None = None,
        time_in_force: str = "GTC",
    ) -> dict[str, Any]:
        """Place a manual Spot MARKET or LIMIT order."""

        normalized_type = _enum(order_type, "order_type", {"MARKET", "LIMIT"})
        if (qty is None) == (quote_order_qty is None):
            raise ValueError("provide exactly one of qty or quote_order_qty")
        if normalized_type == "LIMIT" and price is None:
            raise ValueError("price is required for a LIMIT order")
        if normalized_type == "MARKET" and price is not None:
            raise ValueError("price must be omitted for a MARKET order")

        order_id = (
            str(client_order_id).strip()
            if client_order_id is not None
            else _new_client_order_id("spot")
        )
        if not _SPOT_CLIENT_ID.fullmatch(order_id):
            raise ValueError(
                "Spot client_order_id must be 1-40 letters, digits, or '_'"
            )
        params: dict[str, Any] = {
            "symbol": _normalize_symbol(symbol),
            "side": _enum(side, "side", {"BUY", "SELL"}),
            "type": normalized_type,
            "newClientOrderId": order_id,
        }
        if qty is not None:
            params["quantity"] = _positive_decimal_string(qty, "qty")
        else:
            params["quoteOrderQty"] = _positive_decimal_string(
                quote_order_qty, "quote_order_qty"
            )
        if normalized_type == "LIMIT":
            params["price"] = _positive_decimal_string(price, "price")
            params["timeInForce"] = _enum(
                time_in_force, "time_in_force", {"GTC", "IOC", "FOK", "POSTONLY"}
            ).replace("POSTONLY", "PostOnly")
        data = self._signed_request(
            "POST", "/openApi/spot/v1/trade/order", params
        )
        result = self._dict_result(data, "spot order")
        return _validate_order_response(
            result,
            operation="spot order",
            symbol=str(params["symbol"]),
            expected_client_order_id=order_id,
        )

    create_manual_spot_order = create_spot_order
    place_spot_order = create_spot_order

    def list_positions(self, symbol: str | None = None) -> list[dict[str, Any]]:
        params = (
            {"symbol": _normalize_symbol(symbol, usdt_perpetual=True)}
            if symbol is not None
            else {}
        )
        data = self._signed_request(
            "GET", "/openApi/swap/v2/user/positions", params
        )
        return self._list_result(data, "positions")

    def list_futures_balances(self) -> list[dict[str, Any]]:
        """Return current USDT-M wallet/equity/available-margin balances."""

        data = self._signed_request(
            "GET", "/openApi/swap/v3/user/balance"
        )
        if isinstance(data, dict) and isinstance(data.get("balance"), dict):
            # The current v3 response is ``data.balance`` (one object), while
            # some older gateways returned a list.  Keep this public method
            # list-shaped for backwards compatibility with the terminal.
            return [data["balance"]]
        return self._list_result(data, "balances", "balance")

    def list_spot_balances(self) -> list[dict[str, Any]]:
        """Return Spot assets with their free and locked quantities."""

        data = self._signed_request(
            "GET", "/openApi/spot/v1/account/balance"
        )
        return self._list_result(data, "balances")

    def list_account_asset_overview(self) -> list[dict[str, Any]]:
        """Return USDT-equivalent totals across BingX account families."""

        data = self._signed_request(
            "GET", "/openApi/account/v1/allAccountBalance"
        )
        return self._list_result(data, "balances", "accounts")

    def get_futures_commission_rate(self) -> dict[str, str]:
        """Return the authenticated account's USDT-M maker/taker fee rates.

        The official endpoint accepts no business parameters.  Only the common
        signed ``timestamp`` and ``recvWindow`` values are sent.
        """

        data = self._signed_request(
            "GET", "/openApi/swap/v2/user/commissionRate"
        )
        if not isinstance(data, dict) or not isinstance(
            data.get("commission"), dict
        ):
            raise BingXResponseError(
                "unexpected futures commission-rate response shape"
            )
        commission = data["commission"]
        return {
            "market": "futures",
            "maker_rate": _commission_rate_string(
                commission.get("makerCommissionRate"),
                "makerCommissionRate",
            ),
            "taker_rate": _commission_rate_string(
                commission.get("takerCommissionRate"),
                "takerCommissionRate",
            ),
            "source": "bingx-account",
        }

    def get_spot_commission_rate(self, symbol: str) -> dict[str, str]:
        """Return account-specific Spot maker/taker rates for one exact pair."""

        normalized = _normalize_symbol(symbol)
        data = self._signed_request(
            "GET",
            "/openApi/spot/v1/user/commissionRate",
            {"symbol": normalized},
        )
        if not isinstance(data, dict):
            raise BingXResponseError(
                "unexpected spot commission-rate response shape"
            )
        returned_symbol = data.get("symbol")
        if not isinstance(returned_symbol, str) or not returned_symbol.strip():
            raise BingXResponseError(
                "spot commission-rate response has no symbol identity"
            )
        try:
            response_symbol = _normalize_symbol(returned_symbol)
        except ValueError as exc:
            raise BingXResponseError(
                "spot commission-rate response has an invalid symbol"
            ) from exc
        if response_symbol != normalized:
            raise BingXResponseError(
                "spot commission-rate response identifies a different symbol"
            )
        return {
            "market": "spot",
            "symbol": normalized,
            "maker_rate": _commission_rate_string(
                data.get("makerCommissionRate"),
                "makerCommissionRate",
            ),
            "taker_rate": _commission_rate_string(
                data.get("takerCommissionRate"),
                "takerCommissionRate",
            ),
            "source": "bingx-account",
        }

    def list_income(
        self,
        *,
        symbol: str | None = None,
        income_type: str | None = None,
        start_time: int | None = None,
        end_time: int | None = None,
        limit: int = 1000,
    ) -> list[dict[str, Any]]:
        """Return futures fund-flow records used by the daily-loss guard."""

        safe_limit = _positive_int(limit, "limit")
        if safe_limit > 1000:
            raise ValueError("limit must be at most 1000")
        params: dict[str, Any] = {"limit": safe_limit}
        if symbol is not None:
            params["symbol"] = _normalize_symbol(symbol, usdt_perpetual=True)
        if income_type is not None:
            params["incomeType"] = _enum(
                income_type,
                "income_type",
                {
                    "TRANSFER",
                    "REALIZED_PNL",
                    "FUNDING_FEE",
                    "TRADING_FEE",
                    "INSURANCE_CLEAR",
                    "TRIAL_FUND",
                    "ADL",
                    "SYSTEM_DEDUCTION",
                    "GTD_PRICE",
                },
            )
        if start_time is not None:
            params["startTime"] = _positive_int(start_time, "start_time")
        if end_time is not None:
            params["endTime"] = _positive_int(end_time, "end_time")
        if (
            start_time is not None
            and end_time is not None
            and int(start_time) >= int(end_time)
        ):
            raise ValueError("start_time must be earlier than end_time")
        data = self._signed_request(
            "GET", "/openApi/swap/v2/user/income", params
        )
        return self._list_result(data, "income", "rows")

    def list_futures_fills(
        self,
        symbol: str,
        *,
        start_ts: int,
        end_ts: int,
        order_id: Any | None = None,
        page_index: int = 1,
        page_size: int = 500,
        currency: str = "USDT",
    ) -> list[dict[str, Any]]:
        """Return actual USDT-M executions, including exchange fee and PnL.

        The paginated ``fillHistory`` endpoint is used instead of inferring
        executions from submitted orders.  Its records are the authoritative
        source for chart B/S markers and execution-level commission display.
        """

        start = _positive_int(start_ts, "start_ts")
        end = _positive_int(end_ts, "end_ts")
        if start >= end:
            raise ValueError("start_ts must be earlier than end_ts")
        page = _positive_int(page_index, "page_index")
        size = _positive_int(page_size, "page_size")
        if size > 1000:
            raise ValueError("page_size must be at most 1000")
        params: dict[str, Any] = {
            "symbol": _normalize_symbol(symbol, usdt_perpetual=True),
            "currency": _enum(currency, "currency", {"USDT", "USDC"}),
            "startTs": start,
            "endTs": end,
            "pageIndex": page,
            "pageSize": size,
        }
        if order_id is not None:
            params["orderId"] = _positive_int(order_id, "order_id")
        data = self._signed_request(
            "GET", "/openApi/swap/v2/trade/fillHistory", params
        )
        return self._list_result(
            data,
            "fill_orders",
            "fillOrders",
            "fills",
            "orders",
            "list",
        )

    def list_open_orders(
        self,
        symbol: str | None = None,
        *,
        market: str = "futures",
        order_type: str | None = None,
    ) -> list[dict[str, Any]]:
        market_name = str(market).strip().lower()
        if market_name in {"futures", "future", "swap", "linear", "perpetual"}:
            params: dict[str, Any] = {}
            if symbol is not None:
                params["symbol"] = _normalize_symbol(symbol, usdt_perpetual=True)
            if order_type is not None:
                params["type"] = str(order_type).strip().upper()
            data = self._signed_request(
                "GET", "/openApi/swap/v2/trade/openOrders", params
            )
            return self._list_result(data, "orders")
        if market_name == "spot":
            if order_type is not None:
                raise ValueError("order_type filter is not supported for Spot open orders")
            params = (
                {"symbol": _normalize_symbol(symbol)} if symbol is not None else {}
            )
            data = self._signed_request(
                "GET", "/openApi/spot/v1/trade/openOrders", params
            )
            return self._list_result(data, "orders")
        raise ValueError("market must be futures or spot")

    def cancel_futures_order(
        self,
        symbol: str,
        *,
        order_id: Any | None = None,
        client_order_id: str | None = None,
    ) -> dict[str, Any]:
        """Cancel one futures order without touching unrelated account orders."""

        if (order_id is None) == (client_order_id is None):
            raise ValueError("provide exactly one of order_id or client_order_id")
        params: dict[str, Any] = {
            "symbol": _normalize_symbol(symbol, usdt_perpetual=True)
        }
        if order_id is not None:
            params["orderId"] = _positive_int(order_id, "order_id")
        else:
            value = str(client_order_id).strip()
            if (
                not 1 <= len(value) <= 40
                or any(character.isspace() for character in value)
                or _FORBIDDEN_PARAMETER_CHARS.search(value)
            ):
                raise ValueError("client_order_id contains unsafe characters")
            params["clientOrderId"] = value
        data = self._signed_request(
            "DELETE", "/openApi/swap/v2/trade/order", params
        )
        result = self._dict_result(data, "cancel order")
        return _validate_order_response(
            result,
            operation="cancel futures order",
            symbol=str(params["symbol"]),
            expected_order_id=(
                None if order_id is None else str(params["orderId"])
            ),
            expected_client_order_id=(
                None if client_order_id is None else str(client_order_id)
            ),
            require_cancelled=True,
            require_client_identity=client_order_id is not None,
        )

    def cancel_spot_order(
        self,
        symbol: str,
        *,
        order_id: Any | None = None,
        client_order_id: str | None = None,
    ) -> dict[str, Any]:
        """Cancel exactly one Spot order without touching unrelated orders."""

        if (order_id is None) == (client_order_id is None):
            raise ValueError("provide exactly one of order_id or client_order_id")
        params: dict[str, Any] = {"symbol": _normalize_symbol(symbol)}
        if order_id is not None:
            params["orderId"] = _positive_int(order_id, "order_id")
        else:
            value = str(client_order_id).strip()
            if not _SPOT_CLIENT_ID.fullmatch(value):
                raise ValueError(
                    "Spot client_order_id must be 1-40 letters, digits, or '_'"
                )
            params["clientOrderID"] = value
        data = self._signed_request(
            "POST", "/openApi/spot/v1/trade/cancel", params
        )
        result = self._dict_result(data, "cancel spot order")
        return _validate_order_response(
            result,
            operation="cancel spot order",
            symbol=str(params["symbol"]),
            expected_order_id=(
                None if order_id is None else str(params["orderId"])
            ),
            expected_client_order_id=(
                None if client_order_id is None else str(client_order_id)
            ),
            require_cancelled=True,
            require_client_identity=client_order_id is not None,
        )

    def query_spot_order(
        self,
        symbol: str,
        *,
        order_id: Any | None = None,
        client_order_id: str | None = None,
    ) -> dict[str, Any]:
        """Return one exact Spot order in any lifecycle state."""

        if (order_id is None) == (client_order_id is None):
            raise ValueError("provide exactly one of order_id or client_order_id")
        params: dict[str, Any] = {"symbol": _normalize_symbol(symbol)}
        if order_id is not None:
            params["orderId"] = _positive_int(order_id, "order_id")
        else:
            value = str(client_order_id).strip()
            if not _SPOT_CLIENT_ID.fullmatch(value):
                raise ValueError(
                    "Spot client_order_id must be 1-40 letters, digits, or '_'"
                )
            params["clientOrderID"] = value
        data = self._signed_request(
            "GET", "/openApi/spot/v1/trade/query", params
        )
        result = self._dict_result(data, "query spot order")
        return _validate_order_response(
            result,
            operation="query spot order",
            symbol=str(params["symbol"]),
            expected_order_id=(
                None if order_id is None else str(params["orderId"])
            ),
            expected_client_order_id=(
                None if client_order_id is None else str(client_order_id)
            ),
            require_client_identity=client_order_id is not None,
            require_known_status=True,
            reject_terminal_failure=False,
        )

    def query_futures_order(
        self,
        symbol: str,
        *,
        order_id: Any | None = None,
        client_order_id: str | None = None,
    ) -> dict[str, Any]:
        """Return one exact futures order in any lifecycle state."""

        if (order_id is None) == (client_order_id is None):
            raise ValueError("provide exactly one of order_id or client_order_id")
        params: dict[str, Any] = {
            "symbol": _normalize_symbol(symbol, usdt_perpetual=True)
        }
        if order_id is not None:
            params["orderId"] = _positive_int(order_id, "order_id")
        else:
            value = str(client_order_id).strip()
            if (
                not 1 <= len(value) <= 40
                or any(character.isspace() for character in value)
                or _FORBIDDEN_PARAMETER_CHARS.search(value)
            ):
                raise ValueError("client_order_id contains unsafe characters")
            params["clientOrderId"] = value
        data = self._signed_request(
            "GET", "/openApi/swap/v2/trade/order", params
        )
        result = self._dict_result(data, "query futures order")
        return _validate_order_response(
            result,
            operation="query futures order",
            symbol=str(params["symbol"]),
            expected_order_id=(
                None if order_id is None else str(params["orderId"])
            ),
            expected_client_order_id=(
                None if client_order_id is None else str(client_order_id)
            ),
            require_client_identity=client_order_id is not None,
            require_known_status=True,
            reject_terminal_failure=False,
        )

    def cancel_all_orders(
        self,
        symbol: str | None = None,
        *,
        market: str = "futures",
        order_type: str | None = None,
    ) -> dict[str, Any] | list[dict[str, Any]]:
        """Cancel all matching open orders; omit ``symbol`` for every pair."""

        market_name = str(market).strip().lower()
        if market_name in {"futures", "future", "swap", "linear", "perpetual"}:
            params: dict[str, Any] = {}
            if symbol is not None:
                params["symbol"] = _normalize_symbol(symbol, usdt_perpetual=True)
            if order_type is not None:
                params["type"] = str(order_type).strip().upper()
            data = self._signed_request(
                "DELETE", "/openApi/swap/v2/trade/allOpenOrders", params
            )
        elif market_name == "spot":
            if order_type is not None:
                raise ValueError("order_type filter is not supported for Spot cancel all")
            params = (
                {"symbol": _normalize_symbol(symbol)} if symbol is not None else {}
            )
            data = self._signed_request(
                "POST", "/openApi/spot/v1/trade/cancelOpenOrders", params
            )
        else:
            raise ValueError("market must be futures or spot")
        if isinstance(data, (dict, list)):
            return data
        raise BingXResponseError("unexpected cancel-all response shape")


# Compatibility aliases for callers that prefer the exchange name as the type.
BingX = BingXClient


__all__ = [
    "BingX",
    "BingXAPIError",
    "BingXClient",
    "BingXError",
    "BingXHTTPError",
    "BingXNetworkError",
    "BingXResponseError",
    "DEFAULT_RECV_WINDOW",
    "LIVE_BASE_URL",
    "LIVE_FALLBACK_BASE_URL",
    "PROD_LIVE_BASE_URLS",
    "PROD_VST_BASE_URLS",
    "TESTNET_BASE_URL",
    "TESTNET_FALLBACK_BASE_URL",
    "build_canonical_parameters",
    "hmac_sha256",
    "sign_parameters",
]
