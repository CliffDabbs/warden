# Warden

A first-class web hub for parental controls. It gives you **web controls over AdGuard
Home** ("adaware"), a **plain-English rules engine**, and **pluggable website scrapers**
that feed the rules — all in one container. No Home Assistant in the loop.

> "When Luke has completed his Atom Learning, allow YouTube for the kids."
> "At 8pm every day, disable all kids devices."

You write rules like that. Warden splits each into when to look, what must be true and
what that changes, and runs them against AdGuard directly.

---

## Why this exists / what it replaces

This repo used to drive AdGuard through Home Assistant (see `../packages`, `../iac`,
`../docs`). Warden folds the two good ideas from that work into one product:

| Old piece | Became |
|---|---|
| `iac/deploy.py` reconciling `screentime.yaml` → AdGuard + HA | Warden's **AdGuard service** + `config/warden.yaml` (live, no HA) |
| The multi-source **digest platform** contract (`../docs/sourceadapterCONTRACT.md`) | Warden's **pluggable source adapters** + **signal bus** |
| HA automations / schedules | Warden's **plain-English rules engine** (cron + signal triggers) |

## Architecture

```
 Web UI (no-build SPA)  ── /api + /ws ──►  FastAPI
        │                                    │
        │              ┌─────────────────────┼───────────────────────┐
        ▼              ▼                     ▼                        ▼
   Dashboard     AdGuard service      Rules engine            Source registry
   Reminders     (live + fake)        + scheduler              (pluggable)
   Numbers
   Devices        clients/services    ⏰ cron + signal          ┌ atom      (Google SSO,
   Attempts       rules/protection    🧠 planner/judge/        │            captured once)
   Rules          query log (read) ──► who-tried-what tally
   Sources                             resolver per rule       ├ weduc     (form login,
   Activity      Host control                                  │            self-recapturing)
   About         (SSH → QNAP)                                  └ parentpay (SSO off Weduc)
                       │                     ▲                        │ emits
                       ▼                     │ reacts                 ▼
                AdGuard Home @10.7.11.29   Signal bus ◄──────────  Signals
                Plex on the NAS @.21       (latest + history)     SQLite (state + history)
```

- **Sources are pluggable.** Adding one (e.g. a rugby-club WhatsApp export) means writing
  one adapter to `warden/adapters/base.py` and adding a block to `config/warden.yaml` —
  the core never changes. `atom`, `weduc` and `parentpay` ship as examples.
- **Signals are the bridge.** An adapter emits typed facts like
  `atom.luke.daily_complete = true`; rules react to them.
- **Runs anywhere.** With no AdGuard reachable it falls back to an in-memory *fake*
  (set `ADGUARD_MODE=live` to remove the fallback so failures surface instead); with no
  Anthropic key *and* no `claude` CLI picked rules still run and a built-in parser still
  splits plain sentences (written parts wait for a backend); and every source ships
  fixtures you can run on demand. So it always boots and demos. What it will *not* do is
  quietly substitute: a **live** run that cannot reach its portal fails and keeps the
  previous data, rather than passing fixtures off as real.

## Quick start (local)

```powershell
cd warden
py -3 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
copy .env.example .env        # set ADGUARD_PASS (and optionally ANTHROPIC_API_KEY)
.venv\Scripts\python.exe -m warden
```

Open <http://localhost:8080>. (Run this way, Warden serves on `WARDEN_PORT` directly —
the container is what publishes it on port 80.)

## Quick start (container)

```bash
cp .env.example .env          # fill in creds
docker compose up -d --build
```

The image is based on `mcr.microsoft.com/playwright/python`, so the headless scrapers
have Chromium ready to go.

## Configure it — `config/warden.yaml`

