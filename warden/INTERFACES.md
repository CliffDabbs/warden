# Warden — interface reference

What Warden exposes and what it expects: the HTTP and WebSocket surface, the compiled-rule
AST, the source-adapter contract, the AdGuard and host-control drivers, every configuration
key and every environment variable, and what is on disk.

This is a **reference** — look things up in it. For what Warden is and why it is shaped this
way, read [README.md](README.md); for running it, [USER-GUIDE.md](USER-GUIDE.md).

> The document that used to live here was a *build brief*: instructions written before the
> code existed, to hand each module to a separate agent to implement in parallel. It is
> kept,
> unedited and clearly labelled, at
> [`../docs/INTERFACES-build-brief.md`](../docs/INTERFACES-build-brief.md) — several of its
> seams are still load-bearing and the reasoning behind them is only recorded there.

## Contents

- [HTTP routes](#http-routes) — every endpoint, request and response
- [Live updates](#live-updates) and [Authentication](#authentication--two-tiers) — who may look, who may change
- [Rules](#rules) — trigger → rule → outcome, one firing step by step, waking up, actions
- [Writing a source adapter](#writing-a-source-adapter) — the extension point
- [AdGuard](#adguard) — REST surface, the service-state model, group membership
- [Query log — who tried what](#query-log--who-tried-what) — the collector behind the Attempts tab
- [Host control](#host-control) — the SSH lever
- [Configuration](#configuration) — `config/warden.yaml` and the environment
- [Persistence](#persistence) — tables, kv namespaces, retention

---

## HTTP routes

Every router in `warden/api/` is mounted under `/api` by `main.py` except `ws.py`, which is
included with no prefix. The four routes defined inline in `main.py` (`/`, `/login`,
`/logout`, `/healthz`) also carry no prefix. So the only paths without `/api` are `/`,
`/login`, `/logout`, `/healthz`, `/ws` and the `/static` mount.

Two cross-cutting behaviours apply everywhere and are not repeated per row:

- **401** — the auth middleware (`warden/auth.py`) wraps the whole app, and it gates on the
  **method**, not the route. With accounts configured and no valid `warden_session` cookie:
  every `POST`/`PUT`/`PATCH`/`DELETE` under `/api/` is `401`, as are the reads that are
  not status (`GET /api/llm`, `/api/llm/{id}`, `GET /api/hosts/{host}/discover` and
  `GET /api/attempts`); every
  other `GET` and the WebSocket are served normally. A non-`/api` path gets a `303` to
  `/login?next=…` instead of a JSON body. `/login`, `/logout`, `/healthz`, `/favicon.ico`
  and `/static/*` are exempt. With no accounts configured the middleware is a no-op, and
  with `WARDEN_PUBLIC_VIEW=0` it reverts to gating everything. Because the gate is
  method-based, a new mutating route is protected the moment it is added — nothing has to
  remember to opt in. `scripts/test_access_control.py` asserts exactly that, sweeping every
  mutating path out of the app's own OpenAPI schema.
- **422** — FastAPI's own body/query validation, on every route that takes a pydantic body.

### State and config — `api/routes_state.py`

All read-only; nothing here mutates AdGuard, so none of them audit or push.

| Method | Path | Does | Body | Response | Non-200 |
|---|---|---|---|---|---|
| GET | `/api/state` | Full dashboard snapshot. | — | `StateSnapshot` fields flattened (`adguard`, `groups`, `updated_at`) plus `holds` — a dict keyed `"group/service"` → `{state, since, expires_at}`. `holds` rides alongside rather than inside the snapshot so the UI can badge manual flips the rules must not undo. | — |
| GET | `/api/status` | The AdGuard connection/protection pill. | — | `AdGuardStatus` — `reachable`, `mode` (`live`\|`fake`), `version`, `protection_enabled`, `url`, `detail`. | — |
| GET | `/api/config` | Static vocabulary the SPA draws controls from, all out of `config/warden.yaml`. | — | `{adguard:{url}, compiler:{backend, model, eval_model}, auth:{enabled, public_view, user, can_control, accounts}, groups:[{name, tag, services[]}], services[], subjects[], sources:[{key, display_name, enabled, schedule, subject}], signals[], quick_actions[]}`. `compiler.backend` is one of `anthropic-api`, `claude-cli`, `builtin-parser`; `eval_model` falls back to `llm_model`. `auth` is per-request: `user` is the signed-in account or `null`, `can_control` is what the SPA greys itself out on, and `enabled:false` (no accounts at all) reports `can_control:true` for everyone. | — |
| GET | `/api/audit` | Recent audit entries, newest first. | query `limit: int = 100` | `list[AuditEntry]` — `id, at, actor, action, target, detail, ok, ref`. `ref` points at a bigger record, e.g. `"llm:42"`. | — |
| GET | `/api/llm` | Recent LLM exchanges, newest first, **without** their bodies — a listing shouldn't ship a megabyte of prompts to draw a table. | query `limit: int = 50` | `list[LlmCall]` with sizes in place of text. | — |
| GET | `/api/llm/{call_id}` | One exchange verbatim: system prompt, message sent, reply received. | — | `LlmCall` — `id, at, purpose, backend, model, system, prompt, response, ok, ms, input_tokens, output_tokens, error`. | **404** — the log keeps only the recent few hundred calls; older ones are trimmed while their audit line remains. |

`routes_state.py` imports `StateSnapshot` but never uses it — dead import.

### Actions — `api/routes_actions.py`

Every route here mutates network state and goes through `_mutate`: perform, then
`ctx.audit(...)` and `ctx.after_change(...)`. On failure `_mutate` still audits `ok=False`
and refreshes the snapshot before raising, so the log and the UI reflect reality — hence the
uniform **502** rather than a 500.

Bodies: `ServiceBody{group: str, service: str, state: ServiceState}`, `GroupBody{group: str,
state: ServiceState}`, `ClientBody{client: str, state: ServiceState}`,
`ProtectionBody{enabled: bool, reason: str = "", device: str = ""}`. `ServiceState` is a str
enum, `allowed` | `blocked`. No field in any of these has a default except `reason` and
`device`.

| Method | Path | Does | Body | Response | Non-200 |
|---|---|---|---|---|---|
| POST | `/api/actions/service` | Flip one service for one group, and hold it against the evaluator until the next scheduled reset. | `ServiceBody` | `StateSnapshot` | **502** on AdGuard failure — the pin is taken *first* so the WS push carries the badge with the flip, and cleared again if the write fails. |
| POST | `/api/actions/group` | Flip every managed service for a group, holding each. | `GroupBody` | `StateSnapshot` | **502**, pins rolled back. |
| POST | `/api/actions/client` | Flip one device's managed services. `allowed` records a `DeviceOverride` (pins have no device dimension, so the exemption is what the group writer honours); `blocked` withdraws any standing one. | `ClientBody` | `StateSnapshot` | **502**, override rolled back on an unblock. |
| POST | `/api/actions/protection` | Whole-network protection on/off. | `ProtectionBody` | `AdGuardStatus` | **422** on three refusals when disabling — reason under 8 characters after cleaning, a reason matching `_STREAMING_EXCUSE` (per-service switches exist for exactly that), or no self-declared device name. Each refusal is itself audited as `protection_refused`, because someone iterating wordings until one slips past should be visible in the feed rather than silently 422'd. **502** on AdGuard failure. |

`_requester` identifies the caller from the self-declared device name plus the socket peer
address, deliberately **not** `X-Forwarded-For` — there is no proxy in this deployment, so
that header is a free impersonation slot. `_clean_fragment` strips quotes, em-dashes and
`reason:` from both halves so a device name cannot forge a reason.

### Quick actions — `api/routes_actions.py`

| Method | Path | Does | Body | Response | Non-200 |
|---|---|---|---|---|---|
| GET | `/api/actions/quick` | List configured presets with the concrete flips each resolves to. | — | `list[QuickActionConfig dumps]` each with `affects: [{group, service, state}]`. | — |
| POST | `/api/actions/quick/{aid}` | Fire a preset: expand its steps, apply each, pin them, optionally arm a timed revert. | — | `StateSnapshot` | **404** unknown `aid`; **400** when the action resolves to no valid switches. |

`_expand` fans a step naming only a `service` out to every group exposing it, and a step
naming a `group` out to that group's whole service list; unknown ids are skipped rather than
failing the action. Individual flip failures inside a run are audited `ok=False` but **do
not** fail the request — the response is still a 200 snapshot, and the audit detail lists
only what actually applied. When `revert_after_minutes` is set the affected switches are
snapshotted first, so the revert restores exactly what was there rather than imposing a
blanket baseline. Host-service steps are global and never auto-reverted.

### Devices — `api/routes_devices.py`, `overrides.py`, `devicewatch.py`, `leases.py`

Rebuilt 2026-11-04. **Per-service device unblocks** (`device_unblocks`, one row per device
and service, `DeviceUnblock{client, service, created_at, expires_at, actor, until,
despite}`): `AdGuardService._apply` subtracts a device's unblocked services from every
group write (`ctx.adguard.exemptions()` → `{device: {service}}`). `until` is `reset`
(ends when a `reset`-policy rule writes that switch **blocked** — `Dispatcher.execute`
calls `DeviceUnblocks.end_for_reset` before a shutting write, as it clears pins; a
scheduled rule merely opening the switch leaves unblocks be, since 2026-11-16; 04:00
safety net) or `2h`. `despite` (a timeout id) marks the one door through a timeout — see
Timeouts. Expiry by clock re-aligns the device (`DeviceUnblocks.in_line`: pin → unanimous
non-exempt peers → `reset.last_words` → blocked), never a blanket block. The old
whole-device `overrides` rows are converted once at start-up (`migrate_legacy`).
**`unmanaged:`** (config) names AdGuard clients `_resolve_clients` never returns — no
group, no write, no tag match. **Device watch**: every `network.poll_seconds`, reads
`network.leases_host`'s leases + ARP over SSH (`leases.COMMAND`, ISC or Kea), binds each
managed device's MAC(s)/hostname/looks-like kind (`device_identity`), sets its AdGuard
ids to exactly the addresses its MACs hold (taking an address from another followed
device; never from one it doesn't follow — that's a `cant_follow` issue), adopts a second
adapter with the same non-generic hostname, and computes issues (`silent`,
`looks_different`, `cant_follow`, `hostname_elsewhere`) from the query-log address book.

All parents only (`/api/devices` is in `_ADMIN_READ_EXACT`; the rest are mutations).

| Method | Path | Does | Body | Response | Non-200 |
|---|---|---|---|---|---|
| GET | `/api/devices` | Every AdGuard client (managed or not) with its unblocks and identity; the to-sort list; issues; recent moves; the watch's status. | — | `{devices: [DeviceInfo + identity], groups: {group: [service]}, until: ["reset","2h"], issues[], unknown[], ignored[], moves[], watch: {last_run, following, querylog, leases: {configured, ok, server, count, at, error}}}` | **401** not a parent |
| POST | `/api/devices/unblock` | Unblock services (all of the group's, if empty) on one managed device. Rows recorded before the write; deleted again if it fails. `despite: true` opens a switch a timeout holds, on this device, for the named services only (a row's `despite` = the timeout id); without it a held service is refused by name (400) or left out of "all". | `{client, services: [], until: "reset"\|"2h", despite: false}` | `{ok, unblocks: [DeviceUnblock]}` | **400** not managed / unknown service / unknown `until` / held by a timeout; **502** AdGuard |
| DELETE | `/api/devices/unblock` | End some (or all) of a device's unblocks and put it back in line. | `{client, services: []}` (**required JSON body**) | `{ok, changed: [service]}` | **400** |
| POST | `/api/devices/manage` | Bring a device under control: `ip`+`name` = new AdGuard client with the group's `match_tags`; `client` = give an existing client the tags. Bound, lined up with the group. | `{group, ip?, name?, client?}` | `{device, group, ips, macs, changed}` | **400** group has no `match_tags` / address taken / name taken / `unmanaged:` |
| POST | `/api/devices/move` | A warning's fix: the device is now at `ip` (taken from any other client). | `{client, ip}` | `{device, ids, taken_from}` | **400** |
| POST / DELETE | `/api/devices/ignore` | Leave an unknown address alone / undo. | `{key: "mac:…"\|"ip:…", note?}` | `{ok}` | **400** bad key |
| POST | `/api/devices/watch` | Run the device watch now. | — | `{moves, issues, leases}` | — |

### Reset — `api/routes_actions.py`, `reset.py`

`reset.last_words(ctx)` replays the last `LOOKBACK_HOURS` (96) of real evaluations of
**enabled** automations, oldest first; every `ActionResult` with status
`applied`/`already`/`spared` sets `(group, service)` (set_service, set_group expanded) or
`(device, service)` (set_client expanded, set_client_service). Per device and service the
later of the two wins. `plan()` = holds + unblocks + pending quick reverts + per-device
changes to reach the last word (`unknown` where none); `reset()` clears all three kinds of
manual control (and any legacy `overrides`), writes each device once
(`set_device_states`), audits one `reset` line. Host services: holds cleared, state left.

| Method | Path | Does | Response | Non-200 |
|---|---|---|---|---|
| GET | `/api/actions/reset` | The preview. Changes nothing. | `{holds[], unblocks[], timers[], changes: [{device, group, service, from, to, by, at}], unchanged, unknown[], rules[]}` | **401** not a parent |
| POST | `/api/actions/reset` | Do it. | the plan + `failed[]` | **502** |

`/api/state` and the WS `state` frame carry `unblocks: {device: [{service, until,
expires_at, actor}]}` alongside `holds`.

### Timeouts — `api/routes_timeouts.py`, `timeouts.py`

One service taken away from one child for a run of days, the day's work still expected
(2026-11-16). A row in `timeouts` (`Timeout` in models.py): `subject`, `service`,
`groups` (every group that exposes the service), `until` (a LOCAL date — the day it
lifts; it stands on every day before), `history` (`[{at, by, change, until, why}]`),
`checked_day`, `ended_at/by`.

**The hold is in the write layer.** `AdGuardService.banned()` (wired to
`Timeouts.banned()` → `{group: {service}}`) is consulted by `_apply`, `set_device_states`,
`set_client` and `set_client_service`: a banned service is written **blocked** whatever
was asked, and a device unblock does not shelter it. So a rule's `set_group … allowed`,
a hand-set switch, a quick action, a device unblock and Reset all leave it shut. Callers
say so: the dispatcher's note (`"youtube kept blocked — Luke's timeout until Sat 21 Nov"`,
into the rule's `ActionResult.detail`), `POST /api/actions/service` **409** with
`Timeouts.refusal()`, `/actions/group` and quick actions append `kept_note()` to their
audit line and don't pin the banned switch, `DeviceUnblocks.unblock` refuses it by name
(400) or leaves it out of "all", `reset.plan()` never proposes opening it (a door opened
through it — below — is listed as a change back to `blocked`, by "Luke's timeout").

**The one door (2026-11-16, same day):** a parent may open the switch on ONE device for
a while — `POST /api/devices/unblock` with `despite: true` and the service **by name**
("all" never opens it, whatever the flag). The `device_unblocks` row carries `despite` =
the timeout's id; `AdGuardService.spared()` (wired to `db.live_unblocks(now,
despite_only=True)` → `{device: {service}}`) is subtracted from the banned set per device
in every write path (`_held(group, svc_ids, client)`), so the hold spares exactly that
device while the row stands. It ends as every unblock ends — its 2 hours, the 8pm reset
(`end_for_reset`), Reset, `DELETE /api/devices/unblock` — and the realign write puts the
hold straight back (`in_line` → `set_device_states` → `_held`). A fresh timeout on the
service (`_enforce`) deletes it with the rest. The parent view (`GET /api/timeouts`)
carries `open_on: [{client, until, expires_at, actor, since}]`; the public views never
do. Audit: `device.unblock` "youtube unblocked for 2 hours · youtube opened despite
Luke's timeout — for anyone using this device".

**The evening check.** `Timeouts.tick()` runs every 60s: a timeout whose `until` has
arrived is lifted (`ended_by: "time"`; the switch is NOT opened — midnight, everything is
off — the next write that opens it just isn't refused). From `timeouts.extend_at`
(20:00), each standing timeout not yet `checked_day == today` is judged:
`work_done(today)` = any `Evaluation` of `timeouts.work_rule` (seed-3) that local day with
`mode == "on"` and `verdict.value is True`; none → `until += extend_days`, audit
`timeout.extend` (ok=False); done → audit `timeout.kept`. No such rule → None, counted as
not done and said. A timeout started after `extend_at` has `checked_day = today`.
`end_timeout`/`_lift` → `_release`: each device in the groups goes to the rules' last
word for that switch (`reset.last_words`), only if that word is `allowed`.

**Days off, earned (2026-11-16, same day):** `Timeouts.credit(tid, days, why, what="")`
moves `until` back by `days` as Warden's own change — history entry `{by: "warden",
change: -days, why, credit: true}`, audit `timeout.credit` ("1 day off — Luke's extra
page (97% read back); YouTube back Friday 20 November for Luke", `ref` = `what`, e.g.
`page:12`). Negative `days` gives a day back (audit `timeout.change`, still `credit:
true`). Down to today or before → `end_timeout(tid, "warden", why)`. The views carry
`credited` (net days off, from the `credit` entries) beside `extended` (the evenings'
additions, which exclude them). What earns a credit is decided elsewhere: today, the
handwriting extra page (below).

| Method | Path | Does | Response | Non-200 |
|---|---|---|---|---|
| GET | `/api/timeouts` | In force (with `reason`, `actor`, `history`), the recently ended, settings, `today_done`. | `{timeouts[], ended[], config: {work_rule, extend_at, extend_days, default_days}, today_done}` | **401** not a parent (`_ADMIN_READ_EXACT`) |
| POST | `/api/timeouts` | `{subject, service, days (1–365, default 5), reason}` | the listing + `started: id` | **400** already one for that pair / unknown / no group; **422** |
| POST | `/api/timeouts/{id}/change` | `{days: ±n, why}` — to today or before ends it | the listing | **404** ended or unknown, **400** |
| POST | `/api/timeouts/{id}/end` | `{why}` — now; switches back to the rules' last word | the listing | **404** |

Everyone's views (no `reason`, no `history`): `/api/state` and the WS `state` frame carry
`timeouts: [{id, subject, subject_name, service, service_name, groups, started_at, days,
until, days_left, extended, credited, today_done, checked_today, extend_at, extend_days}]`;
`/api/practice/today` carries the same for its subject as `timeouts`. Audit actions:
`timeout.start | change | end | extend | kept | credit`. Config: `timeouts:` in warden.yaml.

### Attempts — `api/routes_attempts.py`

Who tried to reach which service, from Warden's own tally of AdGuard's query log
(`warden/querylog.py`, see [Query log — who tried what](#query-log--who-tried-what)).
Read-only; no audit, no `after_change`. **Parents only**: the path is in
`_ADMIN_READ_EXACT`, so a signed-out visitor and a kid account both get `401` — it is a
per-device browsing record, and its "not managed, got through" rows are a list of which
devices get round the blocks.

| Method | Path | Does | Body | Response | Non-200 |
|---|---|---|---|---|---|
| GET | `/api/attempts?hours=24` | Every (address, service) pair seen in the last `hours` (clamped to 1 … `querylog.keep_days`×24), every address that asked AdGuard anything, and the ones on the network that asked nothing. Reads the DB **plus** the not-yet-flushed counts, so it is never a flush behind. | — | `{window_hours, since, now, timeline_unit: "hour"\|"day", slots[], collector, services[], rows[], devices[], silent[], stats_available, stats_hours}` | **401** signed out or a kid; **503** when `ctx.querylog` is None (unreachable in practice) |

- `rows[]` — `{client, name, name_source, adguard_client, group, managed, looks_like, service,
  service_name, allowed, blocked, tracker, restricted, first_seen, last_seen, hours_active,
  top_domains[≤3], timeline: [[slot, allowed, blocked], …]}`, newest `last_seen` first.
  `allowed` includes `restricted` (answered with the safe-search variant). `tracker` is a
  lookup an ad/tracker list dropped — the service's telemetry going nowhere, **not** the
  service blocked — so it is never counted in `blocked`, and a tracker-only slot is left out
  of `timeline` altogether. `slot` is a UTC hour ISO string, or a local (`WARDEN_TZ`) date when
  the window is over 48 hours. `managed` is `null` — not `false` — when AdGuard's client list
  has not been readable since boot: whether Warden manages the device is then unknown.
- `slots[]` — every slot the strip should draw, in order, computed server-side (UTC hours from
  `since`; or local dates from `since` to today). The browser draws exactly these rather than
  stepping its own clock, which lost today's cell across the October clock change.
- `services[]` — `{id, name, group, warden_switch, devices, allowed, blocked,
  unmanaged_allowed}`; `name` and `group` come from AdGuard's catalogue, so TikTok has a name
  though Warden has no TikTok switch.
- `devices[]` — `{client, name, name_source, adguard_client, group, managed, looks_like,
  hints{label: n}, encrypted_dns, lookups_24h, lookups_seen, last_seen, services[]}`.
  `lookups_24h` is AdGuard's own count (`/control/stats` `top_clients`) over `stats_hours` —
  24 by default, but AdGuard's statistics interval is a setting, read from the answer
  (`time_units` × `len(dns_queries)`) rather than assumed; null when unavailable.
  `encrypted_dns` counts lookups of public DoH/DoT resolvers by name.
- `silent[]` — private unicast addresses AdGuard has a client or a runtime name for (ARP
  entries with no name included) that made no lookups within `stats_hours` and none Warden saw
  in 24 hours; AdGuard's own address is excluded. IPv4 sorts before IPv6.
- `collector` — `QueryLogCollector.status()`: `{state: collecting|starting|failing|fake|disabled,
  mode, since, last_poll_at, last_ok_at, last_error, failures, rows_counted, gaps[≤10],
  gap_seconds_24h, watching, adguard_log: {read, enabled, interval_days, anonymised, ignored[],
  ignored_enabled, saved_log_newest}}`. `gaps` lists only the latest ten; `gap_seconds_24h`
  comes from a per-hour tally of every gap (the hour straddling the edge pro rata), so it
  can neither forget the ~600 small gaps a day AdGuard's failing writes cause nor exceed 24 h.
  `saved_log_newest` comes from a read past the memory buffer every ten minutes: set when that
  page runs from the present straight into rows hours old — AdGuard is not writing to disk.

Naming (`querylog.build_index`): a persistent client whose ids contain that **exact** address,
then AdGuard's runtime name for it (rDNS, ARP, DHCP, hosts), then nothing (`name_source:
"ip"`). CIDR, MAC and ClientID ids never name a device — AdGuard's own `client_info.name` would
name all of 10.7.11.0/26 after the catch-all. `managed` is Warden's group membership, exactly
as `list_devices` decides it.

### Hosts — `api/routes_actions.py`

`HostServiceBody{running: bool}`.

| Method | Path | Does | Body | Response | Non-200 |
|---|---|---|---|---|---|
| GET | `/api/hosts/services` | Managed services with live state. Probing each opens an SSH connection, so this is slower than the other reads. | — | `list[{id, name, description, icon, host, confirm, running, detail, configured}]`; `[]` when `ctx.hosts` is None. | — |
| POST | `/api/hosts/services/{sid}` | Start or stop a service over SSH, and pin it under `_host/{sid}` so the evaluator can't flip it back (movie night stays a movie night). | `HostServiceBody` | `{id, requested: "running"\|"stopped", ok, detail}` | **404** no such managed service; **502** on an exception from the SSH layer. |
| GET | `/api/hosts/{name}/discover` | Probe the box for `qpkg_cli`, `docker`, `systemd`, `init.d` — a QNAP may run Plex either way and the correct command differs, so look rather than guess in config. | — | `{uname, qpkg_cli, qpkg_list, docker, docker_ps, systemctl, initd}`, each `{exit, out, err}` or `{error}`; probing stops at the first connection error. | **404** no such host; **400** when SSH isn't available (`asyncssh` missing, or the host's user/password env vars unset). |

### Rules — `api/routes_automations.py`

Stored and served as "automations" (the IF part of each is called its `rule`). Every
mutating route re-arms the engine (`reload` + `_replan`) so schedules and watches follow
the store at once.

| Method | Path | Does | Body | Response | Non-200 |
|---|---|---|---|---|---|
| GET | `/api/automations` | All rules, plus whether a model backend exists. | — | `{llm: bool, automations: [Automation + hold_policy, act_mode, uses_model]}` | — |
| POST | `/api/automations` | Create. | `{automation: {...}}` (id generated if absent) | the rule | **400** invalid spec; **409** id exists |
| GET | `/api/automations/catalog` | What the pickers offer: facts with live values, comparators, groups, services, categories, devices, host services. | — | dict | — |
| POST | `/api/automations/describe` | One sentence → a DRAFT split into the three parts. Saves nothing. | `{text, id?}` | `{automation, notes, by: "model"\|"builtin-parser"}` | — |
| POST | `/api/automations/test` | Decide a spec (saved or not), applying nothing. | `{automation, part: all\|trigger\|guard\|rule\|outcome, branch?}` | per part: `plan` / `guard` / `verdict` / `resolution + results` / `evaluation` | **400** |
| GET | `/api/automations/{id}` | One rule. | — | the rule | **404** |
| PUT | `/api/automations/{id}` | Replace. A changed trigger drops its plan (re-planned at once); a changed rule drops its verdict and `last_acted_*`; an outcome-only edit keeps both. | `{automation}` | the rule | **404**, **400** |
| POST | `/api/automations/{id}/toggle` | Flip or set `enabled`. | `{enabled?}` optional | the rule | **404** |
| DELETE | `/api/automations/{id}` | Delete. | — | `{ok, id}` | **404** |
| POST | `/api/automations/{id}/run` | Fire now, for real (a kid account may press this). | — | `{applied, evaluation, automation}` | **404** |
| GET | `/api/automations/{id}/evaluations` | The last few firings with why each stopped where it did. | `?limit=` (1–100) | `list[Evaluation]` | — |

### Sources — `api/routes_sources.py`

`TargetBody{islands: int, week_start: Optional[str] = None, note: str = ""}` — `week_start`
is a Monday `YYYY-MM-DD`, defaulting to the current week.

| Method | Path | Does | Body | Response | Non-200 |
|---|---|---|---|---|---|
| GET | `/api/sources` | Project the registry: every configured source with manifest, last run, next run, error, live-vs-fixture data note. | — | `list[dict]` | — |
| POST | `/api/sources/{key}/run` | Collect one source now. Its signals go onto the bus, which wakes any rule watching them. | query `live: Optional[bool] = None` — `None` lets the registry decide (fixtures unless secrets and a browser are available). | `SourceRun` — `id, source, started_at, finished_at, ok, item_count, signal_count, detail, state_changed`. | **500** on an unknown key (`KeyError` from `collect_now`, not translated). A collection *failure* is not an error status — it comes back as a `SourceRun` with `ok=false`. |
| GET | `/api/sources/{key}/items` | Recent normalised items. | query `limit: int = 50` | `list[Item]` | — (an unknown key returns `[]`) |
| GET | `/api/sources/{key}/history` | Archived "state of play" snapshots, newest first, one per change. | query `limit: int = 200` | `list[dict]` | — |
| GET | `/api/sources/{key}/target` | This week's workload target plus today's share of it, derived from the weekly number rather than fixed. | query `week_start: Optional[str] = None` | `{week_start, islands, origin, note, set_at, published, today}`. `origin` is `override` \| `atom-published` \| `config-default` \| `unset`; `today` is `{islands_due_today, still_to_do_today, completed_today, completed_week_to_date, explain, as_of}` or null — read back from the adapter's stored state rather than recomputed, and suppressed when the snapshot is from a different week. | **404** unknown source |
| PUT | `/api/sources/{key}/target` | Set this week's target. Audits, pushes, and re-collects in the background so today's share, `islands_due_today` and `daily_complete` are recomputed at once instead of at the next hourly poll. | `TargetBody` | `{week_start, islands, origin: "override", note, set_at}` — note this one omits the `today` key the GET and DELETE include. | **404** unknown source; **400** `islands < 0`. |
| DELETE | `/api/sources/{key}/target` | Drop the override and go back to the source's own published plan — an override is a deliberate exception ("he's ill", "half term"), not the way to keep the number current. | query `week_start: Optional[str] = None` (**no body**) | Same shape as GET | **404** unknown source |
| GET | `/api/sources/{key}/documents` | What was read out of the source's attached newsletter PDFs; digests are cached by the portal's attachment id, so this doubles as the record of which newsletters have been read. | — | `{reader_available, reason, count, documents}` | — |

### Signals — `api/routes_sources.py`

`EmitBody{key: str, value: Any}`.

| Method | Path | Does | Body | Response | Non-200 |
|---|---|---|---|---|---|
| GET | `/api/signals` | Current value of every signal on the bus. | — | `list[Signal]` | — |
| GET | `/api/signals/{key}/history` | Past values of one signal, newest first. | query `limit: int = 50` | `list[Signal]` | — |
| POST | `/api/signals/emit` | Inject a signal, fanning out to the engine's signal-trigger subscribers and pushing the new value to WS clients. | `EmitBody` | `Signal` — `key, value, type, source, subject, at, meta`. | **500** if the config declares the signal `number` and the value won't parse as a float. An unknown key is not an error: it is treated as `bool` and emitted. |

The declared type in config coerces the incoming JSON value so a bool signal becomes a real
bool — essential for the bus's edge detection.

### Reminders — `api/routes_reminders.py`

Built entirely from data the Weduc/ParentPay adapters already collected; this never scrapes.

| Method | Path | Does | Body | Response | Non-200 |
|---|---|---|---|---|---|
| GET | `/api/reminders` | The whole Reminders page. Never waits on the model: with no cached reading for the messages in hand it returns at once with `llm.pending`, runs the reading in the background, and a `reminders` WS event says when it landed. | — | `{generated_at, today, tz, subject, school, days, forms, payments, alerts, clubs, actions, newsletter, data, llm, unverified}` | **503** when `ctx.reminders` is None (unreachable in practice — `build_app` always sets it) |
| POST | `/api/reminders/refresh` | Same payload, but re-reads the messages instead of reusing the cached reading. This one **does** wait — it is a button press with its own "Re-reading…" state, so the answer is what was asked for. | — | Same shape | **503**, same condition |

### The `set_client_service` action

`{kind, client, service, state}` — one service, on one device. `set_service` is per group
and `set_client` is per device but all-or-nothing, so neither can express "YouTube off on
Luke's laptop", which is the shape a per-child time budget needs: it has to bite on one
child's one habit without taking a sibling's YouTube away or stopping a film someone else
is watching.

`Outcomes.catalog` offers per-device switches because of this: the devices are read from
AdGuard rather than from config, since a device can join a group by **tag** (Luke's laptop
is in `kids` because it is tagged `user_child`, with no config entry of its own) and the
config list would miss exactly the machine the action exists for.

### Number practice — `api/routes_practice.py`

The Numbers page: handwriting practice for a child who reverses 2, 3, 5 and 7. Judged by
`warden/practice.py` — a chamfer match against every digit's glyph *and its mirror*, with
Claude vision consulted only about digits the matcher was going to fail.

Two things here differ from the rest of the API, both deliberate:

* **The answer never reaches the browser.** `/next` returns the number in words and a box
  count; the digits stay on the server against the task id, and the verdict is computed
  from the submitted strokes. The day's tally is meant to gate screen time, so it must be
  movable only by writing the number.
* **`POST /practice/attempt` and `POST /practice/check-now` are open without an account**
  — the only such writes in Warden (`_PUBLIC_WRITE` in `auth.py`, honoured only when
  public viewing is on). The child has no login. `/attempt` is safe because of the point
  above: a forged request logs a failed attempt. `/check-now` asserts nothing: it
  re-collects `practice.check_refresh`, polls the scanner folder, and fires the rules
  `RuleEngine.waiting_on(subject)` returns (enabled, not `always`, and watching a
  `*.<subject>.*` fact right now) as `asked:<subject>`. That firing acts only when the
  verdict moves, like `fact:`. With no rule waiting, nothing is collected. One run per
  `practice.check_cooldown_seconds`, and a press inside it returns the last result
  with `repeat: true`.

`Box{strokes: [[[x, y], …]], png: str}` — stroke points in the box's own pixel
coordinates (normalised server-side, so the browser's size is irrelevant); `png` is a
`data:image/png;base64,…` thumbnail, read only when Claude is consulted.

| Method | Path | Does | Body | Response | Non-200 |
|---|---|---|---|---|---|
| GET | `/api/practice/next` | Issue a number to write: 3-5 digits (100-99999), with the target digits 2/3/5/7 scaled to the length, not one of the last dozen served. The task is held in memory for 6h. | `?subject=` (defaults to the first configured subject) | `{task_id, words, boxes, subject}` | **503** when `ctx.practice` is None |
| POST | `/api/practice/attempt` | Judge one **check** of a written number, record it, and republish the day's signals. A held-back number stays open for a second check; any other outcome closes it. | `{task_id, boxes: [Box], ms}` | `mode: "marked"` → `{passed, mode, try, number, words, digits: [DigitVerdict], guides, judged_by, second_opinion, stats}`; `mode: "nudge"` → `{passed: false, mode, try, wrong_count, reversed_count, words, digits: [], guides: {}, judged_by, stats}` | **409** task unknown or expired · **400** more than 8 boxes |
| GET | `/api/practice/stats` | Today's tally, the last 12 attempts, 14 days of totals, and whether the second opinion is available. | `?subject=` | `{today, recent, history, second_opinion}` | **503**, same condition |
| GET | `/api/practice/glyphs` | The taught form of every digit as stroke paths in a unit box — the same points the matcher judges against, so the animated guide cannot drift from what the page will accept. | — | `{glyphs: {"0": [[[x, y], …]], …}}` | — |
| GET | `/api/practice/today` | The day's three for the strip on the Numbers tab: Atom (today's islands vs `islands_due_today`, from the bus), the numbers against `practice.daily_target`, and the handwriting page's status. A guide for the child; the rule decides. No transcripts, no images, never the question's answer key (`answer` is the wanted answer, sent only once his page counted and his answer wasn't right). A model-written passage not yet written is written here first. | `?subject=` | `{subject, atom: {completed, due, done}, numbers: {right, target, done}, handwriting: {day, done, pages, legibility, problem, status, page_id, set_up, task, passage, question, answer, answer_mark, min_words, recent[]} \| null, check: {available, rules[], running, cooldown_left, next_look, last}}` | — |
| POST | `/api/practice/check-now` | Luke's "check now" (`checknow.py`): re-read his sources and the scanner folder, then wake the rules waiting on his work. Open without an account (above). | `?subject=` | `{at, refreshed: [key], rules: [{id, name, status, answer, applied, explanation, next_look}], next_look?, repeat?, cooldown_left?, joined?}` | **503** no `ctx.checknow` |

### Handwriting pages (`routes_handwriting.py`, `warden/handwriting.py`)

The scanned handwriting page. A watcher polls `handwriting.inbox` (a local folder or
`smb://host/share/folder`), reads each new file once with Claude vision, and `assess()`
decides in code. The date always gates: today's, at the top (day first, year optional,
within `date_within_lines`). With `handwriting.writing_decides: true` the writing also
decides: handwriting at all, then `copy_share`/`copy_match` in copy mode, or `min_words`
/ same-words / repeat in free mode (`writing_findings()`, first failure wins). With
`false` (the current setting) those findings go into the page's `detail` as "writing not
checked for now — …" and the page is `accepted`. At start-up (`housekeep()`), reads cut
off by a restart go back to `needs_review` for the retry, and today's Warden-made
verdicts are re-made from the stored readings under the current config. Statuses: `accepted`
(the only one that counts) · `needs_review` · `not_handwriting` · `date_missing` ·
`date_wrong` · `date_not_at_top` · `too_little` · `repeat` · `same_words` (free mode) ·
`not_passage` (copy mode) · `answer_missing` · `answer_wrong` (both only with
`question_decides`) · `unreadable_file` · `rejected` · `duplicate` · `skipped`
(already in the folder when first watched) · `reading`. With `task.writer: model` each
writing day's passage is written by the model (`PassageWriter`, purpose
`handwriting:passage`) at `target_words(day)` = `start_words` + `grow_words` × writing
days counted since `start_day`, checked in code (`check_written`: within ±10%, an
accepted answer present in the text), and stored in kv as
`handwriting:passage:<subject>:<n>` the first time it's needed. A failed write on
first need stores the list's passage instead, so it never changes mid-day. Each page
row keeps `task` (the passage's number and question) and `answer_mark`
(`right | not_right | missing`, from `mark_answer()` on the reading's `answer`). Signals:
`handwriting.<subject>.up_to_date` (the gate: a page today, or a day off under
`every_days`) `| page_due_today | page_done_today | pages_today | legibility_today |
page_problem`. `today` in `/api/practice/today` also carries `due, up_to_date,
every_days, next_due, last_counted`.

**Spot the back-to-front numbers** (2026-11-28; `practice.py`). `GET /api/practice/next`
now returns `kind: write | mirror`; they alternate on the parity of today's `right`
(`PracticeService.next_kind`). A mirror task is issued as `{task_id, kind, cells: N,
seconds}` only. `POST /api/practice/mirror/start {task_id}` (once per task; 409 after)
→ `{cells: [strokes…], seconds}` — each cell the glyph's strokes in a unit box, already
flipped when reversed (`glyph_shown`) — and starts the server's clock. `POST
/api/practice/mirror/tap {task_id, cell | null}` → `{done: false, right: true, found}`
while there are more, else `{done: true, passed, why: "" | wrong | time, reversed: [i],
found: [i], tapped, digits, seconds, allowed, stats}`; `cell: null` is the page reporting
time up; a tap later than `seconds + MIRROR_GRACE` (0.75s) is `time`. Both are in
`_PUBLIC_WRITE`. Rounds are rows of `practice_attempts` with `kind='mirror'`, `digits` =
the cells `[{digit, mirrored, found, tapped}]`; `practice_day` counts them in
`tried`/`right`, leaves them out of the per-digit tallies, and adds `written` and
`spotted` (`{tried, right}` each). Audit action `practice.mirror`.

**The day's challenge** (2026-11-28; `warden/challenge.py`). The Atom adapter fetches
`/ms_learning/students/{sid}/score?hierarchyLevel=ATOM` on each live run and returns it
as `CollectResult.extras["topics:<subject>"]`, which the registry stores as kv
`extra:atom:topics:<subject>` = `{at, topics: [{subject, topic, subtopic, atom, score
0-100, mastery, at}]}` — never in `state:atom`, so no rule sees or wakes on it. With
`handwriting.challenge.enabled`, a new exercise gets `challenge` (and `compounds: []`)
unless it is the compound words' turn: `challenge_turns()` = `challenge.pool()` (the
weakest `areas` kinds by `score_of`, the mean of the Atom topics a kind follows) in
`turn_order()` (least recently given first, from the last 21 days' sets), then every
other kind as a fall-back, code-made ones last. `challenge.build()` makes it; model kinds
go through `compiler.complete_json` (purpose `handwriting:challenge`) and `_check_*`.
A challenge is `{kind, mech: tap | choice | order, label, prompt, total, passage, by}` +
`targets`/`lenient`/`clues` (tap), `questions: [{q, options, answer, why}]` (choice) or
`words`/`answer`/`sentence` (order). `stage` is now mistakes → `compounds` **or**
`challenge` → done; checks go in `challenge_checks`. `POST /api/practice/spot` with
`stage: "challenge"` takes `marked` as tapped word indexes (tap), one option index per
question, -1 for none (choice), or the jumbled words' indexes in his order (order);
`result.found` is the number right — for `order`, the length of the correct prefix;
`refused: none | too_many | short`. The strip's spot view adds `challenge`
(`challenge.public()` while he's on it, plus `wrong: [q…]` once earned;
`{kind, label}` before; `challenge.reveal()` with `answers` when done),
`challenge_total`, `challenge_checks`; `shown` is `[]` for a kind with `passage: false`.
Parents: `/api/handwriting/pages` adds `challenge` (`challenge_info`: `kinds` with
`score`, `in_rotation`, `last`, `topics`; `next`; `weakest`; `atom_at`), each `spot` set's
`challenge {kind, label, total, by, answers, checks}`, and `challenge` beside
`mistakes`/`compounds` in `spot_attempts`.

**Neatness** (2026-11-28; `handwriting.PageGrader`, `grade_of`). With
`handwriting.quality.enabled`, `read_page` makes `quality.reads` more vision calls
(purpose `handwriting:grade-page`), each returning `lines, size, spacing, formation,
tidiness` 0-4. `grade_of` → `{score 0-1, criteria, weakest, tip, used}`; the page row
gets `quality` (the score) and `grading` (`{reads: [raw…], …grade, minimum, at}`).
`assess(..., grade=)` returns status `untidy` when `quality.decides` and `score <
minimum` — after the date checks. No usable read → no grade → the page counts, detail
"neatness not judged". Signal `handwriting.<subject>.neatness_today` (number, best of
the day's counted pages). `today.handwriting.neatness` = `{need, decides, last: {page_id,
score, counted, criteria, weakest, tip}}`; `/api/handwriting/pages` adds `quality`
(`{enabled, decides, minimum, reads, history: [{id, day, score, status, criteria}]}`).

**Spot the mistakes** (2026-11-08, every day; `warden/proofread.py`). The day's record is
kv `handwriting:spot:<subject>:<YYYY-MM-DD>` = `{day, sets: [exercise…]}`, the last set
being the one on his strip. An exercise is a correct passage record plus `text` (right),
`shown` (the words with mistakes in, same count), `mistakes` (`i`, `at` — the word
indexes that count as finding it — `kind`, `type: capital|punctuation`, `wrong`, `right`,
`why`), `sentences`, `from: passage|extra`, `k`, `checks: [{at, marked, found, extra}]`,
`mistakes_at`, then `compounds: [{word, parts, at, i}]` and `compound_checks`, and
`done_at` once both steps are done (`stage`: mistakes → compounds → done; the
compound step judges against the right text, CLEAR/LOOSE words never counted against
him). Mistake kinds: start, name, extra_capital, full_stop, question_mark, end,
apostrophe, list_comma; `GROUPS` order capital → apostrophe → comma → full stop, one each
first. The writer also returns `names`, `lists`, `compounds` (checked in code;
`spot_gaps` sends a passage back once if it lacks an apostrophe word, a list comma or two
compound words). The first set of a writing day is the day's passage (`from: passage`); a day
off's, and every "another passage", is `extra` (model-written up to `spot.new_per_day` a
day, else `passages.txt`). Public writes (`_PUBLIC_WRITE`):
`POST /api/practice/spot {marked: [int], day, k, stage}` → the strip's spot view + `result
{found, total, extra, done, refused: "" | none | too_many, stage}` (409 for a stale
`day`/`k`/`stage`),
and `POST /api/practice/spot/new`. `today.handwriting.spot` carries `shown, total,
stage, checks, last, marked, hint, sets, sets_done`, `clue_at` (how many the last check
must have found to earn a clue: half, rounded up — `proofread.clue_at`), `missing` (the
kinds still to find, only after a check that found at least `clue_at` but not all — never
sent before he checks; `hint` is gated the same way), and only once done
`text, fixes, question`; until then `today.handwriting.passage`/`question` are empty,
since they would be the answers. A scanned page's `passage`/`task` are the strip's
current set. Signals: `handwriting.<subject>.mistakes_spotted_today` (bool, the gate)
and `.passages_spotted_today` (number). Parents: `/api/handwriting/pages` adds `spot`
(every set, its mistakes and checks, each check flagged `repeat` when its marks are the
previous check's) and `spot_attempts` (the same `days` as the pages, newest first:
`[{day, done, passages: [{k, from, by, title, status, made_at, done_at, mistakes,
compounds}]}]`, `status` = done | going | left | skipped | unfinished | untried; each step
is `proofread.attempts` = `{total, tries, repeats, first: {found, extra} | null, best,
finished, clue, seconds}`, and `compounds` is null for a passage with none). A try is a
check whose marks differ from the one before; same marks again is a repeat.
The writer's question takes turns by sequence number: `QUESTION_KINDS = find | meaning |
opposite`, stored on the passage as `ask`; `check_written` also rejects a question that
contains its own answer.

**Extra credit — the A4 page for a day off a timeout** (2026-11-16; `handwriting.extra`
in warden.yaml: `enabled, words 200, legibility 0.95, days_off 1, per_day 1`). While a
timeout stands for the subject (`Timeouts.standing()`), `ensure_extra()` writes one
longer passage with `PassageWriter.write(…, question="", brief=…)` (audit
`handwriting.passage` "extra passage #n"; fallback: list passages run together) and keeps
it in kv `handwriting:extra:<subject>:<n>`, `n` = `len(db.handwriting_credits(subject))`
— the extra pages that have earned a day so far — so a page that falls short meets the
same passage and one that earns it brings the next (`_write_ahead_extra`). Each page row
now carries `kind` (`page | extra`) and `credit` (the timeout id(s) it earned a day off,
comma-joined, else NULL); `_record` stores the extra passage on offer in `task.extra`
(`{n, text, words, by, title}`). `assess(…, extra=task.extra)` decides `kind` from the
writing alone — `which_passage()`: nearer the extra passage by `similarity` (and at least
`EXTRA_LEAST` 0.15) than the daily one — and measures an extra page's `legibility`
against ITS text; its `answer_mark` is None. `coverage()` (copy-mode legibility, every
page) now counts a word spelt nearly right (`_close`) as read back: legibility, not
spelling. After every decision (`read_page`, `decide`, `redecide_today`),
`_settle_credit(page_id)`: an extra page `accepted` with `legibility ≥ extra.legibility`,
or accepted by a parent, that has no `credit` → `Timeouts.credit(t.id, days_off, why,
what="page:<id>")` for every standing timeout of his, unless `per_day` pages have already
earned today (then the page just counts); an extra page no longer accepted that has a
`credit` → `credit(tid, -days_off, …)` gives the day back. An extra page is a page: it
counts for `page_done_today` too. Views: `today.handwriting.extra` = `{offered, need,
days_off, per_day, today: {pages, earned, last: {page_id, status, legibility, words,
earned, problem} | null}` + when offered `passage, words, number, for: [{service,
until}]`}; parents' `/api/handwriting/pages` adds `extra: {enabled, offered, words_asked,
need, days_off, per_day, number, text, words, by, title, why, earned, earned_today}` and
each page's `kind`/`credit`. Audit on the page: "extra page counted · 201 words · 97% read
back · a day off" / "… no day off — 95% needed" / "… no day off — today's 1 already
earned".

**Parents only** for every `/api/handwriting/pages…` route, reads included
(`_ADMIN_READ_PREFIX`): they carry the scans and transcripts. `POST /api/handwriting/poll` is
also open to a kid account (`_KID_RUN`): "I've scanned it — look now".

| Method | Path | Does | Body | Response | Non-200 |
|---|---|---|---|---|---|
| GET | `/api/handwriting/pages` | The watcher's status, the passage he's on (with its answer), the extra passage and its terms, and every page from the last `days` days, newest first, with the model's reading. | `?days=` (≤120, default 14) | `{status: {inbox, inbox_error, poll_seconds, last_poll, reader, min_words, task}, today, passage: {number, by, words, target?, title, text, question, answer, answer_words, why?} \| null, extra: {…}, pages: [{id, day, seen_at, file, status, problem, detail, decided_by, reading, words, legibility, pages, image, task, answer_mark, kind, credit, …}]}` | **401** not a parent |
| GET | `/api/handwriting/pages/{id}/image` | The stored scan (first page, greyscale JPEG at reading size). | — | `image/jpeg` | **404** none stored |
| POST | `/api/handwriting/pages/{id}/accept` | A parent counts the page, whatever Warden made of it. Republishes the signals. | `{note?}` | the page | **404** |
| POST | `/api/handwriting/pages/{id}/reject` | A parent says it doesn't count; `note` becomes the problem Luke sees. | `{note?}` | the page | **404** |
| POST | `/api/handwriting/pages/{id}/reread` | Read the stored scan again and re-decide (clears a parent's decision). | — | the page | **404** · **409** no scan stored |
| POST | `/api/handwriting/poll` | Look in the folder now rather than at the next poll. | — | `{new: [id], status}` | — |

`DigitVerdict` keeps **both judges' readings side by side and overwrites neither**:

```
{expect, verdict, read, mirrored, why, excused,
 shape:  {facing, own_score, mirror_score, facing_margin, nearest},
 claude: {digit, mirrored, unclear} | null,
 claude_note, decided_by}
```

`verdict` is one of `pass` · `backwards` · `wrong_digit` · `unreadable` · `blank`.
`shape.facing` is `upright` · `mirrored` · `tied`, decided from `own_score` (distance to
the upright expected glyph) against `mirror_score` (distance to its mirror) — the smaller
wins, by at least `MIRROR_MARGIN`. `shape.nearest` is the open-set ranking; it is
**recorded and never acted on**, because ranking a drawing against all twenty templates
scored 3/6 on real handwriting while the facing comparison scored 6/6.

`apply_marking_policy()` runs last and decides which findings actually count. A reversal
counts only on `TARGET_DIGITS` (2, 3, 5, 7); on any other digit a `backwards` or
`unreadable` finding is downgraded to `pass` with `excused` saying why, while
`shape.facing` keeps the finding itself. `blank` and `wrong_digit` are never excused — an
empty box and a confidently-different digit are not handwriting judgements. This is why
`verdict` can read `pass` on a box whose `shape.facing` is `mirrored`.

**Claude cannot change `shape.facing`.** It is asked which digit it sees; a digit other
than the expected one makes the verdict `wrong_digit`, and its `mirrored` reading is kept
as a note only. Before that split it held a veto and read a mirrored 7 as upright, and the
page told a child his backwards 7 was fine — which nothing in the record showed, because
the record then held only the final answer.

`why` is the coaching line, written deterministically by Warden rather than the model so
the wording never wanders. `guides` carries the stroke path for each digit that went
wrong. Each attempt also writes a `practice.attempt` line to the audit log naming what
each judge said.

### Held-back numbers

About one number in three (`NUDGE_CHANCE`) is issued as a **nudge**: when it comes back
wrong, the reply carries `wrong_count` and nothing else — no `number`, no `digits`, no
`guides`. The digits are judged and stored in full regardless; only the *reply* is
reduced, so there is nothing in the browser to read ahead. `reversed_count` says how many of those are reversals, so the page can say "one of them
is back to front" — the KIND of mistake, which is what he is learning to spot, without a
hint as to which box. `should_hold_back(nudge, tries, wrong)` is the whole rule: the flag is fixed at issue time, only the first check can be
held, the count must be non-zero and at most `NUDGE_MAX_WRONG` (2). The second check
always reveals, so a client that simply re-POSTs unchanged gets the answer.

Because a number can be checked more than once, a row in `practice_attempts` is a
**check**, not a number — see `task_id` / `try_no` / `held_back` there, and `practice_day`,
which groups by `task_id` so a corrected number counts once.

Signals published after every check, and again at local midnight so a new day reads 0:
`practice.<subject>.numbers_right_today` (corrections included),
`.numbers_first_time_today` (clean first goes only), `.numbers_tried_today`,
`.reversals_today`.

### AdGuard custom rules — `api/routes_actions.py`

`RuleBody{rule: str}` — AdGuard filtering syntax. All three share `_adguard_rules_payload`.

| Method | Path | Does | Body | Response | Non-200 |
|---|---|---|---|---|---|
| GET | `/api/adguard/rules` | List AdGuard's user filtering rules. | — | `{rules: list[str], enabled: bool}` — `enabled` is `status.protection_enabled`, i.e. whole-network protection, not the state of the rule list. | — |
| POST | `/api/adguard/rules` | Add one rule. | `RuleBody` | Same payload, re-read after the write. | **502** via `_mutate` |
| DELETE | `/api/adguard/rules` | Remove one rule. | `RuleBody` (**required JSON body on a DELETE**) | Same payload | **502** via `_mutate` |

### Non-`/api` routes — `main.py` and `api/ws.py`

| Method | Path | Does | Response | Non-200 |
|---|---|---|---|---|
| GET | `/` | The SPA shell, with `/static/css/app.css` and `/static/js/app.js` URLs stamped `?v=<mtime>`. Nothing sets `Cache-Control` on `/static`, so a browser guesses days for a file that hasn't changed in a while; stamping makes a changed file a different URL, so an upgrade lands the moment the container restarts. Served `Cache-Control: no-cache`. Open to a signed-out visitor — the SPA renders itself read-only. | HTML | **303** to `/login` only when `WARDEN_PUBLIC_VIEW=0` and the cookie is missing |
| GET | `/login` | Sign-in page. `?next=<path>` is carried through the form and must start with a single `/` (anything else falls back to `/`). | HTML | **303** to `next` when already signed in |
| POST | `/login` | Check credentials from a urlencoded form (`username`, `password`, `next`, parsed by hand with `parse_qs`, not a pydantic body). Audits `sign_in` as `user:<name>`, or `sign_in_failed` (ok=false) with the attempted username. Consecutive failures stall the next attempt (`Auth.failure_delay()`). | **303** to `next` plus the `warden_session` cookie — httponly, samesite=lax, `max_age` ~10 years | **401** with the login page re-rendered and an error |
| GET | `/logout` | Clear the cookie. | **303** to `/` (or `/login` when `WARDEN_PUBLIC_VIEW=0`) | — |
| GET | `/healthz` | Liveness. Public — exempt from the auth middleware. | `{ok: true, adguard_mode}` | — |
| WS | `/ws` | Live push. Subscribes to the EventHub, primes the client with `{type:"state", snapshot, holds}` (or `{type:"error", detail}` if the snapshot fails — a broken snapshot must not abort the connection) and `{type:"signals", signals}`, then forwards every published event as JSON. Producers are `ctx.after_change` (`type:"state"`), `ctx.audit` (`type:"audit"`) and `ctx.emit_signal_update` (`type:"signal"`). | JSON frames | **close 1008** when `Auth.can_view` fails — HTTP middleware doesn't see websockets, so the gate is enforced inside the handler. It gates on *viewing*, not control: the socket only ever pushes, so a signed-out viewer keeps live updates |

### Call-outs

**DELETE with a required JSON body** — two routes, both of which will 422 on an empty
DELETE:

- `DELETE /api/devices/unblock` takes `{client, services}` (empty `services` = all), and
  `DELETE /api/devices/ignore` takes `{key}`.
- `DELETE /api/adguard/rules` takes `RuleBody`.

`DELETE /api/automations/{id}` and `DELETE /api/sources/{key}/target` take no body — the latter
uses a `week_start` query param.

**Deliberate "200 with ok:false"** rather than an error status:

- `POST /api/automations/{id}/run` whatever the rule decides: the `evaluation.status`
  (`acted`, `noop`, `undecided`, `refused`, `unresolved`, `error`, …) is the answer.
- `POST /api/hosts/services/{sid}` when the SSH command runs but exits non-zero: `{ok:
  false, detail}`. Only a transport-level exception is a 502.
- `POST /api/sources/{key}/run` when collection fails: a `SourceRun` with `ok=false`.
  `_collect_and_store` captures every failure into a failed run and never raises, so a
  scheduler tick can't crash the loop — and the manual route inherits that.
- `POST /api/actions/quick/{aid}` when some flips fail: still a 200 snapshot, with the
  failures in the audit log only.

**Routes with no caller in the SPA** (`web/static/js/app.js` reaches the API only through
the `API` wrapper at line 155, base `/api`):

| Route | Note |
|---|---|
| `GET /api/llm` | The Activity feed shows LLM lines from `/audit` and opens transcripts via `/llm/{id}`; the listing endpoint is unused. |
| `GET /api/actions/quick` | The dashboard builds its buttons from `config.quick_actions` instead, so the `affects` expansion this route computes is never displayed. |
| `POST /api/actions/client` | A whole device on (= every service unblocked until the reset, via `DeviceUnblocks`) or off. The UI uses `/devices/unblock`; the engine's `set_client` action calls `ctx.adguard.set_client` directly — so it is API-only surface. |
| `GET`/`POST`/`DELETE /api/adguard/rules` | The whole custom-rules area is unreachable from the UI; only compiled `add_rule`/`remove_rule` rule actions exercise the underlying service methods. |
| `GET /api/sources/{key}/history` | No caller. |
| `GET /api/sources/{key}/documents` | No caller — the newsletter digests surface through `/api/reminders` instead. |
| `GET /api/signals/{key}/history` | No caller. |
| `GET /api/hosts/{name}/discover` | A first-run helper, run by hand. |


---

## Live updates

Warden pushes state to the browser over a single WebSocket at `/ws` (mounted with no `/api`
prefix). The socket is one-way: the server never calls `receive`, and the client never sends
— a client that goes away is noticed on the next send, which raises and drops through to
cleanup.

### Handshake

1. The endpoint checks the session cookie itself, before `accept()` — HTTP middleware never
   sees a WebSocket scope, so the gate has to live in the endpoint. A bad or missing cookie
   gets `close(code=1008)` (policy violation) with no accept.
2. `accept()`, then `ctx.events.subscribe()` — a fresh queue on the `EventHub`.
3. Priming messages, in order:
   - `state` — `await ctx.adguard.snapshot()` plus `_holds(ctx)`. If the snapshot raises, an
     `error` message is sent instead and the connection stays up; a broken AdGuard must not
     cost you the live link.
   - `signals` — every signal currently in the bus (`ctx.bus.all()`).
4. Then a loop: `await q.get()` → `send_json(event)`, forwarding hub events verbatim until
   the socket closes. `unsubscribe(q)` runs in `finally`.

Client side (`web/static/js/app.js`): connects to `ws(s)://<host>/ws`, reconnects with a 1s
backoff multiplied by 1.7 up to 15s, and while the socket is down polls `GET /api/state`
every 5s.

### Event types

Every message is a JSON object with a `type`. These are all of them.

| `type` | Published by | Payload |
|---|---|---|
| `state` | `ws.py` priming; `ctx.after_change(reason)` | `snapshot` (`StateSnapshot`), `holds`, plus `reason: str` — only on the `after_change` copy; the priming message has no `reason` |
| `signals` | `ws.py` priming only | `signals`: array of `Signal` |
| `signal` | `ctx.emit_signal_update(key)` | `signal`: one `Signal` |
| `audit` | `ctx.audit(...)` | `entry`: one `AuditEntry` |
| `reminders` | `ReminderBuilder`, when a background message read finishes | `reason: "message reading finished"` — no data; a nudge to refetch |
| `error` | `ws.py` priming failure; `after_change` failure | `detail: "snapshot failed: <exc>"` |

`signals` (plural) is never published to the hub — it is only ever the priming message, so a
client sees it exactly once per connection.

Payload shapes:

- **`snapshot`** — `adguard` (`reachable`, `mode` `live|fake`, `version`,
  `protection_enabled`, `url`, `detail`), `groups[]` (`name`, `tag`, `services[]` of
  `ServiceToggle`, `clients[]` of `ClientState`, `all_blocked`), `updated_at`.
- **`holds`** — a map keyed `"<group>/<service>"` → `{state, since, expires_at}`, built from
  the active pins. Identical shape in the priming message and in `after_change`.
- **`Signal`** — `key`, `value` (bool | number | string), `type`, `source`, `subject`, `at`,
  `meta`.
- **`AuditEntry`** — `id`, `at`, `actor`, `action`, `target`, `detail`, `ok`, `ref` (e.g.
  `llm:42`, a pointer to the stored transcript).

### What the client does with each

| `type` | Handling |
|---|---|
| `state` | Replaces `store.holds` when present, applies the snapshot, re-renders the dashboard |
| `signals` | Upserts by key; re-renders only if the Sources view is open |
| `signal` | Upserts, patches the weekly-target "today" figure from the signal rather than refetching the target, patches the value in place on Sources so simulate inputs survive |
| `audit` | Prepends to the feed, capped at 300 rows |
| `reminders` | Reloads the Reminders view, and only if it is the one on screen |
| `error` | Toast |

The `switch` has no `default` and the `JSON.parse` is wrapped in a bare `try`/`catch`, so an
unknown type or malformed frame is silently ignored.

### Slow clients

`EventHub.subscribe()` hands out an `asyncio.Queue(maxsize=100)` per socket. `publish()`
walks a copy of the subscriber set and uses `put_nowait`; on `QueueFull` it swallows the
event — drop rather than block, since a producer here is an action or the rules engine and
blocking it on a stalled browser would stall the house.

Drops are per-client and silent: there is no sequence number, ack or backfill. A dropped
`state` repairs itself, because the next one carries a whole snapshot. A dropped `audit` or
`signal` is gone for that client until it reloads the view (the Activity view refetches `GET
/api/audit?limit=100`).

The WebSocket endpoint is the only subscriber to the hub.

## Authentication — two tiers

**Anyone may look, an account may change.** Off entirely unless at least one account is
configured, so Warden runs open out of the box. Everything is stdlib `hmac`/`hashlib` — no
dependency, no session store, no user table.

### Accounts

`WARDEN_USERS="cliff:pw1, Claire:pw2"` — comma-separated (newlines also accepted), split on
the **first** colon, so a password may contain colons but not commas. Entries with no colon,
no password, or a username outside `[A-Za-z0-9._-]{1,64}` are dropped with a `log.warning`
rather than producing an account nobody can use (`parse_users`). `WARDEN_USERNAME` /
`WARDEN_PASSWORD` add one more account (`setdefault`, so `WARDEN_USERS` wins on a clash).

Accounts are held keyed by casefolded username → `(display name, password)`, so `Cliff` and
`cliff` are the same account and the display spelling is what the audit log shows.
`Auth.enabled` is `bool(accounts)`; with it false the middleware is a no-op, `can_control`
and `can_view` are always `True`, and `user_for` is always `None`.

### The three questions

| Method | Answers |
|---|---|
| `user_for(cookies)` | Which account is signed in, or `None`. |
| `can_control(cookies)` | May this request change something? `True` when auth is off. |
| `can_view(cookies)` | May it see the state? `True` when auth is off **or** `public_view`. |

`check_cookies` is kept as an alias of `can_control` — it always meant "may this act".

### Cookie

- Name: `warden_session`.
- Value: `<casefolded username>.<hmac-sha256 hexdigest>`, the HMAC taken over
  `"warden|<username>|<sha256(that account's password)>"`, keyed by
  `sha256(WARDEN_SECRET or "warden|" + every "user:password" sorted and joined)`.
- The password stamp inside the signed message is what makes revocation per-account: with
  `WARDEN_SECRET` pinned, changing one person's password changes only their signature.
- Verified by recomputing and `hmac.compare_digest`; an unknown username yields no signature
  at all and so authenticates nobody, whatever the hex says.
- Set on a successful `POST /login`: `max_age=10*365*24*3600` (~10 years), `httponly`,
  `samesite="lax"`, `path="/"`. No `Secure` flag — it has to work over plain HTTP on the LAN.
- The token holds no timestamp or nonce, so nothing expires it server-side; the ~10-year
  max-age is the whole lifetime, deliberately "practically forever" so a reboot never signs
  the household out.

### Sign-in throttle

`Auth.failure_delay()` returns `0` for the first three consecutive failures, then a doubling
wait capped at 8s, reset by any success (`note_attempt`). Counted **globally**, not per-IP:
behind docker bridge networking every request arrives from the gateway address anyway, and a
global count is the one a scripted guesser cannot sidestep by changing device. `main.py`
awaits the delay *before* checking the credentials.

### Public paths

Exact: `/login`, `/logout`, `/healthz`, `/favicon.ico`. Prefix: `/static/`.

### Signed-out behaviour, with accounts configured

| Request | Response |
|---|---|
| `GET` on `/api/*` (except the admin reads below) or `/ws` | served |
| `GET /api/llm`, `/api/llm/{id}`, `/api/hosts/{host}/discover`, `/api/attempts` | `401` |
| Any `POST`/`PUT`/`PATCH`/`DELETE` on `/api/*` | `401 {"detail": "read-only — sign in to change anything in Warden"}` |
| Any non-`/api` path | `303` to `/login?next=<path>` |
| Anything at all, when `WARDEN_PUBLIC_VIEW=0` | `401` / `303` as above |

The `/api` vs page split exists so a fetch from the SPA gets a status it can act on instead
of a login page's HTML. The admin-only reads are there because they are not "the current
status of things": `/api/llm*` returns the verbatim prompts and replies, which quote the
household's school messages, `discover` runs commands on the NAS over SSH, and
`/api/attempts` is what every device in the house has been looking up. The same reads are
shut to a kid account.

The `path == "/ws"` branch is close to dead: `make_auth_middleware` is installed with
`app.middleware("http")`, which never runs for a WebSocket scope. It fires only for a plain
HTTP request to `/ws` (a `curl` with no upgrade headers). Real handshakes are gated inside
the endpoint, on `can_view`, and get close code `1008`.

### Attribution

The middleware stashes the signed-in account on the request (`scope["state"]["warden_user"]`)
on **every** request, gate or no gate, so route handlers have one place to ask.
`auth.actor(request)` turns that into the audit `actor`: `user:cliff`, or a bare `user` when
no accounts are configured. Every mutating route uses it, and the Activity feed's badge
colouring already splits an actor on `:`, so a named actor keeps the "user" colour.

`routes_actions._requester` — the human-readable half of the protection-off audit line — now
puts `"<account> (signed in)"` first, ahead of the self-declared device name, because it is
the one part that had to be proved rather than typed. The "say who you are" refusal applies
only when nobody is signed in; the reason gate and the streaming-excuse filter apply always.

### Other routes

- `GET /login` with a valid cookie redirects to `next` (303). With auth disabled nobody can
  ever be signed in and `check_credentials` always returns `None` — the login form is
  unusable, correctly, since nothing needs it.
- `POST /login` with wrong credentials re-renders the form with status `401`.
- `next` is only honoured when it starts with a single `/`; anything else becomes `/`, so
  the parameter cannot bounce a signer-in off to another host.
- `GET /logout` deletes the cookie and redirects to `/` (the read-only view) — or to
  `/login` when `WARDEN_PUBLIC_VIEW=0`. It only clears the browser's copy; the token stays
  valid, as there is no server-side revocation, so a cookie captured elsewhere survives a
  logout.

### What invalidates existing cookies

The signing secret is `sha256(WARDEN_SECRET)` if set, otherwise `sha256` of every
`user:password` pair sorted and joined. The per-account signature additionally stamps that
account's own password. So:

- With `WARDEN_SECRET` **unset**: changing, adding or removing *any* account's password
  rotates the derived secret and invalidates *every* issued cookie.
- With `WARDEN_SECRET` **set**: changing one account's password invalidates only that
  account's cookies. Removing an account invalidates its cookies (no account, no signature)
  and leaves everyone else signed in.
- Changing, setting, or unsetting `WARDEN_SECRET` itself invalidates everything.

Nothing else does — not a restart, not a redeploy, not logout.


---

## Rules

One engine: `warden/rules/v2/engine.py` (`RuleEngine`, `ctx.engine`). A rule is stored as an
`Automation` (`warden/rules/v2/spec.py`) in the `automations` table — the whole spec as JSON,
with its latest `plan`, `verdict` and outcome bookkeeping in their own columns. Design and
history: `docs/rules-rework-PLAN.md`.

### The spec

| Part | Type | Modes | Decided by (written) | Runs as (picked) |
|---|---|---|---|---|
| trigger | `TriggerSpec` | `text` \| `picked` (+ optional guard: `guard_text` or `guard` expr) | `planner.py` → `Plan{next_at, watch, why}` | `at` / `cron` / `every` → cron arithmetic; `on_fact` → a watch |
| rule | `RuleSpec` | `always` \| `text` \| `picked` (expr tree) | `judge.py` → `Verdict{value: bool\|null, explanation, facts_used, missing}` | `expr.py`, three-valued |
| when_true / when_false | `OutcomeSpec` | `text` \| `picked` (selectors and/or literal actions) | `outcomes.py` → `Resolution{actions, reason}` | `SetSelector` expanded at fire time |

Written parts are re-read at every firing; nothing is compiled at save time.

### One firing (`RuleEngine.fire` → `_evaluate`)

1. A clock-driven firing (`time`, `manual`, `startup`, `replan`) of a rule that reads a
   source waits on `registry.ensure_fresh()`.
2. One `FactSnapshot` — every decision below sees the same instant.
3. Guard: false → `guarded`; undecided → `guard_undecided`. Neither reaches the rule.
4. Refuse (`refused`) if a fact the last verdict used comes from a non-live source.
5. Verdict (cached while its fingerprint — date, each fact's value, the hour only when the
   rule reads the clock — is unchanged). `null` → `undecided`, and **never** acts.
6. Refuse again on the facts this verdict actually used.
7. A fact-woken firing with `act_mode == "on_change"` whose verdict equals
   `last_acted_value` → `unchanged`.
8. Resolve the branch's outcome. A resolution error → `unresolved` (not marked as acted, so
   the next firing retries). Every model-offered action refused → also `unresolved`.
9. Apply through the dispatcher → `acted` / `noop` / `error`; or with `dry=True` (Test)
   → `would_act` / `noop`, recording nothing.

Every non-dry firing is persisted, re-planned, written to `automation_evaluations`, and
audited as `automation` with the verdict's explanation.

### Waking up

* Picked `at`/`cron` triggers get real cron jobs (`v2:cron:<id>:<n>`).
* `plan.next_at` gets a one-shot (`v2:plan:<id>`), re-armed after every firing, clamped
  5 min … 7 days, nudged 15 s out if overdue at restart.
* `plan.watch` (plus picked `on_fact` keys; `*` = whatever the rule reads) subscribes the
  rule to exactly those bus signals. A signal that is unchanged, or not watched, wakes
  nothing. Sources never call the engine directly.
* `replan_all` at 00:05 local; at startup, any enabled rule with no plan is planned.
* The planner is given `latest_verdict {value, at_local}` so wording like "stop once he is
  on track" can be honoured.

### Hold policy

`Automation.hold_policy()` — `holds` if set, else `reset` when the trigger's `act_mode()` is
`always` (a picked clock trigger) and `respect` otherwise. `reset` maps to the dispatcher's
`fired_by="reset"`, `respect` to `"signal"`.

### Actions — `warden/rules/dispatch.py`

| Variant | `kind` | Fields | Executed by |
|---|---|---|---|
| `SetServiceAction` | `set_service` | `group`, `service`, `state: ServiceState` | AdGuard — `ag.set_service` |
| `SetGroupAction` | `set_group` | `group`, `state` (`blocked` = all of the group's services off) | AdGuard — `ag.set_group`, or per-service writes when holds are in play |
| `SetClientAction` | `set_client` | `client`, `state` | AdGuard — `ag.set_client` |
| `SetClientServiceAction` | `set_client_service` | `client`, `service`, `state` | AdGuard — `ag.set_client_service` |
| `SetProtectionAction` | `set_protection` | `enabled: bool` | AdGuard — `ag.set_protection` (whole network) |
| `AddRuleAction` / `RemoveRuleAction` | `add_rule` / `remove_rule` | `rule: str` | AdGuard |
| `SetHostServiceAction` | `set_host_service` | `service` (`ManagedServiceConfig.id`), `running: bool` | hosts — `ctx.hosts.set_running` |

`Dispatcher.execute(action, fired_by, who)` validates targets against config first
(`_require_group`, `_require_service`, `_require_client` — resolved against
`ag.resolve_clients()`, because a device can join a group by tag), then:

* `reset` — pins are cleared **before** the write; clearing afterwards meant a transient
  AdGuard error stranded the pin.
* `signal` — held switches are spared and reported in the note.

Holds apply to `set_service`, `set_group` (partial) and `set_host_service` (keyed
`("_host", service)`). `Outcomes.apply` skips any write that would change nothing
(`needs_change`), so an outcome is idempotent in code, not by prompt.

A model-resolved action must carry `state` exactly `"blocked"` or `"allowed"`; anything
else is refused and reported, never read as `allowed`.

The dispatcher also owns quick-action reverts (`arm_quick_revert`, in-memory by design).

### Offline parsing

`RuleCompiler.compile_fallback(text)` (`warden/rules/compiler.py`) reads a plain clock +
allow/block sentence into a `CompiledRule`; `describe.from_parsed` turns that into a draft
with a picked trigger, `rule: always` and a picked outcome. The splitter uses it when there is
no model, and first boot uses it to seed `warden.yaml`'s `rules:` — a seed it cannot read
arrives disabled with its sentence in the rule box. `RuleCompiler` is otherwise the model
client (`complete_json`, journalled verbatim).

## Writing a source adapter

A source is anything Warden can log into and read. An adapter does two mechanical jobs —
fetch + normalise to `Item[]`, derive `Signal[]` — plus assemble a free-form `state` dict
for the LLM rule evaluator. It decides nothing: relevance, summarisation and what to flip
belong to the hub.

Everything lives in `warden/adapters/<name>/`. The hub side is `SourceRegistry`
(`warden/adapters/registry.py`); the contract is `warden/adapters/base.py`.

### The ABC

```python
class SourceAdapter(abc.ABC):
    manifest: AdapterManifest                       # class attribute; subclasses set it

    @abc.abstractmethod
    async def authenticate(self, ctx: SourceContext) -> dict[str, Any]: ...
    @abc.abstractmethod
    async def collect(self, ctx: SourceContext, session: dict[str, Any]) -> CollectResult: ...
    @abc.abstractmethod
    async def healthcheck(self, ctx: SourceContext) -> HealthResult: ...
```

| Method | Contract |
|---|---|
| `authenticate(ctx)` | Establish a session; return a persistable/refreshable blob (may be `{}`). The three shipped adapters return `{"mode": "live" \| "fixtures", ...}` and put a human-readable `"warning"` on the fixtures branch; `collect` reads it back. |
| `collect(ctx, session)` | Fetch since `ctx.since_cursor`, normalise to `Item[]`, derive `Signal[]`, build `state`. |
| `healthcheck(ctx)` | Cheap liveness/structure check. **No caller anywhere in the repo** — all three adapters implement it, nothing invokes it. Implement it (the ABC requires it) but nothing depends on the result. |

`manifest` is a plain annotation, not an abstract property: omitting it fails later, at `GET
/api/sources`, not at discovery. Keep the adapter stateless — the hub owns cursors and
state.

### SourceContext

Assembled fresh per run by `SourceRegistry._build_context`.

| Field | Type | Source of the value |
|---|---|---|
| `source_key` | `str` | the `sources:` map key. Set, but no shipped adapter reads it. |
| `subject` | `Optional[str]` | `sources.<key>.subject` — the child the run is about |
| `secrets` | `dict[str, str]` | `resolve_secrets()`: logical name → `os.getenv(env_var, "")`. Values may be empty strings. |
| `options` | `dict[str, Any]` | `sources.<key>.options`, **plus** the hub-resolved weekly target (see below) |
| `since_cursor` | `Optional[str]` | `kv["cursor:<key>"]`, whatever the last run returned as `next_cursor` |
| `fixtures_dir` | `Optional[str]` | `<adapter package>/fixtures`, recorded at discovery |
| `live` | `bool` | the `live` argument if given, else `True` |

`has_secrets` (property) is `bool(secrets) and all(secrets.values())` — every declared
secret present and non-empty. `fixtures_path()` returns `Path(fixtures_dir)` or `None`.

`live` defaults to `True` because Atom authenticates from a captured Google session rather
than secrets, so `has_secrets` is a poor gate for "can this run for real". Fixtures
therefore only happen when a caller explicitly asks for `live=False`.

### CollectResult

| Field | Default | Meaning |
|---|---|---|
| `ok` | `True` | run succeeded. Recorded on the `SourceRun` and gates the rule sweep. |
| `live` | `False` | data came from the real source, not fixtures |
| `items` | `[]` | normalised `Item[]`, deduped centrally on `external_id` |
| `signals` | `[]` | derived `Signal[]` |
| `state` | `{}` | the "state of play" the rules reasons over |
| `next_cursor` | `None` | opaque; stored only when not `None` |
| `detail` | `""` | one-line summary for the run log and the Sources card; the hub synthesises one if empty |

The hub persists items, signals and state **without checking `ok`**, so a failed result must
carry nothing: return a bare `CollectResult(ok=False, live=False, detail=...)`. An empty
`state` is what leaves `kv["state:<key>"]` untouched, which is what "kept the previous data"
actually means.

#### `state` — the LLM's view

`state` goes into `kv["state:<key>"]` verbatim and reappears under `sources.<key>` in the
judge's slice of the `FactSnapshot` (`warden/rules/v2/facts.py`). It is free-form; put structured facts
there rather than only in prose items. Atom's carries `today`, `week_to_date` (with a nested
`target` block), `last_active_day`, `recent_days_minutes`, `assignments_parent_set`,
`attainment`, `recent_mock_tests`.

Two hub conventions attach to it:

- **`state["data_quality"]` is mandatory in practice.** Shape: `{"live": bool,
  "collected_at": <iso>, "note": <str>}`. `FactSnapshot.stale_among()` treats a source whose stored `data_quality.live` is not
  exactly `True` as untrustworthy, and any rule whose facts come from it is **refused**
  (nothing applied). A new adapter that stores state without it silently freezes every rule
  that reads it. `list_sources()` reads the
  same two fields for the red "Not live data" banner.
- **Change detection strips clocks.** `Db.record_state_snapshot` hashes the state with
  `now`, `collected_at`, `fetched_at` and `generated_at` removed at any depth, and archives
  a snapshot only when the hash moves. It also feeds the verdict cache
  (`db.latest_state_hash`): put a timestamp anywhere else in `state` and every poll looks
  like a change, so no verdict is ever re-used.

The hub also injects `state["documents"]` before storing, if any items carried readable
attachments (below).

#### Items and signals

`Item` (`warden/models.py`): `source_id`, `account_id="default"`, `subject_ids`,
`external_id`, `kind`, `title`, `body_text`, `occurred_at`, `due_at`, `audience_tags`,
`url`, `attachments`, `raw`, `fetched_at`. `external_id` must be stable across runs —
`save_items` is `INSERT OR IGNORE` on it, and that is the entire dedupe mechanism. `raw` is
kept whole for the LLM. `audience_tags` is read by the reminders page and the UI;
`subject_ids` is stored but nothing in the hub reads it back.

`Signal`: `key`, `value`, `type` (`bool|number|string`), `source`, `subject`, `at`, `meta`.
Signals go onto `SignalBus`, which computes the edge
(`init|same|becomes_true|becomes_false|changes`) that rule triggers match on, so the value
type matters — a bool signal must be a real bool. A signal also needs a `signals:` entry in
`config/warden.yaml` to get a `describe` string in the evaluator prompt and a declared type
for `POST /api/signals/emit`.

#### Attachments the hub can read

If an item's `raw["_files"]` holds `[{"key", "path", "name", "ext", ...}]` entries pointing
at downloaded files, `DocumentReader.process_items` reads any PDF among them and the digests
land in `state["documents"]`. Adapters only fetch files; interpreting them is the hub's job,
and a failure there never fails the run — an unread newsletter is a gap, not an outage.

### HealthResult

`ok: bool = True`, `detail: str = ""`. Nothing calls `healthcheck()`.

### AdapterManifest and manifest.json

```python
class AdapterManifest(BaseModel):
    id: str
    display_name: str
    version: str = "1.0.0"
    auth_type: str = "form_login_session"    # form_login_session | api_key | none
    capabilities: list[str] = []
    secrets_required: list[str] = []
    emits_signals: list[str] = []            # signal keys this adapter can emit
```

Every shipped adapter parses its own file at class-definition time:

```python
class Adapter(SourceAdapter):
    manifest: AdapterManifest = AdapterManifest.model_validate_json(
        _MANIFEST_PATH.read_text(encoding="utf-8"))
```

So a malformed `manifest.json` fails discovery, not collection. `id` and `display_name` are
required; everything else defaults. Extra keys are ignored (the historical spec's
`schedule_hint` has no field). `auth_type` is a free string — Atom ships
`google_sso_session`, outside the documented three.

The manifest is advertisement only. `list_sources()` returns it under `manifest`
(substituting `<subject>` in `emits_signals` for display), and nothing — not the API, not
the web UI, not the rules engine — reads `capabilities`, `secrets_required` or
`emits_signals`. Nothing validates that what the adapter emits matches what it declares;
Weduc emits `weduc.<subject>.lunch_booked_tomorrow` on live runs and does not declare it.

`manifest.id` is not the identity the hub uses: `sources.<key>` is the identity and
`sources.<key>.adapter` is the package name.

### Fixtures and `SourceContext.live`

Every adapter MUST run in fixture mode: with no secrets and no browser it loads saved
captures from `fixtures/` and still returns items, signals and state, so the whole app demos
offline. The registry records `<adapter package>/fixtures` at discovery and hands it over as
`ctx.fixtures_dir`; ParentPay and Weduc read it through `ctx.fixtures_path()`, Atom uses its
own `_HERE / "fixtures"`.

Fixtures are dated samples, so keep them from going stale: Atom re-stamps any island flagged
`today` with a real now-ish time; ParentPay stores days as offsets from today.

A fixtures run returns `ok=True, live=False` with a `data_quality.note` that says so in
capitals — `"SAMPLE DATA — offline fixtures, not Luke's real progress"`. That combination is
exactly what makes the evaluator refuse to act.

### The hard rule: a failed live run returns `ok=False` and never substitutes fixtures

From `CollectResult` in `base.py`:

> Did this data actually come from the live source? Fixtures are for demoing with no
> credentials — they must never be mistaken for real data by the rules engine, which flips
> real network switches. An adapter asked for a LIVE run that fails must report `ok=False`
> rather than quietly substituting the sample.

From the Atom adapter's `collect`, on the live-fetch exception path:

> Do NOT fall back to fixtures here. This used to look like a successful run carrying sample
> data ("5 islands all-time" against a real 403), and a rule acted on it — keeping
> streaming blocked after Luke had actually done his work. A failed live fetch is a failure,
> and the last known-good state stays untouched.

And the engine's refusal (`FactSnapshot.stale_among`), the backstop:

> Rules flip real network switches, so they must never run on the offline sample.
> This is not hypothetical: an expired Atom session made the adapter serve fixtures ("5
> islands all-time" against a real 403), the run was logged as a success, and the rule kept
> the kids blocked after Luke had finished his work.

The three-branch shape every adapter's `collect` follows:

```python
if session.get("mode") == "live":
    try:    return await self._collect_live(ctx, subject)
    except Exception as e:
        return CollectResult(ok=False, live=False, detail=f"live fetch failed (…) — kept the previous data rather than substituting fixtures")
if ctx.live:               # live was asked for, authenticate() could not deliver
    return CollectResult(ok=False, live=False,
                         detail=session.get("warning") or "…refusing to pass fixtures off as real")
return self._collect_fixtures(ctx, subject, warning=session.get("warning", ""))
```

ParentPay words its own failure `"…rather than reporting no bookings"` — for that source the
dangerous lie is absence, not stale numbers.

### Discovery and fault isolation

`SourceRegistry.start()` walks `config.sources` and, per entry, imports
`warden.adapters.<source.adapter>.adapter` and instantiates `getattr(mod, "Adapter")()`. So
the required layout is a package with an `adapter.py` exposing a class literally named
`Adapter`; re-exporting it from `__init__.py` is optional (ParentPay does not).

Each discovery is wrapped: a broken adapter is recorded in `_errors[key]` and logged, never
raised — "a broken adapter must not sink the others". The error surfaces as `error` on that
source's `list_sources()` row, and the source is simply not scheduled. `_require_adapter`
retries discovery lazily on the next run, so a fixed adapter recovers without a restart
(though `_errors` is only ever written during `start()`, so a stale error string can outlive
the fault).

Run-time faults are isolated too: `_collect_and_store` catches every exception, writes a
failed `SourceRun` and returns it, so a scheduler tick can never crash the event loop.

### Scheduling

Sources with `enabled`, a `schedule` and a discovered adapter get an APScheduler job:

```python
CronTrigger.from_crontab(source.schedule, timezone=settings.tz)
add_job(self.run_source, trigger, args=[key], kwargs={"scheduled": True},
        id=f"source:{key}", replace_existing=True,
        coalesce=True, max_instances=1, misfire_grace_time=300)
```

Standard five-field crontab in the configured timezone. An invalid expression is logged and
that source goes unscheduled — it does not fail discovery. **Nothing runs on boot**;
scheduling only arms future ticks. A run is always a cron tick, an operator/API "run now",
or `ensure_fresh` deciding a poll is overdue.

`scheduled=True` marks the cron tick and makes it *skip its own scrape* when the tick is
already covered: it joins an in-flight collection, or takes the last run if that run
succeeded, then goes straight to the evaluation sweep. Twin scrapes at :05 and :08 every
hour bought nothing and doubled the load on the session. Only a **successful** last run
counts as covering the tick — the tick is the retry cadence, so a failure must not freeze
the hour. Manual "Run now" keeps `scheduled=False`: an operator asking for a run gets one.

### One collection in flight per source

`_inflight: dict[str, asyncio.Task]`, keyed by source. `collect_now` → `_collection_task`
returns the existing task if one is running, so a cron tick, a waiting rule and a "run now"
that land together join the same run instead of racing three scrapes. `collect_now` wraps
the await in `asyncio.shield`, so a caller that gives up on its own timeout cannot abort a
scrape everyone else is waiting on. The done-callback removes the entry only if it is still
the same task.

Joining ignores the joiner's `live` argument — pressing "Fixtures" while a live collection
is running returns the live run.

`collect_now` collects and persists only; it must never call back into the rules, or
`evaluate → wait for data → evaluate` becomes a cycle. Rules hear about new data only
through the signals it emits.

### `ensure_fresh()` — the collect-before-evaluate barrier

```python
async def ensure_fresh(self, timeout: Optional[float] = None) -> list[str]
```

Called by `RuleEngine._await_collection` before a clock-driven look at a rule that reads a
source — data first, decisions second. It blocks until every enabled source's stored data is
as current as its schedule says it should be:

- a collection already in flight is awaited (the common case — the hourly poll and a rule's
  own wake-up are both anchored to the hour);
- a source whose scheduled poll has come round with no run to show for it is collected now,
  and awaited.

Sources are done **one at a time**: they are scrapes, and two browser logins at once is a
worse failure than a few seconds of extra wait. Each is bounded by `timeout`, default
`settings.collect_wait_sec` (`WARDEN_COLLECT_WAIT_SEC`, 180s); on expiry the rule
judges the data already stored and leaves the collection running. Returns the keys waited
on.

`_collection_due` compares the last **attempted** run against the previous cron fire, plus a
5-second `_DUE_LEAD` so a rule waking on the hour cannot win the race against the source job
scheduled for the same instant. Attempted, not succeeded, so a failing source (expired
session, site down) is not hammered by every rule evaluation between ticks. Known and
accepted: during the DST fall-back's repeated wall-clock hour the previous fire computes an
hour early, so hourly data can be judged fresh at two real hours old.

Ordering, stated at the top of `registry.py`: collection completes before rules are
evaluated, always. A rule evaluated mid-collection is judging the previous cycle's data,
which shows up as the rule acting a whole cadence late.

### The run pipeline

`run_source(key, live=None, scheduled=False)`:

1. if `scheduled` and not due — join in-flight, or reuse the last successful run; else
2. `collect_now(key, live)` → `_collect_and_store`:
   `start_run` → `authenticate` → `collect` → `save_items` (dedupe on `external_id`) → per
   signal `bus.emit` + `emit_signal_update` → store `next_cursor` if not `None` → read
   documents → merge into `state` → store `state` → `record_state_snapshot` → `finish_run` →
   `audit` → `after_change("source")`
The registry never calls the rules engine. The signals emitted in step 2 are the only
channel: the engine wakes exactly the rules whose plan watches a signal that changed.

Documents are read **before** the state is stored, so their digests land in the same
state-of-play the rules reason over rather than a cycle behind.

### The per-week target round-trip

The hub owns the weekly workload target so adapters stay stateless.
`SourceRegistry.get_target(source, week=None)` resolves, in precedence order:

1. **override** — `kv["target:<source>:<subject>:<week-monday>"]`, set by `PUT
   /api/sources/{key}/target` (`{islands, week_start?, note?}`);
2. **atom-published** — `published_target()`, read back out of the stored state at
   `state.week_to_date.target.published_by_atom`, and only if
   `state.week_to_date.week_starts_monday` matches the week asked for, since a snapshot from
   another week describes another week's plan;
3. **config-default** — `sources.<key>.options.weekly_island_target`, else `origin:
   "unset"`.

The winner is injected back into the adapter's context by `_options_with_targets` as
`options["weekly_island_target"]` + `options["weekly_island_target_origin"]`. The adapter
re-reads the source's own plan live and prefers it, so what travels in matters in two cases
only: an override, which must beat the plan, and a run that could not fetch the plan, which
then keeps the last good number instead of falling back years. Atom's `_resolve_target`
implements exactly that precedence.

`set_target` / `clear_target` (`PUT` / `DELETE /api/sources/{key}/target`) both call
`refresh_after_target_change(key)`, which fires a
background re-collection — nothing in the data moved but the bar did, and the daily share is
derived from the weekly number, so the new target must bite now rather than at the next
hourly poll. The task is held in `_background` so the loop cannot garbage-collect it
mid-run.

`GET /api/sources/{key}/target` adds `today`, read back out of the same stored state
(`week_to_date.target.todays_requirement`) rather than recomputed, so the API and the
`daily_complete` signal cannot drift apart. The UI treats a 404/absent target as "this
source has no target concept" — the round-trip is opt-in, and a new adapter gets it only by
publishing `week_to_date.target.published_by_atom` (with a `total`) in its state under those
exact key names.

### Adding a source, end to end

1. **Recon first.** Capture the session by hand and record the XHRs the site's own app
   makes, so the adapter can hit JSON rather than scrape a DOM.
   `warden/adapters/weduc/login.py --recon` and `warden/adapters/amazon/login.py` are the
   pattern; `warden/adapters/amazon/` is a recon tool and nothing else — no adapter, no
   manifest, no config entry.
2. **`warden/adapters/<name>/__init__.py`** — may be empty.
3. **`warden/adapters/<name>/manifest.json`** — at minimum `id` and `display_name`; parsed
   at import, so a bad one fails discovery.
4. **`warden/adapters/<name>/login.py`** if the site needs a browser once. All three shipped
   sources capture a session once (`python -m warden.adapters.<name>.login`) into
   `data/<name>_state.json` and replay it headlessly with httpx thereafter, so the container
   needs no browser at collect time. If the site logs in with a username and password, make
   the adapter re-capture unattended (Weduc) rather than asking a human (Atom's Google SSO).
5. **`warden/adapters/<name>/fixtures/`** — a captured sample, dates relative or re-stamped
   so it never goes stale.
6. **`warden/adapters/<name>/adapter.py`** — `class Adapter(SourceAdapter)` with the
   manifest class attribute and the three methods. Emit `Item[]` with stable `external_id`s,
   `Signal[]`, and a `state` dict carrying `data_quality`.
7. **`config/warden.yaml`** — a `sources:` block (`adapter`, `display_name`, `enabled`,
   `schedule`, `subject`, `secrets:` mapping logical name → env var, `options:`), and a
   `signals:` entry per signal key with its `type` and a `describe` the evaluator will read.
8. **`.env`** — the env vars named in `secrets:`.
9. Restart. Check the Sources card: no red discovery error, "Run live" gives `ok` with a
   `live` detail line and no "Not live data" banner.
10. **Reference the signal in a plain-English rule.** No core changes.

Docker: `./data` is bind-mounted read-write so a freshly captured session file is a host
copy, and so a sliding cookie the adapter refreshes can be written back.

The one hub component that is *not* source-agnostic is the reminders page
(`warden/reminders.py`), which reads `state:weduc` and `state:parentpay` by name — a
new source appears in the rules engine and the Sources view automatically, but not there.


---

## AdGuard

Three files, one class the rest of Warden talks to:

| File | Role |
| --- | --- |
| `warden/adguard/client.py` | `AdGuardClient` — thin async httpx wrapper over the AdGuard Home REST API |
| `warden/adguard/fake.py` | `FakeAdGuard` — in-memory stand-in with the identical low-level surface |
| `warden/adguard/service.py` | `AdGuardService` — the public API; `Backend` protocol; `build_adguard()` |

`AdGuardService` is **pure**: it changes AdGuard state and returns view models, but never
audits and never pushes UI events. Callers (API routes, rules engine) wrap each mutation
with `ctx.audit(...)` then `ctx.after_change(...)`.

### REST endpoints

Verified live on **AdGuard Home v0.107.78**; the query-log reads on **v0.107.79**. HTTP Basic auth, credentials from `Settings`;
the auth tuple is keyed on the username alone, so an empty `ADGUARD_USER` means no auth
header at all regardless of `ADGUARD_PASS`. One lazily-opened `httpx.AsyncClient` per
`AdGuardClient`, `Timeout(10.0, connect=5.0)` — the short connect timeout keeps an
unreachable box from stalling boot or probe.

| Endpoint | Used by | Notes |
| --- | --- | --- |
| `GET /control/status` | `get_status` | `{version, protection_enabled, running, …}`; also the liveness probe |
| `GET /control/clients` | `get_clients`, `get_client`, `get_clients_payload` | `get_clients` returns the `clients` array only; `get_clients_payload` also returns `auto_clients` (`{ip, name, source}`, source rDNS/ARP/DHCP/etc/hosts/WHOIS, one name per address, often `""` for ARP) — the only per-device name for anything without a client of its own |
| `POST /control/clients/update` | `set_client_services` | body `{"name": <existing>, "data": <full client>}`; **overwrites the whole client** |
| `POST /control/clients/add` | `add_client` | body is a full client object |
| `GET /control/filtering/status` | `get_user_rules` | returns `(user_rules, enabled)` |
| `POST /control/filtering/set_rules` | `set_user_rules` | body `{"rules": [...]}`; **replaces the whole list** |
| `POST /control/protection` | `set_protection` | body `{"enabled": bool}`; whole-network |
| `GET /control/blocked_services/all` | `get_blocked_services_catalog` | `[{id, name, icon_svg, rules[], group_id}]` — 136 services on v0.107.78, 139 on v0.107.79; never hard-code the count |
| `GET /control/querylog` | `get_querylog(limit, older_than="")` | newest-first rows: the whole in-memory buffer (`size_memory`, default 1000), then the saved file, cut to `limit`. Only `limit` and, when catching up, `older_than` are sent. `older_than` must be a `time` AdGuard returned, **echoed verbatim** — its file seek matches an exact nanosecond or answers an empty page. Never `offset` (it lifts the 50k-line scan cap). Returns `{data, oldest}` |
| `GET /control/querylog/config` | `get_querylog_config` | `{enabled, interval (ms), anonymize_client_ip, ignored[], ignored_enabled}` — the ignore list does nothing while `ignored_enabled` is false |
| `GET /control/stats` | `get_stats` | 24h counters; `top_clients` is `[{address: lookups}, …]` |

**GET-merge-PUT** applies to the two endpoints that overwrite whole objects — despite the
name, both are POSTs:

- `set_client_services(name, services)` — GET the client, copy it, replace
  `blocked_services`, force `use_global_blocked_services = False` (per-service blocking only
  takes effect when the client is not deferring to the global list, so it is asserted on
  every write), POST the rest back intact. Raises `ValueError` if no client of that name
  exists.
- `add_user_rule` / `remove_user_rule` — GET `user_rules`, add or filter one entry, POST the
  entire list. Both are no-ops when the rule is already present/absent.

`set_protection` and `add_client` need no merge and write directly.

`Backend` (the protocol `service.py` codes against) covers `get_status`, `get_clients`,
`get_client`, `get_user_rules`, `set_client_services`, `add_client`, `set_protection`,
`add_user_rule`, `remove_user_rule`, `close`, and — read-only, for the query-log collector —
`get_blocked_services_catalog`, `get_clients_payload`, `get_querylog`,
`get_querylog_config` and `get_stats`. `set_user_rules` exists on both concrete backends but is
outside the protocol. `FakeAdGuard`'s query log, runtime clients and stats start **empty** and
nothing in Warden fills them, so an auto-mode boot that fell back to the fake never invents
traffic; its catalogue carries one stand-in rule (`||<id>.com^`) per configured service. `add_client` is in the protocol but
`AdGuardService` never calls it — provisioning happens out of band.

### Canonical service-state model

A service is **blocked** for a group when its id appears in `blocked_services` of the
group's clients, **allowed** otherwise. (`ServiceState.allowed` / `ServiceState.blocked`; in
UI terms ON = allowed, OFF = blocked.)

- `set_service` adds/removes one service id across the group's clients.
- `set_group` adds/removes **all** managed service ids — `config.services_for_group(group)`,
  i.e. every `ServiceConfig` listing that group in its `groups`.

In a `snapshot()`, for each group and each managed service, over `existing` = the group's
clients that are actually present in AdGuard:

```python
blocked_on = [c.name for c in existing if s.id in c.blocked_services]
blocked    = len(blocked_on) == len(existing)
ServiceToggle(
    state      = ServiceState.blocked if blocked else ServiceState.allowed,
    mixed      = bool(blocked_on) and not blocked,
    blocked_on = blocked_on if not blocked else [],
)
```

- **`state` stays binary and keeps its historical meaning** — blocked iff *every* existing
  client blocks. A group summary can therefore lie: one device under a timed unblock makes
  the whole card read `allowed` while the living-room TV is still blocked.
- **`mixed` carries the split** and `blocked_on` names the devices still blocking, so the UI
  shows the truth rather than the average. `blocked_on` is deliberately emptied when
  `blocked` is true, where it would be redundant.
- The reason the split rides alongside instead of becoming a third state: `state` is what
  the rules see. The resolver and `Outcomes.needs_change` (which skips a write that would
  change nothing) work against `{group, service, state}`.
  `mixed`/`blocked_on` are consumed only by the dashboard (`web/static/js/app.js`).
- **No clients in the group** — `existing` empty: `blocked = s.id in group.default_blocked`,
  i.e. fall back to configured intent; `blocked_on` stays `[]` and `mixed` stays `False`.
  Clients that are configured but absent from AdGuard are carried in `GroupState.clients`
  with `exists_in_adguard=False` and excluded from the vote.
- `GroupState.all_blocked` is `bool(toggles) and all(t.state is ServiceState.blocked ...)` —
  a group with no managed services is never `all_blocked`.

Example: kids group, `Asta iPad` blocks `youtube`, a second kids device does not →
`state=allowed`, `mixed=true`, `blocked_on=["Asta iPad"]`.

### Group membership

`_resolve_clients(raw_clients)` produces the managed set in two passes:

1. **Explicit** — every `ClientConfig` in `config.clients`, matched to AdGuard by exact
   `name`. These are claimed first and always win: a device named in config keeps its
   configured group, whatever tags it carries.
2. **Tag-discovered** — each remaining AdGuard client with a non-empty `tags` list joins the
   first group whose `match_tags` it carries **in full** (`set(g.match_tags) <= tags`).
   `[user_child, device_tablet]` means "a tablet belonging to a child", not "any tablet or
   any child's device" — a device-type tag alone never implies a group.

Groups are tried most-specific-first (`sorted(key=-len(match_tags))`; the sort is stable so
config order breaks ties), so a narrow group never loses a device to a broader one. Groups
with no `match_tags` are not candidates. A device joins **at most one** group, so it can
never receive conflicting writes.

Tag-discovered devices are fully managed: they are appended as real
`ClientConfig(discovered=True)` entries with `ids` copied from AdGuard, and every read and
write path uses the resolved list. `RuleEngine._require_client` validates against
`resolve_clients()` rather than config for exactly this reason. `discovered` propagates to
`ClientState.discovered` and `DeviceInfo.discovered` so the UI can show how a device got in.
`ClientConfig.subject` is only ever set on explicit entries — a discovered device has no
subject.

`FakeAdGuard` differs: it seeds one client per `config.clients` at construction and invents
nothing, so offline there is nothing to discover. Each seeded client gets `tags =
[group.tag]` when the group has one, but that name is already claimed by its explicit entry,
so the tag branch is dead unless something injects a tagged client through `add_client` at
runtime.

### Mode selection

`connect()` picks the backend once and is idempotent (`_connected`). Before it runs — and
after any failure — `_backend` is the fake and `mode == "fake"`, so every method is safe to
call before connect.

| `ADGUARD_MODE` | Condition | Backend |
| --- | --- | --- |
| `live` | none; no probe runs | live — an `AdGuardClient` is constructed on the spot |
| `auto` | `adguard_user` **and** `adguard_pass` both non-empty **and** `GET /control/status` returns without raising | live — the proven client is retained and reused |
| `auto` | either credential empty (probe short-circuits, no request sent) | fake |
| `auto` | probe raises anything at all | fake — the probe client is closed and discarded |
| `fake`, or any other value | — | fake |

Note the asymmetry: explicit `live` performs no credential check and no reachability check.
`close()` closes the live client if one exists and clears `_connected`, so a later
`connect()` re-runs selection.

`status()` catches every exception from `get_status()` and returns
`AdGuardStatus(reachable=False, mode, url, detail=str(e))` — an unreachable box is reported,
not crashed on. `FakeAdGuard.get_status()` returns `{"version": "fake-adguard",
"protection_enabled": …, "running": True}`.

### `AdGuardService` public surface

Attributes: `settings`, `config`, `url` (`settings.adguard_url`), `mode` (`"live" |
"fake"`), and `active_overrides: Callable[[], set[str]]` — the names currently exempt from
group writes. `main.py` points it at the DB (`lambda:
db.active_override_names(utcnow().isoformat())`); it is a callable rather than a set so the
service stays free of storage concerns and every write sees the live answer instead of a
stale copy.

| Signature | Honours overrides | Notes |
| --- | --- | --- |
| `build_adguard(settings: Settings, config: WardenConfig) -> AdGuardService` | — | module-level constructor |
| `async connect() -> None` | — | idempotent backend selection |
| `async close() -> None` | — | closes the live client only |
| `async status() -> AdGuardStatus` | — | never raises |
| `async list_clients() -> list[ClientState]` | — | managed devices only (config-named + tag-matched), flagged `exists_in_adguard` |
| `async resolve_clients() -> list[ClientConfig]` | — | membership as it stands right now; used for validation |
| `async list_devices(overrides: Optional[dict[str, Any]] = None) -> list[DeviceInfo]` | reports only | **every** device AdGuard knows, managed or not, so it is obvious why nothing is blocked on an unmanaged one; annotates each with its override from the passed map; sorted managed-first, then group, then name |
| `async snapshot() -> StateSnapshot` | reports only | status + one `GroupState` per configured group; the `mixed` split is how an exemption becomes visible |
| `async set_service(group: str, service: str, state: ServiceState) -> None` | **yes** | validates group and service, then `_apply` |
| `async set_group(group: str, state: ServiceState) -> None` | **yes** | all of `services_for_group` — the bedtime switch |
| `async set_client(client: str, state: ServiceState) -> None` | **no** | one named device; the path rules take |
| `async set_device_services(name: str, state: ServiceState) -> None` | **no, deliberately** | the override page's direct lever |
| `async set_protection(enabled: bool) -> None` | n/a | whole-network; overrides have no network dimension |
| `async list_rules() -> list[str]` | — | AdGuard user rules (the `enabled` flag is discarded) |
| `async add_rule(rule: str) -> None` | — | |
| `async remove_rule(rule: str) -> None` | — | |
| `async query_log(limit: int, older_than: str = "") -> dict` | — | `{data, oldest}`; read-only |
| `async query_log_config() -> dict`, `async stats() -> dict` | — | read-only pass-throughs |
| `async blocked_services_catalog() -> list[dict]` | — | AdGuard's live catalogue, rules included |
| `async directory() -> dict` | — | `{clients, auto_clients, groups: {client name: Warden group}}` from ONE `/control/clients` read; `groups` is `_resolve_clients`, the same membership `list_devices` uses |

**Where the exemption is enforced.** Only `_apply(group, svc_ids, state)`, the shared body
of `set_service` and `set_group`, calls `self.active_overrides()`. Per group member it skips
devices absent from AdGuard, skips exempt names (a manual unblock outranks the group), and
writes only when the computed set actually differs — no-op writes never hit the box.

The two per-device levers bypass the exemption on purpose, because a per-device instruction
is the exemption's own subject:

- `set_device_services` is used precisely when an exemption is being created or lifted
  (`routes_devices.unblock_device`, `cancel_override`, and `OverrideKeeper.sweep`
  re-blocking on expiry) and so must not be blocked by the override it is establishing or
  clearing. It raises `ValueError` if the name is not present in AdGuard, then if the device
  is in no Warden group.
- `set_client` is the rules-engine path and refuses unknown names: `ValueError` if the name
  resolves to no group, then if `get_client` finds nothing in AdGuard. `POST
  /api/actions/client` records or withdraws the `DeviceOverride` itself around the call, so
  the group writer honours it afterwards.

Both compute `blocked | svc_ids` or `blocked - svc_ids` over the device's group's managed
services and write only on a real difference.

### Read from config, never written

Warden's writes touch exactly two fields of a client object — `blocked_services` and
`use_global_blocked_services` — plus the global protection flag and the user-rules list.
Everything else in the client object survives untouched, which is the whole point of the
GET-merge-PUT.

- **`groups.<g>.baseline.{safe_search, parental, safebrowsing}`** — loaded into the
  `Baseline` model by `load_config`, described in `warden.yaml` as "always-on 'fully
  controlled' settings (never toggled at runtime)". **The live `AdGuardClient` never sends
  them.** The only consumer in the package is `FakeAdGuard._make_client`, which maps them
  onto `parental_enabled` / `safebrowsing_enabled` / `safesearch_enabled` of its in-memory
  client objects so the offline picture resembles the real box. On the live box those flags
  (and the `safe_search` sub-object) are set out of band by the separate provisioning tool
  `iac/deploy.py`, from its own `iac/screentime.yaml`; Warden then preserves whatever it
  finds there on every write.
- **`groups.<g>.default_blocked`** — read at snapshot time as the fallback for a group with
  no provisioned client, and by `FakeAdGuard` when seeding. Never pushed to the live box by
  the service.
- **`groups.<g>.tag`** — surfaced as `GroupState.tag` and used by `FakeAdGuard` to fabricate
  seeded tags. The live client never writes `tags`; tagging is done in AdGuard, and that
  alone is what pulls a device into a group.
- **`clients[].ids` / `clients[].subject`** — carried into `ClientState` and `DeviceInfo`
  for display and for linking a device to a person; neither is ever sent to AdGuard.
- **`adguard.url` in `warden.yaml`** — surfaced by `GET /api/config` for display only. The
  connection URL is `Settings.adguard_url` (`ADGUARD_URL`), which is what both
  `AdGuardClient` and `AdGuardService.url` use.


---

## Query log — who tried what

`warden/querylog.py` — `QueryLogCollector`, started last in the lifespan and stopped first.
It answers "which devices have been trying YouTube / Netflix / TikTok?", which AdGuard's own
Query Log could not: on this network that log was a ~1000-row memory buffer (about a minute
of traffic), thrown away whole whenever its disk write failed (the disk filled in Sep 2026),
with every device in 10.7.11.0/26 named after that catch-all client and 88% of rows one
machine looking up a crypto exchange.

**Read-only and quiet.** It only ever GETs (`/control/querylog`, `/control/querylog/config`,
`/control/stats`, `/control/clients`, `/control/blocked_services/all`). It never audits, never
emits a signal, never calls `after_change` — a 15-second poller must not fill the feed or wake
the rules — and it logs only on the transition into and out of failing. A `logging.Filter` on
the `httpx` logger drops its `/control/querylog` and `/control/stats` request lines, which
would otherwise be 5,760 identical INFO lines a day. In fake mode (`ctx.adguard.mode !=
"live"`) a poll does nothing and `status().state` is `fake`.

**One poll** (`poll_once`, every `querylog.poll_seconds`):

1. Refresh, each on its own clock and keeping the last good copy on failure: the catalogue →
   `ServiceMatcher` (6 h), the client directory → name index (5 min), AdGuard's log config
   (10 min). **With no catalogue at all the poll fails and reads nothing** — an allowed
   YouTube lookup can't be recognised without it, and a row consumed now is never read again;
   the rows wait in AdGuard's buffer instead.
2. `_fetch`: `GET /control/querylog?limit=N`, newest first. If the newest row of the previous
   poll (`newest_key`) is on the page, done. If not and the page was full, it was a burst or a
   restart: re-read with `limit=1500` (`BEYOND_MEMORY`, more than the buffer holds) so the page
   ends in the saved file, then, while still full of rows newer than anything seen, page back
   with `older_than=<oldest>` echoed verbatim (up to 20 × 1000 rows) until that row turns up.
   Only a file row's timestamp is ever sent — AdGuard's file seek finds nothing for a memory
   row's. If the row never turns up, the stretch is a **gap**.
3. `_ingest`: a row counts once. The key is a hash over `time|client|client_id|name|type|class|
   elapsedMs` — `time` alone is neither unique nor ordered, because AdGuard stamps a row
   before taking its lock. Rows older than `max_seen − overlap` (overlap = max(120 s,
   3 × poll)) are skipped as already counted or stale — and only rows inside that horizon can
   move `max_seen`, so a stale file tail can never set it; on the very first run the horizon is
   one hour back. `max_seen` is never allowed more than `CLOCK_SLACK` (60 s) past Warden's own
   clock, so AdGuard's clock stepping back can't hide an hour of rows. A gap is recorded only
   once something newer than it has turned up (an empty page is as likely a quiet minute),
   from `max_seen` to the first fresh row, into both the short `gaps` list and the per-hour
   `missed` tally.
4. `_count`: every row adds to its address's `lookup_devices` tally and fingerprint hints;
   a row that names a watched service also adds to that hour's `service_hits` bucket.
   The service is AdGuard's own `service_name` when it blocked the row as a service (recorded
   even for an unwatched service — it was blocked *as* that), else `ServiceMatcher.match` —
   unless the host matches `BACKGROUND_HOSTS` or `querylog.ignore_hosts` (fnmatch): the App
   Store under `itunes.apple.com`, Edge/Office config under `skype.com` and
   `teams.microsoft.com`, Windows Game Bar's Xbox Live sign-in, and the advertising pixels
   websites embed (`analytics.tiktok.com`, `tr.snapchat.com`, `ct.pinterest.com`,
   `connect.facebook.net`, …). Checked against a night of this network's traffic: without it
   every iPhone "tried Apple TV" and any browser that visited a shop "tried TikTok".
5. Every 60 s `flush()` writes the buckets, the devices and `querylog:cursor` in **one
   transaction** (`DB.querylog_flush`). Hourly, `prune_querylog` drops hours and addresses
   older than `keep_days`.
6. The next page size adapts: three polls' worth of new rows, between 200 and 1000.

After a restart only the high-water mark is known (the seen-key set is not saved — at 7 q/s
it would be ~30 KB rewritten every flush), so rows at or before it are skipped until the
overlap has passed. The cost is the odd row stamped a millisecond early and read late.

**Outcome of a lookup** (`outcome`): `FilteredBlockedService`, `FilteredParental`,
`FilteredSafeBrowsing` and a custom rule (`FilteredBlackList` with `filter_list_id` 0) are
`blocked`. `FilteredBlackList` from any subscribed list is `tracker` — Netflix's
`nrdpNN.logs.netflix.com` dropped by the AdGuard DNS filter is its telemetry going nowhere,
not Netflix being blocked. `FilteredSafeSearch` is `restricted`. A rewrite answering
NXDOMAIN/REFUSED/0.0.0.0/`::` is `blocked`. Everything else is `allowed`.

**Matching** (`ServiceMatcher`) ports urlfilter's rules as they apply to a bare hostname:
`||d^` = d or any subdomain and `|d^` = exactly d (~98% of the catalogue, dictionary
lookups); `*` any run of characters including dots; `^` end of name; `||d` without `^` a prefix
at a label boundary — so `||espn.in` takes `espn.info`, faithfully; `/re/` a regex against the
host; `$denyallow=a|b` not for a, b or their subdomains; a positive `$dnstype` list never
matches a name check and `~TYPE` is ignored; `@@` rules and rules containing whitespace
(`||slack-files.com ^`) never match. Ties go to the more specific rule — exact > longest
suffix > pattern > a rule with options (the `||amazonaws.com^$dnstype=~CNAME` catch-all) —
then `SERVICE_PRIORITY` (amazon_streaming over amazon, wechat over qq, …). A `||d` rule
without `^` also ranks as a suffix for `d` and its subdomains, so Valorant's
`||valorant.scd.riotcdn.net` beats Riot's `||riotcdn.net^`. Only watched
services are compiled: Warden's own `services:`, `querylog.watch_services`, and every service
in `querylog.watch_groups`, minus `ignore_services`.

**Fingerprints** (`LOOKS_LIKE`): substring signatures with a weight per lookup — a Samsung TV's
`samsungcloudsolution.*` is worth 10, `xboxlive.com` 3 (every Windows PC with the Xbox app asks
too), `push.apple.com` 1. A label needs at least 3 lookups; the highest weighted score wins.
`ENCRYPTED_DNS` (lookups of `dns.google`, `cloudflare-dns.com`, `dns.quad9.net`, …) is counted
apart: it says what a device is doing — about to send its lookups where AdGuard never sees
them — not what it is.

**What it cannot see.** Anything that never asks AdGuard: devices with a DNS server of their
own (Chromecast and Google TV devices are known to try 8.8.8.8), DoH/DoT in a browser or OS,
iCloud Private Relay; hosts on AdGuard's querylog `ignored` list while it is enabled; clients
with `ignore_querylog`; and every row, for per-device purposes, if `anonymize_client_ip` is on.
The page lists the silent addresses and flags the encrypted-DNS attempts for that reason.

## Host control

`warden/hosts.py` gives Warden one non-DNS lever: run a start/stop command on a machine it
can SSH into. Everything else in Warden is AdGuard filtering.

### Why it exists

From the module docstring:

> Why this exists: every other switch in Warden is DNS filtering, which stops a device
> *looking up a name*. It cannot stop a device that already knows an address — so a media
> server on your own LAN stays reachable no matter what the resolver says. Verified on this
> network: Plex clients find the LAN server by GDM broadcast and connect straight to its IP,
> never asking DNS at all.
>
> Stopping the process is the only absolute answer, and it is deliberately modelled apart
> from the per-group toggles because it behaves differently:
>
>   * It is **global**. There is no "off for the kids" — the service is up or it is down,
> for everyone in the house, and anything mid-stream stops.
>   * It is **stateful on someone else's box**. If Warden is down when a rule wanted the
> service back, nothing restores it; the operator has to.
>
> Both of those are surfaced in the UI rather than smoothed over.
>
> Commands come from config/warden.yaml only — never from an API caller — so a request can
> name a configured service id but can never supply a command to run.

That last line is the security model: `POST /api/hosts/services/{sid}` carries only
`{"running": bool}`; the shell string is looked up from config by id.

### Mechanism

- Library: **asyncssh** (`asyncssh==2.24.0`, pinned in `requirements.txt`), imported
  *inside* `available()` and `run()` so a missing library degrades to a message rather than
  breaking startup.
- Auth is **username + password** from environment variables
  (`asyncssh.connect(host.address, port=host.port, username=user, password=password)`). No
  key-based path exists.
- Host-key checking is off by default: `known_hosts=None if not host.known_hosts else ()` —
  the code's reason being that "a LAN NAS rarely has a key in known_hosts, and failing
  closed here would just push people to disable SSH checking globally."
- One command per connection: `conn.run(command, check=False)`, then `conn.close()` in a
  `finally`. `run()` returns `(exit_status, stdout.strip(), stderr.strip())`.
- `HostControl` is constructed once in `warden/main.py` as `ctx.hosts = HostControl(ctx)`.

#### Timeouts

| Constant | Value | Covers |
|---|---|---|
| `CONNECT_TIMEOUT` | 12 s | `asyncio.wait_for` around `asyncssh.connect` |
| `COMMAND_TIMEOUT` | 45 s | `asyncio.wait_for` around `conn.run` |

A timeout raises `asyncio.TimeoutError`, which surfaces as `running: null` with a
`"TimeoutError: "`-prefixed detail on reads, and as a 502 on a write.

### Config shape

Hosts are a **mapping** (the key becomes `HostConfig.name`); managed services are a
**list**.

```yaml
hosts:
  qnap:
    address: 10.7.11.21           # the NAS running Plex
    port: 22
    user_env: QNAP_SSH_USER
    password_env: QNAP_SSH_PASS

managed_services:
  - id: plex_server
    name: "Plex server"
    description: "Stops Plex on the NAS. Absolute — but it stops it for everyone."
    host: qnap
    icon: film
    confirm: true
    start:  "/sbin/qpkg_cli --start PlexMediaServer"
    stop:   "/sbin/qpkg_cli --stop PlexMediaServer"
    status: "/sbin/qpkg_cli --status PlexMediaServer"
    status_running_match: "running"
```

`HostConfig` (`warden/models.py`):

| Field | Type | Default | Meaning |
|---|---|---|---|
| `name` | str | — | the YAML mapping key |
| `address` | str | — | host or IP |
| `port` | int | `22` | SSH port |
| `user_env` | str | `""` | env var **name** holding the SSH username |
| `password_env` | str | `""` | env var **name** holding the SSH password |
| `known_hosts` | bool | `false` | `false` = don't verify the host key (typical for a LAN NAS) |

`ManagedServiceConfig`:

| Field | Type | Default | Meaning |
|---|---|---|---|
| `id` | str | — | the id used by the API, rules and quick actions |
| `name` | str | — | display name |
| `host` | str | — | must match a `HostConfig.name` |
| `description` | str | `""` | shown under the name in the UI |
| `icon` | str | `"server"` | UI icon |
| `start` | str | — | shell command to start it |
| `stop` | str | — | shell command to stop it |
| `status` | str | `""` | optional; its output is matched below |
| `status_running_match` | str | `"running"` | case-insensitive substring meaning "it's up" |
| `confirm` | bool | `true` | ask before stopping (it hits everyone) |

Credentials never appear in `warden.yaml` — only the names of the env vars that hold them.

### How status is determined

`HostControl.status(svc)` runs `svc.status` over SSH and does a case-insensitive substring
test against **stdout and stderr concatenated**:

```python
blob = f"{out}\n{err}".lower()
running = svc.status_running_match.lower() in blob
```

The exit code is not consulted for running-ness; it is only the fallback detail text (`(out
or err or f"exit {code}")[:200]`).

`running` is `None` — state genuinely unknown, never guessed as "stopped" — in four cases:

| Case | `detail` | `configured` |
|---|---|---|
| `svc.host` names no configured host | `unknown host '<name>'` | *(key absent)* |
| asyncssh missing, or user/password env empty | `asyncssh not installed` / `set <USER_ENV> and <PASSWORD_ENV> in .env` | `false` |
| `status:` left blank in config | `no status command configured` | `true` |
| SSH/connect/run raised | `<ExceptionType>: <message>` | `true` |

The dashboard renders `running === null` as a `?` chip reading "state unknown" (or the
detail), rather than as a toggle claiming the service is down.

`list_services()` probes every managed service concurrently (`asyncio.gather(...,
return_exceptions=True)`) and returns, per service: `id`, `name`, `description`, `icon`,
`host`, `confirm`, `running`, `detail`, `configured`. Each probe opens its own SSH
connection, so this read is slower than the rest of the API. (`HostControl` holds a
`_status_cache` that `set_running` invalidates, but nothing populates or reads it — every
probe is live.)

`set_running(svc, running, who="user")` runs `svc.start` or `svc.stop`, truncates the output
to 300 chars, sets `ok = (exit code == 0)`, writes an audit row (actor `who`, kind
`host_service`, target `<id>=running|stopped`), clears the cache entry, logs a warning on
non-zero exit, and returns `{"id", "requested", "ok", "detail"}`. The caller names itself
because the same lever is pulled from three places — a person at the switch
(`user:<account>`), and a rule (`automation:<id>`) — and the
feed is unreadable if the nightly Plex stop claims to have been a person. `ok` reflects the
command's exit status only — it does not re-probe to confirm the service actually reached
that state.

### API

All three live in `warden/api/routes_actions.py` under the `/api` prefix.

| Route | Behaviour |
|---|---|
| `GET /api/hosts/services` | `list_services()`; returns `[]` if `ctx.hosts` is `None`. |
| `POST /api/hosts/services/{sid}` | Body `{"running": bool}`. 404 if `sid` is not a configured managed service; on any failure it audits `host_service` `ok=false` and returns **502** with the exception text. On success it pins a manual hold and calls `ctx.after_change("host_service")`. |
| `GET /api/hosts/{name}/discover` | 404 if `name` is not a configured host; 400 with the `available()` reason if asyncssh or credentials are missing; otherwise the probe report below. |

#### `discover` — the first-run helper

The reason, from the docstring: "A QNAP may run Plex as a QPKG (`qpkg_cli`) or as a
Container Station container (`docker`), and the right command differs. Rather than guess,
look."

It runs seven labelled probes in order — `uname` (`uname -a`), `qpkg_cli` (`command -v
qpkg_cli || ls /sbin/qpkg_cli`), `qpkg_list` (`/sbin/qpkg_cli --list | head -40`), `docker`
(`command -v docker`), `docker_ps` (`docker ps --format '{{.Names}}\t{{.Image}}' | head
-20`), `systemctl` (`command -v systemctl`), `initd` (`ls /etc/init.d | head -40`) — and
returns `{label: {"exit": int, "out": str[:1500], "err": str[:200]}}`. A probe that raises
becomes `{label: {"error": "<Type>: <msg>"}}` and **stops the run** ("connection problem: no
point running the rest"), so a failed report is short by design. There is no UI button; it
is a curl/first-run tool, and the `managed_services` comment in `warden.yaml` tells you to
swap in the docker form (`docker start plex` / `docker stop plex`, status `docker inspect -f
'{{.State.Status}}' plex`) if that is what it finds.

### Environment variables

For the shipped config: **`QNAP_SSH_USER`** and **`QNAP_SSH_PASS`**, both in `.env` (listed
in `.env.example`). Generally, whatever `user_env` / `password_env` name.

`credentials()` returns `""` for an env var that is unset *or* for a blank
`user_env`/`password_env` in config, and `available()` then returns `(False, "set
QNAP_SSH_USER and QNAP_SSH_PASS in .env")`. Consequences when unset:

- `GET /api/hosts/services` still succeeds: the service comes back `running: null`,
  `configured: false`, with that message as `detail`, and the card shows `?` — nothing
  pretends to be controllable.
- `run()` (and so `set_running`) raises `RuntimeError(why)`; `POST` turns that into a 502
  and an `ok=false` audit row.
- `discover` returns 400 with the same message.

Missing asyncssh behaves identically, with `detail` = `"asyncssh not installed"`.

### Manual holds

A managed service participates in the same hold ("pin") mechanism as the per-group AdGuard
switches, using the reserved group name **`_host`** and the service id:
`ctx.db.pin_switch("_host", sid, "running"|"stopped", "user", _pin_expiry(ctx))`.
`_pin_expiry` is the next 04:00 local — a backstop only; the real release is a scheduled
rule writing that switch.

The comment at the pin site states the intent: *"a manual start/stop of a whole-house
service is a hold like any switch flip: a rule reacting to data must not flip it back (movie
night stays a movie night)"*.

Held services are enforced in three places:

- `Dispatcher.execute` (`set_host_service`): when `fired_by == "signal"` (a rule whose hold
  policy is `respect`), a hold on `("_host", service)` returns the note `"spared: manual
  hold"` and nothing runs; when `fired_by == "reset"` (a clock rule, or a person pressing
  Run now) the pin is cleared **before** the write. The spared note appears in the rule's
  evaluation and in Activity.
- The dashboard card shows a "✋ manual" badge sourced from `store.holds["_host/<id>"]`.

### The `set_host_service` rule action

Schema (`warden/rules/schema.py`): `{"kind": "set_host_service", "service": "<managed
service id>", "running": <bool>}` — part of the discriminated `Action` union, so a rule's
outcome can pick it or a written outcome can resolve to it.

- **Resolution**: `Outcomes.catalog` offers one entry per managed service with a GLOBAL
  warning ("starts/stops the real service for EVERYONE in the house … only if the outcome
  plainly asks for it"). `parse_actions` accepts the action only if
  `config.managed_service(sid)` resolves; a hallucinated id is dropped and reported.
- **Execution**: `Dispatcher.execute` raises `ValueError(f"unknown managed service:
  {sid}")` for an unknown id and `RuntimeError("host control not available")` if `ctx.hosts`
  is `None`; `Outcomes.apply` records either as an `error` result on the evaluation. The audit description is
  `"<id>=running|stopped (whole house)"`.
- **Quick actions**: a `QuickActionStep` may carry `host_service` + `running` instead of
  `service`/`group`. Such a step pins `_host/<id>` the same way, and — per the code comment
  — is "global, so never auto-reverted": `revert_after_minutes` snapshots only the AdGuard
  switches. A step whose id is unknown, or with `ctx.hosts` unset, is skipped rather than
  failing the action.


---

## Configuration

Warden reads two files, each exactly once, in `build_app()` (`warden/main.py:58-60`):
`config/warden.yaml` for structure, `.env` for secrets and server settings. Neither is
watched. The YAML's own header says "the app hot-reloads it" — the code has no reloader
(`load_config` is called once in `build_app`; the only other call site is
`compiler.py`'s `__main__` self-check), so an edit needs a restart.

`load_dotenv()` runs with the default `override=False`, so a variable already in the real
environment beats the one in `.env`.

### Part 1 — `config/warden.yaml`

Fourteen top-level keys, all parsed by `warden/config.py:load_config`. `groups`, `sources` and
`hosts` are maps keyed by name and flattened into lists (the key becomes `name`, or `key`
for a source); everything else is a list. The models are pydantic v2 with the default
`extra="ignore"`, so a misspelled field is dropped silently rather than rejected.

| Key | Shape | Purpose |
| --- | --- | --- |
| `adguard` | map | AdGuard address — display only (see below) |
| `groups` | map of name → group | Device groupings, tag membership, baseline, default block list |
| `clients` | list | Devices named explicitly, each pinned to a group |
| `services` | list | The on/off-able services, per group |
| `subjects` | list | People, with date-driven contexts |
| `sources` | map of key → source | Pluggable scrapers: adapter, cron, secrets, options |
| `signals` | list | The vocabulary rules and the compiler can name |
| `rules` | list of strings | Plain-English rules seeded on first boot |
| `quick_actions` | list | One-tap Dashboard presets |
| `hosts` | map of name → host | Machines reachable over SSH |
| `managed_services` | list | Services on those hosts Warden can start/stop |
| `unmanaged` | list of names | AdGuard clients Warden never writes, whatever their tags (the Shield) |
| `network` | map | The device watch: `leases_host` (a `hosts:` entry, pfSense), `poll_seconds`, `silent_hours`, `generic_hostnames` |
| `practice` | map | The Numbers page's day: `daily_target` (numbers right) → `practice.<subject>.numbers_done_today`; `check_refresh` (sources "check now" re-collects) and `check_cooldown_seconds`; `mirror: {enabled, seconds, min_cells, max_cells, max_reversed}` — the grid of back-to-front digits that takes turns with writing |
| `handwriting` | map | The scanned page: `subject`, `inbox` (+ share creds env names), `every_days`, `writing_decides` (code default true; false here), `question_decides` (default false), `date_within_lines`, `min_words`, `repeat_similarity`, `task: {kind, passages, passages_file, copy_share, copy_match, writer (file\|model), start_day, start_words, grow_words, question}`; `challenge: {enabled, areas, kinds}` (the rotating step after the mistakes; code default off); `quality: {enabled, decides, minimum, reads}` (the neatness bar; code default off) |
| `querylog` | map | The Attempts collector: what it watches and for how long (below) |

#### `querylog`

```yaml
querylog:
  enabled: true            # false = no polling; what was counted stays readable
  poll_seconds: 15         # AdGuard's buffer is ~1000 rows; stay well inside it
  keep_days: 30            # retention of service_hits / lookup_devices, and the page's max window
  watch_groups: [streaming, gaming, social_network, dating, gambling, ai, messenger]
  watch_services: []       # extra AdGuard service ids, any group
  ignore_services: []      # ids never recorded
  ignore_clients: []       # addresses never recorded
  ignore_hosts: []         # hostnames (fnmatch) never attributed, on top of BACKGROUND_HOSTS
```

`QueryLogConfig` in `warden/models.py`. The groups are AdGuard's own catalogue groups;
`cdn`, `hosting`, `privacy`, `software` and `shopping` are left out of the default because
their rules (every `*.amazonaws.com`, every Cloudflare name) match nearly every device all day.
Warden's own `services:` are always watched. Like everything here it is read once at boot.

#### `adguard`

```yaml
adguard:
  url: http://10.7.11.29     # string, default http://10.7.11.29
```

`AdGuardConfig` has exactly one field. **It is not used to connect.** `AdGuardService` takes
its address from `Settings.adguard_url` (`ADGUARD_URL`, code default `http://10.7.11.29`);
the YAML value is echoed by `GET /api/config` and no front-end code reads it. The file's
comment "overridden by `ADGUARD_URL` if set" is backwards — the env value (or its code
default) is always the one used.

#### `groups`

```yaml
groups:
  kids:
    tag: user_child                       # informational; Warden never writes tags
    match_tags: [user_child]              # ALL must be present for tag membership
    baseline: { safe_search: true, parental: true, safebrowsing: true }
    default_blocked: [youtube]            # service ids
```

Membership has two routes, and a device joins at most one group:

* **Explicit** — a `clients:` entry names the group. It wins.
* **Tag-based** — an AdGuard client joins a group when it carries *every* tag in
  `match_tags`. Groups are tried most-specific-first (most tags wins; config order breaks
  ties), so `[user_child, device_tablet]` claims a child's tablet ahead of `[user_child]`
  (`warden/adguard/service.py:106-136`). A device with no tags is skipped.

`tag` reaches `GroupState.tag`, `GET /api/config` and the fake backend's client records only
— Warden never writes tags to AdGuard, so the tag has to be applied there by hand.

`baseline` is read **only by the fake backend** (`warden/adguard/fake.py:32-43`). Nothing
writes `safe_search` / `parental` / `safebrowsing` to a live AdGuard, so in live mode these
three flags do nothing.

`default_blocked` is documented in the file as "services blocked when a device is first
created", but `AdGuardClient.add_client` has no caller — Warden never creates AdGuard
clients. What it actually does: seeds the fake backend's clients, and supplies the displayed
state for a group with no provisioned device (`service.py:250`).

#### `clients`

```yaml
clients:
  - { name: "Asta iPad", group: kids, ids: ["10.7.11.31"], subject: asta }
```

`name` must match the AdGuard client name exactly — that is the only key AdGuard writes are
addressed by. `ids` are not purely cosmetic despite the file's comment: they seed the fake
backend's clients and map a request's socket address to a device name in the disable-reason
audit line (`routes_actions.py:377`). `subject` is optional and links the device to a
person. `discovered` exists on the model but is set by the tag-matching code, not by config.

#### `services`

```yaml
services:
  - { id: youtube, name: YouTube, icon: youtube, groups: [kids, tv] }
```

`id` must be a valid AdGuard blocked-service id. `groups` decides which group cards get the
toggle; a service listed in no group is never written. `icon` defaults to `globe` and is
looked up in a fixed inline SVG set — `globe, youtube, film, music, gamepad, message,
shield, play, stop, zap, clock, edit` — with anything unrecognised falling back to `globe`.

Warden only ever adds and removes the ids listed here, which is why permanently-blocked
services (TikTok, Roblox, Discord) are deliberately absent: listing one would hand it back
on the next group-wide unblock.

#### `subjects`

```yaml
subjects:
  - id: luke
    name: Luke Dabbs
    contexts:                                        # optional, date-driven
      - { label: "Jellyfish Class", effective_to:   "2026-09-02" }
      - { label: "Swordfish Class", effective_from: "2026-09-02" }
```

Contexts resolve by today's date to the subject's current label (`registry.py:333`,
`reminders.py:252`) and are passed to the rules' judge. In the reminders path the
portal's own class name wins and config contexts are the offline fallback.

#### `sources`

```yaml
sources:
  atom:                                 # map key -> SourceConfig.key
    adapter: atom                       # package under warden/adapters/<name>/adapter.py
    display_name: "Atom Learning"
    enabled: true
    schedule: "0 6-21 * * *"            # cron, in Settings.tz
    subject: luke
    secrets: {}                         # logical name -> ENV VAR name
    options: { ... }                    # opaque, adapter-specific
```

`SourceRegistry.start()` imports `warden.adapters.<adapter>.adapter:Adapter` for every
entry, then schedules only those where `enabled` **and** `schedule` are both set and the
import succeeded. Nothing runs on boot — a run is a cron tick, an operator "run now", or a
rule evaluation that needs data the schedule says is already due. A broken adapter is
recorded in `_errors` and does not sink the others.

`secrets` maps a logical name to an environment variable name; `resolve_secrets()` reads
each with a default of `""`. Nothing sensitive lives in the YAML.

`options` is passed through untouched as `SourceContext.options`. Recognised keys, with the
defaults **in the adapter** (the YAML sets most of them explicitly):

**atom** — `api_base` (`https://api.atomlearning.com`), `state_file`
(`data/atom_state.json`), `student_id` (blank = auto-discover), `tz` (`Europe/London`),
`daily_target_islands` (`1`, used only when a week has no target at all),
`weekly_island_target` (no default; fallback for a run that could not read Atom's plan),
`require_assignments_done` (`true`), `year_group` / `id_course` (read from the profile and
active enrolment unless pinned). `app_base` is set in the YAML but **no adapter code reads
it** — only `warden.adapters.atom.login` has an `--app-base` flag of its own.
`weekly_island_target_origin` is injected at run time by the registry from the stored UI
override; do not set it in YAML.

**weduc** — `api_base` (`https://app.weduc.co.uk`), `ui_base`
(`https://ui.app.weduc.co.uk`), `state_file` (`data/weduc_state.json`), `user_id`,
`child_id`, `entity_id`, `inbox_folder_id` (each with a hard-coded fallback matching this
account), `files_dir` (`data/weduc_files`), `cache_extensions` (`pdf`, comma-separated),
`max_attachment_mb` (`60`), `meals_days_back` (`7`), `meals_days_ahead` (`35`). Recognised
but **not set in the shipped YAML**: `calendar_days_back` (`365`), `calendar_days_ahead`
(`120`), `school_lookahead_days` (`21`), `school_scan_days` (`120`), `tz` (`Europe/London`).
`pdf_dpi` (`140`) and `pdf_max_pages` (`12`) are read from this source's options by
`warden/documents.py`, not by the adapter.

**parentpay** — `state_file` (`data/parentpay_state.json`), `weduc_state_file`
(`data/weduc_state.json`), `entity_id`, `child_id` (Weduc ids, used to mint the SSO token),
`consumer_id` (the ParentPay id from the ClubsCalendar URL), `clubs` (list of `{id, name,
kind}`; `kind` defaults to `club` and is what a rule reasons with), `days_ahead` (`21`),
`tz` (`Europe/London`). There is no ParentPay password — its `secrets` point at the same
`WEDUC_USERNAME` / `WEDUC_PASSWORD` pair, because the session is minted from the Weduc one
over partner-login SSO.

`warden/adapters/amazon/` exists but is not named by any source block, so it is never
imported — recon only, no `adapter.py`.

#### `signals`

```yaml
signals:
  - key: "atom.luke.daily_complete"
    type: bool                        # bool | number | string, default bool
    source: atom
    subject: luke
    describe: "Luke has done his set Atom work and practised today"
```

This is vocabulary, not a schema: it feeds the rule compiler (`build_vocabulary`), the
evaluator's `describe` lookup, and the UI's simulate list. It does not constrain what an
adapter may emit. `type` does one concrete job — `POST /api/signals/emit` coerces the
incoming JSON value to the declared type so a bool signal is a real bool, which the bus's
edge detection depends on; an undeclared key coerces to bool.

#### `rules`

```yaml
rules:
  - "At 8pm every day, disable all kids devices"
```

Seeds only: `_seed_rules` returns immediately if the rules table has any row, so this list
is compiled once, on first boot, into ids `seed-1`…`seed-N`. Each is tried against the
deterministic parser first and only falls through to the LLM backend if the parser raises —
first boot stays fast and offline. A rule that fails to compile is still stored, with the
error surfaced in the UI.

#### `quick_actions`

```yaml
quick_actions:
  - id: streaming_on_2h
    label: "Streaming on (2h)"
    description: "..."                  # tooltip + confirm text
    icon: play                          # default "zap"
    style: good                         # default | good | warn | danger
    confirm: false                      # ask before firing
    revert_after_minutes: 120           # snapshot the touched switches, restore later
    steps:
      - { service: youtube, state: allowed }              # every group exposing it
      - { service: netflix, groups: [tv], state: allowed } # narrowed to those groups
      - { group: kids, state: blocked }                    # that group's whole list
      - { host_service: plex_server, running: false }      # start/stop for real
```

Four step forms, resolved by `_expand` (`routes_actions.py:161`) except the last:

* `service` alone fans out to every group in that service's `groups` — that is what
  "everywhere" means.
* `service` + `groups` (or `group`, singular — both are honoured) narrows to those groups,
  and only where the service is actually listed for the group.
* `group` alone covers that group's whole managed service list.
* `host_service` + `running` starts or stops a real service. Handled in a separate loop
  after the switch flips, because it is global and is therefore **never auto-reverted**; the
  flip is pinned as a manual hold so the evaluator leaves it alone.

Unknown ids are skipped rather than failing the action. Duplicate `(group, service)` pairs
de-duplicate with last-write-wins. `revert_after_minutes` snapshots only the switches about
to be touched, so the restore puts back what was there rather than imposing a baseline.

One trap: `_expand` ignores `host_service` steps, and `run_quick_action` raises 400
("resolves to no valid switches") when `_expand` returns nothing — so a quick action built
*only* from `host_service` steps is rejected before the host-service loop runs. No shipped
action hits this.

#### `hosts`

```yaml
hosts:
  qnap:
    address: 10.7.11.21
    port: 22                       # default 22
    user_env: QNAP_SSH_USER        # env var holding the username
    password_env: QNAP_SSH_PASS    # env var holding the password
    # known_hosts: false           # default false = do not verify the host key
```

Credentials are never in the YAML — only the *names* of the variables that hold them.
`HostControl.available()` reports the host unusable, naming both variables, when either is
empty or `asyncssh` is missing. `known_hosts: false` (the default, and what the shipped
config uses by omission) passes `known_hosts=None` to asyncssh, i.e. no host-key check —
deliberate, because a LAN NAS rarely has a key and failing closed pushes people to disable
SSH checking globally.

#### `managed_services`

```yaml
managed_services:
  - id: plex_server
    name: "Plex server"
    description: "..."
    host: qnap                     # HostConfig.name
    icon: film                     # model default "server"
    confirm: true                  # model default true
    start:  "/sbin/qpkg_cli --start PlexMediaServer"
    stop:   "/sbin/qpkg_cli --stop PlexMediaServer"
    status: "/sbin/qpkg_cli --status PlexMediaServer"    # optional
    status_running_match: "running"                       # case-insensitive substring
```

The escape hatch for what DNS filtering cannot reach: a media server on your own LAN answers
on its IP whatever the resolver says. Commands come from this file only, never from an API
caller, so a request can name a configured id but can never supply a command.
`status_running_match` is matched case-insensitively against stdout+stderr; with no `status`
command the UI shows the state as unknown. These are **global** — a stop is a stop for
everyone, and anything mid-stream ends — which is why they are modelled apart from the
per-group toggles and shown in their own "Whole-house services" row.

Note the model's default `icon: "server"` is not in the UI's icon set, so it renders as a
globe; the shipped entry sets `film`.

### Part 2 — environment

Every `os.getenv` / `os.environ` read under `warden/`. Eighteen of them land in `Settings`
(`warden/config.py:55`); the rest are read at their point of use.

| Env var | Settings field | Default in code | `.env.example` | Notes |
| --- | --- | --- | --- | --- |
| `ADGUARD_URL` | `adguard_url` | `http://10.7.11.29` | `http://10.7.11.29` | The address actually used; the YAML `adguard.url` is not |
| `ADGUARD_USER` | `adguard_user` | `""` | `cliff` | **Differs** |
| `ADGUARD_PASS` | `adguard_pass` | `""` | `change-me` | **Differs** |
| `ADGUARD_MODE` | `adguard_mode` | `auto` | `auto` | `auto` probes; live needs both creds *and* a successful `/control/status` |
| `ANTHROPIC_API_KEY` | `anthropic_api_key` | `""` | *(empty)* | Passed explicitly to `AsyncAnthropic`; document reading requires it (the CLI path cannot do it) |
| `WARDEN_LLM` | `llm_backend` | `auto` | `auto` | `auto \| api \| cli \| off` |
| `WARDEN_CLAUDE_CLI` | `claude_cli` | `claude` | `claude` | Resolved with `shutil.which` when deciding the backend |
| `WARDEN_LLM_MODEL` | `llm_model` | `claude-haiku-4-5-20251001` | same | |
| `WARDEN_EVAL_MODEL` | `eval_model` | `""` (= use `llm_model`) | `claude-sonnet-5` | **Differs** — the shipped example points the rule judge at a stronger model. `WARDEN_PLAN_MODEL` / `WARDEN_JUDGE_MODEL` / `WARDEN_RESOLVE_MODEL` override per part (empty = defaults) |
| `WARDEN_HOST` | `host` | `0.0.0.0` | `0.0.0.0` | Also set in the Dockerfile |
| `WARDEN_PORT` | `port` | `8080` | `8080` | Parsed with `int()` — a non-numeric value raises at startup. The port Warden *listens* on; `docker-compose.yml` publishes it as `80:${WARDEN_PORT}`, so a container install answers on port 80 while the process inside stays unprivileged |
| `WARDEN_DB` | `db_path` | `warden.db` | `warden.db` | Relative to the process CWD. Dockerfile sets `/app/data/warden.db`; see below |
| `WARDEN_TZ` | `tz` | `Europe/London` | `Europe/London` | Timezone for both schedulers |
| `WARDEN_COLLECT_WAIT_SEC` | `collect_wait_sec` | `180` | `180` | How long a rule's clock-driven look waits for a running or overdue collection before deciding without it |
| `WARDEN_USERS` | `auth_users` | `""` | *(empty)* | The accounts allowed to change things: `cliff:pw1,claire:pw2`. First colon splits; usernames match `[A-Za-z0-9._-]{1,64}` and are case-insensitive |
| `WARDEN_USERNAME` | `auth_username` | `admin` | `admin` | |
| `WARDEN_PASSWORD` | `auth_password` | `""` | *(empty)* | The older single account. Empty **and** `WARDEN_USERS` empty disables the gate entirely |
| `WARDEN_PUBLIC_VIEW` | `public_view` | `True` | `1` | `1` = anyone may read, only an account may write. `0` = the old all-or-nothing gate |
| `WARDEN_SECRET` | `auth_secret` | `""` | *(empty)* | Cookie-signing key; empty derives it from every account's password, so any password change signs everyone out. Pinned, a password change signs out only that account |
| `WEDUC_USERNAME` | — | `""` | *(empty)* | Named by `secrets:` on both the weduc and parentpay sources; also read directly by `warden/adapters/weduc/login.py` and `warden/adapters/parentpay/login.py` |
| `WEDUC_PASSWORD` | — | `""` | *(empty)* | As above |
| `QNAP_SSH_USER` | — | `""` | *(empty)* | Read via `HostConfig.user_env` in `warden/hosts.py:44` |
| `QNAP_SSH_PASS` | — | `""` | *(empty)* | Read via `HostConfig.password_env` |
| `ProgramFiles`, `ProgramFiles(x86)`, `LocalAppData` | — | — | — | Windows only, `warden/adapters/atom/login.py:48` — locating Chrome or Edge for the one-off Atom session capture. Not configuration |

The source-secret and host-credential variable names are not fixed by code: they are
whatever `sources[].secrets` and `hosts[].{user_env,password_env}` name in the YAML. The
four above are what the shipped config names.

#### Where `.env.example` differs from the code default

* `ADGUARD_USER=cliff` / `ADGUARD_PASS=change-me` — the code defaults are empty, which makes
  `_probe_live()` skip the probe outright and stay on the fake backend. With these
  placeholders present the probe runs, fails to authenticate, and falls back to fake anyway
  — the same outcome, one wasted HTTP call, and a "creds are configured" appearance that is
  false.
* `WARDEN_EVAL_MODEL=claude-sonnet-5` — the code default is empty, meaning the judge shares
  `llm_model` (Haiku). Copying the example upgrades the judge to a stronger, costlier model.
  That is intentional (judging a week of progress is the hard call), but it is a behaviour
  change relative to the code default.
* `WARDEN_DB=warden.db` — matches the code default but **contradicts the Dockerfile**, which
  sets `/app/data/warden.db` so the SQLite state lands in the `./data` bind mount.
  `docker-compose.yml` uses `env_file: .env`, and Compose's env_file takes precedence over
  the image's `ENV`, so a `.env` copied verbatim puts the database at `/app/warden.db` —
  inside the container layer, outside the volume, lost on rebuild. Either comment the line
  out or set it to `/app/data/warden.db`.


---

## Persistence

One SQLite file holds everything Warden remembers. Path from `WARDEN_DB`
(`Settings.db_path`, default `warden.db`); `DB.__init__` opens a single connection with
`check_same_thread=False`, sets `row_factory = sqlite3.Row` and `PRAGMA journal_mode=WAL`,
then runs the schema and `_migrate` under the write lock. The lock (`threading.Lock`) is
held for writes only — reads run unguarded — because APScheduler fires jobs on worker
threads while FastAPI serves reads on the event loop. Pydantic models are stored as JSON
text, timestamps as ISO-8601 strings.

Every method in `db.py` has a caller. The only unused thing in the module is the
`SignalType` import.

### Tables

`_SCHEMA` is re-run on every boot as `CREATE TABLE IF NOT EXISTS` / `CREATE INDEX IF NOT
EXISTS`.

**`automations`** — one row per rule. `spec` is the whole `Automation` as JSON; `plan`,
`verdict` and the last-acted/last-evaluated bookkeeping live in their own columns because
each is written by a different call at a different moment. **`automation_evaluations`** —
one row per non-dry firing: status, mode, the decisions, the results. (A database from
before 2026-09-25 also still holds the old `rules` table; nothing reads it.)

**`signals_latest`** — current value per signal key (`key` PK, `payload` = `Signal` JSON,
`updated_at`). `SignalBus` warms its in-memory cache from this at boot.

**`signal_history`** — append-only, one row per emit (`id`, `key`, `payload`, `at`); index
`ix_sighist_key` on `(key, id DESC)`. Read newest-first by `signal_history(key, limit=50)`.

**`audit`** — the Activity feed. `id`, `at`, `actor`, `action`, `target`, `detail`, `ok`,
`ref`. See below.

**`llm_calls`** — every model exchange verbatim.

| Column | Type | Purpose |
|---|---|---|
| `id` | INTEGER PK | the id an audit line's `ref` points at |
| `at` | TEXT NOT NULL | |
| `purpose` | TEXT | `trigger:<id>`, `judge:<id>`, `outcome:<id>`, `describe`, `reminders`, `newsletter` |
| `backend`, `model` | TEXT | `anthropic-api` / `claude-cli`, and the model id |
| `system`, `prompt`, `response` | TEXT | exactly what was sent and received (clipped — see retention) |
| `ok` | INTEGER NOT NULL default 1 | |
| `ms`, `input_tokens`, `output_tokens` | INTEGER | |
| `error` | TEXT | |

**`source_runs`** — one row per adapter collection: `id`, `source`, `started_at`,
`finished_at`, `ok`, `item_count`, `signal_count`, `detail`. `start_run` inserts with
`ok=0`; `finish_run` closes it. `SourceRun.state_changed` is *not* a column — it is set only
on the object a live run returns.

**`items`** — normalised adapter output. `external_id` TEXT PK, `source_id`, `payload`
(`Item` JSON), `fetched_at`; index `ix_items_source` on `(source_id, fetched_at DESC)`.
`save_items` uses `INSERT OR IGNORE` and returns the number of genuinely new rows, so a
re-collected item keeps its first-seen payload and is never updated. `external_id` is the
whole primary key, so it must be unique across sources, not just within one.

**`kv`** — `k` TEXT PK, `v` TEXT. See namespaces below.

**`state_history`** — archived "state of play" snapshots: `id`, `source` NOT NULL, `at`,
`hash`, `payload`; index `ix_statehist` on `(source, id DESC)`.

**`switch_pins`** — a parent's manual flip of one switch: `group_name`, `service`, `state`,
`actor` (default `'user'`), `created_at`, `expires_at`, PK `(group_name, service)`.

**`overrides`** — a standing per-device exemption: `client` TEXT PK, `kind` NOT NULL default
`'unblock'`, `created_at`, `expires_at` (NULL = forever), `actor` default `'user'`.

**`practice_attempts`** — one **check** of a written number from the Numbers page: `id`,
`at`, `day` NOT NULL, `subject` NOT NULL, `number`, `words`, `passed`, `digits` (JSON, one
`DigitVerdict` per box), `strokes` (JSON, what was drawn), `ms`, `judged_by`, `task_id`,
`try_no` NOT NULL default 1, `held_back` NOT NULL default 0; indexes `ix_practice_day` on
`(subject, day)` and `ix_practice_at` on `(subject, id DESC)`.

A row is a check rather than a number because a held-back number is checked, corrected and
checked again, and both goes are worth keeping. `task_id` is what ties them together, so
`practice_day` groups by it — counting rows would report a number he fixed as two numbers
tried. `try_no` is what separates `right` from `first_time`; `held_back` records that he
was told the count rather than shown which.

`day` is the **local** date, stored rather than derived from `at`: "how many did he get
right today" is asked on every attempt and on every signal republish, and a UTC timestamp
would make that a timezone conversion per row instead of an index lookup.

`strokes` is nulled on rows older than the last `PRACTICE_KEEP_STROKES` (400) attempts.
The rows themselves stay — the tallies and the signals read counts, and only the drawings
age out, because a drawing's value is in looking at how this week's 7s are coming along,
not in keeping March's.

**`service_hits`** — one hour of one address looking up one service. PK `(hour, client,
service)`; `hour` is the UTC top of the hour (ISO, compares lexically); `allowed`, `blocked`,
`tracker`, `restricted` counts; `first_seen`, `last_seen`; `domains` = JSON `{hostname:
lookups}` capped at `HIT_DOMAINS_KEEP` (8); `name` = what the address was called when seen.
Index `ix_hits_hour`. Written only by `querylog_flush`, which merges into an existing row
(counts added, domains summed, first/last widened) rather than overwriting it.

**`lookup_devices`** — every address that has asked AdGuard anything: `client` PK, `name`,
`name_source` (`client` | `DHCP` | `rDNS` | `ARP` | `etc/hosts`), `first_seen`, `last_seen`,
`lookups`, `hints` = JSON `{label: lookups}` of fingerprint hits. A name and its source are
written together: an unnamed sighting keeps the last pair rather than mixing them. The page
uses a stored name only for an address AdGuard doesn't currently know at all — one it knows
without a name shows as its address, never as whatever it was called under a previous owner.

### The kv store

Six namespaces, all flat `prefix:…` keys with JSON or raw-string values. Nothing enumerates
them — every read is by exact key.

| Key | Value | Written by | Read by |
|---|---|---|---|
| `cursor:<source>` | opaque `next_cursor` string from the adapter | `_collect_and_store`, when the adapter returns one | `_build_context` → `SourceContext.since_cursor` |
| `state:<source>` | the source's latest "state of play", whole | `_collect_and_store`, every run | the rules' `FactSnapshot`, `/api/sources` (`data_quality.live`), today's-share and published-target lookups, reminders (`state:weduc`, `state:parentpay`) |
| `target:<source>:<subject>:<YYYY-MM-DD>` | `{islands, note, set_at}` — a parent's weekly override, keyed on the Monday | `set_target` | `get_target`; `clear_target` calls `del_kv` so the source's own published plan takes over again |
| `doc:<attachment-id>` | the LLM digest of one newsletter PDF | `DocumentReader.process_items` after a successful read | `get_cached` — presence is what stops a 28 MB newsletter being re-read and re-charged |
| `reminders:weduc:<16 hex>` | the model's reminder reading, plus `_model` | `ReminderBuilder._llm_reminders` | same, on the next page build |
| `querylog:cursor` | `{max_seen, newest_key, since, gaps[≤10], missed: {utc hour: seconds}}` (48 h of `missed`) | `QueryLogCollector.flush`, **in the same transaction** as the counts it covers | `_load_cursor` on the first poll after boot |

The reminders key hashes the message pool itself (`id`, `sent`, first 200 chars of `body`,
plus the child's class) and deliberately **not** today's date — `_verify` re-applies the
"not in the past" test on every build, so yesterday's reading is still correct today and
midnight doesn't force a fresh call. A new message, or an old one ageing out of the lookback
window, changes the hash.

`state:<source>` is the *latest* state, overwritten every run; `state_history` is the
archive. Both are written in the same block.

### Migration path

`CREATE TABLE IF NOT EXISTS` will not add a column to a table that already exists, so
`_migrate` runs after the schema: for each table in a `wanted` dict it reads `PRAGMA
table_info` and `ALTER TABLE … ADD COLUMN` for anything missing. Cheap, idempotent, and it
fails at startup rather than at query time on an upgraded `warden.db`.

Currently migrated: `audit.ref` and the `practice_attempts` columns. A `sqlite3.Error` reading a table's info skips that table rather than aborting boot.

There is no version stamp, no down path and no backfill — an added column is NULL on
existing rows. Two belt-and-braces guards cover a row read before `_migrate` could run:
`DB._col` returns None for a missing column when building a `Rule`, and `list_audit` tests
`"ref" in r.keys()` before using it.

### Retention and trimming

The LLM log is the only table trimmed automatically, because a world-state prompt runs to
tens of KB.

- **How many.** `LLM_LOG_KEEP = 300`. Every `add_llm_call` follows the insert with `DELETE
  FROM llm_calls WHERE id <= (SELECT MAX(id) FROM llm_calls) - 300`. The window is by id,
  not by row count.
- **Per field.** `LLM_FIELD_CHARS = 200_000`, applied by `clip()` to `system`, `prompt` and
  `response` only. `error` is stored whole.
- **What a truncation looks like.** The first 200,000 characters, then `\n\n… [truncated:
  <original length> characters in total]`. Marked in the text rather than done silently, so
  a reader can tell "this is all of it" from "this is the start of it".
- **Listings.** `list_llm_calls` never ships bodies; it substitutes `[N characters]` for
  each, where N is `length()` of the *stored* text — a clipped field therefore reports ~200k
  plus the marker, not its original size.
- **After the trim.** `GET /api/llm/{id}` returns 404 for a trimmed call ("the log keeps the
  recent ones") while its audit line survives — the summary outlives the transcript by
  design.

`service_hits` and `lookup_devices` are pruned by age: `prune_querylog`, run by the collector
on its first poll and then hourly, deletes hours (and addresses not seen) older than
`querylog.keep_days` (30). `automation_evaluations` keeps the last `AUTOMATION_EVAL_KEEP`
(500) and practice strokes the last `PRACTICE_KEEP_STROKES` (400), as above.

Nothing else is trimmed. `audit`, `signal_history`, `items`, `source_runs`, `state_history`
and `kv` grow without bound; there is no VACUUM anywhere. The only other deletes are
purposeful: `switch_pins` self-pruning (below), `delete_override`, `delete_rule`, and
`del_kv` for a cleared weekly target.

### An audit entry, and the link to a transcript

`AuditEntry`: `id`, `at` (defaults to now), `actor`, `action`, `target`, `detail`, `ok`,
`ref`. `actor` is `system` | `user:<account>` (a bare `user` only when no accounts are
configured) | `scheduler` | `evaluator` | `rule:<id>` | `source:<key>` | `weduc` | `llm` | …;
`action` is the
verb (`set_service`, `set_group`, `source_run`, `llm_call`, `override.expired`, …).
`ctx.audit()` writes the row and publishes `{"type": "audit", "entry": …}` on the EventHub,
so open browsers get the line without polling. `list_audit` returns newest-first.

`ref` is a pointer to a bigger record the line summarises. The only form in use is
`llm:<id>`:

1. `ctx.record_llm(call)` stores the exchange with `add_llm_call` and gets its id back.
2. It composes the one-line detail — model, backend, `N in / M out` when tokens are known,
   `X.Xs`, plus `— <error>` on failure.
3. It writes the audit line as actor `llm`, action `llm_call`, target `call.purpose or
   "llm"`, `ok=call.ok`, `ref=f"llm:{call_id}"`.
4. The feed row (`app.js auditRow`) matches `/^llm:(\d+)$/` on `ref` and draws a `prompt ⤢`
   button; clicking it fetches `GET /api/llm/{id}` and shows the system prompt, the message
   sent and the reply received. The feed carries only the id — never the text.

If the store itself fails, `record_llm` logs and returns 0 rather than raising: the model
call has already happened, and bookkeeping must not break the work it describes.

### state_history and what counts as a genuine change

`record_state_snapshot(source, state) -> bool` appends only when the facts moved.

- The hash is SHA-1 of `json.dumps(_without_clocks(state), sort_keys=True, default=str)`.
- `_CLOCK_FIELDS` — `now`, `collected_at`, `fetched_at`, `generated_at` — are stripped
  recursively through dicts and lists before hashing. An adapter re-stamps `now` at the top
  and `collected_at` inside `data_quality` on every collection; with those in the hash, an
  hour of identical Atom data archived 15 times a day.
- Only the **previous** row for that source is compared. This is "differs from the last
  snapshot", not "never seen before" — an A→B→A cycle appends three rows.
- The stored `payload` is the state *whole*, clocks included; stripping is for the
  comparison only.

The return value only decides whether a snapshot is archived. Rules are not woken by it:
they are woken by the signals a collection emits, and only when a signal they watch changes.
A target change calls `refresh_after_target_change`, which re-collects so the derived
signals are re-emitted against the new bar.

`state_history(source, limit=200)` returns `[{at, state}]` newest-first, served by `GET
/api/sources/{key}/history`.

### switch_pins

A pin records that a parent flipped one switch by hand. Key is `(group_name, service)`;
`_host` is the pseudo-group for host services started or stopped over SSH.

**Precedence.** While a pin is live the rules may not change that switch: a held
`set_service` is withheld and named in the audit line, and a held `set_group` is expanded to
the group's *unheld* switches so the rest still apply. A scheduled rule fired by `"signal"`
spares holds the same way; one fired by `"reset"` clears the pin and writes — the nightly
switchoff is the reset. The parent's hand outranks the model, enforced in code rather than
merely requested in the prompt.

**Expiry.** `expires_at` is supplied by the caller; `routes_actions._pin_expiry` computes
the next 04:00 in `settings.tz`, converted to UTC ISO. It is only the safety net for a
switch no schedule ever touches. It is read on every `/api/state`, every WS state push, every
signal-fired engine action and every evaluator pass — but a **reset**-fired rule (cron, or Run
now) deliberately does not read it, clearing pins instead, which is what makes the 8pm
switch-off the daily reset. `active_pins(now_iso)` deletes `expires_at <= now` before
reading, so the table self-prunes on every read — and it is read on every `/api/state`,
every WS state push, every engine reset and every evaluator pass.

**Clearing.** `clear_pins(pairs)` returns how many existed. Called when a manual write fails
(unpin, so a switch that never moved isn't held), by reset-fired rules, and by a quick
action's timed revert — which skips any switch whose pin `created_at` is newer than the
revert's `armed_at`, on the grounds that someone changed their mind by hand in the meantime.

Pins are created *before* the AdGuard write, so the WS push inside `_mutate` already carries
the hold and the badge appears with the flip.

### overrides

An override exempts **one device** from Warden's group-level writes, so a scheduled rule
can't silently undo a parent's manual unblock. One row per client, `kind` always `"unblock"`
in practice.

**Enforcement.** `main.py` wires `ctx.adguard.active_overrides = lambda:
db.active_override_names(utcnow().isoformat())` — a callable, not a set, so every write sees
the live answer. `AdGuardService._apply` skips exempt names on each group write.
`set_device_services` deliberately ignores overrides: it is the lever used when the
exemption is being created or lifted, and must not be blocked by itself.

**Expiry.** `expires_at IS NULL` means forever, until cancelled — `active_override_names`
matches `IS NULL OR > now`, and `expired_overrides` matches `IS NOT NULL AND <= now`, so a
forever override is never swept. Two different clocks set it: the Devices page offers `2h` /
`4h` / `24h` / `forever`, while a manual per-device *allow* through `/api/actions/client`
uses the same next-04:00 as a switch pin. A manual *block* through that route deletes any
standing override.

**The sweep.** `OverrideKeeper` runs every 60s: take `expired_overrides(now)`, delete the
row **first** (while it stands the device is exempt, and the re-block goes through the very
service the exemption guards), re-block via `set_device_services`, audit `override.expired`
(`ok=False` if the re-block failed), then `after_change`. Deliberately dumb and idempotent —
if Warden is down when an override expires, the next sweep after boot catches it.

Overrides are written before the AdGuard call and deleted again if that call fails, so a
failed unblock never leaves a phantom exemption.
