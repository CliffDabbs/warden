# Amazon Kids tablets — recon brief (adapter #4, not yet built)

**Status:** 2 of 4 gates answered, nothing wired up. `warden/adapters/amazon/login.py` captures
a session and records what the dashboard calls. Confirmed so far: the dashboard is clean JSON
(gate 2), and auth is a cookie-only double-submit token httpx can replay unaided (gate 3) — see
§Findings. Still open: multi-day session survival (gate 1, needs repeated `--check` runs over
time) and the pause/resume call itself (gate 4, needs a human to press it in `--watch`). No
adapter, no config entry, no signals — the package is inert until `config/warden.yaml` names it.

## 1. Why bother — what only Amazon can do

Warden's existing control over a tablet is DNS: AdGuard blocks names, per client or per group.
That stops streaming, downloads, app stores and most of the web. It does **not** stop a Fire
tablet playing a film that is already on it, reading a downloaded Kids+ book, or playing an
installed game — which is most of what a Fire tablet is for. A tablet can also be walked out of
range of your DNS entirely (mobile hotspot).

The Parent Dashboard (parents.amazon.co.uk — UK; parents.amazon.com is the US one) reaches the
device itself, through the child's Amazon Kids profile:

| Control | What it gives Warden |
|---|---|
| **Pause / resume device** | A real kill switch that works offline. The prize. |
| **Daily screen-time limits**, per day of week | A budget Warden could tighten or extend by rule |
| **Bedtime / curfew** | Belt-and-braces with the 8pm switchoff |
| **Category limits** (apps / books / video) | "Reading still works after bedtime" |
| **Learn First** | Amazon's own version of the Atom gate, enforced on-device |
| **Activity** (apps, books, videos, time) | Signals: what was used, and for how long |

"Learn First" is worth noticing: it blocks games and cartoons until educational goals are met.
It is coarser than Warden's Atom rule (it can't know about islands or set work), but it works
with the tablet offline, so the two are complementary rather than competing.

## 2. What we know

- Free — an Amazon Kids+ subscription is **not** required for the parental controls.
- Changes sync through the account, not the device: setting it from a phone reaches the tablet.
- Up to 4 child profiles; the same dashboard covers Fire tablets, Kindle, Echo and Fire TV.
- **There is no public API.** Amazon documents none, and no community integration was found
  (searched Sept 2026: no Home Assistant integration, no library). Everything below the UI is
  undocumented, unversioned and free to change without notice.

## 3. What the recon has to answer, in order

Each one is a gate. A "no" at 1 or 3 kills the adapter; the honest answer is then "network-level
control only", and that is fine.

1. **Does a captured session survive, headlessly, days later?**
   The Atom bargain is capture-once-runs-forever, kept alive by a sliding cookie that the
   adapter re-saves on every poll. Amazon's sessions are shorter and better defended. Run
   `--check` today, tomorrow, and a week later. If it dies in a day, no adapter: a control that
   needs a human to sign in every morning is worse than no control.
2. **Is it JSON?** If the dashboard renders server-side, we are scraping a DOM that Amazon
   redesigns at will — the ParentPay `.aspx` lesson — anchor on server-control element ids, not the CSS classes around them.
3. **How is a call authorised?** Cookie alone is replayable from httpx in the container. A
   bearer token or a per-page anti-CSRF token means fetching a page to mint one before every
   action, or keeping a browser alive — a different, heavier adapter.
4. **What does pause actually call?** Method, path, payload, and what it returns. Recorded by
   the parent pressing Pause themselves in `--watch` mode — a script must not go hunting for
   that button on a real child's tablet.

## 4. How to run it

```bash
cd warden                                          # the app directory
.venv/Scripts/python -m warden.adapters.amazon.login           # sign in by hand, save session
.venv/Scripts/python -m warden.adapters.amazon.login --watch   # record while you click around
.venv/Scripts/python -m warden.adapters.amazon.login --check   # is the saved session still alive?
```

`--watch` opens a real browser and records; **you** drive it. Open each child, open Screen Time,
and press Pause then Resume if you want Warden to be able to do that. Output:

- `data/amazon_state.json` — the session (cookies + localStorage)
- `data/amazon_recon.json` — every XHR: method, path, auth style, payload, response shape
- `data/amazon_recon_check.json` — same, from the most recent `--check` (overwritten each run)
- `data/amazon_recon_check_log.jsonl` — one line appended per `--check` run (timestamp, session
  age, alive/dead) — this is what actually answers gate 1, since a single run only ever proves
  "alive at age N days", never the trend

All are gitignored, and all contain real session material and your children's names and usage.
They stay on this machine.

## 5. Posture, if it gets built

