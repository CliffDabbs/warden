#!/usr/bin/env python3
"""The scanned handwriting page: what counts, the folder watcher, a parent's say, the API.

No server, no network, no LLM — the vision reader is replaced by a scripted one.

    python scripts/test_handwriting.py

## What is actually being guarded

* **The date rule is code, not the model.** `assess` is given what the model READ and
  decides: today's date, day first, the year optional, on the first line or two.
* **Doing it counts, neatness doesn't.** Unreadable words still count toward
  `min_words`; legibility is recorded and never changes a status.
* **When Warden can't decide, it doesn't count.** No key or a failed read leaves the
  page waiting for a parent — never quietly accepted.
* **A backlog is not today's work.** Files already in a folder the first time Warden
  watches it are skipped, not read and not counted.
* **Parents only** for the pages and transcripts; Luke's strip carries neither.
* **The numbers are a gate now**: `practice.luke.numbers_done_today`, and the retired
  earn-an-hour signals are dropped from the bus.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import sys
import tempfile
import types
from datetime import date, datetime, timedelta
from pathlib import Path

with contextlib.suppress(Exception):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
TMP = Path(tempfile.mkdtemp(prefix="warden-handwriting-"))

# Set BEFORE importing warden.main — build_app() runs at import. The real .env points
# WARDEN_DB at the live container's database; opening that from the host corrupts it.
os.environ.update({
    "WARDEN_DB": str(TMP / "app.db"),
    "ADGUARD_MODE": "fake", "ADGUARD_USER": "", "ADGUARD_PASS": "",
    "WARDEN_LLM": "off", "ANTHROPIC_API_KEY": "",
    "WARDEN_USERS": "cliff:cliff-pw", "WARDEN_KIDS": "luke:luke-pw",
    "WARDEN_USERNAME": "admin", "WARDEN_PASSWORD": "",
    "WARDEN_SECRET": "test-secret-pinned", "WARDEN_PUBLIC_VIEW": "1",
    "WARDEN_TZ": "Europe/London",
})

from warden import handwriting as hw                                   # noqa: E402
from warden.config import Settings                                     # noqa: E402
from warden.db import DB                                               # noqa: E402
from warden.models import (HandwritingConfig, HandwritingTaskConfig,   # noqa: E402
                           PracticeConfig, Signal, SignalType, SubjectConfig, WardenConfig)
from warden.signals.bus import SignalBus                                # noqa: E402

PASS, FAIL = [], []


def check(name, got, want):
    if got == want:
        PASS.append(name)
        print(f"  PASS  {name}")
    else:
        FAIL.append(name)
        print(f"  FAIL  {name}\n          got  {got!r}\n          want {want!r}")


def check_true(name, got):
    check(name, bool(got), True)


DAY = date(2026, 10, 17)                      # a Saturday
CFG = HandwritingConfig(min_words=20)
BODY = " ".join(["I", "went", "to", "the", "park", "with", "my", "dad", "and", "we",
                 "played", "football", "then", "we", "had", "chips", "for", "tea",
                 "and", "it", "was", "fun"])                        # 22 words


def reading(day=17, month=10, year=2026, line=1, text="Saturday 17th October 2026",
            body=BODY, handwritten=True, weekday="Saturday", date_=True):
    return {"handwritten": handwritten,
            "date": ({"text": text, "day": day, "month": month, "year": year,
                      "weekday": weekday, "line": line} if date_ else None),
            "lines": 6, "body": body, "notes": ""}


# ── 1. what counts ───────────────────────────────────────────────────────────
def test_assess():
    print("-- assess: the date rule, the amount, repeats ----------------------")
    a = hw.assess(reading(), DAY, CFG)
    check("today's date on line 1, 22 words → counts", a.status, hw.ACCEPTED)
    check("…every word read → legibility 1.0", a.legibility, 1.0)
    check("…word count", a.words, 22)
    check("no year written → still counts",
          hw.assess(reading(year=None, text="17th October"), DAY, CFG).status, hw.ACCEPTED)
    check("two-digit year 26 → counts",
          hw.assess(reading(year=26, text="17/10/26"), DAY, CFG).status, hw.ACCEPTED)
    check("month and day as words/ordinals → counts",
          hw.assess(reading(day="17th", month="October"), DAY, CFG).status, hw.ACCEPTED)
    check("month abbreviated → counts",
          hw.assess(reading(month="Oct."), DAY, CFG).status, hw.ACCEPTED)
    w = hw.assess(reading(day=16, text="Friday 16th October"), DAY, CFG)
    check("yesterday's date → date_wrong", w.status, hw.DATE_WRONG)
    check_true("…and says what today is", "today is Saturday 17 October" in w.problem)
    check_true("…quoting what he wrote", "Friday 16th October" in w.problem)
    check("right day, wrong year → date_wrong",
          hw.assess(reading(year=2025), DAY, CFG).status, hw.DATE_WRONG)
    jan = hw.assess(reading(day=4, month=1, year=26, text="4/1/26", weekday=None),
                    date(2027, 1, 4), CFG)
    check("January: last year's year → date_wrong", jan.status, hw.DATE_WRONG)
    check_true("…and the message names the year he needs",
               "today is Monday 4 January 2027" in jan.problem)
    check_true("a wrong DAY doesn't drag the year into the message",
               "2026" not in hw.assess(reading(day=16, text="16/10"), DAY, CFG).problem)
    check("day and month swapped (10/17) → date_wrong",
          hw.assess(reading(day=10, month=17), DAY, CFG).status, hw.DATE_WRONG)
    check("no date at all → date_missing",
          hw.assess(reading(date_=False), DAY, CFG).status, hw.DATE_MISSING)
    check("date with no day → date_missing",
          hw.assess(reading(day=None), DAY, CFG).status, hw.DATE_MISSING)
    check("date on line 2 → still at the top",
          hw.assess(reading(line=2), DAY, CFG).status, hw.ACCEPTED)
    check("date on line 5 → date_not_at_top",
          hw.assess(reading(line=5), DAY, CFG).status, hw.DATE_NOT_AT_TOP)
    check("date_within_lines is config",
          hw.assess(reading(line=3), DAY, CFG.model_copy(update={"date_within_lines": 3})).status,
          hw.ACCEPTED)
    check("not handwriting → not_handwriting (before the date is even looked at)",
          hw.assess(reading(handwritten=False, date_=False), DAY, CFG).status,
          hw.NOT_HANDWRITING)
    short = hw.assess(reading(body="I like dogs they are fun"), DAY, CFG)
    check("6 words under the date → too_little", short.status, hw.TOO_LITTLE)
    check_true("…and says how many are needed", "at least 20" in short.problem)
    check("only the date, nothing under it → too_little",
          hw.assess(reading(body=""), DAY, CFG).status, hw.TOO_LITTLE)
    messy = " ".join("[?]" if i % 2 else w
                     for i, w in enumerate((BODY + " " + BODY).split()[:24]))
    m = hw.assess(reading(body=messy), DAY, CFG)
    check("half the words unreadable → STILL counts (doing it counts)", m.status, hw.ACCEPTED)
    check("…legibility 0.5, recorded", m.legibility, 0.5)
    check("min_words 0 → a dated page with nothing else counts",
          hw.assess(reading(body=""), DAY, CFG.model_copy(update={"min_words": 0})).status,
          hw.ACCEPTED)
    wd = hw.assess(reading(weekday="Friday"), DAY, CFG)
    check("wrong weekday with the right date → counts", wd.status, hw.ACCEPTED)
    check_true("…with a note for a parent", "Friday" in wd.detail)

    earlier = [{"id": 7, "day": "2026-10-15", "reading": {"body": BODY}}]
    r = hw.assess(reading(), DAY, CFG, earlier)
    check("same writing as Thursday's page → repeat", r.status, hw.REPEAT)
    check_true("…naming the day", "Thursday 15 October" in r.problem)
    other = [{"id": 8, "day": "2026-10-15",
              "reading": {"body": "My cat is called Biscuit and she sleeps on my bed "
                                  "every night and purrs very loudly at me"}}]
    check("different writing on an earlier day → counts",
          hw.assess(reading(), DAY, CFG, other).status, hw.ACCEPTED)

    luke29 = " ".join(["Luke"] * 29)
    same = hw.assess(reading(body=luke29), DAY, CFG)
    check("free mode: his name 29 times under the date → same_words (the real first page)",
          same.status, hw.SAME_WORDS)
    check_true("…telling him to write sentences", "sentences" in same.problem)


PASSAGE = ("Our class went to the library on Monday. I found a book about a famous "
           "explorer who sailed to a strange island and built a hut from 25 palm leaves.")
COPY = CFG.model_copy(update={"task": HandwritingTaskConfig(kind="copy", passages=[PASSAGE])})


def test_copy():
    print("-- copy mode: the page must BE the passage --------------------------")
    a = hw.assess(reading(body=PASSAGE), DAY, COPY, passage=PASSAGE)
    check("the passage, copied → counts", a.status, hw.ACCEPTED)
    check("…all of it read back → legibility 1.0", a.legibility, 1.0)
    messy = ("Our clas went to the [?] on Monday. I found a bok about a [?] explorer who "
             "sailed to a strange [?] and bilt a hut from 25 palm leaves.")
    m = hw.assess(reading(body=messy), DAY, COPY, passage=PASSAGE)
    check("misspelt, with words Warden couldn't read → STILL counts", m.status, hw.ACCEPTED)
    check_true("…legibility recorded below 1", m.legibility < 1)
    half = "Our class went to the library on Monday. I found a book"
    check("half the passage → too_little",
          hw.assess(reading(body=half), DAY, COPY, passage=PASSAGE).status, hw.TOO_LITTLE)
    name = hw.assess(reading(body=" ".join(["Luke"] * 29)), DAY, COPY, passage=PASSAGE)
    check("his name 29 times → not_passage", name.status, hw.NOT_PASSAGE)
    check_true("…telling him to copy the passage", "passage" in name.problem)
    other = ("My cat is called Biscuit and she sleeps on my bed every night and purrs "
             "very loudly at me when I stroke her soft ginger fur in the morning")
    check("a different piece of writing of the right length → not_passage",
          hw.assess(reading(body=other), DAY, COPY, passage=PASSAGE).status, hw.NOT_PASSAGE)
    check("the date rule still comes first in copy mode",
          hw.assess(reading(body=PASSAGE, line=6), DAY, COPY, passage=PASSAGE).status,
          hw.DATE_NOT_AT_TOP)
    earlier = [{"id": 7, "day": "2026-10-15", "reading": {"body": PASSAGE}}]
    check("the same passage on two days is not a repeat",
          hw.assess(reading(body=PASSAGE), DAY, COPY, earlier, passage=PASSAGE).status,
          hw.ACCEPTED)
    check("copy mode with no passage set falls back to the free-mode rules",
          hw.assess(reading(), DAY, COPY, passage="").status, hw.ACCEPTED)

    f = TMP / "passages.txt"
    f.write_text("# a comment\n# another\n\nFirst passage,\nover two lines.\n\n\n"
                 "Second   passage.\n# trailing comment\n", encoding="utf-8")
    got = hw.load_passages(HandwritingTaskConfig(kind="copy", passages=["Inline one."],
                                                 passages_file=str(f)))
    check("passages: inline first, then each paragraph of the file, comments dropped",
          got, ["Inline one.", "First passage, over two lines.", "Second passage."])
    check("a missing passages file is no passages, not a crash",
          hw.load_passages(HandwritingTaskConfig(passages_file=str(TMP / "nope.txt"))), [])
    real = hw.load_passages(HandwritingTaskConfig(kind="copy", passages_file="passages.txt"))
    check_true(f"the shipped config/passages.txt loads ({len(real)} passages)", len(real) >= 20)
    check_true("…each one about 3-7 lines of his writing (20-60 words)",
               all(20 <= len(x.split()) <= 60 for x in real))


def test_parse():
    print("-- parse_reading: what comes back from the model -------------------")
    check("JSON with prose around it",
          hw.parse_reading('Here you go:\n{"handwritten": true, "body": "x"}\nThanks')["body"], "x")
    check("JSON with the prompt's // comments echoed back",
          hw.parse_reading('{"handwritten": true, // yes\n "body": "x"\n}')["handwritten"], True)
    try:
        hw.parse_reading("I could not read that")
        check("no JSON → raises", False, True)
    except ValueError:
        check("no JSON → raises", True, True)


# ── 2. the watcher ───────────────────────────────────────────────────────────
class FakeReader:
    def __init__(self, svc):
        self.svc, self.calls, self.fail, self.up, self.next = svc, 0, False, True, None

    def model(self):
        return "fake"

    def available(self):
        return (True, "") if self.up else (False, "no ANTHROPIC_API_KEY")

    async def read(self, jpeg):
        self.calls += 1
        if self.fail:
            raise RuntimeError("overloaded")
        if self.next is not None:
            return self.next, "llm:1"
        t = self.svc.today()
        return reading(day=t.day, month=t.month, year=t.year, weekday=None,
                       text=t.strftime("%d/%m/%Y")), "llm:1"


def make_service(tag: str, **cfg):
    inbox = TMP / f"inbox-{tag}"
    inbox.mkdir()
    settings = Settings(db_path=str(TMP / f"{tag}.db"), tz="Europe/London",
                        anthropic_api_key="test")
    config = WardenConfig(subjects=[SubjectConfig(id="luke", name="Luke")],
                          handwriting=HandwritingConfig(**{"inbox": str(inbox),
                                                           "settle_seconds": 0, **cfg}))
    db = DB(settings.db_path)
    audits: list[tuple] = []

    async def audit(actor, action, target="", detail="", ok=True, ref=""):
        audits.append((actor, action, target, detail, ok))

    async def nothing(*a, **k):
        return 0

    ctx = types.SimpleNamespace(settings=settings, config=config, db=db, bus=SignalBus(db),
                                audit=audit, emit_signal_update=nothing, record_llm=nothing)
    svc = hw.HandwritingService(ctx, env={})
    svc.reader = FakeReader(svc)
    return svc, inbox, ctx, audits


def scan_pdf(text="page", pages=1) -> bytes:
    import fitz
    doc = fitz.open()
    for i in range(pages):
        doc.new_page(width=595, height=842).insert_text((72, 72), f"{text} {i}", fontsize=24)
    out = doc.tobytes()
    doc.close()
    return out


def sig(ctx, key):
    s = ctx.bus.get(key)
    return None if s is None else s.value


async def test_watcher():
    print("-- the watcher: folder → page → signal -----------------------------")
    svc, inbox, ctx, audits = make_service("watch")
    (inbox / "old-scan.pdf").write_bytes(scan_pdf("old"))
    await svc.publish()
    check("nothing scanned → page_done_today false",
          sig(ctx, "handwriting.luke.page_done_today"), False)
    check("…and the problem says so", sig(ctx, "handwriting.luke.page_problem"), hw.NO_PAGE)
    check("…legibility is null, not 0", sig(ctx, "handwriting.luke.legibility_today"), None)

    new = await svc.poll()
    check("first look at a new folder reads nothing", new, [])
    check("…the reader was not called for the backlog", svc.reader.calls, 0)
    old = inbox / "old-scan.pdf"
    check("…the old file is recorded as seen (skipped)",
          ctx.db.handwriting_known("old-scan.pdf", old.stat().st_size, int(old.stat().st_mtime)),
          True)
    check("…and kept out of the page list", ctx.db.handwriting_recent("luke", "2000-01-01"), [])
    check("…and does not count", sig(ctx, "handwriting.luke.page_done_today"), False)

    for junk in ("@Recycle", "@Recently-Snapshot", "#recycle"):
        (inbox / junk).mkdir()
        (inbox / junk / "deleted-scan.pdf").write_bytes(scan_pdf(junk))
    (inbox / "notes.txt").write_text("not a scan")
    (inbox / "~lock.pdf").write_bytes(b"x")
    (inbox / "sub").mkdir()
    (inbox / "sub" / "Scan_0001.pdf").write_bytes(scan_pdf("today", pages=2))
    new = await svc.poll()
    check("a new scan in a subfolder is read", len(new), 1)
    page = ctx.db.handwriting_page(new[0])
    check("…counts", page["status"], hw.ACCEPTED)
    check("…filed under today (when Warden saw it)", page["day"], svc.today().isoformat())
    check("…its file is recorded by relative path", page["file"], "sub/Scan_0001.pdf")
    check("…a two-page scan is noted as two pages (only the first is read)", page["pages"], 2)
    check_true("…its image is stored for the parent view", svc.image_path(new[0]).exists())
    check("page_done_today flips true", sig(ctx, "handwriting.luke.page_done_today"), True)
    check("pages_today = 1 (the skipped backlog isn't today's)",
          sig(ctx, "handwriting.luke.pages_today"), 1)
    check("legibility_today published", sig(ctx, "handwriting.luke.legibility_today"), 1.0)
    check("problem cleared", sig(ctx, "handwriting.luke.page_problem"), "")
    check_true("an audit line says it counted",
               any(a[1] == "handwriting.page" and a[4] and "counted" in a[3] for a in audits))
    check(".txt and ~lock files are never read", svc.reader.calls, 1)
    check("…nor anything in the NAS's @Recycle / @Recently-Snapshot / #recycle",
          [f.name for f in hw.LocalInbox(str(inbox)).list() if "ecycle" in f.name
           or "Snapshot" in f.name], [])

    again = await svc.poll()
    check("the same file is not read twice", (again, svc.reader.calls), ([], 1))

    (inbox / "copy-of-scan.pdf").write_bytes((inbox / "sub" / "Scan_0001.pdf").read_bytes())
    await svc.poll()
    check("the same bytes under another name → duplicate, not read", svc.reader.calls, 1)
    check("…duplicates don't add to pages_today", sig(ctx, "handwriting.luke.pages_today"), 1)

    (inbox / "broken.pdf").write_bytes(b"%PDF-1.4 this is not really a pdf")
    pid = (await svc.poll())[0]
    check("a file that won't open → unreadable_file",
          ctx.db.handwriting_page(pid)["status"], hw.UNREADABLE_FILE)
    check("…and today's page still counts", sig(ctx, "handwriting.luke.page_done_today"), True)

    # the next day: yesterday's page stops counting
    real_today = svc.today
    svc.today = lambda: real_today() + timedelta(days=1)
    await svc.publish()
    check("next day: page_done_today false again",
          sig(ctx, "handwriting.luke.page_done_today"), False)
    svc.today = real_today


async def test_settle():
    print("-- settle: a file still being written is not read yet --------------")
    svc, inbox, ctx, _ = make_service("settle", settle_seconds=20)
    await svc.poll()                                   # adopt the (empty) folder
    clock = [1000.0]
    real = hw.time.monotonic
    hw.time.monotonic = lambda: clock[0]
    try:
        f = inbox / "scan.pdf"
        f.write_bytes(scan_pdf("half"))
        check("seen once → not yet", await svc.poll(), [])
        clock[0] += 10
        check("10s unchanged → not yet", await svc.poll(), [])
        f.write_bytes(scan_pdf("half and then the rest of the page"))
        clock[0] += 15
        check("it grew → the clock starts again", await svc.poll(), [])
        clock[0] += 21
        check("21s unchanged → read", len(await svc.poll()), 1)
    finally:
        hw.time.monotonic = real


async def test_no_reader_and_parents():
    print("-- can't decide → a parent decides ---------------------------------")
    svc, inbox, ctx, audits = make_service("review")
    await svc.poll()
    svc.reader.up = False
    (inbox / "scan.pdf").write_bytes(scan_pdf("a"))
    pid = (await svc.poll())[0]
    p = ctx.db.handwriting_page(pid)
    check("no API key → needs_review", p["status"], hw.NEEDS_REVIEW)
    check("…tells Luke it's waiting for a grown-up", p["problem"], hw.WAITING)
    check("…and it does NOT count", sig(ctx, "handwriting.luke.page_done_today"), False)
    check("…the reader was never called", svc.reader.calls, 0)

    await svc.decide(pid, True, "user:cliff")
    check("a parent accepts → counts", sig(ctx, "handwriting.luke.page_done_today"), True)
    check("…recorded as theirs", ctx.db.handwriting_page(pid)["decided_by"], "user:cliff")
    check_true("…in the feed under their name",
               any(a[0] == "user:cliff" and "accepted by cliff" in a[3] for a in audits))
    await svc.decide(pid, False, "user:cliff", "that's Asta's writing")
    check("a parent rejects → doesn't count", sig(ctx, "handwriting.luke.page_done_today"),
          False)
    check("…with their reason as the problem", sig(ctx, "handwriting.luke.page_problem"),
          "that's Asta's writing")

    svc.reader.up = True
    svc.reader.fail = True
    (inbox / "scan2.pdf").write_bytes(scan_pdf("b"))
    pid2 = (await svc.poll())[0]
    p2 = ctx.db.handwriting_page(pid2)
    check("a failed read → needs_review, never accepted", p2["status"], hw.NEEDS_REVIEW)
    check("…counts the attempt", p2["reads"], 1)
    await svc.poll()
    check("…not retried straight away", svc.reader.calls, 1)
    ctx.db.update_handwriting_page(pid2, decided_at="2000-01-01T00:00:00+00:00")
    svc.reader.fail = False
    await svc.poll()
    check("…retried once RETRY_AFTER has passed, and now counts",
          ctx.db.handwriting_page(pid2)["status"], hw.ACCEPTED)
    check("…and the retry's verdict reaches the gate signal straight away",
          sig(ctx, "handwriting.luke.up_to_date"), True)
    check("…with no problem left showing", sig(ctx, "handwriting.luke.page_problem"), "")

    svc.reader.next = reading(day=1, month=1, year=2020, text="1/1/20")
    page = await svc.reread(pid2)
    check("read again (a parent's button) re-decides", page["status"], hw.DATE_WRONG)
    check("…and the signal follows", sig(ctx, "handwriting.luke.page_done_today"), False)


def test_date_only():
    print("-- writing_decides off: the date is the gate, the writing is info --")
    free = CFG.model_copy(update={"writing_decides": False})
    copy = COPY.model_copy(update={"writing_decides": False})
    luke29 = " ".join(["Luke"] * 29)

    a = hw.assess(reading(body=luke29), DAY, free)
    check("free: his name 29 times with today's date at the top → COUNTS", a.status, hw.ACCEPTED)
    check_true("…with a note for parents that the writing wasn't checked",
               a.detail.startswith("writing not checked for now"))
    check_true("…saying what the check would have found", "same word over and over" in a.detail)
    check("…and nothing for Luke to fix", a.problem, "")

    c = hw.assess(reading(body=luke29), DAY, copy, passage=PASSAGE)
    check("copy: his name 29 times instead of the passage → COUNTS", c.status, hw.ACCEPTED)
    check("…noting that none of it was the passage (29 words is enough words, just not these)",
          c.detail, "writing not checked for now — 0% of the passage recognised")
    short = hw.assess(reading(body="Our class went to the library"), DAY, copy, passage=PASSAGE)
    check("copy: a few words of the passage → counts, noting both shortfalls",
          (short.status, short.detail),
          (hw.ACCEPTED, "writing not checked for now — 6 words written, the passage has 30; "
                        "20% of the passage recognised"))
    check("…legibility (passage read back) still recorded, for info", c.legibility, 0.0)

    good = hw.assess(reading(body=PASSAGE), DAY, copy, passage=PASSAGE)
    check("copy: the passage properly copied → counts, nothing to note",
          (good.status, good.detail, good.legibility), (hw.ACCEPTED, "", 1.0))
    blank = hw.assess(reading(body=""), DAY, copy, passage=PASSAGE)
    check("only the date, nothing under it → COUNTS", blank.status, hw.ACCEPTED)
    check_true("…noted as nothing written", "nothing written under the date" in blank.detail)
    printed = hw.assess(reading(handwritten=False), DAY, free)
    check("not handwriting, but today's date at the top → counts", printed.status, hw.ACCEPTED)
    check_true("…noted", "doesn't look like handwriting" in printed.detail)
    earlier = [{"id": 7, "day": "2026-10-15", "reading": {"body": BODY}}]
    rep = hw.assess(reading(), DAY, free, earlier)
    check("free: the same writing as Thursday's page → counts", rep.status, hw.ACCEPTED)
    check_true("…noted", "same writing as the page from Thursday 15 October" in rep.detail)
    both = hw.assess(reading(body=luke29, weekday="Friday"), DAY, free)
    check_true("a wrong weekday and the writing note are both kept",
               both.detail.startswith("weekday written as Friday · writing not checked"))

    # …and the date is still the gate, exactly as before
    check("no date → still date_missing",
          hw.assess(reading(date_=False, body=PASSAGE), DAY, copy, passage=PASSAGE).status,
          hw.DATE_MISSING)
    check("yesterday's date → still date_wrong",
          hw.assess(reading(day=16, body=PASSAGE), DAY, copy, passage=PASSAGE).status,
          hw.DATE_WRONG)
    check("the date on line 6 → still date_not_at_top",
          hw.assess(reading(line=6, body=PASSAGE), DAY, copy, passage=PASSAGE).status,
          hw.DATE_NOT_AT_TOP)
    check("not handwriting AND no date → date_missing (the date is what's asked for)",
          hw.assess(reading(handwritten=False, date_=False), DAY, free).status, hw.DATE_MISSING)
    check("writing_decides defaults ON (behaviour only changes where config says so)",
          HandwritingConfig().writing_decides, True)
    check("…and with it on the same name page is still refused",
          hw.assess(reading(body=luke29), DAY, CFG).status, hw.SAME_WORDS)


async def test_date_only_service():
    print("-- writing_decides off, end to end: a scrappy page still unlocks --")
    svc, inbox, ctx, audits = make_service("dateonly", every_days=2, writing_decides=False,
                                           task=HandwritingTaskConfig(kind="copy",
                                                                      passages=[PASSAGE]))
    await svc.poll()
    t = svc.today()
    svc.reader.next = reading(day=t.day, month=t.month, year=t.year, weekday=None,
                              body=" ".join(["Luke"] * 29))
    (inbox / "scan.pdf").write_bytes(scan_pdf("luke luke luke"))
    pid = (await svc.poll())[0]
    page = ctx.db.handwriting_page(pid)
    check("a dated page with the wrong writing counts", page["status"], hw.ACCEPTED)
    check_true("…the parent note is stored with the page",
               (page["detail"] or "").startswith("writing not checked for now"))
    check("…the gate opens", sig(ctx, "handwriting.luke.up_to_date"), True)
    check("…legibility_today is the passage score, for info", sig(ctx, "handwriting.luke.legibility_today"), 0.0)
    check_true("…and the feed line says it counted",
               any(a[1] == "handwriting.page" and a[4] and "counted" in a[3] for a in audits))


async def test_housekeeping():
    print("-- start-up: interrupted reads, and today's verdicts re-made --------")
    svc, inbox, ctx, audits = make_service("house", task=HandwritingTaskConfig(
        kind="copy", passages=[PASSAGE]))                      # writing_decides ON
    await svc.poll()
    t = svc.today()

    # an interrupted read: a page left in 'reading' with its image on disk
    stuck = svc._record(hw.InboxFile("stuck.pdf", 10, 1.0), hw.READING, sha256="x1")
    svc.image_path(stuck).parent.mkdir(parents=True, exist_ok=True)
    svc.image_path(stuck).write_bytes(b"jpeg")
    await svc.housekeep()
    p = ctx.db.handwriting_page(stuck)
    check("a read cut off by a restart goes back to needs_review", p["status"], hw.NEEDS_REVIEW)
    check_true("…saying why", "interrupted by a restart" in (p["detail"] or ""))
    svc.reader.next = reading(day=t.day, month=t.month, year=t.year, weekday=None, body=PASSAGE)
    await svc.poll()
    check("…and the first poll reads it again and it counts",
          ctx.db.handwriting_page(stuck)["status"], hw.ACCEPTED)
    check("…and the gate opens", sig(ctx, "handwriting.luke.up_to_date"), True)

    # a page refused for its WRITING, then the switch is turned off and Warden restarts
    svc.reader.next = reading(day=t.day, month=t.month, year=t.year, weekday=None,
                              body=" ".join(["Luke"] * 29))
    (inbox / "names.pdf").write_bytes(scan_pdf("names"))
    names = (await svc.poll())[0]
    check("with the writing deciding, his name 29 times is refused",
          ctx.db.handwriting_page(names)["status"], hw.NOT_PASSAGE)
    svc.reader.next = reading(day=t.day, month=t.month, year=t.year, weekday=None, body="")
    (inbox / "blank.pdf").write_bytes(scan_pdf("blank"))
    blank = (await svc.poll())[0]
    await svc.decide(blank, False, "user:cliff", "that's not a page")
    before = len(audits)
    ctx.config = ctx.config.model_copy(update={"handwriting": ctx.config.handwriting.model_copy(
        update={"writing_decides": False})})
    changed = await svc.redecide_today()
    check("turning writing_decides off re-decides today's refused page", changed, [names])
    page = ctx.db.handwriting_page(names)
    check("…it now counts", page["status"], hw.ACCEPTED)
    check_true("…with the parent note", (page["detail"] or "").startswith("writing not checked"))
    check("…a page a PARENT refused is left alone", ctx.db.handwriting_page(blank)["status"],
          hw.REJECTED)
    check_true("…the change gets one line in the feed, saying why",
               len(audits) == before + 1 and "re-decided at start-up" in audits[-1][3])
    check("re-deciding again changes nothing and logs nothing",
          (await svc.redecide_today(), len(audits)), ([], before + 1))


async def test_every_other_day():
    print("-- every other day: a page today covers tomorrow -------------------")
    svc, inbox, ctx, _ = make_service("pace", every_days=2)
    await svc.poll()
    real_today = svc.today
    v = await svc.publish()
    check("no page ever → due today", (v["due"], v["up_to_date"]), (True, False))
    check("…and the gate signal is false", sig(ctx, "handwriting.luke.up_to_date"), False)
    check("…page_due_today true", sig(ctx, "handwriting.luke.page_due_today"), True)
    (inbox / "scan.pdf").write_bytes(scan_pdf("monday"))
    await svc.poll()
    v = svc.day_view()
    check("a page counts → done and up to date", (v["done"], v["up_to_date"]), (True, True))
    check("…next one due the day after tomorrow", v["next_due"],
          (real_today() + timedelta(days=2)).isoformat())
    check("…the gate signal flips true", sig(ctx, "handwriting.luke.up_to_date"), True)
    svc.today = lambda: real_today() + timedelta(days=1)
    await svc.publish()
    v = svc.day_view()
    check("tomorrow: not due, still up to date, no page needed",
          (v["due"], v["up_to_date"], v["done"], v["pages"]), (False, True, False, 0))
    check("…no problem to report", sig(ctx, "handwriting.luke.page_problem"), "")
    check("…the gate stays open", sig(ctx, "handwriting.luke.up_to_date"), True)
    svc.today = lambda: real_today() + timedelta(days=2)
    await svc.publish()
    v = svc.day_view()
    check("the day after: due again", (v["due"], v["up_to_date"]), (True, False))
    check("…and the gate closes", sig(ctx, "handwriting.luke.up_to_date"), False)
    check("…saying why", sig(ctx, "handwriting.luke.page_problem"), hw.NO_PAGE)
    svc.today = real_today

    daily, inbox2, ctx2, _ = make_service("daily")             # every_days defaults to 1
    await daily.poll()
    (inbox2 / "a.pdf").write_bytes(scan_pdf("today"))
    await daily.poll()
    daily.today = lambda: real_today() + timedelta(days=1)
    await daily.publish()
    check("every_days 1: tomorrow is due again whatever today did",
          sig(ctx2, "handwriting.luke.up_to_date"), False)


async def test_passage_rotation():
    print("-- copy mode: the next passage after each writing day --------------")
    svc, inbox, ctx, _ = make_service("rotate", task=HandwritingTaskConfig(
        kind="copy", passages=["Alpha passage.", "Bravo passage.", "Charlie passage."]),
        min_words=0)
    await svc.poll()
    real_today = svc.today
    today, tomorrow = real_today(), real_today() + timedelta(days=1)
    check("first day: the first passage", svc.passage_for(today), "Alpha passage.")
    svc.reader.next = reading(day=today.day, month=today.month, year=today.year,
                              body="Alpha passage", weekday=None)
    (inbox / "a.pdf").write_bytes(scan_pdf("alpha"))
    pid = (await svc.poll())[0]
    check("a page copying it counts", ctx.db.handwriting_page(pid)["status"], hw.ACCEPTED)
    check("…and is stored with its passage", ctx.db.handwriting_page(pid)["passage"],
          "Alpha passage.")
    check("the passage stays put for the rest of the day", svc.passage_for(today),
          "Alpha passage.")
    check("the next writing day gets the next one", svc.passage_for(tomorrow),
          "Bravo passage.")
    check("a missed day doesn't skip one (by writing days, not dates)",
          svc.passage_for(today + timedelta(days=5)), "Bravo passage.")
    check("today's strip carries the passage",
          (svc.today_view()["passage"], svc.today_view()["task"]), ("Alpha passage.", "copy"))


# ── 3. passages the model writes, and the question under them ────────────────
HEDGEHOG = ("A hedgehog curled up under the hedge in our garden. It snuffled quietly "
            "while it searched for beetles to eat, and then it went to sleep in a nest "
            "of 3 dry leaves until the spring.")
HEDGEHOG_TASK = {"question": "What did the hedgehog search for?", "answer": "beetles",
                 "answer_words": ["beetle", "beetles"]}


def test_marking():
    print("-- the question: written by the model, marked by code -------------")
    lo, hi = hw.word_range(40)
    check("40 words may come back as 36-44 — not so loose a day can go backwards much",
          (lo, hi), (36, 44))
    check("…and a short one keeps three words of slack", hw.word_range(10), (7, 13))
    reply = {"title": "A hedgehog", "passage": HEDGEHOG, **HEDGEHOG_TASK}
    n = len(hw.words_of(HEDGEHOG))
    rec, why = hw.check_written(reply, n, True)
    check("a reply of the right length, its answer in the passage → usable",
          (why, rec and rec["words"], rec and rec["answer_words"]),
          ("", n, ["beetle", "beetles"]))
    rec, why = hw.check_written(reply, n * 2, True)
    check_true("half the length asked for → not usable, and says so",
               rec is None and f"{n} words" in why)
    rec, why = hw.check_written({**reply, "answer_words": ["slugs"]}, n, True)
    check_true("an answer that isn't in the passage → not usable (it'd be a quiz, not "
               "comprehension)", rec is None and "in the passage" in why)
    rec, why = hw.check_written({**reply, "question": ""}, n, True)
    check("no question when one was asked for → not usable", rec, None)
    rec, _ = hw.check_written({"passage": HEDGEHOG}, n, False)
    check("no question asked for → the passage alone is fine",
          (rec["text"] == HEDGEHOG, "question" in rec), (True, False))

    m = lambda said, task=HEDGEHOG_TASK: hw.mark_answer(said, task)  # noqa: E731
    check("“beetles” → right", m("beetles"), hw.RIGHT)
    check("“Answer: it was looking for beetels” → right (spelling forgiven, label "
          "dropped)", m("Answer: it was looking for beetels"), hw.RIGHT)
    check("“A: a beetle” → right", m("A: a beetle"), hw.RIGHT)
    check("“leaves” → not right", m("leaves"), hw.NOT_RIGHT)
    check("“Answer:” and nothing else → missing", m("Answer:"), hw.NO_ANSWER)
    check("no answer read at all → missing", m(None), hw.NO_ANSWER)
    check("a passage with no question → nothing to mark", m("beetles", None), None)
    count = {"question": "How many leaves?", "answer_words": ["3", "three"]}
    check("a number in digits → right", m("3 leaves", count), hw.RIGHT)
    check("…or in words, spelt his way", m("thre", count), hw.RIGHT)
    check("…but a near-miss number is wrong, not close", m("5", count), hw.NOT_RIGHT)
    phrase = {"question": "Where did it curl up?", "answer_words": ["under the hedge"]}
    check("a phrase answer: every word of it, little words aside → right",
          m("it was under a hedje", phrase), hw.RIGHT)
    check("…and missing the part that matters → not right",
          m("on the hedge", phrase), hw.NOT_RIGHT)
    check("an accepted answer that is only little words never matches",
          m("the", {"question": "?", "answer_words": ["the"]}), hw.NOT_RIGHT)

    said = reading(body=HEDGEHOG)
    said["answer"] = "leafs"
    a = hw.assess(said, DAY, COPY, passage=HEDGEHOG, task=HEDGEHOG_TASK)
    check("a wrong answer, question_decides off → the page still counts",
          (a.status, a.answer), (hw.ACCEPTED, hw.NOT_RIGHT))
    check_true("…and a parent is told what he answered", "“leafs”" in a.detail)
    decides = COPY.model_copy(update={"question_decides": True})
    check("question_decides on: a wrong answer → answer_wrong",
          hw.assess(said, DAY, decides, passage=HEDGEHOG, task=HEDGEHOG_TASK).status,
          hw.ANSWER_WRONG)
    said["answer"] = None
    check("…no answer → answer_missing",
          hw.assess(said, DAY, decides, passage=HEDGEHOG, task=HEDGEHOG_TASK).status,
          hw.ANSWER_MISSING)
    said["answer"] = "Beetles."
    check("…the right one → counts, marked right",
          (lambda x: (x.status, x.answer))(hw.assess(said, DAY, decides, passage=HEDGEHOG,
                                                     task=HEDGEHOG_TASK)),
          (hw.ACCEPTED, hw.RIGHT))
    check("…and the date still comes first",
          hw.assess(reading(body=HEDGEHOG, line=6), DAY, decides, passage=HEDGEHOG,
                    task=HEDGEHOG_TASK).status, hw.DATE_NOT_AT_TOP)


class FakeWriter:
    """Writes a passage of exactly the length asked for, about a numbered dog."""

    def __init__(self):
        self.calls, self.fail, self.up = [], False, True

    def available(self):
        return (True, "") if self.up else (False, "no model backend")

    async def write(self, number, words, examples, recent, question):
        self.calls.append({"number": number, "words": words, "examples": len(examples),
                           "recent": list(recent)})
        if self.fail:
            raise RuntimeError("overloaded")
        text = " ".join(["The", "dog", "found", "a", "bone"]
                        + [f"step{i}" for i in range(words - 5)])
        rec = {"text": text, "words": words, "title": f"dog {number}", "by": "model",
               "target": words, "model": "fake"}
        if question:
            rec.update(question="What did the dog find?", answer="a bone",
                       answer_words=["bone", "bones"])
        return rec


async def test_model_passages():
    print("-- the model writes them: a word longer each writing day ----------")
    from zoneinfo import ZoneInfo
    today = datetime.now(ZoneInfo("Europe/London")).date()     # the service's own clock
    task = HandwritingTaskConfig(kind="copy", passages=["Alpha passage.", "Bravo passage.",
                                                        "Charlie passage."],
                                 writer="model", start_day=today - timedelta(days=4),
                                 start_words=40, grow_words=1)
    svc, inbox, ctx, audits = make_service("model", task=task, min_words=0, every_days=2)
    svc.writer = FakeWriter()

    def counted(day: date):
        ctx.db.add_handwriting_page(subject="luke", day=day.isoformat(), seen_at="x",
                                    file=f"{day}.pdf", status=hw.ACCEPTED,
                                    decided_by="warden")

    counted(today - timedelta(days=6))          # before start_day: doesn't grow it
    check("before start_day the list is used",
          svc.passage_for(today - timedelta(days=5)), "Bravo passage.")
    check("start_day itself: start_words", svc.target_words(today - timedelta(days=4)), 40)
    counted(today - timedelta(days=4))
    counted(today - timedelta(days=2))
    check("two writing days counted since → two words longer", svc.target_words(today), 42)
    check("nothing written until it's needed", svc.passage_record(today), None)

    rec = await svc.ensure_passage(today)
    check("written on first need, at today's length",
          (rec["by"], rec["words"], svc.writer.calls[-1]["number"]), ("model", 42, 4))
    check_true("…with the list as style examples", svc.writer.calls[-1]["examples"] == 3)
    check("…kept: asking again doesn't write another",
          ((await svc.ensure_passage(today))["text"], len(svc.writer.calls)),
          (rec["text"], 1))
    check("…and it's what the strip shows", svc.today_view()["passage"], rec["text"])
    check("…with its question", svc.today_view()["question"], "What did the dog find?")
    check("…but not its answer, before he's done", svc.today_view()["answer"], None)
    check_true("…which a parent can see", svc.passage_info(today)["answer"] == "a bone"
               and svc.passage_info(today)["target"] == 42)
    check_true("…and a line in the feed says it was written",
               any(a[1] == "handwriting.passage" and "42 words" in a[3] for a in audits))

    # his page: the copy, and the answer under it — read as a separate field
    page = reading(day=today.day, month=today.month, year=today.year, weekday=None,
                   body=rec["text"])
    page["answer"] = "a bonne"
    svc.reader.next = page
    (inbox / "p.pdf").write_bytes(scan_pdf("page"))
    await svc.poll()                                  # first look: folder noted
    (inbox / "p2.pdf").write_bytes(scan_pdf("page2"))
    pid = (await svc.poll())[0]
    p = ctx.db.handwriting_page(pid)
    check("the page counts, its answer marked right (spelling forgiven)",
          (p["status"], p["answer_mark"]), (hw.ACCEPTED, hw.RIGHT))
    check("…and the question is stored with the page",
          p["task"]["question"], "What did the dog find?")
    v = svc.today_view()
    check("his strip: done, answer right, no answer key needed",
          (v["done"], v["answer_mark"], v["answer"]), (True, hw.RIGHT, None))
    await asyncio.sleep(0.05)                         # let the write-ahead run
    tomorrow = today + timedelta(days=1)
    nxt = svc.passage_record(tomorrow)
    check("a page that counted → tomorrow's is written ahead, one word longer",
          (nxt and nxt["by"], nxt and nxt["words"]), ("model", 43))
    check_true("…told what the last one was about, to pick something new",
               "dog 4" in svc.writer.calls[-1]["recent"])

    page["answer"] = "a stick"
    ctx.db.update_handwriting_page(pid, reading=page)
    changed = await svc.redecide_today()
    check("re-decided after a restart: the mark follows the stored reading",
          (changed, ctx.db.handwriting_page(pid)["answer_mark"]), ([], hw.NOT_RIGHT))
    check("…and his strip now tells him the answer it wanted",
          svc.today_view()["answer"], "a bone")

    # the model is down
    day3 = today + timedelta(days=9)
    counted(today + timedelta(days=3))
    svc.writer.fail = True
    check("written ahead with no model → nothing stored, the first visit tries again",
          (await svc.ensure_passage(day3, fallback=False), svc.passage_record(day3)),
          (None, None))
    fb = await svc.ensure_passage(day3)
    check("on a visit with no model → the list's passage, kept so it can't change "
          "under him", (fb["by"], fb["text"] in ("Alpha passage.", "Bravo passage.",
                                                  "Charlie passage.")), ("file", True))
    svc.writer.fail = False
    check("…even once the model is back", (await svc.ensure_passage(day3))["by"], "file")
    check("…and with no question to answer", svc.passage_record(day3).get("question"),
          None)
    check_true("…the feed says the model couldn't",
               any(a[1] == "handwriting.passage" and a[4] is False for a in audits))


def test_inboxes():
    print("-- inboxes ---------------------------------------------------------")
    root = TMP / "guard"
    root.mkdir()
    (TMP / "secret.pdf").write_bytes(b"x")
    try:
        hw.LocalInbox(str(root)).read("../secret.pdf")
        check("a local inbox won't read outside itself", False, True)
    except ValueError:
        check("a local inbox won't read outside itself", True, True)
    try:
        hw.LocalInbox(str(TMP / "nope")).list()
        check("a missing folder is an error, not an empty inbox", False, True)
    except FileNotFoundError:
        check("a missing folder is an error, not an empty inbox", True, True)
    s = hw.SmbInbox("smb://10.7.11.21/scans/luke/", "u", "p")
    check("smb:// address → host, share, folder", (s.host, s.share, s.sub),
          ("10.7.11.21", "scans", ["luke"]))
    check("…as a UNC path", s._unc("a.pdf"), r"\\10.7.11.21\scans\luke\a.pdf")
    try:
        hw.SmbInbox("\\\\nas\\scans", "", "")
        check("a UNC path is refused with a clear error", False, True)
    except ValueError:
        check("a UNC path is refused with a clear error", True, True)
    cfg = HandwritingConfig(inbox="smb://nas/scans", username_env="U", password_env="P")
    got = hw.open_inbox(cfg, {"U": "scanner", "P": "pw"})
    check("smb creds come from the named env vars", (got.username, got.password),
          ("scanner", "pw"))
    check("no inbox → nothing watched", hw.open_inbox(HandwritingConfig(), {}), None)


async def test_numbers_gate():
    print("-- numbers: a daily gate, not an hour's purchase -------------------")
    from warden.practice import PracticeService
    db = DB(str(TMP / "practice.db"))
    stale = Signal(key="practice.luke.streaming_earned", value=True, type=SignalType.bool,
                   source="practice", subject="luke")
    db.record_signal(stale)
    bus = SignalBus(db)
    check_true("(the retired signal is on the bus before)", bus.get(stale.key))

    async def nothing(*a, **k):
        return 0
    ctx = types.SimpleNamespace(
        settings=Settings(db_path=str(TMP / "practice.db"), tz="Europe/London"),
        config=WardenConfig(subjects=[SubjectConfig(id="luke", name="Luke")],
                            practice=PracticeConfig(daily_target=3)),
        db=db, bus=bus, audit=nothing, emit_signal_update=nothing)
    svc = PracticeService(ctx)
    await svc.start()
    try:
        check("start() drops streaming_earned from the bus", bus.get(stale.key), None)
        check("…and from the db, so a restart doesn't bring it back",
              any(s.key == stale.key for s in db.latest_signals()), False)
        check("numbers_done_today false with none written",
              bus.get("practice.luke.numbers_done_today").value, False)
        for i in range(3):
            db.add_practice_attempt(day=svc.today(), subject="luke", number=235 + i,
                                    words="x", passed=True, digits=[], strokes=[],
                                    task_id=f"t{i}")
        stats = await svc.publish("luke")
        check("three right with a target of 3 → done", stats["done"], True)
        check("…the signal says so", bus.get("practice.luke.numbers_done_today").value, True)
        check("…and carries the target", bus.get("practice.luke.numbers_done_today").meta["target"], 3)
        check_true("no ledger left on the service", not hasattr(svc, "ledger"))
    finally:
        await svc.stop()


def test_api():
    print("-- the API: Luke's strip is public, the pages are parents' ---------")
    from fastapi.testclient import TestClient
    from warden.main import build_app
    app = build_app()
    anon = TestClient(app)                       # no `with`: the lifespan stays unrun
    r = anon.get("/api/practice/today")
    check("GET /api/practice/today, signed out → 200", r.status_code, 200)
    body = r.json()
    check("…carries the numbers target (practice.daily_target, from the yaml)",
          body["numbers"]["target"], app.state.ctx.config.practice.daily_target)
    check("…and the handwriting page status (set up iff config names an inbox)",
          body["handwriting"]["set_up"], bool(app.state.ctx.config.handwriting.inbox))
    check_true("…with no transcripts in it", "reading" not in str(body["handwriting"]))
    check_true("…nor the question's answer key", "answer_words" not in r.text)
    check("…and says whether his check-now button is on offer",
          sorted(body["check"]), ["available", "cooldown_left", "last", "next_look",
                                  "rules", "running"])
    check("GET /api/handwriting/pages, signed out → 401",
          anon.get("/api/handwriting/pages").status_code, 401)
    check("…an image, signed out → 401",
          anon.get("/api/handwriting/pages/1/image").status_code, 401)
    check("POST accept, signed out → 401",
          anon.post("/api/handwriting/pages/1/accept", json={}).status_code, 401)
    kid = TestClient(app)
    kid.post("/login", data={"username": "luke", "password": "luke-pw"}, follow_redirects=False)
    check("a kid can't read the pages either",
          kid.get("/api/handwriting/pages").status_code, 401)
    check("a kid can't accept his own page",
          kid.post("/api/handwriting/pages/1/accept", json={}).status_code, 401)
    check("a kid CAN ask Warden to look now", kid.post("/api/handwriting/poll").status_code, 200)
    parent = TestClient(app)
    parent.post("/login", data={"username": "cliff", "password": "cliff-pw"},
                follow_redirects=False)
    r = parent.get("/api/handwriting/pages")
    check("a parent reads the pages", r.status_code, 200)
    check_true("…with the watcher's status", "last_poll" in r.json()["status"])
    check_true("…and the passage he's on (its answer too — parents only)",
               "passage" in r.json())
    check("accepting a page that doesn't exist → 404",
          parent.post("/api/handwriting/pages/999/accept", json={}).status_code, 404)
    check_true("…and today's spot-the-mistakes, with the answers (parents only)",
               "spot" in r.json() and "spot_attempts" in r.json())
    check("…and the extra page's terms (none on offer: no timeout)",
          (r.json()["extra"]["enabled"], r.json()["extra"]["offered"], r.json()["extra"]["need"]),
          (True, False, 0.95))
    check("his strip carries the extra page's view (not on offer, nothing tried)",
          anon.get("/api/practice/today").json()["handwriting"]["extra"]["offered"], False)

    # spot the mistakes: his to do signed out, like his numbers
    sp = anon.get("/api/practice/today").json()["handwriting"]["spot"]
    check_true("his strip carries today's passage to spot mistakes in",
               sp and sp["shown"] and sp["total"] >= 2)
    r = anon.post("/api/practice/spot", json={"marked": [0], "day": sp["day"], "k": sp["k"]})
    check("POST /api/practice/spot, signed out → 200 (a public write)", r.status_code, 200)
    check_true("…which says how many, never where",
               "mistakes" not in r.json() and "fixes" not in r.json()
               and "text" not in r.json())
    check("…a stale screen → 409", anon.post("/api/practice/spot", json={
        "marked": [0], "day": "2020-01-01"}).status_code, 409)
    r = anon.post("/api/practice/spot/new")
    check("POST /api/practice/spot/new, signed out → 200", r.status_code, 200)
    check("…a second passage", r.json()["sets"], 2)


# ── spot the mistakes (proofread.py) ─────────────────────────────────────────
OWLS = ("Owls are famous for hunting at night, and they can turn their heads almost all "
        "the way round. On Friday, Mia saw one in the ancient oak by the river. Can you "
        "guess what she did? She didn't move at all, and the owl stared back at her for "
        "3 whole minutes.")


def _letters(w: str) -> str:
    return "".join(ch for ch in w if ch.isalnum())


def test_proofread():
    print("-- spot the mistakes: made in code, mistakes by construction -----")
    from warden import proofread as pr
    ex = pr.plant(OWLS, 3, "luke:2026-11-09:0")
    words = OWLS.split()
    check("same number of words as the passage", len(ex["shown"]), len(words))
    check("three mistakes", len(ex["mistakes"]), 3)
    types = {m["type"] for m in ex["mistakes"]}
    check("at least one capital letter AND one punctuation mistake",
          types, {pr.CAPITAL, pr.PUNCTUATION})
    changed = [i for i, (a, b) in enumerate(zip(words, ex["shown"])) if a != b]
    check("exactly the planted words differ", changed, sorted(m["i"] for m in ex["mistakes"]))
    check("the right text is kept, untouched", ex["text"], " ".join(words))
    check("the same day gives the same mistakes", pr.plant(OWLS, 3, "luke:2026-11-09:0"), ex)
    check_true("another day, other mistakes",
               any(pr.plant(OWLS, 3, f"luke:2026-11-{d}:0")["shown"] != ex["shown"]
                   for d in range(10, 20)))

    # fuzz every passage in the list and plenty of seeds: the rules always hold
    texts = [OWLS] + hw.load_passages(HandwritingTaskConfig(passages_file="passages.txt"))
    bad, ends, made = [], 0, 0
    for t in texts:
        w = t.split()
        for s in range(40):
            e = pr.plant(t, 3, f"s{s}")
            if e is None:
                bad.append(("none", t[:30]))
                continue
            made += 1
            ms = e["mistakes"]
            if {m["type"] for m in ms} != {pr.CAPITAL, pr.PUNCTUATION}:
                bad.append(("types", t[:30], s))
            at = [a for m in ms for a in m["at"]]
            for m in ms:
                others = [a for o in ms if o is not m for a in o["at"]]
                if any(abs(a - b) < 2 for a in m["at"] for b in others):
                    bad.append(("neighbours", t[:30], s))
                if m["right"] != w[m["i"]] or m["wrong"] == m["right"]:
                    bad.append(("not a change", m))
                if m["type"] == pr.CAPITAL and (m["wrong"].lower() != m["right"].lower()):
                    bad.append(("capital changed more than case", m))
                if m["type"] == pr.PUNCTUATION and (_letters(m["wrong"]) != _letters(m["right"])):
                    bad.append(("punctuation changed a letter", m))
                ends += m["kind"] == pr.END
            if len(set(at)) != len(at):
                bad.append(("overlap", t[:30], s))
    check("every list passage, 40 days each: one of each type, never neighbours, "
          "only case or punctuation changed", bad, [])
    check_true(f"…the last full stop left out only as a last resort ({ends} of {made * 3})",
               ends < made * 3 * 0.1)

    c = pr.candidates("Then Mum said: Keep out of the Earth's way. My dad can't come and "
                      "we won't either, but Sam didn't mind and Mia's cat sat.".split())
    names = {m["right"] for m in c if m["kind"] == pr.NAME}
    check_true("style capitals are never 'mistakes' (Mum, Earth), nor one after a colon",
               not ({"Mum", "Keep", "Earth's"} & names) and "Sam" in names)
    apos = sorted(m["right"] for m in c if m["kind"] == pr.APOSTROPHE)
    check("apostrophes: didn't, Mia's, Earth's — not can't or won't (cant, wont are words)",
          apos, ["Earth's", "Mia's", "didn't"])
    # why a capital: a name starting a sentence has two reasons (Cliff, 2026-11-08)
    mia = "Mia went to the beach on Saturday. Mum came too. I found a crab. Friday was wet.".split()
    check("a name starting a sentence: both reasons", pr.explain(pr.START, mia, 0, {"Mia"}),
          "“Mia” starts the sentence, and it's a name — two reasons for a capital letter.")
    check("…'I' starting one: both reasons", pr.explain(pr.START, mia, 10, set()),
          "“I” starts the sentence, and “I” on its own is always a capital letter — two "
          "reasons for a capital.")
    check_true("…a day starting one: both reasons",
               "it's a day of the week" in pr.explain(pr.START, mia, 14, set()))
    check("…an ordinary first word (or Mum, even if the writer calls it a name): just one",
          pr.explain(pr.START, mia, 7, ["Mum"]), "A sentence starts with a capital letter: “Mum”.")
    check("names: the writer's, if really there and not Mum — plus any capital mid-sentence",
          pr.names_in("Mia met Tom by the sea. Then Tom left with Mum.".split(),
                      ["Mia", "Mum", "Zed"]), {"Mia", "Tom"})
    ex2 = pr.plant(" ".join(mia), 6, "x", ["Mia"])
    starts = [m for m in ex2["mistakes"] if m["kind"] == pr.START and m["i"] == 0]
    check_true("plant() explains with the writer's names",
               not starts or "two reasons" in starts[0]["why"])
    rec, _ = hw.check_written({"passage": " ".join(mia), "names": ["Mia", "Zed"]},
                              len(mia), "")
    check("the writer's names are kept only if they're in the passage", rec["names"], ["Mia"])
    # apostrophes and commas in lists (Cliff, 2026-11-08: "we need to include
    # apostrophes and commas in lists")
    LST = ("We packed a bucket, a spade, a net and some sandwiches. The dog's lead was "
           "red and they're late. It's fine, let's go and we're off.").split()
    c = pr.candidates(LST)
    check("list commas: each comma between items, found by code with no writer lists",
          sorted(m["right"] for m in c if m["kind"] == pr.LIST_COMMA), ["bucket,", "spade,"])
    check("apostrophes: the dog's and they're — not it's, let's or we're (its, lets, were "
          "are words)", sorted(m["right"] for m in c if m["kind"] == pr.APOSTROPHE),
          ["dog's", "they're"])
    check("an Oxford comma is never one to leave out", [
        m["right"] for m in pr.candidates("I like red, blue, and green paint.".split())
        if m["kind"] == pr.LIST_COMMA], ["red,"])
    check("“On Saturday, Mia and Tom…” is not a list", [
        m for m in pr.candidates("On Saturday, Mia and Tom went to the park.".split())
        if m["kind"] == pr.LIST_COMMA], [])
    check("…but a list the writer names is one, even at the start of a sentence", [
        m["right"] for m in pr.candidates("Mia, Tom and Sam went out.".split(),
                                          lists=["Mia, Tom and Sam"])
        if m["kind"] == pr.LIST_COMMA], ["Mia,"])
    check_true("a list comma is explained with the list",
               "a bucket, a spade, a net and some sandwiches"
               in pr.explain(pr.LIST_COMMA, LST, 3))
    check("an apostrophe in a short form says what it's short for",
          pr.explain(pr.APOSTROPHE, "She didn't go.".split(), 1),
          "“didnt” needs an apostrophe where letters are missed out: “didn't” is short "
          "for “did not”.")
    check("…one for belonging says whose", pr.explain(pr.APOSTROPHE, LST, LST.index("dog's")),
          "“dogs” needs an apostrophe to show something belongs to the dog: “dog's”.")
    FOUR = ("On Monday, Mia found 3 shells on the beach. She didn't keep the broken ones. "
            "They went in a jar with a starfish, a feather and some seaweed.")
    four_lists = ["a starfish, a feather and some seaweed"]
    for sd in range(30):
        e4 = pr.plant(FOUR, 4, f"x{sd}", ["Mia"], four_lists)
        if sorted(pr.tell(e4)) != ["apostrophe", "capital", "comma", "full_stop"]:
            break
    check("four mistakes, one of each: a capital letter, an apostrophe, a comma in a list, "
          "a full stop (30 days of seeds)", sorted(pr.tell(e4)),
          ["apostrophe", "capital", "comma", "full_stop"])
    e3 = pr.plant(FOUR, 3, "x", ["Mia"], four_lists)
    check("with only three: the apostrophe and the list comma come before the full stop",
          sorted(pr.tell(e3)), ["apostrophe", "capital", "comma"])

    # compound words (Cliff, 2026-11-08: "include compound words - and have luke spot them")
    fw = FOUR.split()
    cw = pr.compounds_in(fw, [{"word": "starfish", "parts": ["star", "fish"]},
                              {"word": "shells", "parts": ["shell", "s"]},
                              {"word": "jar", "parts": ["jam", "r"]}])
    check("compound words: the writer's that really are, plus clear ones it missed",
          sorted(x["word"] for x in cw), ["seaweed", "starfish"])
    st = pr.compound_stage({"text": FOUR, "compounds": cw})
    both = [fw.index("starfish,"), fw.index("seaweed.")]
    check("both tapped → done", pr.judge(st, both, pr.loose(fw))["done"], True)
    check("…a word that isn't one counts against him",
          pr.judge(st, both + [fw.index("jar")], pr.loose(fw))["extra"], 1)
    iw = "He went inside with a starfish".split()
    check("…one some would call compound (inside) doesn't",
          pr.judge({"shown": iw, "mistakes": [{"at": [5], "i": 5}]}, [2, 5],
                   pr.loose(iw))["done"], True)
    check("a text that can't carry one of each → None",
          (pr.plant("the dog found a bone", 3, "x"), pr.plant("Hi.", 3, "x")), (None, None))

    # marking
    fs = next(m for m in pr.candidates(OWLS.split()) if m["kind"] == pr.FULL_STOP)
    one = {"shown": ex["shown"], "mistakes": [fs], "sentences": pr.sentences(words)}
    check("a missing full stop counts at the word before it…",
          pr.judge(one, [fs["at"][0]])["done"], True)
    check("…or the capital after it", pr.judge(one, [fs["at"][1]])["done"], True)
    check("…or both, without being 'a fine word marked'",
          pr.judge(one, fs["at"])["extra"], 0)
    first = [m["at"][0] for m in ex["mistakes"]]
    fine = next(i for i in range(len(words)) if all(abs(i - a) > 1 for a in first))
    check("nothing marked → not a check", pr.judge(ex, [])["refused"], "none")
    check("half the passage marked → not a check",
          pr.judge(ex, list(range(20)))["refused"], "too_many")
    r = pr.judge(ex, first[:2] + [fine])
    check("two found, one fine word marked → counts only, not done",
          (r["found"], r["extra"], r["done"]), (2, 1, False))
    check("all found but a fine word marked → not done",
          pr.judge(ex, first + [fine])["done"], False)
    check("all found, nothing else → done", pr.judge(ex, first)["done"], True)
    check("rubbish in the marks is ignored, not an error",
          pr.judge(ex, first + [-1, 999, True, "x"])["done"], True)
    h = pr.hint(ex, first[:2])
    left = ex["mistakes"][2]["i"]
    check_true("the hint is the sentence holding the one not found",
               len(h) == 1 and h[0][0] <= left <= h[0][1])
    check("counts of each type, for telling him what to look for",
          sum(pr.counts(ex).values()), 3)


class SpotWriter:
    """Writes a properly punctuated passage, numbered so each is different."""

    def __init__(self):
        self.calls, self.fail, self.up, self.made = [], False, True, 0

    def available(self):
        return (True, "") if self.up else (False, "no model backend")

    async def write(self, number, words, examples, recent, question):
        self.calls.append({"number": number, "question": question, "recent": list(recent)})
        if self.fail:
            raise RuntimeError("overloaded")
        self.made += 1
        text = (f"On Monday, Mia found {self.made} shells on the beach. She didn't keep "
                f"the broken ones. Can you guess where she put the rest? They went in a "
                f"jar with a starfish, a feather and some seaweed.")
        rec = {"text": text, "words": len(text.split()), "title": f"shells {self.made}",
               "by": "model", "target": words, "model": "fake", "names": ["Mia"],
               "lists": ["a starfish, a feather and some seaweed"],
               "compounds": [{"word": "starfish", "parts": ["star", "fish"]},
                             {"word": "seaweed", "parts": ["sea", "weed"]}]}
        if question:
            rec.update(question="Where did Mia find the shells?", answer="on the beach",
                       answer_words=["beach"], ask=question)
        return rec


class ExtraWriter(SpotWriter):
    """Writes a passage of exactly the length asked — the extra page's 200, or the
    daily one's — numbered so each is different; a question when asked for one."""

    async def write(self, number, words, examples, recent, question, brief=""):
        self.calls.append({"number": number, "words": words, "question": question,
                           "brief": brief, "recent": list(recent)})
        if self.fail:
            raise RuntimeError("overloaded")
        self.made += 1
        # varied sentences, as a real passage has: a page of one sentence repeated would
        # defeat the alignment the reading is measured by (and no writer writes one)
        sentences = [
            "On Monday, Mia walked to the lighthouse and found 3 shells, a feather and a starfish.",
            "She didn't keep the broken ones, but the whole ones went into her yellow bucket.",
            "The ancient tower had stood by the harbour for 200 years, watching the ships.",
            "Inside, a narrow staircase curled upwards like the shell of an enormous snail.",
            "Her grandad said the lamp at the top could be seen from 25 miles out at sea.",
            "A gull landed on the rail and stared at her sandwich with one gleaming eye.",
            "Mia laughed, tore off a corner of bread and threw it high into the salty wind.",
            "Far below, the waves slapped the rocks and sent up clouds of cold white spray.",
            "On the way home they stopped at the market for apples, cheese and warm rolls.",
            "The lane was muddy, so she jumped every puddle and only landed in 2 of them.",
            "At the gate the cat was waiting, tail up, as if it had known the exact minute.",
            "That night she drew the lighthouse in her notebook, with the gull on the rail.",
            "She wrote the date at the top, very carefully, so nobody could say she hadn't.",
            "Perhaps tomorrow, she thought, they would go back and climb right to the lamp.",
            "The peculiar thing was that she wasn't tired at all, even after 7 hours out.",
            "Her favourite moment had been the spray, which tasted of salt and of summer.",
        ]
        out, k = [], 0
        while len(out) < words:
            out.extend(sentences[k % len(sentences)].split())
            k += 1
        text = " ".join(out[:words]).rstrip(",")
        if not text.endswith("."):
            text += "."
        rec = {"text": text, "words": len(text.split()), "title": f"walk {self.made}",
               "by": "model", "target": words, "model": "fake", "names": ["Mia"],
               "lists": ["shells, a feather and a starfish"],
               "compounds": [{"word": "starfish", "parts": ["star", "fish"]}]}
        if question:
            rec.update(question="Where did Mia walk on Monday?", answer="to the lighthouse",
                       answer_words=["lighthouse"], ask=question)
        return rec


