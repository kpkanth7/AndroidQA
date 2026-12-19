"""Compare saved shopping trials without trusting the runner's verdict or guessing causes."""
from __future__ import annotations

import hashlib
import json
import re
import struct
import zlib
from pathlib import Path
from xml.etree.ElementTree import ParseError

from .cart import CartJourney
from .cart_recovery import MAX_ATTEMPTS, PROMPT_REVISION
from .envs.jetsnack import read_cart
from .envs.shopping_device import EvidenceError, controls, unique
from .run_builds import CASES, ROLES, Case
from .run_catalog import CatalogJourney, verify_catalog
from .run_vintage import check_cart


class InvalidTrial(Exception):
    pass


def require(condition, cause="missing_evidence"):
    if not condition:
        raise InvalidTrial(cause)


def problem(result):
    # Only explicit signals support attribution. Never export raw exception text.
    codes = {"device_error", "app_crash", "ui_drift", "provider_error", "model_error",
             "invalid_test", "missing_evidence", "runner_error"}
    signal = result.get("failure_kind")
    if isinstance(signal, str) and signal in codes:
        return signal
    reason = result.get("reason", "")
    if not isinstance(reason, str):
        return "missing_evidence"
    if reason in {"CalledProcessError", "TimeoutExpired", "Device or installation error",
                  "Keyboard did not open for text input", "Rotation could not be confirmed"}:
        return "device_error"
    if reason.startswith("Visible app missing control"):
        return "ui_drift"
    if reason == "Android reported an app crash":
        return "app_crash"
    if "does not match" in reason:
        return "invalid_test"
    return "missing_evidence"


def screen(folder, key, package, evidence):
    xml = (folder / (key + ".xml")).read_bytes()
    png = (folder / (key + ".png")).read_bytes()
    require(png.startswith(b"\x89PNG\r\n\x1a\n") and png.endswith(b"IEND\xaeB`\x82") and len(png) >= 32)
    offset = 8
    chunks = []
    while offset < len(png):
        require(len(png) >= offset + 12)
        length = int.from_bytes(png[offset:offset + 4], "big")
        end = offset + 8 + length
        require(end + 4 <= len(png))
        require(zlib.crc32(png[offset + 4:end]) == int.from_bytes(png[end:end + 4], "big"))
        chunks.append(png[offset + 4:offset + 8])
        offset = end + 4
    require(chunks[0] == b"IHDR" and b"IDAT" in chunks and chunks[-1] == b"IEND")
    width, height = struct.unpack(">II", png[16:24])
    require(width and height and (width > height) == (key == "landscape"))
    nodes = controls(xml.decode(), package)
    require(nodes)
    evidence[key] = {"png_sha256": hashlib.sha256(png).hexdigest(),
                     "xml_sha256": hashlib.sha256(xml).hexdigest()}
    return nodes


def vintage_values(row, journey, get):
    key = row["checkpoint"]
    if key == "search":
        unique(get("empty"), "Your cart is empty")
        unique(get("catalog"), journey.unrelated_product)
        search = get(key)
        unique(search, journey.product)
        require(not any(n["label"] == journey.unrelated_product for n in search))
        details = get("details")
        for label in (journey.product, f"$ {journey.unit_dollars:,}", "Add to cart"):
            unique(details, label)
        require(row["product"] == journey.product and row["excluded"] == journey.unrelated_product)
        return {"product": journey.product}, {"product": journey.product}
    nodes = get(key)
    actual = check_cart(nodes, journey, landscape=key == "landscape")
    require(actual["product"] in {None, journey.product, journey.unrelated_product})
    expected = {"product": journey.product, "total": f"$ {journey.unit_dollars:,}"}
    if "quantity" in actual:
        expected["quantity"] = journey.quantity
    confirmed = any(n["label"] == "Order confirmed" for n in nodes)
    if confirmed:
        actual["order_confirmed"] = True
        expected["order_confirmed"] = False
    require(row["observed"] == actual and row["expected"] == expected)
    for value in (actual, expected):
        price = value.pop("total")
        require(price is None or re.fullmatch(r"\$ [0-9]{1,3}(?:,[0-9]{3})*", price))
        value["total_cents"] = None if price is None else int(price[2:].replace(",", "")) * 100
        value.setdefault("order_confirmed", False)
    return expected, actual


def cart_values(row, journey, get):
    initial = row["checkpoint"] == "before"
    if initial:
        unique(get("home"), "MY CART")
    actual, _ = read_cart(get(row["checkpoint"]))
    expected = journey.expected(0 if initial else 1)
    require(row["observed"] == actual and row["expected"] == expected)
    require(actual["items"].keys() <= journey.expected(0)["items"].keys())
    if initial:
        require(actual == expected, "invalid_test")
    return expected, actual


