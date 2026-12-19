"""Build a fresh Worker directory from approved modules and public demo assets only."""
import json
from datetime import date, datetime, timezone
from pathlib import Path
from shutil import copyfile

from cloudflare.limits import CREATE, RESERVE
from qa_agents.demo import ASSETS, ASSET_TYPES
from qa_agents.agents.executor import Executor
from qa_agents.engine import run_journey
from qa_agents.envs.mock_android import MockAndroidEnv
from qa_agents.mock_contracts import SCENARIOS
from qa_agents.recheck import recheck

ROOT = Path(__file__).resolve().parents[1]
MODULES = (
    "__init__", "engine", "mock_contracts", "agents/base", "agents/executor",
    "agents/planner", "agents/supervisor", "agents/verifier", "envs/mock_android",
    "envs/types", "llm/openai_client", "utils/cache", "utils/schemas",
)


def record(goal, fault):
    result = run_journey(goal, Executor(MockAndroidEnv("toggle" if fault else None)))
    if result.exit_code or recheck(result.events)["current"]["status"] != "passed":
        raise ValueError(f"Cannot publish unverified recording for {goal}")
    return dict(exit_code=result.exit_code, events=result.events, report=result.report, replay=True)


def live_bundle(src, start):
    if start is None:
        return "export const live = null;\n"
    from qa_agents.decision_cases import generate

    epoch = int(datetime(start.year, start.month, start.day, tzinfo=timezone.utc).timestamp()) * 1000
    for name in ("decisions.mjs", "groq.mjs"):
        copyfile(ROOT / "cloudflare" / name, src / name)
    (src / "cases.json").write_text(json.dumps(generate(), separators=(",", ":"), allow_nan=False))
    return (
        'import cases from "./cases.json";\n'
        'import { decide, reserveDecision } from "./decisions.mjs";\n'
        'import { complete, enabled } from "./groq.mjs";\n'
        f'export const live = {{ cases, decide, reserveDecision, complete, enabled, start: {epoch} }};\n'
    )


def stage(target, *, replay=False, live_from=None):
    if live_from and not replay:
        raise ValueError("Only the replay Worker supports live decisions")
    target.mkdir(parents=True, exist_ok=False)
    public = target / "public"
    public.mkdir()
    for name in ASSET_TYPES:
        copyfile(ASSETS / name, public / name)
    copyfile(ROOT / "cloudflare/_headers", public / "_headers")
    src = target / "src"
    src.mkdir()
    config = ROOT / "cloudflare/wrangler.jsonc"
    if replay:
        settings = json.loads(config.read_text())
        settings["main"] = "src/replay.mjs"
        del settings["compatibility_flags"]
        (target / "wrangler.jsonc").write_text(json.dumps(settings, indent=2))
        copyfile(ROOT / "cloudflare/replay.mjs", src / "replay.mjs")
        runs = {key: [record(goal, fault) for fault in (False, True)] for key, goal in SCENARIOS.items()}
        (src / "generated.mjs").write_text(
            f"export const recordings = {json.dumps(runs, allow_nan=False)};\n"
            f"export const createTable = {json.dumps(CREATE)};\n"
            f"export const reserve = {json.dumps(RESERVE)};\n"
            + live_bundle(src, live_from))
        return
    copyfile(config, target / "wrangler.jsonc")
    copyfile(ROOT / "cloudflare/pyproject.toml", target / "pyproject.toml")
    for name in ("entry.py", "limits.py"):
        copyfile(ROOT / "cloudflare" / name, src / name)
    for module in MODULES:
        dest = src / "qa_agents" / (module + ".py")
        dest.parent.mkdir(parents=True, exist_ok=True)
        copyfile(ASSETS.parent / (module + ".py"), dest)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", type=Path)
    parser.add_argument("--replay", action="store_true", help="Build a labeled rules replay")
    parser.add_argument("--live-from", type=date.fromisoformat, help="Enable metered Groq starting at UTC midnight on YYYY-MM-DD when the secret is bound")
    args = parser.parse_args()
    stage(args.target, replay=args.replay, live_from=args.live_from)
