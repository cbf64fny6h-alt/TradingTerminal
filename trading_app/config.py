"""Credential-free JSON configuration with atomic replacement writes."""

from __future__ import annotations

import json
import os
import stat
import tempfile
import threading
from pathlib import Path
from typing import Any, Mapping

from .models import AppConfig, TradingModelError


class ConfigError(RuntimeError):
    """Raised when terminal configuration cannot be read or safely written."""


_SENSITIVE_KEY_MARKERS = (
    "api_key",
    "apikey",
    "api_secret",
    "secret",
    "password",
    "passphrase",
    "access_token",
    "refresh_token",
    "credential",
    "credentials",
    "private_key",
    "login",
)


class ConfigStore:
    """Read and atomically persist :class:`~trading_app.models.AppConfig`.

    Secrets are rejected recursively before either loading or writing.  Exchange
    and CryptET credentials belong in :mod:`trading_app.credentials`, never in
    this file.
    """

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = Path(path).expanduser()
        self._lock = threading.RLock()

    def exists(self) -> bool:
        """Return whether a configuration file currently exists."""

        return self.path.is_file()

    def load(self, *, default: AppConfig | None = None) -> AppConfig:
        """Load validated config, returning a default when the file is absent."""

        with self._lock:
            if not self.path.exists():
                return default or AppConfig()
            if not self.path.is_file():
                raise ConfigError(f"Configuration path is not a file: {self.path}")
            try:
                raw = self.path.read_text(encoding="utf-8")
                data = json.loads(raw)
            except OSError as exc:
                raise ConfigError(f"Cannot read configuration: {self.path}") from exc
            except json.JSONDecodeError as exc:
                raise ConfigError(
                    f"Invalid configuration JSON at line {exc.lineno}, column {exc.colno}"
                ) from exc

            if not isinstance(data, Mapping):
                raise ConfigError("Configuration root must be a JSON object")
            _assert_no_secrets(data)
            # v0.2 allowed a five-minute source cadence.  v0.3 guarantees the
            # user's requested at-least-once-per-minute monitoring while
            # preserving every other persisted setting.
            raw_interval = data.get("poll_interval_seconds")
            if (
                isinstance(raw_interval, (int, float))
                and not isinstance(raw_interval, bool)
                and 60 < raw_interval <= 300
            ):
                data = dict(data)
                data["poll_interval_seconds"] = 60
            try:
                return AppConfig.from_dict(data)
            except (TradingModelError, TypeError, ValueError) as exc:
                raise ConfigError(f"Invalid configuration: {exc}") from exc

    def save(self, config: AppConfig | Mapping[str, Any]) -> AppConfig:
        """Validate and atomically persist config with owner-only permissions."""

        validated = _coerce_config(config)
        payload = validated.to_dict()
        _assert_no_secrets(payload)

        with self._lock:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            except OSError as exc:
                raise ConfigError(
                    f"Cannot create configuration directory: {self.path.parent}"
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
                    os.chmod(temporary_path, stat.S_IRUSR | stat.S_IWUSR)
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
                raise ConfigError(f"Cannot save configuration: {self.path}") from exc
        return validated

    def update(self, **changes: Any) -> AppConfig:
        """Merge top-level fields, validate, save, and return the new config."""

        with self._lock:
            current = self.load().to_dict()
            current.update(changes)
            return self.save(current)

    def reset(self) -> AppConfig:
        """Replace the file with conservative defaults."""

        return self.save(AppConfig())


def load_config(
    path: str | os.PathLike[str], *, default: AppConfig | None = None
) -> AppConfig:
    """Convenience wrapper around :meth:`ConfigStore.load`."""

    return ConfigStore(path).load(default=default)


def save_config(
    path: str | os.PathLike[str], config: AppConfig | Mapping[str, Any]
) -> AppConfig:
    """Convenience wrapper around :meth:`ConfigStore.save`."""

    return ConfigStore(path).save(config)


def _coerce_config(config: AppConfig | Mapping[str, Any]) -> AppConfig:
    if isinstance(config, AppConfig):
        return config
    if isinstance(config, Mapping):
        _assert_no_secrets(config)
        try:
            return AppConfig.from_dict(config)
        except (TradingModelError, TypeError, ValueError) as exc:
            raise ConfigError(f"Invalid configuration: {exc}") from exc
    raise ConfigError("config must be AppConfig or a mapping")


def _assert_no_secrets(value: Any, path: tuple[str, ...] = ()) -> None:
    if isinstance(value, Mapping):
        for raw_key, nested_value in value.items():
            key = str(raw_key)
            normalized = key.casefold().replace("-", "_").replace(" ", "_")
            if any(marker in normalized for marker in _SENSITIVE_KEY_MARKERS):
                location = ".".join((*path, key))
                raise ConfigError(
                    f"Secret-like field {location!r} is forbidden in configuration"
                )
            _assert_no_secrets(nested_value, (*path, key))
    elif isinstance(value, (list, tuple)):
        for index, nested_value in enumerate(value):
            _assert_no_secrets(nested_value, (*path, str(index)))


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
    "ConfigError",
    "ConfigStore",
    "load_config",
    "save_config",
]
