"""Credential stores that keep secrets out of config files and API responses.

Only backend exchange/source clients should call ``get_credentials``.  UI status
handlers should expose only ``has_credentials`` and must never serialize the
returned tuple or include it in logs.
"""

from __future__ import annotations

import json
import subprocess
import threading
from abc import ABC, abstractmethod
from typing import Final


class CredentialStoreError(RuntimeError):
    """Raised when credentials cannot be validated or accessed safely."""


class CredentialStoreUnavailable(CredentialStoreError):
    """Raised when the operating-system credential provider is unavailable."""


class CredentialStore(ABC):
    """Minimal secret-store contract used by backend-only clients."""

    @abstractmethod
    def set_credentials(self, api_key: str, api_secret: str) -> None:
        """Replace the two secret values without returning them."""

    @abstractmethod
    def get_credentials(self) -> tuple[str, str]:
        """Return secrets to trusted backend code only.

        This method must never be called from a response serializer or logger.
        """

    @abstractmethod
    def has_credentials(self) -> bool:
        """Return whether a complete credential pair exists."""

    @abstractmethod
    def delete_credentials(self) -> None:
        """Delete the credential pair if present."""


class KeychainCredentialStore(CredentialStore):
    """Store one credential pair in macOS Keychain via the ``security`` CLI.

    ``service`` identifies the application, while ``account`` separates entries.
    Recommended accounts are ``bingx:paper``, ``bingx:testnet``, ``bingx:live``
    and ``cryptet:premium``.  For CryptET, the tuple represents login/password.
    """

    DEFAULT_SERVICE: Final[str] = "com.cryptet-terminal.credentials"

    def __init__(
        self,
        *,
        service: str = DEFAULT_SERVICE,
        account: str | None = None,
        mode: str | None = None,
        namespace: str = "bingx",
        security_binary: str = "/usr/bin/security",
    ) -> None:
        if account is None:
            safe_mode = (mode or "paper").strip().lower()
            if safe_mode not in {"paper", "testnet", "live"}:
                raise CredentialStoreError("mode must be paper, testnet, or live")
            account = f"{namespace.strip().lower()}:{safe_mode}"
        self.service = _validate_label(service, "service")
        self.account = _validate_label(account, "account")
        self.security_binary = _validate_label(security_binary, "security_binary")
        self._lock = threading.RLock()

    @classmethod
    def for_bingx(
        cls,
        mode: str,
        *,
        service: str = DEFAULT_SERVICE,
        security_binary: str = "/usr/bin/security",
    ) -> "KeychainCredentialStore":
        """Build a store isolated to a BingX execution mode."""

        return cls(
            service=service,
            mode=mode,
            namespace="bingx",
            security_binary=security_binary,
        )

    @classmethod
    def for_cryptet_premium(
        cls,
        *,
        service: str = DEFAULT_SERVICE,
        security_binary: str = "/usr/bin/security",
    ) -> "KeychainCredentialStore":
        """Build a store for the CryptET Premium login/password pair."""

        return cls(
            service=service,
            account="cryptet:premium",
            security_binary=security_binary,
        )

    def set_credentials(self, api_key: str, api_secret: str) -> None:
        first = _validate_secret(api_key, "first credential")
        second = _validate_secret(api_secret, "second credential")
        payload = json.dumps(
            {"version": 1, "first": first, "second": second},
            ensure_ascii=False,
            separators=(",", ":"),
        )
        with self._lock:
            result = self._run(
                "add-generic-password",
                "-U",
                "-a",
                self.account,
                "-s",
                self.service,
                "-w",
                secret_input=f"{payload}\n",
            )
            if result.returncode != 0:
                # Deliberately omit command, stdout, stderr, and payload.
                raise CredentialStoreError("macOS Keychain rejected the credentials")

    def get_credentials(self) -> tuple[str, str]:
        """Retrieve the pair for trusted backend request signing only."""

        with self._lock:
            result = self._run(
                "find-generic-password",
                "-a",
                self.account,
                "-s",
                self.service,
                "-w",
            )
            if result.returncode == 44:
                raise CredentialStoreError("credentials are not configured")
            if result.returncode != 0:
                raise CredentialStoreError("macOS Keychain could not read credentials")
            try:
                data = json.loads(result.stdout.rstrip("\r\n"))
                first = _validate_secret(data["first"], "stored first credential")
                second = _validate_secret(data["second"], "stored second credential")
            except (json.JSONDecodeError, KeyError, TypeError, CredentialStoreError) as exc:
                raise CredentialStoreError("stored credentials are invalid") from exc
            return first, second

    def has_credentials(self) -> bool:
        with self._lock:
            result = self._run(
                "find-generic-password",
                "-a",
                self.account,
                "-s",
                self.service,
            )
            if result.returncode == 0:
                return True
            if result.returncode == 44:
                return False
            raise CredentialStoreError("macOS Keychain could not check credentials")

    def delete_credentials(self) -> None:
        with self._lock:
            result = self._run(
                "delete-generic-password",
                "-a",
                self.account,
                "-s",
                self.service,
            )
            if result.returncode not in {0, 44}:
                raise CredentialStoreError("macOS Keychain could not delete credentials")

    def _run(
        self, *arguments: str, secret_input: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        try:
            return subprocess.run(
                [self.security_binary, *arguments],
                stdin=None if secret_input is not None else subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                input=secret_input,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
                check=False,
            )
        except (FileNotFoundError, PermissionError) as exc:
            raise CredentialStoreUnavailable(
                "macOS security CLI is unavailable"
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise CredentialStoreUnavailable("macOS Keychain timed out") from exc
        except OSError as exc:
            raise CredentialStoreUnavailable("macOS Keychain is unavailable") from exc


class MemoryCredentialStore(CredentialStore):
    """Ephemeral credential store for unit tests and paper-only demonstrations."""

    def __init__(self) -> None:
        self._first: bytearray | None = None
        self._second: bytearray | None = None
        self._lock = threading.RLock()

    def set_credentials(self, api_key: str, api_secret: str) -> None:
        first = _validate_secret(api_key, "first credential").encode("utf-8")
        second = _validate_secret(api_secret, "second credential").encode("utf-8")
        with self._lock:
            self._erase()
            self._first = bytearray(first)
            self._second = bytearray(second)

    def get_credentials(self) -> tuple[str, str]:
        """Retrieve a copy for trusted backend unit-test code only."""

        with self._lock:
            if self._first is None or self._second is None:
                raise CredentialStoreError("credentials are not configured")
            return self._first.decode("utf-8"), self._second.decode("utf-8")

    def has_credentials(self) -> bool:
        with self._lock:
            return self._first is not None and self._second is not None

    def delete_credentials(self) -> None:
        with self._lock:
            self._erase()

    def _erase(self) -> None:
        for secret in (self._first, self._second):
            if secret is not None:
                secret[:] = b"\x00" * len(secret)
        self._first = None
        self._second = None


def _validate_label(value: str, name: str) -> str:
    clean = str(value).strip()
    if not clean or len(clean) > 256 or any(char in clean for char in "\r\n\x00"):
        raise CredentialStoreError(f"invalid {name}")
    return clean


def _validate_secret(value: str, name: str) -> str:
    if not isinstance(value, str):
        raise CredentialStoreError(f"{name} must be text")
    clean = value.strip()
    if not clean or len(clean) > 4096 or any(char in clean for char in "\r\n\x00"):
        raise CredentialStoreError(f"invalid {name}")
    return clean


# Explicit compatibility name used by some callers.
MacOSKeychainCredentialStore = KeychainCredentialStore


__all__ = [
    "CredentialStore",
    "CredentialStoreError",
    "CredentialStoreUnavailable",
    "KeychainCredentialStore",
    "MacOSKeychainCredentialStore",
    "MemoryCredentialStore",
]
