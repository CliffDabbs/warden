"""Spot the mistakes — a passage with capital-letter and punctuation mistakes put in.

Every day Luke is shown a passage with a few mistakes in it — at least one capital
letter and at least one piece of punctuation — and taps the words he thinks are wrong.
On a writing day it is the passage he then copies out (the right way); on a day off it
is a passage just for spotting. Asked for on 2026-11-08, as part of working towards the
Kent Test's English: proofreading for capitals and punctuation is a staple of 11+
spelling-punctuation-and-grammar questions.

## The model writes it right; this module puts the mistakes in

A model asked to write mistakes may write one that isn't one ("my mum" is fine), miss
the count, or fix one by accident. So the passage comes from the writer correct, and
the mistakes are made here, in code, from a short list of edits that are mistakes by
construction:

  capital letters  START          a sentence that starts with a small letter
                   NAME           a name, a day, a month or "I" with a small letter
                   EXTRA_CAPITAL  a capital letter in the middle of a sentence
  punctuation      FULL_STOP      the full stop between two sentences left out
                   QUESTION_MARK  a question ending in a full stop
                   APOSTROPHE     didn't → didnt, Mia's → Mias
                   END            the last sentence's . ! or ? left out — only when
                                  nothing else fits, or he'd learn to check the last
                                  word and stop there

Each one changes a single word and never adds or removes one, so the words line up
one for one with the correct text — which is how a check is marked, and how a hint
can point at a sentence. Two mistakes are never on the same word or on neighbouring
words, so that one can't hide or explain another (a full stop left out next to a
small letter would just read as one long sentence). Words whose capital is a matter of
style ("Mum", "the Earth") are never touched. The choice is seeded by the day, so it
is the same every time it is made for that day.

## Marking a check

He taps words and presses Check. A word counts for a mistake if it is the word
changed — or, for a missing full stop, the word after it too, since "bone It" is as
fairly spotted at "It". He is told how many he found and how many of the words he
marked are fine, never which: per-word feedback would let him tap every word once and
read off the answers. Marking more than a few words more than there are mistakes is
refused without counting as a check, for the same reason. Done is every mistake found
with no fine word marked.

## Clues are earned

After a check, a clue: the KINDS still to find ("an apostrophe and a comma in a list"),
and after a few checks the sentence that still holds one, shaded. Both only once that
check found at least half of them (`clue_at`) — Luke worked out on 2026-11-09 that four
random taps bought the whole list of kinds, and three random checks the yellow
sentences. Cliff: "a minimum of half correct answers before we give that away".
"""
from __future__ import annotations

import contextlib
import random
import re
from collections import Counter
from datetime import datetime
from typing import Any, Iterable, Optional

CAPITAL, PUNCTUATION = "capital", "punctuation"

START, NAME, EXTRA_CAPITAL = "start", "name", "extra_capital"
FULL_STOP, END, QUESTION_MARK, APOSTROPHE = "full_stop", "end", "question_mark", "apostrophe"
LIST_COMMA = "list_comma"

TYPE_OF = {START: CAPITAL, NAME: CAPITAL, EXTRA_CAPITAL: CAPITAL,
           FULL_STOP: PUNCTUATION, END: PUNCTUATION, QUESTION_MARK: PUNCTUATION,
           APOSTROPHE: PUNCTUATION, LIST_COMMA: PUNCTUATION}

# What he is told to look for, and what a passage tries to have one of each of — in
# this order, so with fewer mistakes than groups the apostrophe and the list comma
# come before the full stop (Cliff, 2026-11-08: "we need to include apostrophes and
# commas in lists").
GROUPS = (("capital", (START, NAME, EXTRA_CAPITAL)),
          ("apostrophe", (APOSTROPHE,)),
          ("comma", (LIST_COMMA,)),
          ("full_stop", (FULL_STOP, QUESTION_MARK, END)))
TELL = {START: "capital", NAME: "capital", EXTRA_CAPITAL: "capital",
        FULL_STOP: "full_stop", END: "full_stop", QUESTION_MARK: "question_mark",
        APOSTROPHE: "apostrophe", LIST_COMMA: "comma"}

