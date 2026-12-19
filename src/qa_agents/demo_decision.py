"""Reconstruct settings states and verify one-step outcomes for Worker builds."""
from __future__ import annotations

from .agents.executor import Executor
from .agents.planner import Planner
from .agents.verifier import Verifier
from .envs.mock_android import MockAndroidEnv
from .llm.openai_client import LLMClient
from .mock_contracts import mock_contract_for_goal

MODEL = "openai/gpt-oss-20b"


def execute(executor, history, intent, target, params):
    before = executor.obs
    outcome = executor.execute(intent, target, params)
    history.append(dict(intent=intent, target=target, params=params, ok=outcome.ok,
                        observation=outcome.observation.model_dump(), previous_info=before.info,
                        previous_toggles=before.ui_tree.get("toggles", {})))
    return outcome


def reconstruct(goal: str, inject_failure: bool, completed: int):
    executor = Executor(MockAndroidEnv("toggle" if inject_failure else None))
    history = []
    planner = Planner(cache_path=None)
    pending = list(mock_contract_for_goal(goal))
    for _ in range(completed):
        if not pending:
            raise ValueError("This playback position is outside the run.")
        step = pending.pop(0)
        result = execute(executor, history, step["intent"], step["target"], step["params"])
        if not result.ok:
            recovery = planner.recovery_plan(goal, executor.obs, history)
            pending = [s.model_dump() for s in recovery.steps]

    if not pending:
        raise ValueError("This test has finished. Choose an earlier step.")
    return executor, history


def evaluate(goal, executor, history, client):
    planner = Planner(cache_path=None)
    verifier = Verifier(goal)
    planner.llm = client
    client.single_decision = True
    before = executor.obs
    action = planner.plan_next(goal, before, history)
    call = client.calls[-1]
    response = dict(model=MODEL, latency_ms=call["latency_ms"], before=before.model_dump())
    if action is None:
        return 200, {**response, "accepted": False, "reason": planner.last_action_rejection}
    outcome = execute(executor, history, action.intent, action.target, action.params)
    check = verifier.verify_result(action, outcome, history)
    return 200, {**response, "accepted": True, "action": action.model_dump(), "ok": outcome.ok,
                 "message": outcome.message, "after": executor.obs.model_dump(),
                 "check": check.model_dump(), "goal_check": verifier.verify_goal(executor.obs, history).model_dump()}
