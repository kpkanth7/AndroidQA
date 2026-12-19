"""Shared UIAutomator transport for the shopping samples on a dedicated Android emulator."""
from __future__ import annotations

import re
import subprocess
import time
from pathlib import Path
from xml.etree import ElementTree


class EvidenceError(Exception):
    """The required screen or control could not be confirmed."""


def controls(xml: str, package: str) -> list[dict]:
    nodes = []
    root = ElementTree.fromstring(xml)
    # Compose often labels a non-clickable child of a clickable button.
    buttons = {child for parent in root.iter("node")
               if parent.get("package") == package and parent.get("enabled") == "true"
               and parent.get("clickable") == "true" for child in parent}
    for node in root.iter("node"):
        if node.get("package") != package or node.get("enabled") != "true":
            continue
        label = node.get("text") or node.get("content-desc")
        if node.get("class") == "android.widget.EditText":
            label = "EditText"
        if not label:
            continue
        bounds = re.findall(r"-?\d+", node.get("bounds", ""))
        if len(bounds) != 4:
            raise EvidenceError("Invalid control bounds")
        left, top, right, bottom = map(int, bounds)
        if right > left and bottom > top:
            item = dict(label=label, x=(left + right) // 2, y=(top + bottom) // 2)
            if node in buttons or node.get("clickable") == "true":
                item["actionable"] = True
            nodes.append(item)
    return nodes


class ShoppingDevice:
    package: str
    activity: str

    def __init__(self, adb: str, serial: str, output: Path):
        if not re.fullmatch(r"emulator-\d+", serial):
            raise ValueError("Use a dedicated emulator")
        self.command = [adb, "-s", serial]
        self.output = output

    def _run(self, *args: str) -> bytes:
        return subprocess.run([*self.command, *args], capture_output=True, check=True, timeout=45).stdout

    def shell(self, *args: str) -> str:
        return self._run("shell", *args).decode().strip()

    def build(self) -> dict:
        path = self.shell("pm", "path", self.package).removeprefix("package:")
        if not re.fullmatch(r"/data/app/[\w./=+~-]+/base.apk", path):
            raise EvidenceError("Expected one installed sample APK")
        digest = self.shell("sha256sum", path).partition(" ")[0]
        if not re.fullmatch("[0-9a-f]{64}", digest):
            raise EvidenceError("Cannot identify installed build")
        locale = self.shell("getprop", "persist.sys.locale") or self.shell("getprop", "ro.product.locale")
        return dict(build_id=digest, image=self.shell("getprop", "ro.build.fingerprint"),
                    api=int(self.shell("getprop", "ro.build.version.sdk")), locale=locale)

    def reset(self):
        # Relaunch the sample's in-memory cart without clearing device or app data.
        self.shell("am", "start", "-S", "-W", "-n", self.package + "/" + self.activity)

    def observe(self, name: str | None, label: str) -> list[dict]:
        nodes = []
        for _ in range(4):
            path = "/data/local/tmp/androidqa-shopping.xml"
            if "dumped to" in self.shell("uiautomator", "dump", path):
                xml = self._run("exec-out", "cat", path).decode()
                nodes = controls(xml, self.package)
                if not nodes:
                    system = controls(xml, "android")
                    app = self.package.rsplit(".", 1)[-1]
                    for item in system:
                        title = item["label"].lower().replace(" ", "")
                        if app in title and ("keepsstopping" in title or "hasstopped" in title):
                            raise EvidenceError("Android reported an app crash")
                if any(n["label"] == label for n in nodes):
                    if name is None:
                        return nodes
                    (self.output / f"{name}.xml").write_text(xml)
                    (self.output / f"{name}.png").write_bytes(self._run("exec-out", "screencap", "-p"))
                    return nodes
            time.sleep(0.4)
        if nodes and label in {"MY CART", "Add to cart", "Search", "Retry catalog"}:
            raise EvidenceError(f"Visible app missing control {label}")
        raise EvidenceError(f"Could not observe {label}")

    def tap(self, node: dict):
        self.shell("input", "tap", str(node["x"]), str(node["y"]))


def unique(nodes, label):
    matches = [node for node in nodes if node["label"] == label]
    if len(matches) != 1:
        raise EvidenceError(f"Expected one {label}, found {len(matches)}")
    return matches[0]
