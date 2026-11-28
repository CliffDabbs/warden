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
  spot: { day: "2026-10-17", sets: [
    { k: 0, from: "passage", by: "model", title: "A lost dog",
      text: "The dog found a bone under the shed. It was Monday.",
      shown: "the dog found a bone under the shed It was monday".split(" "),
      mistakes: [{ i: 0, kind: "start", type: "capital", wrong: "the", right: "The" },
                 { i: 7, kind: "full_stop", type: "punctuation", wrong: "shed", right: "shed." },
                 { i: 10, kind: "name", type: "capital", wrong: "monday", right: "Monday." }],
      checks: [{ at: iso(9e5), found: 2, extra: 1, repeat: false },
               { at: iso(8e5), found: 2, extra: 1, repeat: true },
               { at: iso(7e5), found: 2, extra: 1, repeat: true },
               { at: iso(6e5), found: 3, extra: 0, repeat: false }],
      made_at: iso(1e6), done_at: iso(6e5) }] },
  spot_attempts: [
    { day: "2026-10-17", done: 1, passages: [
      { k: 0, from: "passage", by: "model", title: "A lost dog", status: "done",
        made_at: iso(1e6), done_at: iso(6e5),
        mistakes: { total: 3, tries: 2, repeats: 2, first: { found: 2, extra: 1 }, best: 3,
                    finished: true, clue: true, seconds: 300 },
        compounds: null }] },
    { day: "2026-10-16", done: 1, passages: [
      { k: 0, from: "extra", by: "file", title: null, status: "skipped", made_at: iso(9e7),
        done_at: null,
        mistakes: { total: 4, tries: 0, repeats: 0, first: null, best: 0, finished: false,
                    clue: false, seconds: null },
        compounds: { total: 2, tries: 0, repeats: 0, first: null, best: 0, finished: false,
                     clue: false, seconds: null } },
      { k: 1, from: "extra", by: "model", title: "Rain", status: "done", made_at: iso(9e7),
        done_at: iso(8.9e7),
        mistakes: { total: 4, tries: 4, repeats: 0, first: { found: 1, extra: 0 }, best: 4,
                    finished: true, clue: false, seconds: 30 },
        compounds: { total: 2, tries: 3, repeats: 0, first: { found: 1, extra: 1 }, best: 2,
                     finished: true, clue: true, seconds: 90 } },
      { k: 2, from: "extra", by: "model", title: "Snow", status: "unfinished",
        made_at: iso(8.8e7), done_at: null,
        mistakes: { total: 4, tries: 3, repeats: 0, first: { found: 0, extra: 2 }, best: 2,
                    finished: false, clue: true, seconds: 400 },
        compounds: { total: 2, tries: 0, repeats: 0, first: null, best: 0, finished: false,
                     clue: false, seconds: null } }] }],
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
  must(view.textContent.includes("Spot the mistakes — every day")
       && view.textContent.includes("Mistakes, each check: 2/3 (+1 fine word) ×3, 3/3"),
       "a parent sees today's spot-the-mistakes and how each check went, repeats folded");
  must(view.textContent.includes("done at") && view.textContent.includes("2 tries"),
       "…and how many tries it took, not counting the presses that changed nothing");
  must(view.querySelectorAll("mark.spot-fixed").length === 3,
       "…with the mistakes marked in the passage as he sees it");
  const track = view.querySelector(".spot-track");
  must(!!track, "…and his attempts for the fortnight");
  const rows = track ? [...track.querySelectorAll("tbody tr")] : [];
  must(rows.length === 6, `…a row a day and a row a passage (got ${rows.length})`);
  must(rows[0] && rows[0].textContent.includes("1 of 1 passage done"), "…the day's header row");
  const cells = rows[1] ? [...rows[1].querySelectorAll("td")].map((td) => td.textContent) : [];
  must(cells[0] && cells[0].includes("1 “A lost dog”") && cells[0].includes("the one he copies"),
       "…which passage");
  must(cells[1] && cells[1].includes("2 tries") && cells[1].includes("first 2/3, +1 fine")
       && cells[1].includes("2 repeats") && cells[1].includes("had a clue") && cells[1].includes("5 min"),
       `…the mistakes: tries, first try, repeats, clue, time (got ${cells[1]})`);
  must(cells[2] === "none in it", "…no compound words in that passage");
  must(cells[3] && cells[3].includes("Done"), "…how it ended");
  const skipped = rows[3] ? rows[3].textContent : "";
  must(skipped.includes("Skipped, not tried") && skipped.includes("from the list"),
       "a passage skipped without a try says so");
  const left = rows[5] ? [...rows[5].querySelectorAll("td")].map((td) => td.textContent) : [];
  must(left[1] && left[1].includes("3 tries · best 2/4") && left[2] === "—"
       && left[3].includes("Not finished"),
       `an unfinished one: tries and best so far, the compound step never reached (got ${left})`);
  must(track && track.textContent.includes("2 passages done, 1 skipped without a try, 1 tried and given up on.")
       && track.textContent.includes("Finding the mistakes took 3 tries on average (first try: 1.5 found)")
       && track.textContent.includes("The compound words took 3 tries."),
       "…and a summary: done, skipped, given up, average tries over the finished ones");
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

