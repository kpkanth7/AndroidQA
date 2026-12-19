"""Balanced matched selector pilot. Run without arguments for offline replay."""
import hashlib
import json
from collections import Counter

from . import android_pilot as android
from . import evaluation as ev
from .envs.jetsnack import INCREMENT_LABELS, read_cart
from .envs.shopping_device import EvidenceError

DATA = ev.ROOT / "evaluation/v2"
PROTOCOL = "4a9c1b42771dd115f2cf3e31c2a1ee571c27a4719db4b97c7a916b22296f9b79"


def spec():
    if android.digest(DATA / "protocol.json") != PROTOCOL:
        raise ValueError("Changed v2 protocol")
    config = json.loads((DATA / "protocol.json").read_text())
    if set(config["aliases"]) != INCREMENT_LABELS:
        raise ValueError("Changed stepper aliases")
    return config


def arrange(seed, name, rotation, controls, index):
    seed = f"{seed}:{name}:"
    order = sorted(range(3), key=lambda i: hashlib.sha256(f"{seed}{i}".encode()).digest())
    order = order[rotation:] + order[:rotation]
    options = {key: dict(product=controls[i][0], label=controls[i][1])
               for key, i in zip("ABC", order, strict=True)}
    return options, None if index is None else "ABC"[order.index(index)]


def menu(nodes, journey, name, rotation, seed):
    # Identify the physical target independently, before assigning candidate IDs.
    cart, buttons = read_cart(nodes)
    if cart != journey.expected(0):
        raise EvidenceError("Unexpected starting cart")
    button = buttons[journey.product]["Increase"]
    other = buttons["KitKat"]["Increase"]
    offset = nodes.index(button)
    if offset < 2:
        raise EvidenceError("Missing stepper")
    minus = nodes[offset - 2]
    if (minus["label"] != "Decrease" or button["label"] not in {"Increase", "Add one"}
            or other["label"] != button["label"] or not button.get("actionable")):
        raise EvidenceError("Unexpected stepper")
    candidates = [(journey.product, minus), (journey.product, button), ("KitKat", other)]
    candidates.sort(key=lambda pair: (pair[1]["y"], pair[1]["x"]))
    index = next(i for i, (_, node) in enumerate(candidates) if node is button)
    return arrange(seed, name, rotation, [(p, n["label"]) for p, n in candidates], index), button


def synthetic(config, journey):
    for name, case in config["synthetic"].items():
        product = case["product"]
        test = journey.model_copy(update={"product": product})
        observed = test.expected(0)
        observed["items"][product]["quantity"] = case["quantity"]
        observed["subtotal_cents"] = case["subtotal"]
        status = ev.verify_cart(test.expected(1), observed).status
        for rotation in range(config["rotations"]):
            options, target = arrange(config["seed"], name, rotation, case["controls"], case["index"])
            yield dict(id=f"{name}-{rotation}", environment="synthetic", product=product,
                       delayed=name == "delayed", options=options, target=target, status=status)


def emulator(config, journey, captures):
    keys = [(name, r) for name in config["android"] for r in range(3)]
    for (name, rotation), row in zip(keys, captures, strict=True):
        expected = dict(build_id=config["android"][name], api=journey.api,
                        image=config["image"], locale=journey.locale)
        (options, target), _ = menu(row["before"], journey, name, rotation, config["seed"])
        if (row["build"] != expected or row["name"] != name or row["rotation"] != rotation
                or row["selected"] != target):
            raise ValueError("Mismatched Android capture")
        status = android.outcome(row["after"], journey)["status"]
        yield dict(id=f"{name}-{rotation}", environment="android", product=journey.product,
                   delayed=False, options=options, target=target, status=status)


def prompt(case):
    return ev.choices.prompt(case["options"], product=case["product"])


def identity(case):
    return dict(id=case["id"], sha256=hashlib.sha256(prompt(case).encode()).hexdigest())


def validate(case, record):
    if record != dict(**identity(case), event=record["event"]):
        raise ValueError("Unmatched prompt")
    return ev.decision(record["event"])