async def test_extra():
    print("-- extra credit: an A4 page for a day off a timeout -----------------")
    from zoneinfo import ZoneInfo
    from warden.models import GroupConfig, ServiceConfig
    from warden.timeouts import Timeouts

    # ── which passage is it, and how much was read back ──────────────────────
    long_text = (await ExtraWriter().write(1, 200, [], [], ""))["text"]
    daily, extra = hw._norm(hw.words_of(PASSAGE)), hw._norm(hw.words_of(long_text))
    check("the daily passage, copied → the day's page", hw.which_passage(daily, daily, extra), hw.PAGE)
    check("the extra passage, copied → the extra page", hw.which_passage(extra, daily, extra), hw.EXTRA)
    check("a third of the extra passage → still the extra page",
          hw.which_passage(extra[:70], daily, extra), hw.EXTRA)
    check("nothing written → the day's page", hw.which_passage([], daily, extra), hw.PAGE)
    check("free writing like neither → the day's page",
          hw.which_passage(hw._norm(hw.words_of(BODY)), daily, extra), hw.PAGE)
    check("no daily passage (free mode) and the extra copied → the extra page",
          hw.which_passage(extra, [], extra), hw.EXTRA)
    check("no extra passage on offer → the day's page", hw.which_passage(extra, daily, []), hw.PAGE)
    check("read back: a misspelt word still counts (beetels)",
          hw.coverage(["the", "beetles", "are", "black"], ["the", "beetels", "are", "black"]), 1.0)
    check("…a word left out doesn't",
          hw.coverage(["the", "beetles", "are", "black"], ["the", "are", "black"]), 0.75)
    check("…a short word must be exact (rod is not red)",
          round(hw.coverage(["a", "red", "hat"], ["a", "rod", "hat"]), 3), 0.667)
    check("…an unreadable word doesn't (dropped before)",
          hw.coverage(["the", "beetles"], hw._norm(["the", "[?]"])), 0.5)
    check("…a word swapped for another doesn't",
          round(hw.coverage(["the", "big", "dog"], ["the", "small", "dog"]), 3), 0.667)

    cfg = COPY.model_copy(update={"writing_decides": False})
    ex = {"text": long_text, "n": 0, "words": 200}
    a = hw.assess(reading(body=long_text), DAY, cfg, passage=PASSAGE, task={"question": "q?",
                  "answer_words": ["x"]}, extra=ex)
    check("assess: the extra passage copied → an extra page, counts, all read back, no answer marked",
          (a.kind, a.status, a.legibility, a.answer), (hw.EXTRA, hw.ACCEPTED, 1.0, None))
    b = hw.assess(reading(body=PASSAGE), DAY, cfg, passage=PASSAGE, extra=ex)
    check("…the daily passage copied → the day's page, as before", (b.kind, b.legibility), (hw.PAGE, 1.0))
    words = long_text.split()
    messy = " ".join("[?]" if i % 10 == 5 else w for i, w in enumerate(words))
    m = hw.assess(reading(body=messy), DAY, cfg, passage=PASSAGE, extra=ex)
    check("…one word in ten unreadable → an extra page at 90%", (m.kind, m.legibility), (hw.EXTRA, 0.9))
    spelt = " ".join(w[:-1] + ("e" if w[-1] != "e" else "a") if (i % 10 == 5 and len(w) > 4) else w
                     for i, w in enumerate(words))
    s = hw.assess(reading(body=spelt), DAY, cfg, passage=PASSAGE, extra=ex)
    check("…one word in ten misspelt → still read back in full (it's legibility, not spelling)",
          (s.kind, s.legibility), (hw.EXTRA, 1.0))
    check("the date rule comes first for an extra page too",
          hw.assess(reading(body=long_text, day=16), DAY, cfg, passage=PASSAGE, extra=ex).status,
          hw.DATE_WRONG)
    half = hw.assess(reading(body=" ".join(words[:100])), DAY, COPY, passage=PASSAGE, extra=ex)
    check("with the writing deciding, half the extra passage → too_little, against ITS length",
          (half.kind, half.status, "the passage has 200" in half.problem), (hw.EXTRA, hw.TOO_LITTLE, True))
    check("no extra on offer → assess as before", hw.assess(reading(body=long_text), DAY, cfg,
          passage=PASSAGE).kind, hw.PAGE)

    # ── the service: offered while a timeout stands, a day off when it earns it ──
    today = datetime.now(ZoneInfo("Europe/London")).date()
    task = HandwritingTaskConfig(kind="copy", writer="model", passages=[OWLS],
                                 start_day=today - timedelta(days=10))
    svc, inbox, ctx, audits = make_service("extra", task=task, every_days=2, min_words=0,
                                           writing_decides=False)
    svc.writer = ExtraWriter()
    ctx.config = ctx.config.model_copy(update={
        "groups": [GroupConfig(name="kids", match_tags=["user_child"])],
        "services": [ServiceConfig(id="youtube", name="YouTube", groups=["kids"])]})

    class FakeAG:
        async def resolve_clients(self):
            return []

        async def set_service(self, *a, **k):
            return []

        async def set_device_states(self, *a, **k):
            return []

        async def list_clients(self):
            return []

    async def after_change(reason=""):
        return None

    ctx.adguard, ctx.after_change = FakeAG(), after_change
    ctx.timeouts = Timeouts(ctx)
    await svc.poll()
    check("no timeout → nothing on offer, nothing written",
          (svc.extra_offered(), await svc.ensure_extra(), svc.today_view()["extra"]["offered"],
           ctx.db.get_kv(svc._extra_key(0))), (False, None, False, None))
    check("…and the parent info says so", (svc.extra_info()["offered"], svc.extra_info()["text"]),
          (False, ""))
    t = await ctx.timeouts.start_timeout("luke", "youtube", 5, "warned", "user:cliff")
    until0 = t.until
    check("a timeout for him → the extra page is on offer", svc.extra_offered(), True)
    rec = await svc.ensure_extra()
    check("…written at the extra length, as passage #1",
          (rec["n"], rec["by"], 180 <= rec["words"] <= 220, rec["target"]), (0, "model", True, 200))
    check_true("…the writer told what it is for",
               "extra passage number 1" in svc.writer.calls[-1]["brief"]
               and "A4" in svc.writer.calls[-1]["brief"] and svc.writer.calls[-1]["question"] == "")
    check("…and kept: asked again, the same one", (await svc.ensure_extra())["text"], rec["text"])
    check_true("…with a line in the feed", any(
        a[1] == "handwriting.passage" and a[2] == "extra passage #1" and "written:" in a[3]
        for a in audits))
    v = svc.today_view()["extra"]
    check("his strip: on offer, the terms, for which timeout, nothing tried yet",
          (v["offered"], v["number"], v["need"], v["days_off"], v["per_day"], v["for"],
           v["today"]["pages"], v["today"]["earned"], v["today"]["last"], v["passage"] == rec["text"]),
          (True, 1, 0.95, 1, 1, [{"service": "youtube", "until": until0}], 0, 0, None, True))
    check_true("…no transcript, no answer key", "reading" not in str(v) and "answer_words" not in str(v))

    # the daily page, scanned as always: the day's page, no day off
    await svc.ensure_spot(today)
    cur = svc._current(today)["text"]
    svc.reader.next = reading(day=today.day, month=today.month, year=today.year, weekday=None,
                              body=cur)
    (inbox / "daily.pdf").write_bytes(scan_pdf("daily"))
    pid = (await svc.poll())[0]
    p = ctx.db.handwriting_page(pid)
    check("the daily passage scanned → the day's page, counted, no day off",
          (p["kind"], p["status"], p["credit"], ctx.db.get_timeout(t.id).until),
          (hw.PAGE, hw.ACCEPTED, None, until0))
    check("…the page carries the extra passage it was told from",
          (p["task"] or {}).get("extra", {}).get("n"), 0)

    # an extra page at 90%: counts as a page, but no day off, and the same passage stays up
    svc.reader.next = reading(day=today.day, month=today.month, year=today.year, weekday=None,
                              body=" ".join("[?]" if i % 10 == 5 else w
                                            for i, w in enumerate(rec["text"].split())))
    (inbox / "extra-messy.pdf").write_bytes(scan_pdf("messy"))
    pid2 = (await svc.poll())[0]
    p2 = ctx.db.handwriting_page(pid2)
    check("an extra page with a word in ten unreadable → an extra page, counts, 90%, no day off",
          (p2["kind"], p2["status"], p2["legibility"], p2["credit"],
           ctx.db.get_timeout(t.id).until), (hw.EXTRA, hw.ACCEPTED, 0.9, None, until0))
    check_true("…the feed says why not", any(
        a[1] == "handwriting.page" and "extra page counted" in a[3] and "90% read back" in a[3]
        and "no day off — 95% needed" in a[3] for a in audits))
    v = svc.today_view()["extra"]
    check("…his strip: the same passage, last page 90%, not earned",
          (v["number"], v["today"]["pages"], v["today"]["earned"], v["today"]["last"]["legibility"],
           v["today"]["last"]["earned"], v["today"]["last"]["status"]),
          (1, 1, 0, 0.9, False, hw.ACCEPTED))
    check("…and the day's page is done (an extra page is a page)", svc.day_view()["done"], True)

    # the real thing: a day off, the next passage written, the day's limit reached
    svc.reader.next = reading(day=today.day, month=today.month, year=today.year, weekday=None,
                              body=rec["text"])
    (inbox / "extra-good.pdf").write_bytes(scan_pdf("good"))
    pid3 = (await svc.poll())[0]
    p3 = ctx.db.handwriting_page(pid3)
    t = ctx.db.get_timeout(t.id)
    check("the extra passage copied in full → a day off, the page credited to the timeout",
          (p3["kind"], p3["status"], p3["legibility"], p3["credit"], t.until),
          (hw.EXTRA, hw.ACCEPTED, 1.0, t.id, (date.fromisoformat(until0) - timedelta(days=1)).isoformat()))
    check("…in the timeout's record, by Warden, marked earned",
          (t.history[-1]["by"], t.history[-1]["change"], t.history[-1]["why"], t.history[-1].get("credit")),
          ("warden", -1, "Luke's extra page (100% read back)", True))
    check_true("…and in the feed, twice over: the timeout's line and the page's", any(
        a[1] == "timeout.credit" and "1 day off — Luke's extra page (100% read back)" in a[3]
        for a in audits) and any(
        a[1] == "handwriting.page" and "extra page counted" in a[3] and "a day off" in a[3]
        for a in audits))
    await asyncio.gather(*svc._bg)
    check("the next extra passage is written straight away, as #2",
          (svc.extra_number(), (svc.extra_record() or {}).get("n"),
           any("extra passage number 2" in c["brief"] for c in svc.writer.calls)),
          (1, 1, True))
    v = svc.today_view()["extra"]
    check("his strip: today's earned, the next passage ready for tomorrow",
          (v["today"]["earned"], v["today"]["last"]["earned"], v["number"], v["offered"]),
          (1, True, 2, True))
    check("the parent info: #2 on offer, 1 earned, 1 today",
          (svc.extra_info()["number"], svc.extra_info()["earned"], svc.extra_info()["earned_today"]),
          (2, 1, 1))
    rec2 = svc.extra_record()
    svc.reader.next = reading(day=today.day, month=today.month, year=today.year, weekday=None,
                              body=rec2["text"])
    (inbox / "extra-again.pdf").write_bytes(scan_pdf("again"))
    pid4 = (await svc.poll())[0]
    p4 = ctx.db.handwriting_page(pid4)
    check("a second perfect extra page the same day: counts, but today's day off is already earned",
          (p4["kind"], p4["status"], p4["credit"], ctx.db.get_timeout(t.id).until),
          (hw.EXTRA, hw.ACCEPTED, None, t.until))
    check_true("…and said", any(
        a[1] == "handwriting.page" and "no day off — today's 1 already earned" in a[3]
        for a in audits))
    check("…so passage #2 stays up", svc.extra_record()["text"], rec2["text"])

    # a parent's say-so, both ways
    before = len(audits)
    await svc.decide(pid3, False, "user:cliff", "not his writing")
    t = ctx.db.get_timeout(t.id)
    check("a parent throws out the credited page → the day comes back",
          (ctx.db.handwriting_page(pid3)["credit"], t.until, t.history[-1]["change"],
           t.history[-1].get("credit")), (None, until0, 1, True))
    check_true("…saying who", "thrown out by cliff" in t.history[-1]["why"]
               and any(a[1] == "timeout.change" and "thrown out by cliff" in a[3]
                       for a in audits[before:]))
    await svc.decide(pid2, True, "user:cliff", "looks fine to me")
    t = ctx.db.get_timeout(t.id)
    check("a parent counts the 90% page → the day off on their say-so",
          (ctx.db.handwriting_page(pid2)["credit"], t.until, t.history[-1]["change"]),
          (t.id, (date.fromisoformat(until0) - timedelta(days=1)).isoformat(), -1))
    check_true("…and the record says so", "counted by cliff" in t.history[-1]["why"])
    check("the credits are the pages: one today, #2 stays up",
          ([c["id"] for c in ctx.db.handwriting_credits("luke")], svc.extra_number()), ([pid2], 1))
    check("re-deciding today changes nothing: kinds and credits stay",
          (await svc.redecide_today(), ctx.db.handwriting_page(pid3)["kind"],
           ctx.db.handwriting_page(pid2)["credit"]), ([], hw.EXTRA, t.id))
    check_true("a parent's page list shows it all",
               all(k in svc.extra_info() for k in ("number", "text", "need", "earned", "earned_today")))

    # the timeout over: nothing on offer, the record kept
    await ctx.timeouts.end_timeout(t.id, "user:cliff", "done")
    v = svc.today_view()["extra"]
    check("the timeout ended → nothing on offer, today's pages still shown",
          (svc.extra_offered(), v["offered"], v["today"]["pages"], v["today"]["earned"]),
          (False, False, 3, 1))
    check("…a scan now is just a page", svc._extra_task(), None)

    # switched off in config: never offered
    off = ctx.config.handwriting.model_copy(update={
        "extra": ctx.config.handwriting.extra.model_copy(update={"enabled": False})})
    ctx.config = ctx.config.model_copy(update={"handwriting": off})
    await ctx.timeouts.start_timeout("luke", "youtube", 2, "", "user:cliff")
    check("extra.enabled false → not offered even with a timeout", svc.extra_offered(), False)


