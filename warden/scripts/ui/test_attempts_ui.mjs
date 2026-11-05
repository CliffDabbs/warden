/* Render the Attempts view for real, in jsdom, against canned API replies.
 *
 * The page is one renderer over one payload, and a throw inside it leaves the tab
 * blank in a browser with nothing in any Python test to notice. So: render it as a
 * parent with a payload that exercises every branch (managed / unmanaged / IP-only
 * devices, a tracker-only row, the AdGuard-log warnings, the silent list), check the
 * filters work and stay usable read-only, then render it as a signed-out viewer, who
 * must get a sign-in prompt rather than an error toast.
 *
 * Run it in a throwaway container from the `warden/` directory (node isn't on the host):
 *
 *   MSYS_NO_PATHCONV=1 docker run --rm -v "$PWD/web:/web:ro" -v "$PWD/scripts/ui:/work" \
 *     -w /work node:22-alpine sh -c "npm i jsdom --silent && node test_attempts_ui.mjs"
 *
 * WEB_DIR overrides where index.html and static/js/app.js are read from.
 */
import { JSDOM, VirtualConsole } from "jsdom";
import { readFileSync } from "node:fs";

const WEB = process.env.WEB_DIR || "/web";
const html = readFileSync(`${WEB}/index.html`, "utf8");
const appJs = readFileSync(`${WEB}/static/js/app.js`, "utf8");

const now = Date.now();
const iso = (msAgo) => new Date(now - msAgo).toISOString();
const hourIso = (hAgo) => { const d = new Date(now - hAgo * 3600e3); d.setUTCMinutes(0, 0, 0); return d.toISOString(); };

const HOURS = Array.from({ length: 25 }, (_, i) => hourIso(24 - i));   // what report() sends
const ATTEMPTS = {
  window_hours: 24, since: hourIso(24), now: iso(0), timeline_unit: "hour", slots: HOURS,
  stats_available: true, stats_hours: 24,
  collector: {
    state: "collecting", mode: "live", enabled: true, poll_seconds: 15, keep_days: 30,
    since: iso(3 * 3600e3), last_poll_at: iso(5e3), last_ok_at: iso(5e3), last_error: "",
    failures: 0, rows_counted: 1286, gaps: [{ from: iso(7200e3), to: iso(7000e3), reason: "x" }],
    gap_seconds_24h: 200,
    watching: { groups: ["streaming"], extra: ["youtube"], ignored: [] },
    adguard_log: { read: true, enabled: true, interval_days: 7, anonymised: false,
                   ignored: ["api.bitget.com.cdn.cloudflare.net"], ignored_enabled: false,
                   saved_log_newest: "2026-09-15T21:09:12+00:00" },
  },
  services: [
    { id: "netflix", name: "Netflix", group: "streaming", warden_switch: true, devices: 2,
      allowed: 3, blocked: 1, unmanaged_allowed: 1 },
    { id: "tiktok", name: "TikTok", group: "social_network", warden_switch: false, devices: 1,
      allowed: 4, blocked: 0, unmanaged_allowed: 1 },
    { id: "youtube", name: "YouTube", group: "streaming", warden_switch: true, devices: 1,
      allowed: 0, blocked: 9, unmanaged_allowed: 0 },
  ],
  rows: [
    { client: "10.7.11.168", name: null, name_source: "ip", adguard_client: null, group: null,
      managed: false, looks_like: "TV or streaming box", service: "netflix", service_name: "Netflix",
      allowed: 3, blocked: 1, tracker: 2, restricted: 0, first_seen: iso(3600e3), last_seen: iso(60e3),
      hours_active: 2, top_domains: ["nrdp26.prod.ftl.netflix.com"],
      timeline: [[hourIso(1), 1, 0], [hourIso(0), 2, 1]] },
    { client: "10.7.11.163", name: "astasurface.home.arpa", name_source: "rDNS", adguard_client: null,
      group: null, managed: false, looks_like: "Windows PC", service: "tiktok", service_name: "TikTok",
      allowed: 4, blocked: 0, tracker: 0, restricted: 0, first_seen: iso(7200e3), last_seen: iso(120e3),
      hours_active: 1, top_domains: ["www.tiktok.com"], timeline: [[hourIso(2), 4, 0]] },
    { client: "10.7.11.31", name: "Asta iPad", name_source: "client", adguard_client: "Asta iPad",
      group: "kids", managed: true, looks_like: "Apple device", service: "youtube", service_name: "YouTube",
      allowed: 0, blocked: 9, tracker: 0, restricted: 0, first_seen: iso(9000e3), last_seen: iso(300e3),
      hours_active: 3, top_domains: ["www.youtube.com"], timeline: [[hourIso(3), 0, 9]] },
    { client: "10.7.11.30", name: "Shield", name_source: "client", adguard_client: "Shield",
      group: "tv", managed: true, looks_like: null, service: "netflix", service_name: "Netflix",
      allowed: 0, blocked: 0, tracker: 4, restricted: 0, first_seen: iso(9000e3), last_seen: iso(400e3),
      hours_active: 1, top_domains: ["nrdp26.logs.netflix.com"], timeline: [[hourIso(4), 0, 0]] },
    { client: "10.7.11.99", name: "Stored Name", name_source: "client", adguard_client: null,
      group: null, managed: null, looks_like: null, service: "youtube", service_name: "YouTube",
      allowed: 2, blocked: 0, tracker: 0, restricted: 0, first_seen: iso(9500e3), last_seen: iso(500e3),
      hours_active: 1, top_domains: ["www.youtube.com"], timeline: [[hourIso(2), 2, 0]] },
  ],
  devices: [
    { client: "10.7.11.27", name: null, name_source: "ip", adguard_client: null, group: null,
      managed: false, looks_like: null, hints: {}, encrypted_dns: 0, lookups_24h: 555464,
      lookups_seen: 1108, last_seen: iso(1e3), services: [] },
    { client: "10.7.11.162", name: null, name_source: "ip", adguard_client: null, group: null,
      managed: false, looks_like: "Fire TV / Fire tablet", hints: { "Fire TV / Fire tablet": 6 },
      encrypted_dns: 12, lookups_24h: 311, lookups_seen: 107, last_seen: iso(30e3), services: ["tiktok"] },
  ],
  silent: [
    { client: "10.7.11.160", name: null, name_source: "ip", adguard_client: null, group: null,
      managed: false, looks_like: null, last_seen: null },
    { client: "10.7.11.31", name: "Asta iPad", name_source: "client", adguard_client: "Asta iPad",
      group: "kids", managed: true, looks_like: null, last_seen: null },
  ],
};

