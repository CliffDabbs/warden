/* ============================================================================
 * Warden — app.js
 * A no-build, vanilla-JS single-page app for the Warden parental-control hub.
 *
 * Structure (top → bottom):
 *   1. dom helpers        — a tiny hyperscript `h()` (safe: strings become text)
 *   2. formatters/icons   — time, cron, trigger + action humanizers, SVG icons
 *   3. API layer          — fetch wrapper over /api/*, and the read-only gate
 *   4. store              — plain object; explicit render(), no magic reactivity
 *   5. live client        — /ws with 5s /api/state polling fallback + reconnect
 *   6. view renderers     — dashboard / rules / sources / activity / about
 *   7. boot               — wire tabs, load config, connect live, mount default
 *
 * The API returns ServiceState as the strings "allowed" (=on) / "blocked" (=off).
 * ========================================================================== */
(() => {
"use strict";

/* ── 1. dom helpers ─────────────────────────────────────────────────────── */

/** Hyperscript. attrs: {class, text, html(trusted), dataset, on<Event>, ...attrs}.
 *  Children may be nodes, strings (→ text nodes, XSS-safe), arrays, or null. */
function h(tag, attrs, ...kids) {
  const node = document.createElement(tag);
  if (attrs) for (const [k, v] of Object.entries(attrs)) {
    if (v == null || v === false) continue;
    if (k === "class") node.className = v;
    else if (k === "text") node.textContent = v;
    else if (k === "html") node.innerHTML = v;                 // trusted constants only
    else if (k === "dataset") Object.assign(node.dataset, v);
    else if (k === "value") node.value = v;
    else if (k === "checked") node.checked = !!v;
    else if (k.startsWith("on") && typeof v === "function")
      node.addEventListener(k.slice(2).toLowerCase(), v);
    else if (v === true) node.setAttribute(k, "");
    else node.setAttribute(k, v);
  }
  appendKids(node, kids);
  return node;
}
function appendKids(node, kids) {
  for (const kid of kids.flat(Infinity)) {
    if (kid == null || kid === false) continue;
    node.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
}
const $ = (sel, root = document) => root.querySelector(sel);

/** Accessible switch (real checkbox styled as a track+thumb). */
function toggle({ checked, onchange, label, disabled, danger }) {
  const input = h("input", {
    type: "checkbox", checked, disabled, "aria-label": label,
    onchange: (e) => onchange(e.target.checked),
  });
  return h("label", { class: "switch" + (danger ? " switch-danger" : "") },
    input, h("span", { class: "track" }, h("span", { class: "thumb" })));
}

/* ── 2. formatters + icons ──────────────────────────────────────────────── */

function fmtTime(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (isNaN(d)) return "—";
  return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}
function fmtDateTime(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (isNaN(d)) return "—";
  return d.toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
}
function timeAgo(iso) {
  if (!iso) return "never";
  const s = (Date.now() - new Date(iso).getTime()) / 1000;
  if (isNaN(s)) return "—";
  if (s < 60) return "just now";
  if (s < 3600) return Math.floor(s / 60) + "m ago";
  if (s < 86400) return Math.floor(s / 3600) + "h ago";
  return Math.floor(s / 86400) + "d ago";
}

/** Best-effort human hint for a 5-field cron (falls back to the raw string). */
function cronHint(cron) {
  if (!cron || typeof cron !== "string") return "";
  const p = cron.trim().split(/\s+/);
  if (p.length !== 5) return cron;
  const [m, hr] = p;
  const hhmm = (hh, mm) => `${String(hh).padStart(2, "0")}:${String(mm).padStart(2, "0")}`;
  // every-N-minutes window, e.g. "*/30 6-21 * * *"
  if (m.startsWith("*/")) {
    const win = /^(\d+)-(\d+)$/.exec(hr);
    const span = win ? ` between ${win[1]}:00–${win[2]}:00` : "";
    return `every ${m.slice(2)} min${span}`;
  }
  // list of fixed times, e.g. "0 7,13,18 * * *"
  if (/^\d+$/.test(m) && /^[\d,]+$/.test(hr)) {
    const times = hr.split(",").map((h2) => hhmm(h2, m)).join(", ");
    return `daily at ${times}`;
  }
  return cron;
}

const TRIGGER_ICONS = { schedule: "⏰", signal: "⚡", manual: "✋" };
function triggerInfo(trig) {
  if (!trig) return { icon: "•", label: "not compiled" };
  if (trig.kind === "schedule")
    return { icon: TRIGGER_ICONS.schedule, label: trig.describe || cronHint(trig.cron) };
  if (trig.kind === "signal")
    return { icon: TRIGGER_ICONS.signal, label: trig.describe || `when ${trig.signal}` };
  return { icon: TRIGGER_ICONS.manual, label: trig.describe || "manual" };
}

/** One-line human echo of a compiled action. */
function actionText(a) {
  const onoff = (st) => (st === "blocked" ? "block" : "allow");
  switch (a.kind) {
    case "set_service":    return `${onoff(a.state)} ${a.service} · ${a.group}`;
    case "set_group":      return `${a.state === "blocked" ? "disable all" : "enable all"} ${a.group} devices`;
    case "set_client":     return `${a.state === "blocked" ? "disable" : "enable"} ${a.client}`;
    case "set_client_service": return `${a.state === "blocked" ? "block" : "allow"} ${a.service} on ${a.client}`;
    case "set_protection": return `protection ${a.enabled ? "on" : "off"}`;
    case "add_rule":       return `+ filter ${a.rule}`;
    case "remove_rule":    return `− filter ${a.rule}`;
    default:               return a.kind;
  }
}

// small inline SVG icon set keyed by config service `icon` names (no icon font).
const ICON_PATHS = {
  globe:   `<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3c2.6 2.6 2.6 15.4 0 18M12 3c-2.6 2.6-2.6 15.4 0 18"/>`,
  youtube: `<rect x="3" y="6" width="18" height="12" rx="3.5"/><path d="M11 9.3l4.2 2.7-4.2 2.7z" fill="currentColor" stroke="none"/>`,
  film:    `<rect x="3" y="4" width="18" height="16" rx="2.5"/><path d="M8 4v16M16 4v16M3 9h5M16 9h5M3 15h5M16 15h5"/>`,
  music:   `<path d="M9 18V6l11-2v11"/><circle cx="6" cy="18" r="3"/><circle cx="17" cy="15" r="3"/>`,
  gamepad: `<rect x="2.5" y="7.5" width="19" height="9" rx="4.5"/><path d="M7 11v3M5.5 12.5h3"/><circle cx="16" cy="11.5" r="1"/><circle cx="18" cy="13.5" r="1"/>`,
  message: `<path d="M4.5 5h15v10H9l-4.5 4V5z"/>`,
  "rotate-ccw": `<path d="M3 4v6h6"/><path d="M3.5 13.5A8.5 8.5 0 1 0 6 6.5L3 10"/>`,
  shield:  `<path d="M12 3l7 3v5c0 5-3.5 8-7 9.5C8.5 19 5 16 5 11V6z"/><path d="M9 12l2 2 4-4.5"/>`,
  play:    `<path d="M7 4.5l12 7.5-12 7.5z"/>`,
  stop:    `<rect x="5.5" y="5.5" width="13" height="13" rx="2"/>`,
  zap:     `<path d="M13 2L5 13h6l-1 9 8-11h-6z"/>`,
  clock:   `<circle cx="12" cy="12" r="9"/><path d="M12 7.5V12l3.5 2"/>`,
  edit:    `<path d="M4 20h4L20 8l-4-4L4 16z"/><path d="M14.5 5.5L18.5 9.5"/>`,
};
function icon(name, size = 18) {
  const inner = ICON_PATHS[name] || ICON_PATHS.globe;
  return h("span", {
    class: "ico",
    html: `<svg viewBox="0 0 24 24" width="${size}" height="${size}" fill="none"
             stroke="currentColor" stroke-width="1.6" stroke-linecap="round"
             stroke-linejoin="round">${inner}</svg>`,
  });
}

/* ── 3. API layer ───────────────────────────────────────────────────────── */

/* Warden has two tiers: anyone may SEE the state of things, only a signed-in account
 * may CHANGE it. The server enforces that on every request — everything below is the
 * browser being honest about it up front, so a viewer gets "sign in to change this"
 * instead of a control that looks live and then 401s. */

const READ_ONLY = "Read-only — sign in to change anything in Warden.";

/** May this browser change anything?
 *  Unknown (config not loaded yet, or the request for it failed) counts as YES: the
 *  server is the one that decides, and it answers 401 either way. Guessing "no" here
 *  would grey out a parent's controls over a hiccup fetching /api/config. */
function canControl() { return !store.auth || store.auth.can_control !== false; }
/** May this browser press Run? Parents can; so can a kid account, which can do
 *  nothing else. Running a source is "go and look again"; running a rule is "apply
 *  the rule that already exists, now" — neither invents a decision. */
function canRun() { return !store.auth || store.auth.can_run !== false; }
/** The two things a kid may POST — mirrors `_KID_RUN` in auth.py. */
const RUNNABLE = /^\/(sources|automations)\/[^/]+\/run(\?|$)/;
/** Are there accounts at all? (false = Warden is wide open, nothing to sign in to.) */
function authOn() { return !!(store.auth && store.auth.enabled); }
function signInHref() { return "/login?next=" + encodeURIComponent(location.pathname); }

/** Re-read who we are. Called when a request comes back 401 — the cookie has expired,
 *  or a password changed — so the UI stops offering controls it no longer has.
 *  Re-entrancy-guarded: /config can 401 too (when even looking needs a sign-in), and
 *  that answer must not send us round again. */
let authRefreshing = false;
async function refreshAuth() {
  if (authRefreshing) return;
  authRefreshing = true;
  try {
    const cfg = await API.get("/config");
    if (cfg && cfg.auth) { store.config = cfg; store.auth = cfg.auth; render(); }
  } catch (e) {
    // Not even the config is readable: this Warden is private and we are signed out.
    // Nothing on the page can work, so go and get a session.
    if (e && e.status === 401) location.href = signInHref();
  } finally { authRefreshing = false; }
}

/* Writes a signed-out visitor may still make. Mirrors _PUBLIC_WRITE in auth.py:
 * the Numbers page is used by a child who has no account, and the server lets this
 * one through. Without the same exception here the gate below would refuse it before
 * it ever left the browser. */
const PUBLIC_WRITES = new Set(["/practice/attempt", "/practice/check-now"]);

const API = {
  base: "/api",
  async req(method, path, body) {
    if (method !== "GET" && !canControl()
        && !PUBLIC_WRITES.has(path) && !(canRun() && RUNNABLE.test(path))) {
      const err = new Error(READ_ONLY); err.status = 401; err.readOnly = true;
      throw err;
    }
    const opts = { method, headers: {} };
    if (body !== undefined) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    const res = await fetch(this.base + path, opts);
    const raw = await res.text();
    let data = null;
    if (raw) { try { data = JSON.parse(raw); } catch { data = raw; } }
    if (!res.ok) {
      let msg = (data && data.detail) || (typeof data === "string" && data) || res.statusText;
      if (typeof msg !== "string")   // pydantic validation errors: [{loc, msg, ...}]
        msg = Array.isArray(msg) ? msg.map((e) => e.msg || JSON.stringify(e)).join("; ")
                                 : JSON.stringify(msg);
      const err = new Error(msg); err.status = res.status; err.data = data;
      if (res.status === 401) { err.readOnly = true; if (path !== "/config") refreshAuth(); }
      throw err;
    }
    return data;
  },
  get(p)        { return this.req("GET", p); },
  post(p, b)    { return this.req("POST", p, b === undefined ? {} : b); },
  put(p, b)     { return this.req("PUT", p, b === undefined ? {} : b); },
  del(p, b)     { return this.req("DELETE", p, b); },
};

/* ── 4. store ───────────────────────────────────────────────────────────── */

const store = {
  view: "dashboard",
  connected: false,
  snapshot: null,     // StateSnapshot
  config: null,       // /api/config summary
  auth: null,         // {enabled, public_view, user, can_control} — who we are
  status: null,       // AdGuardStatus (about view)
  automations: [],    // Automation[] — the rules
  autoMeta: null,     // {llm}
  autoCatalog: null,  // facts/groups/services/devices the builder picks from
  autoDraft: "",      // the "describe an automation" box
  autoEditing: null,  // automation id open in the builder, or "new"
  autoEdit: null,     // the builder's working copy
  autoTest: {},       // last test result, by automation id and by part
  sources: [],        // source dicts
  signals: [],        // Signal[] (live values)
  audit: [],          // AuditEntry[]
  holds: {},          // "group/service" -> manual hold info (evaluator won't touch)
  targets: {},        // per-source weekly workload target, keyed by source key
  hostServices: [],   // managed services on hosts (start/stop over SSH)
  devices: [],        // DeviceInfo[] — every client AdGuard knows about
  durations: ["2h", "4h", "24h", "forever"],   // unblock windows offered by the API
  busyDevice: null,   // device name mid-request (disables its buttons)
  unblocks: {},       // device -> [{service, until, expires_at}] unblocked by hand
  devicesPage: null,  // GET /api/devices: devices, to sort, warnings, the watch
  protectionBusy: false,   // re-enable request in flight (protection gate)
  reminders: null,    // GET /reminders payload (school days, events, forms)
  remindersBusy: false,    // a re-read is in flight (it costs an LLM call)
  remindersAllDays: false, // "show more days" expanded past the first week
  remindersPoll: null,     // fallback timer while the message reading is still running
  showLlm: true,      // include the "llm_call" lines in the Activity feed
  llmOpen: null,      // id of the exchange whose transcript is on screen
  attempts: null,     // GET /attempts payload (who tried which service), or {denied}
  attemptsFilter: { hours: 24, service: "", outcome: "all", who: "all" },
  attemptsMore: false,     // "show every row" expanded past the first screenful
  attemptsPoll: null,      // refresh timer while the page is on screen
};

/** Merge live Signal(s) into store.signals, keyed by `key`. */
function upsertSignals(list) {
  const map = new Map(store.signals.map((s) => [s.key, s]));
  for (const s of list) map.set(s.key, s);
  store.signals = [...map.values()];
}

/* ── 5. live client (WebSocket + polling fallback) ──────────────────────── */

const live = {
  ws: null, pollTimer: null, reconnectTimer: null, backoff: 1000,

  connect() {
    clearTimeout(this.reconnectTimer);
    const proto = location.protocol === "https:" ? "wss" : "ws";
    let ws;
    try { ws = new WebSocket(`${proto}://${location.host}/ws`); }
    catch { this.scheduleReconnect(); return; }
    this.ws = ws;
    ws.onopen = () => { store.connected = true; this.backoff = 1000; this.stopPolling(); updateChrome(); };
    ws.onmessage = (e) => { try { this.onMessage(JSON.parse(e.data)); } catch {} };
    ws.onerror = () => { try { ws.close(); } catch {} };
    ws.onclose = () => {
      this.ws = null; store.connected = false; updateChrome();
      this.startPolling(); this.scheduleReconnect();
    };
  },

  scheduleReconnect() {
    clearTimeout(this.reconnectTimer);
    this.reconnectTimer = setTimeout(() => this.connect(), this.backoff);
    this.backoff = Math.min(this.backoff * 1.7, 15000);
  },

  // fallback: poll /api/state every 5s while the socket is down
  startPolling() {
    if (this.pollTimer) return;
    this.pollTimer = setInterval(async () => {
      try { applySnapshot(await API.get("/state")); } catch {}
    }, 5000);
  },
  stopPolling() { clearInterval(this.pollTimer); this.pollTimer = null; },

  onMessage(msg) {
    switch (msg.type) {
      case "state":   if (msg.holds !== undefined) store.holds = msg.holds || {};
                      if (msg.unblocks !== undefined) store.unblocks = msg.unblocks || {};
                      applySnapshot(msg.snapshot); break;
      case "signals": upsertSignals(msg.signals || []); if (store.view === "sources") render(); break;
      case "signal":  applySignal(msg.signal); break;
      case "audit":   applyAudit(msg.entry); break;
      // the message reading finished in the background — pick it up if we're looking
      case "reminders": if (store.view === "reminders") loadView("reminders"); break;
      case "error":   toast(msg.detail || "server error", "error"); break;
    }
  },
};

// live-update appliers — targeted where inputs must survive, else re-render.
function applySnapshot(snap) {
  if (!snap) return;
  if (snap.holds !== undefined) store.holds = snap.holds || {};   // /api/state carries them
  if (snap.unblocks !== undefined) store.unblocks = snap.unblocks || {};
  store.snapshot = snap;
  updateChrome();
  if (store.view === "dashboard") render();   // dashboard has no text inputs to lose
}
function applySignal(sig) {
  if (!sig) return;
  upsertSignals([sig]);
  applyTargetSignal(sig);
  if (/^(handwriting|practice|atom)\./.test(sig.key || "")) refreshTodaySoon(sig.key);
  if (store.view === "sources") patchSignalValue(sig);  // keep simulate inputs intact
}
/** The weekly-target row's "today" figure IS these signals, so patch it from them
 *  rather than refetching the target every time a collection lands. */
function applyTargetSignal(sig) {
  const t = sig.source && store.targets ? store.targets[sig.source] : null;
  if (!t || typeof sig.key !== "string") return;
  const patch = {};
  if (sig.key.endsWith(".islands_due_today")) patch.islands_due_today = sig.value;
  else if (sig.key.endsWith(".islands_completed_today")) patch.completed_today = sig.value;
  else if (sig.key.endsWith(".accuracy_today")) patch.accuracy = sig.value;
  // rushed_today carries the flagged islands themselves in its meta — the same shape
  // the target endpoint returns, so no extra fetch is needed to show them live.
  else if (sig.key.endsWith(".rushed_today")) patch.flagged = (sig.meta && sig.meta.flagged_islands_today) || [];
  else return;
  t.today = Object.assign({}, t.today, patch);
  if (sig.meta && sig.meta.basis) t.today.explain = sig.meta.basis;
  if (store.view === "sources") render();
}
function applyAudit(entry) {
  if (!entry) return;
  store.audit.unshift(entry);
  if (entry.action === "set_protection")
    store.protectionOffInfo = undefined;   // re-resolve who/why on the next gate render
  if (store.audit.length > 300) store.audit.pop();
  if (store.view === "activity") {
    const list = $("#auditList");
    if (list) { list.prepend(auditRow(entry)); while (list.children.length > 300) list.lastChild.remove(); }
  }
}

/* ── toasts ─────────────────────────────────────────────────────────────── */
function toast(text, kind = "") {
  const t = h("div", { class: "toast " + kind, text });
  $("#toasts").append(t);
  setTimeout(() => { t.style.opacity = "0"; setTimeout(() => t.remove(), 300); }, 3600);
}

/* ── chrome: status pill + live dot (updated without a full re-render) ───── */
function updateChrome() {
  const ag = store.snapshot && store.snapshot.adguard;
  const pill = $("#statusPill");
  if (pill) {
    const cls = !ag ? "status-unknown"
      : ag.mode === "live" && ag.reachable ? "status-live"
      : ag.reachable ? "status-fake" : "status-down";
    pill.className = "status-pill " + cls;
    const label = !ag ? "connecting…"
      : `AdGuard ${ag.mode}${ag.version ? " · " + ag.version : ""}`;
    pill.replaceChildren(
      ...[
        h("span", { class: "status-dot" }),
        h("span", { class: "status-label" }, label),
        ag && ag.protection_enabled === false
          ? h("span", { class: "status-sub" }, "· protection off") : null,
      ].filter(Boolean),   // DOM replaceChildren() coerces a bare null to the text "null"
    );
  }
  const dot = $("#liveDot");
  if (dot) {
    dot.className = "live-dot " + (store.connected ? "live-on" : "live-off");
    const txt = $(".live-dot-text", dot);
    if (txt) txt.textContent = store.connected ? "live" : "reconnecting";
  }
  updateAuthBox();
  updateProtectionGate();
}

/** Who you are, in the top bar — and the way in or out.
 *  Nothing at all when no accounts are configured: there is no session to show, and a
 *  permanent "open access" badge would just be noise. The About page says it there. */
function roleWord() {
  const a = store.auth || {};
  return a.role === "kid" ? "kid" : a.role === "parent" ? "" : "read-only";
}

function updateAuthBox() {
  const box = $("#authBox");
  if (!box) return;
  if (!authOn()) { box.replaceChildren(); return; }
  if (canControl()) {
    box.replaceChildren(
      h("span", { class: "authbox-who", title: "Signed in — you can change things" },
        icon("shield", 14), store.auth.user || "signed in"),
      h("a", { class: "btn btn-sm btn-ghost", href: "/logout" }, "Sign out"));
  } else if ((store.auth || {}).role === "kid") {
    // A kid is signed in, so offer Sign out rather than Sign in — telling someone
    // who IS signed in to sign in is the kind of small wrongness that makes a child
    // think the page is broken.
    box.replaceChildren(
      h("span", { class: "authbox-who", title: "Signed in — you can run the sources and rules" },
        icon("shield", 14), store.auth.user || "signed in"),
      h("span", { class: "authbox-ro", title: "You can run things, but not change them" }, "kid"),
      h("a", { class: "btn btn-sm btn-ghost", href: "/logout" }, "Sign out"));
  } else {
    box.replaceChildren(
      h("span", { class: "authbox-ro", title: READ_ONLY }, "read-only"),
      h("a", { class: "btn btn-sm btn-primary", href: signInHref() }, "Sign in"));
  }
}

/** The band across the top of a read-only view: what you can do, and how to do more. */
function readOnlyBanner() {
  return h("div", { class: "ro-banner" },
    icon("shield", 16),
    h("div", { class: "ro-text" },
      h("strong", {}, "Read-only. "),
      "This is everything Warden is doing right now. Signing in is what lets you " +
      "change it — and puts your name on the change."),
    h("a", { class: "btn btn-sm btn-primary", href: signInHref() }, "Sign in"));
}

/** Take every control in the mounted view out of service for a viewer.
 *
 * A sweep, rather than a `disabled` flag threaded through forty call sites — and the
 * failure modes point the right way round. Miss a control here and a viewer loses a
 * harmless expander; mark a mutating one `data-ro` by mistake and the server still
 * refuses it. Only controls that change what is ON SCREEN carry `data-ro`. */
function applyReadOnly() {
  const mount = $("#view");
  if (!mount) return;
  const ro = authOn() && !canControl();
  mount.classList.toggle("is-readonly", ro);
  if (!ro) return;
  const run = canRun();
  for (const el of mount.querySelectorAll("button, input, select, textarea")) {
    if (el.hasAttribute("data-ro")) continue;
    // A kid account keeps the Run buttons and loses everything else.
    if (run && el.hasAttribute("data-run")) continue;
    el.disabled = true;
    if (!el.title) el.title = run ? "That needs a grown-up" : "Sign in to change this";
  }
}

/* ── protection gate ────────────────────────────────────────────────────────
 * Protection off means AdGuard is filtering nothing: every block Warden holds is
 * inert, on every device. Showing that as a small pill invites you to keep toggling
 * services that silently do nothing, so the whole UI is blocked until it's back on.
 *
 * Gated on `=== false` ONLY. An unreachable AdGuard reports null, and locking the UI
 * when we simply don't know the state would leave no way back in.
 */
async function enableProtection() {
  store.protectionBusy = true; updateProtectionGate();
  try {
    const st = await API.post("/actions/protection",
      { enabled: true, device: localStorage.getItem("warden_device") || "" });
    if (st) store.snapshot = { ...store.snapshot, adguard: st };
    toast("Protection re-enabled", "ok");
  } catch (e) {
    toast("Could not enable protection: " + e.message, "error");
  } finally {
    store.protectionBusy = false;
    render();                       // render() → updateChrome() → updateProtectionGate()
  }
}

/* Turning protection OFF is gated behind a reason. The server refuses an empty
 * reason and refuses "the kids want to stream" phrased any way it recognises —
 * so the dialog says so up front, and whatever is typed lands in the activity
 * log next to the device name. The name is remembered per browser. */
function protectionOffDialog() {
  return new Promise((resolve) => {
    const wrap = h("div", { class: "pgate" });      // reuse the overlay look (grid-centred)
    const err = h("p", { class: "pod-error", hidden: true });
    const reason = h("textarea", {
      class: "pod-reason", rows: 2, maxlength: 200,
      placeholder: "e.g. my work VPN isn't connecting / a site I need is being blocked",
    });
    const device = h("input", {
      class: "pod-device", type: "text", maxlength: 60,
      placeholder: "e.g. Claire's iPhone, kitchen laptop…",
      value: localStorage.getItem("warden_device") || "",
    });
    const app = $("#app");
    if (app) app.inert = true;                       // actually modal, not just aria
    let busy = false;                                // POST in flight: point of no return
    const close = (result) => {
      if (busy) return;
      document.removeEventListener("keydown", onKey);
      wrap.remove();
      if (app) app.inert = false;
      updateProtectionGate();                        // re-assert inert if the lockout shows
      resolve(result);
    };
    const onKey = (e) => { if (e.key === "Escape") close(null); };
    const fail = (m) => { err.textContent = m; err.hidden = false; };
    const signedIn = !!(store.auth && store.auth.user);
    const submit = async () => {
      const why = reason.value.trim(), who = device.value.trim();
      // Signed in, the account is the identity and the device name is a nicety. Open
      // (no accounts at all), the typed name is the ONLY identity — so it is required.
      if (!who && !signedIn) { fail("Say who is turning it off — the name is remembered, so this device only asks once."); device.focus(); return; }
      if (who) localStorage.setItem("warden_device", who);
      busy = true;
      btn.disabled = true; btn.textContent = "Turning off…";
      cancelBtn.disabled = true;                     // a cancel now would be a lie —
      try {                                          // the request is already on the wire
        const st = await API.post("/actions/protection",
          { enabled: false, reason: why, device: who });
        busy = false;
        close(st || true);
      } catch (e) {
        busy = false;
        fail(e.message);                             // the server's guidance, shown in-dialog
        btn.disabled = false; btn.textContent = "Turn everything off";
        cancelBtn.disabled = false;
      }
    };
    const btn = h("button", { class: "btn danger", type: "button", onclick: submit },
      "Turn everything off");
    const cancelBtn = h("button", { class: "btn", type: "button", onclick: () => close(null) }, "Cancel");
    wrap.append(h("div", { class: "pgate-card pod-card", role: "dialog", "aria-modal": "true" },
      h("div", { class: "pgate-badge" }, "⚠"),
      h("h1", { class: "pgate-title" }, "Turn ALL protection off?"),
      h("p", { class: "pgate-body" },
        "This switches off every filter for everyone — ad blocking, safe search, and " +
        "all the kids' blocks — until someone turns it back on. If this is about " +
        "letting the kids stream, close this and use the Streaming buttons instead."),
      h("label", { class: "pod-label" }, "Why does it need to be off? (recorded in the activity log)"),
      reason, err,
      h("label", { class: "pod-label" },
        signedIn ? `Which device? (optional — this goes in the log as ${store.auth.user})`
                 : "Who is turning it off?"),
      device,
      h("div", { class: "pod-btns" }, cancelBtn, btn),
    ));
    wrap.addEventListener("click", (e) => { if (e.target === wrap) close(null); });
    document.addEventListener("keydown", onKey);
    document.body.append(wrap);
    reason.focus();
  });
}

function updateProtectionGate() {
  const gate = $("#protectionGate");
  if (!gate) return;
  const ag = store.snapshot && store.snapshot.adguard;
  const off = !!ag && ag.protection_enabled === false;

  gate.hidden = !off;
  // inert takes the app behind the overlay out of the tab order too, so "nothing
  // else works" holds for keyboard users, not just for the mouse.
  const app = $("#app");
  if (app) app.inert = off;
  if (!off) { gate.replaceChildren(); store.protectionOffInfo = undefined; return; }

  // Name the person on the lockout screen. The audit entry holds "DISABLED by <who>
  // — reason: …"; fetch it once per gate-opening so accountability is on the screen
  // every housemate sees, not just in the activity view.
  if (store.protectionOffInfo === undefined) {
    store.protectionOffInfo = null;               // fetch in flight
    API.get("/audit?limit=200").then((rows) => {
      const hit = (rows || []).find((e) =>
        e.action === "set_protection" && /^DISABLED/.test(e.detail || ""));
      if (hit) {
        store.protectionOffInfo = { at: hit.at, detail: hit.detail };
        updateProtectionGate();
      }
    }).catch(() => {});
  }
  const info = store.protectionOffInfo;

  gate.replaceChildren(h("div", {
      class: "pgate-card", role: "alertdialog", "aria-modal": "true",
      "aria-labelledby": "pgateTitle",
    },
    h("div", { class: "pgate-badge" }, "⚠"),
    h("h1", { class: "pgate-title", id: "pgateTitle" }, "Protection is off"),
    h("p", { class: "pgate-body" },
      "AdGuard is not filtering anything. Every block Warden is holding — YouTube, " +
      "Netflix, the lot — is doing nothing, on every device, for everyone in the house."),
    info && info.detail
      ? h("p", { class: "pgate-who" }, `${info.detail} · ${fmtTime(info.at)}`)
      : null,
    canControl()
      ? h("button", {
          class: "btn pgate-btn", type: "button", disabled: store.protectionBusy,
          onclick: enableProtection,
        }, store.protectionBusy ? "Turning it on…" : "Turn protection back on")
      // A viewer cannot turn it back on, so offer the door rather than a dead button.
      : h("a", { class: "btn pgate-btn", href: signInHref() },
          "Sign in to turn protection back on"),
    h("p", { class: "pgate-foot" }, "Warden is locked until protection is back on."),
  ));
}

/* ── 6. view renderers ──────────────────────────────────────────────────── */

// -- Dashboard ---------------------------------------------------------------
function renderDashboard() {
  const snap = store.snapshot;
  if (!snap) return loading();
  const ag = snap.adguard || {};
  const wrap = h("div", {});

  // AdGuard status banner + protection toggle
  wrap.append(h("div", { class: "status-banner" },
    h("div", { class: "sb-main" },
      h("div", { class: "sb-icon" }, icon("shield", 22)),
      h("div", { class: "sb-meta" },
        h("div", { class: "sb-title" }, `AdGuard Home · ${ag.mode || "?"} mode`),
        h("div", { class: "sb-sub" },
          `${ag.reachable ? "reachable" : "unreachable"}` +
          `${ag.version ? " · v" + ag.version : ""}` +
          `${ag.url ? " · " + ag.url : ""}`),
      ),
    ),
    h("div", { class: "protection-toggle" },
      h("span", { class: "pt-label" }, "Network protection"),
      h("span", { class: "pt-state", style: `color:${ag.protection_enabled === false ? "var(--danger)" : "var(--ok)"}` },
        ag.protection_enabled === false ? "OFF" : "ON"),
      toggle({
        checked: ag.protection_enabled !== false, label: "Toggle AdGuard protection",
        danger: ag.protection_enabled === false,
        onchange: async (on) => {
          if (!on) {
            // reason-gated: the dialog does the POST (or is cancelled). Re-render
            // either way so the checkbox snaps back if nothing was turned off.
            const st = await protectionOffDialog();
            if (st && st.protection_enabled !== undefined) {
              store.snapshot = { ...store.snapshot, adguard: st };
              toast("Protection disabled — logged", "warn");
            }
            updateChrome(); render();
            return;
          }
          try {
            const st = await API.post("/actions/protection",
              { enabled: true, device: localStorage.getItem("warden_device") || "" });
            if (st) { store.snapshot = { ...store.snapshot, adguard: st }; updateChrome(); render(); }
            toast("Protection enabled", "ok");
          } catch (e) { toast("Protection: " + e.message, "error"); render(); }
        },
      }),
    ),
  ));

  // one-tap presets, built entirely from config.quick_actions
  const quick = (store.config && Array.isArray(store.config.quick_actions))
    ? store.config.quick_actions : [];
  if (quick.length || canControl()) {
    const bar = h("div", { class: "quick-bar" },
      h("div", { class: "quick-title" }, "Quick actions"));
    const btns = h("div", { class: "quick-btns" });
    for (const q of quick) btns.append(quickButton(q));
    btns.append(resetButton());
    bar.append(btns);
    wrap.append(bar);
  }

  // Managed services live on their own, above the per-group cards, because they are
  // house-wide: stopping one stops it for everybody, not for a group.
  const hs = store.hostServices || [];
  if (hs.length) {
    const box = h("div", { class: "hostsvc-bar" },
      h("div", { class: "hostsvc-title" }, "Whole-house services"),
      h("div", { class: "hostsvc-sub" },
        "These start and stop the real service. They affect everyone, and anything " +
        "playing will stop."));
    const row = h("div", { class: "hostsvc-row" });
    for (const s of hs) row.append(hostServiceCard(s));
    box.append(row);
    wrap.append(box);
  }

  // one card per group
  const groups = snap.groups || [];
  if (!groups.length) wrap.append(h("p", { class: "empty" }, "No managed groups configured."));
  const grid = h("div", { class: "grid grid-cards" });
  for (const g of groups) grid.append(groupCard(g));
  wrap.append(grid);
  return wrap;
}

/** One managed service (e.g. the Plex server on the NAS) with a start/stop toggle. */
function hostServiceCard(s) {
  const unknown = s.running === null || s.running === undefined;
  const card = h("div", { class: "hostsvc" });
  card.append(h("div", { class: "hostsvc-ico" }, icon(s.icon || "server", 20)));

  const hold = store.holds && store.holds[`_host/${s.id}`];
  const meta = h("div", { class: "hostsvc-meta" },
    h("div", { class: "hostsvc-name" }, s.name || s.id,
      hold ? h("span", {
        class: "badge badge-hold", style: "margin-left:8px",
        title: "Set by hand — rules leave this alone until the next scheduled reset",
      }, "✋ manual") : null),
    h("div", { class: "hostsvc-detail" },
      unknown ? (s.detail || "state unknown") : (s.description || "")));
  card.append(meta);

  card.append(h("span", {
    class: "hostsvc-state " + (unknown ? "is-unknown" : (s.running ? "is-up" : "is-down")),
  }, unknown ? "?" : (s.running ? "RUNNING" : "STOPPED")));

  card.append(toggle({
    checked: !!s.running,
    label: `Toggle ${s.name || s.id}`,
    danger: !s.running,
    onchange: async (on) => {
      if (!on && s.confirm &&
          !confirm(`Stop ${s.name}?\n\nThis stops it for EVERYONE in the house and ` +
                   `anything currently playing will stop.`)) {
        render();
        return;
      }
      try {
        await API.post(`/hosts/services/${encodeURIComponent(s.id)}`, { running: on });
        toast(`${s.name}: ${on ? "starting" : "stopping"}…`, "ok");
        store.hostServices = await API.get("/hosts/services");
        render();
      } catch (e) {
        toast(`${s.name}: ${e.message}`, "error");
        render();
      }
    },
  }));
  return card;
}

/* Reset: every manual control away — hand-set switches, device unblocks, quick-action
 * timers — and each switch back to the rules' last word (reset.py). The confirmation
 * is the server's own preview, so it lists exactly what will happen. */
function resetButton() {
  const held = Object.keys(store.holds || {}).length;
  const unb = Object.values(store.unblocks || {}).reduce((n, l) => n + l.length, 0);
  const btn = h("button", {
    class: "btn btn-quick btn-reset", type: "button",
    title: "Clear every manual control and put things back the way the rules left them",
    onclick: async () => {
      btn.disabled = true;
      try {
        const p = await API.get("/actions/reset");
        if (!confirm(resetSummary(p))) return;
        const done = await API.post("/actions/reset");
        toast(done.changes && done.changes.length
          ? `Reset: ${done.changes.length} switch${done.changes.length === 1 ? "" : "es"} back to the rules`
          : "Reset: manual controls cleared — everything already matched the rules",
          (done.failed || []).length ? "warn" : "ok");
        await refreshState();
      } catch (e) { toast(`Reset: ${e.message}`, "error"); }
      finally { btn.disabled = false; }
    },
  }, icon("rotate-ccw", 15), h("span", {}, "Reset to the rules"));
  if (held + unb) btn.append(h("span", { class: "quick-timer" }, `${held + unb} by hand`));
  return btn;
}

function resetSummary(p) {
  const lines = ["Reset to the rules", ""];
  const cleared = [];
  if ((p.holds || []).length) cleared.push(`${p.holds.length} hand-set switch${p.holds.length === 1 ? "" : "es"} (${p.holds.map((x) => x.switch).join(", ")})`);
  if ((p.unblocks || []).length) cleared.push(`${p.unblocks.length} device unblock${p.unblocks.length === 1 ? "" : "s"} (${p.unblocks.map((u) => `${u.service} on ${u.client}`).join(", ")})`);
  if ((p.timers || []).length) cleared.push(`${p.timers.length} quick-action timer${p.timers.length === 1 ? "" : "s"}`);
  lines.push(cleared.length ? "Clears: " + cleared.join("; ") : "No manual controls to clear.");
  lines.push("");
  if ((p.changes || []).length) {
    lines.push(`Then puts back (${(p.rules || []).join(", ")}):`);
    for (const c of p.changes.slice(0, 14)) lines.push(`  • ${c.device}: ${c.service} → ${c.to}`);
    if (p.changes.length > 14) lines.push(`  … and ${p.changes.length - 14} more`);
  } else {
    lines.push("Every switch already matches the rules.");
  }
  if ((p.unknown || []).length) lines.push("", `${p.unknown.length} switch(es) no rule has decided lately are left as they are.`);
  lines.push("", "The Plex server is left as it is (it's for everyone).", "", "Go ahead?");
  return lines.join("\n");
}

async function refreshState() {
  try { applySnapshot(await API.get("/state")); } catch { /* the WS push follows anyway */ }
  render();
}

/** A single configurable quick-action button. */
function quickButton(q) {
  const cls = {
    good: "btn-good", warn: "btn-warn", danger: "btn-danger", default: "",
  }[q.style || "default"] || "";
  const btn = h("button", {
    class: `btn btn-quick ${cls}`.trim(), type: "button",
    title: q.description || q.label,
    onclick: async () => {
      if (q.confirm && !confirm(`${q.label}\n\n${q.description || ""}\n\nApply now?`)) return;
      btn.disabled = true;
      try {
        const snap = await API.post(`/actions/quick/${encodeURIComponent(q.id)}`);
        if (snap) store.snapshot = snap;
        const extra = q.revert_after_minutes ? ` — reverts in ${q.revert_after_minutes}m` : "";
        toast(`${q.label} applied${extra}`, "ok");
        render();
      } catch (e) {
        toast(`${q.label}: ${e.message}`, "error");
      } finally {
        btn.disabled = false;
      }
    },
  }, icon(q.icon || "zap", 15), h("span", {}, q.label));
  if (q.revert_after_minutes) {
    btn.append(h("span", { class: "quick-timer" }, `${q.revert_after_minutes}m`));
  }
  return btn;
}

function groupCard(g) {
  const card = h("div", { class: "card" });
  card.append(h("div", { class: "card-head" },
    h("div", { class: "card-title" },
      g.name,
      g.tag ? h("span", { class: "badge badge-muted" }, g.tag) : null,
      g.all_blocked ? h("span", { class: "badge badge-danger" }, "all off") : null,
    ),
  ));

  const body = h("div", { class: "card-body" });
  for (const svc of (g.services || [])) {
    // `mixed` = some devices block, some don't (e.g. one device has a timed
    // unblock). Render it as its own state — showing the average as "allowed"
    // once sent the family hunting through the wrong switches — and draw the
    // toggle unchecked so one tap means "allow it on EVERY device".
    const mixed = !!svc.mixed;
    const on = !mixed && svc.state === "allowed";
    const hold = store.holds && store.holds[`${g.name}/${svc.id}`];
    body.append(h("div", { class: "svc-row" },
      h("span", { class: "svc-ico" }, icon(svc.icon)),
      h("span", { class: "svc-name" }, svc.name || svc.id),
      hold ? h("span", {
        class: "badge badge-hold",
        title: "Set by hand — rules leave this alone until the next scheduled reset (the 8pm switchoff)",
      }, "✋ manual") : null,
      mixed
        ? h("span", {
            class: "svc-state mixed",
            title: `Still blocked on: ${(svc.blocked_on || []).join(", ")}`,
          }, `mixed · blocked on ${(svc.blocked_on || []).length} device` +
             ((svc.blocked_on || []).length === 1 ? "" : "s"))
        : h("span", { class: "svc-state " + (on ? "on" : "off") }, on ? "allowed" : "blocked"),
      toggle({
        checked: on, label: `${svc.name || svc.id} for ${g.name}`,
        onchange: (checked) => setService(g.name, svc.id, checked),
      }),
    ));
  }
  if (!(g.services || []).length) body.append(h("p", { class: "empty" }, "No services for this group."));

  // client chips
  if ((g.clients || []).length) {
    body.append(h("div", { class: "clients-row", style: "margin-top:12px" },
      ...g.clients.map((c) => {
        const mine = (store.unblocks || {})[c.name] || [];
        return h("span", {
          class: "chip client-chip" + (c.online === false ? " offline" : "") + (mine.length ? " has-unblock" : ""),
          title: (c.ids || []).join(", ") + (c.exists_in_adguard === false ? " (not in AdGuard)" : "") +
            (mine.length ? ` — unblocked by hand: ${mine.map((u) => u.service).join(", ")}` : ""),
        }, c.name,
        c.subject ? h("span", { class: "badge-muted", style: "color:var(--text-faint)" }, " · " + c.subject) : null,
        mine.length ? h("span", { class: "badge badge-hold" }, `✋ ${mine.map((u) => svcName(u.service)).join(", ")}`) : null);
      }),
    ));
  }
  card.append(body);

  card.append(h("div", { class: "card-foot" },
    h("button", { class: "btn btn-sm", type: "button",
      onclick: () => setGroup(g.name, "blocked") }, "⏾ All off (bedtime)"),
    h("button", { class: "btn btn-sm btn-ghost", type: "button",
      onclick: () => setGroup(g.name, "allowed") }, "All on"),
  ));
  return card;
}

async function setService(group, service, checked) {
  const state = checked ? "allowed" : "blocked";
  try { applySnapshot(await API.post("/actions/service", { group, service, state })); }
  catch (e) { toast("Toggle failed: " + e.message, "error"); render(); }
}
async function setGroup(group, state) {
  try {
    applySnapshot(await API.post("/actions/group", { group, state }));
    toast(`${group}: all ${state === "blocked" ? "off" : "on"}`, "ok");
  } catch (e) { toast("Group action failed: " + e.message, "error"); }
}

// -- Reminders ---------------------------------------------------------------
/* The daily "what does he need tomorrow?" page, built server-side from the school
 * portal (GET /api/reminders). Every reminder carries where it came from, so a claim
 * read out of a message can be traced back to the sentence it came from. */

const REMINDER_ICONS = {
  club: "🎟️", kit: "🎒", bring: "📦", wear: "👕", money: "💷", trip: "🚌",
  food: "🍎", lunch: "🍽️", form: "📝", event: "📅", note: "📌",
};

/** A form deadline is a DAY, not a minute — and the portal stamps end-of-day as
 *  23:59Z, which local time would render as 00:59 the following morning. Reading the
 *  parts back in UTC keeps "due 24 Jul" from becoming "due 25 Jul, 00:59". */
function fmtDueDate(iso) {
  const d = new Date(iso);
  if (isNaN(d)) return "—";
  return `${d.getUTCDate()} ${d.toLocaleDateString("en-GB", { month: "short", timeZone: "UTC" })}`;
}

/** "1 Sep" from an ISO date, without letting the locale pick "Sept" some places and
 *  "Sep" in others — the day cards are labelled server-side and must agree. */
function fmtDayMonth(isoDate) {
  const d = new Date(isoDate + "T12:00:00Z");
  if (isNaN(d)) return isoDate;
  return `${d.getUTCDate()} ${d.toLocaleDateString("en-GB", { month: "short", timeZone: "UTC" })}`;
}

function renderReminders() {
  const r = store.reminders;
  if (!r) return loading();
  const wrap = h("div", {});
  const subj = r.subject || {};
  // Reading the messages takes ~20s, so the server hands the page over without it and
  // sends a "reminders" event when it lands. The WS does the waking; this timer is the
  // fallback for a dropped socket, and stops itself as soon as the reading is in.
  const pending = !!(r.llm && r.llm.pending);
  clearTimeout(store.remindersPoll);
  store.remindersPoll = pending
    ? setTimeout(() => { if (store.view === "reminders") loadView("reminders"); }, 10000)
    : null;

  wrap.append(h("div", { class: "section-head" },
    h("h2", {}, "Daily reminders"),
    h("span", { class: "hint" },
      [subj.name, subj["class"]].filter(Boolean).join(" · ") || "school portal"),
    pending
      ? h("span", { class: "rem-reading", title:
          "The school messages are being read now — anything found in them will appear "
          + "here on its own. Everything else on this page is already up to date." },
          "reading messages…")
      : null));

  // Not-live or stale data changes what the page is worth — say so before anything else.
  const dq = r.data || {};
  if (dq.live === false) {
    wrap.append(h("div", { class: "source-warn" }, icon("shield", 15),
      h("div", {}, h("strong", {}, "Not live school data. "),
        h("span", {}, dq.note || "showing the offline sample"))));
  } else if (typeof dq.stale_hours === "number" && dq.stale_hours > 36) {
    wrap.append(h("div", { class: "source-warn" }, icon("clock", 15),
      h("div", {}, h("strong", {}, `Last collected ${Math.round(dq.stale_hours)}h ago. `),
        h("span", {}, "The portal is polled once a day — run the Weduc source to refresh."))));
  }

  wrap.append(schoolStrip(r));
  // Things still fixable go first — a lunch not ordered or a club place still open is
  // the only reason this page needs opening today.
  // Only real gaps get a card — currently a school day with no lunch ordered. Unbooked
  // club sessions are not listed anywhere: most future days are legitimately unbooked
  // and a standing list of them is a to-do list nobody asked for.
  if ((r.alerts || []).length) wrap.append(alertsCard(r.alerts));
  if ((r.payments || []).length) wrap.append(paymentsCard(r.payments));
  if ((r.forms || []).length) wrap.append(formsCard(r.forms));

  // Days worth a row: today and tomorrow always (the answer is "nothing", and that
  // IS the answer), plus any later day that actually has something on it. Capped to a
  // week — with a lunch and two clubs on every school day, the full fortnight is a
  // scroll nobody reads, and the far end is never what you came for.
  const all = (r.days || []).filter((d) => d.delta <= 1 || (d.reminders || []).length);
  const days = store.remindersAllDays ? all : all.slice(0, 7);
  const list = h("div", { class: "rem-days" });
  for (const d of days) list.append(dayCard(d));
  wrap.append(list);
  if (all.length > days.length) {
    wrap.append(h("button", {
      class: "btn btn-sm btn-ghost rem-more", type: "button",
      "data-ro": "", onclick: () => { store.remindersAllDays = true; render(); },
    }, `Show ${all.length - days.length} more day${all.length - days.length === 1 ? "" : "s"}`));
  }

  if ((r.actions || []).length) {
    wrap.append(h("div", { class: "section-head section-head-sub" },
      h("h3", {}, "No fixed date"),
      h("span", { class: "hint" }, "still outstanding")));
    const box = h("div", { class: "rem-day-body" });
    for (const a of r.actions) box.append(reminderRow(a));
    wrap.append(box);
  }

  if (r.newsletter && r.newsletter.document) wrap.append(newsletterCard(r.newsletter));
  wrap.append(remindersFoot(r));
  return wrap;
}

/** Quiet links straight to each club's ParentPay page — a way in when you DO want to
 *  book something, without a section on the page telling you that you should. */
function clubLinks(clubsInfo) {
  const links = ((clubsInfo || {}).clubs || []).filter((c) => c.url);
  if (!links.length) return null;
  const row = h("div", { class: "rem-links" });
  for (const c of links) {
    row.append(h("a", {
      class: "btn btn-sm btn-ghost", href: c.url, target: "_blank",
      rel: "noopener noreferrer",
      title: c.cutoff || "Open this club's calendar in ParentPay",
    }, c.name));
  }
  return row;
}

/** Short label for a club, so a long official name doesn't dominate the tile. */
function clubShortName(name, clubsInfo) {
  const c = ((clubsInfo || {}).clubs || []).find((x) => x.name === name);
  return { before_school: "Breakfast club", after_school: "After-school club" }[c && c.kind]
    || name;
}

/** Today / tomorrow at a glance: school, clubs and lunch — the whole morning question.
 *  These are the two tiles you actually look at, so the day's booked clubs and meal are
 *  repeated here rather than living only in the day cards further down. */
function schoolStrip(r) {
  const s = r.school || {};
  const tile = (day, when) => {
    if (!day || !day.date) return null;
    const on = day.is_school_day;
    const cls = on === true ? "is-school" : on === false ? "is-off" : "is-unknown";
    const rems = day.reminders || [];
    const clubs = rems.filter((x) => x.kind === "club");
    const lunch = rems.find((x) => x.kind === "lunch" && !x.alert);
    const noLunch = rems.find((x) => x.kind === "lunch" && x.alert);

    const facts = h("div", { class: "rem-tile-facts" });
    if (clubs.length) {
      facts.append(h("div", { class: "rem-tile-fact" },
        h("span", { class: "rem-tile-ico" }, REMINDER_ICONS.club),
        h("span", {}, clubs.map((c) => clubShortName(c.title, r.clubs)).join(" · ")),
        h("span", { class: "badge badge-ok" }, "Booked")));
    }
    if (lunch) {
      facts.append(h("div", { class: "rem-tile-fact" },
        h("span", { class: "rem-tile-ico" }, REMINDER_ICONS.lunch),
        h("span", {}, lunch.title),
        h("span", { class: "badge badge-ok" }, "Booked")));
    } else if (noLunch) {
      facts.append(h("div", { class: "rem-tile-fact" },
        h("span", { class: "rem-tile-ico" }, REMINDER_ICONS.lunch),
        h("span", {}, "School lunch"),
        h("span", { class: "badge badge-danger" }, "Not ordered")));
    }

    return h("div", { class: "rem-tile " + cls },
      h("div", { class: "rem-tile-when" }, when),
      h("div", { class: "rem-tile-date" }, `${day.weekday} ${fmtDayMonth(day.date)}`),
      h("div", { class: "rem-tile-state" },
        on === true ? "School" : on === false ? "No school" : "Not known"),
      h("div", { class: "rem-tile-why" }, day.why || ""),
      facts.children.length ? facts : null,
    );
  };
  const strip = h("div", { class: "rem-strip" },
    tile(s.today, "Today"), tile(s.tomorrow, "Tomorrow"));

  const notes = [];
  if (s.term) notes.push(s.term);
  if (s.in_holidays && s.next_school_day) notes.push(`back on ${s.next_school_day}`);
  if (notes.length) {
    strip.append(h("div", { class: "rem-strip-note" },
      ...notes.map((n) => h("span", { class: "chip" }, n))));
  }
  return strip;
}

/** Genuine gaps only — a school day with nothing ordered for lunch. */
function alertsCard(alerts) {
  const card = h("div", { class: "card rem-alerts is-urgent" });
  card.append(h("div", { class: "card-head" },
    h("div", { class: "card-title" }, "⚠️ Nothing ordered",
      h("span", { class: "badge badge-danger" },
        `${alerts.length} school day${alerts.length === 1 ? "" : "s"}`)),
    h("span", { class: "hint", style: "color:var(--text-faint);font-size:12px" },
      "no school lunch booked")));

  const body = h("div", { class: "card-body" });
  for (const a of alerts) {
    const d = new Date(a.date + "T12:00:00Z");
    const when = isNaN(d) ? a.date
      : `${d.toLocaleDateString("en-GB", { weekday: "short", timeZone: "UTC" })} ${fmtDayMonth(a.date)}`;
    body.append(h("div", { class: "rem-alert" },
      h("span", { class: "rem-ico" }, REMINDER_ICONS[a.kind] || "⚠️"),
      h("div", { class: "rem-main" },
        h("div", { class: "rem-title" }, a.title,
          h("span", { class: "chip rem-at" }, when),
          remBadge(a.badge)),
        a.detail ? h("div", { class: "rem-detail" }, a.detail) : null)));
  }
  card.append(body);
  return card;
}

/** Charges from ParentPay that still need paying — trips, swimming, residentials.
 *  Running balances (meals, clubs) never appear here: they top up, they aren't tasks. */
function paymentsCard(payments) {
  const overdue = payments.filter((p) => p.overdue).length;
  const total = payments.reduce((n, p) => n + (typeof p.amount === "number" ? p.amount : 0), 0);
  const card = h("div", { class: "card rem-pay" + (overdue ? " has-overdue" : "") });
  card.append(h("div", { class: "card-head" },
    h("div", { class: "card-title" }, "💷 To pay",
      h("span", { class: "badge " + (overdue ? "badge-danger" : "badge-warn") },
        total ? `£${total.toFixed(2)}` : `${payments.length} item${payments.length === 1 ? "" : "s"}`)),
    overdue ? h("span", { class: "badge badge-danger" }, `${overdue} overdue`) : null));

  const body = h("div", { class: "card-body" });
  for (const p of payments) {
    const due = p.due
      ? (p.overdue ? "was due " : "due ") + fmtDueDate(p.due)
      : "no due date given";
    body.append(h("div", { class: "rem-form" + (p.overdue ? " is-overdue" : "") },
      h("div", { class: "rem-form-title" },
        // ParentPay prefixes every item with the child's name; on a page that is
        // already about Luke that is just noise in front of the thing you need to read.
        (p.title || "(untitled)").replace(/^\s*Luke\s*-\s*/i, ""),
        p.is_new ? h("span", { class: "badge badge-warn" }, "New") : null),
      h("div", { class: "rem-form-meta" },
        typeof p.amount === "number"
          ? h("span", { class: "badge badge-muted" }, `£${p.amount.toFixed(2)}`) : null,
        h("span", { class: "badge " + (p.overdue ? "badge-danger" : "badge-muted") }, due),
        p.url ? h("a", { class: "btn btn-sm", href: p.url, target: "_blank",
                         rel: "noopener noreferrer" }, "Pay in ParentPay") : null)));
  }
  card.append(body);
  return card;
}

function formsCard(forms) {
  const overdue = forms.filter((f) => f.overdue).length;
  const card = h("div", { class: "card rem-forms" + (overdue ? " has-overdue" : "") });
  card.append(h("div", { class: "card-head" },
    h("div", { class: "card-title" }, "📝 Forms to complete",
      h("span", { class: "badge " + (overdue ? "badge-danger" : "badge-warn") },
        `${forms.length} outstanding`)),
    overdue ? h("span", { class: "badge badge-danger" }, `${overdue} overdue`) : null));

  const body = h("div", { class: "card-body" });
  for (const f of forms) {
    const due = f.due_at
      ? (f.overdue ? "was due " : "due ") + fmtDueDate(f.due_at)
      : "no due date given";
    body.append(h("div", { class: "rem-form" + (f.overdue ? " is-overdue" : "") },
      h("div", { class: "rem-form-title" }, f.title || "(untitled form)"),
      h("div", { class: "rem-form-meta" },
        h("span", { class: "badge " + (f.overdue ? "badge-danger" : "badge-muted") }, due),
        f.url ? h("a", { class: "btn btn-sm", href: f.url, target: "_blank",
                         rel: "noopener noreferrer" }, "Open in Weduc") : null)));
  }
  card.append(body);
  return card;
}

function dayCard(d) {
  const rems = d.reminders || [];
  const on = d.is_school_day;
  const card = h("div", { class: "rem-day" + (d.delta === 0 ? " is-today" : "") +
                                 (on === false ? " is-off" : "") });
  card.append(h("div", { class: "rem-day-head" },
    h("span", { class: "rem-day-label" }, d.label),
    h("span", { class: "rem-day-date" }, d.weekday),
    h("span", { class: "rem-day-state " + (on === true ? "on" : on === false ? "off" : "") },
      on === true ? "school" : on === false ? (d.why || "no school") : (d.why || "")),
  ));
  const body = h("div", { class: "rem-day-body" });
  if (!rems.length) {
    body.append(h("p", { class: "empty" },
      on === false ? "Nothing on." : "Nothing to bring or do."));
  }
  for (const rem of rems) body.append(reminderRow(rem));
  card.append(body);
  return card;
}

function reminderRow(rem) {
  const src = rem.source || {};
  // Where it came from, and — for anything read out of a message — the words it was
  // read from, so a surprising reminder can be checked rather than just believed.
  const from = reminderFrom(src);

  return h("div", { class: "rem-row" + (rem.alert ? " is-alert" : "") },
    h("span", { class: "rem-ico", title: rem.kind }, REMINDER_ICONS[rem.kind] || "📌"),
    h("div", { class: "rem-main" },
      h("div", { class: "rem-title" },
        rem.title || "(untitled)",
        remBadge(rem.badge),
        rem.at ? h("span", { class: "chip rem-at" }, rem.at) : null,
        rem.certainty === "inferred"
          ? h("span", {
              class: "badge badge-warn",
              title: "The message did not name this day outright — Warden worked it out " +
                     "from the wording and the date it was sent. Worth a glance.",
            }, "inferred") : null),
      rem.detail ? h("div", { class: "rem-detail" }, rem.detail) : null,
      from ? h("div", {
        class: "rem-from",
        title: src.quote ? `“${src.quote}”` + (src.sent ? ` — sent ${src.sent}` : "") : "",
      }, from + (src.sent ? ` · ${src.sent}` : "")) : null),
  );
}

/** The status pill beside a reminder title: green "Booked", amber/red "Book by …". */
function remBadge(badge) {
  if (!badge || !badge.text) return null;
  const cls = { ok: "badge-ok", warn: "badge-warn", danger: "badge-danger" }[badge.tone]
    || "badge-muted";
  return h("span", { class: "badge " + cls }, badge.text);
}

function reminderFrom(src) {
  return src.kind === "message" ? `from “${src.title || "a message"}”`
    : src.kind === "calendar_event" ? "school calendar"
    : src.kind === "newsletter" ? `from ${src.title || "the newsletter"}`
    : src.kind === "school_calendar" ? "term dates"
    : src.kind === "parentpay" ? "ParentPay"
    : src.kind === "meals" ? "school meals" : "";
}

function newsletterCard(nl) {
  const card = h("div", { class: "card" + (nl.stale ? " is-stale" : ""),
                          style: "margin-top:18px" });
  // Over a holiday the newest newsletter can be weeks old. Say how old, so it reads as
  // the last one rather than as this week's.
  const age = nl.stale && typeof nl.age_days === "number"
    ? (nl.age_days >= 14 ? `${Math.floor(nl.age_days / 7)} weeks old` : `${nl.age_days} days old`)
    : "";
  card.append(h("div", { class: "card-head" },
    h("div", { class: "card-title" }, "📰 Latest newsletter",
      nl.child_mentioned ? h("span", { class: "badge badge-ok" }, "names Luke") : null,
      age ? h("span", { class: "badge badge-muted" }, age) : null),
    h("span", { class: "hint", style: "color:var(--text-faint);font-size:12px" },
      nl.document || "")));
  const body = h("div", { class: "card-body" });
  if (nl.summary) body.append(h("p", { class: "rem-nl-summary" }, nl.summary));
  for (const c of (nl.about_child || [])) {
    body.append(h("div", { class: "rem-nl-hit is-child" },
      h("div", { class: "rem-nl-quote" }, `“${c.quote || ""}”`),
      h("div", { class: "rem-nl-why" }, c.why || "")));
  }
  for (const c of (nl.about_class || [])) {
    body.append(h("div", { class: "rem-nl-hit" },
      h("div", { class: "rem-nl-why" },
        h("b", {}, (c["class"] || "his class") + ": "), c.detail || "")));
  }
  card.append(body);
  return card;
}

/** How the page was built + a re-read button. The reading costs an API call, so the
 *  button says what it does rather than pretending to be a free refresh. */
function remindersFoot(r) {
  const llm = r.llm || {};
  const bits = [];
  if (llm.pending) {
    bits.push("reading the school messages now — they'll appear here when it's done");
  } else if (llm.used) {
    bits.push(`${llm.kept} reminder${llm.kept === 1 ? "" : "s"} read from messages` +
      (llm.cached ? " (cached)" : "") + (llm.model ? ` · ${llm.model}` : ""));
    if (llm.dropped) bits.push(`${llm.dropped} rejected as unverified`);
  } else if (llm.reason) {
    bits.push("messages not read: " + llm.reason);
  }
  bits.push("term dates and events from the school calendar");

  const btn = h("button", {
    class: "btn btn-sm", type: "button", disabled: !!store.remindersBusy,
    title: "Re-read the school messages instead of reusing the cached reading",
    onclick: async () => {
      store.remindersBusy = true; render();
      try {
        store.reminders = await API.post("/reminders/refresh");
        toast("Reminders re-read", "ok");
      } catch (e) { toast("Re-read failed: " + e.message, "error"); }
      finally { store.remindersBusy = false; render(); }
    },
  }, store.remindersBusy ? "Re-reading…" : "Re-read messages");

  return h("div", { class: "rem-foot" },
    h("span", { class: "rem-foot-text" }, bits.join(" · ")),
    clubLinks(r.clubs), btn);
}

/** Absolute-ish rendering for a future instant: "today 16:00" / "Mon 09:00". */
function whenAbs(iso) {
  const d = new Date(iso);
  if (isNaN(d)) return iso;
  const now = new Date();
  const hhmm = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  if (d.toDateString() === now.toDateString()) return `today ${hhmm}`;
  const tmr = new Date(now); tmr.setDate(now.getDate() + 1);
  if (d.toDateString() === tmr.toDateString()) return `tomorrow ${hhmm}`;
  return `${d.toLocaleDateString([], { weekday: "short", day: "numeric", month: "short" })} ${hhmm}`;
}

// -- Rules -------------------------------------------------------------------
/* Trigger -> Rule -> Outcome, each written OR picked, each testable on its own.
 * See docs/rules-rework-PLAN.md. Stored and served as "automations" (the IF part is
 * called the rule), shown here simply as Rules. */

const DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
/* ── deterministic summaries (so a card never misdescribes itself) ───────── */
function trigDesc(t) {
  if (!t) return "—";
  const days = (d) => (d && d.length) ? ` on ${d.map((x) => DAY_NAMES[x]).join(", ")}` : "";
  switch (t.kind) {
    case "at":      return `at ${t.at}` + (t.days && t.days.length ? days(t.days) : " every day");
    case "cron":    return `cron ${t.cron}`;
    case "every":   return `every ${t.minutes} min` +
      ((t.after || t.before) ? ` between ${t.after || "00:00"} and ${t.before || "23:59"}` : "") +
      days(t.days);
    case "on_fact": return t.fact === "*" ? "when anything the rule reads changes"
                                          : `when ${t.fact} changes`;
    case "manual":  return "only by hand";
    default:        return t.kind || "—";
  }
}
function opLabel(op) {
  const c = store.autoCatalog;
  return (c && c.comparator_labels && c.comparator_labels[op]) || op;
}
function exprDesc(e) {
  if (!e) return "—";
  if (e.kind === "fact") {
    const bare = ["is", "is_not", "present", "missing"].includes(e.op);
    return `${e.fact} ${opLabel(e.op)}` + (bare ? "" : ` ${JSON.stringify(e.value)}`);
  }
  if (e.kind === "time")
    return "time" + (e.after ? ` after ${e.after}` : "") + (e.before ? ` before ${e.before}` : "");
  if (e.kind === "weekday")
    return `day is ${(e.days || []).map((d) => DAY_NAMES[d]).join(", ") || "—"}`;
  if (e.kind === "not") return `not (${exprDesc(e.of)})`;
  if (e.kind === "all" || e.kind === "any") {
    const parts = (e.of || []).map(exprDesc);
    if (!parts.length)
      return e.kind === "all" ? "(nothing set — always true)" : "(nothing set — always false)";
    return parts.join(e.kind === "all" ? " and " : " or ");
  }
  return e.kind;
}
function selDesc(s) {
  if (!s) return "—";
  if (s.kind !== "set") return actionText(s);        // a literal action from migration
  const verb = s.state === "blocked" ? "block" : "allow";
  if (s.client) return `${verb} ${s.service || "everything"} on ${s.client}`;
  if (s.device_of) return `${verb} ${s.service || "everything"} on ${s.device_of}'s devices`;
  const what = s.service || (s.category ? `everything in ${s.category}` : "everything");
  const where = (s.groups && s.groups.length) ? s.groups.join(" and ") : "every group";
  return `${verb} ${what} for ${where}`;
}
function outcomeDesc(o) {
  if (!o) return "";
  if (o.mode === "text") return o.text || "";
  return (o.picked || []).map(selDesc).join("; ");
}
function triggerSummary(a) {
  const t = a.trigger || {};
  if (t.mode === "text") return t.text || "(nothing written)";
  return (t.picked || []).map(trigDesc).join(" · ") || "(nothing picked)";
}
function ruleSummary(a) {
  const r = a.rule || {};
  if (r.mode === "always") return "always — no condition";
  if (r.mode === "text") return r.text || "(nothing written)";
  return exprDesc(r.expr);
}

/* ── the view ───────────────────────────────────────────────────────────── */
function renderAutomations() {
  const wrap = h("div", {});
  const meta = store.autoMeta || {};

  if (meta.llm === false)
    wrap.append(h("div", { class: "banner banner-warn" },
      h("strong", {}, "No model backend. "),
      "Written triggers, rules and outcomes cannot be decided — only picked ones run. " +
      "Set ANTHROPIC_API_KEY, or install the Claude CLI."));

  wrap.append(autoComposer());

  wrap.append(h("div", { class: "section-head" },
    h("h2", {}, "Rules"),
    h("span", { class: "hint" },
      `${store.automations.length} rule${store.automations.length === 1 ? "" : "s"}`)));

  if (store.autoEditing === "new") wrap.append(automationEditor(store.autoEdit, true));

  if (!store.automations.length && store.autoEditing !== "new")
    wrap.append(h("p", { class: "empty" },
      "No rules yet — describe one above."));
  for (const a of store.automations)
    wrap.append(store.autoEditing === a.id ? automationEditor(store.autoEdit, false)
                                           : automationCard(a));
  return wrap;
}

/* ── describe it ────────────────────────────────────────────────────────── */
function autoComposer() {
  const box = h("div", { class: "composer" });
  box.append(
    h("h2", {}, "Describe a rule"),
    h("p", { class: "sub" },
      "Write what you want in one go. Warden splits it into when to look, what must " +
      "be true, and what that causes — as a draft for you to check before it is saved."));

  const ta = h("textarea", {
    rows: "3", value: store.autoDraft,
    placeholder: 'e.g. "On school days check at 4pm whether Luke is on track with his ' +
                 'Atom learning. If he is, switch streaming back on for the kids and the ' +
                 'TVs; if not, keep it all off."',
    oninput: (e) => { store.autoDraft = e.target.value; },
  });
  const btn = h("button", { class: "btn btn-primary", type: "button" }, "Split it");
  btn.addEventListener("click", async () => {
    const text = (store.autoDraft || "").trim();
    if (!text) return;
    btn.disabled = true; btn.textContent = "splitting…";
    try {
      const res = await API.post("/automations/describe", { text });
      store.autoEdit = res.automation;
      store.autoEditing = "new";
      store.autoTest = {};
      toast(`Split by the ${res.by === "model" ? "model" : "built-in parser"} — check it`, "ok");
      render();
    } catch (e) { toast("Could not split that: " + e.message, "error"); }
    finally { btn.disabled = false; btn.textContent = "Split it"; }
  });

  const blank = h("button", { class: "btn btn-sm", type: "button" }, "Start from blank");
  blank.addEventListener("click", () => {
    store.autoEdit = {
      id: "", name: "New rule", enabled: false,
      trigger: { mode: "picked", picked: [{ kind: "at", at: "20:00" }], guard_text: "" },
      rule: { mode: "always" },
      when_true: { mode: "picked", picked: [] },
      when_false: null, notes: [],
    };
    store.autoEditing = "new"; store.autoTest = {}; render();
  });

  box.append(ta, h("div", { class: "composer-row" }, btn, blank));
  return box;
}

/* ── a card ─────────────────────────────────────────────────────────────── */
function decisionLine(label, text, cls) {
  return h("div", { class: "auto-dec " + (cls || "") },
    h("span", { class: "auto-dec-k" }, label), h("span", {}, text));
}

function automationCard(a) {
  const card = h("div", { class: "rule auto-card" + (a.enabled ? "" : " is-off") });

  card.append(h("div", { class: "auto-head" },
    h("div", { class: "auto-name" }, a.name || a.id),
    h("span", { class: "chip chip-quiet" },
      a.hold_policy === "reset" ? "resets manual holds" : "respects manual holds"),
    a.uses_model ? h("span", { class: "chip chip-quiet" }, "uses the model") : null));

  const plan = a.plan || null;
  card.append(h("div", { class: "auto-part" },
    h("span", { class: "auto-part-k" }, "WHEN"),
    h("div", {},
      h("div", { class: "auto-part-v" }, triggerSummary(a)),
      (a.trigger && (a.trigger.guard_text || a.trigger.guard))
        ? h("div", { class: "auto-sub" },
            "only if: " + (a.trigger.guard_text || exprDesc(a.trigger.guard)))
        : null,
      plan ? decisionLine("next",
        (plan.next_at ? whenAbs(plan.next_at) : "no time set") +
        (plan.watch && plan.watch.length
          ? ` · watching ${plan.watch.length} fact${plan.watch.length === 1 ? "" : "s"}` : "") +
        (plan.why ? ` — ${plan.why}` : "")) : null,
      plan && plan.note ? decisionLine("note", plan.note, "warn") : null)));

  const v = a.verdict || null;
  card.append(h("div", { class: "auto-part" },
    h("span", { class: "auto-part-k" }, "IF"),
    h("div", {},
      h("div", { class: "auto-part-v" }, ruleSummary(a)),
      v ? decisionLine(
        v.value === true ? "TRUE" : (v.value === false ? "FALSE" : "UNDECIDED"),
        (v.explanation || "") +
          (v.by === "cache" ? " (re-used — the facts had not moved)" : ""),
        v.value === null ? "warn" : "") : null,
      v && v.missing && v.missing.length
        ? decisionLine("missing", v.missing.join(", "), "warn") : null)));

  card.append(h("div", { class: "auto-part" },
    h("span", { class: "auto-part-k" }, "THEN"),
    h("div", { class: "auto-part-v" }, outcomeDesc(a.when_true) || "(nothing)")));
  if (a.when_false)
    card.append(h("div", { class: "auto-part" },
      h("span", { class: "auto-part-k" }, "ELSE"),
      h("div", { class: "auto-part-v" }, outcomeDesc(a.when_false) || "(nothing)")));

  if (a.last_status)
    card.append(decisionLine("last",
      `${a.last_status} — ${a.last_detail || ""} (${timeAgo(a.last_evaluated_at)})`,
      ["error", "unresolved", "refused"].includes(a.last_status) ? "warn" : ""));

  for (const n of (a.notes || []))
    card.append(h("div", { class: "auto-note" }, "⚠︎ ", n));

  const res = (store.autoTest || {})[a.id];
  if (res) card.append(testResult(res));

  const ctl = h("div", { class: "rule-ctl" });
  ctl.append(toggle({
    checked: a.enabled, label: `Enable automation: ${a.name || a.id}`,
    onchange: async () => {
      try {
        mergeAutomation(await API.post(`/automations/${a.id}/toggle`));
        render();
      } catch (e) { toast("Toggle failed: " + e.message, "error"); }
    },
  }));
  ctl.append(h("div", { class: "rule-btns" },
    h("button", { class: "btn btn-sm", type: "button", "data-run": "",
      onclick: (e) => testAutomation(a, "all", e.target) }, "Test"),
    h("button", { class: "btn btn-sm", type: "button", "data-run": "",
      onclick: (e) => runAutomation(a, e.target) },
      "▶ Run now"),
    h("button", { class: "btn btn-sm", type: "button",
      onclick: () => editAutomation(a) }, icon("edit", 13), "Edit"),
    h("button", { class: "btn btn-sm btn-danger", type: "button",
      onclick: () => deleteAutomation(a) }, "Delete"),
  ));
  card.append(ctl);
  return card;
}

/* ── test / run ─────────────────────────────────────────────────────────── */
function verdictBlock(v) {
  return h("pre", { class: "auto-tree" },
    (v.value === null || v.value === undefined ? "UNDECIDED"
      : (v.value ? "TRUE" : "FALSE")) + "\n" + (v.explanation || ""));
}

function testResult(res) {
  const box = h("div", { class: "auto-test" });
  if (!res) return box;
  if (res.error) { box.append(h("div", { class: "auto-note" }, "⚠︎ ", res.error)); return box; }

  if (res.part === "all" && res.evaluation) {
    const ev = res.evaluation;
    box.append(h("div", { class: "auto-test-h" }, `Test: ${ev.status}`));
    if (ev.detail) box.append(h("div", {}, ev.detail));
    if (ev.guard)
      box.append(decisionLine("guard",
        (ev.guard.value === true ? "pass" : ev.guard.value === false ? "stop" : "undecided") +
        " — " + (ev.guard.explanation || "")));
    if (ev.verdict) box.append(verdictBlock(ev.verdict));
    for (const r of (ev.results || []))
      box.append(h("div", { class: "auto-act " + r.status }, `${r.status}: ${r.detail}`));
    return box;
  }
  if (res.part === "trigger") {
    const p = res.plan || {};
    box.append(h("div", { class: "auto-test-h" }, "Trigger"));
    box.append(h("div", {}, p.next_at ? `next look ${whenAbs(p.next_at)}` : "no time set"));
    if (p.why) box.append(h("div", { class: "auto-sub" }, p.why));
    if (p.note) box.append(h("div", { class: "auto-note" }, "⚠︎ ", p.note));
    box.append(h("div", { class: "auto-sub" },
      "watching: " + ((res.watch_resolved || []).join(", ") || "nothing")));
    if (res.guard)
      box.append(decisionLine("guard",
        (res.guard.value === true ? "pass" : res.guard.value === false ? "stop" : "undecided") +
        " — " + (res.guard.explanation || "")));
    return box;
  }
  if (res.part === "rule" || res.part === "guard") {
    const v = res.verdict || res.guard;
    box.append(h("div", { class: "auto-test-h" }, res.part === "rule" ? "Rule" : "Guard"));
    if (!v) { box.append(h("div", {}, "no guard set")); return box; }
    box.append(verdictBlock(v));
    if (v.facts_used && v.facts_used.length)
      box.append(h("div", { class: "auto-sub" }, "facts used: " + v.facts_used.join(", ")));
    if (v.missing && v.missing.length)
      box.append(h("div", { class: "auto-note" }, "⚠︎ missing: " + v.missing.join(", ")));
    for (const s of (res.stale || []))
      box.append(h("div", { class: "auto-note" }, `⚠︎ ${s.source} is not live: ${s.why}`));
    return box;
  }
  if (res.part === "outcome") {
    box.append(h("div", { class: "auto-test-h" }, `Outcome (${res.branch})`));
    if (res.empty) { box.append(h("div", {}, res.detail)); return box; }
    const r = res.resolution || {};
    if (r.error) { box.append(h("div", { class: "auto-note" }, "⚠︎ ", r.error)); return box; }
    if (r.reason) box.append(h("div", { class: "auto-sub" }, r.reason));
    if (!(res.results || []).length) box.append(h("div", {}, "nothing to do"));
    for (const x of (res.results || []))
      box.append(h("div", { class: "auto-act " + x.status },
        (x.status === "would" ? "would: " : "already: ") + x.detail));
    return box;
  }
  box.append(h("pre", { class: "auto-tree" }, JSON.stringify(res, null, 2)));
  return box;
}

async function testAutomation(a, part, btn, branch) {
  if (btn) btn.disabled = true;
  const key = a.id || "new";
  try {
    const res = await API.post("/automations/test",
      { automation: a, part, branch: branch || "when_true" });
    store.autoTest = { ...(store.autoTest || {}), [key]: res, [part]: res };
  } catch (e) {
    const err = { error: e.message };
    store.autoTest = { ...(store.autoTest || {}), [key]: err, [part]: err };
  } finally {
    if (btn) btn.disabled = false;
    render();
  }
}

async function runAutomation(a, btn) {
  if (btn) btn.disabled = true;
  try {
    const res = await API.post(`/automations/${a.id}/run`, {});
    const ev = res.evaluation || {};
    toast(`${res.applied ? "Acted" : "Decided"}: ${ev.status}`,
          ev.status === "error" ? "error" : "ok");
    store.autoTest = { ...(store.autoTest || {}), [a.id]: { part: "all", evaluation: ev } };
    if (res.automation) mergeAutomation(res.automation);
    render();
  } catch (e) { toast("Run failed: " + e.message, "error"); }
  finally { if (btn) btn.disabled = false; }
}

async function deleteAutomation(a) {
  if (!confirm(`Delete rule?\n\n${a.name || a.id}`)) return;
  try {
    await API.del(`/automations/${a.id}`);
    store.automations = store.automations.filter((x) => x.id !== a.id);
    toast("Deleted", "ok"); render();
  } catch (e) { toast("Delete failed: " + e.message, "error"); }
}

function mergeAutomation(upd) {
  const i = store.automations.findIndex((x) => x.id === upd.id);
  if (i >= 0) store.automations[i] = upd; else store.automations.push(upd);
}

function editAutomation(a) {
  if (store.autoEditing === a.id) {
    store.autoEditing = null; store.autoEdit = null; render(); return;
  }
  store.autoEditing = a.id;
  store.autoEdit = JSON.parse(JSON.stringify(a));
  store.autoTest = {};
  render();
}

/* ── the builder ────────────────────────────────────────────────────────── */
const EMPTY_CAT = { facts: [], groups: [], services: [], categories: [], devices: [],
                    subjects: [], host_services: [], trigger_kinds: [],
                    selector_scopes: [], comparators: {} };
function cat() { return store.autoCatalog || EMPTY_CAT; }

function sel(value, options, onchange, attrs) {
  const node = h("select", { ...(attrs || {}), onchange: (e) => onchange(e.target.value) });
  for (const o of options) {
    const val = typeof o === "string" ? o : o.value;
    const label = typeof o === "string" ? o : o.label;
    node.append(h("option", { value: val, selected: String(val) === String(value) }, label));
  }
  return node;
}
function txt(value, oninput, attrs) {
  return h("input", { type: "text", value: value == null ? "" : value, ...(attrs || {}),
                      oninput: (e) => oninput(e.target.value) });
}
function panel(title, hint, ...kids) {
  return h("div", { class: "auto-panel" },
    h("div", { class: "auto-panel-h" }, h("h3", {}, title),
      hint ? h("span", { class: "hint" }, hint) : null),
    ...kids);
}
function rowBtn(label, onclick, cls) {
  return h("button", { class: "btn btn-sm " + (cls || ""), type: "button", onclick }, label);
}
function checkRow(items, isOn, onToggle) {
  const box = h("span", { class: "auto-days" });
  for (const it of items) {
    const on = isOn(it.value);
    box.append(h("label", { class: "auto-day" + (on ? " is-on" : "") },
      h("input", { type: "checkbox", checked: on, onchange: () => onToggle(it.value) }),
      it.label));
  }
  return box;
}
function dayPicker(days, onchange) {
  return checkRow(DAY_NAMES.map((n, i) => ({ value: i, label: n })),
    (i) => (days || []).includes(i),
    (i) => {
      const next = new Set(days || []);
      next.has(i) ? next.delete(i) : next.add(i);
      onchange([...next].sort((x, y) => x - y));
    });
}
function modeSwitch(current, options, onchange) {
  const box = h("div", { class: "auto-modes" });
  for (const o of options)
    box.append(h("button", {
      class: "auto-mode" + (current === o ? " is-on" : ""), type: "button",
      onclick: () => onchange(o),
    }, o === "text" ? "write it" : o === "picked" ? "pick it" : o));
  return box;
}

function automationEditor(a, isNew) {
  if (!a) return h("div", {});
  const box = h("div", { class: "auto-editor" });
  const touch = () => render();

  box.append(h("div", { class: "auto-editor-h" },
    txt(a.name, (v) => { a.name = v; },
        { class: "auto-name-input", placeholder: "a short name" }),
    h("label", { class: "auto-inline" },
      h("input", { type: "checkbox", checked: !!a.enabled,
        onchange: (e) => { a.enabled = e.target.checked; } }), " enabled")));

  if (a.origin_text)
    box.append(h("div", { class: "auto-origin" }, "from: ", h("em", {}, a.origin_text)));
  for (const n of (a.notes || []))
    box.append(h("div", { class: "auto-note" }, "⚠︎ ", n));

  /* WHEN */
  const t = a.trigger || (a.trigger = { mode: "picked", picked: [], guard_text: "" });
  const whenPanel = panel("WHEN — the trigger", "when to look; it never decides anything",
    modeSwitch(t.mode, ["picked", "text"], (m) => { t.mode = m; touch(); }));
  if (t.mode === "text") {
    whenPanel.append(h("textarea", { rows: "3", value: t.text || "",
      placeholder: 'e.g. "On school days first look at 4pm, then hourly until 7pm. On other days start at 8am."',
      oninput: (e) => { t.text = e.target.value; } }));
    whenPanel.append(h("p", { class: "hint" },
      "The planner reads this at each firing and returns the next moment to look, plus " +
      "the facts that should wake it sooner."));
  } else {
    (t.picked || []).forEach((_, i) => whenPanel.append(triggerRow(t, i, touch)));
    whenPanel.append(rowBtn("+ trigger", () => {
      (t.picked = t.picked || []).push({ kind: "at", at: "20:00" }); touch();
    }));
  }
  whenPanel.append(h("div", { class: "auto-guard" },
    h("label", {}, "Only if (guard) — stops the look entirely, which is not the same as the rule answering no"),
    txt(t.guard_text, (v) => { t.guard_text = v; },
        { placeholder: 'e.g. "it is a school day" — leave blank for none' })));
  whenPanel.append(h("div", { class: "auto-panel-ctl" },
    rowBtn("Test trigger", (e) => testAutomation(a, "trigger", e.target))));
  if ((store.autoTest || {}).trigger) whenPanel.append(testResult(store.autoTest.trigger));
  box.append(whenPanel);

  /* IF */
  const r = a.rule || (a.rule = { mode: "always" });
  const ifPanel = panel("IF — the rule",
    "true, false, or undecided; undecided never acts",
    modeSwitch(r.mode, ["always", "text", "picked"], (m) => {
      r.mode = m;
      if (m === "picked" && !r.expr) r.expr = { kind: "all", of: [] };
      touch();
    }));
  if (r.mode === "text") {
    ifPanel.append(h("textarea", { rows: "4", value: r.text || "",
      placeholder: 'e.g. "Luke is on track: a seventh of this week’s island target by the end of Monday, two sevenths by Tuesday, and so on."',
      oninput: (e) => { r.text = e.target.value; } }));
  } else if (r.mode === "picked") {
    if (r.expr && r.expr.kind !== "all" && r.expr.kind !== "any")
      r.expr = { kind: "all", of: [r.expr] };
    const g = r.expr;
    ifPanel.append(h("div", { class: "auto-row" },
      sel(g.kind, [{ value: "all", label: "all of these" },
                   { value: "any", label: "any of these" }],
          (v) => { g.kind = v; touch(); })));
    (g.of || []).forEach((_, i) => ifPanel.append(leafRow(g, i, touch)));
    ifPanel.append(rowBtn("+ condition", () => {
      (g.of = g.of || []).push({ kind: "fact", fact: (cat().facts[0] || {}).key || "",
                                 op: "is", value: null });
      touch();
    }));
  } else {
    ifPanel.append(h("p", { class: "hint" },
      "No condition — whatever the trigger fires, the THEN outcome runs."));
  }
  if (r.mode !== "always") {
    ifPanel.append(h("div", { class: "auto-panel-ctl" },
      rowBtn("Test rule", (e) => testAutomation(a, "rule", e.target))));
    if ((store.autoTest || {}).rule) ifPanel.append(testResult(store.autoTest.rule));
  }
  box.append(ifPanel);

  /* THEN / OTHERWISE */
  box.append(outcomePanel(a, "when_true", "THEN — when the rule is true", touch));
  box.append(outcomePanel(a, "when_false", "OTHERWISE — when it is false", touch));

  box.append(h("div", { class: "auto-row auto-holds" },
    h("label", {}, "Manual holds: "),
    sel(a.holds || "", [
      { value: "", label: `default for this trigger (${a.hold_policy || "respect"})` },
      { value: "reset", label: "reset them — this write IS the daily reset" },
      { value: "respect", label: "respect them — leave a hand-set switch alone" },
    ], (v) => { a.holds = v || null; })));

  const saveBtn = h("button", { class: "btn btn-primary", type: "button" }, "Save");
  saveBtn.addEventListener("click", async () => {
    saveBtn.disabled = true;
    try {
      const payload = JSON.parse(JSON.stringify(a));
      if (isNew) {
        delete payload.id;
        await API.post("/automations", { automation: payload });
      } else {
        await API.put(`/automations/${a.id}`, { automation: payload });
      }
      store.autoEditing = null; store.autoEdit = null; store.autoTest = {};
      toast("Saved", "ok");
      await loadView("rules");
    } catch (e) { toast("Save failed: " + e.message, "error"); saveBtn.disabled = false; }
  });
  box.append(h("div", { class: "auto-panel-ctl auto-save" },
    saveBtn,
    rowBtn("Test the whole thing", (e) => testAutomation(a, "all", e.target)),
    rowBtn("Cancel", () => {
      store.autoEditing = null; store.autoEdit = null; render();
    })));
  if ((store.autoTest || {}).all) box.append(testResult(store.autoTest.all));
  return box;
}

function defaultTrigger(kind) {
  if (kind === "at") return { kind: "at", at: "20:00" };
  if (kind === "cron") return { kind: "cron", cron: "0 20 * * *" };
  if (kind === "every") return { kind: "every", minutes: 60, after: "16:00", before: "19:00" };
  if (kind === "on_fact") return { kind: "on_fact", fact: "*" };
  return { kind: "manual" };
}

function triggerRow(t, i, touch) {
  const row = t.picked[i];
  const box = h("div", { class: "auto-row" });
  const kinds = (cat().trigger_kinds || []).length
    ? cat().trigger_kinds.map((k) => ({ value: k.kind, label: k.label }))
    : ["at", "every", "on_fact", "cron", "manual"];
  box.append(sel(row.kind, kinds, (v) => { t.picked[i] = defaultTrigger(v); touch(); }));
  if (row.kind === "at") {
    box.append(h("input", { type: "time", value: row.at || "20:00",
      oninput: (e) => { row.at = e.target.value; } }));
    box.append(dayPicker(row.days, (d) => { row.days = d.length ? d : null; touch(); }));
  } else if (row.kind === "cron") {
    box.append(txt(row.cron, (v) => { row.cron = v; }, { placeholder: "0 20 * * *" }));
  } else if (row.kind === "every") {
    box.append(h("input", { type: "number", min: "1", class: "auto-num",
      value: row.minutes || 60,
      oninput: (e) => { row.minutes = parseInt(e.target.value, 10) || 60; } }));
    box.append(h("span", { class: "hint" }, "min, between"));
    box.append(h("input", { type: "time", value: row.after || "",
      oninput: (e) => { row.after = e.target.value || null; } }));
    box.append(h("input", { type: "time", value: row.before || "",
      oninput: (e) => { row.before = e.target.value || null; } }));
    box.append(dayPicker(row.days, (d) => { row.days = d.length ? d : null; touch(); }));
  } else if (row.kind === "on_fact") {
    box.append(sel(row.fact,
      [{ value: "*", label: "anything the rule reads" },
       ...cat().facts.map((f) => ({ value: f.key, label: f.key }))],
      (v) => { row.fact = v; touch(); }, { class: "auto-wide" }));
  }
  box.append(h("span", { class: "tabs-spacer" }));
  box.append(rowBtn("×", () => { t.picked.splice(i, 1); touch(); }, "btn-danger"));
  return box;
}

function leafRow(g, i, touch) {
  const leaf = g.of[i];
  const box = h("div", { class: "auto-row" });
  box.append(sel(leaf.kind, [
    { value: "fact", label: "a fact" },
    { value: "time", label: "time of day" },
    { value: "weekday", label: "day of week" },
  ], (v) => {
    g.of[i] = v === "fact"
      ? { kind: "fact", fact: (cat().facts[0] || {}).key || "", op: "is", value: null }
      : v === "time" ? { kind: "time", after: "16:00", before: "19:00" }
      : { kind: "weekday", days: [0, 1, 2, 3, 4] };
    touch();
  }));
  if (leaf.kind === "fact") {
    const known = cat().facts.find((f) => f.key === leaf.fact);
    box.append(sel(leaf.fact, cat().facts.map((f) => ({ value: f.key, label: f.key })),
      (v) => { leaf.fact = v; touch(); }, { class: "auto-wide" }));
    const ops = (known && known.comparators) || (cat().comparators || {}).any || ["is"];
    box.append(sel(leaf.op, ops.map((o) => ({ value: o, label: opLabel(o) })),
      (v) => { leaf.op = v; touch(); }));
    if (!["is", "is_not", "present", "missing"].includes(leaf.op))
      box.append(txt(leaf.value == null ? "" : leaf.value, (v) => {
        const n = Number(v);
        leaf.value = (v !== "" && !isNaN(n)) ? n : v;
      }, { class: "auto-num", placeholder: "value" }));
    if (known && known.known)
      box.append(h("span", { class: "hint" }, `now: ${JSON.stringify(known.value)}`));
  } else if (leaf.kind === "time") {
    box.append(h("span", { class: "hint" }, "after"));
    box.append(h("input", { type: "time", value: leaf.after || "",
      oninput: (e) => { leaf.after = e.target.value || null; } }));
    box.append(h("span", { class: "hint" }, "before"));
    box.append(h("input", { type: "time", value: leaf.before || "",
      oninput: (e) => { leaf.before = e.target.value || null; } }));
  } else {
    box.append(dayPicker(leaf.days, (d) => { leaf.days = d; touch(); }));
  }
  box.append(h("span", { class: "tabs-spacer" }));
  box.append(rowBtn("×", () => { g.of.splice(i, 1); touch(); }, "btn-danger"));
  return box;
}

function outcomePanel(a, key, title, touch) {
  const p = panel(title, key === "when_false" ? "optional — leave it off to do nothing" : "");
  const o = a[key];
  if (!o) {
    p.append(rowBtn("+ add an outcome", () => {
      a[key] = { mode: "picked", picked: [] }; touch();
    }));
    return p;
  }
  p.append(modeSwitch(o.mode, ["picked", "text"], (m) => { o.mode = m; touch(); }));
  if (o.mode === "text") {
    p.append(h("textarea", { rows: "2", value: o.text || "",
      placeholder: 'e.g. "Switch everything back on for the kids group and the TVs"',
      oninput: (e) => { o.text = e.target.value; } }));
    p.append(h("p", { class: "hint" },
      "Read afresh at every firing, after the answer is known. Nothing is frozen now."));
  } else {
    (o.picked || []).forEach((_, i) => p.append(selectorRow(o, i, touch)));
    p.append(rowBtn("+ action", () => {
      (o.picked = o.picked || []).push({
        kind: "set", state: "blocked",
        groups: [cat().groups[0]].filter(Boolean),
      });
      touch();
    }));
  }
  p.append(h("div", { class: "auto-panel-ctl" },
    rowBtn("Test outcome", (e) => testAutomation(a, "outcome", e.target, key)),
    rowBtn("remove", () => { a[key] = null; touch(); }, "btn-danger")));
  if ((store.autoTest || {}).outcome) p.append(testResult(store.autoTest.outcome));
  return p;
}

function selectorRow(o, i, touch) {
  const s = o.picked[i];
  const box = h("div", { class: "auto-row" });
  if (s.kind !== "set") {
    box.append(h("span", { class: "chip" }, selDesc(s)),
      h("span", { class: "hint" }, "a fixed action"),
      h("span", { class: "tabs-spacer" }),
      rowBtn("×", () => { o.picked.splice(i, 1); touch(); }, "btn-danger"));
    return box;
  }
  const scope = s.client ? "client" : s.device_of ? "device_of"
              : s.category ? "category" : s.service ? "service" : "groups";
  box.append(sel(s.state, [{ value: "blocked", label: "block" },
                           { value: "allowed", label: "allow" }],
    (v) => { s.state = v; }));
  const scopes = (cat().selector_scopes || []).length
    ? cat().selector_scopes.map((x) => ({ value: x.scope, label: x.label }))
    : ["groups", "service", "category", "client", "device_of"];
  box.append(sel(scope, scopes, (v) => {
    delete s.service; delete s.category; delete s.client; delete s.device_of;
    if (v === "service") s.service = (cat().services[0] || {}).id;
    if (v === "category") s.category = cat().categories[0];
    if (v === "client") s.client = (cat().devices[0] || {}).name;
    if (v === "device_of") s.device_of = (cat().subjects[0] || {}).id;
    if (v === "client" || v === "device_of") delete s.groups;
    else s.groups = s.groups || [];
    touch();
  }));
  if (scope === "service")
    box.append(sel(s.service, cat().services.map((x) => ({ value: x.id, label: x.name })),
      (v) => { s.service = v; }));
  if (scope === "category")
    box.append(sel(s.category, cat().categories, (v) => { s.category = v; }));
  if (scope === "client")
    box.append(sel(s.client, cat().devices.map((d) => ({ value: d.name, label: d.name })),
      (v) => { s.client = v; }));
  if (scope === "device_of") {
    box.append(sel(s.device_of, cat().subjects.map((x) => ({ value: x.id, label: x.name })),
      (v) => { s.device_of = v; }));
    box.append(sel(s.service || "",
      [{ value: "", label: "every service" },
       ...cat().services.map((x) => ({ value: x.id, label: x.name }))],
      (v) => { if (v) s.service = v; else delete s.service; touch(); }));
  }
  if (["groups", "service", "category"].includes(scope))
    box.append(checkRow(cat().groups.map((g) => ({ value: g, label: g })),
      (g) => (s.groups || []).includes(g),
      (g) => {
        const next = new Set(s.groups || []);
        next.has(g) ? next.delete(g) : next.add(g);
        s.groups = [...next]; touch();
      }));
  box.append(h("span", { class: "tabs-spacer" }));
  box.append(rowBtn("×", () => { o.picked.splice(i, 1); touch(); }, "btn-danger"));
  return box;
}

// -- Sources -----------------------------------------------------------------
function renderSources() {
  const wrap = h("div", {});

  wrap.append(h("div", { class: "section-head" },
    h("h2", {}, "Sources"),
    h("span", { class: "hint" }, "pluggable scrapers · run against fixtures offline")));

  if (!store.sources.length) wrap.append(h("p", { class: "empty" }, "No sources configured."));
  const grid = h("div", { class: "grid grid-cards" });
  for (const s of store.sources) grid.append(sourceCard(s));
  wrap.append(grid);

  wrap.append(signalsPanel());
  return wrap;
}

/** Weekly workload target — Atom publishes its own plan for the week and that is the
 *  number shown here; typing over it makes an override for this week only, which the
 *  "Use Atom's N" button takes back off. Today's share is derived from whichever wins. */
function weeklyTargetRow(key, t) {
  const plan = t.published || null;
  const planText = plan
    ? `Atom's plan for w/c ${t.week_start}: ${plan.islands} islands`
      + (plan.mock_tests ? ` + ${plan.mock_tests} mock test${plan.mock_tests > 1 ? "s" : ""}` : "")
      + ` = ${plan.total}`
    : "";
  const input = h("input", {
    type: "number", min: "0", step: "1", class: "target-input",
    "aria-label": "Weekly island target",
    title: planText,
  });
  input.value = t.islands != null ? t.islands : "";

  const save = h("button", {
    class: "btn btn-sm btn-primary", type: "button",
    onclick: async () => {
      const n = parseInt(input.value, 10);
      if (isNaN(n) || n < 0) { toast("Enter a whole number of islands", "error"); return; }
      save.disabled = true;
      try {
        const res = await API.put(`/sources/${key}/target`, { islands: n });
        store.targets[key] = res;
        // the hub re-collects in the background; the recomputed daily share arrives
        // on the islands signals (applyTargetSignal) a second or two later
        toast(`Weekly target set to ${n} for w/c ${res.week_start} — working out today's share…`, "ok");
        render();
      } catch (e) {
        toast("Target: " + e.message, "error");
      } finally { save.disabled = false; }
    },
  }, "Save");

  // Going back to Atom's number is a click, not a re-typing — the override exists for
  // the exceptional week (illness, half term), not as the way to keep the number current.
  const reset = (t.origin === "override" && plan)
    ? h("button", {
        class: "btn btn-sm btn-ghost", type: "button", title: planText,
        onclick: async () => {
          reset.disabled = true;
          try {
            const res = await API.del(`/sources/${key}/target`);
            store.targets[key] = res;
            toast(`Back to Atom's plan for w/c ${res.week_start}: ${res.islands}`, "ok");
            render();
          } catch (e) {
            toast("Target: " + e.message, "error");
          } finally { reset.disabled = false; }
        },
      }, `Use Atom's ${plan.total}`)
    : null;

  const today = t.today || {};
  const due = today.islands_due_today;
  const originText = t.origin === "override" ? " · set by you"
    : t.origin === "atom-published" ? " · from Atom"
    : " · fallback (Atom's plan unread)";

  return h("div", { class: "target-row" },
    h("span", { class: "target-label" }, "Weekly islands"),
    input,
    h("span", { class: "target-meta", title: planText }, `w/c ${t.week_start}` + originText),
    // What the week's number asks for TODAY — the whole point of setting it here.
    due != null
      ? h("span", {
          class: "target-due" + ((today.completed_today || 0) >= due ? " is-met" : ""),
          title: today.explain || "",
        }, `today: ${today.completed_today || 0}/${due}`)
      : null,
    // An island that scored too low or finished too fast didn't count above — this is
    // what makes that visible here rather than only in Activity/Signals.
    (today.flagged && today.flagged.length)
      ? h("span", {
          class: "target-flag",
          title: today.flagged.map((f) => `${f.title}: ${f.reason}`).join("\n"),
        }, `⚠ ${today.flagged.length} didn't count`)
      : null,
    save,
    reset,
  );
}

function sourceCard(s) {
  const key = s.key;
  const card = h("div", { class: "card" });
  card.append(h("div", { class: "card-head" },
    h("div", { class: "card-title" }, s.display_name || key,
      s.enabled ? h("span", { class: "badge badge-ok" }, "enabled")
                : h("span", { class: "badge badge-muted" }, "disabled")),
    h("div", { style: "display:flex;gap:8px" },
      h("button", { class: "btn btn-sm btn-primary", type: "button",
        title: "Fetch from the live site (falls back to fixtures if no session)",
        "data-run": "",
        onclick: (e) => runSource(key, e.target, true) }, "Run live"),
      h("button", { class: "btn btn-sm", type: "button",
        title: "Run against bundled fixtures (offline demo)",
        "data-run": "",
        onclick: (e) => runSource(key, e.target, false) }, "Fixtures"),
    ),
  ));

  const body = h("div", { class: "card-body" });
  body.append(h("div", { class: "source-head-meta" },
    h("span", { class: "chip" }, "adapter: " + (s.adapter || key)),
    s.subject ? h("span", { class: "chip" }, "subject: " + s.subject) : null,
    s.schedule ? h("span", { class: "chip", title: s.schedule }, "⏰ " + cronHint(s.schedule)) : null,
  ));

  // Loud banner when the stored data is the offline sample rather than the real thing —
  // rules are held back in that state, and silence here is what let it go unnoticed.
  if (s.live_data === false) {
    body.append(h("div", { class: "source-warn" },
      icon("shield", 15),
      h("div", {},
        h("strong", {}, "Not live data — rules are paused for this source. "),
        h("span", {}, s.data_note || "showing the offline sample"))));
  }

  const t = store.targets && store.targets[key];
  if (t) body.append(weeklyTargetRow(key, t));

  // last run summary
  const lr = s.last_run;
  body.append(h("div", { class: "source-runline" },
    lr
      ? [
          lr.ok ? h("span", { class: "badge badge-ok" }, "ok") : h("span", { class: "badge badge-danger" }, "failed"),
          h("span", {}, `${lr.item_count ?? 0} items · ${lr.signal_count ?? 0} signals`),
          h("span", { style: "color:var(--text-faint)" }, "· " + timeAgo(lr.finished_at || lr.started_at)),
          lr.detail ? h("span", { style: "color:var(--text-faint)" }, "· " + lr.detail) : null,
        ]
      : h("span", { class: "empty" }, "never run"),
    s.next_run ? h("span", { style: "color:var(--text-faint);margin-left:auto" }, "next " + fmtDateTime(s.next_run)) : null,
  ));

  // recent items (loaded async, painted into this container)
  const itemsBox = h("div", { id: `items-${key}` }, h("p", { class: "empty" }, "loading items…"));
  body.append(itemsBox);
  loadItems(key, itemsBox);

  card.append(body);
  return card;
}

async function loadItems(key, box) {
  try {
    const items = await API.get(`/sources/${key}/items?limit=6`);
    if (!items.length) { box.replaceChildren(h("p", { class: "empty" }, "no items yet — run the source")); return; }
    box.replaceChildren(h("ul", { class: "items-list" }, ...items.map(itemRow)));
  } catch (e) { box.replaceChildren(h("p", { class: "empty" }, "items unavailable: " + e.message)); }
}
function itemRow(it) {
  const when = it.due_at ? "due " + fmtDateTime(it.due_at)
    : it.occurred_at ? fmtDateTime(it.occurred_at) : "";
  return h("li", { class: "item" },
    h("div", { class: "it-top" },
      h("span", { class: "it-title" }, it.title || "(untitled)"),
      h("span", { class: "badge badge-muted" }, it.kind || "other")),
    it.body_text ? h("div", { class: "it-body" }, it.body_text.slice(0, 160)) : null,
    h("div", { class: "it-tags" },
      when ? h("span", { class: "chip" }, when) : null,
      ...(it.audience_tags || []).slice(0, 4).map((t) => h("span", { class: "badge badge-accent" }, t))),
  );
}

/** This week's workload target, and today's share of it, per source (absent for
 *  sources that have no such concept). */
async function loadTargets() {
  const targets = {};
  await Promise.all((store.sources || []).map(async (s) => {
    try {
      const t = await API.get(`/sources/${s.key}/target`);
      if (t && t.islands != null) targets[s.key] = t;
    } catch { /* source has no target concept */ }
  }));
  store.targets = targets;
}

async function runSource(key, btn, live) {
  const label = btn && btn.textContent; if (btn) { btn.disabled = true; btn.textContent = "Running…"; }
  try {
    const run = await API.post(`/sources/${key}/run?live=${live ? "true" : "false"}`);
    toast(`${key}: ${run && run.ok ? "ran" : "failed"} — ${run ? run.item_count : 0} items, ${run ? run.signal_count : 0} signals`,
      (run && run.ok) ? "ok" : "error");
    store.sources = await API.get("/sources");
    upsertSignals(await API.get("/signals"));
    await loadTargets();
    render();
  } catch (e) {
    toast("Run failed: " + e.message, "error");
    if (btn) { btn.disabled = false; btn.textContent = label; }
  }
}

/** Signals panel: every known signal (config vocab ∪ live) + a simulate control. */
function signalsPanel() {
  const card = h("div", { class: "card", style: "margin-top:22px" });
  card.append(h("div", { class: "card-head" },
    h("div", { class: "card-title" }, "⚡ Signals"),
    h("span", { class: "hint", style: "color:var(--text-faint);font-size:12px" },
      "simulate a value to watch a rule fire")));

  const body = h("div", { class: "card-body" });
  const sigs = knownSignals();
  if (!sigs.length) body.append(h("p", { class: "empty" }, "No signals defined."));
  for (const sig of sigs) body.append(signalRow(sig));
  card.append(body);
  return card;
}

/** Union of config.signals (metadata) and live bus values, keyed by key. */
function knownSignals() {
  const byKey = new Map();
  const defs = (store.config && Array.isArray(store.config.signals)) ? store.config.signals : [];
  for (const d of defs)
    byKey.set(d.key, { key: d.key, type: d.type || "bool", describe: d.describe || "",
                       subject: d.subject, source: d.source, value: undefined, at: null });
  for (const s of store.signals) {
    const cur = byKey.get(s.key) || { key: s.key, type: s.type || "bool", describe: "" };
    byKey.set(s.key, { ...cur, value: s.value, at: s.at, type: cur.type || s.type || "bool" });
  }
  return [...byKey.values()];
}

function signalRow(sig) {
  const row = h("div", { class: "signal", dataset: { sigrow: sig.key } });
  row.append(h("div", { class: "sig-main" },
    h("div", { class: "sig-key" }, sig.key),
    sig.describe ? h("div", { class: "sig-desc" }, sig.describe) : null));

  const valBox = h("div", { class: "sig-val", dataset: { sigval: sig.key } }, signalValueNode(sig));

  // simulate control depends on signal type
  let sim;
  if (sig.type === "number") {
    const input = h("input", { type: "number", value: (sig.value ?? "") === "" ? "" : String(sig.value), "aria-label": sig.key + " value" });
    sim = h("div", { class: "sim" }, input,
      h("button", { class: "btn btn-sm", type: "button",
        onclick: () => emitSignal(sig.key, Number(input.value || 0)) }, "Emit"));
  } else if (sig.type === "string") {
    const input = h("input", { type: "text", value: sig.value == null ? "" : String(sig.value), "aria-label": sig.key + " value" });
    sim = h("div", { class: "sim" }, input,
      h("button", { class: "btn btn-sm", type: "button",
        onclick: () => emitSignal(sig.key, input.value) }, "Emit"));
  } else { // bool
    sim = h("div", { class: "sim" },
      toggle({ checked: sig.value === true, label: "Simulate " + sig.key,
        onchange: (v) => emitSignal(sig.key, v) }));
  }

  row.append(h("div", { style: "display:flex;align-items:center;gap:14px" }, valBox, sim));
  return row;
}

function signalValueNode(sig) {
  if (sig.value === undefined || sig.value === null) return h("span", { class: "badge badge-muted" }, "—");
  if (sig.value === true) return h("span", { class: "badge badge-ok" }, "true");
  if (sig.value === false) return h("span", { class: "badge badge-muted" }, "false");
  if (typeof sig.value === "number") return h("span", { class: "val-num" }, String(sig.value));
  return h("span", { class: "chip" }, String(sig.value));
}

/** Update only a signal's value badge in place (keeps simulate inputs intact). */
function patchSignalValue(sig) {
  const box = document.querySelector(`[data-sigval="${cssEscape(sig.key)}"]`);
  if (box) box.replaceChildren(signalValueNode({ ...sig, type: sig.type || "bool" }));
}
function cssEscape(s) { return String(s).replace(/["\\]/g, "\\$&"); }

async function emitSignal(key, value) {
  try {
    const sig = await API.post("/signals/emit", { key, value });
    if (sig) applySignal(sig);
    toast(`Emitted ${key} = ${value}`, "ok");
  } catch (e) { toast("Emit failed: " + e.message, "error"); }
}

// -- Devices -------------------------------------------------------------------
// Who is where, one service at a time. Managed devices with each of their switches
// (unblock ONE service on ONE device until the 8pm reset, or for 2 hours); what each
// device IS (MAC, hostname) and any warning that it isn't where AdGuard thinks; and
// everything else on the network, to sort. Parents only on the server — it lists
// which devices get round the blocks.

function svcName(id) {
  const s = ((store.config || {}).services || []).find((x) => x.id === id);
  return (s && s.name) || id;
}

function untilText(u) {
  if (!u) return "";
  if (u.until === "2h") {
    const ms = new Date(u.expires_at).getTime() - Date.now();
    if (isNaN(ms)) return "for 2 hours";
    if (ms <= 0) return "ending…";
    const mins = Math.round(ms / 60000);
    return mins < 60 ? `${mins}m left` : `${Math.floor(mins / 60)}h ${mins % 60}m left`;
  }
  return "until the 8pm reset";
}

async function devicesCall(name, fn, ok) {
  store.busyDevice = name; render();
  try { await fn(); if (ok) toast(ok, "ok"); }
  catch (e) { toast(e.message, "error"); }
  finally { store.busyDevice = null; await loadView("devices"); }
}

const doUnblock = (client, services, until) => devicesCall(client,
  () => API.post("/devices/unblock", { client, services, until }),
  `${services.length ? services.map(svcName).join(", ") : "Everything"} on ${client}: unblocked ${until === "2h" ? "for 2 hours" : "until the 8pm reset"}`);
const doReblock = (client, services) => devicesCall(client,
  () => API.del("/devices/unblock", { client, services }),
  `${client}: back in line with its group`);

function renderDevices() {
  const wrap = h("div", {});
  wrap.append(h("div", { class: "section-head" },
    h("h2", {}, "Devices"),
    h("span", { class: "hint" }, "who is where — and one service at a time")));
  const P = store.devicesPage;
  if (!P) return wrap.append(loading()), wrap;

  wrap.append(watchLine(P.watch || {}));
  for (const i of (P.issues || [])) wrap.append(issueCard(i));

  const devices = P.devices || [];
  const managed = devices.filter((d) => d.group);
  const list = h("div", { class: "device-list" });
  for (const d of managed) list.append(deviceCard(d, P));
  if (!managed.length) list.append(h("p", { class: "empty" }, "No managed devices."));
  wrap.append(list);

  if ((P.moves || []).length) {
    wrap.append(h("div", { class: "section-head section-head-sub" }, h("h3", {}, "Recent moves")));
    wrap.append(h("div", { class: "device-list" }, ...P.moves.map((m) => h("div", { class: "device-row" },
      h("div", { class: "device-main" },
        h("div", { class: "device-name" }, m.device),
        h("div", { class: "device-meta" }, `${(m.from || []).join(", ") || "—"} → ${(m.to || []).join(", ")} · ${timeAgo(m.at)}`))))));
  }

  const unknown = P.unknown || [];
  wrap.append(h("div", { class: "section-head section-head-sub" },
    h("h3", {}, `To sort (${unknown.length})`),
    h("span", { class: "hint" }, "on the network, unknown to AdGuard — open until you sort them")));
  const us = h("div", { class: "device-list" });
  for (const u of unknown) us.append(unknownRow(u));
  if (!unknown.length) us.append(h("p", { class: "empty" }, "Nothing to sort."));
  wrap.append(us);

  const others = devices.filter((d) => !d.group);
  if (others.length) {
    wrap.append(h("div", { class: "section-head section-head-sub" },
      h("h3", {}, "Known to AdGuard, not managed"),
      h("span", { class: "hint" }, "Warden doesn't block or allow these")));
    wrap.append(h("div", { class: "device-list" }, ...others.map(knownRow)));
  }
  if ((P.ignored || []).length) {
    wrap.append(h("div", { class: "section-head section-head-sub" }, h("h3", {}, "Left alone")));
    wrap.append(h("div", { class: "device-list" }, ...P.ignored.map((u) => h("div", { class: "device-row" },
      h("div", { class: "device-main" },
        h("div", { class: "device-name" }, u.hostname || u.looks_like || u.ip),
        h("div", { class: "device-meta" }, [u.ip, u.mac, (u.ignored || {}).note].filter(Boolean).join("  ·  "))),
      h("span", {}),
      h("div", { class: "device-actions" }, h("button", { class: "btn btn-sm btn-ghost", type: "button",
        onclick: () => devicesCall(u.ip, () => API.del("/devices/ignore", { key: u.key }), "Back on the to-sort list") }, "Undo"))))));
  }
  return wrap;
}

function watchLine(w) {
  const l = w.leases || {};
  let text, cls;
  if (w.following) { text = `Following devices by MAC — ${l.server || "DHCP"} leases from pfSense, ${l.count} read ${timeAgo(l.at)}`; cls = "badge-ok"; }
  else if (l.configured && l.error) { text = `Not following by MAC yet — can't read pfSense's leases: ${l.error}`; cls = "badge-warn"; }
  else if (l.configured) { text = "Not following by MAC yet — waiting for the first read of pfSense's leases"; cls = "badge-muted"; }
  else { text = "Not following by MAC — no DHCP server set (network.leases_host). Warnings only."; cls = "badge-muted"; }
  return h("div", { class: "watch-line" },
    h("span", { class: "badge " + cls }, w.following ? "following" : "warnings only"),
    h("span", { class: "watch-text" }, text),
    h("button", { class: "btn btn-sm btn-ghost", type: "button",
      onclick: () => devicesCall("", () => API.post("/devices/watch"), "Looked again") }, "Look now"));
}

function issueCard(i) {
  const card = h("div", { class: "card issue-card issue-" + (i.severity || "warn") },
    h("div", { class: "issue-text" }, i.text));
  if ((i.move_to || []).length) {
    const ip = i.move_to[0];
    card.append(h("div", { class: "device-actions" }, h("button", {
      class: "btn btn-sm btn-primary", type: "button", disabled: store.busyDevice === i.device,
      onclick: () => {
        if (i.move_holder && !confirm(`${ip} is ${i.move_holder}'s address in AdGuard. Move it to ${i.device} anyway?`)) return;
        devicesCall(i.device, () => API.post("/devices/move", { client: i.device, ip }), `${i.device} → ${ip}`);
      },
    }, `It's at ${ip} — move it`)));
  }
  return card;
}

function deviceCard(d, P) {
  const busy = store.busyDevice === d.name;
  const id = d.identity || {};
  const services = (P.groups || {})[d.group] || [];
  const mine = {};
  for (const u of (d.unblocks || [])) mine[u.service] = u;
  const meta = [];
  if (d.ids && d.ids.length) meta.push(d.ids.join(", "));
  if ((id.macs || []).length) meta.push("MAC " + id.macs.join(", ") + ((id.randomised || []).length ? " (private address)" : ""));
  else meta.push("no MAC yet");
  if (id.hostname) meta.push(`“${id.hostname}”`);
  if (id.kind) meta.push(id.kind);

  const rows = h("div", { class: "svc-grid" });
  for (const s of services) {
    const isBlocked = (d.blocked_services || []).includes(s.id);
    const u = mine[s.id];
    const acts = [];
    if (u) {
      acts.push(h("span", { class: "badge badge-hold", title: `by ${(u.actor || "").replace(/^user:/, "")}` }, `✋ ${untilText(u)}`));
      acts.push(h("button", { class: "btn btn-xs btn-ghost", type: "button", disabled: busy,
        onclick: () => doReblock(d.name, [s.id]) }, "re-block"));
    } else if (isBlocked) {
      acts.push(h("button", { class: "btn btn-xs", type: "button", disabled: busy,
        title: `Unblock ${s.name} on ${d.name} until the 8pm switch-off`,
        onclick: () => doUnblock(d.name, [s.id], "reset") }, "until 8pm"));
      acts.push(h("button", { class: "btn btn-xs", type: "button", disabled: busy,
        title: `Unblock ${s.name} on ${d.name} for 2 hours`,
        onclick: () => doUnblock(d.name, [s.id], "2h") }, "2h"));
    }
    rows.append(h("div", { class: "svc-cell" + (u ? " is-hand" : "") },
      h("span", { class: "svc-ico" }, icon(s.icon)),
      h("span", { class: "svc-name" }, s.name),
      h("span", { class: "svc-state " + (isBlocked ? "off" : "on") }, isBlocked ? "blocked" : "allowed"),
      h("span", { class: "svc-acts" }, acts)));
  }
  const anyHand = (d.unblocks || []).length > 0;
  return h("div", { class: "card device-card" + (anyHand ? " is-override" : "") },
    h("div", { class: "device-head" },
      h("div", { class: "device-main" },
        h("div", { class: "device-name" }, d.name,
          h("span", { class: "badge badge-muted" }, d.discovered ? `${d.group} (by tag)` : d.group),
          d.use_global_blocked_services ? h("span", { class: "badge badge-muted", title:
            "AdGuard is ignoring this device's own service list and using the global one. " +
            "Warden clears this flag the first time it writes a block." }, "global list") : null),
        h("div", { class: "device-meta" }, meta.join("  ·  "))),
      h("div", { class: "device-actions" },
        anyHand
          ? h("button", { class: "btn btn-sm btn-danger", type: "button", disabled: busy,
              onclick: () => doReblock(d.name, []) }, busy ? "…" : "Re-block all")
          : h("button", { class: "btn btn-sm", type: "button", disabled: busy,
              title: `Unblock everything on ${d.name} until the 8pm switch-off`,
              onclick: () => doUnblock(d.name, [], "reset") }, busy ? "…" : "Everything until 8pm"))),
    rows);
}

function streamsText(st) {
  const parts = Object.entries(st || {}).sort((a, b) => (b[1][0] + b[1][1]) - (a[1][0] + a[1][1]))
    .slice(0, 4).map(([svc, [ok, no]]) => `${svcName(svc)} ${ok}${no ? `/${no} blocked` : ""}`);
  return parts.length ? "streams: " + parts.join(", ") : "";
}

function unknownRow(u) {
  const busy = store.busyDevice === u.ip;
  const label = u.hostname || u.looks_like || "unknown device";
  const meta = [u.ip, u.mac ? u.mac + (u.randomised_mac ? " (private address)" : "") : null,
    u.looks_like ? `looks like a ${u.looks_like}` : null, streamsText(u.streams),
    u.last_seen ? `seen ${timeAgo(u.last_seen)}` : null].filter(Boolean);
  const manage = (group) => {
    const name = prompt(`Bring ${u.ip} under control in the ${group} group.\n\nName it:`,
      u.hostname || (u.looks_like ? `${u.looks_like} ${u.ip.split(".").pop()}` : ""));
    if (!name) return;
    devicesCall(u.ip, () => API.post("/devices/manage", { ip: u.ip, group, name }), `${name}: now in ${group}`);
  };
  const groups = ((store.config || {}).groups || []).map((g) => g.name || g);
  return h("div", { class: "device-row" + (u.watchable ? " is-watchable" : "") },
    h("div", { class: "device-main" },
      h("div", { class: "device-name" }, label),
      h("div", { class: "device-meta" }, meta.join("  ·  "))),
    h("span", {}),
    h("div", { class: "device-actions" },
      ...groups.map((g) => h("button", { class: "btn btn-sm", type: "button", disabled: busy,
        onclick: () => manage(g) }, g)),
      h("button", { class: "btn btn-sm btn-ghost", type: "button", disabled: busy,
        onclick: () => {
          const note = prompt(`Leave ${label} (${u.ip}) alone? A note for later (optional):`, "");
          if (note === null) return;
          devicesCall(u.ip, () => API.post("/devices/ignore", { key: u.key, note }), "Left alone");
        } }, "Leave alone")));
}

function knownRow(d) {
  const busy = store.busyDevice === d.name;
  const groups = ((store.config || {}).groups || []).map((g) => g.name || g);
  const cidr = (d.ids || []).some((i) => i.includes("/"));
  return h("div", { class: "device-row" },
    h("div", { class: "device-main" },
      h("div", { class: "device-name" }, d.name,
        d.unmanaged ? h("span", { class: "badge badge-ok", title: "Listed under unmanaged: in warden.yaml — Warden never writes it" }, "always allowed") : null),
      h("div", { class: "device-meta" }, [(d.ids || []).join(", "), (d.tags || []).join(" · ")].filter(Boolean).join("  ·  ") || "—")),
    h("span", {}),
    h("div", { class: "device-actions" },
      ...(d.unmanaged || cidr ? [] : groups.map((g) => h("button", { class: "btn btn-sm", type: "button",
        disabled: busy, title: `Bring ${d.name} into the ${g} group`,
        onclick: () => devicesCall(d.name, () => API.post("/devices/manage", { client: d.name, group: g }),
          `${d.name}: now in ${g}`) }, g)))));
}

// -- Attempts (who tried which service) ---------------------------------------
// AdGuard's own Query Log could not answer "which devices have been trying YouTube?":
// on this network it kept about a minute of traffic, and named half the house after a
// 10.7.11.0/26 catch-all. Warden reads the log every few seconds and keeps its own
// tally (warden/querylog.py); this page is that tally, per device and per service,
// plus every address on the network and the ones that never ask AdGuard at all.
// Parent-only on the server: a list of devices that get round the blocks is not for
// the kids, so a viewer gets a sign-in prompt instead of a toast.
//
// Colours are from a parent's side of the fence: "got through" is the amber one,
// "blocked" is the reassuring one — the same way round as the Devices page's
// "all blocked" badge, and the opposite of the dashboard's on/off switches.
const ATTEMPT_WINDOWS = [{ h: 24, label: "24h" }, { h: 168, label: "7 days" },
                         { h: 720, label: "30 days" }];
const ATTEMPT_ICONS = {
  tiktok: "play", twitch: "film", vimeo: "film", dailymotion: "film", hbomax: "film",
  amazon_streaming: "film", apple_streaming: "film", spotify: "music", deezer: "music",
  soundcloud: "music", tidal: "music", roblox: "gamepad", minecraft: "gamepad",
  steam: "gamepad", epic_games: "gamepad", discord: "message", whatsapp: "message",
  snapchat: "message", telegram: "message", instagram: "message", facebook: "message",
};
const ATTEMPT_GROUP_ICONS = { streaming: "film", gaming: "gamepad", social_network: "message",
                              messenger: "message", ai: "zap" };
const ATTEMPT_ROWS_FIRST = 120;

function attemptIcon(id, group) {
  const cfg = ((store.config || {}).services || []).find((s) => s.id === id);
  return (cfg && cfg.icon) || ATTEMPT_ICONS[id] || ATTEMPT_GROUP_ICONS[group] || "globe";
}

async function loadAttempts() {
  const hours = store.attemptsFilter.hours;
  let reply;
  try {
    reply = await API.get("/attempts?hours=" + hours);
  } catch (e) {
    if (e.status !== 401) throw e;
    reply = { denied: true };
  }
  // A slow 30-day answer landing after a click on "24h" must not paint a month of
  // lookups under the 24h button: only the window still selected is kept.
  if (hours === store.attemptsFilter.hours) store.attempts = reply;
}

/** Refresh every minute while the page is on screen — re-armed by the timer itself, so
 *  one failed load (Warden restarting) or one skipped tick does not stop it for good. */
function scheduleAttemptsPoll() {
  clearTimeout(store.attemptsPoll);
  store.attemptsPoll = setTimeout(async () => {
    store.attemptsPoll = null;
    if (store.view !== "attempts") return;
    if (!selectOpenInView()) await loadView("attempts");
    if (store.view === "attempts" && !store.attemptsPoll) scheduleAttemptsPoll();
  }, 60000);
}

/** A focused <select> would be closed by a re-render, so a timed refresh waits. */
function selectOpenInView() {
  const el = document.activeElement;
  return !!(el && el.tagName === "SELECT" && $("#view").contains(el));
}

function renderAttempts() {
  const wrap = h("div", {});
  wrap.append(h("div", { class: "section-head" },
    h("h2", {}, "Who tried what"),
    h("span", { class: "hint" },
      "every device that looked up YouTube, Netflix, TikTok & co — blocked or not")));

  const r = store.attempts;
  if (!r) return wrap.append(loading()), wrap;
  if (r.denied) {
    wrap.append(h("div", { class: "banner banner-info" }, icon("shield", 16),
      h("div", { class: "attempt-grow" }, h("strong", {}, "Parents only. "),
        "This page is a record of what every device in the house has been looking up, " +
        "so it needs a sign-in."),
      h("a", { class: "btn btn-sm btn-primary", href: signInHref() }, "Sign in")));
    return wrap;
  }
  scheduleAttemptsPoll();

  const f = store.attemptsFilter;
  wrap.append(...attemptsCoverage(r));
  wrap.append(attemptsFilters(r));
  // The data on hand is for another window (a new one was just picked and is loading):
  // keep the filters, so the choice can be changed again, but never show old rows
  // under the new window's button.
  if (r.window_hours !== f.hours) return wrap.append(loading()), wrap;
  if ((r.services || []).length) wrap.append(attemptServiceChips(r));

  const rows = (r.rows || []).filter((x) =>
    (!f.service || x.service === f.service)
    && (f.outcome === "all" || (f.outcome === "allowed" ? x.allowed > 0 : x.blocked > 0))
    && (f.who === "all" || (f.who === "managed" ? x.managed : !x.managed)));
  if (!rows.length) {
    const what = f.service ? ((r.services || []).find((s) => s.id === f.service) || {}).name
                           || f.service : "any watched service";
    wrap.append(h("p", { class: "empty" },
      `Nothing matching looked up ${what} in the last ${windowLabel(r.window_hours)}.`));
  } else {
    const list = h("div", { class: "attempt-list" });
    const shown = store.attemptsMore ? rows : rows.slice(0, ATTEMPT_ROWS_FIRST);
    for (const x of shown) list.append(attemptRow(x, r));
    wrap.append(list);
    if (rows.length > shown.length)
      wrap.append(h("button", { class: "btn btn-sm btn-ghost rem-more", type: "button",
        "data-ro": "", onclick: () => { store.attemptsMore = true; render(); } },
        `Show ${rows.length - shown.length} more`));
  }

  wrap.append(...attemptDevices(r));
  return wrap;
}

function windowLabel(hours) {
  const w = ATTEMPT_WINDOWS.find((x) => x.h === hours);
  return w ? w.label : `${hours}h`;
}

/** What the tally covers, and anything about AdGuard's own log worth knowing. */
function attemptsCoverage(r) {
  const c = r.collector || {};
  const out = [];
  if (c.state === "fake") {
    out.push(h("div", { class: "banner banner-warn" }, icon("shield", 16),
      h("div", {}, h("strong", {}, "AdGuard isn't connected. "),
        "Warden is running on its stand-in, so there is no query log to read. " +
        "Nothing below is live.")));
  } else if (c.state === "disabled") {
    out.push(h("div", { class: "banner" }, icon("clock", 16),
      h("div", {}, h("strong", {}, "Collection is switched off "),
        "(querylog.enabled in warden.yaml). What was counted before is still here.")));
  } else if (c.state === "failing") {
    out.push(h("div", { class: "source-warn" }, icon("clock", 15),
      h("strong", {}, "Can't read AdGuard's log right now"),
      h("span", {}, ` — ${c.last_error || "no answer"} (${c.failures} tries). ` +
        `Last good read ${timeAgo(c.last_ok_at)}.`)));
  } else {
    const bits = [
      c.since ? `Counting since ${fmtDateTime(c.since)}` : "Starting up",
      c.last_ok_at ? `last read ${timeAgo(c.last_ok_at)}` : null,
      `every ${c.poll_seconds}s`,
    ].filter(Boolean);
    const gapMin = Math.round((c.gap_seconds_24h || 0) / 60);
    out.push(h("div", { class: "banner banner-info" }, icon("clock", 16),
      h("div", { class: "attempt-grow" }, h("strong", {}, bits.join(" · ") + ". "),
        "Counts are DNS lookups, not minutes watched — one app opening is several lookups, " +
        "and a TV's home screen fetches things nobody chose. Nothing earlier than the " +
        "start of counting is known.",
        gapMin ? h("div", { class: "attempt-gap" },
          `Missed about ${gapMin} min in the last 24h: AdGuard dropped rows before ` +
          "Warden could read them, so an empty stretch there means unknown, not quiet.")
          : null)));
  }
  const log = c.adguard_log || {};
  if (log.enabled === false)
    out.push(attemptWarn("AdGuard's query log is switched off",
      "there is nothing for Warden to read until it is back on (AdGuard → Settings → General)."));
  if (log.anonymised)
    out.push(attemptWarn("AdGuard anonymises client addresses",
      "every device looks the same to it, so none of this can be told apart per device."));
  if (log.saved_log_newest)
    out.push(attemptWarn("AdGuard isn't saving its own log",
      `the newest row it has on disk is from ${fmtDateTime(log.saved_log_newest)}. Warden's ` +
      "counts carry on while it keeps reading, but AdGuard's Query Log page will only " +
      "ever show the last few minutes. Usually a full disk on the AdGuard machine."));
  if ((log.ignored || []).length && log.ignored_enabled === false)
    out.push(attemptWarn("AdGuard's ignored-domains list is switched off",
      `${log.ignored.join(", ")} ${log.ignored.length === 1 ? "is" : "are"} still being ` +
      "logged. Tick the box next to the list in AdGuard → Settings → General → " +
      "Logs configuration."));
  return out;
}

function attemptWarn(title, text) {
  return h("div", { class: "source-warn" }, icon("shield", 15),
    h("strong", {}, title), h("span", {}, " — " + text));
}

function attemptsFilters(r) {
  const f = store.attemptsFilter;
  const windows = h("div", { class: "auto-modes attempt-window", role: "group",
                             "aria-label": "Time window" });
  for (const w of ATTEMPT_WINDOWS)
    windows.append(h("button", {
      class: "auto-mode" + (f.hours === w.h ? " is-on" : ""), type: "button", "data-ro": "",
      "aria-pressed": String(f.hours === w.h),
      onclick: () => {
        if (f.hours === w.h) return;
        f.hours = w.h; store.attemptsMore = false;
        render(); loadView("attempts");
      },
    }, w.label));
  const svcOpts = [{ value: "", label: "every service" },
    ...(r.services || []).map((s) => ({ value: s.id, label: s.name }))];
  if (f.service && !svcOpts.some((o) => o.value === f.service))
    svcOpts.push({ value: f.service, label: f.service });
  const touch = () => { store.attemptsMore = false; render(); };
  return h("div", { class: "attempt-filters" },
    windows,
    sel(f.service, svcOpts, (v) => { f.service = v; touch(); },
        { "data-ro": "", "aria-label": "Service" }),
    sel(f.outcome, [{ value: "all", label: "blocked or not" },
                    { value: "allowed", label: "got through" },
                    { value: "blocked", label: "was blocked" }],
        (v) => { f.outcome = v; touch(); }, { "data-ro": "", "aria-label": "Outcome" }),
    sel(f.who, [{ value: "all", label: "every device" },
                { value: "unmanaged", label: "not managed by Warden" },
                { value: "managed", label: "managed by Warden" }],
        (v) => { f.who = v; touch(); }, { "data-ro": "", "aria-label": "Devices" }));
}

/** One chip per service seen: how many devices, and how many got through unmanaged. */
function attemptServiceChips(r) {
  const f = store.attemptsFilter;
  const box = h("div", { class: "clients-row attempt-chips" });
  for (const s of r.services) {
    const on = f.service === s.id;
    box.append(h("button", {
      class: "chip attempt-chip" + (on ? " is-on" : ""), type: "button", "data-ro": "",
      title: `${s.devices} device${s.devices === 1 ? "" : "s"} · ${s.allowed} lookups got ` +
             `through · ${s.blocked} blocked` + (s.warden_switch ? " · Warden switches this" : ""),
      onclick: () => { f.service = on ? "" : s.id; store.attemptsMore = false; render(); },
    }, icon(attemptIcon(s.id, s.group), 14), s.name, ` · ${s.devices}`,
      s.unmanaged_allowed ? h("span", { class: "attempt-chip-warn",
        title: "devices Warden doesn't manage, where it got through" },
        ` ${s.unmanaged_allowed} unmanaged`) : null));
  }
  return box;
}

function deviceBadge(x) {
  if (x.managed === null || x.managed === undefined) return h("span", { class: "badge badge-muted",
    title: "AdGuard's client list couldn't be read, so whether Warden manages this isn't known right now" },
    "not known");
  if (x.managed) return h("span", { class: "badge badge-muted", title:
    `Warden manages this device (AdGuard client "${x.adguard_client}")` }, x.group);
  if (x.adguard_client) return h("span", { class: "badge badge-muted", title:
    `AdGuard knows it as "${x.adguard_client}", but no Warden group claims it` }, "not managed");
  return h("span", { class: "badge badge-warn", title:
    "No AdGuard client of its own — nothing Warden switches applies to it" }, "unknown device");
}

function deviceLabel(x) {
  return x.name || x.client;
}

function attemptMeta(x) {
  const meta = [x.client];
  if (x.name) meta.push(x.name_source === "client" ? "AdGuard client" : `name from ${x.name_source}`);
  if (x.looks_like) meta.push(`looks like ${x.looks_like}`);
  if (x.top_domains && x.top_domains.length) meta.push(x.top_domains.join(", "));
  return meta.join("  ·  ");
}

function attemptRow(x, r) {
  const counts = h("div", { class: "attempt-counts" });
  if (x.allowed) counts.append(h("span", { class: "badge badge-warn",
    title: x.restricted ? `${x.restricted} of them answered with the safe-search version` : "" },
    `${x.allowed} got through`));
  if (x.blocked) counts.append(h("span", { class: "badge badge-ok" }, `${x.blocked} blocked`));
  if (x.tracker) counts.append(h("span", { class: "attempt-tracker", title:
    "Dropped by an ad/tracker blocklist — that is the service's telemetry going nowhere, " +
    "not the service itself being blocked" }, `${x.tracker} tracker`));
  return h("div", { class: "attempt-row" + (x.allowed && x.managed === false ? " is-open" : "") },
    h("div", { class: "attempt-svc" },
      h("span", { class: "svc-ico" }, icon(attemptIcon(x.service, null))),
      h("span", {}, x.service_name)),
    h("div", { class: "attempt-dev" },
      h("div", { class: "device-name" }, deviceLabel(x), deviceBadge(x)),
      h("div", { class: "device-meta", title: attemptMeta(x) }, attemptMeta(x))),
    counts,
    attemptStrip(x, r),
    h("span", { class: "attempt-when",
      title: `first ${fmtDateTime(x.first_seen)} · last ${fmtDateTime(x.last_seen)} · ` +
             `${x.hours_active} hour${x.hours_active === 1 ? "" : "s"} with lookups` },
      timeAgo(x.last_seen)));
}

/** When: one cell per slot the server bucketed into — UTC hours for 24h, the house's
 *  local dates for longer windows. Built from `r.slots` rather than by stepping the
 *  browser's clock, which loses today's cell across the October clock change and when
 *  the browser is in another timezone. Amber if anything got through, green if it was
 *  all blocked; tracker-only hours never arrive. */
function attemptStrip(x, r) {
  const strip = h("div", { class: "attempt-strip", "aria-hidden": "true" });
  const byKey = new Map((x.timeline || []).map(([k, a, b]) => [k, [a, b]]));
  const label = (k) => {
    if (r.timeline_unit !== "day") return fmtTime(k);
    const [y, m, d] = k.split("-").map(Number);
    return new Date(y, m - 1, d).toLocaleDateString(undefined,
      { weekday: "short", day: "numeric", month: "short" });
  };
  for (const k of (r.slots || [])) {
    const v = byKey.get(k);
    const cls = !v ? "" : v[0] ? " is-through" : v[1] ? " is-blocked" : "";
    strip.append(h("span", { class: "attempt-cell" + cls,
      title: v ? `${label(k)}: ${v[0]} got through, ${v[1]} blocked` : label(k) }));
  }
  return strip;
}

/** AdGuard's statistics span, in words: "today" for its default 24 hours. */
function statsSpan(r) {
  const hrs = r.stats_hours || 24;
  return hrs === 24 ? "today" : hrs % 24 === 0 ? `in ${hrs / 24} days` : `in ${hrs}h`;
}

/** Every address that asked AdGuard anything, and the ones on the network that didn't. */
function attemptDevices(r) {
  const out = [];
  const devices = r.devices || [];
  out.push(h("div", { class: "section-head section-head-sub" },
    h("h3", {}, "Every device that asked AdGuard"),
    h("span", { class: "hint" }, r.stats_available
      ? `lookups ${statsSpan(r)} are AdGuard's own count; 'looks like' is from what each one looks up`
      : "from Warden's own count — AdGuard's statistics weren't available")));
  if (!devices.length) out.push(h("p", { class: "empty" }, "No devices seen yet."));
  else {
    const list = h("div", { class: "attempt-list" });
    for (const d of devices) list.append(attemptDeviceRow(d, r));
    out.push(list);
  }
  const silent = r.silent || [];
  if (silent.length) {
    const span = (r.stats_hours || 24) === 24 ? "all day" : statsSpan(r).replace("in ", "for ");
    out.push(h("div", { class: "section-head section-head-sub" },
      h("h3", {}, `On the network, but silent ${span}`),
      h("span", { class: "hint" },
        "AdGuard knows these addresses yet they made no lookups — switched off, asleep, " +
        "or using a DNS server of their own (Chromecasts and Google TVs are known to)")));
    const list = h("div", { class: "attempt-list" });
    for (const d of silent)
      list.append(h("div", { class: "attempt-devrow" },
        h("div", { class: "attempt-dev" },
          h("div", { class: "device-name" }, deviceLabel(d), deviceBadge(d)),
          h("div", { class: "device-meta" }, [d.client,
            d.name ? (d.name_source === "client" ? "AdGuard client" : `name from ${d.name_source}`)
                   : "no name (ARP)",
            d.looks_like ? `looks like ${d.looks_like}` : null,
            d.last_seen ? `last lookup ${fmtDateTime(d.last_seen)}` : null,
          ].filter(Boolean).join("  ·  "))),
        h("span", { class: "attempt-when" }, "silent")));
    out.push(list);
  }
  return out;
}

function attemptDeviceRow(d, r) {
  const svcName = (id) => ((r.services || []).find((s) => s.id === id) || {}).name || id;
  const tags = h("div", { class: "attempt-counts" });
  if (d.encrypted_dns) tags.append(h("span", { class: "badge badge-danger", title:
    "It looked up a public encrypted-DNS resolver (dns.google and the like) — the first step " +
    "of sending its lookups somewhere AdGuard never sees. Close port 853 and those resolvers " +
    "on the firewall." }, `tries its own DNS ×${d.encrypted_dns}`));
  for (const s of d.services || [])
    tags.append(h("span", { class: "chip chip-quiet attempt-mini" }, svcName(s)));
  const meta = [d.client,
    d.name ? (d.name_source === "client" ? "AdGuard client" : `name from ${d.name_source}`) : null,
    d.looks_like ? `looks like ${d.looks_like}` : null,
    d.last_seen ? `last lookup ${timeAgo(d.last_seen)}` : null,
  ].filter(Boolean).join("  ·  ");
  return h("div", { class: "attempt-devrow" },
    h("div", { class: "attempt-dev" },
      h("div", { class: "device-name" }, deviceLabel(d), deviceBadge(d)),
      h("div", { class: "device-meta", title: Object.entries(d.hints || {})
        .map(([k, n]) => `${k} ×${n}`).join(", ") }, meta)),
    tags,
    h("span", { class: "attempt-when", title: `${d.lookups_seen} lookups counted by Warden` },
      d.lookups_24h != null ? `${d.lookups_24h.toLocaleString()} ${statsSpan(r)}` : `${d.lookups_seen}`));
}

// -- Activity ----------------------------------------------------------------
function renderActivity() {
  const wrap = h("div", {});
  const llmCount = store.audit.filter(isLlmRow).length;
  wrap.append(h("div", { class: "section-head" },
    h("h2", {}, "Activity"),
    h("span", { class: "hint" }, "live audit feed"),
    // Every model call lands in this feed. They are the noisiest lines in it, so they
    // can be hidden — but they are on by default: seeing what Warden asked the model,
    // and what it answered, is the point of recording them.
    h("label", { class: "audit-filter", title:
        "Show the model calls Warden made — open one to read the exact prompt and reply" },
      h("input", {
        type: "checkbox", checked: store.showLlm, "data-ro": "",
        onchange: (e) => { store.showLlm = e.target.checked; render(); },
      }),
      ` LLM calls${llmCount ? ` (${llmCount})` : ""}`)));
  const rows = store.audit.filter((e) => store.showLlm || !isLlmRow(e));
  const list = h("div", { class: "audit-list", id: "auditList" });
  if (!rows.length) list.append(h("p", { class: "empty" }, "No activity recorded yet."));
  for (const e of rows) list.append(auditRow(e));
  wrap.append(list);
  return wrap;
}
const isLlmRow = (e) => e.action === "llm_call";
function auditRow(e) {
  const actorKind = (e.actor || "").split(":")[0];
  const badgeCls = actorKind === "rule" ? "badge-accent"
    : actorKind === "source" ? "badge-warn"
    : actorKind === "user" ? "badge-ok" : "badge-muted";
  // a whole-house protection kill must jump out of the feed, not blend in
  const protOff = e.action === "set_protection" && /^DISABLED/.test(e.detail || "");
  // Anything the model was asked keeps its transcript; the row carries the id of it.
  // The row always says a model was called; reading the exchange itself needs an
  // account (the server refuses /api/llm/<id> to a viewer), so don't dangle the button.
  const llmId = canControl() ? /^llm:(\d+)$/.exec(e.ref || "") : null;
  return h("div", { class: "audit-row" + (e.ok ? "" : " err") + (protOff ? " prot-off" : "")
                    + (isLlmRow(e) ? " is-llm" : "") },
    h("span", { class: "audit-time" }, fmtTime(e.at)),
    h("span", { class: "audit-actor" }, h("span", { class: "badge " + badgeCls }, e.actor || "system")),
    h("span", { class: "audit-action" },
      h("b", {}, e.action || "—"), " ",
      e.target ? h("span", { class: "a-target" }, e.target) : null,
      e.detail ? h("span", { class: "a-target" }, " — " + e.detail) : null),
    llmId
      ? h("button", {
          class: "btn btn-sm btn-ghost audit-llm-btn", type: "button",
          title: "Show exactly what was sent to the model, and exactly what came back",
          onclick: () => openLlmCall(Number(llmId[1])),
        }, "prompt ⤢")
      : h("span", { class: "audit-llm-slot" }),
    h("span", { class: "audit-ok " + (e.ok ? "y" : "n") }, e.ok ? "✓" : "✕"),
  );
}

/* ── the transcript popout ───────────────────────────────────────────────── */

/** Open one LLM exchange in full: system prompt, message sent, reply received.
 *  Fetched on demand — the feed carries only the id, never the text. */
async function openLlmCall(id) {
  const wrap = h("div", { class: "llm-overlay" });
  const body = h("div", { class: "llm-body" }, h("p", { class: "empty" }, "Loading…"));
  const close = () => {
    document.removeEventListener("keydown", onKey);
    wrap.remove();
    store.llmOpen = null;
  };
  const onKey = (ev) => { if (ev.key === "Escape") close(); };
  const card = h("div", { class: "llm-card", role: "dialog", "aria-modal": "true",
                          "aria-label": "LLM call" },
    h("div", { class: "llm-head" },
      h("h3", { class: "llm-title" }, `LLM call #${id}`),
      h("button", { class: "btn btn-sm", type: "button", onclick: close }, "Close")),
    body);
  wrap.append(card);
  wrap.addEventListener("click", (ev) => { if (ev.target === wrap) close(); });
  document.addEventListener("keydown", onKey);
  document.body.append(wrap);
  store.llmOpen = id;

  try {
    const c = await API.get(`/llm/${id}`);
    const meta = [
      c.purpose, c.model, c.backend,
      (c.input_tokens != null || c.output_tokens != null)
        ? `${c.input_tokens || 0} in / ${c.output_tokens || 0} out` : null,
      c.ms ? `${(c.ms / 1000).toFixed(1)}s` : null,
      fmtDateTime(c.at),
    ].filter(Boolean).join("  ·  ");
    // replaceChildren has no opinion about null — it stringifies it — so build the
    // list first and drop the sections this call doesn't have.
    body.replaceChildren(...[
      h("div", { class: "llm-meta" }, meta),
      c.error ? h("div", { class: "llm-error" }, c.error) : null,
      c.system ? llmSection("System prompt", c.system) : null,
      llmSection("Sent", c.prompt),
      llmSection(c.ok ? "Received" : "Received (before it failed)", c.response),
    ].filter(Boolean));
  } catch (err) {
    body.replaceChildren(h("p", { class: "empty" },
      "Couldn't load it: " + err.message
      + " — the log keeps the most recent few hundred calls."));
  }
}

function llmSection(title, text) {
  const value = text || "";
  const pre = h("pre", { class: "llm-pre" }, value || "(empty)");
  const copy = h("button", {
    class: "btn btn-sm btn-ghost", type: "button",
    onclick: async () => {
      try {
        await navigator.clipboard.writeText(value);
        copy.textContent = "copied";
        setTimeout(() => { copy.textContent = "copy"; }, 1200);
      } catch { toast("Couldn't copy — select the text instead", "error"); }
    },
  }, "copy");
  return h("div", { class: "llm-section" },
    h("div", { class: "llm-section-head" },
      h("span", { class: "llm-section-title" }, title),
      h("span", { class: "hint" }, `${value.length} chars`), copy),
    pre);
}

// -- About / Settings --------------------------------------------------------
function renderAbout() {
  const ag = (store.status) || (store.snapshot && store.snapshot.adguard) || {};
  const cfg = store.config || {};
  // Rule-compiler backend, resolved server-side (API key / Claude CLI / parser).
  const comp = cfg.compiler || {};
  const backendLabel = {
    "anthropic-api": `Anthropic API · ${comp.model || "?"}`,
    "claude-cli": `Claude Code CLI · ${comp.model || "?"} (no API key)`,
    "builtin-parser": "built-in deterministic parser (no API key or CLI needed)",
  }[comp.backend] || "built-in deterministic parser";
  const au = cfg.auth || {};
  const wrap = h("div", {});

  wrap.append(h("div", { class: "section-head" }, h("h2", {}, "Settings & About")));

  wrap.append(h("div", { class: "card" },
    h("div", { class: "card-body", style: "padding-top:16px" },
      h("dl", { class: "about-grid" },
        h("dt", {}, "AdGuard URL"),   h("dd", {}, ag.url || "—"),
        h("dt", {}, "AdGuard mode"),  h("dd", {}, `${ag.mode || "?"}${ag.reachable ? " · reachable" : " · unreachable"}${ag.version ? " · v" + ag.version : ""}`),
        h("dt", {}, "Protection"),    h("dd", {}, ag.protection_enabled === false ? "off" : "on"),
        h("dt", {}, "Rule compiler"), h("dd", {}, backendLabel),
        h("dt", {}, "Live link"),     h("dd", {}, store.connected ? "WebSocket connected" : "polling /api/state (WS down)"),
        h("dt", {}, "Who can change things"), h("dd", {}, !au.enabled
          ? h("span", { style: "color:var(--warn)" },
              "anyone on this network — no accounts configured")
          : `${au.accounts} account${au.accounts === 1 ? "" : "s"}; `
            + (au.public_view ? "anyone may see the status" : "sign-in needed even to look")),
        h("dt", {}, "Session"),       h("dd", {}, !au.enabled ? "open access"
          : au.user
            ? [`signed in as ${au.user} · `,
               h("a", { href: "/logout", style: "color:var(--danger,#ff6b6b);font-weight:600;text-decoration:none" }, "Sign out")]
            : [ "read-only · ",
               h("a", { href: signInHref(), style: "color:var(--accent);font-weight:600;text-decoration:none" }, "Sign in")]),
      ),
      h("p", { style: "margin-top:16px;color:var(--text-muted);font-size:13px" },
        "Warden gives a web UI over AdGuard Home, runs a plain-English rules engine, " +
        "and ingests signals from pluggable website scrapers. All secrets " +
        "(AdGuard credentials, source logins, Anthropic key) live in ",
        h("code", {}, ".env"), " on the server and are never sent to the browser."),
    ),
  ));

  // quick reference of configured sources + subjects, if the summary carries them
  if (Array.isArray(cfg.subjects) && cfg.subjects.length) {
    wrap.append(h("div", { class: "card", style: "margin-top:16px" },
      h("div", { class: "card-head" }, h("div", { class: "card-title" }, "People")),
      h("div", { class: "card-body" },
        h("div", { class: "clients-row", style: "margin-top:8px" },
          ...cfg.subjects.map((s) => h("span", { class: "chip" }, (s.name || s.id) + (s.id ? ` · ${s.id}` : "")))))));
  }
  return wrap;
}

/* ── Numbers: handwriting practice ──────────────────────────────────────────
 * Luke writes 2, 3, 5 and 7 back to front. This page reads him a number in words, he
 * draws the digits with the mouse, and the server says which ones came out the right
 * way round.
 *
 * The page judges nothing. Strokes go to /api/practice/attempt and a verdict comes
 * back, so what he is told and what the day's tally counts can never disagree — and
 * the tally is the thing that will unlock streaming. The guide it animates after a
 * miss is the server's own glyph, for the same reason.
 *
 * Every control here is marked data-ro: this is the one page meant to be used by
 * someone with no Warden account, and it is the only page whose buttons a signed-out
 * visitor keeps. */

const PAD_INK = 9;                      // stroke width in box pixels
const PAD_MAX = { w: 132, h: 176 };     // a box at full size

function padState() {
  if (!store.practice) {
    store.practice = { task: null, boxes: [], result: null, checking: false,
                       stats: null, startedAt: 0, advance: 0 };
  }
  return store.practice;
}

/** Box size that fits `n` of them across the viewport, capped at PAD_MAX.
 *
 *  The gaps and the card's own padding are subtracted exactly rather than guessed at:
 *  a five-digit number is five boxes plus four gaps, and on a phone the difference
 *  between approximately and exactly is the last box falling off the row. */
function padSize(n) {
  const narrow = window.innerWidth < 560;
  const gap = narrow ? 8 : 12;                  // must match .pad-row's gap
  const room = Math.max(200, Math.min(window.innerWidth, 900) - (narrow ? 24 : 44));
  const w = Math.max(48, Math.min(PAD_MAX.w, Math.floor((room - gap * (n - 1)) / n)));
  return { w, h: Math.round(w * PAD_MAX.h / PAD_MAX.w) };
}

async function loadPractice(fresh) {
  const P = padState();
  try {
    const stats = await API.get("/practice/stats");
    P.stats = stats.today;
    P.secondOpinion = stats.second_opinion;
  } catch { /* the tally is decoration; never block writing on it */ }
  await Promise.all([loadToday(), canControl() ? loadHandwriting() : null]);
  if (fresh || !P.task) await newTask();
}

async function loadToday() {
  try { padState().today = await API.get("/practice/today"); } catch { /* decoration */ }
}

/** The scanned pages, for a parent. A 401 here just means "not a parent". */
async function loadHandwriting() {
  try { store.handwriting = await API.get("/handwriting/pages"); }
  catch { store.handwriting = null; }
}

/* A signal that moves one of the day's three refreshes the strip — patched in place,
 * never a full render, because a full render rebuilds the drawing boxes and an hourly
 * Atom poll must not land in the middle of a stroke. */
let todayRefresh = 0;
function refreshTodaySoon(key) {
  if (store.view !== "numbers") return;
  clearTimeout(todayRefresh);
  todayRefresh = setTimeout(async () => {
    await loadToday();
    paintToday();
    if (key.startsWith("handwriting.") && canControl()) {
      await loadHandwriting();
      const a = $("#hw-admin-mount");
      if (a) a.replaceChildren(handwritingAdmin() || "");
    }
  }, 400);
}

async function newTask() {
  const P = padState();
  P.result = null;
  P.checking = false;
  clearTimeout(P.advance);
  try {
    P.task = await API.get("/practice/next");
    P.boxes = Array.from({ length: P.task.boxes }, () => ({ strokes: [] }));
    P.startedAt = Date.now();
  } catch (e) {
    toast(`Could not get a number: ${e.message}`, "error");
  }
}

/* ── the view ───────────────────────────────────────────────────────────── */
function renderNumbers() {
  const P = padState();
  const wrap = h("div", {});
  wrap.append(h("div", { class: "section-head" },
    h("h2", {}, "Numbers and writing"),
    P.stats ? scoreStrip(P.stats) : null));
  wrap.append(h("div", { id: "today-mount" }, todayStrip(P.today)));

  if (!P.task) { wrap.append(loading()); return wrap; }

  const size = padSize(P.task.boxes);
  const res = P.result;
  const card = h("div", { class: "card pad-card" });

  // "You wrote" only once it is actually marked — during a nudge he is still writing
  // it, and telling him he has finished is both wrong and discouraging.
  const done = res && res.mode !== "nudge";
  card.append(h("div", { class: "pad-prompt" },
    h("div", { class: "pad-ask" }, done ? "You wrote" : "Write this number"),
    h("div", { class: "pad-words" }, P.task.words)));

  // One canvas per digit. Strokes live in the store, so a re-render repaints what
  // was drawn instead of wiping it.
  const row = h("div", { class: "pad-row" });
  const marks = (res && res.mode !== "nudge" && res.digits) || null;
  P.boxes.forEach((box, i) => row.append(digitBox(i, box, size, marks && marks[i])));
  card.append(row);

  // A nudge is NOT a result as far as the boxes are concerned: they stay unmarked
  // and still drawable, because the whole point is that he goes back and fixes one.
  if (!res || res.mode === "nudge") {
    if (res) card.append(nudgePanel(res));
    card.append(h("div", { class: "pad-actions" },
      h("button", {
        class: "btn btn-primary btn-lg", "data-ro": "", disabled: P.checking,
        onclick: checkNumber,
      }, P.checking ? "Checking…" : (res ? "Check it again" : "Check it")),
      h("button", {
        class: "btn btn-ghost", "data-ro": "", disabled: P.checking,
        onclick: () => { P.boxes.forEach((b) => (b.strokes = [])); render(); },
      }, "Rub it all out")));
  } else {
    card.append(verdictPanel(res));
  }
  wrap.append(card);

  if (P.secondOpinion && !P.secondOpinion.available) {
    wrap.append(h("p", { class: "pad-note" },
      "Checking shapes on this machine only — ", P.secondOpinion.why,
      ". Warden will still spot a back-to-front digit; it just has no second opinion " +
      "to check itself against."));
  }
  if (canControl()) wrap.append(h("div", { id: "hw-admin-mount" }, handwritingAdmin()));
  return wrap;
}

/* ── today's three ──────────────────────────────────────────────────────────
 * Atom, the numbers and the handwriting page: screens wait for all three. The
 * scanned page is the one that most needs saying out loud — a scanner gives no
 * answer, so without this he scans a page with no date on it and simply finds that
 * nothing happens. The strip is a guide; whether screens come on is the rule's call. */
function todayStrip(t) {
  if (!t) return null;
  const a = t.atom || {}, n = t.numbers || {}, w = t.handwriting;
  const items = [
    todayItem("Atom", a.done == null ? "no news from Atom yet"
      : `${a.completed ?? 0} of ${a.due ?? 0} islands today`, a.done),
    todayItem("Numbers", `${n.right ?? 0} of ${n.target ?? 10} right`, n.done),
  ];
  // The page is every other day (handwriting.every_days): "up to date" is a page today,
  // or a day off because yesterday's counted. Saying when the next one is due is what
  // makes a day off feel earned rather than forgotten.
  const wOk = w ? (w.up_to_date ?? w.done) : true;
  if (w) {
    const next = w.every_days > 1 && w.next_due ? ` — next one ${dayWord(w.next_due)}` : "";
    const text = w.done ? `page done${next}`
      : wOk ? `not needed today${next}`
      : !w.set_up ? "the scanner isn't set up yet"
      : (w.problem || "not scanned yet");
    items.push(todayItem("Writing page", text, wOk, !wOk && w.pages > 0));
  }
  const all = a.done && n.done && wOk;
  const box = h("div", { class: "today" + (all ? " is-done" : "") },
    h("div", { class: "today-strip" }, items));
  if (all) box.append(h("div", { class: "today-all" }, "All three done!"));
  if (w && w.done && w.answer_mark) box.append(answerLine(w));
  if (w && w.passage && !w.done) {
    box.append(h("div", { class: "today-passage" },
      h("div", { class: "today-passage-lbl" }, (w.due ?? true)
        ? "Today's writing — copy this out, with the date at the top"
        : "Not needed today — but copy it now and your next one moves along a day"),
      h("div", { class: "today-passage-text" }, w.passage),
      w.question ? h("div", { class: "today-question" },
        h("div", { class: "today-passage-lbl" },
          "Then answer this underneath — start with \u201cAnswer:\u201d"),
        h("div", { class: "today-question-text" }, w.question)) : null));
  }
  const chk = checkPanel(t.check);
  if (chk) box.append(chk);
  return box;
}

/** How his answer to the passage's question was marked — once his page is in. The
 *  answer it wanted is only ever sent after that, so it can't be copied from here. */
function answerLine(w) {
  const m = w.answer_mark;
  const text = m === "right" ? "And you got the question right!"
    : m === "not_right" ? `The question wanted: \u201c${w.answer || "?"}\u201d. Have a look back at the passage.`
    : "No answer to the question spotted \u2014 write it under your copy, starting \u201cAnswer:\u201d."
      + (w.answer ? ` (It was \u201c${w.answer}\u201d.)` : "");
  return h("div", { class: "today-answer" + (m === "right" ? " is-right" : "") }, text);
}

/* ── "check now" ────────────────────────────────────────────────────────────
 * He has finished something and doesn't want to wait for the hourly look. The
 * server re-reads Atom and the scanner folder, then wakes only the rules waiting on
 * his work — the button is offered only while one is (checknow.py). What it says
 * back is the rule's own answer. */
function checkPanel(c) {
  if (!c) return null;
  const P = padState();
  // an answer is about that moment: after a few minutes it is old news, not an answer
  const res = P.checkResult && Date.now() - (P.checkAt || 0) < CHECK_SHOWN_MS ? P.checkResult : null;
  const box = h("div", { class: "today-check" });
  if (c.available || P.checking) {
    box.append(h("button", {
      class: "btn btn-primary", "data-ro": "", disabled: !!P.checking, onclick: checkNow,
    }, P.checking ? "Looking at Atom, your numbers and your page\u2026"
                  : "I've done my work \u2014 check now"));
  }
  if (res) box.append(checkAnswer(res));
  else if (!c.available && c.next_look && isToday(c.next_look)) {
    box.append(h("div", { class: "today-check-note" },
      `Warden looks next at ${fmtTime(c.next_look)}.`));
  }
  return box.childNodes.length ? box : null;
}

const CHECK_SHOWN_MS = 5 * 60e3;

function isToday(iso) {
  const d = new Date(iso);
  return !isNaN(d) && d.toDateString() === new Date().toDateString();
}

function checkAnswer(res) {
  const lines = [];
  if (res.error) lines.push(h("div", { class: "today-check-line is-trouble" }, res.error));
  else if (!(res.rules || []).length) {
    lines.push(h("div", { class: "today-check-line" },
      "Nothing is waiting on your work just now"
      + (res.next_look && isToday(res.next_look)
        ? ` \u2014 Warden looks next at ${fmtTime(res.next_look)}.` : ".")));
  }
  const many = (res.rules || []).length > 1;
  for (const r of res.rules || []) {
    const head = r.answer === true
      ? (r.applied ? "All done \u2014 screens are coming on!"
                   : "All done \u2014 your screens are already on.")
      : r.answer === false ? "Not yet."
      : "Warden couldn't tell just now"
        + (r.next_look ? ` \u2014 it'll look again at ${fmtTime(r.next_look)}.` : ".");
    lines.push(h("div", { class: "today-check-line" + (r.answer === true ? " is-done" : "") },
      many ? h("span", { class: "today-check-rule" }, r.name + ": ") : null,
      h("strong", {}, head),
      r.answer !== true && r.explanation ? " " + r.explanation : ""));
  }
  if (res.repeat) {
    lines.push(h("div", { class: "today-check-note" },
      `That was ${timeAgo(res.at)} \u2014 you can ask again in `
      + (res.cooldown_left >= 60 ? `${Math.ceil(res.cooldown_left / 60)} min.`
                                 : `${res.cooldown_left}s.`)));
  }
  return h("div", { class: "today-check-answer" }, lines);
}

async function checkNow() {
  const P = padState();
  if (P.checking) return;
  P.checking = true;
  P.checkResult = null;
  paintToday();
  try {
    P.checkResult = await API.post("/practice/check-now");
  } catch (e) {
    P.checkResult = { error: `Couldn't check just now: ${e.message}` };
  } finally {
    P.checking = false;
    P.checkAt = Date.now();
    await loadToday();
    paintToday();
  }
}

/** Repaint just the strip — never a full render, which would wipe a half-drawn number. */
function paintToday() {
  const m = $("#today-mount");
  if (m) m.replaceChildren(todayStrip(padState().today) || "");
}

/** "today" / "tomorrow" / "Wednesday" for a local ISO date. */
function dayWord(iso) {
  const d = new Date(iso + "T12:00:00");
  const t = new Date(); t.setHours(12, 0, 0, 0);
  const diff = Math.round((d - t) / 86400000);
  if (diff === 0) return "today";
  if (diff === 1) return "tomorrow";
  return d.toLocaleDateString([], { weekday: "long" });
}

function todayItem(label, text, done, trouble) {
  return h("div", { class: "today-item" + (done ? " is-done" : trouble ? " is-trouble" : "") },
    h("span", { class: "today-mark", "aria-hidden": "true" }, done ? "\u2713" : trouble ? "!" : "\u00b7"),
    h("span", { class: "today-text" },
      h("span", { class: "today-lbl" }, label),
      h("span", { class: "today-val" }, text)));
}

/* ── the scanned pages, for a parent ────────────────────────────────────────
 * What Warden read off each page and what it decided, with the say-so to overrule
 * it: a model reading a seven-year-old's hand will sometimes miss a date that is
 * plainly there. Parents only — the server refuses everyone else these routes. */
const HW_STATUS = {
  accepted: ["Counted", "badge-ok"], needs_review: ["Needs you", "badge-warn"],
  reading: ["Reading\u2026", "badge-accent"], rejected: ["Rejected", "badge-danger"],
  duplicate: ["Same file again", "badge-muted"],
};

function handwritingAdmin() {
  const H = store.handwriting;
  if (!H) return null;
  const st = H.status || {};
  const lp = st.last_poll || {};
  const bits = [];
  if (!st.inbox) bits.push("no scanner folder set up (handwriting.inbox in config/warden.yaml)");
  else {
    bits.push(`watching ${st.inbox}`);
    if (st.inbox_error) bits.push(`can't open it: ${st.inbox_error}`);
    else if (lp.ok === false) bits.push(`can't read it: ${lp.error}`);
    else if (lp.at) bits.push(`looked ${timeAgo(lp.at)}`);
  }
  if (st.reader && !st.reader.available) bits.push(`can't read pages: ${st.reader.why}`);
  const list = h("div", { class: "hw-list" });
  const pages = H.pages || [];
  const cur = hwPassage(H.passage);
  if (cur) list.append(cur);
  if (!pages.length) list.append(h("p", { class: "empty" }, "No pages scanned in the last fortnight."));
  for (const p of pages) list.append(hwPage(p));
  return h("div", {},
    h("div", { class: "section-head section-head-sub" },
      h("h3", {}, "Handwriting pages"),
      h("span", { class: "hint" }, bits.join(" \u00b7 "))),
    list);
}

/** The passage he is on — for a parent, so with its answer. */
function hwPassage(ps) {
  if (!ps || !ps.text) return null;
  const bits = [`Passage #${ps.number}`, `${ps.words ?? ps.text.split(/\s+/).length} words`];
  if (ps.target) bits.push(`asked for ${ps.target}`);
  bits.push(ps.by === "model" ? "written by the model" : "from the list");
  if (ps.title) bits.push(`\u201c${ps.title}\u201d`);
  return h("div", { class: "card hw-passage" },
    h("div", { class: "hw-facts" }, bits.join(" \u00b7 ")),
    ps.why ? h("div", { class: "hw-detail" }, `The model couldn't write this one: ${ps.why}`) : null,
    h("details", { class: "hw-text" },
      h("summary", {}, ps.question ? "The passage, and its question" : "The passage"),
      h("p", { class: "hw-detail" }, ps.text),
      ps.question ? h("p", { class: "hw-detail" }, h("strong", {}, "Q: "), ps.question) : null,
      ps.question ? h("p", { class: "hw-detail" }, h("strong", {}, "A: "), ps.answer || "",
        (ps.answer_words || []).length
          ? ` \u2014 marked right if it says any of: ${ps.answer_words.join(", ")}` : "") : null));
}

const HW_MARK = { right: "answer right", not_right: "answer not right", missing: "no answer" };

function hwPage(p) {
  const r = p.reading || {};
  const d = r.date || null;
  const [label, cls] = HW_STATUS[p.status] || ["Didn't count", "badge-danger"];
  const img = `/api/handwriting/pages/${p.id}/image`;
  const facts = [fmtDateTime(p.seen_at)];
  if (d) facts.push(`date \u201c${d.text || "?"}\u201d${d.line ? ` on line ${d.line}` : ""}`);
  if (p.words != null) facts.push(`${p.words} words`);
  if (p.legibility != null) facts.push(p.passage
    ? `${Math.round(p.legibility * 100)}% of the passage read back`
    : `legibility ${Math.round(p.legibility * 100)}%`);
  if (p.pages > 1) facts.push(`${p.pages} pages, first one read`);
  if (p.answer_mark) facts.push(HW_MARK[p.answer_mark] || p.answer_mark);
  if ((p.decided_by || "").startsWith("user:")) facts.push(`decided by ${p.decided_by.slice(5)}`);
  const q = (p.task || {}).question;
  const acts = [];
  if (p.status !== "duplicate") {
    if (p.status !== "accepted")
      acts.push(h("button", { class: "btn btn-sm btn-good", onclick: () => hwDecide(p.id, "accept") }, "Count it"));
    if (p.status !== "rejected")
      acts.push(h("button", { class: "btn btn-sm btn-danger", onclick: () => hwDecide(p.id, "reject") }, "Doesn't count"));
    if (p.image)
      acts.push(h("button", { class: "btn btn-sm btn-ghost", onclick: () => hwDecide(p.id, "reread") }, "Read again"));
  }
  return h("div", { class: "card hw-page" },
    p.image
      ? h("a", { class: "hw-thumb", href: img, target: "_blank", rel: "noopener" },
          h("img", { src: img, alt: `scanned page ${p.id}`, loading: "lazy" }))
      : h("div", { class: "hw-thumb hw-thumb-none" }, "no image"),
    h("div", { class: "hw-body" },
      h("div", { class: "hw-top" },
        h("span", { class: `badge ${cls}` }, label),
        h("span", { class: "hw-file" }, p.file)),
      p.problem ? h("div", { class: "hw-problem" }, p.problem) : null,
      p.detail ? h("div", { class: "hw-detail" }, p.detail) : null,
      h("div", { class: "hw-facts" }, facts.join(" \u00b7 ")),
      r.body ? h("details", { class: "hw-text" },
        h("summary", {}, "What Warden read"),
        h("pre", {}, r.body),
        p.passage ? h("p", { class: "hw-detail" }, "The passage: ", p.passage) : null,
        q ? h("p", { class: "hw-detail" }, "The question: ", q, " \u2014 he answered ",
          r.answer ? `\u201c${r.answer}\u201d` : "nothing Warden could find",
          p.task.answer ? ` (wanted \u201c${p.task.answer}\u201d)` : "") : null,
        r.notes ? h("p", { class: "hw-detail" }, r.notes) : null) : null,
      acts.length ? h("div", { class: "hw-actions" }, acts) : null));
}

async function hwDecide(id, what) {
  let body = {};
  if (what === "reject") {
    const note = prompt("Why doesn't this page count? Luke sees this.", "");
    if (note === null) return;
    body = { note };
  }
  try {
    await API.post(`/handwriting/pages/${id}/${what}`, body);
    toast(what === "accept" ? "Counted" : what === "reject" ? "Marked as not counting"
                            : "Read again", "ok");
  } catch (e) { toast(`Could not do that: ${e.message}`, "error"); }
  await Promise.all([loadHandwriting(), loadToday()]);
  if (store.view === "numbers") render();
}

/** Today's score, and the streak — the only nod to a game this page makes. */
function scoreStrip(s) {
  return h("div", { class: "pad-score" },
    h("span", { class: "pad-score-num" }, String(s.right)),
    h("span", { class: "pad-score-lbl" }, `right today`),
    s.tried ? h("span", { class: "pad-score-sep" }, "·") : null,
    s.tried ? h("span", { class: "pad-score-lbl" }, `${s.tried} tried`) : null,
    s.corrected ? h("span", { class: "pad-score-sep" }, "·") : null,
    s.corrected ? h("span", { class: "pad-score-lbl" },
      `${s.first_time} first time`) : null,
    s.streak > 1 ? h("span", { class: "pad-streak" }, `${s.streak} in a row`) : null);
}

/* ── one box ────────────────────────────────────────────────────────────── */
function digitBox(i, box, size, verdict) {
  const dpr = Math.min(3, window.devicePixelRatio || 1);
  const cv = h("canvas", {
    class: "pad-canvas", width: Math.round(size.w * dpr), height: Math.round(size.h * dpr),
    style: `width:${size.w}px;height:${size.h}px`,
    "aria-label": `box ${i + 1}`,
  });
  const ctx = cv.getContext("2d");
  ctx.scale(dpr, dpr);
  const paint = () => paintBox(ctx, box, size, verdict);
  paint();

  if (!verdict) wireDrawing(cv, box, size, paint);

  const cls = "pad-box" + (verdict ? (verdict.verdict === "pass" ? " is-ok" : " is-bad") : "");
  return h("div", { class: cls },
    cv,
    verdict
      ? h("div", { class: "pad-mark" },
          verdict.verdict === "pass" ? "✓" : "✗",
          // Name the reversal on the box itself. "Back to front" is the phrase he
          // needs to recognise, and a bare ✗ teaches him nothing about which of the
          // several ways of being wrong this one was.
          verdict.verdict === "backwards"
            ? h("span", { class: "pad-flip" }, "back to front") : null)
      : h("button", {
          class: "pad-rub", "data-ro": "", title: "Rub this one out",
          onclick: () => { box.strokes = []; paint(); },
        }, "⌫"));
}

/** Pointer drawing. Pointer events rather than mouse events so a tablet or a stylus
 *  works too, but the mouse is what this was built for. */
function wireDrawing(cv, box, size, paint) {
  let live = null;
  const at = (e) => {
    const r = cv.getBoundingClientRect();
    return [ (e.clientX - r.left) * size.w / r.width,
             (e.clientY - r.top)  * size.h / r.height ];
  };
  cv.addEventListener("pointerdown", (e) => {
    if (e.button !== undefined && e.button !== 0) return;
    e.preventDefault();
    cv.setPointerCapture(e.pointerId);
    live = [at(e)];
    box.strokes.push(live);
    paint();
  });
  cv.addEventListener("pointermove", (e) => {
    if (!live) return;
    e.preventDefault();
    const p = at(e);
    const last = live[live.length - 1];
    // Drop sub-pixel jitter: it triples the point count and tells the matcher nothing.
    if (Math.hypot(p[0] - last[0], p[1] - last[1]) < 1.2) return;
    live.push(p);
    paint();
  });
  const end = () => {
    if (!live) return;
    if (live.length < 2) box.strokes.pop();     // a click, not a stroke
    live = null;
    paint();
  };
  cv.addEventListener("pointerup", end);
  cv.addEventListener("pointercancel", end);
  cv.addEventListener("pointerleave", end);
}

function paintBox(ctx, box, size, verdict) {
  ctx.clearRect(0, 0, size.w, size.h);
  // School-exercise-book guides: a baseline and a dashed middle.
  ctx.save();
  ctx.strokeStyle = "rgba(154,163,184,.28)";
  ctx.lineWidth = 1;
  ctx.setLineDash([4, 5]);
  ctx.beginPath();
  ctx.moveTo(8, size.h / 2); ctx.lineTo(size.w - 8, size.h / 2);
  ctx.stroke();
  ctx.setLineDash([]);
  ctx.strokeStyle = "rgba(154,163,184,.45)";
  ctx.beginPath();
  ctx.moveTo(8, size.h - 14); ctx.lineTo(size.w - 8, size.h - 14);
  ctx.stroke();
  ctx.restore();

  ctx.strokeStyle = verdict
    ? (verdict.verdict === "pass" ? "#3ecf8e" : "#ff6b6b")
    : "#e7eaf2";
  ctx.lineWidth = PAD_INK;
  ctx.lineCap = "round";
  ctx.lineJoin = "round";
  for (const s of box.strokes) {
    if (!s.length) continue;
    ctx.beginPath();
    ctx.moveTo(s[0][0], s[0][1]);
    for (let i = 1; i < s.length; i++) ctx.lineTo(s[i][0], s[i][1]);
    if (s.length === 1) ctx.lineTo(s[0][0] + 0.1, s[0][1]);
    ctx.stroke();
  }
}

/** A black-on-white thumbnail of one box, for the vision check.
 *  Rendered fresh rather than lifted off the visible canvas: that one is light ink on
 *  a dark card with guide lines through it, which is not what a digit looks like. */
function boxPng(box, size) {
  if (!box.strokes.length) return "";
  const W = 96, H = 128;
  const off = document.createElement("canvas");
  off.width = W; off.height = H;
  const c = off.getContext("2d");
  c.fillStyle = "#ffffff"; c.fillRect(0, 0, W, H);
  c.strokeStyle = "#111111";
  c.lineWidth = Math.max(3, PAD_INK * (W / size.w));
  c.lineCap = "round"; c.lineJoin = "round";
  for (const s of box.strokes) {
    if (!s.length) continue;
    c.beginPath();
    c.moveTo(s[0][0] * W / size.w, s[0][1] * H / size.h);
    for (let i = 1; i < s.length; i++) c.lineTo(s[i][0] * W / size.w, s[i][1] * H / size.h);
    c.stroke();
  }
  return off.toDataURL("image/png");
}

/* ── checking ───────────────────────────────────────────────────────────── */
async function checkNumber() {
  const P = padState();
  if (P.checking || !P.task) return;
  if (!P.boxes.some((b) => b.strokes.length)) {
    toast("Draw the number first", "warn");
    return;
  }
  const size = padSize(P.task.boxes);
  P.checking = true;
  render();
  try {
    const res = await API.post("/practice/attempt", {
      task_id: P.task.task_id,
      ms: Math.min(600000, Date.now() - P.startedAt),
      boxes: P.boxes.map((b) => ({ strokes: b.strokes, png: boxPng(b, size) })),
    });
    P.result = res;
    P.stats = res.stats;
    // Got it: say so and move straight on — the reward is the next number, not a
    // dialog to dismiss. A number he went back and fixed gets a beat longer, because
    // working it out himself is the bit worth letting land.
    if (res.passed) P.advance = setTimeout(() => {
      if (store.view === "numbers") nextNumber();
    }, res.try > 1 ? 2400 : 1500);
  } catch (e) {
    if (String(e.message).includes("expired")) { await newTask(); toast("Here's a fresh number", "warn"); }
    else toast(`Could not check that: ${e.message}`, "error");
  } finally {
    P.checking = false;
    render();
  }
}

async function nextNumber() {
  await newTask();
  render();
}

/** "You've got one wrong." — the count, and nothing else.
 *
 *  Being told WHICH box is wrong is a different exercise from finding it, and finding
 *  it is the one he needs when nobody is checking. So on these numbers the server
 *  withholds the verdicts, the guides and the number itself; the page has nothing to
 *  leak even if it wanted to. The next check always tells him, so he cannot get stuck:
 *  pressing "Check it again" unchanged is itself the way out. */
function nudgePanel(res) {
  const n = res.wrong_count;
  const word = n === 1 ? "one" : n === 2 ? "two" : String(n);
  // If every miss is a reversal, say so. It tells him WHAT to look for without
  // telling him WHERE, which is the whole shape of this exercise.
  const allFlipped = (res.reversed_count || 0) === n;
  return h("div", { class: "pad-nudge" },
    h("div", { class: "pad-nudge-head" }, allFlipped
      ? (n === 1 ? "One of them is back to front" : `${word} of them are back to front`)
      : `You've got ${word} wrong`),
    h("div", { class: "pad-nudge-sub" },
      allFlipped
        ? (n === 1 ? "Which one is facing the wrong way?"
                   : "Which ones are facing the wrong way?")
        : (n === 1 ? "Have another look — which one is it?"
                   : "Have another look — which ones are they?")),
    h("div", { class: "pad-nudge-hint" },
      "Rub out the one you want to change and write it again."));
}

/** What came back: the headline, the coaching line per wrong digit, and the guide. */
function verdictPanel(res) {
  const wrong = res.digits.filter((d) => d.verdict !== "pass");
  const panel = h("div", { class: "pad-verdict " + (res.passed ? "is-ok" : "is-bad") });

  const flipped = wrong.filter((d) => d.verdict === "backwards");
  const allFlipped = wrong.length > 0 && flipped.length === wrong.length;
  panel.append(h("div", { class: "pad-headline" },
    res.passed
      ? (res.try > 1 ? `You found it! That's ${res.number}` : `Yes! That's ${res.number}`)
      : allFlipped
        ? (wrong.length === 1
            ? `That ${wrong[0].expect} is back to front`
            : "Those ones are back to front")
        : "Nearly — let's look at that one"));

  if (!res.passed) {
    // One guide per digit that went wrong, not per box: two backwards 3s in a number
    // is one thing to learn, shown once.
    const seen = new Set();
    for (const d of wrong) {
      if (seen.has(d.expect)) continue;
      seen.add(d.expect);
      panel.append(h("div", { class: "pad-fix" },
        guideCanvas(d.expect, res.guides[String(d.expect)]),
        h("div", { class: "pad-fix-text" },
          h("div", { class: "pad-fix-why" }, d.why),
          d.verdict === "backwards"
            ? h("div", { class: "pad-fix-hint" }, "Watch which way it faces.")
            : null)));
    }
  }

  panel.append(h("div", { class: "pad-actions" },
    h("button", { class: "btn btn-primary btn-lg", "data-ro": "", onclick: nextNumber },
      res.passed ? "Next number" : "Try another number")));
  panel.append(padAudit(res));
  return panel;
}

/** The working, per digit — collapsed, for whoever is asking "why did it say that?".
 *
 *  Both judges are shown side by side and neither is summarised away, because the one
 *  thing this page got badly wrong was invisible until the strokes were re-scored by
 *  hand: Claude was overruling the shape judge on a mirrored 7 and nothing in the
 *  record said so. `own` and `mirror` are the distances to the expected digit's glyph
 *  and to that glyph flipped; whichever is smaller is the way Warden thinks it faces. */
function padAudit(res) {
  const rows = res.digits.map((d) => {
    const s = d.shape || {};
    const c = d.claude;
    const saw = c && c.digit != null
      ? `${c.digit}${c.mirrored ? " reversed" : ""}${c.unclear ? " (unsure)" : ""}`
      : (d.claude_note || "not asked");
    const disagrees = c && c.digit != null
      && (c.digit !== d.expect || !!c.mirrored !== !!d.mirrored);
    return h("tr", { class: disagrees ? "pad-audit-split" : null },
      h("td", {}, String(d.expect)),
      h("td", { class: d.verdict === "pass" ? "is-ok" : "is-bad" }, d.verdict),
      h("td", {}, s.facing || "—"),
      h("td", {}, s.own_score != null ? s.own_score.toFixed(3) : "—"),
      h("td", {}, s.mirror_score != null ? s.mirror_score.toFixed(3) : "—"),
      h("td", {}, saw),
      h("td", {}, d.decided_by || "shape"));
  });
  return h("details", { class: "pad-audit" },
    h("summary", {}, `How that was judged · ${res.judged_by}`),
    h("table", { class: "pad-audit-table" },
      h("thead", {}, h("tr", {},
        ...["digit", "verdict", "faces", "own", "mirror", "claude saw", "decided by"]
          .map((t) => h("th", {}, t)))),
      h("tbody", {}, ...rows)),
    h("p", { class: "pad-audit-note" },
      "Which way round it faces is decided here, offline, from ",
      h("em", {}, "own"), " vs ", h("em", {}, "mirror"),
      " — the same drawing always gives the same answer. Claude is asked only which "
      + "digit it is; it cannot overturn the facing. A highlighted row is the two "
      + "disagreeing, which is worth knowing about and never silently resolved."));
}

/** The correct digit, drawn stroke by stroke on a loop, with a dot leading the way.
 *  It traces the server's own glyph — the same points the judge measures against. */
function guideCanvas(digit, strokes) {
  const W = 84, H = 112;
  const dpr = Math.min(3, window.devicePixelRatio || 1);
  const cv = h("canvas", {
    class: "pad-guide", width: W * dpr, height: H * dpr,
    style: `width:${W}px;height:${H}px`, "aria-label": `how to write ${digit}`,
  });
  const ctx = cv.getContext("2d");
  ctx.scale(dpr, dpr);
  if (!strokes || !strokes.length) return cv;

  // Glyph coordinates are a unit box with height 1; fit them with a margin.
  const pad = 10, sc = (H - pad * 2);
  const px = (p) => [pad + p[0] * sc + (W - pad * 2 - 0.62 * sc) / 2, pad + p[1] * sc];
  const flat = strokes.map((s) => s.map(px));
  const lens = flat.map((s) => s.reduce((a, p, i) => i ? a + Math.hypot(p[0] - s[i-1][0], p[1] - s[i-1][1]) : 0, 0));
  const total = lens.reduce((a, b) => a + b, 0) || 1;

  let t0 = 0;
  const frame = (ts) => {
    if (!cv.isConnected) return;                 // re-rendered away; let the loop die
    if (!t0) t0 = ts;
    const cycle = 2600, hold = 700;
    const p = Math.min(1, ((ts - t0) % (cycle + hold)) / cycle);
    ctx.clearRect(0, 0, W, H);
    // the finished shape, ghosted, so the destination is always visible
    ctx.strokeStyle = "rgba(154,163,184,.22)";
    ctx.lineWidth = 7; ctx.lineCap = "round"; ctx.lineJoin = "round";
    for (const s of flat) {
      ctx.beginPath(); ctx.moveTo(s[0][0], s[0][1]);
      for (let i = 1; i < s.length; i++) ctx.lineTo(s[i][0], s[i][1]);
      ctx.stroke();
    }
    // the moving nib
    let want = p * total, tip = null;
    ctx.strokeStyle = "#6d8cff";
    for (let si = 0; si < flat.length; si++) {
      const s = flat[si];
      if (want <= 0) break;
      ctx.beginPath(); ctx.moveTo(s[0][0], s[0][1]);
      let used = 0;
      for (let i = 1; i < s.length && used < want; i++) {
        const seg = Math.hypot(s[i][0] - s[i-1][0], s[i][1] - s[i-1][1]);
        if (used + seg <= want) { ctx.lineTo(s[i][0], s[i][1]); tip = s[i]; }
        else {
          const f = (want - used) / seg;
          tip = [s[i-1][0] + (s[i][0] - s[i-1][0]) * f, s[i-1][1] + (s[i][1] - s[i-1][1]) * f];
          ctx.lineTo(tip[0], tip[1]);
        }
        used += seg;
      }
      ctx.stroke();
      want -= lens[si];
    }
    if (tip) {
      ctx.fillStyle = "#8aa2ff";
      ctx.beginPath(); ctx.arc(tip[0], tip[1], 4.5, 0, 6.3); ctx.fill();
    }
    requestAnimationFrame(frame);
  };
  requestAnimationFrame(frame);
  return cv;
}

/* ── main render ────────────────────────────────────────────────────────── */
const VIEWS = {
  dashboard: renderDashboard,
  reminders: renderReminders,
  numbers: renderNumbers,
  devices: renderDevices,
  attempts: renderAttempts,
  rules: renderAutomations,
  sources: renderSources,
  activity: renderActivity,
  about: renderAbout,
};

function loading() { return h("p", { class: "loading" }, h("span", { class: "spin" }), " loading…"); }

function render() {
  // reflect active tab
  document.querySelectorAll(".tab").forEach((t) =>
    t.classList.toggle("is-active", t.dataset.view === store.view));
  const mount = $("#view");
  const build = VIEWS[store.view] || renderDashboard;
  // Every other view loses its controls when signed out and says so. Numbers does
  // not: it is built for someone who will never have an account, so the banner would
  // be telling the wrong person to go and sign in.
  const ro = authOn() && !canControl() && store.view !== "numbers"
            && (store.auth || {}).role !== "kid";
  mount.replaceChildren(...(ro ? [readOnlyBanner(), build()] : [build()]));
  applyReadOnly();
  updateChrome();
}

/* fetch the data a view needs, then re-render */
async function loadView(view) {
  try {
    if (view === "dashboard") {
      const st = await API.get("/state");
      if (st && st.holds !== undefined) store.holds = st.holds || {};
      if (st && st.unblocks !== undefined) store.unblocks = st.unblocks || {};
      store.snapshot = st;
      // separate call: each managed service is probed over SSH, so it's slower and
      // must not hold up the switches rendering
      API.get("/hosts/services")
        .then((hs) => { store.hostServices = hs || []; if (store.view === "dashboard") render(); })
        .catch(() => { store.hostServices = []; });
    }
    else if (view === "reminders") { store.reminders = await API.get("/reminders"); }
    else if (view === "numbers") { await loadPractice(); }
    else if (view === "rules") {
      const res = await API.get("/automations");
      store.automations = (res && res.automations) || [];
      store.autoMeta = res || null;
      // the pickers' vocabulary carries each fact's live value, so it is refetched
      // with the view rather than cached for the session
      try { store.autoCatalog = await API.get("/automations/catalog"); } catch {}
    }
    else if (view === "sources") {
      const [srcs, sigs] = await Promise.all([API.get("/sources"), API.get("/signals")]);
      store.sources = srcs || []; upsertSignals(sigs || []);
      await loadTargets();
    }
    else if (view === "devices") {
      store.devicesPage = await API.get("/devices");
    }
    else if (view === "attempts") { await loadAttempts(); }
    else if (view === "activity") { store.audit = await API.get("/audit?limit=100") || []; }
    else if (view === "about") { store.status = await API.get("/status"); }
    render();
  } catch (e) { toast(`Could not load ${view}: ${e.message}`, "error"); }
}

function setView(view) {
  if (!VIEWS[view]) view = "dashboard";
  store.view = view;
  render();          // paint immediately from cached store (may be partial)
  loadView(view);    // then refresh and re-render
}

/* ── 7. boot ────────────────────────────────────────────────────────────── */
function wireTabs() {
  $("#tabs").addEventListener("click", (e) => {
    const btn = e.target.closest(".tab");
    if (btn && btn.dataset.view) setView(btn.dataset.view);
  });
}

async function boot() {
  wireTabs();
  // config carries the signal vocabulary + subjects the UI renders dynamically,
  // and says whether this browser may change any of it
  try {
    store.config = await API.get("/config");
    store.auth = (store.config && store.config.auth) || null;
  } catch {}
  live.connect();               // pushes an initial state + signals snapshot
  setView("dashboard");
}

if (document.readyState === "loading")
  document.addEventListener("DOMContentLoaded", boot);
else boot();

})();
