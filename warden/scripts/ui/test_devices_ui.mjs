/* Render the Devices page and the dashboard's Reset button for real, in jsdom.
 *
 * What matters here is that every lever sends what the server expects: unblocking ONE
 * service on ONE device until the 8pm reset or for 2 hours, putting it back, moving a
 * device a warning says has moved, bringing an unknown address under control or
 * leaving it alone — and that Reset shows the server's own preview before it acts.
 *
 *   MSYS_NO_PATHCONV=1 docker run --rm -v "$PWD/web:/web:ro" -v "$PWD/scripts/ui:/src:ro" \
 *     node:22-alpine sh -c "mkdir /work && cp /src/*.mjs /work && cd /work && \
 *     npm i jsdom --silent && node test_devices_ui.mjs"
 */
import { JSDOM, VirtualConsole } from "jsdom";
import { readFileSync } from "node:fs";

const WEB = process.env.WEB_DIR || "/web";
const html = readFileSync(`${WEB}/index.html`, "utf8");
const appJs = readFileSync(`${WEB}/static/js/app.js`, "utf8");
const iso = (msAgo) => new Date(Date.now() - msAgo).toISOString();

const PARENT = { enabled: true, public_view: true, user: "cliff", can_control: true,
                 can_run: true, role: "parent", accounts: 1 };
const SVCS = [{ id: "youtube", name: "YouTube", icon: "youtube" },
              { id: "netflix", name: "Netflix", icon: "film" },
              { id: "disneyplus", name: "Disney+", icon: "film" }];
const config = {
  adguard: { url: "http://x" }, compiler: { backend: "x", model: "m", eval_model: "m" },
  auth: PARENT, groups: [{ name: "kids", services: SVCS }, { name: "tv", services: SVCS }],
  services: SVCS.map((s) => ({ ...s, groups: ["kids", "tv"] })),
  subjects: [], sources: [], signals: [], quick_actions: [],
};
const STATE = {
  adguard: { reachable: true, mode: "live", protection_enabled: true, url: "http://x" },
  groups: [{ name: "tv", services: SVCS.map((s) => ({ ...s, state: "blocked" })),
             clients: [{ name: "Living Room TV", ids: ["10.7.11.151"], exists_in_adguard: true }] }],
  updated_at: iso(0), holds: { "tv/youtube": { state: "allowed" } },
  unblocks: { "Living Room TV": [{ service: "disneyplus", until: "reset", expires_at: iso(-3600e3) }] },
};
const DEVICES = {
  devices: [
    { name: "Living Room TV", ids: ["10.7.11.151"], tags: ["device_tv"], group: "tv",
      blocked_services: ["youtube", "netflix"], managed_total: 3,
      unblocks: [{ client: "Living Room TV", service: "disneyplus", until: "reset",
                   expires_at: iso(-3600e3), actor: "user:asta" }],
      identity: { macs: ["aa:bb:cc:00:00:01"], hostname: "samsung", kind: "Samsung TV", randomised: [] } },
    { name: "surfacelaptop7", ids: ["10.7.11.54"], tags: ["user_child"], group: "kids",
      discovered: true, blocked_services: ["youtube", "netflix", "disneyplus"], managed_total: 3,
      unblocks: [], identity: { macs: [], hostname: "surface", kind: "Windows PC", randomised: [] } },
    { name: "Shield", ids: ["10.7.11.30"], tags: ["device_tv"], group: null, unmanaged: true,
      blocked_services: [], unblocks: [] },
    { name: "Occulus Quest", ids: ["10.7.11.196"], tags: [], group: null, blocked_services: [], unblocks: [] },
  ],
  groups: { kids: SVCS, tv: SVCS }, until: ["reset", "2h"],
  issues: [{ kind: "silent", device: "surfacelaptop7", severity: "warn",
             text: "surfacelaptop7 hasn't used DNS at 10.7.11.54 since 22 Oct.", move_to: ["10.7.11.160"] }],
  unknown: [{ ip: "10.7.11.166", mac: "da:00:00:00:00:09", randomised_mac: true, hostname: "",
              looks_like: "Fire TV / Fire tablet", family: "tv", lookups: 300, last_seen: iso(60e3),
              streams: { disneyplus: [39, 0] }, key: "mac:da:00:00:00:00:09", watchable: true }],
  ignored: [], moves: [{ device: "Living Room TV", from: ["10.7.11.155"], to: ["10.7.11.151"], at: iso(3600e3) }],
  watch: { last_run: iso(60e3), following: false, querylog: true,
           leases: { configured: true, ok: false, error: "set PFSENSE_SSH_USER and PFSENSE_SSH_PASS in .env", count: 0 } },
};
const PREVIEW = { holds: [{ switch: "tv/youtube", state: "allowed" }],
                  unblocks: [{ client: "Living Room TV", service: "disneyplus" }], timers: [],
                  changes: [{ device: "Living Room TV", service: "youtube", to: "blocked", by: "8pm switch-off" }],
                  unchanged: 4, unknown: [], rules: ["8pm switch-off"] };

