import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { decide, reserveDecision } from "../cloudflare/decisions.mjs";

const cases = JSON.parse(readFileSync(0, "utf8"));
const choice = "/api/choice", decision = "/api/decision";
const cart = { provider: "groq", case: "original" };
const wifi = { scenario: "wifi", completed: 3, inject_failure: true };
const allow = { reserveDecision: async () => true };
let calls = 0;
const provider = text => async (request, signal) => {
  calls++;
  assert.equal(request.model, "openai/gpt-oss-20b");
  assert(!signal.aborted);
  assert(!Object.hasOwn(request, "results"));
  return { model: request.model, choices: [{ message: { content: text } }] };
};

for (const [path, body] of [
  [decision, {...wifi, completed: 6}], [decision, {...wifi, completed: false}],
  [decision, {...wifi, scenario: "__proto__"}], [choice, {...cart, provider: "openai"}],
  [choice, {...cart, prompt: "arbitrary input"}], [choice, {...cart, case: "constructor"}],
]) {
  const response = await decide(path, body, cases, {reserveDecision: () => assert.fail()}, provider(""));
  assert.equal(response.status, 400);
}
for (const [reserveDecision, status] of [
  [() => false, 429], [() => undefined, 503], [() => 1, 503], [() => { throw Error(); }, 503]
]) {
  for (const [path, body] of [[choice, cart], [decision, wifi]]) {
    assert.equal((await decide(path, body, cases, {reserveDecision}, provider(""))).status, status);
  }
}
assert.equal(calls, 0);

async function check(path, body, proposal, expected) {
  const response = await decide(path, body, cases, allow, provider(JSON.stringify(proposal)));
  assert.equal(response.status, 200);
  const { model, latency_ms, ...result } = await response.json();
  assert.equal(model, "openai/gpt-oss-20b");
  assert(latency_ms >= 0);
  assert.deepEqual(result, expected);
}
for (const [scenario, variants] of Object.entries(cases.settings)) {
  for (const [fault, positions] of variants.entries()) {
    for (const [completed, item] of positions.entries()) {
      const body = {scenario, completed, inject_failure: Boolean(fault)};
      const actions = item.request.response_format.json_schema.schema.properties.action.enum;
      assert.deepEqual(actions, Object.keys(item.results));
      for (const action of actions) await check(decision, body, {action}, item.results[action]);
    }
  }
}
for (const [name, item] of Object.entries(cases.cart)) {
  for (const control of ["A","B","C",null]) {
    await check(choice, {...cart, case:name}, {control}, item.results[control]);
  }
}
console.log(calls, "verified choices");
const before = calls;
for (const bad of ['{"control":"A","control":"B"}', '{"control":"null"}', '{"control":"D"}', "not JSON"]) {
  assert.equal((await decide(choice, cart, cases, allow, provider(bad))).status, 502);
}
assert.equal(calls, before + 4);
const result = await decide(decision, wifi, cases, allow, provider('{"action":"Buy"}'));
assert.equal(result.status, 502);
console.log("Invalid inputs, quota denial, outages and invalid replies passed");

// SQL behavior is separately exercised against a persistent SQLite file by pytest.
const statements = {createTable:"create", reserve:"reserve"};
const attempts = [];
const sql = {exec(query, ...args) {
  if (query === "create") return;
  assert.equal(query, "reserve");
  attempts.push(args);
  return {toArray: () => [{used: 24}]};
}};
assert.equal(reserveDecision(sql, statements, Date.UTC(2026,11,31,23,59,59)), true);
assert.equal(reserveDecision(sql, statements, Date.UTC(2027,0,1)), true);
assert.deepEqual(attempts, [["decision",739981,24],["decision",739982,24]]);
const storage = rows => ({exec: () => ({toArray: () => rows})});
assert.equal(reserveDecision(storage([]), statements), false);
assert.throws(() => reserveDecision(storage([{used:25}]), statements));
assert.throws(() => reserveDecision(storage([{used:true}]), statements));
assert.throws(() => reserveDecision(storage([{},{}]), statements));
console.log("UTC rollover, exhausted limit and malformed storage replies passed");

import {enabled, complete} from "../cloudflare/groq.mjs";
const midnight = Date.UTC(2026, 11, 19);
for (const key of [undefined, "", null]) assert.equal(enabled(key, midnight, midnight), false);
assert.equal(enabled("fake", midnight, midnight - 1), false);
assert.equal(enabled("fake", midnight, midnight), true);
assert.equal(enabled("fake", NaN, midnight), false);
const originalFetch = globalThis.fetch;
let sends = 0;
try {
  globalThis.fetch = async (url, init) => {
    sends++;
    assert.equal(url, "https://api.groq.com/openai/v1/chat/completions");
    assert.equal(init.redirect, "manual");
    assert.equal(init.headers.Authorization, "Bearer fake");
    assert.equal(JSON.parse(init.body).model, "openai/gpt-oss-20b");
    return new Response("private provider error", {status: 302, headers: {Location:"https://example.invalid"}});
  };
  await assert.rejects(complete("fake", cases.cart.original.request, AbortSignal.timeout(1000)),
    {message: "Provider unavailable"});
  assert.equal(sends, 1);
} finally {
  globalThis.fetch = originalFetch;
}
console.log("Activation, secret gating and single provider request passed");
