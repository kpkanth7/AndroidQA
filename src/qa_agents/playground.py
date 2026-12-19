"""One explicit, fixed cart decision. No device, free text or user-supplied prompt."""
import sqlite3
from types import SimpleNamespace

from dotenv import dotenv_values
from openai import OpenAI

from . import selector_benchmark, selector_pilot
from .cart_recovery import ClientSelector
from .envs.shopping_device import EvidenceError

CHOICES = {name: (options, answer) for name, options, answer in selector_benchmark.examples()}


def local_key():
    try:
        return (dotenv_values(selector_pilot.ROOT / ".env", interpolate=False).get("OPENAI_API_KEY") or "").strip()
    except (OSError, UnicodeError):
        return ""


def choose(provider, name):
    options, answer = CHOICES[name]
    if provider == "openai":
        key = local_key()
        if not key or not key.isascii() or any(c.isspace() for c in key):
            return 503, {"error": "Local OpenAI key unavailable."}
        model, url = selector_pilot.PROVIDERS["openai"]
        try:
            selector_pilot.PRIVATE.mkdir(mode=0o700, parents=True, exist_ok=True)
            with OpenAI(api_key=key, base_url=url, max_retries=0) as sdk:
                selector = ClientSelector(SimpleNamespace(provider=provider, model=model, client=sdk))
                event = selector_benchmark.live_decision(selector, options, answer,
                                                        selector_pilot.PRIVATE / "openai.sqlite3")
        except EvidenceError:
            return 429, {"error": "Local OpenAI budget exhausted. Recorded choices are still available."}
        except (OSError, sqlite3.Error):
            return 503, {"error": "Local budget unavailable. No request sent."}
    else:
        return 403, {"error": "Unknown provider."}
    if "choice" not in event:
        return 502, {"error": "No valid reply. The attempt was reserved. No action was taken."}
    return 200, {key: event[key] for key in ("model", "choice", "outcome", "latency_ms", "cost_usd")}
