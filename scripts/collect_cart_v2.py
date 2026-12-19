"""Opt-in collection for the v2 pilot. Offline replay lives in qa_agents.cart_pilot_v2."""
import argparse
import json
import subprocess
from pathlib import Path

from qa_agents import android_pilot as android
from qa_agents import evaluation as ev
from qa_agents.cart_pilot_v2 import identity, inputs, menu, prompt, report, spec, validate
from qa_agents.envs.jetsnack import JetsnackDevice
from qa_agents.envs.shopping_device import EvidenceError, controls, unique


def capture(adb, serial, output):
    config, journey = spec(), ev.inputs()[1]
    device = JetsnackDevice(adb, serial, output)
    for name, expected in config["android"].items():
        apk = ev.ROOT / "artifacts/shopping" / name / "Jetsnack/app/build/outputs/apk/debug/app-debug.apk"
        if android.digest(apk) != expected:
            raise EvidenceError("Unexpected APK")
        subprocess.run([*device.command, "install", "-r", str(apk)], check=True, timeout=150)
        build = device.build()
        if build != dict(build_id=expected, api=journey.api, image=config["image"], locale=journey.locale):
            raise EvidenceError(f"Unexpected Android configuration {build}")
        for rotation in range(3):
            device.output = output / f"{name}-{rotation}"
            result = device.output / "capture.json"
            if result.exists():
                continue
            device.output.mkdir(parents=True, exist_ok=True)
            device.reset()
            device.tap(unique(device.observe(None, "MY CART"), "MY CART"))
            before = device.observe("before", "Subtotal")
            choices, button = menu(before, journey, name, rotation, config["seed"])
            if menu(device.observe(None, "Subtotal"), journey, name, rotation, config["seed"]) != (choices, button):
                raise EvidenceError("Changed before tap")
            device.tap(button)
            after = device.observe("after", "Subtotal")
            row = dict(build=build, before=android.cart_frame(before), after=android.cart_frame(after),
                       xml=[android.digest(device.output / f"{step}.xml") for step in ("before", "after")],
                       name=name, rotation=rotation, selected=choices[1])
            result.write_text(json.dumps(row) + "\n")
            print(name, rotation, choices[1], android.outcome(after, journey)["status"], flush=True)


def collect(cases):
    """One durable slot per input, including interrupted calls. Never retry a paid request."""
    from datetime import datetime, timezone
    from types import SimpleNamespace
    from openai import OpenAI

    pilot = ev.pilot
    directory = pilot.PRIVATE / "cart-v2"
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    model, url = pilot.PROVIDERS["openai"]
    if len(cases) > 48 or pilot.MAX_ATTEMPTS != 2 or any(len(prompt(c).encode()) > 1024 for c in cases):
        raise ValueError("Outside v2 budget")
    with OpenAI(api_key=pilot.private_key("openai"), base_url=url, max_retries=0) as sdk:
        selector = ev.choices.ClientSelector(SimpleNamespace(provider="openai", model=model, client=sdk))
        for case in cases:
            path = directory / (case["id"] + ".json")
            if path.exists():
                validate(case, json.loads(path.read_text()))
                continue
            now = datetime.now(timezone.utc)
            pilot.reserve(pilot.PRIVATE / "openai.sqlite3", now)
            with path.open("x") as stream:
                event = ev.choices.measure_choice(selector, prompt(case), None, now, "openai")
                if "choice" in event:
                    event.pop("outcome")
                print(json.dumps(dict(**identity(case), event=event)), file=stream)
            ev.decision(event)
            print(case["id"], event.get("outcome", "recorded"), flush=True)
            if event.get("outcome") in {"unavailable", "unknown_model", "timeout"}:
                raise EvidenceError("Provider did not return a usable response")


def read_capture(directory):
    row = json.loads((directory / "capture.json").read_text())
    package = JetsnackDevice.package
    for key, expected in zip(("before", "after"), row["xml"], strict=True):
        xml = directory / f"{key}.xml"
        if (android.digest(xml) != expected or
                android.cart_frame(controls(xml.read_text(), package)) != row[key]):
            raise EvidenceError("Capture does not match original XML")
    return row


def export(output):
    captures = [read_capture(output / f"{name}-{r}") for name in spec()["android"] for r in range(3)]
    cases = inputs(captures)
    collect(cases)
    directory = ev.pilot.PRIVATE / "cart-v2"
    records = [json.loads((directory / (case["id"] + ".json")).read_text()) for case in cases]
    results = report(cases, records)
    for filename, rows in (("android", captures), ("decisions", records)):
        with (output / f"{filename}.jsonl").open("x") as stream:
            for row in rows:
                print(json.dumps(row, allow_nan=False), file=stream)
    with (output / "results.json").open("x") as stream:
        print(json.dumps(results, indent=2), file=stream)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--serial", help="Capture on a dedicated emulator. Installs the pinned sample builds.")
    mode.add_argument("--live", choices=["openai"], help="Record up to 48 paid decisions from existing captures.")
    parser.add_argument("--adb", default="adb")
    args = parser.parse_args()
    if args.serial:
        capture(args.adb, args.serial, args.output)
    else:
        export(args.output)


if __name__ == "__main__":
    main()
