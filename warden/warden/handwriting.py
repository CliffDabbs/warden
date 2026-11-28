"""Handwriting pages — a page Luke writes by hand, scans, and Warden reads.

The scanner saves into a folder (`handwriting.inbox`: a local path or an SMB share).
Warden watches it, reads each new page once with Claude vision, and then decides — in
code, not in the model — whether the page counts:

  * **today's date is written at the top** (read day-first, as dates are written in
    England; the year may be left off). This is always the gate.
  * and, only when `writing_decides` is on, the writing itself: it is handwriting, there
    is enough of it (copy mode: enough of the passage, and it IS the passage; free mode:
    `min_words`, not the same word over and over), and it is not the same writing as a
    page that already counted on an earlier day.

With `writing_decides` off — the household's setting from 2026-10-19, "the fact it's
done is enough for now" — the writing checks still run and are recorded with the page
for a parent to see ("writing not checked for now — 12 words written, the passage
has 48"), but a page with today's date at the top counts.

## The model reads, this module decides

The same split as the Numbers page. Claude is asked what is on the page — the date as
written and as a day/month/year, which line it is on, a transcript — and is never told
today's date, nor (in copy mode) what he was meant to copy. A reader told the answer it
is checking tends to find it. Everything that turns a reading into "counts" or "doesn't"
is plain Python below (`assess`), and is what the tests pin.

## Legibility is recorded, never a gate on the page

"It's doing it that counts." The model transcribes and writes `[?]` for each word it
cannot read with confidence; legibility is the share of words it could read. In copy
mode it is instead how much of the passage Warden could read back — in order, a
seven-year-old's spelling forgiven (`coverage`), because it measures "can it be read",
not "is it spelt right". Either way it is a trend line for a parent, published as a
signal for completeness, and no rule should gate on it — a seven-year-old's hand read
by a model is a soft measurement. The one thing it does decide is below: whether an
EXTRA page earns its day off.

## Extra credit — an A4 page for a day off a timeout (2026-11-16)

While a timeout (timeouts.py) stands for him, his strip also offers a LONGER passage —
about an A4 side, `extra.words` — to copy out for a day off it. "He must achieve 95%
legibility on it for it to count": a page that is that passage, dated like any other,
with at least `extra.legibility` of it read back, takes `extra.days_off` off every
timeout standing for him (`Timeouts.credit`), `extra.per_day` times a day at most.
Warden tells an extra page from the daily one by which passage the writing matches
(`assess` → `kind`), so he scans it like any other page and nothing has to be pressed;
an extra page counts as the day's page too — it is more writing, not less. One extra
passage at a time, written by the model and kept (kv `handwriting:extra:<subject>:<n>`,
`n` = pages that have earned a day so far): a page that falls short leaves the same
passage up to try again, one that earns it brings the next. A parent's "Count it" on an
extra page earns the day on their say-so; "Doesn't count" on one that had, gives it
back. The daily page's rules are untouched by any of this.

## When it can't decide, a parent does

No API key, or a failed call: the page waits for a parent (`needs_review`) rather
than counting. A file that won't open is `unreadable_file`, and a missing or wrong date
is a verdict like any other — Luke is told why and can rescan, and a parent can still
press "Count it". A parent can accept or reject any page from the
Numbers tab — including one the model misread — and that decision is the page's status.

## What a rule sees

    handwriting.<subject>.up_to_date        bool    THE GATE: a page today, or not due
    handwriting.<subject>.page_due_today    bool    a page is needed today (every_days)
    handwriting.<subject>.page_done_today   bool    a page counted today
    handwriting.<subject>.pages_today       number  pages scanned today, any outcome
    handwriting.<subject>.legibility_today  number  best legibility today (0-1), or null
    handwriting.<subject>.page_problem      string  why today's page didn't count
    handwriting.<subject>.mistakes_spotted_today  bool    found every mistake in a
                                                          passage today (EVERY day)
    handwriting.<subject>.passages_spotted_today  number  passages he's done that for

`every_days: 2` is "every other day": a page that counts today covers tomorrow too, so
`up_to_date` stays true through tomorrow and he is due again the day after. Doing one
on a day he isn't due simply moves the next one along.

A rule watching `up_to_date` is woken by the bus the moment it flips, so screens come
on when the page lands rather than at the rule's next look.

## Copy mode

`task.kind: copy` sets a passage (from `task.passages` and `task.passages_file`): the
next one after each writing day that counted, shown on the Numbers tab. A page then
counts only if it IS the passage — enough of its words written (`copy_share`) and
enough of them recognisably there, in order (`copy_match`) — when `writing_decides` is
on. Added on 2026-10-19 after the first real free-writing page was his name,
twenty-nine times: plenty of words, no writing. Free mode got a matching check of its
own (`SAME_WORDS`). The same day the household chose to let the date alone decide for
now, so these are measured and shown rather than enforced.

## Passages the model writes, a little longer each time

`task.writer: model` (2026-10-28): each writing day's passage is written fresh by the
model at that day's length — `start_words` on `start_day`, and `grow_words` more for
every writing day that has counted since, with no ceiling. "Small increments, but
building." It is written once, the first time it is needed, and kept (in kv, by its
place in the sequence), so it doesn't change under him during the day and a scan is
checked against the text he was shown. The list in `passages_file` becomes the style
guide, and the fallback when no model answers.

With it comes one comprehension question, shown under the passage. He answers it on
the page under his copy, the reader returns that answer separately from the copy
(still without being told the question), and `mark_answer` — code — marks it against
the accepted answers the model listed when it wrote the passage. Spelling is forgiven,
the meaning isn't. For now it is marked and shown, and decides nothing
(`question_decides`).

## Towards the Kent Test

From 2026-11-08 the writing works towards the Kent Test (the 11+, start of Year 6):
its English and verbal reasoning — comprehension, spelling, punctuation and grammar,
vocabulary. So the writer varies the kind of writing, puts in a few ambitious words he
can work out from the sentence, and punctuates properly; and the question takes turns
(`QUESTION_KINDS`) between finding something in the passage and the two vocabulary
questions verbal reasoning is built on — "find a word that means…" and "…the opposite
of…". All three are answered with a word from the passage, so code can still mark it.

## Spot the mistakes — every day

Also from 2026-11-08, and a gate: every day he finds the mistakes put into a passage
— at least one capital letter, at least one piece of punctuation (proofread.py makes
them, in code) — by tapping the words on his strip. On a writing day it is the passage
he then copies, the right way; on a day off it is one just for spotting, so the page
stays every other day while this is daily. Until he has found them, his strip gets
the passage only as shown, with the mistakes in: the right text, and its question,
would be the answers. "Another passage" gives him a new one, with new mistakes,
whenever he likes — the day's tick is any one finished — and a page he scans is
checked against whichever passage his strip is showing.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import difflib
import hashlib
import json
import logging
import math
import os
import re
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Optional, Protocol

from . import challenge, proofread

log = logging.getLogger("warden.handwriting")

# ── statuses ─────────────────────────────────────────────────────────────────
ACCEPTED = "accepted"            # counts — by Warden's reading or a parent's say-so
READING = "reading"              # in flight
NEEDS_REVIEW = "needs_review"    # Warden could not decide; waiting for a parent
NOT_HANDWRITING = "not_handwriting"
DATE_MISSING = "date_missing"
DATE_WRONG = "date_wrong"
DATE_NOT_AT_TOP = "date_not_at_top"
TOO_LITTLE = "too_little"
REPEAT = "repeat"
SAME_WORDS = "same_words"        # free mode: the same word over and over
NOT_PASSAGE = "not_passage"      # copy mode: whatever it is, it isn't today's passage
ANSWER_MISSING = "answer_missing"  # question_decides: no answer under the copy
ANSWER_WRONG = "answer_wrong"    # question_decides: an answer, not the right one
UNTIDY = "untidy"                # quality.decides: not written neatly enough
UNREADABLE_FILE = "unreadable_file"
REJECTED = "rejected"            # a parent said no
DUPLICATE = "duplicate"          # the same file again, byte for byte — ignored
SKIPPED = "skipped"              # already in the folder when Warden started watching it

# Verdicts made by assess() from a stored reading — the ones a restart re-makes under
# the current config (see HandwritingService.redecide_today).
FROM_READING = (ACCEPTED, NOT_HANDWRITING, DATE_MISSING, DATE_WRONG, DATE_NOT_AT_TOP,
                TOO_LITTLE, REPEAT, SAME_WORDS, NOT_PASSAGE, ANSWER_MISSING, ANSWER_WRONG,
                UNTIDY)

STATUSES = (ACCEPTED, READING, NEEDS_REVIEW, NOT_HANDWRITING, DATE_MISSING, DATE_WRONG,
            DATE_NOT_AT_TOP, TOO_LITTLE, REPEAT, SAME_WORDS, NOT_PASSAGE, ANSWER_MISSING,
            ANSWER_WRONG, UNTIDY, UNREADABLE_FILE, REJECTED, DUPLICATE, SKIPPED)

# How an answer to the passage's question was marked (mark_answer).
RIGHT, NOT_RIGHT, NO_ANSWER = "right", "not_right", "missing"

WAITING = "Waiting for a grown-up to look at it."
NO_PAGE = "No page scanned yet today."

EXTENSIONS = {".pdf", ".jpg", ".jpeg", ".png", ".tif", ".tiff"}
MAX_FILE_BYTES = 60 * 1024 * 1024
MAX_SIDE = 1568                  # px, long side — what the vision model reads at best
MAX_DEPTH = 2                    # subfolders a scanner might file things into
MAX_READS = 3                    # automatic re-reads after a failed call
RETRY_AFTER = timedelta(minutes=10)
REPEAT_LOOKBACK_DAYS = 30

MONTHS = {m: i for i, m in enumerate(
    ("january february march april may june july august september october november "
     "december").split(), 1)}
MONTHS.update({k[:3]: v for k, v in list(MONTHS.items())})
MONTHS["sept"] = 9


# ── the inbox ────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class InboxFile:
    name: str                    # path relative to the inbox, forward slashes
    size: int
    mtime: float


class Inbox(Protocol):
    def describe(self) -> str: ...
    def list(self) -> list[InboxFile]: ...
    def read(self, name: str) -> bytes: ...


def _walk_into(folder: str) -> bool:
    """Not the NAS's own housekeeping: a QNAP share carries `@Recycle` (deleted files)
    and `@Recently-Snapshot` (copies of everything), Samba `#recycle`, Windows `$...`.
    Reading those would bring deleted and duplicate scans back as new pages."""
    return not folder.startswith((".", "@", "#", "$"))


def _wanted(name: str) -> bool:
    base = name.rsplit("/", 1)[-1]
    return (not base.startswith((".", "~"))
            and Path(base).suffix.lower() in EXTENSIONS)


class LocalInbox:
    """A folder on this machine (or a share already mounted into the container)."""

    def __init__(self, root: str) -> None:
        self.root = Path(root)

    def describe(self) -> str:
        return str(self.root)

    def list(self) -> list[InboxFile]:
        if not self.root.is_dir():
            raise FileNotFoundError(f"no such folder: {self.root}")
        out: list[InboxFile] = []

        def walk(d: Path, depth: int) -> None:
            for e in os.scandir(d):
                if e.is_dir(follow_symlinks=False):
                    if depth < MAX_DEPTH and _walk_into(e.name):
                        walk(Path(e.path), depth + 1)
                elif e.is_file():
                    rel = Path(e.path).relative_to(self.root).as_posix()
                    if _wanted(rel):
                        st = e.stat()
                        out.append(InboxFile(rel, st.st_size, st.st_mtime))
        walk(self.root, 0)
        return out

    def read(self, name: str) -> bytes:
        p = (self.root / name).resolve()
        if self.root.resolve() not in p.parents:
            raise ValueError("outside the inbox")
        return p.read_bytes()


class SmbInbox:
    """A folder on a Windows/Samba share, read in-process (smbprotocol).

    In-process rather than a CIFS mount on the container on purpose: a mount that
    cannot be made stops the container starting, and this container is the house's
    parental control. Here a NAS that is down is a failed poll and a line on the page.
    """

    def __init__(self, url: str, username: str, password: str) -> None:
        m = re.match(r"^smb://([^/]+)/([^/]+)(/.*)?$", url.strip())
        if not m:
            raise ValueError(f"not an smb://host/share/folder address: {url!r}")
        self.host, self.share = m.group(1), m.group(2)
        self.sub = [p for p in (m.group(3) or "").split("/") if p]
        self.username, self.password = username, password
        self._registered = False

    def describe(self) -> str:
        return "/".join([f"smb://{self.host}", self.share, *self.sub])

    def _unc(self, *parts: str) -> str:
        return "\\\\" + "\\".join([self.host, self.share, *self.sub, *parts])

    def _session(self):
        import smbclient
        if not self._registered:
            smbclient.register_session(self.host, username=self.username or None,
                                       password=self.password or None,
                                       connection_timeout=15)
            self._registered = True
        return smbclient

    def list(self) -> list[InboxFile]:
        smb = self._session()
        out: list[InboxFile] = []

        def walk(parts: list[str], depth: int) -> None:
            for e in smb.scandir(self._unc(*parts)):
                if e.is_dir():
                    if depth < MAX_DEPTH and _walk_into(e.name):
                        walk([*parts, e.name], depth + 1)
                elif e.is_file():
                    rel = "/".join([*parts, e.name])
                    if _wanted(rel):
                        st = e.stat()
                        out.append(InboxFile(rel, st.st_size, st.st_mtime))
        try:
            walk([], 0)
        except Exception:
            self._registered = False          # a dropped session re-registers next time
            with contextlib.suppress(Exception):
                smb.reset_connection_cache()
            raise
        return out

    def read(self, name: str) -> bytes:
        smb = self._session()
        parts = [p for p in name.split("/") if p and p != ".."]
        with smb.open_file(self._unc(*parts), mode="rb") as f:
            return f.read()


def open_inbox(cfg, env=os.environ) -> Optional[Inbox]:
    where = (cfg.inbox or "").strip()
    if not where:
        return None
    if where.lower().startswith("smb://"):
        return SmbInbox(where, env.get(cfg.username_env, ""), env.get(cfg.password_env, ""))
    return LocalInbox(where)


# ── passages (copy mode) ─────────────────────────────────────────────────────
CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"


def load_passages(task) -> list[str]:
    """`task.passages`, then each paragraph of `task.passages_file` (# lines ignored).

    Read on every call: the file is small, and a parent adding a passage should not
    have to restart anything for it to appear.
    """
    out = [" ".join(p.split()) for p in (task.passages or []) if p and p.strip()]
    if getattr(task, "passages_file", ""):
        f = Path(task.passages_file)
        f = f if f.is_absolute() else CONFIG_DIR / f
        try:
            text = f.read_text(encoding="utf-8")
        except OSError as e:
            log.warning("could not read the passages file %s: %s", f, e)
            text = ""
        for block in re.split(r"\n\s*\n", text):
            lines = [ln.strip() for ln in block.splitlines()
                     if ln.strip() and not ln.lstrip().startswith("#")]
            if lines:
                out.append(" ".join(" ".join(lines).split()))
    return out


# ── turning a scan into something to read ───────────────────────────────────
def render_page(data: bytes, name: str) -> tuple[bytes, int]:
    """First page of a PDF or image → a greyscale JPEG at reading size, + page count."""
    import fitz

    ext = Path(name).suffix.lower().lstrip(".")
    ft = {"jpg": "jpeg", "tif": "tiff"}.get(ext, ext)
    with fitz.open(stream=data, filetype=ft) as doc:
        if doc.page_count < 1:
            raise ValueError("the file has no pages")
        page = doc[0]
        r = page.rect
        if r.width <= 0 or r.height <= 0:
            raise ValueError("the page has no size")
        zoom = MAX_SIDE / max(r.width, r.height)
        pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), colorspace=fitz.csGRAY)
        return pix.tobytes("jpeg", jpg_quality=80), doc.page_count


# ── the reader (vision) ──────────────────────────────────────────────────────
_SYSTEM = (
    "You are reading a scanned page of handwriting by a child of about seven, in "
    "England. Report what is on the page. You are not marking it and nobody is told "
    "your answer directly, so do not be generous or harsh — just read.\n\n"
    "Reply with JSON only:\n"
    "{\n"
    '  "handwritten": true,      // is this a page of handwriting at all? false for '
    "print, a blank page, a drawing, or a photo of something else\n"
    '  "date": {                 // null if there is no date anywhere on the page\n'
    '    "text": "Friday 3rd October 2026",   // exactly as written\n'
    '    "day": 3, "month": 10,  // numbers. Dates in England are written day first: '
    "3/10 is the 3rd of October\n"
    '    "year": 2026,           // null if no year is written; a two-digit year as '
    "written (26)\n"
    '    "weekday": "Friday",    // null if not written\n'
    '    "line": 1               // which line of writing it is on, counting from the '
    "top of the page\n"
    "  },\n"
    '  "lines": 12,              // lines of writing on the page, the date included\n'
    '  "body": "...",            // everything written EXCEPT the date and the answer '
    "below, line breaks kept. Spell words as the child wrote them. Put [?] in place of "
    "any word you cannot read with confidence — one [?] per word\n"
    '  "answer": null,           // the child may end with an answer to a question, '
    'usually on its own line starting "Answer" or "A:". That answer exactly as written, '
    'spelling kept, without the word "Answer" — and leave it out of body. null if there '
    "is none\n"
    '  "notes": ""               // anything odd: a crossed-out date, more than one '
    "date, the page upside down or cut off\n"
    "}"
)


class PageReader:
    """One vision call per page. Never told today's date or what was set to copy."""

    def __init__(self, ctx) -> None:
        self.ctx = ctx

    def model(self) -> str:
        s = self.ctx.settings
        return s.vision_model or s.judge_model or s.eval_model or s.llm_model

    def available(self) -> tuple[bool, str]:
        s = self.ctx.settings
        if (s.llm_backend or "auto").lower() == "off":
            return False, "WARDEN_LLM=off"
        if not s.anthropic_api_key:
            return False, "no ANTHROPIC_API_KEY (reading a page needs the API, not the CLI)"
        return True, ""

    async def read(self, jpeg: bytes) -> tuple[dict[str, Any], str]:
        """→ (reading, llm ref). Raises on a failed call or a reply with no JSON."""
        from anthropic import AsyncAnthropic

        content = [
            {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                         "data": base64.b64encode(jpeg).decode("ascii")}},
            {"type": "text", "text": "Read this page."},
        ]
        client = AsyncAnthropic(api_key=self.ctx.settings.anthropic_api_key)
        started = time.perf_counter()
        payload, usage, failure, ref = "", None, "", ""
        try:
            resp = await client.messages.create(
                model=self.model(), max_tokens=4000, system=_SYSTEM,
                messages=[{"role": "user", "content": content}])
            payload = "".join(b.text for b in resp.content
                              if getattr(b, "type", None) == "text")
            usage = {"input_tokens": getattr(resp.usage, "input_tokens", None),
                     "output_tokens": getattr(resp.usage, "output_tokens", None)}
        except Exception as e:
            failure = f"{type(e).__name__}: {e}"
            raise
        finally:
            ref = await self._journal(len(jpeg), payload, started, usage, failure)
        return parse_reading(payload), ref

    async def _journal(self, size, response, started, usage, failure) -> str:
        try:
            from .models import LlmCall
            call_id = await self.ctx.record_llm(LlmCall(
                purpose="handwriting:read-page", backend="anthropic-api",
                model=self.model(), system=_SYSTEM,
                prompt=f"[scanned page — jpeg, ~{size // 1024} KB]\n\nRead this page.",
                response=response, ok=not failure, error=failure,
                ms=int((time.perf_counter() - started) * 1000),
                input_tokens=(usage or {}).get("input_tokens"),
                output_tokens=(usage or {}).get("output_tokens")))
            return f"llm:{call_id}" if call_id else ""
        except Exception:
            log.exception("could not journal the page read")
            return ""


