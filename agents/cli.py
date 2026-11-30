"""CLI conversation simulator (simulated WhatsApp / email channel).

Run from inside gcs_ai_poc:
    python -m agents.cli                                   # interactive, LLM_MODE from .env
    python -m agents.cli --mock                            # force the offline mock LLM
    python -m agents.cli --sender "+961 70 118 204" --name "Rana"
    python -m agents.cli --script data/raw_transcripts/whatsapp/wa_02_hot_quote_missing_qty.txt --mock

Commands in interactive mode:
    /emails                         internal threads (persisted in email_messages)
    /sla                            pending actions with SLA countdown
    /reply <THREAD> <role> <text>   reply AS staff: role = pm | procurement | sales | stock | cs_lead
                                    | tech (the thread's assigned technician) | <full email address>
    /tick                           run one SLA monitor tick now (reminders / escalations)
    /inbox                          client notifications produced by staff-reply wake-ups
    /state, /quit
With --script, every client line of a WhatsApp export (lines not sent by
"GCS Computer Pro") is replayed as one turn.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import uuid
from pathlib import Path

from agents.graph import GcsAssistant
from agents.schemas import InboundMessage
from core.models import Channel

_WA_LINE = re.compile(r"^\d{2}/\d{2}/\d{4}, \d{2}:\d{2} - ([^:]+): (.*)$")


def _client_lines(path: Path) -> tuple[str, list[str]]:
    sender, lines = None, []
    for raw in path.read_text(encoding="utf-8").splitlines():
        m = _WA_LINE.match(raw)
        if m and m.group(1).strip() != "GCS Computer Pro":
            sender = sender or m.group(1).strip()
            lines.append(m.group(2))
    return sender or "+961 70 000 001", lines


def _print_turn(assistant: GcsAssistant, reply, emails_before: set[str]) -> None:
    print(f"\n[{reply.agent.upper()} | route={reply.route.value} | lang={reply.language.value} | "
          f"llm={reply.llm_backend}{' (FALLBACK)' if reply.llm_fallback_active else ''}"
          f"{' | AI LOCKED' if reply.ai_locked else ''}]")
    print(reply.text or "(AI silent - conversation is with a human)")
    if reply.llm_calls and reply.llm_backend != "mock":
        print(f"  llm calls{' (DEGRADED)' if reply.llm_degraded else ''}:", " | ".join(reply.llm_calls))
    if reply.actions:
        print("  actions:", ", ".join(reply.actions))
    for e in [m for m in assistant.deps.bus.all() if m.message_id not in emails_before]:
        print(f"  >> internal email {e.thread_id} to={e.to} cc={e.cc}\n     {e.subject}")


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="GCS multi-agent CLI simulator")
    p.add_argument("--sender", default=None, help="client phone/email (masked before any LLM call)")
    p.add_argument("--name", default=None, help="WhatsApp profile name (masked)")
    p.add_argument("--channel", choices=[c.value for c in Channel], default="WHATSAPP")
    p.add_argument("--script", type=Path, help="replay the client lines of a WhatsApp export")
    p.add_argument("--mock", action="store_true", help="force LLM_MODE=mock")
    p.add_argument("--session", default=None, help="session id (default: new random demo session)")
    p.add_argument("--db-url", default=None, help="override DATABASE_URL (e.g. a throwaway copy)")
    p.add_argument("--checkpoint-db", default=None, help="override CHECKPOINT_DB")
    args = p.parse_args(argv)

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    assistant = GcsAssistant.from_env(llm_mode="mock" if args.mock else None, db_url=args.db_url,
                                      checkpoint_db=args.checkpoint_db)
    session = args.session or f"cli-{uuid.uuid4().hex[:8]}"
    llm = assistant.deps.llm
    print(f"GCS simulator | LLM={llm.name}" + (f" (fallback: {llm.fallback_reason})" if llm.fallback_active else "")
          + f" | session={session}")

    def send(sender: str, text: str) -> None:
        before = {e.message_id for e in assistant.deps.bus.all()}
        reply = assistant.handle(InboundMessage(channel=Channel(args.channel), sender_id=sender, text=text,
                                                display_name=args.name, session_id=session))
        _print_turn(assistant, reply, before)

    if args.script:
        sender, lines = _client_lines(args.script)
        sender = args.sender or sender
        for line in lines:
            print(f"\nCLIENT> {line}")
            send(sender, line)
        return 0

    sender = args.sender or "+961 70 000 001"
    from agents.wakeups import StaffReplyProcessor
    from core.state_tracker import SlaMonitor, client_notifications, sla_dashboard

    processor = StaffReplyProcessor(assistant.deps, assistant)
    monitor = SlaMonitor.from_deps(assistant.deps, processor)
    roles = {"pm": "pricing_manager", "procurement": "procurement", "sales": "sales", "stock": "stock",
             "cs_lead": "cs_lead", "management": "management"}
    print("Type a client message (/emails, /sla, /reply, /tick, /inbox, /state, /quit).")
    while True:
        try:
            text = input("\nCLIENT> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if not text:
            continue
        if text == "/quit":
            return 0
        if text == "/emails":
            for e in assistant.deps.bus.all():
                print(f"\n--- {e.thread_id} | {e.direction} {e.kind.value} | from={e.sender} to={e.to} cc={e.cc}"
                      f"{' | ' + e.processing_result if e.processing_result else ''}\n{e.subject}\n{e.body}")
            continue
        if text == "/sla":
            for row in sla_dashboard(assistant.deps.engine):
                print(f"  #{row['action_id']} {row['type']:17} {row['status']:16} {row['waiting_on']:15} "
                      f"{row['seconds_left']:>6}s reminders={row['reminders']} {row['thread']} {row['ref']}")
            continue
        if text == "/tick":
            r = monitor.tick_once()
            print(f"  reminders={r.reminders} escalations={r.escalations} eta_checks={r.eta_checks} "
                  f"inbound={len(r.inbound)} errors={r.errors}")
            continue
        if text == "/inbox":
            for n in client_notifications(assistant.deps.engine, session_id=session):
                print(f"  [{n.created_at:%H:%M:%S}] {n.agent.value}: {n.text}")
            continue
        if text.startswith("/reply "):
            parts = text.split(maxsplit=3)
            if len(parts) < 4:
                print("  usage: /reply <THREAD> <role> <text>   (use \\n for line breaks)")
                continue
            _, thread, role, body = parts
            if role == "tech":
                rows = [r for r in sla_dashboard(assistant.deps.engine, include_closed=True) if r["thread"] == thread]
                sender_addr = rows[0]["assigned"] if rows else ""
            else:
                sender_addr = role if "@" in role else assistant.deps.staff.email_for(roles.get(role, role))
            res = processor.submit_reply(thread, sender_addr, body.replace("\\n", "\n"))
            print(f"  wake-up: {res.status} | {res.result}")
            if res.client_text:
                print(f"\n[{(res.agent or '').upper()} -> client, async]\n{res.client_text}")
            continue
        if text == "/state":
            print(json.dumps(assistant.state(session), indent=2, default=str, ensure_ascii=False))
            continue
        send(sender, text)


if __name__ == "__main__":
    raise SystemExit(main())
