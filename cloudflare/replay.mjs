import { DurableObject } from "cloudflare:workers";
import { recordings, createTable, reserve, live } from "./generated.mjs";

export class Quota extends DurableObject {
  async reserveDecision() {
    if (!live?.enabled(this.env.GROQ_API_KEY, live.start)) throw new Error("Live unavailable");
    return live.reserveDecision(this.ctx.storage.sql, {createTable, reserve});
  }

  async reserveRun() {
    const sql = this.ctx.storage.sql;
    sql.exec(createTable);
    return sql.exec(reserve, "run", Math.floor(Date.now() / 60000), 10).toArray().length === 1;
  }
}

const reply = (status, body) => Response.json(body, {
  status,
  headers: { "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff" }
});

export default {
  async fetch(request, env) {
    const { pathname, origin } = new URL(request.url);
    const active = live?.enabled(env.GROQ_API_KEY, live.start);
    if (pathname === "/api/config" && request.method === "GET") {
      const config = { environment: "mock", planners: ["rule"], replay: true };
      if (active) config.decision_limit = 24;
      return reply(200, config);
    }
    const decision = pathname === "/api/decision" || pathname === "/api/choice";
    if (decision && !active) {
      return reply(403, { error: "Live decisions are disabled in this preview." });
    }
    if ((!decision && pathname !== "/api/run") || request.method !== "POST") {
      return reply(404, { error: "Not found." });
    }
    const source = request.headers.get("Origin");
    if (source && source !== origin) return reply(403, { error: "Request origin is not allowed." });
    const length = Number(request.headers.get("Content-Length"));
    const invalid = () => reply(400, { error: "Invalid request." });
    if (!(length > 0 && length <= 1024) ||
        request.headers.get("Content-Type")?.split(";")[0] !== "application/json") return invalid();
    const body = await request.json().catch(() => null);
    if (decision) {
      const limiter = { reserveDecision: () => env.LIMITER.getByName("shared").reserveDecision() };
      return live.decide(pathname, body, live.cases, limiter,
        (payload, signal) => live.complete(env.GROQ_API_KEY, payload, signal));
    }
    if (!body || Object.keys(body).length !== 3 || typeof body.scenario !== "string" ||
        !Object.hasOwn(recordings, body.scenario) || typeof body.inject_failure !== "boolean" ||
        !Object.hasOwn(body, "planner")) return invalid();
    if (body.planner !== "rule") return reply(403, { error: "Only rules are available." });
    try {
      const allowed = await env.LIMITER.getByName("shared").reserveRun();
      if (allowed !== true) return reply(429, { error: "Demo limit reached. Please wait a minute." });
    } catch {
      return reply(503, { error: "Could not check the request limit." });
    }
    return reply(200, recordings[body.scenario][Number(body.inject_failure)]);
  }
};