# ── the grader (how neatly it is written) ───────────────────────────────────
# A second look at the same scan, asked a different question: not "what does it say?"
# but "how is it written?". Five things a teacher would look at, each on a 0-4 scale
# with a description for every step — a model asked for "a mark out of ten" drifts, one
# asked "do several lines slope noticeably?" mostly doesn't. Calibrated on his first
# twenty pages (2026-11-28): two reads of the same page landed within a point of each
# other out of twenty on eighteen of them, and the pages a parent would call his
# scruffiest came out lowest. It is still a soft measurement, so the page's score is
# the mean of `quality.reads` reads, and a parent's "Count it" always wins.
CRITERIA = ("lines", "size", "spacing", "formation", "tidiness")
_GRADER_SYSTEM = (
    "You are looking at a scanned page of handwriting by a child of about seven, in "
    "England, usually on plain unlined paper. Judge only HOW IT IS WRITTEN — the "
    "handwriting itself — not what it says, not the spelling, not the punctuation. "
    "Nobody is told your answer directly, so be neither kind nor harsh: say what is on "
    "the page.\n\n"
    "Give each of these a whole number from 0 to 4, using the descriptions:\n\n"
    "lines — do the lines of writing run straight and level across the page?\n"
    "  4 every line straight and level, evenly spaced\n"
    "  3 mostly straight; a line or two drifts a little\n"
    "  2 several lines slope or wave noticeably\n"
    "  1 most lines slope, curve or run into each other\n"
    "  0 no lines to speak of: writing wanders over the page\n\n"
    "size — are the letters a steady size, with tall letters (b d h k l t) taller than "
    "small ones (a c e m n o) and tails (g j p q y) hanging below?\n"
    "  4 steady throughout, tall and small letters clearly different\n"
    "  3 mostly steady, the odd letter too big or too small\n"
    "  2 size changes noticeably from word to word\n"
    "  1 size changes within most words; tall and small letters look alike\n"
    "  0 no consistency at all\n\n"
    "spacing — is there a clear gap between words, with the letters of each word kept "
    "together?\n"
    "  4 every word stands clear of the next\n"
    "  3 nearly all words clear; a few run together\n"
    "  2 many words run together or letters drift apart\n"
    "  1 hard to tell where most words begin and end\n"
    "  0 one unbroken string\n\n"
    "formation — are the letters properly formed: recognisable on their own, closed "
    "where they should be closed, lower-case letters not swapped for capitals in the "
    "middle of words, none back to front?\n"
    "  4 nearly every letter well formed\n"
    "  3 most well formed; a few malformed or capitals mid-word\n"
    "  2 many letters malformed, though words can still be made out\n"
    "  1 most letters malformed; words are guessed from context\n"
    "  0 unreadable\n\n"
    "tidiness — crossings-out, scribbles, writing over the top of other writing, "
    "smudges.\n"
    "  4 none, or one neat correction\n"
    "  3 two or three small corrections\n"
    "  2 several crossings-out or one big scribble\n"
    "  1 crossings-out throughout\n"
    "  0 more mess than writing\n\n"
    "A page with almost nothing written on it (under about ten words) scores 0 for "
    "everything.\n\n"
    "Reply with JSON only:\n"
    '{"lines": 0, "size": 0, "spacing": 0, "formation": 0, "tidiness": 0, "notes": ""}'
)
# What he is told to work on, by which of the five came out lowest. Written here, not
# by the model: the same weakness gets the same words every time, and they are words
# a seven-year-old can act on.
TIPS = {
    "lines": "Keep each line of writing straight and level across the page — lined "
             "paper, or a ruler under the line you're writing, helps.",
    "size": "Make your tall letters (like b, d, h, k, l and t) clearly taller than your "
            "small ones, and keep the small ones all the same size.",
    "spacing": "Leave a finger space between words, and keep the letters of each word "
               "together.",
    "formation": "Take your time over each letter so it looks the way it should — and "
                 "small letters inside words, not capitals.",
    "tidiness": "If you make a mistake, put one neat line through it and carry on — no "
                "scribbling over it.",
}
CRITERION_NAME = {"lines": "straight lines", "size": "letter size", "spacing": "word spacing",
                  "formation": "letter shapes", "tidiness": "tidiness"}


def grade_of(readings: list[dict]) -> Optional[dict[str, Any]]:
    """The grader's readings of one page → its neatness: `score` (0-1, the mean of the
    five criteria over every usable read), each criterion's mean (0-4), and the
    weakest — the first of the lowest, in CRITERIA order — with its tip. None when no
    read was usable."""
    rows = []
    for r in readings or []:
        if not isinstance(r, dict):
            continue
        vals = {k: _int(r.get(k)) for k in CRITERIA}
        if any(v is None or not 0 <= v <= 4 for v in vals.values()):
            continue
        rows.append(vals)
    if not rows:
        return None
    crit = {k: round(sum(r[k] for r in rows) / len(rows), 2) for k in CRITERIA}
    weakest = min(CRITERIA, key=lambda k: crit[k])
    return {"score": round(sum(crit.values()) / (4 * len(CRITERIA)), 3), "criteria": crit,
            "weakest": weakest, "tip": TIPS[weakest], "used": len(rows)}


def out_of_20(score: Optional[float]) -> str:
    """A neatness score the way he and a parent are told it: "11 out of 20"."""
    v = round((score or 0) * 20, 1)
    return f"{int(v) if v == int(v) else v} out of 20"


class PageGrader:
    """`quality.reads` vision calls per page, side by side. Told nothing about the page
    — not the date, not the passage, not what the reader made of it."""

    def __init__(self, ctx, reader: "PageReader") -> None:
        self.ctx = ctx
        self.reader = reader

    async def _once(self, jpeg: bytes) -> dict[str, Any]:
        from anthropic import AsyncAnthropic

        content = [
            {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                         "data": base64.b64encode(jpeg).decode("ascii")}},
            {"type": "text", "text": "Judge the handwriting on this page."},
        ]
        client = AsyncAnthropic(api_key=self.ctx.settings.anthropic_api_key)
        started = time.perf_counter()
        payload, usage, failure = "", None, ""
        try:
            resp = await client.messages.create(
                model=self.reader.model(), max_tokens=600, system=_GRADER_SYSTEM,
                messages=[{"role": "user", "content": content}])
            payload = "".join(b.text for b in resp.content
                              if getattr(b, "type", None) == "text")
            usage = {"input_tokens": getattr(resp.usage, "input_tokens", None),
                     "output_tokens": getattr(resp.usage, "output_tokens", None)}
        except Exception as e:
            failure = f"{type(e).__name__}: {e}"
            raise
        finally:
            with contextlib.suppress(Exception):
                from .models import LlmCall
                await self.ctx.record_llm(LlmCall(
                    purpose="handwriting:grade-page", backend="anthropic-api",
                    model=self.reader.model(), system=_GRADER_SYSTEM,
                    prompt=f"[scanned page — jpeg, ~{len(jpeg) // 1024} KB]\n\nJudge the "
                           "handwriting on this page.",
                    response=payload, ok=not failure, error=failure,
                    ms=int((time.perf_counter() - started) * 1000),
                    input_tokens=(usage or {}).get("input_tokens"),
                    output_tokens=(usage or {}).get("output_tokens")))
        return parse_reading(payload)

    async def grade(self, jpeg: bytes, reads: int = 2) -> list[dict[str, Any]]:
        """→ the usable readings (a read that failed is left out; none = [])."""
        got = await asyncio.gather(*(self._once(jpeg) for _ in range(max(1, int(reads)))),
                                   return_exceptions=True)
        for g in got:
            if isinstance(g, Exception):
                log.warning("could not grade the page: %s: %s", type(g).__name__, g)
        return [g for g in got if isinstance(g, dict)]


