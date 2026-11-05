/* Render the Numbers view for real, in jsdom: the "today's three" strip and the
 * parents' list of scanned handwriting pages.
 *
 * The strip is the only thing that tells Luke why his scanned page didn't count — a
 * scanner says nothing — so a throw in it is a silent failure that matters. And a live
 * signal must PATCH the strip, never re-render the page, or an hourly Atom poll could
 * wipe a number he is halfway through drawing.
 *
 * Run it in a throwaway container from the `warden/` directory (node isn't on the host):
 *
 *   MSYS_NO_PATHCONV=1 docker run --rm -v "$PWD/web:/web:ro" -v "$PWD/scripts/ui:/work" \
 *     -w /work node:22-alpine sh -c "npm i jsdom --silent && node test_numbers_ui.mjs"
 */
import { JSDOM, VirtualConsole } from "jsdom";
import { readFileSync } from "node:fs";

const WEB = process.env.WEB_DIR || "/web";
const html = readFileSync(`${WEB}/index.html`, "utf8");
const appJs = readFileSync(`${WEB}/static/js/app.js`, "utf8");
const iso = (msAgo) => new Date(Date.now() - msAgo).toISOString();

const PARENT = { enabled: true, public_view: true, user: "cliff", can_control: true,
                 can_run: true, role: "parent", accounts: 1 };
const VIEWER = { enabled: true, public_view: true, user: null, can_control: false,
                 can_run: false, role: "viewer", accounts: 1 };
const config = (auth) => ({
  adguard: { url: "http://x" }, compiler: { backend: "x", model: "m", eval_model: "m" },
  auth, groups: [], services: [], subjects: [{ id: "luke", name: "Luke" }], sources: [],
  signals: [], quick_actions: [],
});
const STATE = { adguard: { reachable: true, mode: "live", protection_enabled: true, url: "http://x" },
                groups: [], updated_at: iso(0), holds: {} };

const TODAY = {
  subject: "luke",
  atom: { completed: 3, due: 3, done: true },
  numbers: { right: 7, target: 10, done: false },
  handwriting: { day: "2026-10-17", done: false, pages: 1, legibility: null, set_up: true,
                 problem: "I can't see a date at the top. Write today's date at the top of the page and scan it again.",
                 status: "date_missing", page_id: 3, task: "free", passage: "", min_words: 20,
                 recent: [] },
};
const PAGES = {
  status: { inbox: "smb://10.7.11.21/scans/luke", inbox_error: "", poll_seconds: 30,
            last_poll: { at: iso(20e3), ok: true, error: "", files: 3 },
            reader: { available: true, why: "", model: "m" }, min_words: 20, task: "free" },
  today: {},
  passage: { n: 5, number: 6, by: "model", words: 41, target: 41, title: "A lost dog",
             text: "The dog found a bone under the shed.", question: "What did the dog find?",
             answer: "a bone", answer_words: ["bone", "bones"] },
  pages: [
    { id: 3, file: "Scan_0003.pdf", seen_at: iso(60e3), status: "date_missing", image: true,
      problem: "I can't see a date at the top.", detail: "", decided_by: "warden", words: 31,
      legibility: 0.84, pages: 1, passage: "Our class went to the library on Monday.",
      task: { question: "Where did they go on Monday?", answer: "the library",
              answer_words: ["library"] }, answer_mark: "not_right",
      reading: { handwritten: true, date: null, body: "I went to the park [?] my dad",
                 answer: "the park", notes: "" } },
    { id: 2, file: "Scan_0002.pdf", seen_at: iso(86400e3), status: "accepted", image: true,
      problem: "", detail: "", decided_by: "user:cliff", words: 25, legibility: 0.9, pages: 2,
      reading: { handwritten: true, date: { text: "16/10/26", line: 1 }, body: "x", notes: "" } },
    { id: 1, file: "copy.pdf", seen_at: iso(90000e3), status: "duplicate", image: false,
      problem: "", detail: "the same file as page #2", decided_by: "warden", words: null,
      legibility: null, pages: null, reading: null },
  ],
};