const problems = [];
function must(cond, msg) { if (!cond) problems.push(msg); else console.log("  PASS  " + msg); }
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function boot(view) {
  const errors = [];
  const vc = new VirtualConsole();
  vc.on("jsdomError", (e) => errors.push("jsdomError: " + (e.stack || e.message)));
  vc.on("error", (...a) => errors.push("console.error: " + a.join(" ")));
  const dom = new JSDOM(html, { runScripts: "outside-only", url: "http://localhost/",
                                virtualConsole: vc, pretendToBeVisual: true });
  const { window } = dom;
  const calls = [];
  const routes = {
    "/api/config": config, "/api/state": STATE, "/api/status": STATE.adguard,
    "/api/hosts/services": [], "/api/devices": DEVICES, "/api/actions/reset": PREVIEW,
    "POST /api/actions/reset": { ...PREVIEW, failed: [] },
    "POST /api/devices/unblock": { ok: true }, "DELETE /api/devices/unblock": { ok: true },
    "POST /api/devices/move": { ok: true }, "POST /api/devices/manage": { ok: true },
    "POST /api/devices/ignore": { ok: true }, "POST /api/devices/watch": { ok: true },
  };
  window.fetch = async (url, opts = {}) => {
    const full = String(url).replace(/^https?:\/\/[^/]+/, "");
    const method = (opts.method || "GET").toUpperCase();
    calls.push({ at: `${method} ${full}`, body: opts.body ? JSON.parse(opts.body) : null });
    const path = full.split("?")[0];
    const body = routes[method === "GET" ? path : `${method} ${path}`];
    if (body === undefined)
      return { ok: false, status: 404, statusText: "x", text: async () => JSON.stringify({ detail: "not stubbed: " + path }) };
    return { ok: true, status: 200, statusText: "OK", text: async () => JSON.stringify(body) };
  };
  class FakeWS {
    constructor() { window.__ws = this; this.readyState = 0;
                    setTimeout(() => { this.readyState = 1; this.onopen && this.onopen(); }, 0); }
    send() {} close() {}
  }
  window.WebSocket = FakeWS;
  window.__confirms = [];
  window.confirm = (msg) => { window.__confirms.push(msg); return true; };
  window.prompt = (msg, dflt) => (msg.includes("Name it") ? "Fire TV" : "the printer");
  window.requestAnimationFrame = (fn) => setTimeout(fn, 0);
  window.scrollTo = () => {};
  window.matchMedia = () => ({ matches: false, addListener() {}, removeListener() {},
                               addEventListener() {}, removeEventListener() {} });
  window.eval(appJs);
  window.document.dispatchEvent(new window.Event("DOMContentLoaded"));
  await sleep(150);
  const click = async (el) => { el.dispatchEvent(new window.MouseEvent("click", { bubbles: true })); await sleep(120); };
  if (view) { await click(window.document.querySelector(`[data-view="${view}"]`)); await sleep(150); }
  return { window, doc: window.document, calls, errors, click };
}
const btn = (root, text) => [...root.querySelectorAll("button")].find((b) => b.textContent.trim() === text);
const last = (calls, at) => [...calls].reverse().find((c) => c.at === at);

// ── the dashboard ──────────────────────────────────────────────────────────
console.log("-- dashboard: Reset, and hand-unblock badges ------------------");
{
  const { doc, window, calls, errors, click } = await boot();
  const reset = [...doc.querySelectorAll("button")].find((b) => b.textContent.includes("Reset to the rules"));
  must(!!reset, "a parent gets a Reset button with the quick actions");
  must(reset && reset.textContent.includes("2 by hand"), "…saying how many controls are set by hand (1 hold + 1 unblock)");
  const chip = [...doc.querySelectorAll(".client-chip")].find((c) => c.textContent.includes("Living Room TV"));
  must(chip && chip.textContent.includes("✋ Disney+"), "the TV's chip shows Disney+ unblocked by hand on it");
  await click(reset);
  await sleep(150);
  must(calls.some((c) => c.at === "GET /api/actions/reset"), "pressing Reset first fetches the preview");
  const msg = window.__confirms[0] || "";
  must(msg.includes("1 hand-set switch") && msg.includes("Disney+") === false && msg.includes("disneyplus on Living Room TV"),
       "…and the confirmation lists what it clears");
  must(msg.includes("Living Room TV: youtube → blocked") && msg.includes("8pm switch-off"),
       "…and what it puts back, naming the rule");
  must(calls.some((c) => c.at === "POST /api/actions/reset"), "confirming it resets");
  must(errors.length === 0, "no script errors on the dashboard" + (errors.length ? ": " + errors.join(" | ") : ""));
}