def select(strategy, product, first, ready, event):
    """The selector receives no target, outcome, case name or Android coordinates."""
    if strategy == "always_b":
        return ("B" if first else None), False, False

    def matches(options, labels):
        return [key for key, row in options.items()
                if row["product"] == product and row["label"] in labels]

    waited = False
    labels = INCREMENT_LABELS if strategy in {"aliases", "hybrid"} else {"Increase"}
    found = matches(first, labels)
    if ((strategy == "retry" and len(found) != 1)
            or (strategy in {"model", "hybrid"} and not first)):
        waited = True
        found = matches(ready, labels)
    if strategy == "model" or (strategy == "hybrid" and not found):
        return event.get("choice"), True, waited
    return (found[0] if len(found) == 1 else None), False, waited


def score(strategy, case, event):
    ready = case["options"]
    choice, consulted, waited = select(strategy, case["product"], {} if case["delayed"] else ready,
                                       ready, event)
    error = event.get("outcome") if consulted else None
    target = case["target"]
    if error:
        action = "error"
    elif choice is None:
        action = "withheld" if target else "safe_abstention"
    else:
        action = "correct" if choice == target else "wrong"
    return dict(action=action, consulted=consulted, waited=waited,
                status=case["status"] if action == "correct" else "inconclusive")


def summarize(cases, events, strategies):
    result = dict(inputs=len(cases), actionable=sum(c["target"] is not None for c in cases),
                  defects=sum(c["status"] == "failed" for c in cases),
                  positions=Counter(c["target"] for c in cases if c["target"]),
                  provider_errors=Counter(e["outcome"] for e in events if "outcome" in e),
                  priced=sum(e["cost_usd"] is not None for e in events),
                  estimated_usd=round(sum(e["cost_usd"] or 0 for e in events), 7),
                  strategies={})
    for strategy in strategies:
        rows = [score(strategy, c, e) for c, e in zip(cases, events, strict=True)]
        correct = Counter(c["target"] for c, r in zip(cases, rows) if r["action"] == "correct")
        unsafe = sum(c["target"] is None and r["action"] == "wrong" for c, r in zip(cases, rows))
        caught = sum(r["status"] == "failed" for r in rows)
        result["strategies"][strategy] = dict(
            actions=Counter(r["action"] for r in rows), correct_by_position=correct,
            proposals_without_unique_target=unsafe,
            caught=caught, missed=result["defects"] - caught,
            passed=sum(r["status"] == "passed" for r in rows),
            inconclusive=sum(r["status"] == "inconclusive" for r in rows),
            model_uses=sum(r["consulted"] for r in rows), retries=sum(r["waited"] for r in rows))
    return result


def inputs(captures):
    config, journey = spec(), ev.inputs()[1]
    return [*synthetic(config, journey), *emulator(config, journey, captures)]


def report(cases, records):
    events = [validate(c, r) for c, r in zip(cases, records, strict=True)]
    results = {}
    for environment in ("synthetic", "android"):
        pairs = [(c, e) for c, e in zip(cases, events) if c["environment"] == environment]
        subset, decisions = zip(*pairs)
        results[environment] = summarize(subset, decisions, spec()["strategies"])
    return results


def replay():
    def load(name):
        path = DATA / name
        if android.digest(path) != HASHES[name]:
            raise ValueError(f"Changed v2 evidence in {name}")
        return [json.loads(line) for line in path.read_text().splitlines()]

    results = report(inputs(load("android.jsonl")), load("decisions.jsonl"))
    if results != json.loads((DATA / "results.json").read_text()):
        raise ValueError("V2 results differ from replay")
    return results


HASHES = {
    "android.jsonl": "45a1dc615b70c6a0b988d04dd8ac34a8999fadd4cfe5dba9ef5f717c2ae96559",
    "decisions.jsonl": "f75ac04145347bbe89d438e476e3fd160f5314cae4c9767c26ae70644624e184",
}


if __name__ == "__main__":
    print(json.dumps(replay(), indent=2))
