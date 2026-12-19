"""Export a separate, pinned Jetsnack checkout for controlled cart tests."""
import argparse
import json
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LAB = ROOT / "artifacts/shopping"
SOURCE = LAB / "compose-samples"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    for variant in ("stale-removal", "stale-quantity", "renamed", "renamed-subtotal", "hidden-subtotal"):
        group.add_argument("--" + variant, dest="variant", action="store_const", const=variant)
    variant = parser.parse_args().variant
    output = LAB / (variant or "seeded")
    revision = json.loads((ROOT / "journeys/jetsnack.json").read_text())["source"]
    path = "Jetsnack/app/src/main/java/com/example/jetsnack/ui/home/cart/Cart.kt"
    original = subprocess.check_output(["git", "show", f"{revision}:{path}"], cwd=SOURCE).decode()
    formula = "subtotal = orderLines.sumOf { it.snack.price * it.count }"
    if variant == "stale-quantity":
        formula = "count = orderLine.count,"
    elif variant == "hidden-subtotal":
        formula = "text = formatPrice(subtotal),"
    if original.count(formula) != 1:
        raise ValueError("Expected exactly one matching cart expression")
    if subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=SOURCE).decode().strip() != revision:
        raise ValueError("Use the pinned source checkout")
    subprocess.run(["git", "diff", "--quiet", revision, "--", "Jetsnack", "LICENSE"], cwd=SOURCE, check=True)
    tracked = subprocess.check_output(["git", "ls-files", "-z", "Jetsnack", "LICENSE"], cwd=SOURCE)
    if output.exists() and any(output.iterdir()):
        raise FileExistsError("Use an empty output directory for the seeded copy")
    for name in tracked.decode().strip("\0").split("\0"):
        dest = output / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(SOURCE / name, dest)
    # Bill at most two Gingerbread units. Other products and the initial total stay correct.
    mutated = 'subtotal = orderLines.sumOf { it.snack.price * (if (it.snack.name == "Gingerbread") minOf(it.count, 2) else it.count) }'
    if variant == "stale-quantity":
        mutated = "count = remember { orderLine.count },"
    elif variant == "stale-removal":
        # Cache the original subtotal even when the order lines change.
        mutated = "subtotal = remember { orderLines.sumOf { it.snack.price * it.count } }"
    elif variant == "hidden-subtotal":
        mutated = 'text = if (orderLinesChanged) "Unavailable" else formatPrice(subtotal),'
        # Hide the subtotal only after a quantity change, leaving the initial cart verifiable.
        original = original.replace("subtotal = orderLines.sumOf", 'orderLinesChanged = orderLines.any { it.snack.name == "Gingerbread" && it.count > 2 }, subtotal = orderLines.sumOf')
        original = original.replace("fun SummaryItem(subtotal:", "fun SummaryItem(orderLinesChanged: Boolean = false, subtotal:")
    elif variant in {"renamed", "renamed-subtotal"}:
        strings = output / "Jetsnack/app/src/main/res/values/strings.xml"
        label = '<string name="label_increase">Increase</string>'
        xml = strings.read_text()
        if xml.count(label) != 1:
            raise ValueError("Expected one Increase label")
        strings.write_text(xml.replace(label, label.replace("Increase", "Add one")))
        if variant == "renamed":
            mutated = formula
    (output / path).write_text(original.replace(formula, mutated))
    print(output / "Jetsnack")


if __name__ == "__main__":
    main()
