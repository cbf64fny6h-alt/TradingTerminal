"""Application orchestration for signal polling, risk checks and execution."""

from __future__ import annotations

import hashlib
import re
import threading
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.parse import urlparse, urlunparse

from .bingx import (
    BingXAPIError,
    BingXClient,
    BingXError,
    BingXHTTPError,
    BingXNetworkError,
    BingXResponseError,
)
from .config import ConfigStore
from .credentials import (
    CredentialStore,
    CredentialStoreError,
    KeychainCredentialStore,
)
from .cryptet import (
    DEFAULT_BASE_URL,
    CryptETClient,
    CryptETError,
    CryptETParseError,
    SignalReference,
    parse_signal_html,
    parse_signal_lifecycle_html,
    parse_signal_references_html,
)
from .cryptet_premium import (
    CryptETAuthError,
    CryptETPremiumSession,
    CryptETRequestError,
)
from .market import BingXPublicMarket, PublicMarketError
from .models import AppConfig, PositionStatus, Side, Signal, TradingMode, utc_now
from .paper import PaperBroker, PaperBrokerError
from .paper_store import AtomicJSONPaperStore, PaperStoreError
from .profile import ProfileStore
from .storage import AuditStore, SIGNAL_LIFETIME, TERMINAL_SIGNAL_STATUSES
from .ui_preferences import (
    UIPreferences,
    UIPreferencesStore,
    UIPreferencesStoreError,
)

FINAL_COPY_SIGNAL_STATUSES = TERMINAL_SIGNAL_STATUSES | {
    "terminated",
    "rejected",
}
POSITION_VISIBILITY_GRACE = timedelta(minutes=2)


class TerminalServiceError(RuntimeError):
    """A sanitized operator-facing application error."""


def _decimal(value: Any, default: Decimal = Decimal("0")) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return default
    return result if result.is_finite() else default


def _optional_decimal(value: Any) -> Decimal | None:
    if value in (None, "") or isinstance(value, bool):
        return None
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return result if result.is_finite() else None


def _first_decimal(item: dict[str, Any], *fields: str) -> Decimal | None:
    for field in fields:
        value = _optional_decimal(item.get(field))
        if value is not None:
            return value
    return None


