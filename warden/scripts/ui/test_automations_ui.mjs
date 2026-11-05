/* Render the Rules view for real, in jsdom, against canned API replies.
 *
 * `node --check` only proves app.js parses. This proves the new view RUNS: a throw
 * inside renderAutomations() would leave the tab blank in a browser and no Python
 * test would notice, because the whole UI is one un-built script.
 *
 * Needs node + jsdom, which this repo otherwise does not. Run it in a throwaway
 * container from the `warden/` directory:
 *
 *   MSYS_NO_PATHCONV=1 docker run --rm -v "$PWD/web:/web:ro" -v "$PWD/scripts/ui:/work" \
 *     -w /work node:22-alpine sh -c "npm i jsdom --silent && node test_automations_ui.mjs"
 *
 * WEB_DIR overrides where index.html and static/js/app.js are read from.
 */
import { JSDOM, VirtualConsole } from "jsdom";
import { readFileSync } from "node:fs";

const WEB = process.env.WEB_DIR || "/web";
const html = readFileSync(`${WEB}/index.html`, "utf8");
const appJs = readFileSync(`${WEB}/static/js/app.js`, "utf8");

const CATALOG = {
  mode: "off",
  facts: [
    { key: "atom.luke.daily_complete", describe: "done today", type: "bool",
      source: "atom", subject: "luke", value: true, known: true,
      comparators: ["is", "is_not", "present", "missing"] },
    { key: "atom.luke.islands_completed_today", describe: "islands", type: "number",
      source: "atom", subject: "luke", value: 3, known: true,
      comparators: ["==", "!=", ">", ">=", "<", "<=", "present", "missing"] },
  ],
  source_paths: [{ source: "atom", paths: ["atom.week_to_date.completed_week_to_date"] }],
  comparators: { bool: ["is"], number: [">="], any: ["is"] },
  comparator_labels: { is: "is true", ">=": "is at least", "==": "equals" },
  trigger_kinds: [
    { kind: "at", label: "At a time" }, { kind: "every", label: "Every so often" },
    { kind: "on_fact", label: "When a fact changes" }, { kind: "cron", label: "Cron" },
    { kind: "manual", label: "Only by hand" },
  ],
  selector_scopes: [
    { scope: "groups", label: "whole group(s)" },
    { scope: "service", label: "one service, in group(s)" },
    { scope: "category", label: "a category of services, in group(s)" },
    { scope: "client", label: "one device" },
    { scope: "device_of", label: "a person's devices" },
  ],
  groups: ["kids", "tv"],
  services: [{ id: "youtube", name: "YouTube", category: "streaming", groups: ["kids", "tv"] }],
  categories: ["streaming", "gaming"],
  devices: [{ name: "surfacelaptop7", group: "kids", subject: "luke" }],
  subjects: [{ id: "luke", name: "Luke" }],
  host_services: [{ id: "plex_server", name: "Plex server", description: "" }],
  states: ["allowed", "blocked"],
};

