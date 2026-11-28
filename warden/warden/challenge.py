"""The day's English challenge — the second step of the spotting exercise.

Until 2026-11-28 the step after "find the mistakes" was always "find the compound
words", and he got good at it. Compound words are one topic of dozens, so the step now
takes turns between several kinds of challenge, and WHICH ones is read off Atom: its
score for every topic it teaches him (`extra:atom:topics:<subject>`, kept by the Atom
adapter) says where he is weakest, the kinds below each say which Atom topics they
practise, and the weakest few are the ones in rotation. A different kind every day —
and every "another passage" — so he never settles into one type of task.

## The kinds

| kind          | he…                                             | made by | Atom topics it follows |
|---------------|--------------------------------------------------|---------|------------------------|
| comprehension | answers 3 multiple-choice questions on the passage | model | Fiction, Non-Fiction |
| shuffled      | puts a jumbled sentence back in order            | code    | Shuffled Sentences, Rearrange Words, Jumbled Sentences |
| synonyms      | finds the words that mean the same as the clues  | model   | Antonyms and Synonyms, Synonyms |
| antonyms      | finds the words that mean the opposite           | model   | Antonyms and Synonyms, Antonyms |
| pronouns      | taps every pronoun                               | code    | Pronouns, Subjects and Objects |
| compounds     | finds the compound words (proofread.py)          | writer  | Compound Words, Join the Words |
| odd_one_out   | picks the word that doesn't belong, 3 times      | model   | Odd Ones Out, Spot the Connection |
| sequences     | says which letter comes next, 3 times            | code    | Letter Sequences |

## The same bargain as the mistakes

The answers never reach his browser before he has them. `public()` is what the strip
is given; a check is judged here and answered with a count. What a model writes is
checked in code before it is used (`_check_*`) — a clue whose answer isn't in the
passage, a question with no right option — and a kind that can't be made for this
passage is skipped for the next in line, down to the ones code makes alone.

Three ways of answering (`mech`), all sent as a list of whole numbers:

* `tap`    — the words of the passage he tapped (indexes), judged like the mistakes
* `choice` — one option per question, in order (-1 = not answered)
* `order`  — the jumbled words in the order he put them
"""
from __future__ import annotations

import random
import re
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Iterable, Optional

from . import proofread

TAP, CHOICE, ORDER = "tap", "choice", "order"
COMPOUNDS = "compounds"          # made and judged by proofread.py; listed here to be chosen


@dataclass(frozen=True)
class Kind:
    key: str
    label: str                   # for a parent: "Shuffled sentences"
    mech: str
    atoms: tuple[tuple[str, str], ...]   # (Atom subject, Atom topic) it practises
    model: bool = False          # needs a model to write it
    passage: bool = True         # the passage stays on screen while he does it


E, VR = "English", "Verbal Reasoning"
KINDS: dict[str, Kind] = {k.key: k for k in (
    Kind("comprehension", "Reading comprehension", CHOICE,
         ((E, "Fiction"), (E, "Non-Fiction")), model=True),
    Kind("shuffled", "Shuffled sentences", ORDER,
         ((E, "Shuffled Sentences"), (VR, "Rearrange Words"), (VR, "Jumbled Sentences")),
         passage=False),
    Kind("synonyms", "Synonyms", TAP,
         ((E, "Antonyms and Synonyms"), (VR, "Synonyms")), model=True),
    Kind("antonyms", "Antonyms", TAP,
         ((E, "Antonyms and Synonyms"), (VR, "Antonyms")), model=True),
    Kind("pronouns", "Pronouns", TAP, ((E, "Pronouns"), (E, "Subjects and Objects"))),
    Kind(COMPOUNDS, "Compound words", TAP, ((E, "Compound Words"), (VR, "Join the Words"))),
    Kind("odd_one_out", "Odd one out", CHOICE,
         ((VR, "Odd Ones Out"), (VR, "Spot the Connection")), model=True, passage=False),
    Kind("sequences", "Letter sequences", CHOICE, ((VR, "Letter Sequences"),),
         passage=False),
)}
# The order they come in when Atom has nothing to say (no scores yet, or a topic he
# has never met).
DEFAULT_ORDER = tuple(KINDS)
# The ones that need nothing but the passage and this file — what is left when no model
# answers. `sequences` needs not even the passage, so there is always a challenge.
CODE_ONLY = tuple(k for k, v in KINDS.items() if not v.model)

SPARE_MARKS = proofread.SPARE_MARKS


