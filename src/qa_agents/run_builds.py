"""Run a baseline and two candidate trials on a disposable Android emulator."""
from __future__ import annotations

import hashlib
import json
import subprocess
import uuid
from dataclasses import dataclass
from pathlib import Path

from .cart import CartJourney
from .cart_recovery import FixtureSelector
from .envs.jetsnack import JetsnackDevice
from .envs.shopping_device import EvidenceError
from .envs.vintagex import VintageDevice
from .run_cart import run_cart
from .run_catalog import CatalogJourney, run_catalog
from .run_vintage import VintageJourney, run_vintage

ROOT = Path(__file__).resolve().parents[2]
LAB = ROOT / "artifacts/shopping"
ROLES = ("baseline", "candidate", "repeat")


@dataclass(frozen=True)
class Case:
    fixture: str
    original: str
    variant: str
    checkpoint: str
    field: str
    seeded_value: int | str | bool | tuple
    fixture_recovery: bool = False

    def journey(self):
        model = {"vintagex": VintageJourney, "catalog": CatalogJourney}.get(self.fixture, CartJourney)
        return model.model_validate_json((ROOT / "journeys" / (self.fixture + ".json")).read_bytes())

    def apk(self, baseline):
        return LAB / (self.original if baseline else self.variant) / "app/build/outputs/apk/debug/app-debug.apk"


JET = "compose-samples/Jetsnack"
# Expectations are checked only after comparison. They never decide the verdict.
CASES = {
    "lost-cart": Case("vintagex", "vintagex", "vintagex-lost-cart", "relaunched", "quantity", 0),
    "wrong-product": Case("vintagex", "vintagex", "vintagex-wrong-product", "added", "product", "HAND WATCH OLD"),
    "premature-confirmation": Case("vintagex", "vintagex", "vintagex-premature-confirmation", "added", "order_confirmed", True),
    "stale-quantity": Case("jetsnack", JET, "stale-quantity/Jetsnack", "increase", "quantity", 2),
    "renamed-subtotal": Case("jetsnack", JET, "renamed-subtotal/Jetsnack", "increase",
                             "subtotal_cents", 5444, fixture_recovery=True),
    "subtotal": Case("jetsnack", JET, "seeded/Jetsnack", "increase", "subtotal_cents", 5444),
    "removal": Case("jetsnack-remove", JET, "stale-removal/Jetsnack", "remove", "subtotal_cents", 5444),
    "catalog": Case("catalog", "vintagex-catalog", "vintagex-stale-catalog", "retried", "products", ()),
}


def collect(case, adb, serial, directory, reset_vintagex):
    journey = case.journey()
    vintage = not isinstance(journey, CartJourney)
    if vintage and not reset_vintagex:
        raise ValueError("Fresh VintageX trials require --reset-vintagex on a disposable emulator")
    device_type = VintageDevice if vintage else JetsnackDevice
    for role in ROLES:
        apk = case.apk(role == "baseline")
        folder = directory / role
        device = device_type(adb, serial, folder)
        folder.mkdir(parents=True)
        try:
            digest = hashlib.sha256(apk.read_bytes()).hexdigest()
            if role != "repeat":
                subprocess.run([*device.command, "install", "-r", str(apk)], check=True, timeout=150)
            if device.build()["build_id"] != digest:
                raise EvidenceError("Wrong APK")
            if vintage and device.shell("pm", "clear", device.package) != "Success":
                raise EvidenceError("Reset failed")
            if isinstance(journey, VintageJourney):
                result = run_vintage(journey, device, register=True)
            elif isinstance(journey, CatalogJourney):
                result = run_catalog(journey, device, register=True)
            else:
                selector = FixtureSelector() if case.fixture_recovery else None
                result = run_cart(journey, device, selector=selector)
            if result.get("build_id") != digest:
                raise EvidenceError("Unverified APK")
        except (OSError, EvidenceError, subprocess.SubprocessError, ValueError):
            result = {"status": "inconclusive", "reason": "Device or installation error"}
        result["run_id"] = uuid.uuid4().hex
        (folder / "result.json").write_text(json.dumps(result, indent=2) + "\n")
        print(role, result["status"], flush=True)
        if role == "baseline" and result["status"] != "passed":
            break
