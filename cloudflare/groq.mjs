// Only compiled into a live build. No request fields control the destination or model.
export function enabled(key, start, now = Date.now()) {
  return typeof key === "string" && key.length > 0 && Number.isSafeInteger(start) &&
    start > 0 && now >= start;
}

export async function complete(key, request, signal) {
  const response = await fetch("https://api.groq.com/openai/v1/chat/completions", {
    method: "POST",
    redirect: "manual",
    signal,
    headers: {Authorization: "Bearer " + key, "Content-Type": "application/json"},
    body: JSON.stringify({...request, reasoning_effort: "low", max_completion_tokens: 512})
  });
  if (!response.ok) {
    const type = response.headers.get("Content-Type")?.includes("application/json") ? "json" : "other";
    console.warn("groq http", response.status, type);
    throw new Error("Provider unavailable");
  }
  return response.json();
}
