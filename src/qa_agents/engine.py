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
from .utils.schemas import LogRecord, Plan, PlanStep, Verification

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
    journey = _Journey(goal, executor, planner or Planner(cache_path=None), android_task,
                   max_replans, capture_frame, timestamp_ms, run_started_at)
    return journey.run(from_observation, build_id)


class _Journey:
    """Own the mutable state of one run, including its ordered evidence."""

    def __init__(self, goal, executor, planner, android_task, max_replans, capture_frame,
                 timestamp_ms, started_at):
        self.goal = goal
        self.executor = executor
        self.planner = planner
        self.verifier = Verifier(goal)
        self.supervisor = Supervisor()
        self.android_task = android_task
        self.max_replans = max_replans
        self.capture_frame = capture_frame
        self.timestamp_ms = timestamp_ms
        self.started_at = started_at
        self.plan_from_observation = planner.recovery_plan
        if android_task is not None:
            from .envs.android_world_env import BLUETOOTH_ROUTE, WIFI_ROUTE
            route = WIFI_ROUTE if android_task == "settings_wifi" else BLUETOOTH_ROUTE
            self.plan_from_observation = partial(planner.recovery_plan, route=route)
            planner.last_plan_source = "android_rule"

        self.role_seconds = dict.fromkeys(("planner", "executor", "verifier", "supervisor"), 0.0)
        self.role_calls = dict.fromkeys(self.role_seconds, 0)
        self.events = []
        self.history = []
        self.rows = []
        self.interactive = planner.use_llm
        self.model_active = planner.use_llm
        self.used_model = False
        self.replans = 0
        self.verified = None

    def call_role(self, role, method, *args):
        start = time.perf_counter()
        try:
            return method(*args)
        finally:
            self.role_seconds[role] += time.perf_counter() - start
            self.role_calls[role] += 1

    def record(self, event, payload):
        entry = LogRecord(event=event, payload=payload).model_dump()
        self.events.append(entry)
        return entry["payload"]

    def record_calls(self, *, clear=True):
        for client in self.clients:
            for call in client.calls:
                self.record("llm", call)
            if clear:
                client.calls.clear()

    def frame(self):
        if self.capture_frame is None:
            return {}
        try:
            return {"frame": self.capture_frame(len(self.history), self.replans)}
        except Exception as error:
            return {"frame_error": type(error).__name__}

    def start_trace(self, plan, build_id):
        self.clients = [client for client in (self.planner.llm, self.supervisor.llm) if client]
        metadata = {
            "environment": "android" if self.android_task is not None else "mock",
            "llm_enabled": self.planner.use_llm,
            "build_id": build_id,
            "verifier_version": VERIFIER_VERSION,
            "max_replans": self.max_replans,
            **self.frame(),
            "clients": [client.metadata() for client in self.clients],
        }
        obs = self.executor.obs
        if self.android_task is None:
            metadata["mock_initial_state"] = {"screen": obs.screen, **obs.info}
            metadata["mock_initial_ui_tree"] = obs.ui_tree
        else:
            metadata["android_task"] = self.android_task
            metadata["android_initial_state"] = obs.model_dump()
        if self.interactive:
            metadata["planner_prompt_version"] = OBSERVATION_PROMPT_VERSION
            metadata["max_llm_steps"] = MAX_LLM_STEPS
        self.record("run_metadata", metadata)
        self.plan_record = self.record("plan", {**plan.model_dump(), "source": self.planner.last_plan_source})
        self.record_calls()

    def initial_plan(self, from_observation):
        if self.android_task is None and mock_goal(self.goal) is None:
            self.planner.last_plan_source = "unsupported_goal"
            return None
        if self.interactive:
            self.planner.last_plan_source = "llm"
            return Plan(goal=self.goal, steps=[])
        if self.android_task is not None or from_observation:
            return self.call_role("planner", self.plan_from_observation, self.goal, self.executor.obs, [])
        return self.call_role("planner", self.planner.plan, self.goal)

    def model_step(self) -> PlanStep | None:
        history = self.history
        for _ in range(2):
            step = self.call_role("planner", self.planner.plan_next, self.goal, self.executor.obs, history)
            reason = self.planner.last_action_rejection
            if step is not None or not reason.startswith("Action unavailable"):
                break
            self.record("plan_rejection", {"reason": reason})
            history = self.history + [{"feedback": reason}]
        self.record_calls()
        return step

    def remaining_rules(self, source) -> Plan:
        plan = self.call_role("planner", self.plan_from_observation, self.goal, self.executor.obs, self.history)
        count = len(self.history)
        for index, step in enumerate(plan.steps, count + 1):
            step.id = index
        # Keep the executed prefix even when a recovery replaces a pending plan.
        self.plan_record["steps"][count:] = [step.model_dump() for step in plan.steps]
        self.planner.last_plan_source = source
        if self.interactive:
            self.plan_record["source"] = "llm_with_rule_fallback" if self.used_model else source
            self.model_active = False
        return plan

    def next_plan(self) -> Plan:
        step = self.model_step()
        if step is None:
            reason = self.planner.last_action_rejection or "Model action invalid or unavailable; using rule fallback"
            self.record("plan_fallback", {"reason": reason})
            self.planner.last_plan_source = "rule_fallback_invalid_or_unavailable"
            return self.remaining_rules(self.planner.last_plan_source)
        self.used_model = True
        step.id = len(self.history) + 1
        self.plan_record["steps"].append(step.model_dump())
        return Plan(goal=self.goal, steps=[step])

    def recover(self, reason) -> Plan:
        self.replans += 1
        self.record("replan", {"attempt": self.replans, "reason": reason})
        self.record("agent_message", {
            "from": "supervisor", "to": "planner", "kind": "replan_request", "reason": reason,
        })
        return self.remaining_rules("rule_replan")

    def execute(self, step: PlanStep) -> Verification:
        started_ms = self.timestamp_ms()
        previous_info = self.executor.obs.info
        toggles = self.executor.obs.ui_tree.get("toggles", {})
        result = self.call_role("executor", self.executor.execute, step.intent, step.target, step.params)
        action = {
            "intent": step.intent, "target": step.target, "params": step.params,
            "ok": result.ok, "message": result.message, "observation": result.observation.model_dump(),
        }
        self.history.append({**action, "previous_info": previous_info, "previous_toggles": toggles})
        ids = {"step_id": step.id, "action_id": len(self.history)}
        self.record("action", {
            **ids, "started_ms": started_ms, "observed_ms": self.timestamp_ms(),
            "planner_source": self.planner.last_plan_source, "attempt": self.replans,
            **self.frame(), **action,
        })
        self.record("agent_message", {
            "from": "executor", "to": "verifier", "kind": "action_result", "step_id": step.id,
        })
        check = self.call_role("verifier", self.verifier.verify_result, step, result, self.history)
        self.record("verify", {**ids, **check.model_dump()})
        self.record("agent_message", {
            "from": "verifier", "to": "supervisor", "kind": "verification", "step_id": step.id,
        })
        self.rows.append(
            f"| {step.id} | {step.intent} | {step.target or ''} | {'✅' if result.ok else '❌'} "
            f"| {check.status} | {check.reason} |"
        )
        if step.intent == "verify":
            self.verified = check.passed
        return check

    def run(self, from_observation, build_id) -> RunResult:
        plan = self.initial_plan(from_observation)
        self.start_trace(plan or Plan(goal=self.goal, steps=[]), build_id)
        if plan is None:
            return self.finish("failed", "Goal is not supported by the mock environment")

        while True:
            if self.model_active:
                if len(self.history) >= MAX_LLM_STEPS:
                    return self.finish("failed", f"LLM step budget exhausted after {MAX_LLM_STEPS} steps")
                plan = self.next_plan()
            self.record("agent_message", {
                "from": "planner", "to": "executor", "kind": "plan", "plan_source": self.planner.last_plan_source,
            })
            for step in plan.steps:
                check = self.execute(step)
                decision = self.call_role("supervisor", self.supervisor.recovery_decision,
                                          check, self.max_replans - self.replans)
                if decision == "fail":
                    reason = f"Recovery budget exhausted. {check.reason}" if check.need_replan else check.reason
                    return self.finish(check.status, reason)
                if decision == "replan":
                    plan = self.recover(check.reason)
                    break
            else:
                if self.model_active and self.verified is None:
                    continue
                if self.verified is not True:
                    return self.finish("failed", "Run finished without successful goal verification")
                return self.finish("passed", None)

    def finish(self, status, reason) -> RunResult:
        self.record("finish", {"status": status, "reason": reason})
        report = self.call_role("supervisor", self.supervisor.summarize, self.goal, self.events)
        if self.android_task is not None:
            report = "Run environment — AndroidWorld emulator\n\n" + report
        header = "| Step | Intent | Target | Action OK | Verify | Reason |\n|---:|---|---|:---:|:---:|---|\n"
        report += "\n\n### Step Summary\n\n" + header + "\n".join(self.rows) + f"\n\n**Final status:** {status}\n"
        self.record_calls(clear=False)
        self.record("run_metrics", {
            "end_to_end_latency_ms": round((time.perf_counter() - self.started_at) * 1000, 2),
            "role_processing_ms": {role: round(seconds * 1000, 2) for role, seconds in self.role_seconds.items()},
            "role_call_counts": self.role_calls,
            "replan_count": self.replans,
            "agent_message_count": sum(record["event"] == "agent_message" for record in self.events),
        })
        return RunResult(status, self.events, report)
