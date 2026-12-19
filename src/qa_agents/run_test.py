from __future__ import annotations

import argparse
import json
import os
import time
from contextlib import ExitStack
from pathlib import Path

from .agents.executor import Executor
from .agents.planner import Planner
from .engine import MAX_LLM_STEPS, run_journey
from .envs.mock_android import MockAndroidEnv
from .mock_contracts import mock_goal


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--goal", type=str, default="Toggle Wi‑Fi off and on")
    parser.add_argument("--env", type=str, choices=["mock","android"], default="mock")
    parser.add_argument("--task", type=str, default="settings_wifi", help="Android task name (for android env)")
    parser.add_argument("--adb-path", help="Path to the ADB executable for --env android.")
    parser.add_argument("--build-id", help="Identifier of the application or device build under test.")
    parser.add_argument("--logs_dir", type=str, default="./artifacts/latest")
    parser.add_argument("--save_frames", action="store_true", help="Save rendered frames if env supports it")
    parser.add_argument("--llm_planner", action="store_true", help="Use bounded observation-driven LLM planning in the selected environment.")
    parser.add_argument("--model", type=str, default=None, help="Override LLM model name (e.g., openai/gpt-oss-20b)")
    parser.add_argument("--mock-initial-state", help="Mock-only JSON object overriding the starting screen or setting values.")
    parser.add_argument("--inject-failure-once", choices=["toggle"], help="Mock-only: fail this action once to demonstrate recovery.")
    parser.add_argument("--max-replans", type=int, default=1, help="Maximum deterministic recovery plans after a failed step.")
    args = parser.parse_args()
    if args.env != "mock" and args.mock_initial_state is not None:
        parser.error("--mock-initial-state is available only with --env mock")
    if args.env != "mock" and args.inject_failure_once:
        parser.error("--inject-failure-once is available only with --env mock")
    if args.env == "mock" and args.adb_path is not None:
        parser.error("--adb-path is available only with --env android")
    if args.env == "android":
        task = mock_goal(args.goal)
        supported = task is not None and (
            (args.task == "settings_wifi" and task.wifi_cycle)
            or (args.task == "settings_bluetooth" and task.setting == "bluetooth_on")
        )
        if not supported:
            parser.error("--env android supports settings_wifi with 'Toggle Wi-Fi off and on' "
                         "or settings_bluetooth with 'Turn Bluetooth on' / 'Turn Bluetooth off'")
    if args.max_replans < 0:
        parser.error("--max-replans must be non-negative")
    with ExitStack() as resources:
        return _run(args, parser, resources)


def _run(args: argparse.Namespace, parser: argparse.ArgumentParser, resources: ExitStack) -> int:
    run_started_at = time.perf_counter()
    planner = Planner(
        use_llm=args.llm_planner,
        model=args.model,
        cache_path=os.path.join(args.logs_dir, "plan_cache.json"),
    )
    if args.env == "mock":
        try:
            initial_state = json.loads(args.mock_initial_state) if args.mock_initial_state is not None else {}
            if not isinstance(initial_state, dict):
                raise ValueError("Mock initial state must be a JSON object")
            env = MockAndroidEnv(fail_once_action=args.inject_failure_once, initial_state=initial_state)
        except ValueError as error:
            parser.error(f"--mock-initial-state: {error}")
        executor = Executor(env)
    else:
        from .envs.android_world_env import AndroidWorldEnv
        try:
            env = AndroidWorldEnv(task_name=args.task, enable_render=args.save_frames, adb_path=args.adb_path)
            resources.callback(env.close)
            executor = Executor(env)
        except Exception as error:
            parser.exit(1, f"Could not start AndroidWorld: {error}\n")

    output = Path(args.logs_dir)

    def capture_frame(step_id: int, attempt: int) -> str:
        if not hasattr(env, "render"):
            raise NotImplementedError("Environment has no frame renderer")
        import imageio.v2 as imageio
        frame = env.render()
        if frame is None:
            raise ValueError("Empty frame")
        file = Path("frames") / f"step_{step_id:02d}_attempt_{attempt}.png"
        (output / file.parent).mkdir(exist_ok=True)
        imageio.imwrite(output / file, frame)
        return file.as_posix()

    result = run_journey(
        args.goal, executor, planner=planner, max_replans=args.max_replans,
        android_task=args.task if args.env == "android" else None,
        from_observation=args.mock_initial_state is not None,
        capture_frame=capture_frame if args.save_frames else None,
        started_at=run_started_at, build_id=args.build_id,
    )
    (output / "report.md").write_text(result.report, encoding="utf-8")
    (output / "qa_run.json").write_text(json.dumps(result.events, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Run status: {result.status}")
    print(f"Logs: {output / 'qa_run.json'}")
    print(f"Report: {output / 'report.md'}")
    return result.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
