"""Durable, credential-free preferences for the packaged terminal UI.

The native macOS shell serves the web UI from a different loopback port on
each launch, so browser-origin storage is not a reliable persistence layer.
This store keeps only harmless presentation choices next to ``config.json``.
"""

from __future__ import annotations

import json
import os
import stat
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping


ALLOWED_INDICATORS = ("MA", "EMA", "BOLL", "SAR", "AVL")
ALLOWED_TIMEFRAMES = ("1m", "5m", "15m", "1h", "4h", "1d")
ALLOWED_REFRESH_INTERVALS = (1_000, 2_000, 5_000)
_STORAGE_SCHEMA = "cryptet-ui-preferences"
_STORAGE_VERSION = 1
_PREFERENCE_FIELDS = {
    "manual_symbol",
    "manual_market",
    "manual_timeframe",
    "active_indicators",
    "sidebar_collapsed",
    "chart_refresh_ms",
    "saved_manual_leverage",
}


class UIPreferencesStoreError(RuntimeError):
    """Raised when UI preferences are invalid or cannot be persisted."""


@dataclass(frozen=True, slots=True)
class UIPreferences:
    """Validated preferences safe to expose through the local HTTP API."""

    manual_symbol: str = "BTCUSDT"
    manual_market: str = "futures"
    manual_timeframe: str = "15m"
    active_indicators: tuple[str, ...] = ()
    sidebar_collapsed: bool = False
    chart_refresh_ms: int = 2_000
    saved_manual_leverage: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "manual_symbol": self.manual_symbol,
            "manual_market": self.manual_market,
            "manual_timeframe": self.manual_timeframe,
            "active_indicators": list(self.active_indicators),
            "sidebar_collapsed": self.sidebar_collapsed,
            "chart_refresh_ms": self.chart_refresh_ms,
            "saved_manual_leverage": self.saved_manual_leverage,
        }

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "UIPreferences":
        if set(map(str, value.keys())) != _PREFERENCE_FIELDS:
            raise UIPreferencesStoreError(
                "UI preferences contain missing or unsupported fields"
            )

        manual_symbol = _normalize_symbol(value.get("manual_symbol"))
        manual_market = value.get("manual_market")
        if manual_market not in {"spot", "futures"}:
            raise UIPreferencesStoreError(
                "manual_market must be spot or futures"
            )

        manual_timeframe = value.get("manual_timeframe")
        if manual_timeframe not in ALLOWED_TIMEFRAMES:
            raise UIPreferencesStoreError("manual_timeframe is unsupported")

        raw_indicators = value.get("active_indicators")
        if not isinstance(raw_indicators, (list, tuple)):
            raise UIPreferencesStoreError(
                "active_indicators must be an array"
            )
        indicators: list[str] = []
        for indicator in raw_indicators:
            if (
                not isinstance(indicator, str)
                or indicator not in ALLOWED_INDICATORS
            ):
                raise UIPreferencesStoreError(
                    "active_indicators contains an unsupported indicator"
                )
            if indicator in indicators:
                raise UIPreferencesStoreError(
                    "active_indicators must not contain duplicates"
                )
            indicators.append(indicator)

        sidebar_collapsed = value.get("sidebar_collapsed")
        if not isinstance(sidebar_collapsed, bool):
            raise UIPreferencesStoreError(
                "sidebar_collapsed must be a boolean"
            )

        chart_refresh_ms = value.get("chart_refresh_ms")
        if (
            isinstance(chart_refresh_ms, bool)
            or not isinstance(chart_refresh_ms, int)
            or chart_refresh_ms not in ALLOWED_REFRESH_INTERVALS
        ):
            raise UIPreferencesStoreError(
                "chart_refresh_ms must be 1000, 2000 or 5000"
            )

        leverage = value.get("saved_manual_leverage")
        if leverage is not None and (
            isinstance(leverage, bool)
            or not isinstance(leverage, int)
            or not 1 <= leverage <= 1_000
        ):
            raise UIPreferencesStoreError(
                "saved_manual_leverage must be null or an integer from 1 to 1000"
            )

        return cls(
            manual_symbol=manual_symbol,
            manual_market=manual_market,
            manual_timeframe=manual_timeframe,
            active_indicators=tuple(indicators),
            sidebar_collapsed=sidebar_collapsed,
            chart_refresh_ms=chart_refresh_ms,
            saved_manual_leverage=leverage,
        )


