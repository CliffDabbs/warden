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

## Legibility is recorded, never a gate

"It's doing it that counts." The model transcribes and writes `[?]` for each word it
cannot read with confidence; legibility is the share of words it could read. In copy
mode it is instead how closely the transcript matches the passage. Either way it is a
trend line for a parent, published as a signal for completeness, and no rule should
gate on it — a seven-year-old's hand read by a model is a soft measurement.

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
UNREADABLE_FILE = "unreadable_file"
REJECTED = "rejected"            # a parent said no
DUPLICATE = "duplicate"          # the same file again, byte for byte — ignored
SKIPPED = "skipped"              # already in the folder when Warden started watching it

# Verdicts made by assess() from a stored reading — the ones a restart re-makes under
# the current config (see HandwritingService.redecide_today).
FROM_READING = (ACCEPTED, NOT_HANDWRITING, DATE_MISSING, DATE_WRONG, DATE_NOT_AT_TOP,
                TOO_LITTLE, REPEAT, SAME_WORDS, NOT_PASSAGE, ANSWER_MISSING, ANSWER_WRONG)

STATUSES = (ACCEPTED, READING, NEEDS_REVIEW, NOT_HANDWRITING, DATE_MISSING, DATE_WRONG,
            DATE_NOT_AT_TOP, TOO_LITTLE, REPEAT, SAME_WORDS, NOT_PASSAGE, ANSWER_MISSING,
            ANSWER_WRONG, UNREADABLE_FILE, REJECTED, DUPLICATE, SKIPPED)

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


# ── the writer (model-written passages) ─────────────────────────────────────
_WRITER_SYSTEM = (
    "You write short passages for a seven-year-old in Year 3 in England to copy out by "
    "hand.\n\n"
    "The passage:\n"
    "- Original. A little story, or a few interesting true facts — animals, places, "
    "space, history, sport, how things work. Something a seven-year-old would enjoy.\n"
    "- Written for a Year 3 reader: clear, complete sentences; British spelling and "
    "words (colour, Mum, autumn, football).\n"
    "- Use a few Year 3/4 spelling words where they fit naturally — accident, actually, "
    "believe, busy, caught, centre, different, early, famous, favourite, heard, heart, "
    "history, imagine, island, library, minute, often, opposite, perhaps, popular, "
    "possible, quarter, question, remember, special, straight, strange, surprise, "
    "thought, through, various, weight.\n"
    "- Now and then a number written in digits — mostly 2, 3, 5 and 7, the ones he "
    "writes back to front.\n"
    "- Nothing frightening or sad, no real people's names, no brands.\n"
    "- Plain prose: no title, no line breaks, no lists, no quotation marks around it.\n"
    "- The length you are given matters: his passages grow by about a word each time. "
    "Count the words before you reply.\n"
)
_WRITER_QUESTION = (
    "\nThe question — one, to check he understood what he copied:\n"
    "- About something stated plainly in the passage, so he can find the answer by "
    "reading it again. Not a yes/no question. Answerable in a few words.\n"
    "- answer: a short model answer.\n"
    "- answer_words: every acceptable form of the key part of the answer — a word or a "
    "very short phrase each, lower case: singular and plural, and for a number both the "
    'digits and the words ("5", "five"). His answer is marked right if it contains any '
    'one of them, so never list little words like "the", "a", "and" or "it".\n\n'
    "Reply with JSON only:\n"
    '{"title": "two to four words: what it is about", "passage": "...", '
    '"question": "...", "answer": "...", "answer_words": ["...", "..."]}'
)
_WRITER_NO_QUESTION = (
    "\nReply with JSON only:\n"
    '{"title": "two to four words: what it is about", "passage": "..."}'
)


def word_range(words: int, slack: float = 0.1, least: int = 3) -> tuple[int, int]:
    """The lengths a passage aiming at `words` may come back at and still be used.

    A model counts words loosely, so some give is needed — but not so much that the
    day-to-day wobble swamps a one-word-a-day climb: a tenth either way (never less
    than three words on a short one). The model is asked for half that.
    """
    d = max(least, round(words * slack))
    return max(1, words - d), words + d


