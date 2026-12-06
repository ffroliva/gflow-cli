// Record one Flow Music generation as a redacted HAR through an ego lite task space (CDP Network).
// Plan: docs/superpowers/plans/2026-12-05-audio-spikes/PLAN.md, Task 7. Spends one song of credits.
// Run: ego-browser nodejs -e "await import('file:///<absolute path to this file>')"
// Optional local dependency: ego-browser (ego lite); any CDP-attached Chrome with the same script works.
// The ego lite profile must already be signed in to Flow Music. Output: _spike_out/ego/ (gitignored).
const fs = await import("node:fs/promises");
const { fileURLToPath } = await import("node:url");
const OUT = fileURLToPath(new URL("./_spike_out/ego/", import.meta.url));
await fs.mkdir(OUT, { recursive: true });
const PROMPT = "Short calm ambient piano instrumental, no vocals, about 30 seconds.";
const SECRET = /token|secret|password|apikey|api_key|cookie|signature|credential|auth/i;
const WANTED = /flowmusic\.app\/__api|sb\.flowmusic\.app|producer-app-public/;

const stripQ = (u) => u.split("?")[0];
const qKeys = (u) => { try { return [...new URL(u).searchParams.keys()]; } catch { return []; } };
function redact(v, key = "") {
  if (key && SECRET.test(key) && (v === null || typeof v !== "object")) return "<redacted>";
  if (Array.isArray(v)) return v.slice(0, 50).map((x) => redact(x, key));
  if (v && typeof v === "object") return Object.fromEntries(Object.entries(v).map(([k, x]) => [k, redact(x, k)]));
  if (typeof v === "string") {
    if (/^eyJ[\w-]+\.[\w-]+\.[\w-]+/.test(v)) return "<jwt>";
    if (/^https?:\/\//.test(v)) return stripQ(v);
    return v.slice(0, 2000);
  }
  return v;
}
function redactText(text, mime = "") {
  if (!text) return text;
  if (/json/.test(mime)) { try { return JSON.stringify(redact(JSON.parse(text))); } catch {} }
  if (/event-stream/.test(mime)) {
    return text.split("\n").map((line) => {
      if (!line.startsWith("data:")) return line;
      try { return "data: " + JSON.stringify(redact(JSON.parse(line.slice(5)))); } catch { return line.slice(0, 2000); }
    }).join("\n");
  }
  if (/form-data|x-www-form/.test(mime) || mime === "") {
    return text.replace(/(eyJ[\w-]+\.[\w-]+\.[\w-]+)/g, "<jwt>").slice(0, 20000);
  }
  return text.slice(0, 20000);
}
const hdrs = (h = {}) => Object.entries(h).map(([name, value]) => ({ name, value: SECRET.test(name) ? "<redacted>" : (/^(referer|location)$/i.test(name) ? String(value).split("?")[0] : String(value)).slice(0, 300) }));

const task = await taskSpace("flow music generation recording");
const page = (await task.pages())[0] ?? (await task.adopt((await task.tabs())[0].page));
await page.cdp("Network.enable", { maxPostDataSize: 1048576 });
await page.goto("https://www.flowmusic.app/", { timeout: 30000 });
await page.waitForSelector('loc=role:textbox[name="Chat message"]', { state: "visible", timeout: 30000 });
await page.events();

try { await page.click('loc=role:button[name="No thanks"]', { label: "dismiss cookie banner" }); await page.waitForTimeout(1000); } catch {}
await page.events();
const reqs = new Map();
const t0 = Date.now();
function absorb(evs) {
  for (const { method, params: p } of evs) {
    if (method === "Network.requestWillBeSent" && WANTED.test(p.request.url)) {
      reqs.set(p.requestId, { id: p.requestId, t: (Date.now() - t0) / 1000, request: p.request });
    }
    const r = reqs.get(p?.requestId);
    if (!r) continue;
    if (method === "Network.responseReceived") r.response = p.response;
    if (method === "Network.loadingFinished") r.finished = true;
    if (method === "Network.loadingFailed") r.failed = p.errorText;
  }
}

await page.fill('loc=role:textbox[name="Chat message"]', PROMPT);
await page.click('button[aria-label="Send message"]', { label: "send song prompt" });

let clipSeen = 0;
for (let i = 0; i < 150; i++) {
  await page.waitForTimeout(2000);
  absorb(await page.events());
  const clip = [...reqs.values()].some((r) => /producer-app-public\/clips\/.+\.(m4a|mp3|wav)/.test(r.request.url));
  if (clip && !clipSeen) clipSeen = i;
  if (clipSeen && i - clipSeen >= 5) break;
}

const entries = [];
for (const r of reqs.values()) {
  const mime = r.response?.mimeType ?? "";
  let post = r.request.postData;
  if (r.request.hasPostData && !post) {
    try { post = (await page.cdp("Network.getRequestPostData", { requestId: r.id })).postData; } catch {}
  }
  let body = null;
  if (r.finished && /json|event-stream|text/.test(mime)) {
    try { body = (await page.cdp("Network.getResponseBody", { requestId: r.id })).body; } catch (e) { body = `<unavailable: ${e.message?.slice(0, 80)}>`; }
  }
  const reqMime = r.request.headers?.["Content-Type"] ?? r.request.headers?.["content-type"] ?? "";
  entries.push({
    t: r.t,
    request: { method: r.request.method, url: stripQ(r.request.url), queryKeys: qKeys(r.request.url), headers: hdrs(r.request.headers), postData: post ? { mimeType: reqMime, text: redactText(post, reqMime) } : undefined },
    response: r.response ? { status: r.response.status, mimeType: mime, headers: hdrs(r.response.headers), content: { text: redactText(body, mime) } } : { failed: r.failed ?? "no response" },
  });
}
const stamp = new Date().toISOString().replace(/[:.]/g, "-");
const file = OUT + `flow_music_generation_${stamp}.har.json`;
await fs.writeFile(file, JSON.stringify({ log: { version: "1.2-redacted", creator: { name: "ego-lite spike" }, entries } }, null, 1));
console.log({ taskSpaceId: task.spaceId, entries: entries.length, clipSeen: Boolean(clipSeen), file });
console.log(entries.map((e) => `${e.t.toFixed(1)} ${e.request.method} ${e.request.url.replace(/^https:\/\/[^/]+/, "")} -> ${e.response.status ?? e.response.failed}`).join("\n"));
