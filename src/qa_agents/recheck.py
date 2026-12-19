"""Re-evaluate saved Settings observations without executing device actions."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from .agents.verifier import VERIFIER_VERSION, Verifier
from .utils.schemas import ActionResult, PlanStep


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
            if checks and checks[-1]["current"]["status"] == "failed" and not recovered:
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
