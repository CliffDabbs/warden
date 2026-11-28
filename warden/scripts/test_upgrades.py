"""The 2026-11-28 upgrades: spot the back-to-front numbers, the rotating English
challenge, and the neatness bar on the scanned page.

    .venv/Scripts/python.exe scripts/test_upgrades.py

Offline: no model, no AdGuard, a temp database. Never imports warden.main.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import random
import sys
import tempfile
import types
from datetime import datetime, timedelta
from pathlib import Path

with contextlib.suppress(Exception):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
TMP = Path(tempfile.mkdtemp(prefix="warden-upgrades-"))
os.environ.update({"WARDEN_DB": str(TMP / "app.db"), "WARDEN_LLM": "off",
                   "ANTHROPIC_API_KEY": "", "WARDEN_TZ": "Europe/London"})

from warden import challenge as ch                                      # noqa: E402
from warden import handwriting as hw                                    # noqa: E402
from warden import practice as pr                                       # noqa: E402
from warden.config import Settings                                      # noqa: E402
from warden.db import DB                                                # noqa: E402
from warden.models import (HandwritingChallengeConfig, HandwritingConfig,  # noqa: E402
                           HandwritingQualityConfig, HandwritingTaskConfig,
                           PracticeConfig, PracticeMirrorConfig, SubjectConfig,
                           WardenConfig)
from warden.signals.bus import SignalBus                                # noqa: E402

PASS, FAIL = [], []


def check(name, got, want=True):
    if got == want:
        PASS.append(name)
        print(f"  PASS  {name}")
    else:
        FAIL.append(name)
        print(f"  FAIL  {name}\n          got  {got!r}\n          want {want!r}")


async def nothing(*a, **k):
    return 0


# ── 1. spot the back-to-front numbers ────────────────────────────────────────
def practice_service(tag: str, **mirror):
    db = DB(str(TMP / f"{tag}.db"))
    audits: list[tuple] = []

    async def audit(actor, action, target="", detail="", ok=True, ref=""):
        audits.append((actor, action, target, detail, ok))
    ctx = types.SimpleNamespace(
        settings=Settings(db_path=str(TMP / f"{tag}.db"), tz="Europe/London"),
        config=WardenConfig(subjects=[SubjectConfig(id="luke", name="Luke")],
                            practice=PracticeConfig(daily_target=5,
                                                    mirror=PracticeMirrorConfig(**mirror))),
        db=db, bus=SignalBus(db), audit=audit, emit_signal_update=nothing)
    return pr.PracticeService(ctx), db, audits


def right(db, svc, n=1):
    for _ in range(n):
        db.add_practice_attempt(day=svc.today(), subject="luke", number=235, words="x",
                                passed=True, digits=[], strokes=[],
                                task_id=f"w{random.random()}")


async def test_mirror():
    print("-- numbers: spot the ones that are back to front -------------------")
    check("0 and 8 can't be shown reversed", pr.MIRRORABLE, (1, 2, 3, 4, 5, 6, 7, 9))
    for d in pr.MIRRORABLE:
        a, b = pr.glyph_shown(d), pr.glyph_shown(d, True)
        xs = [x for s in a for x, _ in s]
        if not (a != b and [[p[1] for p in s] for s in a] == [[p[1] for p in s] for s in b]
                and abs(min(x for s in b for x, _ in s) - min(xs)) < 1e-6
                and abs(max(x for s in b for x, _ in s) - max(xs)) < 1e-6):
            check(f"a reversed {d} is the same digit flipped in its own box", False)
            break
    else:
        check("a reversed digit is the same strokes flipped in its own box", True)
    check("…and flipping twice gives it back",
          all(abs(p[0] - q[0]) < 2e-3 for s, t in zip(
              pr.glyph_shown(5), [[[min(x for s2 in pr.glyph_shown(5) for x, _ in s2)
                                    + max(x for s2 in pr.glyph_shown(5) for x, _ in s2) - p2[0],
                                    p2[1]] for p2 in s3] for s3 in pr.glyph_shown(5, True)])
              for p, q in zip(s, t)))
    rng = random.Random(1)
    grids = [pr.mirror_grid(rng) for _ in range(400)]
    check("a grid is 10 to 20 digits", (min(map(len, grids)), max(map(len, grids))), (10, 20))
    rev = [sum(1 for _d, m in g if m) for g in grids]
    check("…with 1, 2 or 3 of them back to front", sorted(set(rev)), [1, 2, 3])
    check("…never a 0 or an 8 (they look the same)",
          all(d in pr.MIRRORABLE for g in grids for d, m in g if m))
    share = sum(1 for g in grids for d, m in g if m and d in pr.TARGET_DIGITS) / sum(rev)
    check("…mostly the digits he turns round (2, 3, 5, 7)", share > 0.6)

    svc, db, audits = practice_service("mirror")
    t = svc.next_task("luke")
    check("the day starts with a number to write", t["kind"], "write")
    right(db, svc)
    t = svc.next_task("luke")
    check("after one right, a grid to spot", (t["kind"], t["seconds"]), ("mirror", 5.0))
    check("…issued as a size and a time only — no cells yet", sorted(t),
          ["cells", "kind", "seconds", "subject", "task_id"])
    with contextlib.suppress(KeyError):
        await svc.mirror_tap(t["task_id"], 0)
        check("a tap before Go is refused", False)
    g = svc.mirror_start(t["task_id"])
    task = svc._mirrors[t["task_id"]]
    check("Go sends one drawing per cell", len(g["cells"]), t["cells"])
    check("…with nothing but strokes in it (no flag saying which are reversed)",
          all(isinstance(c, list) and all(isinstance(s, list) for s in c) for c in g["cells"]))
    check("…each reversed cell drawn flipped, each other one as taught",
          all(g["cells"][i] == pr.glyph_shown(d, m) for i, (d, m) in enumerate(task.cells)))
    want = task.reversed_at
    r = None
    for i in want:
        r = await svc.mirror_tap(t["task_id"], i)
        if i != want[-1]:
            check("a right tap, more to find → told only that it was right",
                  (r["done"], r["right"], "reversed" in r), (False, True, False))
    check("the last one found ends the round, passed", (r["done"], r["passed"]), (True, True))
    check("…and it counts towards the day's numbers", r["stats"]["right"], 2)
    check("…kept apart in the tally", (r["stats"]["written"]["right"],
                                        r["stats"]["spotted"]["right"]), (1, 1))
    check("…with no per-digit marks from a grid", r["stats"]["digits"], {})
    check("…and a line in the feed", any(a[1] == "practice.mirror" and "found all" in a[3]
                                        for a in audits))
    check("then it is a number to write again", svc.next_task("luke")["kind"], "write")

    right(db, svc)                                    # 3 right → a grid
    t = svc.next_task("luke")
    svc.mirror_start(t["task_id"])
    task = svc._mirrors[t["task_id"]]
    ok_way = next(i for i, (_d, m) in enumerate(task.cells) if not m)
    r = await svc.mirror_tap(t["task_id"], ok_way)
    check("tapping one that's the right way round ends it, failed",
          (r["done"], r["passed"], r["why"], r["tapped"]), (True, False, "wrong", ok_way))
    check("…and shows him which ones were back to front", r["reversed"], task.reversed_at)
    check("…it doesn't count", r["stats"]["right"], 3)
    t2 = svc.next_task("luke")
    check("…so the next one is another grid, a new one",
          (t2["kind"], t2["task_id"] != t["task_id"]), ("mirror", True))
    with contextlib.suppress(KeyError):
        await svc.mirror_tap(t["task_id"], 0)
        check("a finished round can't be tapped again", False)

    svc.mirror_start(t2["task_id"])
    with contextlib.suppress(KeyError):
        svc.mirror_start(t2["task_id"])
        check("a grid can only be asked for once", False)
    check("…asking twice throws the round away", t2["task_id"] in svc._mirrors, False)

    t3 = svc.next_task("luke")
    svc.mirror_start(t3["task_id"])
    task = svc._mirrors[t3["task_id"]]
    task.shown_at -= 5.0 + pr.MIRROR_GRACE + 0.1      # the clock has run out
    r = await svc.mirror_tap(t3["task_id"], task.reversed_at[0])
    check("a right tap after the 5 seconds is too late", (r["passed"], r["why"]), (False, "time"))
    t4 = svc.next_task("luke")
    svc.mirror_start(t4["task_id"])
    r = await svc.mirror_tap(t4["task_id"], None)
    check("the page saying 'time's up' ends it too", (r["done"], r["passed"], r["why"]),
          (True, False, "time"))
    check("three failed grids and one passed, all in the day's record",
          (r["stats"]["spotted"]["tried"], r["stats"]["spotted"]["right"]), (4, 1))

    off, db2, _ = practice_service("mirror-off", enabled=False)
    right(db2, off)
    check("mirror.enabled false → always a number to write", off.next_task("luke")["kind"], "write")


# ── 2. the rotating English challenge ────────────────────────────────────────
PASSAGE = ("Penguins cannot fly, but they are brilliant swimmers. Emperor penguins live in "
           "Antarctica, where the wind is freezing and the ice is vast. They eat fish, "
           "squid and krill. Mia watched them huddle together in an enormous group. A baby "
           "penguin's fluffy coat keeps it cosy until it grows waterproof feathers.")
TOPICS = [
    {"subject": "English", "atom": "Fiction", "score": 25.7},
    {"subject": "English", "atom": "Non-Fiction", "score": 33.4},
    {"subject": "English", "atom": "Shuffled Sentences", "score": 40.7},
    {"subject": "Verbal Reasoning", "atom": "Rearrange Words", "score": 31.8},
    {"subject": "English", "atom": "Antonyms and Synonyms", "score": 57.5},
    {"subject": "Verbal Reasoning", "atom": "Antonyms", "score": 44.8},
    {"subject": "English", "atom": "Pronouns", "score": 60.6},
    {"subject": "English", "atom": "Compound Words", "score": 58.9},
    {"subject": "Verbal Reasoning", "atom": "Letter Sequences", "score": 23.4},
    {"subject": "Maths", "atom": "Fractions", "score": 5.0},
]


def test_challenge():
    print("-- challenge: which kinds, and whose turn ---------------------------")
    check("a kind's score is the mean of the Atom topics it follows",
          ch.score_of("comprehension", [dict(TOPICS[0], score=25.0), dict(TOPICS[1], score=35.0)]), 30.0)
    check("…across subjects", ch.score_of("shuffled", TOPICS), 36.2)
    check("…None when Atom has none of them", ch.score_of("odd_one_out", TOPICS), None)
    order = [k for k, _ in ch.ranked(TOPICS)]
    check("weakest first; the ones with no score last",
          order, ["sequences", "comprehension", "shuffled", "antonyms", "synonyms",
                  "compounds", "pronouns", "odd_one_out"])
    check("the pool is his weakest few", ch.pool(TOPICS, 3), ["sequences", "comprehension", "shuffled"])
    check("…or only the kinds allowed", ch.pool(TOPICS, 3, ["pronouns", "compounds"]),
          ["compounds", "pronouns"])
    check("no Atom scores at all → the default order", ch.pool([], 2), list(ch.DEFAULT_ORDER[:2]))
    pool = ch.pool(TOPICS, 4)
    check("never had any → the weakest goes first", ch.turn_order(pool, [])[0], "sequences")
    check("the one he's gone longest without is next",
          ch.turn_order(pool, ["sequences", "comprehension", "shuffled", "antonyms"])[0], "antonyms")
    check("…and one never given beats them all",
          ch.turn_order(pool, ["sequences", "comprehension", "sequences"])[:2],
          ["shuffled", "antonyms"])
    got, hist = [], ["compounds"] * 5
    for _ in range(8):
        k = ch.turn_order(pool, hist)[0]
        got.append(k)
        hist.insert(0, k)
    check("day after day: every kind in turn, never the same twice running",
          got, ["sequences", "comprehension", "shuffled", "antonyms"] * 2)

    print("-- challenge: the kinds code makes ----------------------------------")
    words = PASSAGE.split()
    s = ch.make_shuffled(PASSAGE, "a", ["Mia"])
    check("a shuffled sentence is one from the passage, 5-9 words, no commas in it",
          s["sentence"], "Mia watched them huddle together in an enormous group.")
    check("…its full stop gone, a name keeping its capital", s["answer"],
          ["Mia", "watched", "them", "huddle", "together", "in", "an", "enormous", "group"])
    check("…jumbled: the same words, a different order, neither end in place",
          (sorted(s["words"]) == sorted(s["answer"]), s["words"] != s["answer"],
           s["words"][0] != s["answer"][0], s["words"][-1] != s["answer"][-1]),
          (True, True, True, True))
    s2 = ch.make_shuffled("The owl flew over the quiet wood at night. It was late.", "b")
    check("…a sentence's first word loses its capital (it would give the start away)",
          s2["answer"][0], "the")
    s3 = ch.make_shuffled("Penguins cannot fly, but they are brilliant swimmers. They eat fish, "
                          "squid and krill, then huddle together in a huge group to keep warm.", "c")
    check("no whole sentence fits → a comma-free stretch of one, and it says 'part of'",
          (s3["sentence"] in ("but they are brilliant swimmers.",
                              "then huddle together in a huge group to keep warm."),
           "part of a sentence" in s3["prompt"], "part of" in s["prompt"]), (True, True, False))
    check("nothing the right length anywhere → no shuffled challenge",
          ch.make_shuffled("It rained. We ran, we hid, we sat.", "c"), None)
    order_ = [s["words"].index(w) for w in s["answer"]]
    check("the right order → done", ch.judge(s, order_)["done"], True)
    half = order_[:3] + list(reversed(order_[3:]))
    r = ch.judge(s, half)
    check("the first three right → 'found' is 3, not done", (r["found"], r["done"]), (3, False))
    check("not every word used → not a check at all", ch.judge(s, order_[:4])["refused"], "short")
    check("his strip gets the jumble, never the answer",
          sorted(ch.public({**s, "label": "x"})), ["kind", "label", "mech", "passage", "prompt",
                                                    "total", "words"])

    q = ch.make_sequences("a")
    check("three letter sequences", (q["total"], len(q["questions"])), (3, 3))
    ok = True
    for seed in range(300):
        for x in ch.make_sequences(str(seed))["questions"]:
            shown = [c for c in x["q"].split(", ") if c != "?"]
            steps = [ord(b) - ord(a) for a, b in zip(shown, shown[1:])]
            nxt = steps[-1] + (steps[-1] - steps[-2])
            ok &= (len(set(x["options"])) == 4 and x["options"][x["answer"]]
                   == chr(ord(shown[-1]) + nxt) and not set(x["options"]) & set(shown))
    check("…each with four different options, the right one really the next letter", ok)
    right_ = [x["answer"] for x in q["questions"]]
    check("all three right → done", ch.judge(q, right_)["done"], True)
    r = ch.judge(q, [right_[0], (right_[1] + 1) % 4, -1])
    check("one right, one wrong, one left → 1 of 3", (r["found"], r["done"], r["marked"][2]),
          (1, False, -1))
    check("…and which are still wrong is a clue he can be given", ch.wrong(q, r["marked"]), [1, 2])
    check("nothing chosen → not a check", ch.judge(q, [])["refused"], "none")
    check("his strip gets the questions without their answers",
          all(sorted(x) == ["options", "q"] for x in ch.public(q)["questions"]))

    p = ch.make_pronouns(PASSAGE)
    check("pronouns: the personal ones in the passage, once each",
          [t["word"] for t in p["targets"]], ["they", "them", "it"])
    check("…'They' and 'they' are one to find", p["targets"][0]["at"],
          [i for i, w in enumerate(words) if w.lower() == "they"])
    marks = [t["at"][0] for t in p["targets"]]
    check("all found → done", ch.judge(p, marks, words)["done"], True)
    r = ch.judge(p, marks[:2] + [words.index("fish,")], words)
    check("two found and a word that isn't one", (r["found"], r["extra"], r["done"]), (2, 1, False))
    pi = ch.make_pronouns("When it rains, I jump. They laughed and then they ran.")
    check("…shown back as the passage writes them: I, and 'they' from mid-sentence",
          [x["answer"] for x in ch.reveal({**pi, "label": "x"})["answers"]], ["it", "I", "they"])
    check("fewer than two pronouns → no pronoun challenge",
          ch.make_pronouns("The dog ran to the park. It barked."), None)
    pm = ch.make_pronouns("He gave her his coat and they went home.")
    check("'her' and 'his' are never asked for, and never held against him",
          ([t["word"] for t in pm["targets"]], pm["lenient"]), (["he", "they"], [2, 3]))

    print("-- challenge: what a model writes is checked here -------------------")
    pairs = {"pairs": [{"word": "enormous", "clue": "very big"},
                       {"word": "brilliant", "clue": "excellent"},
                       {"word": "vast", "clue": "huge"},
                       {"word": "gigantic", "clue": "massive"},          # not in the passage
                       {"word": "freezing", "clue": "freezing cold"},    # the word in its clue
                       {"word": "cosy", "clue": "fluffy and warm"}]}     # clue in the passage
    syn = ch._check_pairs("synonyms", pairs, PASSAGE)
    check("synonyms: only pairs whose word is in the passage and whose clue isn't",
          [(t["word"], t["clue"]) for t in syn["targets"]],
          [("enormous", "very big"), ("brilliant", "excellent"), ("vast", "huge")])
    check("…the clues go to his strip, the words don't",
          (ch.public({**syn, "label": "Synonyms"}).get("clues"),
           "targets" in ch.public({**syn, "label": "Synonyms"})),
          (["very big", "excellent", "huge"], False))
    check("…one usable pair isn't a challenge",
          ch._check_pairs("antonyms", {"pairs": pairs["pairs"][:1]}, PASSAGE), None)
    comp = ch._check_comprehension({"questions": [
        {"q": "Where do emperor penguins live?", "answer": 2, "why": "It says so.",
         "options": ["Africa", "A zoo", "Antarctica", "The Arctic"]},
        {"q": "Why do they huddle?", "answer": 0, "options": ["To keep warm", "To hide", "To sleep", "To play"]},
        {"q": "No right answer", "answer": 7, "options": ["a", "b", "c", "d"]},
        {"q": "Too few", "answer": 0, "options": ["a", "a"]}]}, "s")
    check("comprehension: questions with a real right answer only", comp["total"], 2)
    check("…the options shuffled, the answer still the right one",
          [x["options"][x["answer"]] for x in comp["questions"]], ["Antarctica", "To keep warm"])
    check("…done reveals each answer with its why",
          ch.reveal({**comp, "label": "x"})["answers"][0],
          {"q": "Where do emperor penguins live?", "answer": "Antarctica", "why": "It says so."})
    odd = ch._check_odd({"sets": [
        {"words": ["seal", "penguin", "whale", "iceberg", "walrus"], "odd": "iceberg", "why": "animals"},
        {"words": ["cold", "icy", "chilly", "frozen", "warm"], "odd": "Warm"},
        {"words": ["a", "b", "c", "d", "e"], "odd": "z"}]}, "s")
    check("odd one out: the odd word must be one of the five",
          [x["options"][x["answer"]] for x in odd["questions"]], ["iceberg", "warm"])



async def test_challenge_build():
    async def ask(system, user):
        return {"pairs": [{"word": "enormous", "clue": "tiny"}, {"word": "freezing", "clue": "boiling"}]}
    made = await ch.build("antonyms", PASSAGE, "s", (), ask)
    check("build: a model-written kind, checked and labelled",
          (made["kind"], made["label"], made["by"], made["total"]), ("antonyms", "Antonyms", "model", 2))
    check("…no model to ask → that kind can't be made",
          await ch.build("antonyms", PASSAGE, "s", (), None), None)
    code = await ch.build("sequences", PASSAGE, "s", (), None)
    check("…the code-made kinds need none", (code["by"], code["passage"]), ("code", False))
    check("…compound words aren't made here (proofread.py's step is the challenge)",
          await ch.build("compounds", PASSAGE, "s", (), ask), None)


class Writer:
    """A passage with an apostrophe, a list and two compound words — numbered."""

    def __init__(self):
        self.made = 0

    def available(self):
        return True, ""

    async def write(self, number, words, examples, recent, question, brief=""):
        self.made += 1
        text = (f"On Monday, Mia found {self.made} shells on the beach. She didn't keep "
                f"the broken ones. They went in a jar with a starfish, a feather and some "
                f"seaweed. Mia showed them to her brother and he liked them very much.")
        return {"text": text, "words": len(text.split()), "title": f"shells {self.made}",
                "by": "model", "target": words, "model": "fake", "names": ["Mia"],
                "lists": ["a starfish, a feather and some seaweed"],
                "compounds": [{"word": "starfish", "parts": ["star", "fish"]},
                              {"word": "seaweed", "parts": ["sea", "weed"]}]}


def hw_service(tag: str, asked: list, **cfg):
    inbox = TMP / f"inbox-{tag}"
    inbox.mkdir()
    settings = Settings(db_path=str(TMP / f"{tag}.db"), tz="Europe/London",
                        anthropic_api_key="test", eval_model="m")
    config = WardenConfig(subjects=[SubjectConfig(id="luke", name="Luke")],
                          handwriting=HandwritingConfig(**{"inbox": str(inbox),
                                                           "settle_seconds": 0, **cfg}))
    db = DB(settings.db_path)
    audits: list[tuple] = []

    async def audit(actor, action, target="", detail="", ok=True, ref=""):
        audits.append((actor, action, target, detail, ok))

    class Compiler:
        async def complete_json(self, system, user, model=None, purpose=""):
            asked.append(purpose)
            if "OPPOSITE" in system:
                return {"pairs": [{"word": "broken", "clue": "mended"},
                                  {"word": "liked", "clue": "hated"}]}
            if "MEANS THE SAME" in system:
                return {"pairs": [{"word": "found", "clue": "discovered"},
                                  {"word": "showed", "clue": "displayed"}]}
            if "odd-one-out" in system:
                return {"sets": [{"words": ["a", "b", "c", "d", "e"], "odd": "e"},
                                 {"words": ["f", "g", "h", "i", "j"], "odd": "f"}]}
            return {"questions": [
                {"q": "Where?", "options": ["beach", "wood", "park", "shop"], "answer": 0},
                {"q": "Who?", "options": ["Mia", "Tom", "Sam", "Ann"], "answer": 0}]}

        def has_llm(self):
            return True

    ctx = types.SimpleNamespace(settings=settings, config=config, db=db, bus=SignalBus(db),
                                audit=audit, emit_signal_update=nothing, record_llm=nothing,
                                compiler=Compiler())
    svc = hw.HandwritingService(ctx, env={})
    svc.writer = Writer()
    return svc, inbox, ctx, audits


async def find_mistakes(svc, today):
    ex = svc.spot_day(today)["sets"][-1]
    return await svc.spot_check([m["i"] for m in ex["mistakes"]], today.isoformat(), ex["k"],
                                "mistakes")


async def test_challenge_service():
    print("-- challenge: in the spotting exercise ------------------------------")
    from zoneinfo import ZoneInfo
    today = datetime.now(ZoneInfo("Europe/London")).date()
    task = HandwritingTaskConfig(kind="copy", writer="model", passages=["An owl sat."],
                                 start_day=today - timedelta(days=10))
    asked: list[str] = []
    svc, inbox, ctx, audits = hw_service(
        "chal", asked, task=task, every_days=2, min_words=0,
        challenge=HandwritingChallengeConfig(enabled=True, areas=4))
    ctx.db.set_kv("extra:atom:topics:luke", json.dumps({"at": "2026-11-28T08:00:00", "topics": TOPICS}))
    # yesterday: an old-style passage — the compound words
    y = today - timedelta(days=1)
    ctx.db.set_kv(svc._spot_key(y), json.dumps({"day": y.isoformat(), "sets": [
        {"k": 0, "text": "x", "compounds": [{"word": "starfish"}], "done_at": "t"}]}))
    check("whose turn: his weakest four by Atom, none of them had yet → the weakest",
          svc.challenge_turns(today)[:4], ["sequences", "comprehension", "shuffled", "antonyms"])
    info = svc.challenge_info(today)
    check("a parent sees the rotation and what's next",
          ([k["kind"] for k in info["kinds"] if k["in_rotation"]], info["next"]),
          (["sequences", "comprehension", "shuffled", "antonyms"], "sequences"))
    check("…with the Atom topics behind each score",
          next(k for k in info["kinds"] if k["kind"] == "comprehension")["topics"],
          [{"subject": "English", "atom": "Fiction", "score": 25.7},
           {"subject": "English", "atom": "Non-Fiction", "score": 33.4}])
    check("…and his weakest English/VR topics (not maths)", info["weakest"][0]["atom"],
          "Letter Sequences")

    rec = await svc.ensure_spot(today)
    ex = rec["sets"][0]
    check("today's passage carries a challenge instead of the compound words",
          (ex["challenge"]["kind"], ex["compounds"]), ("sequences", []))
    check("…and the feed says which", any("then a challenge — Letter sequences" in a[3]
                                           for a in audits))
    sv = svc.today_view()["spot"]
    check("before the mistakes are found the strip says only that one is coming",
          sv["challenge"], {"kind": "sequences", "label": "Letter sequences"})
    r = await find_mistakes(svc, today)
    check("mistakes found → the challenge is the next step, not done",
          (r["stage"], r["done"]), ("challenge", False))
    check("…a letter puzzle hides the passage; the questions come without answers",
          (r["shown"], sorted(r["challenge"]["questions"][0])), ([], ["options", "q"]))
    check("the gate is still shut", svc.spotted(today), 0)
    ans = [q["answer"] for q in svc.spot_day(today)["sets"][0]["challenge"]["questions"]]
    r = await svc.spot_check([ans[0], -1, -1], today.isoformat(), 0, "challenge")
    check("one right of three → told the count", (r["result"]["found"], r["result"]["total"],
                                                 r["done"]), (1, 3, False))
    check("…no clue yet (not half, not enough checks)", r["challenge"]["wrong"], [])
    bad = [ans[0], ans[1], (ans[2] + 1) % 4]
    for _ in range(2):
        r = await svc.spot_check(bad, today.isoformat(), 0, "challenge")
    check("three checks in, two of three right → which one is wrong is his clue",
          r["challenge"]["wrong"], [2])
    with contextlib.suppress(hw.SpotStale):
        await svc.spot_check(ans, today.isoformat(), 0, "mistakes")
        check("a check for the step before is stale", False)
    r = await svc.spot_check(ans, today.isoformat(), 0, "challenge")
    check("all right → done, and the day's tick", (r["done"], svc.spotted(today)), (True, 1))
    check("…now with the answers and their whys",
          [a["answer"] for a in r["challenge"]["answers"]],
          [q["options"][q["answer"]] for q in svc.spot_day(today)["sets"][0]["challenge"]["questions"]])
    check("…and the passage to copy", bool(r["text"]), True)
    att = svc.spot_attempts(2)[0]["passages"][0]
    check("a parent's tracker: the challenge, its tries, a repeat press counted apart",
          (att["challenge"]["kind"], att["challenge"]["tries"], att["challenge"]["repeats"],
           att["challenge"]["finished"], att["compounds"]),
          ("sequences", 3, 1, True, None))
    check("…and the feed says how it went", any(
        a[1] == "handwriting.spot" and "Letter sequences: done in 3 tries" in a[3] for a in audits))

    kinds = ["sequences"]
    for n in range(1, 6):
        await svc.spot_new()
        ex = svc.spot_day(today)["sets"][-1]
        kinds.append(svc._kind_of(ex))
    check("another passage → another KIND each time, round the rotation, compound "
          "words waiting their turn behind the four he's weakest at",
          kinds, ["sequences", "comprehension", "shuffled", "antonyms",
                  "sequences", "comprehension"])
    check("…the model asked only for the kinds it writes", asked,
          ["handwriting:challenge"] * 3)
    ex = svc.spot_day(today)["sets"][2]
    check("a shuffled sentence comes from the passage's right text",
          ex["challenge"]["sentence"] in ex["text"], True)

    ex = svc.spot_day(today)["sets"][3]          # antonyms: tap the words
    cur = svc.spot_day(today)
    cur["sets"] = cur["sets"][:4]
    svc._save_spot(cur)
    r = await find_mistakes(svc, today)
    check("antonyms: the right passage is shown, with the clues",
          (r["shown"] == ex["text"].split(), r["challenge"]["clues"]), (True, ["mended", "hated"]))
    marks = [t["i"] for t in ex["challenge"]["targets"]]
    r = await svc.spot_check(marks, today.isoformat(), 3, "challenge")
    check("…tapping both words finishes it", (r["done"], r["challenge"]["answers"][0]["answer"]),
          (True, "broken"))

    svc2, _, ctx2, _ = hw_service("chal-only", [], task=task, every_days=2, min_words=0,
                                  challenge=HandwritingChallengeConfig(
                                      enabled=True, areas=2, kinds=["compounds", "pronouns"]))
    ctx2.db.set_kv("extra:atom:topics:luke", json.dumps({"at": "x", "topics": TOPICS}))
    await svc2.ensure_spot(today)
    ex = svc2.spot_day(today)["sets"][0]
    check("compound words' turn → the old step, unchanged",
          ("challenge" in ex, sorted(c["word"] for c in ex["compounds"])),
          (False, ["seaweed", "starfish"]))
    r = await find_mistakes(svc2, today)
    check("…the stage is still 'compounds'", r["stage"], "compounds")
    await svc2.spot_new()
    check("…and pronouns the time after", svc2._kind_of(svc2.spot_day(today)["sets"][-1]), "pronouns")

    svc3, _, _, _ = hw_service("chal-off", [], task=task, every_days=2, min_words=0)
    await svc3.ensure_spot(today)
    check("challenge off (the default) → compound words, as before",
          "challenge" in svc3.spot_day(today)["sets"][0], False)


# ── 3. the neatness bar ──────────────────────────────────────────────────────
def reading(d):
    return {"handwritten": True, "lines": 6, "notes": "",
            "date": {"text": d.strftime("%d/%m/%Y"), "day": d.day, "month": d.month,
                     "year": d.year, "weekday": None, "line": 1},
            "body": "I went to the park with my dad and we played football then we had "
                    "chips for tea and it was fun and sunny"}


def marks(lines=2, size=2, spacing=2, formation=2, tidiness=2):
    return {"lines": lines, "size": size, "spacing": spacing, "formation": formation,
            "tidiness": tidiness, "notes": ""}


def test_quality():
    print("-- neatness: five things, 0-4 each, and a bar ------------------------")
    from datetime import date
    g = hw.grade_of([marks(), marks(lines=1, tidiness=3)])
    check("the score is the mean of the reads, out of 20, held as 0-1", g["score"], 0.5)
    check("…each criterion averaged", (g["criteria"]["lines"], g["criteria"]["tidiness"]), (1.5, 2.5))
    check("…the weakest named, with the same tip every time",
          (g["weakest"], g["tip"]), ("lines", hw.TIPS["lines"]))
    check("a read with a mark missing or out of range is left out",
          hw.grade_of([marks(), {"lines": 9, "size": 2}, "x"])["used"], 1)
    check("no usable read → no grade", hw.grade_of([{"lines": "?"}]), None)
    check("said the way he's told it", (hw.out_of_20(0.5), hw.out_of_20(0.475)),
          ("10 out of 20", "9.5 out of 20"))

    day = date(2026, 11, 28)
    on = HandwritingConfig(min_words=0, quality=HandwritingQualityConfig(enabled=True, minimum=0.5))
    low = hw.grade_of([marks(lines=1, size=1), marks(lines=1, size=2)])      # 8.5/20
    a = hw.assess(reading(day), day, on, grade=low)
    check("under the bar → the page doesn't count", a.status, hw.UNTIDY)
    check("…he's told his score, the bar, and the one thing to work on",
          ("8.5 out of 20" in a.problem, "10 out of 20" in a.problem,
           hw.TIPS["lines"] in a.problem, "again" in a.problem), (True, True, True, True))
    check("…a parent sees all five", "straight lines 1/4" in a.detail and "tidiness 2/4" in a.detail)
    a = hw.assess(reading(day), day, on, grade=g)
    check("on the bar → counts, with the neatness noted",
          (a.status, a.detail.startswith("neatness 10 out of 20")), (hw.ACCEPTED, True))
    wrong = reading(day)
    wrong["date"]["day"] = 27
    check("a wrong date is said first — the quick fix before 'write it all again'",
          hw.assess(wrong, day, on, grade=low).status, hw.DATE_WRONG)
    info = on.model_copy(update={"quality": HandwritingQualityConfig(enabled=True, decides=False)})
    check("decides off → graded, shown, and it counts",
          hw.assess(reading(day), day, info, grade=low).status, hw.ACCEPTED)
    check("no grade (the call failed) → never held against him",
          hw.assess(reading(day), day, on, grade=None).status, hw.ACCEPTED)
    check("quality off (the default) → as before",
          (hw.assess(reading(day), day, HandwritingConfig(min_words=0), grade=low).status,
           hw.assess(reading(day), day, HandwritingConfig(min_words=0), grade=low).detail),
          (hw.ACCEPTED, ""))


class Reader:
    def __init__(self, svc):
        self.svc = svc

    def model(self):
        return "fake"

    def available(self):
        return True, ""

    async def read(self, jpeg):
        return reading(self.svc.today()), "llm:1"


class Grader:
    def __init__(self):
        self.next, self.calls = [marks(), marks()], []

    async def grade(self, jpeg, reads=2):
        self.calls.append(reads)
        return self.next


def scan_pdf(text="page") -> bytes:
    import fitz
    doc = fitz.open()
    doc.new_page(width=595, height=842).insert_text((72, 72), text, fontsize=24)
    out = doc.tobytes()
    doc.close()
    return out


async def test_quality_service():
    print("-- neatness: on a scanned page -------------------------------------")
    svc, inbox, ctx, audits = hw_service(
        "neat", [], min_words=0, quality=HandwritingQualityConfig(enabled=True, minimum=0.5))
    svc.reader, svc.grader = Reader(svc), Grader()
    svc.ctx.db.set_kv(hw._WATCHING_KEY, svc.inbox().describe())
    svc.grader.next = [marks(lines=1, size=1), marks(lines=1, size=1)]          # 8/20
    (inbox / "a.pdf").write_bytes(scan_pdf("a"))
    (pid,) = await svc.poll()
    p = ctx.db.handwriting_page(pid)
    check("a scruffy page: read, graded twice, and it doesn't count",
          (p["status"], p["quality"], svc.grader.calls), (hw.UNTIDY, 0.4, [2]))
    check("…the readings kept with it", (len(p["grading"]["reads"]), p["grading"]["weakest"]),
          (2, "lines"))
    check("…the gate stays shut and says why",
          (ctx.bus.get("handwriting.luke.up_to_date").value,
           "isn't neat enough" in ctx.bus.get("handwriting.luke.page_problem").value), (False, True))
    v = svc.today_view()
    check("…his strip has the bar and how the page did",
          (v["neatness"]["need"], v["neatness"]["last"]["score"], v["neatness"]["last"]["counted"],
           v["neatness"]["last"]["tip"]), (0.5, 0.4, False, hw.TIPS["lines"]))
    svc.grader.next = [marks(lines=3), marks(lines=3, tidiness=3)]              # 11.5/20
    (inbox / "b.pdf").write_bytes(scan_pdf("b"))
    (pid2,) = await svc.poll()
    p2 = ctx.db.handwriting_page(pid2)
    check("a neater one counts", (p2["status"], p2["quality"]), (hw.ACCEPTED, 0.575))
    check("…the gate opens, and the neatness is a signal",
          (ctx.bus.get("handwriting.luke.up_to_date").value,
           ctx.bus.get("handwriting.luke.neatness_today").value), (True, 0.575))
    check("…and a parent sees the trend", [h["score"] for h in svc.quality_info()["history"]],
          [0.4, 0.575])
    await svc.decide(pid, True, "user:cliff")
    check("a parent's 'Count it' on the scruffy one wins",
          ctx.db.handwriting_page(pid)["status"], hw.ACCEPTED)

    svc.cfg.quality.minimum = 0.6
    changed = await svc.redecide_today()
    check("the bar raised, then a restart: today's Warden-made verdict is re-made from "
          "the stored grade — the parent's isn't",
          (changed, ctx.db.handwriting_page(pid2)["status"], ctx.db.handwriting_page(pid)["status"]),
          ([pid2], hw.UNTIDY, hw.ACCEPTED))
    svc.cfg.quality.minimum = 0.5
    svc.grader.next = []                                    # every grading call failed
    (inbox / "c.pdf").write_bytes(scan_pdf("c"))
    (pid3,) = await svc.poll()
    p3 = ctx.db.handwriting_page(pid3)
    check("a page Warden couldn't grade counts on its date, and says so to a parent",
          (p3["status"], p3["quality"], "neatness not judged" in p3["detail"]),
          (hw.ACCEPTED, None, True))


async def main():
    await test_mirror()
    test_challenge()
    await test_challenge_build()
    await test_challenge_service()
    test_quality()
    await test_quality_service()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    if FAIL:
        print("FAILED:", *FAIL, sep="\n  ")
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