def catalog_values(row, journey, get):
    nodes = get(row["checkpoint"])
    if row["checkpoint"] == "interrupted":
        unique(nodes, "Retry catalog")
        require(row["retry_visible"] is True and not any(n["label"] in journey.expected for n in nodes))
        return {"retry_visible": True}, {"retry_visible": True}
    unique(nodes, "Search")
    labels = [n["label"] for n in nodes]
    verify_catalog(labels, journey)
    products = [label for label in labels if label in (*journey.expected, journey.excluded)]
    require(row["expected"] == list(journey.expected) and row["observed"] == products)
    return {"products": sorted(journey.expected)}, {"products": sorted(products)}


def _load_trial(folder, journey):
    raw = json.loads((folder / "result.json").read_bytes())
    require(isinstance(raw, dict), "invalid_test")
    if raw.get("status") == "inconclusive" or raw.get("failure_kind"):
        raise InvalidTrial(problem(raw))
    require(raw["journey"] == journey.model_dump(mode="json"), "invalid_test")
    require((raw["api"], raw["locale"]) == (journey.api, journey.locale), "device_error")
    require(re.fullmatch("[a-f0-9]{64}", raw["build_id"]))
    require(isinstance(raw["image"], str) and raw["image"])
    return raw


def _checkpoints(raw, journey):
    if isinstance(journey, CartJourney):
        return ("before", "after-1"), cart_values
    if isinstance(journey, CatalogJourney):
        require(raw["requests"] == [{"declared": 6, "sent": 2}, {"declared": 6, "sent": 6}])
        return ("interrupted", "retried"), catalog_values
    return ("search", "added", "landscape", "portrait", "relaunched"), vintage_values


def _read_step(row, journey, get, keys, read, index, actions):
    key = row["checkpoint"]
    require(index < len(keys))
    name = key
    if isinstance(journey, CartJourney) and index == 1:
        # Extra actions may shift the frame number without changing the cart action.
        require(key in {"after-1", f"after-{1 + actions}"})
        name = "increase" if journey.action == "Increase" else "remove"
    else:
        require(key == keys[index])
    expected, actual = read(row, journey, get)
    return {"checkpoint": name, "frame": key, "expected": expected, "observed": actual}


def _sequence(raw, journey, get):
    keys, read = _checkpoints(raw, journey)
    steps = []
    actions = 0
    failed = False
    timestamps = []
    for row in raw["checks"]:
        require(isinstance(row, dict))
        require(not failed, "runner_error")
        if row.get("event") == "action":
            require("checkpoint" not in row and row.get("status") == "passed", "runner_error")
            actions += 1
            continue
        if "observed_ms" in row:
            timestamp = row["observed_ms"]
            require(type(timestamp) is int and timestamp > 0 and (not timestamps or timestamp > timestamps[-1]))
            timestamps.append(timestamp)
        step = _read_step(row, journey, get, keys, read, len(steps), actions)
        failed = step["expected"] != step["observed"]
        steps.append(step)
    require(failed or len(steps) == len(keys))
    require(raw["status"] == ("failed" if failed else "passed"), "runner_error")
    return steps, actions, timestamps


def _trial_identity(raw, timestamps, steps):
    identity = raw.get("run_id")
    if identity is not None:
        require(re.fullmatch("[0-9a-f]{32}", identity), "invalid_test")
    elif timestamps:
        require(len(timestamps) == len(steps))
        identity = tuple(timestamps)
    return identity


def _selector_decisions(raw):
    decisions = raw["decisions"]
    require(isinstance(decisions, list) and 1 <= len(decisions) <= MAX_ATTEMPTS)
    source = raw.get("action_source")
    require(source in ("fixture", "openai"))
    model = "offline-v1" if source == "fixture" else "gpt-6-luna"
    served = model
    require(raw["model_calls"] == (0 if source == "fixture" else len(decisions)))
    for index, decision in enumerate(decisions):
        require(isinstance(decision, dict) and decision.get("retry") == index)
        require(decision.get("provider") == source and decision.get("model") == model
                and decision.get("prompt_revision") == PROMPT_REVISION)
        if source == "openai":
            if index == 0:
                served = decision.get("served_model")
                require(isinstance(served, str) and re.fullmatch(re.escape(model) + r"(-\d{4}-\d{2}-\d{2})?", served))
            require(decision.get("served_model") == served)
        if index < len(decisions) - 1:
            require(decision.get("outcome") == "malformed")
    return source, served, decisions


def _selector_evidence(raw, journey, get, last_step, recovered):
    source, served, decisions = _selector_decisions(raw)
    decision = decisions[-1]
    original, buttons = read_cart(get("before"))
    refreshed, current = read_cart(get("replacement"))
    button = buttons[journey.product][journey.action]
    require(original == refreshed and current[journey.product][journey.action] == button)
    require(button["label"] == "Add one")
    require(decision.get("outcome") == "selected"
            and decision.get("replacement") == button["label"])
    require(recovered == (last_step["observed"]["items"] == last_step["expected"]["items"]))
    return {"source": source, "model": served, "original": journey.action, "attempts": len(decisions),
            "replacement": button["label"], "prompt_revision": PROMPT_REVISION}


