"""Shared fixtures: every test gets an isolated temp SQLite DB and a fixed salt."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from core.database import create_db_engine, init_db
from core.security import PIIMasker, PIIVault

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _test_secrets(monkeypatch):
    monkeypatch.setenv("PII_HASH_SALT", "unit-test-salt-0123456789")
    monkeypatch.delenv("QUOTE_SIGNING_KEY", raising=False)
    monkeypatch.setenv("LLM_MODE", "mock")


@pytest.fixture
def db_url(tmp_path) -> str:
    return f"sqlite:///{(tmp_path / 'test_gcs.db').as_posix()}"


@pytest.fixture
def engine(db_url):
    eng = create_db_engine(db_url)
    init_db(eng)
    yield eng
    eng.dispose()


@pytest.fixture
def vault(engine) -> PIIVault:
    return PIIVault(engine)


@pytest.fixture
def masker(vault) -> PIIMasker:
    return PIIMasker(vault)


@pytest.fixture
def seed_module():
    path = PROJECT_ROOT / "scripts" / "01_init_mock_db.py"
    spec = importlib.util.spec_from_file_location("init_mock_db", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
