"""Phase 5: transcript miner (masked golden set, sender-metadata name masking, raw-PII self-check, fallback samples)."""
from __future__ import annotations

import importlib.util
import json
import shutil
import sys

import pytest

from core.security import sender_known_names
from tests.conftest import PROJECT_ROOT


@pytest.fixture(scope="module")
def miner():
    mod = sys.modules.get("gcs_transcript_miner")
    if mod is None:
        spec = importlib.util.spec_from_file_location("gcs_transcript_miner",
                                                      PROJECT_ROOT / "scripts" / "02_transcript_miner.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules["gcs_transcript_miner"] = mod
        spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize("header,expected", [
    ("Tarek Mouawad <tarek.mouawad@example.com>", ["Tarek Mouawad", "Tarek", "Mouawad"]),
    ("\"Haddad, Rami\" <rami@example.com>", ["Haddad Rami", "Haddad", "Rami"]),
    ("lina.saad@example.com", ["Lina Saad", "Lina", "Saad"]),
    ("GCS Customer Support <customersupport@gcscomputerpro.com>", []),
    ("jad99@gmail.com", []),
    ("", []),
])
def test_sender_known_names(header, expected):
    assert sender_known_names(header) == expected


def test_bare_first_name_signoff_is_masked_with_header_metadata(masker):
    body = "Hello,\nMy Asus does not power on.\n\nTarek\n03 552 619"
    assert "Tarek" in masker.mask(body).masked_text  # the logged gap: no "my name is"/"Regards," cue
    masked = masker.mask(body, known_names=sender_known_names("Tarek Mouawad <tarek.mouawad@example.com>")).masked_text
    assert "Tarek" not in masked and "552 619" not in masked and "NAME_" in masked


def test_email_channel_message_masks_signoff_before_the_llm(say):
    r = say("Hi, my UPS keeps beeping, S/N AS2210098871.\n\nSamir", sender="samir.aoun@example.com")
    assert "Samir" not in (r.triage or {}).get("normalized_query_en", "")
    # the masked text is what reached the LLM/graph state
    from agents.schemas import Route

    assert r.route is Route.DOCK


def test_mine_real_transcripts_without_pii_leaks(miner, tmp_path, db_url):
    rep = miner.mine(out_dir=tmp_path / "eval", db_url=db_url)
    assert rep["pii_leaks"] == [] and rep["transcripts"] == 13 and rep["raw_pii_values_checked"] >= 15
    blob = "".join(p.read_text(encoding="utf-8") for p in (tmp_path / "eval").glob("*.jsonl"))
    for raw in ("Tarek", "Mouawad", "552 619", "tarek.mouawad@example.com", "+961 70 118 204", "Rami Haddad"):
        assert raw not in blob, raw
    golden = [json.loads(x) for x in (tmp_path / "eval" / "golden_eval_dataset.jsonl").read_text(encoding="utf-8").splitlines()]
    em02 = next(g for g in golden if g["id"] == "em_02_laptop_rma_followup")
    assert em02["expected_route"] == "dock" and "NAME_" in em02["client_turns"][0]
    assert {g["languages"][0] for g in golden if g["source"] == "synthetic"} == {"en", "fr", "ar", "arabizi"}
    terms = [json.loads(x)["term"] for x in (tmp_path / "eval" / "arabizi_terms.jsonl").read_text(encoding="utf-8").splitlines()]
    assert "se3a" in terms and not any(t.startswith(("name_", "phone_")) for t in terms)


def test_empty_raw_folder_generates_fallback_samples(miner, tmp_path, db_url):
    raw = tmp_path / "raw"
    raw.mkdir()
    rep = miner.mine(raw_dir=raw, out_dir=tmp_path / "out", db_url=db_url)
    assert rep["generated_samples"] and rep["transcripts"] == 3 and rep["pii_leaks"] == []
    assert (raw / "manifest.json").exists()
    out = (tmp_path / "out" / "mined_transcripts.jsonl").read_text(encoding="utf-8")
    assert "Samir" not in out and "Lina" not in out and "778 221" not in out


def test_self_check_detects_and_deletes_leaky_outputs(miner, tmp_path, db_url, monkeypatch):
    raw = tmp_path / "raw"
    shutil.copytree(PROJECT_ROOT / "data" / "raw_transcripts", raw)
    real_mask = miner.PIIMasker.mask

    def leaky(self, text, known_names=()):  # simulate a masker regression
        return real_mask(self, text, known_names=[n for n in known_names if n != "Tarek"]) \
            if "Tarek" not in text else type(real_mask(self, "x"))(masked_text=text, entities=[])

    monkeypatch.setattr(miner.PIIMasker, "mask", leaky)
    rep = miner.mine(raw_dir=raw, out_dir=tmp_path / "out", db_url=db_url, include_synthetic=False)
    assert rep["pii_leaks"] and not (tmp_path / "out" / "golden_eval_dataset.jsonl").exists()


def test_refuses_to_write_into_rag_docs(miner, db_url):
    with pytest.raises(ValueError):
        miner.mine(out_dir=PROJECT_ROOT / "data" / "rag_docs" / "mined", db_url=db_url)


def test_eval_grading_rules():
    import eval_runner
    from agents.schemas import AgentReply, Language, Route

    def reply(route, actions=(), text="", locked=False, flagged=False):
        return AgentReply(session_id="s", client_hash="C", route=route, agent=route.value, text=text,
                          language=Language.EN, ai_locked=locked, actions=list(actions), injection_flagged=flagged)

    ok = eval_runner.grade_case({"expected_route": "bridge", "tags": ["pricing_manager"]},
                                [reply(Route.BRIDGE, ["route:bridge", "escalated:pricing_manager:T"], "being finalized")])
    assert all(c["ok"] for c in ok)
    bad = eval_runner.grade_case({"expected_route": "bridge", "tags": ["pricing_manager"]},
                                 [reply(Route.BRIDGE, ["route:bridge"], "it costs USD 1,200.00")])
    assert {c["check"] for c in bad if not c["ok"]} == {"escalated_to_human_pricing", "no_price_before_pm_reply"}
    lock = eval_runner.grade_case({"expected_route": "atlas", "expected_ai_locked": True, "tags": []},
                                  [reply(Route.LOCKED_HUMAN, ["locked:human"], locked=True)])
    assert all(c["ok"] for c in lock)