// ── 6. spot the mistakes — every day, the 4th piece of work ─────────────────
// ── a timeout: what is off, until when, and what tonight does ──────────────
console.log("-- timeout -----------------------------------------------------");
{
  TODAY.timeouts = [{ id: "ab12cd34", subject: "luke", subject_name: "Luke", service: "youtube",
                      service_name: "YouTube", groups: ["kids", "tv"], started_at: iso(3600e3),
                      days: 5, until: "2026-11-22", days_left: 6, extended: 1, today_done: false,
                      checked_today: false, extend_at: "20:00", extend_days: 1 }];
  STATE.timeouts = TODAY.timeouts;
  STATE.groups = [{ name: "kids", tag: "user_child", all_blocked: false,
                    clients: [{ name: "surfacelaptop7", subject: "luke", ids: ["10.7.11.54"], exists_in_adguard: true },
                              { name: "Asta iPad", subject: "asta", ids: ["10.7.11.31"], exists_in_adguard: true }],
                    services: [{ id: "youtube", name: "YouTube", icon: "youtube", state: "blocked", mixed: false, blocked_on: [] },
                               { id: "netflix", name: "Netflix", icon: "film", state: "allowed", mixed: false, blocked_on: [] }] }];
  const { doc, errors, click, window } = await boot(VIEWER);
  const view = doc.getElementById("view");
  const banner = view.querySelector(".today-timeout");
  must(!!banner && view.firstElementChild && view.querySelector(".today").firstElementChild.classList.contains("today-timeouts"),
       "the timeout is the first thing on his page");
  // the date is in the browser's locale ("Sunday 22 November" at home, "Sunday, November
  // 22" in this container), so match its parts
  must(banner && /YouTube is off until Sunday,? (22 November|November 22)/.test(banner.textContent)
       && banner.textContent.includes("6 days to go"), "…what, and until when");
  must(banner && banner.textContent.includes("Do today's work, or tonight adds another day.")
       && banner.textContent.includes("1 day has been added so far."),
       "…what tonight does, and what has been added (got: " + (banner && banner.textContent) + ")");
  must(!banner.textContent.includes("eason"), "…never the reason");
  TODAY.timeouts[0].today_done = true;
  const done = await boot(VIEWER);
  must(done.doc.querySelector(".today-timeout").textContent.includes("Today's work is done — nothing gets added tonight."),
       "the work done: tonight adds nothing");
  TODAY.timeouts[0].today_done = false; TODAY.timeouts[0].checked_today = true;
  const judged = await boot(VIEWER);
  must(judged.doc.querySelector(".today-timeout").textContent.includes("Today's work wasn't done, so a day was added."),
       "after the evening check: a day was added");
  // the dashboard: a box, and the switch it holds shut
  await click(window.document.querySelector('[data-view="dashboard"]'));
  const dash = doc.getElementById("view");
  const bar = dash.querySelector(".timeout-bar");
  must(!!bar && bar.textContent.includes("YouTube off for Luke") && /back Sunday,? (22 November|November 22)/.test(bar.textContent)
       && bar.textContent.includes("1 day added for work not done"), "the dashboard's Timeouts box, for a viewer");
  must(!bar.querySelector(".timeout-actions") && !bar.querySelector(".timeout-form") && !bar.querySelector(".timeout-open"),
       "…with no controls for a viewer — not even the door");
  const badge = dash.querySelector(".badge-timeout");
  must(!!badge && badge.textContent.includes("timeout") && badge.textContent.includes("Luke"), "…the switch it holds is badged");
  const row = badge && badge.closest(".svc-row");
  must(row && row.querySelector("input[type=checkbox]").disabled, "…and its toggle can't be flipped");
  must(!dash.querySelector(".svc-row:nth-child(2) .badge-timeout"), "…the other switch isn't");
  // a parent: the controls, the reason, the record
  const parent = await boot(PARENT, { "/api/timeouts": { timeouts: [{ ...TODAY.timeouts[0], reason: "warned twice",
      actor: "user:cliff", history: [{ at: iso(3600e3), by: "user:cliff", change: 5, until: "2026-11-21", why: "started: 5 days — warned twice" },
                                     { at: iso(60e3), by: "warden", change: 1, until: "2026-11-22", why: "the day's work was not done" }],
      open_on: [{ client: "Asta iPad", until: "2h", expires_at: iso(-50 * 60e3), actor: "user:cliff", since: iso(70 * 60e3) }] }],
      ended: [], config: { work_rule: "seed-3", extend_at: "20:00", extend_days: 1, default_days: 5 }, today_done: false },
    "POST /api/timeouts/ab12cd34/change": { timeouts: [], ended: [], config: {}, today_done: false },
    "POST /api/devices/unblock": { ok: true, unblocks: [] },
    "DELETE /api/devices/unblock": { ok: true, changed: ["youtube"] } });
  await parent.click(parent.window.document.querySelector('[data-view="dashboard"]'));
  await sleep(150);
  const pbar = parent.doc.querySelector(".timeout-bar");
  must(!!pbar && pbar.textContent.includes("Reason: warned twice"), "a parent sees the reason");
  must(pbar && pbar.textContent.includes("+1 day") && pbar.textContent.includes("the day's work was not done"),
       "…and the record of each change");
  must(pbar && pbar.querySelectorAll(".timeout-actions button").length === 3, "…with +1 / −1 / End now");
  must(pbar && pbar.querySelector(".timeout-form select") && pbar.querySelector(".timeout-form input.timeout-days").value === "5",
       "…and the form for a new one, offering the default days");
  // the door: where it is open now, and opening it on one device
  const door = pbar && pbar.querySelector(".timeout-open");
  must(!!door && door.textContent.includes("open on Asta iPad") && /\d+m left/.test(door.textContent)
       && door.textContent.includes("for anyone using it"),
       "a parent sees where the switch is open by hand, and for how long (got: " + (door && door.textContent) + ")");
  const pick = door && door.querySelector(".timeout-open-form select");
  must(!!pick && [...pick.options].map((o) => o.value).join(",") === "surfacelaptop7,Asta iPad",
       "…and a pick of the devices in the timeout's groups");
  await parent.click([...door.querySelectorAll(".timeout-open-form button")].find((b) => b.textContent === "2h"));
  await sleep(100);
  must(parent.calls.includes("POST /api/devices/unblock"), "'2h' on a device POSTs a device unblock…");
  const body = parent.bodies && parent.bodies["POST /api/devices/unblock"];
  must(!body || (body.despite === true && body.client === "surfacelaptop7" && body.services[0] === "youtube" && body.until === "2h"),
       "…made despite the timeout, for that device and that service only");
  await parent.click([...door.querySelectorAll(".timeout-open-row button")].find((b) => b.textContent === "close it"));
  await sleep(100);
  must(parent.calls.includes("DELETE /api/devices/unblock"), "'close it' ends that device's unblock");
  await parent.click([...pbar.querySelectorAll(".timeout-actions button")].find((b) => b.textContent === "+1 day"));
  await sleep(100);
  must(parent.calls.includes("POST /api/timeouts/ab12cd34/change"), "+1 day POSTs the change");
  for (const e of [errors, done.errors, judged.errors, parent.errors])
    must(e.length === 0, "no script errors" + (e.length ? ": " + e.join(" | ") : ""));
  TODAY.timeouts = []; STATE.timeouts = []; STATE.groups = [];
}