# ── the writer (model-written passages) ─────────────────────────────────────
_WRITER_SYSTEM = (
    "You write short passages for a seven-year-old in Year 3 in England to read, check "
    "for mistakes and copy out by hand. They are slowly building him towards the Kent "
    "Test — the 11+ he sits at the start of Year 6 — whose English and verbal "
    "reasoning test reading comprehension, spelling, punctuation and grammar, and a "
    "wide vocabulary. Aim at Year 3 now, with a little stretch.\n\n"
    "The passage:\n"
    "- Original. Vary the kind of writing from one passage to the next: a little story "
    "with a named character, a few interesting true facts (animals, places, space, "
    "history, sport, how things work), or a description of a place or a moment. "
    "Something a seven-year-old would enjoy.\n"
    "- Clear, complete sentences — several of them, not one long one. British spelling "
    "and words (colour, Mum, autumn, football). Vary how it begins: not always with a "
    "day of the week or a name.\n"
    "- Two or three ambitious words that a Year 3 reader can work out from the sentence "
    "around them — the kind verbal reasoning asks for the meaning or the opposite of "
    "(ancient, enormous, gleaming, cautious, peculiar, scurried, delighted, fragile, "
    "vast, timid).\n"
    "- Use a few Year 3/4 spelling words where they fit naturally — accident, actually, "
    "believe, busy, caught, centre, different, early, famous, favourite, heard, heart, "
    "history, imagine, island, library, minute, often, opposite, perhaps, popular, "
    "possible, quarter, question, remember, special, straight, strange, surprise, "
    "thought, through, various, weight.\n"
    "- Correct punctuation he can learn from. EVERY passage must have: at least one word "
    "with an apostrophe — a short form like didn't, wasn't or they're, or one that "
    "shows something belongs, like Mia's or the dog's; at least one list of three or "
    "more things with commas between them, British style with no comma before the "
    "last \"and\" (a bucket, a spade and a net); capital letters for names, places, "
    "days and months; full stops. Now and then a question or an exclamation. It must "
    "be exactly right — mistakes are put into a copy of it for him to find.\n"
    "- Two or three compound words — two whole words joined into one, like sand + "
    "castle, sun + flower, foot + print, every + one — because he will be asked to find "
    "them.\n"
    "- At least one short, plain sentence of six to nine words with no comma in it — "
    "he is sometimes given a sentence with its words jumbled to put back in order.\n"
    "- Now and then a number written in digits — mostly 2, 3, 5 and 7, the ones he "
    "writes back to front.\n"
    "- Nothing frightening or sad, no real people's names, no brands.\n"
    "- Plain prose: no title, no line breaks, no lists, no quotation marks around it.\n"
    "- The length you are given matters: his passages grow by about a word each time. "
    "Count the words before you reply.\n"
)
# The question under each passage takes turns between these: plain comprehension, then
# the two vocabulary questions verbal reasoning is built on (a word that means the same,
# a word that means the opposite). All three are answered with words that are IN the
# passage, which is what lets code mark them.
QUESTION_KINDS = ("find", "meaning", "opposite")
_ASK = {
    "find": (
        "- About something stated plainly in the passage, so he can find the answer by "
        "reading it again. Not a yes/no question. Answerable in a few words.\n"),
    "meaning": (
        '- A vocabulary question: "Find and copy one word from the passage that means '
        '___." Fill the blank with a simpler word or short phrase that means the same '
        "as one of the passage's more ambitious words — never that word itself. The "
        "answer is that word from the passage.\n"),
    "opposite": (
        '- A vocabulary question: "Find and copy one word from the passage that means '
        'the opposite of ___." Fill the blank with a word whose opposite is in the '
        "passage — never the passage's own word. The answer is that word from the "
        "passage.\n"),
}
_WRITER_QUESTION = (
    "\nThe question — one, to check he understood what he copied:\n"
    "{ask}"
    "- answer: a short model answer.\n"
    "- answer_words: every acceptable form of the key part of the answer — a word or a "
    "very short phrase each, lower case: singular and plural, and for a number both the "
    'digits and the words ("5", "five"). His answer is marked right if it contains any '
    'one of them, so never list little words like "the", "a", "and" or "it".\n\n'
    "Reply with JSON only:\n"
    '{"title": "two to four words: what it is about", "passage": "...", '
    '"names": ["..."], "lists": ["..."], "compounds": [{"word": "...", '
    '"parts": ["...", "..."]}], "question": "...", "answer": "...", '
    '"answer_words": ["...", "..."]}\n'
    + "{names}"
)
_WRITER_NO_QUESTION = (
    "\nReply with JSON only:\n"
    '{"title": "two to four words: what it is about", "passage": "...", '
    '"names": ["..."], "lists": ["..."], "compounds": [{"word": "...", '
    '"parts": ["...", "..."]}]}\n'
    + "{names}"
)
# Code can't tell a name starting a sentence from any other first word ("Mia" has two
# reasons for its capital), nor a list from "On Saturday, Mia and Tom…", nor a compound
# word from any long word — so the writer says which are which (2026-11-08).
_NAMES = ("names: every name of a person, pet or place in the passage, exactly as "
          "written — not Mum, Dad or Gran. [] if there are none.\n"
          "lists: each list in the passage, copied exactly as written, from its first "
          'item to its last ("a bucket, a spade and a net").\n'
          "compounds: EVERY compound word in the passage — including everyday ones like "
          "everyone, something, inside — each with the two whole words it is made of, "
          'lower case: {"word": "sandcastle", "parts": ["sand", "castle"]}.')
_WRITER_QUESTION = _WRITER_QUESTION.replace("{names}", _NAMES)
_WRITER_NO_QUESTION = _WRITER_NO_QUESTION.replace("{names}", _NAMES)


def word_range(words: int, slack: float = 0.1, least: int = 3) -> tuple[int, int]:
    """The lengths a passage aiming at `words` may come back at and still be used.

    A model counts words loosely, so some give is needed — but not so much that the
    day-to-day wobble swamps a one-word-a-day climb: a tenth either way (never less
    than three words on a short one). The model is asked for half that.
    """
    d = max(least, round(words * slack))
    return max(1, words - d), words + d


def spot_gaps(rec: dict) -> str:
    """What a passage is missing for him to find in it — an apostrophe to leave out, a
    list comma, compound words — as a line to send back to the writer; "" if nothing."""
    words = str(rec.get("text") or "").split()
    kinds = {c["kind"] for c in proofread.candidates(words, rec.get("names") or (),
                                                     rec.get("lists") or ())}
    need = []
    if proofread.APOSTROPHE not in kinds:
        need.append("a word with an apostrophe (didn't, wasn't, Mia's, the dog's)")
    if proofread.LIST_COMMA not in kinds:
        need.append('a list of three or more things with commas between them, copied '
                    'into "lists"')
    if len(rec.get("compounds") or []) < 2:
        need.append('two or three compound words, each in "compounds" with its parts')
    return ("it needs " + "; ".join(need)) if need else ""


def question_kind(k: int) -> str:
    """The kind of question for the k-th passage — they take turns."""
    return QUESTION_KINDS[k % len(QUESTION_KINDS)]


def check_written(data: dict, words: int, question: Any) -> tuple[Optional[dict], str]:
    """The writer's reply → a passage record, or (None, why it can't be used).

    Code, not the model, says whether it is usable: the length, and — for the
    question (`question` is its kind, or falsy for none) — that at least one accepted
    answer is actually in the passage, so the question can be answered by reading it
    again, and that the question doesn't say its own answer.
    """
    text = " ".join(str(data.get("passage") or "").split())
    n = len(words_of(text))
    lo, hi = word_range(words)
    if not lo <= n <= hi:
        return None, f"the passage was {n} words; it has to be {lo} to {hi}"
    rec: dict[str, Any] = {"text": text, "words": n,
                           "title": " ".join(str(data.get("title") or "").split())[:80]}
    given = data.get("names") or []
    if isinstance(given, str):
        given = [given]
    # Only names that are really in it, as written — a model may list "Mum" or a name it
    # meant to use; proofread.names_in makes the same check again when it's used.
    there = {proofread._base(proofread._split(w)[1]) for w in text.split()}
    rec["names"] = sorted({str(x).strip() for x in given if isinstance(x, str)
                           and str(x).strip() in there})
    flat = " ".join(text.split())
    lists = data.get("lists") or []
    rec["lists"] = [" ".join(str(x).split()) for x in
                    ([lists] if isinstance(lists, str) else lists)
                    if isinstance(x, str) and "," in x and " ".join(x.split()) in flat]
    comps = data.get("compounds") or []
    rec["compounds"] = [{"word": c["word"], "parts": c["parts"]} for c in
                        proofread.compounds_in(text.split(), [x for x in comps
                                                              if isinstance(x, dict)])]
    if question:
        q = " ".join(str(data.get("question") or "").split())
        given = data.get("answer_words") or []
        if isinstance(given, (str, int)):
            given = [given]                       # one answer, not wrapped in a list
        keys = list(dict.fromkeys(
            k for k in (" ".join(str(x).lower().split()) for x in given
                        if isinstance(x, (str, int)))
            if _norm(words_of(k))))
        if not q or not keys:
            return None, "there was no question, or no answer_words"
        mine = _norm(words_of(text))
        if not any(_key_in(_norm(words_of(k)), mine) for k in keys):
            return None, "none of the answer_words is in the passage"
        asked = _norm(words_of(q))
        if any(_key_in(_norm(words_of(k)), asked) for k in keys):
            return None, "the question contains its own answer"
        rec.update(question=q, answer=" ".join(str(data.get("answer") or "").split())
                   or keys[0], answer_words=keys)
        if isinstance(question, str):
            rec["ask"] = question
    return rec, ""


class PassageWriter:
    """One text call per writing day: the passage, at a length, with its question."""

    def __init__(self, ctx) -> None:
        self.ctx = ctx

    def model(self) -> str:
        s = self.ctx.settings
        return s.eval_model or s.llm_model

    def available(self) -> tuple[bool, str]:
        compiler = getattr(self.ctx, "compiler", None)
        if compiler is None or not compiler.has_llm():
            return False, "no model backend"
        return True, ""

    async def write(self, number: int, words: int, examples: list[str],
                    recent: list[str], question: Any, brief: str = "") -> dict:
        """→ a checked passage record. Raises when two attempts give nothing usable.

        `question`: the kind of question to ask (QUESTION_KINDS), or falsy for none;
        True (the old setting) is a plain "find" question. `brief`: what this one is
        for, in place of "passage number N" — the extra page's, say.
        """
        if question is True:
            question = "find"
        system = _WRITER_SYSTEM + (
            _WRITER_QUESTION.replace("{ask}", _ASK.get(question, _ASK["find"]))
            if question else _WRITER_NO_QUESTION)
        lo, hi = word_range(words, 0.05, 2)
        user = ((brief.strip() or f"Write passage number {number} for him.")
                + f" It must be {lo} to {hi} words long — aim for {words}.")
        if recent:
            user += ("\n\nThe last few were about: " + "; ".join(recent)
                     + ". Choose something different.")
        if examples:
            user += ("\n\nThe style and reading level to aim for (these may be a "
                     "different length from yours):\n\n" + "\n\n".join(examples))
        why, best = "", None
        for attempt in range(2):
            ask = user if not why else (
                user + f"\n\nYour last reply couldn't be used: {why}. Try again.")
            data = await self.ctx.compiler.complete_json(
                system, ask, model=self.ctx.settings.eval_model or None,
                purpose="handwriting:passage" + (" (retry)" if attempt else ""))
            rec, why = check_written(data, words, question)
            if rec is None:
                continue
            rec = {**rec, "target": words, "by": "model", "model": self.model()}
            why = spot_gaps(rec)
            if not why:
                return rec
            best = rec            # usable — just short of something to find; try once more
        if best is not None:
            return best
        raise ValueError(f"no usable passage: {why}")


def parse_reading(payload: str) -> dict[str, Any]:
    i0, i1 = payload.find("{"), payload.rfind("}")
    if i0 < 0 or i1 < 0:
        raise ValueError("no JSON in the reply")
    raw = payload[i0:i1 + 1]
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        pass
    # Children write dates with backslashes (19\10\26) and a model copies them into a
    # JSON string verbatim — an invalid escape. Double any backslash that does not start
    # a real JSON escape. And the prompt shows // comments; a model may echo one back.
    raw = re.sub(r'\\(?!["\\/bfnrtu])', r"\\\\", raw)
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return json.loads(re.sub(r"(?m)\s//[^\n\"]*$", "", raw))


# ── deciding (pure — this is what the tests pin) ─────────────────────────────
PAGE, EXTRA = "page", "extra"    # what a scanned page is: the day's, or the A4 extra


@dataclass
class Assessment:
    status: str
    problem: str = ""            # for the child
    detail: str = ""             # for a parent
    words: int = 0
    legibility: Optional[float] = None
    answer: Optional[str] = None  # RIGHT | NOT_RIGHT | NO_ANSWER; None = no question
    kind: str = PAGE             # PAGE | EXTRA


@dataclass
class Finding:
    """One thing about the WRITING that would stop a page counting.

    `problem`/`detail` are used when it decides (`writing_decides` on); `info` is the
    short phrase a parent sees when it doesn't.
    """
    status: str
    problem: str
    detail: str = ""
    info: str = ""


_WORD = re.compile(r"\[\?\]|[A-Za-z0-9][A-Za-z0-9'’-]*")


def words_of(body: str) -> list[str]:
    return _WORD.findall(body or "")


def _norm(tokens: list[str]) -> list[str]:
    return [t.lower().strip("'’-") for t in tokens if t != "[?]"]


def similarity(a: list[str], b: list[str]) -> float:
    if not a or not b:
        return 0.0
    return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()


def _close(want: str, got: str) -> bool:
    """The same word, allowing a seven-year-old's spelling (beetels, choclate). Short
    words and numbers must match exactly: red is not rod, and 5 is not 6."""
    if want == got:
        return True
    if len(want) <= 3 or want.isdigit() or got.isdigit():
        return False
    return difflib.SequenceMatcher(None, want, got, autojunk=False).ratio() >= 0.75


_LITTLE = {"the", "a", "an"}


def _key_in(key: list[str], mine: list[str]) -> bool:
    """Every word of one accepted answer is somewhere in what he wrote — the little
    ones aside, so "under a hedge" answers "under the hedge"."""
    key = [k for k in key if k not in _LITTLE]
    return bool(key) and all(any(_close(k, m) for m in mine) for k in key)


def mark_answer(written: Any, task: Optional[dict]) -> Optional[str]:
    """His answer to the passage's question → RIGHT, NOT_RIGHT or NO_ANSWER.

    None when there was no question to answer. Right means one of the accepted answers
    the writer listed is in it, spelling forgiven — so "the hedgehog ate beetels" is
    right for [beetle, beetles], and "leaves" is not.
    """
    if not task or not task.get("question"):
        return None
    mine = _norm(words_of(str(written or "")))
    if mine and mine[0] in ("answer", "a", "ans"):
        mine = mine[1:]                    # "Answer: …" / "A: …" is the label, not it
    if not mine:
        return NO_ANSWER
    keys = [_norm(words_of(k)) for k in task.get("answer_words") or []]
    return RIGHT if any(_key_in(k, mine) for k in keys) else NOT_RIGHT


