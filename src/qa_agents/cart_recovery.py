"""One bounded selector replacement. No assertions or executable actions in the model contract."""
from __future__ import annotations

import json
import queue
import re
import threading
import time
from dataclasses import dataclass

from .envs.jetsnack import INCREMENT_LABELS
from .envs.shopping_device import EvidenceError

PROMPT_REVISION = "cart-selector-v1"
MAX_ATTEMPTS = 2
DECISION_SECONDS = 5.0


@dataclass(frozen=True)
class Reply:
    text: str
    usage: dict | None = None
    served_model: str | None = None


class FixtureSelector:
    """A recorded decision, never a network call."""
    provider = "fixture"
    model = "offline-v1"

    def __init__(self, responses=('{"control":"Add one"}',)):
        self.responses = iter(responses)

    def choose(self, prompt, timeout):
        return Reply(next(self.responses, '{"control":null}'))


class ClientSelector:
    """Private evaluation adapter. The caller supplies an existing LLMClient."""
    def __init__(self, client):
        if client.provider not in {"groq", "openai"} or client.client is None:
            raise ValueError("A configured private evaluation client is required")
        if not re.fullmatch(r"[a-zA-Z0-9._/-]{1,96}", client.model):
            raise ValueError("Invalid model identifier")
        self.provider, self.model = client.provider, client.model
        self.client = client.client

    def choose(self, prompt, timeout):
        options = {}
        if self.provider == "openai" and self.model == "gpt-6-luna":
            options = {"reasoning_effort": "none", "store": False, "service_tier": "default"}
        response = self.client.with_options(timeout=timeout, max_retries=0).chat.completions.create(
            model=self.model, messages=[{"role": "user", "content": prompt}],
            max_completion_tokens=96, response_format={"type": "json_object"}, **options)
        usage = getattr(response, "usage", None)
        tokens = {key: getattr(usage, key) for key in ("prompt_tokens", "completion_tokens", "total_tokens")
                  if type(getattr(usage, key, None)) is int}
        served = getattr(response, "model", None)
        if not isinstance(served, str) or not re.fullmatch(re.escape(self.model) + r"(-\d{4}-\d{2}-\d{2})?", served):
            served = None
        return Reply(response.choices[0].message.content or "", tokens or None, served)


def bounded_choice(selector, prompt, remaining):
    # SDK timeouts may apply per read. A late reply must never reach the device.
    replies = queue.Queue(maxsize=1)

    def request():
        try:
            replies.put(selector.choose(prompt, remaining))
        except Exception:
            replies.put(None)

    threading.Thread(target=request, daemon=True).start()
    return replies.get(timeout=remaining)


def replace_selector(selector, journey, button, result):
    label = button["label"]
    if selector is None:
        result["failure_kind"] = "ui_drift"
        raise EvidenceError("Original Increase selector unavailable")
    if (journey.product != "Gingerbread" or journey.action != "Increase" or journey.changes != 1
            or label not in INCREMENT_LABELS - {"Increase"} or not button.get("actionable")
            or result["decisions"]):
        raise EvidenceError("No permitted replacement")
    prompt = (
        'Choose a visible quantity control to increase Gingerbread by one. '
        'Return only a JSON object with one key "control". Use its exact label or null to abstain. '
        'Visible permitted labels: ' + json.dumps([label])
    )
    deadline = time.monotonic() + DECISION_SECONDS
    for attempt in range(MAX_ATTEMPTS):
        start = time.monotonic()
        if start >= deadline:
            break
        offline = selector.provider == "fixture"
        event = {"provider": selector.provider, "model": selector.model,
                 "prompt_revision": PROMPT_REVISION, "retry": attempt,
                 "cost_usd": 0 if offline else None, "usage": None}
        result["decisions"].append(event)
        result["model_calls"] += int(not offline)
        try:
            reply = bounded_choice(selector, prompt, deadline - start)
        except queue.Empty:
            reply = None
        finished = time.monotonic()
        event["latency_ms"] = round((finished - start) * 1000, 2)
        if reply is None or finished >= deadline:
            event["outcome"] = "timeout" if finished >= deadline else "unavailable"
            result["failure_kind"] = "provider_error"
            raise EvidenceError("Selector provider unavailable")
        event["usage"] = reply.usage
        if reply.served_model:
            event["served_model"] = reply.served_model
        # A single scalar field excludes duplicate keys, verdicts, coordinates and extra instructions.
        if not isinstance(reply.text, str) or len(reply.text) > 512:
            event["outcome"] = "malformed"
            continue
        match = re.fullmatch(r'\s*\{\s*"control"\s*:\s*(null|"[a-zA-Z +]+")\s*\}\s*', reply.text)
        if not match:
            event["outcome"] = "malformed"
            continue
        choice = json.loads(match[1])
        if choice != label:
            event["outcome"] = "abstained" if choice is None else "rejected"
            result["failure_kind"] = "model_error"
            raise EvidenceError("No permitted selector chosen")
        event.update(outcome="selected", replacement=label)
        return
    result["failure_kind"] = "model_error"
    raise EvidenceError("Selector decision budget exhausted")
