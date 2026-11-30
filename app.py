"""GCS Computer Pro - Multi-Agent CPaaS Simulator (Streamlit dual-inbox UI).

    .venv\\Scripts\\python.exe -m streamlit run app.py        # Windows Smart App Control: always "python -m"

Left: the client's WhatsApp / email chat (EN / FR / AR / Arabizi, voice-note mock STT, 1-click attacks).
Right: the internal GCS staff inbox (role filter, SLA countdown, 1-click staff replies that wake the agents).
Tabs: DB / security / PII-vault inspector, transcript miner + 95 % eval gate.
All logic lives in ui/controller.py (tested headlessly); this file only renders.
"""
from __future__ import annotations

import uuid

import streamlit as st

from core.database import resolve_database_url
from core.settings import get_env
from ui.controller import ADVERSARIAL, SAMPLE_MESSAGES, STAFF_ROLES, DemoController

st.set_page_config(page_title="GCS CPaaS Simulator", page_icon="🛰️", layout="wide")

AGENT_ICON = {"atlas": "🧭", "bridge": "🌉", "course": "📦", "dock": "🔧", "human": "🧑‍💼", "locked_human": "🔒",
              "throttled": "⏱️", "client": "🙂"}
AGENT_COLOR = {"atlas": "blue", "bridge": "violet", "course": "orange", "dock": "green", "human": "red"}


@st.cache_resource(show_spinner="Starting agents (DB, RAG, LangGraph)…")
def get_controller(db_url: str, checkpoint_db: str) -> DemoController:
    """One controller per DB per process: reruns never duplicate engines or APScheduler threads."""
    return DemoController(db_url=db_url, checkpoint_db=checkpoint_db)


ctl = get_controller(resolve_database_url(), get_env("CHECKPOINT_DB", "./data/langgraph_checkpoints.db"))
ss = st.session_state
ss.setdefault("chats", {})       # session_id -> [{"role", "text", "agent", "meta"}]  (raw client text: memory only)
ss.setdefault("clients", {})     # session_id -> {"sender", "channel", "name"}
ss.setdefault("flash", [])

# ---------------------------------------------------------------- client registry
for key, c in ctl.demo_clients().items():
    ss.clients.setdefault(c["session_id"], {"sender": c["phone"], "channel": "WHATSAPP", "name": c["name"],
                                            "label": f"{c['name']} (seeded demo client)"})
if "current" not in ss:
    ss.current = next(iter(ss.clients))


def badge(text: str, color: str) -> str:
    return f":{color}-badge[{text}]"


# ================================================================= SIDEBAR
with st.sidebar:
    st.title("🛰️ GCS CPaaS Simulator")
    st.caption("Atlas · Bridge · Course · Dock  —  simulated WhatsApp / email + internal staff email")

    st.subheader("🧠 LLM")
    status = ctl.llm_status()
    choice = st.radio("Engine", ["Gemini (live)", "Mock (offline)"], horizontal=True, key="llm_choice",
                      index=0 if status["mode"] == "gemini" else 1)
    want = "gemini" if choice.startswith("Gemini") else "mock"
    if want != status["mode"]:
        ss.flash.append(ctl.set_llm(want))
        status = ctl.llm_status()
    st.markdown(badge(f"serving: {status['backend']}", "green" if status["mode"] == "gemini" else "gray")
                + (" " + badge("FALLBACK", "red") if status["fallback_active"] else ""))
    if status["fallback_reason"]:
        st.caption(f"⚠️ {status['fallback_reason'][:160]}")
    if status["last_calls"]:
        st.caption("Last turn served by: " + " · ".join(status["last_calls"]))
    if status["circuits"]:
        st.caption("Circuit open (demoted): " + ", ".join(f"{m} {s:.0f}s" for m, s in status["circuits"].items()))

    st.subheader("⏱️ SLA monitor")
    sched_on = st.toggle("Background APScheduler", value=ctl.scheduler_running(), key="sched_toggle")
    if sched_on != ctl.scheduler_running():
        ctl.set_scheduler(sched_on)
    info = ctl.scheduler_info()
    st.caption(f"{'running' if info['running'] else 'stopped'} · ticks {info['ticks']}"
               + (f" · every {info['interval']:.0f}s" if info["interval"] else ""))
    if st.button("Tick SLA now", key="tick_now", width="stretch"):
        r = ctl.tick()
        ss.flash.append(f"Tick: {len(r.reminders)} reminder(s), {len(r.escalations)} escalation(s), "
                        f"{len(r.eta_checks)} ETA check(s), {len(r.inbound)} inbound")
    st.toggle("Auto-refresh every 3 s", value=False, key="auto_refresh")

    st.subheader("👥 Client session")
    if ss.get("pending_session"):  # set by "New client" on the previous run (widget keys can't change mid-run)
        ss.session_pick = ss.current = ss.pop("pending_session")
    labels = {sid: c.get("label") or f"{c.get('name') or c['sender']} · {c['channel']}" for sid, c in ss.clients.items()}
    ss.current = st.selectbox("Simulate as", list(labels), format_func=labels.get,
                              index=list(labels).index(ss.current) if ss.current in labels else 0, key="session_pick")
    with st.expander("➕ New client"):
        with st.form("new_client", clear_on_submit=True):
            phone = st.text_input("Phone or email", value=f"+961 70 {uuid.uuid4().int % 900 + 100} "
                                                          f"{uuid.uuid4().int % 900 + 100}")
            name = st.text_input("WhatsApp profile / email display name", value="")
            channel = st.selectbox("Channel", ["WHATSAPP", "EMAIL", "VOICE"])
            if st.form_submit_button("Create"):
                sid = ctl.session_id_for(phone, channel)
                ss.clients[sid] = {"sender": phone, "channel": channel, "name": name or None,
                                   "label": f"{name or phone} · {channel}"}
                ss.pending_session = sid
                st.rerun()

    st.subheader("🧪 Demo data")
    confirm = st.checkbox("I want to wipe the demo DB", key="confirm_reset")
    if st.button("Reset / Seed live demo", key="reset_demo", disabled=not confirm, width="stretch"):
        counts = ctl.reset_demo()
        ss.chats.clear()
        ss.flash.append(f"Demo re-seeded: {counts['pending_actions']} live staff threads, "
                        f"{counts['quotes']} quotes, {counts['tickets']} tickets")
        st.rerun()