const AUTOMATIONS = {
  llm: true,
  automations: [
    {
      id: "seed-1", name: "Bedtime", enabled: true, hold_policy: "reset",
      act_mode: "always", uses_model: false,
      trigger: { mode: "picked", picked: [{ kind: "at", at: "20:00" }], guard_text: "" },
      rule: { mode: "always", text: "" },
      when_true: { mode: "picked", picked: [{ kind: "set", state: "blocked", groups: ["kids", "tv"] }] },
      when_false: null, notes: [],
      plan: { next_at: new Date(Date.now() + 3600e3).toISOString(), watch: [], why: "at 20:00", note: "" },
      verdict: null, last_status: "acted", last_detail: "2 applied",
      last_evaluated_at: new Date(Date.now() - 600e3).toISOString(),
    },
    {
      id: "atom", name: "Streaming follows Atom", enabled: true, hold_policy: "respect",
      act_mode: "on_change", uses_model: true,
      trigger: { mode: "text", text: "On school days first look at 4pm, then hourly until 7pm.",
                 guard_text: "it is a school day", picked: [] },
      rule: { mode: "text", text: "Luke is on track with his Atom learning." },
      when_true: { mode: "text", text: "Switch everything back on for the kids and the TVs." },
      when_false: { mode: "picked", picked: [{ kind: "set", state: "blocked", category: "streaming", groups: ["kids"] }] },
      notes: ["there is no 'otherwise' outcome"],
      plan: { next_at: new Date(Date.now() + 7200e3).toISOString(),
              watch: ["atom.luke.daily_complete"], why: "school day", note: "" },
      verdict: { value: false, explanation: "15 of 18 due", facts_used: ["atom.week_to_date"],
                 missing: [], by: "judge" },
      last_status: "acted", last_detail: "1 applied",
      last_evaluated_at: new Date(Date.now() - 60e3).toISOString(),
    },
    {
      id: "picked", name: "Picked rule", enabled: false, hold_policy: "respect",
      act_mode: "on_change", uses_model: false,
      trigger: { mode: "picked", picked: [{ kind: "on_fact", fact: "atom.luke.daily_complete" }], guard_text: "" },
      rule: { mode: "picked", expr: { kind: "all", of: [
        { kind: "fact", fact: "atom.luke.daily_complete", op: "is", value: null },
        { kind: "fact", fact: "atom.luke.islands_completed_today", op: ">=", value: 3 },
        { kind: "time", after: "16:00", before: "19:00" },
        { kind: "weekday", days: [0, 1, 2, 3, 4] },
      ] } },
      when_true: { mode: "picked", picked: [
        { kind: "set", state: "allowed", service: "youtube", device_of: "luke" },
        { kind: "set_group", group: "tv", state: "allowed" },
      ] },
      when_false: null, notes: [], plan: null,
      verdict: { value: null, explanation: "no data", facts_used: [], missing: ["atom.x"], by: "expr" },
      last_status: "undecided", last_detail: "missing atom.x",
      last_evaluated_at: new Date().toISOString(),
    },
  ],
};

const STATE = {
  adguard: { reachable: true, mode: "fake", protection_enabled: true, url: "http://x" },
  groups: [{ name: "kids", tag: null, all_blocked: false, clients: [],
             services: [{ id: "youtube", name: "YouTube", icon: "youtube",
                          state: "blocked", mixed: false, blocked_on: [] }] }],
  updated_at: new Date().toISOString(), holds: {},
};

const CONFIG = {
  adguard: { url: "http://x" },
  compiler: { backend: "anthropic-api", model: "m", eval_model: "m" },
  auth: { enabled: false, public_view: true, user: null, can_control: true,
          can_run: true, role: "parent", accounts: 0 },
  groups: [{ name: "kids", tag: null, services: [] }],
  services: CATALOG.services, subjects: CATALOG.subjects, sources: [],
  signals: [], quick_actions: [],
};

const ROUTES = {
  "/api/config": CONFIG,
  "/api/state": STATE,
  "/api/status": STATE.adguard,
  "/api/automations": AUTOMATIONS,
  "/api/automations/catalog": CATALOG,
  "/api/hosts/services": [],
};

const errors = [];
const vc = new VirtualConsole();
vc.on("jsdomError", (e) => errors.push("jsdomError: " + (e.stack || e.message)));
vc.on("error", (...a) => errors.push("console.error: " + a.join(" ")));

const dom = new JSDOM(html, {
  runScripts: "outside-only", url: "http://localhost/", virtualConsole: vc,
  pretendToBeVisual: true,
});
const { window } = dom;

