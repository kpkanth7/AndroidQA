"""Test VintageX search, add-to-cart and persistence with local data."""
from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path
from typing import Literal
from xml.etree.ElementTree import ParseError

from pydantic import BaseModel, ConfigDict, Field

from .envs.shopping_device import EvidenceError, unique
from .envs.vintagex import VintageDevice


class VintageJourney(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
    version: Literal[1]
    source: str = Field(pattern=r"^[0-9a-f]{40}$")
    package: Literal["com.example.vintagehaven"]
    api: Literal[33]
    locale: Literal["en-US"]
    query: str = Field(pattern=r"^[A-Za-z0-9]{2,32}$")
    unrelated_product: str = Field(min_length=1)
    product: str = Field(min_length=1)
    unit_dollars: int = Field(gt=0)
    quantity: Literal[1]
    max_retries: Literal[0]


def check_cart(nodes, journey, *, landscape=False):
    labels = [n["label"] for n in nodes]
    if "Your cart is empty" in labels:
        if "Total" in labels or journey.product in labels:
            raise EvidenceError("Conflicting empty cart evidence")
        return {"product": None, "quantity": 0, "total": None}
    unique(nodes, "Total")
    index = labels.index("Total")
    quantities = [int(label) for label in labels[:index] if label.isdigit()]
    if index + 1 >= len(labels) or len(quantities) > 1 or not labels[index + 1].startswith("$ "):
        raise EvidenceError("Cart total or quantity unavailable")
    if not quantities and not landscape:
        raise EvidenceError("Cart quantity unavailable")
    # The pinned emulator clips the stepper in landscape. Recheck it in portrait.
    prices = [i for i, label in enumerate(labels[:index]) if label.startswith("$ ")]
    if len(prices) != 1 or not prices[0] or not labels[prices[0] - 1].isupper():
        raise EvidenceError("Cart product unavailable or ambiguous")
    actual = {"product": labels[prices[0] - 1],
              "total": labels[index + 1]}
    if quantities:
        actual["quantity"] = quantities[0]
    return actual


def run_vintage(journey, device, register=False):
    report = {"journey": journey.model_dump(), "checks": [], "model_calls": 0}
    price = f"$ {journey.unit_dollars:,}"
    expected = {"product": journey.product, "quantity": journey.quantity, "total": price}

    def check(name):
        nodes = device.observe(name, "Cart")
        actual = check_cart(nodes, journey, landscape=name == "landscape")
        visible = {key: expected[key] for key in actual}
        if any(node["label"] == "Order confirmed" for node in nodes):
            visible["order_confirmed"] = False
            actual["order_confirmed"] = True
        report["checks"].append({"checkpoint": name, "expected": visible, "observed": actual})
        return actual == visible

    try:
        report.update(device.build())
        if (report["api"], report["locale"]) != (journey.api, journey.locale):
            raise EvidenceError("Device does not match fixture")
        device.reset()
        if register:
            device.register()
        device.open_cart()
        empty = device.observe("empty", "Your cart is empty")
        device.tap(unique(empty, "Home"))
        home = device.observe("catalog", "Search")
        unique(home, journey.unrelated_product)
        device.type_into(unique(home, "EditText"), journey.query)
        results = device.observe("search", journey.product)
        if journey.unrelated_product in [n["label"] for n in results]:
            raise EvidenceError("Search did not filter out unrelated items")
        report["checks"].append({"checkpoint": "search", "product": journey.product,
                                 "excluded": journey.unrelated_product})
        device.tap(unique(results, journey.product))
        details = device.observe("details", "Add to cart")
        unique(details, journey.product)
        unique(details, price)
        device.tap(unique(details, "Add to cart"))
        device.shell("input", "keyevent", "BACK")
        device.open_cart()
        if not check("added"):
            confirmed = report["checks"][-1]["observed"].get("order_confirmed")
            reason = "Order confirmed before checkout" if confirmed else "Incorrect cart after adding product"
            return {**report, "status": "failed", "reason": reason}
        rotation = device.shell("wm", "user-rotation")
        if rotation not in {"free", "lock 0"}:
            raise EvidenceError("Expected portrait orientation before rotation")
        try:
            device.rotate(1)
            if not check("landscape"):
                return {**report, "status": "failed", "reason": "Cart changed after rotation"}
        finally:
            try:
                device.rotate(0)
            finally:
                if rotation == "free":
                    device.shell("wm", "user-rotation", "free")
        if not check("portrait"):
            return {**report, "status": "failed", "reason": "Cart changed on return to portrait"}
        device.reset()
        device.open_cart()
        if not check("relaunched"):
            return {**report, "status": "failed", "reason": "Cart changed after app restart"}
    except (EvidenceError, OSError, subprocess.SubprocessError, ParseError) as error:
        reason = str(error) if isinstance(error, EvidenceError) else type(error).__name__
        return {**report, "status": "inconclusive", "reason": reason}
    return {**report, "status": "passed", "reason": "Product and total survived rotation and restart"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("journey", type=Path)
    parser.add_argument("--adb", default="adb")
    parser.add_argument("--serial", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--register", action="store_true", help="Create a fictional local account on a fresh installation")
    args = parser.parse_args()
    journey = VintageJourney.model_validate_json(args.journey.read_bytes())
    device = VintageDevice(args.adb, args.serial, args.output)
    args.output.mkdir(parents=True, exist_ok=False)
    result = run_vintage(journey, device, args.register)
    (args.output / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    print(result["status"], result["reason"])
    return {"passed": 0, "failed": 1, "inconclusive": 2}[result["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