// ── the Devices page ───────────────────────────────────────────────────────
console.log("-- devices page ------------------------------------------------");
{
  const { doc, window, calls, errors, click } = await boot("devices");
  const view = doc.getElementById("view");
  must(view.querySelector(".watch-line")?.textContent.includes("PFSENSE_SSH_USER"),
       "the page says it isn't following by MAC yet, and what's missing");
  const issue = view.querySelector(".issue-card");
  must(issue && issue.textContent.includes("hasn't used DNS"), "a warning card for the quiet laptop");
  await click(btn(issue, "It's at 10.7.11.160 — move it"));
  must(last(calls, "POST /api/devices/move")?.body?.ip === "10.7.11.160", "…whose button moves it there");

  const cards = [...view.querySelectorAll(".device-card")];
  must(cards.length === 2, `two managed devices, as cards (got ${cards.length})`);
  const tv = cards.find((c) => c.textContent.includes("Living Room TV"));
  must(tv.textContent.includes("MAC aa:bb:cc:00:00:01") && tv.textContent.includes("“samsung”"),
       "the TV shows its MAC and hostname");
  const disney = [...tv.querySelectorAll(".svc-cell")].find((c) => c.textContent.includes("Disney+"));
  must(disney.classList.contains("is-hand") && disney.textContent.includes("until the 8pm reset"),
       "Disney+ on the TV: unblocked by hand, until the 8pm reset");
  await click(btn(disney, "re-block"));
  const rb = last(calls, "DELETE /api/devices/unblock");
  must(rb && rb.body.client === "Living Room TV" && rb.body.services.join() === "disneyplus",
       "…'re-block' ends just that one");
  const yt = [...tv.querySelectorAll(".svc-cell")].find((c) => c.textContent.includes("YouTube"));
  await click(btn(yt, "until 8pm"));
  const ub = last(calls, "POST /api/devices/unblock");
  must(ub && ub.body.services.join() === "youtube" && ub.body.until === "reset",
       "a blocked service's 'until 8pm' unblocks just it, until the reset");
  const yt2 = [...doc.querySelectorAll(".device-card .svc-cell")].find((c) => c.textContent.includes("YouTube"));
  await click(btn(yt2, "2h"));
  must(last(calls, "POST /api/devices/unblock")?.body?.until === "2h", "…and '2h' for two hours");
  const laptop = [...doc.querySelectorAll(".device-card")].find((c) => c.textContent.includes("surfacelaptop7"));
  must(laptop.textContent.includes("no MAC yet"), "a device with no MAC yet says so");
  await click(btn(laptop, "Everything until 8pm"));
  const all = last(calls, "POST /api/devices/unblock");
  must(all && all.body.client === "surfacelaptop7" && all.body.services.length === 0,
       "'Everything until 8pm' sends no services — all of them");

  const sortRow = [...doc.querySelectorAll(".device-row")].find((r) => r.textContent.includes("10.7.11.166"));
  must(sortRow && sortRow.textContent.includes("Fire TV / Fire tablet") && sortRow.textContent.includes("Disney+ 39"),
       "to sort: the Fire tablet, what it looks like and what it streams");
  must(sortRow.textContent.includes("(private address)"), "…noting its MAC is a private one");
  await click(btn(sortRow, "tv"));
  const mg = last(calls, "POST /api/devices/manage");
  must(mg && mg.body.ip === "10.7.11.166" && mg.body.group === "tv" && mg.body.name === "Fire TV",
       "'tv' brings it under control, named");
  const sortRow2 = [...doc.querySelectorAll(".device-row")].find((r) => r.textContent.includes("10.7.11.166"));
  await click(btn(sortRow2, "Leave alone"));
  const ig = last(calls, "POST /api/devices/ignore");
  must(ig && ig.body.key === "mac:da:00:00:00:00:09" && ig.body.note === "the printer",
       "'Leave alone' remembers it by MAC, with the note");

  const shield = [...doc.querySelectorAll(".device-row")].find((r) => r.textContent.includes("Shield"));
  must(shield && shield.textContent.includes("always allowed") && !btn(shield, "tv"),
       "the Shield: always allowed, with nothing to press");
  const quest = [...doc.querySelectorAll(".device-row")].find((r) => r.textContent.includes("Occulus Quest"));
  await click(btn(quest, "kids"));
  const mq = last(calls, "POST /api/devices/manage");
  must(mq && mq.body.client === "Occulus Quest" && mq.body.group === "kids",
       "a known-but-unmanaged AdGuard client can be brought into a group");
  must(errors.length === 0, "no script errors on the Devices page" + (errors.length ? ": " + errors.join(" | ") : ""));
}

if (problems.length) {
  console.log("\nFAILED:\n  - " + problems.join("\n  - "));
  process.exit(1);
}
console.log("\nALL DEVICES UI CHECKS PASS");