const problems = [];
function must(cond, msg) { if (!cond) problems.push(msg); else console.log("  PASS  " + msg); }
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function boot(auth, routesExtra = {}) {
  const errors = [];
  const vc = new VirtualConsole();
  vc.on("jsdomError", (e) => errors.push("jsdomError: " + (e.stack || e.message)));
  vc.on("error", (...a) => errors.push("console.error: " + a.join(" ")));
  const dom = new JSDOM(html, { runScripts: "outside-only", url: "http://localhost/",
                                virtualConsole: vc, pretendToBeVisual: true });
  const { window } = dom;
  const calls = [];
  const routes = {
    "/api/config": config(auth), "/api/state": STATE, "/api/status": STATE.adguard,
    "/api/hosts/services": [],
    "/api/practice/stats": { today: { right: 7, tried: 9, first_time: 6, corrected: 1, streak: 2 },
                             second_opinion: { available: true, why: "" } },
    "/api/practice/next": { task_id: "t1", words: "two hundred and thirty-five", boxes: 3, subject: "luke" },
    "/api/practice/today": TODAY,
    "/api/handwriting/pages": auth.can_control ? PAGES : { __status: 401, detail: "sign in" },
    "POST /api/handwriting/pages/3/accept": { id: 3, status: "accepted" },
    ...routesExtra,
  };
  window.fetch = async (url, opts = {}) => {
    const full = String(url).replace(/^https?:\/\/[^/]+/, "");
    const method = (opts.method || "GET").toUpperCase();
    calls.push(`${method} ${full}`);
    const path = full.split("?")[0];
    const body = routes[method === "GET" ? path : `${method} ${path}`];
    if (body === undefined)
      return { ok: false, status: 404, statusText: "not stubbed",
               text: async () => JSON.stringify({ detail: "not stubbed: " + path }) };
    if (body && body.__status)
      return { ok: false, status: body.__status, statusText: "x",
               text: async () => JSON.stringify({ detail: body.detail }) };
    return { ok: true, status: 200, statusText: "OK", text: async () => JSON.stringify(body) };
  };
  class FakeWS {
    constructor() { window.__ws = this; this.readyState = 0;
                    setTimeout(() => { this.readyState = 1; this.onopen && this.onopen(); }, 0); }
    send() {} close() {}
  }
  window.WebSocket = FakeWS;
  window.confirm = () => true;
  window.prompt = () => "not his writing";
  window.requestAnimationFrame = (fn) => setTimeout(fn, 0);
  window.cancelAnimationFrame = (id) => clearTimeout(id);
  window.scrollTo = () => {};
  window.matchMedia = () => ({ matches: false, addListener() {}, removeListener() {},
                               addEventListener() {}, removeEventListener() {} });
  window.HTMLCanvasElement.prototype.getContext = () => new Proxy({}, {
    get: (t, k) => (k in t ? t[k] : () => {}), set: (t, k, v) => { t[k] = v; return true; } });
  window.HTMLCanvasElement.prototype.toDataURL = () => "data:image/png;base64,AAAA";
  window.eval(appJs);
  window.document.dispatchEvent(new window.Event("DOMContentLoaded"));
  await sleep(120);
  const click = async (el) => { el.dispatchEvent(new window.MouseEvent("click", { bubbles: true })); await sleep(80); };
  await click(window.document.querySelector('[data-view="numbers"]'));
  await sleep(120);
  return { window, doc: window.document, calls, errors, click };
}