def _decimal_text(value: Decimal | None) -> str | None:
    return None if value is None else format(value, "f")


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _aware_datetime(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _exact_event_time_iso(value: Any) -> str | None:
    """Normalize an exchange timestamp without inventing a local fallback."""

    if value not in (None, "") and not isinstance(value, bool):
        try:
            numeric = Decimal(str(value))
        except (InvalidOperation, TypeError, ValueError):
            numeric = None
        if numeric is not None and numeric.is_finite() and numeric > 0:
            seconds = numeric / (Decimal("1000") if numeric > 10_000_000_000 else 1)
            try:
                return datetime.fromtimestamp(float(seconds), tz=UTC).isoformat()
            except (OverflowError, OSError, ValueError):
                pass
        parsed = _aware_datetime(value)
        if parsed is not None:
            return parsed.isoformat()
    return None


def _first_exact_event_time(
    item: Mapping[str, Any], *fields: str
) -> str | None:
    for field in fields:
        normalized = _exact_event_time_iso(item.get(field))
        if normalized is not None:
            return normalized
    return None


def _exact_fill_times(
    fills: list[dict[str, Any]] | tuple[dict[str, Any], ...],
) -> list[str]:
    return [
        timestamp
        for fill in fills
        for timestamp in [
            _first_exact_event_time(
                fill,
                "filledTime",
                "fillTime",
                "tradeTime",
                "executedTime",
                "execTime",
                "time",
            )
        ]
        if timestamp is not None
    ]


def _live_entry_execution_times(
    order: Mapping[str, Any] | None,
    fills: list[dict[str, Any]] | tuple[dict[str, Any], ...] = (),
) -> tuple[str | None, str | None]:
    """Return exact first-open and fully-filled timestamps for one entry.

    Every candidate must come from the exact raw order or its exactly matched
    fills.  Signal receipt and local reconciliation timestamps are
    intentionally absent from this helper.
    """

    status = _normalized_order_status((order or {}).get("status"))
    order_time = (
        _first_exact_event_time(
            order or {},
            "filledTime",
            "fillTime",
            "tradeTime",
            "executedTime",
        )
        if status in {"FILLED", "PARTIALLYFILLED"}
        else None
    )
    fill_times = _exact_fill_times(fills)
    opened_candidates = list(fill_times)
    if order_time is not None:
        opened_candidates.append(order_time)
    opened_at = min(opened_candidates) if opened_candidates else None
    entry_filled_at = None
    if status == "FILLED":
        entry_filled_at = (
            max(fill_times) if fill_times else order_time
        )
    return opened_at, entry_filled_at


def _futures_fills_window(
    client: BingXClient,
    symbol: str,
    *,
    start_ts: int,
    end_ts: int,
    order_id: str | None = None,
    max_pages: int = 20,
) -> tuple[list[dict[str, Any]], bool]:
    """Read a bounded fill window without treating a truncated page as absence."""

    fills: list[dict[str, Any]] = []
    for page_index in range(1, max_pages + 1):
        kwargs: dict[str, Any] = {
            "start_ts": start_ts,
            "end_ts": end_ts,
            "page_index": page_index,
            "page_size": 1000,
        }
        if order_id:
            kwargs["order_id"] = order_id
        page = client.list_futures_fills(symbol, **kwargs)
        fills.extend(item for item in page if isinstance(item, dict))
        if len(page) < 1000:
            return fills, True
    return fills, False


def _signal_terminal_deadline(item: Mapping[str, Any]) -> datetime | None:
    deadline = _aware_datetime(item.get("terminal_expires_at"))
    if deadline is not None:
        return deadline
    received = _aware_datetime(item.get("received_at"))
    return None if received is None else received + SIGNAL_LIFETIME


def _signal_is_terminal(item: Mapping[str, Any]) -> bool:
    return bool(item.get("closure_reason")) or (
        str(item.get("status") or "") in FINAL_COPY_SIGNAL_STATUSES
    )


def _bingx_symbol(symbol: str) -> str:
    clean = symbol.upper().replace("/", "").replace("_", "").replace("-", "")
    return f"{clean[:-4]}-USDT" if clean.endswith("USDT") else clean


def _source_client_id(source_id: str) -> str:
    # CryptET source IDs are usually long URLs with a shared prefix.  Truncating
    # that prefix would make unrelated signals collide, so derive a compact,
    # deterministic idempotency key from the complete source identifier.
    digest = hashlib.sha256(source_id.encode("utf-8")).hexdigest()
    return f"ct_{digest[:32]}"


def _reference_pair(reference: SignalReference) -> str | None:
    match = re.search(
        r"/signals/(?:one|last)/([a-z0-9]+)_([a-z0-9]+)",
        reference.url,
        flags=re.IGNORECASE,
    )
    if match:
        return f"{match.group(1)}{match.group(2)}".upper()
    title = str(reference.title or "")
    match = re.search(
        r"(?<![A-Z0-9])([A-Z][A-Z0-9]{1,14})\s*[/_-]\s*([A-Z0-9]{2,14})",
        title,
        flags=re.IGNORECASE,
    )
    return f"{match.group(1)}{match.group(2)}".upper() if match else None


def _canonical_signal_identity(value: str) -> str:
    """Treat localized and canonical CryptET paths as one signal identity."""

    clean = str(value or "").strip()
    parsed = urlparse(clean)
    if not parsed.scheme or not parsed.netloc:
        return clean.rstrip("/").casefold()
    host = (parsed.hostname or "").lower()
    if host == "www.cryptet.com":
        host = "cryptet.com"
    path = re.sub(
        r"^/[a-z]{2}(?=/signals/)",
        "",
        parsed.path.rstrip("/"),
        flags=re.IGNORECASE,
    )
    return urlunparse(
        (parsed.scheme.lower(), host, path.lower(), "", "", "")
    )


def _is_open_bingx_position(item: dict[str, Any]) -> bool:
    return any(
        abs(_decimal(item.get(field))) > 0
        for field in ("positionAmt", "availableAmt")
    )


def _position_notional(item: dict[str, Any]) -> Decimal:
    for field in ("positionValue", "notional"):
        direct = abs(_decimal(item.get(field)))
        if direct > 0:
            return direct
    amount = Decimal("0")
    for field in ("positionAmt", "availableAmt", "quantity"):
        amount = abs(_decimal(item.get(field)))
        if amount > 0:
            break
    price = Decimal("0")
    for field in ("markPrice", "avgPrice", "current_price", "entry_price"):
        price = _decimal(item.get(field))
        if price > 0:
            break
    return amount * price


def _order_notional(item: dict[str, Any]) -> Decimal:
    for field in (
        "quoteOrderQty",
        "origQuoteOrderQty",
        "notional",
        "positionValue",
    ):
        direct = abs(_decimal(item.get(field)))
        if direct > 0:
            return direct
    quantity = Decimal("0")
    for field in ("origQty", "quantity", "qty", "size"):
        quantity = abs(_decimal(item.get(field)))
        if quantity > 0:
            break
    price = Decimal("0")
    for field in ("price", "avgPrice", "stopPrice"):
        price = _decimal(item.get(field))
        if price > 0:
            break
    return quantity * price


def _item_pair(item: dict[str, Any]) -> str:
    return (
        str(item.get("symbol") or item.get("pair") or "")
        .upper()
        .replace("/", "")
        .replace("_", "")
        .replace("-", "")
    )


def _position_matches_side(item: dict[str, Any], side: str) -> bool:
    expected = str(side).strip().upper()
    position_side = str(item.get("positionSide") or "").strip().upper()
    if position_side in {"LONG", "SHORT"}:
        return position_side == expected
    raw_amount = item.get("positionAmt")
    if raw_amount in (None, ""):
        raw_amount = item.get("availableAmt")
    amount = _decimal(raw_amount)
    if expected == "LONG":
        return amount > 0
    if expected == "SHORT":
        return amount < 0
    return False


def _order_position_side(item: dict[str, Any]) -> str | None:
    """Return the Hedge side targeted by one open futures order.

    Separate Isolated orders must carry ``positionSide``.  We deliberately do
    not infer it from BUY/SELL when BingX omits that field: a SELL may either
    open a Short or close a Long, and guessing could change the leverage of a
    pending entry.
    """

    value = str(
        item.get("positionSide") or item.get("position_side") or ""
    ).strip().upper()
    return value if value in {"LONG", "SHORT"} else None


def _is_position_entry_order(item: dict[str, Any]) -> bool:
    """Conservatively distinguish entries from close/protection orders."""

    for field in ("reduceOnly", "reduce_only", "closePosition", "close_position"):
        value = item.get(field)
        if value is True or str(value).strip().casefold() in {"1", "true", "yes"}:
            return False
    position_side = _order_position_side(item)
    execution_side = str(item.get("side") or "").strip().upper()
    if position_side == "LONG" and execution_side == "SELL":
        return False
    if position_side == "SHORT" and execution_side == "BUY":
        return False
    return True


def _item_client_order_id(item: dict[str, Any]) -> str | None:
    value = (
        item.get("clientOrderID")
        or item.get("clientOrderId")
        or item.get("client_order_id")
    )
    return None if value in (None, "") else str(value)


def _result_order_id(result: dict[str, Any]) -> str | None:
    value = (
        result.get("orderID")
        or result.get("orderId")
        or result.get("order_id")
        or result.get("id")
    )
    return None if value in (None, "") else str(value)


def _result_position_id(result: dict[str, Any]) -> str | None:
    value = (
        result.get("positionID")
        or result.get("positionId")
        or result.get("position_id")
    )
    return None if value in (None, "") else str(value)


def _item_order_id(item: dict[str, Any]) -> str | None:
    # BingX's string ``orderID`` is preferred over a numeric ``orderId`` so a
    # browser never receives an int64 that JavaScript could round.
    value = item.get("orderID") or item.get("orderId") or item.get("id")
    return None if value in (None, "") else str(value)


def _matches_exact_order_ids(
    item: dict[str, Any],
    *,
    exchange_order_id: str,
    client_order_id: str,
) -> bool:
    """Fail closed when a resource contradicts any persisted exact ID."""

    raw_order_id = _item_order_id(item)
    raw_client_id = _item_client_order_id(item)
    if exchange_order_id:
        if raw_order_id != exchange_order_id:
            return False
        return not (
            client_order_id
            and raw_client_id
            and raw_client_id.casefold() != client_order_id.casefold()
        )
    return bool(
        client_order_id
        and raw_client_id
        and raw_client_id.casefold() == client_order_id.casefold()
    )


def _item_position_id(item: dict[str, Any]) -> str | None:
    value = item.get("positionID") or item.get("positionId") or item.get("id")
    return None if value in (None, "") else str(value)


def _item_market(item: dict[str, Any], default: str = "futures") -> str:
    value = str(
        item.get("market_type")
        or item.get("marketType")
        or item.get("market")
        or default
    ).strip().casefold()
    return "spot" if value == "spot" else "futures"


def _order_read_model(
    item: dict[str, Any], *, market: str = "futures"
) -> dict[str, Any]:
    result = dict(item)
    identifier = _item_order_id(result)
    if identifier is not None:
        result["id"] = identifier
        for field in ("orderID", "orderId"):
            if field in result and result[field] not in (None, ""):
                result[field] = str(result[field])
    result["market_type"] = _item_market(result, market)
    return result


def _position_read_model(item: dict[str, Any]) -> dict[str, Any]:
    result = dict(item)
    identifier = _item_position_id(result)
    if identifier is not None:
        result["id"] = identifier
        for field in ("positionID", "positionId"):
            if field in result and result[field] not in (None, ""):
                result[field] = str(result[field])
    result["market_type"] = "futures"
    return result


def _safe_resource_id(value: Any, label: str) -> str:
    clean = str(value).strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", clean):
        raise TerminalServiceError(f"Некорректный идентификатор {label}")
    return clean


def _normalized_order_status(value: Any) -> str:
    return re.sub(r"[^A-Z]", "", str(value or "").upper())


def _activity_open_order_status(value: Any) -> str | None:
    """Return a normalized status only for genuinely active entry orders."""

    return {
        "NEW": "new",
        "OPEN": "open",
        "PENDING": "pending",
        "PENDINGNEW": "pending",
        "WORKING": "working",
        "PARTIALLYFILLED": "partially_filled",
    }.get(_normalized_order_status(value))


def _activity_position_side(item: Mapping[str, Any]) -> str | None:
    raw = str(
        item.get("positionSide")
        or item.get("position_side")
        or item.get("side")
        or ""
    ).strip().casefold()
    if raw in {"long", "short"}:
        return raw
    amount = _first_decimal(
        dict(item), "positionAmt", "availableAmt", "quantity"
    )
    if amount is None or amount == 0:
        return None
    return "long" if amount > 0 else "short"


def _activity_order_side(item: Mapping[str, Any]) -> str | None:
    raw = str(item.get("side") or "").strip().casefold()
    return raw if raw in {"buy", "sell", "long", "short"} else None


def _cancel_result_counts(result: Any) -> tuple[int, int]:
    if isinstance(result, list):
        return len(result), 0
    if isinstance(result, dict):
        success = result.get("success")
        failed = result.get("failed")
        if isinstance(success, list) and isinstance(failed, list):
            return len(success), len(failed)
        orders = result.get("orders")
        if isinstance(orders, list):
            if any(
                not isinstance(item, dict)
                or _normalized_order_status(item.get("status"))
                not in {"CANCELED", "CANCELLED"}
                for item in orders
            ):
                raise ValueError(
                    "BingX не подтвердил отмену всех Spot-заявок"
                )
            return len(orders), 0
    raise ValueError("BingX вернул неподтверждённый результат отмены ордеров")


def _permission_enabled(value: Any) -> bool:
    return value is True or str(value).strip().lower() in {"true", "1"}


def _ambiguous_write_error(error: Exception) -> bool:
    """Return whether BingX may have accepted a mutation without confirmation."""

    if isinstance(
        error, (BingXNetworkError, BingXHTTPError, BingXResponseError)
    ):
        return True
    # A primary-domain timeout followed by fallback can surface as "duplicate
    # clientOrderId": that is evidence the first request may have succeeded,
    # not a safe deterministic rejection.
    return isinstance(error, BingXAPIError) and str(error.code) in {"101481"}


class TerminalService:
    """Thread-safe local terminal runtime.

    Autotrading is deliberately reset to off on every process start. Real
    execution is only reached after an explicit UI action with live confirmation.
    """

    def __init__(
        self,
        *,
        config_store: ConfigStore,
        audit_store: AuditStore,
        cryptet_credentials: CredentialStore | None = None,
        bingx_store_factory: Callable[[str], CredentialStore] | None = None,
        public_market: BingXPublicMarket | None = None,
        paper_broker: PaperBroker | None = None,
        paper_spot_store: AtomicJSONPaperStore | None = None,
        profile_store: ProfileStore | None = None,
        ui_preferences_store: UIPreferencesStore | None = None,
    ) -> None:
        self.config_store = config_store
        self.audit_store = audit_store
        self.config = self.config_store.load()
        self.cryptet_credentials = (
            cryptet_credentials or KeychainCredentialStore.for_cryptet_premium()
        )
        self.bingx_store_factory = bingx_store_factory or (
            lambda mode: KeychainCredentialStore.for_bingx(mode)
        )
        self.public_market = public_market or BingXPublicMarket()
        self.paper = paper_broker or PaperBroker()
        self.profile_store = profile_store or ProfileStore(
            self.config_store.path.with_name("profile.json")
        )
        self.ui_preferences_store = ui_preferences_store or UIPreferencesStore(
            self.config_store.path.with_name("ui-preferences.json")
        )
        try:
            self._ui_preferences = self.ui_preferences_store.load()
        except UIPreferencesStoreError as error:
            raise TerminalServiceError(
                "Настройки интерфейса повреждены; сохранённые данные "
                "не были сброшены"
            ) from error

        self._lock = threading.RLock()
        self._poll_lock = threading.Lock()
        self._trade_lock = threading.RLock()
        self._stop = threading.Event()
        self._worker: threading.Thread | None = None
        self._premium_session: CryptETPremiumSession | None = None
        self._automation_enabled = False
        self._kill_switch = False
        self._control_generation = 0
        self._source_state = "starting"
        self._source_last_poll: str | None = None
        self._source_error: str | None = None
        self._source_premium: bool | None = None
        self._exchange_state = "paper" if self.config.mode is TradingMode.PAPER else "idle"
        self._exchange_error: str | None = None
        self._positions_cache: list[dict[str, Any]] = []
        self._orders_cache: list[dict[str, Any]] = []
        self._spot_orders_cache: list[dict[str, Any]] = []
        self._paper_spot_store = paper_spot_store
        self._paper_spot_orders = self._restore_paper_spot_orders(
            paper_spot_store
        )
        self._manual_reservations: dict[str, dict[str, Any]] = {}
        self._failure_notices: set[tuple[str, str]] = set()
        self._last_runtime_error: tuple[str, str] | None = None
        self._rebind_paper_signal_deadlines(self.config)

    @staticmethod
    def _restore_paper_spot_orders(
        store: AtomicJSONPaperStore | None,
    ) -> list[dict[str, Any]]:
        if store is None:
            return []
        try:
            payload = store.load()
        except PaperStoreError as error:
            raise TerminalServiceError(
                "Не удалось восстановить Paper Spot; данные не были сброшены"
            ) from error
        if payload is None:
            return []
        if (
            payload.get("schema") != "cryptet-paper-spot-state"
            or payload.get("version") != 1
            or not isinstance(payload.get("orders"), list)
        ):
            raise TerminalServiceError(
                "Состояние Paper Spot повреждено; данные не были сброшены"
            )
        restored: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for raw in payload["orders"]:
            if not isinstance(raw, dict):
                raise TerminalServiceError(
                    "Состояние Paper Spot содержит некорректную заявку"
                )
            item = dict(raw)
            identifier = str(item.get("id") or "")
            pair = _item_pair(item)
            status = str(item.get("status") or "").casefold()
            if (
                not re.fullmatch(r"paper-spot-[0-9]{1,12}", identifier)
                or identifier in seen_ids
                or not pair.endswith("USDT")
                or status
                not in {
                    "new",
                    "pending",
                    "partially_filled",
                    "filled",
                    "canceled",
                    "cancelled",
                }
                or _decimal(item.get("quantity")) <= 0
                or _decimal(item.get("price")) <= 0
            ):
                raise TerminalServiceError(
                    "Состояние Paper Spot содержит некорректную заявку"
                )
            item["id"] = identifier
            item["pair"] = pair
            item["market_type"] = "spot"
            seen_ids.add(identifier)
            restored.append(item)
        return restored

    def _persist_paper_spot_orders_locked(self) -> None:
        if self._paper_spot_store is None:
            return
        try:
            self._paper_spot_store.save(
                {
                    "schema": "cryptet-paper-spot-state",
                    "version": 1,
                    "orders": list(self._paper_spot_orders),
                }
            )
        except PaperStoreError as error:
            raise TerminalServiceError(
                "Не удалось сохранить состояние Paper Spot"
            ) from error

    # --- lifecycle -----------------------------------------------------

    def start(self) -> None:
        with self._lock:
            if self._worker and self._worker.is_alive():
                return
            self._stop.clear()
            self._worker = threading.Thread(
                target=self._worker_loop,
                name="cryptet-terminal-poller",
                daemon=True,
            )
            self._worker.start()
        self.audit_store.add_event(
            "info", "startup", "Терминал запущен; автоторговля выключена"
        )

    def stop(self) -> None:
        self._stop.set()
        worker = self._worker
        if worker and worker.is_alive():
            worker.join(timeout=5)
        with self._lock:
            self._automation_enabled = False
        self.audit_store.add_event("info", "shutdown", "Терминал остановлен")

    def _worker_loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.poll_once()
                self._last_runtime_error = None
            except Exception as error:  # keep the safety worker alive
                safe_message = f"Фоновый цикл: {type(error).__name__}"
                signature = (type(error).__name__, str(error)[:160])
                if signature != self._last_runtime_error:
                    self.audit_store.add_event(
                        "error", "runtime", safe_message, {"message": str(error)[:300]}
                    )
                    self._last_runtime_error = signature
            interval = self.get_config().poll_interval_seconds
            self._stop.wait(interval)

    # --- configuration and credentials --------------------------------

    def get_config(self) -> AppConfig:
        with self._lock:
            return self.config

    def update_config(self, config: AppConfig) -> AppConfig:
        with self._poll_lock:
            with self._trade_lock:
                current = self.get_config()
                mode_changing = config.mode is not current.mode
                active_market_resources = False
                if mode_changing:
                    if current.mode is TradingMode.PAPER:
                        snapshot = self.paper.snapshot()
                        active_market_resources = any(
                            order.status.value == "new"
                            for order in snapshot.orders
                        ) or any(
                            position.status is PositionStatus.OPEN
                            for position in snapshot.positions
                        )
                        with self._lock:
                            active_market_resources = (
                                active_market_resources
                                or any(
                                    str(item.get("status") or "").casefold()
                                    in {"new", "pending", "partially_filled"}
                                    for item in self._paper_spot_orders
                                )
                            )
                    elif self._has_credentials(self._bingx_store(current.mode)):
                        try:
                            client = self._exchange_client()
                            active_market_resources = bool(
                                [
                                    item
                                    for item in client.list_positions()
                                    if _is_open_bingx_position(item)
                                ]
                                or client.list_open_orders(market="futures")
                                or client.list_open_orders(market="spot")
                            )
                        except (
                            BingXError,
                            TerminalServiceError,
                            ValueError,
                            AttributeError,
                        ):
                            raise TerminalServiceError(
                                "Не удалось безопасно проверить открытые ресурсы "
                                "BingX; режим не изменён"
                            ) from None
                    else:
                        with self._lock:
                            active_market_resources = bool(
                                self._positions_cache
                                or self._orders_cache
                                or self._spot_orders_cache
                            )
                unknown_outstanding = [
                    item
                    for item in self._outstanding_signals()
                    if not item.get("execution_mode")
                ]
                if mode_changing and (
                    active_market_resources
                    or self._outstanding_for_mode(current.mode.value)
                    or unknown_outstanding
                    or any(
                        item.get("execution_mode") == current.mode.value
                        for item in self._manual_reservations.values()
                    )
                    or any(
                        item.get("execution_mode") == current.mode.value
                        for item in self.audit_store.list_manual_order_intents(
                            ("submitting", "uncertain")
                        )
                    )
                ):
                    raise TerminalServiceError(
                        "Перед сменой режима выполните kill switch с отменой ордеров "
                        "и закрытием позиций"
                    )
                saved = self.config_store.save(config)
                with self._lock:
                    self._control_generation += 1
                    mode_changed = saved.mode is not self.config.mode
                    self.config = saved
                    if mode_changed:
                        self._automation_enabled = False
                        self._kill_switch = False
                        self._exchange_state = (
                            "paper" if saved.mode is TradingMode.PAPER else "idle"
                        )
                        self._positions_cache = []
                        self._orders_cache = []
                        self._spot_orders_cache = []
        self.audit_store.add_event(
            "info",
            "config",
            "Настройки сохранены",
            {"mode": saved.mode.value, "exchange": saved.exchange},
        )
        return saved

    def _bingx_store(self, mode: TradingMode | None = None) -> CredentialStore:
        selected = mode or self.get_config().mode
        return self.bingx_store_factory(selected.value)

    @staticmethod
    def _has_credentials(store: CredentialStore) -> bool:
        try:
            return store.has_credentials()
        except CredentialStoreError:
            return False

    def save_bingx_credentials(self, api_key: str, api_secret: str) -> None:
        mode = self.get_config().mode
        if mode is TradingMode.PAPER:
            raise TerminalServiceError(
                "Для paper-режима ключ не нужен; выберите BingX VST или Live"
            )
        with self._trade_lock:
            self._assert_bingx_credentials_replaceable(mode)
            self._bingx_store(mode).set_credentials(api_key, api_secret)
            with self._lock:
                self._automation_enabled = False
                self._control_generation += 1
        self.audit_store.add_event(
            "info", "credentials", f"Ключ BingX сохранён в Keychain ({mode.value})"
        )

    def delete_bingx_credentials(self) -> None:
        mode = self.get_config().mode
        with self._trade_lock:
            self._assert_bingx_credentials_replaceable(mode)
            self._bingx_store(mode).delete_credentials()
            with self._lock:
                self._automation_enabled = False
                self._exchange_state = "idle"
                self._control_generation += 1
        self.audit_store.add_event(
            "warning", "credentials", f"Ключ BingX удалён ({mode.value})"
        )

    def _assert_bingx_credentials_replaceable(self, mode: TradingMode) -> None:
        """Fail closed before replacing credentials that control live resources."""

        if mode is TradingMode.PAPER or not self._has_credentials(
            self._bingx_store(mode)
        ):
            return
        outstanding = self._outstanding_signals()
        with self._lock:
            has_memory_reservation = any(
                str(item.get("execution_mode") or "") == mode.value
                for item in self._manual_reservations.values()
            )
        if (
            any(
                str(item.get("execution_mode") or "") in {"", mode.value}
                for item in outstanding
            )
            or any(
                str(item.get("execution_mode") or "") == mode.value
                for item in self.audit_store.list_manual_order_intents(
                    ("submitting", "uncertain")
                )
            )
            or has_memory_reservation
        ):
            raise TerminalServiceError(
                "Есть неподтверждённые торговые операции; API-ключ нельзя "
                "изменять до точной сверки BingX"
            )
        try:
            client = self._exchange_client()
            active = bool(
                [
                    item
                    for item in client.list_positions()
                    if _is_open_bingx_position(item)
                ]
                or client.list_open_orders(market="futures")
                or client.list_open_orders(market="spot")
            )
        except (
            BingXError,
            TerminalServiceError,
            ValueError,
            AttributeError,
        ):
            raise TerminalServiceError(
                "Не удалось безопасно проверить открытые ресурсы BingX; "
                "API-ключ не изменён"
            ) from None
        if active:
            raise TerminalServiceError(
                "Перед заменой или удалением API-ключа выполните kill switch "
                "и убедитесь, что позиции и заявки закрыты"
            )

    def validate_bingx_credentials(self) -> dict[str, Any]:
        mode = self.get_config().mode
        if mode is TradingMode.PAPER:
            return {"ok": True, "message": "Paper-режим не использует API-ключ"}
        client = self._exchange_client()
        permissions = self._validate_bingx_client_permissions(
            client, require_futures=True, require_spot=False
        )
        return {
            "ok": True,
            "message": f"BingX {client.environment}: ключ принят",
            "permissions": permissions,
        }

    def _validate_bingx_client_permissions(
        self,
        client: BingXClient,
        *,
        require_futures: bool,
        require_spot: bool,
    ) -> dict[str, Any]:
        try:
            result = client.validate_credentials()
        except BingXError as error:
            with self._lock:
                self._exchange_state = "error"
                self._exchange_error = str(error)
            raise TerminalServiceError(str(error)) from None
        allowed_fields = (
            "ipRestrict",
            "enableReading",
            "enableSpotAndMarginTrading",
            "enableWithdrawals",
            "enableFutures",
        )
        permissions = {field: result.get(field) for field in allowed_fields}
        permission_error: str | None = None
        if not _permission_enabled(permissions["enableReading"]):
            permission_error = "Для ключа BingX требуется право чтения"
        elif require_futures and not _permission_enabled(
            permissions["enableFutures"]
        ):
            permission_error = "Для автоторговли требуется право Futures"
        elif require_spot and not _permission_enabled(
            permissions["enableSpotAndMarginTrading"]
        ):
            permission_error = "Для Spot-торговли требуется право Spot"
        elif _permission_enabled(permissions["enableWithdrawals"]):
            permission_error = "Отключите право вывода средств у API-ключа BingX"
        if permission_error:
            with self._lock:
                self._exchange_state = "error"
                self._exchange_error = permission_error
            raise TerminalServiceError(permission_error)
        with self._lock:
            self._exchange_state = "connected"
            self._exchange_error = None
        return permissions

    def save_cryptet_credentials(self, login: str, password: str) -> None:
        with self._lock:
            self._automation_enabled = False
            self._premium_session = None
            self._source_premium = None
            self._control_generation += 1
        with self._trade_lock:
            self.cryptet_credentials.set_credentials(login, password)
        self.audit_store.add_event(
            "info", "credentials", "Учётная запись CryptET сохранена в Keychain"
        )

    def delete_cryptet_credentials(self) -> None:
        with self._lock:
            self._automation_enabled = False
            self._premium_session = None
            self._source_premium = False
            self._control_generation += 1
        with self._trade_lock:
            self.cryptet_credentials.delete_credentials()
        self.audit_store.add_event(
            "warning", "credentials", "Учётная запись CryptET удалена"
        )

    def validate_cryptet_credentials(self) -> dict[str, Any]:
        try:
            login, password = self.cryptet_credentials.get_credentials()
            session = CryptETPremiumSession(login, password)
            result = session.authenticate()
        except (CredentialStoreError, CryptETAuthError, CryptETRequestError) as error:
            with self._lock:
                self._source_premium = False
            raise TerminalServiceError(str(error)) from None
        with self._lock:
            self._premium_session = session
            self._source_premium = result.premium
        return {
            "ok": True,
            "premium": result.premium,
            "message": result.message,
        }

    def get_profile(self) -> dict[str, Any]:
        """Return credential-free local display profile metadata."""

        return self.profile_store.load().to_api_dict()

    def update_profile(
        self,
        *,
        first_name: str,
        last_name: str,
        avatar_data_url: str | None = None,
        remove_avatar: bool = False,
    ) -> dict[str, Any]:
        """Persist names and optionally replace/remove the bounded avatar."""

        saved = self.profile_store.save(
            first_name=first_name,
            last_name=last_name,
            avatar_data_url=avatar_data_url,
            remove_avatar=remove_avatar,
        )
        self.audit_store.add_event(
            "info",
            "profile",
            "Локальный профиль обновлён",
            {"avatar_configured": saved.avatar_configured},
        )
        return saved.to_api_dict()

    def profile_avatar(self) -> tuple[bytes, str] | None:
        """Return a validated local avatar snapshot and media type."""

        return self.profile_store.avatar_data()

    def get_ui_preferences(self) -> dict[str, Any]:
        """Return the durable credential-free UI preferences snapshot."""

        with self._lock:
            return self._ui_preferences.to_dict()

    def update_ui_preferences(
        self, preferences: UIPreferences | Mapping[str, Any]
    ) -> dict[str, Any]:
        """Validate and atomically replace all durable UI preferences."""

        with self._lock:
            try:
                saved = self.ui_preferences_store.save(preferences)
            except UIPreferencesStoreError as error:
                raise TerminalServiceError(
                    "Не удалось сохранить настройки интерфейса"
                ) from error
            self._ui_preferences = saved
            return saved.to_dict()

    # --- status and read models ----------------------------------------

    def status(self) -> dict[str, Any]:
        config = self.get_config()
        bingx_configured = (
            False
            if config.mode is TradingMode.PAPER
            else self._has_credentials(self._bingx_store(config.mode))
        )
        cryptet_configured = self._has_credentials(self.cryptet_credentials)
        with self._lock:
            return {
                "server_time": _now_iso(),
                "source": {
                    "state": self._source_state,
                    "last_poll": self._source_last_poll,
                    "error": self._source_error,
                    "configured": cryptet_configured,
                    "premium": self._source_premium,
                },
                "exchange": {
                    "name": "BingX",
                    "mode": config.mode.value,
                    "configured": bingx_configured,
                    "connected": config.mode is TradingMode.PAPER
                    or self._exchange_state == "connected",
                    "state": self._exchange_state,
                    "error": self._exchange_error,
                },
                "automation": {
                    "enabled": self._automation_enabled,
                    "kill_switch": self._kill_switch,
                },
            }

    def signals(self, limit: int = 100) -> list[dict[str, Any]]:
        return self.audit_store.list_signals(limit)

    def events(self, limit: int = 200) -> list[dict[str, Any]]:
        return self.audit_store.list_events(limit)

    def trade_history(
        self, symbol: str, limit: int = 500
    ) -> list[dict[str, Any]]:
        """Return factual futures executions for chart B/S annotations.

        Paper records come from the persisted matching-engine event stream.
        BingX records come from the authenticated fill-history endpoint and
        retain the exchange-reported fee and realized PnL as separate fields.
        Submitted but unfilled orders are intentionally absent.
        """

        pair = _item_pair({"symbol": symbol})
        if (
            not 5 <= len(pair) <= 20
            or not pair.isalnum()
            or not pair.endswith("USDT")
        ):
            raise TerminalServiceError("Некорректная торговая пара")
        if isinstance(limit, bool) or not 1 <= int(limit) <= 1000:
            raise TerminalServiceError("Лимит истории должен быть от 1 до 1000")
        safe_limit = int(limit)
        config = self.get_config()

        if config.mode is TradingMode.PAPER:
            snapshot = self.paper.snapshot()
            positions = {
                position.id: position for position in snapshot.positions
            }
            records: list[dict[str, Any]] = []
            fee_rate = self.paper.fee_bps / Decimal("10000")
            for index, event in enumerate(snapshot.events):
                if (
                    event.pair != pair
                    or event.kind not in {"order_filled", "position_closed"}
                    or event.position_id is None
                    or event.price is None
                ):
                    continue
                position = positions.get(event.position_id)
                if position is None:
                    continue
                is_entry = event.kind == "order_filled"
                if position.side is Side.LONG:
                    execution_side = "BUY" if is_entry else "SELL"
                else:
                    execution_side = "SELL" if is_entry else "BUY"
                fee = event.price * position.quantity * fee_rate
                records.append(
                    {
                        "id": (
                            f"paper-fill-{event.order_id or event.position_id}"
                            f"-{index}"
                        ),
                        "trade_id": None,
                        "order_id": event.order_id,
                        "position_id": event.position_id,
                        "symbol": pair,
                        "side": execution_side,
                        "action": execution_side[0],
                        "position_side": position.side.value.upper(),
                        "role": "entry" if is_entry else "exit",
                        "price": _decimal_text(event.price),
                        "quantity": _decimal_text(position.quantity),
                        "fee": _decimal_text(-fee),
                        "realized_pnl": (
                            None if is_entry else _decimal_text(event.pnl)
                        ),
                        "time": event.timestamp.isoformat(),
                        "source": "paper_fill",
                    }
                )
            return records[-safe_limit:]

        if not self._has_credentials(self._bingx_store(config.mode)):
            return []
        now = utc_now()
        try:
            fills = self._exchange_client().list_futures_fills(
                pair,
                start_ts=int((now - timedelta(days=7)).timestamp() * 1000),
                end_ts=int(now.timestamp() * 1000),
                page_size=safe_limit,
            )
        except (BingXError, ValueError, AttributeError) as error:
            raise TerminalServiceError(str(error)) from None

        records = []
        for index, fill in enumerate(fills):
            if _item_pair(fill) != pair:
                continue
            execution_side = str(fill.get("side") or "").strip().upper()
            if execution_side not in {"BUY", "SELL"}:
                continue
            position_side = str(
                fill.get("positionSide")
                or fill.get("position_side")
                or ""
            ).strip().upper()
            role = None
            if position_side == "LONG":
                role = "entry" if execution_side == "BUY" else "exit"
            elif position_side == "SHORT":
                role = "entry" if execution_side == "SELL" else "exit"
            trade_id = fill.get("tradeID") or fill.get("tradeId")
            order_id = fill.get("orderID") or fill.get("orderId")
            position_id = fill.get("positionID") or fill.get("positionId")
            records.append(
                {
                    "id": str(
                        trade_id
                        or f"{order_id or 'fill'}-{fill.get('time') or index}"
                    ),
                    "trade_id": (
                        None if trade_id in (None, "") else str(trade_id)
                    ),
                    "order_id": (
                        None if order_id in (None, "") else str(order_id)
                    ),
                    "position_id": (
                        None
                        if position_id in (None, "")
                        else str(position_id)
                    ),
                    "symbol": pair,
                    "side": execution_side,
                    "action": execution_side[0],
                    "position_side": position_side or None,
                    "role": role,
                    "price": _decimal_text(
                        _first_decimal(fill, "price", "avgPrice")
                    ),
                    "quantity": _decimal_text(
                        _first_decimal(
                            fill,
                            "qty",
                            "volume",
                            "quantity",
                            "executedQty",
                        )
                    ),
                    "fee": _decimal_text(
                        _first_decimal(fill, "fee", "commission")
                    ),
                    "realized_pnl": _decimal_text(
                        _first_decimal(
                            fill,
                            "realizedPnl",
                            "realisedPnl",
                            "realizedProfit",
                        )
                    ),
                    "time": fill.get("time")
                    or fill.get("filledTime")
                    or fill.get("updateTime"),
                    "source": "bingx_fill_history",
                }
            )
        return records[:safe_limit]

    def copy_arms(self) -> list[dict[str, Any]]:
        stored = {
            str(item["symbol"]): item for item in self.audit_store.list_copy_arms()
        }
        symbols = set(self.get_config().pairs) | set(stored)
        return [
            stored.get(
                symbol,
                {
                    "symbol": symbol,
                    "pair": symbol,
                    "enabled": False,
                    "armed_after": None,
                    "baseline_source_id": None,
                    "skip_current": True,
                    "updated_at": None,
                },
            )
            for symbol in sorted(symbols)
        ]

    def copy_history(self, symbol: str, limit: int = 100) -> list[dict[str, Any]]:
        pair = _item_pair({"symbol": symbol})
        if not pair:
            raise TerminalServiceError("Некорректная торговая пара")
        return self.audit_store.list_signals_for_pair(pair, limit)

    def copy_activity(self, limit: int = 100) -> dict[str, list[dict[str, Any]]]:
        """Return exact, credential-free copy-trading execution activity.

        This projection is deliberately read-only.  A signal is joined to an
        exchange resource only through its persisted immutable identifiers;
        symbol or side are never used as a fallback association.
        """

        if isinstance(limit, bool):
            raise TerminalServiceError("Лимит активности должен быть от 1 до 500")
        try:
            safe_limit = int(limit)
        except (TypeError, ValueError):
            raise TerminalServiceError(
                "Лимит активности должен быть от 1 до 500"
            ) from None
        if not 1 <= safe_limit <= 500:
            raise TerminalServiceError("Лимит активности должен быть от 1 до 500")

        config = self.get_config()
        active_items = self.audit_store.list_active_execution_signals(
            config.mode.value, 500
        )
        closed_items = self.audit_store.list_closed_position_signals(500)
        items_by_source = {
            str(item.get("source_id") or ""): item
            for item in (*active_items, *closed_items)
            if str(item.get("source_id") or "")
        }
        items = list(items_by_source.values())
        if config.mode is TradingMode.PAPER:
            snapshot = self.paper.snapshot()
            raw_positions = [
                position.to_dict() for position in snapshot.positions
            ]
            raw_orders = [order.to_dict() for order in snapshot.orders]
        else:
            with self._lock:
                raw_positions = [
                    _position_read_model(dict(position))
                    for position in self._positions_cache
                ]
                raw_orders = [
                    _order_read_model(dict(order), market="futures")
                    for order in self._orders_cache
                ]

        position_claims: dict[tuple[str, str], int] = {}
        exchange_order_claims: dict[tuple[str, str], int] = {}
        client_order_claims: dict[tuple[str, str], int] = {}
        for item in items:
            mode = str(item.get("execution_mode") or "")
            position_id = str(item.get("position_id") or "")
            exchange_order_id = str(item.get("exchange_order_id") or "")
            client_order_id = str(item.get("client_order_id") or "")
            if mode and position_id:
                key = (mode, position_id)
                position_claims[key] = position_claims.get(key, 0) + 1
            if mode and exchange_order_id:
                key = (mode, exchange_order_id)
                exchange_order_claims[key] = (
                    exchange_order_claims.get(key, 0) + 1
                )
            if mode and client_order_id:
                key = (mode, client_order_id.casefold())
                client_order_claims[key] = (
                    client_order_claims.get(key, 0) + 1
                )

        positions: list[dict[str, Any]] = []
        orders: list[dict[str, Any]] = []
        history: list[dict[str, Any]] = []
        current_mode = config.mode.value

        for item in items:
            source_id = str(item.get("source_id") or "")
            symbol = str(item.get("pair") or "")
            execution_mode = str(item.get("execution_mode") or "")
            position_id = str(item.get("position_id") or "")
            exchange_order_id = str(item.get("exchange_order_id") or "")
            client_order_id = str(item.get("client_order_id") or "")

            position_claim_is_unique = bool(
                position_id
                and execution_mode
                and position_claims.get((execution_mode, position_id)) == 1
            )
            if (
                execution_mode == current_mode
                and position_claim_is_unique
            ):
                position_matches = [
                    candidate
                    for candidate in raw_positions
                    if _item_position_id(candidate) == position_id
                    and (
                        not _item_pair(candidate)
                        or _item_pair(candidate) == symbol
                    )
                    and (
                        config.mode is not TradingMode.PAPER
                        or str(candidate.get("source_id") or "") == source_id
                    )
                ]
                if len(position_matches) == 1:
                    position = position_matches[0]
                    raw_status = str(
                        position.get("status")
                        or position.get("state")
                        or ""
                    ).strip().casefold()
                    is_open = (
                        raw_status == "open"
                        if config.mode is TradingMode.PAPER
                        else _is_open_bingx_position(position)
                    )
                    if is_open:
                        quantity = _first_decimal(
                            position,
                            "quantity",
                            "positionAmt",
                            "availableAmt",
                        )
                        positions.append(
                            {
                                "source_id": source_id,
                                "position_id": position_id,
                                "symbol": symbol,
                                "side": _activity_position_side(position),
                                "status": "open",
                                "entry_price": _decimal_text(
                                    _first_decimal(
                                        position,
                                        "entry_price",
                                        "avgPrice",
                                        "entryPrice",
                                    )
                                ),
                                "current_price": _decimal_text(
                                    _first_decimal(
                                        position,
                                        "current_price",
                                        "markPrice",
                                    )
                                ),
                                "quantity": _decimal_text(
                                    None
                                    if quantity is None
                                    else abs(quantity)
                                ),
                                "leverage": (
                                    None
                                    if _optional_decimal(
                                        position.get("leverage")
                                    )
                                    is None
                                    else int(
                                        _optional_decimal(
                                            position.get("leverage")
                                        )
                                    )
                                ),
                                "margin_mode": (
                                    position.get("margin_mode")
                                    or position.get("marginType")
                                    or item.get("margin_mode")
                                ),
                                "unrealized_pnl": _decimal_text(
                                    _first_decimal(
                                        position,
                                        "unrealized_pnl",
                                        "unrealizedProfit",
                                        "unrealizedPnl",
                                    )
                                ),
                                "opened_at": _exact_event_time_iso(
                                    item.get("opened_at")
                                ),
                                "execution_mode": execution_mode,
                                "can_force_close": bool(
                                    not _signal_is_terminal(item)
                                    and execution_mode == current_mode
                                ),
                            }
                        )

            order_ids_are_unique = bool(
                execution_mode
                and (exchange_order_id or client_order_id)
                and (
                    not exchange_order_id
                    or exchange_order_claims.get(
                        (execution_mode, exchange_order_id)
                    )
                    == 1
                )
                and (
                    not client_order_id
                    or client_order_claims.get(
                        (execution_mode, client_order_id.casefold())
                    )
                    == 1
                )
            )
            if (
                execution_mode == current_mode
                and order_ids_are_unique
                and not _signal_is_terminal(item)
            ):
                order_matches = [
                    candidate
                    for candidate in raw_orders
                    if _matches_exact_order_ids(
                        candidate,
                        exchange_order_id=exchange_order_id,
                        client_order_id=client_order_id,
                    )
                    and (
                        not _item_pair(candidate)
                        or _item_pair(candidate) == symbol
                    )
                    and (
                        config.mode is not TradingMode.PAPER
                        or str(candidate.get("signal_id") or "") == source_id
                    )
                ]
                if len(order_matches) == 1:
                    order = order_matches[0]
                    normalized_status = _activity_open_order_status(
                        order.get("status") or order.get("state")
                    )
                    if normalized_status is not None:
                        raw_order_id = _item_order_id(order)
                        orders.append(
                            {
                                "source_id": source_id,
                                "order_id": (
                                    raw_order_id
                                    or exchange_order_id
                                    or client_order_id
                                ),
                                "client_order_id": client_order_id or None,
                                "symbol": symbol,
                                "side": _activity_order_side(order),
                                "status": normalized_status,
                                "price": _decimal_text(
                                    _first_decimal(
                                        order,
                                        "price",
                                        "avgPrice",
                                        "stopPrice",
                                    )
                                ),
                                "quantity": _decimal_text(
                                    _first_decimal(
                                        order,
                                        "quantity",
                                        "origQty",
                                        "qty",
                                        "size",
                                    )
                                ),
                                "created_at": _first_exact_event_time(
                                    order,
                                    "created_at",
                                    "createTime",
                                    "createdTime",
                                    "time",
                                ),
                                "updated_at": _first_exact_event_time(
                                    order,
                                    "updated_at",
                                    "updateTime",
                                    "updatedTime",
                                ),
                                "execution_mode": execution_mode,
                                "can_force_close": True,
                            }
                        )

            opened_at = _exact_event_time_iso(item.get("opened_at"))
            entry_filled_at = _exact_event_time_iso(
                item.get("entry_filled_at")
            )
            if opened_at is None:
                opened_at = entry_filled_at
            exit_filled_at = _exact_event_time_iso(
                item.get("exit_filled_at")
            )
            closed_at = _exact_event_time_iso(item.get("closed_at"))
            if (
                position_claim_is_unique
                and str(item.get("status") or "")
                in TERMINAL_SIGNAL_STATUSES
                and item.get("closure_reason")
            ):
                duration_end = (
                    exit_filled_at
                    if execution_mode != TradingMode.PAPER.value
                    else exit_filled_at or closed_at
                )
                opened = _aware_datetime(opened_at)
                closed = _aware_datetime(duration_end)
                duration_seconds = (
                    None
                    if opened is None or closed is None or closed < opened
                    else int((closed - opened).total_seconds())
                )
                history.append(
                    {
                        "source_id": source_id,
                        "position_id": position_id,
                        "order_id": exchange_order_id or client_order_id or None,
                        "symbol": symbol,
                        "side": (
                            str(item.get("side")).casefold()
                            if str(item.get("side") or "").casefold()
                            in {"long", "short"}
                            else None
                        ),
                        "status": str(item.get("status") or "closed"),
                        "entry": _decimal_text(
                            _optional_decimal(item.get("entry_fill_price"))
                        ),
                        "exit": _decimal_text(
                            _optional_decimal(item.get("close_price"))
                        ),
                        "opened_at": opened_at,
                        "entry_filled_at": entry_filled_at,
                        "closed_at": closed_at,
                        "exit_filled_at": exit_filled_at,
                        "duration_seconds": duration_seconds,
                        "pnl": _decimal_text(
                            _optional_decimal(item.get("realized_pnl"))
                        ),
                        "pnl_basis": (
                            "net_after_trading_fees"
                            if execution_mode == TradingMode.PAPER.value
                            else "gross_before_fees_and_funding"
                        ),
                        "closure_reason": item.get("closure_reason"),
                        "execution_mode": execution_mode,
                    }
                )

        positions.sort(
            key=lambda row: (str(row.get("opened_at") or ""), row["source_id"]),
            reverse=True,
        )
        orders.sort(
            key=lambda row: (str(row.get("created_at") or ""), row["source_id"]),
            reverse=True,
        )
        history.sort(
            key=lambda row: (str(row.get("closed_at") or ""), row["source_id"]),
            reverse=True,
        )
        return {
            "positions": positions[:safe_limit],
            "orders": orders[:safe_limit],
            "history": history[:safe_limit],
        }

    def copy_signal_cards(self, limit: int = 100) -> list[dict[str, Any]]:
        """Return signal cards joined only through durable exact identifiers."""

        if isinstance(limit, bool) or not 1 <= int(limit) <= 500:
            raise TerminalServiceError("Лимит карточек должен быть от 1 до 500")
        config = self.get_config()
        if config.mode is TradingMode.PAPER:
            self._reconcile_copied_signal_lifecycles(config)
        now = utc_now()
        arms = {
            str(item.get("symbol") or item.get("pair") or ""): item
            for item in self.copy_arms()
        }
        items = self.audit_store.list_signals(int(limit))

        paper_orders: list[dict[str, Any]] = []
        paper_positions: list[dict[str, Any]] = []
        if config.mode is TradingMode.PAPER:
            snapshot = self.paper.snapshot()
            paper_orders = [order.to_dict() for order in snapshot.orders]
            paper_positions = [position.to_dict() for position in snapshot.positions]
        else:
            with self._lock:
                live_orders = [dict(item) for item in self._orders_cache]
                live_positions = [dict(item) for item in self._positions_cache]

        cards: list[dict[str, Any]] = []
        for item in items:
            source_id = str(item.get("source_id") or "")
            pair = str(item.get("pair") or "")
            stored_order_id = str(item.get("exchange_order_id") or "")
            stored_client_id = str(item.get("client_order_id") or "")
            stored_position_id = str(item.get("position_id") or "")
            order: dict[str, Any] | None = None
            position: dict[str, Any] | None = None

            if config.mode is TradingMode.PAPER:
                order_matches = [
                    candidate
                    for candidate in paper_orders
                    if str(candidate.get("signal_id") or "") == source_id
                ]
                position_matches = [
                    candidate
                    for candidate in paper_positions
                    if str(candidate.get("source_id") or "") == source_id
                ]
                if order_matches:
                    order = order_matches[-1]
                if position_matches:
                    position = position_matches[-1]
            elif str(item.get("execution_mode") or "") == config.mode.value:
                order_matches = [
                    candidate
                    for candidate in live_orders
                    if (
                        stored_order_id
                        and _item_order_id(candidate) == stored_order_id
                    )
                    or (
                        stored_client_id
                        and str(_item_client_order_id(candidate) or "").casefold()
                        == stored_client_id.casefold()
                    )
                ]
                position_matches = [
                    candidate
                    for candidate in live_positions
                    if stored_position_id
                    and _item_position_id(candidate) == stored_position_id
                ]
                if len(order_matches) == 1:
                    order = _order_read_model(order_matches[0], market="futures")
                if len(position_matches) == 1:
                    position = _position_read_model(position_matches[0])

            deadline = _signal_terminal_deadline(item)
            remaining = (
                None
                if deadline is None
                else max(0, int((deadline - now).total_seconds() + 0.999))
            )
            terminal = _signal_is_terminal(item)
            order_status = str(
                (order or {}).get("status") or (order or {}).get("state") or ""
            ).casefold()
            position_status = str(
                (position or {}).get("status")
                or (position or {}).get("state")
                or ""
            ).casefold()
            has_open_position = position is not None and position_status not in {
                "closed",
                "settled",
                "cancelled",
                "canceled",
            }
            has_pending_order = order is not None and order_status not in {
                "filled",
                "closed",
                "expired",
                "rejected",
                "cancelled",
                "canceled",
            }
            if terminal:
                execution_state = (
                    "closed"
                    if item.get("closure_reason")
                    else str(item.get("status") or "closed")
                )
            elif has_open_position:
                execution_state = "position_open"
            elif has_pending_order or str(item.get("status")) == "submitted":
                execution_state = "entry_pending"
            else:
                execution_state = str(item.get("status") or "observed")

            leverage = _optional_decimal(
                (position or {}).get("leverage") or item.get("leverage")
            )
            notional = _optional_decimal(
                item.get("reserved_notional")
                or (position or {}).get("notional")
                or (position or {}).get("positionValue")
            )
            margin = (
                None
                if notional is None or leverage is None or leverage <= 0
                else notional / leverage
            )
            arm = arms.get(
                pair,
                {
                    "symbol": pair,
                    "pair": pair,
                    "enabled": False,
                    "armed_after": None,
                    "skip_current": True,
                },
            )
            can_force_close = bool(
                not terminal
                and str(item.get("execution_mode") or "") == config.mode.value
                and (
                    has_open_position
                    or has_pending_order
                    or stored_order_id
                    or stored_client_id
                    or stored_position_id
                )
            )
            card = dict(item)
            card.update(
                {
                    "symbol": pair,
                    "take_profit": item.get("tp"),
                    "stop_loss": item.get("sl"),
                    "terminal_expires_at": (
                        None if deadline is None else deadline.isoformat()
                    ),
                    "expires_at": None if deadline is None else deadline.isoformat(),
                    "remaining_seconds": remaining,
                    "is_terminal": terminal,
                    "closure_reason": item.get("closure_reason"),
                    "closed_at": item.get("closed_at"),
                    "close_price": item.get("close_price"),
                    "realized_pnl": item.get("realized_pnl"),
                    "execution_state": execution_state,
                    "copy_arm": arm,
                    "order": order,
                    "position": position,
                    "can_force_close": can_force_close,
                    "execution": {
                        "mode": item.get("execution_mode"),
                        "state": execution_state,
                        "pnl_basis": (
                            "net_after_trading_fees"
                            if str(
                                item.get("execution_mode")
                                or config.mode.value
                            )
                            == TradingMode.PAPER.value
                            else "gross_before_fees_and_funding"
                        ),
                        "client_order_id": item.get("client_order_id"),
                        "exchange_order_id": item.get("exchange_order_id"),
                        "position_id": item.get("position_id"),
                        "notional_usdt": _decimal_text(notional),
                        "margin_usdt": _decimal_text(margin),
                        "leverage": (
                            None if leverage is None else int(leverage)
                        ),
                        "margin_mode": (
                            (position or {}).get("margin_mode")
                            or (position or {}).get("marginType")
                            or item.get("margin_mode")
                        ),
                        "order": order,
                        "position": position,
                    },
                    "provider": {
                        "state": item.get("provider_state"),
                        "checked_at": item.get("provider_checked_at"),
                        "entry_price": item.get("provider_entry_price"),
                        "exit_price": item.get("provider_exit_price"),
                        "result_points": item.get("provider_result_points"),
                    },
                }
            )
            cards.append(card)
        return cards

    # Stable concise alias used by API and test clients.
    signal_cards = copy_signal_cards

    def set_copy_arm(self, symbol: str, enabled: bool) -> dict[str, Any]:
        """Arm only the next CryptET signal for a pair.

        The current provider link is captured as a baseline before the trusted
        server timestamp is stored.  If CryptET is temporarily unreachable, the
        latest locally observed ID plus the timestamp still fails closed.
        """

        pair = _item_pair({"symbol": symbol})
        if pair not in self.get_config().pairs:
            raise TerminalServiceError("Эта пара отсутствует в настройках терминала")
        baseline_source_id: str | None = None
        discovery_problem: str | None = None
        if enabled:
            try:
                session = self._get_premium_session()
                client = CryptETClient()
                if session is not None:
                    home = session.get_html(f"{DEFAULT_BASE_URL}/ru/")
                    references = parse_signal_references_html(home)
                    with self._lock:
                        self._source_premium = True
                else:
                    references = client.discover_references(limit=50)
                matches = [
                    reference
                    for reference in references
                    if _reference_pair(reference) == pair
                ]
                if matches:
                    matches.sort(
                        key=lambda item: (
                            item.published_at or datetime.min.replace(tzinfo=UTC),
                            item.source_id,
                        )
                    )
                    baseline_source_id = matches[-1].source_id
            except (
                CryptETError,
                CryptETAuthError,
                CryptETRequestError,
                CredentialStoreError,
            ) as error:
                discovery_problem = str(error)
            if discovery_problem:
                raise TerminalServiceError(
                    "Не удалось зафиксировать текущий сигнал CryptET; "
                    "монета не включена, чтобы не скопировать старую сделку"
                )
            if baseline_source_id is None:
                history = self.audit_store.list_signals_for_pair(pair, 1)
                if history:
                    baseline_source_id = str(history[0].get("source_id") or "") or None
            if baseline_source_id is None:
                raise TerminalServiceError(
                    "CryptET не вернул текущий сигнал этой пары; "
                    "копирование безопасно не включено"
                )

        arm = self.audit_store.set_copy_arm(
            pair,
            enabled=bool(enabled),
            armed_after=utc_now().isoformat(),
            baseline_source_id=baseline_source_id,
        )
        with self._lock:
            self._control_generation += 1
        self.audit_store.add_event(
            "info",
            "copy_arm",
            (
                f"{pair}: ожидается только следующий сигнал"
                if enabled
                else f"{pair}: копирование отключено"
            ),
            {
                "symbol": pair,
                "enabled": bool(enabled),
                "baseline_source_id": baseline_source_id,
                "baseline_warning": bool(discovery_problem),
            },
        )
        return arm

    def force_close_signal(
        self, source_id: str, confirmation: str | None = None
    ) -> dict[str, Any]:
        """Idempotently terminate only resources linked to one copied signal."""

        identifier = str(source_id).strip()
        if not identifier or len(identifier) > 4096:
            raise TerminalServiceError("Некорректный идентификатор сигнала")
        config = self.get_config()
        if config.mode is TradingMode.LIVE and confirmation != "LIVE":
            raise TerminalServiceError(
                "Для принудительного закрытия Live-позиции введите LIVE"
            )
        item = self.audit_store.get_signal(identifier)
        if item is None:
            raise TerminalServiceError("Сигнал не найден")
        if _signal_is_terminal(item):
            return self._signal_card_by_source(identifier)
        if str(item.get("execution_mode") or "") != config.mode.value:
            raise TerminalServiceError(
                "У сигнала нет позиции или заявки в текущем режиме"
            )
        if str(item.get("status") or "") not in {
            "submitted",
            "submitting",
            "uncertain",
        }:
            raise TerminalServiceError(
                "По этому сигналу нет активной скопированной позиции или заявки"
            )

        self._settle_copied_signal(item, config, "operator")
        current = self.audit_store.get_signal(identifier)
        if current is None or not _signal_is_terminal(current):
            raise TerminalServiceError(
                "Не удалось подтвердить закрытие связанной позиции или заявки"
            )
        return self._signal_card_by_source(identifier)

    def _signal_card_by_source(self, source_id: str) -> dict[str, Any]:
        for card in self.copy_signal_cards(500):
            if str(card.get("source_id") or "") == source_id:
                return card
        item = self.audit_store.get_signal(source_id)
        if item is None:
            raise TerminalServiceError("Сигнал не найден")
        return item

    def positions(self) -> list[dict[str, Any]]:
        config = self.get_config()
        if config.mode is TradingMode.PAPER:
            return [
                position.to_dict()
                for position in self.paper.snapshot().positions
                if position.status is PositionStatus.OPEN
            ]
        with self._lock:
            return [
                _position_read_model(item)
                for item in self._positions_cache
                if _is_open_bingx_position(item)
            ]

    def orders(self) -> list[dict[str, Any]]:
        config = self.get_config()
        if config.mode is TradingMode.PAPER:
            paper_orders = [order.to_dict() for order in self.paper.snapshot().orders]
            with self._lock:
                return paper_orders + list(self._paper_spot_orders)
        with self._lock:
            return [
                _order_read_model(item, market=_item_market(item))
                for item in (*self._orders_cache, *self._spot_orders_cache)
            ]

    def balances(self) -> list[dict[str, Any]]:
        config = self.get_config()
        if config.mode is TradingMode.PAPER:
            snapshot = self.paper.snapshot()
            used_margin = sum(
                (
                    position.notional / Decimal(position.leverage)
                    for position in snapshot.positions
                    if position.status is PositionStatus.OPEN
                ),
                Decimal("0"),
            )
            return [
                {
                    "asset": "USDT",
                    "balance": str(snapshot.balance),
                    "equity": str(snapshot.equity),
                    "unrealizedProfit": str(snapshot.unrealized_pnl),
                    "availableMargin": str(
                        max(Decimal("0"), snapshot.equity - used_margin)
                    ),
                    "usedMargin": str(used_margin),
                    "mode": "paper",
                }
            ]
        try:
            return self._exchange_client().list_futures_balances()
        except BingXError as error:
            raise TerminalServiceError(str(error)) from None

    def account_summary(self) -> dict[str, Any]:
        """Return a conservative USDT account summary for the global header.

        ``total_equity`` is only reported when all account families needed for
        the total are available.  BingX does not expose a midnight equity
        snapshot through the endpoints used here, so Live/VST daily percentage
        is deliberately ``None`` rather than an invented approximation.
        """

        config = self.get_config()
        as_of = _now_iso()
        if config.mode is TradingMode.PAPER:
            snapshot = self.paper.snapshot()
            used_margin = sum(
                (
                    position.notional / Decimal(position.leverage)
                    for position in snapshot.positions
                    if position.status is PositionStatus.OPEN
                ),
                Decimal("0"),
            )
            change = snapshot.equity - snapshot.initial_balance
            change_percent = (
                change / snapshot.initial_balance * Decimal("100")
                if snapshot.initial_balance > 0
                else None
            )
            return {
                "as_of": as_of,
                "mode": config.mode.value,
                "currency": "USDT",
                "spot": {
                    "balance": None,
                    "equity": None,
                    "available": None,
                    "unrealized_pnl": None,
                    "used_margin": None,
                    "source": None,
                },
                "futures": {
                    "balance": _decimal_text(snapshot.balance),
                    "equity": _decimal_text(snapshot.equity),
                    "available": _decimal_text(
                        max(Decimal("0"), snapshot.equity - used_margin)
                    ),
                    "unrealized_pnl": _decimal_text(snapshot.unrealized_pnl),
                    "used_margin": _decimal_text(used_margin),
                    "realized_pnl": _decimal_text(snapshot.realized_pnl),
                    "fees_paid": _decimal_text(snapshot.fees_paid),
                    "source": "paper_broker",
                },
                "total_equity": _decimal_text(snapshot.equity),
                "today_change_percent": _decimal_text(change_percent),
                "today_change_amount": _decimal_text(change),
                # The Paper account is persisted across launches.  Calling
                # this a daily or per-session return would be misleading
                # without an exchange-style midnight equity snapshot.
                "today_change_basis": "paper_account_start",
                "partial": True,
            }

        empty_account = {
            "balance": None,
            "equity": None,
            "available": None,
            "unrealized_pnl": None,
            "used_margin": None,
            "source": None,
        }
        try:
            client = self._exchange_client()
        except TerminalServiceError:
            return {
                "as_of": as_of,
                "mode": config.mode.value,
                "currency": "USDT",
                "spot": dict(empty_account),
                "futures": dict(empty_account),
                "total_equity": None,
                "today_change_percent": None,
                "today_change_basis": None,
                "partial": True,
            }

        overview: list[dict[str, Any]] = []
        try:
            overview = client.list_account_asset_overview()
        except (BingXError, ValueError, AttributeError):
            # Older VST gateways may not implement the cross-account overview.
            overview = []

        spot_overview = next(
            (
                item
                for item in overview
                if re.sub(
                    r"[^a-z0-9]",
                    "",
                    str(item.get("accountType") or "").casefold(),
                )
                in {"spot", "sopt"}
            ),
            None,
        )
        futures_overview = next(
            (
                item
                for item in overview
                if re.sub(
                    r"[^a-z0-9]",
                    "",
                    str(item.get("accountType") or "").casefold(),
                )
                in {"usdtmperp", "usdtperp", "perpetual", "swap"}
            ),
            None,
        )
        spot_equity = (
            _first_decimal(spot_overview, "usdtBalance", "balance")
            if spot_overview is not None
            else None
        )
        spot_balance = None
        spot_available = None
        try:
            spot_assets = client.list_spot_balances()
        except (BingXError, ValueError, AttributeError):
            spot_assets = []
        spot_usdt = next(
            (
                item
                for item in spot_assets
                if str(item.get("asset") or "").upper() == "USDT"
            ),
            None,
        )
        if spot_usdt is not None:
            free = _first_decimal(spot_usdt, "free", "available")
            locked = _first_decimal(spot_usdt, "locked")
            spot_available = free
            if free is not None and locked is not None:
                spot_balance = free + locked
            elif free is not None:
                spot_balance = free

        futures_rows: list[dict[str, Any]] = []
        try:
            futures_rows = client.list_futures_balances()
        except (BingXError, ValueError, AttributeError):
            futures_rows = []
        futures_row = next(
            (
                item
                for item in futures_rows
                if str(item.get("asset") or "").upper() == "USDT"
            ),
            futures_rows[0] if futures_rows else None,
        )
        futures_balance = (
            _first_decimal(futures_row, "balance", "walletBalance")
            if futures_row is not None
            else None
        )
        futures_unrealized = (
            _first_decimal(
                futures_row,
                "unrealizedProfit",
                "unrealizedPnl",
                "unrealizedPNL",
            )
            if futures_row is not None
            else None
        )
        futures_equity = (
            _first_decimal(futures_row, "equity")
            if futures_row is not None
            else None
        )
        if (
            futures_equity is None
            and futures_balance is not None
            and futures_unrealized is not None
        ):
            futures_equity = futures_balance + futures_unrealized
        if futures_equity is None and futures_overview is not None:
            futures_equity = _first_decimal(
                futures_overview, "usdtBalance", "balance"
            )
        futures_available = (
            _first_decimal(futures_row, "availableMargin", "availableBalance")
            if futures_row is not None
            else None
        )
        futures_used = (
            _first_decimal(futures_row, "usedMargin")
            if futures_row is not None
            else None
        )
        if (
            futures_used is None
            and futures_equity is not None
            and futures_available is not None
        ):
            futures_used = max(Decimal("0"), futures_equity - futures_available)

        total_equity = (
            spot_equity + futures_equity
            if spot_equity is not None and futures_equity is not None
            else None
        )
        return {
            "as_of": as_of,
            "mode": config.mode.value,
            "currency": "USDT",
            "spot": {
                "balance": _decimal_text(spot_balance),
                "equity": _decimal_text(spot_equity),
                "available": _decimal_text(spot_available),
                "unrealized_pnl": None,
                "used_margin": None,
                "source": (
                    "bingx_account_overview"
                    if spot_equity is not None
                    else (
                        "bingx_spot_balance"
                        if spot_balance is not None
                        else None
                    )
                ),
            },
            "futures": {
                "balance": _decimal_text(futures_balance),
                "equity": _decimal_text(futures_equity),
                "available": _decimal_text(futures_available),
                "unrealized_pnl": _decimal_text(futures_unrealized),
                "used_margin": _decimal_text(futures_used),
                "source": (
                    "bingx_futures_balance"
                    if futures_row is not None
                    else (
                        "bingx_account_overview"
                        if futures_equity is not None
                        else None
                    )
                ),
            },
            "total_equity": _decimal_text(total_equity),
            "today_change_percent": None,
            "today_change_basis": None,
            "partial": total_equity is None,
        }

    def trading_costs(self, symbol: str, market: str) -> dict[str, Any]:
        """Return account-specific maker/taker rates when they are available.

        Paper mode reports the exact simulated fee used by the matching engine,
        so the ticket forecast and the persisted cash ledger cannot disagree.
        """

        pair = _item_pair({"symbol": symbol})
        if (
            not 5 <= len(pair) <= 20
            or not pair.isalnum()
            or not pair.endswith("USDT")
        ):
            raise TerminalServiceError("Некорректная торговая пара")
        market_name = str(market).strip().casefold()
        if market_name not in {"futures", "spot"}:
            raise TerminalServiceError("Рынок должен быть futures или spot")
        config = self.get_config()
        empty = {
            "symbol": pair,
            "market": market_name,
            "maker_rate": None,
            "taker_rate": None,
            "source": "unavailable",
            "account_specific": False,
            "mode": config.mode.value,
        }
        if config.mode is TradingMode.PAPER:
            simulated_rate = self.paper.fee_bps / Decimal("10000")
            return {
                **empty,
                "maker_rate": _decimal_text(simulated_rate),
                "taker_rate": _decimal_text(simulated_rate),
                "source": "paper_broker",
            }
        try:
            client = self._exchange_client()
            rates = (
                client.get_futures_commission_rate()
                if market_name == "futures"
                else client.get_spot_commission_rate(pair)
            )
        except (TerminalServiceError, BingXError, ValueError, AttributeError):
            return empty
        return {
            **empty,
            "maker_rate": rates.get("maker_rate"),
            "taker_rate": rates.get("taker_rate"),
            "source": rates.get("source") or "bingx-account",
            "account_specific": True,
        }

    def _copy_signal_eligible(self, signal: Signal) -> bool:
        arm = self.audit_store.get_copy_arm(signal.pair)
        if arm is None or not arm.get("enabled"):
            return False
        baseline = str(arm.get("baseline_source_id") or "")
        if baseline and _canonical_signal_identity(
            baseline
        ) == _canonical_signal_identity(signal.source_id):
            return False
        try:
            armed_after = datetime.fromisoformat(str(arm.get("armed_after") or ""))
        except ValueError:
            return False
        if armed_after.tzinfo is None:
            armed_after = armed_after.replace(tzinfo=UTC)
        return signal.valid_from > armed_after.astimezone(UTC)

    # --- automation -----------------------------------------------------

    def start_automation(self, confirmation: str | None = None) -> None:
        config = self.get_config()
        with self._lock:
            control_generation = self._control_generation
        if config.mode is TradingMode.LIVE and confirmation != "LIVE":
            raise TerminalServiceError("Для Live-режима введите LIVE")
        # Premium обязателен только для Live.  В Paper и VST терминал работает
        # по публичному источнику CryptET (RSS + открытые страницы сигналов):
        # ``_poll_source`` сам выбирает публичный путь, когда сессии Premium нет.
        # Это позволяет обкатать копирование на бесплатных сигналах без подписки,
        # не ослабляя требования к реальным деньгам.
        premium_configured = self._has_credentials(self.cryptet_credentials)
        if config.mode is TradingMode.LIVE and not premium_configured:
            raise TerminalServiceError(
                "Для Live-режима сначала сохраните учётную запись CryptET Premium"
            )
        premium_authenticated = False
        if config.mode is TradingMode.LIVE:
            # Merely having credentials in Keychain is not evidence that they
            # are valid.  Authenticate a fresh in-memory session before arming
            # any path that can place a real order.
            try:
                self.validate_cryptet_credentials()
            except TerminalServiceError as error:
                self._fail_closed_live_source(error)
                with self._lock:
                    self._source_state = "error"
                    self._source_error = str(error)
                raise TerminalServiceError(
                    f"Не удалось проверить вход в CryptET Premium: {error}"
                ) from None
            premium_authenticated = True
        if config.mode is not TradingMode.PAPER and not self._has_credentials(
            self._bingx_store(config.mode)
        ):
            raise TerminalServiceError("Сначала сохраните API-ключ BingX")
        if config.mode is not TradingMode.PAPER:
            # Read-only permission validation also rejects keys that can withdraw.
            self.validate_bingx_credentials()
        with self._trade_lock:
            with self._lock:
                if (
                    self._control_generation != control_generation
                    or self.config != config
                ):
                    raise TerminalServiceError(
                        "Состояние терминала изменилось во время проверки; повторите запуск"
                    )
                self._kill_switch = False
                self._automation_enabled = True
        # Do not call configured credentials a verified Premium source.  Outside
        # Live authentication is intentionally deferred until the first poll.
        if premium_authenticated:
            source_label = "аутентифицированная сессия CryptET"
        elif premium_configured:
            source_label = (
                "учётная запись CryptET настроена; вход проверится при опросе"
            )
        else:
            source_label = "публичный источник CryptET"
        self.audit_store.add_event(
            "warning" if config.mode is TradingMode.LIVE else "info",
            "automation",
            f"Автоторговля включена ({config.mode.value}, {source_label})",
        )

    def stop_automation(self) -> None:
        with self._lock:
            self._automation_enabled = False
            self._control_generation += 1
        # Do not report the stop complete while an already-authorized mutation is
        # still in flight.  The in-flight order is not cancelled by a normal stop.
        with self._trade_lock:
            pass
        self.audit_store.add_event("info", "automation", "Автоторговля выключена")

    def kill_switch(
        self,
        *,
        cancel_orders: bool,
        close_positions: bool,
        confirmation: str | None = None,
    ) -> dict[str, Any]:
        config = self.get_config()
        if config.mode is TradingMode.LIVE and confirmation != "LIVE":
            raise TerminalServiceError("Для Live kill switch введите LIVE")
        with self._lock:
            self._automation_enabled = False
            self._kill_switch = True
            self._control_generation += 1

        result: dict[str, Any] = {"cancelled": 0, "closed": 0}
        failures: list[str] = []
        with self._trade_lock:
            with self._lock:
                self._automation_enabled = False
                self._kill_switch = True
            if self.get_config() != config:
                raise TerminalServiceError(
                    "Режим изменился до выполнения kill switch; повторите команду"
                )
            if config.mode is TradingMode.PAPER:
                snapshot = self.paper.snapshot()
                if cancel_orders:
                    for order in snapshot.orders:
                        if order.status.value == "new":
                            try:
                                self.paper.cancel_order(
                                    order.id, reason="kill_switch"
                                )
                                result["cancelled"] += 1
                            except PaperBrokerError:
                                failures.append("paper order")
                    with self._lock:
                        paper_spot_changed = False
                        paper_spot_before = [
                            dict(order) for order in self._paper_spot_orders
                        ]
                        for order in self._paper_spot_orders:
                            if str(order.get("status") or "").casefold() in {
                                "new",
                                "pending",
                                "partially_filled",
                            }:
                                order["status"] = "canceled"
                                order["updated_at"] = _now_iso()
                                result["cancelled"] += 1
                                paper_spot_changed = True
                        if paper_spot_changed:
                            try:
                                self._persist_paper_spot_orders_locked()
                            except TerminalServiceError:
                                self._paper_spot_orders = paper_spot_before
                                failures.append("paper spot persistence")
                if close_positions:
                    for position in snapshot.positions:
                        if position.status is PositionStatus.OPEN:
                            try:
                                self.paper.close_position(
                                    position.id, reason="kill_switch"
                                )
                                result["closed"] += 1
                            except PaperBrokerError:
                                failures.append("paper position")
            else:
                try:
                    client = self._exchange_client()
                except TerminalServiceError:
                    client = None
                    failures.append("BingX connection")
                if client is not None and cancel_orders:
                    for market_name in ("futures", "spot"):
                        try:
                            cancelled = client.cancel_all_orders(
                                market=market_name
                            )
                            succeeded, failed = _cancel_result_counts(cancelled)
                            result["cancelled"] += succeeded
                            failures.extend(
                                [f"BingX {market_name} order"] * failed
                            )
                        except (BingXError, ValueError):
                            failures.append(f"BingX {market_name} cancellation")
                        else:
                            try:
                                remaining_orders = client.list_open_orders(
                                    market=market_name
                                )
                            except (BingXError, ValueError, AttributeError):
                                failures.append(
                                    f"BingX {market_name} order verification"
                                )
                            else:
                                if remaining_orders:
                                    failures.append(
                                        f"BingX {market_name} orders remain open"
                                    )
                if client is not None and close_positions:
                    try:
                        positions = [
                            item
                            for item in client.list_positions()
                            if _is_open_bingx_position(item)
                        ]
                    except BingXError:
                        positions = []
                        failures.append("BingX position query")
                    hedge_mode: bool | None = None
                    if positions:
                        try:
                            hedge_mode = bool(client.query_position_mode())
                        except BingXError:
                            failures.append("BingX position mode")
                    for position in positions:
                        try:
                            client.close_position(position, hedge_mode=hedge_mode)
                            result["closed"] += 1
                        except (BingXError, ValueError):
                            failures.append("BingX position")
                    if positions:
                        try:
                            remaining_positions = [
                                item
                                for item in client.list_positions()
                                if _is_open_bingx_position(item)
                            ]
                        except (BingXError, ValueError, AttributeError):
                            failures.append("BingX position verification")
                        else:
                            if remaining_positions:
                                failures.append(
                                    "BingX positions remain open"
                                )
        if not failures and cancel_orders and close_positions:
            for item in self._outstanding_for_mode(config.mode.value):
                if not self._settle_copied_signal(
                    item, config, "operator"
                ):
                    failures.append("copied signal confirmation")
            for item in self.audit_store.list_manual_order_intents(
                ("submitting", "uncertain")
            ):
                if item.get("execution_mode") == config.mode.value:
                    self.audit_store.update_manual_order_intent(
                        str(item.get("intent_id") or ""), "terminated"
                    )
            with self._lock:
                self._manual_reservations = {
                    key: item
                    for key, item in self._manual_reservations.items()
                    if item.get("execution_mode") != config.mode.value
                }
        self.audit_store.add_event(
            "error" if failures else "warning",
            "kill_switch",
            (
                "Аварийная остановка выполнена частично"
                if failures
                else "Аварийная остановка выполнена"
            ),
            {
                **result,
                "close_positions": close_positions,
                "failed_operations": len(failures),
            },
        )
        if failures:
            raise TerminalServiceError(
                "Kill switch выполнен частично; проверьте ордера и позиции BingX"
            )
        return result

    # --- trading and polling -------------------------------------------

    def poll_once(self) -> None:
        with self._poll_lock:
            config = self.get_config()
            self._refresh_market_state(config)
            self._reconcile_copied_signal_lifecycles(config)
            self._enforce_deadlines(config)
            self._poll_source(config)
            self._refresh_market_state(config)
            self._reconcile_copied_signal_lifecycles(config)
            self._enforce_deadlines(config)

    def _get_premium_session(self) -> CryptETPremiumSession | None:
        if not self._has_credentials(self.cryptet_credentials):
            return None
        with self._lock:
            if self._premium_session is not None:
                return self._premium_session
        login, password = self.cryptet_credentials.get_credentials()
        session = CryptETPremiumSession(login, password)
        session.authenticate()
        with self._lock:
            self._premium_session = session
        return session

    def _fail_closed_live_source(self, error: Exception) -> None:
        """Disarm new Live orders after an authenticated-source failure."""

        with self._lock:
            was_enabled = self._automation_enabled
            self._automation_enabled = False
            self._premium_session = None
            self._source_premium = None
            # Invalidate an in-progress start even when automation has not yet
            # reached its final armed state.
            self._control_generation += 1
        if was_enabled:
            self.audit_store.add_event(
                "error",
                "automation",
                (
                    "Автоторговля Live выключена: аутентифицированный "
                    "источник CryptET недоступен"
                ),
                {"reason": str(error)},
            )

    def _poll_source(self, config: AppConfig) -> None:
        client = CryptETClient()
        session: CryptETPremiumSession | None = None
        source_error: Exception | None = None
        try:
            session = self._get_premium_session()
        except (
            CryptETError,
            CryptETAuthError,
            CryptETRequestError,
            CredentialStoreError,
        ) as error:
            source_error = error
            if isinstance(error, CryptETAuthError):
                with self._lock:
                    self._source_premium = None
                    self._premium_session = None
            if config.mode is TradingMode.LIVE:
                self._fail_closed_live_source(error)

        # Public discovery is useful for Paper/VST, but is not an acceptable
        # substitute for the paid, authenticated source when real funds are in
        # scope.  A missing or failed Live session therefore yields no new
        # references at all.
        if config.mode is TradingMode.LIVE and session is None:
            source_error = source_error or CryptETAuthError(
                "Аутентифицированная сессия CryptET Premium недоступна"
            )
            self._fail_closed_live_source(source_error)
        else:
            try:
                if session is None:
                    references = client.discover_references(limit=50)
                else:
                    home = session.get_html(f"{DEFAULT_BASE_URL}/ru/")
                    references = parse_signal_references_html(home)
                    with self._lock:
                        self._source_premium = True
                ordered_references = sorted(
                    references,
                    key=lambda item: (
                        item.published_at or datetime.min.replace(tzinfo=UTC),
                        item.source_id,
                    ),
                )
                for reference in ordered_references:
                    if self.audit_store.has_signal(reference.source_id):
                        continue
                    self._process_reference(client, session, reference, config)
            except (
                CryptETError,
                CryptETAuthError,
                CryptETRequestError,
                CredentialStoreError,
            ) as error:
                source_error = source_error or error
                if config.mode is TradingMode.LIVE:
                    self._fail_closed_live_source(error)
                    if isinstance(
                        error, (CryptETAuthError, CryptETRequestError)
                    ):
                        # Public pages may still reduce exposure for already
                        # persisted orders, but are never used to discover a
                        # replacement Live signal.
                        session = None

        # Lifecycle reconciliation is independent from discovery.  A broken RSS
        # or changed home page must not suppress direct checks of already known
        # copied-signal URLs.  If a Live session is unavailable, the public
        # client may only re-check already persisted URLs; it cannot discover or
        # submit a new trade, and provider settlement can only reduce exposure.
        try:
            self._monitor_provider_states(client, session, config)
        except (
            CryptETError,
            CryptETAuthError,
            CryptETRequestError,
            CredentialStoreError,
        ) as error:
            source_error = source_error or error
            if config.mode is TradingMode.LIVE:
                self._fail_closed_live_source(error)
        with self._lock:
            self._source_state = "error" if source_error else "online"
            self._source_last_poll = _now_iso()
            self._source_error = None if source_error is None else str(source_error)
            if session is None and not self._has_credentials(self.cryptet_credentials):
                self._source_premium = False
        if source_error is not None:
            self._log_once(
                "source",
                str(source_error),
                (
                    "Источник CryptET недоступен; новые Live-заявки выключены"
                    if config.mode is TradingMode.LIVE
                    else "Источник CryptET частично недоступен"
                ),
            )

    def _process_reference(
        self,
        public_client: CryptETClient,
        session: CryptETPremiumSession | None,
        reference: SignalReference,
        config: AppConfig,
    ) -> None:
        try:
            if session is None:
                signal = public_client.fetch_signal(reference.url)
            else:
                html = session.get_html(reference.url)
                if session.is_delayed_page(html):
                    raise CryptETParseError("Premium-сигнал пока скрыт сайтом")
                signal = parse_signal_html(html, source_url=reference.url)
                with self._lock:
                    self._source_premium = True
        except (CryptETError, CryptETAuthError, CryptETRequestError) as error:
            if config.mode is TradingMode.LIVE and isinstance(
                error, (CryptETAuthError, CryptETRequestError)
            ):
                raise
            notice = (reference.source_id, type(error).__name__)
            if notice not in self._failure_notices:
                self._failure_notices.add(notice)
                self.audit_store.add_event(
                    "warning",
                    "signal_pending",
                    "Сигнал обнаружен, детали пока недоступны",
                    {"source_id": reference.source_id, "reason": str(error)},
                )
            return

        inserted = self.audit_store.add_signal(
            signal.source_id, signal.pair, signal.to_dict(), status="received"
        )
        if not inserted:
            return
        self.audit_store.add_event(
            "info",
            "signal",
            f"Получен сигнал {signal.pair} {signal.side.value}",
            {"source_id": signal.source_id},
        )
        with self._lock:
            enabled = self._automation_enabled and not self._kill_switch
        copy_eligible = self._copy_signal_eligible(signal)
        if enabled and copy_eligible:
            self._execute_signal(signal, config, require_copy_arm=True)
        elif copy_eligible:
            self.audit_store.update_signal_status(
                signal.source_id, "missed_automation_off"
            )
            self.audit_store.add_event(
                "warning",
                "signal_skipped",
                f"{signal.pair}: новый сигнал пропущен — мастер копирования выключен",
                {"source_id": signal.source_id},
            )
        else:
            arm = self.audit_store.get_copy_arm(signal.pair)
            status = "skipped_current" if arm and arm.get("enabled") else "observed"
            self.audit_store.update_signal_status(signal.source_id, status)

    def _execute_signal(
        self,
        signal: Signal,
        config: AppConfig,
        *,
        require_copy_arm: bool = False,
    ) -> None:
        external_order_attempted = False
        with self._lock:
            control_generation = self._control_generation
        try:
            pair_config = config.pairs.get(signal.pair)
            if pair_config is None or not pair_config.enabled:
                raise TerminalServiceError("Пара отключена")
            now = utc_now()
            stored_signal = self.audit_store.get_signal(signal.source_id)
            terminal_deadline = (
                _signal_terminal_deadline(stored_signal)
                if stored_signal is not None
                else None
            )
            if terminal_deadline is None:
                raise TerminalServiceError("Не удалось определить срок действия сигнала")
            age = (now - signal.valid_from).total_seconds()
            if age < -5 or age > config.risk.max_signal_age_seconds:
                raise TerminalServiceError("Сигнал устарел")
            if now >= terminal_deadline:
                raise TerminalServiceError("Четырёхчасовое окно сигнала закрыто")
            try:
                execution_signal = replace(signal, close_at=terminal_deadline)
            except ValueError as error:
                raise TerminalServiceError(
                    "Некорректный четырёхчасовой срок сигнала"
                ) from error

            notional = config.effective_order_usdt(signal.pair)
            leverage = config.effective_leverage(signal.pair)
            client = (
                None if config.mode is TradingMode.PAPER else self._exchange_client()
            )
            daily_pnl = self._daily_realized_pnl(config, client=client)
            if daily_pnl <= -config.risk.max_daily_loss_usdt:
                raise TerminalServiceError(
                    "Достигнут лимит дневного убытка "
                    f"({daily_pnl:.2f} USDT за UTC-сутки)"
                )
            reservations = self._active_reservations(now, config.mode.value)
            positions, open_orders = self._current_futures_state(config, client=client)
            occupied_pairs = {
                _item_pair(item) for item in (*positions, *open_orders, *reservations)
            }
            if signal.pair in occupied_pairs:
                raise TerminalServiceError(
                    "По паре уже есть позиция, ордер или активная резервация"
                )
            open_count, exposure = self._risk_usage(
                reservations, positions, open_orders, config
            )
            if open_count >= config.risk.max_open_positions:
                raise TerminalServiceError(
                    "Достигнут лимит позиций и ожидающих входов"
                )
            if exposure + notional > config.risk.max_total_exposure_usdt:
                raise TerminalServiceError("Превышен лимит общей экспозиции")

            mark = self.public_market.futures_mark_price(signal.pair)
            slippage = abs(mark - signal.entry) / signal.entry * Decimal("100")
            if slippage > config.risk.max_slippage_percent:
                raise TerminalServiceError(
                    f"Отклонение цены {slippage:.3f}% выше лимита"
                )

            client_order_id = (
                None
                if config.mode is TradingMode.PAPER
                else _source_client_id(signal.source_id)
            )
            with self._trade_lock:
                with self._lock:
                    trading_allowed = (
                        self._automation_enabled and not self._kill_switch
                    )
                if not trading_allowed:
                    raise TerminalServiceError(
                        "Автоторговля была остановлена до отправки ордера"
                    )
                if require_copy_arm and not self._copy_signal_eligible(signal):
                    raise TerminalServiceError(
                        "Копирование этой монеты было отключено до отправки ордера"
                    )
                if self.get_config() != config:
                    raise TerminalServiceError(
                        "Настройки изменились; сигнал не отправлен без повторной проверки"
                    )

                atomic_now = utc_now()
                atomic_reservations = self._active_reservations(
                    atomic_now, config.mode.value
                )
                atomic_positions, atomic_orders = self._current_futures_state(
                    config, client=client
                )
                atomic_occupied = {
                    _item_pair(item)
                    for item in (
                        *atomic_positions,
                        *atomic_orders,
                        *atomic_reservations,
                    )
                }
                if signal.pair in atomic_occupied:
                    raise TerminalServiceError(
                        "По паре уже есть позиция, ордер или активная резервация"
                    )
                atomic_count, atomic_exposure = self._risk_usage(
                    atomic_reservations,
                    atomic_positions,
                    atomic_orders,
                    config,
                )
                if atomic_count >= config.risk.max_open_positions:
                    raise TerminalServiceError(
                        "Достигнут лимит позиций и ожидающих входов"
                    )
                if (
                    atomic_exposure + notional
                    > config.risk.max_total_exposure_usdt
                ):
                    raise TerminalServiceError("Превышен лимит общей экспозиции")
                atomic_daily_pnl = self._daily_realized_pnl(
                    config, client=client
                )
                if atomic_daily_pnl <= -config.risk.max_daily_loss_usdt:
                    raise TerminalServiceError(
                        "Достигнут лимит дневного убытка"
                    )
                with self._lock:
                    if (
                        not self._automation_enabled
                        or self._kill_switch
                        or self._control_generation != control_generation
                    ):
                        raise TerminalServiceError(
                            "Автоторговля была остановлена до отправки ордера"
                        )
                if require_copy_arm and not self._copy_signal_eligible(signal):
                    raise TerminalServiceError(
                        "Копирование этой монеты было отключено до отправки ордера"
                    )

                # Reserve capacity before the external mutation.  If the process
                # stops immediately after placement, the deadline worker will
                # still know the deterministic client order identifier.
                self.audit_store.update_signal_execution(
                    signal.source_id,
                    reserved_notional=str(notional),
                    execution_mode=config.mode.value,
                    client_order_id=client_order_id,
                    leverage=leverage,
                    margin_mode=(
                        "isolated"
                        if config.mode is TradingMode.PAPER
                        else None
                    ),
                )
                self.audit_store.update_signal_status(signal.source_id, "submitting")

                execution_position_id: str | None = None
                execution_quantity: str | None = None
                execution_entry_price: str | None = None
                execution_opened_at: str | None = None
                execution_entry_filled_at: str | None = None
                if config.mode is TradingMode.PAPER:
                    order = self.paper.submit_signal(
                        execution_signal,
                        notional=notional,
                        leverage=leverage,
                        at=now,
                    )
                    self.paper.update_price(signal.pair, mark, at=now)
                    client_order_id = order.id
                    result: dict[str, Any] = {
                        "order_id": order.id,
                        "mode": "paper",
                    }
                    snapshot = self.paper.snapshot()
                    exact_orders = [
                        candidate
                        for candidate in snapshot.orders
                        if candidate.id == order.id
                        and candidate.signal_id == signal.source_id
                    ]
                    exact_positions = [
                        candidate
                        for candidate in snapshot.positions
                        if candidate.source_id == signal.source_id
                    ]
                    if len(exact_orders) == 1:
                        exact_order = exact_orders[0]
                        execution_quantity = str(exact_order.quantity)
                        execution_entry_price = (
                            None
                            if exact_order.filled_price is None
                            else str(exact_order.filled_price)
                        )
                        execution_entry_filled_at = (
                            None
                            if exact_order.filled_at is None
                            else exact_order.filled_at.isoformat()
                        )
                    if len(exact_positions) == 1:
                        exact_position = exact_positions[0]
                        execution_position_id = exact_position.id
                        execution_quantity = str(exact_position.quantity)
                        execution_entry_price = str(exact_position.entry_price)
                        execution_opened_at = (
                            exact_position.opened_at.isoformat()
                        )
                else:
                    assert client is not None
                    dual_mode = bool(client.query_position_mode())
                    position_side = (
                        signal.side.value.upper() if dual_mode else "BOTH"
                    )
                    if dual_mode:
                        client.set_leverage(signal.pair, leverage, side="LONG")
                        client.set_leverage(signal.pair, leverage, side="SHORT")
                    else:
                        client.set_leverage(signal.pair, leverage, side="BOTH")
                    side = "BUY" if signal.side is Side.LONG else "SELL"
                    # From this point a timeout or malformed response is
                    # ambiguous: BingX may already have accepted the order.
                    external_order_attempted = True
                    result = client.create_futures_order(
                        signal.pair,
                        side,
                        order_type="LIMIT",
                        price=str(signal.entry),
                        notional_usdt=str(notional),
                        client_order_id=client_order_id,
                        position_side=position_side,
                        take_profit=str(signal.tp),
                        stop_loss=str(signal.sl),
                        working_type="MARK_PRICE",
                    )
                    (
                        execution_opened_at,
                        execution_entry_filled_at,
                    ) = _live_entry_execution_times(result)

                self.audit_store.update_signal_execution(
                    signal.source_id,
                    reserved_notional=str(notional),
                    execution_mode=config.mode.value,
                    client_order_id=client_order_id,
                    exchange_order_id=_result_order_id(result),
                    position_id=(
                        execution_position_id
                        or _result_position_id(result)
                    ),
                    leverage=leverage,
                    margin_mode=(
                        "isolated"
                        if config.mode is TradingMode.PAPER
                        else None
                    ),
                    quantity=execution_quantity,
                    entry_fill_price=execution_entry_price,
                    opened_at=execution_opened_at,
                    entry_filled_at=execution_entry_filled_at,
                )
                self.audit_store.update_signal_status(signal.source_id, "submitted")
            self.audit_store.add_event(
                "warning" if config.mode is TradingMode.LIVE else "info",
                "order",
                f"Ордер {signal.pair} отправлен ({config.mode.value})",
                {"source_id": signal.source_id, "result": result},
            )
        except (
            TerminalServiceError,
            PaperBrokerError,
            PublicMarketError,
            BingXError,
            ValueError,
        ) as error:
            if external_order_attempted:
                self.audit_store.update_signal_status(
                    signal.source_id, "uncertain", str(error)
                )
                self.audit_store.add_event(
                    "error",
                    "order_uncertain",
                    f"Результат отправки {signal.pair} не подтверждён; резервация сохранена",
                    {"source_id": signal.source_id},
                )
            else:
                self.audit_store.update_signal_status(
                    signal.source_id, "rejected", str(error)
                )
                self.audit_store.add_event(
                    "warning",
                    "risk_reject",
                    f"Сигнал {signal.pair} не исполнен: {error}",
                    {"source_id": signal.source_id},
                )

    def _monitor_provider_states(
        self,
        public_client: CryptETClient,
        session: CryptETPremiumSession | None,
        config: AppConfig,
    ) -> None:
        """Re-read copied signal pages and reconcile terminal provider states."""

        for item in self._outstanding_for_mode(config.mode.value):
            source_id = str(item.get("source_id") or "")
            source_url = str(item.get("source_url") or source_id)
            if not source_url:
                self._log_once(
                    "provider_state",
                    f"missing-url:{source_id}",
                    "У копируемого сигнала отсутствует URL для проверки статуса",
                )
                continue
            try:
                if session is None:
                    lifecycle = public_client.fetch_signal_lifecycle(source_url)
                else:
                    html = session.get_html(source_url)
                    lifecycle = parse_signal_lifecycle_html(
                        html, source_url=source_url
                    )
            except CryptETAuthError:
                raise
            except (
                CryptETError,
                CryptETRequestError,
                ValueError,
            ) as error:
                if (
                    config.mode is TradingMode.LIVE
                    and session is not None
                    and isinstance(error, CryptETRequestError)
                ):
                    raise
                self._log_once(
                    "provider_state",
                    f"{source_id}:{type(error).__name__}:{error}",
                    "Не удалось подтвердить текущий статус сигнала CryptET",
                )
                continue

            expected_identities = {
                _canonical_signal_identity(value)
                for value in (
                    source_id,
                    item.get("source_url"),
                )
                if str(value or "").strip()
            }
            observed_identities = {
                _canonical_signal_identity(value)
                for value in (
                    lifecycle.source_id,
                    lifecycle.source_url,
                )
                if str(value or "").strip()
            }
            lifecycle_pair = (
                _item_pair({"symbol": lifecycle.pair})
                if lifecycle.pair
                else ""
            )
            persisted_pair = _item_pair(item)
            if (
                not expected_identities
                or not observed_identities
                or not observed_identities.issubset(expected_identities)
                or lifecycle_pair != persisted_pair
            ):
                self._log_once(
                    "provider_state",
                    (
                        f"identity-mismatch:{source_id}:"
                        f"{lifecycle.source_id}:{lifecycle_pair}"
                    ),
                    "CryptET вернул статус другого сигнала; торговое действие заблокировано",
                )
                continue

            self.audit_store.update_signal_provider_state(
                source_id,
                provider_state=lifecycle.state,
                checked_at=_now_iso(),
                entry_price=(
                    None
                    if lifecycle.entry_price is None
                    else str(lifecycle.entry_price)
                ),
                exit_price=(
                    None
                    if lifecycle.exit_price is None
                    else str(lifecycle.exit_price)
                ),
                result_points=(
                    None
                    if lifecycle.result_points is None
                    else str(lifecycle.result_points)
                ),
            )
            if lifecycle.state != "executed":
                if lifecycle.state == "unknown":
                    self._log_once(
                        "provider_state",
                        f"unknown:{source_id}",
                        "CryptET изменил разметку статуса; торговое действие не выполнено",
                    )
                continue
            self._settle_copied_signal(item, config, "executed")

    def _settle_copied_signal(
        self, item: dict[str, Any], config: AppConfig, provider_state: str
    ) -> bool:
        """Cancel/close only resources tied to one copied CryptET source ID."""

        source_id = str(item.get("source_id") or "")
        symbol = str(item.get("pair") or "")
        terminal_by_factor = {
            "executed": ("provider_executed", "provider_executed"),
            "signal_timeout": ("expired", "signal_timeout"),
            "operator": ("closed", "operator"),
        }
        terminal = terminal_by_factor.get(str(provider_state))
        if terminal is None:
            raise ValueError("unsupported copied-signal settlement factor")
        problems: list[str] = []
        close_price: str | None = None
        realized_pnl: str | None = None
        exit_filled_at: str | None = None
        with self._trade_lock:
            current = self.audit_store.get_signal(source_id)
            if current is None:
                return False
            if _signal_is_terminal(current):
                return True
            if str(current.get("execution_mode") or "") != config.mode.value:
                return False

            if config.mode is TradingMode.PAPER:
                snapshot = self.paper.snapshot()
                for order in snapshot.orders:
                    if (
                        order.signal_id == source_id
                        and order.status.value == "new"
                    ):
                        try:
                            self.paper.cancel_order(
                                order.id, reason=terminal[1]
                            )
                        except PaperBrokerError:
                            problems.append("paper entry cancellation")
                snapshot = self.paper.snapshot()
                for position in snapshot.positions:
                    if (
                        position.source_id == source_id
                        and position.status is PositionStatus.OPEN
                    ):
                        try:
                            self.paper.close_position(
                                position.id,
                                reason=terminal[1],
                            )
                            closed = next(
                                candidate
                                for candidate in self.paper.snapshot().positions
                                if candidate.id == position.id
                            )
                            close_price = (
                                None
                                if closed.close_price is None
                                else str(closed.close_price)
                            )
                            realized_pnl = str(closed.realized_pnl)
                            exit_filled_at = (
                                None
                                if closed.closed_at is None
                                else closed.closed_at.isoformat()
                            )
                        except PaperBrokerError:
                            problems.append("paper position close")
                exact_positions = [
                    position
                    for position in self.paper.snapshot().positions
                    if position.source_id == source_id
                    and position.status is PositionStatus.CLOSED
                ]
                if exact_positions:
                    closed = exact_positions[-1]
                    close_price = (
                        None
                        if closed.close_price is None
                        else str(closed.close_price)
                    )
                    realized_pnl = str(closed.realized_pnl)
                    exit_filled_at = (
                        None
                        if closed.closed_at is None
                        else closed.closed_at.isoformat()
                    )
            else:
                try:
                    client = self._exchange_client()
                except TerminalServiceError:
                    problems.append("BingX connection")
                else:
                    problems.extend(self._settle_bingx_signal(client, current))

            if problems:
                self._log_once(
                    "signal_settlement",
                    f"{source_id}:{provider_state}:{','.join(problems)}",
                    f"{symbol}: сопровождение сигнальной сделки не завершено",
                )
                return False
            if exit_filled_at is not None:
                self.audit_store.update_signal_execution(
                    source_id,
                    exit_filled_at=exit_filled_at,
                )
            transitioned = self.audit_store.transition_signal_terminal(
                source_id,
                status=terminal[0],
                closure_reason=terminal[1],
                closed_at=_now_iso(),
                close_price=close_price,
                realized_pnl=realized_pnl,
            )
            if not transitioned:
                latest = self.audit_store.get_signal(source_id)
                return bool(latest and _signal_is_terminal(latest))

        if provider_state == "executed":
            message = (
                f"{symbol}: CryptET — Исполнен; связанная заявка/позиция обработана"
            )
        elif provider_state == "signal_timeout":
            message = f"{symbol}: четырёхчасовой срок сигнала завершён"
        else:
            message = f"{symbol}: позиция/заявка принудительно закрыта пользователем"
        self.audit_store.add_event(
            "info",
            (
                "provider_settlement"
                if provider_state == "executed"
                else (
                    "deadline"
                    if provider_state == "signal_timeout"
                    else "position_close"
                )
            ),
            message,
            {
                "source_id": source_id,
                "factor": provider_state,
                "closure_reason": terminal[1],
            },
        )
        return True

    def _settle_bingx_signal(
        self, client: BingXClient, item: dict[str, Any]
    ) -> list[str]:
        symbol = str(item.get("pair") or "")
        source_id = str(item.get("source_id") or "")
        client_order_id = str(item.get("client_order_id") or "")
        exchange_order_id = str(item.get("exchange_order_id") or "")
        stored_position_id = str(item.get("position_id") or "")
        position_was_stored = bool(stored_position_id)
        position_linked_at = _aware_datetime(item.get("position_linked_at"))
        problems: list[str] = []
        with self._trade_lock:
            if client_order_id or exchange_order_id:
                try:
                    if client_order_id:
                        client.cancel_futures_order(
                            symbol, client_order_id=client_order_id
                        )
                    else:
                        client.cancel_futures_order(
                            symbol, order_id=exchange_order_id
                        )
                except (BingXError, ValueError):
                    pass

            order: dict[str, Any] | None = None
            order_status = ""
            order_identity_exact = False
            filled_quantity: Decimal | None = None
            query_order = getattr(client, "query_futures_order", None)
            if not (client_order_id or exchange_order_id):
                problems.append("copied entry order id is unavailable")
            elif not callable(query_order):
                problems.append("cannot query exact entry order")
            else:
                try:
                    if client_order_id:
                        order = query_order(
                            symbol, client_order_id=client_order_id
                        )
                    else:
                        order = query_order(
                            symbol, order_id=exchange_order_id
                        )
                except (BingXError, ValueError, AttributeError):
                    problems.append("cannot verify exact entry order")
                else:
                    raw_order_id = _result_order_id(order)
                    raw_client_order_id = _item_client_order_id(order)
                    order_identity_exact = not (
                        (
                            exchange_order_id
                            and raw_order_id
                            and raw_order_id != exchange_order_id
                        )
                        or (
                            client_order_id
                            and raw_client_order_id
                            and raw_client_order_id.casefold()
                            != client_order_id.casefold()
                        )
                    )
                    if not order_identity_exact:
                        problems.append("exact entry order identity mismatch")
                    order_status = _normalized_order_status(
                        order.get("status")
                    )
                    filled_quantity = _first_decimal(
                        order,
                        "executedQty",
                        "cumQty",
                        "filledQty",
                        "filled_quantity",
                    )
                    confirmed_order_id = (
                        exchange_order_id or _result_order_id(order) or ""
                    )
                    if (
                        order_identity_exact
                        and confirmed_order_id
                        and confirmed_order_id != exchange_order_id
                    ):
                        exchange_order_id = confirmed_order_id
                        self.audit_store.update_signal_execution(
                            source_id,
                            exchange_order_id=confirmed_order_id,
                        )
                    exact_position_id = _result_position_id(order)
                    if order_identity_exact and exact_position_id:
                        if (
                            stored_position_id
                            and exact_position_id != stored_position_id
                        ):
                            problems.append(
                                "exact entry order position identity mismatch"
                            )
                            order_identity_exact = False
                        else:
                            stored_position_id = exact_position_id
                            self.audit_store.update_signal_execution(
                                source_id,
                                position_id=exact_position_id,
                            )
                            if not position_was_stored:
                                position_linked_at = utc_now()

            exact_fills: list[dict[str, Any]] | None = None
            if (
                order is not None
                and order_identity_exact
                and (
                    not stored_position_id
                    or not item.get("opened_at")
                    or not item.get("entry_filled_at")
                )
                and exchange_order_id
            ):
                list_fills = getattr(client, "list_futures_fills", None)
                received = _aware_datetime(item.get("received_at")) or utc_now()
                if callable(list_fills):
                    try:
                        fills, fills_complete = _futures_fills_window(
                            client,
                            symbol,
                            start_ts=int(
                                (received - timedelta(minutes=5)).timestamp()
                                * 1000
                            ),
                            end_ts=int(utc_now().timestamp() * 1000),
                            order_id=exchange_order_id,
                        )
                    except (BingXError, ValueError, AttributeError):
                        exact_fills = None
                    else:
                        matched_fills = [
                            fill
                            for fill in fills
                            if isinstance(fill, dict)
                            and _matches_exact_order_ids(
                                fill,
                                exchange_order_id=exchange_order_id,
                                client_order_id=client_order_id,
                            )
                            and (
                                not stored_position_id
                                or not _item_position_id(fill)
                                or _item_position_id(fill)
                                == stored_position_id
                            )
                        ]
                        exact_fills = matched_fills if fills_complete else None
                        fill_position_ids = {
                            str(_item_position_id(fill))
                            for fill in matched_fills
                            if _item_position_id(fill)
                        }
                        if len(fill_position_ids) == 1:
                            stored_position_id = fill_position_ids.pop()
                            self.audit_store.update_signal_execution(
                                source_id,
                                position_id=stored_position_id,
                            )
                            if not position_was_stored:
                                position_linked_at = utc_now()
                        elif len(fill_position_ids) > 1:
                            problems.append(
                                "entry fills reference multiple positions"
                            )

            if order is not None and order_identity_exact:
                opened_at, entry_filled_at = _live_entry_execution_times(
                    order, exact_fills or []
                )
                self.audit_store.update_signal_execution(
                    source_id,
                    quantity=_decimal_text(
                        None
                        if filled_quantity is None
                        else abs(filled_quantity)
                    ),
                    entry_fill_price=_decimal_text(
                        _first_decimal(order, "avgPrice", "fillPrice")
                    ),
                    opened_at=opened_at,
                    entry_filled_at=entry_filled_at,
                )

            if order is not None:
                cancelled_unfilled = (
                    order_status
                    in {
                        "CANCELED",
                        "CANCELLED",
                        "EXPIRED",
                        "FAILED",
                        "REJECTED",
                    }
                    and not stored_position_id
                    and (
                        filled_quantity == 0
                        or exact_fills == []
                    )
                )
                if order_status in {"NEW", "PENDING", "PARTIALLYFILLED"}:
                    problems.append("entry order remains active")
                elif order_status == "FILLED" and not stored_position_id:
                    problems.append(
                        "filled entry has no exact position id yet"
                    )
                elif (
                    order_status
                    in {
                        "CANCELED",
                        "CANCELLED",
                        "EXPIRED",
                        "FAILED",
                        "REJECTED",
                    }
                    and not stored_position_id
                    and not cancelled_unfilled
                ):
                    problems.append(
                        "cancelled entry is not proven unfilled"
                    )
                elif order_status not in {
                    "FILLED",
                    "CANCELED",
                    "CANCELLED",
                    "EXPIRED",
                    "FAILED",
                    "REJECTED",
                }:
                    problems.append("entry order status is unavailable")

            try:
                positions = [
                    position
                    for position in client.list_positions(symbol)
                    if _is_open_bingx_position(position)
                ]
            except (BingXError, ValueError, AttributeError):
                positions = []
                problems.append("cannot query position")
            if stored_position_id:
                matches = [
                    position
                    for position in positions
                    if _item_position_id(position) == stored_position_id
                ]
            else:
                matches = []
            if len(matches) > 1:
                problems.append("position match is ambiguous")
            elif len(matches) == 1:
                position = matches[0]
                position_id = str(_item_position_id(position) or "")
                close_accepted = False
                try:
                    client.close_position_by_id(position_id)
                    close_accepted = True
                except (BingXError, ValueError):
                    problems.append("position close was rejected")
                if close_accepted:
                    try:
                        remaining_positions = [
                            candidate
                            for candidate in client.list_positions(symbol)
                            if _is_open_bingx_position(candidate)
                        ]
                    except (BingXError, ValueError, AttributeError):
                        problems.append("cannot verify position close")
                    else:
                        if position_id:
                            still_open = any(
                                _item_position_id(candidate) == position_id
                                for candidate in remaining_positions
                            )
                        else:
                            # This branch is retained only for older exchange
                            # responses.  It never broad-closes another position:
                            # an unverified side match keeps the signal pending.
                            still_open = any(
                                _position_matches_side(
                                    candidate, str(item.get("side") or "")
                                )
                                for candidate in remaining_positions
                            )
                        if still_open:
                            problems.append("position remains open after close")
            elif stored_position_id:
                linked_recently = bool(
                    position_linked_at
                    and utc_now() - position_linked_at
                    < POSITION_VISIBILITY_GRACE
                )
                if not position_was_stored or linked_recently:
                    problems.append(
                        "exact position is awaiting exchange visibility"
                    )
        return problems

    def _outstanding_signals(self) -> list[dict[str, Any]]:
        return (
            self.audit_store.list_signals_by_status("submitted")
            + self.audit_store.list_signals_by_status("submitting")
            + self.audit_store.list_signals_by_status("uncertain")
        )

    def _outstanding_for_mode(self, execution_mode: str) -> list[dict[str, Any]]:
        return [
            item
            for item in self._outstanding_signals()
            if str(item.get("execution_mode") or "") == execution_mode
        ]

    def _active_reservations(
        self, now: datetime, execution_mode: str
    ) -> list[dict[str, Any]]:
        items = self._outstanding_for_mode(execution_mode)
        active: list[dict[str, Any]] = []
        for item in items:
            deadline = _signal_terminal_deadline(item)
            if deadline is None:
                # An invalid outstanding deadline is kept reserved indefinitely;
                # silently dropping it could allow unsafe extra exposure.
                active.append(item)
                continue
            if deadline > now:
                active.append(item)
        durable_manual = [
            item
            for item in self.audit_store.list_manual_order_intents(
                ("submitting", "uncertain")
            )
            if str(item.get("execution_mode") or "") == execution_mode
            and str(item.get("market") or "futures").casefold() != "spot"
        ]
        active.extend(durable_manual)
        durable_ids = {
            str(item.get("client_order_id") or "").lower()
            for item in durable_manual
        }
        with self._lock:
            expired = [
                key
                for key, item in self._manual_reservations.items()
                if (now - item["created_at"]).total_seconds() >= 120
            ]
            for key in expired:
                self._manual_reservations.pop(key, None)
            active.extend(
                {
                    "pair": item["pair"],
                    "reserved_notional": str(item["reserved_notional"]),
                    "client_order_id": item["client_order_id"],
                    "execution_mode": execution_mode,
                }
                for item in self._manual_reservations.values()
                if item["execution_mode"] == execution_mode
                and str(item["client_order_id"]).lower() not in durable_ids
            )
        return active

    def _current_futures_state(
        self,
        config: AppConfig,
        *,
        client: BingXClient | None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        if config.mode is TradingMode.PAPER:
            snapshot = self.paper.snapshot()
            positions = [
                item.to_dict()
                for item in snapshot.positions
                if item.status is PositionStatus.OPEN
            ]
            orders = [
                item.to_dict()
                for item in snapshot.orders
                if item.status.value == "new"
            ]
            return positions, orders
        assert client is not None
        positions = [
            item for item in client.list_positions() if _is_open_bingx_position(item)
        ]
        orders = client.list_open_orders(market="futures")
        self._reconcile_manual_order_intents(client, market="futures")
        self._reconcile_position_ids(positions, client=client)
        with self._lock:
            self._positions_cache = positions
            self._orders_cache = [
                _order_read_model(item, market="futures") for item in orders
            ]
        return positions, orders

    @staticmethod
    def _risk_usage(
        reservations: list[dict[str, Any]],
        positions: list[dict[str, Any]],
        orders: list[dict[str, Any]],
        config: AppConfig,
    ) -> tuple[int, Decimal]:
        reservation_counts: dict[str, int] = {}
        reservation_exposure: dict[str, Decimal] = {}
        reservation_ids: set[str] = set()
        for item in reservations:
            pair = _item_pair(item)
            amount = abs(_decimal(item.get("reserved_notional")))
            if amount <= 0:
                try:
                    amount = config.effective_order_usdt(pair)
                except ValueError:
                    amount = config.risk.max_position_usdt
            reservation_counts[pair] = reservation_counts.get(pair, 0) + 1
            reservation_exposure[pair] = (
                reservation_exposure.get(pair, Decimal("0")) + amount
            )
            identifier = str(item.get("client_order_id") or "")
            if identifier:
                reservation_ids.add(identifier.lower())

        count = len(reservations)
        exposure = sum(reservation_exposure.values(), Decimal("0"))
        positions_by_pair: dict[str, list[dict[str, Any]]] = {}
        for item in positions:
            positions_by_pair.setdefault(_item_pair(item), []).append(item)
        for pair, pair_positions in positions_by_pair.items():
            position_value = sum(
                (_position_notional(item) for item in pair_positions), Decimal("0")
            )
            if pair in reservation_counts:
                count += max(0, len(pair_positions) - reservation_counts[pair])
                exposure += max(
                    Decimal("0"),
                    position_value - reservation_exposure[pair],
                )
            else:
                count += len(pair_positions)
                exposure += position_value

        for item in orders:
            client_id = str(
                item.get("clientOrderId")
                or item.get("newClientOrderId")
                or item.get("id")
                or ""
            ).lower()
            if client_id and client_id in reservation_ids:
                continue
            count += 1
            order_value = _order_notional(item)
            exposure += (
                order_value
                if order_value > 0
                else config.risk.max_position_usdt
            )
        return count, exposure

    def _daily_realized_pnl(
        self, config: AppConfig, *, client: BingXClient | None = None
    ) -> Decimal:
        """Return net realized futures PnL for the current UTC day.

        For BingX this includes realized PnL, trading/funding fees and exceptional
        loss flows.  Transfers and trial-fund movements are deliberately ignored.
        A full 1000-row response is treated as incomplete and therefore fails
        closed through ``TerminalServiceError``.
        """

        now = utc_now()
        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        if config.mode is TradingMode.PAPER:
            snapshot = self.paper.snapshot()
            positions = {
                position.id: position for position in snapshot.positions
            }
            fee_rate = self.paper.fee_bps / Decimal("10000")
            cashflow = Decimal("0")
            for event in snapshot.events:
                if (
                    event.timestamp < day_start
                    or event.position_id is None
                    or event.price is None
                ):
                    continue
                position = positions.get(event.position_id)
                if position is None:
                    continue
                fee = event.price * position.quantity * fee_rate
                if event.kind == "order_filled":
                    cashflow -= fee
                elif event.kind == "position_closed":
                    gross = (
                        (event.price - position.entry_price)
                        * position.quantity
                    )
                    if position.side is Side.SHORT:
                        gross = -gross
                    cashflow += gross - fee
            return cashflow

        active_client = client or self._exchange_client()
        records = active_client.list_income(
            start_time=int(day_start.timestamp() * 1000),
            end_time=int(now.timestamp() * 1000),
            limit=1000,
        )
        if len(records) >= 1000:
            raise TerminalServiceError(
                "Слишком много операций за сутки: дневной риск нельзя проверить полностью"
            )
        counted_types = {
            "REALIZED_PNL",
            "FUNDING_FEE",
            "TRADING_FEE",
            "INSURANCE_CLEAR",
            "ADL",
            "SYSTEM_DEDUCTION",
            "GTD_PRICE",
        }
        return sum(
            (
                _decimal(item.get("income"))
                for item in records
                if str(item.get("incomeType", "")).upper() in counted_types
                and str(item.get("asset", "USDT")).upper() == "USDT"
            ),
            Decimal("0"),
        )

    def _refresh_market_state(self, config: AppConfig) -> None:
        if config.mode is TradingMode.PAPER:
            self._rebind_paper_signal_deadlines(config)
            snapshot = self.paper.snapshot()
            active_pairs = {
                item.pair
                for item in (*snapshot.orders, *snapshot.positions)
                if getattr(item, "status", None).value in {"new", "open"}
            }
            for pair in active_pairs:
                try:
                    mark = self.public_market.futures_mark_price(pair)
                    self.paper.update_price(pair, mark)
                except (PublicMarketError, PaperBrokerError) as error:
                    self._log_once("paper_price", str(error), "Не удалось обновить paper-цену")
            with self._lock:
                self._exchange_state = "paper"
                self._exchange_error = None
            return
        if not self._has_credentials(self._bingx_store(config.mode)):
            with self._lock:
                self._exchange_state = "idle"
                self._exchange_error = None
            return
        try:
            client = self._exchange_client()
            positions = [
                item for item in client.list_positions() if _is_open_bingx_position(item)
            ]
            orders = client.list_open_orders(market="futures")
            self._reconcile_manual_order_intents(client)
            self._reconcile_position_ids(positions, client=client)
            try:
                spot_orders = [
                    _order_read_model(item, market="spot")
                    for item in client.list_open_orders(market="spot")
                ]
            except (BingXError, ValueError, AttributeError) as error:
                # Preserve the last known Spot view on a transient failure;
                # an unavailable endpoint is not evidence that orders vanished.
                spot_orders = None
                self._log_once(
                    "spot_orders",
                    f"{type(error).__name__}:{error}",
                    "Не удалось обновить открытые Spot-заявки BingX",
                )
            with self._lock:
                self._positions_cache = positions
                self._orders_cache = [
                    _order_read_model(item, market="futures")
                    for item in orders
                ]
                if spot_orders is not None:
                    self._spot_orders_cache = spot_orders
                self._exchange_state = "connected"
                self._exchange_error = None
        except (BingXError, TerminalServiceError, ValueError) as error:
            with self._lock:
                self._exchange_state = "error"
                self._exchange_error = str(error)
            self._log_once("exchange", str(error), "Не удалось сверить состояние BingX")

    def _rebind_paper_signal_deadlines(self, config: AppConfig) -> None:
        """Make AuditStore's receipt+4h deadline authoritative after restore."""

        if config.mode is not TradingMode.PAPER:
            return
        for item in self._outstanding_for_mode(config.mode.value):
            source_id = str(item.get("source_id") or "")
            deadline = _signal_terminal_deadline(item)
            if not source_id or deadline is None:
                continue
            try:
                self.paper.rebind_signal_deadline(source_id, deadline)
            except PaperBrokerError as error:
                self._log_once(
                    "paper_deadline_rebind",
                    f"{source_id}:{error}",
                    "Не удалось восстановить четырёхчасовой срок Paper-сигнала",
                )

    def _reconcile_manual_order_intents(
        self, client: BingXClient, *, market: str | None = None
    ) -> None:
        for item in self.audit_store.list_manual_order_intents(
            ("submitting", "uncertain")
        ):
            if str(item.get("execution_mode") or "") != self.get_config().mode.value:
                continue
            intent_id = str(item.get("intent_id") or "")
            client_order_id = str(item.get("client_order_id") or "")
            pair = str(item.get("pair") or "")
            if not intent_id or not client_order_id or not pair:
                continue
            market_name = str(item.get("market") or "futures").casefold()
            if market is not None and market_name != str(market).casefold():
                continue
            try:
                if market_name == "spot":
                    query_spot = getattr(client, "query_spot_order", None)
                    if not callable(query_spot):
                        continue
                    order = query_spot(
                        pair, client_order_id=client_order_id
                    )
                else:
                    order = client.query_futures_order(
                        pair, client_order_id=client_order_id
                    )
            except (BingXError, ValueError):
                continue
            status = _normalized_order_status(order.get("status"))
            if status in {"NEW", "PENDING", "PARTIALLYFILLED", "FILLED"}:
                self.audit_store.update_manual_order_intent(
                    intent_id, "submitted", result=order
                )
            elif status in {
                "CANCELED",
                "CANCELLED",
                "EXPIRED",
                "FAILED",
                "REJECTED",
            }:
                self.audit_store.update_manual_order_intent(
                    intent_id, status.lower(), result=order
                )
                with self._lock:
                    self._manual_reservations.pop(client_order_id, None)

    def _reconcile_position_ids(
        self,
        _positions: list[dict[str, Any]],
        *,
        client: BingXClient,
    ) -> None:
        outstanding = self._outstanding_for_mode(self.get_config().mode.value)
        query_order = getattr(client, "query_futures_order", None)
        if not callable(query_order):
            return
        for item in outstanding:
            stored_position_id = str(item.get("position_id") or "")
            if (
                stored_position_id
                and item.get("opened_at")
                and item.get("entry_filled_at")
            ):
                continue
            source_id = str(item.get("source_id") or "")
            pair = _item_pair(item)
            client_order_id = str(item.get("client_order_id") or "")
            exchange_order_id = str(item.get("exchange_order_id") or "")
            try:
                if client_order_id:
                    order = query_order(
                        pair, client_order_id=client_order_id
                    )
                elif exchange_order_id:
                    order = query_order(pair, order_id=exchange_order_id)
                else:
                    continue
            except (BingXError, ValueError):
                continue
            status = _normalized_order_status(order.get("status"))
            if status not in {"FILLED", "PARTIALLYFILLED"}:
                continue
            raw_order_id = _result_order_id(order)
            raw_client_order_id = _item_client_order_id(order)
            if (
                exchange_order_id
                and raw_order_id
                and raw_order_id != exchange_order_id
            ):
                continue
            if (
                client_order_id
                and raw_client_order_id
                and raw_client_order_id.casefold()
                != client_order_id.casefold()
            ):
                continue
            confirmed_order_id = exchange_order_id or raw_order_id or ""
            exact_position_id = _result_position_id(order)
            if (
                stored_position_id
                and exact_position_id
                and exact_position_id != stored_position_id
            ):
                continue

            exact_fills: list[dict[str, Any]] = []
            if confirmed_order_id:
                # received_at only bounds the exchange query.  It is never
                # projected as an execution timestamp.
                received = _aware_datetime(item.get("received_at")) or utc_now()
                try:
                    fills, fills_complete = _futures_fills_window(
                        client,
                        pair,
                        start_ts=int(
                            (received - timedelta(minutes=5)).timestamp()
                            * 1000
                        ),
                        end_ts=int(utc_now().timestamp() * 1000),
                        order_id=confirmed_order_id,
                    )
                except (BingXError, ValueError, AttributeError):
                    fills_complete = False
                    fills = []
                if fills_complete:
                    exact_fills = [
                        fill
                        for fill in fills
                        if isinstance(fill, dict)
                        and _item_order_id(fill) == confirmed_order_id
                        and (
                            not stored_position_id
                            or not _item_position_id(fill)
                            or _item_position_id(fill)
                            == stored_position_id
                        )
                    ]

            fill_position_ids = {
                str(_item_position_id(fill) or "")
                for fill in exact_fills
                if _item_position_id(fill)
            }
            if exact_position_id:
                fill_position_ids.add(exact_position_id)
            if stored_position_id:
                fill_position_ids.add(stored_position_id)
            resolved_position_id = (
                fill_position_ids.pop()
                if len(fill_position_ids) == 1
                else None
            )
            opened_at, entry_filled_at = _live_entry_execution_times(
                order, exact_fills
            )
            quantity = _first_decimal(
                order,
                "executedQty",
                "cumQty",
                "filledQty",
                "filled_quantity",
            )
            self.audit_store.update_signal_execution(
                source_id,
                exchange_order_id=confirmed_order_id or None,
                position_id=resolved_position_id,
                quantity=_decimal_text(
                    None if quantity is None else abs(quantity)
                ),
                entry_fill_price=_decimal_text(
                    _first_decimal(order, "avgPrice", "fillPrice")
                ),
                opened_at=opened_at,
                entry_filled_at=entry_filled_at,
            )

    def _reconcile_copied_signal_lifecycles(self, config: AppConfig) -> None:
        """Project exact broker outcomes into the durable signal lifecycle."""

        outstanding = self._outstanding_for_mode(config.mode.value)
        if not outstanding:
            return
        if config.mode is TradingMode.PAPER:
            snapshot = self.paper.snapshot()
            events_by_position = {
                event.position_id: event
                for event in snapshot.events
                if event.kind == "position_closed" and event.position_id
            }
            events_by_order = {
                event.order_id: event
                for event in snapshot.events
                if event.kind in {"order_canceled", "order_expired"}
                and event.order_id
            }
            reason_map = {
                "take_profit": ("closed", "take_profit"),
                "stop_loss": ("closed", "stop_loss"),
                "signal_deadline": ("expired", "signal_timeout"),
                "signal_timeout": ("expired", "signal_timeout"),
                "provider_executed": (
                    "provider_executed",
                    "provider_executed",
                ),
                "operator": ("closed", "operator"),
                "kill_switch": ("closed", "operator"),
            }
            for item in outstanding:
                source_id = str(item.get("source_id") or "")
                positions = [
                    position
                    for position in snapshot.positions
                    if position.source_id == source_id
                ]
                orders = [
                    order
                    for order in snapshot.orders
                    if order.signal_id == source_id
                ]
                position = positions[-1] if positions else None
                order = orders[-1] if orders else None
                if order is not None:
                    self.audit_store.update_signal_execution(
                        source_id,
                        client_order_id=order.id,
                        exchange_order_id=order.id,
                        leverage=order.leverage,
                        margin_mode=order.margin_mode.value,
                        quantity=str(order.quantity),
                        entry_fill_price=(
                            None
                            if order.filled_price is None
                            else str(order.filled_price)
                        ),
                        entry_filled_at=(
                            None
                            if order.filled_at is None
                            else order.filled_at.isoformat()
                        ),
                    )
                if position is not None:
                    self.audit_store.update_signal_execution(
                        source_id,
                        position_id=position.id,
                        leverage=position.leverage,
                        margin_mode=position.margin_mode.value,
                        quantity=str(position.quantity),
                        entry_fill_price=str(position.entry_price),
                        opened_at=position.opened_at.isoformat(),
                        exit_filled_at=(
                            None
                            if position.closed_at is None
                            else position.closed_at.isoformat()
                        ),
                    )
                    if position.status is PositionStatus.OPEN:
                        continue
                    event = events_by_position.get(position.id)
                    raw_reason = str(
                        (event.reason if event is not None else "") or ""
                    ).casefold()
                    terminal = reason_map.get(raw_reason)
                    if terminal is None:
                        continue
                    transitioned = self.audit_store.transition_signal_terminal(
                        source_id,
                        status=terminal[0],
                        closure_reason=terminal[1],
                        closed_at=(
                            position.closed_at or utc_now()
                        ).isoformat(),
                        close_price=(
                            None
                            if position.close_price is None
                            else str(position.close_price)
                        ),
                        realized_pnl=str(position.realized_pnl),
                    )
                    if transitioned:
                        self.audit_store.add_event(
                            "info",
                            "signal_closed",
                            f"{position.pair}: сигнальная позиция закрыта ({terminal[1]})",
                            {
                                "source_id": source_id,
                                "closure_reason": terminal[1],
                                "position_id": position.id,
                            },
                        )
                    continue
                if (
                    order is not None
                    and order.status.value in {"expired", "canceled"}
                ):
                    event = events_by_order.get(order.id)
                    raw_reason = str(
                        (event.reason if event is not None else "") or ""
                    ).casefold()
                    terminal = reason_map.get(raw_reason)
                    if terminal is None:
                        continue
                    transitioned = self.audit_store.transition_signal_terminal(
                        source_id,
                        status=terminal[0],
                        closure_reason=terminal[1],
                        closed_at=order.updated_at.isoformat(),
                    )
                    if transitioned:
                        self.audit_store.add_event(
                            "info",
                            "signal_closed",
                            (
                                f"{order.pair}: сигнальная заявка завершена "
                                f"({terminal[1]})"
                            ),
                            {
                                "source_id": source_id,
                                "closure_reason": terminal[1],
                                "order_id": order.id,
                            },
                        )
            return

        with self._lock:
            cached_positions = [dict(item) for item in self._positions_cache]
            cached_orders = [dict(item) for item in self._orders_cache]
        try:
            client = self._exchange_client()
        except TerminalServiceError:
            return
        now = utc_now()
        for item in outstanding:
            source_id = str(item.get("source_id") or "")
            position_id = str(item.get("position_id") or "")
            if not position_id:
                continue
            position_matches = [
                position
                for position in cached_positions
                if _item_position_id(position) == position_id
            ]
            if len(position_matches) == 1:
                position = position_matches[0]
                position_quantity = _first_decimal(
                    position,
                    "positionAmt",
                    "availableAmt",
                    "quantity",
                )
                self.audit_store.update_signal_execution(
                    source_id,
                    leverage=position.get("leverage"),
                    margin_mode=position.get("marginType"),
                    quantity=_decimal_text(
                        None
                        if position_quantity is None
                        else abs(position_quantity)
                    ),
                    entry_fill_price=_decimal_text(
                        _first_decimal(position, "avgPrice", "entryPrice")
                    ),
                )
                continue
            if len(position_matches) > 1:
                continue
            client_order_id = str(item.get("client_order_id") or "")
            exchange_order_id = str(item.get("exchange_order_id") or "")
            if any(
                (
                    exchange_order_id
                    and _item_order_id(order) == exchange_order_id
                )
                or (
                    client_order_id
                    and str(_item_client_order_id(order) or "").casefold()
                    == client_order_id.casefold()
                )
                for order in cached_orders
            ):
                continue
            received = _aware_datetime(item.get("received_at"))
            try:
                fills, fills_complete = _futures_fills_window(
                    client,
                    str(item.get("pair") or ""),
                    start_ts=int(
                        ((received or now) - timedelta(minutes=5)).timestamp()
                        * 1000
                    ),
                    end_ts=int(now.timestamp() * 1000),
                )
            except (BingXError, ValueError, AttributeError):
                continue
            if not fills_complete:
                continue
            signal_side = str(item.get("side") or "").casefold()
            if signal_side not in {"long", "short"}:
                continue
            expected_exit_side = "SELL" if signal_side == "long" else "BUY"
            exact_exits = [
                fill
                for fill in fills
                if isinstance(fill, dict)
                and _item_position_id(fill) == position_id
                and str(fill.get("side") or "").upper() == expected_exit_side
                and _item_order_id(fill)
            ]
            if not exact_exits:
                continue
            fills_by_order: dict[str, list[dict[str, Any]]] = {}
            for fill in exact_exits:
                fills_by_order.setdefault(
                    str(_item_order_id(fill)), []
                ).append(fill)
            query_order = getattr(client, "query_futures_order", None)
            if not callable(query_order):
                continue
            selected: tuple[
                str, str, list[dict[str, Any]]
            ] | None = None
            ordered_groups = sorted(
                fills_by_order.items(),
                key=lambda group: max(_exact_fill_times(group[1]) or [""]),
                reverse=True,
            )
            for close_order_id, close_fills in ordered_groups:
                try:
                    close_order = query_order(
                        str(item.get("pair") or ""),
                        order_id=close_order_id,
                    )
                except (BingXError, ValueError, AttributeError):
                    continue
                order_type = str(
                    close_order.get("type")
                    or close_order.get("orderType")
                    or ""
                ).upper()
                if "TAKE_PROFIT" in order_type:
                    selected = (
                        "take_profit",
                        close_order_id,
                        close_fills,
                    )
                    break
                if "STOP" in order_type and "TAKE_PROFIT" not in order_type:
                    selected = (
                        "stop_loss",
                        close_order_id,
                        close_fills,
                    )
                    break
            if selected is None:
                # Exact position/order evidence exists, but a manual close must
                # never be guessed as TP or SL from its price.
                continue
            closure_reason, close_order_id, close_fills = selected
            try:
                exact_order_fills, exact_order_complete = (
                    _futures_fills_window(
                        client,
                        str(item.get("pair") or ""),
                        start_ts=int(
                            (
                                (received or now) - timedelta(minutes=5)
                            ).timestamp()
                            * 1000
                        ),
                        end_ts=int(now.timestamp() * 1000),
                        order_id=close_order_id,
                    )
                )
            except (BingXError, ValueError, AttributeError):
                continue
            if not exact_order_complete:
                continue
            close_fills = [
                fill
                for fill in exact_order_fills
                if _item_order_id(fill) == close_order_id
                and _item_position_id(fill) == position_id
                and str(fill.get("side") or "").upper()
                == expected_exit_side
            ]
            if not close_fills:
                continue
            weighted_price = Decimal("0")
            total_quantity = Decimal("0")
            fallback_prices: list[Decimal] = []
            for fill in close_fills:
                price = _first_decimal(fill, "price", "avgPrice")
                quantity = _first_decimal(
                    fill,
                    "qty",
                    "volume",
                    "quantity",
                    "executedQty",
                )
                if price is not None:
                    fallback_prices.append(price)
                    if quantity is not None and quantity > 0:
                        weighted_price += price * quantity
                        total_quantity += quantity
            close_times = _exact_fill_times(close_fills)
            aggregate_price = (
                weighted_price / total_quantity
                if total_quantity > 0
                else (
                    sum(fallback_prices, Decimal("0"))
                    / Decimal(len(fallback_prices))
                    if fallback_prices
                    else None
                )
            )
            # BingX reports realized PnL per fill. Sum every exact closing fill
            # of this position (including earlier partial exits), not merely
            # the final protective order. Trading fees and funding are separate
            # cashflows, so this remains explicitly labelled gross in the UI.
            all_exit_realized = [
                realized
                for fill in exact_exits
                for realized in [
                    _first_decimal(
                        fill,
                        "realizedPnl",
                        "realisedPnl",
                        "realizedProfit",
                    )
                ]
                if realized is not None
            ]
            aggregate_pnl = (
                sum(all_exit_realized, Decimal("0"))
                if all_exit_realized
                else None
            )
            exit_filled_at = max(close_times) if close_times else None
            if exit_filled_at is not None:
                self.audit_store.update_signal_execution(
                    source_id,
                    exit_filled_at=exit_filled_at,
                )
            transitioned = self.audit_store.transition_signal_terminal(
                source_id,
                status="closed",
                closure_reason=closure_reason,
                closed_at=_now_iso(),
                close_price=_decimal_text(aggregate_price),
                realized_pnl=_decimal_text(aggregate_pnl),
            )
            if transitioned:
                self.audit_store.add_event(
                    "info",
                    "signal_closed",
                    (
                        f"{item.get('pair')}: биржа подтвердила "
                        f"{closure_reason}"
                    ),
                    {
                        "source_id": source_id,
                        "closure_reason": closure_reason,
                        "position_id": position_id,
                        "order_id": close_order_id,
                    },
                )

    def _enforce_deadlines(self, config: AppConfig) -> None:
        now = utc_now()
        outstanding = self._outstanding_for_mode(config.mode.value)
        due: list[dict[str, Any]] = []
        for item in outstanding:
            deadline = _signal_terminal_deadline(item)
            if deadline is None:
                self._log_once(
                    "deadline",
                    f"missing:{item.get('source_id')}",
                    "У активного сигнала отсутствует срок закрытия",
                )
                continue
            if now >= deadline:
                due.append(item)
        if not due:
            return
        for item in due:
            self._settle_copied_signal(item, config, "signal_timeout")

    def _exchange_client(self) -> BingXClient:
        config = self.get_config()
        if config.mode is TradingMode.PAPER:
            raise TerminalServiceError("Paper-режим не создаёт клиента BingX")
        try:
            api_key, api_secret = self._bingx_store(config.mode).get_credentials()
        except CredentialStoreError as error:
            raise TerminalServiceError(str(error)) from None
        return BingXClient(
            api_key,
            api_secret,
            testnet=config.mode is TradingMode.TESTNET,
        )

    @staticmethod
    def _close_bingx_position(client: BingXClient, position: dict[str, Any]) -> bool:
        if not _is_open_bingx_position(position):
            return False
        client.close_position(position)
        return True

    def cancel_order(
        self,
        order_id: str,
        *,
        symbol: str,
        market: str,
        confirmation: str | None,
    ) -> dict[str, Any]:
        """Cancel one exact currently-open order.

        The exchange resource is re-read and matched by both symbol and ID
        while the mutation lock is held.  This intentionally fails closed when
        the ID is stale, absent, or ambiguous.
        """

        resource_id = _safe_resource_id(order_id, "заявки")
        pair = _item_pair({"symbol": symbol})
        market_name = str(market).strip().casefold()
        if market_name not in {"futures", "spot"}:
            raise TerminalServiceError("Рынок должен быть futures или spot")
        config = self.get_config()
        if config.mode is TradingMode.LIVE and confirmation != "LIVE":
            raise TerminalServiceError("Для Live-отмены введите LIVE")

        with self._trade_lock:
            if self.get_config() != config:
                raise TerminalServiceError("Режим изменился; заявка не отменена")
            if config.mode is TradingMode.PAPER:
                if market_name == "futures":
                    matches = [
                        item
                        for item in self.paper.snapshot().orders
                        if item.id == resource_id
                        and item.pair == pair
                        and item.status.value == "new"
                    ]
                    if len(matches) != 1:
                        raise TerminalServiceError(
                            "Открытая заявка с таким ID не найдена"
                        )
                    try:
                        cancelled = self.paper.cancel_order(resource_id)
                    except PaperBrokerError as error:
                        raise TerminalServiceError(str(error)) from None
                    result = cancelled.to_dict()
                else:
                    with self._lock:
                        matches = [
                            item
                            for item in self._paper_spot_orders
                            if str(item.get("id") or "") == resource_id
                            and _item_pair(item) == pair
                            and str(item.get("status") or "").casefold()
                            in {"new", "pending", "partially_filled"}
                        ]
                        if len(matches) != 1:
                            raise TerminalServiceError(
                                "Открытая заявка с таким ID не найдена"
                            )
                        previous = dict(matches[0])
                        matches[0]["status"] = "canceled"
                        matches[0]["updated_at"] = _now_iso()
                        try:
                            self._persist_paper_spot_orders_locked()
                        except TerminalServiceError:
                            matches[0].clear()
                            matches[0].update(previous)
                            raise
                        result = dict(matches[0])
            else:
                try:
                    client = self._exchange_client()
                    open_orders = client.list_open_orders(pair, market=market_name)
                    matches = [
                        item
                        for item in open_orders
                        if _item_order_id(item) == resource_id
                        and _item_pair(item) == pair
                    ]
                    if len(matches) != 1:
                        raise TerminalServiceError(
                            "Открытая заявка с таким ID не найдена"
                        )
                    if market_name == "futures":
                        result = client.cancel_futures_order(
                            pair, order_id=resource_id
                        )
                    else:
                        result = client.cancel_spot_order(
                            pair, order_id=resource_id
                        )
                except TerminalServiceError:
                    raise
                except (BingXError, ValueError) as error:
                    raise TerminalServiceError(str(error)) from None
                with self._lock:
                    cache_name = (
                        "_spot_orders_cache"
                        if market_name == "spot"
                        else "_orders_cache"
                    )
                    cache = getattr(self, cache_name)
                    setattr(
                        self,
                        cache_name,
                        [
                            item
                            for item in cache
                            if not (
                                _item_order_id(item) == resource_id
                                and _item_pair(item) == pair
                            )
                        ],
                    )

        self.audit_store.add_event(
            "warning" if config.mode is TradingMode.LIVE else "info",
            "order_cancel",
            f"{market_name} заявка {pair} отменена ({config.mode.value})",
            {
                "symbol": pair,
                "market": market_name,
                "order_id": resource_id,
            },
        )
        return {
            "id": resource_id,
            "symbol": pair,
            "market": market_name,
            "status": "canceled",
            "result": result,
        }

    def close_position(
        self,
        position_id: str,
        *,
        symbol: str,
        confirmation: str | None,
    ) -> dict[str, Any]:
        """Close one exact open futures position by exchange/paper ID."""

        resource_id = _safe_resource_id(position_id, "позиции")
        pair = _item_pair({"symbol": symbol})
        config = self.get_config()
        if config.mode is TradingMode.LIVE and confirmation != "LIVE":
            raise TerminalServiceError("Для закрытия Live-позиции введите LIVE")

        position_before: dict[str, Any] = {}
        close_execution: dict[str, Any] = {}
        with self._trade_lock:
            if self.get_config() != config:
                raise TerminalServiceError("Режим изменился; позиция не закрыта")
            if config.mode is TradingMode.PAPER:
                matches = [
                    item
                    for item in self.paper.snapshot().positions
                    if item.id == resource_id
                    and item.pair == pair
                    and item.status is PositionStatus.OPEN
                ]
                if len(matches) != 1:
                    raise TerminalServiceError(
                        "Открытая позиция с таким ID не найдена"
                    )
                try:
                    closed = self.paper.close_position(
                        resource_id,
                        reason="operator",
                    )
                except PaperBrokerError as error:
                    raise TerminalServiceError(str(error)) from None
                result = closed.to_dict()
                position_before = matches[0].to_dict()
                close_execution = result
            else:
                try:
                    client = self._exchange_client()
                    positions = client.list_positions(pair)
                    matches = [
                        item
                        for item in positions
                        if _item_position_id(item) == resource_id
                        and _item_pair(item) == pair
                        and _is_open_bingx_position(item)
                    ]
                    if len(matches) != 1:
                        raise TerminalServiceError(
                            "Открытая позиция с таким ID не найдена"
                        )
                    position_before = dict(matches[0])
                    result = client.close_position_by_id(resource_id)
                    close_order_id = _result_order_id(result)
                    query_order = getattr(client, "query_futures_order", None)
                    if close_order_id and callable(query_order):
                        try:
                            close_execution = query_order(
                                pair, order_id=close_order_id
                            )
                        except (BingXError, ValueError):
                            # The exact close has already succeeded.  Missing
                            # fill detail must not turn it into a failed close;
                            # the history endpoint will reconcile it later.
                            close_execution = {}
                except TerminalServiceError:
                    raise
                except (BingXError, ValueError) as error:
                    raise TerminalServiceError(str(error)) from None
                with self._lock:
                    self._positions_cache = [
                        item
                        for item in self._positions_cache
                        if _item_position_id(item) != resource_id
                    ]

        raw_position_side = str(
            position_before.get("side")
            or position_before.get("positionSide")
            or ""
        ).strip()
        normalized_position_side = (
            "Long"
            if raw_position_side.casefold() == "long"
            else (
                "Short"
                if raw_position_side.casefold() == "short"
                else raw_position_side
            )
        )
        close_price = _first_decimal(
            close_execution,
            "close_price",
            "avgClosePrice",
            "avgPrice",
            "price",
        )
        entry_price = _first_decimal(
            position_before,
            "entry_price",
            "avgPrice",
            "entryPrice",
        )
        quantity = _first_decimal(
            position_before,
            "quantity",
            "positionAmt",
            "availableAmt",
        )
        realized_pnl = _first_decimal(
            close_execution,
            "realized_pnl",
            "realizedPnl",
            "realisedProfit",
            "netProfit",
        )
        commission = _first_decimal(
            close_execution,
            "commission",
            "fee",
            "positionCommission",
        )
        if (
            config.mode is TradingMode.PAPER
            and entry_price is not None
            and close_price is not None
            and quantity is not None
        ):
            commission = (
                (entry_price + close_price)
                * abs(quantity)
                * self.paper.fee_bps
                / Decimal("10000")
            )
        self.audit_store.add_event(
            "warning" if config.mode is TradingMode.LIVE else "info",
            "position_close",
            f"Фьючерсная позиция {pair} закрыта ({config.mode.value})",
            {
                "symbol": pair,
                "position_id": resource_id,
                "side": normalized_position_side or None,
                "entry_price": _decimal_text(entry_price),
                "close_price": _decimal_text(close_price),
                "quantity": _decimal_text(
                    None if quantity is None else abs(quantity)
                ),
                "realized_pnl": _decimal_text(realized_pnl),
                "commission": _decimal_text(
                    None if commission is None else abs(commission)
                ),
                "stop_loss": position_before.get("sl")
                or position_before.get("stopLoss"),
                "take_profit": position_before.get("tp")
                or position_before.get("takeProfit"),
                "executed_at": close_execution.get("closed_at")
                or close_execution.get("updateTime")
                or _now_iso(),
            },
        )
        return {
            "id": resource_id,
            "symbol": pair,
            "market": "futures",
            "status": "closed",
            "result": result,
        }

    def update_position_protection(
        self,
        position_id: str,
        *,
        symbol: str,
        stop_loss: float | None,
        take_profit: float | None,
        confirmation: str | None,
    ) -> dict[str, Any]:
        """Add or atomically replace SL/TP orders for one exact position."""

        resource_id = _safe_resource_id(position_id, "позиции")
        pair = _item_pair({"symbol": symbol})
        if stop_loss is None and take_profit is None:
            raise TerminalServiceError("Укажите стоп-лосс или тейк-профит")
        sl = None if stop_loss is None else _decimal(stop_loss)
        tp = None if take_profit is None else _decimal(take_profit)
        if sl is not None and sl <= 0:
            raise TerminalServiceError("Стоп-лосс должен быть больше нуля")
        if tp is not None and tp <= 0:
            raise TerminalServiceError("Тейк-профит должен быть больше нуля")

        config = self.get_config()
        if config.mode is TradingMode.LIVE and confirmation != "LIVE":
            raise TerminalServiceError(
                "Для изменения защиты Live-позиции введите LIVE"
            )

        with self._trade_lock:
            if self.get_config() != config:
                raise TerminalServiceError(
                    "Режим изменился; защита позиции не обновлена"
                )
            if config.mode is TradingMode.PAPER:
                try:
                    position = self.paper.set_position_protection(
                        resource_id,
                        pair=pair,
                        stop_loss=sl,
                        take_profit=tp,
                    )
                except PaperBrokerError as error:
                    raise TerminalServiceError(str(error)) from None
                result = position.to_dict()
                operations: list[dict[str, Any]] = []
            else:
                self.validate_bingx_credentials()
                client = self._exchange_client()
                try:
                    positions = client.list_positions(pair)
                    matches = [
                        item
                        for item in positions
                        if _item_position_id(item) == resource_id
                        and _item_pair(item) == pair
                        and _is_open_bingx_position(item)
                    ]
                    if len(matches) != 1:
                        raise TerminalServiceError(
                            "Открытая позиция с таким ID не найдена"
                        )
                    position = matches[0]
                    raw_position_side = str(
                        position.get("positionSide") or ""
                    ).strip().upper()
                    if raw_position_side == "LONG":
                        side = Side.LONG
                        closing_side = "SELL"
                    elif raw_position_side == "SHORT":
                        side = Side.SHORT
                        closing_side = "BUY"
                    elif raw_position_side == "BOTH":
                        amount = _decimal(
                            position.get("positionAmt")
                            or position.get("availableAmt")
                        )
                        if amount > 0:
                            side = Side.LONG
                            closing_side = "SELL"
                        elif amount < 0:
                            side = Side.SHORT
                            closing_side = "BUY"
                        else:
                            raise TerminalServiceError(
                                "BingX вернул пустую позицию"
                            )
                    else:
                        raise TerminalServiceError(
                            "BingX не указал сторону позиции"
                        )

                    mark = self.public_market.futures_mark_price(pair)
                    if side is Side.LONG:
                        if sl is not None and sl >= mark:
                            raise TerminalServiceError(
                                "Для Long стоп-лосс должен быть ниже текущей цены"
                            )
                        if tp is not None and tp <= mark:
                            raise TerminalServiceError(
                                "Для Long тейк-профит должен быть выше текущей цены"
                            )
                    else:
                        if sl is not None and sl <= mark:
                            raise TerminalServiceError(
                                "Для Short стоп-лосс должен быть выше текущей цены"
                            )
                        if tp is not None and tp >= mark:
                            raise TerminalServiceError(
                                "Для Short тейк-профит должен быть ниже текущей цены"
                            )

                    # Preflight both levels before the first mutation.  An
                    # unaddressed conditional order may belong to another
                    # isolated position, so the terminal refuses to guess.
                    plans: list[
                        tuple[str, Decimal, str, dict[str, Any] | None]
                    ] = []
                    for label, level, order_type in (
                        ("stop_loss", sl, "STOP_MARKET"),
                        ("take_profit", tp, "TAKE_PROFIT_MARKET"),
                    ):
                        if level is None:
                            continue
                        open_orders = client.list_open_orders(
                            pair,
                            market="futures",
                            order_type=order_type,
                        )
                        exact: list[dict[str, Any]] = []
                        ambiguous: list[dict[str, Any]] = []
                        for order in open_orders:
                            if _item_pair(order) != pair:
                                continue
                            if (
                                str(order.get("type") or "").strip().upper()
                                != order_type
                            ):
                                continue
                            order_side = str(
                                order.get("side") or ""
                            ).strip().upper()
                            order_position_side = str(
                                order.get("positionSide") or ""
                            ).strip().upper()
                            if order_side not in {"", closing_side}:
                                continue
                            if order_position_side not in {
                                "",
                                raw_position_side,
                            }:
                                continue
                            raw_order_position_id = (
                                order.get("positionID")
                                or order.get("positionId")
                                or order.get("position_id")
                            )
                            order_position_id = (
                                None
                                if raw_order_position_id in (None, "")
                                else str(raw_order_position_id)
                            )
                            if order_position_id == resource_id:
                                exact.append(order)
                            elif order_position_id is None:
                                ambiguous.append(order)
                        if ambiguous:
                            raise TerminalServiceError(
                                "Найдена защитная заявка без positionId; "
                                "безопасная замена невозможна"
                            )
                        if len(exact) > 1:
                            raise TerminalServiceError(
                                "Для позиции найдено несколько защитных заявок; "
                                "сначала проверьте их на BingX"
                            )
                        plans.append(
                            (
                                label,
                                level,
                                order_type,
                                exact[0] if exact else None,
                            )
                        )

                    operations = []
                    for label, level, order_type, existing in plans:
                        if existing is None:
                            response = client.create_futures_protection_order(
                                position,
                                protection_type=order_type,
                                stop_price=str(level),
                                working_type="MARK_PRICE",
                            )
                            action = "created"
                            order_id = _item_order_id(response)
                        else:
                            old_order_id = _item_order_id(existing)
                            if old_order_id is None:
                                raise TerminalServiceError(
                                    "BingX не вернул ID защитной заявки"
                                )
                            response = client.replace_futures_protection_order(
                                position,
                                cancel_order_id=old_order_id,
                                protection_type=order_type,
                                stop_price=str(level),
                                working_type="MARK_PRICE",
                            )
                            action = "replaced"
                            order_id = (
                                response.get("newOrderID")
                                or response.get("newOrderId")
                            )
                        operations.append(
                            {
                                "level": label,
                                "action": action,
                                "order_id": (
                                    None
                                    if order_id in (None, "")
                                    else str(order_id)
                                ),
                            }
                        )
                    result = {
                        "id": resource_id,
                        "symbol": pair,
                        "stop_loss": None if sl is None else str(sl),
                        "take_profit": None if tp is None else str(tp),
                    }
                except TerminalServiceError:
                    raise
                except (BingXError, ValueError) as error:
                    raise TerminalServiceError(str(error)) from None

                with self._lock:
                    for cached in self._positions_cache:
                        if (
                            _item_position_id(cached) == resource_id
                            and _item_pair(cached) == pair
                        ):
                            if sl is not None:
                                cached["sl"] = str(sl)
                                cached["stopLoss"] = str(sl)
                            if tp is not None:
                                cached["tp"] = str(tp)
                                cached["takeProfit"] = str(tp)

        self.audit_store.add_event(
            "warning" if config.mode is TradingMode.LIVE else "info",
            "position_protection",
            f"Защита позиции {pair} обновлена ({config.mode.value})",
            {
                "symbol": pair,
                "position_id": resource_id,
                "stop_loss": None if sl is None else str(sl),
                "take_profit": None if tp is None else str(tp),
                "operations": operations,
            },
        )
        return {
            "id": resource_id,
            "symbol": pair,
            "market": "futures",
            "status": "protected",
            "stop_loss": result.get("sl", result.get("stop_loss")),
            "take_profit": result.get("tp", result.get("take_profit")),
            "operations": operations,
        }

    def place_futures_order(
        self,
        *,
        symbol: str,
        side: str,
        order_type: str,
        margin_usdt: float,
        leverage: int,
        margin_mode: str,
        price: float | None,
        stop_loss: float | None,
        take_profit: float | None,
        confirmation: str | None,
    ) -> dict[str, Any]:
        """Place an operator-created BingX USDT-M perpetual order."""

        config = self.get_config()
        with self._lock:
            control_generation = self._control_generation
        pair = _item_pair({"symbol": symbol})
        if (
            not 5 <= len(pair) <= 20
            or not pair.isalnum()
            or not pair.endswith("USDT")
        ):
            raise TerminalServiceError("Некорректная торговая пара")
        if config.mode is TradingMode.LIVE and confirmation != "LIVE":
            raise TerminalServiceError("Для Live-ордера введите LIVE")
        if isinstance(leverage, bool) or not 1 <= int(leverage) <= 1_000:
            raise TerminalServiceError(
                "Плечо выходит за поддерживаемый биржей диапазон"
            )

        margin = _decimal(margin_usdt)
        notional = margin * Decimal(int(leverage))
        if margin <= 0 or notional <= 0:
            raise TerminalServiceError("Маржа должна быть больше нуля")
        normalized_side = Side.parse(side)
        normalized_type = str(order_type).strip().upper()
        if normalized_type not in {"MARKET", "LIMIT"}:
            raise TerminalServiceError("Поддерживаются Market и Limit")
        limit_price = None if price is None else _decimal(price)
        if normalized_type == "LIMIT" and (limit_price is None or limit_price <= 0):
            raise TerminalServiceError("Для лимитного ордера нужна цена")
        if normalized_type == "MARKET" and limit_price is not None:
            raise TerminalServiceError("Для рыночного ордера цена не задаётся")
        resolved_margin_mode = str(margin_mode).strip().lower()
        if resolved_margin_mode not in {"isolated", "cross", "separate"}:
            raise TerminalServiceError(
                "Режим маржи должен быть Isolated, Cross или Separate"
            )

        mark = self.public_market.futures_mark_price(pair)
        reference = limit_price or mark
        tp = None if take_profit is None else _decimal(take_profit)
        sl = None if stop_loss is None else _decimal(stop_loss)
        if tp is not None and tp <= 0:
            raise TerminalServiceError("Тейк-профит должен быть больше нуля")
        if sl is not None and sl <= 0:
            raise TerminalServiceError("Стоп-лосс должен быть больше нуля")
        if normalized_side is Side.LONG:
            if tp is not None and tp <= reference:
                raise TerminalServiceError("Для Long тейк-профит должен быть выше входа")
            if sl is not None and sl >= reference:
                raise TerminalServiceError("Для Long стоп-лосс должен быть ниже входа")
        else:
            if tp is not None and tp >= reference:
                raise TerminalServiceError("Для Short тейк-профит должен быть ниже входа")
            if sl is not None and sl <= reference:
                raise TerminalServiceError("Для Short стоп-лосс должен быть выше входа")

        client = None
        if config.mode is not TradingMode.PAPER:
            self.validate_bingx_credentials()
            client = self._exchange_client()
        now = utc_now()
        reservations = self._active_reservations(now, config.mode.value)
        positions, open_orders = self._current_futures_state(config, client=client)
        if any(_item_pair(item) == pair for item in reservations):
            raise TerminalServiceError(
                "По паре есть активная резервация: заявка уже отправляется "
                "или требуется сверка неопределённого результата"
            )
        existing_pair_resources = [
            item
            for item in (*positions, *open_orders)
            if _item_pair(item) == pair
        ]
        if (
            config.mode is not TradingMode.PAPER
            and resolved_margin_mode != "separate"
            and existing_pair_resources
        ):
            raise TerminalServiceError(
                "Обычные Cross/Isolated объединяют сделки одной пары. "
                "Для независимой второй позиции выберите «Раздельная»."
            )
        manual_client_id = f"manual_{uuid.uuid4().hex}"
        with self._trade_lock:
            with self._lock:
                if self._kill_switch:
                    raise TerminalServiceError(
                        "Активна аварийная остановка; сначала возобновите работу"
                    )
            if self.get_config() != config:
                raise TerminalServiceError(
                    "Настройки изменились; ордер не отправлен"
                )
            # Repeat the reservation/resource checks under the mutation lock.
            # Same-pair independent entries are serialized so a fill can be
            # reconciled to one immutable positionId before another is sent.
            atomic_now = utc_now()
            atomic_reservations = self._active_reservations(
                atomic_now, config.mode.value
            )
            atomic_positions, atomic_orders = self._current_futures_state(
                config, client=client
            )
            if any(_item_pair(item) == pair for item in atomic_reservations):
                raise TerminalServiceError(
                    "По паре есть активная резервация: заявка уже отправляется "
                    "или требуется сверка неопределённого результата"
                )
            atomic_pair_resources = [
                item
                for item in (*atomic_positions, *atomic_orders)
                if _item_pair(item) == pair
            ]
            if (
                config.mode is not TradingMode.PAPER
                and resolved_margin_mode != "separate"
                and atomic_pair_resources
            ):
                raise TerminalServiceError(
                    "Обычные Cross/Isolated объединяют сделки одной пары. "
                    "Для независимой второй позиции выберите «Раздельная»."
                )
            with self._lock:
                if (
                    self._kill_switch
                    or self._control_generation != control_generation
                ):
                    raise TerminalServiceError(
                        "Аварийная остановка или изменение состояния "
                        "произошли до отправки ордера"
                    )
            intent_persisted = config.mode is not TradingMode.PAPER
            if intent_persisted:
                self.audit_store.add_manual_order_intent(
                    manual_client_id,
                    execution_mode=config.mode.value,
                    pair=pair,
                    client_order_id=manual_client_id,
                    reserved_notional=str(notional),
                    payload={
                        "side": normalized_side.value,
                        "order_type": normalized_type.lower(),
                        "margin_usdt": str(margin),
                        "leverage": int(leverage),
                        "margin_mode": resolved_margin_mode,
                        "price": None if limit_price is None else str(limit_price),
                        "stop_loss": None if sl is None else str(sl),
                        "take_profit": None if tp is None else str(tp),
                    },
                )
            with self._lock:
                self._manual_reservations[manual_client_id] = {
                    "pair": pair,
                    "reserved_notional": notional,
                    "client_order_id": manual_client_id,
                    "execution_mode": config.mode.value,
                    "created_at": atomic_now,
                }
            external_order_attempted = False
            try:
                if config.mode is TradingMode.PAPER:
                    order = self.paper.submit_manual_futures_order(
                        pair,
                        normalized_side,
                        normalized_type,
                        margin_usdt=margin,
                        leverage=int(leverage),
                        mark_price=mark,
                        limit_price=limit_price,
                        margin_mode=(
                            "isolated"
                            if resolved_margin_mode == "separate"
                            else resolved_margin_mode
                        ),
                        take_profit=tp,
                        stop_loss=sl,
                        at=now,
                    )
                    result = order.to_dict()
                    with self._lock:
                        self._manual_reservations.pop(manual_client_id, None)
                else:
                    assert client is not None
                    dual_mode = bool(client.query_position_mode())
                    margin_mode_needs_update = True
                    if resolved_margin_mode == "separate":
                        if not dual_mode:
                            raise TerminalServiceError(
                                "Раздельные позиции BingX требуют режима позиций "
                                "Hedge. Терминал не меняет этот режим аккаунта "
                                "скрытно."
                            )
                        if client.query_asset_mode() != "singleAssetMode":
                            raise TerminalServiceError(
                                "Раздельные позиции BingX доступны только в "
                                "Single-Asset mode."
                            )
                        current_margin_mode = client.query_margin_type(pair)
                        margin_mode_needs_update = (
                            current_margin_mode != "SEPARATE_ISOLATED"
                        )
                        if (
                            atomic_pair_resources
                            and margin_mode_needs_update
                        ):
                            raise TerminalServiceError(
                                "По паре уже есть обычная позиция или заявка. "
                                "Закройте её перед переходом в раздельный режим."
                            )
                        if atomic_pair_resources:
                            existing_leverages = {
                                int(_decimal(item.get("leverage")))
                                for item in atomic_positions
                                if _item_pair(item) == pair
                                and _position_matches_side(
                                    item, normalized_side.value
                                )
                                and _decimal(item.get("leverage")) > 0
                            }
                            pending_entries = [
                                item
                                for item in atomic_orders
                                if _item_pair(item) == pair
                                and _is_position_entry_order(item)
                            ]
                            unknown_side_entries = [
                                item
                                for item in pending_entries
                                if _order_position_side(item) is None
                            ]
                            if unknown_side_entries:
                                raise TerminalServiceError(
                                    "BingX не указал сторону ожидающей заявки; "
                                    "безопасно проверить её плечо невозможно."
                                )
                            same_side_entries = [
                                item
                                for item in pending_entries
                                if _order_position_side(item)
                                == normalized_side.value.upper()
                            ]
                            if same_side_entries:
                                submitted_intents = [
                                    item
                                    for item in
                                    self.audit_store.list_manual_order_intents(
                                        ("submitted",)
                                    )
                                    if str(item.get("execution_mode") or "")
                                    == config.mode.value
                                    and _item_pair(item) == pair
                                    and str(
                                        item.get("market") or "futures"
                                    ).casefold()
                                    == "futures"
                                ]
                                for pending in same_side_entries:
                                    pending_order_id = _item_order_id(pending)
                                    pending_client_id = _item_client_order_id(
                                        pending
                                    )
                                    matched_intent = None
                                    for intent in submitted_intents:
                                        raw_result = intent.get("result")
                                        intent_result = (
                                            raw_result
                                            if isinstance(raw_result, dict)
                                            else {}
                                        )
                                        intent_order_id = _item_order_id(
                                            intent_result
                                        )
                                        intent_client_id = (
                                            _item_client_order_id(intent_result)
                                            or _item_client_order_id(intent)
                                        )
                                        order_matches = (
                                            pending_order_id is not None
                                            and intent_order_id
                                            == pending_order_id
                                        )
                                        client_matches = (
                                            pending_client_id is not None
                                            and intent_client_id
                                            == pending_client_id
                                        )
                                        if order_matches or client_matches:
                                            matched_intent = intent
                                            break
                                    pending_leverage = (
                                        None
                                        if matched_intent is None
                                        else _optional_decimal(
                                            matched_intent.get("leverage")
                                        )
                                    )
                                    if (
                                        pending_leverage is None
                                        or pending_leverage <= 0
                                        or pending_leverage
                                        != pending_leverage.to_integral_value()
                                    ):
                                        raise TerminalServiceError(
                                            "Не удалось подтвердить плечо "
                                            "ожидающей заявки этой стороны."
                                        )
                                    existing_leverages.add(
                                        int(pending_leverage)
                                    )
                            if existing_leverages and existing_leverages != {
                                int(leverage)
                            }:
                                raise TerminalServiceError(
                                    "BingX задаёт плечо по паре и стороне, а не "
                                    "по positionId. Для нескольких позиций этой "
                                    "пары используйте одинаковое плечо."
                                )
                    position_side = (
                        normalized_side.value.upper() if dual_mode else "BOTH"
                    )
                    if margin_mode_needs_update:
                        client.set_margin_type(
                            pair,
                            {
                                "isolated": "ISOLATED",
                                "cross": "CROSSED",
                                "separate": "SEPARATE_ISOLATED",
                            }[resolved_margin_mode],
                        )
                    if dual_mode:
                        client.set_leverage(
                            pair,
                            int(leverage),
                            side=normalized_side.value.upper(),
                        )
                    else:
                        client.set_leverage(pair, int(leverage), side="BOTH")
                    external_order_attempted = True
                    result = client.create_futures_order(
                        pair,
                        "BUY" if normalized_side is Side.LONG else "SELL",
                        order_type=normalized_type,
                        price=(
                            None
                            if normalized_type == "MARKET"
                            else str(limit_price)
                        ),
                        notional_usdt=str(notional),
                        client_order_id=manual_client_id,
                        position_side=position_side,
                        take_profit=None if tp is None else str(tp),
                        stop_loss=None if sl is None else str(sl),
                        working_type="MARK_PRICE",
                    )
                    self.audit_store.update_manual_order_intent(
                        manual_client_id,
                        "submitted",
                        result=result,
                    )
                    if resolved_margin_mode == "separate":
                        with self._lock:
                            self._manual_reservations.pop(
                                manual_client_id, None
                            )
            except (
                BingXError,
                PaperBrokerError,
                TerminalServiceError,
                ValueError,
            ) as error:
                ambiguous = external_order_attempted and _ambiguous_write_error(
                    error
                )
                if intent_persisted:
                    self.audit_store.update_manual_order_intent(
                        manual_client_id,
                        "uncertain" if ambiguous else "rejected",
                        error=str(error),
                    )
                if not ambiguous:
                    with self._lock:
                        self._manual_reservations.pop(manual_client_id, None)
                if ambiguous:
                    self.audit_store.add_event(
                        "error",
                        "manual_order_uncertain",
                        f"{pair}: результат ручной заявки не подтверждён",
                        {"client_order_id": manual_client_id},
                    )
                    raise TerminalServiceError(
                        "Результат отправки не подтверждён. Повтор по этой паре "
                        "заблокирован до сверки точного clientOrderId."
                    ) from None
                raise TerminalServiceError(str(error)) from None
        self.audit_store.add_event(
            "warning" if config.mode is TradingMode.LIVE else "info",
            "futures_order",
            f"Фьючерсный ордер {pair} {normalized_side.value} отправлен ({config.mode.value})",
            {
                "symbol": pair,
                "side": normalized_side.value,
                "type": normalized_type.lower(),
                "margin_usdt": str(margin),
                "leverage": int(leverage),
                "notional_usdt": str(notional),
                "margin_mode": resolved_margin_mode,
                "order_id": _result_order_id(result),
                "entry_price": _decimal_text(
                    _first_decimal(
                        result,
                        "filled_price",
                        "avgPrice",
                        "price",
                    )
                    or reference
                ),
                "stop_loss": _decimal_text(sl),
                "take_profit": _decimal_text(tp),
                "executed_at": result.get("filled_at")
                or result.get("updateTime")
                or _now_iso(),
            },
        )
        return _order_read_model(result, market="futures")

    def place_spot_order(
        self,
        *,
        symbol: str,
        side: str,
        order_type: str,
        qty: float | None,
        quote_order_qty: float | None = None,
        price: float | None,
        confirmation: str | None,
    ) -> dict[str, Any]:
        config = self.get_config()
        with self._lock:
            control_generation = self._control_generation
        if config.mode is TradingMode.LIVE and confirmation != "LIVE":
            raise TerminalServiceError("Для Live-ордера введите LIVE")
        pair = _item_pair({"symbol": symbol})
        if (
            not 5 <= len(pair) <= 20
            or not pair.isalnum()
            or not pair.endswith("USDT")
        ):
            raise TerminalServiceError("Некорректная торговая пара")
        normalized_side = str(side).strip().upper()
        if normalized_side not in {"BUY", "SELL"}:
            raise TerminalServiceError("Сторона Spot-ордера должна быть Buy или Sell")
        normalized_type = str(order_type).strip().upper()
        if normalized_type not in {"MARKET", "LIMIT"}:
            raise TerminalServiceError("Поддерживаются Market и Limit")
        limit_price = None if price is None else _decimal(price)
        if normalized_type == "LIMIT" and (
            limit_price is None or limit_price <= 0
        ):
            raise TerminalServiceError("Для лимитного ордера нужна цена")
        if normalized_type == "MARKET" and limit_price is not None:
            raise TerminalServiceError("Для рыночного ордера цена не задаётся")
        if (qty is None) == (quote_order_qty is None):
            raise TerminalServiceError(
                "Укажите количество монет или сумму в котируемой валюте"
            )
        base_quantity = None if qty is None else _decimal(qty)
        quote_quantity = (
            None if quote_order_qty is None else _decimal(quote_order_qty)
        )
        if base_quantity is not None and base_quantity <= 0:
            raise TerminalServiceError("Количество монет должно быть больше нуля")
        if quote_quantity is not None and quote_quantity <= 0:
            raise TerminalServiceError("Сумма ордера должна быть больше нуля")
        client: BingXClient | None = None
        if config.mode is not TradingMode.PAPER:
            client = self._exchange_client()
            self._validate_bingx_client_permissions(
                client, require_futures=False, require_spot=True
            )
            self._reconcile_manual_order_intents(client, market="spot")

        if config.mode is TradingMode.PAPER:
            mark = self.public_market.spot_price(pair)
            status = "filled" if normalized_type == "MARKET" else "new"
            execution_price = limit_price if limit_price is not None else mark
            if execution_price <= 0:
                raise TerminalServiceError("Цена должна быть больше нуля")
            resolved_quantity = (
                base_quantity
                if base_quantity is not None
                else quote_quantity / execution_price
            )
            assert resolved_quantity is not None
            with self._trade_lock:
                if self.get_config() != config:
                    raise TerminalServiceError("Режим изменился; спот-ордер не отправлен")
                with self._lock:
                    if (
                        self._kill_switch
                        or self._control_generation != control_generation
                    ):
                        raise TerminalServiceError(
                            "Активна аварийная остановка; Spot-ордер не отправлен"
                        )
                item = {
                    "id": f"paper-spot-{len(self._paper_spot_orders) + 1}",
                    "pair": pair,
                    "symbol": _bingx_symbol(pair),
                    "side": normalized_side.lower(),
                    "order_type": normalized_type.lower(),
                    "quantity": str(resolved_quantity),
                    "quote_order_qty": (
                        None
                        if quote_quantity is None
                        else str(quote_quantity)
                    ),
                    "price": str(execution_price),
                    "status": status,
                    "market_type": "spot",
                    "created_at": _now_iso(),
                }
                with self._lock:
                    self._paper_spot_orders.insert(0, item)
                    try:
                        self._persist_paper_spot_orders_locked()
                    except TerminalServiceError:
                        self._paper_spot_orders.pop(0)
                        raise
                result = item
        else:
            assert client is not None
            manual_client_id = f"spot_{uuid.uuid4().hex}"
            reserved_notional = (
                quote_quantity
                if quote_quantity is not None
                else (
                    base_quantity * limit_price
                    if base_quantity is not None and limit_price is not None
                    else Decimal("0")
                )
            )
            external_order_attempted = False
            try:
                with self._trade_lock:
                    if self.get_config() != config:
                        raise TerminalServiceError(
                            "Режим изменился; спот-ордер не отправлен"
                        )
                    with self._lock:
                        if (
                            self._kill_switch
                            or self._control_generation != control_generation
                        ):
                            raise TerminalServiceError(
                                "Активна аварийная остановка; Spot-ордер не отправлен"
                            )
                    unresolved = [
                        item
                        for item in self.audit_store.list_manual_order_intents(
                            ("submitting", "uncertain")
                        )
                        if str(item.get("execution_mode") or "")
                        == config.mode.value
                        and str(item.get("market") or "").casefold() == "spot"
                        and _item_pair(item) == pair
                    ]
                    if unresolved:
                        raise TerminalServiceError(
                            "По этой Spot-паре есть заявка с неподтверждённым "
                            "результатом; сначала дождитесь сверки BingX"
                        )
                    self.audit_store.add_manual_order_intent(
                        manual_client_id,
                        execution_mode=config.mode.value,
                        pair=pair,
                        client_order_id=manual_client_id,
                        reserved_notional=str(reserved_notional),
                        payload={
                            "market": "spot",
                            "side": normalized_side.lower(),
                            "order_type": normalized_type.lower(),
                            "qty": (
                                None
                                if base_quantity is None
                                else str(base_quantity)
                            ),
                            "quote_order_qty": (
                                None
                                if quote_quantity is None
                                else str(quote_quantity)
                            ),
                            "price": (
                                None
                                if limit_price is None
                                else str(limit_price)
                            ),
                        },
                    )
                    external_order_attempted = True
                    result = client.create_spot_order(
                        pair,
                        normalized_side,
                        qty=(
                            None
                            if base_quantity is None
                            else str(base_quantity)
                        ),
                        quote_order_qty=(
                            None
                            if quote_quantity is None
                            else str(quote_quantity)
                        ),
                        order_type=normalized_type,
                        price=(
                            None
                            if limit_price is None
                            else str(limit_price)
                        ),
                        client_order_id=manual_client_id,
                    )
                    self.audit_store.update_manual_order_intent(
                        manual_client_id,
                        "submitted",
                        result=result,
                    )
            except TerminalServiceError:
                raise
            except (BingXError, ValueError) as error:
                ambiguous = external_order_attempted and _ambiguous_write_error(
                    error
                )
                self.audit_store.update_manual_order_intent(
                    manual_client_id,
                    "uncertain" if ambiguous else "rejected",
                    error=str(error),
                )
                if ambiguous:
                    self.audit_store.add_event(
                        "error",
                        "manual_spot_order_uncertain",
                        f"{pair}: результат Spot-заявки не подтверждён",
                        {"client_order_id": manual_client_id},
                    )
                    raise TerminalServiceError(
                        "Результат Spot-заявки не подтверждён. Повтор по этой "
                        "паре заблокирован до сверки точного clientOrderId."
                    ) from None
                raise TerminalServiceError(str(error)) from None
        self.audit_store.add_event(
            "warning" if config.mode is TradingMode.LIVE else "info",
            "spot_order",
            f"Спотовый ордер {pair} {normalized_side} отправлен ({config.mode.value})",
            {"result": result},
        )
        return _order_read_model(result, market="spot")

    def _log_once(self, kind: str, signature: str, message: str) -> None:
        marker = (kind, signature[:200])
        if marker in self._failure_notices:
            return
        self._failure_notices.add(marker)
        self.audit_store.add_event(
            "error", kind, message, {"reason": signature[:300]}
        )


def create_default_service(config_path: Path, audit_path: Path) -> TerminalService:
    audit_store = AuditStore(audit_path)
    try:
        return TerminalService(
            config_store=ConfigStore(config_path),
            audit_store=audit_store,
            paper_broker=PaperBroker(
                state_store=AtomicJSONPaperStore(
                    config_path.with_name("paper-state.json")
                )
            ),
            paper_spot_store=AtomicJSONPaperStore(
                config_path.with_name("paper-spot-state.json")
            ),
            ui_preferences_store=UIPreferencesStore(
                config_path.with_name("ui-preferences.json")
            ),
        )
    except Exception:
        audit_store.close()
        raise
