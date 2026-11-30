"""SLA tracker for ``pending_actions`` + APScheduler background monitor (Phase 4).

Every tick (``SlaMonitor.tick_once(now)``):

1. (optional hook) process unprocessed inbound staff replies - e.g. from a future Gmail poller;
2. for each ``WAITING_INTERNAL`` action whose ``sla_deadline_at < now``:
   * ``reminder_count < max_reminders`` -> reminder email on the SAME thread to the assigned staff
     member (CC the original CCs), ``reminder_count += 1``, ``last_reminder_at = now`` and the
     deadline is pushed by one more SLA window (``config/handoff_rules.yaml``);
   * otherwise -> ONE escalation email to the CS Lead (``staff_directory.json``; HUMAN_HANDOFF
     actions, which already sit with the CS Lead, go to ``management``) and status ``ESCALATED``.
     Escalated rows are never selected again, so later ticks cannot spam duplicate escalations;
3. ORDER_PREPARATION actions whose expected ETA has passed get one "ETA reached - is it ready?"
   email to Stock (``course.ask_ready_when_eta_reached``).

Concurrency: each action is handled in its own short transaction that first *claims* it with a
conditional ``UPDATE ... WHERE status='WAITING_INTERNAL' AND reminder_count=<seen>``; only the
claimer (rowcount 1) sends the email, inside the same transaction. Two schedulers, a UI thread
and the agents can therefore run side by side on SQLite WAL without double reminders.

``DEMO_FAST_SLA=true`` uses the 20-30 s demo windows; real windows only run inside Beirut
business hours (``business_hours.pause_sla_outside_hours``). ``tick_once(now=...)`` is fully
deterministic, so tests never sleep.
"""
from __future__ import annotations

import atexit
import logging
import threading
from dataclasses import dataclass, field
from datetime import datetime, time as dtime, timedelta
from typing import Any, Callable, Optional

from sqlalchemy import update
from sqlalchemy.engine import Engine
from sqlmodel import Session, select

from core.config import HandoffRules, StaffDirectory
from core.email_bus import EmailBus, InternalEmail
from core.models import (
    ActionStatus,
    ActionType,
    ClientNotification,
    EmailKind,
    EmailMessage,
    PendingAction,
    utcnow,
)
from core.settings import get_bool, get_int

log = logging.getLogger(__name__)

MONITOR_AGENT = "sla_monitor"  # table boundary in agents/tools.py: pending_actions + email_messages only


def _utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    from datetime import timezone

    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


@dataclass
class TickReport:
    now: datetime
    reminders: list[tuple[int, int]] = field(default_factory=list)   # (action_id, reminder_number)
    escalations: list[tuple[int, str]] = field(default_factory=list)  # (action_id, escalated_to)
    eta_checks: list[int] = field(default_factory=list)
    inbound: list[Any] = field(default_factory=list)                  # WakeResult objects from the hook
    paused_outside_hours: bool = False
    errors: list[str] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(self.reminders or self.escalations or self.eta_checks or self.inbound)


