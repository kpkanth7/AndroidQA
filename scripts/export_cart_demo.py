"""Rebuild the public comparison from reviewed, pinned emulator captures."""
import json
from pathlib import Path
from shutil import copyfile

from qa_agents.demo import ASSETS
from qa_agents.envs.jetsnack import JetsnackDevice
from qa_agents.regression import compare, screen
from qa_agents.selector_benchmark import evaluate, examples, replay

ROOT = Path(__file__).resolve().parents[1]
# Reviewed sample images. Never copy arbitrary emulator screenshots to the web root.
IMAGES = {
    "2914a0fc6a2d2644ca36c9a22cead15e4cd32885d4043359c526eae35c81fd20": "pricing",
    "720b42e911a5af2c26113140e836310dcfb86a8ff14d7648992b9be9a13e3001": "hidden",
    "eb61bd63d455908364c309fea60fa853c86bae920f95e1d284a26abd1b97dfb9": "original",
    "fa87730482b94935ee25caf83af052e9622d4a826a4486347b0adeed3f131ab0": "baseline",
    "a700a4c8ee1d4b880b52ae0c84fbe30321a2ce633adcc27552de9b21341106cf": "renamed",
    "aa8767b261032328708d37e065d7675fbcc317beca06654ae51132cecbf28377": "healthy",
    "979ba3a971fce5a2d13ff2e86d4b1c6c40b5e5e6e2d028b04f843854018b5699": "defect",
}


def benchmark():
    rows = evaluate()
    replay(rows, ROOT / "tests/fixtures/cart-choice-v1.jsonl")
    for row, (_, options, _) in zip(rows, examples(), strict=True):
        row["options"] = options
    return rows


def playground(capture):
    base = ROOT / "artifacts/shopping/trials/subtotal-20261217T203856411662Z"
    report = compare("subtotal", [base / role for role in ("baseline", "candidate", "repeat")])
    if not report["reproduced"] or not report["matches_seed"]:
        raise ValueError("Unverified price-only defect")
    results = {}
    for name, folder in (("pricing", base / "candidate"), ("hidden", capture("211902643509")),
                         ("stopped", ROOT / "artifacts/shopping/phase5/rules")):
        raw = json.loads((folder / "result.json").read_text())
        if raw["model_calls"] or raw.get("action_source", raw["planner"]) != "rule":
            raise ValueError("Expected rule-only actions")
        if name == "stopped":
            if raw.get("failure_kind") != "ui_drift" or raw["status"] != "inconclusive":
                raise ValueError("Expected a blocked selector")
            results[name] = {"status": raw["status"], "build_id": raw["build_id"]}
            continue
        hashes = {}
        nodes = screen(folder, "after-1", JetsnackDevice.package, hashes)
        digest = hashes["after-1"]["png_sha256"]
        if IMAGES[digest] != name:
            raise ValueError("Unexpected capture")
        labels = [node["label"] for node in nodes]
        subtotal = labels[labels.index("Subtotal") + 1]
        if name == "hidden" and (raw["status"] != "inconclusive" or subtotal != "Unavailable"):
            raise ValueError("Expected unreadable subtotal")
        filename = f"cart-{name}.png"
        copyfile(folder / "after-1.png", ASSETS / filename)
        results[name] = {"status": raw["status"], "build_id": raw["build_id"],
                         "image": filename, "sha256": digest, "subtotal": subtotal}
    (ASSETS / "cart-runs.json").write_text(json.dumps(results, indent=2) + "\n")


def export():
    def capture(stamp):
        return ROOT / "artifacts/private-selector" / f"android-20261217T{stamp}Z"

    playground(capture)
    baseline = capture("211729865078")
    pairs = {"defect": ("211829013965", "211844994424"),
             "healthy": ("211756287825", "211812790325")}
    for name, (first, second) in pairs.items():
        candidate = capture(first)
        report = compare("renamed-subtotal", [baseline, candidate, capture(second)])
        if name == "defect":
            if not report["reproduced"] or not report["matches_seed"]:
                raise ValueError("Unconfirmed seeded failure")
        elif report["verdict"] != "passed":
            raise ValueError("Expected healthy recovery")
        trace = {k: report[k] for k in ("source", "api", "locale", "verdict", "runs")}
        trace["recording"] = "Jetsnack emulator"
        trace["seeded_subtotal_defect"] = name == "defect"
        for role, folder in (("baseline", baseline), ("candidate", candidate)):
            run = trace["runs"][role]
            run["frames"] = {}
            for key in ("before", "after-1", "replacement"):
                if key not in run["evidence"]:
                    continue
                nodes = screen(folder, key, JetsnackDevice.package, run["evidence"])
                filename = "cart-" + IMAGES[run["evidence"][key]["png_sha256"]] + ".png"
                copyfile(folder / (key + ".png"), ASSETS / filename)
                # Keep only the cart rows and subtotal. Exclude system and delivery UI.
                labels = [n["label"] for n in nodes]
                tree = nodes[labels.index("Gingerbread"):labels.index("Subtotal") + 2]
                run["frames"][key] = {"image": filename, "nodes": tree}
        decision, = json.loads((candidate / "result.json").read_text())["decisions"]
        trace["runs"]["candidate"]["selector"]["latency_ms"] = float(decision["latency_ms"])
        (ASSETS / f"cart-{name}.json").write_text(json.dumps(trace, indent=2) + "\n")
    (ASSETS / "choices.json").write_text(json.dumps(benchmark(), separators=(",", ":")) + "\n")


if __name__ == "__main__":
    export()
