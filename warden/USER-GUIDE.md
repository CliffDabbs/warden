# Warden — User Guide

Warden is the control panel for your home's parental controls. You write rules in plain
English; it drives AdGuard Home directly and reads your kids' school and learning
portals to decide when those rules apply.

> "At 8pm every day, disable all kids devices."
> "When Luke has completed his Atom Learning, allow YouTube for the kids."

This guide covers running it day to day. For the design and the source-adapter contract,
see [README.md](README.md) and [INTERFACES.md](INTERFACES.md).

---

## 1. Starting and stopping

```powershell
cd <your warden checkout>\warden
.venv\Scripts\python.exe -m warden
```

Then open **<http://localhost:8080>**. Run from the venv like this, Warden serves on
`WARDEN_PORT` (8080) itself; it is the **container** that publishes it on port 80, so a
Docker install is just **<http://localhost/>** — see below.

To run it detached (and keep a log):

```powershell
Start-Process -FilePath ".\.venv\Scripts\python.exe" -ArgumentList "-m","warden" `
  -WindowStyle Hidden -RedirectStandardOutput "data\server.log" `
  -RedirectStandardError "data\server.err"
```

To stop it:

```powershell
Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
  Where-Object { $_.CommandLine -like "*warden*" } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
```

`run-warden.cmd` does the same thing and is what a Scheduled Task should point at. It logs
to `data\warden.log` rather than the two files above.

In a container instead:

```bash
docker compose up -d --build     # start
docker compose logs -f warden    # watch
docker compose down              # stop
```

Then open **<http://localhost/>** — the container publishes on **port 80**, so there is no
port for anyone to remember, which is the point on a page a child opens. Inside the
container Warden still listens on `WARDEN_PORT`; compose maps `80:${WARDEN_PORT}`, so the
two cannot drift apart if you change it.

Two things to know about port 80:

* **Something else may already have it.** If `docker compose up` fails with *address
  already in use*, another service on that host is serving HTTP. AdGuard Home's own admin
  UI defaults to port 80 — fine here, because it runs on a different machine, but not if
  you ever put them on the same box. Change the published side back in
  `docker-compose.yml` (`"8080:${WARDEN_PORT:-8080}"`) if you need to.
* **Host networking ignores it.** If you uncomment `network_mode: host`, the `ports:`
  mapping does nothing and Warden is reachable on `WARDEN_PORT` instead — set that to 80
  if you want it there.

**Health check:** `curl http://localhost/healthz` → `{"ok":true,"adguard_mode":"live"}`
(or `http://localhost:8080/healthz` when running from the venv). If `adguard_mode` says
`fake`, see §7.

> The `curl` examples further down this guide are written against the venv port
> (`localhost:8080`). On a container install, drop the `:8080`.

---

## 2. The tabs

| Tab | What it's for |
| --- | --- |
| **Dashboard** | The switches. Toggle a service (YouTube, Netflix…) per group, or a whole group at once. Changes hit AdGuard immediately. Above them, **Whole-house services** — see §7. |
| **Reminders** | The school day: is there school tomorrow, what does Luke need to take, what's he having for lunch, is he booked into clubs, which forms are outstanding. See §2a. |
| **Numbers** | Handwriting practice for Luke: a number read out in words, drawn digit by digit with the mouse, checked for digits written back to front. See §2b. |
| **Devices** | Who is where. Each managed device with its switches one by one (unblock **one service on one device** until the 8pm reset, or for 2 hours); its MAC address and hostname, and a warning if it isn't where AdGuard thinks; and everything else on the network, **to sort**. Parents only. See §2e. |
| **Attempts** | Who tried what: every device that looked up YouTube, Netflix, TikTok, Roblox… — blocked or let through, and when — plus every device on the network, what it looks like, and the ones that never ask AdGuard at all. Parents only. See §2c. |
| **Rules** | Write, test, enable/disable and delete rules. Each card shows its three parts and the latest decision under each: when it looks next, what it last answered and why, and what it last did. |
| **Sources** | Atom, Weduc and ParentPay: last run, next run, health. **Run live** fetches for real; **Fixtures** runs the offline sample. The **Signals** panel at the bottom shows every signal's live value and lets you push one by hand. |
| **Activity** | Every action taken, who or what caused it, and why. This is where you look when something changed unexpectedly. |
| **About** | Which AdGuard mode and which LLM backend are active, who can change things, and where you sign in or out. |