# How many more words than there are mistakes he may mark in one check.
SPARE_MARKS = 3

_CLOSERS = "\"'”’)]"
_SPLIT = re.compile(r"^([^A-Za-z0-9]*)(.*?)([^A-Za-z0-9]*)$", re.S)
_NOT = re.compile(r"^([A-Za-z]+)n['’]t$")
# Something belonging: Mia's, the dog's. Not the 's of "it's", "let's", "he's"…
_OWNER = re.compile(r"^([A-Za-z][a-z]+)['’]s$")
_NOT_OWNERS = {"it", "let", "he", "she", "that", "what", "there", "here", "who", "where",
               "how", "when", "i"}
# Short forms whose apostrophe left out makes a non-word, and what they are short for.
# Not we're/we'll/she'll/he'll/I'll/I'd/it's/let's: left out, those are other words.
_SHORT = {"i'm": "I am", "i've": "I have", "you're": "you are", "they're": "they are",
          "you'll": "you will", "they'll": "they will", "you've": "you have",
          "we've": "we have", "they've": "they have", "that's": "that is",
          "what's": "what is", "there's": "there is", "here's": "here is",
          "who's": "who is", "where's": "where is", "he's": "he is", "she's": "she is"}
_AND = {"and", "or"}

# A capital that is a matter of style, not a rule: lower-casing these isn't a mistake
# a child can be marked down for ("my mum", "the earth").
_STYLE = {"mum", "mummy", "dad", "daddy", "nan", "nana", "nanny", "gran", "granny",
          "grandma", "grandmother", "grandad", "granddad", "grandpa", "grandfather",
          "auntie", "aunty", "aunt", "uncle", "sir", "miss", "earth", "sun", "moon",
          "north", "south", "east", "west", "year", "class", "reception", "god",
          "heaven", "king", "queen", "prince", "princess", "captain", "doctor"}
_DAYS = {"monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"}
_MONTHS = {"january", "february", "march", "april", "may", "june", "july", "august",
           "september", "october", "november", "december"}
# didn't → didnt is a mistake; can't → cant and won't → wont are words in their own
# right. (The stems as _NOT splits them: ca|n't, wo|n't, sha|n't.)
_NOT_KEEP = {"ca", "wo", "sha"}
_MARK_NAME = {".": "full stop", "!": "exclamation mark", "?": "question mark"}


def _split(tok: str) -> tuple[str, str, str]:
    """A word as written → (what's before it, the word, what's after it)."""
    m = _SPLIT.match(tok)
    return (m.group(1), m.group(2), m.group(3)) if m else ("", tok, "")


def _ends(tok: str) -> bool:
    """Does this word end a sentence? Looks past a closing quote or bracket."""
    return _split(tok)[2].rstrip(_CLOSERS).endswith((".", "!", "?"))


def _alpha(core: str) -> bool:
    return core.replace("'", "").replace("’", "").replace("-", "").isalpha()


def sentences(words: list[str]) -> list[list[int]]:
    """[first, last] word index of each sentence of a correctly punctuated text."""
    out, first = [], 0
    for i, w in enumerate(words):
        if _ends(w) or i == len(words) - 1:
            out.append([first, i])
            first = i + 1
    return out


def _base(core: str) -> str:
    """The word without a possessive 's: Mia's → Mia."""
    return re.sub(r"['’]s$", "", core)


def _apostrophe(core: str) -> str:
    """'short' (didn't, they're), 'owner' (Mia's, the dog's), or '' — a word whose
    apostrophe left out is a mistake, and which sort."""
    m = _NOT.match(core)
    if (m and m.group(1).lower() not in _NOT_KEEP) or core.lower().replace("’", "'") in _SHORT:
        return "short"
    o = _OWNER.match(core)
    if o and o.group(1).lower() not in _NOT_OWNERS:
        return "owner"
    return ""