window.fetch = async (url, opts) => {
  const path = String(url).replace(/^https?:\/\/[^/]+/, "").split("?")[0];
  const body = ROUTES[path];
  if (body === undefined)
    return { ok: false, status: 404, statusText: "not stubbed",
             text: async () => JSON.stringify({ detail: "not stubbed: " + path }) };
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

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
await sleep(150);

function fail(msg) { errors.push(msg); }
function must(cond, msg) { if (!cond) fail(msg); else console.log("  PASS  " + msg); }

// 1. the tab exists and switching to it renders without throwing
const tab = window.document.querySelector('[data-view="rules"]');
must(!!tab, "the Rules tab is in the page");
must(!window.document.querySelector('[data-view="automations"]'),
     "there is no second, competing rules tab");
tab.dispatchEvent(new window.MouseEvent("click", { bubbles: true }));
await sleep(200);

const view = window.document.getElementById("view");
const text = view.textContent;
must(!text.includes("Mode:"), "there is no engine-mode banner any more");
must(text.includes("Describe a rule"), "the composer renders");
must(text.includes("Bedtime"), "a picked automation renders");
must(text.includes("Streaming follows Atom"), "a written automation renders");
must(text.includes("at 20:00 every day"), "a picked trigger is described in English");
must(text.includes("only if: it is a school day"), "a guard is shown as a guard");
must(text.includes("always — no condition"), "an 'always' rule says so");
must(text.includes("block everything for kids and tv"),
     "a group selector is described in English");
must(text.includes("everything in streaming"), "a category selector is described");
must(text.includes("allow youtube on luke's devices"), "a device selector is described");
must(text.includes("FALSE"), "a stored verdict is shown");
must(text.includes("UNDECIDED"), "an undecided verdict is shown as undecided");
must(!text.includes("v1"), "nothing mentions a v1 engine");
must(text.includes("Run now") && !text.includes("Run (dry)"), "Run is a real run");
must(text.includes("resets manual holds") && text.includes("respects manual holds"),
     "each card states its hold policy");
// the picked expression tree, rendered deterministically
must(text.includes("is true and") && text.includes("is at least 3"),
     "a picked rule is described in English");

// 2. the builder opens and renders every widget without throwing
const editBtn = [...view.querySelectorAll("button")].find((b) => b.textContent.includes("Edit"));
must(!!editBtn, "there is an Edit button");
editBtn.dispatchEvent(new window.MouseEvent("click", { bubbles: true }));
await sleep(150);
const ed = window.document.querySelector(".auto-editor");
must(!!ed, "the builder opens");
if (ed) {
  must(ed.textContent.includes("WHEN — the trigger"), "the WHEN panel renders");
  must(ed.textContent.includes("IF — the rule"), "the IF panel renders");
  must(ed.textContent.includes("THEN — when the rule is true"), "the THEN panel renders");
  must(ed.querySelectorAll("select").length > 0, "the pickers render as selects");
  must(!!ed.querySelector('input[type="time"]'), "a time picker renders");
  must(ed.textContent.includes("Only if (guard)"), "the guard box renders");
}

// 3. switching a part between written and picked re-renders cleanly
const modeBtns = [...window.document.querySelectorAll(".auto-mode")];
must(modeBtns.length > 0, "the write/pick switches render");
for (const b of modeBtns.slice(0, 6)) {
  b.dispatchEvent(new window.MouseEvent("click", { bubbles: true }));
  await sleep(30);
}
must(!!window.document.querySelector(".auto-editor"), "the builder survives switching modes");

// 4. and the other views still render (the splice did not break the app)
for (const v of ["dashboard", "sources", "activity", "about", "rules"]) {
  const t = window.document.querySelector(`[data-view="${v}"]`);
  t.dispatchEvent(new window.MouseEvent("click", { bubbles: true }));
  await sleep(60);
  must(window.document.getElementById("view").childNodes.length > 0,
       `the ${v} view still renders`);
}

console.log("");
if (errors.length) {
  console.log(`${errors.length} PROBLEM(S):`);
  for (const e of errors) console.log("  FAIL  " + e);
  process.exit(1);
}
console.log("ALL UI CHECKS PASS");