async def test_spot_service():
    print("-- spot the mistakes: every day, a gate, as many as he likes -------")
    from zoneinfo import ZoneInfo
    from warden import proofread as pr
    today = datetime.now(ZoneInfo("Europe/London")).date()
    task = HandwritingTaskConfig(kind="copy", writer="model", passages=[OWLS],
                                 start_day=today - timedelta(days=10))
    svc, inbox, ctx, audits = make_service("spot", task=task, every_days=2, min_words=0)
    svc.writer = SpotWriter()
    await svc.publish()
    check("no passage yet → mistakes_spotted_today false",
          sig(ctx, "handwriting.luke.mistakes_spotted_today"), False)

    svc.writer.fail = True
    check("written ahead with no model → nothing stored, the first visit tries again",
          (await svc.ensure_spot(today, fallback=False), svc.spot_day(today)), (None, None))
    svc.writer.fail = False

    rec = await svc.ensure_spot(today)
    ex = rec["sets"][0]
    check("a writing day: the first passage is the one he copies",
          (ex["from"], ex["text"]), ("passage", svc.passage_record(today)["text"]))
    group_of = {kind: g for g, kinds in pr.GROUPS for kind in kinds}
    check("…with four mistakes in it, one from each group (the draw is seeded by the day:"
          " a question mark is the full-stop group's too)",
          sorted(group_of[m["kind"]] for m in ex["mistakes"]),
          ["apostrophe", "capital", "comma", "full_stop"])
    check("…and two compound words to find after", sorted(x["word"] for x in ex["compounds"]),
          ["seaweed", "starfish"])
    check("…and the writer's names kept with it", ex.get("names"), ["Mia"])
    check_true("…and a line in the feed", any(
        a[1] == "handwriting.spot" and "set: 4 mistakes" in a[3]
        and "2 compound words" in a[3] for a in audits))
    v = svc.today_view()
    sv = v["spot"]
    check("his strip: the words as shown, how many of each — no answers",
          (sv["shown"], sv["total"], "fixes" in sv, "text" in sv, sv["stage"]),
          (ex["shown"], 4, False, False, "mistakes"))
    check("…and only how many: not what kinds they are, before he's checked",
          (sv["missing"], [k for k in ("kinds", "capitals", "punctuation") if k in sv]),
          ({}, []))
    check("…and not the right passage, nor its question, until he's found them",
          (v["passage"], v["question"]), ("", None))
    check_true("…nowhere in what the strip is sent", ex["text"] not in json.dumps(v))

    r = await svc.spot_check([])
    check("Check with nothing marked → not a check", (r["result"]["refused"], r["checks"]),
          ("none", 0))
    first = [m["at"][0] for m in ex["mistakes"]]
    fine = next(i for i in range(len(ex["shown"])) if all(abs(i - a) > 1 for a in first))
    r = await svc.spot_check([fine])
    check("a fine word marked → told so, by count", (r["result"]["found"],
                                                       r["result"]["extra"], r["done"]),
          (0, 1, False))
    check("…his marks come back so the screen can show them", r["marked"], [fine])
    check("…but no clue: random taps don't buy one (Cliff, 2026-11-09)",
          (r["missing"], r["hint"], r["clue_at"]), ({}, [], 2))
    r = await svc.spot_check(first[:1])
    check("one found of four — still under half, still no clue",
          (r["result"]["found"], r["missing"], r["hint"]), (1, {}, []))
    r = await svc.spot_check(first[:2])
    check("two found — half: the clue is the kinds of the other two",
          (r["result"]["found"], r["missing"]), (2, pr.tell({"mistakes": ex["mistakes"][2:]})))
    check_true("…and, 3 checks in, the sentences still holding one are shaded",
               r["hint"] and all(any(s[0] <= m["i"] <= s[1] for s in r["hint"])
                                 for m in ex["mistakes"][2:]))
    r = await svc.spot_check([fine])
    check("back to a random tap: the clue goes with it",
          (r["missing"], r["hint"]), ({}, []))
    check("clue_at: half, rounded up", [pr.clue_at(n) for n in (1, 2, 3, 4, 5)],
          [1, 1, 2, 2, 3])
    try:
        await svc.spot_check(first, day=(today - timedelta(days=1)).isoformat())
        check("yesterday's screen → SpotStale", False, True)
    except hw.SpotStale:
        check("yesterday's screen → SpotStale", True, True)
    try:
        await svc.spot_check(first, k=5)
        check("a replaced passage → SpotStale", False, True)
    except hw.SpotStale:
        check("a replaced passage → SpotStale", True, True)
    check("(neither counted as a check)", svc.spot_view()["checks"], 4)

    r = await svc.spot_check(first, day=today.isoformat(), k=0, stage="mistakes")
    check("all the mistakes found → on to the compound words, not done yet",
          (r["result"]["done"], r["stage"], r["done"], r["compound_total"]),
          (True, "compounds", False, 2))
    check("…the gate still shut", sig(ctx, "handwriting.luke.mistakes_spotted_today"), False)
    check("…now the words are the right ones, with the fixes shown",
          (r["shown"], len(r["fixes"])), (ex["text"].split(), 4))
    try:
        await svc.spot_check(first, stage="mistakes")
        check("a check from a screen still on the mistakes → SpotStale", False, True)
    except hw.SpotStale:
        check("a check from a screen still on the mistakes → SpotStale", True, True)
    right_words = ex["text"].split()
    comp_at = [x["i"] for x in ex["compounds"]]
    r = await svc.spot_check([right_words.index("jar")], stage="compounds")
    check("a word that isn't compound → told so, by count",
          (r["result"]["found"], r["result"]["extra"], r["done"]), (0, 1, False))
    r = await svc.spot_check(comp_at, stage="compounds")
    check("all found → done", (r["result"]["done"], r["done"]), (True, True))
    check_true("…the compound words shown split into their parts",
               {(x["word"], tuple(x["parts"])) for x in r["compounds"]}
               == {("starfish", ("star", "fish")), ("seaweed", ("sea", "weed"))})
    check("…the gate opens", sig(ctx, "handwriting.luke.mistakes_spotted_today"), True)
    check("…passages_spotted_today 1", sig(ctx, "handwriting.luke.passages_spotted_today"), 1)
    check_true("…he's shown the fixes and why",
               len(r["fixes"]) == 4 and all(f["why"] and f["right"] for f in r["fixes"]))
    # the why is made afresh when shown: a START on "On" is one reason, on "Mia" two
    saved = svc.spot_day(today)
    words_ = saved["sets"][0]["text"].split()
    mia_i = words_.index("Mia") if "Mia" in words_ else None
    saved["sets"][0]["mistakes"][0].update(kind=pr.START, i=0, why="(old wording)")
    svc._save_spot(saved)
    check("…explained afresh from the right text, not the stored wording",
          svc.spot_view()["fixes"][0]["why"], pr.explain(pr.START, words_, 0, {"Mia"}))
    check_true("(the passage has Mia mid-sentence, so she's known as a name)", mia_i)
    v = svc.today_view()
    check("…and now the right passage to copy, with its question",
          (v["passage"], v["question"]), (ex["text"], ex["question"]))
    check_true("…the feed says how it went", any(
        a[1] == "handwriting.spot" and "found all 4 mistakes in 5 tries" in a[3]
        and "with a clue" in a[3] and "nothing changed" not in a[3]
        and "found all 2 compound words in 2 tries" in a[3] for a in audits))
    r = await svc.spot_check([fine])
    check("checking a finished one changes nothing", (r["result"], r["checks"]), (None, 5))

    r = await svc.spot_new()
    check("another passage: a new one, not done, numbered 2",
          (r["sets"], r["k"], r["done"], r["from"]), (2, 1, False, "extra"))
    new = svc.spot_day(today)["sets"][1]
    check_true("…fresh text, fresh mistakes", new["text"] != ex["text"])
    check_true("…written by the model, with a question in case he copies it",
               new["by"] == "model" and new.get("question"))
    check("…the day's tick stays", sig(ctx, "handwriting.luke.mistakes_spotted_today"), True)
    check("…and the strip hides the new one's answers again", svc.today_view()["passage"], "")
    pid = svc._record(hw.InboxFile("x.pdf", 1, 1.0), hw.SKIPPED)
    check("a page scanned now is checked against the passage on his strip",
          ctx.db.handwriting_page(pid)["passage"], new["text"])
    await svc.spot_check([m["at"][-1] for m in new["mistakes"]])
    await svc.spot_check([x["at"][-1] for x in new["compounds"]])
    check("finishing a second → passages_spotted_today 2",
          sig(ctx, "handwriting.luke.passages_spotted_today"), 2)
    check("…and a parent sees both, every check",
          [len(s["checks"]) for s in svc.spot_info(today)["sets"]], [5, 1])
    hist = svc.spot_attempts()
    p0, p1 = hist[0]["passages"]
    check("…and his attempts, passage by passage: today's two, both done",
          (hist[0]["day"], hist[0]["done"], p0["status"], p1["status"]),
          (today.isoformat(), 2, "done", "done"))
    check("…the first: 5 tries at the mistakes, the first finding none, with a clue",
          {k2: p0["mistakes"][k2] for k2 in ("tries", "repeats", "first", "finished", "clue")},
          {"tries": 5, "repeats": 0, "first": {"found": 0, "extra": 1}, "finished": True,
           "clue": True})
    check("…then 2 at the compound words, no clue (1 of 2 found was never 'not all')",
          {k2: p0["compounds"][k2] for k2 in ("tries", "total", "finished", "clue")},
          {"tries": 2, "total": 2, "finished": True, "clue": False})
    check("…the second: each on the first try",
          (p1["mistakes"]["tries"], p1["compounds"]["tries"]), (1, 1))
    svc.cfg.spot.new_per_day = 1
    r = await svc.spot_new()
    check("past new_per_day model-written, they come from the list",
          svc.spot_day(today)["sets"][-1]["by"], "file")
    check_true("the writer was told what the day's other passage was about",
               "shells 1" in svc.writer.calls[-1]["recent"])
    check("midnight: a new day starts with nothing found", svc.spotted(today + timedelta(1)), 0)

    # a day off: yesterday's page counted, so today's passage is just for spotting
    svc2, _, ctx2, _ = make_service("spot-off", task=task, every_days=2, min_words=0)
    svc2.writer = SpotWriter()
    ctx2.db.add_handwriting_page(subject="luke", day=(today - timedelta(days=1)).isoformat(),
                                 seen_at="x", file="y.pdf", status=hw.ACCEPTED,
                                 decided_by="warden")
    rec2 = await svc2.ensure_spot(today)
    check("a day off: a passage just for spotting (the page stays every other day)",
          (svc2.day_view()["due"], rec2["sets"][0]["from"]), (False, "extra"))
    check("…and the gate still waits for it",
          (await svc2.publish(), sig(ctx2, "handwriting.luke.mistakes_spotted_today"))[1],
          False)
    svc2.writer.fail = True
    svc2.cfg.spot.new_per_day = 10
    r = await svc2.spot_new()
    check("model down → another passage from the list", svc2.spot_day(today)["sets"][-1]["by"],
          "file")