// ── 1. a parent: the strip and the pages ───────────────────────────────────
console.log("-- parent ------------------------------------------------------");
{
  const { doc, window, calls, errors, click } = await boot(PARENT);
  const view = doc.getElementById("view");
  const items = view.querySelectorAll(".today-item");
  must(items.length === 3, `the strip shows the day's three (got ${items.length})`);
  must(items[0].classList.contains("is-done") && items[0].textContent.includes("3 of 3 islands"),
       "Atom done, with today's islands");
  must(!items[1].classList.contains("is-done") && items[1].textContent.includes("7 of 10 right"),
       "Numbers 7 of 10, not done");
  must(items[2].classList.contains("is-trouble") && items[2].textContent.includes("can't see a date"),
       "the writing page says WHY it didn't count");
  must(!view.querySelector(".today-all"), "no 'all done' while two are outstanding");
  must(view.querySelectorAll(".pad-row canvas").length === 3, "the drawing boxes are still there");

  const pages = view.querySelectorAll(".hw-page");
  must(pages.length === 3, `the parent sees every scanned page (got ${pages.length})`);
  must(view.textContent.includes("watching smb://10.7.11.21/scans/luke"), "…and what is being watched");
  must(pages[0].querySelector("img") && pages[0].querySelector("img").getAttribute("src")
       === "/api/handwriting/pages/3/image", "a page shows its scan");
  must(pages[0].textContent.includes("84% of the passage read back"),
       "…how much of the passage was read back, in copy mode");
  must(pages[0].textContent.includes("The passage: Our class went"), "…and which passage it was");
  must(pages[1].textContent.includes("legibility 90%"), "a free-writing page shows plain legibility");
  const cur = view.querySelector(".hw-passage");
  must(cur && cur.textContent.includes("Passage #6 · 41 words · asked for 41 · written by the model"),
       "a parent sees the passage he's on: its number, length, and who wrote it");
  must(cur && cur.textContent.includes("Q: What did the dog find?") && cur.textContent.includes("A: a bone"),
       "…with its question and answer");
  must(pages[0].textContent.includes("answer not right"), "a page shows how his answer was marked");
  must(pages[0].textContent.includes("he answered “the park” (wanted “the library”)"),
       "…what he answered, and what was wanted");
  must(pages[0].querySelector("details pre").textContent.includes("[?]"), "…and what Warden read");
  must(pages[1].textContent.includes("decided by cliff") && pages[1].textContent.includes("2 pages"),
       "a parent's decision and a two-page scan are shown");
  must(!pages[2].querySelector(".hw-actions"), "a duplicate file has nothing to decide");
  const count = [...pages[0].querySelectorAll("button")].find((b) => b.textContent === "Count it");
  must(!!count && !count.disabled, "a page that didn't count can be counted by a parent");
  await click(count);
  must(calls.includes("POST /api/handwriting/pages/3/accept"), "…which POSTs the accept");

  // a live signal patches the strip in place — the drawing boxes are NOT rebuilt
  const canvas = doc.querySelector("#view .pad-row canvas");
  TODAY.numbers = { right: 10, target: 10, done: true };
  TODAY.handwriting = { ...TODAY.handwriting, done: true, problem: "", status: "accepted" };
  window.__ws.onmessage({ data: JSON.stringify({ type: "signal", signal: {
    key: "handwriting.luke.page_done_today", value: true, type: "bool" } }) });
  await sleep(700);
  must(doc.querySelector("#view .pad-row canvas") === canvas,
       "a live signal leaves the drawing boxes alone");
  must(doc.querySelectorAll("#view .today-item.is-done").length === 3, "…and the strip catches up");
  must(!!doc.querySelector("#view .today-all"), "…to 'All three done!'");
  must(errors.length === 0, "no script errors as a parent" + (errors.length ? ": " + errors.join(" | ") : ""));
}

// ── 2. Luke / a signed-out viewer: the strip, no pages ─────────────────────
console.log("-- viewer ------------------------------------------------------");
{
  TODAY.handwriting = { ...TODAY.handwriting, done: false, pages: 0, problem: "No page scanned yet today.",
                        task: "copy", passage: "The quick brown fox jumps over the lazy dog." };
  const { doc, calls, errors } = await boot(VIEWER);
  const view = doc.getElementById("view");
  must(view.querySelectorAll(".today-item").length === 3, "a viewer sees the strip");
  must(view.textContent.includes("No page scanned yet today."), "…saying the page isn't scanned");
  must(view.querySelector(".today-passage-text")?.textContent.includes("quick brown fox"),
       "copy mode shows today's passage");
  must(!view.querySelector(".hw-page") && !view.textContent.includes("Handwriting pages"),
       "no scanned pages for a viewer");
  must(!calls.includes("GET /api/handwriting/pages"), "…and they are not even asked for");
  must(!view.querySelector(".readonly-banner, .ro-banner"), "the Numbers page still has no sign-in banner");
  must(errors.length === 0, "no script errors as a viewer" + (errors.length ? ": " + errors.join(" | ") : ""));
}

// ── 3. a day off: yesterday's page counted ─────────────────────────────────
console.log("-- day off -----------------------------------------------------");
{
  const inTwo = new Date(Date.now() + 2 * 86400e3);
  const iso = `${inTwo.getFullYear()}-${String(inTwo.getMonth() + 1).padStart(2, "0")}-${String(inTwo.getDate()).padStart(2, "0")}`;
  TODAY.numbers = { right: 10, target: 10, done: true };
  TODAY.handwriting = { ...TODAY.handwriting, done: false, pages: 0, problem: "", due: false,
                        up_to_date: true, every_days: 2, next_due: iso, set_up: true,
                        task: "copy", passage: "The quick brown fox jumps over the lazy dog." };
  const { doc, errors } = await boot(VIEWER);
  const view = doc.getElementById("view");
  const page = view.querySelectorAll(".today-item")[2];
  must(page.classList.contains("is-done") && page.textContent.includes("not needed today"),
       "a day off reads as done: 'not needed today'");
  const wd = inTwo.toLocaleDateString([], { weekday: "long" });
  must(page.textContent.includes(`next one ${wd}`), `…and says when the next one is (${wd})`);
  must(!!view.querySelector(".today-all"), "…so all three can be done without a page today");
  must(view.querySelector(".today-passage-lbl")?.textContent.includes("moves along a day"),
       "the passage is still offered, as a way to get ahead");
  must(errors.length === 0, "no script errors" + (errors.length ? ": " + errors.join(" | ") : ""));
}

