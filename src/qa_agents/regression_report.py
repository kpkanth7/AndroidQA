"""Generate local shopping regression reports or collect fresh emulator evidence."""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from .regression import compare
from .run_builds import CASES, LAB, ROLES, ROOT, collect

TITLES = {
    "lost-cart": "Saved cart disappears after restart",
    "premature-confirmation": "Cart shows an order confirmation before checkout",
    "wrong-product": "Cart contains a watch after adding a camera",
    "stale-quantity": "Quantity stays at two after an increase",
    "renamed-subtotal": "Subtotal stays unchanged after recovering the renamed quantity control",
    "subtotal": "Subtotal omits the third Gingerbread",
    "removal": "Subtotal still charges for removed Gingerbread",
    "catalog": "Catalog stays empty after a successful retry",
}
HYPOTHESES = {
    "lost-cart": "Check whether the signed-in session restores the saved cart after a process restart.",
    "premature-confirmation": "Check whether the cart heading uses item presence as a signal for order completion.",
    "wrong-product": "Compare the selected product ID with the ID written to the cart.",
    "stale-quantity": "Check whether the quantity control still displays its initial state.",
    "renamed-subtotal": "Check whether the subtotal uses the new quantity. The replacement tap changed the count.",
    "subtotal": "Check whether the subtotal calculation uses the updated quantity.",
    "removal": "Check whether removing a line invalidates the cached subtotal.",
    "catalog": "Check whether the retry replaces the empty state with the response data.",
}
STEPS = {
    "vintagex": ["Start with an empty cart and a fictional account.",
                 "Search for Polaroid, open the camera, then tap Add to cart.",
                 "Open Cart without proceeding to checkout.",
                 "Rotate to landscape, return to portrait, force stop the app and reopen Cart."],
    "jetsnack": ["Relaunch Jetsnack and open My Cart.", "Increase Gingerbread from two to three."],
    "jetsnack-remove": ["Relaunch Jetsnack and open My Cart.", "Remove Gingerbread."],
    "catalog": ["Load the local catalog with a truncated first response.",
                "Tap Retry catalog once and serve the complete list of product IDs."],
}


def command(name):
    reset = "" if CASES[name].fixture.startswith("jetsnack") else " --reset-vintagex"
    return f'python -m qa_agents.regression_report {name} --serial "$ANDROID_SERIAL"{reset}'


def describe(values):
    def dollars(cents):
        if cents is None:
            return "no total displayed"
        return f"${cents // 100:,}.{cents % 100:02d}"

    if "items" in values:
        rows = [f"{row['quantity']} × {name}" for name, row in values["items"].items()]
        return ", ".join(rows) + " — subtotal " + dollars(values["subtotal_cents"])
    if "products" in values:
        return ", ".join(values["products"]) or "Empty catalog"
    if "total_cents" in values:
        if not values["product"]:
            return "Empty cart. No total displayed."
        product = values["product"]
        quantity = f" × {values['quantity']}" if "quantity" in values else ""
        confirmation = "Order confirmed" if values["order_confirmed"] else "No order confirmation"
        return f"{product}{quantity} — {dollars(values['total_cents'])}. {confirmation}."
    return values.get("product", "Retry available")