def test_attempts():
    print("-- his attempts at a step: tries, repeats, clues ---------------------")
    from warden import proofread as pr

    def c(sec, found, extra, marked):
        return {"at": f"2026-11-09T16:{sec // 60:02d}:{sec % 60:02d}+00:00", "found": found,
                "extra": extra, "marked": marked}
    # 9 Nov 2026, much as he did it: the same marks pressed again and again
    checks = [c(0, 1, 3, [10, 29, 35, 38])] + [c(60 + i, 2, 2, [9, 20, 32, 38])
                                               for i in range(13)]
    checks += [c(130, 3, 0, [13, 20, 38]), c(131, 3, 0, [38, 20, 13]),
               c(155, 4, 0, [13, 20, 25, 38])]
    a = pr.attempts(checks, 4, hint_after=3)
    check("13 presses on the same marks are 1 try and 12 repeats; the same marks in "
          "another order are a repeat too — 4 tries, 13 repeats in all",
          (a["tries"], a["repeats"]), (4, 13))
    check("…first try's score, best, finished, how long",
          (a["first"], a["best"], a["finished"], a["seconds"]),
          ({"found": 1, "extra": 3}, 4, True, 155))
    check("…a check that found half (2 of 4) earned the kinds: a clue", a["clue"], True)
    check("the compound step gets no kinds, only the shaded sentence from hint_after",
          pr.attempts(checks[:2], 4, hint_after=3, kinds=False)["clue"], False)
    check("…which the third check would earn",
          pr.attempts(checks[:3], 4, hint_after=3, kinds=False)["clue"], True)
    check("all found but a fine word marked too: not finished, and no clue (none left)",
          {k: v for k, v in pr.attempts([c(0, 4, 1, [1, 2, 3, 4, 5])], 4).items()
           if k in ("finished", "clue", "best")},
          {"finished": False, "clue": False, "best": 4})
    check("no checks: no tries, no first, no time",
          (pr.attempts([], 4)["tries"], pr.attempts([], 4)["first"],
           pr.attempts([], 4)["seconds"]), (0, None, None))
    check("one check that finds them all: 1 try, no time to speak of",
          (pr.attempts([c(5, 4, 0, [1, 2, 3, 4])], 4)["tries"],
           pr.attempts([c(5, 4, 0, [1, 2, 3, 4])], 4)["seconds"]), (1, 0))


