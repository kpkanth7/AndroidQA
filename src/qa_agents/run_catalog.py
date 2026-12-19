"""Interrupt a local VintageX catalog response, then verify a single manual retry."""
from __future__ import annotations

import argparse
import json
import subprocess
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread
from typing import Literal
from xml.etree.ElementTree import ParseError

from pydantic import BaseModel, ConfigDict, Field

from .envs.shopping_device import EvidenceError, unique
from .envs.vintagex import VintageDevice


class CatalogJourney(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")
    version: Literal[1]
    source: str = Field(pattern=r"^[0-9a-f]{40}$")
    package: Literal["com.example.vintagehaven"]
    api: Literal[33]
    locale: Literal["en-US"]
    product_ids: tuple[Literal[2], Literal[3]]
    expected: tuple[Literal["POLAROID 80S"], Literal["ONYX WOOD CHAIR"]]
    excluded: Literal["HAND WATCH OLD"]
    max_retries: Literal[1]


@contextmanager
def catalog_server(ids, requests):
    body = json.dumps(ids).encode()

    class CatalogHandler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(4)
            super().setup()

        def do_GET(self):
            if self.path != "/catalog":
                self.send_error(404)
                return
            # End the first connection partway through the declared payload.
            payload = body if requests else body[:2]
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(payload)
            requests.append({"declared": len(body), "sent": len(payload)})

        def log_message(self, *args):
            pass

    with HTTPServer(("127.0.0.1", 0), CatalogHandler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            thread.join()


def verify_catalog(labels, journey):
    if any(label.startswith("No treasures found") for label in labels):
        if any(product in labels for product in journey.expected):
            raise EvidenceError("Conflicting catalog evidence")
        return "failed", "Complete retry returned products but the app displayed an empty catalog"
    if journey.excluded in labels:
        return "failed", "Catalog includes a product absent from the response"
    if any(labels.count(product) != 1 for product in journey.expected):
        raise EvidenceError("Could not verify both catalog rows")
    return "passed", "Both products appeared after one retry"


def run_catalog(journey, device, register):
    requests = []
    report = {"journey": journey.model_dump(mode="json"), "requests": requests,
              "checks": [], "model_calls": 0}
    remote = "tcp:17843"
    try:
        report.update(device.build())
        if (report["api"], report["locale"]) != (journey.api, journey.locale):
            raise EvidenceError("Device does not match fixture")
        with catalog_server(journey.product_ids, requests) as port:
            device._run("reverse", "--no-rebind", remote, f"tcp:{port}")
            try:
                device.reset()
                if register:
                    device.register()
                interrupted = device.observe("interrupted", "Retry catalog")
                if len(requests) != 1 or requests[0]["sent"] >= requests[0]["declared"]:
                    raise EvidenceError("Expected one interrupted catalog request")
                retry = unique(interrupted, "Retry catalog")
                if any(n["label"] in journey.expected for n in interrupted):
                    raise EvidenceError("Partial response exposed catalog items")
                report["checks"].append({"checkpoint": "interrupted", "retry_visible": True})
                device.tap(retry)
                nodes = device.observe("retried", "Search")
                if len(requests) != 2 or requests[1]["sent"] != requests[1]["declared"]:
                    raise EvidenceError("Expected one complete catalog retry")
                labels = [node["label"] for node in nodes]
                report["checks"].append({"checkpoint": "retried", "expected": list(journey.expected),
                                         "observed": [label for label in labels if label in (*journey.expected, journey.excluded)]})
                status, reason = verify_catalog(labels, journey)
            finally:
                device._run("reverse", "--remove", remote)
    except (EvidenceError, OSError, subprocess.SubprocessError, ParseError) as error:
        status = "inconclusive"
        reason = str(error) if isinstance(error, EvidenceError) else type(error).__name__
    return {**report, "status": status, "reason": reason}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("journey", type=Path)
    parser.add_argument("--adb", default="adb")
    parser.add_argument("--serial", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--register", action="store_true")
    args = parser.parse_args()
    journey = CatalogJourney.model_validate_json(args.journey.read_bytes())
    device = VintageDevice(args.adb, args.serial, args.output)
    args.output.mkdir(parents=True, exist_ok=False)
    result = run_catalog(journey, device, args.register)
    (args.output / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    print(result["status"], result["reason"])
    return {"passed": 0, "failed": 1, "inconclusive": 2}[result["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