def markdown(report, issue=False):
    name = report["case"]
    case = CASES[name]
    first = report.get("first_difference")
    title = TITLES[name] if report.get("matches_seed") else f"Shopping comparison for {name}"
    lines = [f"# {title}", "", f"Controlled Android test · `{name}` · API {report.get('api', 'unknown')} · {report.get('locale', 'unknown')}", "",
             "This case targets a deliberately seeded defect.", "",
             f"**Verdict** — {report['verdict']} · {report.get('mode', 'saved')} evidence", ""]
    if case.fixture_recovery:
        selector = report["runs"].get("candidate", {}).get("selector", {})
        if selector.get("source") == "openai":
            lines += [f"Recorded live selection with OpenAI `{selector['model']}`. "
                      "The reproduction command uses an offline fixture for the same action.", ""]
        elif selector.get("source") == "fixture":
            lines += ["Selector recovery uses an offline response fixture. No live model participates.", ""]
        for role, run in report["runs"].items():
            if "selector" in run:
                lines.append(f"- {role} · Increase → Add one · quantity verified — {run['recovered']}")
        lines.append("")
    if first:
        count = "2 of 2" if report["reproduced"] else "1 of 1, repeat pending"
        lines += [f"**First difference** — `{first['checkpoint']}` · {count} candidate trials",
                  "", "| Expected and verified on baseline | Observed on candidate |",
                  "| --- | --- |", f"| {describe(first['expected'])} | {describe(first['observed'])} |", "",
                  "**Changed fields** — " + ", ".join(first["fields"]), ""]
        if report["matches_seed"]:
            lines += ["**Investigation hypothesis** — " + HYPOTHESES[name], ""]
        else:
            lines += ["The observed difference does not match the expected seed. Investigate separately.", ""]
    elif report.get("blocked_at"):
        label = "Possible cause" if report.get("cause_is_hypothesis") else "Reason"
        lines += [f"Comparison blocked at {report['blocked_at']}. {label} — `{report['cause']}`.", ""]
    lines += ["## Reproduction", ""]
    steps = STEPS[case.fixture]
    if first and first["checkpoint"] == "added":
        steps = steps[:3]
    lines += [f"{i}. {step}" for i, step in enumerate(steps, 1)]
    lines += ["", "Build the pinned samples as documented in the README. Set `ANDROID_SERIAL` to a dedicated",
              "disposable API 33 emulator."]
    if not case.fixture.startswith("jetsnack"):
        lines.append("The VintageX reset flag erases that sample's app data before each trial.")
    lines += ["", "```bash", report["reproduce"], "```", "", "## Evidence", "",
              "| Run | Verdict | Recovered | APK SHA-256 |", "| --- | --- | --- | --- |"]
    for role, run in report["runs"].items():
        lines.append(f"| {role} | {run['status']} | {run['recovered']} | `{run['build_id']}` |")
    if not issue:
        if first and report.get("local_capture"):
            lines += ["", "### Local device evidence", ""]
            for role, run in report["runs"].items():
                frame = next(step["frame"] for step in run["steps"] if step["checkpoint"] == first["checkpoint"])
                path = f"../../../artifacts/shopping/{report['local_capture']}/{role}/{frame}"
                lines.append(f"- {role} · [Screenshot]({path}.png) · [Hierarchy]({path}.xml)")
        lines += ["", "## Checkpoints", "", "| Run | Checkpoint | Expected | Observed |",
                  "| --- | --- | --- | --- |"]
        for role, run in report["runs"].items():
            for step in run["steps"]:
                lines.append(f"| {role} | {step['checkpoint']} | {describe(step['expected'])} | {describe(step['observed'])} |")
        lines += ["", "See [trace.json](trace.json) for integer cents, frame names and evidence hashes."]
    lines += ["", "Raw device screenshots and hierarchies remain local. Review them for private information before attaching."]
    return "\n".join(lines) + "\n"


def export(report, directory):
    directory.mkdir(parents=True, exist_ok=False)
    report["reproduce"] = command(report["case"])
    (directory / "trace.json").write_text(json.dumps(report, indent=2) + "\n")
    (directory / "report.md").write_text(markdown(report))
    if report["reproduced"]:
        (directory / "issue.md").write_text(markdown(report, issue=True))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=CASES)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--saved", nargs="+", type=Path, help="Baseline, candidate, optional independent repeat")
    mode.add_argument("--serial", help="Install and run on a disposable emulator")
    parser.add_argument("--adb", default="adb")
    parser.add_argument("--reset-vintagex", action="store_true", help="Clear only the test app between fresh trials")
    args = parser.parse_args()
    tag = args.case + "-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    folders = args.saved
    if args.serial:
        directory = LAB / "trials" / tag
        try:
            collect(CASES[args.case], args.adb, args.serial, directory, args.reset_vintagex)
        except ValueError as error:
            parser.error(str(error))
        folders = [directory / role for role in ROLES]
        print("Raw evidence", directory)
    elif len(folders) not in (2, 3):
        parser.error("Supply a baseline, candidate and optional repeat")
    report = compare(args.case, folders)
    report["mode"] = "fresh" if args.serial else "saved"
    if args.serial:
        report["local_capture"] = f"trials/{tag}"
    directory = ROOT / "todo/reports" / tag
    export(report, directory)
    print(report["verdict"], directory / "report.md")
    return {"passed": 0, "regression": 1, "inconclusive": 2}[report["verdict"]]


if __name__ == "__main__":
    raise SystemExit(main())
