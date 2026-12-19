"""Signed-out HTTP parity check without spending any provider attempts."""
import argparse
import json
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from qa_agents.agents.executor import Executor
from qa_agents.engine import run_journey
from qa_agents.envs.mock_android import MockAndroidEnv
from qa_agents.mock_contracts import SCENARIOS


def request(base, path, body=None, *, expected=200, origin=None):
    req = Request(base + path, data=None if body is None else json.dumps(body).encode(),
                  headers={"User-Agent": "AndroidQA/1.0 (preview parity check)", "Content-Type": "application/json", "Origin": origin or base})
    try:
        with urlopen(req, timeout=30) as response:
            status, data = response.status, response.read()
    except HTTPError as error:
        status, data = error.code, error.read()
    if status != expected:
        raise ValueError(f"{path} expected HTTP {expected}, got {status}: {data[:140]!r}")
    return json.loads(data)


def normalize(data):
    for event in data["events"]:
        if event["event"] == "action":
            if event["payload"].pop("started_ms") > event["payload"].pop("observed_ms"):
                raise ValueError("Non-monotonic action timestamps")
        if event["event"] == "run_metrics":
            del event["payload"]["end_to_end_latency_ms"], event["payload"]["role_processing_ms"]
    return data


def check(base, *, replay=False, live=False):
    config = request(base, "/api/config")
    expected_config = {"environment": "mock", "planners": ["rule"]}
    if replay:
        expected_config["replay"] = True
    if live:
        expected_config["decision_limit"] = 24
    if config != expected_config:
        raise ValueError("Unexpected Worker configuration")
    body = dict(scenario="wifi", planner="rule", inject_failure=False)
    request(base, "/api/run", dict(body, planner="llm"), expected=403)
    request(base, "/api/run", dict(body, inject_failure=1), expected=400)
    request(base, "/api/run", body, expected=403, origin="https://invalid.example")
    request(base, "/api/choice", {}, expected=400 if live else 403)
    request(base, "/api/decision", {}, expected=400 if live else 403)
    for scenario, goal in SCENARIOS.items():
        for fault in (False, True):
            run = run_journey(goal, Executor(MockAndroidEnv("toggle" if fault else None)))
            expected = dict(exit_code=run.exit_code, events=run.events, report=run.report)
            if replay:
                expected["replay"] = True
            actual = request(base, "/api/run", dict(body, scenario=scenario, inject_failure=fault))
            if run.exit_code or normalize(actual) != normalize(expected):
                raise ValueError(f"Different result for {scenario}, failure={fault}")
            print("Matched", scenario, "recovery" if fault else "normal", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url")
    parser.add_argument("--replay", action="store_true")
    parser.add_argument("--live", action="store_true", help="Expect live availability, probe only invalid inputs")
    args = parser.parse_args()
    check(args.url.rstrip("/"), replay=args.replay, live=args.live)