- **Read-only by default.** Collect activity and limits as signals; the only mutation worth
  having is pause/resume, and it should be an explicit action kind (`set_kids_device`), auditable
  like every other switch, and subject to the same manual-hold rules.
- **Never automate the sign-in.** The tool opens a browser for a human. Warden must never hold
  Amazon credentials: it is an account with a payment method on it, sign-in is defended by OTP
  and captcha, and scripted logins are what get accounts flagged.
- **Expect it to break.** Undocumented endpoints change. Whatever is built needs the same
  posture as the Atom adapter: a live failure is a failure, never fixtures passed off as real,
  and never a stale "paused" state presented as current.

---

## Findings

`python -m warden.adapters.amazon.login --check` answers the gating questions above. Record
the answers here when it has been run — a "no" on any of them is the reason not to build the
adapter, and worth writing down so the question isn't re-opened from scratch later.

| Question | Answer | Checked |
| --- | --- | --- |
| 1. Survives headlessly, days later? | **NO — this is the gate that fails.** `data/amazon_recon_check_log.jsonl` now holds five runs: alive at 0.0, 0.0 and 0.51 days, **dead at 1.51 and 2.51 days**. A captured session lasts under ~36 hours, so the capture-once-runs-headlessly bargain the Atom adapter relies on does not hold here. Per §3 that is a stop: an adapter needing a human to sign in every morning is worse than no adapter. See §Verdict. | 23 Sep 2026 (5 runs, days 0–2.5) |
| 2. Is it JSON? | **Yes.** Every dashboard call is a same-origin `/ajax/...` endpoint returning `application/json`, not server-rendered HTML — no DOM-scraping risk. | 20 Sep 2026 |
| 3. How is a call authorised? | **Cookie-only, httpx-replayable.** No `Authorization` header on any call. Every mutating/reading call carries an `x-amzn-csrf` header whose value is an exact, unchanging echo of the `ft-panda-csrf-token` cookie (classic double-submit pattern) — confirmed by comparing captured header values against the saved cookie jar. No per-page token-minting step, no browser needed to act, just cookie jar + one extra header. | 20 Sep 2026 |
| 4. What does pause actually call? | **`POST /set-offscreen-time`.** Not captured here — read off the only other project doing this, `acdcnow/Amazon-parents-dashboard-for-home-assistant`, which also names `GET /get-household`, `GET /get-child-devices` and `GET /get-adjusted-time-limits`. Worth knowing without anyone having to pause a real child's tablet to find out. | 23 Sep 2026 (third party) |


## Verdict — 23 Sep 2026

**There is no Amazon API for this, and the session wall is deliberate. Do not build the
adapter as designed.**

### Why the session dies — it is not a cookie expiring

The captured jar has two tiers, and only one of them is short-lived:

| Tier | Cookies | Lifetime |
|---|---|---|
| Amazon account (`.amazon.co.uk`) | `at-acbuk`, `sess-at-acbuk`, `session-token`, `ubid-acbuk`, `x-acbuk`, `sst-acbuk`, `sso-state-acbuk` | **~1 year** |
| Dashboard app (`parents.amazon.co.uk`) | `ft-session` (~22 min), `ft-client-identity`, `ft-panda-csrf-token` (~1 day) | **minutes to a day** |

So the account never logs out. What expires is the dashboard's own session on top of it,
and — this is the part that matters — it **cannot be renewed silently**. Loading the
dashboard with only the year-long account cookies bounces to
`/ap/signin?openid.pape.max_auth_age=3601…`: Amazon is demanding an authentication *within
the last hour*, not merely a valid account session. Parent controls are treated as a
sensitive surface, and `max_auth_age` exists precisely to stop long-lived automation.

Measured today against the saved jar (read-only, nothing changed):

| Cookies presented | Result |
|---|---|
| The whole saved jar (what `--check` does) | bounced to `/ap/signin` |
| Only the still-valid cookies | bounced to `/ap/signin` |
| Only the year-long account cookies | landed on `/intro` — the **signed-out** marketing page; `GET /ajax/get-navigation-page-data` and `/ajax/get-approvals-summary` both **401**; no `ft-*` cookies minted |

### Is there an API instead of the portal?

No. Searched again 23 Sep 2026:

- **No official API.** Amazon documents none for Amazon Kids or the Parent Dashboard.
  Login with Amazon covers identity only; there are no parental-control scopes.
- **No unofficial library.** The one comparable project,
  `acdcnow/Amazon-parents-dashboard-for-home-assistant`, does **not** use an API: it runs
  Playwright behind VNC so a human can sign in, scrapes the cookies and CSRF token out of
  that browser, and replays them. Its README says plainly: *"Cookies may expire; requires
  re-authentication."* Its `session_duration` knob spans 1 hour to 7 days.