def coverage(passage: list[str], written: list[str]) -> float:
    """Share of the passage's words read back from what was written, in order.

    Exact words anchor the alignment; in the gaps between them, a word of his that is
    nearly the passage's (`_close`: beetels for beetles) counts as read too, since this
    measures whether the page can be read, not whether it is spelt right (2026-11-16,
    for the extra page's 95%). A word left out, or unreadable (`[?]`, dropped before
    this is called), still counts against him.
    """
    if not passage or not written:
        return 0.0
    sm = difflib.SequenceMatcher(None, passage, written, autojunk=False)
    got = 0
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            got += i2 - i1
        elif tag == "replace":
            spare = list(written[j1:j2])
            for want in passage[i1:i2]:
                k = next((x for x, w in enumerate(spare) if _close(want, w)), None)
                if k is not None:
                    got += 1
                    spare.pop(k)
    return got / len(passage)


def _int(v: Any) -> Optional[int]:
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return int(v)
    if isinstance(v, str):
        t = v.strip().lower().rstrip(".")
        if t in MONTHS:
            return MONTHS[t]
        m = re.match(r"^(\d{1,4})(st|nd|rd|th)?$", t)
        if m:
            return int(m.group(1))
    return None


def say_day(d: date) -> str:
    return f"{d.strftime('%A')} {d.day} {d.strftime('%B')}"


EXTRA_LEAST = 0.15               # how like the extra passage a page must be to be one


def which_passage(mine: list[str], want: list[str], extra: list[str]) -> str:
    """PAGE or EXTRA: which passage the writing is nearer, by sequence similarity.

    The two differ in length several times over, so a copy of either is unmistakable
    — and a copy of a third of the long one is still far nearer it than the short one.
    A page like neither (blank, free writing) is the day's page.
    """
    if not extra or not mine:
        return PAGE
    s_extra = similarity(mine, extra)
    return EXTRA if s_extra >= EXTRA_LEAST and s_extra > similarity(mine, want) else PAGE


def assess(reading: dict[str, Any], day: date, cfg,
           earlier: list[dict] = (), passage: str = "",
           task: Optional[dict] = None, extra: Optional[dict] = None,
           grade: Optional[dict] = None) -> Assessment:
    """Does this page count for `day`? `earlier` = pages that counted on earlier days;
    `task` = the passage's record, whose question (if any) the answer is marked on;
    `extra` = the extra-credit passage on offer, if a page may be that instead;
    `grade` = how neatly it is written (grade_of), when it was graded — with
    `quality.decides` on, a page under `quality.minimum` doesn't count."""
    body = str(reading.get("body") or "")
    tokens = words_of(body)
    unsure = sum(1 for t in tokens if t == "[?]")
    n = len(tokens)
    mine = _norm(tokens)

    copying = bool(passage) and getattr(cfg.task, "kind", "free") == "copy"
    want = _norm(words_of(passage)) if copying else []
    # Is it the extra page? Decided from the writing alone — he scans it like any other.
    extra_want = _norm(words_of(str((extra or {}).get("text") or "")))
    kind = which_passage(mine, want, extra_want)
    if kind == EXTRA:
        copying, want = True, extra_want
    if copying:
        # Legibility in copy mode: how much of the passage Warden could read back.
        legibility = round(coverage(want, mine), 3)
    else:
        legibility = round((n - unsure) / n, 3) if n else None
    # the extra passage carries no question: its answer line, if any, is not marked
    mark = None if kind == EXTRA else mark_answer(reading.get("answer"), task)

    def out(status: str, problem: str = "", detail: str = "") -> Assessment:
        return Assessment(status, problem, detail, n, legibility, mark, kind)

    findings = writing_findings(reading, cfg, n, mine, want, copying, legibility,
                                earlier)
    decides = bool(getattr(cfg, "writing_decides", True))
    # With the writing deciding, "this isn't handwriting at all" outranks the date —
    # there is no point telling him a printed sheet has the wrong date on it.
    if decides and findings and findings[0].status == NOT_HANDWRITING:
        f = findings[0]
        return out(f.status, f.problem, f.detail)

    d = reading.get("date") if isinstance(reading.get("date"), dict) else None
    dd = _int(d.get("day")) if d else None
    mm = _int(d.get("month")) if d else None
    if not (dd and mm):
        return out(DATE_MISSING, "I can't see a date at the top. Write today's date at "
                   "the top of the page and scan it again.")
    yy = _int(d.get("year"))
    if yy is not None and yy < 100:
        yy += 2000
    written = str(d.get("text") or "").strip() or f"{dd}/{mm}"
    if (dd, mm) != (day.day, day.month) or (yy is not None and yy != day.year):
        # Only the year wrong (his first page each January): say the year, or the
        # message just repeats back the day and month he already got right.
        today = say_day(day) + (f" {day.year}" if (dd, mm) == (day.day, day.month) else "")
        return out(DATE_WRONG, f"The date says “{written}” — today is "
                   f"{today}. Write today's date and scan it again.",
                   f"read as {dd}/{mm}/{yy or '—'}")
    line = _int(d.get("line"))
    if line and line > max(1, int(cfg.date_within_lines)):
        return out(DATE_NOT_AT_TOP, "The date needs to go at the top of the page.",
                   f"date found on line {line}")

    if decides and findings:
        f = findings[0]
        return out(f.status, f.problem, f.detail)

    said = " ".join(str(reading.get("answer") or "").split())
    if mark in (NO_ANSWER, NOT_RIGHT) and getattr(cfg, "question_decides", False):
        if mark == NO_ANSWER:
            return out(ANSWER_MISSING, "Answer the question under your writing — start "
                       "with “Answer:” — and scan it again.", "no answer found")
        return out(ANSWER_WRONG, "Read the passage again, fix your answer to the "
                   "question, and scan it again.", f"answered “{said}”")

    # Neatness: the last thing looked at, so a page with the wrong date is told about
    # the date — the quick fix — before being told to write it all out again.
    q = getattr(cfg, "quality", None)
    neat = ""
    if grade and q is not None and q.enabled:
        neat = (f"neatness {out_of_20(grade['score'])} (" + ", ".join(
            f"{CRITERION_NAME[k]} {grade['criteria'][k]:g}/4" for k in CRITERIA) + ")")
        if q.decides and grade["score"] < float(q.minimum):
            return out(UNTIDY, f"Your writing isn't neat enough to count yet — it "
                       f"scored {out_of_20(grade['score'])} and needs "
                       f"{out_of_20(float(q.minimum))}. {grade['tip']} Write it out "
                       f"again, slowly, and scan it.", neat)

    notes = []
    if neat:
        notes.append(neat)
    weekday = str(d.get("weekday") or "").strip()
    if weekday and weekday.lower()[:3] != day.strftime("%A").lower()[:3]:
        notes.append(f"weekday written as {weekday}")
    if findings:
        notes.append("writing not checked for now — " + "; ".join(f.info for f in findings))
    if mark == NO_ANSWER:
        notes.append("no answer to the question found")
    elif mark == NOT_RIGHT:
        notes.append(f"answer not right (“{said}”)")
    return out(ACCEPTED, "", " · ".join(notes))


def writing_findings(reading: dict[str, Any], cfg, n: int, mine: list[str],
                     want: list[str], copying: bool, legibility: Optional[float],
                     earlier=()) -> list[Finding]:
    """Every check on the WRITING that fails, in the order they are applied.

    With `writing_decides` on, the first of these is the verdict — the order is the
    order the checks have always run in, so the verdict is unchanged. Off, they are
    all recorded as a note for a parent and none of them decides.
    """
    out: list[Finding] = []
    if reading.get("handwritten") is False:
        out.append(Finding(NOT_HANDWRITING, "That doesn't look like a page of handwriting. "
                           "Scan your writing page.", info="doesn't look like handwriting"))
    if copying:
        need = max(1, math.ceil(len(want) * float(cfg.task.copy_share)))
        if n < need:
            out.append(Finding(
                TOO_LITTLE, f"That's {n} word{'s' if n != 1 else ''} — the passage has "
                f"{len(want)}. Copy all of it and scan it again.",
                info=(f"{n} word{'s' if n != 1 else ''} written, the passage has "
                      f"{len(want)}" if n else "nothing written under the date")))
        if (legibility or 0) < float(cfg.task.copy_match):
            pct = round((legibility or 0) * 100)
            out.append(Finding(
                NOT_PASSAGE, "That doesn't look like today's passage. Copy it out "
                "carefully, under the date, and scan it again.",
                f"{pct}% of the passage recognised",
                info=f"{pct}% of the passage recognised"))
        return out
    need = max(0, int(cfg.min_words))
    if n < need:
        out.append(Finding(
            TOO_LITTLE, f"That's {n} word{'s' if n != 1 else ''} — write at least {need} "
            f"and scan it again.",
            info=(f"{n} word{'s' if n != 1 else ''} (the check wants {need})" if n
                  else "nothing written under the date")))
    distinct = len(set(mine))
    if mine and distinct < max(5, 0.3 * len(mine)):
        out.append(Finding(
            SAME_WORDS, "Write sentences — not the same word over and over.",
            f"{distinct} different word{'s' if distinct != 1 else ''} in {n}",
            info=f"the same word over and over ({distinct} different in {n})"))
    if len(mine) >= 10:
        for e in earlier:
            then = _norm(words_of(str((e.get("reading") or {}).get("body") or "")))
            if len(then) >= 10 and similarity(mine, then) >= float(cfg.repeat_similarity):
                when = say_day(date.fromisoformat(e["day"]))
                out.append(Finding(
                    REPEAT, f"This is the same writing as the page from {when}. Write a "
                    f"new page for today.", f"matches page #{e['id']}",
                    info=f"the same writing as the page from {when}"))
                break
    return out


# ── the service ──────────────────────────────────────────────────────────────
SIG_UP_TO_DATE = "handwriting.{subject}.up_to_date"
SIG_DUE = "handwriting.{subject}.page_due_today"
SIG_DONE = "handwriting.{subject}.page_done_today"
SIG_PAGES = "handwriting.{subject}.pages_today"
SIG_LEGIBILITY = "handwriting.{subject}.legibility_today"
SIG_PROBLEM = "handwriting.{subject}.page_problem"

SIG_NEATNESS = "handwriting.{subject}.neatness_today"

SIG_SPOTTED = "handwriting.{subject}.mistakes_spotted_today"
SIG_SPOT_SETS = "handwriting.{subject}.passages_spotted_today"

_WATCHING_KEY = "handwriting:watching"


class SpotStale(Exception):
    """A check against a passage that is no longer the one on his strip."""


class SpotMissing(Exception):
    """No passage to spot mistakes in (and none could be made)."""