class SlaMonitor:
    def __init__(self, engine: Engine, bus: EmailBus, staff: StaffDirectory, rules: HandoffRules, *,
                 demo_fast: Optional[bool] = None, clock: Callable[[], datetime] = utcnow,
                 inbound_hook: Optional[Callable[[datetime], list]] = None):
        self.engine = engine
        self.bus = bus
        self.staff = staff
        self.rules = rules
        self._demo_fast = demo_fast
        self.clock = clock
        self.inbound_hook = inbound_hook
        self._tick_lock = threading.Lock()  # one tick at a time per monitor (scheduler + manual button)

    @classmethod
    def from_deps(cls, deps: Any, processor: Any = None) -> "SlaMonitor":
        """Build from ``agents.deps.AgentDeps`` (+ optional ``StaffReplyProcessor`` for inbound wake-ups)."""
        hook = (lambda now: processor.process_pending(now=now)) if processor is not None else None
        return cls(deps.engine, deps.bus, deps.staff, deps.rules, demo_fast=deps.demo_fast_sla, clock=deps.clock,
                   inbound_hook=hook)

    @property
    def demo_fast(self) -> bool:
        return get_bool("DEMO_FAST_SLA", False) if self._demo_fast is None else bool(self._demo_fast)

    def _session(self):
        from agents.tools import AgentDB  # lazy: core must not import agents at module load

        return AgentDB(self.engine, MONITOR_AGENT).session()

    # ------------------------------------------------------------------ #
    def in_business_hours(self, now: datetime) -> bool:
        bh = self.rules.business_hours or {}
        try:
            from zoneinfo import ZoneInfo

            local = _utc(now).astimezone(ZoneInfo(bh.get("timezone", "Asia/Beirut")))
        except Exception:  # noqa: BLE001 - no tz database: Beirut is UTC+2/+3, assume +2
            local = _utc(now) + timedelta(hours=2)
        day = local.weekday()
        spec = bh.get("sunday") if day == 6 else bh.get("saturday") if day == 5 else bh.get("weekdays")
        if not isinstance(spec, dict):
            return False  # "closed"
        open_t, close_t = (dtime.fromisoformat(spec["open"]), dtime.fromisoformat(spec["close"]))
        return open_t <= local.time().replace(tzinfo=None) < close_t

    def tick_once(self, now: Optional[datetime] = None) -> TickReport:
        now = _utc(now or self.clock())
        report = TickReport(now=now)
        with self._tick_lock:
            if self.inbound_hook is not None:
                try:
                    report.inbound = list(self.inbound_hook(now) or [])
                except Exception as exc:  # noqa: BLE001
                    log.exception("inbound hook failed")
                    report.errors.append(f"inbound:{type(exc).__name__}:{exc}")
            if not self.demo_fast and (self.rules.business_hours or {}).get("pause_sla_outside_hours") \
                    and not self.in_business_hours(now):
                report.paused_outside_hours = True
                return report
            for action_id in self._overdue_ids(now):
                try:
                    self._handle_overdue(action_id, now, report)
                except Exception as exc:  # noqa: BLE001 - one bad row must not stop the others
                    log.exception("SLA handling failed for action %s", action_id)
                    report.errors.append(f"action:{action_id}:{type(exc).__name__}:{exc}")
            if self.rules.course.get("ask_ready_when_eta_reached", True):
                for action_id in self._eta_due_ids(now):
                    try:
                        self._eta_check(action_id, now, report)
                    except Exception as exc:  # noqa: BLE001
                        log.exception("ETA check failed for action %s", action_id)
                        report.errors.append(f"eta:{action_id}:{type(exc).__name__}:{exc}")
        return report

    # ------------------------------------------------------------------ #
    def _overdue_ids(self, now: datetime) -> list[int]:
        with self._session() as gs:
            rows = gs.exec(select(PendingAction).where(PendingAction.status == ActionStatus.WAITING_INTERNAL,
                                                       PendingAction.sla_deadline_at < now)
                           .order_by(PendingAction.sla_deadline_at)).all()
            return [r.action_id for r in rows]

    def _eta_due_ids(self, now: datetime) -> list[int]:
        with self._session() as gs:
            rows = gs.exec(select(PendingAction).where(
                PendingAction.status == ActionStatus.WAITING_INTERNAL,
                PendingAction.action_type == ActionType.ORDER_PREPARATION)).all()
            due = []
            for r in rows:
                p = r.get_payload()
                eta = p.get("expected_eta")
                if eta and not p.get("eta_check_sent") and _utc(datetime.fromisoformat(eta)) <= now:
                    due.append(r.action_id)
            return due

    def _original_subject(self, gs, thread_id: str) -> str:
        first = gs.exec(select(EmailMessage).where(EmailMessage.thread_id == thread_id)
                        .order_by(EmailMessage.created_at)).first()
        return first.subject if first is not None else thread_id

    def _handle_overdue(self, action_id: int, now: datetime, report: TickReport) -> None:
        max_r = self.rules.reminders.max_reminders
        with self._session() as gs:
            a = gs.get(PendingAction, action_id)
            if a is None or a.status is not ActionStatus.WAITING_INTERNAL or _utc(a.sla_deadline_at) >= now:
                return  # handled by someone else since we listed it
            seen = a.reminder_count
            payload = a.get_payload()
            subject = self._original_subject(gs, a.email_thread_id)
            waited = int((now - _utc(a.created_at)).total_seconds())
            if self.rules.should_escalate(seen):
                level = self.rules.reminders.escalate_to
                if a.action_type is ActionType.HUMAN_HANDOFF or a.waiting_on_dept == level:
                    level = self.rules.reminders.second_level_escalation  # the CS Lead itself is late
                target = self.staff.email_for(level)
                claimed = gs.exec(update(PendingAction).where(
                    PendingAction.action_id == action_id,
                    PendingAction.status == ActionStatus.WAITING_INTERNAL,
                    PendingAction.reminder_count == seen,
                ).values(status=ActionStatus.ESCALATED, last_reminder_at=now, payload_json=_merge(
                    payload, escalated_at=now.isoformat(), escalated_to=level))).rowcount == 1
                if not claimed:
                    return
                body = (f"SLA BREACH - escalated after {seen} reminder(s).\n"
                        f"Action #{action_id} {a.action_type.value} for client {a.client_hash} (masked) has been "
                        f"waiting on {a.waiting_on_dept} ({a.assigned_staff_email}) for {_human(waited)} with no "
                        f"reply.\nReference: {_ref(payload)}\nThread: {a.email_thread_id}\n\n"
                        "Please follow up with the department or take over the client conversation.")
                self.bus.send(InternalEmail(
                    thread_id=a.email_thread_id, to=[target], cc=[a.assigned_staff_email],
                    subject=f"[ESCALATION] {subject}"[:200], body=body, kind=EmailKind.ESCALATION,
                    action_type=a.action_type.value, action_id=action_id, client_hash=a.client_hash,
                    session_id=payload.get("session_id"), created_at=now), session=gs)
                report.escalations.append((action_id, level))
                return
            window = self.rules.sla_window(a.action_type, demo_fast=self.demo_fast)
            claimed = gs.exec(update(PendingAction).where(
                PendingAction.action_id == action_id,
                PendingAction.status == ActionStatus.WAITING_INTERNAL,
                PendingAction.reminder_count == seen,
            ).values(reminder_count=seen + 1, last_reminder_at=now, sla_deadline_at=now + window)).rowcount == 1
            if not claimed:
                return
            n = seen + 1
            body = (f"Reminder {n}/{max_r}: client {a.client_hash} (masked) is still waiting.\n"
                    f"Action #{action_id} {a.action_type.value} - reference: {_ref(payload)}\n"
                    f"Waiting on: {a.waiting_on_dept} for {_human(waited)}.\n\n"
                    "Please REPLY ON THIS THREAD. "
                    + ("After the last reminder this case is escalated to the CS Lead." if n >= max_r else ""))
            self.bus.send(InternalEmail(
                thread_id=a.email_thread_id, to=[a.assigned_staff_email],
                cc=[c for c in payload.get("cc", []) if c != a.assigned_staff_email],
                subject=f"[REMINDER {n}/{max_r}] {subject}"[:200], body=body, kind=EmailKind.REMINDER,
                action_type=a.action_type.value, action_id=action_id, client_hash=a.client_hash,
                session_id=payload.get("session_id"), created_at=now), session=gs)
            report.reminders.append((action_id, n))

    def _eta_check(self, action_id: int, now: datetime, report: TickReport) -> None:
        with self._session() as gs:
            a = gs.get(PendingAction, action_id)
            if a is None or a.status is not ActionStatus.WAITING_INTERNAL:
                return
            payload = a.get_payload()
            if payload.get("eta_check_sent"):
                return
            claimed = gs.exec(update(PendingAction).where(
                PendingAction.action_id == action_id, PendingAction.payload_json == a.payload_json,
            ).values(payload_json=_merge(payload, eta_check_sent=True, eta_check_at=now.isoformat()))).rowcount == 1
            if not claimed:
                return
            stock = self.staff.email_for("stock")
            self.bus.send(InternalEmail(
                thread_id=a.email_thread_id, to=[stock], cc=[self.staff.email_for("sales")],
                subject=f"[ORDER] {payload.get('order_id', '')} - ETA reached, is it ready?",
                body=(f"The estimated readiness date for order {payload.get('order_id')} (client {a.client_hash}, "
                      f"masked) has arrived. Is it ready? Please reply on this thread with READY or a new ETA."),
                kind=EmailKind.REMINDER, action_type=a.action_type.value, action_id=action_id,
                client_hash=a.client_hash, session_id=payload.get("session_id"), ref_type="order",
                ref_id=payload.get("order_id"), created_at=now), session=gs)
            report.eta_checks.append(action_id)


