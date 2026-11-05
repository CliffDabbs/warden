# Rules rework — Trigger → Rule → Outcome, model-driven at runtime

> **Status: done, 2026-09-25. This is the only rules engine.** Both engines were briefly
> live at once (`WARDEN_RULES_V2=on`) and competing, so the shadow week was skipped: v1 was
> switched off, its code unwired, the flag removed, and seed-3 split by hand into its three
> parts. §13 records that cut-over. Live contract:
> [`warden/INTERFACES.md` § Rules](../warden/INTERFACES.md).

## 1. The problem, in evidence

Warden has two rule engines and a keyword classifier that decides which one a sentence
goes to. A "deterministic" rule (cron + typed actions) is cheap and fixed. A "dynamic"
rule is one prose blob in which *when to look*, *what is true*, *what to do* and *when to
look next* are all answered by **one model call with one output schema**, at every
wake-up. That single call is the convolution: four responsibilities, one prompt, one
reply, and no way to inspect, test, cache, or fix any one of them on its own.

It shows in the live database. `seed-3` says "on days he is not at school take the first
look at 8am … check hourly on the hour until 7pm, and stop early once he is on track".
Sunday 20 September (BST), from the audit table:

| Local time | What seed-3 did | What the text says it should have done |
|---|---|---|
| 06:00 | evaluated, TV blocked | not before 08:00 |
| 07:00 | evaluated, TV blocked | not before 08:00 |
| 08:00 | evaluated, TV blocked | first look |
| 09:00 | declared on track, **kids allowed, TV left blocked** | both groups on, then stop |
| 13:00 | evaluated again, TV allowed | should have stopped at 09:00 |

Read as three separate decisions: the *trigger* decision was wrong twice (woke early), the
*rule* decision was right (on track at 09:00), and the *outcome* decision was wrong once
(half applied). Today none of that can be seen, because the card shows one sentence and
the journal holds one 20k-token exchange.

Three further symptoms of the same cause:

* **The only cost lever is household policy.** "Stop checking early once he is on track"
  and "no need to check while he is at school" are in the rule text because there was
  nowhere else to put them. The rule's *verdict* cannot be cached, because the call that
  produces it also produces the schedule and the actions.
* **Nothing is separately testable.** "Evaluate now" runs all four decisions and applies
  the result. There is no way to ask "is he on track?" without also risking a switch
  flip, or "what would this outcome do right now?" without a verdict.
* **The wake heuristics exist because the trigger is implicit.** `is_due`,
  `wakeable_early`, `EARLY_WAKE_WINDOW`, `on_data_change` and `test_wake_semantics.py`
  are guesses about which data a rule cares about. The rule never says; the engine
  infers it from how soon the rule planned to wake.

## 2. The model

Cliff's framing, kept as the vocabulary: a **Trigger** says when to look, a **Rule** is a
test that is true or false given the state of the system at that moment, and an
**Outcome** is what the answer causes. The stored object that holds the three is an
**Automation**. The UI tab can stay called "Rules".