class HandwritingService:
    def __init__(self, ctx, env=os.environ) -> None:
        self.ctx = ctx
        self.env = env
        self.reader = PageReader(ctx)
        self.grader = PageGrader(ctx, self.reader)
        self.writer = PassageWriter(ctx)
        self._inbox: Optional[Inbox] = None
        self._inbox_for: str = ""
        self._pending: dict[str, tuple[int, int, float]] = {}
        self._lock = asyncio.Lock()
        self._writing = asyncio.Lock()
        self._spotting = asyncio.Lock()
        self._bg: set[asyncio.Task] = set()
        self._loop_task: Optional[asyncio.Task] = None
        self._midnight: Optional[asyncio.Task] = None
        self.last_poll: dict[str, Any] = {"at": None, "ok": None, "error": "", "files": 0}

    # ── config, clock, storage ───────────────────────────────────────────────
    @property
    def cfg(self):
        return self.ctx.config.handwriting

    @property
    def subject(self) -> str:
        return self.cfg.subject or "luke"

    def _tz(self):
        try:
            from zoneinfo import ZoneInfo
            return ZoneInfo(self.ctx.settings.tz)
        except Exception:
            from datetime import timezone
            return timezone.utc

    def today(self) -> date:
        return datetime.now(self._tz()).date()

    def images_dir(self) -> Path:
        return Path(self.ctx.settings.db_path).resolve().parent / "handwriting"

    def image_path(self, page_id: int) -> Path:
        return self.images_dir() / f"{page_id}.jpg"

    def inbox(self) -> Optional[Inbox]:
        where = (self.cfg.inbox or "").strip()
        if where != self._inbox_for:
            self._inbox = open_inbox(self.cfg, self.env) if where else None
            self._inbox_for = where
            self._pending.clear()
        return self._inbox

    def passage_for(self, day: date) -> str:
        """The passage for `day`: the next one after each writing day that counted.

        By counted writing days rather than by date, so every-other-day writing still
        works through the whole list instead of only every other passage, and a missed
        day doesn't skip one. Fixed for the day: a second scan copies the same text.
        """
        return (self.passage_record(day) or {}).get("text", "")

    def _number(self, day: date) -> int:
        """Where `day` is in the sequence: writing days that counted before it."""
        return self.ctx.db.handwriting_counted_days_before(self.subject, day.isoformat())

    def _model_writes(self, day: date) -> bool:
        task = self.cfg.task
        return (task.kind == "copy" and task.writer == "model"
                and (task.start_day is None or day >= task.start_day))

    def _kv_key(self, number: int) -> str:
        return f"handwriting:passage:{self.subject}:{number}"

    def target_words(self, day: date) -> int:
        """How long `day`'s passage should be: `start_words`, and `grow_words` more for
        every writing day that has counted since `start_day`. Uncapped on purpose."""
        task = self.cfg.task
        since = self._number(day)
        if task.start_day is not None:
            since -= self._number(task.start_day)
        return max(1, int(task.start_words) + int(task.grow_words) * max(0, since))

    def passage_record(self, day: date) -> Optional[dict[str, Any]]:
        """`day`'s passage as a record — text, and (model-written) its question.

        From the list, by position, when the list is the writer. Model-written ones
        are stored the first time they are made; None here means not made yet
        (`ensure_passage` makes it).
        """
        if self.cfg.task.kind != "copy":
            return None
        n = self._number(day)
        if self._model_writes(day):
            raw = self.ctx.db.get_kv(self._kv_key(n))
            if raw:
                with contextlib.suppress(ValueError):
                    return json.loads(raw)
            return None
        passages = load_passages(self.cfg.task)
        if not passages:
            return None
        return {"n": n, "text": passages[n % len(passages)], "by": "file"}

    async def ensure_passage(self, day: date, fallback: bool = True) -> Optional[dict]:
        """`day`'s passage, written now if the model writes them and it isn't yet.

        Once written it is kept — so it can't change under him mid-day. With
        `fallback`, a model that can't be reached stores the list's passage in its
        place, for the same reason: he may already be copying it. Without (the
        ahead-of-time writing at midnight), a failure stores nothing and the first
        visit tries again.
        """
        rec = self.passage_record(day)
        if rec is not None or not self._model_writes(day):
            return rec
        async with self._writing:
            rec = self.passage_record(day)
            if rec is not None:
                return rec
            n, words = self._number(day), self.target_words(day)
            listed = load_passages(self.cfg.task)
            ok, why = self.writer.available()
            try:
                if not ok:
                    raise RuntimeError(why)
                rec = await self.writer.write(
                    n + 1, words, [listed[(n + i) % len(listed)] for i in range(3)]
                    if listed else [], self._recent_titles(n, day=day),
                    question_kind(n) if self.cfg.task.question else "")
            except Exception as e:
                log.warning("could not write passage #%d (%d words): %s", n + 1, words, e)
                if not (fallback and listed):
                    return None
                rec = {"text": listed[n % len(listed)], "by": "file",
                       "why": f"{type(e).__name__}: {e}"[:300]}
            rec = {**rec, "n": n, "made_at": _now()}
            self.ctx.db.set_kv(self._kv_key(n), json.dumps(rec))
            if rec["by"] == "model":
                said = f"written: {rec['words']} words (asked for {words})"
                if rec.get("title"):
                    said += f" — “{rec['title']}”"
            else:
                said = f"from the list — the model couldn't write one: {rec['why']}"
            await self.ctx.audit(f"handwriting:{self.subject}", "handwriting.passage",
                                 f"passage #{n + 1}", said, ok=rec["by"] == "model")
            return rec

    def _recent_titles(self, n: int, back: int = 12,
                       day: Optional[date] = None) -> list[str]:
        """What the last few model passages were about, so the next one isn't the same —
        the ones he copied and, given `day`, the week's passages just for spotting."""
        out = []
        if day is not None:
            for d in range(8):
                rec = self.spot_day(day - timedelta(days=d))
                for ex in reversed((rec or {}).get("sets") or []):
                    if ex.get("title"):
                        out.append(ex["title"])
        for k in range(n - 1, max(-1, n - 1 - back), -1):
            raw = self.ctx.db.get_kv(self._kv_key(k))
            if not raw:
                continue
            with contextlib.suppress(ValueError):
                r = json.loads(raw)
                out.append(r.get("title") or " ".join(str(r.get("text", "")).split()[:6]))
        return list(dict.fromkeys(t for t in out if t))

    def _write_ahead(self, day: date, spot: bool = False) -> None:
        """Write `day`'s passage (and, with `spot`, its mistakes to find) in the
        background, so the first visit doesn't wait."""
        if not (self._model_writes(day) or spot):
            return

        async def ahead():
            if self._model_writes(day):
                await self.ensure_passage(day, fallback=False)
            if spot:
                await self.ensure_spot(day, fallback=False)
        t = asyncio.ensure_future(ahead())
        self._bg.add(t)
        t.add_done_callback(self._bg.discard)

    # ── extra credit: the A4 page for a day off a timeout ────────────────────
    # One extra passage at a time, kept in kv by its number — how many extra pages have
    # earned a day so far — so a page that falls short meets the same passage again and
    # one that earns it brings the next. Offered only while a timeout stands for him.
    def _extra_key(self, n: int) -> str:
        return f"handwriting:extra:{self.subject}:{n}"

    def _timeouts_for(self) -> list:
        """The timeouts standing for him right now (timeouts.py), or []."""
        tmo = getattr(self.ctx, "timeouts", None)
        if tmo is None:
            return []
        try:
            return [t for t in tmo.standing() if t.subject == self.subject]
        except Exception as e:                       # never let this break a page
            log.warning("could not read the timeouts: %s", e)
            return []

    def extra_offered(self) -> bool:
        return bool(getattr(self.cfg, "extra", None) and self.cfg.extra.enabled
                    and self._timeouts_for())

    def extra_number(self) -> int:
        """Which extra passage he is on: extra pages that have earned a day so far."""
        return len(self.ctx.db.handwriting_credits(self.subject))

    def extra_record(self) -> Optional[dict[str, Any]]:
        raw = self.ctx.db.get_kv(self._extra_key(self.extra_number()))
        if raw:
            with contextlib.suppress(ValueError):
                return json.loads(raw)
        return None

    def _extra_from_list(self, n: int, words: int) -> str:
        """The fallback when no model answers: list passages run together until long
        enough — plain reading, nothing to find in it."""
        listed = load_passages(self.cfg.task)
        if not listed:
            return ""
        out, k = [], 0
        while len(words_of(" ".join(out))) < words * 0.9 and k < len(listed):
            out.append(listed[(n * 4 + k) % len(listed)])
            k += 1
        return " ".join(out)

    async def ensure_extra(self, fallback: bool = True) -> Optional[dict]:
        """The extra passage, written now if it isn't yet — and only while one is on
        offer (a timeout stands). Kept once written, like the daily passage."""
        if not self.extra_offered():
            return None
        rec = self.extra_record()
        if rec is not None:
            return rec
        async with self._writing:
            rec = self.extra_record()
            if rec is not None:
                return rec
            n, words = self.extra_number(), max(20, int(self.cfg.extra.words))
            ok, why = self.writer.available()
            try:
                if not ok:
                    raise RuntimeError(why)
                rec = await self.writer.write(
                    n + 1, words, [], self._recent_titles(self._number(self.today()),
                                                          day=self.today()), "",
                    brief=(f"Write extra passage number {n + 1} for him: a LONGER one, "
                           "about a side of A4 in his handwriting, which he copies out "
                           "for extra credit. Still one piece of plain prose."))
            except Exception as e:
                log.warning("could not write extra passage #%d (%d words): %s", n + 1, words, e)
                text = self._extra_from_list(n, words) if fallback else ""
                if not text:
                    return None
                rec = {"text": text, "words": len(words_of(text)), "by": "file",
                       "why": f"{type(e).__name__}: {e}"[:300]}
            rec = {**rec, "n": n, "made_at": _now(), "target": words}
            self.ctx.db.set_kv(self._extra_key(n), json.dumps(rec))
            said = (f"written: {rec['words']} words (asked for {words})"
                    + (f" — “{rec['title']}”" if rec.get("title") else "")
                    if rec["by"] == "model" else
                    f"from the list — the model couldn't write one: {rec['why']}")
            await self.ctx.audit(f"handwriting:{self.subject}", "handwriting.passage",
                                 f"extra passage #{n + 1}", said, ok=rec["by"] == "model")
            return rec

    def _extra_task(self) -> Optional[dict[str, Any]]:
        """What travels with a page so it can be told from the daily one: the extra
        passage on offer when it was scanned, or None when none was."""
        if not self.extra_offered():
            return None
        rec = self.extra_record()
        if not rec or not rec.get("text"):
            return None
        return {"n": rec.get("n"), "text": rec["text"], "words": rec.get("words"),
                "by": rec.get("by"), "title": rec.get("title")}

    async def _settle_credit(self, page_id: int) -> None:
        """An extra page that counts at `extra.legibility` — or on a parent's say-so —
        earns its day off every timeout standing for him, once; one that stops
        counting after it had, gives the day back. Idempotent: the page's `credit`
        column says what has been done."""
        p = self.ctx.db.handwriting_page(page_id)
        tmo = getattr(self.ctx, "timeouts", None)
        if p is None or p.get("kind") != EXTRA or tmo is None:
            return
        ecfg = self.cfg.extra
        days = max(1, int(ecfg.days_off))
        counted = p["status"] == ACCEPTED
        by_parent = (p.get("decided_by") or "").startswith("user:")
        legible = (p.get("legibility") or 0) >= float(ecfg.legibility)
        earns = counted and (legible or by_parent)
        if earns and not p.get("credit"):
            today_so_far = [c for c in self.ctx.db.handwriting_credits(self.subject, p["day"])
                            if c["id"] != page_id]
            if len(today_so_far) >= max(1, int(ecfg.per_day)):
                return                             # today's already earned; the page counts
            pct = round((p.get("legibility") or 0) * 100)
            why = (f"{self._name()}'s extra page ({pct}% read back"
                   + (f", counted by {p['decided_by'][5:]}" if by_parent else "") + ")")
            done: list[str] = []
            for t in self._timeouts_for():
                try:
                    await tmo.credit(t.id, days, why, what=f"page:{page_id}")
                    done.append(t.id)
                except Exception as e:
                    log.warning("could not credit timeout %s: %s", t.id, e)
            if done:
                self.ctx.db.update_handwriting_page(page_id, credit=",".join(done))
                self._write_ahead_extra()
        elif not earns and p.get("credit"):
            who = p["decided_by"][5:] if by_parent else "Warden"
            for tid in p["credit"].split(","):
                try:
                    await tmo.credit(tid, -days, f"{self._name()}'s extra page was thrown "
                                     f"out by {who} after it had earned the day",
                                     what=f"page:{page_id}")
                except KeyError:
                    pass                           # that timeout is over: nothing to give back
                except Exception as e:
                    log.warning("could not take the day back from %s: %s", tid, e)
            self.ctx.db.update_handwriting_page(page_id, credit=None)

    def _write_ahead_extra(self) -> None:
        """The next extra passage, in the background, so the strip has it at once."""
        async def ahead():
            await self.ensure_extra(fallback=False)
        t = asyncio.ensure_future(ahead())
        self._bg.add(t)
        t.add_done_callback(self._bg.discard)

    def _name(self) -> str:
        s = self.ctx.config.subject(self.subject) if hasattr(self.ctx.config, "subject") else None
        return (s.name.split()[0] if s and s.name else self.subject.title())

    def extra_view(self, day: date) -> dict[str, Any]:
        """For his strip: the extra page on offer (while a timeout stands), its terms,
        and how today's attempts at it went. No transcripts."""
        ecfg = getattr(self.cfg, "extra", None)
        offered = self.extra_offered()
        rec = self.extra_record() if offered else None
        pages = [r for r in self.ctx.db.handwriting_day(self.subject, day.isoformat())
                 if r.get("kind") == EXTRA]
        earned = [r for r in pages if r.get("credit")]
        last = pages[-1] if pages else None
        v: dict[str, Any] = {
            "offered": bool(offered and rec and rec.get("text")),
            "need": float(ecfg.legibility) if ecfg else 0.95,
            "days_off": int(ecfg.days_off) if ecfg else 1,
            "per_day": int(ecfg.per_day) if ecfg else 1,
            "today": {"pages": len(pages), "earned": len(earned),
                      "last": ({"page_id": last["id"], "status": last["status"],
                                "legibility": last.get("legibility"), "words": last.get("words"),
                                "earned": bool(last.get("credit")),
                                "problem": last.get("problem") or ""} if last else None)},
        }
        if v["offered"]:
            v.update(passage=rec["text"], words=rec.get("words") or len(words_of(rec["text"])),
                     number=int(rec.get("n") or 0) + 1)
            v["for"] = [{"service": t.service, "until": t.until} for t in self._timeouts_for()]
        return v

    def extra_info(self) -> Optional[dict[str, Any]]:
        """For a parent: the extra passage on offer, its terms, and the tally."""
        ecfg = getattr(self.cfg, "extra", None)
        if ecfg is None:
            return None
        rec = self.extra_record() or {}
        credits = self.ctx.db.handwriting_credits(self.subject)
        return {"enabled": bool(ecfg.enabled), "offered": self.extra_offered(),
                "words_asked": int(ecfg.words), "need": float(ecfg.legibility),
                "days_off": int(ecfg.days_off), "per_day": int(ecfg.per_day),
                "number": int(rec["n"] if rec.get("n") is not None else self.extra_number()) + 1,
                "text": rec.get("text", ""), "words": rec.get("words"),
                "by": rec.get("by"), "title": rec.get("title"), "why": rec.get("why"),
                "earned": len(credits),
                "earned_today": len(self.ctx.db.handwriting_credits(
                    self.subject, self.today().isoformat()))}

    # ── spot the mistakes (proofread.py) ─────────────────────────────────────
    # A day's spotting is one kv record, {"day", "sets": [exercise, …]}: the last set is
    # the one on his strip. The first is made the first time the day is looked at (or at
    # midnight): on a writing day it is the passage he copies, on a day off a passage
    # just for spotting. "Another passage" adds a set, any time — he can do as many as
    # he likes, and the day's tick (`mistakes_spotted_today`) is any set finished.
    def _spot_key(self, day: date) -> str:
        return f"handwriting:spot:{self.subject}:{day.isoformat()}"

    def spot_day(self, day: date) -> Optional[dict[str, Any]]:
        raw = self.ctx.db.get_kv(self._spot_key(day))
        if not raw:
            return None
        with contextlib.suppress(ValueError):
            rec = json.loads(raw)
            if isinstance(rec, dict) and rec.get("sets"):
                return rec
        return None

    def _save_spot(self, rec: dict) -> None:
        self.ctx.db.set_kv(self._spot_key(date.fromisoformat(rec["day"])), json.dumps(rec))

    def _current(self, day: date) -> Optional[dict[str, Any]]:
        """The exercise on his strip for `day`, or None."""
        rec = self.spot_day(day)
        return rec["sets"][-1] if rec else None

    def spotted(self, day: date) -> int:
        """Passages he has found every mistake in on `day`."""
        return sum(1 for s in (self.spot_day(day) or {}).get("sets") or []
                   if s.get("done_at"))

    def _exercise(self, day: date, p: dict, k: int, src: str) -> Optional[dict]:
        """A correct passage record → an exercise: the mistakes put in, nothing tried yet."""
        planted = proofread.plant(p.get("text") or "", self.cfg.spot.mistakes,
                                  f"{self.subject}:{day.isoformat()}:{k}",
                                  p.get("names") or (), p.get("lists") or ())
        if planted is None:
            return None
        keep = {x: p[x] for x in ("n", "by", "title", "words", "why", "question", "answer",
                                  "answer_words", "ask", "names", "lists")
                if p.get(x) is not None}
        compounds = proofread.compounds_in(planted["text"].split(), p.get("compounds") or ())
        return {**keep, **planted, "from": src, "k": k, "made_at": _now(), "checks": [],
                "compounds": compounds, "compound_checks": [], "mistakes_at": None,
                "done_at": None}

    # ── the day's challenge (challenge.py) ───────────────────────────────────
    # The step after the mistakes. It used to be the compound words every time; now it
    # is whichever kind of challenge has gone longest without a turn, out of the few
    # Atom says he is weakest at. A passage keeps EITHER its compound words (when it is
    # their turn — that step is unchanged) or a `challenge` of another kind.
    def _challenge_cfg(self):
        c = getattr(self.cfg, "challenge", None)
        return c if c is not None and c.enabled else None

    def atom_topics(self) -> dict[str, Any]:
        """His Atom score for every topic, as the Atom adapter last stored it:
        {"at", "topics": [{subject, topic, subtopic, atom, score, …}]} — or {}."""
        raw = self.ctx.db.get_kv(f"extra:atom:topics:{self.subject}")
        if raw:
            with contextlib.suppress(ValueError):
                rec = json.loads(raw)
                if isinstance(rec, dict) and isinstance(rec.get("topics"), list):
                    return rec
        return {}

    @staticmethod
    def _kind_of(ex: dict) -> Optional[str]:
        """Which kind of challenge a passage carried: its own, else the compound
        words — every passage before 2026-11-28 — when it had any."""
        ch = ex.get("challenge")
        if isinstance(ch, dict) and ch.get("kind"):
            return ch["kind"]
        return challenge.COMPOUNDS if ex.get("compounds") else None

    def challenge_history(self, day: date, today_sets: Optional[list] = None,
                          back: int = 21) -> list[str]:
        """The kinds he has been given, most recent first, back three weeks."""
        out: list[str] = []
        for d in range(back):
            sets = (today_sets if d == 0 and today_sets is not None
                    else (self.spot_day(day - timedelta(days=d)) or {}).get("sets") or [])
            for ex in reversed(sets):
                k = self._kind_of(ex)
                if k:
                    out.append(k)
        return out

    def challenge_turns(self, day: date, today_sets: Optional[list] = None) -> list[str]:
        """Every kind in the order it would be tried for the next passage: the pool
        (his weakest `areas`, by Atom), least recently given first, then the rest as
        fall-backs — ending with the ones code can always make."""
        cfg = self._challenge_cfg()
        if cfg is None:
            return []
        topics = self.atom_topics().get("topics") or []
        pool = challenge.pool(topics, cfg.areas, cfg.kinds)
        turns = challenge.turn_order(pool, self.challenge_history(day, today_sets))
        rest = [k for k, _ in challenge.ranked(topics) if k not in turns]
        return turns + sorted(rest, key=lambda k: k not in challenge.CODE_ONLY)

    async def _set_challenge(self, day: date, ex: dict, today_sets: Optional[list] = None,
                             model: bool = True) -> None:
        """Give a new exercise its challenge. With `model` off (past the day's
        allowance of model-written passages) only the kinds code makes are tried."""
        if self._challenge_cfg() is None:
            return
        ok, _why = self.writer.available()
        ask = None
        if model and ok:
            async def ask(system: str, user: str) -> dict:
                return await self.ctx.compiler.complete_json(
                    system, user, model=self.ctx.settings.eval_model or None,
                    purpose="handwriting:challenge")
        seed = f"{self.subject}:{day.isoformat()}:{ex.get('k')}"
        for kind in self.challenge_turns(day, today_sets):
            if kind == challenge.COMPOUNDS:
                if ex.get("compounds"):
                    return                       # their turn, and the passage has some
                continue
            if challenge.KINDS[kind].model and ask is None:
                continue
            try:
                ch = await challenge.build(kind, ex.get("text") or "", seed,
                                           ex.get("names") or (), ask)
            except Exception as e:
                log.warning("could not make a %s challenge: %s: %s", kind,
                            type(e).__name__, e)
                ch = None
            if ch:
                ex["challenge"] = ch
                ex["challenge_checks"] = []
                ex["compounds"] = []             # one step after the mistakes, not two
                return

    def challenge_info(self, day: date) -> Optional[dict[str, Any]]:
        """For a parent: what Atom says he finds hard, which kinds of challenge that
        puts in rotation, and whose turn is next."""
        cfg = getattr(self.cfg, "challenge", None)
        if cfg is None:
            return None
        rec = self.atom_topics()
        topics = rec.get("topics") or []
        pool = challenge.pool(topics, cfg.areas, cfg.kinds)
        history = self.challenge_history(day)
        turns = challenge.turn_order(pool, history)
        kinds = []
        for k, score in challenge.ranked(topics, cfg.kinds):
            kd = challenge.KINDS[k]
            want = {(a.lower(), b.lower()) for a, b in kd.atoms}
            kinds.append({
                "kind": k, "label": kd.label, "score": score, "in_rotation": k in pool,
                "last": history.index(k) if k in history else None,
                "topics": [{"subject": t.get("subject"), "atom": t.get("atom"),
                            "score": t.get("score")} for t in topics
                           if (str(t.get("subject", "")).lower(),
                               str(t.get("atom", "")).lower()) in want]})
        weakest = sorted((t for t in topics if t.get("subject") in ("English", "Verbal Reasoning")),
                         key=lambda t: t.get("score") or 0)[:8]
        return {"enabled": bool(cfg.enabled), "areas": int(cfg.areas), "atom_at": rec.get("at"),
                "kinds": kinds, "next": turns[0] if turns else None,
                "weakest": [{"subject": t.get("subject"), "atom": t.get("atom"),
                             "score": t.get("score")} for t in weakest]}

    async def _extra(self, day: date, k: int, fallback: bool = True,
                     model: bool = True) -> Optional[dict]:
        """A passage just for spotting — a day off's, or "another one": written by the
        model at today's length (with a question, in case he copies it), else from the
        list. With `fallback` off, a model that can't be reached gives None."""
        listed = load_passages(self.cfg.task)
        p: Optional[dict] = None
        if model and self._model_writes(day):
            n = self._number(day)
            ok, why = self.writer.available()
            try:
                if not ok:
                    raise RuntimeError(why)
                p = await self.writer.write(
                    n + 1, self.target_words(day),
                    [listed[(n + k + i) % len(listed)] for i in range(3)] if listed else [],
                    self._recent_titles(n, day=day),
                    question_kind(n + k + 1) if self.cfg.task.question else "")
                p = {**p, "n": n}
            except Exception as e:
                log.warning("could not write a passage to spot mistakes in (%s, #%d): %s",
                            day, k + 1, e)
                if not fallback:
                    return None
                p = None
        ex = self._exercise(day, p, k, "extra") if p else None
        if ex is None and listed:
            ex = self._exercise(day, {"text": listed[(day.toordinal() + k) % len(listed)],
                                      "by": "file"}, k, "extra")
        return ex

    async def ensure_spot(self, day: date, fallback: bool = True) -> Optional[dict]:
        """`day`'s spotting, its first passage made now if it isn't yet."""
        rec = self.spot_day(day)
        if rec is not None:
            return rec
        async with self._spotting:
            rec = self.spot_day(day)
            if rec is not None:
                return rec
            ex = None
            if self.day_view(day)["due"]:
                p = await self.ensure_passage(day, fallback=fallback)
                if p and p.get("text"):
                    ex = self._exercise(day, p, 0, "passage")
            if ex is None:
                ex = await self._extra(day, 0, fallback)
            if ex is None:
                return None
            await self._set_challenge(day, ex, [])
            rec = {"day": day.isoformat(), "sets": [ex]}
            self._save_spot(rec)
        await self._audit_spot(ex, "set")
        return rec

    async def spot_new(self) -> dict[str, Any]:
        """ "Another passage" — a fresh one with fresh mistakes, whenever he likes.

        Past `spot.new_per_day` model-written ones in a day they come from the list, so
        a child pressing it all afternoon can't run up a bill.
        """
        day = self.today()
        await self.ensure_spot(day)
        async with self._spotting:
            rec = self.spot_day(day) or {"day": day.isoformat(), "sets": []}
            k = len(rec["sets"])
            made = sum(1 for s in rec["sets"] if s.get("from") == "extra"
                       and s.get("by") == "model")
            by_model = made < max(0, int(self.cfg.spot.new_per_day))
            ex = await self._extra(day, k, model=by_model)
            if ex is None:
                raise SpotMissing("no passage could be found")
            await self._set_challenge(day, ex, rec["sets"], model=by_model)
            rec["sets"].append(ex)
            self._save_spot(rec)
        await self._audit_spot(ex, "set")
        return self.spot_view(day) or {}

    @staticmethod
    def _stage(ex: dict) -> str:
        """Where he is in a passage: finding the 'mistakes', then its second step —
        the 'compounds', or a 'challenge' of another kind — then 'done'."""
        if ex.get("done_at"):
            return "done"
        if not ex.get("mistakes_at"):
            return "mistakes"
        return "challenge" if ex.get("challenge") else "compounds"

    async def spot_check(self, marked: list[Any], day: str = "",
                         k: Optional[int] = None, stage: str = "") -> dict[str, Any]:
        """One press of Check: the words he marked, judged against the step he's on —
        the mistakes, then the compound words — in today's current set.

        `day`/`k`/`stage` say what his screen was showing; a passage that's been
        replaced (midnight, or "another passage" in another tab), or a step already
        done, is SpotStale, not judged.
        """
        today = self.today()
        if day and day != today.isoformat():
            raise SpotStale("that was yesterday's passage")
        async with self._spotting:
            rec = self.spot_day(today)
            if rec is None:
                raise SpotMissing("there's no passage yet today")
            ex = rec["sets"][-1]
            if k is not None and int(k) != ex.get("k"):
                raise SpotStale("there's a newer passage")
            now = self._stage(ex)
            if now == "done":
                return {**(self.spot_view(today) or {}), "result": None}
            if stage and stage != now:
                raise SpotStale("that step is done already")
            if now == "mistakes":
                res = proofread.judge(ex, marked)
                log_to = "checks"
            elif now == "challenge":
                res = challenge.judge(ex["challenge"], marked,
                                      str(ex.get("text") or "").split())
                log_to = "challenge_checks"
            else:
                st = proofread.compound_stage(ex)
                res = proofread.judge(st, marked, proofread.loose(st["shown"]))
                log_to = "compound_checks"
            if not res["refused"]:
                ex.setdefault(log_to, []).append(
                    {"at": _now(), "marked": res["marked"], "found": res["found"],
                     "extra": res["extra"]})
                if res["done"]:
                    if now == "mistakes":
                        ex["mistakes_at"] = _now()
                    if now != "mistakes" or not (ex.get("compounds") or ex.get("challenge")):
                        ex["done_at"] = _now()
                self._save_spot(rec)
            finished = res["done"] and bool(ex.get("done_at"))
        if finished:
            await self._audit_spot(ex, "done")
            await self.publish()             # the gate on the first, the count on each
        return {**(self.spot_view(today) or {}),
                "result": {**{k2: res[k2] for k2 in ("found", "total", "extra", "done",
                                                     "refused")}, "stage": now}}

    def spot_view(self, day: Optional[date] = None) -> Optional[dict[str, Any]]:
        """For his strip. Finding the mistakes: the words as shown, how many there are,
        how his last check went and — once a check has found at least half — what
        kinds are still to find; never where they are. Then the fixes, and the
        passage the right way round to find the compound words in. Then those, split
        into their parts, and the passage to copy."""
        day = day or self.today()
        rec = self.spot_day(day)
        if rec is None:
            return None
        ex = rec["sets"][-1]
        stage = self._stage(ex)
        done = stage == "done"
        mchecks = ex.get("checks") or []
        cchecks = ex.get("compound_checks") or []
        ch = ex.get("challenge") if isinstance(ex.get("challenge"), dict) else None
        hchecks = ex.get("challenge_checks") or []
        checks = (cchecks if stage == "compounds" else hchecks if stage == "challenge"
                  else mchecks)
        last = checks[-1] if checks else None
        right = str(ex.get("text") or "").split()
        # Before he checks he is told only how many there are (Cliff, 2026-11-08: "it
        # should simply say there are X mistakes to find — not tell him what they are").
        # After a check that missed some, which KINDS are still to find is his hint —
        # but only a check that found at least half (Cliff, 2026-11-09: random taps were
        # buying it). The shaded sentence is earned the same way.
        total = (int(ch.get("total") or 0) if stage == "challenge" else
                 len((ex.get("compounds") if stage == "compounds" else ex.get("mistakes"))
                     or []))
        clue_at = proofread.clue_at(total)
        earned = bool(last) and int(last.get("found") or 0) >= clue_at
        missing: dict[str, int] = {}
        hint: list[list[int]] = []
        wrong: list[int] = []
        late = len(checks) >= max(1, int(self.cfg.spot.hint_after))
        if earned and stage == "mistakes":
            left = proofread.unfound(ex, last.get("marked") or [])
            missing = proofread.tell({"mistakes": left})
        if earned and late and stage == "challenge":
            # the same clue in the challenge's own terms: the sentence that still holds
            # a word to find, or which of the questions are still wrong
            if ch.get("mech") == challenge.TAP:
                hint = proofread.hint(challenge.stage(ch, right, ex.get("sentences")),
                                      last.get("marked") or [])
            elif ch.get("mech") == challenge.CHOICE:
                wrong = challenge.wrong(ch, last.get("marked") or [])
        elif earned and late:
            hint = proofread.hint(proofread.compound_stage(ex) if stage == "compounds"
                                  else ex, last.get("marked") or [])
        # the passage itself: with its mistakes in until he has found them; the right
        # way round after — unless the challenge is one the passage would answer
        hide = stage == "challenge" and not ch.get("passage", True)
        v: dict[str, Any] = {
            "day": rec["day"], "k": ex.get("k"), "stage": stage, "done": done,
            "shown": ((ex.get("shown") or []) if stage == "mistakes"
                      else [] if hide else right),
            "total": len(ex.get("mistakes") or []), "missing": missing,
            "clue_at": clue_at,
            "compound_total": len(ex.get("compounds") or []),
            "checks": len(checks), "mistake_checks": len(mchecks),
            "compound_checks": len(cchecks),
            "challenge_total": int(ch.get("total") or 0) if ch else 0,
            "challenge_checks": len(hchecks),
            # what to do, and to what — its answers only once it's finished
            "challenge": ((challenge.reveal(ch) if done else
                           {**challenge.public(ch), "wrong": wrong}
                           if stage == "challenge" else
                           {k2: ch.get(k2) for k2 in ("kind", "label")}) if ch else None),
            "from": ex.get("from"), "sets": len(rec["sets"]),
            "sets_done": self.spotted(day),
            "last": {"found": last["found"], "extra": last["extra"]} if last else None,
            "marked": [] if done else ((last or {}).get("marked") or []),
            "hint": [] if done else hint,
        }
        if stage != "mistakes":
            known = proofread.names_in(right, ex.get("names") or ())
            fixes = []
            for m in ex.get("mistakes") or []:
                f = {k2: m[k2] for k2 in ("i", "at", "type", "wrong", "right", "why")}
                # explained afresh from the correct text, so a better explanation reaches
                # passages already set (the one stored is the fallback)
                if 0 <= m["i"] < len(right):
                    f["why"] = (proofread.explain(m["kind"], right, m["i"], known,
                                                  ex.get("lists") or ()) or m["why"])
                fixes.append(f)
            v["fixes"] = fixes
        if done:
            v.update(text=ex.get("text", ""), question=ex.get("question"),
                     compounds=[{"i": cw["i"], "at": cw["at"], "word": cw["word"],
                                 "parts": cw["parts"]} for cw in ex.get("compounds") or []])
        return v

    def spot_info(self, day: date) -> Optional[dict[str, Any]]:
        """For a parent: every passage of the day, its mistakes and every check (each
        flagged `repeat` when its marks are the same as the check before)."""
        rec = self.spot_day(day)
        if rec is None:
            return None

        def checks_of(checks: list, as_set: bool = True) -> list[dict]:
            out, prev = [], None
            for c in checks:
                # taps are a set of words; answers and an order are a list, as given
                marked = (sorted if as_set else list)(c.get("marked") or [])
                out.append({**{k2: c.get(k2) for k2 in ("at", "found", "extra")},
                            "repeat": marked == prev})
                prev = marked
            return out

        sets = []
        for ex in rec["sets"]:
            sets.append({
                "k": ex.get("k"), "from": ex.get("from"), "by": ex.get("by"),
                "title": ex.get("title"), "text": ex.get("text"), "shown": ex.get("shown"),
                "mistakes": [{k2: m[k2] for k2 in ("i", "kind", "type", "wrong", "right")}
                             for m in ex.get("mistakes") or []],
                "checks": checks_of(ex.get("checks") or []),
                "compounds": [{"word": cw["word"], "parts": cw["parts"]}
                              for cw in ex.get("compounds") or []],
                "compound_checks": checks_of(ex.get("compound_checks") or []),
                "challenge": ({"kind": ch["kind"], "label": ch.get("label"),
                               "total": ch.get("total"), "by": ch.get("by"),
                               "answers": challenge.answers(ch),
                               "checks": checks_of(ex.get("challenge_checks") or [],
                                                   ch.get("mech") == challenge.TAP)}
                              if (ch := ex.get("challenge")) else None),
                "made_at": ex.get("made_at"), "done_at": ex.get("done_at")})
        return {"day": rec["day"], "sets": sets}

    def _attempts(self, ex: dict) -> dict[str, Any]:
        """How he got on with one passage: each step's tries (proofread.attempts),
        and where it ended up."""
        hint_after = int(self.cfg.spot.hint_after)
        comps = ex.get("compounds") or []
        return {
            "mistakes": proofread.attempts(ex.get("checks") or [],
                                           len(ex.get("mistakes") or []), hint_after),
            # None when the passage has no compound words to find
            "compounds": proofread.attempts(ex.get("compound_checks") or [], len(comps),
                                            hint_after, kinds=False) if comps else None,
            # None when its second step was the compound words (or it had none)
            "challenge": ({**proofread.attempts(
                ex.get("challenge_checks") or [], int(ch.get("total") or 0), hint_after,
                kinds=False, as_set=ch.get("mech") == challenge.TAP),
                "kind": ch["kind"], "label": ch.get("label")}
                if (ch := ex.get("challenge")) else None),
        }

    def spot_attempts(self, days: int = 14) -> list[dict[str, Any]]:
        """For a parent tracking his attempts: a day at a time, newest first, every
        passage he was given and how each step went — tries, the first try's score,
        presses that changed nothing, whether a clue helped, how long it took — and
        how it ended: `done`, `skipped` (another passage asked for before a single
        check), `left` (tried, then another asked for), `going` (today's, tried, not
        finished), `unfinished` (an earlier day's) or `untried`."""
        out = []
        today = self.today()
        for d in range(max(0, int(days))):
            day = today - timedelta(days=d)
            rec = self.spot_day(day)
            if rec is None:
                continue
            passages = []
            for n, ex in enumerate(rec["sets"]):
                last = n == len(rec["sets"]) - 1
                tried = bool(ex.get("checks"))
                if ex.get("done_at"):
                    status = "done"
                elif not tried:
                    status = "untried" if last else "skipped"
                elif not last:
                    status = "left"
                else:
                    status = "going" if day == today else "unfinished"
                passages.append({
                    "k": ex.get("k"), "from": ex.get("from"), "by": ex.get("by"),
                    "title": ex.get("title"), "status": status,
                    "made_at": ex.get("made_at"), "done_at": ex.get("done_at"),
                    **self._attempts(ex)})
            out.append({"day": rec["day"], "passages": passages,
                        "done": sum(1 for p in passages if p["status"] == "done")})
        return out

    async def _audit_spot(self, ex: dict, what: str) -> None:
        total = len(ex.get("mistakes") or [])
        comps = ex.get("compounds") or []
        target = f"spot the mistakes · passage {int(ex.get('k') or 0) + 1}"
        if what == "set":
            where = ("in the passage he copies today" if ex.get("from") == "passage"
                     else "in a passage just for spotting")
            if ex.get("title"):
                where += f" — “{ex['title']}”"
            if ex.get("by") == "file":
                where += " (from the list)"
            kinds = ", ".join(f"{n} {k.replace('_', ' ')}"
                              for k, n in proofread.tell(ex).items())
            ch = ex.get("challenge")
            detail = (f"set: {total} mistakes ({kinds})"
                      + (f" and {len(comps)} compound words "
                         f"({', '.join(cw['word'] for cw in comps)})" if comps else "")
                      + (f", then a challenge — {ch.get('label')}: "
                         f"{'; '.join(challenge.answers(ch))}" if ch else "")
                      + f" {where}")
        else:
            def how(a: dict, what_: str) -> str:
                n, first = a["total"], a["first"] or {"found": 0, "extra": 0}
                said = (f"found all {n} {what_} on the first try" if a["tries"] <= 1 else
                        f"found all {n} {what_} in {a['tries']} tries (first try: "
                        f"{first['found']} of {n}"
                        + (f", {first['extra']} marked that were fine" if first["extra"]
                           else "") + ")")
                if a["repeats"]:
                    said += (f", plus {a['repeats']} press{'es' if a['repeats'] > 1 else ''}"
                             " of Check with nothing changed")
                return said + (", with a clue" if a["clue"] else "")
            att = self._attempts(ex)
            detail = how(att["mistakes"], "mistakes")
            if att["compounds"]:
                detail += "; " + how(att["compounds"], "compound words")
            if att["challenge"]:
                a = att["challenge"]
                detail += (f"; {a['label']}: done "
                           + ("on the first try" if a["tries"] <= 1 else
                              f"in {a['tries']} tries (first try: "
                              f"{(a['first'] or {'found': 0})['found']} of {a['total']})")
                           + (f", plus {a['repeats']} repeat press"
                              f"{'es' if a['repeats'] > 1 else ''}" if a["repeats"] else ""))
        await self.ctx.audit(f"handwriting:{self.subject}", "handwriting.spot", target,
                             detail)

    # ── lifecycle ────────────────────────────────────────────────────────────
    async def start(self) -> None:
        await self.housekeep()
        await self.publish()
        self._loop_task = asyncio.create_task(self._loop())
        self._midnight = asyncio.create_task(self._roll())
        self._write_ahead(self.today(), spot=True)

    async def stop(self) -> None:
        for t in (self._loop_task, self._midnight, *self._bg):
            if t:
                t.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await t
        self._loop_task = self._midnight = None
        self._bg.clear()

    async def _loop(self) -> None:
        while True:
            try:
                await self.poll()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("handwriting poll crashed")
            await asyncio.sleep(max(5, int(self.cfg.poll_seconds or 30)))

    async def _roll(self) -> None:
        """Republish at local midnight, so yesterday's page stops counting."""
        while True:
            now = datetime.now(self._tz())
            nxt = datetime.combine(now.date() + timedelta(days=1), datetime.min.time(),
                                   tzinfo=now.tzinfo)
            await asyncio.sleep(max(30.0, (nxt - now).total_seconds() + 30))
            try:
                await self.publish()
            except Exception:
                log.exception("could not roll the handwriting signals over")
            self._write_ahead(self.today(), spot=True)

    async def housekeep(self) -> None:
        """Start-up tidying, before the first publish so the signals start out right.

        * A read the last shutdown cut off is left as 'reading' with nothing to pick it
          up again — Luke's strip would say "waiting for a grown-up" all day. It goes
          back to the automatic retry, which reads it on the first poll.
        * Today's verdicts are re-made under the current config from what was already
          read (no model call), so a changed setting — writing_decides above all —
          applies to a page he scanned earlier today, not only to the next one.
        """
        n = self.ctx.db.handwriting_unstick(
            self.subject, WAITING, "the read was interrupted by a restart — reading it "
            "again", _now())
        if n:
            log.info("handwriting: %d interrupted read(s) handed back to the retry", n)
        await self.redecide_today()

    async def redecide_today(self) -> list[int]:
        """Re-make today's Warden-made verdicts from the stored readings. → changed ids.

        Pages a parent decided are left alone, and so are earlier days: a day that is
        over stays as it was decided. Only a change of verdict gets a line in the feed.
        """
        day = self.today()
        since = (day - timedelta(days=REPEAT_LOOKBACK_DAYS)).isoformat()
        earlier = self.ctx.db.handwriting_counted_before(self.subject, day.isoformat(), since)
        changed: list[int] = []
        for p in self.ctx.db.handwriting_day(self.subject, day.isoformat()):
            if (p.get("decided_by") != "warden" or p["status"] not in FROM_READING
                    or not isinstance(p.get("reading"), dict)):
                continue
            a = assess(p["reading"], day, self.cfg, earlier, p.get("passage") or "",
                       p.get("task"), (p.get("task") or {}).get("extra"),
                       grade_of((p.get("grading") or {}).get("reads") or []))
            if (a.status, a.problem, a.detail, a.answer, a.kind) == (
                    p["status"], p.get("problem") or "", p.get("detail") or "",
                    p.get("answer_mark"), p.get("kind") or PAGE):
                continue
            self.ctx.db.update_handwriting_page(
                p["id"], status=a.status, problem=a.problem, detail=a.detail,
                words=a.words, legibility=a.legibility, answer_mark=a.answer, kind=a.kind,
                decided_at=_now())
            await self._settle_credit(p["id"])
            if a.status != p["status"]:
                changed.append(p["id"])
                await self._audit(p["id"], note="re-decided at start-up under the "
                                  "current settings")
        return changed

    # ── watching ─────────────────────────────────────────────────────────────
    async def poll(self) -> list[int]:
        """Look in the inbox once; read whatever has finished arriving. → new page ids."""
        async with self._lock:
            try:
                inbox = self.inbox()
            except Exception as e:
                self.last_poll = {"at": _now(), "ok": False, "error": str(e), "files": 0}
                return []
            if inbox is None:
                self.last_poll = {"at": _now(), "ok": None, "error": "", "files": 0}
                return []
            try:
                files = await asyncio.to_thread(inbox.list)
            except Exception as e:
                self.last_poll = {"at": _now(), "ok": False, "files": 0,
                                  "error": f"{type(e).__name__}: {e}"}
                log.warning("could not list %s: %s", inbox.describe(), e)
                return []
            self.last_poll = {"at": _now(), "ok": True, "error": "", "files": len(files)}

            watching = self.ctx.db.get_kv(_WATCHING_KEY)
            if watching != inbox.describe():
                # A folder Warden has never watched: whatever is already in it was not
                # scanned for today. Note it and move on, rather than reading (and
                # paying for) a backlog of old pages.
                for f in files:
                    if not self.ctx.db.handwriting_known(f.name, f.size, int(f.mtime)):
                        self._record(f, SKIPPED, detail="already in the folder when "
                                     "Warden started watching it")
                self.ctx.db.set_kv(_WATCHING_KEY, inbox.describe())
                return []

            ready = self._settled(files)
            new: list[int] = []
            for f in ready:
                pid = await self._take(inbox, f)
                if pid:
                    new.append(pid)
            retried = await self._retry_failed_reads()
        # A retry that lands is as much news as a new file: without this a page the
        # retry accepted stayed "waiting for a grown-up" on the bus — the gate shut —
        # while the strip, which reads the database, said it was done.
        if new or retried:
            await self.publish()
            # A page that counted makes tomorrow's passage the next one: write it now,
            # while nobody is waiting for it.
            self._write_ahead(self.today() + timedelta(days=1))
        return new

    def _settled(self, files: list[InboxFile]) -> list[InboxFile]:
        """Files unchanged for `settle_seconds` that Warden has not looked at yet."""
        now = time.monotonic()
        settle = max(0, int(self.cfg.settle_seconds))
        ready: list[InboxFile] = []
        present = set()
        for f in files:
            present.add(f.name)
            mt = int(f.mtime)
            if self.ctx.db.handwriting_known(f.name, f.size, mt):
                self._pending.pop(f.name, None)
                continue
            prev = self._pending.get(f.name)
            if prev is None or prev[:2] != (f.size, mt):
                self._pending[f.name] = (f.size, mt, now)
                if settle == 0:
                    ready.append(f)
                continue
            if now - prev[2] >= settle:
                ready.append(f)
        for gone in set(self._pending) - present:
            self._pending.pop(gone, None)
        return ready

    def _record(self, f: InboxFile, status: str, **fields: Any) -> int:
        day = self.today()
        # What he was looking at: the passage on his strip — which, once he has asked
        # for another, may not be the day's first — else the day's passage.
        rec = self._current(day) or self.passage_record(day) or {}
        # The question travels with the page, so marking it (and re-marking it after a
        # restart) never depends on the passage store.
        keep = ("n", "by", "words") + (("question", "answer", "answer_words")
                                       if self.cfg.task.question else ())
        task = {k: rec[k] for k in keep if k in rec}
        # …and the extra passage on offer, so the read can tell which one this page is
        extra = self._extra_task()
        if extra:
            task["extra"] = extra
        return self.ctx.db.add_handwriting_page(
            subject=self.subject, day=day.isoformat(), seen_at=_now(),
            file=f.name, file_size=f.size, file_mtime=int(f.mtime), status=status,
            decided_by="warden", decided_at=_now(), passage=rec.get("text") or None,
            task=task or None, kind=PAGE, **fields)

    async def _take(self, inbox: Inbox, f: InboxFile) -> Optional[int]:
        self._pending.pop(f.name, None)
        if f.size > MAX_FILE_BYTES:
            pid = self._record(f, UNREADABLE_FILE, problem="The scan didn't come through "
                               "properly — try scanning it again.",
                               detail=f"file is {f.size // (1024 * 1024)} MB — too big")
            await self._audit(pid)
            return pid
        try:
            data = await asyncio.to_thread(inbox.read, f.name)
        except Exception as e:
            log.warning("could not read %s: %s", f.name, e)
            return None                       # not recorded: the next poll tries again
        sha = hashlib.sha256(data).hexdigest()
        dup = self.ctx.db.handwriting_by_sha(sha)
        if dup:
            self._record(f, DUPLICATE, sha256=sha, detail=f"the same file as page #{dup['id']}")
            return None
        try:
            jpeg, pages = await asyncio.to_thread(render_page, data, f.name)
        except Exception as e:
            pid = self._record(f, UNREADABLE_FILE, sha256=sha,
                               problem="The scan didn't come through properly — try "
                               "scanning it again.", detail=f"{type(e).__name__}: {e}")
            await self._audit(pid)
            return pid
        # Normally written long before (he was shown it); this covers a scan on a day
        # nobody opened the page.
        await self.ensure_passage(self.today())
        await self.ensure_extra()
        pid = self._record(f, READING, sha256=sha, pages=pages)
        path = self.image_path(pid)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(jpeg)
        await self.read_page(pid)
        return pid

    async def _retry_failed_reads(self) -> list[int]:
        """Read again the pages a failed call (or no key) left waiting. → their ids."""
        ok, _ = self.reader.available()
        if not ok:
            return []
        cutoff = (datetime.now().astimezone() - RETRY_AFTER).isoformat()
        done: list[int] = []
        for p in self.ctx.db.handwriting_retry_due(self.subject, MAX_READS):
            if (p.get("reads") or 0) and (p.get("decided_at") or "") > cutoff:
                continue
            if self.image_path(p["id"]).exists():
                await self.read_page(p["id"])
                done.append(p["id"])
        return done

    # ── reading and deciding ─────────────────────────────────────────────────
    async def read_page(self, page_id: int) -> dict:
        """Read one stored page and decide it. Also what a parent's "read again" does."""
        page = self.ctx.db.handwriting_page(page_id)
        if page is None:
            raise KeyError(page_id)
        ok, why = self.reader.available()
        if not ok:
            self.ctx.db.update_handwriting_page(
                page_id, status=NEEDS_REVIEW, problem=WAITING, detail=why,
                decided_by="warden", decided_at=_now())
            await self._audit(page_id)
            return self.ctx.db.handwriting_page(page_id)
        try:
            jpeg = self.image_path(page_id).read_bytes()
            reading, ref = await self.reader.read(jpeg)
        except Exception as e:
            log.warning("could not read page %s: %s", page_id, e)
            self.ctx.db.update_handwriting_page(
                page_id, status=NEEDS_REVIEW, problem=WAITING,
                detail=f"could not read it: {type(e).__name__}: {e}",
                decided_by="warden", decided_at=_now(), reads=(page.get("reads") or 0) + 1)
            await self._audit(page_id)
            return self.ctx.db.handwriting_page(page_id)

        # How neatly it is written: a second look at the same scan. A page nobody could
        # grade (the call failed) is not held against him — it counts on its date, with
        # a note for a parent.
        grade, grading = None, None
        q = getattr(self.cfg, "quality", None)
        if q is not None and q.enabled and reading.get("handwritten") is not False:
            reads = await self.grader.grade(jpeg, q.reads)
            grade = grade_of(reads)
            grading = {"reads": reads, **(grade or {}), "minimum": float(q.minimum),
                       "at": _now()}

        day = date.fromisoformat(page["day"])
        since = (day - timedelta(days=REPEAT_LOOKBACK_DAYS)).isoformat()
        earlier = self.ctx.db.handwriting_counted_before(self.subject, page["day"], since)
        a = assess(reading, day, self.cfg, earlier, page.get("passage") or "",
                   page.get("task"), (page.get("task") or {}).get("extra"), grade)
        detail = a.detail
        if grading is not None and grade is None and a.status == ACCEPTED:
            detail = " · ".join(x for x in (detail, "neatness not judged — Warden "
                                            "couldn't grade the page") if x)
        self.ctx.db.update_handwriting_page(
            page_id, status=a.status, problem=a.problem, detail=detail,
            reading=reading, words=a.words, legibility=a.legibility, answer_mark=a.answer,
            kind=a.kind, decided_by="warden", decided_at=_now(),
            quality=grade["score"] if grade else None, grading=grading,
            reads=(page.get("reads") or 0) + 1, llm_ref=ref or None)
        await self._settle_credit(page_id)
        await self._audit(page_id)
        return self.ctx.db.handwriting_page(page_id)

    async def decide(self, page_id: int, accept: bool, who: str, note: str = "") -> dict:
        """A parent's say-so. Final until someone presses "read again"."""
        page = self.ctx.db.handwriting_page(page_id)
        if page is None:
            raise KeyError(page_id)
        self.ctx.db.update_handwriting_page(
            page_id, status=ACCEPTED if accept else REJECTED,
            problem="" if accept else (note or "A grown-up said this one doesn't count."),
            detail=note, decided_by=who, decided_at=_now())
        await self._settle_credit(page_id)
        await self._audit(page_id)
        await self.publish()
        return self.ctx.db.handwriting_page(page_id)

    async def reread(self, page_id: int) -> dict:
        page = await self.read_page(page_id)
        await self.publish()
        return page

    async def _audit(self, page_id: int, note: str = "") -> None:
        p = self.ctx.db.handwriting_page(page_id) or {}
        st = p.get("status")
        extra = p.get("kind") == EXTRA
        if st == ACCEPTED:
            bits = [f"{p.get('words') or 0} words"]
            if p.get("legibility") is not None:
                bits.append(f"{round(p['legibility'] * 100)}% read back" if p.get("passage")
                            or extra else f"legibility {round(p['legibility'] * 100)}%")
            if extra:
                ecfg = self.cfg.extra
                bits.append(f"a day off" if p.get("credit") else
                            f"no day off — {round(float(ecfg.legibility) * 100)}% needed"
                            if (p.get("legibility") or 0) < float(ecfg.legibility) else
                            f"no day off — today's {ecfg.per_day} already earned")
            by = p.get("decided_by") or "warden"
            detail = (("extra page " if extra else "") + "counted"
                      + ("" if by == "warden" else f" — accepted by {by[5:]}")
                      + " · " + " · ".join(bits))
        elif st == NEEDS_REVIEW:
            detail = f"waiting for a parent — {p.get('detail') or 'Warden could not decide'}"
        else:
            detail = f"didn't count ({st}) — {p.get('problem') or p.get('detail') or ''}"
        if note:
            detail += f" ({note})"
        actor = p.get("decided_by") if (p.get("decided_by") or "").startswith("user:") \
            else f"handwriting:{p.get('subject', self.subject)}"
        await self.ctx.audit(actor, "handwriting.page", p.get("file") or f"page #{page_id}",
                             detail, ok=st == ACCEPTED, ref=p.get("llm_ref") or "")

    # ── the signals ──────────────────────────────────────────────────────────
    def day_view(self, day: Optional[date] = None) -> dict[str, Any]:
        day = day or self.today()
        rows = self.ctx.db.handwriting_day(self.subject, day.isoformat())
        counted = [r for r in rows if r["status"] == ACCEPTED]
        legs = [r["legibility"] for r in counted if r.get("legibility") is not None]
        neat = [r["quality"] for r in counted if r.get("quality") is not None]
        every = max(1, int(self.cfg.every_days or 1))
        last = self.ctx.db.handwriting_last_counted_day(self.subject, day.isoformat())
        last_d = date.fromisoformat(last) if last else None
        due = not (last_d and (day - last_d).days < every)
        done = bool(counted)
        if done:
            next_due = day + timedelta(days=every)
        elif not due:
            next_due = last_d + timedelta(days=every)
        else:
            next_due = day
        if done or not due:
            problem = ""
        elif rows:
            problem = rows[-1].get("problem") or WAITING
        else:
            problem = NO_PAGE
        return {
            "day": day.isoformat(), "done": done, "pages": len(rows),
            "due": due, "up_to_date": done or not due, "every_days": every,
            "next_due": next_due.isoformat(), "last_counted": last,
            "legibility": max(legs) if legs else None, "problem": problem,
            "quality": max(neat) if neat else None,
            "status": (counted[-1] if counted else rows[-1])["status"] if rows else None,
            "page_id": (counted[-1] if counted else rows[-1])["id"] if rows else None,
            # the best-marked answer of the day's counted pages
            "answer_mark": next((m for m in (RIGHT, NOT_RIGHT, NO_ANSWER)
                                 if any(r.get("answer_mark") == m for r in counted)), None),
        }

    async def publish(self) -> dict[str, Any]:
        from .models import Signal, SignalType
        v = self.day_view()
        meta = {"day": v["day"], "page_id": v["page_id"]}
        spotted = self.spotted(date.fromisoformat(v["day"]))
        for tmpl, val, typ in ((SIG_UP_TO_DATE, v["up_to_date"], SignalType.bool),
                               (SIG_DUE, v["due"], SignalType.bool),
                               (SIG_DONE, v["done"], SignalType.bool),
                               (SIG_PAGES, v["pages"], SignalType.number),
                               (SIG_LEGIBILITY, v["legibility"], SignalType.number),
                               (SIG_NEATNESS, v["quality"], SignalType.number),
                               (SIG_PROBLEM, v["problem"], SignalType.string),
                               (SIG_SPOTTED, spotted > 0, SignalType.bool),
                               (SIG_SPOT_SETS, spotted, SignalType.number)):
            key = tmpl.format(subject=self.subject)
            await self.ctx.bus.emit(Signal(key=key, value=val, type=typ,
                                           source="handwriting", subject=self.subject,
                                           meta=meta))
            await self.ctx.emit_signal_update(key)
        return v

    # ── what the pages show ──────────────────────────────────────────────────
    def status(self) -> dict[str, Any]:
        ok, why = self.reader.available()
        try:
            inbox = self.inbox()
            where, err = (inbox.describe() if inbox else ""), ""
        except Exception as e:
            where, err = self.cfg.inbox, str(e)
        return {"inbox": where, "inbox_error": err, "poll_seconds": self.cfg.poll_seconds,
                "last_poll": self.last_poll, "reader": {"available": ok, "why": why,
                                                        "model": self.reader.model()},
                "min_words": self.cfg.min_words, "task": self.cfg.task.kind}

    def passage_info(self, day: date) -> Optional[dict[str, Any]]:
        """For a parent: the passage he is on, how long, who wrote it, its question —
        and its answer, so not for anything a child can reach."""
        rec = self.passage_record(day)
        if rec is None:
            return None
        info = {k: rec.get(k) for k in ("n", "by", "words", "title", "question", "answer",
                                        "answer_words", "why")}
        info["text"] = rec.get("text", "")
        info["number"] = (rec.get("n") or 0) + 1
        if self._model_writes(day):
            info["target"] = self.target_words(day)
        return info

    def neatness_view(self, rows: list[dict]) -> Optional[dict[str, Any]]:
        """For his strip: the bar, and how the last page he scanned today measured up
        — out of 20, what was weakest and the one thing to work on. None when pages
        aren't graded."""
        q = getattr(self.cfg, "quality", None)
        if q is None or not q.enabled:
            return None
        v: dict[str, Any] = {"need": float(q.minimum), "decides": bool(q.decides),
                             "last": None}
        graded = [r for r in rows if r.get("quality") is not None]
        if graded:
            r = graded[-1]
            g = r.get("grading") or {}
            v["last"] = {"page_id": r["id"], "score": r["quality"],
                         "counted": r["status"] == ACCEPTED,
                         "criteria": g.get("criteria") or {},
                         "weakest": g.get("weakest"), "tip": g.get("tip") or ""}
        return v

    def quality_history(self, days: int = 60) -> list[dict[str, Any]]:
        """For a parent: every graded page's neatness, oldest first — the trend."""
        since = (self.today() - timedelta(days=days)).isoformat()
        return [{"id": r["id"], "day": r["day"], "score": r["quality"],
                 "status": r["status"], "criteria": (r.get("grading") or {}).get("criteria")}
                for r in sorted(self.ctx.db.handwriting_recent(self.subject, since),
                                key=lambda r: r["id"]) if r.get("quality") is not None]

    def quality_info(self) -> Optional[dict[str, Any]]:
        q = getattr(self.cfg, "quality", None)
        if q is None:
            return None
        return {"enabled": bool(q.enabled), "decides": bool(q.decides),
                "minimum": float(q.minimum), "reads": int(q.reads),
                "history": self.quality_history()}

    def today_view(self) -> dict[str, Any]:
        """For the child's strip: no transcripts, no images.

        The question's answer is given only once his page is in, and only when he
        didn't get it — before that it would be the answer key.
        """
        v = self.day_view()
        st = self.status()
        rows = self.ctx.db.handwriting_day(self.subject, v["day"])
        today = date.fromisoformat(v["day"])
        spot = self.spot_view(today)
        if spot is not None:
            # The passage is the one he's spotting mistakes in, and its right version —
            # and its question, which may quote it — only once he's found them: before
            # that, the text would be the answers.
            passage = spot.get("text", "") if spot["done"] else ""
            question = spot.get("question") if spot["done"] else None
        else:
            rec = self.passage_record(today) or {}
            passage, question = rec.get("text", ""), rec.get("question")
        counted = [r for r in rows if r["status"] == ACCEPTED]
        model_answer = None
        if v["answer_mark"] in (NOT_RIGHT, NO_ANSWER):
            model_answer = next(((r.get("task") or {}).get("answer") for r in counted
                                 if (r.get("task") or {}).get("answer")), None)
        return {**v, "set_up": bool(st["inbox"]), "task": self.cfg.task.kind,
                "passage": passage,
                "question": question if self.cfg.task.question else None,
                "spot": spot,
                "answer": model_answer,
                # the A4 page for a day off a timeout, while one stands
                "extra": self.extra_view(today),
                "neatness": self.neatness_view(rows),
                "min_words": self.cfg.min_words,
                "recent": [{"id": r["id"], "seen_at": r["seen_at"], "status": r["status"],
                            "problem": r.get("problem") or ""} for r in rows[-5:]]}


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")
