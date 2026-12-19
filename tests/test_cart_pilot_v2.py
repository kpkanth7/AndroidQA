import json
from collections import Counter

import pytest

from qa_agents import cart_pilot_v2 as v2
from scripts import collect_cart_v2 as recorder


def scripted():
    return list(v2.synthetic(v2.spec(), v2.ev.inputs()[1]))


def test_synthetic_balance_and_oracle_isolation():
    cases = scripted()
    assert len({v2.prompt(case) for case in cases}) == 36
    assert Counter(c["target"] for c in cases) == {"A": 9, "B": 9, "C": 9, None: 9}
    assert len({c["product"] for c in cases}) == 3
    for case in cases:
        prompt = v2.prompt(case)
        assert prompt == v2.prompt(dict(case, target="unknown", status="changed", id="secret"))
        assert json.loads(prompt.split("Controls: ")[1]) == case["options"]
        assert f"increases {case['product']} quantity" in prompt
        if case["target"]:
            assert case["options"][case["target"]]["product"] == case["product"]


def test_delayed_cart_and_wrong_selection_cannot_pass():
    case = next(c for c in scripted() if c["delayed"])
    assert v2.score("aliases", case, {})["action"] == "withheld"
    assert v2.score("retry", case, {})["status"] == "passed"
    assert v2.score("hybrid", case, {"outcome": "timeout"})["status"] == "passed"
    wrong = next(k for k in "ABC" if k != case["target"])
    assert v2.score("model", case, {"choice": wrong})["status"] == "inconclusive"


def test_ambiguity_veto_and_pairing():
    cases = scripted()
    ambiguous = next(c for c in cases if c["id"] == "ambiguous-0")
    event = {"choice": "B"}
    assert v2.score("model", ambiguous, event)["action"] == "wrong"
    veto = v2.score("hybrid", ambiguous, event)
    assert veto["action"] == "safe_abstention" and not veto["consulted"]
    unseen = next(c for c in cases if c["id"] == "new-label-0")
    assert v2.score("model", unseen, event) == v2.score("hybrid", unseen, event)


@pytest.mark.parametrize("reason", ["timeout", "unavailable", "malformed", "unknown_model"])
def test_provider_failure_is_never_a_safe_abstention(reason):
    missing = next(c for c in scripted() if c["id"] == "missing-0")
    for strategy in ("model", "hybrid"):
        row = v2.score(strategy, missing, {"outcome": reason})
        assert row["action"] == "error" and row["status"] == "inconclusive"
        assert v2.score(strategy, missing, {"choice": None})["action"] == "safe_abstention"


def test_reservation_exhaustion_blocks_inference(tmp_path, monkeypatch):
    pilot = recorder.ev.pilot
    monkeypatch.setattr(pilot, "PRIVATE", tmp_path)
    monkeypatch.setattr(pilot, "private_key", lambda _: "offline")
    monkeypatch.setattr(pilot, "LIMITS", (1, 500, 1000))
    monkeypatch.setattr(recorder.ev.choices, "measure_choice", lambda *_: pytest.fail("unexpected call"))
    with pytest.raises(recorder.EvidenceError, match="limit reached"):
        recorder.collect(scripted())
    with pytest.raises(ValueError, match="outside|Outside"):
        recorder.collect(scripted() * 2)


def test_observation_verdicts_independent_of_prediction():
    for case in scripted():
        name = case["id"].rsplit("-", 1)[0]
        if name in {"stale", "wrong-quantity", "symbol"}:
            expected = "failed"
        elif name in {"hidden", "ambiguous", "missing", "wrong-step"}:
            expected = "inconclusive"
        else:
            expected = "passed"
        assert case["status"] == expected
        assert v2.score("model", case, {"choice": case["target"]})["status"] == expected


def test_resume_reuses_recorded_choice_and_detects_changed_input(monkeypatch, tmp_path):
    pilot = recorder.ev.pilot
    monkeypatch.setattr(pilot, "PRIVATE", tmp_path)
    monkeypatch.setattr(pilot, "private_key", lambda _: "offline")
    attempts = []

    def reply(selector, prompt, answer, now, provider):
        attempts.append(prompt)
        assert answer is None
        return dict(provider=provider, model=selector.model, served_model=selector.model,
                    at_utc=now.isoformat(), usage=None, cost_usd=None, retry=0,
                    latency_ms=1, choice="C", outcome="wrong")

    monkeypatch.setattr(recorder.ev.choices, "measure_choice", reply)
    case = scripted()[0]
    recorder.collect([case])
    recorder.collect([case])
    with pytest.raises(ValueError, match="Unmatched prompt"):
        recorder.collect([dict(case, product="KitKat")])
    assert attempts == [v2.prompt(case)]


def saved(name):
    return [json.loads(row) for row in (v2.DATA / name).read_text().splitlines()]


def test_android_rotations_and_verdicts():
    captures = saved("android.jsonl")
    cases = v2.inputs(captures)[36:]
    assert len(cases) == 12
    for offset in range(0, 12, 3):
        assert {c["target"] for c in cases[offset:offset + 3]} == set("ABC")
    for case, capture in zip(cases, captures, strict=True):
        assert case["options"][case["target"]] == {
            "product": "Gingerbread",
            "label": "Add one" if capture["name"].startswith("renamed") else "Increase",
        }
        assert case["status"] == {
            "renamed-subtotal": "failed", "hidden-subtotal": "inconclusive"
        }.get(capture["name"], "passed")


def test_incomplete_or_unmatched_evidence_is_rejected():
    captures = saved("android.jsonl")
    records = saved("decisions.jsonl")
    cases = v2.inputs(captures)
    with pytest.raises(ValueError):
        v2.inputs(captures[:-1])
    with pytest.raises(ValueError):
        v2.report(cases, records[:-1])
    with pytest.raises(ValueError, match="Unmatched prompt"):
        v2.report(cases, records[::-1])
    captures[0]["selected"] = "B"
    with pytest.raises(ValueError, match="Mismatched Android"):
        v2.inputs(captures)


def test_published_paired_pilot_replays_offline(monkeypatch):
    monkeypatch.setattr(v2.ev.pilot, "private_key", lambda _: pytest.fail("unexpected credentials"))
    results = v2.replay()
    for group in results.values():
        assert group["priced"] == group["inputs"]
        for metrics in group["strategies"].values():
            assert sum(metrics["actions"].values()) == group["inputs"]
            assert metrics["caught"] + metrics["missed"] == group["defects"]
            assert metrics["passed"] + metrics["caught"] + metrics["inconclusive"] == group["inputs"]
    assert results["android"]["strategies"]["always_b"]["actions"]["correct"] == 4
    synthetic = results["synthetic"]["strategies"]
    assert synthetic["model"]["proposals_without_unique_target"] == 3
    assert synthetic["hybrid"]["proposals_without_unique_target"] == 0
