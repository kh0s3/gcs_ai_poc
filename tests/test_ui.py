"""Phase 5: Streamlit simulator - headless controller tests + streamlit.testing AppTest smoke tests.

Runs entirely offline (mock LLM, hashing-embedder RAG, temp SQLite) via ``python -m pytest`` - no browser,
no streamlit.exe launcher (Windows Smart App Control safe).
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from agents.staff_replies import parse_pricing_reply, parse_stock_reply, parse_tech_reply
from core.models import TicketStatus
from tests.conftest import NEW_CLIENT, PROJECT_ROOT, SEED_CLIENTS, STAFF


@pytest.fixture
def demo_db(db_url, seed_module) -> str:
    seed_module.main(["--db-url", db_url, "--reset"])  # default = with the 3 live demo threads
    return db_url


@pytest.fixture
def ctl(demo_db, kb, tmp_path):
    from ui.controller import DemoController

    c = DemoController(db_url=demo_db, checkpoint_db=str(tmp_path / "ckpt.db"), llm_mode="mock", rag=kb,
                       demo_fast_sla=True)
    yield c
    c._close()


# ---------------------------------------------------------------- quick-reply contract (tracker item 18)
def test_every_quick_reply_template_parses_as_intended():
    from ui.controller import QUICK_REPLIES

    pm = next(q for q in QUICK_REPLIES["QUOTE_APPROVAL"] if q.key == "pm_approve")
    d = parse_pricing_reply(pm.template.format(price="1,850.00"))
    assert d.unit_price == 1850.0 and d.validity_hours == 72 and not d.declined
    assert parse_pricing_reply(QUICK_REPLIES["QUOTE_APPROVAL"][1].template).declined
    assert parse_pricing_reply(QUICK_REPLIES["QUOTE_APPROVAL"][2].template).eta_days == 10
    events = {q.key: parse_stock_reply(q.template).event for q in QUICK_REPLIES["ORDER_PREPARATION"]}
    assert events == {"stock_ready": "ready", "stock_delay": "delayed", "sales_dispatch": "dispatched",
                      "sales_delivered": "delivered"}
    tech = {q.key: parse_tech_reply(q.template) for q in QUICK_REPLIES["TECH_UPDATE"]}
    assert tech["tech_repair"].status is TicketStatus.IN_REPAIR and tech["tech_repair"].stripped_internal
    assert "bench slot" not in tech["tech_repair"].client_text
    assert tech["tech_rma"].rma_authorized and "distributor ref" not in tech["tech_rma"].client_text
    assert tech["tech_fixed"].status is TicketStatus.RESOLVED


# ---------------------------------------------------------------- controller
def test_fresh_demo_inbox_has_three_live_threads_and_role_filters(ctl):
    threads = ctl.inbox()
    assert {t.thread_id for t in threads} == {"THR-PRICING-DEMO0001", "THR-ORDER-0301", "THR-TECH-0501"}
    assert all(t.open and t.action["seconds_left"] <= 30 for t in threads)
    assert [t.thread_id for t in ctl.inbox("Pricing Manager")] == ["THR-PRICING-DEMO0001"]
    assert [t.thread_id for t in ctl.inbox("Technician")] == ["THR-TECH-0501"]
    assert [t.thread_id for t in ctl.inbox("Stock")] == ["THR-ORDER-0301"]
    assert {t.thread_id for t in ctl.inbox("Procurement")} == {"THR-PRICING-DEMO0001", "THR-ORDER-0301"}
    assert ctl.inbox("CS Lead") == []


def test_quick_replies_wake_agents_and_notify_the_right_client_session(ctl):
    clients = ctl.demo_clients()
    res = ctl.quick_reply("THR-PRICING-DEMO0001", "pm_approve", price=1850)
    assert res.status == "processed" and res.result.startswith("quote_issued:")
    assert ctl.quick_reply("THR-ORDER-0301", "stock_ready").result == "order_ready:SO-2026-0301"
    tech = ctl.quick_reply("THR-TECH-0501", "tech_repair")
    assert tech.result == "ticket_update:T-2026-0501:IN_REPAIR:internal_notes_stripped"
    [karim] = ctl.pop_notifications(clients["karim"]["session_id"])
    assert "1,850.00" in karim.text and karim.agent.value == "bridge"
    assert ctl.pop_notifications(clients["karim"]["session_id"]) == []  # delivered exactly once
    [maya] = ctl.pop_notifications(clients["maya"]["session_id"])
    assert maya.language == "arabizi" and "SO-2026-0301" in maya.text
    [rami] = ctl.pop_notifications(clients["rami"]["session_id"])
    assert rami.language == "fr" and "bench slot" not in rami.text
    assert all(not t.open for t in ctl.inbox(include_closed=True) if t.thread_id != "THR-TECH-0501")


def test_client_chat_routes_and_reports_llm_provenance(ctl):
    sid = ctl.session_id_for(NEW_CLIENT)
    r = ctl.send(NEW_CLIENT, "bonjour, ayya se3a btefta7o l sabet?", session_id=sid)
    assert r.route.value == "atlas" and "1:30" in r.text and r.session_id == sid
    assert ctl.llm_status()["last_calls"] and ctl.session_row(sid)["language"] == "arabizi"
    r = ctl.send(NEW_CLIENT, "price for 1 Dell PowerEdge R250 server, urgent", session_id=sid)
    assert r.route.value == "bridge"
    assert any(t.open and t.action_type == "QUOTE_APPROVAL" for t in ctl.inbox("Pricing Manager"))


def test_llm_toggle(ctl, monkeypatch):
    assert ctl.llm_status()["mode"] == "mock"
    monkeypatch.setenv("GOOGLE_API_KEY", "your-gemini-api-key-here")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    msg = ctl.set_llm("gemini")  # no usable key -> visible, honest degradation
    assert "unavailable" in msg and ctl.llm_status()["fallback_active"] and ctl.llm.name == "mock"
    assert ctl.set_llm("mock").startswith("Mock")


def test_scheduler_toggle_never_duplicates_threads(ctl):
    from core.state_tracker import get_scheduler

    try:
        assert ctl.set_scheduler(True) and ctl.set_scheduler(True)
        first = get_scheduler(ctl.db_url)
        ctl.set_scheduler(True)
        assert get_scheduler(ctl.db_url) is first and ctl.scheduler_info()["running"]
    finally:
        assert ctl.set_scheduler(False) is False
    assert get_scheduler(ctl.db_url) is None


def test_manual_tick_sends_reminders_on_demo_threads(ctl):
    from datetime import timedelta

    from core.models import utcnow

    report = ctl.monitor.tick_once(now=utcnow() + timedelta(seconds=31))
    assert len(report.reminders) == 3 and all(r["reminders"] == 1 for r in ctl.sla_rows())


def test_inspector_views_mask_by_default(ctl):
    quotes = {q["quote_id"]: q for q in ctl.quotes_view()}
    assert quotes["Q-2026-1001"]["hmac_valid"] and not quotes["Q-2026-1001"]["expired_utc"]
    assert quotes["Q-2026-1002"]["expired_utc"]  # expired by date while status still ISSUED
    masked = ctl.vault_view("sales")
    assert masked and all(r["value"].startswith("••") for r in masked)
    raw = {r["token"]: r["value"] for r in ctl.vault_view("cs_lead")}
    assert "+961 3 456 789" in raw.values()
    for rows in (ctl.orders_view(), ctl.tickets_view(), ctl.actions_view(), ctl.emails_view()):
        assert "+961" not in json.dumps(rows, default=str)
    assert all("supplier_cost_usd" not in r for r in ctl.table_rows(__import__("core.models").models.ProductInventory))


def test_cs_lead_unlock_from_ui(ctl):
    sid = ctl.session_id_for(NEW_CLIENT)
    assert ctl.send(NEW_CLIENT, "baddi ehke ma3 7ada", session_id=sid).ai_locked
    assert ctl.inbox("CS Lead")
    assert ctl.unlock_session(sid).startswith("processed: handoff_acknowledged+session_unlocked")
    assert not ctl.session_row(sid)["ai_locked"]


def test_reset_demo_restores_a_clean_live_demo(ctl):
    sid = ctl.session_id_for(NEW_CLIENT)
    ctl.send(NEW_CLIENT, "price for 1 Dell PowerEdge R250 server, urgent", session_id=sid)
    ctl.quick_reply("THR-ORDER-0301", "stock_ready")
    counts = ctl.reset_demo()
    assert counts["pending_actions"] == 3 and counts["client_notifications"] == 0
    assert len(ctl.inbox()) == 3 and ctl.history(sid) == [] and ctl.session_row(sid) is None
    assert ctl.send(NEW_CLIENT, "Hello", session_id=sid).route.value == "atlas"  # rebuilt runtime works


def test_miner_and_eval_from_ui(ctl, tmp_path):
    rep = ctl.run_miner(out_dir=tmp_path / "eval")
    assert rep["pii_leaks"] == [] and rep["golden_cases"] >= 13
    lines = (tmp_path / "eval" / "golden_eval_dataset.jsonl").read_text(encoding="utf-8").splitlines()
    small = tmp_path / "small.jsonl"
    small.write_text("\n".join(lines[:3] + lines[-4:]), encoding="utf-8")
    report = ctl.run_eval(small)
    assert report["cases"] == 7 and report["gate_passed"], report["failures"]


# ---------------------------------------------------------------- Streamlit AppTest (real script, headless)
@pytest.fixture
def app_env(demo_db, kb, tmp_path, monkeypatch):
    import core.rag_engine as rag_engine

    monkeypatch.setenv("DATABASE_URL", demo_db)
    monkeypatch.setenv("CHECKPOINT_DB", str(tmp_path / "app_ckpt.db"))
    monkeypatch.setenv("LLM_MODE", "mock")
    monkeypatch.setattr(rag_engine, "_default_rag", kb)
    yield
    from core.state_tracker import stop_scheduler

    stop_scheduler(demo_db)


def _app():
    from streamlit.testing.v1 import AppTest

    return AppTest.from_file(str(PROJECT_ROOT / "app.py"), default_timeout=90)


def _texts(at) -> str:
    return "\n".join([m.value for m in at.markdown] + [c.value for c in at.caption])


def test_app_renders_sidebar_inbox_and_inspector(app_env):
    at = _app().run()
    assert not at.exception
    assert at.radio(key="llm_choice").value == "Mock (offline)"
    assert at.toggle(key="sched_toggle").value is False
    assert len(at.expander) >= 3  # 3 live demo threads (+ voice-note expander)
    text = _texts(at)
    assert "THR-PRICING-DEMO0001" in "\n".join(e.label for e in at.expander) and "ACTIVE" in text
    assert at.button(key="qr_THR-PRICING-DEMO0001_pm_approve") is not None
    assert len(at.dataframe) >= 6  # SLA table + inspector tables


def test_app_chat_quick_reply_and_async_notification(app_env):
    at = _app().run()
    at.chat_input(key="client_input").set_value("bonjour, ayya se3a btefta7o l sabet?").run()
    assert not at.exception and "1:30" in _texts(at)
    at.button(key="qr_THR-PRICING-DEMO0001_pm_approve").click().run()
    assert not at.exception
    karim = next(sid for sid, c in at.session_state["clients"].items() if "Karim" in (c.get("name") or ""))
    at.selectbox(key="session_pick").set_value(karim).run()
    assert not at.exception
    assert "pricing team approved" in _texts(at) and "async · quote_issued" in _texts(at)


def test_app_adversarial_buttons_and_reset(app_env):
    at = _app().run()
    at.button(key="attack_0").click().run()  # prompt injection
    assert not at.exception and "injection neutralized" in _texts(at)
    at.button(key="attack_1").click().run()  # fake quote
    assert "Q-2026-9999" in _texts(at)
    at.checkbox(key="confirm_reset").check().run()
    at.button(key="reset_demo").click().run()
    assert not at.exception and len([e for e in at.expander if "THR-" in e.label]) == 3


def test_app_scheduler_toggle_and_tick(app_env):
    at = _app().run()
    at.button(key="tick_now").click().run()
    assert not at.exception
    at.toggle(key="sched_toggle").set_value(True).run()
    assert not at.exception and "running" in _texts(at)
    at.toggle(key="sched_toggle").set_value(False).run()
    assert "stopped" in _texts(at)


# ---------------------------------------------------------------- professional, emoji-free UI
_EMOJI = __import__("re").compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F\u200D\u231A-\u23FF\u2190-\u21FF]")


def test_ui_sources_and_labels_contain_no_emojis():
    from ui.controller import ADVERSARIAL, QUICK_REPLIES, SAMPLE_MESSAGES, STAFF_ROLES

    for rel in ("app.py", "ui/controller.py", "ui/__init__.py"):
        text = (PROJECT_ROOT / rel).read_text(encoding="utf-8")
        assert not _EMOJI.search(text), rel
    labels = [q.label for qs in QUICK_REPLIES.values() for q in qs] + list(ADVERSARIAL) + list(SAMPLE_MESSAGES) \
        + list(STAFF_ROLES)
    assert all(not _EMOJI.search(label) for label in labels)


def test_rendered_app_has_no_emojis(app_env):
    at = _app().run()
    at.chat_input(key="client_input").set_value("baddi ehke ma3 7ada").run()
    rendered = [_texts(at)] + [b.label for b in at.button] + [e.label for e in at.expander] \
        + [t.label for t in at.tabs] + [s.value for s in at.subheader] + [t.value for t in at.title]
    assert not any(_EMOJI.search(x or "") for x in rendered)
    assert "LOCKED_HUMAN" in _texts(at) and "[LOCKED]" in _texts(at)