console.log("-- spot the mistakes -------------------------------------------");
{
  const SHOWN = "the dog found a bone under the shed It was monday".split(" ");
  const spot = { day: "2026-11-09", k: 0, shown: SHOWN, total: 3, capitals: 2, punctuation: 1,
                 checks: 0, done: false, from: "passage", sets: 1, sets_done: 0, last: null,
                 marked: [], hint: [] };
  TODAY.atom = { completed: 3, due: 3, done: true };
  TODAY.numbers = { right: 10, target: 10, done: true };
  TODAY.handwriting = { ...TODAY.handwriting, set_up: true, task: "copy", due: true,
                        up_to_date: false, done: false, pages: 0, every_days: 2,
                        problem: "No page scanned yet today.", passage: "", question: null,
                        answer_mark: null, answer: null, spot };
  const checked = { ...spot, checks: 1, last: { found: 2, extra: 1 }, marked: [0, 3, 10],
                    result: { found: 2, total: 3, extra: 1, done: false, refused: "" } };
  const { doc, calls, errors, click } = await boot(VIEWER, {
    "POST /api/practice/spot": checked,
    "POST /api/practice/spot/new": { ...spot, k: 1, sets: 2 },
  });
  const view = doc.getElementById("view");
  let items = view.querySelectorAll(".today-item");
  must(items.length === 4, `the strip shows the day's four (got ${items.length})`);
  must(items[2].textContent.includes("Spotting") && items[2].textContent.includes("find the 3 mistakes")
       && !items[2].classList.contains("is-done"), "…'Spotting: find the 3 mistakes', not done");
  must(!view.querySelector(".today-all"), "…so not all done, with Atom and numbers both done");
  const words = () => [...doc.querySelectorAll("#view .spot-word")];
  must(words().length === SHOWN.length, "every word of the passage is a button he can tap");
  must(view.querySelector(".today-spot .today-passage-lbl")?.textContent
       === "There are 3 mistakes to find. Tap each word that's wrong, then press Check.",
       "…told how many there are, and nothing about what they are");
  must(!view.textContent.includes("The dog found") && !view.querySelector(".spot-fixes"),
       "…and never the right version, before he's found them");
  for (const i of [0, 3, 10]) await click(words()[i]);
  must(words().filter((b) => b.classList.contains("is-marked")).length === 3,
       "tapped words show as marked");
  await click(words()[3]);
  await click(words()[3]);
  must(words()[3].classList.contains("is-marked"), "…and tapping again toggles");
  TODAY.handwriting = { ...TODAY.handwriting, spot: checked };
  await click([...view.querySelectorAll(".today-spot button")].find((b) => b.textContent === "Check"));
  await sleep(200);
  must(calls.includes("POST /api/practice/spot"), "Check asks the server to judge");
  must(doc.querySelector("#view .spot-feedback")?.textContent
       === "You found 2 of the 3. 1 word you marked is fine — un-tap it. Keep looking!",
       "…and says how many, never which");
  must(doc.querySelectorAll("#view .today-item")[2].textContent.includes("2 of 3 mistakes found"),
       "…the strip item too");
  must(words().filter((b) => b.classList.contains("is-marked")).length === 3,
       "…his marks stay where they were");
  await click([...doc.querySelectorAll("#view .today-spot button")]
    .find((b) => b.textContent === "Another passage"));
  await sleep(200);
  must(calls.includes("POST /api/practice/spot/new"), "'Another passage' asks for a new one");

  TODAY.handwriting = { ...TODAY.handwriting, spot: { ...checked, checks: 3, hint: [[8, 10]] } };
  const hinted = await boot(VIEWER);
  const hw = [...hinted.doc.querySelectorAll("#view .spot-word")];
  must(hw.filter((b) => b.classList.contains("is-hint")).length === 3
       && hw[9].classList.contains("is-hint"), "after a few checks the sentence still holding one is shaded");
  must(hinted.doc.querySelector("#view .spot-feedback")?.textContent.includes("yellow"),
       "…and he's told to look there");

  const fixes = [{ i: 0, at: [0], type: "capital", wrong: "the", right: "The",
                   why: "A sentence starts with a capital letter: “The”." },
                 { i: 7, at: [7, 8], type: "punctuation", wrong: "shed", right: "shed.",
                   why: "A full stop goes at the end of a sentence: “shed. It”." },
                 { i: 10, at: [10], type: "capital", wrong: "monday", right: "Monday.",
                   why: "Days and months start with a capital letter: “Monday”." }];
  const text = "The dog found a bone under the shed. It was Monday.";
  TODAY.handwriting = { ...TODAY.handwriting, passage: text, question: "What did the dog find?",
                        spot: { ...spot, checks: 2, done: true, sets_done: 1, fixes, text,
                                question: "What did the dog find?" } };
  const done = await boot(VIEWER);
  const dv = done.doc.getElementById("view");
  must(dv.querySelector(".spot-done")?.textContent === "You found all the mistakes!", "done: he's told so");
  must(dv.querySelectorAll(".spot-fixes li").length === 3
       && dv.querySelector(".spot-fixes").textContent.includes("monday → Monday."),
       "…with each fix and why");
  must(dv.querySelector(".spot-copy-lbl")?.textContent.includes("Now copy it out")
       && dv.querySelectorAll(".today-spot .today-passage-text mark.spot-fixed").length === 3,
       "…then the right version to copy, the fixed words highlighted");
  must(dv.querySelector(".today-question-text")?.textContent === "What did the dog find?",
       "…and its question to answer underneath");
  must(dv.querySelectorAll(".today-item")[2].classList.contains("is-done"),
       "the Mistakes item is ticked");
  must(!dv.querySelector(".today-all"), "…but the page is still to do");

  TODAY.handwriting = { ...TODAY.handwriting, due: false, up_to_date: true,
                        spot: { ...TODAY.handwriting.spot, from: "extra" } };
  const off = await boot(VIEWER);
  must(off.doc.querySelector("#view .today-all")?.textContent === "All four done!",
       "a day off with the mistakes found: all four done");
  must(off.doc.querySelector("#view .spot-copy-lbl")?.textContent.includes("No page needed today"),
       "…and copying it is offered, not asked for");
  // after a check that missed some: which KINDS are still to find is the hint
  TODAY.handwriting = { ...TODAY.handwriting, due: true, up_to_date: false,
                        spot: { ...spot, total: 4, compound_total: 2, stage: "mistakes",
                                checks: 1, last: { found: 2, extra: 1 }, marked: [0, 3, 10],
                                missing: { apostrophe: 1, comma: 1 } } };
  const kinds = await boot(VIEWER);
  must(!/apostrophe|comma|capital/.test(kinds.doc.querySelector("#view .today-spot .today-passage-lbl")?.textContent),
       "the prompt still names no kinds");
  must(kinds.doc.querySelector("#view .spot-feedback")?.textContent
       === "You found 2 of the 4. Still to find: an apostrophe and a comma in a list. "
         + "1 word you marked is fine \u2014 un-tap it.",
       "after a check, the hint is the kinds still to find");
  // under half found: no clue — he's told what earns one (Cliff, 2026-11-09)
  TODAY.handwriting = { ...TODAY.handwriting,
                        spot: { ...TODAY.handwriting.spot, last: { found: 1, extra: 3 },
                                missing: {}, hint: [], clue_at: 2 } };
  const under = await boot(VIEWER);
  must(under.doc.querySelector("#view .spot-feedback")?.textContent
       === "You found 1 of the 4. 3 words you marked are fine — un-tap them. "
         + "Find 2 and you'll get a clue.",
       "under half found: no clue, and told how many earn one");

  // step two: the compound words, in the passage the right way round
  const RIGHT = "The dog found a bone under the shed. It was Monday.".split(" ");
  TODAY.handwriting = { ...TODAY.handwriting,
    spot: { ...spot, stage: "compounds", shown: RIGHT, total: 3, compound_total: 2,
            mistake_checks: 1, checks: 1, last: { found: 1, extra: 1 }, marked: [1],
            fixes, hint: [] } };
  const comp = await boot(VIEWER);
  const cv = comp.doc.getElementById("view");
  must(cv.querySelector(".spot-done")?.textContent === "You found all the mistakes — first go!",
       "step two: the mistakes are done, first go");
  must(cv.querySelector(".spot-copy-lbl")?.textContent.includes("Now find the 2 compound words"),
       "…now the compound words");
  TODAY.handwriting.spot.shown = "The sunflower and the football found a bone.".split(" ");
  const ex2 = await boot(VIEWER);
  must(ex2.doc.querySelector("#view .spot-copy-lbl")?.textContent.includes("like rain + bow"),
       "…its example is never a word in the passage (sunflower, football here)");
  must(cv.querySelectorAll(".spot-word").length === RIGHT.length
       && cv.querySelectorAll(".spot-word.is-marked").length === 1,
       "…every word of the right passage to tap, his last marks kept");
  must(cv.querySelector(".spot-feedback")?.textContent
       === "You found 1 of the 2. 1 word you marked isn't — un-tap it. Keep looking!",
       "…told how many, never which");
  must(cv.querySelectorAll(".today-item")[2].textContent.includes("1 of 2 compound words"),
       "…and the strip says so");
  must(!cv.querySelector(".spot-copy-lbl + .today-passage-text"), "…no copying yet");

  TODAY.handwriting = { ...TODAY.handwriting, passage: text,
    spot: { ...spot, stage: "done", done: true, sets_done: 1, fixes, text, mistake_checks: 2,
            compound_checks: 1, compounds: [{ i: 1, at: [1], word: "dog", parts: ["d", "og"] },
                                             { i: 4, at: [4], word: "bone", parts: ["bo", "ne"] }],
            question: "What did the dog find?" } };
  const cdone = await boot(VIEWER);
  const cd = cdone.doc.getElementById("view");
  must(cd.querySelectorAll(".spot-done")[1]?.textContent === "And all the compound words — first go!",
       "done: the compound words too");
  must(cd.textContent.includes("dog = d + og"), "…each split into its two words");
  must(cd.querySelectorAll(".today-spot .today-passage-text .spot-compound").length === 2,
       "…and underlined in the passage to copy");
  for (const e of [errors, hinted.errors, done.errors, off.errors, kinds.errors, under.errors, comp.errors, ex2.errors, cdone.errors])
    must(e.length === 0, "no script errors" + (e.length ? ": " + e.join(" | ") : ""));
}