def _span(words: list[str], cores: list[str], s: int, e: int) -> Optional[dict]:
    """Words s..e as a list — the commas between its items that can be left out — or
    None if it isn't one: in one sentence, with a comma, and an "and"/"or" after it.
    A comma straight before the "and" (the Oxford comma) is never one to leave out:
    with or without it is right."""
    if s < 0 or e >= len(words) or e - s < 3:
        return None
    if any(_ends(words[k]) for k in range(s, e)):
        return None
    commas = [c for c in range(s, e) if _split(words[c])[2] == ","]
    if not commas or not any(cores[k] in _AND for k in range(commas[-1] + 1, e + 1)):
        return None
    keep = [c for c in commas if cores[c + 1] not in _AND]
    return {"start": s, "end": e, "commas": keep} if keep else None


def list_spans(words: list[str], lists: Iterable[str] = ()) -> list[dict]:
    """The lists in a correct text: the writer's own (`lists`, each exactly as written)
    when it gave them, else the ones code can be sure of — items of three words or
    fewer, joined by commas and an "and"/"or", and not straight after the first few
    words of a sentence, where a comma is more likely "On Saturday, Mia and Tom…"."""
    cores = [_split(w)[1].lower() for w in words]
    out: list[dict] = []
    lists = [str(x) for x in lists or () if str(x).strip()]
    if lists:
        for text in lists:
            want = [c for c in (_split(t)[1].lower() for t in text.split()) if c]
            n = len(want)
            for j in range(len(words) - n + 1):
                if cores[j:j + n] == want:
                    sp = _span(words, cores, j, j + n - 1)
                    if sp:
                        out.append(sp)
                    break
        return out
    for first, last in sentences(words):
        k = first
        while k <= last:
            if _split(words[k])[2] != ",":
                k += 1
                continue
            run = [k]
            j = k
            while True:                       # more items: short, comma-ended
                nxt = next((m for m in range(j + 1, min(j + 4, last) + 1)
                            if _split(words[m])[2] == "," or cores[m] in _AND), None)
                if nxt is None or cores[nxt] in _AND:
                    break
                run.append(nxt)
                j = nxt
            joiner = next((m for m in range(run[-1] + 1, min(run[-1] + 4, last) + 1)
                           if cores[m] in _AND), None)
            if joiner is not None and (len(run) > 1 or run[0] - first >= 4):
                sp = _span(words, cores, max(first, run[0] - 2), min(last, joiner + 2))
                if sp:
                    out.append(sp)
            k = run[-1] + 1
    return out


def names_in(words: list[str], given: Iterable[str] = ()) -> set[str]:
    """The names in a (correct) text: the ones the writer listed that are really in it,
    and any word with a capital in the middle of a sentence ("…said Tom", "…to Paris").

    A name at the start of a sentence looks like any other first word — that is what
    `given` is for: the writer says which words are names ("Mia went…").
    """
    out: set[str] = set()
    given = set(given or ())
    for i, w in enumerate(words):
        lead, core, _ = _split(w)
        if not core or lead:
            continue
        b = _base(core)
        if b in given and b.lower() not in _STYLE:
            out.add(b)
        elif (i > 0 and not _ends(words[i - 1]) and _alpha(core) and core[0].isupper()
              and not words[i - 1].rstrip(_CLOSERS).endswith((":", ";"))
              and not (len(core) > 1 and core.isupper()) and b.lower() not in _STYLE):
            out.add(b)
    return out


def _always_capital(core: str, names: set[str]) -> str:
    """Why this word has a capital wherever it goes — "" when it's only because it
    starts a sentence."""
    b = _base(core)
    if b == "I" or core.startswith(("I'", "I’")):
        return "i"
    if b.lower() in _DAYS:
        return "day"
    if b.lower() in _MONTHS:
        return "month"
    if b in names:
        return "name"
    return ""