async def test_spot_attempts():
    print("-- a parent tracking his attempts: how each passage ended ---------------")
    from zoneinfo import ZoneInfo
    today = datetime.now(ZoneInfo("Europe/London")).date()
    svc, _, ctx, _ = make_service("attempts", min_words=0)

    def ex(k, checks=(), done=False, comps=1, cchecks=()):
        return {"k": k, "from": "extra", "by": "model", "title": f"t{k}",
                "mistakes": [{"i": 0}] * 4, "compounds": [{"word": "x"}] * comps,
                "checks": list(checks), "compound_checks": list(cchecks),
                "made_at": "2026-11-09T16:00:00+00:00",
                "mistakes_at": "2026-11-09T16:05:00+00:00" if done else None,
                "done_at": "2026-11-09T16:06:00+00:00" if done else None}
    tried = {"at": "2026-11-09T16:01:00+00:00", "found": 1, "extra": 0, "marked": [3]}
    win = {"at": "2026-11-09T16:05:00+00:00", "found": 4, "extra": 0, "marked": [1, 2, 3, 4]}
    cwin = {"at": "2026-11-09T16:06:00+00:00", "found": 1, "extra": 0, "marked": [7]}
    yday = today - timedelta(days=1)
    svc._save_spot({"day": yday.isoformat(), "sets": [
        ex(0), ex(1, [tried]), ex(2, [tried, win], True, cchecks=[cwin]), ex(3, [tried])]})
    svc._save_spot({"day": today.isoformat(), "sets": [ex(0, [tried]), ex(1, comps=0)]})
    old = today - timedelta(days=20)
    svc._save_spot({"day": old.isoformat(), "sets": [ex(0)]})
    days = svc.spot_attempts()
    check("newest first, only the days asked for",
          [d["day"] for d in days], [today.isoformat(), yday.isoformat()])
    check("yesterday: skipped untried, left after a try, done, and the last not finished",
          [p["status"] for p in days[1]["passages"]], ["skipped", "left", "done", "unfinished"])
    check("…one done", days[1]["done"], 1)
    check("today: tried and moved on, then the new one not tried yet",
          [p["status"] for p in days[0]["passages"]], ["left", "untried"])
    check("the done one: 2 tries at the mistakes, 1 at the compound words",
          (days[1]["passages"][2]["mistakes"]["tries"],
           days[1]["passages"][2]["compounds"]["tries"]), (2, 1))
    check("a passage with no compound words has None for that step, not zero tries",
          days[0]["passages"][1]["compounds"], None)
    check("the still-going one: today's last, tried, not done",
          (await _going(svc, today))["status"], "going")


