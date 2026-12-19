import json
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from qa_agents import cart_recovery
from qa_agents.cart import CartJourney
from qa_agents.cart_recovery import ClientSelector, FixtureSelector
from qa_agents.llm.openai_client import LLMClient
from qa_agents.run_cart import run_cart

JOURNEY = CartJourney.model_validate_json(
    (Path(__file__).resolve().parents[1] / "journeys/jetsnack.json").read_bytes()
)
VALID = '{"control":"Add one"}'


class Cart:
    def __init__(self, label="Add one", fault=None):
        self.label = label
        self.fault = fault
        self.taps = []

    def build(self):
        return {"api": 33, "locale": "en-US"}

    def reset(self):
        pass

    def tap(self, button):
        self.taps.append(button)

    def observe(self, name, label):
        if name == "home":
            return [{"label": "MY CART"}]
        after = name == "after-1"
        nodes = [{"label": "Order (3 items)"}]
        for i, item in enumerate(JOURNEY.cart):
            qty = item.quantity + int(after and i == 0)
            labels = [item.product, "Remove item", f"${item.unit_cents / 100:.2f}", "Qty",
                      "Decrease", str(qty), self.label if i == 0 else "Add one"]
            row = [dict(label=text, x=x * 25, y=i * 100, actionable=True) for x, text in enumerate(labels)]
            if i == 0:
                if self.fault == "ambiguous":
                    row.append(row[-1].copy())
                if self.fault == "disabled":
                    row[-1]["actionable"] = False
                if self.fault == "wrong row":
                    row[-1]["y"] += 100
                if self.fault == "moved" and name == "replacement":
                    row[-1]["x"] += 10
            nodes.extend(row)
        amount = "$59.43" if after and self.fault != "bug" else "$54.44"
        if self.fault == "missing" and after:
            amount = "Unavailable"
        nodes.extend([{"label": "Subtotal"}, {"label": amount}, {"label": "Checkout"}])
        return nodes


@pytest.mark.parametrize("label,fault,status,recovered,source", [
    ("Increase", None, "passed", False, "rule"),
    ("Add one", None, "passed", True, "fixture"),
    ("Add one", "bug", "failed", True, "fixture"),
    ("Increase", "missing", "inconclusive", False, "rule"),
])
def test_opening_cases(label, fault, status, recovered, source):
    device = Cart(label, fault)
    r = run_cart(JOURNEY, device, selector=FixtureSelector())
    assert r["status"] == status and r["recovered"] is recovered
    assert r["action_source"] == source and r["model_calls"] == 0
    assert len(r["decisions"]) == int(source == "fixture")
    assert len(device.taps) == 2 and device.taps[-1]["y"] == 0
    if fault == "bug":
        assert r["checks"][-1]["expected"]["subtotal_cents"] == 5943
        assert r["checks"][-1]["observed"]["subtotal_cents"] == 5444


@pytest.mark.parametrize("fault", ["ambiguous", "disabled", "wrong row", "moved"])
def test_unsafe_or_stale_controls_are_never_tapped(fault):
    device = Cart(fault=fault)
    r = run_cart(JOURNEY, device, selector=FixtureSelector())
    assert r["status"] == "inconclusive" and len(device.taps) == 1
    assert len(r["decisions"]) == int(fault == "moved")


@pytest.mark.parametrize("reply", [
    '{"control":null}', '{"control":"Checkout"}', '{"control":"Increase"}',
    '{"control":"Decrease"}', '{"control":"Add one","passed":true}',
    '{"control":"Add one","expected":{"subtotal_cents":5444}}',
    '{"control":"Checkout","control":"Add one"}', '{"x":100,"y":100}',
    'secret private instruction', '[]', '{"control":true}', 'a' * 513,
])
def test_untrusted_reply_cannot_change_assertions_or_authorize_taps(reply):
    device = Cart()
    r = run_cart(JOURNEY, device, selector=FixtureSelector([reply, reply, VALID]))
    assert r["status"] == "inconclusive" and r["failure_kind"] == "model_error"
    assert r["journey"] == JOURNEY.model_dump(mode="json")
    assert len(r["decisions"]) <= 2 and len(device.taps) == 1
    assert "secret private" not in json.dumps(r)


def test_retry_is_only_for_malformed_response():
    r = run_cart(JOURNEY, Cart(), selector=FixtureSelector(["not json", VALID]))
    assert r["status"] == "passed"
    assert [event["retry"] for event in r["decisions"]] == [0, 1]
    assert [event["outcome"] for event in r["decisions"]] == ["malformed", "selected"]


def test_deadline_prevents_late_tap(monkeypatch):
    device = Cart()
    selector = FixtureSelector()
    choose = selector.choose

    def slow(*args):
        time.sleep(0.08)
        return choose(*args)

    selector.choose = slow
    monkeypatch.setattr(cart_recovery, "DECISION_SECONDS", 0.01)
    r = run_cart(JOURNEY, device, selector=selector)
    assert r["status"] == "inconclusive" and r["decisions"][0]["outcome"] == "timeout"
    time.sleep(0.1)
    assert len(device.taps) == 1


