import json

import pytest

from qa_agents.agents.executor import Executor
from qa_agents.engine import run_journey
from qa_agents.envs.mock_android import MockAndroidEnv
from qa_agents.mock_contracts import SCENARIOS
from qa_agents.recheck import recheck


def recovery(scenario="wifi", budget=1):
    return run_journey(SCENARIOS[scenario], Executor(MockAndroidEnv("toggle")),
                       max_replans=budget).events


def payload(events, name):
    return next(e["payload"] for e in events if e["event"] == name)


@pytest.mark.parametrize("scenario", SCENARIOS)
@pytest.mark.parametrize("damage", [
    "early", "empty", "duplicate", "wrong_reason", "wrong_attempt", "bool_attempt",
    "over_budget", "missing_budget", "bool_budget", "action_attempt", "metrics",
    "not_requested", "after_pass", "dangling", "missing_event",
])
def test_invalid_recovery_never_certifies_a_run(scenario, damage):
    events = recovery(scenario)
    idx = next(i for i, e in enumerate(events) if e["event"] == "replan")
    check = next(e["payload"] for e in reversed(events[:idx]) if e["event"] == "verify")
    event = events[idx]
    if damage == "early":
        pos = max(i for i, e in enumerate(events[:idx]) if e["event"] == "verify")
        events.insert(pos, events.pop(idx))
    elif damage == "empty":
        event["payload"].clear()
    elif damage == "duplicate":
        events.insert(idx, event)
    elif damage == "wrong_reason":
        event["payload"]["reason"] = "Something else"
    elif damage in ("wrong_attempt", "bool_attempt"):
        event["payload"]["attempt"] = 2 if damage == "wrong_attempt" else True
    elif damage == "over_budget":
        payload(events, "run_metadata")["max_replans"] = 0
    elif damage == "missing_budget":
        del payload(events, "run_metadata")["max_replans"]
    elif damage == "bool_budget":
        payload(events, "run_metadata")["max_replans"] = True
    elif damage == "action_attempt":
        payload(events[idx:], "action")["attempt"] = 0
    elif damage == "metrics":
        payload(events, "run_metrics")["replan_count"] = 0
    elif damage == "not_requested":
        check["need_replan"] = False
    elif damage == "after_pass":
        check.update(status="passed", passed=True)
    elif damage == "dangling":
        events = events[:idx + 1] + [e for e in events if e["event"] in ("finish", "run_metrics")]
    elif damage == "missing_event":
        events.pop(idx)
    before = json.dumps(events)
    with pytest.raises(ValueError):
        recheck(events)
    assert json.dumps(events) == before


def test_zero_budget_failure_is_valid_evidence():
    assert recheck(recovery(budget=0))["current"]["status"] == "failed"


def test_legacy_recovery_without_version_and_attempt_fields():
    events = recovery()
    for event in events:
        row = event["payload"]
        if event["event"] == "run_metadata":
            del row["verifier_version"], row["max_replans"]
        if event["event"] in ("action", "verify"):
            del row["action_id"]
        if event["event"] == "action":
            del row["attempt"]
        if event["event"] == "verify":
            del row["status"]
    result = recheck(events)
    assert result["original_verifier"] == "unversioned"
    assert result["current"]["status"] == "passed"