One file defines your **groups** (kids/tv, each claiming AdGuard clients by tag — tag a
device `user_child` and it joins the kids group with no config entry of its own),
**clients** (only the devices you want tied to a named person), **services** (the on/off
toggles), **subjects** (people), **sources** (scrapers + cron), **quick_actions** (the
Dashboard's buttons), **hosts** / **managed_services** (the SSH lever), and the **signal
vocabulary** rules can name.

It is read **once at startup** — edit it and restart (`docker compose restart warden`).
Secrets never live here; they come from `.env` via the names in each source's `secrets:`
map.

## How a rule works

Every rule has three parts, each **written** in plain English or **picked** from menus:

| Part | Question it answers | Written → decided by | Picked → runs as |
|---|---|---|---|
| **When** (trigger) | when should it look? | the *planner*: `{next_at, watch}` | cron / "every N min" / a fact changing |
| **If** (rule) | is it true right now? | the *judge*: `{value, explanation, facts_used}` | an expression over facts |
| **Then / Otherwise** (outcome) | what should that change? | the *resolver*: `{actions, reason}` | selectors ("block the kids group", "all streaming") |

A picked part runs in code with no model. A written part is **re-read at every firing**,
never compiled at save time, so "on track" or "school day" means what it means *today*.
Each part has its own Test button in the **Rules** tab, and nothing a Test decides is applied.

- **Describe it.** Type one sentence and Warden splits it into the three boxes as a draft;
  you check and save the boxes. With no model a plain "at 8pm block YouTube for the kids"
  still splits, via a built-in parser. The yaml `rules:` seeds use that parser on first boot.
- **Guard vs rule.** "Only on school days" is a *guard* on the trigger ("don't look"), not the
  rule ("look, the answer is no"). Putting it in the rule would block the kids all weekend.
- **Undecided is not no.** Missing or stale data makes the verdict *undecided*, and undecided
  never fires an outcome. A rule reading a source whose data isn't live is refused outright.
- **Waking up.** A clock trigger gets a real cron job. A written trigger gets a one-shot job
  at the planner's `next_at`, plus a subscription to exactly the facts in its `watch` list, so
  an unrelated source changing never wakes it. Everything is re-planned daily at 00:05 and
  re-armed on restart.
- **Data first.** A clock-driven look waits for any collection that is running or overdue
  (up to `WARDEN_COLLECT_WAIT_SEC`, default 180s) before reading the world.
- **Holds.** A clock rule is a *reset*: it clears a manual hold and writes. A rule reacting to
  data *respects* holds. Writes that would change nothing are skipped.
- **Cache.** A verdict is reused while its facts are unchanged, but never past midnight.

Actions: allow/block a service for a group, a whole group, one device or one service on
one device; **start or stop a whole-house service over SSH**; toggle AdGuard protection;
add/remove a custom filtering rule. Every firing is written to **Activity** with its
reasoning, and every model call is kept verbatim.

Code: `warden/rules/v2/` (engine, planner, judge, outcomes, facts), `warden/rules/dispatch.py`
(the one place actions hit AdGuard/SSH, with the hold rules), `warden/api/routes_automations.py`
(the API; rules are stored as "automations" because the IF part is called the rule). Design and
history: [`docs/rules-rework-PLAN.md`](../docs/rules-rework-PLAN.md).

To reason about school days the planner and judge get a day-by-day lookahead from Weduc's own
calendar (`school.upcoming_days`, `school.next_school_day`) covering term dates, INSET days and
closures — a lookup, not an inference, because a weekday in term time can still be an INSET day
and Weduc's term *periods* run past the last school day.

## Quick actions

`quick_actions:` in `config/warden.yaml` defines the Dashboard's one-tap buttons. A step naming
only a `service` fans out to every group that has it ("everywhere"); add `groups:` to narrow it;
a step naming a `group` covers its whole service list; a step naming a `host_service` starts or
stops one of the whole-house services below. `confirm: true` puts a dialog in front, `style:`
colours the button.

`revert_after_minutes` snapshots just the affected switches and restores them later, so a
movie-night unblock can't be left open overnight. That timer is held **in memory only** — if
Warden restarts before it fires, it never fires, on the reasoning that you noticing beats a
stale revert landing at random hours later.

Adding a button is a config edit, not a code change.

## Whole-house services — the lever DNS can't pull

Every switch above works by DNS filtering, which stops a device **looking up a name**. It
cannot stop a device that already knows an address — and a Plex client on your own LAN finds
the server by broadcast and connects straight to its IP, never asking DNS at all.

So Warden has a second, blunter lever. `hosts:` and `managed_services:` in
`config/warden.yaml` describe machines it can reach over SSH and the commands that start,
stop and query a service on them:

```yaml
hosts:
  qnap: { address: 10.7.11.21, port: 22, user_env: QNAP_SSH_USER, password_env: QNAP_SSH_PASS }

managed_services:
  - id: plex_server
    name: "Plex server"
    host: qnap
    confirm: true
    start:  "/sbin/qpkg_cli --start PlexMediaServer"
    stop:   "/sbin/qpkg_cli --stop PlexMediaServer"
    status: "/sbin/qpkg_cli --status PlexMediaServer"
    status_running_match: "running"
```

These appear as a **Whole-house services** bar on the Dashboard, and rules can name them
(`set_host_service`). They are deliberately kept apart from the per-group toggles, because
**the blast radius is the whole house**: a stopped service is stopped for everyone, and
anything mid-stream ends. Hence `confirm: true`.

Needs `QNAP_SSH_USER` / `QNAP_SSH_PASS` in `.env`; without them the card reads `?` rather
than failing. If the commands are wrong for your NAS — Container Station rather than a QPKG,
say — `GET /api/hosts/qnap/discover` reports what's actually there so you can swap them in.

## Manual holds — a flip by hand outranks the robots

Toggle a switch, press a quick action, or start/stop a whole-house service, and that exact
control is **held**. Dynamic rules and signal-fired rules then leave it alone — a "not on
track" verdict spares held switches and says so in Activity (*"left alone (set by hand…)"*) —
and the Dashboard badges them ✋.

The hold ends when a **scheduled** rule writes the switch (the 8pm switch-off is the daily
reset), when you press ▶ Run now, or at 4am as a fallback — whichever comes first. So
"streaming on" at 2pm means *on until 8pm*, not *on until the next hourly check*.

The point is that the automation is advisory between resets and the person in the room isn't
overruled by a model thirty seconds later.

## Device overrides

The **Devices** tab lists every client AdGuard knows about, and unblocks one for 2h / 4h /
24h / forever without touching its group. An override exempts that device from *group-level*
writes, so the 8pm rule can fire and still leave the one unblocked tablet alone; a sweep puts
timed ones back when they lapse. A group switch that is on for some devices and off for
others reads **mixed · blocked on N devices**.

## Who tried what — the Attempts tab

AdGuard's own Query Log could not say which devices had been trying YouTube: it kept about a
minute of traffic (a 1000-row memory buffer, thrown away whenever its disk write failed —
the AdGuard machine's 4 GB disk had filled) and named every device in 10.7.11.0/26 after that
one catch-all client. So `warden/querylog.py` reads the log every 15 seconds, files each
looked-up hostname under the AdGuard blocked-service it belongs to — using AdGuard's own
rules, so "YouTube" means exactly what AdGuard's YouTube switch means — and keeps hourly
counts per device and service for 30 days.

The **Attempts** tab shows them: who looked up what, whether it got through or was blocked
(tracker-list drops kept apart, because Netflix's telemetry being dropped is not Netflix being
blocked), and when. Below that, every address on the network with a *looks like* guess from
its lookups (Samsung TV, Echo, Fire tablet, Android TV…), a red flag on anything looking up an
encrypted-DNS resolver, and the addresses that never ask AdGuard at all — which DNS filtering
cannot touch. Devices are named by their own AdGuard client, then by AdGuard's rDNS/ARP name,
never by a CIDR catch-all. It is **parents only**: a per-device browsing record, and a list of
which devices get round the blocks, is not for the kids.

Read-only against AdGuard, and quiet: no audit lines, no signals, no WebSocket pushes. What it
watches is the `querylog:` block in `warden.yaml`. USER-GUIDE §2c covers reading it and the
firewall rules that close the side doors.

## Turning protection off

The Network-protection toggle is the nuclear switch: AdGuard filters nothing, for everyone.
It stays available, because filtering does occasionally break something real — but turning it
off **asks for a reason and a name, both required**. The reason is refused if it's missing,
under 8 characters, or reads like a streaming excuse ("the kids want Netflix") — per-service
switches exist for exactly that, and the refusal names the word that tripped it.

**Refused attempts are logged too**, so probing the gate is visible. While protection is off
the whole app shows a lockout screen naming who turned it off, why, and when.

Configure accounts (below) and this gets its teeth: turning protection off then needs a
sign-in *as well as* a reason, the log names the account rather than a self-declared device
name, and the lockout screen someone else sees says which person did it. Signed in, the
device-name question disappears — the account already answers it.

## Seeing what the model was asked

Warden asks a model to do a handful of things — plan, judge or resolve a written rule part,
split a sentence into a rule, read the school messages for Reminders, and read the newsletter. Each is a decision made in your house on a
model's say-so, so each is recorded **verbatim**: system prompt, the message as it went out,
and the reply as it came back.

Every call puts an `llm_call` line in Activity with its purpose, model, tokens and duration,
and a **prompt ⤢** button that opens the exchange. Failures are kept too — timeouts, replies
that were all thinking and no answer, malformed JSON — because those are the ones worth
reading. A retry after bad JSON is its own line, marked *(retry)*, rather than hiding behind
the answer that eventually worked. The last few hundred exchanges are kept; `GET /api/llm`
and `/api/llm/{id}` are the same thing over the API.

## Who may look, and who may change

Two tiers, and the split is the point.

**Anyone on the network may look.** The dashboard, devices, rules, reminders and the whole
activity feed are open. In a house where everyone lives under these rules, being able to see
that YouTube is blocked until 4pm settles an argument rather than starting one — and the
activity feed only works as accountability if the people it holds to account can read it.

**A named account is needed to change anything.** Every toggle, quick action, rule edit,
device unblock, weekly-target change and the whole-house protection switch needs a signed-in
user. Set them in `.env`:

```bash
WARDEN_USERS=cliff:one-long-password,claire:her-own-one
WARDEN_SECRET=some-random-string      # see below
```

One entry per person, `user:password`, comma-separated. The **first** colon splits, so a
password may contain colons but not commas; usernames are letters, digits, dot, dash and
underscore, and are matched case-insensitively. `WARDEN_USERNAME`/`WARDEN_PASSWORD` still work
and define one more account, so an existing single-password install keeps running.

**With no accounts at all, Warden is wide open** — it still boots with nothing configured, and
the About tab says so in amber. That is fine behind a VPN and not fine otherwise.

What you get once accounts exist:

| | signed out | signed in |
|---|---|---|
| See the dashboard, devices, rules, reminders, activity | ✅ | ✅ |
| Live updates over the WebSocket | ✅ | ✅ |
| Any toggle, quick action, rule, override, target | ❌ 401 | ✅ |
| Turn all protection off | ❌ 401 | ✅ *(still needs a reason)* |
| Read an LLM transcript (`/api/llm`) | ❌ 401 | ✅ |
| `GET /api/hosts/{host}/discover` (SSH probe) | ❌ 401 | ✅ |

The page itself goes read-only rather than disappearing: a band across the top explains it,
every control is greyed out, and the top bar carries a **Sign in** button. It's a form login
and a signed session cookie, not HTTP Basic; the cookie lasts ~10 years, so you sign in **once
per device**. `/healthz` and `/static/` stay public so the container healthcheck and assets
still work.

Every change is then logged against the account — `user:cliff`, not `user` — and signing in is
itself a line in the feed. Repeated wrong passwords slow the next attempt down (nothing for the
first few, then a doubling wait capped at 8s), which is invisible to a person and ruinous to a
script.

`WARDEN_PUBLIC_VIEW=0` puts the old all-or-nothing wall back: a sign-in needed even to look.

The cookie-signing key is derived from every password unless you pin `WARDEN_SECRET`, so
changing any one of them signs **everyone** out. Pin it to a random string and changing one
person's password signs out only that person.

## Model backend — API key *or* your Claude Code login

`WARDEN_LLM` picks how Warden reaches a model (for written rule parts, the sentence
splitter and the reminders page):

| value | uses |
|---|---|
| `auto` (default) | API key if set, else the Claude Code CLI if installed, else the parser |
| `api` | Anthropic API (`ANTHROPIC_API_KEY`) |
| `cli` | the local **`claude`** CLI (`claude -p`) — reuses your Claude Code login, **no API key, no extra billing** |
| `off` | no model: picked rule parts only, and the built-in parser for splitting |

`WARDEN_LLM_MODEL` is the default model (haiku — cheap and fast). Each rule part can be
pointed elsewhere: `WARDEN_PLAN_MODEL` (trigger), `WARDEN_JUDGE_MODEL` (rule; falls back to
`WARDEN_EVAL_MODEL`, deliberately stronger, because judging a week of progress is the hard
part) and `WARDEN_RESOLVE_MODEL` (outcome). The active backend is shown on the About tab.

## Atom Learning — first run (Google sign-in)

Atom signs in with Google, which can't be scripted reliably — so you capture the session
**once** and the adapter reuses it:

```powershell
cd warden
.venv\Scripts\python.exe -m warden.adapters.atom.login
```

A browser opens → sign in with Google → it auto-saves the `.atomlearning.com` cookie jar
to `data/atom_state.json`. After that, the adapter pulls Luke's data straight from Atom's
JSON API **headlessly** (Sources → **Run live**) — no browser, so it works in the container
too (copy `data/atom_state.json` into the `/app/data` volume). Re-run the helper when the
session expires; the Sources card tells you when it has.

It reads `islands` (topics completed, with timestamps), `learning-resources` (set work),
`learning-journey-targets` (this week's plan), `score` (attainment 0–1 overall + per subject
+ mastery) and `mock_tests` (exact % correct) — assembling a **state of play** the
rules reason over (today's minutes, per-topic completion times, subject attainment, recent
mock results, assignments). Each
change is archived (`GET /api/sources/atom/history`) so Luke's progress accumulates over time.

The week's workload comes from Atom itself: `learning-journey-targets` gives this ISO week's
islands per subject for Luke's year group and course, plus any mock test set for the week —
the very number his dashboard counts against, and it varies every week (17 one week, 20 + a
mock the next). A mock test counts as one item of the plan, as Atom counts it. Warden derives
the daily share from that total: what's left of the week spread over the days the week has
left, rounded up — published as `atom.luke.islands_due_today` and used as the bar for
`atom.luke.daily_complete`. Miss a day and the days after it get harder; finish early and
they get easier. You can override a single week on the Sources card (`PUT /api/sources/atom/target`,
`DELETE` to hand it back to Atom's plan); the config value is only the fallback for a run
that could not read the plan.
Until you capture a session, Sources → **Fixtures** runs a realistic offline sample.

## Weduc / ReachMoreParents — first run (username + password)

Weduc is a plain form login, so unlike Atom **no human is needed**: put
`WEDUC_USERNAME` / `WEDUC_PASSWORD` in `.env` and the adapter captures its own session
(and silently re-captures whenever it expires).

```powershell
cd warden
.venv\Scripts\python.exe -m warden.adapters.weduc.login          # capture now
.venv\Scripts\python.exe -m warden.adapters.weduc.login --recon  # + map the API
```

Two things about this portal are easy to get wrong and worth knowing:

- It is a **Blazor WebAssembly** app served from `ui.app.weduc.co.uk`, but its REST API
  is a **different host**, `app.weduc.co.uk` (the SPA reads that from its own
  `/appsettings.json`). Asking the UI host for an API path returns the SPA shell with
  HTTP 200 — so "it 200s" is not proof the session works. The adapter checks for JSON.
- Auth is a plain `PHPSESSID` cookie, no bearer token, so the captured jar replays from
  httpx headlessly — no browser at collect time, container included.

Live endpoints used: outstanding forms, newsfeed river, messages, child profile, calendar
events, school meals (`POST /rest/dinner/getEvents`) and the newsletter PDFs. The forms list
drives `weduc.<subject>.forms_outstanding`; the calendar drives
`weduc.<subject>.school_day_today` and the school-day lookahead; the meals join drives
`weduc.<subject>.lunch_booked_tomorrow`. When the portal changes and an endpoint stops
answering, `--recon` is the tool for re-mapping it.

### Reading the newsletter (`warden/documents.py`)

Attachments hang off `postType.items[]`, not an `attachments` key. The adapter stays
mechanical — it downloads and caches the file, keyed on the portal's **file id** (the hash
in the download URL rotates per session) — and the hub reads it.

Reading sends the extracted text **plus a rendered image of every page**: on a real
newsletter the text layer contained "Swordfish" but "Merit" appeared zero times, because
the merit list is a picture. The 27.5 MB source PDF is too large to send whole; six pages
at 140 dpi come to ~2.2 MB.

Because vision models misread names off graphics — one run reported `"HETE-ROSE"` as the
child winning an award — every claimed mention is **quote-verified in code** against the
child's name before it counts. Rejects are kept in `unverified_child_mentions` rather than
dropped, and `child_mentioned` is recomputed from survivors. Digests cache by file id, so
each newsletter is read once. Needs `ANTHROPIC_API_KEY` (images); skipped with a note
otherwise.

### Daily reminders (`warden/reminders.py`)

The Weduc adapter brings back the class calendar, the head's messages, forms and term
dates — but as a couple of hundred undifferentiated Items. The **Reminders** tab answers the question
that data is actually for: *is there school tomorrow, what does he take, and is there
anything I was meant to have done?*

Two layers, and the split is the point:

- A **deterministic spine** that needs no API key: school/closure days from the adapter's
  term context, dated events from the calendar, outstanding forms, newsletter key dates.
  With the LLM off the page is thinner but still correct.
- An **LLM pass** over recent messages, because that is where the un-mechanical value is:
  *"please can each child bring in a plastic carrier bag tomorrow"* is a Thursday reminder
  only if you know it was sent on the Wednesday. Each message is given to the model with
  its own sent date so relative days resolve correctly.

Same posture as the newsletter reader: **the model proposes, code verifies.** A reminder
is shown only if it cites a message that was actually in the input, quotes words that
really appear in it, resolves to a date not already past, and is not addressed to another
class. Rejects are kept in `unverified`, not silently dropped — an invented "bring £5 on
Friday" would cost the page its credibility. Readings cache in the kv store under a hash
of the messages, so a re-poll that changed nothing costs nothing.

Class relevance is data-driven: the class names come from the audience tags the portal
itself puts on posts, so another class's swimming slot stays off the page without any
hard-coded roster.

### Number handwriting (`warden/practice.py`)

The **Numbers** tab is the one page a child drives. Luke writes 2, 3, 5 and 7 back to front,
so it reads him a number in words — *"three thousand, five hundred and seventy-two"* — and
he draws the digits into boxes with the mouse. Numbers run from 100 to 99999, and the
target digits scale with the length, so roughly four digits in five are ones he turns
round.

Each digit is stored as a skeleton stroke path. A drawing is resampled, scaled by
**height** (so a thin "1" stays thin) and compared by symmetric chamfer distance against
the expected digit's glyph and against that glyph's **mirror**. Whichever is nearer is
which way Warden thinks it faces. 0 and 8 are excluded from the reversal verdict by
measuring their own mirror symmetry, not by a hard-coded list.

**Two judges, each asked only what it is good at.** The split is not a hedge; it was
measured, and the first real session is what measured it:

| | which way round is it? | which digit is it? |
|---|---|---|
| shape matcher | **6/6** — always decides this | 3/6 — recorded, decides nothing |
| Claude vision | 5/6 — recorded, decides nothing | **6/6** — decides this |

Comparing a drawing against `5` and `mirror(5)` is a *controlled* comparison: both
candidates carry the same mismatch between a skeleton template and a seven-year-old with
a mouse, so the mismatch cancels and what is left is the thing being measured. Ranking
that same drawing against all twenty templates is not controlled, and it duly called a
good 7 a 9 and a good 5 a 6. So the matcher decides facing — deterministically, offline,
in about two milliseconds — and Claude decides identity. **Claude cannot overturn the
facing**, which is exactly what it did before this split existed: it read a mirrored 7 as
upright and the page told a child his backwards 7 was fine.

With no LLM backend the page still does its job — it checks which way round each digit
faces — but it does *not* verify that the digit is the right one. That is stated plainly
rather than papered over.

**It only marks him down for what it is for.** A reversal counts on **2, 3, 5 and 7**
and nowhere else: a backwards 9 is a real observation, is recorded as one, and is let
through, because it is not what he is here to fix and being pulled up on it would teach
him the page is out to get him. The bar on the other six digits is deliberately low —
if what he drew could plausibly be the digit, it passes. Two things still fail on any
digit, because neither is a judgement about handwriting: an **empty box**, and a
**different digit** confidently read. `apply_marking_policy()` is that rule and nothing
else; it runs after both judges, so nothing it excuses is lost from the record — the
finding stays in `shape.facing` with an `excused` line saying why it was let through.

And when it *is* a reversal, it says so — on the box (*back to front*), in the headline
(*"That 3 is back to front"*) and in the coaching line. That phrase is the one he needs
to recognise, so it is never softened into "not quite right" or folded in with the other
ways of being wrong.

**Sometimes it withholds the answer.** About one number in three is *held back*: Warden
says only "you've got one wrong" and leaves him to find it, because finding your own
mistake is a different skill from being shown one. The withholding happens at the edge —
the digits are judged and recorded in full, and the reply simply omits the verdicts, the
guides and the number itself, so there is nothing in the browser to peek at. It is decided
when the number is issued (so it cannot change mid-answer), the second check always
reveals (so he cannot be stuck), and three or more wrong is always marked outright (a hunt
for three errors is guessing, not correcting). `should_hold_back()` is those four
conditions and nothing else.

That makes an attempt row a **check**, not a number, so the day's tallies group by
`task_id`: a number corrected on the second go is one number tried and one number right.
`numbers_right_today` includes corrections; `numbers_first_time_today` is the stricter
count, and both are on the bus.

**Nothing overwrites anything.** Every verdict carries both judges' readings, the two
distances the facing decision came from, and who decided: the page shows it under *"How
that was judged"*, and each attempt puts a line in the Activity feed. The first session's
bug was invisible for exactly as long as the record held only the final answer.

`scripts/test_practice.py` pins the six real hand-drawn digits in
`scripts/fixtures/real_digits.json` alongside the synthetic sweep — and the real ones are
the ones that count, because the synthetic cases wobble the templates themselves, which
preserves their proportions and flatters the matcher.

Every attempt is recorded per digit, and the day's tally goes onto the signal bus as
`practice.luke.numbers_right_today`. That is the wiring for *"keep streaming off until
Luke has written ten numbers correctly today"* — a rule someone types, not a feature
anyone has to build. The expected digits never leave the server, so the tally moves only
by actually writing the number.

## ParentPay — clubs, with no second password (`warden/adapters/parentpay/`)

Breakfast club and after-school club are **not** booked in Weduc. Weduc's Payments page
is a redirect: it mints a one-shot token and bounces you to
`app.parentpay.com/...#/partnerlogin?token=…`. So Warden reaches ParentPay using the
Weduc credentials it already has — **there is no ParentPay secret to configure**.

The token rides in the URL *fragment*, which is never sent to a server, so only the
ParentPay SPA can exchange it. That is the one step needing a browser; the session it
mints is then replayed headlessly with httpx. If the Weduc session has expired, that is
refreshed first (it logs in unattended), so the whole chain self-heals.

The bookmarkable `ClubsCalendar.aspx` page is an Angular shell — fetching its HTML yields
nothing. The adapter uses the API behind it instead:

```
GET /clubsbookingApi/internal-details/{club_id}/{consumer_id}   -> internalMemberId
GET /clubsbookingApi/club-booking-calendar/{club_id}/{member}   -> sessions[] + cut-off
```

Each session gives `status` (Booked / Available / Unavailable), capacity and current
count. **The cut-off is the point**: `bookingCutOffSettings` is structured data, and the
two clubs here differ — breakfast closes 09:00 the day *before*, after-school closes 09:00
*on the day*. So the adapter computes a real deadline per session instead of repeating one
sentence, and an unrecognised scheme yields no deadline rather than a guessed one.

It also reads the school's **payment items** — trips, swimming, residentials — from
`/V3Payer4W3/Home/PaymentItems/PaymentItems.aspx`. That page is classic server-rendered
ASP.NET with no JSON behind it, so it is the one place this adapter parses HTML; it
anchors on the repeater's element ids (`rptPaymentItems_PaymentItem_N`), which come from
the server control, rather than on the Bootstrap classes around them.

The distinction that matters is **charge vs account**. A row showing `Payment due` and a
money amount is a one-off somebody must settle; a row showing `Balance` is a running
account (school meals, the clubs) that tops up and is never a task. Only the first kind
can be outstanding, so only it becomes an action — otherwise every visit to the page
would demand you "pay" a meal account that is simply in credit. A charge showing `Paid`
is done. ParentPay's own `New!` flag is carried through.

Strictly read-only: GETs only. The same API can book, cancel and pay; this code never
calls those endpoints.

## School lunches

The Weduc adapter also reads `POST /rest/dinner/getEvents`, which returns a row per day
with the actual choice (`selections: ["Fish Fingers"]`) and a state colour the meals page's
own legend defines. A school day with **no row at all** is what "nothing ordered" looks
like — so the gap is found by joining the meal rows onto the term calendar, not by
expecting a row that says so.

## Add a data source (the whole point of "pluggable")

1. Create `warden/adapters/<name>/adapter.py` with `class Adapter(SourceAdapter)`
   implementing `authenticate` / `collect` / `healthcheck`, emitting `Item[]` and any
   `Signal[]` it can derive.
2. Add a `sources:` block and any new `signals:` to `config/warden.yaml`.
3. Reference the new signal in a plain-English rule. Done — no core changes.

Each adapter also carries a `manifest.json` (id, capabilities, `secrets_required`,
`emits_signals`) parsed at import — a bad one fails discovery — and a `fixtures/` folder so it
can still run offline. `collect()` returns `Item[]`, `Signal[]` and a free-form `state` dict:
that last one is the "state of play" the AI-evaluated rules actually reason over, so put the
structured facts there rather than only in prose items.

**Not yet integrated: Amazon Kids tablets.** `warden/adapters/amazon/` holds a recon tool
(`python -m warden.adapters.amazon.login --check`) and nothing else — no adapter, no manifest,
no config entry, so naming it in `config/warden.yaml` would fail. The gap it's aimed at is
real and unreachable by DNS: a Fire tablet playing a film it has already downloaded. See
`../docs/amazon-parent-dashboard-RECON.md`.

## Checking it still works

Offline checks. None touches the live instance, the real AdGuard or a model:

```powershell
.venv\Scripts\python.exe scripts/test_rules_v2.py          # the rules engine
.venv\Scripts\python.exe scripts/test_automations_api.py   # the rules API, real app + fake AdGuard
.venv\Scripts\python.exe scripts/test_access_control.py    # guards the view/control split
.venv\Scripts\python.exe scripts/test_attempts.py         # the query-log collector + Attempts API
```

`scripts/ui/test_automations_ui.mjs` and `scripts/ui/test_attempts_ui.mjs` render the Rules
and Attempts tabs in jsdom (the docker line is in each header) — `node --check` proves app.js
parses, not that a tab renders.

`test_access_control.py` builds the real app against a throwaway SQLite file and the fake
AdGuard, then tries **every** mutating route signed out — the list swept out of the app's own
OpenAPI schema, so a route added later is covered without anyone remembering to add it here.

`scripts/smoke.py` exercises the API end to end, but **it mutates whatever it points at** —
its last step sets `kids/youtube = allowed` and never restores it, and the Atom run it does
(against fixtures, `live=false`) still pushes signals onto the live bus, which can wake rules
watching them. Point it only at a throwaway instance:

```powershell
$env:ADGUARD_MODE="fake"; $env:WARDEN_PORT="8099"; $env:WARDEN_DB="data/smoke.db"
.venv\Scripts\python.exe -m warden                          # separate terminal
.venv\Scripts\python.exe scripts\smoke.py http://127.0.0.1:8099
```

## Endpoints

| Area | Routes |
| --- | --- |
| State | `GET /api/state` · `/status` · `/config` · `/audit` · `/llm` · `/llm/{id}` |
| Actions | `POST /api/actions/{service,group,client,protection}` · `GET /api/actions/quick` · `POST /api/actions/quick/{id}` |
| Devices | `GET /api/devices` · `POST /api/devices/unblock` · `DELETE /api/devices/override` |
| Attempts | `GET /api/attempts?hours=24` (parents only) |
| Hosts | `GET /api/hosts/services` · `POST /api/hosts/services/{id}` · `GET /api/hosts/{host}/discover` |
| Rules | `GET/POST /api/automations` · `GET /catalog` · `POST /describe` · `POST /test` · `GET/PUT/DELETE /{id}` · `POST /{id}/run` · `/{id}/toggle` · `GET /{id}/evaluations` |
| Sources | `GET /api/sources` · `POST /{key}/run` · `GET /{key}/items` · `/{key}/history` · `/{key}/documents` · `GET/PUT/DELETE /{key}/target` |
| Signals | `GET /api/signals` · `/{key}/history` · `POST /api/signals/emit` |
| Reminders | `GET /api/reminders` · `POST /api/reminders/refresh` |
| Practice | `GET /api/practice/{next,stats,glyphs,today}` · `POST /api/practice/attempt` · `POST /api/practice/check-now` |
| Devices | `GET /api/devices` · `POST/DELETE /api/devices/unblock` · `POST /api/devices/{manage,move,watch}` · `POST/DELETE /api/devices/ignore` |
| Reset | `GET /api/actions/reset` (preview) · `POST /api/actions/reset` |
| AdGuard | `GET/POST/DELETE /api/adguard/rules` |
| Other | `GET /ws` (live) · `GET /healthz` · `GET/POST /login` · `GET /logout` |

With accounts configured, every `POST`/`PUT`/`DELETE` above answers **401** without a session
cookie, as do `GET /api/llm[/{id}]`, `GET /api/hosts/{host}/discover`,
`GET /api/attempts`, `GET /api/devices` and `GET /api/actions/reset` — to a kid account too. Every other `GET`,
and `/ws`, stay open. Full contract in `INTERFACES.md`.

There are **two deliberate exceptions**, both for the child using the Numbers page, who
has no account and never will. `POST /api/practice/attempt` is safe to leave open because
nothing in the request is trusted — the server holds the answer and judges the strokes,
so a forged request cannot claim a pass, only log a failed attempt.
`POST /api/practice/check-now` ("I've done my work — check now") re-reads his sources and
wakes only the rules already watching his work, which then decide exactly as at their
next look — at worst Warden looks a little sooner. `scripts/test_access_control.py` pins
the exception list at exactly those two routes.

## Security & scope

Everything here controls **your own network and your own kids' devices**. Scrapers log
into **your own accounts** (read-only) with credentials from your `.env`. No third-party
targeting, no evasion of anyone else's controls. Rotate `ADGUARD_PASS` if it has ever been
pasted into a chat.