# ── which kinds, and whose turn ──────────────────────────────────────────────
def score_of(kind: str, topics: Iterable[dict]) -> Optional[float]:
    """His Atom score (0-100) for what this kind practises: the mean over the topics it
    follows that he has a score for. None when he has none of them."""
    want = {(s.lower(), a.lower()) for s, a in KINDS[kind].atoms}
    got = [float(t["score"]) for t in topics or ()
           if isinstance(t, dict) and isinstance(t.get("score"), (int, float))
           and (str(t.get("subject", "")).lower(), str(t.get("atom", "")).strip().lower())
           in want]
    return round(sum(got) / len(got), 1) if got else None


def ranked(topics: Iterable[dict], only: Iterable[str] = ()) -> list[tuple[str, Optional[float]]]:
    """Every kind with his score for it, weakest first; the ones Atom has no score
    for come last, in DEFAULT_ORDER."""
    topics = list(topics or ())
    keys = [k for k in (only or DEFAULT_ORDER) if k in KINDS] or list(DEFAULT_ORDER)
    scored = [(k, score_of(k, topics)) for k in keys]
    return sorted(scored, key=lambda ks: (ks[1] is None, ks[1] if ks[1] is not None else 0,
                                          DEFAULT_ORDER.index(ks[0])))


def pool(topics: Iterable[dict], areas: int = 6, only: Iterable[str] = ()) -> list[str]:
    """The kinds in rotation: his weakest `areas` of them."""
    return [k for k, _ in ranked(topics, only)][:max(1, int(areas))]


def turn_order(pool_: list[str], history: Iterable[str]) -> list[str]:
    """Whose turn it is: the kind he has gone longest without, first — and between two
    he has never had, the weaker (the pool is weakest first). `history` is the kinds
    he has been given, most recent first.

    Least-recently-used rather than "by the date", so the rotation survives the pool
    changing as his Atom scores move, and never serves the same kind twice running
    while there is another to give.
    """
    seen = list(history or ())
    never = len(seen) + 1

    def last(k: str) -> int:
        return seen.index(k) if k in seen else never
    return sorted(pool_, key=lambda k: (-last(k), pool_.index(k)))


# ── helpers ──────────────────────────────────────────────────────────────────
def _core(tok: str) -> str:
    return proofread._split(tok)[1]


def _clean(s: Any, limit: int = 160) -> str:
    return " ".join(str(s or "").split())[:limit]


def _targets(words: list[str], wanted: dict[str, dict]) -> list[dict]:
    """One target per wanted word that is really in the text, in the shape the
    mistakes are judged in: finding any one place it appears is finding it."""
    cores = [_core(w).lower() for w in words]
    out = []
    for word, more in wanted.items():
        at = [i for i, c in enumerate(cores) if c == word]
        if at:
            # `said`: the word as the passage writes it (I, not i), for showing him
            said = _core(words[next((i for i in at if not proofread._ends(words[i - 1])
                                     and i > 0), at[0])])
            out.append({"word": word, "said": said, "at": at, "i": at[0], **more})
    return out


# ── made in code ─────────────────────────────────────────────────────────────
SHUFFLE_WORDS = (5, 9)           # a sentence this long: short enough to hold in mind