// ── 4. "check now", and the question under the passage ──────────────────────
console.log("-- check now ---------------------------------------------------");
{
  TODAY.numbers = { right: 7, target: 10, done: false };
  TODAY.handwriting = { ...TODAY.handwriting, done: false, pages: 0, problem: "No page scanned yet today.",
                        due: true, up_to_date: false, set_up: true, task: "copy",
                        passage: "The dog found a bone under the shed.",
                        question: "What did the dog find?", answer: null, answer_mark: null };
  TODAY.check = { available: true, rules: ["Screens follow Luke's daily work"], running: false,
                  cooldown_left: 0, next_look: null, last: null };
  const { doc, calls, errors, click } = await boot(VIEWER, {
    "POST /api/practice/check-now": { at: iso(0), refreshed: ["atom", "handwriting"], rules: [
      { id: "seed-3", name: "Screens follow Luke's daily work", status: "unchanged", answer: false,
        applied: false, explanation: "Numbers aren't done yet: 7 of 10.", next_look: null }] },
  });
  const view = doc.getElementById("view");
  must(view.querySelector(".today-question-text")?.textContent === "What did the dog find?",
       "the question is shown under the passage");
  must(view.querySelector(".today-question .today-passage-lbl")?.textContent.includes("Answer:"),
       "…telling him to answer it underneath, starting “Answer:”");
  must(!view.querySelector(".today-answer") && !view.textContent.includes("wanted"),
       "…and its answer is nowhere on his page");
  const btn = view.querySelector(".today-check button");
  must(btn && !btn.disabled && btn.textContent.includes("check now"),
       "a signed-out Luke gets a working check-now button while a rule is waiting on him");
  const canvas = doc.querySelector("#view .pad-row canvas");
  await click(btn);
  await sleep(200);
  must(calls.includes("POST /api/practice/check-now"), "…which asks the server to look now");
  must(view.querySelector(".today-check-line")?.textContent.includes("Not yet. Numbers aren't done yet: 7 of 10."),
       "…and shows the rule's own answer");
  must(doc.querySelector("#view .pad-row canvas") === canvas, "…without wiping a half-drawn number");

  TODAY.check = { available: false, rules: [], running: false, cooldown_left: 0,
                  next_look: new Date(Date.now() + 3600e3).toISOString(), last: null };
  const later = await boot(VIEWER);
  const lv = later.doc.getElementById("view");
  must(!lv.querySelector(".today-check button"), "no button when no rule is waiting on him");
  must(lv.querySelector(".today-check-note")?.textContent.includes("Warden looks next at"),
       "…just when Warden looks next");

  TODAY.handwriting = { ...TODAY.handwriting, done: true, pages: 1, problem: "",
                        answer_mark: "not_right", answer: "a bone" };
  const done = await boot(VIEWER);
  must(done.doc.querySelector("#view .today-answer")?.textContent.includes("The question wanted: “a bone”"),
       "once his page is in, a wrong answer is told the answer it wanted");
  TODAY.handwriting = { ...TODAY.handwriting, answer_mark: "right", answer: null };
  const right = await boot(VIEWER);
  must(right.doc.querySelector("#view .today-answer.is-right")?.textContent.includes("question right"),
       "…and a right one is told so");
  for (const e of [errors, later.errors, done.errors, right.errors])
    must(e.length === 0, "no script errors" + (e.length ? ": " + e.join(" | ") : ""));
  delete TODAY.check;
}

// ── 5. the scanner isn't set up ─────────────────────────────────────────────
console.log("-- not set up --------------------------------------------------");
{
  TODAY.numbers = { right: 7, target: 10, done: false };
  TODAY.handwriting = { ...TODAY.handwriting, set_up: false, passage: "", task: "free",
                        due: true, up_to_date: false, done: false, pages: 0,
                        answer_mark: null, question: null };
  const { doc, errors } = await boot(VIEWER);
  must(doc.getElementById("view").textContent.includes("scanner isn't set up yet"),
       "an unconfigured scanner says so rather than 'not scanned'");
  must(errors.length === 0, "no script errors" + (errors.length ? ": " + errors.join(" | ") : ""));
}

if (problems.length) {
  console.log("\nFAILED:\n  - " + problems.join("\n  - "));
  process.exit(1);
}
console.log("\nALL PASS");
