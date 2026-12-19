"""In-process execution of one settings journey. Callers own device and file lifetimes."""
from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial

from .agents.executor import Executor
from .agents.planner import Planner
from .agents.supervisor import Supervisor
from .agents.verifier import VERIFIER_VERSION, Verifier
from .llm.openai_client import OBSERVATION_PROMPT_VERSION
from .mock_contracts import mock_goal
from .utils.schemas import LogRecord, Plan

MAX_LLM_STEPS = 15


@dataclass
class RunResult:
    status: str
    events: list[dict]
    report: str

    @property
    def exit_code(self) -> int:
        return 0 if self.status == "passed" else 1


def run_journey(
    goal: str,
    executor: Executor,
    *,
    planner: Planner | None = None,
    android_task: str | None = None,
    from_observation: bool = False,
    max_replans: int = 1,
    build_id: str | None = None,
    capture_frame: Callable[[int, int], str] | None = None,
    started_at: float | None = None,
    timestamp_ms: Callable[[], int] = lambda: time.time_ns() // 1_000_000,
) -> RunResult:
    if android_task is not None:
        task = mock_goal(goal)
        if task is None or (android_task, task.setting) not in {
            ("settings_wifi", "wifi_on"), ("settings_bluetooth", "bluetooth_on")
        }:
            raise ValueError("Unsupported Android task and goal combination")
    if max_replans < 0:
        raise ValueError("max_replans must be non-negative")
    run_started_at = time.perf_counter() if started_at is None else started_at
    planner = planner or Planner(cache_path=None)
    verifier = Verifier(goal)
    supervisor = Supervisor()
    plan_from_observation = planner.recovery_plan
    if android_task is not None:
        from .envs.android_world_env import BLUETOOTH_ROUTE, WIFI_ROUTE
        route = WIFI_ROUTE if android_task == "settings_wifi" else BLUETOOTH_ROUTE
        plan_from_observation = partial(planner.recovery_plan, route=route)
        planner.last_plan_source = "android_rule"

    role_seconds = dict.fromkeys(("planner", "executor", "verifier", "supervisor"), 0.0)
    role_calls = dict.fromkeys(role_seconds, 0)

    def call_role(role, method, *args):
        started_at = time.perf_counter()
        try:
            return method(*args)
        finally:
            role_seconds[role] += time.perf_counter() - started_at
            role_calls[role] += 1

    # Live planning is observation-driven and deliberately bypasses the
    # goal-only cache in both environments.
    interactive = planner.use_llm
    unsupported_goal = android_task is None and mock_goal(goal) is None
    if interactive or unsupported_goal:
        plan = Plan(goal=goal, steps=[])
    elif android_task is not None or from_observation:
        plan = call_role("planner", plan_from_observation, goal, executor.obs, [])
    else:
        plan = call_role("planner", planner.plan, goal)
    if unsupported_goal:
        planner.last_plan_source = "unsupported_goal"
    elif interactive:
        planner.last_plan_source = "llm"

    def frame_evidence(index: int, attempt: int) -> dict:
        if capture_frame is None:
            return {}
        try:
            return {"frame": capture_frame(index, attempt)}
        except Exception as error:
            # Keep device capture errors visible without publishing local paths.
            return {"frame_error": type(error).__name__}

    # Run metadata
    log_records = []
    llm_clients = [client for client in (planner.llm, supervisor.llm) if client]
    metadata = {
        "environment": "android" if android_task is not None else "mock",
        "llm_enabled": planner.use_llm,
        "build_id": build_id,
        "verifier_version": VERIFIER_VERSION,
        "max_replans": max_replans,
        **frame_evidence(0, 0),
        "clients": [client.metadata() for client in llm_clients],
    }
    if android_task is None:
        metadata["mock_initial_state"] = {"screen": executor.obs.screen, **executor.obs.info}
        metadata["mock_initial_ui_tree"] = executor.obs.ui_tree
    else:
        metadata["android_task"] = android_task
        metadata["android_initial_state"] = executor.obs.model_dump()
    if interactive:
        metadata["planner_prompt_version"] = OBSERVATION_PROMPT_VERSION
        metadata["max_llm_steps"] = MAX_LLM_STEPS
    log_records.append(LogRecord(event="run_metadata", payload=metadata).model_dump())
    plan_record = LogRecord(event="plan", payload={
        **plan.model_dump(),
        "source": planner.last_plan_source,
    }).model_dump()
    log_records.append(plan_record)
    for client in llm_clients:
        for call in client.calls:
            log_records.append(LogRecord(event="llm", payload=call).model_dump())
        client.calls.clear()
    finish_reason = "Goal is not supported by the mock environment" if unsupported_goal else None
    failure_status = "failed"
    final_verify_pass = None
    replan_count = 0

    steps_summary = []
    history = []
    action_count = 0
    fallback_used = False
    llm_actions = 0

    active_plan = None if unsupported_goal else plan
    while active_plan is not None:
        if interactive and not fallback_used:
            if action_count >= MAX_LLM_STEPS:
                finish_reason = f"LLM step budget exhausted after {MAX_LLM_STEPS} steps"
                break
            next_step = call_role("planner", planner.plan_next, goal, executor.obs, history)
            if next_step is None and planner.last_action_rejection.startswith("Action unavailable"):
                reason = planner.last_action_rejection
                log_records.append(LogRecord(event="plan_rejection", payload={"reason": reason}).model_dump())
                next_step = call_role("planner", planner.plan_next, goal, executor.obs, history + [{"feedback": reason}])
                if next_step is None and planner.last_action_rejection.startswith("Action unavailable"):
                    log_records.append(LogRecord(event="plan_rejection", payload={
                        "reason": planner.last_action_rejection,
                    }).model_dump())
            for client in llm_clients:
                for call in client.calls:
                    log_records.append(LogRecord(event="llm", payload=call).model_dump())
                client.calls.clear()
            if next_step is None:
                fallback_used = True
                planner.last_plan_source = "rule_fallback_invalid_or_unavailable"
                plan_record["payload"]["source"] = "llm_with_rule_fallback" if llm_actions else planner.last_plan_source
                log_records.append(LogRecord(event="plan_fallback", payload={"reason": planner.last_action_rejection or "Model action invalid or unavailable; using rule fallback"}).model_dump())
                active_plan = call_role("planner", plan_from_observation, goal, executor.obs, history)
                for index, step in enumerate(active_plan.steps, start=action_count + 1):
                    step.id = index
                plan_record["payload"]["steps"].extend(step.model_dump() for step in active_plan.steps)
            else:
                llm_actions += 1
                next_step.id = action_count + 1
                plan_record["payload"]["steps"].append(next_step.model_dump())
                active_plan = Plan(goal=goal, steps=[next_step])
        log_records.append(LogRecord(event="agent_message", payload={
            "from": "planner", "to": "executor", "kind": "plan", "plan_source": planner.last_plan_source,
        }).model_dump())
        should_replan = False

        for step in active_plan.steps:
            action_count += 1
            started_ms = timestamp_ms()
            previous_info = executor.obs.info
            previous_toggles = executor.obs.ui_tree.get("toggles", {})
            res = call_role("executor", executor.execute, step.intent, step.target, step.params)
            history.append({"intent": step.intent, "target": step.target, "params": step.params,
                            "ok": res.ok, "message": res.message, "observation": res.observation.model_dump(),
                            "previous_info": previous_info, "previous_toggles": previous_toggles})
            log_records.append(LogRecord(event="action", payload={
                "step_id": step.id,
                "action_id": action_count,
                "started_ms": started_ms,
                "observed_ms": timestamp_ms(),
                "planner_source": planner.last_plan_source,
                "attempt": replan_count,
                **frame_evidence(action_count, replan_count),
                "intent": step.intent,
                "target": step.target,
                "params": step.params,
                "ok": res.ok,
                "message": res.message,
                "observation": res.observation.model_dump()
            }).model_dump())
            log_records.append(LogRecord(event="agent_message", payload={
                "from": "executor", "to": "verifier", "kind": "action_result", "step_id": step.id,
            }).model_dump())

            ver = call_role("verifier", verifier.verify_result, step, res, history)
            log_records.append(LogRecord(event="verify", payload={
                "step_id": step.id,
                "action_id": action_count,
                **ver.model_dump(),
            }).model_dump())
            log_records.append(LogRecord(event="agent_message", payload={
                "from": "verifier", "to": "supervisor", "kind": "verification", "step_id": step.id,
            }).model_dump())

            steps_summary.append({
                "id": step.id,
                "intent": step.intent,
                "target": step.target or "",
                "action_ok": res.ok,
                "action_msg": res.message,
                "verify_status": ver.status,
                "verify_reason": ver.reason
            })

            if step.intent == "verify":
                final_verify_pass = ver.passed

            decision = call_role("supervisor", supervisor.recovery_decision, ver, max_replans - replan_count)
            if decision == "fail":
                failure_status = ver.status
                finish_reason = f"Recovery budget exhausted. {ver.reason}" if ver.need_replan else ver.reason
                break
            if decision == "replan":
                reason = ver.reason
                replan_count += 1
                log_records.append(LogRecord(event="replan", payload={"attempt": replan_count, "reason": reason}).model_dump())
                log_records.append(LogRecord(event="agent_message", payload={
                    "from": "supervisor", "to": "planner", "kind": "replan_request", "reason": reason,
                }).model_dump())
                active_plan = call_role("planner", plan_from_observation, goal, executor.obs, history)
                for index, pending_step in enumerate(active_plan.steps, start=action_count + 1):
                    pending_step.id = index
                # A new plan replaces all steps after the failed action.
                plan_record["payload"]["steps"][action_count:] = [
                    pending_step.model_dump() for pending_step in active_plan.steps
                ]
                planner.last_plan_source = "rule_replan"
                if interactive:
                    fallback_used = True
                    plan_record["payload"]["source"] = "llm_with_rule_fallback" if llm_actions else "rule_replan"
                should_replan = True
                break

        if finish_reason is not None:
            break
        if should_replan:
            continue
        if interactive and not fallback_used and final_verify_pass is None:
            continue
        active_plan = None

    if finish_reason is None and final_verify_pass is not True:
        finish_reason = "Run finished without successful goal verification"
    status = failure_status if finish_reason is not None else "passed"
    log_records.append(LogRecord(event="finish", payload={"status": status, "reason": finish_reason}).model_dump())

    # Supervisor report and step table
    report = call_role("supervisor", supervisor.summarize, goal, log_records)
    if android_task is not None:
        report = "Run environment — AndroidWorld emulator\n\n" + report
    header = "| Step | Intent | Target | Action OK | Verify | Reason |\n|---:|---|---|:---:|:---:|---|\n"
    rows = "\n".join([
        f"| {s['id']} | {s['intent']} | {s['target']} | {'✅' if s['action_ok'] else '❌'} | {s['verify_status']} | {s['verify_reason']} |"
        for s in steps_summary
    ])
    report_full = report + "\n\n### Step Summary\n\n" + header + rows + f"\n\n**Final status:** {status}\n"

    for client in llm_clients:
        for call in client.calls:
            log_records.append(LogRecord(event="llm", payload=call).model_dump())

    log_records.append(LogRecord(event="run_metrics", payload={
        "end_to_end_latency_ms": round((time.perf_counter() - run_started_at) * 1000, 2),
        "role_processing_ms": {role: round(seconds * 1000, 2) for role, seconds in role_seconds.items()},
        "role_call_counts": role_calls,
        "replan_count": replan_count,
        "agent_message_count": sum(record["event"] == "agent_message" for record in log_records),
    }).model_dump())
    return RunResult(status, log_records, report_full)
