#!/usr/bin/env python3
"""Deterministic formatting around the cleanup model, and where the text goes.

Before the model (pre_llm), on the words as heard:

  - spoken punctuation: "comma", "question mark", "new line", "new paragraph"
    become the marks, only where they are clearly dictated as punctuation
    ("add a comma here" and "the trial period" keep their words)
  - self-corrections: "Friday no wait Monday", "Rahul sorry Priya not Rahul",
    "scratch that", "I mean": the corrected words go, nothing else does
  - emails, URLs, paths, flags: "john dot smith at gmail dot com",
    "tilde slash dot config", "dash dash verbose"
  - numbers: money, percent, units, times, dates, ordinals, decimals,
    versions, and counts from 10 up; one to nine stay words in prose
  - lists: "number one ... number two", "first ... second", "bullet point"

The model then sees text that is already formatted, and the gate checks its
answer against that text, so a model that cannot write "$25" for "twenty
five dollars" (the gate used to put the words back) no longer has to.

After the model (post_llm): the destination's last touches (a chat line has
no closing period, a shell command is lowercase), entity spellings put back
exactly, and the join into the text already in the field.

Destination styles: resolve_style() picks a family (chat, email, docs, code,
agent, default) from the app and its window title; each has a short guide
and two or three examples for the model. ~/.config/voxtype/styles.toml
overrides any of it (see docs/configuration.md).

Every function here is pure and fast: the whole pre-model pass is well under
a millisecond for a normal take.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

CONF = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "voxtype"

# ── Number words ─────────────────────────────────────────────────────────

ONES = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
    "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
}
TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90}
SCALES = {"hundred": 100, "thousand": 1000, "million": 1_000_000, "billion": 1_000_000_000}
ORD_ONES = {
    "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6, "seventh": 7, "eighth": 8,
    "ninth": 9, "tenth": 10, "eleventh": 11, "twelfth": 12, "thirteenth": 13, "fourteenth": 14,
    "fifteenth": 15, "sixteenth": 16, "seventeenth": 17, "eighteenth": 18, "nineteenth": 19,
}
ORD_TENS = {"twentieth": 20, "thirtieth": 30, "fortieth": 40, "fiftieth": 50, "sixtieth": 60,
            "seventieth": 70, "eightieth": 80, "ninetieth": 90}
DIGIT_WORDS = {**{k: v for k, v in ONES.items() if v < 10}, "oh": 0, "o": 0}

_NUM = "(?:" + "|".join(sorted(list(ONES) + list(TENS) + list(SCALES), key=len, reverse=True)) + ")"
_ORD = ("(?:(?:" + "|".join(TENS) + r")[\s-]+(?:" + "|".join(k for k, v in ORD_ONES.items() if v < 10) + ")|"
        + "|".join(sorted(list(ORD_ONES) + list(ORD_TENS), key=len, reverse=True)) + ")")
# A run of number words: "two thousand five hundred", "twenty-five", "a hundred".
_RUN = rf"(?:\b{_NUM}(?:(?:\s+|-)(?:and\s+)?{_NUM})*\b)"
_DIGITS = r"(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?(?![\d,])|\d+(?:\.\d+)?)"
_QTY = rf"(?:{_DIGITS}|{_RUN})"

MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september",
          "october", "november", "december"]
WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
# Months that are also ordinary words are capitalised only next to a day.
_PLAIN_MONTHS = [m for m in MONTHS if m not in ("march", "may")]


def parse_cardinal(words: list[str]) -> int | None:
    """'three hundred twenty five' -> 325; None when it is not one number."""
    toks = [w for w in words if w != "and"]
    if not toks:
        return None
    if toks[0] == "a" and len(toks) > 1 and toks[1] in SCALES:
        toks = ["one"] + toks[1:]
    total = current = 0
    seen = False
    for w in toks:
        if w in ONES:
            # "two fifty" and "twenty five six" are not one number.
            if current % 10 or 10 <= current % 100 < 20:
                return None
            current += ONES[w]
        elif w in TENS:
            if current % 100:
                return None
            current += TENS[w]
        elif w == "hundred":
            if current >= 100 or current % 100 == 0 and current:
                return None
            current = (current or 1) * 100
        elif w in SCALES:
            total += (current or 1) * SCALES[w]
            current = 0
        else:
            return None
        seen = True
    return total + current if seen else None


def _words(run: str) -> list[str]:
    return [w for w in re.split(r"[\s-]+", run.lower()) if w]


def run_value(run: str) -> int | None:
    if re.fullmatch(_DIGITS, run):
        return None
    return parse_cardinal(_words(run))


def qty(run: str) -> str | None:
    """Digits for a spoken or written quantity."""
    if re.fullmatch(_DIGITS, run):
        return run
    v = run_value(run)
    return None if v is None else group(v)


def group(v: int) -> str:
    # 2500 stays 2500 (it may be a year or a model); 25,000 gets its comma.
    return f"{v:,}" if v >= 10000 else str(v)


def ordinal_value(word: str) -> int | None:
    w = re.split(r"[\s-]+", word.lower())
    if len(w) == 2 and w[0] in TENS and w[1] in ORD_ONES:
        return TENS[w[0]] + ORD_ONES[w[1]]
    if len(w) == 1:
        return ORD_ONES.get(w[0]) or ORD_TENS.get(w[0])
    return None


def suffix(n: int) -> str:
    if 10 <= n % 100 <= 20:
        return f"{n}th"
    return f"{n}" + {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")


# ── Spoken punctuation ───────────────────────────────────────────────────

_PUNCT_WORDS = [
    ("new paragraph", "\n\n"), ("next paragraph", "\n\n"),
    ("new line", "\n"), ("newline", "\n"), ("next line", "\n"), ("line break", "\n"),
    ("question mark", "?"), ("exclamation mark", "!"), ("exclamation point", "!"),
    ("full stop", "."), ("period", "."), ("comma", ","), ("semicolon", ";"), ("colon", ":"),
]
_PUNCT_RE = re.compile(
    r"(?<![\w'])(" + "|".join(re.escape(w).replace(r"\ ", r"\s+") for w, _ in _PUNCT_WORDS) + r")(?![\w'])",
    re.I)
# Words before a punctuation word that make it a noun: "add a comma",
# "the trial period", "an extra new line".
_NOUN_BEFORE = frozenset(
    "a an the this that each every one no any another extra missing trailing leading of with without per "
    "his her my your our their its what which oxford serial double single first last same blank empty "
    "trial grace waiting cooling free probation notice billing rest time study lunch reporting "
    "sample warm-up warmup cool-down cooldown add insert put remove delete type use need needs a".split())
_NOUN_AFTER = frozenset(
    "separated delimited separator key button sign character characters symbol of for ends ended is was "
    "starts started when where after before at in on between instead".split())


def _prev_word(text: str, i: int) -> str:
    m = re.search(r"([\w'-]+)[^\w]*$", text[:i])
    return m.group(1).lower() if m else ""


def _next_word(text: str, j: int) -> str:
    m = re.match(r"[^\w]*([\w'-]+)", text[j:])
    return m.group(1).lower() if m else ""


def spoken_punctuation(text: str) -> str:
    hits = list(_PUNCT_RE.finditer(text))
    if not hits:
        return text
    # Two or more marks, or a line break, and the take is being dictated
    # with its punctuation; one lone "period" needs the end of the take.
    dictating = len(hits) >= 2 or any("\n" in _sym(m.group(1)) for m in hits)
    out = []
    last = 0
    for m in hits:
        word = re.sub(r"\s+", " ", m.group(1).lower())
        sym = _sym(word)
        before, after = _prev_word(text, m.start()), _next_word(text, m.end())
        if word == "colon" and after == "slash":
            continue
        if not before or before in _NOUN_BEFORE or after in _NOUN_AFTER:
            continue
        rest = text[m.end():].strip(" \t,.;:!?")
        if word in ("period", "full stop") and rest and not dictating:
            continue
        if sym not in ("\n", "\n\n") and not dictating and word not in ("comma", "question mark",
                                                                         "exclamation mark", "exclamation point"):
            if rest:
                continue
        # The recogniser's own marks around the spoken one go: "John, comma, how".
        head = re.sub(r"[\s,.;:!?]+$", "", text[last:m.start()])
        out.append(head)
        out.append(sym if sym in ("\n", "\n\n") else sym)
        last = m.end()
        tail = re.match(r"[\s,.;:!?]*", text[last:])
        last += tail.end() if tail else 0
        if sym not in ("\n", "\n\n") and last < len(text):
            out.append(" ")
    if not out:
        return text
    out.append(text[last:])
    s = "".join(out)
    s = re.sub(r"[ \t]+\n", "\n", s)
    s = re.sub(r"\n[ \t]+", "\n", s)
    # A sentence that the speaker ended starts with a capital.
    s = re.sub(r"(^|[.?!]\s+|\n)([a-z])", lambda x: x.group(1) + x.group(2).upper(), s)
    return s.strip(" ")


def _sym(word: str) -> str:
    word = re.sub(r"\s+", " ", word.lower())
    for w, s in _PUNCT_WORDS:
        if w == word:
            return s
    return ""


# ── Self-corrections ─────────────────────────────────────────────────────

# Strong markers take the words back on their own; weak ones ("sorry", "I
# mean") only when what follows lines up with what came before.
_STRONG = ["no wait", "wait no", "oh wait", "no no wait", "scratch that", "strike that", "or rather",
           "let me rephrase", "no actually", "actually no", "oh no i mean", "no i mean", "no sorry",
           "sorry no", "no make it", "no make that", "correction", "sorry i meant", "sorry i mean",
           "no i meant", "oh sorry i meant", "i meant to say", "i mean to say", "what i meant was"]
_WEAK = ["i mean", "sorry", "i meant"]
# "actually" is mostly emphasis ("can you actually check", "the build actually
# passed") and "make that" an ordinary verb ("make that work"): they correct
# only what is said again, a slot ("at 3, actually 4"), a restart ("send it to
# Rahul, actually send it to Priya") or the same kind of word ("Friday,
# actually Monday"), never a bare word in place of the last one.
_CAUTIOUS = ["actually", "make that"]
# "Tuesday, no, Wednesday", "Ping Sarah. Wait, ping Priya": a bare "no" or
# "wait" corrects only when set off by pauses on both sides and followed by
# a value, never after a question ("Is it green? No, it's red.").
_BARE = ["no", "wait"]
_SCRATCH = frozenset({"scratch that", "strike that", "let me rephrase"})
_MARK_RE = re.compile(
    r"(?<![\w'])(" + "|".join(re.escape(m).replace(r"\ ", r"[\s,]+") for m in
                              sorted(_STRONG + _WEAK + _CAUTIOUS + _BARE, key=len, reverse=True))
    + r")(?![\w'])[,.]?",
    re.I)
# Between the parts of one cue ("no wait, I meant", "actually, scratch that").
_CHAIN_GAP = re.compile(r"[\s,.;:—–-]*(?:(?:oh|uh|um|erm|ah)[\s,]+)?", re.I)
# A hesitation said just before a cue goes with it ("uh, no wait", "oh sorry").
_CUE_LEAD = re.compile(r"(?<![\w'])(?:oh|uh|um|erm|ah)[\s,]*$", re.I)
# "no, not Tuesday, Wednesday": the words after "not" repeat what is replaced.
_NOT_SAID = re.compile(r"[\s,]*not\s+([\w'’.:/@~-]+(?:\s+[\w'’.:/@~-]+){0,2}?)\s*,", re.I)
_SET_OFF_NOT = re.compile(r"[,;—–-]\s*$")
# After a bare "no": an answer or a phrase ("no, I think", "no problem").
_BARE_NO_AFTER = frozenset(
    "i i'm im we you they he she it it's its that that's this there there's really problem problems worries "
    "thanks thank way doubt idea need rush kidding seriously honestly one longer more matter please sir "
    "yes yeah okay ok wait not no or and nor but".split())
# After a bare "wait": a question or the verb ("wait, did you", "wait for it").
_BARE_WAIT_AFTER = frozenset(
    "for until till a an what what's how why who where when is are was were did do does can could will "
    "would should i i'm we you they he she it it's that this there up on and or but here hold really "
    "seriously sorry no not".split())


class _Cue:
    """One spoken take-back: its parts ("no wait", "i meant"), where it
    starts and ends in the text, and the words a "not ..." after it repeats."""

    def __init__(self, start: int, end: int, parts: list[str], not_said: str = ""):
        self.start, self.end, self.parts, self.not_said = start, end, parts, not_said

    @property
    def marker(self) -> str:
        return " ".join(self.parts) if self.parts else "not"

    @property
    def weak(self) -> bool:
        return bool(self.parts) and all(p in _WEAK for p in self.parts)

    @property
    def cautious(self) -> bool:
        return bool(self.parts) and all(p in _CAUTIOUS for p in self.parts)

    @property
    def scratch(self) -> bool:
        return any(p in _SCRATCH for p in self.parts)


def _set_off_before(text: str, s: int) -> bool:
    before = text[:s]
    return not re.search(r"\?\s*$", before) and bool(re.search(r"[,;:—–-]\s*$|[.!]\s*$", before)) \
        and _prev_word(text, s) not in ("yes", "no", "or", "and", "maybe")


def _bare_ok(text: str, s: int, e: int, nxt: str) -> bool:
    if not _set_off_before(text, s):
        return False
    if not text[s:e].endswith(",") and not re.match(r"[ \t]*,", text[e:]):
        return False
    word = re.sub(r"[\s,.]+", " ", text[s:e].lower()).strip()
    return nxt not in (_BARE_NO_AFTER if word == "no" else _BARE_WAIT_AFTER)


def _cues(text: str) -> list[_Cue]:
    """Every take-back in the text, a run of cues said together counted as one."""
    found: list[_Cue] = []
    pos = 0
    text = text or ""
    for m in _MARK_RE.finditer(text):
        if m.start() < pos:
            continue
        spans = [(_marker(m), m.start(), m.end())]
        end = m.end()
        while True:
            g = _CHAIN_GAP.match(text, end)
            n = _MARK_RE.match(text, g.end()) if g else None
            if not n or n.start() == n.end():
                break
            spans.append((_marker(n), n.start(), n.end()))
            end = n.end()
        # A bare "no" or "wait" opening a run counts only when set off ("I said no, no").
        while spans and spans[0][0] in _BARE and not _set_off_before(text, spans[0][1]):
            spans.pop(0)
        if not spans:
            continue
        not_said = ""
        ns = _NOT_SAID.match(text, end)
        if ns:
            not_said, end = ns.group(1), ns.end()
        # A bare "no" or "wait" at the end of a run that is not set off as one goes.
        while not not_said and spans and spans[-1][0] in _BARE \
                and not _bare_ok(text, spans[-1][1], spans[-1][2], _next_word(text, spans[-1][2])):
            spans.pop()
            end = spans[-1][2] if spans else m.start()
        if not spans and not not_said:
            continue
        start = spans[0][1] if spans else m.start()
        lead = _CUE_LEAD.search(text[:start])
        if lead:
            start = lead.start()
        found.append(_Cue(start, end, [p for p, _s, _e in spans], not_said))
        pos = end
    # "the demo is on Tuesday, not Tuesday, Wednesday": set off, said again.
    for m in _NOT_SAID.finditer(text):
        s = m.start() + len(m.group(0)) - len(m.group(0).lstrip(" ,"))
        if any(c.start <= s < c.end for c in found) or not _SET_OFF_NOT.search(text[:s]):
            continue
        found.append(_Cue(s, m.end(), [], m.group(1)))
    return sorted(found, key=lambda c: c.start)
# After "actually", these say the words are added, not corrected.
_ADDING = frozenset("too also and plus either even".split())
# "sorry" is an apology, not a correction, after these or before these.
_SORRY_BEFORE = frozenset("i'm im am so very really be feel felt was were is are say said not".split())
_SORRY_AFTER = frozenset("for about to that but i'm im if".split())
_RESTART_LEADS = ("make it ", "make that ", "call it ", "let's say ", "lets say ", "it's ", "its ", "it was ",
                  "it is ", "that's ", "that is ", "it should be ")
# "is actually", "I actually", "we're actually": the word is emphasis there.
_ACTUALLY_BEFORE = frozenset(
    "i we you they he she it is are was were am be been i'm we're you're they're he's she's it's that's "
    "there's what's can could would should will do does did don't didn't doesn't not never have has had "
    "i've we've just really so".split())
_FUNCTION = frozenset(
    "a an the to of in on at by for with from and or but so it is are was be this that these those "
    "i we you they he she my our your their its let's lets do does did can could should would will "
    "not no".split())
_PREPS = frozenset("at on to in by for with from until till before after around about into".split())
# "I mean it", "I meant to call", "I meant no harm": the verb, not a cue.
_MEAN_AFTER = frozenset("it that this what well no business every everything to".split())
# "there's no wait time", "with no wait": the noun, not a cue.
_NO_WAIT_BEFORE = frozenset(
    "there's theres there is was with without zero has have had a be been are were means little".split())
_NO_WAIT_AFTER = frozenset("time times list lists period periods required needed whatsoever involved".split())
# "wait no longer", "wait no more than five minutes".
_WAIT_NO_AFTER = frozenset("longer more further".split())
# "scratch that off the list", "strike that from the record".
_SCRATCH_AFTER = frozenset("off out from itch into onto with".split())
_SCRATCH_LITERAL = re.compile(r"\b(?:not|never|cannot|dont|\w+n['’]t|say|said|saying|spell|write|type)\s+$", re.I)
_DETERMINERS = frozenset("the a an my our your their his her its this that these those".split())
# Said before a slot again, they stand for what it names ("the one from Sneha",
# "just to Priya").
_LEAD_IN = frozenset("one ones just only".split())


def _toks(s: str) -> list[tuple[str, int, int]]:
    return [(m.group(0), m.start(), m.end()) for m in re.finditer(r"[\w'’@./:~-]+", s)]


def _key(w: str) -> str:
    return re.sub(r"[^\w'@./:~-]", "", w.lower()).strip(".,").replace("’", "'")


def _kind(w: str) -> str:
    k = _key(w)
    if re.fullmatch(r"\d+(?:[.:]\d+)?(?:st|nd|rd|th|%)?|\$\d+", k) or k in ONES or k in TENS or k in DIGIT_WORDS \
            or ordinal_value(k) is not None:
        return "num"
    if k in WEEKDAYS:
        return "day"
    if k in MONTHS:
        return "month"
    return ""


def backtrack(text: str) -> str:
    """Resolve self-corrections; text without one comes back unchanged."""
    for _ in range(4):
        new = _backtrack_once(text)
        if new == text:
            return text
        text = new
    return text


def _sentence_start(s: str, end: int) -> int:
    m = None
    for m in re.finditer(r"[.!?]+(?=\s|$)\s*|\n", s[:end]):
        pass
    return m.end() if m else 0


def _marker(m: re.Match) -> str:
    return re.sub(r"[\s,.]+", " ", m.group(1).lower()).strip()


def _cue_ok(text: str, cue: _Cue) -> bool:
    """The cue is the speaker taking words back, not the same words used
    for what they mean ("I mean it", "no wait time")."""
    first, last = (cue.parts[0], cue.parts[-1]) if cue.parts else ("", "")
    prev, nxt = _prev_word(text, cue.start), _next_word(text, cue.end)
    if cue.not_said:
        said = [_key(t[0]) for t in _toks(cue.not_said)]
        before = [_key(t[0]) for t in _toks(_clause_before(text, cue.start))]
        if not any(before[i:i + len(said)] == said for i in range(len(before) - len(said) + 1)):
            return False
    if first == "sorry" and prev in _SORRY_BEFORE:
        return False
    if last == "sorry" and not cue.not_said and nxt in _SORRY_AFTER:
        return False
    if last.endswith(("i mean", "i meant")) and not cue.not_said and nxt in _MEAN_AFTER:
        # "send it to Rahul, I meant to Priya": "to" says the slot again.
        if nxt != "to" or not re.search(r"(?i)\bto\s+(?:[\w'-]+\s+){0,3}[\w'-]+[\s,.;]*$",
                                         _clause_before(text, cue.start)):
            return False
    if first == "no wait" and prev in _NO_WAIT_BEFORE:
        return False
    if last == "no wait" and nxt in _NO_WAIT_AFTER:
        return False
    if last == "wait no" and nxt in _WAIT_NO_AFTER:
        return False
    if last in ("scratch that", "strike that") and (nxt in _SCRATCH_AFTER
                                                     or _SCRATCH_LITERAL.search(text[:cue.start])):
        return False
    if first == "actually" and prev in _ACTUALLY_BEFORE \
            and not re.search(r"\d\s*(?:am|pm)[\s,.]*$", text[:cue.start], re.I):
        return False
    # "the tax correction applies": only "..., correction, ..." takes words back.
    if first == "correction" and not (re.search(r"[,.;:—-]\s*$", text[:cue.start])
                                      or re.match(r"(?i)\s*correction\s*[,.]", text[cue.start:])
                                      or prev in ("no", "sorry", "oh")):
        return False
    return True


def _clause_before(text: str, end: int) -> str:
    return text[_sentence_start(text, end):end]


def _clause_start(text: str, at: int) -> int | None:
    """Where the clause a cue at `at` corrects starts: its sentence, or the
    sentence before when the cue opens one ("at 4. No, actually, at 3")."""
    start = _sentence_start(text, at)
    if not text[start:at].strip(" ,.;"):
        if start == 0:
            return None
        start = _sentence_start(text, len(text[:start].rstrip(" .!?\n")))
    return start if text[start:at].strip(" ,.;") else None


def correction_cues(text: str) -> list[tuple[int, int, int, int, str]]:
    """Each cue that takes words back: (cue start, cue end, start of the
    clause it corrects, end of what replaces it, marker). Only cues with
    words on both sides; "I mean it" and "no wait time" are not cues."""
    cues = []
    for cue in _cues(text or ""):
        if not _cue_ok(text, cue):
            continue
        start = _clause_start(text, cue.start)
        if start is None:
            continue
        nxt = re.search(r"[.!?](?=\s|$)|\n", text[cue.end:])
        end = cue.end + (nxt.start() if nxt else len(text) - cue.end)
        if not text[cue.end:end].strip(" ,.;"):
            continue
        if cue.cautious and not _cautious_cue(text, cue, end):
            continue
        cues.append((cue.start, cue.end, start, end, cue.marker))
    return cues


def _cautious_cue(text: str, cue: _Cue, end: int) -> bool:
    """"Actually" or "make that" taking words back, not used as words ("the
    build actually passed", "make that work"): set off by a pause, or followed
    by a value said again ("make that six", "actually it's Milo")."""
    if re.search(r"[,.;:—-]\s*$", text[:cue.start]) or text[:cue.end].endswith((",", ".")):
        return True
    right = text[cue.end:end].strip(" ,").lower()
    rt = _toks(right)
    return bool(rt) and (bool(_kind(rt[0][0])) or right.startswith(_RESTART_LEADS))


def pending_correction(text: str) -> bool:
    """A self-correction is still in the text: the rules could not tell what
    it replaces, so a model has to."""
    return bool(correction_cues(text))


def _backtrack_once(text: str) -> str:
    for cue in _cues(text):
        if not _cue_ok(text, cue):
            continue
        right_full = text[cue.end:]
        start = _clause_start(text, cue.start)
        if start is None:
            continue
        left = text[start:cue.start].rstrip(" ,.;")
        nxt = re.search(r"[.!?](?=\s|$)|\n", right_full)
        right = right_full[:nxt.start()] if nxt else right_full
        r_tail = right_full[len(right):]
        right = right.strip(" ,")
        if cue.weak:
            marker = cue.parts[-1]
        elif cue.cautious:
            marker = "actually"
        else:
            marker = cue.marker
        if cue.scratch:
            # "set the timeout to 30 seconds, scratch that, 60 seconds": a value
            # or a restart after it replaces only what it says again.
            resolved = _resolve(left, right, False, marker, allow_head=False) if right else None
            if resolved is None:
                keep = text[:start].rstrip()
                rest = right_full.lstrip(" ,!?:;").rstrip(" ,")
                if rest:
                    rest = rest[0].upper() + rest[1:] if not keep or keep.endswith((".", "!", "?")) else rest
                    return (keep + " " + rest).strip() if keep else rest
                return keep
            if not text[:start].strip() or text[:start].rstrip().endswith((".", "!", "?")):
                resolved = resolved[:1].upper() + resolved[1:]
        else:
            if not right:
                continue
            resolved = _resolve(left, right, cue.weak, marker)
            if cue.not_said:
                resolved = _replace_said(left, right, cue.not_said, resolved)
            if resolved is None:
                continue
        if text[start:start + 1].isupper() and resolved[:1].islower():
            resolved = resolved[0].upper() + resolved[1:]
        return text[:start] + resolved + r_tail
    return text


def _replace_said(left: str, right: str, said: str, resolved: str | None) -> str | None:
    """"..., no, not Tuesday, Wednesday": the words after "not" name what goes."""
    lt = _toks(left)
    lk, sk = [_key(t[0]) for t in lt], [_key(t[0]) for t in _toks(said)]
    at = next((i for i in range(len(lk) - len(sk), -1, -1) if lk[i:i + len(sk)] == sk), None)
    if at is None:
        return None
    if resolved is not None and len(re.findall(r"(?i)(?<![\w'])" + re.escape(said) + r"(?![\w'])", resolved)) \
            < len(re.findall(r"(?i)(?<![\w'])" + re.escape(said) + r"(?![\w'])", left)):
        return resolved
    if len(_toks(right)) > len(sk) + 2:
        return None
    return left[:lt[at][1]] + right + left[lt[at + len(sk) - 1][2]:]


def _resolve(left: str, right: str, weak: bool, marker: str, allow_head: bool = True) -> str | None:
    lt, rt = _toks(left), _toks(right)
    if not lt or not rt:
        return None
    lk = [_key(t[0]) for t in lt]
    rk = [_key(t[0]) for t in rt]
    cautious = marker in _CAUTIOUS
    if cautious and (any(k in _ADDING for k in rk) or "as well" in " ".join(rk) or len(rk) > 8):
        return None
    # "Rahul sorry Priya not Rahul": the right word replaces the wrong one.
    if not cautious and "not" in rk[1:4] and len(rk) - rk.index("not") - 1 <= 3:
        n = rk.index("not")
        new, old = rk[:n], rk[n + 1:]
        if new and old:
            for p in range(len(lk) - len(old), -1, -1):
                if lk[p:p + len(old)] == old:
                    return (left[:lt[p][1]] + right[:rt[n - 1][2]] + left[lt[p + len(old) - 1][2]:]).rstrip()
            return None
    # "no, make it ten seconds": the lead-in is the speaker's, not text.
    rl = right.lower()
    restated = False
    for lead in _RESTART_LEADS:
        if rl.startswith(lead) and len(rt) > len(lead.split()):
            cut = len(lead.split())
            right = right[rt[cut][1]:]
            rt, rk = _toks(right), rk[cut:]
            restated = True
            break
    # A slot said again: "a meeting at 4 ... let's do it at 3:30" keeps the
    # meeting and changes the time.
    for j in range(1, min(len(rk), 5)):
        if rk[j] not in _PREPS:
            continue
        tail = rk[j + 1:]
        if not tail or len(tail) > 4:
            break
        # The words before the slot go, so they must be the speaker's lead-in
        # ("let's do it at 3:30"), not a new name ("ping Priya about it").
        if any(k not in _FUNCTION and k not in _LEAD_IN and k not in lk for k in rk[:j]):
            break
        for q in range(len(lk) - 1, max(-1, len(lk) - 6), -1):
            if lk[q] == rk[j] and 0 < len(lk) - q - 1 <= 4 and _kind(lt[q + 1][0]) == _kind(rt[j + 1][0]):
                return left[:lt[q][1]] + right[rt[j][1]:]
        break
    # A labelled value said again: "line 88 of main.py, no wait, line 98" changes
    # the number after "line" and keeps the rest.
    if len(rk) == 2 and _kind(rt[1][0]) == "num" and rk[0] not in _FUNCTION:
        for p in range(len(lk) - 2, -1, -1):
            if lk[p] == rk[0] and _kind(lt[p + 1][0]) == "num":
                return left[:lt[p][1]] + right + left[lt[p + 1][2]:]
    # A restart: the right side opens with words the left side has.
    for n in (3, 2, 1):
        if len(rk) < n:
            continue
        for p in range(len(lk) - n, -1, -1):
            if lk[p:p + n] != rk[:n]:
                continue
            if n == 1:
                # One shared word restarts only a clause start, a preposition
                # or article slot ("at 4 ... at 3:30", "a 404 ... a 403"), or
                # the word just said ("plan A ... plan B", "gate 12 ... gate 21").
                near = rk[0] not in _FUNCTION and len(lk) - p <= 2
                if not (p == 0 or rk[0] in _PREPS or rk[0] in ("the", "a", "an") or near):
                    continue
                if rk[0] in _FUNCTION and rk[0] not in _PREPS and rk[0] not in ("the", "a", "an") and p != 0:
                    continue
            if len(lk) - p > 9:
                continue
            # A spoken path is one thing: "slash var slash log ... slash tmp"
            # replaces the whole path.
            while n == 1 and rk[0] == "slash" and p >= 2 and lk[p - 2] == "slash":
                p -= 2
            return left[:lt[p][1]] + right
    # "Redis for the queue, sorry, NATS for the queue": the words said again
    # at the end anchor what the new head words replace.
    for n in range(min(len(rk) - 1, 6), 1, -1):
        tail, h = rk[-n:], len(rk) - n
        if h > 3 or all(k in _FUNCTION for k in tail) or any(k in _FUNCTION for k in rk[:h]):
            continue
        for s in range(len(lk) - n, h - 1, -1):
            if lk[s:s + n] == tail and not any(k in _FUNCTION for k in lk[s - h:s]):
                return left[:lt[s - h][1]] + right + left[lt[s + n - 1][2]:]
    # The same kind of thing again: a number, a weekday, a month.
    kind = _kind(rt[0][0])
    if kind:
        for p in range(len(lk) - 1, max(-1, len(lk) - 6), -1):
            if _kind(lt[p][0]) == kind:
                q = p
                while q > 0 and _kind(lt[q - 1][0]) == kind:
                    q -= 1
                # "3 open bugs, actually 4": only the number changes; "2 kilos
                # of rice, actually 3 kilos": the words said again too.
                n_kind = 0
                while n_kind < len(rt) and _kind(rt[n_kind][0]) == kind:
                    n_kind += 1
                again = rk[n_kind:]
                if p < len(lk) - 1 and lk[p + 1:p + 1 + len(again)] == again:
                    end = lt[p + len(again)][2]
                    return left[:lt[q][1]] + right + left[end:]
                return left[:lt[q][1]] + right
    # "postgres I mean sqlite for the cache": the right side's head words
    # replace as many words at the end of the left side.
    if not allow_head:
        return None
    head = 0
    while head < len(rk) and rk[head] not in _FUNCTION:
        head += 1
    # "Max, actually it's Milo", "green, actually make it blue": the lead-in
    # says the value again, so even a cautious cue replaces the last words.
    if cautious and not (restated and head == len(rk) <= 2):
        return None
    # A number never stands in for words that are not one ("main dot py, no wait, line 98").
    if any(_kind(t[0]) == "num" for t in rt[:head]) and not any(_kind(t[0]) == "num" for t in lt[-head:]):
        return None
    if 1 <= head <= 3 and len(lk) >= head and all(k not in _FUNCTION for k in lk[-head:]):
        if weak and len(rk) > head and marker != "sorry" and head > 2:
            return None
        if head == len(rk) and not restated and _other_candidate(lk, len(lk) - head):
            return None
        return left[:lt[len(lk) - head][1]] + right
    return None


def _other_candidate(lk: list[str], at: int) -> bool:
    """A bare replacement could mean another word: in "use Redis for the
    queue, I mean NATS" it is Redis or the queue. The words before the last
    one, back over a determiner and a preposition, hold another noun."""
    i = at - 1
    # "the design team, I meant marketing": the team, or the design?
    if i >= 1 and lk[i] not in _FUNCTION and (lk[i - 1] in _DETERMINERS or lk[i - 1] in _PREPS):
        return True
    while i >= 0 and lk[i] in _DETERMINERS:
        i -= 1
    if i < 0 or lk[i] not in _PREPS:
        return False
    i -= 1
    while i >= 0 and lk[i] in _DETERMINERS:
        i -= 1
    return i > 0 and lk[i] not in _FUNCTION and lk[i] not in _PREPS


# ── Emails, URLs, paths, flags ───────────────────────────────────────────

TLDS = frozenset(
    "com org net io in dev co ai app edu gov me uk de fr jp us ca au sh xyz tech info biz cloud page "
    "site gg tv so to ly fm is it nl se ch es br ru cn kr".split())
EXTS = frozenset(
    "py js ts tsx jsx mjs cjs json toml yaml yml md txt sh bash zsh fish lua rs go rb java kt swift c h cpp "
    "hpp cs php html htm css scss sass vue svelte astro sql env conf cfg ini lock log csv xml svg png jpg "
    "jpeg gif webp pdf qml nix service desktop patch diff zip gz tar".split())
_SYMS = {"dot": ".", "slash": "/", "underscore": "_", "dash": "-", "hyphen": "-", "tilde": "~",
         "backslash": "\\", "at": "@"}
_PATH_LEADS = frozenset("in into to at from under inside onto on of by with".split())
_ROOT_DIRS = frozenset("tmp etc var usr opt home dev proc srv mnt run boot root bin lib".split())


def entities(text: str) -> str:
    """Spoken emails, URLs, paths and flags, written as they are typed."""
    if not re.search(r"(?i)\b(?:dot|slash|underscore|tilde|backslash|dash|hyphen|colon)\b", text):
        return text
    text = re.sub(r"(?i)\b(https?)\s+colon\s+slash\s+slash\s+", lambda m: m.group(1).lower() + "://", text)
    words = text.split(" ")
    toks = []
    for w in words:
        lead, core, trail = _bare(w)
        k = core.lower()
        if k in _SYMS and not lead and not trail:
            toks.append(("s", _SYMS[k], w))
        else:
            toks.append(("w", core, w, lead, trail))
    out: list[str] = []
    i = 0
    while i < len(toks):
        hit = _entity_at(toks, i, out)
        if hit:
            i, piece = hit
            out.append(piece)
        else:
            out.append(toks[i][2])
            i += 1
    return _flags(" ".join(out))


def _bare(w: str) -> tuple[str, str, str]:
    m = re.match(r"^([\"'(\[]*)(.*?)([.,;:!?\"')\]]*)$", w)
    return (m.group(1), m.group(2), m.group(3)) if m else ("", w, "")


def _entity_at(toks: list, i: int, out: list[str]) -> tuple[int, str] | None:
    """The longest entity that starts at toks[i]: (next index, its text)."""
    pieces: list[tuple[str, str]] = []
    j = i
    lead = ""
    # "put the logs in slash tmp": the path starts at the slash, not at "in".
    if toks[j][0] == "w" and toks[j][1].lower() in _PATH_LEADS and j + 1 < len(toks) \
            and toks[j + 1][0] == "s" and toks[j + 1][1] in ("/", "~"):
        return None
    if toks[j][0] == "s":
        if toks[j][1] not in ("~", "/"):
            return None
        pieces.append(("s", toks[j][1]))
        j += 1
    trail = ""
    while j < len(toks):
        t = toks[j]
        if t[0] == "w":
            if pieces and pieces[-1][0] == "w":
                break
            if t[3] and (pieces or t[3] not in ('"', "(")):
                break
            if not pieces:
                lead = t[3]
            pieces.append(("w", t[1]))
            j += 1
            if t[4]:
                trail = t[4]
                break
        else:
            if pieces and pieces[-1][0] == "s" and (pieces[-1][1], t[1]) not in (("/", "."), ("~", "/")):
                break
            if t[1] == "~" and pieces:
                break
            pieces.append(("s", t[1]))
            j += 1
    # Shrink from the end until the pieces read as one thing.
    while pieces:
        while pieces and pieces[-1][0] == "s":
            pieces.pop()
            j -= 1
            trail = ""
        words = [p for k, p in pieces if k == "w"]
        # "slash tmp": a top-level directory alone is a path too.
        if len(pieces) == 2 and pieces[0] == ("s", "/") and words[0].lower() in _ROOT_DIRS:
            return j, lead + "/" + words[0].lower() + trail
        if len(pieces) < 3 or len(words) < 1:
            return None
        kind, text = _classify(pieces, not out or out[-1].endswith((".", "!", "?")))
        if kind:
            return j, lead + text + trail
        pieces.pop()
        j -= 1
        trail = ""
    return None


def _classify(pieces: list[tuple[str, str]], sentence_start: bool) -> tuple[str, str]:
    syms = [p for k, p in pieces if k == "s"]
    raw = "".join(p for _, p in pieces)
    low = raw.lower()
    tld = "|".join(sorted(TLDS, key=len, reverse=True))
    ext = "|".join(sorted(EXTS, key=len, reverse=True))
    if re.fullmatch(rf"[a-z0-9][a-z0-9._-]*@[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:{tld})", low):
        local = low.split("@")[0]
        # "the docs are at shuush dot in": a verb before "at" is not an address.
        if local in _FUNCTION or local in _NOT_LOCAL:
            return "", ""
        return "email", low
    if "@" in syms:
        return "", ""
    if re.fullmatch(rf"(?:https?://)?(?:www\.)?[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:{tld})(?:/[\w.~-]*)*", low) \
            or low.startswith(("http://", "https://")) and "." in low:
        return "url", low
    if "/" in syms or "~" in syms or "_" in syms or "\\" in syms or re.search(rf"\.(?:{ext})$", low):
        if "-" in syms and not ({"/", ".", "_"} & set(syms)):
            return "", ""
        # A dot inside a path is a file's extension or a dotfile ("dot config").
        for m in re.finditer(r"\.", raw):
            k = m.start()
            prev = raw[k - 1] if k else "/"
            after = re.match(r"[\w-]+", raw[k + 1:])
            seg_end = after and (k + 1 + after.end() == len(raw) or raw[k + 1 + after.end()] in "/.")
            if not (prev in "/~" or (after and seg_end and after.group(0).lower() in EXTS)):
                return "", ""
        text = raw
        first = pieces[0][1] if pieces[0][0] == "w" else ""
        if first and re.fullmatch(r"[A-Z][a-z]+", first) and sentence_start:
            text = first.lower() + raw[len(first):]
        if syms and set(syms) == {"_"} and re.fullmatch(r"[A-Z0-9]{2,}", first or ""):
            text = text.upper()
        if re.fullmatch(r"[\w.-]+", text) and "_" in syms and not re.search(r"[A-Z]", first or "x"):
            text = text.lower()
        return "path", text.replace("~/.", "~/.")
    return "", ""


_NOT_LOCAL = frozenset(
    "are is was were be been am look looking looked meet meeting arrive arrived stay staying stayed available "
    "live lives living located based work works working hosted host up down here there now everything "
    "anything something nothing this site page docs available online".split())
_FLAG_NOT_AFTER = frozenset("a an the one em en this that".split())


def _flags(s: str) -> str:
    """"dash dash verbose" -> --verbose; "up dash d" -> up -d; "ls dash la" -> ls -la."""
    s = re.sub(r"(?i)(?<![\w-])(?:dash|hyphen)\s+(?:dash|hyphen)\s+([a-z][\w-]*)", r"--\1", s)

    def short(m):
        if m.group(1).lower() in _FLAG_NOT_AFTER or m.group(3).lower() in ("of", "and", "or", "to"):
            return m.group(0)
        return f"{m.group(1)} -{m.group(3)}"
    return re.sub(r"(?i)\b([a-z0-9][\w-]*) (dash|hyphen)\s+([a-z]{1,3})(?![\w'])", short, s)


# ── Numbers ──────────────────────────────────────────────────────────────

_CURRENCY = [(r"dollars?|bucks|usd", "$"), (r"rupees?|rs|inr", "₹"), (r"euros?", "€")]
_UNITS = {
    "megabytes": "MB", "megabyte": "MB", "gigabytes": "GB", "gigabyte": "GB", "kilobytes": "KB",
    "kilobyte": "KB", "terabytes": "TB", "terabyte": "TB", "milliseconds": "ms", "millisecond": "ms",
    "megabits": "Mb", "gigahertz": "GHz", "megahertz": "MHz",
}
_PLAIN_UNITS = ("seconds?|minutes?|hours?|days?|weeks?|months?|years?|mins?|secs?|hrs?|"
                "kilometers?|kilometres?|km|meters?|metres?|miles?|kg|kilograms?|grams?|pounds?|"
                "cores?|threads?|gb|mb|kb|tb|ms|fps|px|pixels?|rem|percent|lines?|tokens?|words?|"
                "requests?|users?|times|x|k|points?|people|items?|steps?|commits?|files?|tests?|calls?")
_VERSIONED = ("version|v|opus|sonnet|haiku|fable|gpt|gemini|claude|llama|qwen|python|node|ios|android|"
              "ubuntu|fedora|macos|windows|java|php|ruby|rust|kotlin|swift|react|vue|angular|next|nextjs|"
              "svelte|tailwind|bun|deno|postgres|postgresql|mysql|debian|hyprland|kde|gnome|gtk|qt|es")
_TIME_PREP = "at|by|until|till|around|from|before|after|to|between"
_MINUTES = r"(?:oh\s+(?:one|two|three|four|five|six|seven|eight|nine)|ten|eleven|twelve|thirteen|fourteen|" \
           r"fifteen|sixteen|seventeen|eighteen|nineteen|(?:twenty|thirty|forty|fifty)(?:[\s-]+(?:one|two|" \
           r"three|four|five|six|seven|eight|nine))?)"
_HOUR = r"(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|\d{1,2})"
_AMPM = r"(?:a\.?\s?m\.?|p\.?\s?m\.?)(?![\w])"


def _minutes(w: str) -> str:
    ws = _words(w)
    if ws[0] == "oh":
        return "0" + str(ONES[ws[1]])
    v = parse_cardinal(ws)
    return f"{v:02d}"


def _hour(w: str) -> str:
    return w if w.isdigit() else str(ONES[w.lower()])


def _ampm(s: str) -> str:
    return "AM" if s.lower().startswith("a") else "PM"


_NUMWORDS = frozenset(ONES) | frozenset(TENS) | frozenset(SCALES)
_BIGWORDS = frozenset(k for k, v in ONES.items() if v >= 10) | frozenset(TENS) | frozenset(SCALES)
_ORDWORDS = frozenset(ORD_ONES) | frozenset(ORD_TENS)
_UNITWORDS = frozenset(_UNITS) | frozenset(re.sub(r"[?()]", "", u).rstrip("s") for u in _PLAIN_UNITS.split("|")) \
    | frozenset(re.sub(r"[?()]", "", u) for u in _PLAIN_UNITS.split("|")) | {"seconds", "minutes", "hours", "times"}
_VERSIONWORDS = frozenset(_VERSIONED.split("|"))
_CODEWORDS = frozenset("room pr issue ticket port extension flight bus gate line build order pin code number".split())


def numbers(text: str) -> str:
    """Money, percent, units, times, dates, ordinals, versions and counts.
    Each step runs only when its words are in the take: a regular
    expression is compiled on first use in every process, and most takes
    have no numbers at all."""
    low = text.lower()
    ws = set(re.findall(r"[a-z']+", low))
    digit = any(c.isdigit() for c in text)
    num = digit or bool(ws & _NUMWORDS)
    months = ws & set(MONTHS)
    if not (num or months or ws & set(WEEKDAYS) or ws & _ORDWORDS):
        return text
    t = text
    if num and "point" in ws:
        # Decimals: "one point five" -> 1.5 (each digit after the point said alone).
        t = re.sub(rf"(?i)\b({_RUN}|\d+)\s+point\s+((?:(?:{'|'.join(DIGIT_WORDS)}|\d)(?:\s+|$))+)",
                   lambda m: _decimal(m), t)
    if num and ws & _VERSIONWORDS:
        # Versions: "Opus five five" -> 5.5, "Python three twelve" -> 3.12, "node twenty two" -> 22.
        t = re.sub(rf"(?i)\b({_VERSIONED})\s+(one|two|three|four|five|six|seven|eight|nine)\s+({_RUN})\b",
                   lambda m: _version(m), t)
        t = re.sub(rf"(?i)\b({_VERSIONED})\s+({_RUN})\b",
                   lambda m: f"{m.group(1)} {qty(m.group(2))}" if qty(m.group(2)) else m.group(0), t)
    if num and ws & {"am", "pm", "a", "p", "m", "o'clock", "oclock"}:
        # Times with am/pm: "five thirty pm" -> 5:30 PM, "nine am" -> 9 AM.
        t = re.sub(rf"(?i)\b({_HOUR})(?:\s+({_MINUTES}|o'?clock)|:(\d\d))?\s+({_AMPM})",
                   lambda m: _time(m), t)
    if num and ws & set(_TIME_PREP.split("|")):
        # "at five thirty" (a clock time after a time word), "at 3.30" -> 3:30.
        t = re.sub(rf"(?i)\b({_TIME_PREP})\s+({_HOUR})\s+({_MINUTES})\b(?!\s+(?:{_PLAIN_UNITS})\b)",
                   lambda m: f"{m.group(1)} {_hour(m.group(2))}:{_minutes(m.group(3))}"
                   if m.group(2).isdigit() or m.group(2).lower() in ONES else m.group(0), t)
        t = re.sub(rf"(?i)\b({_TIME_PREP})\s+(\d{{1,2}})\.([0-5]\d)\b(?!\.\d)", r"\1 \2:\3", t)
    if num and ws & {"o'clock", "oclock"}:
        t = re.sub(rf"(?i)\b({_HOUR})\s+o'?clock\b", lambda m: f"{_hour(m.group(1))} o'clock", t)
    if num and ws & {"dollar", "dollars", "bucks", "usd", "rupee", "rupees", "rs", "inr", "euro", "euros"}:
        # Money: "twenty five dollars" -> $25, "fifteen rupees" -> ₹15.
        for words, sym in _CURRENCY:
            t = re.sub(rf"(?i)(?<![\d,.])\b({_QTY})\s+(?:{words})\b(?:\s+and\s+({_RUN}|\d+)\s+cents?\b)?",
                       lambda m, sym=sym: _money(m, sym), t)
    if num and ws & {"half", "quarter"}:
        # "two and a half percent" -> 2.5 percent, "one and a quarter GB" -> 1.25 GB:
        # only before a percent or a measurement unit, so prose keeps its words.
        t = re.sub(rf"(?i)\b({_RUN}|\d+)\s+and\s+a\s+(half|quarter)\s+"
                   rf"(?=(?:percent|per\s+cent|{'|'.join(_UNITS)}|{_MEASURE})\b)",
                   lambda m: _and_a_fraction(m), t)
    if num and ws & {"percent", "per"}:
        # Percent.
        t = re.sub(rf"(?i)\b({_QTY})\s+(?:percent|per\s+cent)\b",
                   lambda m: f"{qty(m.group(1))}%" if qty(m.group(1)) else m.group(0), t)
    if num and ws & _UNITWORDS:
        # Units: "three hundred megabytes" -> 300 MB, "three hours" -> 3 hours.
        t = re.sub(rf"(?i)\b({_QTY})\s+({'|'.join(_UNITS)})\b",
                   lambda m: f"{qty(m.group(1))} {_UNITS[m.group(2).lower()]}" if qty(m.group(1)) else m.group(0), t)
        t = re.sub(rf"(?i)(?<![\w'-])({_RUN})\s+((?:{_PLAIN_UNITS}))\b",
                   lambda m: _unit(m), t)
    if months:
        # Dates: "march twenty first" -> March 21, "the third of december" -> the 3rd of December.
        month = "|".join(MONTHS)
        t = re.sub(rf"(?i)\b({month})\s+(the\s+)?({_ORD}|{_RUN}|\d{{1,2}}(?:st|nd|rd|th)?)\b",
                   lambda m: _month_day(m), t)
        t = re.sub(rf"(?i)\b(the\s+)?({_ORD}|\d{{1,2}}(?:st|nd|rd|th))\s+of\s+({month})\b",
                   lambda m: _day_of_month(m), t)
    if ws & (set(WEEKDAYS) | set(_PLAIN_MONTHS)):
        t = re.sub(rf"(?i)\b({'|'.join(WEEKDAYS)}|{'|'.join(_PLAIN_MONTHS)})\b", lambda m: m.group(1).capitalize(), t)
    if ws & {"march", "may"}:
        # "until march", "in may", "next march": the month, not the verb.
        t = re.sub(r"(?i)\b(in|by|until|till|since|through|early|late|mid|next|last|this|of|before|after)\s+(march|may)"
                   r"(?=\s*(?:$|[.,;:!?\n]|\d|and\b|or\b|next\b|this\b|last\b))",
                   lambda m: f"{m.group(1)} {m.group(2).capitalize()}", t)
    if ws & _ORDWORDS:
        # Ordinals from 10 up: "the twenty third attempt" -> 23rd.
        t = re.sub(rf"(?i)(?<![\w'-])({_ORD})(?![\w'-])",
                   lambda m: suffix(ordinal_value(m.group(1))) if (ordinal_value(m.group(1)) or 0) >= 10 else m.group(0), t)
    if ws & _CODEWORDS and ws & set(DIGIT_WORDS):
        # Codes said digit by digit after a word that names one: "room four oh three".
        t = re.sub(rf"(?i)\b(room|pr|issue|ticket|port|extension|flight|bus|gate|line|build|order|pin|code|"
                   rf"number|#)\s+((?:(?:{'|'.join(DIGIT_WORDS)})(?:\s+|$)){{2,}})",
                   lambda m: _digits(m), t)
    if ws & _BIGWORDS:
        # Counts from ten up; one to nine stay words in prose.
        t = re.sub(rf"(?<![\w'-]){_RUN}(?![\w'-])", lambda m: _count(m, t), t)
    return t


def _decimal(m) -> str:
    whole = qty(m.group(1))
    frac = "".join(str(DIGIT_WORDS[w.lower()]) if not w.isdigit() else w for w in m.group(2).split())
    if whole is None:
        return m.group(0)
    return f"{whole}.{frac}" + (" " if m.group(0).endswith(" ") else "")


def _version(m) -> str:
    major = ONES[m.group(2).lower()]
    minor = run_value(m.group(3))
    if minor is None or minor > 99:
        return m.group(0)
    return f"{m.group(1)} {major}.{minor}"


def _time(m) -> str:
    h, mm, mm2, ap = m.group(1), m.group(2), m.group(3), m.group(4)
    if h.isdigit() and int(h) > 12:
        return m.group(0)
    hour = _hour(h)
    if mm2:
        return f"{hour}:{mm2} {_ampm(ap)}"
    if mm and "clock" not in mm.lower():
        return f"{hour}:{_minutes(mm)} {_ampm(ap)}"
    return f"{hour} {_ampm(ap)}"


def _money(m, sym: str) -> str:
    v = qty(m.group(1))
    if v is None:
        return m.group(0)
    if m.group(2):
        c = qty(m.group(2))
        if c and int(c) < 100:
            return f"{sym}{v}.{int(c):02d}"
    return f"{sym}{v}"


_MEASURE = r"km|kg|cores?|threads?|gb|mb|kb|tb|ms|fps|px|pixels?|rem"


def _and_a_fraction(m) -> str:
    whole = m.group(1) if m.group(1).isdigit() else run_value(m.group(1))
    if whole is None:
        return m.group(0)
    return f"{whole}{'.5' if m.group(2).lower() == 'half' else '.25'} "


def _unit(m) -> str:
    v = run_value(m.group(1))
    if v is None or _words(m.group(1))[0] in SCALES:
        return m.group(0)
    unit = m.group(2)
    # "a hundred times", "one of": small counts of things stay words unless
    # they are measurements.
    measure = re.fullmatch(rf"(?i){_MEASURE}|k", unit)
    if v < 10 and not measure:
        return m.group(0)
    if v < 10 and unit.lower() in ("x",):
        return m.group(0)
    return f"{group(v)} {unit}"


def _month_day(m) -> str:
    month, day = m.group(1), m.group(3)
    d = ordinal_value(day)
    if d is None:
        dm = re.fullmatch(r"(\d{1,2})(?:st|nd|rd|th)?", day)
        d = int(dm.group(1)) if dm else run_value(day)
    if d is None or not 1 <= d <= 31:
        if month.lower() in ("march", "may"):
            return m.group(0)
        return month.capitalize() + m.group(0)[len(month):]
    return f"{month.capitalize()} {d}"


def _day_of_month(m) -> str:
    the, day, month = m.group(1) or "", m.group(2), m.group(3)
    d = ordinal_value(day)
    if d is None:
        d = int(re.match(r"\d+", day).group(0))
    if not 1 <= d <= 31:
        return m.group(0)
    return f"{the}{suffix(d)} of {month.capitalize()}"


def _digits(m) -> str:
    ws = m.group(2).split()
    return f"{m.group(1)} " + "".join(str(DIGIT_WORDS[w.lower()]) for w in ws) + (" " if m.group(2).endswith(" ") else "")


def _count(m, whole: str) -> str:
    v = run_value(m.group(0))
    if v is None or v < 10:
        return m.group(0)
    ws = _words(m.group(0))
    # "a hundred", "hundreds", "thousand" alone: words.
    if ws[0] in SCALES or ws[0] == "a":
        return m.group(0)
    return group(v)


# ── Lists ────────────────────────────────────────────────────────────────

_LIST_ORD = ["first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth", "tenth"]
_LIST_ORDLY = ["firstly", "secondly", "thirdly", "fourthly", "fifthly"]
_LIST_NUM = ["one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"]


_LIST_WORDS = frozenset("number point item step first firstly bullet bullets one".split())


# Verbs that start a to-do item: "number two remove the header" is the
# second item of a list the take continues, not a sentence about a number.
_ITEM_VERBS = frozenset(
    "add remove fix update delete make change check move rename test run write use set create refactor replace "
    "drop keep bump merge revert call send ask tell review clean split wrap handle show hide ship investigate "
    "document install upgrade migrate deploy rewrite simplify extract implement support log try build "
    "redesign reduce increase cache retry skip limit sort trim".split())


def _lone_item(text: str) -> str:
    """'number two remove the duplicate header' -> '2. Remove the duplicate header'."""
    m = re.match(r"(?i)\s*(?:number|item|step)\s+(one|two|three|four|five|six|seven|eight|nine|ten|[1-9])\b"
                 r"[,.:]?\s+([a-z]+)\b", text)
    if not m or m.group(2).lower() not in _ITEM_VERBS:
        return text
    v = int(m.group(1)) if m.group(1).isdigit() else ONES[m.group(1).lower()]
    rest = text[m.start(2):]
    return f"{v}. {rest[0].upper()}{rest[1:]}"


def lists(text: str) -> str:
    if "\n" in text or not set(re.findall(r"[a-z]+", text.lower())) & _LIST_WORDS:
        return text
    for finder in (_numbered_markers, _ordinal_markers, _bare_markers):
        found = finder(text)
        if found:
            return _render_list(text, found, numbered=True)
    found = _bullet_markers(text)
    if found:
        return _render_list(text, found, numbered=False)
    return _lone_item(text)


def _numbered_markers(text: str) -> list[tuple[int, int]]:
    out = []
    want = 1
    for m in re.finditer(r"(?i)(?<![\w'])(?:number|point|item|step)\s+(one|two|three|four|five|six|seven|eight|nine|"
                         r"ten|[1-9])\b[,.:]?", text):
        v = int(m.group(1)) if m.group(1).isdigit() else ONES[m.group(1).lower()]
        if v == want:
            out.append((m.start(), m.end()))
            want += 1
    return out if len(out) >= 2 else []


def _ordinal_markers(text: str) -> list[tuple[int, int]]:
    for names in (_LIST_ORDLY, _LIST_ORD):
        out = []
        want = 0
        for m in re.finditer(r"(?i)(?<![\w'])(" + "|".join(names) + r")\b,?", text):
            if want < len(names) and m.group(1).lower() == names[want]:
                # "second place", "first time": an ordinal before its noun is not a marker.
                nxt = _next_word(text, m.end())
                if nxt in ("place", "time", "one", "of", "half", "hand", "class", "floor", "person", "round",
                           "thing", "things", "step", "steps", "item", "draft", "version", "attempt", "try"):
                    continue
                out.append((m.start(), m.end()))
                want += 1
        if len(out) >= 2:
            # "first sentence ... second sentence": ordinals on the same noun
            # are words in the sentence, not list markers.
            nxt = {_next_word(text, e) for _, e in out}
            if len(nxt) == 1 and not nxt & _FUNCTION:
                continue
            return out
    return []


def _bare_markers(text: str) -> list[tuple[int, int]]:
    """'the steps are one X two Y three Z', 'two things one X and two Y'."""
    lead = re.search(r"(?i)\b(?:(two|three|four|five)\s+(?:things|items|steps|points|issues|problems|questions|"
                     r"changes|bugs|reasons|options|ideas)|(?:steps|things|items|points)\s+(?:are|is))\b[:,]?", text)
    if not lead:
        return []
    n_said = ONES.get((lead.group(1) or "").lower(), 0)
    out = []
    want = 0
    for m in re.finditer(r"(?i)(?<![\w'])(one|two|three|four|five|six|seven|eight|nine)\b,?", text[lead.end():]):
        if m.group(1).lower() == _LIST_NUM[want]:
            s, e = m.start() + lead.end(), m.end() + lead.end()
            out.append((s, e))
            want += 1
    if len(out) >= 2 and (not n_said or len(out) == n_said) and (n_said or len(out) >= 3):
        return out
    return []


def _bullet_markers(text: str) -> list[tuple[int, int]]:
    out = [(m.start(), m.end()) for m in
           re.finditer(r"(?i)(?<![\w'])(?:new\s+)?bullet(?:\s+point)?s?\b[,.:]?", text)]
    return out if len(out) >= 2 else []


def _render_list(text: str, marks: list[tuple[int, int]], numbered: bool) -> str:
    lead = text[:marks[0][0]].rstrip(" ,;")
    lead = re.sub(r"(?i)\s+(?:and|so)$", "", lead)
    items = []
    for k, (s, e) in enumerate(marks):
        end = marks[k + 1][0] if k + 1 < len(marks) else len(text)
        item = text[e:end].strip(" ,;")
        item = re.sub(r"(?i)\s+(?:and|then|and then)$", "", item).strip(" ,;")
        if not item:
            return text
        items.append(item[0].upper() + item[1:])
    if lead.endswith((".", "!", "?")):
        lead = lead[:-1]
    out = (lead + ":\n") if lead else ""
    for k, item in enumerate(items):
        out += (f"{k + 1}. " if numbered else "- ") + item + ("\n" if k + 1 < len(items) else "")
    return out


# ── The whole pass ───────────────────────────────────────────────────────


# Spoken quotes come only in pairs: "open quote ... close quote" and
# "quote ... unquote" (Hex's spoken formatting has both).
_QUOTES = [re.compile(r"(?i)(?<![\w'])open\s+quote[,.]?\s+(.{1,200}?)[,.]?\s+close\s+quote(?![\w'])"),
           re.compile(r"(?i)(?<![\w'])quote[,.]?\s+(.{1,120}?)[,.]?\s+unquote(?![\w'])")]


def spoken_quotes(text: str) -> str:
    if "quote" not in text.lower():
        return text
    for pat in _QUOTES:
        text = pat.sub(lambda m: '"' + m.group(1).strip() + '"', text)
    return text


# Standalone hesitation sounds, never words in English: um, uh, erm, ah, hmm,
# mm. Taken out before the model too, so a take the model never sees (a
# style with the model off, a provider down) has none.
_FILLERS = re.compile(r"(?i)(?:,\s*)?(?<![\w'-])(?:u+m+|u+h+|e+r+m+|a+h+|h+m+|m{2,})(?![\w'-])(?:\s*,)?")


def fillers(text: str) -> str:
    if not _FILLERS.search(text):
        return text
    t = _FILLERS.sub(" ", text)
    t = re.sub(r"[ \t]{2,}", " ", t)
    t = re.sub(r"[ \t]+([,.!?;:])", r"\1", t)
    t = re.sub(r"^[\s,]+", "", t)
    return t.strip(" ")


# Split off literal text before interpreting spoken edits.
LITERALS = re.compile(r'(```[\s\S]*?(?:```|$)|`[^`\n]*(?:`|$)|"(?:\\.|[^"\n])*"|“[^”\n]*”|(?<!\w)\x27[^\x27\n]+\x27(?!\w))')
_RESTART = re.compile(
    r"(?i)\b(?P<lead>so|well|if|when|before|after|i|we|you|they|can|could|would|should|"
    r"this|that|the|a|an|to|for|in)(?P<tail>(?:[ \t]+[\w'’]+){0,5})"
    r"(?P<gap>[ \t]+|[,–—][ \t]*)\b(?P=lead)(?P=tail)\b(?=[ \t]+[\w'’])"
)
_RESTART_GLUE = frozenset(
    "so well if when before after i we you they can could would should this that the a an to for in "
    "it is are was were do does did have has had will need want what going".split()
)
# A verb restarts only into a new object ("build an build a site"); "use
# the use case" and "make a make target" are one phrase. A parenthetical
# ("I was, I think, wrong") is not a restart either.
_FALSE_START = re.compile(
    r"(?i)\b(?:(?P<lead>i|we|you|they|before|after|when|if)"
    r"[ \t]+(?P<cut>have|had|has|was|were|are|am|that|this|the|a|an|to)[, \t]+"
    r"(?P=lead)[ \t]+(?!(?:think|mean|guess|believe|suppose|know|hope|reckon|feel|bet|say)\b)(?=[\w'’]+)"
    r"|(?P<verb>build|make|use|add|create|open|write|send)"
    r"[ \t]+(?:the|a|an|this|that)[, \t]+"
    r"(?P=verb)[ \t]+(?=(?:a|an|the|this|that|my|our|your|some|new)\b))"
)
_DISCOURSE = (
    (re.compile(r"(?i)\bor[ \t]+like[ \t]+(?=run\b|use\b|try\b|do\b|go\b|open\b|install\b|move\b|add\b|make\b|set\b|check\b)"), "or "),
    (re.compile(r"(?i)(?<=[\w?!])\s*,\s*(?:you know|basically)\s*,\s*"), " "),
)
_SPELLED = re.compile(
    r"\b(?P<heard>[\w'’-]+)[ ,]+(?:spelled|spelt|that(?:'|’)s spelled)[: ,]+"
    r"(?P<letters>[A-Za-z](?:-[A-Za-z]){1,23}|[A-Z](?: [A-Z]){1,23})(?![\w-])"
)
_WORD_REPAIR = re.compile(
    r"(?i)\b(?P<before>to|for|from|with|named|called|use|open|install|choose|pick|select|email|text|ask|"
    r"invite|ping|message|tell|call|meet|cc|tag|mention|add)"
    r"(?P<gap>[ \t]+(?:the[ \t]+)?)(?P<heard>[\w'’-]+)[ \t]*[,—–][ \t]*no,[ \t]+"
    r"(?P<meant>[\w'’-]+)(?=$|[.!?]|[ \t]+(?:at|on|for|in|with|instead|about|to|from|by)\b)"
)

_NOT_A_NAME = frozenset("no not him her them it me us you this that".split())
_NOT_A_REPLACEMENT = frozenset("no not wait sorry stop never nevermind thanks way problem".split())


def disfluencies(text: str) -> str:
    if is_command(text):
        return text
    return outside_literals(_disfluencies, text)


def _disfluencies(text: str) -> str:
    for pattern, replacement in _DISCOURSE:
        text = pattern.sub(replacement, text)

    def drop_restart(match: re.Match) -> str:
        words = (match["lead"] + match["tail"]).lower().split()
        article_restart = len(words) == 2 and words[0] in {"a", "an", "the"}
        if not article_restart and not all(w in _RESTART_GLUE for w in words):
            return match[0]
        if len(words) == 1 and words[0] not in {"a", "an", "the", "i", "we", "you", "to"}:
            return match[0]
        if words == ["you"] and re.search(r"(?i)\bthank\s*$", match.string[:match.start()]):
            return match[0]
        return match["lead"] + match["tail"]

    def use_spelling(match: re.Match) -> str:
        letters = re.sub(r"[- ]", "", match["letters"])
        # Preserve the cadence of a non-word mnemonic or a separate initialism.
        heard = match["heard"]
        if len(heard) < 2 or letters[0].casefold() != heard[0].casefold():
            return match[0]
        return letters.capitalize() if heard[0].isupper() else letters.lower()

    def use_correction(match: re.Match) -> str:
        if match["heard"].casefold() in _NOT_A_NAME or match["meant"].casefold() in _NOT_A_REPLACEMENT:
            return match[0]
        return match["before"] + match["gap"] + match["meant"]

    for _ in range(4):
        repaired = _RESTART.sub(drop_restart, text)
        if repaired == text:
            break
        text = repaired
    text = _FALSE_START.sub(lambda m: (m["lead"] or m["verb"]) + " ", text)
    text = _SPELLED.sub(use_spelling, text)
    return _WORD_REPAIR.sub(use_correction, text)


def outside_literals(step, text: str) -> str:
    parts = LITERALS.split(text)
    if len(parts) == 1:
        return step(text)
    for i in range(0, len(parts), 2):
        part = parts[i]
        if part.strip():
            left = part[:len(part) - len(part.lstrip())] if i else ""
            right = part[len(part.rstrip()):] if i < len(parts) - 1 else ""
            parts[i] = left + step(part).strip() + right
    return "".join(parts)


def replace_words(text: str, table: dict[str, str]) -> str:
    """A style's own word replacements: whole words, any case."""
    for heard in sorted(table, key=len, reverse=True):
        if heard.strip():
            text = re.sub(r"(?i)(?<![\w'])" + re.escape(heard.strip()).replace(r"\ ", r"\s+") + r"(?![\w'])",
                          lambda _m, typed=table[heard]: typed, text)
    return text


# The deterministic steps before the model, in their default order. A style
# in styles.toml can list its own (steps = ["punctuation", "numbers"]).
STEPS = {
    "punctuation": lambda t: outside_literals(lambda p: spoken_quotes(spoken_punctuation(p)), t),
    "fillers": lambda text: outside_literals(fillers, text),
    "disfluencies": disfluencies,
    "backtrack": lambda text: outside_literals(backtrack, text),
    "entities": lambda text: outside_literals(entities, text),
    "lists": lists,
    "numbers": lambda text: outside_literals(numbers, text),
}
DEFAULT_STEPS = ("punctuation", "disfluencies", "fillers", "backtrack", "entities", "lists", "numbers")


def pre_llm(text: str, steps: list[str] | tuple[str, ...] | None = None,
            replacements: dict[str, str] | None = None) -> str:
    """The heard words, formatted the way they would be typed. Text that has
    none of what this looks for comes back unchanged."""
    if not text or not text.strip():
        return text
    t = text
    for step in DEFAULT_STEPS if steps is None else steps:
        fn = STEPS.get(step)
        if fn:
            t = fn(t)
    if replacements:
        t = replace_words(t, replacements)
    return t


# ── Destination styles ───────────────────────────────────────────────────

_SINGLE_PARA_STEPS = ("punctuation", "disfluencies", "fillers", "backtrack", "entities", "numbers")

STYLES: dict[str, dict] = {
    "chat": {
        "guide": "A chat message. Keep the speaker's casual tone and their lowercase start (names and I keep "
                 "their capitals); one clean paragraph with no blank lines, markdown bullets, or headings; "
                 "keep line breaks only if already present in the transcript; light punctuation; "
                 "no greeting or sign-off they did not say; a one-line message ends without a period.",
        "shots": [["yeah that works for me see you at 8", "yeah that works for me, see you at 8"],
                  ["are you free tonight", "are you free tonight?"],
                  ["can we can we move it to uh friday no wait thursday", "can we move it to thursday?"]],
        "final_period": False,
        "single_paragraph": True,
        "steps": _SINGLE_PARA_STEPS,
    },
    "email": {
        "guide": "An email. A greeting goes on its own line ending with a comma, then a blank line; the body in "
                 "full sentences; a sign-off on its own line ending with a comma and the name under it.",
        "shots": [["hi sam thanks for the notes I'll send the draft tomorrow best priya",
                   "Hi Sam,\n\nThanks for the notes. I'll send the draft tomorrow.\n\nBest,\nPriya"]],
    },
    "docs": {
        "guide": "A document. Complete sentences with standard punctuation and capitalization; a new "
                 "paragraph where the topic changes.",
        "shots": [["the goal this quarter is to cut churn we will start with onboarding",
                   "The goal this quarter is to cut churn. We will start with onboarding."]],
    },
    "code": {
        "guide": "A terminal or code editor. Commands, flags, paths and identifiers exactly as written; a "
                 "dictation that is one shell command stays lowercase with no closing period; prose as "
                 "one clean paragraph with no blank lines, markdown bullets, or headings, keeping line breaks "
                 "only if already present in the transcript.",
        "shots": [["git checkout -b feat/login", "git checkout -b feat/login"],
                  ["erase a pr for the get hub action fix", "Raise a PR for the GitHub Action fix."]],
        "command_case": True,
        "single_paragraph": True,
        "steps": _SINGLE_PARA_STEPS,
    },
    "agent": {
        "guide": "A prompt to an AI assistant or coding agent. Write one clean paragraph with no blank lines, "
                 "no markdown bullets, and no headings; keep line breaks only if already present in the "
                 "transcript. Clear sentences; questions end with a question mark; code identifiers, file "
                 "names and commands verbatim.",
        "shots": [["can you refactor the use auth hook so it doesn't re render on every key press",
                   "Can you refactor the useAuth hook so it doesn't re-render on every keypress?"],
                  ["so if you so if you see this what do you think we should do i want to install the dmg or "
                   "like run it in my current linux machine",
                   "So if you see this, what do you think we should do? I want to install the DMG or run it in my "
                   "current Linux machine."],
                  ["these are the things we need to fix in different prs pr three four three first fix "
                   "ux issues keyboard stuck and second redesign the composer for a more premium look",
                   "These are the things we need to fix in different PRs. In PR 343, first fix UX issues like "
                   "keyboard stuck, and second redesign the composer for a more premium look."]],
        "single_paragraph": True,
        "steps": _SINGLE_PARA_STEPS,
    },
    "default": {
        "guide": "A text field: often a prompt to an AI agent, a message or a document. Full sentences; a "
                 "question ends with a question mark.",
        "shots": [],
    },
}

# kuwai's floating kitty is "float-term": any "-term" class is a terminal.
_TERMINALS = (r"ghostty|kitty|alacritty|foot|footclient|wezterm|konsole|xterm|.*terminal.*|tilix|terminator|st|urxvt|"
              r"(?:.*[-_])?term|ptyxis|kgx|blackbox|rio|contour|tabby")
_EDITORS = r"neovide|cursor|code|code-oss|vscodium|zed|dev\.zed.*|jetbrains-.*|sublime_text|gvim|emacs|helix"
_AGENT_APPS = r"com\.t3tools\.t3code|t3[-_ ]?code|devin-desktop.*|claude(?:[-_ ]?desktop)?|chatgpt|codex|cursor-agent|warp"
_CHAT_APPS = (r"zapzap|slack|discord|vesktop|webcord|telegram.*|whatsapp.*|signal.*|beeper.*|ferdium.*|franz.*|"
              r"element|fractal|nheko|teams.*|zulip|mattermost.*|caprine|.*messenger.*")
_MAIL_APPS = (r"thunderbird|thunderbird-esr|betterbird|geary|evolution|mailspring|kmail|kmail2|claws-mail|evolution-mail|"
              r"proton-mail|protonmail|proton mail")
_DOC_APPS = r"libreoffice.*|soffice|abiword|obsidian|logseq|joplin|notion.*|anytype|appflowy|gnome-text-editor|org\.gnome\.texteditor"
_BROWSERS = r"zen.*|firefox.*|librewolf.*|chromium.*|google-chrome.*|brave.*|vivaldi.*|microsoft-edge.*|thorium.*|floorp|waterfox"

_SITE_RULES = [
    ("agent", r"chatgpt|claude|gemini|perplexity|t3[. ]chat|v0 by vercel|bolt\.new|lovable|grok|deepseek|mistral|copilot"),
    ("email", r"gmail|outlook|proton ?mail|fastmail|yahoo mail|hey\.com|zoho mail|\bmail\b|inbox"),
    ("chat", r"whatsapp|slack|discord|telegram|messenger| / x|instagram|direct messages|teams|linkedin messaging|"
             r"google chat|signal"),
    ("docs", r"google docs|notion|confluence|dropbox paper|coda|quip|hackmd|word|overleaf|medium|substack|"
             r"github|gitlab|linear|jira|reddit|stack overflow|pull request #\d|· issue #\d|merge request !\d"),
    ("code", r"localhost|codepen|codesandbox|stackblitz|replit"),
]
_AGENT_TITLE = r"claude|codex|aider|gemini|opencode|crush|\bamp\b|goose|cursor-agent|✳|copilot|t3[- ]?code|devin"


def load_style_config(path: Path | None = None) -> dict:
    """~/.config/voxtype/styles.toml, or {} (no file, or a broken one)."""
    p = path or (CONF / "styles.toml")
    try:
        raw = p.read_bytes()
    except OSError:
        return {}
    try:
        import tomllib
        return tomllib.loads(raw.decode("utf-8"))
    except Exception:  # noqa: BLE001 - a broken file is the same as none
        return {}


def _fullmatch(pattern: str, text: str) -> bool:
    try:
        return re.fullmatch(pattern, text) is not None
    except re.error:
        return False


def _app_name(c: str) -> str:
    """A reverse-DNS app id by the app's own name ("com.mitchellh.ghostty" -> "ghostty",
    "org.telegram.desktop" -> "telegram"); any other class as it is."""
    if c.count(".") < 2 or re.fullmatch(_AGENT_APPS, c) or re.fullmatch(_EDITORS, c) or re.fullmatch(_DOC_APPS, c):
        return c
    parts = [p for p in c.split(".")[1:] if len(p) > 2 and p not in ("desktop", "app", "client", "gtk", "qt")]
    for p in reversed(parts):
        if any(re.fullmatch(pat, p) for pat in (_TERMINALS, _CHAT_APPS, _MAIL_APPS, _DOC_APPS, _EDITORS, _BROWSERS)):
            return p
    return c


def resolve_style(cls: str, title: str, mode: str, cfg: dict | None = None) -> str:
    """The destination family for this take."""
    cfg = cfg if cfg is not None else load_style_config()
    c = (cls or "").strip().lower()
    t = (title or "").strip().lower()
    # A person or chat the owner writes to in their own way, named in the title
    # ("Mom (DM) - Slack", "Rao Legal - WhatsApp"): before anything else.
    for fam, spec in cfg.items():
        if not isinstance(spec, dict):
            continue
        for r in spec.get("recipients", []) or []:
            if isinstance(r, str) and r.strip() and t \
                    and re.search(r"(?<![\w])" + re.escape(r.strip().lower()) + r"(?![\w])", t):
                return fam if fam in STYLES or "guide" in spec else "default"
    for fam, spec in cfg.items():
        if not isinstance(spec, dict):
            continue
        for a in spec.get("apps", []) or []:
            if isinstance(a, str) and a.lower() and (c == a.lower() or _fullmatch(a.lower(), c or "-")):
                return fam if fam in STYLES or "guide" in spec else "default"
        for s in spec.get("sites", []) or []:
            if isinstance(s, str) and s.lower() and s.lower() in t and re.fullmatch(_BROWSERS, c or "-"):
                return fam if fam in STYLES or "guide" in spec else "default"
    if mode == "chat":
        return "chat"
    c = _app_name(c)
    if re.fullmatch(_TERMINALS, c or "-"):
        return "agent" if re.search(_AGENT_TITLE, t) else "code"
    if re.fullmatch(_AGENT_APPS, c or "-"):
        return "agent"
    if re.fullmatch(_EDITORS, c or "-"):
        return "code"
    if re.fullmatch(_CHAT_APPS, c or "-"):
        return "chat"
    if re.fullmatch(_MAIL_APPS, c or "-"):
        return "email"
    if re.fullmatch(_DOC_APPS, c or "-"):
        return "docs"
    if re.fullmatch(_BROWSERS, c or "-"):
        for fam, pat in _SITE_RULES:
            if re.search(pat, t):
                return fam
    if mode == "agent":
        return "agent"
    if mode == "terminal":
        return "code"
    return "default"


def style_spec(family: str, cfg: dict | None = None) -> dict:
    cfg = cfg if cfg is not None else load_style_config()
    base = dict(STYLES.get(family, STYLES["default"]))
    base.setdefault("polish", family not in ("chat", "code"))
    base.setdefault("model", True)
    base.setdefault("single_paragraph", False)
    over = cfg.get(family)
    if isinstance(over, dict):
        if isinstance(over.get("guide"), str) and over["guide"].strip():
            base["guide"] = over["guide"].strip()
        shots = over.get("shots")
        if isinstance(shots, list):
            base["shots"] = [s for s in shots if isinstance(s, list) and len(s) == 2
                             and all(isinstance(x, str) for x in s)][:4]
        for flag in ("final_period", "command_case", "model", "polish", "single_paragraph"):
            if isinstance(over.get(flag), bool):
                base[flag] = over[flag]
        steps = over.get("steps")
        if isinstance(steps, list) and all(isinstance(x, str) for x in steps):
            base["steps"] = [x for x in steps if x in STEPS]
        table = over.get("replacements")
        if isinstance(table, dict):
            base["replacements"] = {k: v for k, v in table.items() if isinstance(k, str) and isinstance(v, str)}
    return base


def styles_table(cfg: dict | None = None) -> list[dict]:
    """For `shuush doctor`: each family, its guide's first words and examples."""
    cfg = cfg if cfg is not None else load_style_config()
    rows = []
    for fam in STYLES:
        spec = style_spec(fam, cfg)
        rows.append({"style": fam, "guide": spec["guide"], "examples": len(spec.get("shots", [])),
                     "custom": isinstance(cfg.get(fam), dict), "model": spec["model"],
                     "steps": list(spec.get("steps", DEFAULT_STEPS)),
                     "replacements": len(spec.get("replacements", {}))})
    for fam, spec in cfg.items():
        if fam not in STYLES and isinstance(spec, dict) and isinstance(spec.get("guide"), str):
            rows.append({"style": fam, "guide": spec["guide"], "examples": len(spec.get("shots") or []),
                         "custom": True})
    return rows


# ── After the model ──────────────────────────────────────────────────────

# A one-line dictation is a shell command when it starts with one and has
# a command's shape: a flag, a path, or a known subcommand ("git status").
_SUBCOMMANDS = frozenset(
    "status add commit push pull checkout switch branch log diff stash rebase merge clone fetch reset restore "
    "init install i run build test start stop restart reload up down ps logs exec compose update upgrade "
    "remove rm enable disable list ls info version help dev lint format publish show tag cherry-pick "
    "bisect blame worktree remote config login logout pr issue repo watch serve deploy -S -Syu".split())
_AMBIGUOUS_CMDS = frozenset("find make kill man free head tail sort touch source which less patch diff clear "
                            "history exit code top watch open file".split())


def is_command(text: str) -> bool:
    s = text.strip()
    words = s.split()
    if not words or len(words) > 12 or re.search(r"[.!?]\s+\S", s) or "," in s:
        return False
    first = words[0].lower()
    if first not in _SHELL:
        return False
    argish = any(re.match(r"^(?:-{1,2}\w|~|/|\./|\w+[/.=]\w)", w) for w in words[1:])
    if argish:
        return True
    return first not in _AMBIGUOUS_CMDS and len(words) >= 2 and words[1].lower().rstrip(".") in _SUBCOMMANDS


_SHELL = frozenset(
    "git cd ls ll la cat less grep rg fd find docker podman kubectl npm npx pnpm yarn bun bunx deno node python "
    "python3 pip uv cargo rustup make cmake go sudo systemctl journalctl ssh scp rsync curl wget mkdir rm mv cp "
    "touch chmod chown echo export source tar unzip vim nvim nano code htop btop top ps kill pkill man which "
    "brew pacman yay paru apt dnf flatpak hyprctl kitten tmux zellij gh shuush voxtype jq sed awk head tail "
    "wc sort uniq diff patch ln du df free ip ping exit clear history".split())


_GREETING = re.compile(r"^((?:Hi|Hello|Hey|Dear|Good (?:morning|afternoon|evening))\b[^,\n]{0,40}),[ \t]*\n?[ \t]*(?=\S)")
_SIGNOFF = re.compile(r"(?:(?<=[.!?])\s+|\n+|^)((?:Best|Thanks|Thank you|Cheers|Regards|Best regards|Kind regards|"
                      r"Warm regards|Many thanks|Sincerely|Talk soon|Take care)),?\s+([A-Za-z][a-z]+(?: [A-Z][a-z]+)?)\.?\s*$")
# "When you are ready, call me" opens with a clause, not a question.
_QUESTION_START = re.compile(
    r"(?i)^(?!(?:when|where|what|how|who)[ \t]+(?:i|you|we|they|he|she|it)\b[^,?]*,)"
    r"(?:can|could|would|will|should|shall|do|does|did|is|are|was|were|am|have|has|had|may|might|"
    r"what|why|how|when|where|who|whom|whose|which|isn't|aren't|don't|doesn't|didn't|can't|won't|"
    r"shouldn't|wouldn't|couldn't)\b")


def email_layout(t: str) -> str:
    """Greeting on its own line and a blank one after it; the sign-off and
    the name on their own lines."""
    g = _GREETING.match(t)
    if g and len(t) > g.end():
        rest = t[g.end():]
        t = g.group(1) + ",\n\n" + rest[0].upper() + rest[1:]
    m = _SIGNOFF.search(t)
    if m and m.start() > 0:
        name = m.group(2)
        if name[0].islower() and (name.lower() in _common() or name.lower() in _JOIN_LOWER):
            return t
        name = " ".join(w.capitalize() for w in name.split())
        t = t[:m.start()].rstrip() + "\n\n" + m.group(1) + ",\n" + name
    return t


def polish(text: str) -> str:
    """Spacing before punctuation, a capital at each sentence start, and the
    pronoun I: the same every time, whatever the model did."""
    t = re.sub(r"[ \t]+([,.!?;:])(?=\s|$)", r"\1", text)
    t = re.sub(r"(?<![\w'’/.~@-])i(?=(?:['’](?:m|ve|ll|d))?(?![\w'’/@-]|\.\w))", "I", t)
    t = re.sub(r"(^|[.!?][ \t]+|\n)([a-z])(?=[a-z']*(?:[\s,!?;:]|\.(?!\w)|$))",
               lambda m: m.group(1) + m.group(2).upper(), t)
    return t


def finalize_fallback(text: str, style: str) -> str:
    """No model answered: the heard words still end the way a sentence ends
    (a question mark after "can you ...", a period elsewhere), except in a
    chat or a terminal."""
    t = text.rstrip()
    if not t or "\n" in t or len(t.split()) < 3 or style in ("chat", "code") or not t[-1].isalnum():
        return text
    last = re.split(r"(?<=[.!?])\s+", t)[-1]
    return t + ("?" if _QUESTION_START.match(last) else ".")


def restore_breaks(text: str, heard: str) -> str:
    """A line break the speaker dictated ("new line", "new paragraph") that
    the model ran into a sentence goes back where it was."""
    if "\n" not in heard or "\n" in text.strip():
        return text
    t = text
    pos = 0
    for brk, nxt in re.findall(r"(\n+)[ \t]*([^\n]+)", heard):
        words = re.findall(r"[\w'’]+", nxt)[:2]
        if not words:
            continue
        pat = re.compile(r"[ \t]+(" + r"\W+".join(re.escape(w) for w in words) + r")(?![\w'’])", re.I)
        m = pat.search(t, pos)
        if not m and len(words) > 1 and len(words[0]) >= 4:
            pat1 = re.compile(r"[ \t]+(" + re.escape(words[0]) + r")(?![\w'’])", re.I)
            m = pat1.search(t, pos)
        if not m:
            continue
        t = t[:m.start()] + brk + t[m.start(1):]
        pos = m.start() + len(brk)
    return t


_MD_HEADING = re.compile(r"(?m)^[ \t]*#{1,6}[ \t]+")
_MD_BULLET = re.compile(r"(?m)^[ \t]*[-*•][ \t]+")


def enforce_single_paragraph(text: str, heard: str) -> str:
    """Keep terminals, agent composers and chat messages to one clean paragraph:
    no blank lines, no stray trailing newline, no unrequested markdown bullets
    or headings; preserve line breaks only where the speaker dictated them."""
    t = text.replace("\r\n", "\n").replace("\r", "\n").rstrip("\n")
    h = (heard or "").replace("\r\n", "\n").replace("\r", "\n").strip("\n")
    if not t:
        return t
    if not _MD_HEADING.search(h):
        t = _MD_HEADING.sub("", t)
    if not _MD_BULLET.search(h):
        t = _MD_BULLET.sub("", t)
    if "\n" in t:
        t = re.sub(r"[ \t]*\n+[ \t]*", " ", t)
        t = re.sub(r"[ \t]{2,}", " ", t).strip(" ")
        if "\n" in h:
            t = restore_breaks(t, h)
    elif "\n" in h:
        t = restore_breaks(t, h)
    return t.rstrip("\n")


def recase_names(text: str, names: list[str]) -> str:
    """Restore spelling case for an exact token outside literals and paths."""
    common = _common()
    for name in names:
        lower = name.lower()
        if len(name) >= 3 and lower != name and lower not in common and lower not in _JOIN_LOWER:
            pat = re.compile(r"(?<![\w'’@./-])" + re.escape(lower) + r"(?![\w'’@/-]|\.\w)")
            text = outside_literals(lambda part: pat.sub(lambda _: name, part), text)
    return text


def names_from(*texts: str) -> list[str]:
    """Capitalised words in a title or the field: candidates for the names
    recase_names keeps (it drops the ordinary words, after the model)."""
    out: list[str] = []
    for t in texts:
        for w in re.findall(r"(?<![\w@./])[A-Z][a-z]{2,}(?![\w@])", t or ""):
            if w not in out:
                out.append(w)
    return out[-24:]


def post_llm(text: str, heard: str, style: str = "default", cfg: dict | None = None, fallback: bool = False,
             names: list[str] | None = None) -> str:
    """The destination's last touches on the text about to be typed."""
    if not text.strip():
        return text
    spec = style_spec(style, cfg) if style in STYLES or cfg else STYLES.get(style, STYLES["default"])
    if not spec.get("command_case") and is_command(heard) and text.casefold() == heard.casefold():
        return heard
    t = text.replace("\r\n", "\n").replace("\r", "\n").rstrip("\n")
    if spec.get("single_paragraph"):
        t = enforce_single_paragraph(restore_entities(t, heard), heard)
    else:
        t = restore_breaks(restore_entities(t, heard), heard)
    if names:
        t = recase_names(t, names)
    if fallback:
        t = finalize_fallback(t, style)
    if spec.get("polish"):
        t = restore_entities(polish(t), heard)
    if style == "email":
        t = email_layout(t)
    one_line = "\n" not in t.strip()
    if spec.get("command_case") and one_line and is_command(t):
        s0 = t.strip()
        first = s0.split()[0]
        s0 = first.lower() + s0[len(first):]
        if s0.endswith(".") and not s0.endswith(".."):
            s0 = s0[:-1]
        t = s0
    if spec.get("final_period") is False and one_line:
        s = t.rstrip()
        if s.endswith(".") and not s.endswith("..") \
                and not re.search(r"(?:\b[A-Za-z]\.){2,}$|\b(?:etc|vs|e\.g|i\.e)\.$", s):
            t = s[:-1] + t[len(s):]
        # A chat question the model left bare still asks.
        s = t.rstrip()
        last = re.split(r"(?<=[.!?])\s+", s)[-1]
        if s and s[-1].isalnum() and len(last.split()) >= 3 and _QUESTION_START.match(last):
            t = s + "?" + t[len(s):]
    return t.rstrip("\n")


_ENTITY = re.compile(r"(?i)(?:https?://)?[\w.+-]+@[\w-]+(?:\.[\w-]+)+|(?:https?://|www\.)\S+|"
                     r"\b[\w-]+(?:\.[\w-]+)*\.(?:" + "|".join(sorted(TLDS)) + r")(?:/[\w.~/-]*)?\b|"
                     r"(?:~|\.{1,2})?/[\w.~-]+(?:/[\w.~-]+)+|\b[\w-]+/[\w.-]+(?:/[\w.-]+)*")


def entity_spans(text: str) -> list[tuple[int, int]]:
    return [(m.start(), m.end()) for m in _ENTITY.finditer(text or "")]


def restore_entities(text: str, heard: str) -> str:
    """An email, URL or path from the heard text, re-cased by the model or
    the vocabulary ("GitHub.com/…"), goes back exactly as it was."""
    for m in _ENTITY.finditer(heard or ""):
        e = m.group(0).rstrip(".,;:!?")
        if len(e) < 4 or e in text:
            continue
        pat = re.compile(re.escape(e), re.I)
        text = pat.sub(lambda _: e, text, count=1)
    return text


# ── The field ────────────────────────────────────────────────────────────

FIELD_BEFORE = 600
FIELD_AFTER = 200
FIELD_MAX_AGE_S = 900


def read_field(path: str, max_age_s: int = FIELD_MAX_AGE_S) -> tuple[str, str] | None:
    """(before, after) from the input method's field_text.json, or None when
    it is missing, old, too big or malformed."""
    if not path:
        return None
    try:
        p = Path(path)
        st = p.stat()
        if st.st_size > 256 * 1024:
            return None
        import time
        if time.time() - st.st_mtime > max_age_s:
            return None
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(doc, dict):
        return None
    before, after = doc.get("before"), doc.get("after")
    if not isinstance(before, str) or not isinstance(after, str):
        return None
    return before[-4096:], after[:2048]


def field_block(before: str, after: str, redact) -> str:
    """The text around the cursor for the model: bounded, redacted, and the
    cursor marked with ‸. Empty when the field is empty."""
    before, after = redact(before), redact(after)
    b = before[-FIELD_BEFORE:]
    a = after[:FIELD_AFTER]
    if not (b.strip() or a.strip()):
        return ""
    if len(before) > FIELD_BEFORE:
        b = "…" + (b[b.find(" ") + 1:] if " " in b else b[1:])
    if len(after) > FIELD_AFTER:
        a = (a[:a.rfind(" ")] if " " in a else a[:-1]) + "…"
    return b + "‸" + a


_SENT_END = re.compile(r"[.!?…:]['\")\]]*\s*$")
_LIST_LINE = re.compile(r"(?:^|\n)[ \t]*(?:[-*•]|\d+[.)])[ \t]+([^\n]*)$")


def _proper(word: str, vocab: list[str] | None = None) -> bool:
    w = word.strip("\"'([{")
    if not w:
        return True
    if w in ("I", "I'm", "I'd", "I'll", "I've") or w.isupper() and len(w) > 1:
        return True
    if any(c.isupper() for c in w[1:]) or any(c.isdigit() for c in w):
        return True
    if vocab and any(v.lower() == w.lower() and v[:1].isupper() for v in vocab):
        return True
    common = _common()
    if not common:
        return w.lower() not in _JOIN_LOWER
    return w.lower().strip(".,;:!?") not in common


_JOIN_LOWER = frozenset(
    "and but so or then because which that the a an to of in on for with also just like when if as at by "
    "from maybe plus it its this these those there their they we you he she my our your is are was were "
    "will would can could should".split())
_COMMON: set[str] | None = None


def _common() -> set[str]:
    global _COMMON
    if _COMMON is None:
        _COMMON = set()
        for p in ("/usr/share/dict/words", "/usr/share/dict/american-english", "/usr/share/dict/british-english",
                  "/usr/share/dict/cracklib-small"):
            try:
                with open(p, encoding="utf-8", errors="ignore") as f:
                    _COMMON = {w.strip().lower() for w in f if w.strip()}
                if _COMMON:
                    break
            except OSError:
                continue
    return _COMMON


def join(text: str, before: str, after: str = "", vocab: list[str] | None = None) -> str:
    """Fit a dictation into the text around the cursor: the space before it,
    the case of its first word, and its closing period."""
    t = text.strip()
    if not t:
        return text
    if before is None:
        return t
    item = _LIST_LINE.search(before)
    mid = bool(before.strip()) and not before.endswith("\n") and not _SENT_END.search(before) \
        and not (item and not item.group(1).strip())
    if item and not item.group(1).strip():
        # The field already has this item's marker: the model's goes.
        t = re.sub(r"^(?:[-*•]|\d+[.)])[ \t]+", "", t)
    first = t.split(None, 1)[0]
    if item and not item.group(1).strip():
        # A new list item: written like the item above it.
        prev = re.findall(r"(?:^|\n)[ \t]*(?:[-*•]|\d+[.)])[ \t]+([^\n]+)", before[:item.start()] + "\n")
        if prev:
            p = prev[-1].strip()
            if p[:1].islower() and not _proper(first, vocab):
                t = t[0].lower() + t[1:]
            if not p.endswith(".") and t.endswith(".") and "\n" not in t:
                t = t[:-1]
    elif mid:
        if t[0].isupper() and not _proper(first, vocab):
            t = t[0].lower() + t[1:]
    elif t[0].islower() and (not before.strip() or before.endswith("\n") or _SENT_END.search(before)):
        t = t[0].upper() + t[1:]
    # Text right after the cursor on the same line: this is the middle of a
    # sentence, so no closing period.
    a = after.split("\n", 1)[0]
    if a.strip():
        nxt = a.lstrip()[:1]
        if nxt.islower() or nxt in ",;:)" or nxt.isdigit():
            t = re.sub(r"[.]$", "", t)
        if a[:1].isalnum():
            t = t + " "
    if before and not before[-1].isspace() and before[-1] not in "([{\"'`/-@#\n" and t[0] not in ".,;:!?)]}":
        t = " " + t
    return t


def _env_flag(name: str) -> bool:
    """A 0/1 setting from the environment, else postprocess.env; on by default."""
    v = os.environ.get(name)
    if v is None:
        try:
            for line in (CONF / "postprocess.env").read_text(encoding="utf-8").splitlines():
                m = re.match(rf"\s*{name}=\"?([01])", line)
                if m:
                    v = m.group(1)
        except OSError:
            pass
    return v != "0"


def main(argv: list[str]) -> int:
    import sys
    cmd = argv[1] if len(argv) > 1 else ""
    data = "" if cmd == "styles" else sys.stdin.read()
    if cmd == "pre":
        sys.stdout.write(pre_llm(data))
    elif cmd == "post":
        sys.stdout.write(post_llm(data, os.environ.get("PP_HEARD", ""), os.environ.get("PP_STYLE", "default")))
    elif cmd == "style":
        sys.stdout.write(resolve_style(argv[2] if len(argv) > 2 else "", data, argv[3] if len(argv) > 3 else "default"))
    elif cmd == "styles":
        cfg = load_style_config()
        rows = styles_table(cfg)
        if "--json" in argv:
            sys.stdout.write(json.dumps({"styles_on": _env_flag("PP_STYLES"), "format_on": _env_flag("PP_FORMAT"),
                                         "config": str(CONF / "styles.toml") if cfg else "", "styles": rows}))
        else:
            src = f"{CONF / 'styles.toml'}" if cfg else "built in (add ~/.config/voxtype/styles.toml to change)"
            print(f"styles {'on' if _env_flag('PP_STYLES') else 'off (PP_STYLES=0)'}, formatting "
                  f"{'on' if _env_flag('PP_FORMAT') else 'off (PP_FORMAT=0)'}; {src}")
            for r in rows:
                guide = r["guide"] if len(r["guide"]) <= 70 else r["guide"][:69].rsplit(" ", 1)[0] + "…"
                print(f"{r['style']:<8} {r['examples']} ex{'  custom' if r['custom'] else '        '}  {guide}")
                if r["custom"]:
                    print(f"{'':<8} steps: {' '.join(r['steps']) or 'none'}; model {'on' if r['model'] else 'off'}"
                          + (f"; {r['replacements']} replacement(s)" if r["replacements"] else ""))
    else:
        print("usage: shuush_format.py pre|post|style|styles [--json]", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main(sys.argv))
