from sqlalchemy import inspect, text

from core.database import create_db_engine, resolve_database_url, session_scope
from core.models import ALL_TABLES, PendingAction
from core.settings import PROJECT_ROOT


def test_relative_sqlite_url_resolves_to_project_root():
    from sqlalchemy.engine import make_url

    url = resolve_database_url("sqlite:///./data/gcs_poc.db")
    assert make_url(url).database == str((PROJECT_ROOT / "data" / "gcs_poc.db").resolve())


def test_every_connection_gets_wal_and_busy_timeout(engine):
    for _ in range(3):  # several pooled/new connections
        with engine.connect() as conn:
            assert conn.execute(text("PRAGMA journal_mode")).scalar_one().lower() == "wal"
            assert conn.execute(text("PRAGMA busy_timeout")).scalar_one() == 5000
            assert conn.execute(text("PRAGMA foreign_keys")).scalar_one() == 1


def test_all_nine_tables_created(engine):
    assert set(ALL_TABLES) <= set(inspect(engine).get_table_names())


def test_pending_actions_has_required_columns(engine):
    cols = {c["name"] for c in inspect(engine).get_columns("pending_actions")}
    required = {
        "action_id", "client_hash", "active_agent", "waiting_on_dept", "assigned_staff_email",
        "email_thread_id", "payload_json", "created_at", "sla_deadline_at", "status", "reminder_count",
    }
    assert required <= cols


def test_concurrent_reader_while_writer_open(db_url, engine):
    """WAL lets a second engine (e.g. Streamlit) read while a write txn is open."""
    other = create_db_engine(db_url)
    with engine.begin() as writer:
        writer.execute(text(
            "INSERT INTO pii_vault (token, pii_type, value_hash, raw_value, created_at) "
            "VALUES ('CLIENT_0001','CLIENT','abc','x','2026-01-01')"))
        with other.connect() as reader:
            assert reader.execute(text("SELECT COUNT(*) FROM pii_vault")).scalar_one() == 0
    with other.connect() as reader:
        assert reader.execute(text("SELECT COUNT(*) FROM pii_vault")).scalar_one() == 1
    other.dispose()


def test_session_scope_rolls_back_on_error(engine):
    from datetime import datetime, timezone
    from core.models import ActionType, AgentName

    try:
        with session_scope(engine) as s:
            s.add(PendingAction(
                client_hash="CLIENT_1", active_agent=AgentName.BRIDGE, action_type=ActionType.QUOTE_APPROVAL,
                waiting_on_dept="pricing_manager", assigned_staff_email="p@x.example",
                email_thread_id="THR-1", sla_deadline_at=datetime(2030, 1, 1, tzinfo=timezone.utc)))
            s.flush()  # row is written inside the transaction...
            raise RuntimeError("boom")  # ...and must be rolled back
    except RuntimeError:
        pass
    with engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM pending_actions")).scalar_one() == 0


def test_payload_json_roundtrip():
    from datetime import datetime, timezone
    from core.models import ActionType, AgentName

    pa = PendingAction(
        client_hash="CLIENT_1", active_agent=AgentName.DOCK, action_type=ActionType.TECH_UPDATE,
        waiting_on_dept="technician", assigned_staff_email="t@x.example", email_thread_id="THR-2",
        sla_deadline_at=datetime(2030, 1, 1, tzinfo=timezone.utc))
    pa.set_payload({"serial": "FJ1122334", "note": "عطل"})
    assert pa.get_payload()["note"] == "عطل"