def check_written(data: dict, words: int, question: bool) -> tuple[Optional[dict], str]:
    """The writer's reply → a passage record, or (None, why it can't be used).

    Code, not the model, says whether it is usable: the length, and — for the
    question — that at least one accepted answer is actually in the passage, so the
    question can be answered by reading it again.
    """
    text = " ".join(str(data.get("passage") or "").split())
    n = len(words_of(text))
    lo, hi = word_range(words)
    if not lo <= n <= hi:
        return None, f"the passage was {n} words; it has to be {lo} to {hi}"
    rec: dict[str, Any] = {"text": text, "words": n,
                           "title": " ".join(str(data.get("title") or "").split())[:80]}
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
        rec.update(question=q, answer=" ".join(str(data.get("answer") or "").split())
                   or keys[0], answer_words=keys)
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
                    recent: list[str], question: bool) -> dict:
        """→ a checked passage record. Raises when two attempts give nothing usable."""
        system = _WRITER_SYSTEM + (_WRITER_QUESTION if question else _WRITER_NO_QUESTION)
        lo, hi = word_range(words, 0.05, 2)
        user = (f"Write passage number {number} for him. It must be {lo} to {hi} words "
                f"long — aim for {words}.")
        if recent:
            user += ("\n\nThe last few were about: " + "; ".join(recent)
                     + ". Choose something different.")
        if examples:
            user += ("\n\nThe style and reading level to aim for (these may be a "
                     "different length from yours):\n\n" + "\n\n".join(examples))
        why = ""
        for attempt in range(2):
            ask = user if not why else (
                user + f"\n\nYour last reply couldn't be used: {why}. Try again.")
            data = await self.ctx.compiler.complete_json(
                system, ask, model=self.ctx.settings.eval_model or None,
                purpose="handwriting:passage" + (" (retry)" if attempt else ""))
            rec, why = check_written(data, words, question)
            if rec is not None:
                return {**rec, "target": words, "by": "model", "model": self.model()}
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
@dataclass
class Assessment:
    status: str
    problem: str = ""            # for the child
    detail: str = ""             # for a parent
    words: int = 0
    legibility: Optional[float] = None
    answer: Optional[str] = None  # RIGHT | NOT_RIGHT | NO_ANSWER; None = no question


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
    """Share of the passage's words found in what was written, in order."""
    if not passage or not written:
        return 0.0
    sm = difflib.SequenceMatcher(None, passage, written, autojunk=False)
    return sum(b.size for b in sm.get_matching_blocks()) / len(passage)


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


def assess(reading: dict[str, Any], day: date, cfg,
           earlier: list[dict] = (), passage: str = "",
           task: Optional[dict] = None) -> Assessment:
    """Does this page count for `day`? `earlier` = pages that counted on earlier days;
    `task` = the passage's record, whose question (if any) the answer is marked on."""
    body = str(reading.get("body") or "")
    tokens = words_of(body)
    unsure = sum(1 for t in tokens if t == "[?]")
    n = len(tokens)
    mine = _norm(tokens)

    copying = bool(passage) and getattr(cfg.task, "kind", "free") == "copy"
    want = _norm(words_of(passage)) if copying else []
    if copying:
        # Legibility in copy mode: how much of the passage Warden could read back.
        legibility = round(coverage(want, mine), 3)
    else:
        legibility = round((n - unsure) / n, 3) if n else None
    mark = mark_answer(reading.get("answer"), task)

    def out(status: str, problem: str = "", detail: str = "") -> Assessment:
        return Assessment(status, problem, detail, n, legibility, mark)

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

    notes = []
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

_WATCHING_KEY = "handwriting:watching"


