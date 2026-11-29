"""SQLModel / SQLAlchemy engine for the single centralized GCS database.

* Driven by ``DATABASE_URL`` (default ``sqlite:///./data/gcs_poc.db``) so moving
  to PostgreSQL is a one-line ``.env`` change.
* Every *new* SQLite connection gets ``journal_mode=WAL`` and
  ``busy_timeout=5000`` so the Streamlit UI, the agents and the APScheduler SLA
  job can read/write concurrently without "database is locked" errors.
* Relative SQLite paths are resolved against the project root, not the CWD.
"""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from sqlalchemy import event
from sqlalchemy.engine import Engine, make_url
from sqlmodel import Session, SQLModel, create_engine

from core.settings import PROJECT_ROOT, get_env

DEFAULT_DATABASE_URL = "sqlite:///./data/gcs_poc.db"
SQLITE_BUSY_TIMEOUT_MS = 5000

_engine: Engine | None = None


def resolve_database_url(url: str | None = None) -> str:
    """Return an absolute DB URL; creates the parent folder for SQLite files."""
    raw = url or get_env("DATABASE_URL", DEFAULT_DATABASE_URL)
    parsed = make_url(raw)
    if parsed.get_backend_name() == "sqlite" and parsed.database not in (None, "", ":memory:"):
        path = Path(parsed.database)
        if not path.is_absolute():
            path = (PROJECT_ROOT / path).resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
        parsed = parsed.set(database=str(path))
    return parsed.render_as_string(hide_password=False)


def _apply_sqlite_pragmas(dbapi_connection, _connection_record) -> None:
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA journal_mode=WAL;")
        cursor.execute(f"PRAGMA busy_timeout={SQLITE_BUSY_TIMEOUT_MS};")
        cursor.execute("PRAGMA foreign_keys=ON;")
        cursor.execute("PRAGMA synchronous=NORMAL;")
    finally:
        cursor.close()


def create_db_engine(url: str | None = None, echo: bool = False) -> Engine:
    """Build a fresh engine (use :func:`get_engine` for the shared one)."""
    resolved = resolve_database_url(url)
    is_sqlite = resolved.startswith("sqlite")
    connect_args = (
        {"check_same_thread": False, "timeout": SQLITE_BUSY_TIMEOUT_MS / 1000}
        if is_sqlite
        else {}
    )
    engine = create_engine(
        resolved, echo=echo, connect_args=connect_args, pool_pre_ping=not is_sqlite
    )
    if is_sqlite:
        event.listen(engine, "connect", _apply_sqlite_pragmas)
    return engine


def get_engine() -> Engine:
    """Process-wide shared engine built from ``DATABASE_URL``."""
    global _engine
    if _engine is None:
        _engine = create_db_engine()
    return _engine


def reset_engine(url: str | None = None) -> Engine:
    """Dispose the shared engine and rebuild it (tests / URL switches)."""
    global _engine
    if _engine is not None:
        _engine.dispose()
    _engine = create_db_engine(url)
    return _engine


def init_db(engine: Engine | None = None) -> Engine:
    """Create all tables declared in :mod:`core.models` (idempotent)."""
    import core.models  # noqa: F401  (registers tables on SQLModel.metadata)

    engine = engine or get_engine()
    SQLModel.metadata.create_all(engine)
    return engine


def drop_all(engine: Engine | None = None) -> None:
    import core.models  # noqa: F401

    SQLModel.metadata.drop_all(engine or get_engine())


@contextmanager
def session_scope(engine: Engine | None = None) -> Iterator[Session]:
    """Transactional session: commit on success, rollback on error."""
    with Session(engine or get_engine(), expire_on_commit=False) as session:
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
