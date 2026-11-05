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
    check("…carries the numbers target", body["numbers"]["target"], 10)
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


async def main():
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