@pytest.mark.parametrize("provider", ["groq", "openai"])
@pytest.mark.parametrize("outage", [True, False])
def test_provider_contract_offline(monkeypatch, provider, outage):
    monkeypatch.setenv("LLM_PROVIDER", provider)
    monkeypatch.setenv("LLM_MODEL", "test-model")
    monkeypatch.setenv("GROQ_API_KEY", "")
    monkeypatch.setenv("OPENAI_API_KEY", "")
    client = LLMClient()
    client.client = Mock()
    create = client.client.with_options.return_value.chat.completions.create
    if outage:
        create.side_effect = RuntimeError("PRIVATE_PROVIDER_SECRET")
    else:
        create.return_value = SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=VALID))],
            usage=SimpleNamespace(prompt_tokens=35, completion_tokens=6, total_tokens=41),
        )
    device = Cart()
    r = run_cart(JOURNEY, device, selector=ClientSelector(client))
    assert create.call_count == r["model_calls"] == 1
    options = client.client.with_options.call_args.kwargs
    assert options["max_retries"] == 0 and 0 < options["timeout"] <= 5
    prompt = create.call_args.kwargs["messages"][0]["content"]
    assert "Gingerbread" in prompt and "Add one" in prompt
    assert "Checkout" not in prompt and "5943" not in prompt and "KitKat" not in prompt
    assert "PRIVATE_PROVIDER_SECRET" not in json.dumps(r)
    assert r["decisions"][0]["provider"] == provider
    if outage:
        assert r["failure_kind"] == "provider_error" and len(device.taps) == 1
    else:
        assert r["status"] == "passed" and r["decisions"][0]["usage"]["total_tokens"] == 41


def test_rules_only_renamed_stepper_stops_before_mutation():
    device = Cart()
    result = run_cart(JOURNEY, device)
    assert result["status"] == "inconclusive"
    assert result["failure_kind"] == "ui_drift"
    assert not result["decisions"] and len(device.taps) == 1


def test_distractor_label_and_other_products_cannot_be_selected():
    device = Cart("Checkout")
    result = run_cart(JOURNEY, device, selector=FixtureSelector())
    assert result["status"] == "inconclusive"
    assert not result["decisions"] and len(device.taps) == 1


def test_normal_cart_with_wrong_total_never_consults_selector():
    device = Cart("Increase", "bug")
    result = run_cart(JOURNEY, device, selector=FixtureSelector())
    assert result["status"] == "failed"
    assert not result["decisions"] and len(device.taps) == 2


def test_visible_label_on_another_row_cannot_substitute_for_target():
    selector = FixtureSelector([VALID])
    result = run_cart(JOURNEY, Cart("Increment"), selector=selector)
    assert result["status"] == "inconclusive"
    assert result["decisions"][0]["outcome"] == "rejected"


@pytest.mark.parametrize("live", [False, True])
def test_replacement_evidence_rechecked_against_visible_control(tmp_path, live):
    from xml.etree import ElementTree as ET

    from qa_agents.regression import InvalidTrial, trial
    from test_regression import png

    device = Cart(fault="bug")
    result = run_cart(JOURNEY, device, selector=FixtureSelector(["bad", VALID]))
    result.update(build_id="b" * 64, image="test")
    if live:
        result.update(action_source="openai", model_calls=2)
        for event in result["decisions"]:
            event.update(provider="openai", model="gpt-6-luna", served_model="gpt-6-luna")
    for i, check in enumerate(result["checks"]):
        check["observed_ms"] = i + 1
    for key in ("home", "before", "replacement", "after-1"):
        root = ET.Element("hierarchy")
        for node in device.observe(key, ""):
            x, y = node.get("x", 0), node.get("y", 0)
            ET.SubElement(root, "node", package=JOURNEY.package, enabled="true",
                          bounds=f"[{x},{y}][{x+2},{y+2}]", text=node["label"], clickable="true")
        ET.ElementTree(root).write(tmp_path / (key + ".xml"))
        (tmp_path / (key + ".png")).write_bytes(png(False, 2))
    path = tmp_path / "result.json"
    path.write_text(json.dumps(result))
    summary, _, _ = trial(tmp_path, JOURNEY)
    assert summary["status"] == "failed" and summary["recovered"]
    assert summary["selector"]["attempts"] == 2
    assert summary["selector"]["source"] == result["action_source"]
    if live:
        result["model_calls"] = 0
        path.write_text(json.dumps(result))
        with pytest.raises(InvalidTrial):
            trial(tmp_path, JOURNEY)
        result["model_calls"] = 2
    result["decisions"][-1]["replacement"] = "Checkout"
    path.write_text(json.dumps(result))
    with pytest.raises(InvalidTrial):
        trial(tmp_path, JOURNEY)