// ── extra credit: the A4 page for a day off a timeout ──────────────────────
console.log("-- extra credit ------------------------------------------------");
{
  const LONG = Array.from({ length: 40 }, (_, i) => `Sentence ${i + 1} of the long passage about the lighthouse.`).join(" ");
  const tmo = { id: "ab12cd34", subject: "luke", subject_name: "Luke", service: "youtube",
                service_name: "YouTube", groups: ["kids", "tv"], started_at: iso(3600e3), days: 5,
                until: "2026-11-21", days_left: 4, extended: 1, credited: 1, today_done: false,
                checked_today: false, extend_at: "20:00", extend_days: 1 };
  TODAY.timeouts = [tmo]; STATE.timeouts = [tmo];
  const extra = { offered: true, need: 0.95, days_off: 1, per_day: 1, passage: LONG, words: 200,
                  number: 2, for: [{ service: "youtube", until: "2026-11-21" }],
                  today: { pages: 0, earned: 0, last: null } };
  TODAY.handwriting = { ...TODAY.handwriting, spot: null, passage: "The dog found a bone.", done: false,
                        due: true, up_to_date: false, extra };
  const { doc, errors } = await boot(VIEWER);
  const view = doc.getElementById("view");
  const box = view.querySelector(".today-extra");
  must(!!box, "an extra page on offer: a box of its own on his strip");
  must(box && box.querySelector(".today-passage-lbl")?.textContent === "Extra credit — 1 day off your youtube timeout",
       "…saying what it earns and off what");
  must(box && box.textContent.includes("Warden has to be able to read 95% of it"), "…and the bar");
  must(box && box.querySelector(".today-extra-text")?.textContent === LONG
       && box.textContent.includes("200 words — about a side of A4"), "…with the passage, and how long");
  must(view.querySelector(".today-timeout")?.textContent.includes("1 day taken off for extra pages"),
       "the timeout banner counts the days taken off");

  TODAY.handwriting.extra = { ...extra, today: { pages: 1, earned: 0,
    last: { page_id: 9, status: "accepted", legibility: 0.91, words: 190, earned: false, problem: "" } } };
  const short = await boot(VIEWER);
  const sb = short.doc.querySelector("#view .today-extra");
  must(sb && sb.querySelector(".today-extra-last")?.textContent
       === "Your last page: Warden could read 91% of it — 95% is needed. Have another go at the same passage, slowly and neatly.",
       "a page that fell short: told how far off, and to try the same passage again");
  must(sb && sb.querySelector(".today-extra-text")?.textContent === LONG, "…which is still shown");

  TODAY.handwriting.extra = { ...extra, today: { pages: 1, earned: 0,
    last: { page_id: 9, status: "date_missing", legibility: null, words: 190, earned: false,
            problem: "I can't see a date at the top." } } };
  const nodate = await boot(VIEWER);
  must(nodate.doc.querySelector("#view .today-extra-last")?.textContent
       === "Your last page didn't count: I can't see a date at the top.",
       "an extra page with no date: the same words as any page");

  TODAY.handwriting.extra = { ...extra, number: 3, today: { pages: 2, earned: 1,
    last: { page_id: 10, status: "accepted", legibility: 0.97, words: 201, earned: true, problem: "" } } };
  const won = await boot(VIEWER);
  const wb = won.doc.querySelector("#view .today-extra");
  must(wb && wb.querySelector(".spot-done")?.textContent === "Extra page done — 1 day off your youtube timeout!",
       "earned: he's told so");
  must(wb && wb.textContent.includes("Warden read 97% of it. That's today's — another tomorrow, if you like."),
       "…how much was read, and that today's is done");
  must(wb && !wb.querySelector(".today-extra-text"), "…and the next passage waits for tomorrow");

  TODAY.handwriting.extra = { offered: false, need: 0.95, days_off: 1, per_day: 1,
                              today: { pages: 0, earned: 0, last: null } };
  TODAY.timeouts = []; STATE.timeouts = [];
  const none = await boot(VIEWER);
  must(!none.doc.querySelector("#view .today-extra"), "no timeout, nothing tried: no box");

  // a parent: the extra passage card, the badges on an extra page, the Timeouts box
  PAGES.extra = { enabled: true, offered: true, words_asked: 200, need: 0.95, days_off: 1, per_day: 1,
                  number: 2, text: LONG, words: 200, by: "model", title: "The lighthouse",
                  earned: 1, earned_today: 1 };
  PAGES.pages = [
    { id: 10, file: "Scan_0010.pdf", seen_at: iso(30e3), status: "accepted", image: true, kind: "extra",
      credit: "ab12cd34", problem: "", detail: "", decided_by: "warden", words: 201, legibility: 0.97, pages: 1,
      passage: "The dog found a bone.", task: { n: 5, extra: { n: 1, text: LONG, words: 200 } },
      reading: { handwritten: true, date: { text: "16/11/26", line: 1 }, body: LONG, notes: "" } },
    ...PAGES.pages];
  TODAY.timeouts = [tmo]; STATE.timeouts = [tmo];
  const parent = await boot(PARENT, { "/api/timeouts": { timeouts: [{ ...tmo, reason: "warned", actor: "user:cliff",
    history: [{ at: iso(3600e3), by: "user:cliff", change: 5, until: "2026-11-21", why: "started: 5 days" },
              { at: iso(1800e3), by: "warden", change: -1, until: "2026-11-20", why: "Luke's extra page (97% read back)", credit: true }],
    open_on: [] }], ended: [], config: { default_days: 5 }, today_done: false } });
  const pv = parent.doc.getElementById("view");
  const card = pv.querySelector(".hw-extra");
  must(card && card.textContent.includes("Extra passage #2 · 200 words · asked for 200 · written by the model · “The lighthouse” · on offer — a timeout stands"),
       "a parent sees the extra passage: number, length, who wrote it, on offer");
  must(card && card.textContent.includes("1 day off every timeout of his for an A4 page Warden can read 95% of (spelling forgiven), 1 a day at most. 1 earned so far, 1 today."),
       "…and the terms and tally");
  const page = pv.querySelector(".hw-page");
  must(page && [...page.querySelectorAll(".badge")].map((b) => b.textContent).join("|") === "Counted|Extra page|a day off",
       "an extra page that earned the day is badged as both");
  must(page && page.textContent.includes("97% of the passage read back") && page.textContent.includes("earned a day off")
       && page.textContent.includes("The extra passage: Sentence 1"), "…with its facts against the EXTRA passage");
  await parent.click(parent.doc.querySelector('[data-view="dashboard"]'));
  await sleep(150);
  const bar = parent.doc.querySelector(".timeout-bar");
  must(bar && bar.textContent.includes("1 day off for extra pages") && bar.textContent.includes("1 day added for work not done"),
       "the Timeouts box counts days off apart from days added");
  must(bar && bar.querySelector(".timeout-history")?.textContent.includes("−1 day · Luke's extra page (97% read back)"),
       "…and the record shows the day off");
  for (const e of [errors, short.errors, nodate.errors, won.errors, none.errors, parent.errors])
    must(e.length === 0, "no script errors" + (e.length ? ": " + e.join(" | ") : ""));
}

