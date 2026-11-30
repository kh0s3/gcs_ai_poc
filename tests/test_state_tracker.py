"""Phase 4: SLA monitor - reminders, escalation, idempotency, ETA checks, business hours, APScheduler lifecycle.

All SLA behaviour is driven by ``tick_once(now=...)``: no time.sleep anywhere.
"""
from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone

import pytest
from sqlmodel import Session, select

from core.database import create_db_engine
from core.email_bus import PersistentEmailBus
from core.models import ActionStatus, ActionType, DraftOrder, EmailKind, PendingAction
from core.state_tracker import (
    SlaMonitor,
    SlaScheduler,
    client_notifications,
    get_or_start_scheduler,
    mark_delivered,
    sla_dashboard,
    stop_all_schedulers,
)
from tests.conftest import SEED_CLIENTS, STAFF


def _utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt


def action(p4, action_type: ActionType) -> PendingAction:
    with Session(p4.engine) as s:
        [a] = s.exec(select(PendingAction).where(PendingAction.action_type == action_type)).all()
        return a


def refresh(p4, action_id: int) -> PendingAction:
    with Session(p4.engine) as s:
        return s.get(PendingAction, action_id)


def mails(p4, thread_id: str, kind: EmailKind):
    return [e for e in p4.bus.thread(thread_id) if e.kind is kind]


@pytest.fixture
def quote_wait(p4):
    p4.say("price for 1 Dell PowerEdge R250 server, urgent")
    return action(p4, ActionType.QUOTE_APPROVAL)


def test_demo_sla_window_from_handoff_rules(p4, quote_wait):
    assert _utc(quote_wait.sla_deadline_at) - _utc(quote_wait.created_at) == timedelta(seconds=25)


def test_nothing_happens_before_the_deadline(p4, quote_wait):
    report = p4.monitor.tick_once(now=_utc(quote_wait.sla_deadline_at) - timedelta(seconds=1))
    assert not report.changed and refresh(p4, quote_wait.action_id).reminder_count == 0


def test_two_reminders_then_one_escalation_and_no_spam(p4, quote_wait):
    a = quote_wait
    t1 = _utc(a.sla_deadline_at) + timedelta(seconds=1)
    r1 = p4.monitor.tick_once(now=t1)
    assert r1.reminders == [(a.action_id, 1)]
    after = refresh(p4, a.action_id)
    assert after.reminder_count == 1 and _utc(after.last_reminder_at) == t1
    assert _utc(after.sla_deadline_at) == t1 + timedelta(seconds=25)  # pushed by one SLA window
    [rem] = mails(p4, a.email_thread_id, EmailKind.REMINDER)
    assert rem.to == [STAFF["pm"]] and rem.cc == [STAFF["procurement"]] and rem.subject.startswith("[REMINDER 1/2]")
    assert rem.action_id == a.action_id and "CLIENT_" in rem.body

    assert not p4.monitor.tick_once(now=t1).changed  # same instant again: idempotent
    assert not p4.monitor.tick_once(now=t1 + timedelta(seconds=10)).changed  # not overdue yet

    t2 = t1 + timedelta(seconds=26)
    assert p4.monitor.tick_once(now=t2).reminders == [(a.action_id, 2)]
    t3 = t2 + timedelta(seconds=26)
    r3 = p4.monitor.tick_once(now=t3)
    assert r3.escalations == [(a.action_id, "cs_lead")] and not r3.reminders
    esc = refresh(p4, a.action_id)
    assert esc.status is ActionStatus.ESCALATED and esc.reminder_count == 2
    assert esc.get_payload()["escalated_to"] == "cs_lead"
    [e] = mails(p4, a.email_thread_id, EmailKind.ESCALATION)
    assert e.to == [STAFF["cs_lead"]] and e.cc == [STAFF["pm"]] and "after 2 reminder" in e.body
    for k in range(1, 20):  # later ticks never re-escalate
        assert not p4.monitor.tick_once(now=t3 + timedelta(minutes=k)).changed
    assert len(mails(p4, a.email_thread_id, EmailKind.ESCALATION)) == 1
    assert len(mails(p4, a.email_thread_id, EmailKind.REMINDER)) == 2
    assert [r["status"] for r in sla_dashboard(p4.engine)] == ["ESCALATED"]


