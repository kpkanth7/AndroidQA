"""Reproduce Fossify Calculator issue 160 on the two approved APKs."""
import argparse
import hashlib
import json
import re
import subprocess
from pathlib import Path
from xml.etree import ElementTree

from qa_agents.envs.shopping_device import EvidenceError, ShoppingDevice

RELEASES = {
    "1.0.2": ("org.fossify.calculator", "bbe42390c4232f16d5d1a1bc374d7d959a50cf862ec76016dc904867aa25c1a5"),
    "1.3.0": ("org.fossify.math", "42cdad7933094fcdaa1bf6d30f0220e05c78dedbb97d31e72e3b706bd8a6d40e"),
}


def capture(device, name):
    device.observe(name, "1")
    xml = (device.output / (name + ".xml")).read_bytes()
    nodes = {}
    for node in ElementTree.fromstring(xml).iter("node"):
        if node.get("package") != device.package:
            continue
        key = node.get("resource-id", "").split("/")[-1]
        if key not in {"formula", "result", "btn_0", "btn_1", "btn_multiply", "btn_percent",
                       "btn_clear", "btn_reset"}:
            continue
        if key in nodes:
            raise EvidenceError("Ambiguous calculator control")
        nodes[key] = node
    fields = {k: nodes[k].get("text", "") for k in ("formula", "result") if k in nodes}
    return nodes, dict(**fields, sha256=hashlib.sha256(xml).hexdigest())


def key_position(nodes, key):
    if key == "C":
        candidates = [n for k, n in nodes.items() if k.startswith("btn_") and n.get("text") == "C"]
        if len(candidates) != 1:
            raise EvidenceError("Expected one short clear key")
        node = candidates[0]
    else:
        node = nodes["btn_" + key]
    if node.get("clickable") != "true" or node.get("enabled") != "true":
        raise EvidenceError("Inactive calculator button")
    left, top, right, bottom = map(int, re.findall(r"\d+", node.get("bounds")))
    return str((left + right) // 2), str((top + bottom) // 2)


def run(device):
    device.shell("am", "force-stop", device.package)
    launcher = device.shell("cmd", "package", "query-activities", "--brief", "--components",
                            "-a", "android.intent.action.MAIN", "-c", "android.intent.category.LAUNCHER",
                            "-p", device.package)
    if not launcher.startswith(device.package + "/") or not re.fullmatch(r"[a-zA-Z_./]+", launcher):
        raise EvidenceError("Expected one calculator launcher")
    device.shell("am", "start", "-W", "-n", launcher)
    nodes, _ = capture(device, "initial")
    x, y = key_position(nodes, "C")
    # Long clear only for setup. The issue requires a short tap after percentage.
    device.shell("input", "swipe", x, y, x, y, "1000")
    nodes, start = capture(device, "start")
    evidence = {"start": start}
    for name, keys in (("percent", ["1","0","0","multiply","1","percent"]),
                       ("short_clear", ["C"]), ("final", ["1","0","0","multiply"])):
        for key in keys:
            device.shell("input", "tap", *key_position(nodes, key))
        nodes, evidence[name] = capture(device, name)
        print(name, evidence[name], flush=True)
    if [evidence[key].get("result") for key in ("start", "percent", "short_clear")] != ["0", "1", "0"]:
        raise EvidenceError("Invalid percentage or clear sequence")
    return evidence


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adb", default="adb")
    parser.add_argument("--serial", required=True)
    parser.add_argument("--apks", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True)
    with (args.output / "fossify.jsonl").open("x") as log:
        for version, (package, digest) in RELEASES.items():
            apk = args.apks / (version + ".apk")
            if hashlib.sha256(apk.read_bytes()).hexdigest() != digest:
                raise EvidenceError("Unexpected Fossify release")
            device = ShoppingDevice(args.adb, args.serial, args.output)
            device.package = package
            subprocess.run([*device.command, "install", "-r", str(apk)], check=True, timeout=150)
            build = device.build()
            if build["build_id"] != digest:
                raise EvidenceError("Unexpected installed package")
            for repeat in (1, 2):
                device.output = args.output / f"{version}-{repeat}"
                device.output.mkdir()
                evidence = run(device)
                print(version, "passed" if evidence["final"]["result"] == "100×" else "failed")
                print(json.dumps(dict(version=version, package=package, repeat=repeat,
                                      **build, evidence=evidence)), file=log, flush=True)


if __name__ == "__main__":
    main()
