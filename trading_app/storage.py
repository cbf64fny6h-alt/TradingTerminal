"""Small SQLite-backed audit store for signals and terminal events.

The store intentionally never accepts or persists exchange credentials.
"""

from __future__ import annotations

import json
import os
import sqlite3
import stat
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any


SIGNAL_LIFETIME = timedelta(hours=4)
TERMINAL_SIGNAL_STATUSES = frozenset(
    {
        "closed",
        "expired",
        "provider_executed",
        "provider_cancelled",
    }
)
ACTIVE_EXECUTION_STATUSES = (
    "submitted",
    "submitting",
    "uncertain",
)


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


class AuditStore:
    """Persist normalized signals and user-visible audit events."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        # AuditStore обычно создаёт каталог данных первым (см.
        # ``create_default_service``), поэтому режим 0700 задаётся именно здесь:
        # более поздний ``mkdir(mode=0o700)`` в других хранилищах уже не
        # сработает на существующем каталоге.
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        # При обновлении каталог уже может существовать с более широкими
        # правами. Ограничиваем и его, и ранее созданные SQLite-файлы до того,
        # как SQLite откроет журнал; повторный вызов после инициализации
        # покрывает только что созданные WAL/SHM.
        self._restrict_permissions()
        self._lock = threading.RLock()
        self._connection = sqlite3.connect(self.path, check_same_thread=False)
        self._connection.row_factory = sqlite3.Row
        self._initialize()
        self._restrict_permissions()

    def _restrict_permissions(self) -> None:
        """Оставить журнал читаемым только владельцу.

        В журнале нет секретов, но есть полная торговая история (пары, объёмы,
        плечо, цены входа, PnL). Каталог закрывается до открытия SQLite, а
        основной файл, WAL и SHM получают тот же режим, что и остальные
        приватные хранилища проекта.
        """

        os.chmod(self.path.parent, stat.S_IRWXU)
        for suffix in ("", "-wal", "-shm"):
            candidate = self.path.with_name(self.path.name + suffix)
            try:
                if candidate.exists():
                    os.chmod(candidate, stat.S_IRUSR | stat.S_IWUSR)
            except OSError:
                # Права — это защита в глубину: сам каталог уже 0700, поэтому
                # файловая система без POSIX-прав не должна ронять терминал.
                continue

    def _initialize(self) -> None:
        with self._lock, self._connection:
            self._connection.executescript(
                """
                PRAGMA journal_mode=WAL;
                PRAGMA foreign_keys=ON;
                CREATE TABLE IF NOT EXISTS signals (
                    source_id TEXT PRIMARY KEY,
                    pair TEXT NOT NULL,
                    received_at TEXT NOT NULL,
                    status TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    error TEXT
                );
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    level TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    message TEXT NOT NULL,
                    details_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS copy_arms (
                    pair TEXT PRIMARY KEY,
                    enabled INTEGER NOT NULL,
                    armed_after TEXT NOT NULL,
                    baseline_source_id TEXT,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS manual_order_intents (
                    intent_id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    execution_mode TEXT NOT NULL,
                    pair TEXT NOT NULL,
                    client_order_id TEXT NOT NULL UNIQUE,
                    status TEXT NOT NULL,
                    reserved_notional TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    error TEXT
                );
                """
            )
            copy_arm_columns = {
                row["name"]
                for row in self._connection.execute(
                    "PRAGMA table_info(copy_arms)"
                ).fetchall()
            }
            if "baseline_source_id" not in copy_arm_columns:
                self._connection.execute(
                    "ALTER TABLE copy_arms ADD COLUMN baseline_source_id TEXT"
                )

    def add_signal(
        self,
        source_id: str,
        pair: str,
        payload: dict[str, Any],
        *,
        status: str = "received",
        error: str | None = None,
    ) -> bool:
        """Insert a signal once; return ``False`` for a duplicate source id."""

        received = datetime.now(UTC)
        received_at = received.isoformat()
        safe_payload = dict(payload)
        # The desktop terminal owns this deadline.  CryptET's displayed "Till"
        # value remains in ``close_at`` for audit purposes, but it cannot shorten
        # or extend the four-hour lifecycle promised by the copying engine.
        safe_payload["terminal_expires_at"] = (
            received + SIGNAL_LIFETIME
        ).isoformat()
        # Execution times are trusted only when the broker/exchange later
        # supplies exact evidence through update_signal_execution.
        safe_payload["opened_at"] = None
        safe_payload["entry_filled_at"] = None
        safe_payload["exit_filled_at"] = None
        with self._lock, self._connection:
            cursor = self._connection.execute(
                """
                INSERT OR IGNORE INTO signals
                    (source_id, pair, received_at, status, payload_json, error)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    source_id,
                    pair,
                    received_at,
                    status,
                    json.dumps(
                        safe_payload, ensure_ascii=False, separators=(",", ":")
                    ),
                    error,
                ),
            )
            return cursor.rowcount == 1

    def get_signal(self, source_id: str) -> dict[str, Any] | None:
        """Return one exact signal, including its trusted four-hour deadline."""

        identifier = str(source_id).strip()
        if not identifier or len(identifier) > 4096:
            return None
        with self._lock:
            row = self._connection.execute(
                """
                SELECT source_id, pair, received_at, status, payload_json, error
                FROM signals WHERE source_id = ?
                """,
                (identifier,),
            ).fetchone()
        return None if row is None else self._signal_row(row)

    def update_signal_status(
        self, source_id: str, status: str, error: str | None = None
    ) -> None:
        with self._lock, self._connection:
            self._connection.execute(
                "UPDATE signals SET status = ?, error = ? WHERE source_id = ?",
                (status, error, source_id),
            )

    def update_signal_execution(
        self,
        source_id: str,
        *,
        reserved_notional: str | None = None,
        execution_mode: str | None = None,
        client_order_id: str | None = None,
        exchange_order_id: str | None = None,
        position_id: str | None = None,
        leverage: int | str | None = None,
        margin_mode: str | None = None,
        quantity: str | None = None,
        entry_fill_price: str | None = None,
        opened_at: str | None = None,
        entry_filled_at: str | None = None,
        exit_filled_at: str | None = None,
    ) -> None:
        """Persist credential-free identifiers needed for safe reconciliation."""

        changes = {
            key: value
            for key, value in {
                "reserved_notional": reserved_notional,
                "execution_mode": execution_mode,
                "client_order_id": client_order_id,
                "exchange_order_id": exchange_order_id,
                "position_id": position_id,
                "leverage": leverage,
                "margin_mode": margin_mode,
                "quantity": quantity,
                "entry_fill_price": entry_fill_price,
                "opened_at": opened_at,
                "entry_filled_at": entry_filled_at,
                "exit_filled_at": exit_filled_at,
            }.items()
            if value is not None
        }
        if not changes:
            return
        with self._lock, self._connection:
            row = self._connection.execute(
                "SELECT payload_json FROM signals WHERE source_id = ?", (source_id,)
            ).fetchone()
            if row is None:
                return
            payload = json.loads(row["payload_json"])
            if position_id is not None and not payload.get("position_id"):
                # list_positions can lag behind an exact order/fill response.
                # Remember when this immutable link was first discovered so a
                # transiently invisible position is never treated as closed.
                changes["position_linked_at"] = utc_now_iso()
            # These are execution timestamps, not observation timestamps.
            # Keep the earliest exact opening fill and the first confirmed
            # completion timestamps. Later polling must never replace them
            # with received_at or a local reconciliation time.
            if payload.get("opened_at") and changes.get("opened_at"):
                try:
                    existing_open = datetime.fromisoformat(
                        str(payload["opened_at"])
                    )
                    candidate_open = datetime.fromisoformat(
                        str(changes["opened_at"])
                    )
                except (TypeError, ValueError):
                    changes.pop("opened_at", None)
                else:
                    if existing_open.tzinfo is None:
                        existing_open = existing_open.replace(tzinfo=UTC)
                    if candidate_open.tzinfo is None:
                        candidate_open = candidate_open.replace(tzinfo=UTC)
                    if candidate_open >= existing_open:
                        changes.pop("opened_at", None)
            for timestamp_key in ("entry_filled_at", "exit_filled_at"):
                if payload.get(timestamp_key):
                    changes.pop(timestamp_key, None)
            payload.update(changes)
            self._connection.execute(
                "UPDATE signals SET payload_json = ? WHERE source_id = ?",
                (
                    json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                    source_id,
                ),
            )

    def transition_signal_terminal(
        self,
        source_id: str,
        *,
        status: str,
        closure_reason: str,
        closed_at: str,
        close_price: str | None = None,
        realized_pnl: str | None = None,
        error: str | None = None,
        expected_statuses: tuple[str, ...] = (
            "submitted",
            "submitting",
            "uncertain",
        ),
    ) -> bool:
        """Atomically commit the first terminal reason for one signal.

        Returning ``False`` is an idempotent no-op: either another terminal
        factor won the race, or the signal is not in an execution state.  The
        payload and status column are updated in one SQLite transaction.
        """

        clean_status = str(status).strip()
        clean_reason = str(closure_reason).strip()
        if clean_status not in TERMINAL_SIGNAL_STATUSES:
            raise ValueError("invalid terminal signal status")
        if clean_reason not in {
            "take_profit",
            "stop_loss",
            "provider_executed",
            "provider_cancelled",
            "signal_timeout",
            "operator",
        }:
            raise ValueError("invalid signal closure reason")
        allowed = tuple(
            str(item).strip()
            for item in expected_statuses
            if str(item).strip()
        )
        if not allowed:
            raise ValueError("expected_statuses cannot be empty")

        with self._lock, self._connection:
            row = self._connection.execute(
                "SELECT status, payload_json FROM signals WHERE source_id = ?",
                (str(source_id),),
            ).fetchone()
            if row is None or str(row["status"]) not in allowed:
                return False
            payload = json.loads(row["payload_json"])
            if payload.get("closure_reason"):
                return False
            payload.update(
                {
                    "closure_reason": clean_reason,
                    "closed_at": str(closed_at),
                    "close_price": close_price,
                    "realized_pnl": realized_pnl,
                }
            )
            cursor = self._connection.execute(
                """
                UPDATE signals
                SET status = ?, error = ?, payload_json = ?
                WHERE source_id = ? AND status = ?
                """,
                (
                    clean_status,
                    error,
                    json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                    str(source_id),
                    str(row["status"]),
                ),
            )
            return cursor.rowcount == 1

    def update_signal_provider_state(
        self,
        source_id: str,
        *,
        provider_state: str,
        checked_at: str,
        entry_price: str | None = None,
        exit_price: str | None = None,
        result_points: str | None = None,
    ) -> None:
        """Persist a sanitized lifecycle observation from the CryptET page."""

        clean_state = str(provider_state).strip().lower()
        if clean_state not in {
            "active",
            "executed",
            "cancelled",
            "delayed",
            "unknown",
        }:
            raise ValueError("invalid provider state")
        with self._lock, self._connection:
            row = self._connection.execute(
                "SELECT payload_json FROM signals WHERE source_id = ?", (source_id,)
            ).fetchone()
            if row is None:
                return
            payload = json.loads(row["payload_json"])
            payload.update(
                {
                    "provider_state": clean_state,
                    "provider_checked_at": str(checked_at),
                    "provider_entry_price": entry_price,
                    "provider_exit_price": exit_price,
                    "provider_result_points": result_points,
                }
            )
            self._connection.execute(
                "UPDATE signals SET payload_json = ? WHERE source_id = ?",
                (
                    json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                    source_id,
                ),
            )

    def has_signal(self, source_id: str) -> bool:
        with self._lock:
            row = self._connection.execute(
                "SELECT 1 FROM signals WHERE source_id = ? LIMIT 1", (source_id,)
            ).fetchone()
        return row is not None

    def list_signals(self, limit: int = 100) -> list[dict[str, Any]]:
        safe_limit = min(max(int(limit), 1), 500)
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT source_id, pair, received_at, status, payload_json, error
                FROM signals ORDER BY received_at DESC LIMIT ?
                """,
                (safe_limit,),
            ).fetchall()
        return [self._signal_row(row) for row in rows]

    def list_signals_by_status(self, status: str) -> list[dict[str, Any]]:
        """Return every outstanding signal with an exact status.

        This intentionally has no arbitrary display limit: provider deadlines are
        safety obligations and must not disappear behind newer history rows.
        """

        clean_status = str(status).strip()
        if not clean_status or len(clean_status) > 40:
            raise ValueError("invalid signal status")
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT source_id, pair, received_at, status, payload_json, error
                FROM signals WHERE status = ? ORDER BY received_at ASC
                """,
                (clean_status,),
            ).fetchall()
        return [self._signal_row(row) for row in rows]

    def list_active_execution_signals(
        self, execution_mode: str, limit: int = 500
    ) -> list[dict[str, Any]]:
        """Return bounded active executions for one exact terminal mode."""

        mode = str(execution_mode).strip().casefold()
        if mode not in {"paper", "testnet", "live"}:
            raise ValueError("invalid execution mode")
        safe_limit = min(max(int(limit), 1), 500)
        status_placeholders = ",".join("?" for _ in ACTIVE_EXECUTION_STATUSES)
        with self._lock:
            rows = self._connection.execute(
                f"""
                SELECT source_id, pair, received_at, status, payload_json, error
                FROM signals
                WHERE status IN ({status_placeholders})
                  AND json_extract(payload_json, '$.execution_mode') = ?
                  AND (
                    NULLIF(json_extract(payload_json, '$.position_id'), '') IS NOT NULL
                    OR NULLIF(json_extract(payload_json, '$.exchange_order_id'), '') IS NOT NULL
                    OR NULLIF(json_extract(payload_json, '$.client_order_id'), '') IS NOT NULL
                  )
                ORDER BY received_at DESC
                LIMIT ?
                """,
                (*ACTIVE_EXECUTION_STATUSES, mode, safe_limit),
            ).fetchall()
        return [self._signal_row(row) for row in rows]

    def list_closed_position_signals(
        self, limit: int = 500
    ) -> list[dict[str, Any]]:
        """Return bounded terminal signals with an exact position identity."""

        safe_limit = min(max(int(limit), 1), 500)
        statuses = tuple(sorted(TERMINAL_SIGNAL_STATUSES))
        placeholders = ",".join("?" for _ in statuses)
        with self._lock:
            rows = self._connection.execute(
                f"""
                SELECT source_id, pair, received_at, status, payload_json, error
                FROM signals
                WHERE status IN ({placeholders})
                  AND NULLIF(json_extract(payload_json, '$.execution_mode'), '') IS NOT NULL
                  AND NULLIF(json_extract(payload_json, '$.position_id'), '') IS NOT NULL
                  AND (
                    NULLIF(json_extract(payload_json, '$.opened_at'), '') IS NOT NULL
                    OR NULLIF(json_extract(payload_json, '$.entry_filled_at'), '') IS NOT NULL
                  )
                  AND NULLIF(json_extract(payload_json, '$.closed_at'), '') IS NOT NULL
                  AND NULLIF(json_extract(payload_json, '$.closure_reason'), '') IS NOT NULL
                ORDER BY COALESCE(
                    json_extract(payload_json, '$.closed_at'),
                    received_at
                ) DESC
                LIMIT ?
                """,
                (*statuses, safe_limit),
            ).fetchall()
        return [self._signal_row(row) for row in rows]

    def list_signals_for_pair(
        self, pair: str, limit: int = 100
    ) -> list[dict[str, Any]]:
        """Return newest-first CryptET history for one normalized pair."""

        symbol = str(pair).strip().upper()
        if not 5 <= len(symbol) <= 24 or not symbol.isalnum():
            raise ValueError("invalid trading pair")
        safe_limit = min(max(int(limit), 1), 500)
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT source_id, pair, received_at, status, payload_json, error
                FROM signals
                WHERE pair = ?
                ORDER BY received_at DESC
                LIMIT ?
                """,
                (symbol, safe_limit),
            ).fetchall()
        return [self._signal_row(row) for row in rows]

    def set_copy_arm(
        self,
        pair: str,
        *,
        enabled: bool,
        armed_after: str,
        baseline_source_id: str | None = None,
    ) -> dict[str, Any]:
        """Persist one pair's copy selection without storing any credential."""

        symbol = str(pair).strip().upper()
        if not 5 <= len(symbol) <= 24 or not symbol.isalnum():
            raise ValueError("invalid trading pair")
        try:
            parsed = datetime.fromisoformat(str(armed_after))
        except (TypeError, ValueError) as exc:
            raise ValueError("invalid arm timestamp") from exc
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        trusted_timestamp = parsed.astimezone(UTC).isoformat()
        updated_at = utc_now_iso()
        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT INTO copy_arms
                    (pair, enabled, armed_after, baseline_source_id, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(pair) DO UPDATE SET
                    enabled = excluded.enabled,
                    armed_after = excluded.armed_after,
                    baseline_source_id = excluded.baseline_source_id,
                    updated_at = excluded.updated_at
                """,
                (
                    symbol,
                    int(bool(enabled)),
                    trusted_timestamp,
                    str(baseline_source_id).strip() or None
                    if baseline_source_id is not None
                    else None,
                    updated_at,
                ),
            )
        return {
            "symbol": symbol,
            "pair": symbol,
            "enabled": bool(enabled),
            "armed_after": trusted_timestamp,
            "baseline_source_id": (
                str(baseline_source_id).strip() or None
                if baseline_source_id is not None
                else None
            ),
            "skip_current": True,
            "updated_at": updated_at,
        }

    def get_copy_arm(self, pair: str) -> dict[str, Any] | None:
        symbol = str(pair).strip().upper()
        if not 5 <= len(symbol) <= 24 or not symbol.isalnum():
            raise ValueError("invalid trading pair")
        with self._lock:
            row = self._connection.execute(
                """
                SELECT pair, enabled, armed_after, baseline_source_id, updated_at
                FROM copy_arms WHERE pair = ?
                """,
                (symbol,),
            ).fetchone()
        return None if row is None else self._copy_arm_row(row)

    def list_copy_arms(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT pair, enabled, armed_after, baseline_source_id, updated_at
                FROM copy_arms ORDER BY pair ASC
                """
            ).fetchall()
        return [self._copy_arm_row(row) for row in rows]

    @staticmethod
    def _copy_arm_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "symbol": row["pair"],
            "pair": row["pair"],
            "enabled": bool(row["enabled"]),
            "armed_after": row["armed_after"],
            "baseline_source_id": row["baseline_source_id"],
            "skip_current": True,
            "updated_at": row["updated_at"],
        }

    def add_manual_order_intent(
        self,
        intent_id: str,
        *,
        execution_mode: str,
        pair: str,
        client_order_id: str,
        reserved_notional: str,
        payload: dict[str, Any],
        status: str = "submitting",
    ) -> None:
        """Durably reserve one manual external mutation before it is attempted."""

        now = utc_now_iso()
        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT INTO manual_order_intents
                    (intent_id, created_at, updated_at, execution_mode, pair,
                     client_order_id, status, reserved_notional, payload_json, error)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
                """,
                (
                    str(intent_id),
                    now,
                    now,
                    str(execution_mode),
                    str(pair),
                    str(client_order_id),
                    str(status),
                    str(reserved_notional),
                    json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                ),
            )

    def update_manual_order_intent(
        self,
        intent_id: str,
        status: str,
        *,
        error: str | None = None,
        result: dict[str, Any] | None = None,
    ) -> None:
        with self._lock, self._connection:
            if result is not None:
                row = self._connection.execute(
                    """
                    SELECT payload_json FROM manual_order_intents
                    WHERE intent_id = ?
                    """,
                    (str(intent_id),),
                ).fetchone()
                if row is not None:
                    payload = json.loads(row["payload_json"])
                    payload["result"] = result
                    self._connection.execute(
                        """
                        UPDATE manual_order_intents
                        SET updated_at = ?, status = ?, error = ?, payload_json = ?
                        WHERE intent_id = ?
                        """,
                        (
                            utc_now_iso(),
                            str(status),
                            error,
                            json.dumps(
                                payload,
                                ensure_ascii=False,
                                separators=(",", ":"),
                            ),
                            str(intent_id),
                        ),
                    )
                    return
            self._connection.execute(
                """
                UPDATE manual_order_intents
                SET updated_at = ?, status = ?, error = ?
                WHERE intent_id = ?
                """,
                (utc_now_iso(), str(status), error, str(intent_id)),
            )

    def list_manual_order_intents(
        self, statuses: tuple[str, ...] | None = None
    ) -> list[dict[str, Any]]:
        with self._lock:
            if statuses:
                placeholders = ",".join("?" for _ in statuses)
                rows = self._connection.execute(
                    f"""
                    SELECT * FROM manual_order_intents
                    WHERE status IN ({placeholders})
                    ORDER BY created_at ASC
                    """,
                    tuple(str(item) for item in statuses),
                ).fetchall()
            else:
                rows = self._connection.execute(
                    """
                    SELECT * FROM manual_order_intents
                    ORDER BY created_at DESC
                    """
                ).fetchall()
        items: list[dict[str, Any]] = []
        for row in rows:
            payload = json.loads(row["payload_json"])
            payload.update(
                {
                    "intent_id": row["intent_id"],
                    "created_at": row["created_at"],
                    "updated_at": row["updated_at"],
                    "execution_mode": row["execution_mode"],
                    "pair": row["pair"],
                    "client_order_id": row["client_order_id"],
                    "status": row["status"],
                    "reserved_notional": row["reserved_notional"],
                    "error": row["error"],
                }
            )
            items.append(payload)
        return items

    @staticmethod
    def _signal_row(row: sqlite3.Row) -> dict[str, Any]:
        payload = json.loads(row["payload_json"])
        payload.setdefault("opened_at", None)
        payload.setdefault("entry_filled_at", None)
        payload.setdefault("exit_filled_at", None)
        if not payload.get("terminal_expires_at"):
            # Backward-compatible migration for existing installations.  The
            # persisted received_at column makes this derivation stable across
            # restarts without rewriting user history on read.
            try:
                received = datetime.fromisoformat(str(row["received_at"]))
                if received.tzinfo is None:
                    received = received.replace(tzinfo=UTC)
                payload["terminal_expires_at"] = (
                    received.astimezone(UTC) + SIGNAL_LIFETIME
                ).isoformat()
            except (TypeError, ValueError):
                payload["terminal_expires_at"] = None
        if not payload.get("closure_reason"):
            legacy_reason = {
                "provider_executed": "provider_executed",
                "provider_cancelled": "provider_cancelled",
                "expired": "signal_timeout",
            }.get(str(row["status"]))
            if legacy_reason is not None:
                payload["closure_reason"] = legacy_reason
        payload.update(
            {
                "source_id": row["source_id"],
                "pair": row["pair"],
                "received_at": row["received_at"],
                "status": row["status"],
                "error": row["error"],
            }
        )
        return payload

    def add_event(
        self,
        level: str,
        kind: str,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> int:
        with self._lock, self._connection:
            cursor = self._connection.execute(
                """
                INSERT INTO events
                    (created_at, level, kind, message, details_json)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    utc_now_iso(),
                    level,
                    kind,
                    message,
                    json.dumps(details or {}, ensure_ascii=False, separators=(",", ":")),
                ),
            )
            return int(cursor.lastrowid)

    def list_events(self, limit: int = 200) -> list[dict[str, Any]]:
        safe_limit = min(max(int(limit), 1), 1000)
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT id, created_at, level, kind, message, details_json
                FROM events ORDER BY id DESC LIMIT ?
                """,
                (safe_limit,),
            ).fetchall()
        return [
            {
                "id": row["id"],
                "created_at": row["created_at"],
                "level": row["level"],
                "kind": row["kind"],
                "message": row["message"],
                "details": json.loads(row["details_json"]),
            }
            for row in rows
        ]

    def close(self) -> None:
        with self._lock:
            self._connection.close()
