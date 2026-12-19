import json
from unittest.mock import Mock

import pytest

from qa_agents import evaluation as ev


def answer(options):
    choice = next((key for key, item in options.items() if item["product"] == "Gingerbread" and
                   item["label"] in ("Increase", "Add another piece", "Add one piece")), None)
    return dict(provider="openai", model="gpt-6-luna", retry=0, choice=choice, cost_usd=None,
                at_utc="2026-01-01T00:00:00+00:00", usage=None, latency_ms=1, served_model="gpt-6-luna")


def test_matched_inputs_call_counts_and_metrics():
    ask = Mock(side_effect=answer)
    rows = list(ev.run(ask))
    assert len(rows) == 120 and ask.call_count == 39
    scores = ev.summary(rows)
    assert scores["exact"]["missed"] == 3
    assert scores["retry"]["healthy_passes"] - scores["exact"]["healthy_passes"] == 6
    assert scores["model"]["unnecessary_calls"] == 21
    assert scores["hybrid"]["calls"] == scores["hybrid"]["fallback_calls"] == 9
    assert scores["hybrid"]["recovered"] == 9
    assert scores["hybrid"]["detected"] == 9
    assert scores["hybrid"]["inconclusive"] == 3
    assert scores["hybrid"]["consistent"] == 10
    assert all(s["false_passes"] == s["false_failures"] == 0 for s in scores.values())
    assert all(set(call.args[0]) == {"A", "B", "C"} for call in ask.call_args_list)


def test_wrong_choice_and_outage_cannot_claim_defect():
    for result in ({"choice": "A", "cost_usd": 0}, {"outcome": "timeout", "cost_usd": None}):
        rows = list(ev.run(lambda _: result))
        samples = [r for r in rows if r["strategy"] == "hybrid" and r["case"] == "rename_price"]
        assert all(r["status"] == "inconclusive" and not r["matched"] for r in samples)
        assert ev.summary(rows)["hybrid"]["cost_unknown"] == (9 if "outcome" in result else 0)


def test_replay_rejects_missing_rows_and_changed_verdict(tmp_path):
    file = tmp_path / "runs.jsonl"
    ev.save(ev.run(answer), file)
    rows = ev.replay(file)
    saved = rows[2]["decision"]
    for invalid in (None, dict(saved, cost_usd=-1), dict(saved, prompt="private")):
        rows[2]["decision"] = invalid
        file.write_text("".join(json.dumps(r) + "\n" for r in rows))
        with pytest.raises(ValueError):
            ev.replay(file)
    rows[2]["decision"] = saved
    rows[0]["status"] = "failed"
    for changed in (rows, rows[1:]):
        file.write_text("".join(json.dumps(r) + "\n" for r in changed))
        with pytest.raises(ValueError):
            ev.replay(file)


@pytest.mark.parametrize("verdict,exit_code,tag", [
    ("passed", 0, None), ("regression", 1, "failure"), ("inconclusive", 2, "error")
])
def test_ci_bundle(tmp_path, monkeypatch, verdict, exit_code, tag):
    from xml.etree import ElementTree
    from qa_agents.ci_evidence import export
    from qa_agents.regression import compare
    from test_regression import make_trial, change

    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary"))
    baseline = make_trial(tmp_path / "baseline", False, 1)
    candidate = make_trial(tmp_path / "candidate", verdict == "regression", 2)
    change(candidate, lambda r: r.update(reason="sensitive@sample.invalid"))
    if verdict == "inconclusive":
        (candidate / "added.xml").write_text("broken")
    output = tmp_path / "output"
    assert export(compare("lost-cart", [baseline, candidate]), output) == exit_code
    assert sorted(f.name for f in output.iterdir()) == ["evidence.json", "junit.xml", "summary.txt"]
    suite = ElementTree.parse(output / "junit.xml")
    assert [t.tag for t in suite.find("testcase")] == ([tag] if tag else [])
    assert verdict in (tmp_path / "summary").read_text()
    for f in output.iterdir():
        assert "sensitive@" not in f.read_text() and str(tmp_path) not in f.read_text()


def test_recorded_pilot(tmp_path):
    from qa_agents.pilot_report import DATA, android_rows, report

    assert report() == json.loads((DATA / "results.json").read_text())
    (tmp_path / "frames.json").write_bytes((DATA / "frames.json").read_bytes())
    rows = android_rows(DATA)
    rows[0]["observed"]["subtotal_cents"] = 0
    (tmp_path / "android.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    with pytest.raises(ValueError, match="Invalid Android evidence"):
        android_rows(tmp_path)


def test_android_selection_cannot_tap_another_product_or_stale_target(tmp_path):
    from qa_agents.android_pilot import trial
    from qa_agents.pilot_report import DATA

    _, journey = ev.inputs()
    frames = json.loads((DATA / "frames.json").read_text())
    record = json.loads((DATA / "android.jsonl").read_text().splitlines()[0])
    before = frames[record["before"]]
    (tmp_path / "before.xml").write_text("mock")
    for choice in ("C", None, "B"):
        device = Mock(output=tmp_path)
        stale = [dict(n, x=n["x"] + 5) for n in before]
        device.observe.side_effect = [[{"label": "MY CART"}], before, stale]
        row = trial(device, journey, "model", lambda _: {"choice": choice})
        assert row["status"] == "inconclusive"
        assert row["reason"] == {"B": "changed_before_tap", "C": "wrong_control", None: "abstained"}[choice]
        device.tap.assert_called_once_with({"label": "MY CART"})


def test_independent_completed_calculator_sequences():
    from scripts.check_fossify import RELEASES

    path = ev.ROOT / "evaluation/fossify.jsonl"
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    expected = [(version, i) for version in RELEASES for i in (1, 2)]
    for row, (version, repeat) in zip(rows, expected, strict=True):
        assert (row["version"], row["repeat"]) == (version, repeat)
        assert (row["package"], row["build_id"]) == RELEASES[version]
        sequence = [row["evidence"][k]["result"] for k in ("start", "percent", "short_clear", "final")]
        assert sequence == ["0", "1", "0", "0×" if version == "1.0.2" else "100×"]