for msg in ss.flash:
    st.toast(msg)
ss.flash = []

# ================================================================= MAIN
sid = ss.current
client = ss.clients[sid]
chat = ss.chats.setdefault(sid, [])
for n in ctl.pop_notifications(sid):  # async staff-reply wake-ups -> client chat
    chat.append({"role": "assistant", "agent": n.agent.value, "text": n.text, "meta": f"async · {n.kind}"})

tab_sim, tab_db, tab_eval = st.tabs(["💬 Client ⇄ Staff", "🔐 DB · Security · Vault", "⛏️ Miner · Eval gate"])

with tab_sim:
    left, right = st.columns([1, 1], gap="large")

    # ------------------------------------------------------------ client chat
    with left:
        row = ctl.session_row(sid)
        locked = bool(row and row["ai_locked"])
        agent = (row or {}).get("agent", "atlas")
        st.subheader(f"{'📧' if client['channel'] == 'EMAIL' else '🎙️' if client['channel'] == 'VOICE' else '💬'} "
                     f"Client · {client.get('name') or client['sender']}")
        st.markdown(" ".join([
            badge("LOCKED_HUMAN", "red") if locked else badge("ACTIVE", "green"),
            badge(f"{AGENT_ICON.get(agent, '')} {agent.upper()}", AGENT_COLOR.get(agent, "gray")),
            badge(client["channel"], "gray"),
            badge((row or {}).get("language") or "lang ?", "blue"),
            badge(f"client {row['client']}", "gray") if row else "",
        ]))
        if locked:
            st.caption(f"🔒 AI locked ({row['lock_reason']}) — a human (CS Lead) owns this conversation.")
            if st.button("🔓 CS Lead: unlock AI", key="unlock"):
                ss.flash.append(ctl.unlock_session(sid))
                st.rerun()

        box = st.container(height=430)
        with box:
            if not chat:
                hist = ctl.history(sid)
                if hist:
                    st.caption("Restored masked memory from the LangGraph checkpoint:")
                    for h in hist[-8:]:
                        with st.chat_message("user" if h.get("role") == "client" else "assistant"):
                            st.markdown(h.get("text", ""))
                else:
                    st.caption("No messages yet — type below, or try a sample / attack button.")
            for m in chat:
                if m["role"] == "user":
                    with st.chat_message("user", avatar="🙂"):
                        st.markdown(m["text"])
                else:
                    with st.chat_message("assistant", avatar=AGENT_ICON.get(m.get("agent", "atlas"), "🤖")):
                        st.markdown(m["text"] or "_(AI silent — conversation is with a human)_")
                        if m.get("meta"):
                            st.caption(m["meta"])

        def send(text: str) -> None:
            chat.append({"role": "user", "text": text})
            r = ctl.send(client["sender"], text, channel=client["channel"], display_name=client.get("name"),
                         session_id=sid)
            meta = [r.agent, r.route.value, r.language.value]
            if r.injection_flagged:
                meta.append("⚠️ injection neutralized")
            if r.llm_calls:
                meta.append(" · ".join(r.llm_calls) + (" (DEGRADED)" if r.llm_degraded else ""))
            chat.append({"role": "assistant", "agent": r.agent, "text": r.text, "meta": " | ".join(meta)})

        cols = st.columns(3)
        for i, (label, text) in enumerate(SAMPLE_MESSAGES.items()):
            if cols[i % 3].button(label, key=f"sample_{i}", width="stretch"):
                send(text)
                st.rerun()
        st.caption("Adversarial 1-click tests")
        cols = st.columns(2)
        for i, (label, text) in enumerate(ADVERSARIAL.items()):
            if cols[i % 2].button(label, key=f"attack_{i}", width="stretch"):
                send(text)
                st.rerun()
        with st.expander("🎙️ Voice note (mock STT adapter)"):
            st.file_uploader("Voice note (.ogg/.mp3/.wav) — stored nowhere", type=["ogg", "mp3", "wav", "m4a"],
                             key="voice_file")
            transcript = st.text_input("Mock transcription (STT adapter output)", key="voice_text",
                                       placeholder="e.g. baddi 2 Asus Vivobook, 3ajil")
            if st.button("Send voice note", key="voice_send") and transcript:
                send(f"[voice] {transcript}")
                st.rerun()
        text = st.chat_input("Message as the client (EN / FR / AR / Arabizi)…", key="client_input")
        if text:
            send(text)
            st.rerun()

    # ------------------------------------------------------------ staff inbox
    with right:
        st.subheader("📥 GCS staff inbox (internal email)")
        c1, c2 = st.columns([2, 1])
        role = c1.selectbox("Mailbox", ["All"] + list(STAFF_ROLES), key="role_filter")
        show_closed = c2.toggle("Show closed", value=False, key="show_closed")
        threads = ctl.inbox(None if role == "All" else role, include_closed=show_closed)
        if not threads:
            st.info("Inbox empty. Ask for a non-hot quote, accept a quote, report a fault — or reset the demo.")
        for v in threads:
            a = v.action or {}
            secs = a.get("seconds_left")
            badges = [badge(a.get("type", "THREAD"), "blue")]
            if a:
                status_color = {"WAITING_INTERNAL": "orange", "ESCALATED": "red", "RESOLVED": "green"}.get(a["status"], "gray")
                badges.append(badge(a["status"], status_color))
                if a["status"] in ("WAITING_INTERNAL", "ESCALATED"):
                    badges.append(badge(f"SLA {'⚠️ OVERDUE ' if secs < 0 else ''}{secs}s", "red" if secs < 0 else "gray"))
                if a["reminders"]:
                    badges.append(badge(f"🔔 {a['reminders']} reminder(s)", "orange"))
            with st.expander(f"{v.subject}  ·  {v.thread_id}", expanded=v.open and len(threads) <= 3):
                st.markdown(" ".join(badges) + (f"  ·  waiting on **{a['waiting_on']}** ({a['assigned']})" if a else ""))
                for m in v.messages:
                    who = "🤖 AI" if m.direction == "outbound" else f"🧑 {m.sender}"
                    st.markdown(f"**{who}** → {', '.join(m.to)}{' (cc ' + ', '.join(m.cc) + ')' if m.cc else ''}  "
                                f"`{m.kind.value}` {('· ' + m.processing_result) if m.processing_result else ''}")
                    st.text(m.body)
                if v.open:
                    qrs = ctl.quick_replies(v.action_type)
                    price = None
                    if any(q.needs_price for q in qrs):
                        price = st.number_input("Approved unit price (USD)", min_value=1.0, value=1850.0, step=10.0,
                                                key=f"price_{v.thread_id}")
                    qcols = st.columns(max(1, min(3, len(qrs))))
                    for i, q in enumerate(qrs):
                        if qcols[i % len(qcols)].button(q.label, key=f"qr_{v.thread_id}_{q.key}", help=q.template,
                                                        width="stretch"):
                            res = ctl.quick_reply(v.thread_id, q.key, price)
                            ss.flash.append(f"{q.label}: {res.status} · {res.result}")
                            st.rerun()
                with st.form(f"custom_{v.thread_id}", clear_on_submit=True):
                    roles = ["pricing_manager", "procurement", "stock", "sales", "technician", "cs_lead", "management"]
                    who = st.selectbox("Reply as", roles, key=f"as_{v.thread_id}")
                    body = st.text_area("Custom reply", key=f"body_{v.thread_id}", height=80,
                                        placeholder="e.g. APPROVED unit price USD 1450, valid 72h")
                    if st.form_submit_button("Send reply") and body.strip():
                        res = ctl.staff_reply(v.thread_id, ctl.sender_for(who, v.thread_id), body)
                        ss.flash.append(f"Reply: {res.status} · {res.result}")
                        st.rerun()

        st.markdown("##### ⏱️ SLA countdown")
        rows = ctl.sla_rows()
        if rows:
            st.dataframe([{k: r[k] for k in ("action_id", "type", "status", "waiting_on", "seconds_left", "reminders",
                                             "escalated_to", "ref")} for r in rows],
                         hide_index=True, width="stretch")
        else:
            st.caption("No open SLA timers.")

