"""Rules-only CPU pilot. Live decisions and result storage are deliberately disabled."""
import json
from urllib.parse import urlsplit

from js import Date
from workers import DurableObject, Response, WorkerEntrypoint

from limits import CREATE, RESERVE, reservation
from qa_agents.agents.executor import Executor
from qa_agents.engine import run_journey
from qa_agents.envs.mock_android import MockAndroidEnv
from qa_agents.mock_contracts import SCENARIOS


class Quota(DurableObject):
    async def reserve(self, bucket):
        sql = self.ctx.storage.sql
        sql.exec(CREATE)
        args = reservation(bucket, Date.now() / 1000)
        return len(sql.exec(RESERVE, *args).toArray()) == 1


def reply(status, data):
    return Response(json.dumps(data, separators=(",", ":")), status=status, headers={
        "Content-Type": "application/json; charset=utf-8",
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
    })


class Default(WorkerEntrypoint):
    async def fetch(self, request):
        url = urlsplit(request.url)
        if url.path == "/api/config" and request.method == "GET":
            return reply(200, {"environment": "mock", "planners": ["rule"]})
        if url.path in ("/api/decision", "/api/choice"):
            return reply(403, {"error": "Live decisions are disabled in this preview."})
        if url.path != "/api/run" or request.method != "POST":
            return reply(404, {"error": "Not found."})
        origin = request.headers.get("Origin")
        if origin and origin != f"{url.scheme}://{url.netloc}":
            return reply(403, {"error": "Request origin is not allowed."})
        try:
            if not 0 < int(request.headers.get("Content-Length") or 0) <= 1024:
                raise ValueError()
            if request.headers.get("Content-Type", "").split(";")[0] != "application/json":
                raise ValueError()
            body = json.loads(await request.text())
            if not isinstance(body, dict) or set(body) != {"scenario", "planner", "inject_failure"}:
                raise ValueError()
            if body["planner"] != "rule":
                return reply(403, {"error": "Only rules are available."})
            goal = SCENARIOS[body["scenario"]]
            if type(body["inject_failure"]) is not bool:
                raise ValueError()
        except (ValueError, TypeError, KeyError):
            return reply(400, {"error": "Invalid request."})
        try:
            limiter = self.env.LIMITER.getByName("shared")
            allowed = await limiter.reserve("run")
        except Exception:
            return reply(503, {"error": "Could not check the request limit."})
        if allowed is not True:
            return reply(429, {"error": "Demo limit reached. Please wait a minute."})
        env = MockAndroidEnv("toggle" if body["inject_failure"] else None)
        result = run_journey(goal, Executor(env), timestamp_ms=Date.now)
        return reply(200, {"exit_code": result.exit_code, "events": result.events, "report": result.report})
