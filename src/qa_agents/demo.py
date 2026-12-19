"""Small HTTP interface for the existing mock QA runner."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from . import playground
from .benchmark import SCENARIOS

ASSETS = Path(__file__).parent / "demo_assets"
ASSET_TYPES = {
    "index.html": "text/html; charset=utf-8",
    "icon.svg": "image/svg+xml",
    "style.css": "text/css; charset=utf-8",
    "experiments.js": "text/javascript; charset=utf-8",
    "cart-runs.json": "application/json",
    "playground.js": "text/javascript; charset=utf-8",
    "cart-defect.json": "application/json",
    "cart-healthy.json": "application/json",
    "choices.json": "application/json",
    **{f"cart-{frame}.png": "image/png" for frame in ("original", "baseline", "renamed", "healthy", "defect", "pricing", "hidden")},
    "comparisons.json": "application/json",
    "strategies.json": "application/json",
    "strategies.js": "text/javascript; charset=utf-8",
    "cart.js": "text/javascript; charset=utf-8",
    "review.js": "text/javascript; charset=utf-8",
    "review.css": "text/css; charset=utf-8",
    "app.js": "text/javascript; charset=utf-8",
    "wifi-session.json": "application/json",
    **{f"wifi-{n}.png": "image/png" for n in range(1, 7)},
    "bluetooth-session.json": "application/json",
    "bluetooth-toggle.png": "image/png",
    "bluetooth-verify.png": "image/png",
}
RUN_LOCK = threading.Lock()
DECISION_LOCK = threading.Lock()
REQUEST_TIMES: deque[float] = deque()


class DemoHandler(BaseHTTPRequestHandler):
    rule_only = False
    private_playground = False

    def private_origin(self):
        host = f"127.0.0.1:{self.server.server_port}"
        return (self.private_playground
                and self.server.server_address[0] == self.client_address[0] == "127.0.0.1"
                and self.headers.get("Host") == host)

    def log_message(self, format, *args):
        # Do not log request bodies, provider output or credentials.
        return

    def reply(self, status: int, data: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self'; script-src 'self'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(data)

    def json_reply(self, status: int, data: dict) -> None:
        self.reply(status, json.dumps(data).encode(), "application/json; charset=utf-8")

    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        if path == "/api/config":
            config = {"environment": "mock", "planners": ["rule"] if self.rule_only else ["rule", "llm"]}
            if self.private_origin() and playground.local_key():
                config["private_playground"] = True
            self.json_reply(200, config)
            return
        filename = "index.html" if path == "/" else path.removeprefix("/")
        if filename not in ASSET_TYPES:
            self.json_reply(404, {"error": "Not found."})
            return
        self.reply(200, (ASSETS / filename).read_bytes(), ASSET_TYPES[filename])

    def do_POST(self) -> None:
        if self.path not in ("/api/run", "/api/decision", "/api/choice"):
            self.json_reply(404, {"error": "Not found."})
            return
        origin = self.headers.get("Origin")
        if origin and urlsplit(origin).netloc != self.headers.get("Host"):
            self.json_reply(403, {"error": "Request origin is not allowed."})
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if size < 1 or size > 1024:
                raise ValueError()
            body = json.loads(self.rfile.read(size))
            if self.path == "/api/choice":
                if not isinstance(body, dict) or set(body) != {"provider", "case"}:
                    raise ValueError()
                provider, name = body["provider"], body["case"]
                if not isinstance(name, str) or name not in playground.CHOICES or provider not in ("groq", "openai"):
                    raise ValueError()
                if self.headers.get_content_type() != "application/json":
                    raise ValueError()
                allowed = (provider == "openai" and self.private_origin()
                           and origin == "http://" + self.headers["Host"])
                if not allowed:
                    self.json_reply(403, {"error": "Live comparison unavailable in this mode."})
                    return
                self.metered(playground.choose, provider, name)
                return
            if not isinstance(body, dict) or body.get("scenario") not in SCENARIOS:
                raise ValueError()
            if type(body.get("inject_failure")) is not bool:
                raise ValueError()
            if self.path == "/api/decision":
                self.json_reply(403, {"error": "Live decisions are unavailable."})
                return
            if body.get("planner") not in ("rule", "llm"):
                raise ValueError()
        except (ValueError, TypeError, json.JSONDecodeError):
            self.json_reply(400, {"error": "Invalid request."})
            return

        self.json_reply(*self.run_scenario(body))

    def metered(self, operation, *args):
        if not DECISION_LOCK.acquire(blocking=False):
            self.json_reply(429, {"error": "Another live decision is in progress. Try again shortly."})
            return
        try:
            status, data = operation(*args)
        finally:
            DECISION_LOCK.release()
        self.json_reply(status, data)

    def run_scenario(self, body: dict) -> tuple[int, dict]:
        if self.rule_only and body["planner"] != "rule":
            return 403, {"error": "This public demo supports only the rule-based planner."}
        if not RUN_LOCK.acquire(blocking=False):
            return 429, {"error": "Another run is in progress. Please try again shortly."}
        try:
            now = time.monotonic()
            while REQUEST_TIMES and now - REQUEST_TIMES[0] > 60:
                REQUEST_TIMES.popleft()
            if len(REQUEST_TIMES) >= 10:
                return 429, {"error": "Demo limit reached. Please wait a minute."}
            REQUEST_TIMES.append(now)
            return self.execute_run(body)
        finally:
            RUN_LOCK.release()

    def execute_run(self, body: dict) -> tuple[int, dict]:
        try:
            with tempfile.TemporaryDirectory(prefix="android-qa-demo-") as run_dir:
                command = [sys.executable, "-m", "qa_agents.run_test", "--env", "mock", "--goal", SCENARIOS[body["scenario"]], "--logs_dir", run_dir]
                if body["planner"] == "llm":
                    command.append("--llm_planner")
                if body["inject_failure"]:
                    command.extend(["--inject-failure-once", "toggle"])
                result = subprocess.run(command, capture_output=True, text=True, timeout=120, check=False)
                trace = json.loads((Path(run_dir) / "qa_run.json").read_text())
                report = (Path(run_dir) / "report.md").read_text()
        except subprocess.TimeoutExpired:
            return 504, {"error": "The run exceeded the demo's 120-second time limit."}
        except (OSError, ValueError):
            return 503, {"error": "The run could not complete. Please try again."}
        return 200, {"exit_code": result.returncode, "events": trace, "report": report}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--rule-only", action="store_true", help="Disable LLM requests, including direct API requests, for a public demo.")
    mode.add_argument("--private-playground", action="store_true",
                      help="Loopback only. Allow one budgeted OpenAI cart choice per click.")
    args = parser.parse_args()
    port = int(os.environ.get("PORT", "7860"))
    handler = type("ConfiguredDemoHandler", (DemoHandler,), {
        "rule_only": args.rule_only or args.private_playground,
        "private_playground": args.private_playground,
    })
    server = ThreadingHTTPServer(("127.0.0.1" if args.private_playground else "0.0.0.0", port), handler)
    print(f"Android QA demo available on port {port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