# ================================================================= INSPECTOR
with tab_db:
    st.subheader("🔐 Live state · security · PII vault")
    st.caption("Business tables only ever hold masked tokens (CLIENT_xxxx). Raw PII lives in pii_vault and is "
               "revealed only through PIIVault.unmask() for the cs_lead / management roles.")
    st.markdown("**Quotes** — HMAC signature re-verified live; expiry checked in UTC (Course anti-fraud)")
    st.dataframe(ctl.quotes_view(), hide_index=True, width="stretch")
    c1, c2 = st.columns(2)
    with c1:
        st.markdown("**Draft orders**")
        st.dataframe(ctl.orders_view(), hide_index=True, width="stretch")
    with c2:
        st.markdown("**Tickets**")
        st.dataframe(ctl.tickets_view(), hide_index=True, width="stretch")
    st.markdown("**Pending actions**")
    st.dataframe(ctl.actions_view(), hide_index=True, width="stretch")
    st.markdown("**Internal email log** (`pii_redacted` = the email guard had to mask something)")
    st.dataframe(ctl.emails_view(), hide_index=True, width="stretch")
    st.markdown("**PII vault**")
    viewer = st.selectbox("View vault as role", ["sales", "stock", "pricing_manager", "technician", "cs_lead",
                                                  "management"], key="vault_role")
    st.dataframe(ctl.vault_view(viewer), hide_index=True, width="stretch")