- **The device-token route does not obviously help.** Amazon's
  `POST /ap/exchangetoken/cookies` (`source_token_type=refresh_token`,
  `requested_token_type=auth_cookies`, plus a `domain`) really does mint website cookies
  from a long-lived refresh token — it is how `Apollon77/alexa-cookie` keeps Alexa working
  for months. But it mints the **account** tier, which we have just proved is not enough
  here, and a token exchange is unlikely to satisfy a `max_auth_age=3601` check that is
  asking when a human last authenticated. Untested, and testing it means registering a
  device against an account with a payment method on it, using a first-party client id —
  which is the kind of thing §5 says not to do.

### Is there an Alexa hook?

Checked 23 Sep 2026. There is a control channel, but parental controls are not on it.

- Home Assistant now ships an **official `alexa_devices` integration** (library
  `chemelli74/aioamazondevices`) whose supported hardware list **includes Fire tablets**,
  and it exposes `alexa_devices.send_text_command` — a command "written the same way you
  would say it out loud … anything Alexa can do by voice should work". If parental
  controls were reachable by voice, that would be the hook.
- They are not. **There is no parent voice command to pause a child's device.** Pause is
  Parent Dashboard app/web only. Worse for this route, Alexa on a Fire tablet requires the
  **main profile** — a child profile cannot use Alexa at all, so there is nothing on the
  child's device for a voice command to act on.
- The integration's own documentation lists nothing for Amazon Kids, screen time,
  parental controls or pausing.

So: a real Alexa API exists, and it can drive Fire tablets for Alexa *features*. It cannot
touch Amazon Kids. The chain breaks at the last link.

### …but the Alexa integration answers the auth question

The interesting part of `alexa_devices` is not what it controls, it is **how it signs in**:
email, password, and a TOTP code from an authenticator app, which it can generate itself.
That is a component that re-authenticates unattended — exactly what
`openid.pape.max_auth_age=3601` demands and exactly what a saved cookie jar can never
provide.

Which means the Parent Dashboard API is **not technically out of reach**. `POST
/set-offscreen-time` and friends are ordinary JSON endpoints behind cookie + CSRF; the only
thing missing is a recent authentication, and a held password + TOTP seed produces one on
demand. The blocker was never the API. It is §5:

> Warden must never hold Amazon credentials: it is an account with a payment method on it,
> sign-in is defended by OTP and captcha, and scripted logins are what get accounts flagged.

That was written as a rule. It should now be read as **a trade-off with a known price**,
because the capability on the other side of it is real. The counter-evidence is that a
widely-used official Home Assistant integration does precisely this against Amazon accounts
every day, which is some evidence Amazon tolerates it in practice.

### So what is actually on the table

| Option | Buys | Costs |
|---|---|---|
| **1. Hold the credentials.** Warden keeps the Amazon password + TOTP seed and re-authenticates whenever the dashboard session lapses, as `alexa_devices` does. | The full Parent Dashboard API, including `POST /set-offscreen-time` as an offline kill switch. Fully unattended. | Warden holds the keys to an account with a payment method. Reverses §5. If Amazon ever treats it as a scripted login, the account is the thing at risk, not the feature. |
| **2. Persistent browser, periodic human sign-in.** What the Home Assistant Parent Dashboard project does: Playwright behind VNC, someone signs in again when it lapses. | The same API, most of the time. | A permanent browser in the container, plus a recurring chore. Fails silently between lapse and re-auth — it looks fine until the day you reach for it. |
| **3. ADB to the tablet.** Fire OS supports `adb connect` over WiFi; disable or force-stop apps locally. | Real on-device control with no Amazon account and no session to expire. | Needs Developer Options, which a locked-down child profile may not offer — it may have to be enabled from the adult profile. LAN only, so a mobile hotspot defeats it, as it defeats DNS. Amazon updates can reset it. |
| **4. Nothing.** Network layer only: AdGuard plus the existing per-device overrides. | No new moving parts. | A downloaded film on a Fire tablet stays out of reach. |

**Recommendation:** 1 is the only one that actually delivers the prize unattended, and it is
a household decision about credential risk rather than an engineering one — so it is Cliff's
call, not an implementation detail. 3 is worth a try regardless of the answer, because it is
cheap, independent of Amazon entirely, and reaches the one thing DNS cannot: an app already
installed on the device.

What NOT to do, still: automate the sign-in.

---

## Research — 17 Oct 2026: what pausing would actually take

Prompted by Luke playing **offline** games on the Fire tablet when he should be doing his
work. DNS can't reach those, so the household decided the tablet must actually be paused.
Read-only research: nothing was signed in to or called.