def explain(kind: str, words: list[str], i: int, names: Iterable[str] = (),
            lists: Iterable[str] = ()) -> str:
    """Why the mistake at word `i` of the correct text is one — what he's shown once
    he's found it. Made from the correct text (and the names and lists in it) each time
    it's shown, so a better explanation reaches passages already set."""
    lead, core, trail = _split(words[i])
    if kind == LIST_COMMA:
        sp = next((s for s in list_spans(words, lists) if s["start"] <= i <= s["end"]), None)
        shown = (" ".join(words[sp["start"]:sp["end"] + 1]).rstrip(".!?,;:") if sp
                 else f"{words[i]} {words[i + 1] if i + 1 < len(words) else ''}".strip())
        return f"Commas go between the things in a list: “{shown}”."
    if kind == APOSTROPHE:
        plain = core.replace("'", "").replace("’", "")
        m = _NOT.match(core)
        full = (f"{m.group(1)} not" if m
                else _SHORT.get(core.lower().replace("’", "'"), ""))
        if full and core[0].isupper():
            full = full[0].upper() + full[1:]
        if full:
            return (f"“{plain}” needs an apostrophe where letters are missed out: "
                    f"“{core}” is short for “{full}”.")
        owner = _base(core)
        owner = owner if owner[0].isupper() else f"the {owner}"
        return (f"“{plain}” needs an apostrophe to show something belongs to {owner}: "
                f"“{core}”.")
    known = names if isinstance(names, set) else names_in(words, names)
    reason = _always_capital(core, known)
    if kind == START:
        if reason == "i":
            return ("“I” starts the sentence, and “I” on its own is always a capital "
                    "letter — two reasons for a capital.")
        if reason in ("day", "month", "name"):
            what = {"day": "a day of the week", "month": "a month", "name": "a name"}[reason]
            return (f"“{core}” starts the sentence, and it's {what} — two reasons for a "
                    f"capital letter.")
        return f"A sentence starts with a capital letter: “{core}”."
    if kind == NAME:
        if reason == "i":
            return "“I” on its own is always a capital letter."
        if reason in ("day", "month"):
            return f"Days and months start with a capital letter: “{core}”."
        if _base(core).lower() in ("mr", "mrs", "ms", "dr"):
            return f"“{core}” is part of someone's name, so it starts with a capital letter."
        return f"“{core}” is a name, so it starts with a capital letter."
    if kind == EXTRA_CAPITAL:
        return (f"“{core}” is in the middle of a sentence, so it doesn't need a capital "
                f"letter.")
    if kind == END:
        return f"The last sentence needs its {_MARK_NAME.get(trail, 'full stop')}: “{words[i]}”."
    if kind == FULL_STOP:
        nxt = f" {words[i + 1]}" if i + 1 < len(words) else ""
        return f"A full stop goes at the end of a sentence: “{words[i]}{nxt}”."
    if kind == QUESTION_MARK:
        return f"It's a question, so it ends with a question mark: “{words[i]}”."
    return ""


def candidates(words: list[str], names: Iterable[str] = (),
               lists: Iterable[str] = ()) -> list[dict[str, Any]]:
    """Every mistake that could be made in this (correct) text, one word each.
    `names`/`lists`: what the writer says are the names and the lists in it."""
    parts = [_split(w) for w in words]
    n, out = len(words), []
    known = names_in(words, names)
    lists = list(lists or ())

    def add(kind: str, i: int, wrong: str, at: Optional[list[int]] = None):
        out.append({"kind": kind, "type": TYPE_OF[kind], "i": i, "at": at or [i],
                    "wrong": wrong, "right": words[i],
                    "why": explain(kind, words, i, known, lists)})

    for sp in list_spans(words, lists):
        for c in sp["commas"]:
            lead, core, trail = parts[c]
            if trail == "," and c + 1 < n:
                add(LIST_COMMA, c, lead + core, at=[c, c + 1])

    for i, (lead, core, trail) in enumerate(parts):
        if not core:
            continue
        starts = i == 0 or _ends(words[i - 1])
        after_colon = i > 0 and words[i - 1].rstrip(_CLOSERS).endswith((":", ";"))
        acronym = len(core) > 1 and core.isupper()
        # ── capital letters ──
        if not lead and _alpha(core) and core[0].isupper() and not acronym:
            small = lead + core[0].lower() + core[1:] + trail
            if starts:
                add(START, i, small)
            elif not after_colon and _base(core).lower() not in _STYLE:
                add(NAME, i, small)
        elif (not lead and not starts and not after_colon and core.isalpha()
              and core.islower() and len(core) >= 3):
            add(EXTRA_CAPITAL, i, core.capitalize() + trail)
        # ── punctuation ──
        if i == n - 1 and trail in _MARK_NAME:
            add(END, i, lead + core)
        if trail == "." and i < n - 1:
            nlead, ncore, _ = parts[i + 1]
            if not nlead and ncore and ncore[0].isupper():
                add(FULL_STOP, i, lead + core, at=[i, i + 1])
        if trail == "?":
            add(QUESTION_MARK, i, lead + core + ".")
        if not lead and _apostrophe(core):
            add(APOSTROPHE, i, core.replace("'", "").replace("’", "") + trail)
    return out


