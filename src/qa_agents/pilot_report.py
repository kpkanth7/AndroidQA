"""Recheck recorded pilot outcomes and emit a CI summary without provider calls."""
import argparse
import json
import math
import os
import re
from pathlib import Path

from . import evaluation as ev
from .android_pilot import outcome, screen

DATA = ev.ROOT / "evaluation"


def android_rows(data):
    spec, journey = ev.inputs()
    frames = json.loads((data / "frames.json").read_text())
    rows = [json.loads(line) for line in (data / "android.jsonl").read_text().splitlines()]
    builds = {}
    images = set()
    cases = zip(spec["android_smoke"], ("healthy", "healthy", "defect", "unknown"), strict=True)
    trials = ((case, category, strategy) for case, category in cases for strategy in spec["strategies"])
    for row, (case, category, strategy) in zip(rows, trials, strict=True):
        build = row["build_id"]
        images.add(row["image"])
        if (builds.setdefault(case, build) != build or not re.fullmatch("[0-9a-f]{64}", build)
                or not math.isfinite(row["duration_ms"]) or row["duration_ms"] <= 0):
            raise ValueError("Unmatched emulator trial")
        options, _ = screen(frames[row["before"]], journey)
        selected, retries, event, extra = ev.select(strategy, [options], lambda _: ev.decision(row["decision"]))
        expected = dict(environment="android", case=case, category=category, strategy=strategy,
                        repeat=1, duration_ms=row["duration_ms"], build_id=build, api=journey.api,
                        locale=journey.locale, image=row["image"], before=row["before"],
                        selected=selected, decision=event, unnecessary=extra, retries=retries,
                        matched=False, status="inconclusive", reason="missing_control")
        if selected == "B":
            nodes = frames[row["after"]]
            expected["after"] = row["after"]
            expected.update(outcome(nodes, journey))
        elif event is not None:
            expected["reason"] = event.get("outcome", "wrong_control" if selected else "abstained")
        if row != expected:
            raise ValueError(f"Invalid Android evidence for {case} / {strategy}")
    if len(images) != 1 or len(set(builds.values())) != len(builds):
        raise ValueError("Device or APK mismatch")
    return rows


def report():
    return {"synthetic": ev.summary(ev.replay(DATA / "synthetic.jsonl")),
            "android": ev.summary(android_rows(DATA))}


def markdown(results):
    lines = ["## AndroidQA · recorded pilot", "",
             "Offline replay of one cart journey. Counts include repeated trials."]
    for environment, scores in results.items():
        lines += ["", f"### {environment.title()}", "",
                  "| Selector | Detected / defects | Healthy passes | Inconclusive | False passes | Calls |",
                  "|---|---:|---:|---:|---:|---:|"]
        for strategy, s in scores.items():
            lines.append(f"| {strategy} | {s['detected']}/{s['defective']} | "
                         f"{s['healthy_passes']}/{s['healthy']} | {s['inconclusive']}/{s['trials']} | "
                         f"{s['false_passes']} | {s['calls']} |")
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    results = report()
    if results != json.loads((DATA / "results.json").read_text()):
        raise ValueError("Pilot metrics differ from published results")
    summary = markdown(results)
    print(summary)
    if args.output:
        args.output.mkdir(exist_ok=True, parents=True)
        (args.output / "results.json").write_text(json.dumps(results, indent=2) + "\n")
        (args.output / "summary.txt").write_text(summary)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as stream:
            stream.write(summary)


if __name__ == "__main__":
    main()
