"""Read the en-US cart rendered by the pinned Jetsnack sample."""
import re

from .shopping_device import EvidenceError, ShoppingDevice, unique


# Scope substitutions to the pinned sample's quantity stepper.
INCREMENT_LABELS = {"Increase", "Add one", "Increment", "+"}


class JetsnackDevice(ShoppingDevice):
    package = "com.example.jetsnack"
    activity = ".ui.MainActivity"


def cents(text: str) -> int:
    if not re.fullmatch(r"\$\d+\.\d{2}", text):
        raise EvidenceError("Expected a USD price")
    return int(text[1:].replace(".", ""))


def read_cart(nodes):
    """Read each rendered line and its own controls, never the shipping total."""
    items, buttons = {}, {}
    summary = unique(nodes, "Subtotal")
    labels = [n["label"] for n in nodes]
    header = [re.fullmatch(r"Order \((\d+) items?\)", label) for label in labels]
    counts = [int(match[1]) for match in header if match]
    if len(counts) != 1:
        raise EvidenceError("Cart size unavailable")
    # Compose exposes the product title, remove button, price and stepper in order.
    last = 0
    for index, node in enumerate(nodes):
        if node["label"] not in INCREMENT_LABELS:
            continue
        row = nodes[last:index + 1]
        last = index + 1
        remove = unique(row, "Remove item")
        title_pos = row.index(remove) - 1
        if title_pos < 0:
            raise EvidenceError("Product name unavailable")
        name = row[title_pos]["label"]
        prices = [n["label"] for n in row if n["label"].startswith("$")]
        quantities = [n["label"] for n in row if n["label"].isdigit()]
        if len(prices) != 1 or len(quantities) != 1 or name in items:
            raise EvidenceError("Incomplete or ambiguous cart row")
        if node["label"] != "Increase":
            if not node.get("actionable") or [n["label"] for n in row[-4:-1]] != ["Qty", "Decrease", quantities[0]]:
                raise EvidenceError("Unverified quantity control")
            minus, count = row[-3:-1]
            if not (minus["x"] < count["x"] < node["x"] and abs(count["y"] - node["y"]) <= 12):
                raise EvidenceError("Quantity control outside the stepper")
        items[name] = {"quantity": int(quantities[0]), "unit_cents": cents(prices[0])}
        buttons[name] = {"Increase": node, "Remove item": remove}
    if len(items) != counts[0]:
        raise EvidenceError("Not all cart rows are visible")
    offset = nodes.index(summary) + 1
    if offset >= len(nodes):
        raise EvidenceError("Missing subtotal")
    return {"items": items, "subtotal_cents": cents(nodes[offset]["label"])}, buttons
