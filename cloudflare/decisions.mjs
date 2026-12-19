// Shared by both live routes in the optional Groq build.
const headers = { "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff" };
const fail = (status, error) => Response.json({ error }, { status, headers });
const own = (object, key) => Object.hasOwn(object, key);

// Keep the existing Python date.toordinal() period format for SQLite.
export function reserveDecision(sql, statements, now = Date.now()) {
  const day = 719163 + Math.floor(now / 86400000);
  sql.exec(statements.createTable);
  const rows = sql.exec(statements.reserve, "decision", day, 24).toArray();
  if (rows.length === 0) return false;
  if (rows.length !== 1 || !Number.isInteger(rows[0].used) ||
      rows[0].used < 1 || rows[0].used > 24) throw new Error("Unverified counter");
  return true;
}

function match(path, body, cases) {
  if (!body || typeof body !== "object" || Array.isArray(body)) return;
  const keys = Object.keys(body).sort().join(",");
  if (path === "/api/choice" && keys === "case,provider" && body.provider === "groq" &&
      typeof body.case === "string" && own(cases.cart, body.case)) {
    return cases.cart[body.case];
  }
  if (path === "/api/decision" && keys === "completed,inject_failure,scenario" &&
      typeof body.scenario === "string" && own(cases.settings, body.scenario) &&
      typeof body.inject_failure === "boolean" && Number.isInteger(body.completed) &&
      body.completed >= 0 && body.completed <= 20) {
    return cases.settings[body.scenario][Number(body.inject_failure)][body.completed];
  }
}

// Both endpoints use the same durable counter. Caller supplies the provider transport.
export async function decide(path, body, cases, limiter, complete) {
  const item = match(path, body, cases);
  if (!item) return fail(400, "Unknown scenario or playback position.");
  try {
    const allowed = await limiter.reserveDecision();
    if (allowed === false) return fail(429, "Daily limit reached. Try again at midnight UTC.");
    if (allowed !== true) throw new Error();
  } catch {
    return fail(503, "Could not check the daily limit.");
  }
  const start = Date.now();
  let stage = "transport";
  try {
    const response = await complete(item.request, AbortSignal.timeout(15000));
    stage = "envelope";
    if (response.model !== item.request.model || response.choices.length !== 1) throw new Error();
    const text = response.choices[0].message.content;
    stage = "content";
    if (typeof text !== "string" || text.length > 256) throw new Error();
    if (!/^\s*\{\s*"(action|control)"\s*:\s*(?:null|"(?:[^"\\]|\\.)*")\s*\}\s*$/.test(text)) throw new Error();
    const parsed = JSON.parse(text);
    const field = path === "/api/choice" ? "control" : "action";
    if (Object.keys(parsed).length !== 1 || !own(parsed, field)) throw new Error();
    const value = parsed[field];
    if (typeof value !== "string" && !(field === "control" && value === null)) throw new Error();
    if (field === "control" && value !== null && !["A","B","C"].includes(value)) throw new Error();
    stage = "selection";
    if (!own(item.results, value)) throw new Error();
    return Response.json({ ...item.results[value], model: response.model, latency_ms: Date.now() - start }, { headers });
  } catch {
    console.warn("groq failure", stage);
    return fail(502, "No valid reply. The attempt was reserved. No action was taken.");
  }
}
