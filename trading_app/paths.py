"""Runtime paths kept outside the source tree by default."""

from __future__ import annotations

import os
from pathlib import Path


def data_dir() -> Path:
    override = os.environ.get("CRYPTET_TERMINAL_DATA_DIR")
    if override:
        return Path(override).expanduser().resolve()
    if os.name == "posix" and Path.home().joinpath("Library").exists():
        return Path.home() / "Library" / "Application Support" / "CryptET Terminal"
    return Path.home() / ".cryptet-terminal"


def config_path() -> Path:
    return data_dir() / "config.json"


def audit_path() -> Path:
    return data_dir() / "audit.sqlite3"