class HandwritingService:
    def __init__(self, ctx, env=os.environ) -> None:
        self.ctx = ctx
        self.env = env
        self.reader = PageReader(ctx)
        self.writer = PassageWriter(ctx)
        self._inbox: Optional[Inbox] = None
        self._inbox_for: str = ""
        self._pending: dict[str, tuple[int, int, float]] = {}
        self._lock = asyncio.Lock()
        self._writing = asyncio.Lock()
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
                    if listed else [], self._recent_titles(n), bool(self.cfg.task.question))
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

    def _recent_titles(self, n: int, back: int = 12) -> list[str]:
        """What the last few model passages were about, so the next one isn't the same."""
        out = []
        for k in range(n - 1, max(-1, n - 1 - back), -1):
            raw = self.ctx.db.get_kv(self._kv_key(k))
            if not raw:
                continue
            with contextlib.suppress(ValueError):
                r = json.loads(raw)
                out.append(r.get("title") or " ".join(str(r.get("text", "")).split()[:6]))
        return [t for t in out if t]

    def _write_ahead(self, day: date) -> None:
        """Write `day`'s passage in the background, so the first visit doesn't wait."""
        if not self._model_writes(day):
            return
        t = asyncio.ensure_future(self.ensure_passage(day, fallback=False))
        self._bg.add(t)
        t.add_done_callback(self._bg.discard)

    # ── lifecycle ────────────────────────────────────────────────────────────
    async def start(self) -> None:
        await self.housekeep()
        await self.publish()
        self._loop_task = asyncio.create_task(self._loop())
        self._midnight = asyncio.create_task(self._roll())
        self._write_ahead(self.today())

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
            self._write_ahead(self.today())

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
                       p.get("task"))
            if (a.status, a.problem, a.detail, a.answer) == (
                    p["status"], p.get("problem") or "", p.get("detail") or "",
                    p.get("answer_mark")):
                continue
            self.ctx.db.update_handwriting_page(
                p["id"], status=a.status, problem=a.problem, detail=a.detail,
                words=a.words, legibility=a.legibility, answer_mark=a.answer,
                decided_at=_now())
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
        rec = self.passage_record(day) or {}
        # The question travels with the page, so marking it (and re-marking it after a
        # restart) never depends on the passage store.
        keep = ("n", "by", "words") + (("question", "answer", "answer_words")
                                       if self.cfg.task.question else ())
        task = {k: rec[k] for k in keep if k in rec} or None
        return self.ctx.db.add_handwriting_page(
            subject=self.subject, day=day.isoformat(), seen_at=_now(),
            file=f.name, file_size=f.size, file_mtime=int(f.mtime), status=status,
            decided_by="warden", decided_at=_now(), passage=rec.get("text") or None,
            task=task, **fields)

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

        day = date.fromisoformat(page["day"])
        since = (day - timedelta(days=REPEAT_LOOKBACK_DAYS)).isoformat()
        earlier = self.ctx.db.handwriting_counted_before(self.subject, page["day"], since)
        a = assess(reading, day, self.cfg, earlier, page.get("passage") or "",
                   page.get("task"))
        self.ctx.db.update_handwriting_page(
            page_id, status=a.status, problem=a.problem, detail=a.detail,
            reading=reading, words=a.words, legibility=a.legibility, answer_mark=a.answer,
            decided_by="warden", decided_at=_now(), reads=(page.get("reads") or 0) + 1,
            llm_ref=ref or None)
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
        if st == ACCEPTED:
            bits = [f"{p.get('words') or 0} words"]
            if p.get("legibility") is not None:
                bits.append(f"legibility {round(p['legibility'] * 100)}%")
            by = p.get("decided_by") or "warden"
            detail = ("counted" + ("" if by == "warden" else f" — accepted by {by[5:]}")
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
        for tmpl, val, typ in ((SIG_UP_TO_DATE, v["up_to_date"], SignalType.bool),
                               (SIG_DUE, v["due"], SignalType.bool),
                               (SIG_DONE, v["done"], SignalType.bool),
                               (SIG_PAGES, v["pages"], SignalType.number),
                               (SIG_LEGIBILITY, v["legibility"], SignalType.number),
                               (SIG_PROBLEM, v["problem"], SignalType.string)):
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

    def today_view(self) -> dict[str, Any]:
        """For the child's strip: no transcripts, no images.

        The question's answer is given only once his page is in, and only when he
        didn't get it — before that it would be the answer key.
        """
        v = self.day_view()
        st = self.status()
        rows = self.ctx.db.handwriting_day(self.subject, v["day"])
        rec = self.passage_record(self.today()) or {}
        counted = [r for r in rows if r["status"] == ACCEPTED]
        model_answer = None
        if v["answer_mark"] in (NOT_RIGHT, NO_ANSWER):
            model_answer = next(((r.get("task") or {}).get("answer") for r in counted
                                 if (r.get("task") or {}).get("answer")), None)
        return {**v, "set_up": bool(st["inbox"]), "task": self.cfg.task.kind,
                "passage": rec.get("text", ""),
                "question": rec.get("question") if self.cfg.task.question else None,
                "answer": model_answer,
                "min_words": self.cfg.min_words,
                "recent": [{"id": r["id"], "seen_at": r["seen_at"], "status": r["status"],
                            "problem": r.get("problem") or ""} for r in rows[-5:]]}


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")