def trial(folder, journey):
    raw = _load_trial(folder, journey)
    evidence = {}

    def get(key):
        return screen(folder, key, journey.package, evidence)

    steps, actions, timestamps = _sequence(raw, journey, get)
    recovered = raw.get("recovered", False)
    require(isinstance(recovered, bool))
    identity = _trial_identity(raw, timestamps, steps)
    summary = {"build_id": raw["build_id"], "status": raw["status"], "steps": steps,
               "recovered": recovered or (isinstance(journey, CatalogJourney) and raw["status"] == "passed"),
               "extra_actions": actions, "evidence": evidence}
    if isinstance(journey, CartJourney) and raw.get("decisions"):
        summary["selector"] = _selector_evidence(raw, journey, get, steps[-1], recovered)
    if isinstance(journey, CatalogJourney):
        summary["requests"] = raw["requests"]
    return summary, raw["image"], identity


def differences(expected, actual):
    if "items" not in expected:
        return sorted(k for k in expected if expected[k] != actual.get(k))
    fields = []
    if expected["items"].keys() != actual["items"].keys():
        fields.append("product")
    for field in ("quantity", "unit_cents"):
        if any(expected["items"][p][field] != actual["items"][p][field]
               for p in expected["items"].keys() & actual["items"].keys()):
            fields.append(field)
    if expected["subtotal_cents"] != actual["subtotal_cents"]:
        fields.append("subtotal_cents")
    return fields


def seed_matches(case: Case, first):
    if first["checkpoint"] != case.checkpoint or case.field not in first["fields"]:
        return False
    values = first["observed"]
    if "items" in values and case.field == "quantity":
        return values["items"].get("Gingerbread", {}).get("quantity") == case.seeded_value
    if case.field == "products":
        return tuple(values["products"]) == case.seeded_value
    return values.get(case.field) == case.seeded_value


def compare(name, folders):
    case = CASES[name]
    runs = {}
    report = {"case": name, "runs": runs, "verdict": "inconclusive", "reproduced": False,
              "expected_defect": {"checkpoint": case.checkpoint, "field": case.field,
                                  "value": case.seeded_value}}
    role = "baseline"
    try:
        try:
            journey = case.journey()
        except (ValueError, OSError) as error:
            raise InvalidTrial("invalid_test") from error
        report["fixture"] = case.fixture
        report["source"] = journey.source
        report["api"] = journey.api
        report["locale"] = journey.locale
        require(len(folders) in (2, 3), "invalid_test")
        seen = set()
        for role, folder in zip(ROLES, folders):
            run, image, run_id = trial(Path(folder), journey)
            identity = run_id or (run["build_id"], tuple(v["png_sha256"] for v in run["evidence"].values()))
            require(identity not in seen, "invalid_test")
            seen.add(identity)
            runs[role] = run
            if role == "baseline":
                require(run["status"] == "passed", "broken_baseline")
                baseline_image = image
                continue
            baseline = runs["baseline"]
            if case.fixture_recovery:
                require("selector" in run and "selector" not in baseline, "invalid_test")
            require(image == baseline_image, "device_error")
            require(run["build_id"] != baseline["build_id"], "invalid_test")
            if role == "repeat":
                require(run["build_id"] == runs["candidate"]["build_id"], "invalid_test")
                if case.fixture_recovery:
                    require(run["selector"]["model"] == runs["candidate"]["selector"]["model"], "invalid_test")
            aligned = {step["checkpoint"]: step for step in baseline["steps"]}
            for step in run["steps"]:
                original = aligned[step["checkpoint"]]
                require(original["expected"] == step["expected"])
                fields = differences(original["observed"], step["observed"])
                if fields:
                    run["first_difference"] = {"checkpoint": step["checkpoint"], "fields": fields,
                                               "expected": original["observed"], "observed": step["observed"]}
                    break
        first = runs["candidate"].get("first_difference")
        if "repeat" in runs:
            require(first == runs["repeat"].get("first_difference"), "inconsistent_reproduction")
        if first:
            report.update(verdict="regression", cause="application_defect", first_difference=first,
                          reproduced="repeat" in runs,
                          matches_seed=seed_matches(case, first))
        else:
            report.update(verdict="passed", cause=None, matches_seed=False)
    except InvalidTrial as error:
        report.update(cause=str(error), blocked_at=role)
    except (OSError, ValueError, TypeError, KeyError, IndexError, EvidenceError, ParseError):
        report.update(cause="missing_evidence", blocked_at=role)
    if report.get("cause") in {"ui_drift", "application_defect"}:
        report["cause_is_hypothesis"] = True
    return report
