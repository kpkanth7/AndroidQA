"""Re-evaluate saved Settings observations without executing device actions."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from .agents.verifier import VERIFIER_VERSION, Verifier
from .utils.schemas import ActionResult, PlanStep


def _validate_recovery(events, metadata):
    """Check the original supervisor's evidence independently of today's verdict."""
    # Early traces predate action IDs, per-action attempts and an explicit budget.
    legacy = "verifier_version" not in metadata and not any(
        e["event"] == "action" and ("action_id" in e["payload"] or "attempt" in e["payload"])
        for e in events
    )
    budget = metadata.get("max_replans", 1 if legacy else None)
    if type(budget) is not int or budget < 0:
        raise ValueError("Invalid recovery budget")
    attempts = 0
    last_check = None
    awaiting_retry = False
    counts = []
    for event in events:
        kind, row = event["event"], event["payload"]
        if kind == "action":
            attempt = row.get("attempt", attempts if legacy else None)
            if type(attempt) is not int or attempt != attempts:
                raise ValueError("Action does not match recovery attempt")
            if last_check and (last_check.get("need_replan") is True
                               or last_check.get("status") in ("failed", "inconclusive")):
                raise ValueError("Action after failed check without recovery")
            last_check = None
            awaiting_retry = False
        elif kind == "verify":
            last_check = row
        elif kind == "replan":
            if (not last_check or last_check.get("passed") is not False
                    or last_check.get("status", "failed" if legacy else None) != "failed"
                    or last_check.get("need_replan") is not True):
                raise ValueError("Recovery requires a preceding recoverable failure")
            reason = row.get("reason")
            if not isinstance(reason, str) or not reason.strip() or reason != last_check.get("reason"):
                raise ValueError("Recovery reason does not match failure")
            attempts += 1
            if type(row.get("attempt")) is not int or row["attempt"] != attempts or attempts > budget:
                raise ValueError("Invalid or over-budget recovery attempt")
            last_check = None
            awaiting_retry = True
        elif kind == "run_metrics":
            counts.append(row.get("replan_count"))
        elif kind == "finish" and awaiting_retry:
            raise ValueError("Recovery missing its next action")
    if not legacy or counts:
        if len(counts) != 1 or type(counts[0]) is not int or counts[0] != attempts:
            raise ValueError("Recovery count does not match recorded metrics")


def recheck(events: list[dict]) -> dict:
    def one(name):
        rows = [event["payload"] for event in events if event["event"] == name]
        if len(rows) != 1:
            raise ValueError(f"Expected exactly one {name} event")
        return rows[0]

    if not isinstance(events, list) or any(
        not isinstance(e, dict) or not isinstance(e.get("payload"), dict) for e in events
    ):
        raise ValueError("Expected an event list")
    metadata = one("run_metadata")
    goal = one("plan")["goal"]
    original = one("finish")
    if not isinstance(goal, str) or original.get("status") not in {"passed", "failed", "inconclusive"}:
        raise ValueError("Invalid recorded goal or verdict")
    verifier = Verifier(goal)
    initial = metadata.get("mock_initial_state")
    previous = initial if initial is not None else metadata["android_initial_state"]["info"]
    history, checks = [], []
    pending = None
    unresolved = False
    recovered = False
    finished = False
    for event in events:
        kind, row = event["event"], event["payload"]
        if kind == "finish":
            finished = True
        if finished and kind in {"action", "verify", "replan"}:
            raise ValueError("Action evidence follows the finish event")
        if kind == "replan":
            recovered = True
        elif kind == "action":
            if pending is not None:
                raise ValueError("Action missing a recorded check")
            if row.get("action_id", row["step_id"]) != len(history) + 1:
                raise ValueError("Missing or out-of-order action evidence")
            step = PlanStep(id=row["step_id"], description="", intent=row["intent"],
                            target=row["target"], params=row["params"])
            result = ActionResult.model_validate(row, strict=True)
            history.append({**row, "previous_info": previous})
            previous = result.observation.info
            pending = row
            current = verifier.verify_result(step, result, history)
            # A failed check can only be superseded by an actual recorded recovery.
            if checks and checks[-1]["current"]["status"] == "failed" and (
                    not recovered or not checks[-1]["current"]["need_replan"]):
                unresolved = True
            recovered = False
        elif kind == "verify":
            if (pending is None or row["step_id"] != pending["step_id"]
                    or row.get("action_id") != pending.get("action_id")):
                raise ValueError("Recorded check does not match action")
            checks.append({"step_id": row["step_id"], "intent": step.intent,
                           "original": row, "current": current.model_dump()})
            pending = None
    if pending is not None:
        raise ValueError("Incomplete action evidence")
    _validate_recovery(events, metadata)
    if any(c["current"]["status"] == "inconclusive" for c in checks):
        status = "inconclusive"
    elif unresolved:
        status = "failed"
    elif checks and checks[-1]["intent"] == "verify":
        status = checks[-1]["current"]["status"]
    else:
        status = "failed" if original["status"] == "failed" else "inconclusive"
    return {"goal": goal, "original": original, "original_verifier": metadata.get("verifier_version", "unversioned"),
            "current": {"status": status, "verifier_version": VERIFIER_VERSION}, "checks": checks}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", type=Path)
    args = parser.parse_args()
    try:
        result = recheck(json.loads(args.trace.read_text(encoding="utf-8")))
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.error(f"Cannot recheck trace: {error}")
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result["current"]["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