const PARENT = { enabled: true, public_view: true, user: "cliff", can_control: true,
                 can_run: true, role: "parent", accounts: 1 };
const VIEWER = { enabled: true, public_view: true, user: null, can_control: false,
                 can_run: false, role: "viewer", accounts: 1 };

function config(auth) {
  return {
    adguard: { url: "http://x" }, compiler: { backend: "x", model: "m", eval_model: "m" },
    auth, groups: [{ name: "kids", tag: null, services: [] }],
    services: [{ id: "youtube", name: "YouTube", icon: "youtube", groups: ["kids"] },
               { id: "netflix", name: "Netflix", icon: "film", groups: ["kids"] }],
    subjects: [], sources: [], signals: [], quick_actions: [],
  };
}

const STATE = {
  adguard: { reachable: true, mode: "live", protection_enabled: true, url: "http://x" },
  groups: [], updated_at: iso(0), holds: {},
};

const problems = [];
function must(cond, msg) { if (!cond) problems.push(msg); else console.log("  PASS  " + msg); }
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function boot(auth, attemptsReply, byUrl = {}) {
  const errors = [];
  const vc = new VirtualConsole();
  vc.on("jsdomError", (e) => errors.push("jsdomError: " + (e.stack || e.message)));
  vc.on("error", (...a) => errors.push("console.error: " + a.join(" ")));
  const dom = new JSDOM(html, { runScripts: "outside-only", url: "http://localhost/",
                                virtualConsole: vc, pretendToBeVisual: true });
  const { window } = dom;
  const calls = [];
  const routes = { "/api/config": config(auth), "/api/state": STATE, "/api/status": STATE.adguard,
                   "/api/hosts/services": [], "/api/attempts": attemptsReply };
  window.fetch = async (url) => {
    const full = String(url).replace(/^https?:\/\/[^/]+/, "");
    calls.push(full);
    if (byUrl[full]) {
      await sleep(byUrl[full].delay || 0);
      return { ok: true, status: 200, statusText: "OK", text: async () => JSON.stringify(byUrl[full].body) };
    }
    const path = full.split("?")[0];
    const body = routes[path];
    if (body === undefined)
      return { ok: false, status: 404, statusText: "not stubbed",
               text: async () => JSON.stringify({ detail: "not stubbed: " + path }) };
    if (body && body.__status)
      return { ok: false, status: body.__status, statusText: "x",
               text: async () => JSON.stringify({ detail: body.detail }) };
    return { ok: true, status: 200, statusText: "OK", text: async () => JSON.stringify(body) };
  };
  class FakeWS {
    constructor() { this.readyState = 0; setTimeout(() => { this.readyState = 1; this.onopen && this.onopen(); }, 0); }
    send() {} close() {}
  }
  window.WebSocket = FakeWS;
  window.confirm = () => true;
  window.requestAnimationFrame = (fn) => setTimeout(fn, 0);
  window.cancelAnimationFrame = (id) => clearTimeout(id);
  window.scrollTo = () => {};
  window.matchMedia = () => ({ matches: false, addListener() {}, removeListener() {},
                               addEventListener() {}, removeEventListener() {} });
  window.eval(appJs);
  window.document.dispatchEvent(new window.Event("DOMContentLoaded"));
  await sleep(120);
  const click = async (el) => { el.dispatchEvent(new window.MouseEvent("click", { bubbles: true })); await sleep(60); };
  return { window, doc: window.document, calls, errors, click };
}