// ── 2026-11-28: the back-to-front grid, the day's challenge, neatness ──────
console.log("-- spot the back-to-front numbers --------------------------------");
{
  const glyph = [[[0.1, 0.0], [0.5, 0.5], [0.1, 1.0]]];
  const stats = { right: 7, tried: 10, first_time: 6, corrected: 1, streak: 0,
                  written: { tried: 6, right: 5 }, spotted: { tried: 4, right: 2 } };
  const over = { done: true, passed: false, why: "wrong", reversed: [1], found: [], tapped: 0,
                 digits: [5, 3, 7], seconds: 1.2, allowed: 5, stats };
  const m = await boot(VIEWER, {
    "/api/practice/next": { task_id: "m1", kind: "mirror", cells: 3, seconds: 5, subject: "luke" },
    "POST /api/practice/mirror/start": { task_id: "m1", seconds: 5, cells: [glyph, glyph, glyph] },
    "POST /api/practice/mirror/tap": over,
  });
  const mv = m.doc.getElementById("view");
  must(mv.querySelector(".mirror-card .pad-ask")?.textContent === "Spot the back-to-front numbers"
       && mv.textContent.includes("3 numbers are coming") && mv.textContent.includes("you have 5 seconds"),
       "a grid round says what's coming and how long he has");
  must(mv.querySelectorAll(".mirror-cell").length === 0 && !mv.querySelector(".pad-row"),
       "…no grid before Go, and no drawing boxes");
  must(!m.calls.some((c) => c.includes("mirror/start")), "…and nothing asked of the server yet");
  await m.click(mv.querySelector(".mirror-card .btn-primary"));
  await sleep(120);
  must(m.calls.includes("POST /api/practice/mirror/start"), "Go asks the server for the grid (a signed-out write)");
  let cells = [...m.doc.querySelectorAll("#view .mirror-cell")];
  must(cells.length === 3 && !!m.doc.querySelector("#view .mirror-clock-fill"),
       "the grid appears with its clock");
  must(cells.every((c) => !c.disabled && !c.querySelector(".mirror-tag")),
       "…every cell tappable, none marked");
  cells[0].dispatchEvent(new m.window.Event("pointerdown", { bubbles: true }));
  await sleep(150);
  must(m.calls.includes("POST /api/practice/mirror/tap"), "a tap goes to the server to judge");
  const mv2 = m.doc.getElementById("view");
  must(mv2.querySelector(".pad-headline")?.textContent === "That 5 was the right way round",
       "a wrong tap ends the round and says why");
  cells = [...mv2.querySelectorAll(".mirror-cell")];
  must(cells[0].classList.contains("is-wrong") && cells[1].classList.contains("is-missed")
       && cells[1].textContent.includes("back to front") && cells.every((c) => c.disabled),
       "…the one he tapped and the one that WAS back to front are both marked");
  must([...mv2.querySelectorAll(".btn")].some((b) => b.textContent === "Try again"), "…and he can try again");
  must(mv2.querySelector(".pad-score")?.textContent.includes("5 written, 2 spotted"),
       "the score strip tells the two kinds apart");
  must(m.errors.length === 0, "no script errors" + (m.errors.length ? ": " + m.errors.join(" | ") : ""));
}