The dot next to the tabs is the live WebSocket — green *live*, grey *reconnecting*. Grey
doesn't mean stale: the page falls back to polling every five seconds and reconnects on its
own, so a reload is only worth it if it stays grey. (It's hidden on narrow screens.)

A switch can also read **mixed · blocked on N devices** — some devices in the group block it
and some don't, usually because one has a service unblocked by hand from the Devices tab
(its chip under the group shows ✋ and which). The toggle is drawn *off* in that state
deliberately, so one tap means "allow it everywhere".

**Reset to the rules** (with the quick actions) takes every manual control away at once —
hand-set switches, device unblocks, quick-action timers — and puts each switch back to the
rules' last decision about it. It shows exactly what it will clear and change before it
does anything. See §2e.

---

## 2a. Reminders — the school page

The morning question, answered from the school portal: **is there school, what does he
take, and was I supposed to have done something?**

At the top, today and tomorrow: school or no school, and why (weekend / school holiday /
INSET). Then anything genuinely missing, then outstanding forms, oldest deadline first,
with overdue ones in red. Then a card per day for the week — days with nothing on are left
out, except today and tomorrow, because "nothing to bring" is itself the answer. *Show
more days* opens the rest of the fortnight.

### Clubs and lunch

Each school day lists what Luke is having for lunch, and whether he is booked into
breakfast club and after-school club.

The lunches come from Weduc. The club bookings come from **ParentPay** — which is where
the school actually takes them; the Payments section of ReachMoreParents is just a
redirect to it. You do not configure a ParentPay password: Warden signs in through the
same partner-login handoff you use, on the Weduc credentials already in `.env`.

**Clubs are shown one way only: a green `Booked` against the day.** A day he is not booked
into simply has no club row. That is deliberate — clubs get booked a week or two at a
time, so most future days are legitimately empty, and listing them turned the page into a
standing to-do list of things that were fine. The question the page answers is "is he
in?", and for an empty day the honest answer is the absence of a row.

Links straight to each club's ParentPay calendar sit in the footer, for when you *do* want
to book something.

**Money the school wants** appears in a **To pay** card near the top: trips, swimming,
residentials — anything ParentPay is asking for, with the amount, the due date and a link
straight to it. Items ParentPay has just raised are tagged `New`, and anything past its
due date turns red.

Running balances are deliberately *not* shown there. Your school-meals account and the two
club accounts top themselves up rather than being settled once, so listing them would put
a permanent "you owe money" card on the page when you don't.

**Lunches are the exception**, because a missing one is a real gap with nothing else to
catch it. Each day shows the meal with a green `Booked`, and a school day with nothing
ordered raises a red **Nothing ordered** card at the top. That is detected by the absence
of a booking on a day the term calendar says is a school day, so weekends and INSET days
never raise it.

Warden also drops the school's own "order your dinners" messages from the page whenever
every school day is already booked — the booking data has answered them, and repeating the
nudge would send you to redo a job that is done. It comes straight back if a real gap
appears.

Clubs are polled at 07:00 and 18:00. Worth knowing if you ever go looking: the two clubs
have *different* booking cut-offs — breakfast club closes at **09:00 the day before** a
session, after-school club at **09:00 on the day** itself.

**Where each line came from is on the line.** A grey footnote says *school calendar*,
*term dates*, or `from "Plastic Bag for tomorrow" · 2026-07-15`. Hover it to see the exact
sentence the reminder was read from. If a reminder ever looks wrong, that is how you
check it in seconds.

**The "inferred" badge matters.** Most reminders come from a message that names its day
outright. `inferred` means the message said something like *"bring it in tomorrow"* and
Warden worked out the date from when the message was sent. Those are the ones worth a
second glance.

Below the days, anything found with no fixed date sits under **No fixed date / still
outstanding** rather than being guessed onto a day. Last, just above the footer, a **📰 Latest
newsletter** card carries the digest of the most recent one, with an age badge and a *names
Luke* badge when he's actually in it.

Reminders are built from data Weduc has **already** collected — the page never scrapes, so
it loads instantly. That includes the days a new message has just arrived: reading messages
takes the model 15–20 seconds, so the page never waits for it. Everything computed in plain
code — school days, lunches, clubs, forms, payments — is on screen straight away, a
*reading messages…* chip appears top right, and anything found in the messages drops in by
itself when the reading lands. (Before, the whole page sat on "Loading…" for those 20
seconds and showed nothing at all.)

Weduc is polled once a day at 07:00; if the banner says the data is stale, run the source
from **Sources → Weduc → Run live**. **Re-read messages** at the bottom re-runs the reading
instead of reusing the cached one — that button does wait, since you asked for it — and it
costs one LLM call, which is why it isn't done on every page view. A reading that fails is
remembered for ten minutes, so a broken model call can't loop.

Without any LLM backend at all — no `ANTHROPIC_API_KEY`, no `claude` CLI, or `WARDEN_LLM=off`
— the page still works: term dates, calendar events, lunches, clubs, payments and forms are
all computed in plain code. You lose only the reminders read out of message text, and the
footer says so. Note the split: **message reading works on either backend, but the newsletter
needs the API key specifically**, because it sends page images and the CLI path can't.

What it deliberately will **not** do is guess. A reminder is shown only if it quotes a
message that really exists, lands on a date that has not passed, and is not addressed to a
different class. Anything else is dropped rather than shown as a maybe.

---

## 2b. Numbers and writing — handwriting practice

The one page meant for Luke rather than for you. It shows a number **in words** —
*"three thousand, five hundred and seventy-two"* — and he writes it into the boxes with
the mouse, one digit per box. Numbers run from **100 to 99999** — three, four or five
digits — and most of what he writes is **2, 3, 5 or 7**, the ones he reverses.

**Check it** marks each box. A digit that came out back to front is shown in red, labelled
**back to front** under the box, with the correct form animating beside it — *"Your 3 is
back to front — start at the top left and curl both bumps out to the right"* — and then it
moves on to a new number.

### What he actually gets marked down for

Warden is not marking his handwriting. It exists because he turns **2, 3, 5 and 7** round,
so that is nearly all it judges:

| | |
| --- | --- |
| A **2, 3, 5 or 7 written back to front** | ✗ — this is the whole point of the page |
| A **2, 3, 5 or 7 it genuinely cannot read** | ✗ — it cannot call correct what it cannot read |
| A **0, 1, 4, 6, 8 or 9 written back to front** | ✓ — noted in the record, but not his problem to fix today |
| A **0, 1, 4, 6, 8 or 9 that is messy** | ✓ — if it could be that digit, it passes |
| An **empty box** | ✗ — on any digit; that is a missing answer, not untidy handwriting |
| A **different digit**, clearly written | ✗ — on any digit; he heard the number and wrote something else |

A reversed 9 still shows up in the audit as `facing: mirrored`, with a line saying why it
was let through — so *"his 9s are starting to turn round too"* is a question you can still
answer, without him ever having been marked down for one.

### Sometimes it won't tell him which one

Roughly **one number in three** is held back. Instead of marking the boxes, Warden says
only **"You've got one wrong"**, leaves everything he drew on screen, and lets him find it
himself. He rubs out the box he thinks is wrong, writes it again, and presses *Check it
again*.

Finding his own mistake is a different skill from being shown one, and it is the skill he
needs when nobody is checking. Which numbers work this way is decided when the number is
**issued**, not when it is marked, so it cannot change under him halfway through.

Three things stop it becoming a trap:

* **The second check always tells him.** One go at finding it, then it marks the boxes and
  shows the stroke guide like any other miss. Pressing *Check it again* without changing
  anything is itself the way out, so he can never be stuck.
* **Three or more wrong is always marked.** Hunting for three errors across five boxes is
  a guessing game, not self-correction. Below that it nudges; at or above it, it teaches.
* **Nothing is leaked to the page.** On a held-back number the server sends only the
  count — not the verdicts, not the stroke guides, and not the number itself, which he has
  only ever heard as words. There is nothing in the browser to peek at.

A number he goes back and fixes **counts as right** — he did the work — and he gets a
different line for it: *"You found it!"* rather than *"Yes!"*. The score strip shows both:
`4 right today · 6 tried · 1 first time`.

**He does not need to sign in.** This is the only page a signed-out visitor can still use
and the only write Warden accepts without an account. Nothing it records can move a
switch by itself.

### The day's four: Atom, numbers, the mistakes, a handwriting page

Screens wait for **all four** of Luke's daily pieces of work:

1. **Atom**: on track for the week (the existing rule's judgement).
2. **Numbers**: five right today on this page (`practice.daily_target` in
   `config/warden.yaml`), corrections included. Since 28 Nov 2026 they take turns
   between **writing** a number and **spotting the back-to-front ones** in a grid (see
   [below](#spot-the-back-to-front-numbers)): write, spot, write, spot, write.
3. **Spot the mistakes, every day** (since 9 Nov 2026): find the capital-letter and
   punctuation mistakes Warden has put into a passage, by tapping the words — and then
   **the day's English challenge**, a different kind each day (see
   [Spot the mistakes](#spot-the-mistakes--every-day) and
   [The day's challenge](#the-days-challenge--what-atom-says-he-finds-hard)).
4. **A handwriting page, every other day**: the day's passage copied out by hand, **with
   today's date at the top**, scanned on the scanner — and, since 28 Nov 2026, **written
   neatly enough** (see [2d](#2d-the-handwriting-page--scanned) and
   [Neatness](#neatness--a-minimum-bar)). A page that counts today covers tomorrow too.

The top of the Numbers and writing tab shows the four as a strip, e.g. `Atom ✓ · Numbers 3 of 5 ·
Mistakes 2 of 3 found · Writing page: I can't see a date at the top`. That strip is the only place Luke finds out
why a scanned page didn't count, because the scanner itself says nothing. It is a guide, not the decision:
whether screens come on is the rule's call, and the rule judges Atom on the week's pace.

**"I've done my work — check now"** (since 28 Oct 2026). Under the strip, while a rule is
waiting on his work, Luke gets a button. Without it he'd finish his last Atom island at
9:52 and wait until 10:00 for anything to happen: the hourly poll brings the island in,
and the rule's next look acts on it. Pressing it makes Warden re-read Atom
(`practice.check_refresh`), look in the scanner folder, and then wake the rules waiting
on him. It shows him the rule's own answer: "All done — screens are coming on!", or
"Not yet." with the rule's reason. It needs no account and it can't award anything:

* It only wakes rules that are **watching his facts right now**, which is the planner's
  call. seed-3 watches between its first look and 7pm, and stops once he's done for the
  day. So the button brings a look forward but never adds one: after 7pm, or before the
  4pm first look on a school day, it isn't offered. The strip says when Warden looks
  next instead. Timed rules like the 8pm switch-off are never woken by it.
* The rule decides exactly as at its next look, and acts only if its answer has
  **changed**, the same as when a watched fact changes. A press can't re-apply something
  a parent has since undone.
* One press per two minutes (`practice.check_cooldown_seconds`). A press inside that gets
  the last answer back. A press with no new data costs no model call, because the
  verdict is cached.

In the Activity feed it shows as `practice:luke · check_now`, and the rule's evaluation
as fired by `asked:luke`.

Until 17 Oct 2026, ten numbers *bought an hour of YouTube on his laptop* by themselves,
Atom or no Atom. That is gone. The numbers are now a gate, not a purchase, and
nothing is metered by the hour. The rule reads one bool for them:

### Wiring it to screen time

| Signal | |
| --- | --- |
| `practice.luke.numbers_done_today` | **The gate**: he has written the day's target correctly |
| `practice.luke.numbers_right_today` | Numbers written correctly today, **including ones he spotted and fixed himself** |
| `practice.luke.numbers_first_time_today` | Numbers right on the first go, no correction (the stricter count) |
| `practice.luke.numbers_tried_today` | Numbers attempted, right or wrong |
| `practice.luke.reversals_today` | Digits written back to front today (still counted after he fixes them) |

The rule that uses them is seed-3 in the Rules tab ("Screens follow Luke's daily work").
Its condition names all four: on track with Atom, `numbers_done_today`,
`handwriting.luke.mistakes_spotted_today` and `handwriting.luke.up_to_date`. Its trigger
asks it to also look as soon as any of those three changes. Rules only wake on signals they watch, so without that line
screens would wait for the next hourly look.

These count **numbers, not checks**: a number he got wrong and then corrected is one
number tried and one number right, not two of each. They reset at local midnight.

A **timeout** (a service taken away for a run of days — see [Timeouts](#2f-timeouts--one-service-taken-away-the-work-still-expected))
sits on top of all this: seed-3 still switches the rest on when the work is done, the
timed-out service stays off, and a day without the work makes the timeout a day longer.

### Why it said that — the audit

Under every verdict there is a **How that was judged** expander. It shows, per digit: the
verdict, which way Warden thinks it faces, the two distances that decision came from
(`own` = to the upright digit, `mirror` = to its mirror image — smaller wins), what
Claude read the digit as, and which judge decided. Every attempt also puts a line in the
**Activity** tab.

Where the two judges disagree the row is highlighted. That is never silently resolved,
because it is the thing worth knowing: the first real session had Claude quietly
overruling the shape judge on a backwards 7, and it was invisible until the strokes were
scored again by hand.

**Which way round a digit faces is decided offline and deterministically** — the same
drawing always gets the same answer, every time, regardless of the model. Claude is only
asked *which digit it is*, and it cannot overturn the facing. With no `ANTHROPIC_API_KEY`
the page still checks reversals exactly as well; what it loses is the check that the digit
is the right one at all, and it says so underneath.

### If a correct digit gets marked wrong

Tell it to me with the number, and the audit expander says why. The scores are the thing
to look at: a `backwards` verdict means the mirror distance beat the upright one by more
than the margin, and the fixtures in `scripts/fixtures/real_digits.json` are how that gets
corrected — a real drawing, labelled by a human, added to the regression so it can never
come back.

### Spot the back-to-front numbers

Added 28 Nov 2026, because the writing had worked: he was getting nearly every number
right. Writing a 5 the right way round and *seeing* that a 5 is the wrong way round are
two halves of one skill, so every other number is now the second half.

He is told how many numbers are coming and how long he has, and presses **Go**. A grid of
**10 to 20 digits** appears, **one, two or three of them back to front**, with a bar
draining across the top: **5 seconds** to tap every reversed one.

- A right tap goes green and he keeps looking — he isn't told how many are left.
- Finding the last one ends the round: it **counts as one of the day's five**.
- Tapping one that was the right way round, or running out of time, ends it too. The
  ones that *were* back to front are then marked so he can look at them, and **Try
  again** gives him a new grid. It doesn't count, and the next one is another grid — he
  can't skip back to writing.

Three in four of the reversed digits are a 2, 3, 5 or 7, and the rest of the grid leans the
same way, so a reversed 5 usually has a right-way-round 5 near it. 0 and 8 can fill a cell
but are never the answer. The grid is sent to his browser only when he presses Go, and as
shapes that are already flipped — there is nothing on the page that says which ones are
reversed until the round is over. The server keeps the clock.

The score at the top right tells the two apart: *"5 right today · 3 written, 2 spotted"*.
Every round is in the Activity feed (`practice.mirror`): what was shown, what he found, how
long it took. To change it: `practice.mirror` in `config/warden.yaml` — `seconds`,
`min_cells`, `max_cells`, `max_reversed`, or `enabled: false` to go back to writing only.

### Spot the mistakes — every day

Asked for on 8 Nov 2026, as part of working towards the **Kent Test** (the 11+ he sits
at the start of Year 6), whose English includes finding punctuation and capital-letter
mistakes. Every day the strip shows a passage with **mistakes put into it — one of each
it can carry of: a capital letter, an apostrophe, a comma in a list, a full stop** (four
in all, `handwriting.spot.mistakes`; apostrophes and list commas were asked for once he'd
done a few). He is told only **how many** there are ("There are 4 mistakes to find"),
never what kinds, taps each word he thinks is wrong, and presses **Check**. A check that
finds **at least half** of them but not all earns a clue: the kinds still to find ("Still
to find: an apostrophe and a comma in a list"). Under half, there is no clue, just "Find 2
and you'll get a clue". He had worked out that four random taps bought the whole list.
**Then he finds the compound words** in the passage — two
whole words joined into one, sand + castle — the same way (asked for the same evening;
verbal reasoning is full of them). Both steps are the day's tick.

* **On a writing day** it is the passage he then copies. Until he has found the
  mistakes he only ever sees it with them in; once he has, he sees each fix and why
  ("“monday” → “Monday” — days and months start with a capital letter"), then the
  passage the right way round, fixed words highlighted, to copy out with its question.
* **On a day off** it is a passage just for spotting, so this is daily while the page
  stays every other day. Copying it is offered but not asked for.
* **Check** says how many he found and how many of the words he marked are fine — never
  which, or he could tap every word once and read off the answers. Marking far more words
  than there are mistakes isn't counted as a check. After three checks
  (`spot.hint_after`), the sentence still holding one is shaded yellow, so he can't get
  stuck behind the gate. That clue also needs at least half found in the latest check, so
  random checks don't buy it. If he's truly stuck below half, **Another passage** swaps it.
* **Another passage** gives him a new one, with new mistakes, whenever he likes — to do
  more, or to swap one he's stuck on. Any passage finished is the day's tick, and more
  never undoes it. The first ten a day (`spot.new_per_day`) are written by the model,
  the rest come from `passages.txt`, so pressing it all afternoon costs nothing. A page
  he scans is checked against whichever passage his strip is showing.

**Where the mistakes come from.** The model writes the passage correctly and Warden puts
the mistakes in, in code (`warden/proofread.py`), from a short list of edits that are
mistakes by construction: a sentence starting with a small letter; a name, day, month or
"I" with a small letter; a capital in the middle of a sentence; the full stop between two
sentences left out; a question ending in a full stop; a missing apostrophe ("didnt",
"theyre", "the dogs bone" — never one that leaves a real word, like we're → were); a
comma left out of a list ("a sword a shield and a helmet" — never the comma before "and",
which is right either way). Each changes one word, two are never next to each other, and
words whose capital is a matter of style ("Mum", "the Earth") are never touched. Leaving
out the last full stop is a last resort, or he'd learn to check the last word and stop.

The writer is required to put an apostrophe word, a list with commas and two or three
compound words in every passage, and says which words are its names, lists and compound
words — code can't tell "Mia went…" from "They went…", or a list from "On Saturday, Mia
and Tom…". A passage without them is sent back once. Each fix he's shown says why, both
reasons where there are two ("“Mia” starts the sentence, and it's a name"), what an
apostrophe is short for ("“didn't” is short for “did not”") and the whole list a comma
belongs in. Compound words are shown split ("sunlight = sun + light"); tapping one some
would call compound (inside, into, himself) is never counted against him.

**For a parent**, the Numbers tab shows each of today's passages with its mistakes
marked and how every check went (a run of presses with the same words marked is shown
once, "2/4 ×13"). Under it, **his attempts for the fortnight**: a row per passage, each
day's newest first, with

* **Mistakes** and **Compound words**: how many *tries* each step took — a try is a press
  of Check with different words marked; pressing it again with nothing changed is a
  *repeat*, counted separately — how the first try went ("first 1/4, +2 fine": one found,
  two fine words marked), whether he had a clue, and how long it took from his first check.
  An unfinished step shows the most he found in one check ("best 2/4").
* **How it ended**: done, still going (today's), left for another (tried, then "Another
  passage"), skipped without a try, not finished (an earlier day's), or not tried.

Above the table: how many he finished, skipped and gave up on, and the average tries the
finished ones took. Each passage set and each one finished is a `handwriting.spot` line in
the Activity feed ("found all 4 mistakes in 5 tries (first try: 1 of 4), plus 12 presses
of Check with nothing changed, with a clue").

| Signal | |
| --- | --- |
| `handwriting.luke.mistakes_spotted_today` | **The gate**: he found every mistake in a passage today, then every compound word in it |
| `handwriting.luke.passages_spotted_today` | How many passages he has done that for today |

### Working towards the Kent Test

Since 8 Nov 2026 the writing is aimed at the Kent Test's English and verbal reasoning:
reading comprehension, spelling, punctuation and grammar, and vocabulary. Besides the
daily mistakes, the passages vary between a little story, some true facts and a
description; each has two or three ambitious words he can work out from the sentence
(the kind verbal reasoning asks the meaning or opposite of); and the punctuation is
deliberately varied. The question under the passage takes turns: **find something in
the passage**, **"find and copy one word that means…"**, and **"…the opposite of…"**.
All three are answered with a word from the passage, so Warden can still mark them.

---

### The day's challenge — what Atom says he finds hard

Until 28 Nov 2026 the step after the mistakes was always "find the compound words", and
he got good at it. It is now **a different kind of challenge each day**, and which kinds
is read off **Atom**: on every run Warden fetches Atom's own score for each topic it
teaches him, each kind of challenge below follows a few of those topics, and his
**weakest six** (`handwriting.challenge.areas`) take turns — whichever he has gone longest
without is next. "Another passage" brings another *kind* too.

| Challenge | He… | Follows these Atom topics |
|---|---|---|
| Reading comprehension | answers three multiple-choice questions on the passage — one to find, one to work out, one on a word's meaning | Fiction, Non-Fiction |
| Shuffled sentences | is given a sentence from the passage with its words jumbled, and taps them back into order | Shuffled Sentences, Rearrange Words, Jumbled Sentences |
| Synonyms | finds the words in the passage that mean the same as two or three clues | Antonyms and Synonyms, Synonyms |
| Antonyms | finds the words that mean the opposite | Antonyms and Synonyms, Antonyms |
| Pronouns | taps every pronoun in the passage | Pronouns, Subjects and Objects |
| Odd one out | picks the word that doesn't belong, three times | Odd Ones Out, Spot the Connection |
| Letter sequences | says which letter comes next, three times | Letter Sequences |
| Compound words | as before | Compound Words, Join the Words |

It works like the mistakes: the server knows the answers and says only **how many** he got
right; a clue (the question that's still wrong shaded yellow, or the sentence still holding
a word) comes only after a few checks, and only for a check that got at least half. For a
shuffled sentence he is told how many words are right *from the start* — "the first 3 words
are in the right place" — which is something to build on. Once it's done he sees every
answer with its why, and then the passage to copy.

On the Numbers tab, signed in, the card **"English challenge"** shows the rotation, each
kind's Atom score and the topics behind it, what's next, and his weakest Atom topics; the
attempts table's **Then** column shows how each one went. The comprehension, synonym,
antonym and odd-one-out questions are written by the model and checked in code before
they are used (an answer that isn't in the passage, a question with no right option, is
thrown out and the next kind is tried); the other kinds are made by code alone.

## 2d. The handwriting page — scanned

**Every other day** (agreed with Luke, 19 Oct), Luke copies out the passage shown on
the Numbers and writing tab, **today's date at the top**, and scans it. The scanner saves it to the
NAS's Scans share; Warden notices within a minute, reads it with Claude vision, and
decides whether it counts. The decision is made in code, from what the model read.

**For now, only the date decides** (`handwriting.writing_decides: false`, since 19 Oct:
"we shouldn't be scoring the passage at this point… the fact it's done is enough for
now"). A page with today's date at the top counts. The writing is still read and
measured, and each page in the parent list says what the checks found, e.g. "writing not
checked for now — 12 words written, the passage has 48; 20% of the passage recognised".
Luke is told nothing about it. The same goes for the **comprehension question** (below):
marked and shown, deciding nothing, unless `handwriting.question_decides: true`. Set `writing_decides: true` to make the writing checks
below count again; on the next start-up, today's pages are re-decided under the new
setting.

These **always** decide:

| Check | Fails as | Luke is told |
| --- | --- | --- |
| A date is written | `date_missing` | "I can't see a date at the top…" |
| It's **today's** date (day first, as written in England; year optional; `17/10`, `17th October`, `Saturday 17.10.26` all fine) | `date_wrong` | "The date says "16th October", but today is Saturday 17 October…" (the year is named when only the year is wrong) |
| It's at the top: on one of the first `date_within_lines` (2) lines | `date_not_at_top` | "The date needs to go at the top of the page." |

These decide **only with `writing_decides: true`** (otherwise they're the parent note):

| Check | Fails as | Luke is told |
| --- | --- | --- |
| It's handwriting at all | `not_handwriting` | "That doesn't look like a page of handwriting." |
| **Copy mode** (the default since 19 Oct): at least 80% of the passage's words written. **Unreadable words still count** | `too_little` | "That's 12 words; the passage has 30. Copy all of it…" |
| **Copy mode**: at least half the passage recognisably there, in order. This is not a spelling or neatness mark: it tells "copied the passage" from "wrote his name 29 times", which is what the first real page was | `not_passage` | "That doesn't look like today's passage…" |
| **Free mode**: at least `min_words` (20) words under the date | `too_little` | "That's 12 words; write at least 20…" |
| **Free mode**: not the same word over and over | `same_words` | "Write sentences, not the same word over and over." |
| **Free mode**: not the same writing as a page that counted on an earlier day | `repeat` | "This is the same writing as the page from Thursday…" |

"Today" is the day **Warden first saw the file**, not the file's timestamp, because a
scanner's clock is whatever someone last set it to. Rescanning is fine; any one page
that counts is enough for the day. While a timeout stands there is also the **extra
page** — an A4 side for a day off it, told apart from the daily page by its passage
(see §2f, "Days off for extra credit"); it counts as the day's page as well.

**Every other day** (`every_days: 2`). The gate is `handwriting.luke.up_to_date`: true on a
day a page counted, **and on the day after**. So Monday's page covers Tuesday, and he is
due again Wednesday. A page on a day off moves the next one along a day. The strip says
which: "page done, next one Wednesday", or "not needed today, next one tomorrow".
`every_days: 1` makes it daily again.

**The passages are written by the model** (`task.writer: model`, from 29 Oct 2026),
one per writing day, **a word longer each time**. The first is 40 words
(`start_words`, on `start_day`), and every writing day that counts after that adds
`grow_words` (1). There's no ceiling, as agreed: "let's not artificially cap it".
Missed days don't grow it. That's about half a line a week at every other day: roughly
68 words by Christmas and 115 by Easter. Each passage is written once, the first time
it's needed (normally the night before), and then **kept**. It can't change under him
mid-day, and his page is checked against the text he was shown. Code checks the length
(within a tenth of the target, or the model is asked again), so day-to-day wobble can't
undo the climb. The passage list in `config/passages.txt` (32 originals, about 40 words
each) is now the model's style guide, and the **fallback**: if the model can't be
reached when a passage is needed, the next one from the list is used and kept, with no
question that day. `writer: file` goes back to the list. Signed in, the Numbers tab
shows a parent the current passage: its number, length, who wrote it, its question and
the answer.

**The comprehension question.** Each model-written passage comes with one question about
something stated plainly in it, shown under the passage: "Then answer this underneath —
start with 'Answer:'". He writes his answer under his copy, and the same scan carries it.
The page reader returns the answer separately from the copy, still without being told
the question. **Code marks it** against the accepted answers the model listed when it
wrote the passage. Spelling is forgiven ("beetels" for beetles, "thre" for three), but a
different number or a different thing isn't, and "the/a/an" are ignored. After his page
is in, the strip tells him "And you got the question right!", or which answer it
wanted. Parents see the mark and what he wrote on each page. For now it **decides
nothing** (`question_decides: false`). Set it true and a missing answer
(`answer_missing`) or a wrong one (`answer_wrong`) stops the page counting, and he is
told to fix it and rescan.

Warden moves to the next passage after each writing day that counts, not by date, so a
missed day never skips one. A tip worth passing on: **write the date
in words** ("Monday 19th October"). On his first page the model read his "19" as "10",
because his 9 looks like a q, and digits are exactly what he turns round.

**Legibility is recorded, never a gate.** The model writes `[?]` for each word it can't
read with confidence, and legibility is the share it could read. It shows on each page and
as `handwriting.luke.legibility_today`. It is a model's reading of a seven-year-old's
hand, so read it as a trend, not a mark. In copy mode (the current setting) it is instead
the share of the passage Warden could read back from his page, a firmer measure.

### Neatness — a minimum bar

Since 28 Nov 2026 the page is also marked on **how it is written**. A second look at the
same scan gives five things a mark from 0 to 4 each:

| | 4 looks like | 0 looks like |
|---|---|---|
| **Straight lines** | every line level and evenly spaced | writing wandering over the page |
| **Letter size** | steady; tall letters clearly taller than small ones | no consistency |
| **Word spacing** | every word clear of the next | one unbroken string |
| **Letter shapes** | nearly every letter well formed, no capitals mid-word | unreadable |
| **Tidiness** | no crossings-out, or one neat one | more mess than writing |

That is a score **out of 20**. The page is read twice and the two averaged, because a
model's eye wobbles by about a point. **A page under 10 out of 20 doesn't count**
(`handwriting.quality.minimum: 0.5`): his strip tells him the score, the bar, and the *one*
thing to work on — always the same words for the same weakness, e.g. *"Keep each line of
writing straight and level across the page — lined paper, or a ruler under the line
you're writing, helps"* — and to write it out again. A page that counts shows its score
too, with what to work on next time.

**Where the bar came from.** His first twenty pages (19 Oct – 27 Nov) were scored with this
rubric, twice each: they ran from **7 to 12.5 out of 20**, with **10 in the middle**, and
no trend up or down over the six weeks. Every page scored 2/4 for word spacing and letter
shapes; what moves his score is **straight lines** (1–2 — he writes on plain paper and the
lines climb), **letter size** (1–2) and **tidiness** (1–4, the scribbled-out pages lowest).
So 10 means "at least as neat as your usual page": about four in ten of the pages so far
would not have counted. `0.45` (9 out of 20) would have failed only his scruffiest;
raise it as he improves. **Lined paper would lift "straight lines" at once.**

It is a soft measurement — a model judging a seven-year-old's hand — so: your **Count it**
always wins; a page Warden couldn't grade (the call failed) counts on its date and says
so; the wrong date is still said first, since that is the quick fix. Signed in, each page
shows its neatness, and the **Neatness** card shows the bar and every graded page's score.
`decides: false` keeps the marking and stops it deciding anything.

### When Warden can't decide, you do

With no API key or a failed read, the page **does not count yet**. It waits for a parent
("Waiting for a grown-up to look at it"), and Warden reads it again by itself every ten
minutes, up to three times; a read cut off by a restart is picked up again too. A scan
that won't open, a missing date or a date Warden reads as another day is a verdict,
not a wait: Luke is told why and can rescan, and you can still press Count it. Signed in
as a parent,
the Numbers and writing tab lists every scanned page from the last fortnight. Each shows the scan,
what was read, the verdict, and three buttons:

* **Count it**: overrules Warden, for instance when the model missed a date that is plainly there.
* **Doesn't count**: asks why; Luke sees your reason.
* **Read again**: re-reads the stored scan (after fixing the API key, say).

Your decision is final for that page until someone presses Read again. The pages and
transcripts are **parents only**; Luke's strip says done-or-why-not and nothing else.

### Setting it up

In `config/warden.yaml` under `handwriting:`:

* `inbox`: where the scanner saves. Either a folder Warden can see, or
  `smb://host/share/folder` (e.g. `smb://10.7.11.21/scans/luke`), read directly over SMB
  with `SCAN_SHARE_USER` / `SCAN_SHARE_PASS` from `.env`. Give it a **read-only** account;
  Warden never writes to the share. It is read in-process rather than mounted into the
  container on purpose: a mount that fails stops the container starting, whereas here a
  NAS that's down is just a line on the page.
* Anything **already in the folder the first time Warden watches it** is skipped, not
  read and not counted, so pointing it at a folder full of old scans costs nothing.
* `task.kind: copy` (current) sets a passage and shows it in the strip; `copy_share` and
  `copy_match` are the two thresholds above. `free` means he writes whatever he likes,
  with the same-word and repeat checks.
* `task.writer: model` (current) has the model write each passage: `start_day`,
  `start_words` and `grow_words` set the length, and `question: true` adds the question.
  `writer: file` uses `task.passages_file` (+ `task.passages`) in turn. The model is
  `WARDEN_EVAL_MODEL`; it's one short call per writing day.
* `question_decides`: whether the answer to the question can stop a page counting.
* `WARDEN_VISION_MODEL` in `.env` picks the model that reads the page (blank = the judge
  model, then `WARDEN_EVAL_MODEL`, then `WARDEN_LLM_MODEL`). A child's handwriting is hard reading; it's one call a
  page, so a strong model costs pennies a week.

Signals: `handwriting.luke.up_to_date` (the gate), `.page_due_today`, `.page_done_today`,
`.pages_today`, `.legibility_today`, `.page_problem`. They roll over at local midnight.

## 2e. Devices — who is where, one service at a time

Rethought on 4 Nov 2026, after a fortnight of "unblocking the TV doesn't work". It hadn't
been the switches. **On 22 Oct the Samsung TV was given the address AdGuard had down as
Luke's laptop's WiFi** (10.7.11.151), so from then on the TV got the *kids'* rules, and the
"Living Room TV" entry pointed at an address nothing used. Unblocking the TV did nothing;
it only seemed to work when something had already unblocked the kids ("Disney+
everywhere"). Warden noticed none of it. The query log shows it plainly: .151 stopped
looking like a Windows laptop and started phoning Samsung's TV servers on the 22nd. Fixed
the same day (the TV is .151 in AdGuard, the laptop only .54), and this page exists so it
can't go unseen again.

### One service on one device

Each managed device shows its switches. A blocked one offers **until 8pm** or **2h**:
"Disney+ on the Living Room TV", not everything on it.

* While it stands, group writes leave exactly that service on exactly that device alone;
  the device's other services follow the group as usual.
* **Until 8pm** ends when the next scheduled rule resets that switch — the 8pm switch-off
  — exactly like a hand-set switch (a 04:00 safety net covers a group no schedule ever
  touches). **2h** ends on its own clock.
* When it ends on its clock, the device goes back **in line with its group**, not simply
  blocked: a 2-hour unblock that runs out at 10pm, while streaming is on for everyone,
  doesn't block the one device. In line means a hand-set switch on the group if there is
  one, else what the group's other devices have, else the rules' last word, else blocked.
* **re-block** ends one early; **Re-block all** ends a device's; **Everything until 8pm**
  unblocks all of a device's switches.

There is no "forever" any more. The Shield sat on a forever unblock for three weeks
without anyone noticing, which is also why the TV switches read "mixed" all day.

### The Shield: always allowed

`unmanaged: ["Shield"]` in `config/warden.yaml`. Warden never writes it — not the 8pm
switch-off, not Reset, not a tag — so it stays allowed. It's listed under "Known to
AdGuard, not managed" as **always allowed**. Take it out of that list to bring it back
under the TV rules.

### Reset

**Reset to the rules** clears every manual control — hand-set switches (holds), device
unblocks and pending quick-action timers — and then sets each managed device's services to
**the rules' last word**: for each switch, the most recent decision an enabled rule made
about it, replayed from the rules' own records (the last four days). At 10am that's
seed-3's "keep everything blocked"; at 10pm it's the 8pm switch-off, then 9:15pm's
streaming on. A disabled rule's old decisions don't count. A switch no rule has decided
lately is left as it is, and the confirmation says so. The Plex server is left alone (its
hold is cleared, nothing more) — it's the whole house's. The confirmation is the server's
own preview, and the whole thing is one line in Activity.

### Following devices when their address changes — no static IPs

AdGuard knows a device only by its IP, and DHCP moves IPs. Warden can follow a device by
something that doesn't move — its **MAC address** — by reading pfSense's DHCP leases (and
its ARP table, for anything with a fixed address) every five minutes:

* Each managed device is bound to its MAC(s) the first time it's seen. When a MAC turns up
  at a new address, Warden rewrites that device's address in AdGuard and says so in
  Activity: *Living Room TV: 10.7.11.155 → 10.7.11.151 (followed by MAC …)*.
* A device's address is set to exactly where its MACs are — an old address nobody holds
  isn't kept "just in case", because whoever gets it next would inherit the rules.
* An address another device Warden follows still claims is taken from it (the lease says
  it moved on). One claimed by an AdGuard client Warden *doesn't* follow is never
  overwritten: it's a warning with a button instead.
* A second network adapter announcing the same distinctive hostname (Luke's laptop on WiFi
  as well as its dock) is adopted. A generic one ("iphone", "samsung") proves nothing and
  isn't.
* Phones and tablets often use a **private Wi-Fi address** (shown as such). It's stable
  per network unless the device is set to rotate it.

**One-time setup** (until then the page says "warnings only", and why):

1. pfSense → System → Advanced → *Secure Shell* on.
2. pfSense → System → User Manager → add a user, e.g. `warden`, with the privilege
   **User - System: Shell account access**.
3. `.env`: `PFSENSE_SSH_USER=warden` and `PFSENSE_SSH_PASS=…`, then restart Warden.

Warden only ever runs one command there: print the lease files and `arp -an`. It
understands both of pfSense's DHCP servers (ISC, and Kea since 2.7).

### Warnings — even without pfSense

From the query log, for every managed device:

* **gone quiet**: no DNS at any of its addresses for 48 hours (`network.silent_hours`) —
  usually it has moved somewhere Warden doesn't know. If its hostname now answers at
  another address, the warning offers **It's at … — move it**.
* **looks different**: one of its addresses now looks like a different kind of device from
  the one bound there — the Windows laptop's address phoning Samsung's TV servers is
  exactly the 22 Oct failure.
* **couldn't follow**: it moved, but the new address is claimed by another AdGuard client.

### To sort — bringing more devices under control

Every address on the network that no AdGuard client names, with its hostname, what it looks
like (TV, laptop, tablet, Echo…), what it has been streaming this week and when it was last
seen — TVs, laptops and tablets first. Unknown devices stay **open** meanwhile (the
household's choice): listed, not blocked.

* **kids** / **tv**: bring it under control. Warden creates the AdGuard client with that
  group's tag, binds it by MAC if it can, and lines it up with the group straight away.
* **Leave alone**: off the list (remembered by MAC where known), with a note; **Undo**
  under "Left alone".
* AdGuard clients that exist but aren't in a group (the Quest, Cliff's devices, the
  catch-all) are under "Known to AdGuard, not managed", with the same **kids** / **tv**
  buttons — which give the existing client the group's tag.

## 2f. Timeouts — one service taken away, the work still expected

Since 16 Nov 2026. Luke, warned, lost YouTube for five days — and the house rule that
screens follow his daily work had to carry on underneath, or the punishment would have
taken the point of the work away with it. So a **timeout** is two things at once:

* **One service, for one child, for so many days — and nothing switches it on.** Not
  seed-3 switching everything back on when the work is done, not the 9:15pm streaming
  rule, not a switch flipped on the Dashboard, not a quick action, not a device unblock,
  not Reset. The switch reads *blocked* with a ⛔ **timeout · Luke** badge, its toggle
  won't move, and anything that tried to open it says so in Activity ("youtube kept
  blocked — Luke's timeout until Sat 21 Nov"). It holds in every group that has the
  service — the kids' devices and the TVs — because he uses both.
* **Every evening, a day without the work adds a day.** At 8pm (`timeouts.extend_at`)
  Warden asks whether today's work was done. "Done" is seed-3's own verdict that day —
  the same judgement that would have switched his screens on — so there is one
  definition of the day's work, not two. If seed-3 never judged him done, the timeout
  grows by a day (`extend_days`) and Activity gets a red `timeout.extend` line saying so;
  if it did, a `timeout.kept` line says no day was added. Once a day, at most. A timeout
  started after 8pm isn't judged that night.

**Starting one** — Dashboard, the **Timeouts** box (parents): who, which service, how
many days (five offered), and a reason only parents see. Five days from Monday 16th means
back on **Saturday 21st**: it stands on the 16th to the 20th and lifts at midnight, when
everything is off anyway; the first rule that opens the switch after that simply isn't
refused any more. **+1 day / −1 day** move the end; **End now** lifts it at once and puts
the switch back to whatever the rules last said (as Reset would). Taking it down to today
or earlier ends it. Every change — a parent's or the evening's — is in the record under
"What changed, and why", and in Activity.

**What Luke sees** — at the top of the Numbers page, before the four: "YouTube is off
until Saturday 21 November · 5 days to go", then what tonight does: *Do today's work, or
tonight adds another day* / *Today's work is done — nothing gets added tonight* / *Today's
work wasn't done, so a day was added*, how many days have been added so far, and how
many taken off for extra pages. Never the reason: that is a conversation, not a banner.

**Days off for extra credit** (since 16 Nov 2026, the same day). While a timeout stands,
Luke's strip also offers an **extra page**: a longer passage, about a side of A4 (200
words — `handwriting.extra.words`), in a dashed amber box under the day's four. He copies
it out with the date at the top and scans it like any other page; Warden tells an extra
page from the daily one by which passage the writing matches, so there is nothing to
press. If Warden can read back **95%** of it (`extra.legibility`) the page takes **a day
off** every timeout he has — at once, with a `timeout.credit` line in Activity ("1 day off
— Luke's extra page (97% read back); YouTube back Friday 20 November for Luke") and a
line in the timeout's record. "Read back" means Warden recognised the word, spelling
forgiven: *beetels* for *beetles* counts, a word left out or unreadable doesn't. It is a
legibility bar, not a spelling test — spelling is what Spotting is for. (This forgiving
measure is now the "% of the passage read back" on every copied page, so the number
Luke is judged on is the number you see.) One extra page a day can earn it (`per_day`);
a second perfect page the same day counts as a page and is told so. A page that falls
short still counts as the day's page, and the strip says how far off it was — "Warden
could read 91% of it — 95% is needed. Have another go at the same passage" — and the
same passage stays up until one earns the day; then the next is written. A day without
the work still adds a day that evening, so the two run side by side: an extra page is
worth a day, a day without the work costs one. There is no "banking" — with no timeout
there is no extra page on offer.

**Your say** — on the Numbers tab, an extra page is badged **Extra page**, and **a day
off** when it earned one; the passage it was judged against is the extra one. **Count
it** on an extra page Warden marked short gives the day on your say-so; **Doesn't
count** on one that had earned a day gives the day back (both in Activity, naming you).
The tab also shows the extra passage on offer, its number and the tally of days earned.
Settings: `handwriting.extra` in `config/warden.yaml` — `enabled`, `words` (200),
`legibility` (0.95), `days_off` (1), `per_day` (1).

**Opening it for yourself** — the timeout is Luke's, not the house's, and there are
evenings he isn't about. In the Timeouts box, each timeout has a line **Open it for a
grown-up on** [device] **2h** / **until 8pm**: that opens the service on that one device
— the Living Room TV, say — for whoever is using it, and the timeout shuts it again the
moment the window ends (the 2 hours, the 8pm switch-off, Reset, or **close it** on the
same line). Everything else stays shut; the Devices page offers the same two buttons on
a held service, marked ⛔, while **Everything until 8pm** always leaves a timeout's
service out, so it can't be opened by accident. The box shows where it is open right
now and for how long; Luke's strip never does. Activity records it as a device unblock
"opened despite Luke's timeout — for anyone using this device" — which is the honest
caveat: if he's on that TV in that window, it's on for him too.

Settings (`config/warden.yaml`, read at startup — `docker compose restart warden` after a
change): `timeouts.work_rule` (seed-3), `extend_at` (20:00), `extend_days` (1),
`default_days` (5).

## 2c. Attempts — who tried what

AdGuard's own Query Log can't answer "which devices have been trying YouTube?". On this
network it kept about a minute of traffic — a 1000-row buffer in memory, thrown away whole
every time its disk write failed — and it named every device in 10.7.11.0/26 after that one
catch-all client. So Warden reads the log every 15 seconds and keeps **its own tally**, per
device and per service, for 30 days. This tab is that tally. It needs a parent's sign-in:
it is a record of what every device in the house has been looking up, and its "got through
on a device Warden doesn't manage" rows are a list of how to get round the blocks.

**Reading a row.** One row per device per service, newest first:

- **N got through** (amber) — AdGuard answered; the app could reach the service.
- **N blocked** (green) — a service block, one of your own rules, or parental filtering.
- **N tracker** (grey) — an ad/tracker blocklist dropped the lookup. That is the service's
  *telemetry* going nowhere (`nrdp26.logs.netflix.com`), **not** the service being blocked,
  so it is never counted as a block.
- The strip shows *when*: one cell per hour over 24 hours, one per day over 7 or 30 —
  amber if anything got through, green if it was all blocked.
- **unknown device** means AdGuard has no client of its own for that address, so nothing
  Warden switches applies to it. A row that got through on one has an amber edge.

Counts are **DNS lookups, not minutes watched**. One app opening is several lookups, and a
TV's home screen fetches things nobody chose to watch. Read them as "this device was
reaching for YouTube at 21:00", not as a stopwatch. Background lookups that only *look* like
a service are left out: an iPhone updating apps (the App Store lives under Apple Streaming's
domains), Edge and Office fetching their settings from `skype.com` and `teams.microsoft.com`,
Windows' Game Bar signing in to Xbox Live, and the advertising pixels websites embed — a
browser visiting a shop is not someone using TikTok. If something else shows up as an attempt
nobody made, add its hostname to `querylog.ignore_hosts`.

**Every device that asked AdGuard** lists every address, with AdGuard's own count for today
and a **looks like** guess from what it looks up — a Samsung TV phones
`samsungcloudsolution.com`, an Echo phones `amazonalexa.com`, a Fire tablet checks
`tabletcaptiveportal.com`, anything playing Netflix on a TV or box announces itself as
`nrdpNN`. **tries its own DNS** (red) means it looked up a public encrypted-DNS resolver
like `dns.google` — the first step of sending its lookups somewhere AdGuard never sees.
The Fire tablet at 10.7.11.162 does exactly this.

**On the network, but silent all day** lists addresses AdGuard knows (its client list, or a
name it found by rDNS or ARP) that made no lookups in 24 hours. Switched off, asleep — or
using a DNS server of their own. Chromecasts and Google TVs are known to try Google's
8.8.8.8 directly. Anything that never asks AdGuard is invisible here **and unblockable**.

**What to do about an unknown device.** Find it: pfSense → *Status → DHCP Leases* shows each
address's hostname and maker. Give it a DHCP reservation so its address stays put, then add
it in AdGuard as a client with that address and a tag — `user_child` puts it in the kids
group, `device_tv` in tv — and Warden manages it from the next read (see *Group
membership*, §7). IP-based clients break if the address moves, which is why the reservation
comes first (Luke's laptop has two addresses for exactly this reason).

**Closing the side doors — on the firewall, not in Warden.** DNS filtering only works for
lookups that reach AdGuard. On pfSense's LAN tab, top to bottom, each for IPv4+IPv6 and
TCP/UDP:

1. **Pass** 10.7.11.29 → any, port 53 (AdGuard's own upstream).
2. **Reject** LAN net → any, port 53.
3. **Reject** LAN net → any, port 853 (DNS-over-TLS/QUIC — Android's "Private DNS").
4. Optionally **reject** port 443 to an alias of the public DoH resolvers (8.8.8.8,
   8.8.4.4, 1.1.1.1, 1.0.0.1, 9.9.9.9, 149.112.112.112, 208.67.222.222, 208.67.220.220 and
   their IPv6 twins).

Reject rather than block, so a device falls back to AdGuard at once instead of timing out.
Reject rather than *redirect*: AdGuard sits on the same subnet as the devices, so a NAT
redirect only works if pfSense also rewrites the source address — and then every redirected
lookup reaches AdGuard from pfSense, the device's own address is lost, and its per-device
blocks stop applying. Also check that pfSense isn't handing out *itself* as an IPv6 DNS
server (Router Advertisements / DHCPv6): Apple devices prefer IPv6 DNS when offered it.
Once the rules are in, the silent list should shrink as devices fall back to AdGuard.

**Coverage.** The banner says when counting started and when it last read the log. Nothing
before the start is known. If AdGuard drops rows before Warden reads them it says **Missed
about N min** — an empty stretch there means *unknown*, not *quiet*. It also warns when
AdGuard isn't saving its own log (its disk), when its **ignored-domains list is switched
off** (there's a tick-box next to the list — saving the list alone doesn't enable it), and
when it anonymises addresses (then nothing can be told apart per device). Settings are the
`querylog:` block in `warden.yaml` (§8); a restart applies them.

## 3. Writing rules

Every rule has three boxes in the **Rules** tab:

- **WHEN** — when to look. "At 20:00 every day", or in words: "on school days first look at
  4pm, then hourly until 7pm, and stop once he is on track".
- **IF** — what must be true. "Always" when there is no condition (the 8pm switch-off), or in
  words: "Luke is on track with his Atom learning. On track means…".
- **THEN / OTHERWISE** — what that changes. Picked ("block: kids, tv") or in words
  ("switch everything back on for the kids group and the TVs").

Each box can be **written** or **picked**. A picked box runs in code: exact and free. A
written box is read by the model **every time the rule fires**, never frozen when you save,
so "on track" is judged against this week's target and "school day" against the real
calendar.

The quickest start is **Describe a rule**: type one sentence and press *Split it*. Warden
fills the three boxes as a draft. Check them, fix anything, then save. Nothing is saved or
switched on until you do.

### Test each box on its own

Every box has its own **Test** button, and nothing a Test decides is applied:

- **Test trigger** — when it would look next, and which signals would wake it sooner.
- **Test rule** — true / false / undecided right now, the reasoning, and the facts it used.
- **Test outcome** — the exact switches that branch would set right now.
- **Test the whole thing** — the full walk, applying nothing.

**▶ Run now** on a card is the real thing: it fires the rule exactly as a scheduled look
would, and changes AdGuard.

### Things worth knowing

- **Guard or rule?** "Only on school days" usually means *don't look* on other days. That
  is the trigger's **Only if (guard)** box, not the rule. Put it in the rule and every
  weekend answers "no" and blocks the kids all day.
- **Close what you open.** A rule with only a THEN that unblocks leaves things unblocked
  when the answer turns false. Add an OTHERWISE if you meant it to close again (the
  splitter warns you).
- **Undecided never acts.** If data is missing, or a source isn't live (expired session,
  portal down), the rule answers *undecided* or is refused, and nothing changes. Activity
  says why.
- **Waking up.** A written trigger names the signals it is waiting on (e.g. Luke's islands
  today). When one of those changes, the rule looks at once; unrelated data never wakes it.
  Every rule is re-planned daily at 00:05 and re-armed on restart.
- **Data first.** A clock-driven look waits for a source collection that is running or
  overdue (up to `WARDEN_COLLECT_WAIT_SEC`, default 180s) before reading the world.
- **Manual flips.** Toggle a switch by hand and that switch is **held** ✋. Rules reacting
  to data leave it alone. A clock rule (the 8pm switch-off) is the reset: it clears the
  hold and writes. Failing that, the hold clears at 4am.
- **Editing forgets the old decision.** Change the WHEN and its plan is re-made. Change the
  IF and its last verdict is dropped. Change only the THEN and both are kept.

### School awareness

Weduc gives the rules a day-by-day lookahead (`school.upcoming_days`,
`school.next_school_day`) covering term dates, INSET days and closures, so "is Wednesday a
school day?" is a lookup, not a guess.

Note that a term *period* in Weduc runs to the end of its month — Summer Term is listed
as ending 31 August even though the children break up in July — so Warden derives the real
boundaries from the calendar's "End of Term" / "Term starts" events instead.

---

## 4. Sources and signing in

Only one portal needs a username and password: **Weduc**. Atom uses a Google session you
capture once by hand, and ParentPay signs in off the Weduc session with no secret of its own.
All secrets live in `.env` — never in `config/warden.yaml`.

### Atom Learning — sign in once, by hand

Atom uses Google, which blocks automated browsers. So you sign in yourself, once:

```powershell
.venv\Scripts\python.exe -m warden.adapters.atom.login
```

Your own Chrome — or Edge, whichever it finds — opens at Atom → sign in with Google → it
detects success and saves `data/atom_state.json`. From then on Warden calls Atom's API
headlessly with that session. Pass `--browser` if it can't find either.

**You shouldn't need to repeat this often.** Atom's session cookie slides forward every
time it's used, and Warden writes the refreshed one back after each poll — so as long as
it keeps polling, the session stays alive. Re-run the command if Sources says the session
expired (e.g. after a long shutdown).

### The weekly island target — Atom sets it, Warden paces it

The number of islands Luke's week is supposed to contain changes every week, and **Atom
publishes it**: his learning journey sets a target per subject for the ISO week, plus any
mock test. Warden reads that each time it polls, so the figure on his Atom dashboard and
the figure Warden judges him against are the same number — nothing to copy across on a
Monday morning.

For example, the plan for w/c 7 Sep 2026 came to **21**: English 9 + a mock test, Verbal
Reasoning 6, Non-Verbal Reasoning 4, Science 1. A mock test counts as one item of the week
exactly as Atom counts it — it's why English showed */10* on his dashboard against a 9-island
target — so finishing one moves the week on by one.

Sources → Atom Learning → **Weekly islands** shows it, labelled *from Atom*, with the
breakdown on hover. Type over it and Save to **override just this week** (illness, half
term, a week worth pushing) — it then reads *set by you* and your number wins. **Use
Atom's number** puts the plan back in charge. Other weeks are untouched either way, and if
Atom can't be reached the last plan Warden read stays in force (the
`weekly_island_target` in `config/warden.yaml` is only the fallback behind that).

Next to it, Warden shows what today asks for — *today: 1/3*. That number is:

> whatever was still outstanding when today began, divided by the days the week has
> left (today included), rounded up.

Which means:

- **Change the weekly number and the daily one follows it.** 21 asks for 3 a day from a
  standing start on Monday; 28 asks for 4.
- **A missed day doesn't vanish** — it raises the days that follow. Nothing done by
  Thursday on a 21 week and the remaining four days ask for 6 each.
- **A week finished early asks for nothing more.** Once the target is met, today's
  requirement is 0 and the daily gate stops asking.
- **The bar doesn't move while he works.** It's measured from the start of the day, so
  finishing one island can't quietly lower the three he owes.

That figure is what "has Luke done his Atom learning today?" means — the
`atom.luke.daily_complete` signal every rule reads, and the reason line in Activity says
which number it was judged against. It's also published on its own as
`atom.luke.islands_due_today` if you want to name it in a rule.

**The island count isn't the only condition.** `daily_complete` also requires that no
parent-set work has been left unstarted, so it can read *not done* on a day the island target
was met. That outstanding count is published separately as
`atom.luke.assignments_outstanding`.

Saving an override — or clearing one — re-collects Atom straight away, so the new number
takes effect within seconds rather than at the next hourly poll. A rule can still define its own shape in
plain English ("Monday 1/7th complete, Tuesday 2/7ths…") — it reads the weekly total from
the same place and Warden's own split doesn't override it.

### Seeing exactly what the model was asked

Warden asks a model to do a handful of things: plan, judge or resolve a written rule part,
split a sentence into a rule, read the school messages for the Reminders page, and read the
school newsletter. Each of those is a
decision made in your house on a model's say-so, so each one is recorded in full.

Every call puts a line in **Activity** — `llm_call`, with what it was for (`judge:seed-3`,
`trigger:seed-3`, `outcome:seed-3`, `describe`, `reminders`), the model, the tokens in and out, and how long it took. The
**prompt ⤢** button on that line opens the exchange:

- **System prompt** — the instructions the model was given.
- **Sent** — the message itself: the rule text, the world state, the whole thing, exactly
  as it went out.
- **Received** — the reply, exactly as it came back (a "copy" button on each).

Failed calls are kept too — a timeout, a reply that was all thinking and no answer,
malformed JSON — with whatever did come back and the error that ended it. Those are the
ones worth reading. A retry after bad JSON is its own line, marked *(retry)*, rather than
hiding behind the answer that eventually worked.

The header has an **LLM calls** checkbox if you want them out of the way; it's on by
default. Warden keeps the most recent few hundred exchanges — an evaluation prompt is
tens of thousands of characters, so older ones are trimmed, and their activity lines stay
even after the transcript behind them has gone.

### ParentPay — nothing to configure

There is no ParentPay password. Weduc's Payments page mints a one-shot token and bounces you
into ParentPay, and Warden rides that same handoff on the Weduc credentials it already has. If
the Weduc session has expired it refreshes that first, so the whole chain self-heals.

That handoff is the one step that needs a browser — the token travels in the URL *fragment*,
which never reaches a server, so only the ParentPay page itself can exchange it. The session it
mints is then replayed headlessly. It caches in `data/parentpay_state.json`; delete that file
to force a fresh handoff.

It is **strictly read-only** — GETs only. The same API can book, cancel and pay; this code
never calls those endpoints. Booking is a link out to ParentPay, in the Reminders footer.

Clubs and payment items are polled at 07:00 and 18:00.

### Weduc — automatic

Weduc uses a username and password, so there's nothing to do by hand. Put
`WEDUC_USERNAME` / `WEDUC_PASSWORD` in `.env` and Warden captures its own session —
and silently re-captures whenever it expires.

If Weduc ever turns on two-factor for your account, this breaks by design: Warden will
report that it can't refresh unattended rather than guessing.

### The newsletter PDFs

The weekly newsletter is where the genuinely personal content lives — a class's sports
result, a "Merit Book" naming individual children — and it appears **nowhere else** in the
portal. Warden downloads it, reads it, and puts what it found into the rules' world state.

Reading it needs care, for two reasons found the hard way on a real newsletter:

- **Text extraction alone silently misses the good bits.** The sample's text layer gave
  17k characters and did contain "Swordfish" and "Canada" — but "Merit" and "bell"
  appeared *zero* times, because those sections are pictures. So every page is rendered
  to an image and sent alongside the text.
- **Vision models misread names off graphics.** On that same newsletter the model reported
  `"HETE-ROSE"` as Luke receiving a Purple Star Award, and filed his class's merit list —
  which he isn't on — as a personal mention. A false "he won an award" is worse than no
  data, especially if a rule acts on it.

So every claimed mention is **quote-verified in code**: an entry survives only if its own
quote actually contains the child's name. Rejected claims aren't binned silently — they go
to `unverified_child_mentions` so you can see what was proposed and why it was dropped.
`child_mentioned` is then recomputed from what survived.

See it with:

```powershell
curl.exe -s http://localhost:8080/api/sources/weduc/documents
```

You get `summary`, `about_child` (verified only), `about_class`, `key_dates`,
`actions_for_parents` and `whole_school`.

Reading needs `ANTHROPIC_API_KEY` — it uses images, which the `claude` CLI path can't do.
Without a key it's skipped with a note rather than failing the run. Digests are cached by
the portal's file id, so each newsletter is downloaded and read exactly **once** however
often Warden polls. (The hash inside Weduc's download URL looks content-addressed but
rotates with the session — keying on it re-fetched 28 MB and re-billed a read every time
the session changed.) Requirements: `pymupdf`.

### When the portal changes — recon mode

Forms, newsfeed, messages, profile, the school calendar and school meals are all collected on
every run, and newsletter PDFs are downloaded and read. If Weduc changes and an endpoint stops
answering, re-map it:

```powershell
.venv\Scripts\python.exe -m warden.adapters.weduc.login --recon
```

That writes `data/weduc_recon.json` — every API call the portal makes, with response
shapes. Note the portal is a Blazor app whose UI and API live on **different hosts**, and
asking the UI host for an API path returns the page shell with HTTP 200 — so "it returned
200" is never proof a session works.

---

## 5. Quick actions

The Dashboard's one-tap buttons come entirely from `quick_actions:` in
`config/warden.yaml` — add an entry, restart, and it's a button. No code.

```yaml
quick_actions:
  - id: streaming_on_2h
    label: "Streaming on (2h)"
    description: "Unblock YouTube, Netflix and Disney+ everywhere, then put it all back"
    icon: play                  # play stop zap film shield clock youtube music gamepad
    style: good                 # default | good | warn | danger
    revert_after_minutes: 120
    steps:
      - { service: youtube,    state: allowed }
      - { service: netflix,    state: allowed }
      - { service: disneyplus, state: allowed }
```

Each step is one of:

| Step | Means |
| --- | --- |
| `{ service: youtube, state: allowed }` | every group that has YouTube — i.e. "everywhere" |
| `{ service: youtube, groups: [tv], state: allowed }` | only the listed groups |
| `{ group: kids, state: blocked }` | that group's entire managed service list |

`revert_after_minutes` snapshots **just the switches the action touches** and puts them
back afterwards — so "Streaming on (2h)" restores `kids/youtube` to blocked while leaving
`tv/youtube` allowed, rather than stamping a blanket baseline over everything. The revert
is held in memory: if Warden restarts before it fires, it doesn't happen, which is the
safer failure (you notice, instead of a stale revert firing at random later).

`confirm: true` puts a confirmation dialog in front — worth it for clamps and resets.

Quick actions create the same **manual holds** as individual toggles: rules reacting to
data won't undo them, the next clock rule (8pm) resets them, and a timed
revert (`revert_after_minutes`) releases the hold itself when it restores things —
unless you've re-flipped that switch by hand since, in which case your newer choice
wins and the revert leaves it alone.

## 6. Cadence and cost

- **Picked parts cost nothing.** A clock trigger, a picked rule and a picked outcome all run
  in code.
- **Written parts cost one small call each, per firing** — and less than that in practice:
  a verdict is reused while its facts are unchanged (never past midnight), and a rule only
  fires when its own plan or a signal it watches says so. Unrelated data wakes nothing.
- The worked example (Luke's Atom rule) is idle during school, then hourly from 4pm to
  7pm, stopping early once he is on track — a handful of calls a day. Pennies a month.

One model per job: the trigger planner and outcome resolver use `WARDEN_LLM_MODEL` (haiku by
default) unless `WARDEN_PLAN_MODEL` / `WARDEN_RESOLVE_MODEL` say otherwise; the **judge** uses
`WARDEN_JUDGE_MODEL`, falling back to `WARDEN_EVAL_MODEL` (currently `claude-sonnet-5`),
because judging a week of scraped progress is the genuinely hard call.

## 7. AdGuard modes

`ADGUARD_MODE` in `.env`:

| Value | Behaviour |
| --- | --- |
| `auto` | Use the real AdGuard if **both** `ADGUARD_USER` and `ADGUARD_PASS` are set and `GET /control/status` succeeds; otherwise an in-memory fake. Default. |
| `live` | Insist on the real one. |
| `fake` | Never touch the network. Everything works; nothing is real. |

**If the About tab says `fake` when you expected `live`,** the usual cause is a wrong or
missing `ADGUARD_PASS` — or a blank `ADGUARD_USER`, which stops Warden trying at all. AdGuard
answers unauthenticated requests with HTTP 401, so Warden falls back rather than failing
loudly. Set `ADGUARD_MODE=live` if you would rather it failed loudly.

### What DNS blocking can and cannot do — the Plex case

Every switch here works by **DNS filtering**. That stops a device looking up a name. It
cannot stop a device that already knows an address — which matters when the server is on
your own network.

Plex is the worked example. AdGuard's `plex` service blocks four domains — `plex.tv`,
`plexapp.com`, `plex.bz` and `plex.direct`. Blocking it **does** stop sign-in, server
discovery through plex.tv, remote streaming and metadata. It does **not** stop a client
already signed in from playing off the local server (10.7.11.21): Plex clients find LAN
servers by GDM broadcast and connect straight to the IP, without ever asking DNS.

`plex.direct` looks like it should close that gap — those hostnames encode a private
address (`10-7-11-21.<hash>.plex.direct` → `10.7.11.21`) and are how clients reach a LAN
server over TLS. But on this network they don't resolve at all: the upstream resolver
(pfsense, 10.7.11.1) strips private addresses out of public answers as rebinding
protection. Verified — 1.1.1.1 returns `10.7.11.21` for that name, AdGuard returns
nothing. So blocking `plex.direct` changes nothing locally; clients already fall back to
the raw IP.

**To actually stop local Plex you have to stop Plex.** Warden ships that lever — see below.
The alternative enforcement point is pfsense: a firewall rule from the kids' devices to
`10.7.11.21` on `tcp/32400`, plus `udp/32410-32414` to stop discovery. Warden doesn't drive
pfsense today.

The same reasoning applies to anything else self-hosted. DNS filtering is the right tool
for the open internet and the wrong tool for your own LAN.

### Stopping the service itself — the NAS lever

Above the switches on the Dashboard — just under the quick-action buttons — there is a
**Whole-house services** bar. It reaches the NAS over SSH and starts or stops the real Plex process — the one thing that does close the
gap above.

It is deliberately kept apart from the per-group toggles, because **it applies to everyone**:
a stopped Plex is stopped for the whole house and anything mid-stream ends. So it asks for
confirmation, and it takes a ✋ manual hold like any other switch.

Rules can name it too — a rule's outcome can pick *start/stop Plex server*, or say it in
words ("start the Plex server"). The built-in parser can't produce one; pick it or use a backend.

It needs `QNAP_SSH_USER` / `QNAP_SSH_PASS` in `.env`. Without them the card shows `?` for
state rather than failing. If the start/stop commands are wrong for your NAS — Container
Station rather than a QPKG, say — there's no UI for it, so ask over the API:

```powershell
curl.exe -s http://localhost:8080/api/hosts/qnap/discover
```

That reports what's actually installed and how to address it, and you edit
`managed_services:` in `config/warden.yaml` to match.

### Xbox — cloud gaming, no console

The **Xbox** switch uses AdGuard's `xboxlive` service, which covers `xboxlive.com`,
`xboxservices.com`, `gamepass.com` and friends. Xbox Cloud Gaming streams from
`xgpuweb.gssv-play-prod.xboxlive.com` / `xhome.gssv-play-prod.xboxlive.com` — subdomains
of `xboxlive.com`, and the rule is `||xboxlive.com^`, which matches subdomains. So
blocking it does stop play.

**One gap:** `www.xbox.com` is *not* in AdGuard's list, so the launcher page still loads
— it simply can't start a game. If you want the page gone too, add a custom rule under
AdGuard → Filters → Custom filtering rules, scoped to the kids' tag:

```text
||xbox.com^$ctag=user_child
```

That is static, not tied to the Warden switch — it stays on until you remove it.

Unlike Plex there's no local-server problem here: cloud gaming is entirely remote, so DNS
filtering is exactly the right tool and nothing bypasses it by IP.

---

## 7b. Who can look, and who can change

Warden has two tiers, and the split is deliberate.

**Anyone on the network can look.** Every tab — the switches, the devices, the rules, the
Reminders page, the whole Activity feed — is readable without signing in. A kid who wants
to know when YouTube comes back can find out without asking, and the Activity feed only
works as accountability if the people it holds to account can read it.

**Changing anything needs an account.** Set them in `.env` (§8):

```bash
WARDEN_USERS=cliff:one-long-password,claire:her-own-one
WARDEN_SECRET=some-random-string
```

Then restart. One entry per person, `user:password`, comma-separated; the **first** colon
splits, so a password may contain colons but not commas. Names are case-insensitive.

**Without a sign-in** the page tells you so — a band across the top, every switch and button
greyed out, and a **Sign in** button in the top bar. Nothing is hidden; nothing works.

**Signed in** the top bar shows your name, everything comes back to life, and every change
you make is logged as `user:<you>` — so "who unblocked Netflix at 9pm" has a real answer,
not a device name somebody typed. Signing in is itself a line in the feed. The session
cookie lasts about ten years: **once per device**, then never again.

Things that stay shut to a signed-out viewer, beyond the controls: the **prompt ⤢**
transcripts in Activity (they quote the school messages verbatim), the SSH probe behind
the Whole-house services card, and the **Attempts** tab — what every device has been looking
up, and which ones get round the blocks, is a parent's business. A kid account can't read
those either. The feed still shows *that* a model was called.

A few practical notes:

- **Nothing to set up is a valid choice.** With no accounts at all, Warden runs exactly as
  it always has — everyone can change everything — and the About tab says so in amber.
- **Repeated wrong passwords get slower.** Nothing for the first few, then a doubling wait
  up to 8 seconds. A person won't notice; a script working through a word list will.
- **Pin `WARDEN_SECRET`.** Left unset, the cookie key is derived from every password, so
  changing one signs everyone out. Pinned to a random string, changing one person's password
  signs out only that person.
- **To go back to all-or-nothing**, set `WARDEN_PUBLIC_VIEW=0` — then even looking needs a
  sign-in.
- **The reason gate still applies** on top of the login (§10). Being signed in is not a
  licence to turn the whole house's filtering off without saying why; it just means the log
  knows who did.

---

## 8. Settings reference (`.env`)

| Key | Notes |
| --- | --- |
| `ADGUARD_URL` / `_USER` / `_PASS` | The AdGuard admin API. |
| `ADGUARD_MODE` | `auto` \| `live` \| `fake` — see §7. |
| `WARDEN_LLM` | `api` (uses `ANTHROPIC_API_KEY`, billed) \| `cli` (reuses your Claude Code login, free) \| `auto` \| `off`. |
| `ANTHROPIC_API_KEY` | Needed for `api`. |
| `WARDEN_LLM_MODEL` | Defaults to `claude-haiku-4-5-20251001` — cheap and fast. |
| `WARDEN_EVAL_MODEL` | Model for judging a written rule (currently `claude-sonnet-5`); blank = use `WARDEN_LLM_MODEL`. |
| `WARDEN_PLAN_MODEL` / `WARDEN_JUDGE_MODEL` / `WARDEN_RESOLVE_MODEL` | Per-part overrides for trigger / rule / outcome. Blank = the defaults above. |
| `WARDEN_COLLECT_WAIT_SEC` | How long a rule's look waits for a running or overdue source collection before deciding without it. Default 180 — **per source**. |
| `WARDEN_USERS` | The accounts allowed to **change** things: `cliff:pw1,claire:pw2`. The first colon splits (a password may contain colons, not commas). Empty = nobody signs in and everyone can change everything. |
| `WARDEN_PASSWORD` | The older single account; still works, and adds one more. Empty = not used. |
| `WARDEN_USERNAME` | The name for that one. Defaults to `admin`. |
| `WARDEN_PUBLIC_VIEW` | `1` (default) = anyone may see the status, only an account may change it. `0` = the old wall — a sign-in needed even to look. |
| `WARDEN_SECRET` | Pins the cookie-signing key. Unset, it's derived from every password — so changing any one of them signs *everyone* out. Pinned, changing one password signs out only that person. |
| `WEDUC_USERNAME` / `WEDUC_PASSWORD` | Weduc sign-in. Atom and ParentPay need no credentials here (§4). |
| `QNAP_SSH_USER` / `QNAP_SSH_PASS` | SSH login for the whole-house services in §7. Unset = the card shows `?`. |
| `PFSENSE_SSH_USER` / `PFSENSE_SSH_PASS` | Read-only pfSense shell account for the DHCP leases (§2e). Unset = devices aren't followed by MAC, only warned about. |
| `WARDEN_CLAUDE_CLI` | Name of the `claude` binary for `WARDEN_LLM=cli`. Default `claude`. |
| `WARDEN_HOST` / `WARDEN_PORT` / `WARDEN_DB` | Bind address, port and SQLite path. The container forces the DB to `/app/data/warden.db`. |
| `WARDEN_TZ` | Schedules and "today" are interpreted in this zone. |

`WARDEN_LLM=auto` prefers the API key whenever one is present — so if you want the free
CLI path locally, set `cli` explicitly rather than relying on `auto`.

With `WARDEN_LLM=off` (or no backend available) a **written** part can't be decided: its rule
answers *undecided* and nothing changes, and the Rules tab says so in a banner. Picked rules
carry on.

---

## 9. Troubleshooting

| Symptom | Cause / fix |
| --- | --- |
| About says `fake`, expected `live` | Wrong `ADGUARD_PASS` (§7). |
| Sources shows "no saved Atom session" | Run the Atom login (§4). |
| Atom says "session expired — re-run atom login" | Google session lapsed; re-run the login. |
| A Weduc run fails: *"no live session; refusing to pass fixtures off as real"* | The session expired and couldn't be re-captured. Check `WEDUC_USERNAME`/`WEDUC_PASSWORD`, or run the login helper by hand if the portal is asking for a 2FA code. The last good data stays in place; it never substitutes fixtures for a failed live run. |
| Rules reading a source all say *refused* | That source's data isn't live, so Warden won't judge on it (§3). Fix the source; the red banner on Sources names it. |
| The Whole-house services card shows `?` | `QNAP_SSH_USER`/`QNAP_SSH_PASS` unset, or the NAS is unreachable (§7). |
| A rule never fires | Press **Test trigger**: is a next look planned? Is a backend configured for written parts? |
| A rule fires but does nothing | Its outcome resolved to switches already in place (`noop`), or it answered *undecided*. The card and Activity say which. |
| Rule does the wrong thing | Test each box on its own to find the part that's wrong, and fix that box. |
| Something changed and you don't know why | **Activity** tab — every action is logged with its cause and reasoning. |
| Attempts says *AdGuard isn't saving its own log* | The AdGuard machine can't write its query log — almost always a full disk (it was, in Sep 2026, at 4 GB). Warden's own counts are unaffected while it keeps polling, but AdGuard is dropping rows each time its buffer fills, and if it can't write its log it probably can't save its settings either — a change made through its API then lasts only until AdGuard restarts. Free space, then restart AdGuard Home. |
| Attempts shows *Missed about N min* | Rows left AdGuard's buffer before Warden read them — the disk problem above, or Warden was down. Nothing to fix in Warden. |
| Attempts says *ignored-domains list is switched off* | In AdGuard → Settings → General → Logs configuration, tick the box next to the list. Saving the list doesn't turn it on. |
| Attempts says *AdGuard isn't connected* | Warden is on the fake backend (§7); there's no log to read. |
| A device you know is in use shows under *silent all day* | It isn't asking AdGuard — its own DNS server, DoH, or an IPv6 DNS server pfSense handed out. See §2c, *Closing the side doors*. |

Server logs: `data\warden.log` if you started it with `run-warden.cmd` or a Scheduled Task;
`data\server.log` and `data\server.err` if you used the `Start-Process` form in §1;
`docker compose logs -f warden` in a container.

---

## 10. Turning ALL protection off (the reason gate)

The Network-protection toggle on the Dashboard is the nuclear switch: off means AdGuard
filters **nothing**, for **everyone** — ads, tracking, safe search and every kids' block,
all at once. It stays available, because filtering occasionally breaks something real
("my work VPN isn't connecting"), but it is deliberately not casual:

- **Turning it off asks for a reason and a name — both required.** Both are recorded in
  the activity log; the reason is refused if it's missing, too short (under 8
  characters), or reads like a streaming unblock ("the kids want Netflix", "twitch isn't
  loading") — per-service switches exist for exactly that, the refusal names the word
  that tripped it, and **refused attempts are logged too**, so probing the gate is
  visible. The name is remembered per browser, so each device only asks once.
- **The log entry is loud.** `DISABLED by Claire's iPhone — reason: "…"` gets a red
  stripe in the Activity feed, and the lockout screen every housemate sees while
  protection is off names who turned it off, why, and when.
- **Warden stays locked until protection is back on.** Re-enabling needs no reason.

Without accounts this is accountability, not access control — anyone in the house can
type a reason and switch it off. **Set `WARDEN_USERS` (§8) and it becomes both**: the
switch needs a sign-in as well as a reason, the log names the account rather than a
typed-in device name, and the lockout screen the rest of the house sees says which
person did it. Signed in, Warden stops asking for a device name — the account is the
answer. Everyone can still *see* the dashboard; that part is deliberate.

---

## 11. Two safety notes

**`scripts/smoke.py` mutates whatever it points at.** Its last step sets
`kids/youtube = allowed` and never restores it. It runs the Atom source against fixtures
(`live=false`), but a fixture run still pushes signals onto the live bus, which can wake
rules watching those signals. Run it only against a
throwaway fake-mode instance. In the terminal that runs the server:

```powershell
$env:ADGUARD_MODE="fake"; $env:WARDEN_PORT="8099"; $env:WARDEN_DB="data/smoke.db"
.venv\Scripts\python.exe -m warden
```

Then in another:

```powershell
.venv\Scripts\python.exe scripts\smoke.py http://127.0.0.1:8099
```

`scripts/test_wake_semantics.py` and `scripts/test_access_control.py` are the safe ones —
they run offline and touch nothing. The first guards the rule wake-up rules described in §3;
the second guards the view/control split in §7b, checking every mutating route is shut to a
signed-out visitor and every status read is open.

**These are real controls on real devices.** A rule that blocks at 8pm but has no
counterpart to unblock will stay blocked. Dry-run first, and check Activity after.

---

## 12. Scope

Everything here controls **your own network and your own kids' devices**. The scrapers
read **your own accounts**, read-only, at a polite volume — they never submit, book or pay
anything. Credentials live only in `.env`, which is git-ignored. Rotate `ADGUARD_PASS` if it
has ever been pasted somewhere it shouldn't be.

**What it can't reach.** DNS filtering stops a lookup, not a device that already knows where
to go — hence the NAS lever in §7 for Plex. The same gap is wide open on the Amazon Fire
tablets: a film already downloaded, a Kids+ book already on the device, an installed game, or
a tablet on a mobile hotspot are all outside everything described here. There is a recon tool for it
(`python -m warden.adapters.amazon.login` to sign in once, `--watch` to record what the
dashboard calls, `--check` to re-test a saved session) and **no adapter** — no Amazon tab, no
signals, nothing wired up. Don't go looking for one.