def make_shuffled(text: str, seed: str = "", names: Iterable[str] = ()) -> Optional[dict]:
    """A sentence of the passage, jumbled, to put back in order.

    Only words with ONE right order are used: a whole sentence with no comma in it
    for choice (a list's items can go in any order), else a comma-free stretch of
    one — his passages are mostly long sentences — and nothing too long to hold in
    mind. Its capital letter goes — unless the word keeps one anywhere (a name, I, a
    day) — and so does its full stop: either would give away an end.
    """
    words = text.split()
    known = proofread.names_in(words, names)
    lo, hi = SHUFFLE_WORDS
    whole, parts = [], []
    for first, last in proofread.sentences(words):
        # the stretches of the sentence between its punctuation marks
        runs, start = [], first
        for i in range(first, last + 1):
            lead, _core_, trail = proofread._split(words[i])
            if lead and i > start:
                runs.append((start, i - 1))
                start = i
            if trail:
                runs.append((start, i))
                start = i + 1
        if start <= last:
            runs.append((start, last))
        for a, b in runs:
            cores = [_core(w) for w in words[a:b + 1]]
            if not lo <= len(cores) <= hi or not all(c and proofread._alpha(c) for c in cores):
                continue
            if not proofread._always_capital(cores[0], known):
                cores[0] = cores[0][:1].lower() + cores[0][1:]
            if len(set(c.lower() for c in cores)) < len(cores) - 1:
                continue                     # the same word three times: not a puzzle
            is_whole = (a, b) == (first, last)
            said = " ".join(words[a:b + 1])
            (whole if is_whole else parts).append(
                (cores, said if is_whole else said.rstrip(",;:—-"), is_whole))
    fits = whole or parts
    if not fits:
        return None
    rng = random.Random(f"shuffled:{seed}")
    answer, sentence, is_whole = rng.choice(fits)
    order = list(range(len(answer)))
    for _ in range(50):
        rng.shuffle(order)
        jumbled = [answer[i] for i in order]
        # a jumble that still starts or ends right is half done for him
        if jumbled[0] != answer[0] and jumbled[-1] != answer[-1] and jumbled != answer:
            break
    else:
        return None
    return {"kind": "shuffled", "mech": ORDER, "total": len(answer),
            "prompt": ("These words make a sentence from the passage." if is_whole else
                       "These words make part of a sentence from the passage.")
                      + " Tap them in the right order to build it again.",
            "words": jumbled, "answer": answer, "sentence": sentence}


ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def _sequence(rng: random.Random, steps: list[int]) -> Optional[dict]:
    """One letter sequence from its steps (the last step gives the answer)."""
    span = [0]
    for s in steps:
        span.append(span[-1] + s)
    room = 25 - (max(span) - min(span))
    if room < 0:
        return None
    start = rng.randint(0, room) - min(span)
    letters = [ALPHABET[start + d] for d in span]
    answer = letters[-1]
    # the wrong answers are its neighbours — the letters a miscount lands on
    near = [ALPHABET[i] for i in (start + span[-1] + d for d in (-1, 1, -2, 2, -3, 3, 4, -4))
            if 0 <= i < 26 and ALPHABET[i] not in letters[:-1]]
    options = near[:3] + [answer]
    if len(options) < 4:
        return None
    rng.shuffle(options)
    same = len(set(steps)) == 1
    step = abs(steps[0])
    way = "forwards" if steps[0] > 0 else "backwards"
    why = (f"It goes {way} {step} letter{'s' if step > 1 else ''} each time."
           if same else
           "The jump gets one bigger each time: " + ", ".join(str(abs(s)) for s in steps) + ".")
    return {"q": ", ".join(letters[:-1]) + ", ?", "options": options,
            "answer": options.index(answer), "why": why}


def make_sequences(seed: str = "", count: int = 3) -> Optional[dict]:
    """Letter sequences — which letter comes next? Two that step evenly (forwards or
    backwards, by one to three) and one whose jump grows by one each time."""
    rng = random.Random(f"sequences:{seed}")
    plans = [[rng.choice((1, 2, -1))] * 4, [rng.choice((2, 3, -2, -3))] * 4,
             [1, 2, 3, 4] if rng.random() < 0.7 else [-1, -2, -3, -4]]
    qs: list[dict] = []
    for steps in plans[:max(1, count)]:
        for _ in range(20):
            q = _sequence(rng, steps)
            if q and q["q"] not in {x["q"] for x in qs}:
                qs.append(q)
                break
    if not qs:
        return None
    return {"kind": "sequences", "mech": CHOICE, "total": len(qs),
            "prompt": "Which letter comes next? Work out the pattern, then tap the "
                      "letter for each one.",
            "aid": " ".join(ALPHABET), "questions": qs}


# Pronouns he is asked for: the personal ones, which are pronouns wherever they turn up.
PRONOUNS = {"i", "you", "he", "she", "it", "we", "they", "me", "him", "them", "us"}
# …and words that are pronouns sometimes, or to some teachers (her coat / saw her; this,
# that; someone). Never asked for, never counted against him.
PRONOUN_MAYBE = {
    "her", "his", "its", "their", "my", "your", "our", "mine", "yours", "hers", "ours",
    "theirs", "myself", "yourself", "himself", "herself", "itself", "ourselves",
    "themselves", "this", "that", "these", "those", "who", "whom", "whose", "which",
    "what", "one", "someone", "somebody", "something", "everyone", "everybody",
    "everything", "anyone", "anybody", "anything", "nobody", "nothing", "there", "each",
    "both", "all", "some", "none"}


