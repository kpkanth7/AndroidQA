"""Generate a compact CI bundle without publishing private device traces."""
from __future__ import annotations

import argparse
import json
import os
import re
import xml.etree.ElementTree as ET
from pathlib import Path

from .regression import compare
from .run_builds import CASES

EXIT = {"passed": 0, "regression": 1, "inconclusive": 2}


def export(report, directory):
    name, verdict = report["case"], report["verdict"]
    if name not in CASES or verdict not in EXIT:
        raise ValueError("Unknown case or verdict")
    directory.mkdir(parents=True, exist_ok=False)
    failure = verdict == "regression"
    error = verdict == "inconclusive"
    suite = ET.Element("testsuite", name="AndroidQA", tests="1",
                       failures=str(int(failure)), errors=str(int(error)), skipped="0")
    case = ET.SubElement(suite, "testcase", classname="AndroidQA.shopping", name=name)
    first = report.get("first_difference", {})
    message = f"{name} · {verdict}"
    if failure:
        message += f" at {first['checkpoint']} ({', '.join(first['fields'])})"
        ET.SubElement(case, "failure", type="Regression", message=message)
    elif error:
        message += f" ({report['cause']})"
        ET.SubElement(case, "error", type="Inconclusive", message=message)
    ET.ElementTree(suite).write(directory / "junit.xml", encoding="utf-8", xml_declaration=True)
    # compare() constructs this trace from validated fields. Never copy APKs, XML,
    # screenshots, filenames, raw exceptions or user-authored reports into CI.
    clean = {key: report[key] for key in ("case", "verdict", "cause", "reproduced", "runs",
                                         "matches_seed", "first_difference") if key in report}
    (directory / "evidence.json").write_text(json.dumps(clean, indent=2) + "\n")
    lines = ["### AndroidQA", "", message, "", "| Trial | Result | APK SHA-256 |",
             "| --- | --- | --- |"]
    for role, run in report["runs"].items():
        if not re.fullmatch("[a-f0-9]{64}", run["build_id"]):
            raise ValueError("Missing verified APK digest")
        lines.append(f"| {role} | {run['status']} | `{run['build_id']}` |")
    if failure:
        lines += ["", "Independent repeat confirmed." if report["reproduced"] else "Repeat unconfirmed."]
        if "subtotal_cents" in first["fields"]:
            lines += ["", f"Expected {first['expected']['subtotal_cents']} cents, "
                      f"observed {first['observed']['subtotal_cents']} cents."]
    summary = "\n".join(lines) + "\n"
    (directory / "summary.txt").write_text(summary)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as stream:
            stream.write(summary)
    print(message)
    return EXIT[verdict]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=CASES)
    parser.add_argument("--saved", type=Path, nargs="+", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    return export(compare(args.case, args.saved), args.output)


if __name__ == "__main__":
    raise SystemExit(main())
