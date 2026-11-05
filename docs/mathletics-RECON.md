# Mathletics — recon brief (adapter #5, not yet built)

**Status:** nothing captured, nothing built. The generic recon tool
(`warden/adapters/recon.py`) is in place and ready to run; it needs a human to sign in
once. Until the gates below are answered there is no adapter, no config entry and no
signals.

## 1. Why it is worth having

Warden already gates screen time on Atom Learning progress (rule `seed-3`). Mathletics
is a second school-set workload for the same child, and the household question is the
same shape: *has he done what the school set, and is he on pace for the week?*

If the gates pass, the useful facts are:

| Fact | What a rule would do with it |
|---|---|
| Tasks/activities set, and which are done | the same on-track test Atom already drives |
| Due dates on set work | "not on track" while something set is overdue |
| Points / results per activity | a quality bar, as `accuracy_target` is for Atom |
| Time spent, or activity timestamps | spotting the click-through-fast pattern Atom needed |

The precedent to copy is the Atom adapter: publish rich, explained facts, and let the
rule's own English define the pace. The precedent to avoid is putting arithmetic in a
rule — see `warden/practice.py` on why a rule has no memory.

## 2. What is not known yet

Everything. Specifically, and in the order that decides whether this happens at all:

- **Which Mathletics.** `mathletics.com` (3P Learning) is the usual one, but schools
  reach it through their own portal, and sign-in may be a school SSO (Google,
  Microsoft/Entra, Clever, Wonde) rather than a username and password. Which one decides
  whether a session can be captured at all.
- **Whose account.** A parent login and a pupil login see different things; the pupil
  view usually has the set work, the parent view usually has the summary. Warden should
  use whichever is read-only enough and shows the set work.
- **Whether there is a parent view at all** on this school's plan.

## 3. The gates

Same four as every adapter here, in the same order. A "no" at 1 or 3 is a reason not to
build it, not a problem to engineer around — that is precisely what happened with the
Amazon Kids dashboard (see `amazon-parent-dashboard-RECON.md`, gate 1 failed).

1. **Does a captured session survive, headlessly, days later?**
   The bargain every source here relies on is capture-once-runs-forever. Run `--check`
   today, tomorrow, and a week later; the log is append-only because the answer is the
   trend, not the most recent run. If it dies in a day, no adapter.
2. **Is it JSON?** If the pages render server-side, we would be scraping a DOM the
   vendor redesigns at will — the ParentPay `.aspx` lesson.
3. **How is a call authorised?** Cookie alone replays from httpx inside the container.
   A bearer token or a per-page CSRF mint means a heavier, browser-bound adapter.
4. **What do the pages you care about actually call?** Recorded by you opening them in
   `--watch`.

## 4. How to run it

```bash
cd warden                                   # the app directory
# 1. capture a session by hand (a real browser opens; you sign in however the school does)
.venv/Scripts/python -m warden.adapters.recon --name mathletics --base https://<the site>

# 2. same again, but recording while you open the pages that matter
.venv/Scripts/python -m warden.adapters.recon --name mathletics --base https://<the site> --watch

# 3. the feasibility test — run it today, tomorrow, and next week
.venv/Scripts/python -m warden.adapters.recon --name mathletics --check
```

If the site is an SPA that never changes its URL, the tool cannot tell sign-in from
signed-in; pass a selector only the signed-in page has:

```bash
... --signed-in-selector "[data-testid='student-dashboard']"
```

If sign-in lands on a different host (a school portal), add `--any-host`.

Outputs, all gitignored and all containing real session material and a child's name:

- `data/mathletics_state.json` — the session
- `data/mathletics_recon.json` — every XHR: method, path, auth style, payload, response shape
- `data/mathletics_recon_check.json` — the same from the most recent `--check`
- `data/mathletics_recon_check_log.jsonl` — one line per `--check`; **this is what answers
  gate 1**

The tool prints its own reading of gates 2 and 3 at the end of a `--watch` run.

## 5. Posture, if it gets built

- **Read-only.** There is nothing on Mathletics worth Warden changing; it is a source of
  facts, not a control surface.
- **Never automate the sign-in.** Warden holds no credentials for it, exactly as with
  Atom and Amazon. The tool opens a browser for a human.
- **A failed live run is a failure.** Never fixtures passed off as real — the Atom
  incident (an expired session served sample data, a rule kept the kids blocked all day)
  is why `data_quality.live` exists and why the rules refuse to act without it.
- **Publish explained facts, not just numbers.** The Atom adapter's `week_to_date` and
  `even_pace_reference` blocks are the shape to copy: a rule reads them, and the
  explanation goes into the audit line.

## Findings

Record the answers here as they come in — a "no" is the reason not to build, and worth
writing down so the question is not re-opened from scratch later.

| Question | Answer | Checked |
| --- | --- | --- |
| 0. Which site, which account, which sign-in? | **Open.** | — |
| 1. Survives headlessly, days later? | **Open.** | — |
| 2. Is it JSON? | **Open.** | — |
| 3. How is a call authorised? | **Open.** | — |
| 4. What do the pages call? | **Open.** | — |
