"""Crash-safe JSON persistence for the credential-free Paper broker state."""

from __future__ import annotations

import json
import os
import tempfile
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any


class PaperStoreError(RuntimeError):
    """Raised when Paper state cannot be read or committed safely."""


class AtomicJSONPaperStore:
    """Persist one JSON object using an fsync + atomic-replace commit.

    A failed write leaves the previously committed file intact.  Loading a
    malformed file raises instead of silently replacing trading history with a
    fresh account.
    """

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()

    def load(self) -> dict[str, Any] | None:
        """Return the last committed object, or ``None`` if it never existed."""

        with self._lock:
            try:
                raw = self.path.read_text(encoding="utf-8")
            except FileNotFoundError:
                return None
            except OSError as exc:
                raise PaperStoreError("Не удалось прочитать состояние Paper") from exc
            try:
                payload = json.loads(raw)
            except (json.JSONDecodeError, UnicodeError) as exc:
                raise PaperStoreError(
                    "Файл состояния Paper повреждён; данные не были сброшены"
                ) from exc
            if not isinstance(payload, dict):
                raise PaperStoreError("Состояние Paper должно быть JSON-объектом")
            return payload

    def save(self, payload: Mapping[str, Any]) -> None:
        """Atomically replace the committed state with ``payload``."""

        if not isinstance(payload, Mapping):
            raise TypeError("payload must be a mapping")
        try:
            encoded = json.dumps(
                dict(payload),
                ensure_ascii=False,
                allow_nan=False,
                separators=(",", ":"),
                sort_keys=True,
            ).encode("utf-8")
        except (TypeError, ValueError) as exc:
            raise PaperStoreError("Состояние Paper нельзя сериализовать") from exc

        with self._lock:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise PaperStoreError(
                    "Не удалось создать каталог состояния Paper"
                ) from exc

            temporary_path: Path | None = None
            try:
                descriptor, raw_path = tempfile.mkstemp(
                    prefix=f".{self.path.name}.",
                    suffix=".tmp",
                    dir=self.path.parent,
                )
                temporary_path = Path(raw_path)
                try:
                    os.fchmod(descriptor, 0o600)
                    with os.fdopen(descriptor, "wb") as stream:
                        stream.write(encoded)
                        stream.flush()
                        os.fsync(stream.fileno())
                except Exception:
                    try:
                        os.close(descriptor)
                    except OSError:
                        pass
                    raise

                os.replace(temporary_path, self.path)
                temporary_path = None
                try:
                    directory_descriptor = os.open(
                        self.path.parent, os.O_RDONLY
                    )
                    try:
                        os.fsync(directory_descriptor)
                    finally:
                        os.close(directory_descriptor)
                except OSError:
                    # The data file itself has already been flushed and replaced.
                    # Some filesystems do not support syncing directory handles.
                    pass
            except OSError as exc:
                raise PaperStoreError(
                    "Не удалось сохранить состояние Paper"
                ) from exc
            finally:
                if temporary_path is not None:
                    try:
                        temporary_path.unlink()
                    except FileNotFoundError:
                        pass
                    except OSError:
                        pass


__all__ = ["AtomicJSONPaperStore", "PaperStoreError"]
