"""Frozen cart pilot. Selection never receives the oracle or post-action values."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import statistics
import time
from collections import defaultdict
from copy import deepcopy
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

from . import selector_benchmark as choices
from . import selector_pilot as pilot
from .cart import CartJourney, verify_cart

ROOT = Path(__file__).resolve().parents[2]
FINGERPRINT = "bfc2b646bb7a7ba5731d6a070a07edcea06c25f467c80e39721e6b7ce131a2bd"


def inputs():
    data = (ROOT / "evaluation/pilot.json").read_bytes()
    journey = (ROOT / "journeys/jetsnack.json").read_bytes()
    spec = json.loads(data)
    if (hashlib.sha256(data).hexdigest() != FINGERPRINT or
            hashlib.sha256(journey).hexdigest() != spec["journey_sha256"] or
            choices.REVISION != spec["prompt_revision"]):
        raise ValueError("Pilot inputs changed. Version the experiment before rerunning.")
    return spec, CartJourney.model_validate_json(journey)


def attempts(spec):
    for repeat in range(1, spec["repeats"] + 1):
        for case in spec["conditions"]:
            for strategy in spec["strategies"]:
                yield repeat, case, strategy


def select(strategy, frames, ask):
    """Reobserve at most once, before any action. Model-led always consults on a ready screen."""
    options = frames[0]
    exact = choices.deterministic(options, {"Increase"})
    retries = 0
    if strategy in ("retry", "hybrid", "model") and (not options or (strategy == "retry" and not exact)):
        options = frames[-1]
        retries = 1
        exact = choices.deterministic(options, {"Increase"})
    event = None
    if options and (strategy == "model" or (strategy == "hybrid" and exact is None)):
        event = ask(options)
    selected = event.get("choice") if event is not None else exact
    return selected, retries, event, bool(event is not None and exact is not None)


def synthetic(spec, journey, case, strategy, ask):
    """Scripted Android-like observations, not emulator actions or a wall-clock delay."""
    frames = [{key: {"product": product, "label": label}
               for key, (product, label) in zip(choices.IDS, spec["screens"][frame])}
              for frame in case["frames"]]
    selected, retries, event, unnecessary = select(strategy, frames, ask)
    target = spec["valid_target"][case["frames"][-1]]
    matched = selected == target
    status, reason = "inconclusive", "missing_control"
    if event is not None and "choice" not in event:
        reason = event["outcome"]
    elif not matched:
        if selected is not None:
            reason = "wrong_control"
        elif event is not None:
            reason = "abstained"
    else:
        observation = spec["observations"][case["after"]]
        if observation.get("process_died"):
            status, reason = "failed", "app_crash"
        else:
            actual = deepcopy(journey.expected(0))
            actual["items"][journey.product]["quantity"] = observation["quantity"]
            actual["subtotal_cents"] = observation["subtotal_cents"]
            status = verify_cart(journey.expected(1), actual).status
            reason = {"failed": "subtotal", "passed": "verified", "inconclusive": "missing_price"}[status]
    return dict(status=status, reason=reason, retries=retries, selected=selected, matched=matched,
                unnecessary=unnecessary, decision=event)


def run(ask):
    spec, journey = inputs()
    for repeat, case, strategy in attempts(spec):
        start = time.monotonic()
        result = synthetic(spec, journey, case, strategy, ask)
        yield dict(environment="synthetic", case=case["id"], category=case["class"],
                   strategy=strategy, repeat=repeat, duration_ms=round((time.monotonic()-start)*1000, 4),
                   **result)


def summary(rows):
    results = {}
    for strategy in sorted({r["strategy"] for r in rows}):
        group = [r for r in rows if r["strategy"] == strategy]
        defects = [r for r in group if r["category"] == "defect"]
        healthy = [r for r in group if r["category"] == "healthy"]
        drift = [r for r in group if r["case"] in ("rename", "rename_price", "distractor", "renamed", "renamed-subtotal")]
        events = [r["decision"] for r in group if r["decision"] is not None]
        costs = [event["cost_usd"] for event in events]
        durations = sorted(r["duration_ms"] for r in group)
        repeats = defaultdict(list)
        for row in group:
            repeats[row["case"]].append((row["status"], row["reason"]))
        repeated = [v for v in repeats.values() if len(v) > 1]
        detected = sum(r["status"] == "failed" for r in defects)
        results[strategy] = dict(
            trials=len(group), defective=len(defects), detected=detected, missed=len(defects)-detected,
            false_passes=sum(r["status"] == "passed" for r in defects), healthy=len(healthy),
            healthy_passes=sum(r["status"] == "passed" for r in healthy),
            false_failures=sum(r["status"] == "failed" for r in healthy),
            inconclusive=sum(r["status"] == "inconclusive" for r in group),
            changed_controls=len(drift), recovered=sum(r["matched"] for r in drift),
            repeated_conditions=len(repeated), consistent=sum(len(set(values)) == 1 for values in repeated),
            calls=len(events), calls_per_journey=round(len(events)/len(group), 3),
            unnecessary_calls=sum(r["unnecessary"] for r in group),
            fallback_calls=sum(r["strategy"] == "hybrid" and r["decision"] is not None for r in group),
            cost_unknown=costs.count(None), known_cost_usd=round(sum(c or 0 for c in costs), 8),
            median_ms=round(statistics.median(durations), 4),
            p95_ms=durations[math.ceil(len(durations)*0.95)-1])
    return results


def record(selector, options):
    # The answer is scored by the harness after selection. No answer enters the prompt.
    event = choices.live_decision(selector, options, None, pilot.PRIVATE / "openai.sqlite3")
    if "choice" in event:
        event.pop("outcome")
    return event


def save(rows, path):
    with path.open("x") as stream:
        for row in rows:
            print(json.dumps(row, allow_nan=False), file=stream, flush=True)
            print(row["case"], row["strategy"], row["status"], flush=True)


def decision(event):
    if not isinstance(event, dict):
        raise ValueError("Missing provider record")
    model = pilot.PROVIDERS["openai"][0]
    keys = {"provider", "model", "at_utc", "usage", "cost_usd", "retry", "latency_ms",
            "served_model", "cost_basis", "choice", "outcome"}
    if (event.keys() - keys or event["provider"] != "openai" or event["model"] != model
            or event["retry"] != 0 or not math.isfinite(event["latency_ms"]) or event["latency_ms"] < 0
            or datetime.fromisoformat(event["at_utc"]).utcoffset() != timedelta(0)):
        raise ValueError("Invalid provider metadata")
    if "choice" in event:
        if ("outcome" in event or event["choice"] not in (None, *choices.IDS)
                or not re.fullmatch(re.escape(model) + r"(-\d{4}-\d{2}-\d{2})?", event.get("served_model") or "")):
            raise ValueError("Invalid provider choice")
    elif event.get("outcome") not in {"timeout", "unavailable", "unknown_model", "malformed"}:
        raise ValueError("Invalid provider outcome")
    usage = event["usage"]
    if usage is not None and (set(usage) != {"prompt_tokens", "completion_tokens", "total_tokens"}
            or any(type(x) is not int or x < 0 for x in usage.values())
            or usage["total_tokens"] != usage["prompt_tokens"] + usage["completion_tokens"]):
        raise ValueError("Invalid usage")
    expected = dict(event, cost_usd=None)
    expected.pop("cost_basis", None)
    pilot.add_costs({"decisions": [expected]})
    if event != expected:
        raise ValueError("Invalid cost")
    return event


def replay(path):
    spec, journey = inputs()
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    for row, (repeat, case, strategy) in zip(rows, attempts(spec), strict=True):
        result = synthetic(spec, journey, case, strategy, lambda _: decision(row["decision"]))
        expected = dict(environment="synthetic", case=case["id"], category=case["class"],
                        strategy=strategy, repeat=repeat, duration_ms=row["duration_ms"], **result)
        if row != expected or not math.isfinite(row["duration_ms"]) or row["duration_ms"] < 0:
            raise ValueError("Mismatched evidence")
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", choices=["openai"])
    parser.add_argument("--file", type=Path, default=ROOT / "evaluation/synthetic.jsonl")
    args = parser.parse_args()
    if args.live:
        from openai import OpenAI

        model, url = pilot.PROVIDERS["openai"]
        pilot.PRIVATE.mkdir(mode=0o700, parents=True, exist_ok=True)
        with OpenAI(api_key=pilot.private_key("openai"), base_url=url, max_retries=0) as sdk:
            selector = choices.ClientSelector(SimpleNamespace(provider="openai", model=model, client=sdk))
            save(run(lambda options: record(selector, options)), args.file)
    print(json.dumps(summary(replay(args.file)), indent=2))


if __name__ == "__main__":
    main()