def _merge(payload: dict[str, Any], **updates: Any) -> str:
    import json

    return json.dumps({**payload, **updates}, default=str, ensure_ascii=False)


def _ref(payload: dict[str, Any]) -> str:
    for key in ("quote_id", "order_id", "ticket_id"):
        if payload.get(key):
            return f"{key}={payload[key]}"
    if payload.get("item") or payload.get("sku"):
        return f"item={payload.get('item') or payload.get('sku')} x{payload.get('quantity') or '?'}"
    return f"session={payload.get('session_id', '-')}"


def _human(seconds: int) -> str:
    if seconds < 120:
        return f"{seconds} s"
    if seconds < 7200:
        return f"{seconds // 60} min"
    return f"{seconds // 3600} h"


# --------------------------------------------------------------------------
# APScheduler lifecycle (Streamlit-ready)
# --------------------------------------------------------------------------
class SlaScheduler:
    """Background ``tick_once`` every N seconds. ``start()`` / ``stop()`` are idempotent."""

    JOB_ID = "gcs_sla_tick"

    def __init__(self, monitor: SlaMonitor, interval_seconds: Optional[float] = None):
        self.monitor = monitor
        self.interval_seconds = float(interval_seconds or get_int(
            "SLA_POLL_INTERVAL_SECONDS", monitor.rules.reminders.poll_interval_seconds))
        self._scheduler = None
        self._lock = threading.Lock()
        self.ticks = 0
        self.last_report: Optional[TickReport] = None
        self.last_error: Optional[str] = None

    @property
    def running(self) -> bool:
        return bool(self._scheduler is not None and self._scheduler.running)

    def _job(self) -> None:
        try:
            self.last_report = self.monitor.tick_once()
            self.ticks += 1
        except Exception as exc:  # noqa: BLE001 - keep the scheduler alive
            self.last_error = f"{type(exc).__name__}: {exc}"
            log.exception("SLA tick failed")

    def start(self, run_now: bool = True) -> "SlaScheduler":
        with self._lock:
            if self.running:
                return self
            from apscheduler.schedulers.background import BackgroundScheduler

            sched = BackgroundScheduler(timezone="UTC", daemon=True,
                                        job_defaults={"coalesce": True, "max_instances": 1, "misfire_grace_time": 30})
            sched.add_job(self._job, "interval", seconds=self.interval_seconds, id=self.JOB_ID, replace_existing=True,
                          next_run_time=utcnow() if run_now else None)
            sched.start()
            self._scheduler = sched
        return self

    def stop(self, wait: bool = True) -> None:
        with self._lock:
            if self._scheduler is not None:
                if self._scheduler.running:
                    self._scheduler.shutdown(wait=wait)
                self._scheduler = None