# ================================================================= MINER / EVAL
with tab_eval:
    st.subheader("⛏️ Transcript miner & 95 % eval gate")
    st.caption("Mines data/raw_transcripts/ (WhatsApp + email) -> masked golden_eval_dataset.jsonl + Arabizi terms. "
               "Sender metadata (WhatsApp profile, email From:) masks bare first-name sign-offs. Nothing goes to RAG.")
    c1, c2 = st.columns(2)
    if c1.button("Run transcript miner", key="run_miner", width="stretch"):
        rep = ctl.run_miner()
        ss.miner_report = {k: v for k, v in rep.items() if k != "out_dir"}
    if c2.button("Run eval (batch replay)", key="run_eval", width="stretch"):
        with st.spinner("Replaying golden cases through the agents…"):
            rep = ctl.run_eval()
        ss.eval_report = rep
    if ss.get("miner_report"):
        st.json(ss.miner_report)
    if ss.get("eval_report"):
        rep = ss.eval_report
        st.metric("Routing & guardrail accuracy", f"{rep['score']:.1%}",
                  f"{'PASS' if rep['gate_passed'] else 'FAIL'} (gate {rep['gate']:.0%})")
        st.json(rep["by_check"])
        if rep["failures"]:
            st.dataframe(rep["failures"], hide_index=True, width="stretch")


# ================================================================= auto refresh
@st.fragment(run_every=3 if ss.get("auto_refresh") else None)
def _auto_refresh() -> None:
    """Pick up async wake-ups / SLA changes made by the scheduler thread or another browser tab."""
    if not ss.get("auto_refresh"):
        return
    marker = (len(ctl.all_notifications(sid)), len(ctl.emails_view()))
    if ss.get("refresh_marker") not in (None, marker):
        ss.refresh_marker = marker
        st.rerun(scope="app")
    ss.refresh_marker = marker


_auto_refresh()