def make_pronouns(text: str) -> Optional[dict]:
    """Tap every pronoun. Needs at least two different ones to be worth asking."""
    words = text.split()
    cores = [_core(w).lower().replace("’", "'") for w in words]
    here = {c for c in cores if c in PRONOUNS}
    if len(here) < 2:
        return None
    lenient = [i for i, c in enumerate(cores)
               if c in PRONOUN_MAYBE or ("'" in c and c.split("'")[0] in PRONOUNS)]
    targets = _targets(words, {w: {} for w in sorted(here, key=cores.index)})
    return {"kind": "pronouns", "mech": TAP, "total": len(targets),
            "prompt": f"Find the pronouns — the little words that stand in for a name, "
                      f"like he, she, it, they or them. There are {len(targets)} "
                      f"different ones in the passage. Tap each one, then press Check.",
            "targets": targets, "lenient": lenient}


# ── made by a model, checked here ────────────────────────────────────────────
_WHO = ("You set short English exercises for a seven-year-old in Year 3 in England, who "
        "is slowly working towards the 11+ (the Kent Test). British spelling. Nothing "
        "frightening. Reply with JSON only.\n\n")

_ASK_PAIRS = {
    "synonyms": (
        _WHO + "You are given a passage. Choose THREE words from it and give each a "
        "clue: a simpler word or very short phrase that MEANS THE SAME as the word, as "
        "it is used in the passage.\n"),
    "antonyms": (
        _WHO + "You are given a passage. Choose THREE words from it and give each a "
        "clue: a simple word that means the OPPOSITE of the word, as it is used in the "
        "passage.\n"),
}
_PAIR_RULES = (
    "- Each word must be in the passage exactly as you give it — one word, no spaces. "
    "Prefer the passage's more interesting words (adjectives, verbs, adverbs); never a "
    "name, a number, or a little word like the, and, it.\n"
    "- The clue must NOT be in the passage, and must not be the same word in another "
    "form (not happy for happily).\n"
    "- Only ONE word in the whole passage may fit each clue. If two could, choose a "
    "different word.\n"
    "- A Year 3 child must know the clue word.\n\n"
    '{"pairs": [{"word": "enormous", "clue": "very big"}, …]}')

_ASK_COMPREHENSION = (
    _WHO + "You are given a passage. Write THREE multiple-choice reading comprehension "
    "questions about it, in this order:\n"
    "1. retrieval — something the passage says outright, to find by reading again;\n"
    "2. inference — something he must work out from what it says, that isn't said "
    "outright (why something happened, how someone felt, what is likely);\n"
    "3. vocabulary — what a word or phrase means as it is used in the passage.\n"
    "- Four options each, exactly one right. The wrong ones must be plausible to a "
    "child who skimmed, and plainly wrong to one who read carefully. Options short "
    "(eight words at most) and about the same length. Never \"all of the above\".\n"
    "- why: one short sentence saying where in the passage the answer comes from.\n"
    "- answer: the position of the right option, counting from 0.\n\n"
    '{"questions": [{"q": "…", "options": ["…", "…", "…", "…"], "answer": 2, '
    '"why": "…"}, …]}')

_ASK_ODD = (
    _WHO + "Write THREE odd-one-out puzzles. Each is five words: four belong together "
    "and one does not.\n"
    "- What joins the four is their MEANING — the same kind of thing, words that mean "
    "nearly the same, things found in the same place, things that do the same job — "
    "never their spelling, length or first letter.\n"
    "- Only one defensible answer: the odd word must not fit the group in any sensible "
    "way, and none of the four may be odd in a way of its own.\n"
    "- Words a Year 3 child knows, with one or two that stretch him. Make the three "
    "puzzles different sorts of group, and take them from the world of the passage you "
    "are given where you can.\n"
    "- why: one short sentence — \"The others are all …\".\n\n"
    '{"sets": [{"words": ["…", "…", "…", "…", "…"], "odd": "…", "why": "…"}, …]}')


def _check_pairs(kind: str, data: dict, text: str) -> Optional[dict]:
    words = text.split()
    cores = [_core(w).lower() for w in words]
    wanted: dict[str, dict] = {}
    for p in data.get("pairs") or []:
        if not isinstance(p, dict):
            continue
        word = _core(str(p.get("word") or "").strip()).lower()
        clue = _clean(p.get("clue"), 40)
        clue_words = [c.lower() for c in re.findall(r"[A-Za-z']+", clue)]
        if (not word or " " in word or word not in cores or not clue_words
                or len(word) < 3 or word in wanted):
            continue
        # the clue in the passage would be a second answer; the word in its own clue
        # (or its first four letters) is no clue at all
        if any(c in cores for c in clue_words if len(c) > 3):
            continue
        if any(c == word or (len(word) > 4 and c.startswith(word[:4])) for c in clue_words):
            continue
        if clue.lower() in {v["clue"].lower() for v in wanted.values()}:
            continue
        wanted[word] = {"clue": clue}
    targets = _targets(words, wanted)[:3]
    if len(targets) < 2:
        return None
    same = kind == "synonyms"
    return {"kind": kind, "mech": TAP, "total": len(targets),
            "prompt": ("Find the word in the passage that means the SAME as each of "
                       "these. Tap them, then press Check." if same else
                       "Find the word in the passage that means the OPPOSITE of each "
                       "of these. Tap them, then press Check."),
            "clues": [t["clue"] for t in targets], "targets": targets, "lenient": []}


