import hashlib
import json

import pytest

from qa_agents.demo import ASSETS, ASSET_TYPES
from qa_agents.selector_benchmark import evaluate, examples, replay


@pytest.mark.parametrize("case,subtotal", [("healthy", 5943), ("defect", 5444)])
def test_public_cart_capture(case, subtotal):
    filename = f"cart-{case}.json"
    assert filename in ASSET_TYPES
    text = (ASSETS / filename).read_text()
    assert all(word not in text for word in ("/Users/", "private-selector", "api_key", "Delivery to", "sk-"))
    trace = json.loads(text)
    assert trace["verdict"] == ("regression" if case == "defect" else "passed")
    for role, run in trace["runs"].items():
        target = 5943 if role == "baseline" else subtotal
        assert run["steps"][-1]["observed"]["subtotal_cents"] == target
        assert run["steps"][-1]["observed"]["items"]["Gingerbread"]["quantity"] == 3
        if role == "repeat":
            assert run["build_id"] == trace["runs"]["candidate"]["build_id"]
            continue
        for key, frame in run["frames"].items():
            assert ASSET_TYPES[frame["image"]] == "image/png"
            data = (ASSETS / frame["image"]).read_bytes()
            assert hashlib.sha256(data).hexdigest() == run["evidence"][key]["png_sha256"]
            labels = [node["label"] for node in frame["nodes"]]
            assert labels[-1] == f"${(target if key == 'after-1' else 5444) / 100:.2f}"
            assert labels[7] == ("Increase" if role == "baseline" else "Add one")


def test_public_choices_match_frozen_replay():
    from pathlib import Path

    rows = evaluate()
    replay(rows, Path(__file__).parent / "fixtures/cart-choice-v1.jsonl")
    for row, (_, options, _) in zip(rows, examples(), strict=True):
        row["options"] = options
    assert rows == json.loads((ASSETS / "choices.json").read_text())


def test_strategy_asset_matches_verified_pilot():
    from scripts.export_strategy_results import public_results

    asset = "strategies.json"
    assert asset in ASSET_TYPES
    text = (ASSETS / asset).read_text()
    assert json.loads(text) == public_results()
    assert not any(field in text for field in ("at_utc", "usage", "sha256", "cost_usd", "build_id"))


def test_public_strategy_takeaways_still_match_recordings():
    """Revisit the highlighted tie and safe-skip copy when the experiment changes."""
    data = json.loads((ASSETS / "strategies.json").read_text())
    android = data["android"]
    strategies = android["strategies"]
    assert strategies["aliases"] == strategies["hybrid"]
    assert strategies["hybrid"]["model_uses"] == 0
    assert strategies["hybrid"]["actions"]["correct"] == android["inputs"]
    assert android["defects"] == data["rotations"]

    scripted = data["synthetic"]
    hybrid = scripted["strategies"]["hybrid"]
    assert hybrid["actions"]["safe_abstention"] == scripted["inputs"] - scripted["actionable"]
    assert hybrid["caught"] == scripted["defects"]
    for example in data["examples"]:
        assert sum(option["product"] == example["product"] for option in example["options"].values()) == 2
        assert example["choice"] in example["options"]
