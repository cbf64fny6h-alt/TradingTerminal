"""Credential-free local user profile and bounded avatar storage.

The profile intentionally lives next to, but outside, ``config.json``.  It
contains only display information; BingX and CryptET credentials continue to
belong exclusively to the platform credential store.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import re
import stat
import tempfile
import threading
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping


MAX_AVATAR_BYTES = 2 * 1024 * 1024
MAX_AVATAR_DIMENSION = 4_096
MAX_AVATAR_PIXELS = 16_000_000
MAX_PROFILE_NAME_LENGTH = 80
_AVATAR_FILENAME = re.compile(r"avatar-[0-9a-f]{64}\.(?:png|jpg|webp)\Z")
_DATA_URL = re.compile(
    r"\Adata:(image/(?:png|jpeg|jpg|webp));base64,([A-Za-z0-9+/=\r\n]+)\Z",
    flags=re.IGNORECASE,
)


class ProfileStoreError(RuntimeError):
    """Raised when local profile data is invalid or cannot be persisted."""


@dataclass(frozen=True, slots=True)
class UserProfile:
    first_name: str = ""
    last_name: str = ""
    avatar_filename: str | None = None
    avatar_mime_type: str | None = None
    avatar_size: int | None = None
    avatar_sha256: str | None = None

    @property
    def avatar_configured(self) -> bool:
        return bool(
            self.avatar_filename
            and self.avatar_mime_type
            and self.avatar_size is not None
            and self.avatar_sha256
        )

    def to_api_dict(self) -> dict[str, Any]:
        avatar = {
            "configured": self.avatar_configured,
            "mime_type": self.avatar_mime_type if self.avatar_configured else None,
            "size": self.avatar_size if self.avatar_configured else None,
            "sha256": self.avatar_sha256 if self.avatar_configured else None,
            "url": "/api/profile/avatar" if self.avatar_configured else None,
        }
        return {
            "first_name": self.first_name,
            "last_name": self.last_name,
            "avatar": avatar,
        }

    def to_storage_dict(self) -> dict[str, Any]:
        avatar = None
        if self.avatar_configured:
            avatar = {
                "filename": self.avatar_filename,
                "mime_type": self.avatar_mime_type,
                "size": self.avatar_size,
                "sha256": self.avatar_sha256,
            }
        return {
            "first_name": self.first_name,
            "last_name": self.last_name,
            "avatar": avatar,
        }


class ProfileStore:
    """Atomically persist a small display profile and one validated avatar."""

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = Path(path).expanduser()
        self.avatar_directory = self.path.parent / "profile-assets"
        self._lock = threading.RLock()

    def load(self) -> UserProfile:
        with self._lock:
            if not self.path.exists():
                return UserProfile()
            if not self.path.is_file():
                raise ProfileStoreError("Profile path is not a file")
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError) as exc:
                raise ProfileStoreError("Cannot read the local user profile") from exc
            if not isinstance(raw, Mapping):
                raise ProfileStoreError("Profile root must be a JSON object")
            allowed = {"first_name", "last_name", "avatar"}
            if any(str(key) not in allowed for key in raw):
                raise ProfileStoreError("Profile contains an unsupported field")
            first_name = _clean_name(raw.get("first_name", ""), "first_name")
            last_name = _clean_name(raw.get("last_name", ""), "last_name")
            avatar = raw.get("avatar")
            if avatar is None:
                return UserProfile(first_name=first_name, last_name=last_name)
            if not isinstance(avatar, Mapping):
                raise ProfileStoreError("Profile avatar metadata is invalid")
            if set(map(str, avatar)) != {
                "filename",
                "mime_type",
                "size",
                "sha256",
            }:
                raise ProfileStoreError("Profile avatar metadata is incomplete")
            filename = str(avatar.get("filename") or "")
            mime_type = str(avatar.get("mime_type") or "")
            digest = str(avatar.get("sha256") or "")
            size = avatar.get("size")
            if (
                not _AVATAR_FILENAME.fullmatch(filename)
                or mime_type not in {"image/png", "image/jpeg", "image/webp"}
                or not isinstance(size, int)
                or isinstance(size, bool)
                or not 1 <= size <= MAX_AVATAR_BYTES
                or not re.fullmatch(r"[0-9a-f]{64}", digest)
                or filename.split(".", 1)[0] != f"avatar-{digest}"
            ):
                raise ProfileStoreError("Profile avatar metadata is unsafe")
            path = self.avatar_directory / filename
            try:
                data = path.read_bytes()
            except OSError as exc:
                raise ProfileStoreError("Profile avatar file is unavailable") from exc
            if len(data) != size or hashlib.sha256(data).hexdigest() != digest:
                raise ProfileStoreError("Profile avatar file failed integrity validation")
            detected_mime, _, _ = _validate_avatar_bytes(data)
            if detected_mime != mime_type:
                raise ProfileStoreError("Profile avatar type does not match its metadata")
            return UserProfile(
                first_name=first_name,
                last_name=last_name,
                avatar_filename=filename,
                avatar_mime_type=mime_type,
                avatar_size=size,
                avatar_sha256=digest,
            )

    def save(
        self,
        *,
        first_name: str,
        last_name: str,
        avatar_data_url: str | None = None,
        remove_avatar: bool = False,
    ) -> UserProfile:
        if avatar_data_url is not None and remove_avatar:
            raise ProfileStoreError(
                "Cannot upload and remove the avatar in the same request"
            )
        clean_first = _clean_name(first_name, "first_name")
        clean_last = _clean_name(last_name, "last_name")
        with self._lock:
            # A replacement/removal must be able to recover from a missing or
            # corrupted old avatar.  Only validate the current asset when the
            # caller explicitly asks to preserve it.
            current = (
                self.load()
                if avatar_data_url is None and not remove_avatar
                else UserProfile()
            )
            replacement: tuple[bytes, str, str, str] | None = None
            if avatar_data_url is not None:
                data, supplied_mime = _decode_avatar_data_url(avatar_data_url)
                detected_mime, _, _ = _validate_avatar_bytes(data)
                normalized_supplied = (
                    "image/jpeg" if supplied_mime == "image/jpg" else supplied_mime
                )
                if detected_mime != normalized_supplied:
                    raise ProfileStoreError(
                        "Avatar MIME type does not match its file contents"
                    )
                digest = hashlib.sha256(data).hexdigest()
                extension = {
                    "image/png": "png",
                    "image/jpeg": "jpg",
                    "image/webp": "webp",
                }[detected_mime]
                filename = f"avatar-{digest}.{extension}"
                replacement = data, detected_mime, digest, filename

            if replacement is not None:
                data, mime_type, digest, filename = replacement
                self._write_avatar(filename, data)
                profile = UserProfile(
                    first_name=clean_first,
                    last_name=clean_last,
                    avatar_filename=filename,
                    avatar_mime_type=mime_type,
                    avatar_size=len(data),
                    avatar_sha256=digest,
                )
            elif remove_avatar:
                profile = UserProfile(
                    first_name=clean_first,
                    last_name=clean_last,
                )
            else:
                profile = UserProfile(
                    first_name=clean_first,
                    last_name=clean_last,
                    avatar_filename=current.avatar_filename,
                    avatar_mime_type=current.avatar_mime_type,
                    avatar_size=current.avatar_size,
                    avatar_sha256=current.avatar_sha256,
                )

            self._write_profile(profile)
            self._remove_unreferenced_avatars(profile.avatar_filename)
            return profile

    def avatar_file(self) -> tuple[Path, str] | None:
        profile = self.load()
        if not profile.avatar_configured:
            return None
        assert profile.avatar_filename is not None
        assert profile.avatar_mime_type is not None
        return self.avatar_directory / profile.avatar_filename, profile.avatar_mime_type

    def avatar_data(self) -> tuple[bytes, str] | None:
        """Return one integrity-checked avatar snapshot for an HTTP response."""

        with self._lock:
            item = self.avatar_file()
            if item is None:
                return None
            path, mime_type = item
            try:
                data = path.read_bytes()
            except OSError as exc:
                raise ProfileStoreError("Profile avatar file is unavailable") from exc
            return data, mime_type

    def _write_avatar(self, filename: str, data: bytes) -> None:
        try:
            self.avatar_directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            os.chmod(self.avatar_directory, stat.S_IRWXU)
        except OSError as exc:
            raise ProfileStoreError("Cannot create the avatar directory") from exc
        destination = self.avatar_directory / filename
        if destination.exists():
            try:
                existing = destination.read_bytes()
            except OSError as exc:
                raise ProfileStoreError("Cannot inspect the existing avatar") from exc
            if existing != data:
                raise ProfileStoreError("Avatar integrity collision detected")
            return
        temporary: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                prefix=".avatar-",
                suffix=".tmp",
                dir=self.avatar_directory,
                delete=False,
            ) as handle:
                temporary = Path(handle.name)
                os.chmod(temporary, stat.S_IRUSR | stat.S_IWUSR)
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, destination)
            temporary = None
            os.chmod(destination, stat.S_IRUSR | stat.S_IWUSR)
            _fsync_directory(self.avatar_directory)
        except OSError as exc:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass
            raise ProfileStoreError("Cannot save the avatar") from exc

    def _write_profile(self, profile: UserProfile) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        except OSError as exc:
            raise ProfileStoreError("Cannot create the profile directory") from exc
        temporary: Path | None = None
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
                temporary = Path(handle.name)
                os.chmod(temporary, stat.S_IRUSR | stat.S_IWUSR)
                json.dump(
                    profile.to_storage_dict(),
                    handle,
                    ensure_ascii=False,
                    indent=2,
                    sort_keys=True,
                    allow_nan=False,
                )
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
            temporary = None
            os.chmod(self.path, stat.S_IRUSR | stat.S_IWUSR)
            _fsync_directory(self.path.parent)
        except (OSError, TypeError, ValueError) as exc:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass
            raise ProfileStoreError("Cannot save the local user profile") from exc

    def _remove_unreferenced_avatars(self, keep: str | None) -> None:
        if not self.avatar_directory.is_dir():
            return
        try:
            candidates = tuple(self.avatar_directory.iterdir())
        except OSError:
            return
        for candidate in candidates:
            if (
                candidate.name != keep
                and candidate.is_file()
                and (
                    _AVATAR_FILENAME.fullmatch(candidate.name)
                    or candidate.name.startswith(".avatar-")
                )
            ):
                try:
                    candidate.unlink()
                except OSError:
                    pass


def _clean_name(value: Any, field: str) -> str:
    if not isinstance(value, str):
        raise ProfileStoreError(f"{field} must be a string")
    normalized = unicodedata.normalize("NFC", value).strip()
    if len(normalized) > MAX_PROFILE_NAME_LENGTH:
        raise ProfileStoreError(f"{field} is too long")
    if len(normalized.encode("utf-8")) > 4 * MAX_PROFILE_NAME_LENGTH:
        raise ProfileStoreError(f"{field} is too long")
    if any(unicodedata.category(character).startswith("C") for character in normalized):
        raise ProfileStoreError(f"{field} contains a control character")
    return normalized


def _decode_avatar_data_url(value: str) -> tuple[bytes, str]:
    if not isinstance(value, str):
        raise ProfileStoreError("Avatar must be a data URL")
    if len(value) > ((MAX_AVATAR_BYTES + 2) // 3) * 4 + 128:
        raise ProfileStoreError("Avatar exceeds the 2 MiB limit")
    match = _DATA_URL.fullmatch(value)
    if match is None:
        raise ProfileStoreError(
            "Avatar must be a base64 PNG, JPEG, or WebP data URL"
        )
    mime_type = match.group(1).lower()
    encoded = re.sub(r"\s+", "", match.group(2))
    try:
        data = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ProfileStoreError("Avatar base64 data is invalid") from exc
    if not 1 <= len(data) <= MAX_AVATAR_BYTES:
        raise ProfileStoreError("Avatar exceeds the 2 MiB limit")
    return data, mime_type


def _validate_avatar_bytes(data: bytes) -> tuple[str, int, int]:
    if len(data) > MAX_AVATAR_BYTES:
        raise ProfileStoreError("Avatar exceeds the 2 MiB limit")
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        if len(data) < 24 or data[12:16] != b"IHDR":
            raise ProfileStoreError("PNG avatar header is invalid")
        width = int.from_bytes(data[16:20], "big")
        height = int.from_bytes(data[20:24], "big")
        mime_type = "image/png"
    elif data.startswith(b"\xff\xd8"):
        width, height = _jpeg_dimensions(data)
        mime_type = "image/jpeg"
    elif len(data) >= 30 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        width, height = _webp_dimensions(data)
        mime_type = "image/webp"
    else:
        raise ProfileStoreError("Avatar must be a PNG, JPEG, or WebP image")
    if (
        width < 1
        or height < 1
        or width > MAX_AVATAR_DIMENSION
        or height > MAX_AVATAR_DIMENSION
        or width * height > MAX_AVATAR_PIXELS
    ):
        raise ProfileStoreError("Avatar dimensions exceed the safe limit")
    return mime_type, width, height


def _jpeg_dimensions(data: bytes) -> tuple[int, int]:
    index = 2
    sof_markers = {
        0xC0,
        0xC1,
        0xC2,
        0xC3,
        0xC5,
        0xC6,
        0xC7,
        0xC9,
        0xCA,
        0xCB,
        0xCD,
        0xCE,
        0xCF,
    }
    while index + 1 < len(data):
        if data[index] != 0xFF:
            index += 1
            continue
        while index < len(data) and data[index] == 0xFF:
            index += 1
        if index >= len(data):
            break
        marker = data[index]
        index += 1
        if marker in {0xD8, 0xD9, 0x01} or 0xD0 <= marker <= 0xD7:
            continue
        if index + 2 > len(data):
            break
        segment_length = int.from_bytes(data[index : index + 2], "big")
        if segment_length < 2 or index + segment_length > len(data):
            break
        if marker in sof_markers:
            if segment_length < 7:
                break
            height = int.from_bytes(data[index + 3 : index + 5], "big")
            width = int.from_bytes(data[index + 5 : index + 7], "big")
            return width, height
        index += segment_length
    raise ProfileStoreError("JPEG avatar dimensions are unavailable")


def _webp_dimensions(data: bytes) -> tuple[int, int]:
    fourcc = data[12:16]
    if fourcc == b"VP8X" and len(data) >= 30:
        width = 1 + int.from_bytes(data[24:27], "little")
        height = 1 + int.from_bytes(data[27:30], "little")
        return width, height
    if fourcc == b"VP8 " and len(data) >= 30 and data[23:26] == b"\x9d\x01\x2a":
        width = int.from_bytes(data[26:28], "little") & 0x3FFF
        height = int.from_bytes(data[28:30], "little") & 0x3FFF
        return width, height
    if fourcc == b"VP8L" and len(data) >= 25 and data[20] == 0x2F:
        b1, b2, b3, b4 = data[21:25]
        width = 1 + b1 + ((b2 & 0x3F) << 8)
        height = 1 + (b2 >> 6) + (b3 << 2) + ((b4 & 0x0F) << 10)
        return width, height
    raise ProfileStoreError("WebP avatar dimensions are unavailable")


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
    "MAX_AVATAR_BYTES",
    "MAX_AVATAR_DIMENSION",
    "MAX_AVATAR_PIXELS",
    "MAX_PROFILE_NAME_LENGTH",
    "ProfileStore",
    "ProfileStoreError",
    "UserProfile",
]
