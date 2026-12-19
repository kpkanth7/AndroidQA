"""Run one pinned Jetsnack cart journey on a dedicated emulator."""
from __future__ import annotations

import argparse
import json
import subprocess
import time
from pathlib import Path
from xml.etree.ElementTree import ParseError

from .cart import CartJourney, verify_cart
from .cart_recovery import FixtureSelector, replace_selector
from .envs.jetsnack import JetsnackDevice, read_cart
from .envs.shopping_device import EvidenceError, unique
from .utils.schemas import Verification


def run_cart(journey: CartJourney, device: JetsnackDevice, *, selector=None) -> dict:
    result = {"journey": journey.model_dump(mode="json"), "environment": "android",
              "planner": "hybrid" if selector is not None else "rule",
              "model_calls": 0, "checks": [], "decisions": [], "recovered": False,
              "action_source": "rule"}
    try:
        build = device.build()
        result.update(build)
        if (build["api"], build["locale"]) != (journey.api, journey.locale):
            raise EvidenceError("Emulator API or locale does not match the journey")
        device.reset()
        home = device.observe("home", "MY CART")
        device.tap(unique(home, "MY CART"))
        completed = attempts = 0
        recovered = False
        while True:
            checkpoint = "before" if attempts == 0 else f"after-{attempts}"
            nodes = device.observe(checkpoint, "Subtotal")
            observed, controls = read_cart(nodes)
            retry = False
            if attempts and completed == 4 and attempts == 5 and journey.max_retries:
                # Only retry a confirmed rejection. A missing outcome might hide a successful tap.
                rejected = any("quantity couldn't be increased" in node["label"] for node in nodes)
                retry = rejected and observed == journey.expected(completed)
            if attempts and not retry:
                completed += 1
            expected = journey.expected(completed)
            if attempts and result["decisions"]:
                # Navigation may have succeeded even though cart arithmetic failed.
                result["recovered"] = observed["items"] == expected["items"]
            check = verify_cart(expected, observed, initial=attempts == 0)
            result["checks"].append({
                "checkpoint": checkpoint, "observed_ms": time.time_ns() // 1_000_000,
                "expected": expected, "observed": observed, "frame": checkpoint + ".png",
                "hierarchy": checkpoint + ".xml", "rejected": retry, **check.model_dump(),
            })
            if not check.passed or completed == journey.changes:
                break
            recovered |= retry
            button = controls[journey.product][journey.action]
            if button["label"] != journey.action:
                replace_selector(selector, journey, button, result)
                fresh, current = read_cart(device.observe("replacement", "Subtotal"))
                if fresh != observed or current[journey.product][journey.action] != button:
                    raise EvidenceError("Cart or selector changed before tap")
                result["action_source"] = selector.provider
                button = current[journey.product][journey.action]
            device.tap(button)
            attempts += 1
        result["recovered"] |= recovered and check.passed
        if journey.changes == 5 and check.passed and not recovered:
            check = Verification(status="inconclusive", reason="Expected rejection was not observed")
    except (EvidenceError, ParseError, OSError, subprocess.SubprocessError) as error:
        reason = str(error) if isinstance(error, EvidenceError) else type(error).__name__
        check = Verification(status="inconclusive", reason=reason)
    return {**result, "status": check.status, "reason": check.reason}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("journey", type=Path)
    parser.add_argument("--adb", default="adb")
    parser.add_argument("--serial", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--fixture-recovery", action="store_true",
                        help="Try the offline selector fixture only if the original label is missing")
    args = parser.parse_args()
    journey = CartJourney.model_validate_json(args.journey.read_bytes())
    device = JetsnackDevice(args.adb, args.serial, args.output)
    args.output.mkdir(parents=True, exist_ok=False)
    result = run_cart(journey, device, selector=FixtureSelector() if args.fixture_recovery else None)
    (args.output / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    print(result["status"], result["reason"])
    return {"passed": 0, "failed": 1, "inconclusive": 2}[result["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
