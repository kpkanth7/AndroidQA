import json
import sys

import pytest

from qa_agents.agents.executor import Executor
from qa_agents.benchmark import SCENARIOS
from qa_agents.engine import run_journey
from qa_agents.envs.mock_android import MockAndroidEnv
from qa_agents.run_test import main


@pytest.mark.parametrize("goal", SCENARIOS.values())
@pytest.mark.parametrize("fault", [None, "toggle"])
def test_engine_matches_cli_without_writing_files(monkeypatch, tmp_path, goal, fault):
    monkeypatch.chdir(tmp_path)
    result = run_journey(goal, Executor(MockAndroidEnv(fault)))
    assert not list(tmp_path.iterdir())
    args = ["android-qa", "--goal", goal, "--logs_dir", str(tmp_path)]
    if fault:
        args.extend(["--inject-failure-once", fault])
    monkeypatch.setattr(sys, "argv", args)
    assert main() == result.exit_code == 0
    assert result.report == (tmp_path / "report.md").read_text()
    events = json.loads((tmp_path / "qa_run.json").read_text())
    for trace in (events, result.events):
        for event in trace:
            if event["event"] == "action":
                assert event["payload"].pop("started_ms") <= event["payload"].pop("observed_ms")
            if event["event"] == "run_metrics":
                del event["payload"]["end_to_end_latency_ms"], event["payload"]["role_processing_ms"]
    assert events == result.events


def test_capture_errors_preserve_other_evidence():
    def capture(index, attempt):
        if index == 1:
            raise OSError("private path")
        return f"{index}-{attempt}.png"

    run = run_journey(SCENARIOS["wifi"], Executor(MockAndroidEnv("toggle")),
                      build_id="local-1", capture_frame=capture)
    assert run.exit_code == 0
    metadata = run.events[0]["payload"]
    assert metadata["build_id"] == "local-1" and metadata["frame"] == "0-0.png"
    actions = [e["payload"] for e in run.events if e["event"] == "action"]
    assert [a["action_id"] for a in actions] == list(range(1, len(actions) + 1))
    assert actions[0]["frame_error"] == "OSError"
    assert "private path" not in json.dumps(run.events)
    assert actions[-1]["planner_source"] == "rule_replan"
    assert actions[-1]["attempt"] == 1
    assert actions[-1]["frame"] == f"{len(actions)}-1.png"


@pytest.mark.parametrize("fault", [None, "toggle"])
def test_offline_recheck_keeps_original_verdict_and_detects_changed_evidence(fault):
    from qa_agents.recheck import recheck

    events = run_journey(SCENARIOS["wifi"], Executor(MockAndroidEnv(fault))).events
    assert recheck(events)["current"]["status"] == "passed"
    actions = [e["payload"] for e in events if e["event"] == "action"]
    actions[-1]["observation"]["info"]["wifi_on"] = None
    before = json.dumps(events)
    report = recheck(events)
    assert report["original"]["status"] == "passed"
    assert report["current"]["status"] == "inconclusive"
    assert report["original_verifier"] == report["current"]["verifier_version"]
    assert json.dumps(events) == before
    actions[-1]["observation"]["info"]["wifi_on"] = False
    assert recheck(events)["current"]["status"] == "failed"


def test_offline_recheck_rejects_missing_check():
    from qa_agents.recheck import recheck

    events = run_journey(SCENARIOS["wifi"], Executor(MockAndroidEnv())).events
    events.remove(next(e for e in events if e["event"] == "verify"))
    with pytest.raises(ValueError, match="missing a recorded check"):
        recheck(events)


def test_offline_recheck_rejects_a_missing_action_and_its_check():
    from qa_agents.recheck import recheck

    events = run_journey(SCENARIOS["bluetooth"], Executor(MockAndroidEnv())).events
    incomplete = [event for event in events if event["payload"].get("action_id") != 2]
    with pytest.raises(ValueError, match="out-of-order"):
        recheck(incomplete)


def test_rejected_action_retry_and_rule_recovery_keep_one_ordered_trace():
    from qa_agents.agents.planner import Planner
    from qa_agents.utils.schemas import PlanStep

    planner = Planner(cache_path=None)
    planner.use_llm = True
    histories = []

    def choose(goal, observation, history):
        histories.append(list(history))
        if not history:
            return PlanStep(id=99, intent="open_settings", description="Settings")
        planner.last_action_rejection = "Action unavailable on this screen"
        return None

    planner.plan_next = choose
    run = run_journey(SCENARIOS["wifi"], Executor(MockAndroidEnv("toggle")), planner=planner)
    assert run.status == "passed"
    assert len(histories) == 3
    assert histories[2] == histories[1] + [{"feedback": planner.last_action_rejection}]
    kinds = [row["event"] for row in run.events]
    index = kinds.index("plan_rejection")
    assert kinds[index:index + 4] == ["plan_rejection", "plan_rejection", "plan_fallback", "agent_message"]
    plan = run.events[1]["payload"]
    actions = [row["payload"] for row in run.events if row["event"] == "action"]
    assert plan["source"] == "llm_with_rule_fallback"
    assert [step["id"] for step in plan["steps"]] == list(range(1, len(actions) + 1))
    assert [step["intent"] for step in plan["steps"]] == [action["intent"] for action in actions]
    assert actions[-1]["attempt"] == 1
    metrics = run.events[-1]["payload"]
    assert metrics["role_call_counts"] == {
        "planner": 5, "executor": len(actions), "verifier": len(actions), "supervisor": len(actions) + 1
    }