Every part is written in plain English by default and **judged by the model at runtime**,
against the live Facts snapshot. Every part can instead be picked from a menu ("at 20:00
every day", "Do X to Y") when the person prefers, and a picked part runs without the
model. The choice is per slot, per automation.

| Part | The one question it answers | Model input | Model output (schema) | When it runs |
|---|---|---|---|---|
| Trigger | when should this automation look next, and what should wake it? | trigger text, clock, school calendar, watched signals' last change | `Plan {next_at, watch: [signal keys], why}` | after every evaluation, and daily at 00:05 |
| Rule | is it true right now? | rule text, Facts snapshot | `Verdict {value, explanation, facts_used, missing}` | when a trigger fires, unless cached (§2.2) |
| Outcome | given that answer, what should happen right now? | outcome text, branch, Verdict, switches, holds, action catalogue | `Resolution {actions, reason}` | only when a verdict fires |
| Facts | what is the state of the house at this instant? | — | `FactSnapshot` | built once per evaluation, in code |

Three small, single-purpose model calls instead of one large one. Each has its own
prompt, its own output schema validated in code, its own verbatim journal entry
(`record_llm` purpose `trigger:<id>`, `rule:<id>`, `outcome:<id>`), and its own section on
the card.

### 2.1 Triggers

Written as English: *"On school days first look at 4pm, then hourly until 7pm. On other
days start at 8am. Also look whenever Luke's Atom progress changes."* Or picked: `at
"20:00"`, `every 60m between 16:00–19:00`, `when atom.luke.on_track becomes true`.

The trigger is **model-planned, engine-executed.** The planner call reads the trigger
text and the calendar facts and returns a Plan:

```json
{"next_at": "2026-09-22 16:00",
 "watch": ["atom.luke.completed_week_to_date", "atom.luke.assignments_outstanding"],
 "why": "school day; first look at 16:00, then hourly to 19:00"}
```

The engine arms `next_at` as a one-shot job (as `arm_next_check` does today, with the same
5-minute / 7-day clamps and the same re-arm on boot) and subscribes to the `watch` keys
on the `SignalBus`. **A change to a watched key fires the automation; a change to any
other key does not.** That replaces `is_due`, `wakeable_early`, `EARLY_WAKE_WINDOW` and
the `on_data_change` plumbing with a list the trigger itself supplied. The planner is
re-run after each evaluation (so "hourly until 7pm" advances) and once a day so a
calendar change (INSET day added) is picked up.

A picked trigger needs no planner: `at` is a cron job, `when <key> becomes <v>` is a
watch list of one, `every` is an interval inside a window.

Every trigger may carry a **guard**, `only_if`, in the same form as a Rule (text or
picked). A guard that fails means *do not look*; a Rule that fails means *look, and the
answer is false*, which runs `when_false`. "At 4pm on a school day, if Luke is on track
unblock, otherwise block" puts "school day" in the guard. Put it in the Rule and every
non-school day would evaluate false and block him.

### 2.2 Rules

Written as English: *"Luke is on track with his Atom learning: a seventh of this week's
island target by the end of Monday, two sevenths by Tuesday, and so on. A parent-set
assignment with a due date that is today or past and still unstarted means he is NOT on
track, whatever the island count. Assignments with no due date set more than a week ago
are extras — ignore them."*

The judge call gets **only** that text and the Facts snapshot, and returns a Verdict:

```json
{"value": false,
 "explanation": "By end of Sunday the full 18 are due; completed_week_to_date is 15. No overdue assignments.",
 "facts_used": ["atom.luke.week_to_date", "atom.luke.assignments"],
 "missing": []}
```

It is never asked what to do about it or when to look again. That is what makes the
verdict **cacheable**: it stays valid until one of `facts_used` changes on the bus or a
trigger fires. A planner that says "hourly until 7pm" therefore costs one judge call per
hour only when the underlying data moved, and nothing at all when the 17:00 poll brought
back the same facts as the 16:00 one. This is the cost lever that today has to be written
into the household policy.

`missing` names facts the judge needed and could not find. A verdict with `missing`
non-empty is recorded and **does not fire an outcome**; the card shows what was missing,
which is also the signal that an adapter should publish a fact it does not yet publish.

Freshness stays a hard guard in code: if any source behind `facts_used` is not live
(`data_quality.live` false), the evaluation is recorded as `refused: <source> not live`
and nothing moves. Per automation, not global as today.

A picked Rule is an expression tree over facts (`all` / `any` / `not`, leaves `fact
<comparator> value`), evaluated in code, for the cases where the person would rather have
exactness than prose. Optional; not needed for any of the five live automations.

### 2.3 Outcomes

An outcome is **resolved when it fires, never when it is saved.** Saving stores the
outcome as written; each firing turns it into a concrete action list against the house as
it is at that moment. Two forms, freely mixed, `when_false` optional in both.

**Plain text — interpreted at fire time.** The resolver gets the sentence, which branch
it is on, the Verdict with its explanation, the current switches and holds, and the
action catalogue (today's `action_catalog`: group/service, device/service, host services,
each with its current state). It returns typed actions and a one-line reason. It is not
asked *whether* — the Rule decided — or *when* — the trigger decided — only *how*.

```yaml
outcomes:
  when_true:  "Switch everything back on for the kids group and the TVs — the same set the 8pm rule turns off, not just the streaming ones."
  when_false: "Everything off for the kids group and the TVs."
```

**Picked — "Do X to Y".** Typed, but Y is a selector that resolves live, not a frozen
list. `set_group` already resolves a group's service list at fire time; this generalises
it, and needs one optional `category` field on `services:` in `warden.yaml`:

```yaml
outcomes:
  when_true:
    - { set: allowed, groups: [kids, tv] }                        # every managed service, as configured now
    - { set: allowed, category: streaming, groups: [kids, tv] }
    - { set: blocked, service: youtube, device_of: luke }         # the subject's devices, by tag
```

Both forms expand to the existing typed union from `schema.py` and run through the
existing `RuleEngine._execute` with its hold handling, which stay as they are. Guard rails
in code, for both:

* only catalogue actions, re-validated against config (as `_parse_actions` does today,
  extended to accept `set_client_service`, which it currently drops);
* **idempotence**: the apply step reads the target's current state from the snapshot and
  skips a write that would change nothing, recording `already blocked`; today that is a
  prompt instruction;
* **hold policy** is an explicit field with today's defaults — `holds: reset` for time
  triggers (the 8pm switch-off *is* the reset a manual unblock waits for), `holds:
  respect` for fact-driven triggers (automation must not undo a parent's hand);
* a resolution that errors, times out or returns nothing usable is recorded as
  `outcome unresolved: <why>`, nothing moves, and the verdict is not marked as acted on,
  so the next firing retries.

### 2.4 Facts

`FactSnapshot` is built once per evaluation, in code, so all three decisions see the same
instant:

| Section | Contents | Source today |
|---|---|---|
| `signals` | latest value, `at`, source, subject, `describe` | `SignalBus.all()` + `config.signals` |
| `sources` | each source's stored "state of play", with `data_quality` | `kv state:<key>` (what `build_world` reads now) |
| `clock` | local now, date, weekday | `settings.tz` |
| `calendar` | `school.upcoming_days`, `next_school_day` | the weduc state |
| `switches` | every group/service and device/service state | `adguard.snapshot()` + `list_devices` |
| `holds` | active pins | `db.active_pins` |

Each model call receives the **slice it needs**, not the whole snapshot: the planner gets
clock, calendar and the watched keys' timestamps; the judge gets signals and sources; the
resolver gets switches, holds and the catalogue. That alone is most of the token saving
over today's one-call design, which sends everything to answer everything.

Adapters go on publishing rich, explained facts (the Atom adapter's `week_to_date`,
`even_pace_reference`, `todays_requirement` blocks; practice's `streaming_earned` ledger).
The more the facts layer says, the shorter and more reliable every judge call is. Where a
piece of arithmetic keeps being re-derived by the judge, moving it into the adapter as a
fact with an `explain` is the standing recommendation, never a requirement.

## 3. The automation spec

Stored as JSON in a new `automations` table, one row per automation, with each part as
written plus its latest Plan / Verdict / Resolution and their timestamps.

```yaml
id: seed-3
name: Streaming follows Atom
enabled: true
trigger:
  text: >
    On school days take the first look at 4pm, then hourly on the hour until 7pm.
    On days he is not at school — weekends, holidays, INSET days, closures — start
    at 8am. Also look whenever Luke's Atom progress or assignments change.
  only_if: null
rule:
  text: >
    Luke is on track with his Atom learning: a seventh of this week's island target by
    the end of Monday, two sevenths by Tuesday, and so on up to the full target by Sunday.
    Take the target from the Atom source's week_to_date.target.weekly_islands and his
    progress from completed_week_to_date. A parent-set assignment with a due date that is
    today or past and still unstarted means he is NOT on track. Assignments with no due
    date set more than a week ago are extras — ignore them.
outcomes:
  when_true:  "Switch everything back on for the kids group and the TVs — the same set the 8pm rule turns off, not just the streaming ones."
  when_false: "Everything off for the kids group and the TVs."
holds: respect
```

Same words as today's seed-3, in three boxes instead of one. What is *not* in it: "stop
early once he is on track" (the verdict cache does that), "do not check again until the
next day's start time" (the planner does that), and the YouTube-on-his-laptop paragraph
(`practice.locked_services()` already holds that one switch shut and a group-wide allow
already leaves it alone).

## 4. Evaluation, precisely

1. A trigger fires: the armed `next_at` job, a watched key changing on the bus, an `at`
   cron job, or the API (manual).
2. Take the automation's lock. One evaluation in flight per automation.
3. If the firing was time-based and the Rule's last `facts_used` include source facts,
   `await registry.ensure_fresh()` (the collect-before-evaluate invariant, unchanged).
4. Build the `FactSnapshot`.
5. Guard: evaluate `trigger.only_if` (text → a judge call on the guard's slice; picked →
   in code). False → record `guarded`, go to 10.
6. Rule: if the cached Verdict is still valid (no `facts_used` key changed since, and the
   firing was a watched-key change rather than a time trigger) reuse it; otherwise call
   the judge. `missing` non-empty → record `undecided: <missing>`, go to 10. Any
   `facts_used` source not live → record `refused: not live`, go to 10.
7. If the verdict equals the last one that was acted on and the firing was a watched-key
   change → record `unchanged`, go to 10. (Time triggers always proceed; writes are
   idempotent.)
8. Outcome: resolve `when_true` / `when_false` against the snapshot (resolver call for
   text, expansion in code for picked). Unresolved → record it, go to 10 without marking
   the verdict as acted on.
9. Apply: per action, skip if already in the wanted state, apply hold policy, execute via
   `_execute`, record `applied` / `already` / `spared: hold` / `error`. Mark the verdict
   as acted on.
10. Re-plan: run the trigger planner (text) or compute the next cron instant (picked);
    arm `next_at`, refresh the watch subscriptions.
11. Persist one evaluation record — which trigger fired, guard result, Verdict (cached or
    fresh, with explanation and `facts_used`), the outcome as written and the list it
    resolved to with the reason, per-action results, the new Plan — audit one line,
    `after_change`.

Every early exit is recorded with its reason, so "why didn't it fire?" always has an
answer on the card, and the answer names which of the three parts stopped it.

## 5. The five live automations, rewritten

| Today | Trigger | Rule | Outcome |
|---|---|---|---|
| seed-1 "At 8pm every day, block everything for the kids group and for the TVs, and stop the Plex server" | picked `at 20:00` | none (always true) | picked: `set blocked groups [kids, tv]`, `host plex_server stopped` |
| a7c2597a "At 7am every day, start the Plex server" | picked `at 07:00` | none | picked: `host plex_server running` |
| fb63ac4f "At 9.15pm every day, unblock all the streaming services…" | picked `at 21:15` | none | picked: `set allowed category streaming groups [kids, tv]` (today: eight frozen actions) |
| 3eb03218 "At 11.45pm every day, block all the streaming services again…" | picked `at 23:45` | none | picked: `set blocked category streaming groups [kids, tv]` |
| seed-3 | text (§3) | text (§3) | text (§3) |

The four cron rules migrate with a function from `CompiledRule(trigger=schedule,
actions=[…])`. A `dynamic=True` rule is imported with its whole text in the Rule box and
empty trigger and outcome boxes, disabled, with a compiler draft of the split attached
for the builder to show — the split is confirmed by a person, not applied blind.

## 6. What goes, what stays

**Replaced.** `rules/evaluator.py` splits into three modules under `rules/v2/`:
`planner.py` (trigger → Plan), `judge.py` (rule → Verdict, with the cache), `outcomes.py`
(outcome → Resolution; keeps today's `action_catalog`, `_parse_actions` and `apply`). The
single `_SYSTEM` prompt becomes three short ones. `build_world` becomes `facts.py` with
per-call slices.

**Deleted** (≈500 lines plus a test):

* `is_due`, `wakeable_early`, `EARLY_WAKE_WINDOW`, `evaluate_all`'s admission logic,
  `_evaluate_guarded`'s 60-second dedupe, `_eval_tick` and `_eval_trigger` (the
  safety-net tick is replaced by the daily re-plan plus re-arm on boot), global
  `stale_sources` (now per `facts_used`).
* `SourceRegistry._changed_since_eval` and the `on_data_change` plumbing — the bus
  subscription on watched keys replaces it; the registry stops knowing the evaluator
  exists.
* `CompiledRule.dynamic`, `RuleCompiler._is_dynamic`, `_DATA_WORDS` (the classifier).
* `scripts/test_wake_semantics.py`, rewritten as tests of the watch-list semantics.

**Kept unchanged:** the `Action` union and `_execute` with its hold rules, `SignalBus`,
every adapter, `ensure_fresh`, `arm_next_check` / `restore_next_checks` and the 5m/7d
clamps (now driven by the Plan), quick actions and their revert, device overrides, the
practice ledger and `locked_services`, `complete_json` and the verbatim journal, auth.

**Changed:** `schema.py` (Automation spec beside the kept `Action`s), `db.py`
(`automations`, `automation_evaluations`), `routes_rules.py` (spec in and out; `/test`
per part), `compiler.py` (splits a sentence into the three boxes as a draft), `app.js`
(builder + card), `vocab.py` (facts catalogue for the pickers), `models.py`
(`ServiceConfig.category`), `Settings` (a model per part: planner and resolver on the
cheap model, judge on `eval_model`).

## 7. Authoring: the low-code surface

**Builder**, three boxes, each with a *text | pick* toggle:

* **WHEN** — a sentence, or trigger chips ("At 20:00 every day", "When
  atom.luke.on_track becomes true", "Every hour 16:00–19:00"). Beside it, the current
  Plan: "next look Tue 16:00 · watching 2 signals", with the planner's *why*.
* **IF** — a sentence, or the expression tree. Beside it, the latest Verdict:
  "FALSE — 15 of 18 due by end of Sunday", the facts it used, and anything missing.
* **THEN / OTHERWISE** — a sentence per branch, or selector rows (*set · state · for
  groups / category / device of*). Beside each, "right now this would: …", resolved live
  on demand — for a sentence it is a preview of how it reads today, not what it is fixed
  to; for selectors it is what they currently expand to.

**"Describe it"** — one sentence box above the three. The compiler splits it into a draft
trigger / rule / outcome, fills the boxes, and the person saves *the boxes*. A time
trigger or a plain "block X for Y" outcome is offered as a pick; anything else stays as
words.

**Test, per part** — *Test trigger* shows the Plan it would make now. *Test rule* returns
the Verdict and explanation and touches nothing. *Test outcome* shows the action list the
branch resolves to now, applied to nothing. *Test all* runs §4 steps 3–8 dry. This is the
separately-testable property that today's single call cannot offer.

**Card** — the three sentences, each with its latest decision under it (Plan · Verdict ·
Resolution), the time of the last evaluation and what stopped it if anything did, and
the next planned look.

## 8. Decisions needed before building

1. **Which model for which part.** Proposed: planner and resolver on the compile model
   (Haiku); judge on `WARDEN_EVAL_MODEL` as today. The judge is the only call that needs
   to reason over source state.
2. **Verdict cache policy.** Proposed as §2.2: valid until a `facts_used` key changes or a
   time trigger fires. Alternative: always re-judge on any firing (simplest, costs more).
3. **Are picked Rules in v1?** The expression tree is the only picked form none of the
   live automations needs. Proposed: defer it; text and picked triggers and outcomes are
   in v1.
4. **Naming.** Automation / Trigger / Rule / Outcome as here, or keep "rule" for the
   container and call the test a "condition". The plan uses Cliff's words.
5. **Migration of seed-3.** Take the §3 split as written, or re-split from the original
   text by the compiler and review the draft.

## 9. Phasing

| Phase | Work | Behaviour change | Size |
|---|---|---|---|
| **0 — split the call, in shadow** | Inside today's evaluator, run the three-call version (planner, judge, resolver) *beside* the existing single call on every seed-3 evaluation and journal all four. Compare plans, verdicts and resolutions for a week. No schema change. | none (single call still acts) | S |
| **1 — engine** ✅ | `rules/v2/`: `spec.py`, `facts.py`, `expr.py`, `planner.py`, `judge.py`, `outcomes.py`, `migrate.py`, `engine.py`. Migration for `dynamic=False` rules. 103 offline tests with a scripted model (`scripts/test_rules_v2.py`). Flag `WARDEN_RULES_V2=off / shadow / on`. | none (flag off) | L |
| **2 — surface** ✅ | API (`/api/automations`, `/describe` → draft split, `/test` per part), the splitter prompt, builder UI with write/pick per box and per-part Test buttons, card, facts catalogue, `category` on services, per-part model settings. 88 API checks + 30 jsdom UI checks. | none (flag off) | L |
| **3 — shadow** | Flag `shadow`: v2 evaluates every migrated automation and records what it *would* do; v1 still acts. Compare for a week, seed-3 in particular. | none | S |
| **4 — cut over** | Flag `on`; v1 stops. Delete §6. Rewrite README "How a rule works", USER-GUIDE §3, INTERFACES "Compiled rules" → "Automations". | yes | M |

Phase 0 is the cheap experiment: it answers "does splitting the call fix the §1
failures?" against real evaluations before any of the new structure exists.

## 10. Non-goals

Adapters' collection, the signal bus contract, quick actions, device overrides, the
practice page and its ledger, access control, and the reminders page are untouched. The
`Action` vocabulary does not grow in this rework beyond the selectors in §2.3; `notify`
and similar outcomes are a later addition once the engine is in.

## 11. Phase 1, as built

Built 2026-09-22 in `warden/warden/rules/v2/`, ~2,100 lines plus a 103-check offline
suite (`scripts/test_rules_v2.py`: no server, no network, no model — every model call is
a scripted reply, so what is under test is Warden's own logic). `WARDEN_RULES_V2`
defaults to `off`, and with it off `RulesV2` is constructed but never started: no
scheduler, no bus subscription, no jobs. v1's three test suites still pass unchanged.

| File | Holds |
|---|---|
| `spec.py` | `Automation`, the three part-specs, the expression tree, `Plan` / `Verdict` / `Resolution` / `Evaluation` |
| `facts.py` | `FactSnapshot`: one instant, per-call slices, fact resolution, freshness, the cache fingerprint |
| `expr.py` | the picked expression evaluator, three-valued, pure |
| `planner.py` | trigger → `Plan`; cron arithmetic for picked, one small call for written |
| `judge.py` | rule → `Verdict`, and the cache |
| `outcomes.py` | catalogue, selector expansion, the resolver call, idempotence, apply |
| `migrate.py` | v1 `Rule` → `Automation` |
| `engine.py` | the §4 loop, jobs, watch subscriptions, shadow mode |

**Verified against the real rules.** All four deterministic rules migrate to *identical*
action lists — seed-1's three, a7c2597a's one, fb63ac4f's and 3eb03218's eight each.
seed-3 imports disabled with its text in the rule box, as designed.

### What the build changed about the plan

* **The verdict cache is finer than §4 step 6 said.** The plan had a time-based firing
  always re-judge, which contradicted §2.2's cost claim. Instead the fingerprint always
  carries the local **date**, and carries the **hour** only when the rule actually reads
  the clock (a `TimeTest` in a picked rule; a time phrase in a written one). So a
  verdict survives an identical poll and a time firing alike, but cannot survive
  midnight — which is what "by the end of today" needs. This is the cost saving §2.2
  promised, made safe at the day boundary.
* **UNDECIDED is a first-class answer.** `Verdict.value` is `Optional[bool]` and
  `null` never fires an outcome. The expression evaluator is three-valued throughout
  (`all(false, undecided)` is false; `all(true, undecided)` is undecided). Two-valued
  logic here would mean a scraper being down reads as "not on track", which takes
  something away from a child for a reason that has nothing to do with him.
* **Staleness is checked twice.** Once *before* the judge, against the previous
  verdict's `facts_used` — so a known-stale source costs nothing — and again after,
  against what this judgement actually used.
* **A verdict that names no facts is never cached.** It gets an empty fingerprint and
  says so on the card, rather than being re-used on unknown grounds.
* **Picked expressions are in v1 after all** (§8 Q3 proposed deferring them). A guard
  needs the same form as a rule, and having it in code is what lets the engine be
  tested without a model at all. The *builder UI* for them is still deferred.
* **A picked outcome holds selectors and literal actions mixed**, which is what makes
  migration lossless: v1 hands over concrete actions, and a person can swap one for a
  category selector later.
* **v1's `_execute` is reused rather than copied.** It carries the AdGuard dispatch and
  the hold semantics that took real incidents to get right; two copies during the
  shadow period would be two chances to diverge. At cut-over it moves to a shared
  module.
* **Picked clock triggers get real cron jobs**, not just the planned one-shot, so they
  survive an evaluation that failed to re-plan. The daily 00:05 re-plan is the backstop
  for everything else.
* **`on_fact: "*"`** means "whatever the rule reads" — the `on_change` trigger from
  §2.1, resolved from the picked expression or the last verdict's `facts_used`.

### Still open

§8's questions stand, and Q2 is now answered by the cache above.

## 12. Phase 2, as built

Built 2026-09-23. The surface: an API, a sentence splitter, a facts catalogue and the
three-panel builder. Still nothing fires while the flag is `off` — but you can now
build, test and store automations through the UI, which is the ordering Phase 3 needs.

| File | Holds |
|---|---|
| `rules/v2/catalog.py` | the vocabulary: facts with live values, comparators per type, groups, services, categories, devices, host services |
| `rules/v2/describe.py` | one sentence → a draft split into the three parts |
| `api/routes_automations.py` | CRUD, `describe`, `test`, `run`, `import`, `catalog`, `evaluations` |
| `web/static/js/app.js` | the Automations view: cards, the builder, per-part Test |
| `scripts/test_automations_api.py` | 88 checks against the real app, fake AdGuard, no model |
| `scripts/ui/test_automations_ui.mjs` | 30 checks that the view actually renders (jsdom) |

**The API.** `GET /api/automations` reports the mode alongside the list, so the UI never
has to guess whether anything is live. `POST /api/automations/test` takes a spec that
may never have been saved and a `part` of `trigger | guard | rule | outcome | all`, and
applies nothing — that is the separately-testable property v1 could not offer, and the
reason "test this rule" was never a button. `POST /api/automations/describe` returns a
draft and saves nothing. Every mutating route is a POST/PUT/DELETE, so `auth.py`'s
method-based gate already covers them; the generated sweep in `test_access_control.py`
confirms it.

**Editing throws away the decision that belonged to the old wording.** Change the
trigger and its `Plan` is dropped; change the rule and its `Verdict` and
`last_acted_value` go. Change only the outcome and both survive. v1 had the same
instinct for its wake-ups; here it is per part, because the parts are separate.

**The splitter.** One prompt, one job: of everything in this sentence, what is *when to
look*, what is *what must be true*, and what is *what that causes*. It is told the
guard-versus-rule distinction explicitly, because that is the mistake with teeth — put
"it is a school day" in the rule and every weekend answers false and blocks the child
all holiday. With no model it falls back to v1's deterministic parser plus `migrate`,
so "at 8pm block YouTube for the kids" still splits correctly offline. It never saves;
the person saves what they see.

**The builder.** Three panels, each with a write/pick switch and its own Test button.
Picked triggers are rows of kind plus inputs; a picked rule is an `all`/`any` of
fact, time-of-day and weekday tests, each showing the fact's live value beside it; a
picked outcome is rows of *state · scope · targets* where the scope resolves at fire
time. Cards render a deterministic English summary from the spec — never a model's
description of itself — plus the latest Plan, Verdict and outcome underneath.

### What the Phase 2 build changed about the plan

* **The tab is always visible, not gated on the flag.** §7 implied the surface follows
  the engine, but that is backwards: you need somewhere to write and check automations
  *before* turning shadow on. The mode is stated in a banner at the top of the page
  instead, and `Run` is labelled "Run (dry)" while the engine is off.
* **A run with the flag off records nothing.** It is a dry run, so it leaves no
  evaluation row. Asserted, because the alternative reads as a real firing in the
  history.
* **`category` went into `warden.yaml`** for the four streaming services and Xbox.
  Adding a key is safe for the running container, which ignores unknown config fields.
* **A picked rule is a flat `all`/`any` of leaves in the UI.** The engine supports
  arbitrary nesting; the builder does not yet, and says so by offering one combinator.
* **The UI has its own test.** `node --check` proves app.js parses, which is not the
  same as the view rendering — and a throw in `renderAutomations` would blank the tab
  with nothing in Python noticing. The jsdom run exercises the cards, the builder, the
  write/pick switches and the four other views.

## 13. Cut-over, as done (2026-09-25)

Phases 3 and 4 collapsed into one step. With the flag `on`, v1 and v2 were both firing the
four clock rules every day, and seed-3 ran only under v1. "Let's just have one set of rules
— it's a home project."

* **One engine.** `RulesV2` became `RuleEngine` (`ctx.engine`). The off/shadow/on modes are
  gone: every firing applies, and the only thing that doesn't is a `dry` Test.
* **v1 unwired.** `evaluator.py`, v1's `engine.py`, `routes_rules.py`, `migrate.py` and
  `test_wake_semantics.py` are no longer imported by anything (their deletion is left to a
  person). v1's `_execute` and quick-action revert moved to `rules/dispatch.py`
  (`Dispatcher`, `ctx.dispatch`), as §11 planned. `RuleCompiler` keeps only the model client
  and the offline parser; the registry's `_changed_since_eval` / `evaluate_all` plumbing is
  gone, and signals are the only way data reaches a rule. `/api/rules` is gone; the UI has
  one **Rules** tab (the builder); kids' Run is `/api/automations/{id}/run`.
* **Seeding** from `warden.yaml` goes through the offline parser + `describe.from_parsed`.
* **seed-3** split by hand, in the household's own words, all three parts written. Tested
  against a copy of the live db with the real model before enabling: trigger → 16:00 on a
  school day, rule → false (9 of 14), both outcomes → both whole groups.
* **Two fixes the test turned up.** (1) The resolver read any `state` other than the literal
  `"blocked"` as `allowed` — a "keep everything blocked" outcome came back as
  `group=allowed`. It now refuses a missing/unknown state, and an outcome whose every action
  is refused is `unresolved` (retried), not a quiet no-op. (2) The planner was never shown the
  latest verdict, so "stop early once he is on track" could not be honoured; it now gets
  `latest_verdict`. Also: startup plans any enabled rule that has no plan.
* **Rollback:** image `warden:pre-single-rules-20260925`, db backup
  `data/backups/warden-pre-single-rules-20260925.db`.