def _options(raw: Any, least: int, most: int) -> list[str]:
    out: list[str] = []
    for o in raw if isinstance(raw, list) else []:
        s = _clean(o, 80)
        if s and s.lower() not in {x.lower() for x in out}:
            out.append(s)
    return out if least <= len(out) <= most else []


def _check_comprehension(data: dict, seed: str) -> Optional[dict]:
    rng = random.Random(f"comprehension:{seed}")
    qs = []
    for q in data.get("questions") or []:
        if not isinstance(q, dict):
            continue
        ask, opts, ans = _clean(q.get("q"), 200), _options(q.get("options"), 3, 4), q.get("answer")
        if not ask or not opts or isinstance(ans, bool) or not isinstance(ans, int):
            continue
        if not 0 <= ans < len(q.get("options") or []):
            continue
        right = _clean((q.get("options") or [])[ans], 80)
        if right not in opts:
            continue
        rng.shuffle(opts)                    # a model's right answer is too often "b"
        qs.append({"q": ask, "options": opts, "answer": opts.index(right),
                   "why": _clean(q.get("why"), 200)})
    qs = qs[:3]
    if len(qs) < 2:
        return None
    return {"kind": "comprehension", "mech": CHOICE, "total": len(qs),
            "prompt": "Read the passage again, then answer these. Tap one answer for "
                      "each question, then press Check.",
            "questions": qs}


def _check_odd(data: dict, seed: str) -> Optional[dict]:
    rng = random.Random(f"odd:{seed}")
    qs = []
    for s in data.get("sets") or []:
        if not isinstance(s, dict):
            continue
        opts = _options(s.get("words"), 4, 5)
        odd = _clean(s.get("odd"), 80)
        if not opts or odd.lower() not in {o.lower() for o in opts}:
            continue
        rng.shuffle(opts)
        qs.append({"q": "Which word doesn't belong with the others?", "options": opts,
                   "answer": [o.lower() for o in opts].index(odd.lower()),
                   "why": _clean(s.get("why"), 200)})
    qs = qs[:3]
    if len(qs) < 2:
        return None
    return {"kind": "odd_one_out", "mech": CHOICE, "total": len(qs),
            "prompt": "Four of the words in each row belong together and one doesn't. "
                      "Tap the odd one out in each row, then press Check.",
            "questions": qs}


Ask = Callable[[str, str], Awaitable[dict]]


async def build(kind: str, text: str, seed: str = "", names: Iterable[str] = (),
                ask: Optional[Ask] = None) -> Optional[dict]:
    """One challenge of `kind` for this passage, or None when it can't be made — the
    passage has nothing of the sort in it, there is no model to ask (`ask`), or what
    the model wrote didn't pass the checks. `ask(system, user)` → the model's JSON.

    COMPOUNDS is not made here: proofread.py's compound step is the challenge.
    """
    k = KINDS.get(kind)
    if k is None or kind == COMPOUNDS:
        return None
    if kind == "shuffled":
        ch = make_shuffled(text, seed, names)
    elif kind == "sequences":
        ch = make_sequences(seed)
    elif kind == "pronouns":
        ch = make_pronouns(text)
    else:
        if ask is None:
            return None
        user = f"The passage:\n\n{text}"
        if kind in _ASK_PAIRS:
            ch = _check_pairs(kind, await ask(_ASK_PAIRS[kind] + _PAIR_RULES, user), text)
        elif kind == "comprehension":
            ch = _check_comprehension(await ask(_ASK_COMPREHENSION, user), seed)
        else:
            ch = _check_odd(await ask(_ASK_ODD, user), seed)
    if ch is None:
        return None
    return {**ch, "label": k.label, "passage": k.passage, "by": "model" if k.model else "code"}