async def _going(svc, today):
    rec = svc.spot_day(today)
    rec["sets"] = rec["sets"][:1]
    svc._save_spot(rec)
    return svc.spot_attempts()[0]["passages"][0]


async def test_kent_questions():
    print("-- towards the Kent Test: the question takes turns -----------------")
    check("find, meaning, opposite, find…", [hw.question_kind(k) for k in range(4)],
          ["find", "meaning", "opposite", "find"])
    data = {"passage": OWLS, "title": "owls", "question": "Find and copy one word that "
            "means very old.", "answer": "ancient", "answer_words": ["ancient"]}
    rec, why = hw.check_written(data, len(OWLS.split()), "meaning")
    check("a vocabulary question answered by a word in the passage is usable",
          (why, rec and rec["ask"]), ("", "meaning"))
    bad = {**data, "question": "Which word means ancient?"}
    check("a question that says its own answer is not",
          hw.check_written(bad, len(OWLS.split()), "meaning")[1],
          "the question contains its own answer")
    seen = {}

    class Compiler:
        def has_llm(self):
            return True

        async def complete_json(self, system, user, **k):
            seen["system"] = system
            return data

    ctx = types.SimpleNamespace(compiler=Compiler(), settings=types.SimpleNamespace(
        eval_model="m", llm_model="m"))
    out = await hw.PassageWriter(ctx).write(1, len(OWLS.split()), [], [], "opposite")
    check_true("the writer is asked for the kind of question it's that passage's turn for",
               "means the opposite of" in seen["system"] and out["ask"] == "opposite")
    check_true("…and told what it's working towards",
               "Kent Test" in seen["system"] and "{ask}" not in seen["system"])


async def main():
    test_proofread()
    test_attempts()
    await test_spot_attempts()
    await test_kent_questions()
    await test_spot_service()
    await test_extra()
    test_assess()
    test_parse()
    await test_watcher()
    await test_settle()
    await test_no_reader_and_parents()
    test_copy()
    test_date_only()
    await test_date_only_service()
    await test_housekeeping()
    await test_every_other_day()
    await test_passage_rotation()
    test_marking()
    await test_model_passages()
    test_inboxes()
    await test_numbers_gate()
    test_api()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    if FAIL:
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