def plant(text: str, count: int = 4, seed: str = "", names: Iterable[str] = (),
          lists: Iterable[str] = ()) -> Optional[dict[str, Any]]:
    """The correct `text` → the exercise: its words as `shown`, `count` mistakes in them.

    One from each of GROUPS the text can carry, in that order — a capital letter, an
    apostrophe, a comma in a list, a full stop — then more of whatever's been used
    least. Always at least one capital letter and one punctuation mistake; never two
    on the same or neighbouring words. None when the text can't carry one of each (it
    has no sentence ending, say) — the caller then finds another passage.
    """
    words = text.split()
    pool = candidates(words, names, lists)
    count = max(2, int(count))
    # The kinds to aim for: the first `count` of GROUPS that this text can carry.
    can = {g for g, kinds in GROUPS if any(c["kind"] in kinds for c in pool)}
    wanted = set([g for g, _ in GROUPS if g in can][:count])
    best: Optional[dict] = None
    for attempt in range(25):
        rng = random.Random(f"{seed}#{attempt}")
        chosen: list[dict] = []

        def fits(c: dict) -> bool:
            return c not in chosen and all(abs(a - b) >= 2 for o in chosen
                                           for a in c["at"] for b in o["at"])

        def pick(want: Optional[tuple]) -> bool:
            ok = [c for c in pool if fits(c) and (want is None or c["kind"] in want)]
            # Every passage has a last full stop to leave out; used whenever it could
            # be, he'd learn to check the last word and nothing else. Last resort only.
            if any(c["kind"] != END for c in ok):
                ok = [c for c in ok if c["kind"] != END]
            if not ok:
                return False
            used = Counter(c["kind"] for c in chosen)
            kinds = sorted({c["kind"] for c in ok})
            least = min(used[k] for k in kinds)
            kind = rng.choice([k for k in kinds if used[k] == least])
            chosen.append(rng.choice([c for c in ok if c["kind"] == kind]))
            return True

        got: set[str] = set()
        for g, kinds in GROUPS:
            if len(chosen) < count and pick(kinds):
                got.add(g)
        types = {c["type"] for c in chosen}
        if CAPITAL not in types or PUNCTUATION not in types:
            continue
        while len(chosen) < count and pick(None):
            pass
        chosen.sort(key=lambda c: c["i"])
        shown = list(words)
        for c in chosen:
            shown[c["i"]] = c["wrong"]
        score = (len(wanted & got), len(got))
        ex = {"text": " ".join(words), "shown": shown, "mistakes": chosen,
              "sentences": sentences(words), "_covered": score}
        if best is None or score > best["_covered"]:
            best = ex
        # one of every kind wanted, or keep looking — an early pick next to the only
        # list comma shouldn't cost it
        if wanted <= got:
            break
    if best is not None:
        best.pop("_covered", None)
    return best


def counts(ex: dict) -> dict[str, int]:
    """How many of each type — capital letters and punctuation."""
    c = Counter(m["type"] for m in ex.get("mistakes") or [])
    return {CAPITAL: c[CAPITAL], PUNCTUATION: c[PUNCTUATION]}