# ── judging ──────────────────────────────────────────────────────────────────
def _ints(marked: Iterable[Any]) -> list[int]:
    return [int(i) for i in marked or ()
            if isinstance(i, (int, float)) and not isinstance(i, bool)]


def judge(ch: dict, marked: Iterable[Any], words: Iterable[str] = ()) -> dict[str, Any]:
    """One press of Check → the same answer the mistakes give: how many right
    (`found`) of `total`, how many tapped that are fine (`extra`, tap only), `done`,
    and `refused` when it wasn't a check at all. `words` = the passage, for `tap`.

    `order`: `found` is how many words, from the start, are in the right place — "the
    first three are right" is something he can build on; a count of right places
    scattered through the sentence is not.
    """
    mech, total = ch.get("mech"), int(ch.get("total") or 0)
    out = {"marked": [], "total": total, "found": 0, "extra": 0, "done": False, "refused": ""}
    if mech == TAP:
        return proofread.judge({"shown": list(words), "mistakes": ch.get("targets") or []},
                               marked, ch.get("lenient") or ())
    picks = _ints(marked)
    if mech == CHOICE:
        qs = ch.get("questions") or []
        picks = [(picks[i] if i < len(picks) and 0 <= picks[i] < len(q["options"]) else -1)
                 for i, q in enumerate(qs)]
        out["marked"] = picks
        if all(p < 0 for p in picks):
            return {**out, "refused": "none"}
        found = sum(1 for p, q in zip(picks, qs) if p == q["answer"])
        return {**out, "found": found, "done": found == total}
    if mech == ORDER:
        jumbled, answer = ch.get("words") or [], ch.get("answer") or []
        picks = [p for p in dict.fromkeys(picks) if 0 <= p < len(jumbled)]
        out["marked"] = picks
        if len(picks) < len(jumbled):
            return {**out, "refused": "none" if not picks else "short"}
        built = [jumbled[p] for p in picks]
        found = next((j for j, (a, b) in enumerate(zip(built, answer)) if a != b),
                     len(answer))
        return {**out, "found": found, "done": built == answer}
    return {**out, "refused": "none"}


def wrong(ch: dict, marked: Iterable[Any]) -> list[int]:
    """`choice`: which questions his last check got wrong (or left) — the clue he has
    to earn, like the shaded sentence."""
    picks = _ints(marked)
    return [i for i, q in enumerate(ch.get("questions") or [])
            if not (i < len(picks) and picks[i] == q["answer"])]


def stage(ch: dict, words: list[str], sentences: Optional[list] = None) -> dict:
    """A `tap` challenge in the shape proofread.hint() and unfound() read."""
    return {"shown": words, "mistakes": ch.get("targets") or [],
            "sentences": sentences or proofread.sentences(words)}


# ── what he is shown ─────────────────────────────────────────────────────────
def public(ch: dict) -> dict[str, Any]:
    """The challenge as his strip gets it while he is doing it: what to do, and what
    to do it to — never an answer."""
    v: dict[str, Any] = {k: ch.get(k) for k in ("kind", "mech", "label", "prompt", "total")}
    v["passage"] = bool(ch.get("passage", True))
    if ch.get("mech") == CHOICE:
        v["questions"] = [{"q": q["q"], "options": q["options"]}
                          for q in ch.get("questions") or []]
        if ch.get("aid"):
            v["aid"] = ch["aid"]
    elif ch.get("mech") == ORDER:
        v["words"] = ch.get("words") or []
    elif ch.get("clues"):
        v["clues"] = ch["clues"]
    return v


def reveal(ch: dict) -> dict[str, Any]:
    """…and once he has finished it: the answers, each with its why."""
    v = public(ch)
    if ch.get("mech") == CHOICE:
        v["answers"] = [{"q": q["q"], "answer": q["options"][q["answer"]],
                         "why": q.get("why") or ""} for q in ch.get("questions") or []]
    elif ch.get("mech") == ORDER:
        v["answers"] = [{"answer": ch.get("sentence") or " ".join(ch.get("answer") or [])}]
    else:
        v["answers"] = [{"q": t.get("clue") or "", "answer": t.get("said") or t["word"],
                         "at": t.get("at") or []}
                        for t in ch.get("targets") or []]
    return v


def answers(ch: dict) -> list[str]:
    """For a parent, and the feed: each answer in a few words."""
    r = reveal(ch)
    return [(f"{a['q']} → {a['answer']}" if a.get("q") and ch.get("mech") == TAP
             else a["answer"]) for a in r.get("answers") or []]