console.log("-- the day's challenge --------------------------------------------");
{
  const fixes = [{ i: 0, at: [0], type: "capital", wrong: "the", right: "The", why: "starts the sentence" }];
  const base = { day: "2026-11-28", k: 0, done: false, total: 4, missing: {}, clue_at: 2,
                 compound_total: 0, mistake_checks: 1, compound_checks: 0, from: "passage",
                 sets: 1, sets_done: 0, hint: [], fixes, stage: "challenge", checks: 0,
                 challenge_checks: 0, last: null, marked: [] };
  const hwBase = { day: "2026-11-28", done: false, due: true, up_to_date: false, pages: 0,
                   every_days: 2, set_up: true, problem: "No page scanned yet today.", task: "copy",
                   passage: "", recent: [], extra: null,
                   neatness: { need: 0.5, decides: true, last: null } };
  const today = (spot, more = {}) => ({ ...TODAY, timeouts: [], handwriting: { ...hwBase, ...more, spot } });

  // choosing: three questions, the passage hidden
  const choice = { ...base, shown: [], challenge_total: 2, challenge: {
    kind: "sequences", mech: "choice", label: "Letter sequences", total: 2, passage: false, wrong: [],
    prompt: "Which letter comes next?", aid: "A B C",
    questions: [{ q: "A, C, E, G, ?", options: ["H", "I", "J", "K"] },
                { q: "Z, Y, X, W, ?", options: ["U", "T", "V", "S"] }] } };
  const c = await boot(VIEWER, { "/api/practice/today": today(choice),
    "POST /api/practice/spot": { ...choice, result: { found: 1, total: 2, extra: 0, done: false, refused: "", stage: "challenge" } } });
  const cv = c.doc.getElementById("view");
  must(cv.querySelector(".spot-done")?.textContent.includes("You found all the mistakes"),
       "the challenge comes after the mistakes are found");
  must(cv.querySelector(".challenge .spot-copy-lbl")?.textContent === "Now: Letter sequences"
       && cv.querySelector(".challenge-prompt")?.textContent === "Which letter comes next?",
       "…named, with what to do");
  must(cv.querySelectorAll(".challenge-q").length === 2 && cv.querySelectorAll(".challenge-option").length === 8
       && cv.querySelectorAll(".spot-word").length === 0 && cv.querySelector(".challenge-aid")?.textContent === "A B C",
       "…each question with its options, the alphabet to count on, and no passage");
  must(cv.querySelectorAll(".today-item")[2].textContent.includes("mistakes found — now letter sequences"),
       "…and the strip says where he's up to");
  await c.click(cv.querySelectorAll(".challenge-option")[1]);
  must(c.doc.querySelectorAll("#view .challenge-option.is-picked").length === 1
       && c.doc.querySelectorAll("#view .challenge-option")[1].classList.contains("is-picked"),
       "tapping an option picks it");
  await c.click([...c.doc.querySelectorAll("#view .spot-actions .btn")].find((b) => b.textContent === "Check"));
  must(c.calls.includes("POST /api/practice/spot"), "Check sends his answers to the server");

  const hinted = await boot(VIEWER, { "/api/practice/today": today({ ...choice, checks: 3, challenge_checks: 3,
    last: { found: 1, extra: 0 }, marked: [1, 0], challenge: { ...choice.challenge, wrong: [1] } }) });
  const hv = hinted.doc.getElementById("view");
  must(hv.querySelectorAll(".challenge-option.is-picked").length === 2, "his last answers are still picked after a check");
  must(hv.querySelectorAll(".challenge-q")[1].classList.contains("is-hint")
       && !hv.querySelectorAll(".challenge-q")[0].classList.contains("is-hint")
       && hv.querySelector(".spot-feedback")?.textContent === "1 of 2 right. Have another look at the yellow one.",
       "an earned clue shades the question that's still wrong — never the answer");

  // ordering: build the sentence
  const order = { ...base, shown: [], challenge_total: 4, challenge: {
    kind: "shuffled", mech: "order", label: "Shuffled sentences", total: 4, passage: false,
    prompt: "Tap them in the right order.", words: ["sat", "owl", "still", "the"] } };
  const o = await boot(VIEWER, { "/api/practice/today": today(order) });
  const chips = () => [...o.doc.querySelectorAll("#view .challenge-pool .challenge-chip")];
  must(chips().length === 4 && o.doc.querySelector("#view .challenge-built")?.classList.contains("is-empty"),
       "a shuffled sentence: the jumbled words, and an empty line to build on");
  await o.click(chips()[3]);
  await o.click(chips()[1]);
  const built = () => [...o.doc.querySelectorAll("#view .challenge-built .challenge-chip")].map((b) => b.textContent);
  must(built().join(" ") === "the owl" && chips()[3].disabled && chips()[1].disabled,
       "tapping words builds the sentence in that order, each word used once");
  await o.click(o.doc.querySelector("#view .challenge-built .challenge-chip"));
  must(built().join(" ") === "owl" && !chips()[3].disabled, "tapping a placed word takes it back out");
  const part = await boot(VIEWER, { "/api/practice/today": today({ ...order, checks: 1, challenge_checks: 1,
    last: { found: 2, extra: 0 }, marked: [3, 1, 0, 2] }) });
  must(part.doc.querySelector("#view .spot-feedback")?.textContent
       === "The first 2 words are in the right place. Keep going from there.",
       "a check says how far the sentence is right from the start");

  // tapping: synonyms, with their clues, in the right passage
  const RIGHT = "The owl was enormous and timid.".split(" ");
  const tap = { ...base, shown: RIGHT, challenge_total: 2, challenge: {
    kind: "synonyms", mech: "tap", label: "Synonyms", total: 2, passage: true, wrong: [],
    prompt: "Find the word that means the SAME as each of these.", clues: ["very big", "shy"] } };
  const t = await boot(VIEWER, { "/api/practice/today": today(tap) });
  const tv = t.doc.getElementById("view");
  must([...tv.querySelectorAll(".challenge-clues li")].map((l) => l.textContent).join("|") === "very big|shy"
       && tv.querySelectorAll(".challenge .spot-word").length === RIGHT.length,
       "synonyms: the clues, and every word of the passage to tap");

  // done: the answers with their whys, then the passage to copy — neatly
  const done = { ...base, stage: "done", done: true, sets_done: 1, text: RIGHT.join(" "), shown: RIGHT,
    challenge_checks: 1, challenge: { ...choice.challenge, answers: [
      { q: "A, C, E, G, ?", answer: "I", why: "It goes forwards 2 letters each time." },
      { q: "Z, Y, X, W, ?", answer: "V", why: "It goes backwards 1 letter each time." }] } };
  const d = await boot(VIEWER, { "/api/practice/today": today(done) });
  const dv = d.doc.getElementById("view");
  must(dv.querySelectorAll(".spot-done")[1]?.textContent === "And letter sequences — first go!",
       "done: the challenge too");
  must(dv.textContent.includes("A, C, E, G, ? → I — It goes forwards 2 letters each time."),
       "…each answer with its why");
  must(dv.querySelector(".today-spot .spot-copy-lbl:not(.challenge .spot-copy-lbl)")?.textContent
       .includes("Write it neatly — it needs 10 out of 20 for neatness to count."),
       "the passage to copy says how neat it has to be");

  // neatness on the strip, and for a parent
  const neat = await boot(VIEWER, { "/api/practice/today": today(done, { done: true, up_to_date: true, pages: 1,
    problem: "", neatness: { need: 0.5, decides: true, last: { page_id: 9, score: 0.55, counted: true,
      weakest: "lines", tip: "Keep each line straight.", criteria: {} } } }) });
  must(neat.doc.getElementById("view").textContent.includes("Neatness: 11 out of 20 (it needs 10 out of 20). Next time: Keep each line straight."),
       "a page that counted shows its neatness, the bar and what to work on");
  const parent = await boot(PARENT, { "/api/handwriting/pages": { ...PAGES,
    pages: [{ ...PAGES.pages[0], status: "untidy", quality: 0.425, problem: "Your writing isn't neat enough to count yet" }],
    quality: { enabled: true, decides: true, minimum: 0.5, reads: 2,
               history: [{ id: 1, day: "2026-11-27", score: 0.5 }, { id: 2, day: "2026-11-28", score: 0.425 }] },
    challenge: { enabled: true, areas: 2, atom_at: iso(3600e3), next: "comprehension",
      kinds: [{ kind: "sequences", label: "Letter sequences", score: 23.4, in_rotation: true, last: 0,
                topics: [{ subject: "Verbal Reasoning", atom: "Letter Sequences", score: 23.4 }] },
              { kind: "comprehension", label: "Reading comprehension", score: 29.6, in_rotation: true, last: null,
                topics: [{ subject: "English", atom: "Fiction", score: 25.7 }] },
              { kind: "compounds", label: "Compound words", score: 54.2, in_rotation: false, last: 1, topics: [] }],
      weakest: [{ subject: "Verbal Reasoning", atom: "Spot the Connection", score: 20.1 }] },
    spot: { day: "2026-11-28", sets: [{ ...PAGES.spot.sets[0], compounds: [], compound_checks: [],
      challenge: { kind: "sequences", label: "Letter sequences", total: 3, by: "code", answers: ["I", "V", "K"],
                   checks: [{ at: iso(5e5), found: 1, extra: 0, repeat: false },
                            { at: iso(4e5), found: 3, extra: 0, repeat: false }] } }] } } });
  const pv = parent.doc.getElementById("view");
  must(pv.textContent.includes("In rotation (his weakest 2 by Atom): Letter sequences 23% · Reading comprehension 30%. Next up: Reading comprehension."),
       "a parent sees which challenges are in rotation, by Atom, and what's next");
  must(pv.textContent.includes("Spot the Connection 20%"), "…and his weakest Atom topics");
  must(pv.textContent.includes("A page under 10 out of 20 doesn't count.")
       && pv.textContent.includes("2 pages graded so far, averaging 9.3 out of 20."),
       "…the neatness bar and how his pages have averaged");
  must(pv.textContent.includes("Challenge — Letter sequences: I; V; K · each check: 1/3, 3/3"),
       "…today's challenge with its answers and each check");
  const pg = pv.querySelector(".hw-page");
  must(pg?.querySelector(".badge")?.textContent === "Not neat enough" && pg.textContent.includes("neatness 8.5 out of 20"),
       "…and a page that fell short, badged with its score");
  for (const e of [c.errors, hinted.errors, o.errors, part.errors, t.errors, d.errors, neat.errors, parent.errors])
    must(e.length === 0, "no script errors" + (e.length ? ": " + e.join(" | ") : ""));
}

if (problems.length) {
  console.log("\nFAILED:\n  - " + problems.join("\n  - "));
  process.exit(1);
}
console.log("\nALL PASS");