def tell(ex: dict) -> dict[str, int]:
    """What he is told to look for: capital letters, full stops, question marks,
    apostrophes, commas in lists — how many of each."""
    c = Counter(TELL.get(m["kind"], m["type"]) for m in ex.get("mistakes") or [])
    return {k: c[k] for k in ("capital", "full_stop", "question_mark", "apostrophe",
                              "comma") if c[k]}


# ── compound words ──────────────────────────────────────────────────────────
# Once he has found the mistakes he finds the compound words — two whole words joined
# into one, sand + castle — a staple of verbal reasoning (2026-11-08). The writer says
# which they are; these lists are the safety net. CLEAR are compound words beyond
# argument (a passage from the list file has no writer, so these are its targets);
# LOOSE are ones some would call compound and some wouldn't (into, today, himself):
# never asked for, but tapping one isn't "a word that's fine" either.
CLEAR = {w.replace("+", ""): tuple(w.split("+")) for w in """
air+port arm+chair back+pack bed+room bed+time birth+day black+bird blue+bell
book+case book+shop butter+fly camp+fire cup+board day+light door+bell door+way
down+stairs drag+on+fly ear+ring egg+shell every+body every+one every+thing
every+where farm+yard finger+nail fire+fly fire+man fire+work fish+bowl foot+ball
foot+path foot+print gold+fish grand+mother grand+father grass+hopper hand+bag
hand+shake head+band head+teacher hedge+hog hill+side home+work horse+shoe
jelly+fish key+hole lady+bird life+boat light+house moon+light motor+bike
news+paper note+book over+coat pan+cake pine+apple play+ground play+time
pop+corn rain+bow rain+coat rain+drop sand+castle sand+pit sea+shell sea+side
sea+weed sky+line snow+ball snow+flake snow+man some+body some+one some+thing
some+times some+where star+fish sun+flower sun+light sun+rise sun+set sun+shine
tea+pot tooth+brush tooth+paste tree+house under+ground up+stairs water+fall
water+melon week+end wheel+chair wind+mill any+one any+thing any+where no+body
no+thing no+where class+room hair+brush tea+time after+noon out+side in+side
""".split() if "+" in w}
CLEAR = {k: v for k, v in CLEAR.items() if len(v) == 2}
LOOSE = {"into", "onto", "today", "tonight", "tomorrow", "without", "within", "himself",
         "herself", "myself", "itself", "yourself", "themselves", "ourselves", "upon",
         "cannot", "maybe", "also", "become", "because", "inside", "outside", "anyway",
         "already", "however", "together", "forever", "whenever", "wherever", "football"}


def compounds_in(words: list[str], given: Iterable[Any] = ()) -> list[dict]:
    """The compound words to find in a (correct) text: the writer's (`given`, each
    {"word", "parts"} whose parts really make the word and which is really in the
    text), and any CLEAR one it left out. One target per word: finding any one place
    it appears is finding it."""
    cores = [_split(w)[1].lower() for w in words]
    want: dict[str, tuple] = {}
    for g in given or ():
        if not isinstance(g, dict):
            continue
        word = str(g.get("word") or "").strip().lower()
        parts = [str(p).strip().lower() for p in (g.get("parts") or []) if str(p).strip()]
        if (len(parts) == 2 and "".join(parts) == word and all(len(p) >= 2 for p in parts)
                and word in cores):
            want[word] = tuple(parts)
    for w in cores:
        if w in CLEAR and w not in want:
            want[w] = CLEAR[w]
    return [{"word": w, "parts": list(p), "at": [i for i, c in enumerate(cores) if c == w],
             "i": cores.index(w)} for w, p in want.items()]


def loose(words: list[str]) -> list[int]:
    """Words that tapped as a compound aren't counted as wrong (CLEAR and LOOSE)."""
    return [i for i, w in enumerate(words)
            if _split(w)[1].lower() in CLEAR or _split(w)[1].lower() in LOOSE]


def compound_stage(ex: dict) -> dict:
    """The compound-word step in the same shape as the mistakes, so judge() and hint()
    mark it: the right text's words, one target per compound word."""
    words = str(ex.get("text") or "").split()
    return {"shown": words, "mistakes": ex.get("compounds") or [],
            "sentences": ex.get("sentences") or sentences(words)}