def test_handoff_escalates_to_management(p4):
    p4.say("baddi ehke ma3 7ada")
    a = action(p4, ActionType.HUMAN_HANDOFF)
    t = _utc(a.sla_deadline_at)
    for _ in range(3):
        t += timedelta(seconds=21)
        p4.monitor.tick_once(now=t)
    [e] = mails(p4, a.email_thread_id, EmailKind.ESCALATION)
    assert e.to == [STAFF["management"]] and refresh(p4, a.action_id).get_payload()["escalated_to"] == "management"


def test_staff_reply_after_escalation_still_resolves(p4, quote_wait):
    t = _utc(quote_wait.sla_deadline_at)
    for _ in range(3):
        t += timedelta(seconds=26)
        p4.monitor.tick_once(now=t)
    assert refresh(p4, quote_wait.action_id).status is ActionStatus.ESCALATED
    res = p4.reply(quote_wait.email_thread_id, STAFF["pm"], "sorry for the delay - unit price USD 1800, valid 72h")
    assert res.result.startswith("quote_issued:")
    assert refresh(p4, quote_wait.action_id).status is ActionStatus.RESOLVED
    assert not p4.monitor.tick_once(now=t + timedelta(hours=1)).changed


def test_resolved_actions_are_never_reminded(p4, quote_wait):
    p4.reply(quote_wait.email_thread_id, STAFF["pm"], "unit price USD 1800")
    report = p4.monitor.tick_once(now=_utc(quote_wait.sla_deadline_at) + timedelta(hours=5))
    assert not report.reminders and not report.escalations


def test_concurrent_monitors_send_each_reminder_once(p4, quote_wait):
    """Two schedulers (e.g. two Streamlit processes) on separate engines + WAL, same instant."""
    monitors = []
    for _ in range(3):
        eng = create_db_engine(p4.url)
        monitors.append((eng, SlaMonitor(eng, PersistentEmailBus(eng), p4.deps.staff, p4.deps.rules, demo_fast=True)))
    now = _utc(quote_wait.sla_deadline_at) + timedelta(seconds=1)
    barrier = threading.Barrier(len(monitors))
    reports = []

    def run(m):
        barrier.wait()
        reports.append(m.tick_once(now=now))

    threads = [threading.Thread(target=run, args=(m,)) for _, m in monitors]
    [t.start() for t in threads]
    [t.join(15) for t in threads]
    assert sum(len(r.reminders) for r in reports) == 1 and not any(r.errors for r in reports)
    assert len(mails(p4, quote_wait.email_thread_id, EmailKind.REMINDER)) == 1
    assert refresh(p4, quote_wait.action_id).reminder_count == 1
    for eng, _ in monitors:
        eng.dispose()


def test_eta_reached_asks_stock_once(p4):
    r = p4.say("mwefe2 3al devis Q-2026-1001", sender=SEED_CLIENTS["rami"])
    order_id = next(x.split(":")[1] for x in r.actions if x.startswith("order_created:"))
    a = action(p4, ActionType.ORDER_PREPARATION)
    with Session(p4.engine) as s:
        eta = _utc(s.get(DraftOrder, order_id).expected_eta)
    # first push the SLA far away so only the ETA rule is exercised
    with Session(p4.engine) as s:
        row = s.get(PendingAction, a.action_id)
        row.sla_deadline_at = eta + timedelta(days=30)
        s.add(row)
        s.commit()
    assert not p4.monitor.tick_once(now=eta - timedelta(minutes=1)).eta_checks
    assert p4.monitor.tick_once(now=eta + timedelta(minutes=1)).eta_checks == [a.action_id]
    assert not p4.monitor.tick_once(now=eta + timedelta(minutes=2)).eta_checks
    [m] = [e for e in mails(p4, a.email_thread_id, EmailKind.REMINDER) if "ETA reached" in e.subject]
    assert m.to == [STAFF["stock"]] and order_id in m.subject


def test_tick_processes_unprocessed_inbound_replies(p4, quote_wait):
    """A reply that only reached the bus (future Gmail poller) is processed by the next scheduler tick."""
    from core.email_bus import AI_SENDER, InternalEmail

    p4.bus.receive(InternalEmail(thread_id=quote_wait.email_thread_id, sender=STAFF["pm"], to=[AI_SENDER],
                                 subject="Re", body="unit price USD 1750", direction="inbound"))
    report = p4.monitor.tick_once()
    assert [w.result.split(":")[0] for w in report.inbound] == ["quote_issued"]
    assert refresh(p4, quote_wait.action_id).status is ActionStatus.RESOLVED
    assert not p4.monitor.tick_once().inbound


