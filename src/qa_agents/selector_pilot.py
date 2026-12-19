"""Private selector evaluation on a saved frame or a dedicated Jetsnack emulator."""
from __future__ import annotations

import argparse
import getpass
import json
import sqlite3
import warnings
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from dotenv import dotenv_values

from .cart import CartJourney
from .cart_recovery import MAX_ATTEMPTS, ClientSelector, FixtureSelector, replace_selector
from .envs.jetsnack import JetsnackDevice, read_cart
from .run_cart import run_cart
from .envs.shopping_device import EvidenceError, controls

ROOT = Path(__file__).resolve().parents[2]
PRIVATE = ROOT / "artifacts/private-selector"
PROVIDERS = {
    "openai": ("gpt-6-luna", "https://api.openai.com/v1"),
    "groq-free": ("openai/gpt-oss-20b", "https://api.groq.com/openai/v1"),
}
# Integer thousandths of a dollar. Reserve both attempts even on timeout or failure.
LIMITS = (250, 500, 1000)


def reserve(path: Path, now: datetime):
    day = now.astimezone(timezone.utc).date()
    starts = (day, day - timedelta(days=day.weekday()), day.replace(day=1))
    with closing(sqlite3.connect(path, timeout=2)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS reservations (day TEXT NOT NULL, units INTEGER NOT NULL)")
        for start, limit in zip(starts, LIMITS):
            used, = db.execute("SELECT COALESCE(SUM(units), 0) FROM reservations WHERE day >= ?",
                               (start.isoformat(),)).fetchone()
            if used + MAX_ATTEMPTS > limit:
                raise EvidenceError("Local daily, weekly or monthly limit reached")
        db.execute("INSERT INTO reservations VALUES (?, ?)", (day.isoformat(), MAX_ATTEMPTS))


def target():
    journey = CartJourney.model_validate_json((ROOT / "journeys/jetsnack.json").read_bytes())
    frame = ROOT / "artifacts/shopping/phase5/renamed/before.xml"
    observed, buttons = read_cart(controls(frame.read_text(), journey.package))
    if observed != journey.expected(0) or buttons[journey.product][journey.action]["label"] != "Add one":
        raise EvidenceError("Expected the renamed pre-action cart")
    return journey, buttons[journey.product][journey.action]


def evaluate(selector, journey, button):
    result = {"decisions": [], "model_calls": 0, "scope": "saved selector only"}
    try:
        replace_selector(selector, journey, button, result)
        result["status"] = "selected"
    except EvidenceError:
        result["status"] = "inconclusive"
    return add_costs(result)


def add_costs(result):
    for event in result["decisions"]:
        usage = event["usage"] or {}
        if event["provider"] == "openai" and event["model"] == "gpt-6-luna":
            if {"prompt_tokens", "completion_tokens"} <= usage.keys():
                # Standard text rates, uncached estimate. Credits are applied separately.
                event["cost_usd"] = (usage["prompt_tokens"] + 5 * usage["completion_tokens"]) / 10_000_000
                event["cost_basis"] = "estimated uncached USD"
    return result


def private_key(provider):
    if provider == "openai":
        # Read just this setting without changing the process or inheriting demo routing.
        value = dotenv_values(ROOT / ".env", interpolate=False).get("OPENAI_API_KEY")
        if value is not None:
            return value.strip()
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        return getpass.getpass("Dedicated evaluation API key (hidden): ").strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", choices=PROVIDERS, help="Explicitly send a private selector request")
    parser.add_argument("--serial", help="Run the fixed cart journey on a dedicated Jetsnack emulator")
    parser.add_argument("--adb", default="adb")
    args = parser.parse_args()
    if args.serial and args.live != "openai":
        parser.error("Device evaluation requires explicit --live openai")
    try:
        if args.serial:
            journey = CartJourney.model_validate_json((ROOT / "journeys/jetsnack.json").read_bytes())
        else:
            journey, button = target()
    except (OSError, EvidenceError, ValueError, KeyError):
        parser.error("Run the renamed fixture with output artifacts/shopping/phase5/renamed first")
    if not args.live:
        print(json.dumps(evaluate(FixtureSelector(), journey, button), indent=2))
        return 0
    from openai import OpenAI

    model, url = PROVIDERS[args.live]
    print("Only the fictional item and allowed label are sent. No screenshots.")
    if args.serial:
        print("Running the cart journey on the specified emulator.")
    if args.live == "groq-free" and input("Confirm this key belongs to a Groq Free organization [yes/no] ").strip() != "yes":
        parser.error("Free organization confirmation required")
    try:
        key = private_key(args.live)
    except (getpass.GetPassWarning, EOFError, OSError, UnicodeError):
        parser.error("No readable private key or hidden input available")
    if not key or not key.isascii() or any(c.isspace() for c in key):
        parser.error("Invalid key format")
    now = datetime.now(timezone.utc)
    directory = PRIVATE / f"android-{now:%Y%m%dT%H%M%S%fZ}"
    try:
        if args.serial:
            device = JetsnackDevice(args.adb, args.serial, directory)
    except ValueError:
        parser.error("Use a dedicated emulator")
    try:
        PRIVATE.mkdir(mode=0o700, parents=True, exist_ok=True)
        if args.live == "openai":
            reserve(PRIVATE / "openai.sqlite3", now)
    except (OSError, sqlite3.Error, EvidenceError):
        parser.error("Budget unavailable or exhausted. No request sent")
    # Pin the endpoint and supplied key. Ignore demo routing and provider settings.
    with OpenAI(api_key=key, base_url=url, max_retries=0) as sdk:
        client = SimpleNamespace(provider=args.live.split("-")[0], model=model, client=sdk)
        selector = ClientSelector(client)
        if args.serial:
            directory.mkdir(mode=0o700)
            result = add_costs(run_cart(journey, device, selector=selector))
        else:
            result = evaluate(selector, journey, button)
    result["at_utc"] = now.isoformat()
    result["reserved_usd"] = MAX_ATTEMPTS / 1000 if args.live == "openai" else 0
    output = PRIVATE / f"{args.live}-{now:%Y%m%dT%H%M%S%fZ}.json"
    if args.serial:
        output = directory / "result.json"
    output.write_text(json.dumps(result, indent=2) + "\n")
    print(result["status"], output)
    return {"passed": 0, "selected": 0, "failed": 1, "inconclusive": 2}[result["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
