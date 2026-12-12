// Online4Tech Feeds: tidy event names with Workers AI.
// Needs a Workers AI binding called AI. Optional KV binding TITLES
// keeps results so each name is written once.
const MODEL = "@cf/meta/llama-3.3-70b-instruct-fp8-fast";
const PROMPT = `You label satellite TV feeds. For each numbered source text
write a short event name in Arabic ("ar") and in English ("en"), at most 50
characters each. Use only what the text says: never add teams, competitions,
dates or results that are not in it. If the text is only a technical code,
return empty strings for it. Answer with JSON only:
{"items":[{"n":1,"ar":"...","en":"..."}]}`;

export default {
  async fetch(request, env) {
    if (request.method !== "POST") return new Response("ok");
    const raw = await request.text();
    if (raw.length > 8000) return new Response("too large", { status: 413 });
    let titles;
    try {
      titles = JSON.parse(raw).titles;
    } catch {
      return new Response("bad json", { status: 400 });
    }
    if (!Array.isArray(titles)) return new Response("bad input", { status: 400 });
    titles = titles.filter((t) => typeof t === "string" && t.length < 300).slice(0, 20);

    const items = {};
    const missing = [];
    for (const t of titles) {
      const hit = env.TITLES && (await env.TITLES.get(t, "json"));
      if (hit) items[t] = hit;
      else missing.push(t);
    }
    if (missing.length) {
      const out = await env.AI.run(MODEL, {
        messages: [
          { role: "system", content: PROMPT },
          { role: "user", content: missing.map((t, i) => `${i + 1}. ${t}`).join("\n") },
        ],
        max_tokens: 2000,
        temperature: 0,
      });
      for (const row of parse(out.response)) {
        const source = missing[row.n - 1];
        if (!source || typeof row.ar !== "string" || typeof row.en !== "string") continue;
        items[source] = { ar: row.ar.slice(0, 80), en: row.en.slice(0, 80) };
        if (env.TITLES) {
          await env.TITLES.put(source, JSON.stringify(items[source]), { expirationTtl: 604800 });
        }
      }
    }
    return Response.json({ items });
  },
};

function parse(reply) {
  try {
    const data = typeof reply === "string"
      ? JSON.parse(reply.slice(reply.indexOf("{"), reply.lastIndexOf("}") + 1))
      : reply;
    return Array.isArray(data.items) ? data.items : [];
  } catch {
    return [];
  }
}