// ── 1. a parent sees the whole page ─────────────────────────────────────────
console.log("-- parent ------------------------------------------------------");
{
  const { doc, window, calls, errors, click } = await boot(PARENT, ATTEMPTS);
  const tab = doc.querySelector('[data-view="attempts"]');
  must(!!tab, "the Attempts tab exists");
  must(doc.querySelectorAll('[data-view="activity"]').length === 1,
       "…and the Activity tab is still there, once");
  await click(tab);
  const view = doc.getElementById("view");
  must(view.textContent.includes("Who tried what"), "the page renders its heading");
  const rows = view.querySelectorAll(".attempt-row");
  must(rows.length === 5, `one row per device×service (got ${rows.length})`);
  must(rows[0].textContent.includes("10.7.11.168"), "an unnamed device shows its address");
  must(rows[0].textContent.includes("unknown device"), "…flagged as unknown to AdGuard");
  must(rows[0].classList.contains("is-open"), "…and marked as having got through unmanaged");
  must(view.textContent.includes("Asta iPad") && view.textContent.includes("kids"),
       "a managed device shows its name and group");
  must(view.textContent.includes("2 tracker"), "tracker-only lookups are shown apart");
  must(!rows[3].textContent.includes("blocked"), "…and a tracker-only row does not say 'blocked'");
  must(rows[3].querySelectorAll(".attempt-cell.is-blocked, .attempt-cell.is-through").length === 0,
       "…nor draws a coloured cell for a tracker-only hour");
  must(rows[4].textContent.includes("not known") && !rows[4].classList.contains("is-open"),
       "a device whose management can't be read is 'not known', not flagged unmanaged");
  must(rows[0].querySelectorAll(".attempt-cell").length === 25,
       "a 24h row draws exactly the 25 hourly slots the server sent");
  must(rows[0].querySelectorAll(".attempt-cell.is-through").length === 2,
       "…with the two hours that got through marked");
  must(view.textContent.includes("isn't saving its own log"), "AdGuard's unsaved log is flagged");
  must(view.textContent.includes("ignored-domains list is switched off"),
       "AdGuard's switched-off ignore list is flagged");
  must(view.textContent.includes("Missed about 3 min"), "a gap in coverage is admitted");
  must(view.textContent.includes("555,464 today"), "each device shows AdGuard's count for today");
  must(view.textContent.includes("tries its own DNS ×12"), "the encrypted-DNS attempt is flagged");
  must(view.textContent.includes("On the network, but silent all day"), "the silent list renders");
  must(view.textContent.includes("no name (ARP)"), "…including a nameless ARP entry");

  // filters
  const sels = view.querySelectorAll(".attempt-filters select");
  must(sels.length === 3, "service, outcome and device filters are there");
  sels[0].value = "tiktok"; sels[0].dispatchEvent(new window.Event("change", { bubbles: true }));
  await sleep(40);
  must(doc.querySelectorAll("#view .attempt-row").length === 1, "the service filter narrows to TikTok");
  const outcome = doc.querySelectorAll("#view .attempt-filters select")[1];
  outcome.value = "blocked"; outcome.dispatchEvent(new window.Event("change", { bubbles: true }));
  await sleep(40);
  must(!!doc.querySelector("#view p.empty"), "a filter with no match says so instead of going blank");
  const chip = [...doc.querySelectorAll("#view .attempt-chip")].find((c) => c.textContent.includes("TikTok"));
  await click(chip);                                  // toggles the service filter off
  const who = doc.querySelectorAll("#view .attempt-filters select")[2];
  who.value = "managed"; who.dispatchEvent(new window.Event("change", { bubbles: true }));
  await sleep(40);
  must(doc.querySelectorAll("#view .attempt-row").length === 1,
       "blocked + managed leaves Asta's iPad alone");

  const before = calls.filter((c) => c.startsWith("/api/attempts")).length;
  const week = [...doc.querySelectorAll("#view .attempt-window .auto-mode")].find((b) => b.textContent === "7 days");
  await click(week);
  must(calls.some((c) => c === "/api/attempts?hours=168"), "the 7-day window refetches with hours=168");
  must(calls.filter((c) => c.startsWith("/api/attempts")).length === before + 1, "…exactly once");
  must(errors.length === 0, "no script errors as a parent" + (errors.length ? ": " + errors.join(" | ") : ""));
}