**The call is simple.** Confirmed from two Home Assistant projects' source:
- Pause is `POST https://parents.amazon.co.uk/ajax/set-offscreen-time` with
  `{"directedIds": ["<child directedId>"], "expirationTimeInSeconds": 3600}`. The duration
  runs from now; resume is the same call with `0`.
- It must be POST: one project's docs say PUT, and PUT returns 4xx.
- Headers: the cookie jar plus `x-amzn-csrf` (the `ft-panda-csrf-token` cookie),
  `Content-Type: application/json;charset=UTF-8`, and `Origin`/`Referer` set to the
  dashboard.
- Ids: `GET /ajax/get-household` returns `members[].directedId` with `role: CHILD`.
  Pause is per **child**, so it hits all of that child's devices.
- There is **no way to read pause state back**, so Warden can only ever say "requested".
- `PUT /ajax/set-time-limit-v2` writes the daily limit, Learn First and bedtime
  (`periodConfigurations`, per weekday). Our capture confirms the shape.
- Unverified: the tablet must be online to receive a pause. Once received, it is
  probably enforced offline, with the child profile locked and the PIN-protected adult
  profile still usable. This needs testing on the real tablet.

**Signing in is the whole problem.** Corrections and new facts:
- **Correction to §"…but the Alexa integration answers the auth question" above:**
  `aioamazondevices` does *not* hold a TOTP seed. A human types the code at setup and
  again at every re-auth. The real precedent for unattended TOTP is `alexapy` (Alexa
  Media Player), which takes an `otp_secret`. It still needs a human for captcha,
  push-approval and "verify it's you" pages.
- The household's last human sign-in in our capture went through
  `/ap/cvf/approval/poll`: an **"approve sign-in" push**, which cannot be automated.
  Unattended sign-in therefore first needs the account's preferred 2-step method switched
  to an **authenticator app**, with the seed kept ("enter key instead").
- `ricslash/HAamazonparent` (the most complete project) re-authenticates every ~20 h
  with stealth Playwright, checks `get-household` every 4 h, and falls back to a human
  over VNC on MFA or captcha.
- The "dies within 36 h" result above was measured with `--check`, which never re-saves
  the refreshed cookies. Keep-warm was never tried, but ~20 h re-auth elsewhere suggests
  roughly a day is the ceiling anyway.
- Untested cheap route: register the way `aioamazondevices` does, exchange the refresh
  token for `.amazon.co.uk` cookies, then load `parents.amazon.co.uk`. If that isn't
  bounced to `/ap/signin`, no browser is needed at all.

**Before anything is built**, the household needs to:
1. Switch the Amazon account's 2SV to an authenticator app.
2. Check whether a **second Household adult account with no payment method** can manage
   Luke in the Parent Dashboard. If it can, Warden holds that account, not the main one.

**Design if it goes ahead:**
- Try the cheap token route first. Otherwise use a small auth sidecar: Playwright with a
  persistent profile, password + pyotp code, `rememberDevice` ticked, harvesting the
  `ft-*` cookies and CSRF token for Warden's httpx.
- Captcha or push approval means alerting a parent. Never retry in a loop.
- Pause until bedtime (12 h cap) while the day's work is outstanding, and re-send
  hourly, since the state can't be read back. Resume with `0` once it's done.
- Set Learn First and bedtime by hand once as well: they work offline and need no
  credentials.

**ADB fallback, briefly:**
- `adb tcpip 5555` reverts on reboot unless the tablet is rooted.
- `pm disable-user --user 10 <pkg>` works on user-installed apps.
- A child rebooting the tablet defeats it, and it is LAN-only like DNS.
- Not recommended as the main lever.

## Decision — 19 Oct 2026: dropped

Cliff's call: **fully automated or not worth it.** Fully automated means Warden signing
in to Amazon unattended with a stored password and 2-step key, roughly daily, to satisfy
`max_auth_age=3601`. That is not being built.

What was established on the way, so this needn't be redone:
- A headless browser in the container *does* reach `www.amazon.co.uk/ap/signin`
  (`assoc_handle=amzn_parentdashboard_desktop_uk`) with no captcha on the way in.
- "Don't require OTP on this browser" only removes the code; the password is still
  needed at every forced re-auth.
- `ricslash/HAamazonparent` is US-only (hard-coded `amazon.com`), needs Home Assistant,
  and falls back to a manual VNC sign-in whenever 2-step verification is on.
- The only workable alternative was a parent signing in roughly daily (Warden keeps the
  session and does the pausing), and that was rejected as not worth it.

The cheap levers remain: Amazon's own Learn First, bedtime and daily limits, set once by
hand in the Parent Dashboard, which run on the tablet even offline. And AdGuard can block
the tablet's internet; it is still not an AdGuard client at all.