_REGISTRY: dict[str, SlaScheduler] = {}
_REGISTRY_LOCK = threading.Lock()


def get_or_start_scheduler(key: str, factory: Callable[[], SlaMonitor],
                           interval_seconds: Optional[float] = None) -> SlaScheduler:
    """One scheduler per key (e.g. the DB URL) per process - safe across Streamlit reruns."""
    with _REGISTRY_LOCK:
        sched = _REGISTRY.get(key)
        if sched is None:
            sched = _REGISTRY[key] = SlaScheduler(factory(), interval_seconds)
        return sched.start()


def get_scheduler(key: str) -> Optional[SlaScheduler]:
    with _REGISTRY_LOCK:
        return _REGISTRY.get(key)


def stop_scheduler(key: str, wait: bool = False) -> bool:
    """Stop and forget the scheduler registered under ``key`` (Streamlit toggle / demo reset)."""
    with _REGISTRY_LOCK:
        sched = _REGISTRY.pop(key, None)
    if sched is None:
        return False
    sched.stop(wait=wait)
    return True


def stop_all_schedulers() -> None:
    with _REGISTRY_LOCK:
        for sched in _REGISTRY.values():
            sched.stop(wait=False)
        _REGISTRY.clear()


atexit.register(stop_all_schedulers)