class UIPreferencesStore:
    """Load and atomically replace one owner-readable preferences document."""

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = Path(path).expanduser()
        self._lock = threading.RLock()

    def load(self) -> UIPreferences:
        with self._lock:
            if not self.path.exists():
                return UIPreferences()
            if not self.path.is_file():
                raise UIPreferencesStoreError(
                    "UI preferences path is not a file"
                )
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError) as exc:
                raise UIPreferencesStoreError(
                    "Cannot read the local UI preferences"
                ) from exc
            if (
                not isinstance(raw, Mapping)
                or set(map(str, raw.keys()))
                != {"schema", "version", "preferences"}
                or raw.get("schema") != _STORAGE_SCHEMA
                or raw.get("version") != _STORAGE_VERSION
                or isinstance(raw.get("version"), bool)
                or not isinstance(raw.get("preferences"), Mapping)
            ):
                raise UIPreferencesStoreError(
                    "Local UI preferences have an unsupported format"
                )
            return UIPreferences.from_mapping(raw["preferences"])

    def save(
        self, preferences: UIPreferences | Mapping[str, Any]
    ) -> UIPreferences:
        if isinstance(preferences, UIPreferences):
            validated = preferences
        elif isinstance(preferences, Mapping):
            validated = UIPreferences.from_mapping(preferences)
        else:
            raise UIPreferencesStoreError(
                "UI preferences must be an object"
            )
        payload = {
            "schema": _STORAGE_SCHEMA,
            "version": _STORAGE_VERSION,
            "preferences": validated.to_dict(),
        }

        with self._lock:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            except OSError as exc:
                raise UIPreferencesStoreError(
                    "Cannot create the UI preferences directory"
                ) from exc

            temporary_path: Path | None = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="w",
                    encoding="utf-8",
                    newline="\n",
                    prefix=f".{self.path.name}.",
                    suffix=".tmp",
                    dir=self.path.parent,
                    delete=False,
                ) as handle:
                    temporary_path = Path(handle.name)
                    os.chmod(
                        temporary_path,
                        stat.S_IRUSR | stat.S_IWUSR,
                    )
                    json.dump(
                        payload,
                        handle,
                        ensure_ascii=False,
                        indent=2,
                        sort_keys=True,
                        allow_nan=False,
                    )
                    handle.write("\n")
                    handle.flush()
                    os.fsync(handle.fileno())

                os.replace(temporary_path, self.path)
                temporary_path = None
                os.chmod(self.path, stat.S_IRUSR | stat.S_IWUSR)
                _fsync_directory(self.path.parent)
            except (OSError, TypeError, ValueError) as exc:
                if temporary_path is not None:
                    try:
                        temporary_path.unlink(missing_ok=True)
                    except OSError:
                        pass
                raise UIPreferencesStoreError(
                    "Cannot save the local UI preferences"
                ) from exc
        return validated


def _normalize_symbol(value: Any) -> str:
    if not isinstance(value, str):
        raise UIPreferencesStoreError("manual_symbol must be a string")
    symbol = (
        value.replace("/", "")
        .replace("_", "")
        .replace("-", "")
        .upper()
        .strip()
    )
    if (
        not 5 <= len(symbol) <= 20
        or not symbol.isalnum()
        or not symbol.endswith("USDT")
    ):
        raise UIPreferencesStoreError(
            "manual_symbol must be an alphanumeric USDT pair"
        )
    return symbol


def _fsync_directory(directory: Path) -> None:
    flags = os.O_RDONLY
    if hasattr(os, "O_DIRECTORY"):
        flags |= os.O_DIRECTORY
    try:
        descriptor = os.open(directory, flags)
    except OSError:
        return
    try:
        os.fsync(descriptor)
    except OSError:
        pass
    finally:
        os.close(descriptor)


__all__ = [
    "ALLOWED_INDICATORS",
    "ALLOWED_REFRESH_INTERVALS",
    "ALLOWED_TIMEFRAMES",
    "UIPreferences",
    "UIPreferencesStore",
    "UIPreferencesStoreError",
]
