import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from qa_agents.cart import CartJourney, verify_cart

FIXTURE = Path(__file__).resolve().parents[1] / "journeys/jetsnack.json"


@pytest.fixture
def journey():
    return CartJourney.model_validate_json(FIXTURE.read_bytes())


def test_pinned_cart(journey):
    assert journey.expected(False)["subtotal_cents"] == 5444
    assert journey.expected(True)["subtotal_cents"] == 5943
    with pytest.raises(ValidationError):
        journey.cart[0].quantity = 9


@pytest.mark.parametrize("invalid", [
    {"action": "Checkout"}, {"product": "Unknown"}, {"max_retries": 1},
    {"cart": []}, {"expected_subtotal": 9999}, {"package": "another.app"},
])
def test_reject_unexpected_fixture_values(invalid):
    with pytest.raises(ValidationError):
        CartJourney.model_validate_json(json.dumps({**json.loads(FIXTURE.read_text()), **invalid}))


def test_distinguish_missing_evidence_from_subtotal_regression(journey):
    expected = journey.expected(True)
    assert verify_cart(expected, {}).status == "inconclusive"
    wrong = {**expected, "subtotal_cents": 5444}
    assert verify_cart(expected, wrong, initial=True).status == "inconclusive"
    failure = verify_cart(expected, wrong)
    assert failure.status == "failed"
    assert "expected 5943, observed 5444" in failure.reason
    assert not failure.need_replan
    assert verify_cart(expected, expected).passed


def test_correct_total_cannot_hide_wrong_item(journey):
    observed = journey.expected(True)
    observed["items"]["Donut"] = observed["items"].pop("Gingerbread")
    assert verify_cart(journey.expected(True), observed).status == "failed"


def test_removal_recalculates_subtotal(journey):
    removal = CartJourney.model_validate_json(journey.model_dump_json().replace("Increase", "Remove item"))
    after = removal.expected(True)
    assert "Gingerbread" not in after["items"]
    assert after["subtotal_cents"] == 4446


def test_incomplete_cart_never_taps_a_product(journey):
    from qa_agents.run_cart import run_cart

    class Device:
        taps = []

        def build(self):
            return {"api": 33, "locale": "en-US"}

        def reset(self):
            pass

        def observe(self, name, label):
            return [{"label": label}]

        def tap(self, node):
            self.taps.append(node["label"])

    device = Device()
    assert run_cart(journey, device)["status"] == "inconclusive"
    assert device.taps == ["MY CART"]


def test_recovery_only_retries_a_confirmed_rejection():
    from qa_agents.run_cart import run_cart

    journey = CartJourney.model_validate_json((FIXTURE.parent / "jetsnack-recovery.json").read_bytes())

    class Device:
        changes = 0
        show_error = True

        def build(self):
            return {"api": 33, "locale": "en-US"}

        def reset(self):
            pass

        def tap(self, node):
            if node["label"] != "MY CART":
                assert node["label"] == "Increase"
                self.changes += 1

        def observe(self, name, label):
            if label == "MY CART":
                return [{"label": label}]
            count = self.changes - int(self.changes >= 5)
            labels = ["Order (3 items)", "Gingerbread", "Remove item", "$4.99", str(2 + count), "Increase",
                      "Ice Cream Sandwich", "Remove item", "$12.99", "3", "Increase",
                      "KitKat", "Remove item", "$5.49", "1", "Increase",
                      "Subtotal", f"${(5444 + count * 499) / 100:.2f}"]
            if self.show_error and self.changes == 5:
                labels.append("There was an error and the quantity couldn't be increased. Please try again.")
            return [{"label": text} for text in labels]

    device = Device()
    result = run_cart(journey, device)
    assert result["recovered"] and result["status"] == "passed"
    assert device.changes == 6
    assert result["checks"][-1]["observed"]["subtotal_cents"] == 7939
    device = Device()
    device.show_error = False
    assert run_cart(journey, device)["status"] == "failed"
    assert device.changes == 5