def judge(ex: dict, marked: Iterable[Any], lenient: Iterable[int] = ()) -> dict[str, Any]:
    """One check: the words he marked → how many found, how many marked are fine.

    `refused` ("none" | "too_many") means it wasn't a check at all and isn't counted.
    `lenient`: words that, marked, aren't counted against him (a compound word some
    would say isn't one).
    """
    n = len(ex.get("shown") or [])
    picked = sorted({int(i) for i in marked
                     if isinstance(i, (int, float)) and not isinstance(i, bool)
                     and 0 <= int(i) < n})
    mistakes = ex.get("mistakes") or []
    total = len(mistakes)
    out = {"marked": picked, "total": total, "found": 0, "extra": 0, "done": False,
           "refused": ""}
    if not picked:
        return {**out, "refused": "none"}
    if len(picked) > total + SPARE_MARKS:
        return {**out, "refused": "too_many"}
    covered = {a for m in mistakes for a in m["at"]} | set(lenient)
    found = sum(1 for m in mistakes if any(a in picked for a in m["at"]))
    extra = sum(1 for i in picked if i not in covered)
    return {**out, "found": found, "extra": extra, "done": found == total and not extra}


def clue_at(total: int) -> int:
    """How many he must have found in a check before it earns a clue: half, rounded
    up (2 of 4, 2 of 3, 1 of 2)."""
    return max(1, (int(total) + 1) // 2)


def attempts(checks: Iterable[dict], total: int, hint_after: int = 1,
             kinds: bool = True, as_set: bool = True) -> dict[str, Any]:
    """How one step of a passage went (the mistakes, or the compound words), from its
    stored checks — for a parent tracking his attempts.

    A try is a press of Check with different words marked from the press before;
    pressing it again with nothing changed is a `repeat`, not another try (on 9 Nov
    2026 he pressed it 13 times in a row on the same marks). `first` is the first
    check's score. `clue` is whether he was given one before he finished: a check
    that found at least half but not all earns the kinds still to find (`kinds`, the
    mistakes step only) and, from the `hint_after`-th check, the shaded sentence —
    the same rule spot_view() applies. `seconds` runs from the first check to the
    one that finished it, or to the last.
    """
    checks = [c for c in checks or [] if isinstance(c, dict)]
    tries = repeats = 0
    prev: Optional[list] = None
    clue = finished = False
    end = None
    for j, c in enumerate(checks):
        # tapped words are a set; a challenge's answers or word order (`as_set` off)
        # are a list, and the same numbers in another order are another try
        marked = (sorted if as_set else list)(c.get("marked") or [])
        if marked == prev:
            repeats += 1
        else:
            tries += 1
        prev = marked
        found, extra = int(c.get("found") or 0), int(c.get("extra") or 0)
        if found == total and not extra:
            finished, end = True, c
            break
        if clue_at(total) <= found < total and (kinds or j + 1 >= max(1, int(hint_after))):
            clue = True
    seconds = None
    if checks:
        with contextlib.suppress(TypeError, ValueError):
            seconds = int((datetime.fromisoformat((end or checks[-1])["at"])
                           - datetime.fromisoformat(checks[0]["at"])).total_seconds())
    first = checks[0] if checks else None
    return {"total": int(total), "tries": tries, "repeats": repeats,
            "first": {"found": int(first.get("found") or 0),
                      "extra": int(first.get("extra") or 0)} if first else None,
            "best": max((int(c.get("found") or 0) for c in checks), default=0),
            "finished": finished, "clue": clue, "seconds": seconds}


def unfound(ex: dict, marked: Iterable[int]) -> list[dict]:
    picked = set(marked)
    return [m for m in ex.get("mistakes") or [] if not any(a in picked for a in m["at"])]


def hint(ex: dict, marked: Iterable[int]) -> list[list[int]]:
    """The sentences (word ranges) that still hold a mistake he hasn't found."""
    left = unfound(ex, marked)
    return [s for s in ex.get("sentences") or []
            if any(s[0] <= m["i"] <= s[1] for m in left)]