// ── 1b. a slow 30-day reply must not overwrite the 24h the parent went back to ──
console.log("-- window race + day slots -------------------------------------");
{
  const days = ["2026-10-22", "2026-10-23", "2026-10-24", "2026-10-25", "2026-10-26",
                "2026-10-27", "2026-10-28", "2026-10-29"];
  const MONTH = { ...ATTEMPTS, window_hours: 720, timeline_unit: "day", slots: days,
    rows: [{ ...ATTEMPTS.rows[0], timeline: [["2026-10-29", 3, 1]] }] };
  const { doc, click, errors, window } = await boot(PARENT, ATTEMPTS,
    { "/api/attempts?hours=720": { body: MONTH, delay: 250 } });
  await click(doc.querySelector('[data-view="attempts"]'));
  const btn = (label) => [...doc.querySelectorAll("#view .attempt-window .auto-mode")].find((b) => b.textContent === label);
  await click(btn("30 days"));
  await click(btn("24h"));
  await sleep(400);                                   // the slow month lands last
  must(doc.querySelectorAll("#view .attempt-row").length === 5 && btn("24h").classList.contains("is-on"),
       "a late 30-day reply is dropped once 24h is selected again");
  await click(btn("30 days"));
  await sleep(400);
  const cells = doc.querySelectorAll("#view .attempt-row .attempt-cell");
  must(cells.length === 8, `day mode draws one cell per date the server sent (got ${cells.length})`);
  must(cells[7].classList.contains("is-through"), "…today's cell included");
  must(errors.length === 0, "no script errors in the race" + (errors.length ? ": " + errors.join(" | ") : ""));
}

// ── 2. a signed-out viewer gets a sign-in prompt, and the filters stay live ──
console.log("-- viewer ------------------------------------------------------");
{
  const denied = { __status: 401, detail: "sign in to read this" };
  const { doc, errors, click } = await boot(VIEWER, denied);
  await click(doc.querySelector('[data-view="attempts"]'));
  const view = doc.getElementById("view");
  must(view.textContent.includes("Parents only"), "a viewer is told the page is for parents");
  must(!!view.querySelector('a[href^="/login"]'), "…with a sign-in link");
  must(!doc.querySelector("#toasts .toast-error, #toasts .toast"), "…and no error toast");
  must(errors.length === 0, "no script errors as a viewer" + (errors.length ? ": " + errors.join(" | ") : ""));
}
{
  // a parent-looking payload rendered while read-only (e.g. a kid who was handed it):
  // the view controls must still work — they only change what is on screen
  const { doc, click } = await boot(VIEWER, ATTEMPTS);
  await click(doc.querySelector('[data-view="attempts"]'));
  const disabled = [...doc.querySelectorAll("#view .attempt-filters select, #view .attempt-filters button, #view .attempt-chip")]
    .filter((el) => el.disabled);
  must(disabled.length === 0, "read-only mode leaves the filters usable (data-ro)");
}

// ── 3. the other views still render ─────────────────────────────────────────
console.log("-- the rest of the app -----------------------------------------");
{
  const { doc, click, errors } = await boot(PARENT, ATTEMPTS);
  for (const v of ["dashboard", "devices", "attempts", "activity", "about"]) {
    await click(doc.querySelector(`[data-view="${v}"]`));
    must(doc.getElementById("view").childNodes.length > 0, `the ${v} view still renders`);
  }
  must(errors.length === 0, "no script errors switching views" + (errors.length ? ": " + errors.join(" | ") : ""));
}

console.log("");
if (problems.length) {
  console.log(`${problems.length} PROBLEM(S):`);
  for (const p of problems) console.log("  FAIL  " + p);
  process.exit(1);
}
console.log("ALL ATTEMPTS UI CHECKS PASS");
// the page re-arms a 60s refresh timer on every render, and jsdom timers keep node alive
process.exit(0);
