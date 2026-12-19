from pathlib import Path

import pytest

from qa_agents.envs.shopping_device import EvidenceError, controls
from qa_agents.run_vintage import VintageJourney, check_cart, run_vintage

JOURNEY = VintageJourney.model_validate_json(
    (Path(__file__).resolve().parents[1] / "journeys/vintagex.json").read_bytes()
)


def nodes(*labels):
    return [{"label": label} for label in labels]


def test_ignore_foreign_controls_and_mask_fields():
    xml = """<hierarchy>
    <node package="other" enabled="true" text="Total" bounds="[0,0][10,10]"/>
    <node package="sample" enabled="true" class="android.widget.EditText"
          text="private" bounds="[0,0][10,10]"/>
    </hierarchy>"""
    assert controls(xml, "sample") == [{"label": "EditText", "x": 5, "y": 5}]


@pytest.mark.parametrize("labels", [
    ["Cart"], ["Total", "$ 15,990"], ["1", "Total"], ["1", "2", "Total", "$ 15,990"]
])
def test_incomplete_or_ambiguous_cart(labels):
    with pytest.raises(EvidenceError):
        check_cart(nodes(*labels), JOURNEY)


class Sample:
    def __init__(self, fault=None):
        self.fault = fault
        self.rotations = []
        self.starts = 0
        self.taps = []

    def build(self):
        return {"api": 33, "locale": "en-US"}

    def reset(self):
        self.starts += 1

    def open_cart(self):
        pass

    def observe(self, name, label):
        if name == "empty":
            return nodes(label, "Home")
        if name == "catalog":
            return nodes("EditText", JOURNEY.unrelated_product, JOURNEY.product)
        if name == "search":
            return nodes(JOURNEY.product, JOURNEY.unrelated_product) if self.fault == name else nodes(JOURNEY.product)
        if name == "details":
            return nodes(label, JOURNEY.product, "$ 15,990")
        if self.fault == "missing" and name == "landscape":
            return nodes("Cart")
        if self.fault == name:
            return nodes("Cart", "Your cart is empty")
        return nodes("Cart", JOURNEY.product, "$ 15,990", "1", "Total", "$ 15,990")

    def tap(self, node):
        self.taps.append(node["label"])

    def type_into(self, field, value):
        assert value == JOURNEY.query

    def rotate(self, position):
        self.rotations.append(position)

    def shell(self, *args):
        return "free"


@pytest.mark.parametrize("fault,status", [
    (None, "passed"), ("added", "failed"), ("landscape", "failed"),
    ("relaunched", "failed"), ("missing", "inconclusive"), ("search", "inconclusive"),
])
def test_cart_survival(fault, status):
    device = Sample(fault)
    result = run_vintage(JOURNEY, device)
    assert result["status"] == status
    if fault == "search":
        assert device.taps == ["Home"]
    elif fault != "added":
        assert device.rotations == [1, 0]
    if fault in (None, "relaunched"):
        assert device.starts == 2


def test_clipped_stepper_only_allowed_in_landscape():
    cart = nodes("Cart", JOURNEY.product, "$ 15,990", "Total", "$ 15,990")
    assert check_cart(cart, JOURNEY, landscape=True) == {"product": JOURNEY.product, "total": "$ 15,990"}
    with pytest.raises(EvidenceError):
        check_cart(cart, JOURNEY)


def test_empty_cart_does_not_invent_a_displayed_price():
    assert check_cart(nodes("Cart", "Your cart is empty"), JOURNEY) == {
        "product": None, "quantity": 0, "total": None,
    }
    with pytest.raises(EvidenceError):
        check_cart(nodes("Your cart is empty", "Total"), JOURNEY)


def test_wrong_item_with_matching_price():
    cart = nodes("Cart", "HAND WATCH OLD", "$ 15,990", "1", "Total", "$ 15,990")
    assert check_cart(cart, JOURNEY)["product"] == "HAND WATCH OLD"


def test_lost_cart_first_diverges_at_restart():
    good = run_vintage(JOURNEY, Sample())
    bad = run_vintage(JOURNEY, Sample("relaunched"))
    assert good["status"] == "passed"
    assert bad["status"] == "failed"
    assert good["checks"][:-1] == bad["checks"][:-1]
    assert bad["checks"][-1]["checkpoint"] == "relaunched"
    assert bad["checks"][-1]["observed"]["quantity"] == 0
