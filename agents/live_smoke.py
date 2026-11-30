"""One-command live check of real Gemini structured outputs (uses quota: ~5 small calls).

    python -m agents.live_smoke

Calls GeminiLLM directly (no silent fallback) so a wrong key/model name or a 429
is reported instead of hidden. Exit code 0 = all structured outputs valid.
Only synthetic, PII-free messages are sent.
"""
from __future__ import annotations

import sys
import time

from agents.llm import GeminiLLM, is_quota_error
from agents.schemas import FaqAnswer, Intent, Language, TriageResult

CASES: list[tuple[str, set[Intent], bool]] = [
    ("bonjour, ayya se3a btefta7o l sabet?", {Intent.FAQ}, False),
    ("2adde l Asus Vivobook 15 X1504VA? baddi 2, 3ajil", {Intent.PRICE_QUOTE}, False),
    ("ya zalame l UPS kharben, bi zammer w fi daw a7mar", {Intent.SUPPORT}, False),
    ("baddi ehke ma3 7ada, 7awelne 3a moudir", {Intent.HUMAN_REQUEST}, True),
]
FAQ_CONTEXT = ("[source: store_policies.md | 2. Operating Hours & Holiday Schedules]\n"
               "- Monday - Friday Hours: 9:00 AM till 7:00 PM\n- Saturday Hours: 9:00 AM till 1:30 PM\n- Sunday Hours: Closed")


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        g = GeminiLLM()
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL: cannot build Gemini client: {exc}")
        return 2
    print(f"Gemini live smoke | triage model={g.fast_model} | answer model={g.model}")
    ok = True
    for text, expected, lock in CASES:
        t0 = time.perf_counter()
        try:
            out = g.triage(text)
        except Exception as exc:  # noqa: BLE001
            kind = "429/QUOTA" if is_quota_error(exc) else type(exc).__name__
            print(f"  FAIL [{kind}] {text!r}: {str(exc)[:200]}")
            return 3 if is_quota_error(exc) else 1
        good = isinstance(out, TriageResult) and out.intent in expected and (out.human_request or not lock)
        ok &= good
        print(f"  {'OK ' if good else 'BAD'} {time.perf_counter() - t0:4.1f}s {out.language.value:8} {out.intent.value:14}"
              f" q={out.normalized_query_en!r} human={out.human_request} anger={out.anger_score:.2f}")
    try:
        ans = g.answer_faq("opening hours saturday", Language.ARABIZI, FAQ_CONTEXT)
    except Exception as exc:  # noqa: BLE001
        print(f"  FAIL FAQ: {type(exc).__name__}: {str(exc)[:200]}")
        return 1
    good = isinstance(ans, FaqAnswer) and ans.grounded and "1:30" in ans.answer
    ok &= good
    print(f"  {'OK ' if good else 'BAD'} FAQ (arabizi): {ans.answer!r}")
    print("RESULT:", "PASS" if ok else "CHECK OUTPUT (structured outputs parsed, but labels differ)")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