@pytest.mark.parametrize("local,open_", [
    ("2026-12-07 10:00", True),   # Monday
    ("2026-12-07 19:30", False),  # Monday after close
    ("2026-12-05 12:00", True),   # Saturday morning
    ("2026-12-05 14:00", False),  # Saturday afternoon
    ("2026-12-06 11:00", False),  # Sunday
])
def test_business_hours_beirut(p4, local, open_):
    from zoneinfo import ZoneInfo

    now = datetime.fromisoformat(local).replace(tzinfo=ZoneInfo("Asia/Beirut")).astimezone(timezone.utc)
    assert p4.monitor.in_business_hours(now) is open_


def test_real_sla_pauses_outside_business_hours(p4, quote_wait):
    real = SlaMonitor(p4.engine, p4.bus, p4.deps.staff, p4.deps.rules, demo_fast=False)
    sunday = datetime(2026, 12, 6, 9, 0, tzinfo=timezone.utc)
    assert real.tick_once(now=sunday).paused_outside_hours
    assert refresh(p4, quote_wait.action_id).reminder_count == 0
    monday = datetime(2026, 12, 7, 9, 0, tzinfo=timezone.utc)  # 11:00 Beirut
    assert real.tick_once(now=monday).reminders == [(quote_wait.action_id, 1)]


def test_dashboard_and_notification_helpers(p4, quote_wait):
    now = _utc(quote_wait.created_at) + timedelta(seconds=5)
    [row] = sla_dashboard(p4.engine, now=now)
    assert row["seconds_left"] == 20 and row["waiting_on"] == "pricing_manager" and row["reminders"] == 0
    assert row["ref"].startswith("item=Dell PowerEdge R250")
    res = p4.reply(quote_wait.email_thread_id, STAFF["pm"], "unit price USD 1800")
    [n] = client_notifications(p4.engine, undelivered_only=True)
    assert n.notification_id == res.notification_id
    assert mark_delivered(p4.engine, [n.notification_id]) == 1 and mark_delivered(p4.engine, [n.notification_id]) == 0
    assert not client_notifications(p4.engine, undelivered_only=True)
    assert sla_dashboard(p4.engine) == [] and len(sla_dashboard(p4.engine, include_closed=True)) == 1


# ----------------------------------------------------------------------------
# APScheduler lifecycle (proves apscheduler runs under Windows Smart App Control via python -m pytest)
# ----------------------------------------------------------------------------
def test_scheduler_start_tick_stop_is_idempotent(p4):
    ticked = threading.Event()
    original = p4.monitor.tick_once

    def spy(now=None):
        report = original(now)
        ticked.set()
        return report

    p4.monitor.tick_once = spy  # type: ignore[method-assign]
    sched = SlaScheduler(p4.monitor, interval_seconds=60)
    assert not sched.running
    sched.start()
    sched.start()  # second start is a no-op
    try:
        assert sched.running and ticked.wait(10)  # run_now=True fires the first tick immediately
        assert sched.ticks >= 1 and sched.last_report is not None and sched.last_error is None
    finally:
        sched.stop()
    assert not sched.running
    sched.stop()  # idempotent


def test_registry_returns_one_scheduler_per_key(p4):
    try:
        a = get_or_start_scheduler("test-key", lambda: p4.monitor, interval_seconds=60)
        b = get_or_start_scheduler("test-key", lambda: pytest.fail("factory must not be called twice"))
        assert a is b and a.running
    finally:
        stop_all_schedulers()
    assert not a.running


def test_scheduler_survives_a_failing_tick(p4):
    failed = threading.Event()

    class Broken:
        rules = p4.deps.rules

        def tick_once(self, now=None):
            failed.set()
            raise RuntimeError("db exploded")

    sched = SlaScheduler(Broken(), interval_seconds=60)  # type: ignore[arg-type]
    sched.start()
    try:
        assert failed.wait(10)
        for _ in range(100):  # the job wrapper records the error right after the event
            if sched.last_error:
                break
            threading.Event().wait(0.01)
        assert "db exploded" in (sched.last_error or "") and sched.running
    finally:
        sched.stop()