# --------------------------------------------------------------------------
# Read helpers for the Phase 5 UI (short-lived sessions)
# --------------------------------------------------------------------------
def sla_dashboard(engine: Engine, now: Optional[datetime] = None, include_closed: bool = False) -> list[dict[str, Any]]:
    """Live SLA countdown rows: one per pending action."""
    now = _utc(now or utcnow())
    with Session(engine) as s:
        stmt = select(PendingAction).order_by(PendingAction.sla_deadline_at)
        if not include_closed:
            stmt = stmt.where(PendingAction.status.in_([ActionStatus.WAITING_INTERNAL, ActionStatus.ESCALATED]))  # type: ignore[attr-defined]
        rows = s.exec(stmt).all()
        out = []
        for a in rows:
            p = a.get_payload()
            out.append({
                "action_id": a.action_id, "type": a.action_type.value, "agent": a.active_agent.value,
                "status": a.status.value, "waiting_on": a.waiting_on_dept, "assigned": a.assigned_staff_email,
                "client": a.client_hash, "thread": a.email_thread_id, "ref": _ref(p),
                "reminders": a.reminder_count, "seconds_left": int((_utc(a.sla_deadline_at) - now).total_seconds()),
                "deadline": _utc(a.sla_deadline_at).isoformat(), "escalated_to": p.get("escalated_to"),
            })
        return out


def client_notifications(engine: Engine, *, session_id: Optional[str] = None, client_hash: Optional[str] = None,
                         undelivered_only: bool = False) -> list[ClientNotification]:
    with Session(engine, expire_on_commit=False) as s:
        stmt = select(ClientNotification).order_by(ClientNotification.created_at, ClientNotification.notification_id)
        if session_id:
            stmt = stmt.where(ClientNotification.session_id == session_id)
        if client_hash:
            stmt = stmt.where(ClientNotification.client_hash == client_hash)
        if undelivered_only:
            stmt = stmt.where(ClientNotification.delivered_at.is_(None))  # type: ignore[union-attr]
        return list(s.exec(stmt).all())


def mark_delivered(engine: Engine, notification_ids: list[int], now: Optional[datetime] = None) -> int:
    if not notification_ids:
        return 0
    with Session(engine) as s:
        n = s.exec(update(ClientNotification).where(
            ClientNotification.notification_id.in_(notification_ids),  # type: ignore[union-attr]
            ClientNotification.delivered_at.is_(None),  # type: ignore[union-attr]
        ).values(delivered_at=now or utcnow())).rowcount
        s.commit()
        return n


__all__ = ["SlaMonitor", "SlaScheduler", "TickReport", "get_or_start_scheduler", "stop_all_schedulers",
           "sla_dashboard", "client_notifications", "mark_delivered"]
