"""One-command live check of real Gemini structured outputs (uses quota: ~5-8 small calls).

    python -m agents.live_smoke                 # run the checks
    python -m agents.live_smoke --list-models   # also list the Gemini models this API key can call

Calls :class:`GeminiLLM` directly - **never the mock** - so a wrong key/model name, a
dropped connection or a 429 is reported instead of hidden. The adapter's own resilience
ladder still applies (same-model retry on transient errors, then GEMINI_MODEL <->
GEMINI_FAST_MODEL), and every line prints the model that *actually* answered and, when a
fallback happened, which attempts failed first.

Exit codes: 0 = all checks passed on a live model · 1 = a check failed / labels differ ·
2 = no client (key) · 3 = quota (429). Only synthetic, PII-free messages are sent.
"""
from __future__ import annotations

import argparse
import sys
import time

from agents.llm import GeminiLLM, LLMCall, error_kind, is_quota_error
from agents.schemas import FaqAnswer, Intent, Language, TriageResult

CASES: list[tuple[str, set[Intent], bool]] = [
    ("bonjour, ayya se3a btefta7o l sabet?", {Intent.FAQ}, False),
    ("2adde l Asus Vivobook 15 X1504VA? baddi 2, 3ajil", {Intent.PRICE_QUOTE}, False),
    ("ya zalame l UPS kharben, bi zammer w fi daw a7mar", {Intent.SUPPORT}, False),
    ("baddi ehke ma3 7ada, 7awelne 3a moudir", {Intent.HUMAN_REQUEST}, True),
]
FAQ_CONTEXT = ("[source: store_policies.md | 2. Operating Hours & Holiday Schedules]\n"
               "- Monday - Friday Hours: 9:00 AM till 7:00 PM\n- Saturday Hours: 9:00 AM till 1:30 PM\n- Sunday Hours: Closed")


def _served(call: LLMCall | None) -> str:
    if call is None:
        return "served_by=?"
    if not call.degraded:
        return f"served_by={call.served_by}"
    return f"served_by={call.served_by} [FALLBACK from {call.requested}; failed: {'; '.join(call.attempts)}]"


def list_models(api_key: str) -> None:
    from google import genai

    print("Models on this key (generateContent, flash/pro):")
    client = genai.Client(api_key=api_key)  # keep a reference: a GC'd client closes its HTTP pool mid-pagination
    for m in client.models.list():
        if ("flash" in m.name or "pro" in m.name) and "generateContent" in (m.supported_actions or []):
            print(f"  {m.name.removeprefix('models/')}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--list-models", action="store_true", help="list Gemini models available to the API key")
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        g = GeminiLLM()
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL: cannot build Gemini client: {exc}")
        return 2
    if args.list_models:
        try:
            list_models(g.api_key)
        except Exception as exc:  # noqa: BLE001
            print(f"  (could not list models: {error_kind(exc)} {str(exc)[:160]})")
    print(f"Gemini live smoke | configured: triage ladder={g.fast_model} -> {g.model} | "
          f"FAQ ladder={g.model} -> {g.fast_model} | transient retries={g.transient_retries}")
    ok, degraded, served = True, 0, set()

    for text, expected, lock in CASES:
        t0 = time.perf_counter()
        try:
            out = g.triage(text)
        except Exception as exc:  # noqa: BLE001
            print(f"  FAIL [{error_kind(exc)}] {text!r}: {str(exc)[:200]}  ({_served(g.last_call)})")
            if is_quota_error(exc):
                return 3
            ok = False
            continue
        call = g.last_call
        served.add(call.served_by if call else "?")
        degraded += bool(call and call.degraded)
        good = isinstance(out, TriageResult) and out.intent in expected and (out.human_request or not lock)
        ok &= good
        print(f"  {'OK ' if good else 'BAD'} {time.perf_counter() - t0:5.1f}s triage {out.language.value:8} "
              f"{out.intent.value:14} q={out.normalized_query_en!r} human={out.human_request} "
              f"anger={out.anger_score:.2f}\n        {_served(call)}")

    t0 = time.perf_counter()
    try:
        ans = g.answer_faq("opening hours saturday", Language.ARABIZI, FAQ_CONTEXT)
    except Exception as exc:  # noqa: BLE001
        print(f"  FAIL [{error_kind(exc)}] FAQ: {str(exc)[:200]}  ({_served(g.last_call)})")
        return 3 if is_quota_error(exc) else 1
    call = g.last_call
    served.add(call.served_by if call else "?")
    degraded += bool(call and call.degraded)
    good = isinstance(ans, FaqAnswer) and ans.grounded and "1:30" in ans.answer
    ok &= good
    print(f"  {'OK ' if good else 'BAD'} {time.perf_counter() - t0:5.1f}s FAQ (arabizi): {ans.answer!r}\n"
          f"        {_served(call)}")

    print(f"Live models that actually answered: {', '.join(sorted(served))} | "
          f"checks served by a fallback model: {degraded} | open circuits: {g.breaker.status() or 'none'}")
    print("RESULT:", "PASS (all checks answered by a live Gemini model; mock never used)" if ok
          else "FAIL / CHECK OUTPUT")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
