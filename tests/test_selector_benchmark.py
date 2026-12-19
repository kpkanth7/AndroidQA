import json
import queue
import sqlite3
from collections import Counter
from unittest.mock import Mock

import pytest

from qa_agents import selector_benchmark as bench
from qa_agents.cart_recovery import Reply


def test_frozen_pairs_and_baselines():
    rows = bench.evaluate()
    assert len(rows) == len({r["case"] for r in rows}) == 24
    for method, hits in (("rules", 2), ("aliases", 8)):
        assert Counter(r[method]["outcome"] for r in rows) == {
            "correct_selection": hits, "missed": 16 - hits, "safe_abstention": 8}
    cases = list(bench.examples())
    for (_, first, answer), (_, second, reverse) in zip(cases[::2], cases[1::2]):
        assert list(first.values()) == list(second.values())[::-1]
        if answer:
            assert first[answer] == second[reverse]
            assert first[answer]["product"] == bench.TARGET
        else:
            assert reverse is None
        assert "expected" not in bench.prompt(first)


@pytest.mark.parametrize("text,outcome", [
    ('{"control":null}', "safe_abstention"),
    ('{"control":"A"}', "wrong_selection"),
    ('{"control":"D"}', "malformed"),
    ('{"control":null,"control":"B"}', "malformed"),
    ('{"control":"A","verdict":"passed"}', "malformed"),
    ('', "malformed"),
])
def test_no_execution_or_false_abstention(tmp_path, text, outcome):
    selector = Mock(model="gpt-6-luna")
    selector.choose.return_value = Reply(text, served_model=selector.model)
    result = bench.live_decision(selector, {}, None, tmp_path / "ledger")
    assert result["outcome"] == outcome
    assert "verdict" not in json.dumps(result)
    selector.choose.assert_called_once()


def test_timeout_and_blocked_ledger(tmp_path, monkeypatch):
    call = Mock(side_effect=queue.Empty)
    monkeypatch.setattr(bench, "bounded_choice", call)
    ledger = tmp_path / "ledger"
    result = bench.live_decision(Mock(), {}, None, ledger)
    assert result["outcome"] == "timeout"
    with sqlite3.connect(ledger) as db:
        db.execute("UPDATE reservations SET units=250")
    with pytest.raises(bench.EvidenceError):
        bench.live_decision(Mock(), {}, None, ledger)
    call.assert_called_once()


def test_offline_replay_recomputes_scores(tmp_path):
    selector = Mock(model="gpt-6-luna")
    selector.choose.return_value = Reply('{"control":"B"}', served_model=selector.model)
    output = tmp_path / "sample.jsonl"
    bench.collect(selector, output, tmp_path / "ledger")
    rows = bench.evaluate()
    bench.replay(rows, output)
    assert rows[0]["openai"]["outcome"] == "correct_selection"
    original = output.read_text()
    for bad in (original.replace("correct_selection", "missed", 1),
                original.replace(bench.fingerprint(), "different", 1),
                original.splitlines()[0]):
        output.write_text(bad)
        with pytest.raises(ValueError):
            bench.replay(bench.evaluate(), output)


def test_recorded_openai_decisions_preserve_ambiguity_failures():
    from pathlib import Path

    rows = bench.evaluate()
    bench.replay(rows, Path(__file__).parent / "fixtures/cart-choice-v1.jsonl")
    assert Counter(row["openai"]["outcome"] for row in rows) == {
        "correct_selection": 16, "safe_abstention": 6, "wrong_selection": 2}
    for row, (name, options, _) in zip(rows, bench.examples(), strict=True):
        if name.startswith("ambiguous"):
            assert row["openai"]["outcome"] == "wrong_selection"
            assert options[row["openai"]["choice"]]["label"] == "Add one"
            assert row["aliases"]["outcome"] == "safe_abstention"
