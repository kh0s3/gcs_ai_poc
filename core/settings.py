"""Central, lazily-read configuration for the GCS PoC.

`.env` (project root) is loaded once at import. Values are read from
`os.environ` at *call time* so tests can monkeypatch them safely.
"""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT: Path = Path(__file__).resolve().parent.parent
DATA_DIR: Path = PROJECT_ROOT / "data"
CONFIG_DIR: Path = PROJECT_ROOT / "config"

load_dotenv(PROJECT_ROOT / ".env", override=False)

PLACEHOLDER_SALT_PREFIX = "change-me"


def get_env(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name)
    return value if value not in (None, "") else default


def get_bool(name: str, default: bool = False) -> bool:
    raw = get_env(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def get_int(name: str, default: int) -> int:
    raw = get_env(name)
    try:
        return int(raw) if raw is not None else default
    except ValueError:
        return default
