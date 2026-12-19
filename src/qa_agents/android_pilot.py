"""Opt-in matched Jetsnack smoke runs on a dedicated emulator."""
import argparse
import hashlib
import json
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

from . import evaluation as ev
from . import selector_pilot as pilot
from .cart import verify_cart
from .envs.jetsnack import JetsnackDevice, read_cart
from .envs.shopping_device import EvidenceError, controls, unique


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def screen(nodes, journey):
    observed, controls = read_cart(nodes)
    if observed != journey.expected(0):
        raise EvidenceError("Unexpected starting cart")
    target = controls[journey.product]["Increase"]
    other = controls["KitKat"]["Increase"]
    index = nodes.index(target)
    if index < 2:
        raise EvidenceError("Missing decrement control")
    minus = nodes[index - 2]
    if (minus["label"] != "Decrease" or target["label"] not in {"Increase", "Add one"}
            or other["label"] not in {"Increase", "Add one"}):
        raise EvidenceError("Unexpected stepper")
    return {"A": dict(product=journey.product, label=minus["label"]),
            "B": dict(product=journey.product, label=target["label"]),
            "C": dict(product="KitKat", label=other["label"])}, target


def cart_frame(nodes):
    """Keep cart controls through the price. Exclude the rest of the screen."""
    return nodes[:nodes.index(unique(nodes, "Subtotal")) + 2]


def trial(device, journey, strategy, ask):
    device.reset()
    device.tap(unique(device.observe(None, "MY CART"), "MY CART"))
    before = device.observe("before", "Subtotal")
    options, button = screen(before, journey)
    frames = [options]
    if strategy == "retry" and button["label"] != "Increase":
        frames.append(screen(device.observe(None, "Subtotal"), journey)[0])
    selected, retries, event, unnecessary = ev.select(strategy, frames, ask)
    row = dict(selected=selected, retries=retries, decision=event, unnecessary=unnecessary,
               before=digest(device.output / "before.xml"), matched=False, status="inconclusive")
    if selected != "B":
        reason = "missing_control" if event is None else event.get(
            "outcome", "wrong_control" if selected else "abstained")
        return dict(row, reason=reason)
    if screen(device.observe(None, "Subtotal"), journey) != (options, button):
        return dict(row, reason="changed_before_tap")
    device.tap(button)
    nodes = device.observe("after", "Subtotal")
    row["after"] = digest(device.output / "after.xml")
    row.update(outcome(nodes, journey))
    return row


def outcome(nodes, journey):
    offset = nodes.index(unique(nodes, "Subtotal")) + 1
    if offset >= len(nodes) or nodes[offset]["label"] == "Unavailable":
        return dict(status="inconclusive", matched=False, reason="missing_price")
    observed, _ = read_cart(nodes)
    expected = journey.expected(1)
    status = verify_cart(expected, observed).status
    matched = observed["items"] == expected["items"]
    return dict(status=status, matched=matched, observed=observed,
                reason="verified" if status == "passed" else "subtotal" if matched else "items")


def run(adb, serial, output, ask):
    spec, journey = ev.inputs()
    frames = {}
    for case in spec["android_smoke"]:
        apk = ev.ROOT / "artifacts/shopping" / case / "Jetsnack/app/build/outputs/apk/debug/app-debug.apk"
        device = JetsnackDevice(adb, serial, output)
        subprocess.run([*device.command, "install", "-r", str(apk)], check=True, timeout=150)
        build = device.build()
        if (build["build_id"], build["locale"], build["api"]) != (digest(apk), journey.locale, journey.api):
            raise EvidenceError("Wrong build or Android configuration")
        category = {"renamed-subtotal": "defect", "hidden-subtotal": "unknown"}.get(case, "healthy")
        for strategy in spec["strategies"]:
            device.output = output / case / strategy
            device.output.mkdir(parents=True)
            start = time.monotonic()
            result = trial(device, journey, strategy, ask)
            duration = round((time.monotonic()-start)*1000, 2)
            for key in ("before", "after"):
                if key in result:
                    xml = (device.output / f"{key}.xml").read_text()
                    frames[result[key]] = cart_frame(controls(xml, device.package))
            yield dict(environment="android", case=case, category=category, strategy=strategy,
                       repeat=1, duration_ms=duration, **build, **result)
    (output / "frames.json").write_text(json.dumps(frames, indent=2) + "\n")


def main():
    from openai import OpenAI

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adb", default="adb")
    parser.add_argument("--serial", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--live", required=True, choices=["openai"])
    args = parser.parse_args()
    args.output.mkdir(parents=True)
    model, url = pilot.PROVIDERS["openai"]
    pilot.PRIVATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    with OpenAI(api_key=pilot.private_key("openai"), base_url=url, max_retries=0) as sdk:
        selector = ev.choices.ClientSelector(SimpleNamespace(provider="openai", model=model, client=sdk))
        ev.save(run(args.adb, args.serial, args.output, lambda options: ev.record(selector, options)),
                args.output / "android.jsonl")


if __name__ == "__main__":
    main()
