#!/usr/bin/env python3
"""Keep a cleanup's edits inside the repairs a dictation is allowed to make.

The model is asked to fix recognition errors. It also rewrites: "things"
becomes "tasks", "worktrees" becomes "branches". sane() only checks length,
so those swaps were typed. constrain() puts a span back unless the change is
one of:

  - the same words, with the model's casing and punctuation
  - a filler, a stutter, or the abandoned half of a self-correction
  - a spelling supported by the take context or vocabulary
  - a letter-join ("light house" -> lighthouse) or a spoken identifier digit
  - a spoken number written as digits, or "number one" written as "1."
  - a missing article (a, an, the)
  - a pair from corrections.tsv, or the one title pair for this take

A suggested correction such as "swimming" → "streaming" needs a matching
learned pair or term. Otherwise the heard word stays.

Sure names are a different step. hard_apply() rewrites a heard phrase that
is not an ordinary English word ("hyperlane" -> Hyprland) before the model
sees the text. Real English words that are sometimes right stay hints:
swimming, piers, codecs, clawed, and the phrase "next year's".

    voxtype_pp_gate.py strip                 stdin -> stdout
    voxtype_pp_gate.py hard                  stdin -> stdout
    voxtype_pp_gate.py hints                 stdin is the text the model sees
        prints the <hints> body, or nothing
    voxtype_pp_gate.py constrain RAW         stdin is the model's reply
    voxtype_pp_gate.py app CLASS TITLE       stdin is the heard text
        prints "<pair-or-empty>\\x1e<app block>"
    voxtype_pp_gate.py test

PP_TITLE_PAIR="heard<TAB>meant" adds one pair for this take only.
"""
import difflib
import json
import os
import re
import sys
from pathlib import Path

# shuush_format sits next to this file; python3 -I leaves the script's own
# directory off sys.path.
_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

CONF = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "voxtype"
TSV = CONF / "corrections.tsv"

# Heard forms that are real English. A blind replace breaks the sentence
# where the word was actually meant ("I went swimming", "next year's plan").
AMBIGUOUS = frozenset({"swimming", "piers", "codecs", "clawed", "next year's", "shush", "grog"})

# Title tokens that are path clutter, not a name the speaker was reaching for.
GENERIC = frozenset(
    "readme src source index main test tests spec app lib dist node modules "
    "config json toml lock license changelog assets public static components "
    "pages styles image images docs doc file files code window home projects "
    "users desktop download downloads tmp var etc bin usr local md rs py js ts "
    "tsx jsx css html vue go rb lua sh txt yml yaml png jpg svg pdf woff map "
    "cursor code".split()
)

FILLER = frozenset("um uh er ah hmm mhm erm uhh umm uh-huh".split())
FILLER_PHRASES = (("you", "know"), ("so", "yeah"), ("kind", "of"), ("sort", "of"))
# Spoken glue between sentences. The model may drop one where it starts a new
# sentence ("…this and also think" -> "…this. Also, think"); restoring it gave
# "this. And Also, think".
DISCOURSE = frozenset("and so like okay ok yeah alright basically".split())
# Only these may go at the very end of a take: "it works well" keeps "well".
TAGS = frozenset("okay ok yeah alright".split())
# A leading "so" is glue only before a new clause ("so we need"), never an
# intensifier ("so much better").
CLAUSE_STARTS = frozenset(
    "i we you they he she it the this that there what how now then if basically "
    "let lets can maybe anyway yeah okay my our".split()
)
# Doubled on purpose ("I had had enough", "that that", "hello hello", "no no"):
# never collapsed as a stutter.
DOUBLES_KEEP = frozenset(
    "had that no yes yeah hello hi hey bye very really so okay ok please wait stop "
    "go now come knock ha haha why far many much more".split()
)
ARTICLES = frozenset({"a", "an", "the"})
# Expansions of contractions are stopwords on the model side ("it's" -> "it is").
STOP = frozenset(
    "a an the in on to is it of and or for as at be by do if we he she me my "
    "so no not but from with that this was are were you your its i am been "
    "being have has had does did can will just than then them they their "
    "there here what when where who how into over".split()
)
NUMBER = frozenset(
    "zero one two three four five six seven eight nine ten eleven twelve "
    "thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty "
    "thirty forty fifty sixty seventy eighty ninety hundred thousand million "
    "billion oh o point dot".split()
)
# Polarity words: a span or whole output must not flip negation count.
# Keys are lowercased with apostrophes stripped (matching Tok.key).
NEGATIONS = frozenset(
    "no not never none nothing nowhere neither nor nobody without cannot "
    "cant dont doesnt didnt isnt arent wasnt werent wont wouldnt couldnt "
    "shouldnt havent hasnt hadnt mustnt neednt aint".split()
)
FIRST_PERSON = frozenset("i me my mine myself im ive ill id lemme gimme".split())
_RESERVED_TAG_RE = re.compile(
    r"<(/?(?:dictation|previous|app|hints|screen|draft|field|style|selection|clipboard|clipboard_terms|now|instruction|memory|vocabulary|destination|speaker)\b)",
    re.I,
)
_ONES_VAL = {
    "zero": 0, "oh": 0, "o": 0,
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9,
    "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13,
    "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17,
    "eighteen": 18, "nineteen": 19,
}
_TENS_VAL = {
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50,
    "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
}
_SCALE_VAL = {"hundred": 100, "thousand": 1000, "million": 1_000_000, "billion": 1_000_000_000}
_ORDINAL_VAL = {
    "one": 1, "first": 1, "two": 2, "second": 2, "three": 3, "third": 3,
    "four": 4, "fourth": 4, "five": 5, "fifth": 5, "six": 6, "sixth": 6,
    "seven": 7, "seventh": 7, "eight": 8, "eighth": 8, "nine": 9, "ninth": 9,
    "ten": 10, "tenth": 10, "eleven": 11, "eleventh": 11, "twelve": 12, "twelfth": 12,
    "thirteen": 13, "thirteenth": 13, "fourteen": 14, "fourteenth": 14, "fifteen": 15, "fifteenth": 15,
    "sixteen": 16, "sixteenth": 16, "seventeen": 17, "seventeenth": 17, "eighteen": 18, "eighteenth": 18,
    "nineteen": 19, "nineteenth": 19, "twenty": 20, "twentieth": 20,
}
# Said alone, an ordinal leads a list item ("first ... second ..." -> "1. ... 2.").
_LONE_ORDINAL = {k: v for k, v in _ORDINAL_VAL.items() if k.endswith(("st", "nd", "rd", "th"))}
_LONE_ORDINAL.update({"firstly": 1, "secondly": 2, "thirdly": 3, "fourthly": 4, "fifthly": 5})
LIST_LEADS = frozenset({"number", "point", "bullet", "item"})
ORDINALS = frozenset(_ORDINAL_VAL)
# A marker inside a deleted span is the speaker taking the words back.
MARKERS = (
    ("no", "wait"),
    ("wait", "no"),
    ("oh", "wait"),
    ("i", "mean"),
    ("i", "meant"),
    ("scratch", "that"),
    ("strike", "that"),
    ("or", "rather"),
    ("let", "me", "rephrase"),
    ("actually",),
)
# Cues a cut may end on. "Sorry" and "make that" are ordinary words too, so
# they count only here, where the new words must follow the cut.
TAKEBACK = tuple(sorted(MARKERS + (("sorry",), ("make", "that"), ("no", "make", "it")), key=len, reverse=True))
# Said between the cue and the new words; they go with the cue.
_TAKEBACK_LEADS = frozenset("make it that its lets say just".split())
# A cut of these alone ("sorry, I meant") took nothing back.
_CUE_WORDS = frozenset(w for m in TAKEBACK for w in m) | {"oh", "so", "um", "uh"}
# Keys around a cue that make it the plain words ("I mean it", "no wait
# time", "scratch that off", "I'm sorry for"): see shuush_format._cue_ok.
_NOT_CUE_AFTER = {
    ("i", "mean"): frozenset("it that this what well no business every everything to".split()),
    ("i", "meant"): frozenset("it that this what well no business every everything to".split()),
    ("no", "wait"): frozenset("time times list lists period periods required needed whatsoever involved".split()),
    ("wait", "no"): frozenset("longer more further".split()),
    ("scratch", "that"): frozenset("off out from itch into onto with".split()),
    ("strike", "that"): frozenset("off out from itch into onto with".split()),
    ("sorry",): frozenset("for about to that but im if".split()),
}
_NOT_CUE_BEFORE = {
    ("no", "wait"): frozenset("theres there is was with without zero has have had a be been are were means little".split()),
    ("sorry",): frozenset("im am so very really be feel felt was were is are say said not".split()),
    ("actually",): frozenset(
        "i we you they he she it is are was were am be been im were youre theyre hes shes its thats "
        "theres whats can could would should will do does did dont didnt doesnt not never have has had "
        "ive weve just really so".split()),
}
# A leading affix that flips the meaning. "in" + "visible" is not a mishearing
# the way "de" + "bounce" is. "de" is intentionally not in this list.
FLIP_PREFIX = ("un", "in", "im", "non", "dis", "ir", "il")

TOKEN = re.compile(r"(?<![\w-])-?\d+(?:[.:]\d+)+|(?<![\w-])-\d+|[A-Za-z0-9]+(?:['’.-][A-Za-z0-9]+)*")
# A whole sentence that is a whisper sign-off. "Thank you." and "Bye." are
# things a person says; "thanks for watching" is the model inventing an ending.
HALLUC = re.compile(
    r"(?i)(?:thanks?(?: you)?(?: (?:so|very) much)? for (?:watching|listening)"
    r"|you.?re welcome|the dictation is clear.*)"
)


class Tok:
    def __init__(self, surface: str, start: int, end: int) -> None:
        self.surface = surface
        self.start = start
        self.end = end
        # A number keeps its sign and the separators between its digits:
        # "1.25" is not "125", "-5" is not "5", "3:30" is not "330".
        k = re.sub(r"(?<=\d)[.:-](?=\d)", lambda m: "\x00" + m.group(0), surface.lower())
        k = re.sub(r"^-(?=\d)", "\x00-", k)
        self.key = re.sub(r"\x00(.)|[^a-z0-9]", lambda m: m.group(1) or "", k)


def tokens(text: str) -> list[Tok]:
    return [Tok(m.group(0), m.start(), m.end()) for m in TOKEN.finditer(text)]


def norm_phrase(s: str) -> str:
    return " ".join(re.sub(r"[^\w'+#]", " ", s.lower()).split())


_TERMINAL_CLASS_RE = re.compile(
    r"^(?:ghostty|kitty|alacritty|foot|wezterm|konsole|xterm|.*terminal.*|neovide|cursor"
    r"|code|code-oss|zed|dev\.zed.*|com\.t3tools\.t3code|devin-desktop.*|jetbrains-.*|obsidian)$",
    re.I,
)
_CHAT_CLASS_RE = re.compile(
    r"^(?:zapzap|slack|discord|vesktop|webcord|telegram.*|whatsapp.*|signal.*|beeper.*|ferdium.*|franz.*)$",
    re.I,
)
_BROWSER_CLASS_RE = re.compile(
    r"^(?:zen|zen-alpha|app\.zen_browser\.zen|firefox.*|chromium.*|google-chrome.*|brave.*|vivaldi.*)$",
    re.I,
)


def scope_matches(scope: str, mode: str = "", cls: str = "") -> bool:
    sc = (scope or "").strip().lower()
    if sc in ("", "global", "all"):
        return True
    m = (mode or "").strip().lower()
    c = (cls or "").strip()
    if sc in ("terminal", "code", "agent"):
        return m in ("terminal", "agent") or bool(_TERMINAL_CLASS_RE.match(c))
    if sc == "chat":
        return m == "chat" or bool(_CHAT_CLASS_RE.match(c))
    if sc == "browser":
        return bool(_BROWSER_CLASS_RE.match(c))
    target = sc.removeprefix("app:")
    return bool(target and target in c.lower())


_OWNER_RULES: set[str] = set()


def load_pairs(rewrite: bool = False, mode: str | None = None, cls: str | None = None) -> list[tuple[str, str]]:
    """(heard, meant) from corrections.tsv. `rewrite`: only pairs that may be
    rewritten blindly; a "hint" pair (an English heard word or demoted rule)
    is left to the model. Respects optional 5th-column per-app scope."""
    pairs = []
    if not TSV.exists():
        return pairs
    cur_mode = os.environ.get("PP_MODE", "") if mode is None else mode
    cur_cls = os.environ.get("PP_APP_CLASS", "") if cls is None else cls
    for line in TSV.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        f = line.split("\t")
        if len(f) >= 2 and f[0].strip():
            if rewrite and len(f) >= 3 and f[2].strip() == "hint":
                continue
            # A rule the owner typed in is theirs to keep blind; any other
            # rule of ordinary English words stays a hint (hard_apply).
            if rewrite and len(f) >= 3 and f[2].strip() == "user":
                _OWNER_RULES.add(norm_phrase(f[0]))
            scope = f[4].strip() if len(f) >= 5 else ""
            if scope and not scope_matches(scope, mode=cur_mode, cls=cur_cls):
                continue
            pairs.append((norm_phrase(f[0]), f[1].strip()))
    return pairs


def title_pair_from_env() -> tuple[str, str] | None:
    raw = os.environ.get("PP_TITLE_PAIR", "")
    if "\t" not in raw:
        return None
    heard, meant = raw.split("\t", 1)
    heard, meant = norm_phrase(heard), meant.strip()
    if not heard or not meant:
        return None
    return heard, meant


def pairs_for_call(pairs: list[tuple[str, str]] | None) -> list[tuple[str, str]]:
    out = list(load_pairs() if pairs is None else pairs)
    extra = title_pair_from_env()
    if extra and extra not in out:
        out.append(extra)
    return out


def strip_hallucinations(text: str) -> str:
    """Drop a whisper sign-off sentence. Keep a real "Thank you." or "Bye."."""
    parts = re.split(r"(?<=[.!?])\s+", text)
    kept = []
    for p in parts:
        p = p.strip()
        if not p or HALLUC.fullmatch(p.rstrip(".!? ")):
            continue
        kept.append(p)
    return " ".join(kept)


PROTECTED = re.compile(r"`[^`]+`|https?://\S+|www\.\S+|(?<![\w/])(?:~|\.{1,2})?/[\w.\-]+(?:/[\w.\-]+)+"
                       r"|\b[\w-]+\.(?:js|jsx|ts|tsx|py|rs|go|md|json|toml|ya?ml|lua|qml|sh|css|html)\b")


def _shield(text: str, vocab: list[str]) -> tuple[str, list[str]]:
    """Code, links, paths, file names and vocabulary spelled right, set aside
    so no rule rewrites them (Hex: a 'next' rule never touches 'Next.js')."""
    spans = [(m.start(), m.end()) for m in PROTECTED.finditer(text)]
    for term in vocab:
        for m in re.finditer(r"(?<![A-Za-z0-9])" + re.escape(term) + r"(?![A-Za-z0-9])", text):
            spans.append((m.start(), m.end()))
    spans.sort()
    kept, out, at = [], [], 0
    for a, b in spans:
        if a < at:
            continue
        out.append(text[at:a])
        out.append("\ue000%d\ue001" % len(kept))
        kept.append(text[a:b])
        at = b
    out.append(text[at:])
    return "".join(out), kept


def _unshield(text: str, kept: list[str]) -> str:
    return re.sub("\ue000(\\d+)\ue001", lambda m: kept[int(m.group(1))], text)


def english_phrase(heard: str) -> bool:
    """Every word of `heard` is a common English word (the system dictionary)."""
    from voxtype_learn import _common_words

    toks = heard.lower().split()
    common = _common_words()
    return bool(toks) and all(t in common or t.strip("'") in common for t in toks)


def hard_apply(
    text: str,
    pairs: list[tuple[str, str]] | None = None,
    vocab: list[str] | None = None,
    mode: str | None = None,
    cls: str | None = None,
) -> str:
    """Rewrite sure names before the model. Ambiguous English stays put.

    The one title pair is not applied here. It is a hint: "kite eye" is not
    always "kaitai", and the span gate only keeps the change when the model
    makes it.
    """
    text, kept = _shield(text, vocab_terms(mode=mode, cls=cls) if vocab is None else vocab)
    learned = pairs is None
    rows = list(load_pairs(rewrite=True, mode=mode, cls=cls) if learned else pairs)
    rows.sort(key=lambda hm: (-len(hm[0].split()), -len(hm[0])))
    low = text.lower()
    for heard, meant in rows:
        if heard in AMBIGUOUS or not heard or not meant:
            continue
        # Compiling a pattern costs ~0.4 ms; most pairs are not in the text.
        if not all(w.lower() in low for w in heard.split()):
            continue
        # Ordinary English ("four four", "go c", "next year's") is a hint for
        # the model, never a blind rewrite: it is often just what was said.
        if learned and heard not in _OWNER_RULES and english_phrase(heard):
            continue
        parts = [re.escape(w) for w in heard.split()]
        pat = re.compile(r"(?<![A-Za-z0-9])" + r"\s+".join(parts) + r"(?![A-Za-z0-9])", re.I)
        text = pat.sub(lambda _m, meant=meant: meant, text)
        low = text.lower()
    return _unshield(text, kept)


def sounds_like_apply(text: str, rules: list | None = None, vocab: list[str] | None = None,
                      mode: str | None = None, cls: str | None = None) -> str:
    """The owner's sounds-like phrases written as their terms (shuush_sounds_like),
    outside code, links, paths and vocabulary already spelled right."""
    import shuush_sounds_like as sl

    rules = sl.load(CONF / "sounds-like.tsv") if rules is None else rules
    if not rules or not text:
        return text
    text, kept = _shield(text, vocab_terms(mode=mode, cls=cls) if vocab is None else vocab)
    return _unshield(sl.apply(text, rules), kept)


# Same idea as voxtype_learn.unsafe_heard: a function-word phrase matches
# almost every dictation, so it is not a hint.
HINT_STOP = frozenset(
    "a an the in on to is it of and or for as at be by do if we he she me my "
    "so no not but from with that this was are were you your its i am been "
    "being have has had does did can will just like than then them they their "
    "there here what when where who how into over also very really".split()
)


def hint_unsafe(heard: str) -> bool:
    toks = heard.split()
    if not toks or len("".join(toks)) < 3:
        return True
    return all(t in HINT_STOP for t in toks)


def hint_line(text: str, limit: int = 12, mode: str | None = None, cls: str | None = None) -> str:
    """The <hints> body for text the model is about to see.

    Call this after hard_apply. A sure name is already rewritten, so it does
    not spend a slot. What remains is a real English word the model has to
    judge, or a sure name the rewrite missed. Ambiguous pairs are listed
    first. A shorter phrase that only occurs inside a longer one already
    listed is left out ("sat cn" inside "sat cn or").
    """
    padded = " " + norm_phrase(text) + " "
    amb: list[tuple[str, str]] = []
    other: list[tuple[str, str]] = []
    kept: list[str] = []
    rows = sorted(load_pairs(mode=mode, cls=cls), key=lambda hm: (-len(hm[0].split()), -len(hm[0])))
    for heard, meant in rows:
        if not heard or not meant or hint_unsafe(heard):
            continue
        if f" {heard} " not in padded:
            continue
        if any(f" {heard} " in f" {longer} " for longer in kept):
            continue
        kept.append(heard)
        (amb if heard in AMBIGUOUS else other).append((heard, meant))
    chosen = (amb + other)[:limit]
    return "; ".join(f'"{heard}" -> {meant}' for heard, meant in chosen)


def _filler_word(key: str) -> bool:
    if key in FILLER:
        return True
    return bool(re.fullmatch(r"u+h+|h+u+|u+m+|e+r+|a+h+|h+m+", key))


def _contains_marker(keys: list[str], strict: bool = False) -> bool:
    for marker in MARKERS:
        if strict and marker == ("actually",):
            continue
        n = len(marker)
        for i in range(len(keys) - n + 1):
            if keys[i:i + n] != list(marker):
                continue
            # "actually" by itself is a word. It counts only inside a longer cut.
            if marker == ("actually",) and keys == ["actually"]:
                return False
            return True
    return False


def _takeback_cut(keys: list[str], i1: int, i2: int, strict: bool = False) -> bool:
    """keys[i1:i2] is what the speaker took back: the abandoned words, then
    the cue ("Tuesday sorry I meant"). The new words are after the cut, so a
    cut that ends the take, starts on the cue ("I mean NATS") or is the cue
    alone (both versions typed) is not one."""
    span = keys[i1:i2]
    if i2 >= len(keys) or len(span) < 2:
        return False
    for marker in TAKEBACK:
        if strict and marker == ("actually",):
            continue
        n = len(marker)
        for a in range(len(span) - n, 0, -1):
            if tuple(span[a:a + n]) != marker:
                continue
            after = span[a + n:]
            # The aligner may keep the first copy of a restart and cut the
            # second: "ping [Rahul no wait ping] Priya".
            if after and not (all(k in _TAKEBACK_LEADS for k in after)
                              or keys[i1 - len(after):i1] == after):
                continue
            nxt = after[0] if after else keys[i2]
            if nxt in _NOT_CUE_AFTER.get(marker, ()) or span[a - 1] in _NOT_CUE_BEFORE.get(marker, ()):
                continue
            return any(k not in _CUE_WORDS for k in span[:a])
    return False


def _stutter_at(keys: list[str], p: int) -> bool:
    """keys[p] is part of an accidental run ("fast fast fast fetch"), not a
    word people repeat on purpose (DOUBLES_KEEP: "had had", "no no no")."""
    k = keys[p]
    if k in DOUBLES_KEEP:
        return False
    lo = p
    while lo > 0 and keys[lo - 1] == k:
        lo -= 1
    hi = p
    while hi + 1 < len(keys) and keys[hi + 1] == k:
        hi += 1
    return hi > lo


def delete_ok(keys: list[str], i1: int, i2: int, surfaces: list[str] | None = None) -> bool:
    span = keys[i1:i2]
    if not span:
        return True
    if all(_filler_word(k) for k in span):
        return True
    if tuple(span) in FILLER_PHRASES:
        return True
    # A spoken list marker the model wrote as "- ".
    if tuple(span) in {("bullet",), ("bullet", "point")}:
        return True
    # Every cut word is a stutter next to its own copy: "shown [shown also] also".
    if len(span) <= 4 and all(_stutter_at(keys, p) for p in range(i1, i2)):
        return True
    # A take-back marker may cut a negation only when the speaker restarts
    # right after it ("I don't want, scratch that, I want ..."): "we should
    # not scratch that or move it" is an instruction, not a correction.
    negated = any(k in NEGATIONS and k != "no" for k in span)
    # A negated false start that ends right on "no wait" / "I mean": the
    # speaker took it back and restarted ("I do not want blue no wait green").
    if negated and len(span) >= 3 and tuple(span[-2:]) in {("no", "wait"), ("wait", "no"), ("i", "mean")}:
        return True
    if _takeback_cut(keys, i1, i2, strict=negated) and (
            not negated or (i2 < len(keys) and keys[i2] == span[0])):
        return True
    # A false start: the speaker restarts with the same word ("we have we
    # need to fix", "build an build a", "before that before starting that").
    # Never across a negation: "I don't I do" is a reversal, not a restart.
    # The aligner may keep the first copy instead: "we [have we] need". A
    # restart may open with spoken glue: "okay before that before starting".
    core = span
    while len(core) > 1 and core[0] in DISCOURSE:
        core = core[1:]
    # At most two words: "fix the header fix the footer" and "send to Alice
    # then send to Bob" are two items, not a restart.
    # Besides the restarted word, only function words go: "we [have] we need",
    # "build [an] build a"; "buy milk buy eggs" is two items.
    light = STOP | {"that", "this"}
    if len(core) == 2 and not any(k in NEGATIONS for k in span) and (
            (i2 < len(keys) and keys[i2] == core[0] and all(k in light for k in core[1:]))
            or (i1 > 0 and keys[i1 - 1] == core[-1] and len(core) >= 2
                and all(k in light for k in core[:-1]))):
        return True
    # A stutter is this word next to the copy that stays. The aligner may
    # drop either the first or the second copy.
    if len(span) == 1 and _stutter_at(keys, i1):
        return True
    # A restart said again word for word ("what is the what is the current
    # situation"): the copy that stays says it all, so the meaning can't
    # change. Never a span with a number in it ("1 2 3 1 2 3" is a code).
    n = len(span)
    if 2 <= n <= 6 and not any(k in NUMBER or any(c.isdigit() for c in k) for k in span) and (
            keys[i2:i2 + n] == span or (i1 >= n and keys[i1 - n:i1] == span)):
        return True
    return False


def _discourse_cut(span: list[str], model: str, mw: list, j: int,
                   raw_keys: list[str] | None = None, i2: int = 0) -> bool:
    """One or two words of spoken glue, dropped where the model's sentence
    ends or begins: "and" before "Also,", "okay" after "fix it."."""
    if not span or len(span) > 2 or not all(k in DISCOURSE for k in span):
        return False
    raw_keys = raw_keys or []
    if span[-1] == "so" and not (i2 < len(raw_keys) and raw_keys[i2] in CLAUSE_STARTS):
        return False
    # "that's okay", "oh yeah": in a short take the tag is the message.
    if j == len(mw) and len(raw_keys) <= 3:
        return False
    gap = model[mw[j - 1].end:mw[j].start if j < len(mw) else len(model)] if j > 0 else ""
    ends_before = j == 0 or re.search(r"[.!?…:]", gap) is not None
    starts_after = j < len(mw) and mw[j].surface[:1].isupper()
    return ends_before and (starts_after or (j == len(mw) and all(k in TAGS for k in span)))


_CONTRACTION = re.compile(r"['’](d|ll|re|ve|m|s|t)$", re.I)


def _lost_apostrophe(raw: "Tok", model: "Tok") -> bool:
    return bool(_CONTRACTION.search(raw.surface)) and not re.search(r"['’]", model.surface)


def _drops_contraction(raw: list, model: list) -> bool:
    """A contraction the speaker said is gone from the model's words:
    "I'd like" -> "I like", "I'll check" -> "I check"."""
    said = {t.surface.lower().replace("’", "'") for t in raw if _CONTRACTION.search(t.surface)}
    kept = {t.surface.lower().replace("’", "'") for t in model}
    return bool(said - kept)


def insert_ok(keys: list[str]) -> bool:
    return bool(keys) and all(k in ARTICLES for k in keys)


def _meaning_flip(a: str, b: str) -> bool:
    short, long_ = (a, b) if len(a) <= len(b) else (b, a)
    return any(long_ == p + short and len(p) < len(long_) for p in FLIP_PREFIX)


def _ratio(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    return difflib.SequenceMatcher(a=a, b=b).ratio()


def _negation_count(keys: list[str]) -> int:
    return sum(1 for k in keys if k in NEGATIONS)


def _digits_in(s: str) -> str:
    return "".join(c for c in s if c.isdigit())


def _parse_cardinal(words_list: list[str]) -> int | None:
    """Parse an English cardinal phrase ('three hundred twenty five' -> 325)."""
    toks = [w for w in words_list if w != "and"]
    if not toks:
        return None
    total = 0
    current = 0
    saw_any = False
    # "zero"/"oh" is a digit, not a quantity: "four zero" is 40 (digit by
    # digit, below), never 4.
    if len(toks) > 1 and any(w in ("zero", "oh", "o") for w in toks):
        return None
    for w in toks:
        if w in _ONES_VAL:
            if current % 10 != 0 and current < 100 and w != "zero":
                return None
            if current >= 10 and current < 20:
                return None
            current += _ONES_VAL[w]
            saw_any = True
        elif w in _TENS_VAL:
            if current % 100 != 0:
                return None
            current += _TENS_VAL[w]
            saw_any = True
        elif w == "hundred":
            if current == 0:
                current = 100
            elif current < 100:
                current *= 100
            else:
                return None
            saw_any = True
        elif w in _SCALE_VAL:
            scale = _SCALE_VAL[w]
            if current == 0:
                current = 1
            total += current * scale
            current = 0
            saw_any = True
        else:
            return None
    return total + current if saw_any else None


def _parse_grouped_digits(words_list: list[str]) -> str | None:
    """Parse spoken digit/pair runs ('three four three' -> '343', 'nineteen eighty four' -> '1984')."""
    toks = [w for w in words_list if w != "and"]
    if not toks:
        return None
    parts: list[str] = []
    i = 0
    while i < len(toks):
        w = toks[i]
        if w in _TENS_VAL and i + 1 < len(toks) and toks[i + 1] in _ONES_VAL and 1 <= _ONES_VAL[toks[i + 1]] <= 9:
            parts.append(str(_TENS_VAL[w] + _ONES_VAL[toks[i + 1]]))
            i += 2
        elif w in _TENS_VAL:
            parts.append(str(_TENS_VAL[w]))
            i += 1
        elif w in _ONES_VAL:
            parts.append(str(_ONES_VAL[w]))
            i += 1
        else:
            return None
    # "two fifty" is 250, 2.50 or 2:50 depending on what is meant: a single
    # digit followed by a two-digit group stays in words. Digit by digit
    # ("three four three") and year-like ("nineteen eighty four") are clear.
    if len(parts) > 1 and len(parts[0]) == 1 and any(len(x) > 1 for x in parts[1:]):
        return None
    return "".join(parts) if parts else None


def _spoken_number_forms(raw_keys: list[str]) -> set[str]:
    """Return all exact digit-string forms a spoken number phrase legitimately represents."""
    if not raw_keys:
        return set()
    sep_idx = [i for i, k in enumerate(raw_keys) if k in ("point", "dot")]
    if sep_idx:
        if len(sep_idx) > 3:
            return set()
        segs: list[list[str]] = []
        prev = 0
        for idx in sep_idx:
            segs.append(raw_keys[prev:idx])
            prev = idx + 1
        segs.append(raw_keys[prev:])
        if any(not s for s in segs):
            return set()
        combos: set[str] | None = None
        for seg in segs:
            seg_forms = _spoken_number_forms(seg)
            if not seg_forms:
                return set()
            # "one point five" is 1.5, never 15.
            combos = seg_forms if combos is None else {c + "." + f for c in combos for f in seg_forms}
        return combos or set()
    forms: set[str] = set()
    val = _parse_cardinal(raw_keys)
    if val is not None:
        forms.add(str(val))
    grp = _parse_grouped_digits(raw_keys)
    if grp is not None:
        forms.add(grp)
    return forms


def _num_shape(keys: list[str]) -> str:
    return "".join(c for k in keys for c in k if c.isdigit() or c in ".:-")


def _shape_changed(raw_keys: list[str], model_keys: list[str]) -> bool:
    """A sign or separator went in, out or moved: 1.25 -> 125, -5 -> 5."""
    a, b = _num_shape(raw_keys), _num_shape(model_keys)
    # "3.30" written as a clock time, "3:30", is the same time.
    a = re.sub(r"(?<!\d)(\d{1,2})\.([0-5]\d)(?!\d)", r"\1:\2", a) if ":" in b else a
    return any(c in ".:-" for c in a + b) and a != b


def _identifier_digits_ok(raw_keys: list[str], model_keys: list[str]) -> bool:
    if len(model_keys) != 1 or len(raw_keys) < 2:
        return False
    identifier = model_keys[0]
    if not re.fullmatch(r"[a-z][a-z0-9]*\d[a-z0-9]*", identifier.replace("-", "")):
        return False
    # "e c two" -> "EC2" is the same letters and digit, with no word
    # inferred from similarity. Other number conversions have their own rules.
    return "".join(str(_ONES_VAL[k]) if k in _ONES_VAL and k != "o" else k
                   for k in raw_keys) == identifier.replace("-", "")


def _number_ok(raw_keys: list[str], model_keys: list[str]) -> bool:
    if not raw_keys or not model_keys:
        return False
    if not any(k in NUMBER for k in raw_keys):
        return False
    if not all(k in NUMBER or k == "and" for k in raw_keys):
        return False
    if not all(re.fullmatch(r"\d+(?:[.:]\d+)*", k) for k in model_keys):
        return False
    want = "".join(model_keys)
    forms = _spoken_number_forms(raw_keys)
    return want in forms


def _list_ok(raw_keys: list[str], model_keys: list[str]) -> bool:
    if len(model_keys) != 1 or not re.fullmatch(r"\d+", model_keys[0]):
        return False
    if len(raw_keys) == 1 and raw_keys[0] in _LONE_ORDINAL:
        return str(_LONE_ORDINAL[raw_keys[0]]) == model_keys[0]
    if not (len(raw_keys) == 2 and raw_keys[0] in LIST_LEADS and raw_keys[1] in ORDINALS):
        return False
    return str(_ORDINAL_VAL[raw_keys[1]]) == model_keys[0]


def _undoes_pair(raw_keys: list[str], model_keys: list[str], pairs: list[tuple[str, str]]) -> bool:
    """True when the raw span is the meant form and the model went back to heard."""
    heard = " ".join(model_keys)
    raw_flat = "".join(raw_keys)
    for h, meant in pairs:
        if h != heard:
            continue
        meant_keys = [t.key for t in tokens(meant)]
        if meant_keys and "".join(meant_keys) == raw_flat:
            return True
    return False


def _dict_ok(raw_keys: list[str], model_keys: list[str], pairs: list[tuple[str, str]]) -> bool:
    heard = " ".join(raw_keys)
    model_flat = "".join(model_keys)
    model_phrase = " ".join(model_keys)
    for h, meant in pairs:
        if h != heard:
            continue
        meant_keys = [t.key for t in tokens(meant)]
        if "".join(meant_keys) == model_flat or " ".join(meant_keys) == model_phrase:
            return True
    return False


def _contraction_expansion(raw_keys: list[str], model_keys: list[str]) -> bool:
    """it's -> it is, we're -> we are. The prompt keeps the contraction."""
    return len(raw_keys) == 1 and len(model_keys) >= 2 and all(k in STOP for k in model_keys)


def screen_terms_from_env() -> frozenset[str]:
    raw = os.environ.get("PP_SCREEN_TERMS", "")
    terms = set()
    for part in re.split(r"[^A-Za-z0-9]+", raw):
        k = part.lower()
        if len(k) >= 3 and k not in STOP and k not in GENERIC:
            terms.add(k)
    for t in vocab_terms():
        k = re.sub(r"[^a-z0-9]", "", t.lower())
        if len(k) >= 3 and k not in STOP:
            terms.add(k)
    return frozenset(terms)


def extract_screen_terms(text: str, limit: int = 80) -> str:
    seen: list[str] = []
    seen_set: set[str] = set()
    for part in re.split(r"[^A-Za-z0-9_.-]+", text):
        for sub in re.split(r"[_.-]+", part):
            k = re.sub(r"[^a-z0-9]", "", sub.lower())
            if len(k) >= 3 and k not in STOP and k not in GENERIC and k not in seen_set and not k.isdigit():
                seen_set.add(k)
                seen.append(k)
        whole = re.sub(r"[^a-z0-9]", "", part.lower())
        if len(whole) >= 4 and whole not in STOP and whole not in GENERIC and whole not in seen_set and not whole.isdigit():
            seen_set.add(whole)
            seen.append(whole)
    return " ".join(seen[-limit:])


# ── Clipboard terms (2026-11-30) ─────────────────────────────────────────
# A cloud provider gets the words of a fresh copy that can be spelled wrong,
# not the copy: names, identifiers, hosts, file names, capitalised and rare
# words, and any copied word that sounds like a word in the take.

_URL_RE = re.compile(r"(?i)\b(?:https?://|www\.)[^\s<>\"'`]+")
_EMAIL_RE = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")
_TERM_WORD = re.compile(r"[^\W_][\w'’]*(?:[.\-/][^\W_][\w'’]*)*")
_CLIP_TERM_MAX = 40


def _random_looking(s: str) -> bool:
    """An id or token, not a word: long, and letters and digits mixed through it."""
    flips = sum(1 for a, b in zip(s, s[1:]) if a.isdigit() != b.isdigit())
    return len(s) >= 10 and (flips >= 3 or (sum(c.isdigit() for c in s) >= 4 and sum(c.isalpha() for c in s) >= 4))


def _is_identifier(w: str) -> bool:
    core = w.strip(".-/'’")
    if len(core) < 2 or core.isdigit():
        return False
    if re.search(r"[a-z][A-Z]|[A-Z]{2,}[a-z]", core):             # camelCase, PascalCase, tRPC, JSONParser
        return True
    if re.search(r"[A-Za-z]_|_[A-Za-z]", core):                    # snake_case
        return True
    if re.search(r"[A-Za-z]-[A-Za-z]", core) and core.lower() == core and core.count("-") >= 1 \
            and not re.fullmatch(r"[a-z]+-[a-z]+", core):          # ingress-nginx-controller, not well-known
        return True
    if re.search(r"[A-Za-z]\d|\d[A-Za-z]", core) and not re.fullmatch(r"\d+(?:st|nd|rd|th|am|pm|s)", core.lower()):
        return True                                                # gpt-4o, v11, ES2022
    if re.fullmatch(r"[A-Z]{2,}", core) and core not in ("OK", "AM", "PM"):
        return True                                                # SQL, JP
    return False


def _clip_segments(token: str) -> list[str]:
    """A path or dotted name and the parts of it a speaker would say."""
    parts = [p for p in re.split(r"[/\\]+", token) if p and p not in (".", "..", "~")]
    out = []
    for p in parts:
        p = p.strip(".:,;")
        if not p or _random_looking(p) or len(p) > 48 or p.lower() in GENERIC:
            continue
        out.append(p)
        stem = re.sub(r"\.[A-Za-z0-9]{1,5}$", "", p)
        if stem != p and len(stem) >= 3:
            out.append(stem)
    return out


def clipboard_terms(text: str, heard: str = "", limit: int = _CLIP_TERM_MAX) -> str:
    """The terms of a copy, comma-separated, in the order they appear."""
    if not text or not text.strip() or looks_like_password(text):
        return ""
    for pat, rep_ in _SECRET:
        text = pat.sub(rep_, text)
    text = text.replace("[redacted]", " ")
    out: list[str] = []
    seen: set[str] = set()

    def add(t: str) -> None:
        t = t.strip(" \t\n.,;:!?\"'`()[]{}<>‘’“”")
        k = t.lower()
        if len(t) < 2 or k in seen or k in STOP or t.isdigit() or _random_looking(t.replace("-", "")):
            return
        seen.add(k)
        out.append(t)

    for m in _URL_RE.finditer(text):
        url = m.group(0).rstrip(".,;:)]}")
        rest = re.sub(r"(?i)^(?:https?://)?(?:www\.)?", "", url)
        host, _, path = rest.partition("/")
        host = host.split("@")[-1].split(":")[0]
        add(host)
        labels = host.split(".")
        if len(labels) >= 2 and len(labels[-2]) >= 3:
            add(labels[-2])                                        # supabase.com -> supabase
        for seg in _clip_segments(path.split("?")[0].split("#")[0])[:6]:
            for piece in re.split(r"[-_.]", seg) if not _is_identifier(seg) else [seg]:
                # Ids in a link (a document's, a room's) are nothing to spell.
                if len(piece) >= 3 and not re.search(r"\d", piece) and piece.lower() not in GENERIC:
                    add(piece)
    text = _URL_RE.sub(" ", text)
    for m in _EMAIL_RE.finditer(text):
        add(m.group(0))
        for piece in re.split(r"[._+-]", m.group(0).split("@")[0]):
            if len(piece) >= 3 and piece.isalpha():
                add(piece.capitalize())
    text = _EMAIL_RE.sub(" ", text)

    import shuush_format as fmt
    common = fmt._common()
    sentences = re.split(r"(?<=[.!?:])\s+|\n+", text)
    for sent in sentences:
        words = list(_TERM_WORD.finditer(sent))
        i = 0
        while i < len(words):
            w = words[i].group(0).rstrip("'’")
            low = w.lower()
            if "/" in w or "\\" in w or re.search(r"\.[A-Za-z]{1,5}$", w):
                for seg in _clip_segments(w):
                    add(seg)
                i += 1
                continue
            if w[:1].isupper() and not re.search(r"[_.]", w):
                # A run of capitalised words is one name ("Blue Harbor Logistics", "JP Morgan").
                j = i + 1
                while j < len(words) and words[j].group(0)[:1].isupper() and j - i < 4 \
                        and sent[words[j - 1].end():words[j].start()].strip() == "":
                    j += 1
                run = [x.group(0).rstrip("'’") for x in words[i:j]]
                # A sentence's first word is capitalised anyway: a term only
                # when it is not an everyday word, or starts a longer name.
                if i == 0 and len(run) == 1 and (not common or run[0].lower() in common) and not _is_identifier(run[0]):
                    run = []
                if len(run) > 1:
                    add(" ".join(run))
                for r in run:
                    add(r)
                i = j
                continue
            if _is_identifier(w):
                add(w)
                i += 1
                continue
            if common and len(low) >= 3 and low not in common and low.isalpha():
                add(w)                                             # debounce, kubectl, webhook
            i += 1
    # A copied word that sounds like what was said ("heater section" said,
    # "hero section" copied; "tail wind" said, "Tailwind" copied), or is
    # what was said in other letters ("drizzle" said, "Drizzle" copied).
    if heard:
        said = [t.key for t in tokens(heard)]
        said_set = {k for k in said if len(k) >= 3 and k not in STOP}
        said_pairs = {a + b for a, b in zip(said, said[1:])}
        copied = [m.group(0) for m in re.finditer(r"[A-Za-z][A-Za-z'’]+", text)]
        ckeys = [re.sub(r"[^a-z0-9]", "", w.lower()) for w in copied]
        for i, (w, k) in enumerate(zip(copied, ckeys)):
            if len(k) < 3 or k in STOP:
                continue
            if k in said_pairs or (k in said_set and w != w.lower() and (not common or k not in common)):
                add(w)
                continue
            if k in said_set:
                continue
            if any(abs(len(x) - len(k)) <= 3 and _ratio(x, k) >= 0.7 for x in said_set | said_pairs):
                add(w)
                continue
            # One word of a two-word phrase misheard, the other said as is.
            for j in range(len(said) - 1):
                a, b = said[j], said[j + 1]
                nk = ckeys[i + 1] if i + 1 < len(ckeys) else ""
                pk = ckeys[i - 1] if i > 0 else ""
                if (nk and nk == b and b not in STOP and _ratio(a, k) >= 0.55) \
                        or (pk and pk == a and a not in STOP and _ratio(b, k) >= 0.55):
                    add(f"{w} {copied[i + 1]}" if nk == b else f"{copied[i - 1]} {w}")
                    break
    if len(out) > limit:
        out = out[:limit]
    return ", ".join(out)


def _screen_or_vocab_ok(raw_keys: list[str], model_keys: list[str]) -> bool:
    a, b = "".join(raw_keys), "".join(model_keys)
    if not a or not b or len(b) < 3 or _meaning_flip(a, b):
        return False
    da, db = _digits_in(a), _digits_in(b)
    if (da and db and da != db) or _shape_changed(raw_keys, model_keys):
        return False
    if b not in screen_terms_from_env():
        return False
    return _ratio(a, b) >= 0.55


def replace_ok(raw_keys: list[str], model_keys: list[str], pairs: list[tuple[str, str]]) -> bool:
    if not raw_keys or not model_keys:
        return False
    if "".join(raw_keys) == "".join(model_keys):
        return not _undoes_pair(raw_keys, model_keys, pairs)
    # Never let a replacement flip polarity ("can't" -> "can", "don't" -> "do", "isn't" -> "is").
    if _negation_count(raw_keys) != _negation_count(model_keys):
        return False
    # "gonna" stays "gonna" even when the aligner bundles it with a neighbor
    # ("we're gonna" -> "we are going").
    if "gonna" in raw_keys and "gonna" not in model_keys:
        return False
    # The model is not allowed to put a sure name back to the mishearing.
    if _undoes_pair(raw_keys, model_keys, pairs):
        return False
    if _contraction_expansion(raw_keys, model_keys):
        return False
    if _dict_ok(raw_keys, model_keys, pairs):
        return True
    if _number_ok(raw_keys, model_keys) or _list_ok(raw_keys, model_keys):
        return True
    if len(raw_keys) == len(model_keys) == 1 and re.fullmatch(r"\d{1,2}\.[0-5]\d", raw_keys[0]):
        if model_keys[0] == raw_keys[0].replace(".", ":"):
            return True
    # The heard text was formatted before the model saw it ("1." for
    # "first"): the model writing the spoken word back is the speaker's word.
    if len(raw_keys) == 1 and len(model_keys) == 1 and raw_keys[0].isdigit() and \
            str(_LONE_ORDINAL.get(model_keys[0], "")) == raw_keys[0]:
        return True
    if _screen_or_vocab_ok(raw_keys, model_keys):
        return True
    return _identifier_digits_ok(raw_keys, model_keys)


def neutralize_tags(text: str) -> str:
    """Prevent reserved XML prompt tags inside screen/draft/clipboard/dictation from breaking framing."""
    if not text or "<" not in text:
        return text
    return _RESERVED_TAG_RE.sub(r"‹\1", text)


def is_trivial(text: str, hints: str = "", title_pair: str = "") -> bool:
    """Two words with nothing for a model to fix: no filler, glue word,
    stutter or known mishearing. "Apple Music" and "New thread" went to the
    LLM and came back unchanged (~300 ms each). Three-word commands still go:
    "erase a PR" -> "raise a PR" needs it."""
    keys = [t.key for t in tokens(text)]
    if not keys or len(keys) > 2 or hints or title_pair:
        return False
    if any(_filler_word(k) or k in DISCOURSE for k in keys) or _contains_marker(keys):
        return False
    return all(a != b for a, b in zip(keys, keys[1:]))


def skip_clean(text: str, hints: str = "", title_pair: str = "", mode: str = "default") -> bool:
    """shuush_speed hook: a take that is already clean skips the model."""
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    import shuush_speed

    return shuush_speed.skip_clean(text, hints, title_pair, mode)


def is_numbers_only(text: str) -> bool:
    """True when text contains digits/punctuation only (no letters), so an LLM rewrite only risks corruption."""
    s = (text or "").strip()
    return bool(s) and any(c.isdigit() for c in s) and not any(c.isalpha() for c in s)


# Words that take back what came just before. A span the model cut may lose
# a number only when one of these is in it or right after it ("five, no, make
# it ten"); a negation follows the stricter rules in output_invariants_ok.
_QUANTITY_CUES = (*MARKERS, ("sorry",), ("no",), ("make", "it"), ("make", "that"), ("rather",))
_LIST_MARK = re.compile(r"(?m)^([ \t]*)(?:[-*•][ \t]+)?\d{1,2}[.)](?=[ \t])")
_FRACTION = {"half": ".5", "quarter": ".25"}
_THOUSANDS = re.compile(r"(?<=\d),(?=\d{3}\b)")
_LONE = (["one"], ["oh"], ["o"])


def _has_cue(keys: list[str], cues: tuple) -> bool:
    return any(tuple(keys[k:k + len(c)]) == c for c in cues for k in range(len(keys) - len(c) + 1))


def _quantities(keys: list[str], i1: int, i2: int) -> list[tuple[frozenset, bool]]:
    """Each number in keys[i1:i2] as (the ways it may be written, optional).
    A lone "one" may be a pronoun, so it may go; "number two" is a list
    marker, not a quantity."""
    out: list[tuple[frozenset, bool]] = []
    i = i1
    while i < i2:
        k = keys[i]
        lead = keys[i - 1] if i else ""
        if k in NUMBER and k not in ("point", "dot"):
            j = i
            while j < i2 and (keys[j] in NUMBER or (keys[j] == "and" and j + 1 < i2 and keys[j + 1] in NUMBER)):
                j += 1
            while j > i + 1 and keys[j - 1] in ("point", "dot"):
                j -= 1
            run = keys[i:j]
            if lead not in LIST_LEADS:
                forms = set(_spoken_number_forms(run)) or {" ".join(run)}
                if keys[j:j + 2] == ["and", "a"] and j + 2 < len(keys) and keys[j + 2] in _FRACTION:
                    forms |= {f + _FRACTION[keys[j + 2]] for f in list(forms) if f.isdigit()}
                out.append((frozenset(forms), run in _LONE))
            i = j
            continue
        if lead not in LIST_LEADS:
            for found in re.findall(r"\d+(?:[.:]\d+)*", k.replace(",", "")):
                out.append((frozenset({found}), False))
        i += 1
    return out


def _unmatched(a: list[tuple[frozenset, bool]], b: list[tuple[frozenset, bool]]) -> tuple[list, list]:
    left = list(b)
    lost = []
    for forms, optional in a:
        hit = next((n for n, (other, _) in enumerate(left) if forms & other), None)
        if hit is None:
            if not optional:
                lost.append(forms)
        else:
            left.pop(hit)
    return lost, [forms for forms, optional in left if not optional]


def _taken_back(rk: list[str], i1: int, i2: int) -> bool:
    """A cue inside the cut, or right after it, and a number after the cue."""
    window = rk[i1:min(len(rk), i2 + 3)]
    return _has_cue(window, _QUANTITY_CUES) and bool(_quantities(rk, i1 + 1, len(rk)))


# "Actually" alone is a word ("it's not actually broken"); "no, make it ten"
# takes a number back.
_NEGATION_MARKERS = (*(m for m in MARKERS if m != ("actually",)), ("no", "make", "it"), ("no", "make", "that"))


def _restates(before: list[str], after: list[str]) -> bool:
    """The model kept part of a cut span, maybe as digits: "five no make it
    ten" -> "10". Every word it kept was said in the span."""
    said = {f for forms, _ in _quantities(before, 0, len(before)) for f in forms}
    return all(k in before or k in said for k in after)


def _negation_cut_ok(raw: str, rw: list, rk: list[str], i1: int, i2: int) -> bool:
    """A cut that loses a negation is the speaker taking it back."""
    before = rk[i1:i2]
    cut = raw[rw[i1].start:rw[i2 - 1].end]
    if re.search(r"[.!?]\s+|\n\s*\n", cut):
        return False
    # "No, actually use the cache": the opening "no" answers, it negates nothing.
    if before[:2] == ["no", "actually"] and _negation_count(before) == 1 and i1 == 0:
        return True
    # "No" in "no wait" is not a rejection. Losing another negation takes a
    # restart of that clause right after the marker ("I don't want, scratch
    # that, I want ...").
    marker = next(((k, k + len(m)) for k in range(len(before)) for m in _NEGATION_MARKERS
                   if tuple(before[k:k + len(m)]) == m), None)
    if marker is not None:
        begin, end = marker
        if not _negation_count(before[:begin] + before[end:]):
            return True
        restart = (before[end:] + rk[i2:i2 + 2])[:2]
        if (len(restart) == 2 and restart[0] in CLAUSE_STARTS
                and restart[1] in {"am", "is", "are", "do", "does", "did", "want", "will", "was",
                                   "can", "could", "should", "would", "have", "has", "need"}):
            return True
    # "two, no, three": a bare "no" between two numbers corrects the first.
    if (before[-1] == "no" and not _negation_count(before[:-1]) and _quantities(before, 0, len(before) - 1)
            and _quantities(rk, i2, min(len(rk), i2 + 2))):
        return True
    # "not not": one copy of a stutter.
    return len(before) == 1 and before[0] in NEGATIONS and (
        rk[max(0, i1 - 1):i1] == before or rk[i2:i2 + 1] == before)


def output_invariants_ok(raw: str, out: str) -> bool:
    """_invariants_ok against the heard text, or against one reading of a
    self-correction in it ("thirty seconds, make that forty five" may lose
    its 30) that takes back no negation."""
    if _invariants_ok(raw, out):
        return True
    return any(_invariants_ok(reading, out)
               for reading in _closest_readings(raw, tokens(out), keep_negations=True))


def _invariants_ok(raw: str, out: str) -> bool:
    """Whole-output faithfulness, judged span by span against the heard text.

    1. A negation may change only where the speaker took the words back: a
       cut with a take-back marker in it, a "no, actually" opening, or one
       copy of a stutter. A marker elsewhere in the take does not count.
    2. A number may not change, appear or go, except in a cut the speaker
       took back ("five, no, make it ten"). Digits and words for the same
       number are the same number; list markers are layout.
    3. The model may not add first-person words ("Sure, I can help").
    """
    raw = _THOUSANDS.sub("", raw)
    rw = tokens(raw)
    mw = tokens(_THOUSANDS.sub("", _LIST_MARK.sub(r"\1", out)))
    rk, ok = [t.key for t in rw], [t.key for t in mw]
    if not rk or not ok:
        return bool(ok)
    negations = any(k in NEGATIONS for k in rk + ok)
    numbers = any(k in NUMBER or any(c.isdigit() for c in k) for k in rk + ok)
    if negations or numbers:
        sm = difflib.SequenceMatcher(a=rk, b=ok, autojunk=False)
        for op, i1, i2, j1, j2 in sm.get_opcodes():
            if op == "equal":
                continue
            before, after = rk[i1:i2], ok[j1:j2]
            if negations and _negation_count(before) != _negation_count(after):
                cut = op == "delete" or (op == "replace" and _restates(before, after))
                if not cut or not _negation_cut_ok(raw, rw, rk, i1, i2):
                    return False
            if numbers:
                lost, added = _unmatched(_quantities(rk, i1, i2), _quantities(ok, j1, j2))
                if added or (lost and not _taken_back(rk, i1, i2)):
                    return False
    raw_fp = sum(1 for k in rk if k in FIRST_PERSON)
    out_fp = sum(1 for k in ok if k in FIRST_PERSON)
    return out_fp <= raw_fp


_SINGULAR = frozenset({"he", "she", "it", "this", "that", "there"})
_PLURAL = frozenset({"you", "we", "they", "these", "those"})
_AGREEMENT = ({"is", "are"}, {"has", "have"}, {"does", "do"}, {"was", "were"})
_AFTER_WHETHER = frozenset({"i", "you", "we", "they", "he", "she", "it", "this", "that", "to", "or"})


def _grammar_repair(raw: list[str], i: int, before: list[str], after: list[str]) -> bool:
    """One closed-class word, repaired where the words around it decide it:
    agreement with the subject right before it ("they is" -> "they are"),
    a/an before the next word, "weather" -> "whether" before a clause, and
    "then" -> "than" after a comparative."""
    if len(before) != 1 or len(after) != 1:
        return False
    old, new = before[0], after[0]
    prev = raw[i - 1] if i else ""
    nxt = raw[i + 1] if i + 1 < len(raw) else ""
    if {old, new} in _AGREEMENT:
        if new in ("is", "has", "does", "was"):
            return prev in _SINGULAR
        if new == "were":
            return prev in _PLURAL
        return prev in _PLURAL or (prev == "i" and new in ("have", "do"))
    if {old, new} == {"a", "an"} and nxt[:1].isalpha():
        vowel = nxt[0] in "aeiou" and not re.match(r"u[bcfhjkqrstn][aeiou]|one|eu|uni", nxt)
        return (new == "an") == vowel
    if (old, new) == ("weather", "whether"):
        return nxt in _AFTER_WHETHER
    if (old, new) == ("then", "than"):
        return prev in ("more", "less", "rather", "other", "fewer") or (
            len(prev) > 4 and prev.endswith("er") and prev not in ("never", "after", "under", "over", "either",
                                                                  "whether", "together", "ever", "later"))
    return False


def _piece_ok(raw_keys: list[str], model_keys: list[str], pairs: list[tuple[str, str]],
              raw_all: list[str], abs_i: int) -> bool:
    if not model_keys:
        return delete_ok(raw_all, abs_i, abs_i + len(raw_keys))
    if not raw_keys:
        return insert_ok(model_keys)
    return replace_ok(raw_keys, model_keys, pairs) or _grammar_repair(raw_all, abs_i, raw_keys, model_keys)


def _cover(raw_keys: list[str], model_keys: list[str], pairs: list[tuple[str, str]],
           raw_all: list[str], i0: int, j0: int) -> list[tuple] | None:
    """Split one rejected replace into smaller repairs that each pass.

    "number two Grog" -> "2. Groq" is one opcode. The list marker and the
    name are each fine; together they match no rule, so the name was put
    back. A cover is used only when every piece is allowed. A paraphrase
    that cannot be split that way is still put back whole.
    """
    n, m = len(raw_keys), len(model_keys)
    if n > 6 or m > 6:
        return None
    dp: list[list[list | None]] = [[None] * (m + 1) for _ in range(n + 1)]
    dp[0][0] = []
    for i in range(n + 1):
        for k in range(m + 1):
            if dp[i][k] is None:
                continue
            for di in range(0, n - i + 1):
                for dk in range(0, m - k + 1):
                    if di == 0 and dk == 0:
                        continue
                    if i == 0 and k == 0 and di == n and dk == m:
                        continue
                    if not _piece_ok(raw_keys[i:i + di], model_keys[k:k + dk], pairs, raw_all, i0 + i):
                        continue
                    if dp[i + di][k + dk] is None:
                        dp[i + di][k + dk] = dp[i][k] + [(i, di, k, dk)]
    steps = dp[n][m]
    if not steps:
        return None
    pieces = []
    for i, di, k, dk in steps:
        if dk:
            pieces.append(("m", j0 + k, j0 + k + dk))
    return pieces


def _glue(prev: str, nxt: str) -> str:
    if not prev:
        return nxt
    if not nxt:
        return prev
    if prev[-1].isspace() or nxt[0].isspace():
        return prev + nxt
    # The gap after a word is ":\n" or ". ", already attached to the next span.
    if nxt[0] in ".,!?;:)]}" or prev[-1] in "([{\"'":
        return prev + nxt
    return prev + " " + nxt


def _stitch(raw: str, rw: list[Tok], model: str, mw: list[Tok], pieces: list[tuple]) -> str:
    out = ""
    restored_lead = False
    trim_next_punct = False
    trim_next_comma = False
    for idx, (kind, a, b) in enumerate(pieces):
        if kind == "m":
            if a >= b:
                continue
            left = 0 if a == 0 else mw[a - 1].end
            right = len(model) if b == len(mw) else mw[b - 1].end
            # A span that ends before the last token must not swallow the next
            # token. right is the end of this span's last word; the gap after
            # it belongs to the next span (its leading gap). When this span
            # runs to the end, include the closing punctuation.
            if b != len(mw):
                right = mw[b - 1].end
            chunk = model[left:right]
            # Words restored after the model's last word: its closing
            # punctuation goes after them (added at the end), not before.
            if b == len(mw) and idx + 1 < len(pieces):
                chunk = re.sub(r"[.!?…]+\s*$", "", chunk)
            if trim_next_comma:
                trim_next_comma = False
                chunk = re.sub(r"^[,;]\s*", " ", chunk)
            if trim_next_punct:
                trim_next_punct = False
                chunk = re.sub(r"^[.!?…]+\s*", "", chunk)
                if re.match(r"[A-Z][a-z]", chunk) and chunk.split()[0] != "I" \
                        and re.search(r"(?<![A-Za-z])" + re.escape(chunk.split()[0].lower().strip(".,;:!?")) + r"(?![A-Za-z])", raw):
                    chunk = chunk[0].lower() + chunk[1:]
        else:
            if a >= b:
                continue
            # A restored span keeps its words, not its filler sounds: the
            # model cut "um so", the gate put "so" back, and "um" came too
            # (2026-11-17).
            keep = [t for t in rw[a:b] if not _filler_word(re.sub(r"[^a-z0-9']", "", t.surface.lower()))]
            if not keep:
                continue
            chunk = raw[keep[0].start:keep[-1].end] if len(keep) == b - a else " ".join(t.surface for t in keep)
            restored_lead = restored_lead or not out
            # The model's comma where the word was: a restored conjunction
            # takes its place ("Apples, oranges" -> "Apples and oranges"); any
            # other restored word goes after it.
            if out and idx + 1 < len(pieces) and pieces[idx + 1][0] == "m":
                na = pieces[idx + 1][1]
                if 0 < na < len(mw) and re.match(r"^\s*[,;]", model[mw[na - 1].end:mw[na].start]):
                    if keep[-1].key not in ("and", "or", "but", "nor"):
                        out = out.rstrip() + model[mw[na - 1].end:mw[na].start].strip()[0]
                    trim_next_comma = True
            # If the next model chunk starts with sentence-ending punctuation
            # (e.g. model dropped "and" in "do this and also" -> "do this. Also"),
            # keep the period before the restored word instead of after it.
            if kind == "d" and out and idx + 1 < len(pieces) and pieces[idx + 1][0] == "m":
                na, nb = pieces[idx + 1][1], pieces[idx + 1][2]
                if na > 0 and na < nb:
                    gap = model[mw[na - 1].end:mw[na].start]
                    pm = re.match(r"^([.!?…]+)\s+", gap)
                    if pm and not re.search(r"[.!?…]$", out.rstrip()):
                        out = out.rstrip() + pm.group(1)
                        if chunk[:1].islower():
                            chunk = chunk[0].upper() + chunk[1:]
                        trim_next_punct = True
        # The model's sentence start, now after restored words mid-sentence:
        # its capital was only the sentence's ("um so We need").
        if kind == "m" and a == 0 and out and not re.search(r"[.!?…:]\s*$", out) \
                and re.match(r"[A-Z][a-z]", chunk) and chunk.split()[0] != "I" \
                and re.search(r"(?<![A-Za-z])" + re.escape(chunk.split()[0].lower().strip(".,;:!?")) + r"(?![A-Za-z])", raw):
            chunk = chunk[0].lower() + chunk[1:]
        out = _glue(out, chunk)
    if pieces and pieces[-1][0] in ("r", "d") and mw:
        tail = model[mw[-1].end:]
        punct = tail.strip()
        if punct and re.fullmatch(r"[.!?…]+", punct) and not re.search(r"[.!?…]$", out.rstrip()):
            out = out.rstrip() + punct
    if model[:1] and not model[:1].isspace():
        out = out.lstrip()
    # Restored words at the very start begin the sentence.
    if restored_lead and out[:1].islower():
        out = out[0].upper() + out[1:]
    return out


_STRAY_LEAD = re.compile(r"\s*[.:;,]+(?:[ \t]*\n\s*|[ \t]+)")


def strip_stray_lead(raw: str, model: str) -> str:
    """A model answer that opens with a lone ":" or "." (an empty greeting
    line, a label it left out) before the text, when the take does not."""
    m = _STRAY_LEAD.match(model or "")
    if m and model[m.end():].strip() and not re.match(r"\s*[.:;,]", raw or ""):
        return model[m.end():]
    return model


def echoes_style(raw: str, model: str, style: str | None = None) -> bool:
    """The answer copies five words running from the destination's guide
    (the <style> block) that the speaker did not say: a small model typed
    the instructions out in front of the take."""
    style = os.environ.get("PP_STYLE", "") if style is None else style
    import shuush_format as fmt
    guide = [t.key for t in tokens((fmt.STYLES.get(style) or {}).get("guide", ""))]
    if len(guide) < 5:
        return False
    def grams(keys):
        return {tuple(keys[i:i + 5]) for i in range(len(keys) - 4)}
    said = grams([t.key for t in tokens(raw)])
    return bool((grams(guide) & grams([t.key for t in tokens(model)])) - said)


def constrain(raw: str, model: str, pairs: list[tuple[str, str]] | None = None) -> str:
    """Model text, with any span that is not a real repair put back."""
    if not (model or "").strip():
        return raw
    model = strip_stray_lead(raw, model)
    if not (raw or "").strip():
        return model
    import shuush_format as fmt
    if fmt.LITERALS.findall(raw) != fmt.LITERALS.findall(model) or (fmt.is_command(raw) and raw != model):
        return raw
    # Same characters with a space gone ('"very very"in the example'): the model joined two words.
    if "".join(raw.split()) == "".join(model.split()) and len(model.split()) < len(raw.split()):
        return raw
    rw, mw = tokens(raw), tokens(model)
    if not rw or not mw:
        return model
    pair_rows = pairs_for_call(pairs)
    # A self-correction the rules left for the model: its answer stands when
    # it is a faithful cleanup of one way the correction reads.
    for reading in _closest_readings(raw, mw):
        out, faithful = _constrain(reading, tokens(reading), model, mw, pair_rows)
        if faithful:
            return out
    return _constrain(raw, rw, model, mw, pair_rows)[0]


# A take's readings are ranked by the words they share with the answer; only
# the closest few go through the span gate.
_READINGS_TRIED = 4
# How far back from a cue a correction may reach, in words.
_READING_REACH = 24


def _closest_readings(raw: str, mw: list[Tok], keep_negations: bool = False) -> list[str]:
    model_keys = {t.key for t in mw}
    found = [(r, gone) for r, gone in _readings(raw)
             if not (keep_negations and any(t.key in NEGATIONS for t in tokens(gone)))]
    found.sort(key=lambda rg: len({t.key for t in tokens(rg[0])} ^ model_keys))
    return [r for r, _ in found[:_READINGS_TRIED]]


def correction_readings(raw: str) -> list[str]:
    """The take as it reads with each self-correction resolved: the words
    after the cue in place of some words before it. "use Redis for the queue,
    I mean NATS" reads "use NATS for the queue" or "use Redis for the NATS";
    every reading keeps the new words and everything outside the clause."""
    return [r for r, _ in _readings(raw)]


def _readings(raw: str) -> list[tuple[str, str]]:
    """(reading, the words it takes back) for correction_readings."""
    import shuush_format as fmt
    readings: list[tuple[str, str]] = []
    for c0, c1, start, end, _marker in fmt.correction_cues(raw)[:3]:
        left = tokens(raw[start:c0])
        new = raw[c1:end].strip(" ,;")
        n, n_new = len(left), len(tokens(new))
        if not left or not n_new:
            continue
        rest = raw[end:]
        for p in range(max(0, n - _READING_REACH), n):
            head = raw[:start + left[p].start]
            for q in range(p + 1, n + 1):
                # A replacement in the middle of the clause is a word or a few
                # for as many: "Tuesday at noon, I mean Wednesday".
                if q < n and (n_new > 4 or q - p > n_new + 1):
                    continue
                kept = raw[start + left[q].start:c0].strip(" ,;") if q < n else ""
                gone = raw[start + left[p].start:start + left[q - 1].end]
                readings.append((head + new + (" " + kept if kept else "") + rest, gone))
    return readings


def _constrain(raw: str, rw: list[Tok], model: str, mw: list[Tok],
               pair_rows: list[tuple[str, str]]) -> tuple[str, bool]:
    """The span gate: model text with any span that is not a real repair put
    back, and whether every span passed."""
    raw_keys = [t.key for t in rw]
    raw_surfaces = [t.surface for t in rw]
    pieces: list[tuple] = []
    faithful = True
    sm = difflib.SequenceMatcher(a=raw_keys, b=[t.key for t in mw], autojunk=False)
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal":
            # Same letters, lost apostrophe: "we'll" -> "Well", "we're" -> "were".
            start = j1
            for k in range(i2 - i1):
                if _lost_apostrophe(rw[i1 + k], mw[j1 + k]):
                    if start < j1 + k:
                        pieces.append(("m", start, j1 + k))
                    pieces.append(("r", i1 + k, i1 + k + 1))
                    faithful = False
                    start = j1 + k + 1
            if start < j2:
                pieces.append(("m", start, j2))
        elif op == "delete":
            if not delete_ok(raw_keys, i1, i2, raw_surfaces) and not _discourse_cut(raw_keys[i1:i2], model, mw, j1, raw_keys, i2):
                pieces.append(("d", i1, i2))
                faithful = False
        elif op == "insert":
            keys = [t.key for t in mw[j1:j2]]
            if insert_ok(keys):
                pieces.append(("m", j1, j2))
            else:
                faithful = False
        else:
            rk, mk = raw_keys[i1:i2], [t.key for t in mw[j1:j2]]
            if _drops_contraction(rw[i1:i2], mw[j1:j2]):
                pieces.append(("r", i1, i2))
                faithful = False
            elif _piece_ok(rk, mk, pair_rows, raw_keys, i1):
                pieces.append(("m", j1, j2))
            else:
                covered = _cover(rk, mk, pair_rows, raw_keys, i1, j1)
                if covered is None:
                    pieces.append(("r", i1, i2))
                    faithful = False
                else:
                    pieces.extend(covered)
    if not pieces:
        return raw, False
    return _stitch(raw, rw, model, mw, pieces), faithful


def title_hint(raw: str, title: str) -> tuple[str, str] | None:
    """One heard-phrase -> title-token pair, or None.

    The path stays on this machine. A token that already appears in the
    dictation is not a hint, and neither is src/readme/rs.
    """
    if not title:
        return None
    keys = [t.key for t in tokens(raw)]
    best = None
    seen = []
    for part in re.split(r"[^A-Za-z0-9]+", title):
        tok = part.lower()
        if len(tok) < 4 or tok in GENERIC or tok in keys or tok in seen:
            continue
        seen.append(tok)
        for n in (1, 2, 3):
            for i in range(len(keys) - n + 1):
                span_keys = keys[i:i + n]
                # "in the readme" starts with the same letters as "inference"
                # and used to be offered as a hint. Function words do not count
                # toward the sound match. The words that do are the heard phrase.
                content = [k for k in span_keys if k not in STOP]
                if not content:
                    continue
                span = "".join(content)
                ratio = _ratio(span, tok)
                if ratio < 0.45 or (span[0] != tok[0] and ratio < 0.6):
                    continue
                cand = (abs(len(span) - len(tok)), -ratio, -len(content), " ".join(content), tok)
                if best is None or cand < best:
                    best = cand
    if best is None:
        return None
    return best[3], best[4]


def app_fields(raw: str, cls: str, title: str, with_title: bool = False) -> tuple[str, str]:
    """(PP_TITLE_PAIR value, text that goes inside <app>)."""
    hint = title_hint(raw, title)
    pair = f"{hint[0]}\t{hint[1]}" if hint else ""
    lines = []
    if cls.strip():
        lines.append(cls.strip())
    if hint:
        lines.append(f'"{hint[0]}" -> {hint[1]}')
    win = window_title(title) if with_title else ""
    if win:
        lines.append(f"window: {win}")
    return pair, "\n".join(lines)


# The window title names the chat, the thread, the document or the person
# ("Ishaan Verma - WhatsApp"): worth sending for names. Addresses, long
# numbers (phone numbers, one-time codes), secrets and the home directory
# are taken out first, and it is kept short.
_TITLE_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_TITLE_DIGITS = re.compile(r"\+?\d[\d ()-]{5,}\d")


def window_title(title: str, limit: int = 100) -> str:
    t = re.sub(r"\s+", " ", title or "").strip()
    if not t:
        return ""
    t = t.replace(str(Path.home()), "~")
    t = _TITLE_EMAIL.sub("[address]", t)
    t = _TITLE_DIGITS.sub("[number]", t)
    for pat, rep_ in _SECRET:
        t = pat.sub(rep_, t)
    if len(t) > limit:
        t = t[:limit].rsplit(" ", 1)[0] + "…"
    return neutralize_tags(t)


def redact(text: str) -> str:
    """Secrets out, prompt tags defused; whitespace kept (the field's text)."""
    for pat, rep_ in _SECRET:
        text = pat.sub(rep_, text)
    return neutralize_tags(text)


def _read_stdin() -> str:
    return sys.stdin.read()


# ── After the model (2026-11-17) ─────────────────────────────────────────
# The prompt asks for these spellings; this makes them so. A vocabulary term
# heard in another case or with its parts split ("github", "git hub",
# "kitty mux") is written the way vocabulary.txt spells it. Only exact
# letter matches (case, spaces, hyphens aside): a sound-alike stays with the
# hints and the model, where the context decides. Also runs on the raw text
# when no model answered.

VOCAB_FILE = str(CONF / "vocabulary.txt")
VOCAB_DIR = CONF / "vocabulary.d"


def _read_vocab_lines(path: Path, min_alnum: int = 3) -> list[str]:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        t = line.split("#", 1)[0].strip()
        if t and len(re.sub(r"[^0-9A-Za-z]", "", t)) >= min_alnum:
            out.append(t)
    return out


def vocab_terms(mode: str | None = None, cls: str | None = None, min_alnum: int = 3) -> list[str]:
    """Global vocabulary.txt terms plus matching per-app vocabulary.d/<scope>.txt terms."""
    cur_mode = os.environ.get("PP_MODE", "") if mode is None else mode
    cur_cls = os.environ.get("PP_APP_CLASS", "") if cls is None else cls
    out = _read_vocab_lines(Path(VOCAB_FILE), min_alnum=min_alnum)
    seen = {t.lower() for t in out}
    vdir = Path(VOCAB_FILE).parent / "vocabulary.d"
    if vdir.is_dir():
        for p in sorted(vdir.glob("*.txt")):
            if p.is_file() and scope_matches(p.stem, mode=cur_mode, cls=cur_cls):
                for t in _read_vocab_lines(p, min_alnum=min_alnum):
                    if t.lower() not in seen:
                        out.append(t)
                        seen.add(t.lower())
    return out


_COMMON: set[str] | None = None
_FALLBACK_COMMON = frozenset(
    "about after again against all also always another any around back because been before "
    "being between both build call came change check clean code come could create data day "
    "different does done down each edit error even every example file files find first fix "
    "from get give good great group hand have help here high home hooks hosts house how "
    "idea into just keep know large last left less let life line lines list little live local "
    "long look made make many may mean might mode more most move much must name need never "
    "new next night note notes nothing now number off often old once only open order other "
    "our out over own page part pass path people place plan play point post print project "
    "pull push put quick quite read real really right room run same save say see seem send "
    "set setup shell should show shush side simple since small some something soon sort sound "
    "start state still stop story study stuff such sure system take talk task tasks tell "
    "test text than that their them then there these they thing things think this those "
    "though thought three through time today together told too tool tools top try turn two "
    "under until update use used user using very want watch way ways week well went were "
    "what when where which while who why will window with without word words work working "
    "world would write wrong year years your zero pulse grog clawed".split()
)


def _common_words() -> set[str]:
    global _COMMON
    if _COMMON is None:
        _COMMON = set()
        for path in (
            "/usr/share/dict/cracklib-small",
            "/usr/share/dict/words",
            "/usr/share/dict/american-english",
            "/usr/share/dict/british-english",
        ):
            try:
                with open(path, encoding="utf-8", errors="ignore") as f:
                    words_set = {s for line in f if (s := line.strip()) and s.islower()}
                if words_set:
                    _COMMON = words_set
                    break
            except OSError:
                continue
        _COMMON |= _FALLBACK_COMMON
    return _COMMON


def finish(text: str, terms: list[str] | None = None, mode: str | None = None, cls: str | None = None) -> str:
    terms = vocab_terms(mode=mode, cls=cls) if terms is None else terms
    import shuush_format as fmt
    if fmt.LITERALS.search(text):
        return fmt.outside_literals(lambda part: finish(part, terms, mode, cls), text)
    # A term can only match where its letters run in order once spaces and
    # hyphens are gone; skip the rest before compiling a pattern for each.
    squashed = re.sub(r"[\s-]", "", text).lower()
    for term in sorted(terms, key=len, reverse=True):
        letters = re.sub(r"[^0-9A-Za-z]", "", term)
        if not letters or letters.lower() not in squashed:
            continue
        # The term's letters, with an optional space or hyphen between any two.
        body = r"[\s-]?".join(re.escape(c) for c in letters)
        pat = re.compile(r"(?<![0-9A-Za-z])" + body + r"(?![0-9A-Za-z])", re.I)

        def fix(m):
            got = m.group(0)
            if got == term:
                return got
            if got.replace(" ", "").replace("-", "") == got:      # same letters, case differs
                # An ordinary word that is also a name ("pulse" / Pulse)
                # keeps the speaker's case; and nothing loses its capital
                # (a sentence starting "Voxtype").
                if got.lower() in _common_words() or (got[:1].isupper() and term[:1].islower()):
                    return got
            return term
        spans = _entity_spans(text)
        if spans:
            text = pat.sub(lambda m: m.group(0) if any(a <= m.start() < b for a, b in spans) else fix(m), text)
        else:
            text = pat.sub(fix, text)
    return text


def _entity_spans(text: str) -> list[tuple[int, int]]:
    if not re.search(r"[@/]|\.\w", text):
        return []
    import shuush_format
    return shuush_format.entity_spans(text)


# When every model failed, the raw transcript is typed: take out the sounds
# that are never words (T3 Code's list), tidy the spaces, capitalise.
_FILLER = re.compile(r"(?:,\s*)?(?<![\w'])(?:u+h+m*|u+m+|e+r+m+|e+h+m*|a+h+m+|h+m+|m{2,})(?![\w'])[,.]?", re.I)


def fallback_clean(text: str) -> str:
    import shuush_format as fmt
    t = fmt.outside_literals(lambda part: _FILLER.sub("", part), text)
    t = re.sub(r"[^\S\n]{2,}", " ", t)
    t = re.sub(r"\s+([,.!?])", r"\1", t)
    t = re.sub(r"^[\s,.]+", "", t)
    t = t.strip()
    if t and t[0].islower() and not fmt.is_command(t):
        t = t[0].upper() + t[1:]
    return finish(t)


# The terminal the text goes into: its last lines (the prompt being written),
# as context for names. It leaves the machine (the cleanup model), so secrets
# are taken out first, box drawing is dropped, and it is kept short.
_SECRET = [
    (re.compile(r"\b(?:sk|pk|rk)-[A-Za-z0-9_-]{16,}"), "[redacted]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"), "[redacted]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[redacted]"),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"), "[redacted]"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{30,}"), "[redacted]"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}"), "[redacted]"),
    (re.compile(r"(?i)\b(password|passwd|passphrase|secret|token|api[_-]?key|authorization)(\s*[:=]\s*|\s+)\S+"), r"\1\2[redacted]"),
    (re.compile(r"://[^\s:/@]+:[^\s/@]+@"), "://[redacted]@"),
    (re.compile(r"\b[A-Fa-f0-9]{32,}\b"), "[redacted]"),
    (re.compile(r"\b[A-Za-z0-9+/_-]{40,}={0,2}"), "[redacted]"),
]


def looks_like_password(text: str) -> bool:
    """A copied password: one token mixing three of lower, upper, digits and
    symbols. Identifiers (`useDictationShortcut`, `kitsune/live`) mix fewer,
    and a URL is kept (its credentials are redacted instead)."""
    t = text.strip()
    if not 8 <= len(t) <= 128 or any(c.isspace() for c in t) or "://" in t:
        return False
    kinds = (
        any(c.islower() for c in t),
        any(c.isupper() for c in t),
        any(c.isdigit() for c in t),
        any(not c.isalnum() for c in t),
    )
    return sum(kinds) >= 3


def screen_block(text: str, lines: int = 12, limit: int = 1200) -> str:
    keep = []
    for line in text.splitlines():
        line = re.sub(r"[\u2500-\u259f\u25a0-\u25ff\u2800-\u28ff\ue000-\uf8ff]", " ", line)
        line = re.sub(r"\s+", " ", line).strip()
        if line:
            keep.append(line)
    out = "\n".join(keep[-lines:])
    for pat, rep in _SECRET:
        out = pat.sub(rep, out)
    return neutralize_tags(out[-limit:])


# A take that must stay on this machine: no cleanup model, no clipboard, no
# history. Password managers and system prompts by window class; a browser
# page by its title (sign-in, one-time codes); a terminal by the line its
# cursor sits on (sudo, ssh, gpg asking for a password). Editors and
# terminals are not judged by title: a file named login.ts is not a prompt.
# (AT-SPI would see a password field directly, but Zen and Electron apps only
# expose their trees with accessibility forced on, which costs every app.)
_PRIVATE_CLASS = re.compile(r"(?i)keepassxc|bitwarden|1password|enpass|proton[ ._-]?pass|seahorse|gcr-prompter"
                            r"|pinentry|polkit|authentication-agent|kwalletd|ksecretd|hyprlock|gnome-keyring")
_PRIVATE_TITLE = re.compile(r"(?i)\b(password|passphrase|passcode|sign[ -]?in|log[ -]?in|authenticat\w*|unlock"
                            r"|2fa|two[- ]factor|one[- ]time (?:code|password)|verification code|security code|otp)\b")
_PRIVATE_PROMPT = re.compile(r"(?i)(\[sudo\].*|.*\b(?:password|passphrase|passcode|pin)\b.{0,60}|"
                             r".*\benter (?:the )?(?:code|token)\b.{0,30}):\s*$")
_TEXT_TOOLS = re.compile(r"(?i)^(kitty|ghostty|alacritty|foot|wezterm|konsole|xterm|.*terminal.*|neovide|cursor"
                         r"|code|code-oss|zed|dev\.zed.*|jetbrains-.*|obsidian|com\.t3tools\.t3code|devin-desktop.*)$")


def private_reason(cls: str, title: str, screen: str = "") -> str:
    if _PRIVATE_CLASS.search(cls or ""):
        return f"app {cls}"
    if title and not _TEXT_TOOLS.match(cls or "") and _PRIVATE_TITLE.search(title):
        return "sign-in page"
    lines = [l.strip() for l in (screen or "").splitlines() if l.strip()]
    if lines and _PRIVATE_PROMPT.match(lines[-1][-200:]):
        return "password prompt"
    return ""


# Snippets: say the trigger on its own and its text is typed instead, with no
# cleanup model in between. ~/.config/voxtype/snippets, one "trigger: text"
# a line; "\n" in the text is a new line. "insert", "type", "paste" or
# "snippet" in front of the trigger, and "please" after it, are allowed.
SNIPPETS = Path(os.environ.get("VOXTYPE_SNIPPETS", CONF / "snippets"))


def _snip_key(s: str) -> str:
    k = re.sub(r"[^a-z0-9 ]+", " ", s.lower())
    k = re.sub(r"\s+", " ", k).strip()
    k = re.sub(r"^(?:(?:insert|type|paste|snippet|my snippet)\s+)", "", k)
    return re.sub(r"\s+please$", "", k)


def load_snippets(path: Path | None = None) -> dict[str, str]:
    out = {}
    try:
        lines = (path or SNIPPETS).read_text(errors="replace").splitlines()
    except OSError:
        return out
    for line in lines:
        if not line.strip() or line.lstrip().startswith("#") or ":" not in line:
            continue
        trig, _, text = line.partition(":")
        key = _snip_key(trig)
        if key and text.strip():
            out[key] = text.strip().replace("\\n", "\n")
    return out


CLIPBOARD_MAX_BYTES = 2048
_CLIPBOARD_READ_CAP = 65536
_CLIPBOARD_SECRET_MIME = "x-kde-passwordManagerHint"


def validate_clipboard_text(types: list[str], data: bytes) -> str | None:
    """Return plain text for the 'my clipboard' snippet only when the clipboard
    is plain text under 2 KB and not marked secret (anything longer would be
    typed out character by character)."""
    clean_types = [t.strip() for t in types if t.strip()]
    if not clean_types or _CLIPBOARD_SECRET_MIME in clean_types:
        return None
    if not any(t == "text/plain" or t.startswith("text/plain;") or t == "UTF8_STRING" for t in clean_types):
        return None
    if not data or b"\x00" in data:
        return None
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if not text.strip():
        return None
    if len(data) >= CLIPBOARD_MAX_BYTES:
        return None
    return text


def _read_wayland_clipboard() -> tuple[list[str], bytes] | None:
    import subprocess
    try:
        lt = subprocess.run(
            ["wl-paste", "--list-types"],
            capture_output=True,
            timeout=0.15,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if lt.returncode != 0:
        return None
    types = [line.strip() for line in lt.stdout.decode("utf-8", errors="replace").splitlines() if line.strip()]
    if not types or _CLIPBOARD_SECRET_MIME in types:
        return types, b""
    plain_type = next(
        (t for t in types if t == "text/plain;charset=utf-8"),
        next((t for t in types if t == "text/plain" or t.startswith("text/plain;") or t == "UTF8_STRING"), None),
    )
    if plain_type is None:
        return types, b""
    try:
        res = subprocess.run(
            ["wl-paste", "--no-newline", "--type", plain_type],
            capture_output=True,
            timeout=0.15,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if res.returncode != 0:
        return None
    return types, res.stdout[:_CLIPBOARD_READ_CAP]


def read_clipboard_snippet(clipboard_reader=None) -> str | None:
    """Resolve the current clipboard for 'my clipboard' snippet expansion."""
    reader = _read_wayland_clipboard if clipboard_reader is None else clipboard_reader
    got = reader()
    if got is None:
        return None
    types, data = got
    return validate_clipboard_text(types, data)


def snippet(text: str, table: dict[str, str] | None = None, clipboard_reader=None) -> str | None:
    table = load_snippets() if table is None else table
    words = _snip_key(text)
    if not words or len(words.split()) > 8:
        return None
    if words in table:
        return table[words]
    if words == "my clipboard":
        return read_clipboard_snippet(clipboard_reader)
    return None


# Inside a sentence, a snippet whose trigger starts with "my" (my email, my
# phone, my address) is written out where it is used as the thing itself:
# "send it to my email" -> "send it to me@example.com". Where it is talked
# about ("my email is broken", "change my email") the words stay.
_INLINE_BEFORE = (r"(?:to|at|is|it's|use|via|on|cc|bcc|send|email|mail|reach|contact|ping|message|"
                  r"text|call|forward|share|here's|here is|with|into|from)")
_CLIP_INLINE_BEFORE = (r"(?:to|at|is|it's|use|via|on|cc|bcc|send|email|mail|reach|contact|ping|message|"
                       r"text|call|forward|share|here's|here is|with|into|from|paste|insert)")
_INLINE_STOP = (r"(?:is|was|has|had|isn't|wasn't|doesn't|does|did|keeps|seems|got|will|would|should|"
                r"can|could|need|needs|went|broke|changed|stopped|'s)")
_INLINE_TAIL = r"(?:\s+(?:address|id|handle|link|number|url))?"


def expand_inline(text: str, table: dict[str, str] | None = None, clipboard_reader=None) -> str:
    table = load_snippets() if table is None else table
    for key in sorted((k for k in table if k.startswith("my ")), key=len, reverse=True):
        val = table[key]
        if "\n" in val:
            continue
        words = r"\s+".join(re.escape(w) for w in key.split())
        pat = re.compile(r"(?i)(?<![\w'])(" + _INLINE_BEFORE + r"\s+)" + words + _INLINE_TAIL
                         + r"(?![\w'])(?!\s+" + _INLINE_STOP + r"(?![\w']))")
        text = pat.sub(lambda m, v=val: m.group(1) + v, text)
    if "my clipboard" not in table and re.search(r"(?i)(?<![\w'])my\s+clipboard(?![\w'])", text):
        clip_pat = re.compile(
            r"(?i)(?<![\w'])(" + _CLIP_INLINE_BEFORE + r"\s+)my\s+clipboard"
            + r"(?![\w'])(?!\s+" + _INLINE_STOP + r"(?![\w']))"
        )
        if clip_pat.search(text):
            val = read_clipboard_snippet(clipboard_reader)
            if val is not None:
                text = clip_pat.sub(lambda m, v=val: m.group(1) + v, text)
    return text


_RESAID = re.compile(
    r"(?i)\b(?P<first>[\w'-]+)[ \t]*[—–][ \t]*(?P<second>[\w'-]+)"
)


def repair_resaid_word(text: str, screen_terms: str, mode: str, cls: str) -> str:
    """A dash-separated retry where only the second spelling is grounded."""
    if not screen_terms or not _RESAID.search(text):
        return text
    import shuush_format as fmt
    if fmt.is_command(text):
        return text
    known = {norm_phrase(term) for term in screen_terms.split(",")}
    known.update(norm_phrase(term) for term in vocab_terms(mode=mode, cls=cls))

    def resolve(match: re.Match) -> str:
        a, b = (norm_phrase(match[key]) for key in ("first", "second"))
        if b in known and a not in known and len(a) >= 4 and len(b) >= 4 \
                and all(c.isalpha() or c == "-" for c in a + b) \
                and _ratio(a, b) >= 0.7 and not _meaning_flip(a, b):
            return match["second"]
        return match[0]

    return fmt.outside_literals(lambda part: _RESAID.sub(resolve, part), text)


# ── Exact spellings from the take's own context (2026-12-03) ─────────────
# A name or identifier the take can see (the field, the screen, a copy, the
# shell's folder) is written the way it is written there when the speaker
# says it: "tail wind" -> Tailwind, "user i d" -> userId, "e c two" -> EC2,
# "sqlite" -> SQLite. Only visible spellings are used, a heard word that is an
# ordinary English word is never changed on its own, and a spoken span that
# could be two visible spellings is left alone.

_SPAN_WORD = re.compile(r"[A-Za-z0-9]+")
_JOIN_GAP = re.compile(r"[ \t]+|[._]|[ \t]*-[ \t]*")
_CONNECTORS = {"dot": ".", "point": ".", "underscore": "_", "dash": "-", "hyphen": "-"}
_DIGIT_KEYS = {"zero": "0", "one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6",
               "seven": "7", "eight": "8", "nine": "9"}
_SENTENCE_START = re.compile(r"(?:^|[.!?]|\n)[\s\"'(\[]*$")
_MAX_IDENTIFIERS = 120


def _common_word(word: str) -> bool:
    import shuush_format as fmt
    return word.lower() in fmt._common() or word.lower() in STOP


def _spelling_key(term: str) -> str:
    return re.sub(r"[^a-z0-9]", "", term.lower())


def _skeleton(word: str) -> str:
    """Consonants after the first letter: Ely ~ ellie, Terraform ~ terrafarm."""
    w = word.lower().replace("ph", "f").replace("ck", "k").replace("qu", "kw")
    w = w.replace("c", "k").replace("q", "k").replace("z", "s")
    return re.sub(r"(.)\1+", r"\1", w[:1] + re.sub(r"[aeiouyhw]", "", w[1:]))


def visible_identifiers(*sources: str) -> list[str]:
    """Spellings worth keeping exactly, from already redacted take context:
    identifiers, file names, and capitalised names that are not ordinary
    words (or are capitalised in the middle of a sentence)."""
    found: dict[str, None] = {}
    for text in sources:
        if not text:
            continue
        clean = _EMAIL_RE.sub(" ", _URL_RE.sub(" ", text))
        for match in _TERM_WORD.finditer(clean):
            for term in match[0].split("/"):
                term = term.strip(".'’-")
                if not 2 <= len(term) <= 48 or _random_looking(term) or term.lower() == "redacted":
                    continue
                if _is_identifier(term) or re.fullmatch(r"[\w-]+\.[a-zA-Z][a-zA-Z0-9]{0,7}", term):
                    found.setdefault(term)
                elif re.fullmatch(r"[A-Z][a-z]{2,}", term) and term.lower() not in STOP:
                    mid = not _SENTENCE_START.search(clean[max(0, match.start() - 8):match.start()])
                    if mid or not _common_word(term):
                        found.setdefault(term)
            if len(found) >= _MAX_IDENTIFIERS:
                return list(found)
    return list(found)


def identifier_edits(text: str, identifiers: list[str],
                     ambiguous: list[tuple[str, str]] | None = None) -> list[tuple[int, int, str]]:
    """(start, end, spelling) for each spoken span that is one visible spelling.

    Ordinary words are never rewritten into a name here: one common word stays
    ("effect", not Effect), and so do several that would make a capitalised
    name ("a hive mind" with HiveMind on screen). Those spans go to
    ``ambiguous`` as (said, spelling), for the model to judge from context.
    Spelled letters, digits and code identifiers ("get user" -> getUser) still
    join: ordinary speech does not say them."""
    by_key: dict[str, set[str]] = {}
    by_sound: dict[str, set[str]] = {}
    for term in identifiers:
        key = _spelling_key(term)
        if len(key) >= 2:
            by_key.setdefault(key, set()).add(term)
        if re.fullmatch(r"[A-Z][A-Za-z]{2,}", term):
            by_sound.setdefault(_skeleton(term), set()).add(term)
    toks = [(m.start(), m.end(), m[0]) for m in _SPAN_WORD.finditer(text)]

    def alone(start: int, end: int) -> bool:
        return not (start and text[start - 1] in "'’@/\\$-") and not (end < len(text) and text[end] in "'’@/\\")

    edits = []
    i = 0
    while i < len(toks):
        took = 0
        # Up to seven spoken pieces: "v 2 point 3 point 1" is one visible "v2.3.1".
        for width in (7, 6, 5, 4, 3, 2, 1):
            span = toks[i:i + width]
            if len(span) != width or any(not _JOIN_GAP.fullmatch(text[a[1]:b[0]]) for a, b in zip(span, span[1:])):
                continue
            start, end = span[0][0], span[-1][1]
            if not alone(start, end):
                continue
            words = [w.lower() for _, _, w in span]
            core = [w for w in words if w not in _CONNECTORS]
            seps = {_CONNECTORS[w] for w in words if w in _CONNECTORS}
            if not core:
                continue
            for key in dict.fromkeys(("".join(core), "".join(_DIGIT_KEYS.get(w, w) for w in core))):
                terms = by_key.get(key, ())
                if len(terms) != 1:
                    continue
                term = next(iter(terms))
                if any(sep not in term for sep in seps):
                    continue
                if text[start:end] != term:
                    if width == 1 and _common_word(words[0]):
                        continue
                    if (width > 1 and not seps and term[:1].isupper() and not any(ch.isdigit() for ch in term)
                            and all(len(w) >= 3 and _common_word(w) for w in core)):
                        if ambiguous is not None:
                            ambiguous.append((text[start:end], term))
                        took = width
                        break
                    edits.append((start, end, term))
                took = width
                break
            if took:
                break
        if not took:
            start, end, word = toks[i]
            sounds = by_sound.get(_skeleton(word), set()) if word.isalpha() and len(word) >= 3 else set()
            if len(sounds) == 1 and alone(start, end) and not _common_word(word):
                term = next(iter(sounds))
                if (term[0].lower() == word[0].lower() and abs(len(term) - len(word)) <= 2
                        and len(_skeleton(term)) >= 2 and term != word):
                    edits.append((start, end, term))
            took = 1
        i += took
    return edits


def recase_identifiers(text: str, identifiers: list[str]) -> str:
    """Write each visible spelling the take says the way it is written."""
    if not identifiers:
        return text
    import shuush_format as fmt

    def apply(part: str) -> str:
        for start, end, spelling in reversed(identifier_edits(part, identifiers)):
            part = part[:start] + spelling + part[end:]
        return part
    return fmt.outside_literals(apply, text)


def field_hint(heard: str, field: str) -> str:
    """Suggest an exact identifier spelling when its sound match is unambiguous."""
    if not field:
        return ""
    identifiers = {m[0] for m in _TERM_WORD.finditer(field)
                   if 5 <= len(m[0]) <= 48 and re.fullmatch(r"[A-Za-z]+", m[0]) and _is_identifier(m[0])}
    if not identifiers:
        return ""
    words = [t.key for t in tokens(heard)]
    exact = {term.lower() for term in identifiers}
    matches = set()
    for term in identifiers:
        key = term.lower()
        for i in range(len(words)):
            for size in (1, 2, 3):
                part = words[i:i + size]
                if len(part) != size or not all(w.isalpha() for w in part):
                    continue
                joined = "".join(part)
                if joined in exact and (size == 1 or joined != key):
                    # Said as a visible spelling: recase_identifiers wrote it.
                    continue
                if joined[0] == key[0] and abs(len(joined) - len(key)) <= 1 and _ratio(joined, key) >= 0.9:
                    matches.add((" ".join(part), term))
    if len(matches) != 1:
        return ""
    wrong, spelling = matches.pop()
    return f'"{wrong}" -> {spelling}'


def read_term_file(path: str | None, *, reject_passwords: bool = True) -> list[str]:
    if not path:
        return []
    try:
        with Path(path).open(encoding="utf-8") as source:
            terms = json.loads(source.read(16384))
    except (OSError, ValueError):
        return []
    if not isinstance(terms, list):
        return []
    return [term for term in terms[:128] if isinstance(term, str) and 2 <= len(term) <= 64
            and redact(term) == term and (not reject_passwords or not looks_like_password(term))]


def prompt_vocabulary(terms: list[str], heard: str, limit: int = 25) -> str:
    """The vocabulary terms this take may have said, exact first, then sound-alikes.

    The whole list stays with the local gate (``finish``); a provider sees at most
    ``limit`` terms in the user message, so the system prompt never changes.
    """
    from voxtype_learn import _phonetic_key

    words = [t.key for t in tokens(heard)]
    spans = {"".join(words[i:i + width]) for width in range(1, 5)
             for i in range(len(words) - width + 1)}
    sounds = {_phonetic_key(span) for span in spans if len(span) >= 4} - {""}
    by_len: dict[int, list[str]] = {}
    for sound in sounds:
        by_len.setdefault(len(sound), []).append(sound)
    exact, similar, near = [], [], []
    for term in terms:
        if not 2 <= len(term) <= 64 or redact(term) != term:
            continue
        key = "".join(t.key for t in tokens(term))
        if key in spans:
            exact.append(term)
            continue
        if len(key) < 4:
            continue
        sound = _phonetic_key(key)
        if sound in sounds:
            similar.append(term)
            continue
        # One letter off in a short name ("grog"/"Groq"), two in a longer one.
        cutoff = 0.74 if len(sound) <= 5 else 0.8
        matcher = difflib.SequenceMatcher(None, b=sound, autojunk=False)
        for size in range(len(sound) - 2, len(sound) + 3):
            if any(_close(matcher, other, cutoff) for other in by_len.get(size, ())):
                near.append(term)
                break
    return neutralize_tags(", ".join(list(dict.fromkeys(exact + similar + near))[:limit]))


def _close(matcher: difflib.SequenceMatcher, other: str, cutoff: float) -> bool:
    matcher.set_seq1(other)
    return (other[:1] == matcher.b[:1] and matcher.real_quick_ratio() >= cutoff
            and matcher.quick_ratio() >= cutoff and matcher.ratio() >= cutoff)


def prepare_payload(req: dict, clipboard_reader=None) -> dict:
    """Run all pre-LLM deterministic steps in a single Python invocation.

    Replaces ~9 separate python3 subprocess startups per dictation with one call,
    cutting ~350-450 ms of wall-clock latency while keeping identical semantics.
    """
    raw = req.get("raw", "") or ""
    mode = req.get("mode", "default") or "default"
    cls = req.get("cls", "") or ""
    title = req.get("title", "") or ""
    screen_raw = req.get("screen_raw", "") or ""
    draft_raw = req.get("draft_raw", "") or ""
    sel_raw = req.get("sel_raw", "") or ""
    clip_raw = req.get("clip_raw", "") or ""
    app_ctx = bool(req.get("app_ctx", False))
    screen_ctx = bool(req.get("screen_ctx", True))
    private_guard = bool(req.get("private_guard", True))
    atspi_password = bool(req.get("atspi_password", False))

    private_why = ""
    if private_guard:
        if atspi_password:
            private_why = "password field (AT-SPI)"
        else:
            private_why = private_reason(cls, title, screen_raw)
    if private_why:
        return {"private_why": private_why}

    stripped = strip_hallucinations(raw)
    if not stripped.strip():
        return {"private_why": "", "stripped": stripped, "empty": True}

    if mode != "command" and not req.get("replay"):
        snip = snippet(stripped, clipboard_reader=clipboard_reader)
        if snip is not None:
            return {"private_why": "", "stripped": stripped, "snippet": snip}

    import shuush_format as fmt
    heard = stripped
    style = ""
    style_spec: dict = {}
    if mode != "command" and req.get("styles", fmt._env_flag("PP_STYLES")):
        cfg = fmt.load_style_config()
        style = fmt.resolve_style(cls, title if app_ctx else "", req.get("profile") or mode, cfg)
        style_spec = fmt.style_spec(style, cfg)
    # Spoken punctuation, fillers, self-corrections, emails, paths, lists and
    # numbers, formatted before the model sees them (shuush_format.py); a
    # style may list its own steps and word replacements.
    format_on = mode != "command" and req.get("format", fmt._env_flag("PP_FORMAT"))
    if format_on:
        heard = fmt.pre_llm(stripped, style_spec.get("steps"), style_spec.get("replacements"))
    hard = heard

    title_pair = ""
    app_str = ""
    screen_str = ""
    draft_str = ""
    sel_str = ""
    clip_str = ""
    clip_terms = ""
    screen_terms = ""
    field_str = ""
    join_before: str | None = None
    join_after = ""
    if app_ctx:
        title_pair, app_str = app_fields(heard, cls, title, with_title=bool(req.get("window_title", True)))
        if screen_ctx:
            # The focused field from the input method: names, the message
            # being replied to, and how this take joins what is there.
            got = fmt.read_field(req.get("field_path") or "")
            if got is not None:
                join_before, join_after = got[0][-200:], got[1][:200]
                field_str = fmt.field_block(got[0], got[1], redact)
                if field_str:
                    draft_raw = ""
            elif (req.get("before_caret") or "").strip():
                join_before = str(req.get("before_caret"))[-200:]
            if screen_raw.strip():
                screen_str = screen_block(screen_raw)
            if draft_raw.strip():
                draft_str = screen_block(draft_raw)
            if sel_raw.strip() and not looks_like_password(sel_raw):
                sel_str = screen_block(sel_raw)[:450]
            if clip_raw.strip() and not looks_like_password(clip_raw):
                clip_str = screen_block(clip_raw)[:500]
                # What a cloud provider gets of the copy (the local one gets clip_str).
                clip_terms = neutralize_tags(clipboard_terms(clip_raw, heard))
            combined = "\n".join(x for x in (title, screen_str, draft_str, sel_str, clip_str, field_str) if x)
            if combined:
                screen_terms = extract_screen_terms(combined)

    if mode != "command":
        hard = repair_resaid_word(hard, screen_terms, mode, cls)
    hard = fmt.outside_literals(lambda part: hard_apply(sounds_like_apply(part, mode=mode, cls=cls),
                                                        mode=mode, cls=cls), hard)
    identifiers: list[str] = []
    if mode != "command" and app_ctx and screen_ctx and not req.get("replay"):
        terminal_terms = read_term_file(req.get("terminal_path")) if mode == "terminal" else []
        identifiers = visible_identifiers(field_str, draft_str, sel_str, clip_terms, screen_str,
                                          " ".join(terminal_terms),
                                          " ".join(read_term_file(req.get("context_vocab_path"),
                                                                  reject_passwords=False)))
        if not fmt.is_command(hard):
            hard = recase_identifiers(hard, identifiers)
    unsure: list[tuple[str, str]] = []
    if identifiers and not fmt.is_command(hard):
        def collect(part: str) -> str:
            identifier_edits(part, identifiers, unsure)
            return part
        fmt.outside_literals(collect, hard)
    name_hint = "; ".join(f'"{said}" -> {spelling}' for said, spelling in dict.fromkeys(unsure))
    hints = "; ".join(filter(None, (hint_line(hard, mode=mode, cls=cls), field_hint(hard, field_str), name_hint)))
    short = mode != "command" and is_trivial(hard, hints, title_pair)
    wants_style_model = style in ("email", "docs") and len(hard.split()) > 2
    clean = mode != "command" and not wants_style_model and skip_clean(hard, hints, title_pair, mode)
    has_context = any((field_str, screen_str, draft_str, sel_str, clip_terms))
    if not short and not clean and not wants_style_model and format_on and not has_context:
        # One simple sentence with conventional words can use the same
        # punctuation rule as the offline fallback. Contextual terms still
        # get a model pass.
        punctuated = fmt.finalize_fallback(fmt.polish(hard), style or mode)
        if punctuated != hard and skip_clean(punctuated, hints, title_pair, mode):
            hard = punctuated
            clean = True
    import shuush_speed as speed_mod
    numbers_only = is_numbers_only(hard) if mode != "command" else False
    route = speed_mod.route_take(
        hard,
        raw=stripped,
        style=style,
        mode=mode,
        hints=hints,
        title_pair=title_pair,
        trivial=short or clean,
        numbers_only=numbers_only,
    )
    memory = ""
    if mode != "command" and req.get("include_vocab"):
        from shuush_memory import context
        memory = context(CONF / "memory.md", stripped, mode, cls, style)
        spellings = next((line.removeprefix("Spellings: ") for line in memory.splitlines()
                          if line.startswith("Spellings: ")), "")
        terminal_terms = read_term_file(req.get("terminal_path")) if mode == "terminal" else []
        glossary = [norm_phrase(term).replace(" ", "") for term in [*spellings.split("; "), *terminal_terms]]
        screen_terms = " ".join(filter(None, [screen_terms, *glossary]))
    names = fmt.names_from(window_title(title) if app_ctx else "", join_before or "") if style else []
    if mode != "command" and app_ctx and screen_ctx and not req.get("replay"):
        names += read_term_file(req.get("context_vocab_path"), reject_passwords=False)
    return {
        "private_why": "",
        "stripped": stripped,
        "snippet": None,
        "numbers_only": numbers_only,
        "trivial": short or clean,
        "route": route["tier"],
        "route_reason": route["reason"],
        "route_allow_cloud": route["allow_cloud"],
        "heard": heard,
        "hard": hard,
        "hard_framed": neutralize_tags(hard),
        "vocab": prompt_vocabulary(vocab_terms(mode=mode, cls=cls, min_alnum=1), hard)
        if req.get("include_vocab") else "",
        "memory": memory,
        "title_pair": title_pair,
        "app": neutralize_tags(app_str),
        "screen": screen_str,
        "draft": draft_str,
        "selection": sel_str,
        "clipboard": clip_str,
        "clipboard_terms": clip_terms,
        "screen_terms": screen_terms,
        "hints": neutralize_tags(hints),
        "style": style,
        "style_guide": style_spec.get("guide", ""),
        "style_shots": style_spec.get("shots", []),
        # A style with the model off is typed from these steps alone.
        "model": style_spec.get("model", True),
        # Name casing is applied locally after model validation.
        "names": ",".join(dict.fromkeys(n for n in [*names, *identifiers] if "," not in n)),
        "field": field_str,
        # PP_SMART_JOIN=0: the text is typed as it is, wherever the cursor is.
        "join": join_before is not None and fmt._env_flag("PP_SMART_JOIN"),
        "join_before": join_before or "",
        "join_after": join_after,
    }


def last_touch(text: str, heard: str, fallback: bool = False) -> str:
    """The destination's style (PP_STYLE) and, when the field is known
    (PP_JOIN=1), the join into it. Both are no-ops without their variables."""
    style = os.environ.get("PP_STYLE", "")
    join_on = os.environ.get("PP_JOIN") == "1"
    names = [n for n in os.environ.get("PP_NAMES", "").split(",") if n]
    if not style and not join_on and not names:
        return text
    import shuush_format as fmt
    if style:
        text = fmt.post_llm(text, heard, style, fallback=fallback, names=names)
    elif names and not fmt.is_command(heard):
        text = fmt.recase_names(text, names)
    if names and not fmt.is_command(heard):
        text = recase_identifiers(text, names)
    if join_on:
        text = fmt.join(text, os.environ.get("PP_JOIN_BEFORE", ""), os.environ.get("PP_JOIN_AFTER", ""),
                        vocab_terms(mode=os.environ.get("PP_MODE") or None,
                                    cls=os.environ.get("PP_APP_CLASS") or None))
    return text


def main(argv: list[str]) -> int:
    cmd = argv[1] if len(argv) > 1 else ""
    if cmd == "prepare":
        req = json.loads(_read_stdin() or "{}")
        sys.stdout.write(json.dumps(prepare_payload(req), ensure_ascii=False))
    elif cmd == "strip":
        sys.stdout.write(strip_hallucinations(_read_stdin()))
    elif cmd == "hard":
        sys.stdout.write(hard_apply(_read_stdin()))
    elif cmd == "hints":
        sys.stdout.write(hint_line(_read_stdin()))
    elif cmd == "constrain" and len(argv) == 3:
        sys.stdout.write(constrain(argv[2], _read_stdin()))
    elif cmd == "constrain-finish" and len(argv) == 3:
        # constrain-check, then finish, in one process: the model's answer
        # passed or not, and when it passed it is typed after finish anyway.
        heard = os.environ.get("PP_HEARD", "") if argv[2] == "-" else argv[2]
        model = _read_stdin()
        if echoes_style(heard, model):
            return 1
        out = constrain(heard, model)
        if not output_invariants_ok(heard, out):
            return 1
        sys.stdout.write(last_touch(expand_inline(finish(out)), heard))
    elif cmd == "constrain-check" and len(argv) == 3:
        # "-": the transcript is in PP_HEARD, kept off the command line.
        heard = os.environ.get("PP_HEARD", "") if argv[2] == "-" else argv[2]
        model = _read_stdin()
        if echoes_style(heard, model):
            return 1
        out = constrain(heard, model)
        if not output_invariants_ok(heard, out):
            return 1
        sys.stdout.write(out)
    elif cmd == "check" and len(argv) == 3:
        return 0 if output_invariants_ok(argv[2], _read_stdin()) else 1
    elif cmd == "neutralize":
        sys.stdout.write(neutralize_tags(_read_stdin()))
    elif cmd == "app" and len(argv) == 4:
        pair, block = app_fields(_read_stdin(), argv[2], argv[3])
        sys.stdout.write(pair + "\x1e" + block)
    elif cmd == "join-field":
        sys.stdout.write(last_touch(_read_stdin(), ""))
    elif cmd == "finish":
        text = _read_stdin()
        sys.stdout.write(last_touch(expand_inline(finish(text)), os.environ.get("PP_HEARD", "") or text))
    elif cmd == "vocab":
        m = argv[2] if len(argv) > 2 else os.environ.get("PP_MODE", "")
        c = argv[3] if len(argv) > 3 else os.environ.get("PP_APP_CLASS", "")
        sys.stdout.write(", ".join(vocab_terms(mode=m, cls=c, min_alnum=1)))
    elif cmd == "fallback":
        text = _read_stdin()
        sys.stdout.write(last_touch(expand_inline(fallback_clean(text)), os.environ.get("PP_HEARD", "") or text,
                                    fallback=True))
    elif cmd == "screen":
        sys.stdout.write(screen_block(_read_stdin()))
    elif cmd == "terms":
        sys.stdout.write(extract_screen_terms(_read_stdin()))
    elif cmd == "private" and len(argv) == 4:
        why = private_reason(argv[2], argv[3], _read_stdin())
        sys.stdout.write(why)
        return 0 if why else 1
    elif cmd == "snippet":
        hit = snippet(_read_stdin())
        if hit is None:
            return 1
        sys.stdout.write(hit)
    elif cmd == "test":
        return _selftest()
    else:
        print(__doc__.strip().splitlines()[-4], file=sys.stderr)
        return 2
    return 0


def _expect(name: str, got: str, pred) -> str | None:
    if pred(got):
        return None
    return f"{name}: {got!r}"


def _selftest() -> int:
    # The repo's own corrections, not whoever runs this: the checks below
    # name pairs ("hyperlane" -> Hyprland) a fresh install does not have.
    global TSV
    TSV = Path(__file__).resolve().parent.parent / "tests/fixtures/corrections.tsv"
    fails = []

    def check(name, got, pred):
        err = _expect(name, got, pred)
        if err:
            fails.append(err)

    T = ["GitHub", "Hyprland", "kittymux", "Kitsunekode"]
    check("vocab case", finish("push to github and reload hyprland", T), lambda s: s == "push to GitHub and reload Hyprland")
    check("vocab split", finish("open kitty mux and git hub", T), lambda s: s == "open kittymux and GitHub")
    check("vocab no partial", finish("the kit is mine", T), lambda s: s == "the kit is mine")
    check("vocab inside word kept", finish("githubbing", T), lambda s: s == "githubbing")
    check("fallback fillers", fallback_clean("um so uh we need to, hmm, fix the bounce"), lambda s: s == "So we need to fix the bounce")
    check("fallback keeps words", fallback_clean("umbrella and hummus"), lambda s: s == "Umbrella and hummus")
    check("a copied password is not context",
          [looks_like_password(x) for x in ("Tr0ub4dor&3", "hunter2!X", "useDictationShortcut", "kitsune/live", "voxtype_pp_gate.py", "https://a.b/c?d=1", "two words")],
          lambda r: r == [True, True, False, False, False, False, False])
    check("URL credentials are redacted", screen_block("see https://me:s3cret@git.example.com/repo"),
          lambda r: "s3cret" not in r and "git.example.com/repo" in r)
    check("screen redacts", screen_block("export OPENAI_API_KEY=sk-abcdefghijklmnopqrstuv\n│ > fix the hero section │"),
          lambda s: "sk-abc" not in s and "fix the hero section" in s and "│" not in s)
    check("screen redacts tokens", screen_block("token: ghp_abcdefghijklmnopqrstuvwxyz123456"), lambda s: "ghp_" not in s)
    check("screen last lines", screen_block("\n".join(str(i) for i in range(30)), lines=3), lambda s: s == "27\n28\n29")
    RAWQ = "um so we need to uh fix the capsule"
    check("restored span drops filler", constrain(RAWQ, "We need to fix the capsule."), lambda s: s.startswith("So we need") and "um" not in s.split())
    check("model start kept", constrain("so we need to fix it", "So we need to fix it."), lambda s: s == "So we need to fix it.")
    check("common word keeps case", finish("check the pulse audio", ["Pulse", "Hyprland"]), lambda s: s == "check the pulse audio")
    check("never lowercases a capital", finish("Voxtype is fast", ["voxtype"]), lambda s: s == "Voxtype is fast")
    check("sign-off kept", strip_hallucinations("Thank you."), lambda s: "thank you" in s.lower())
    check("bye kept", strip_hallucinations("Bye."), lambda s: s.lower().startswith("bye"))
    check("watching dropped", strip_hallucinations("Thanks for watching."), lambda s: s == "")
    check("welcome dropped", strip_hallucinations("You're welcome."), lambda s: s == "")
    check("real plus sign-off", strip_hallucinations("Ship it. Thank you."),
          lambda s: "ship it" in s.lower() and "thank you" in s.lower())
    check("watching sentence dropped", strip_hallucinations("Thanks for watching. Ship the fix."),
          lambda s: s.lower() == "ship the fix.")

    check("vocabulary spelled right is never rewritten",
          hard_apply("use Next.js for the next step", pairs=[("next", "Nest")], vocab=["Next.js"]),
          lambda s: s == "use Next.js for the Nest step")
    check("links, paths and code are left alone",
          hard_apply("open https://next.dev/next and ~/next/app.ts with `next build` then next", pairs=[("next", "Nest")], vocab=[]),
          lambda s: s == "open https://next.dev/next and ~/next/app.ts with `next build` then Nest")
    check("hyperlane", hard_apply("set up the hyperlane config"),
          lambda s: "Hyprland" in s and "hyperlane" not in s.lower())
    check("omarchi and hyperlane", hard_apply("set up the omarchi theme with the hyperlane config"),
          lambda s: "Omarchy" in s and "Hyprland" in s and "omarchi" not in s.lower())
    check("groc", hard_apply("can we use groc instead"),
          lambda s: "Groq" in s and "groc" not in s.lower())
    check("model cannot undo groq",
          constrain("can we use Groq instead", "Can we use groc instead."),
          lambda s: "Groq" in s and "groc" not in s.lower())
    check("swimming stays", hard_apply("I went swimming yesterday"),
          lambda s: "swimming" in s.lower() and "streaming" not in s.lower())
    check("pipeline swimming stays for the model", hard_apply("the swimming pipeline drops frames"),
          lambda s: "swimming" in s.lower())
    check("next year's stays", hard_apply("next year's plan is the redesign"),
          lambda s: "next year's" in s.lower())

    check("synonym restore",
          constrain("we need to fix things in the worktrees",
                    "We need to fix tasks in the branches."),
          lambda s: "things" in s and "worktrees" in s and "tasks" not in s and "branches" not in s)
    check("erase raise",
          constrain("Erase a PR right now", "Raise a PR right now.", pairs=[("erase", "raise")]),
          lambda s: "raise a pr" in s.lower() and "erase" not in s.lower())
    check("love wider span",
          constrain("that part also is love wider client",
                    "That part also is loved by the client.", pairs=[("love wider", "loved by the")]),
          lambda s: "loved by" in s.lower() and "wider" not in s.lower())
    check("film form",
          constrain("the agency that I try to film", "The agency that I'm trying to form.",
                    pairs=[("i try", "I'm trying"), ("film", "form")]),
          lambda s: "form" in s.lower() and "trying" in s.lower() and "film" not in s.lower())
    check("contraction kept",
          constrain("I think it's fine but we're gonna need to check",
                    "I think it is fine but we are going to need to check."),
          lambda s: "it's" in s.lower() and "we're" in s.lower() and "gonna" in s.lower()
          and "it is" not in s.lower() and "we are" not in s.lower())
    check("numbers",
          constrain("set the timeout to three hundred milliseconds and version nineteen point two",
                    "Set the timeout to 300 milliseconds and version 19.2."),
          lambda s: "300" in s and "19.2" in s and "three hundred" not in s)
    check("list",
          constrain("things to do number one call the bank number two book tickets",
                    "Things to do:\n1. Call the bank.\n2. Book tickets."),
          lambda s: "1." in s and "2." in s and "number one" not in s.lower())
    check("self correction",
          constrain("Let's book a meeting at 4. No, actually let's do it at 3.30",
                    "Let's do it at 3:30."),
          lambda s: "3:30" in s and "meeting" not in s.lower())
    check("stutter",
          constrain("what I need need from you", "What I need from you."),
          lambda s: s.lower().count("need") == 1)
    check("fillers",
          constrain("um can you uh tell me", "Can you tell me?"),
          lambda s: "um" not in s.lower() and "uh" not in s.lower() and "tell me" in s.lower())
    check("homophones",
          constrain("their going to push there changes and its going to break",
                    "They're going to push their changes and it's going to break.",
                    pairs=[("their", "they're"), ("there", "their")]),
          lambda s: "they're" in s.lower() and "their changes" in s.lower() and "it's" in s.lower())
    check("joins",
          constrain("we use type script and next js and the end point",
                    "We use TypeScript and Next.js and the endpoint."),
          lambda s: "typescript" in s.lower() and "next.js" in s.lower() and "endpoint" in s.lower())
    check("bolt bold",
          constrain("the heading font to be more bolt and the light house score",
                    "The heading font to be more bold and the Lighthouse score.", pairs=[("bolt", "bold")]),
          lambda s: "bold" in s.lower() and "lighthouse" in s.lower() and "bolt" not in s.lower())
    check("swimming allowed when the model does it",
          constrain("the swimming pipeline drops frames", "The streaming pipeline drops frames."),
          lambda s: "streaming" in s.lower())
    check("swimming kept when the model keeps it",
          constrain("I went swimming yesterday and the pool was cold",
                    "I went swimming yesterday and the pool was cold."),
          lambda s: "swimming" in s.lower() and "streaming" not in s.lower())
    check("title pair allows kaitai",
          constrain("the kite eye scheduler keeps dropping requests",
                    "The Kaitai scheduler keeps dropping requests.",
                    pairs=[("kite eye", "kaitai")]),
          lambda s: "kaitai" in s.lower() and "kite" not in s.lower())
    check("invisible not flipped",
          constrain("the button is invisible", "The button is visible."),
          lambda s: "invisible" in s.lower())
    check("playback not invented",
          constrain("check that things are being played", "Check that playback is working."),
          lambda s: "played" in s.lower() and "playback" not in s.lower())

    hint = title_hint(
        "the kite eye inference scheduler keeps dropping requests under load",
        "kaitai-inference/src/scheduler.rs",
    )
    check("title hint is kite eye", str(hint), lambda s: s == "('kite eye', 'kaitai')")
    none = title_hint("Fix the typo in the readme heading", "Cursor — kaitai-inference/README.md")
    # readme is generic; kaitai is in the title but nothing in the raw sounds like it
    # "readme" is generic so it is skipped. "kaitai" might still match a window.
    check("readme title does not invent a pair",
          str(title_hint("Fix the typo in the readme heading", "kaitai-inference/README.md")),
          lambda s: s == "None")
    check("exact readme is not a hint",
          str(title_hint("Fix the typo in the readme heading", "README.md")),
          lambda s: s == "None")
    pair, block = app_fields(
        "the kite eye inference scheduler keeps dropping requests",
        "Cursor",
        "kaitai-inference/src/scheduler.rs",
    )
    check("app block has the pair", block, lambda s: '"kite eye" -> kaitai' in s and "Cursor" in s)
    check("app block hides the path", block, lambda s: "scheduler.rs" not in s and "src" not in s)
    check("pair value", pair, lambda s: s == "kite eye\tkaitai")
    # silence the unused name when the kaitai-in-title case is asserted above
    _ = none

    check("clawed is a hint, not a force",
          hard_apply("ask clawed to review and the cat clawed the curtain"),
          lambda s: s.lower().count("clawed") == 2 and "claude" not in s.lower())
    check("clawed may become claude when the model does it",
          constrain("ask clawed to review the diff", "Ask Claude to review the diff.",
                    pairs=[("clawed", "claude")]),
          lambda s: "claude" in s.lower() and "clawed" not in s.lower())
    check("cat clawed stays when the model keeps it",
          constrain("the cat clawed the curtain", "The cat clawed the curtain.",
                    pairs=[("clawed", "claude")]),
          lambda s: "clawed" in s.lower() and "claude" not in s.lower())
    check("thank you restored when the model drops it",
          constrain("Thank you. Ship the fix.", "Ship the fix."),
          lambda s: "thank you" in s.lower() and "ship" in s.lower())
    swim = hint_line("the swimming pipeline and can we use groc")
    check("ambiguous hint is listed before a sure name still in the text", swim,
          lambda s: "swimming" in s and "groc" in s and s.find("swimming") < s.find("groc"))
    check("sure name is not hinted again after it is applied",
          hint_line(hard_apply("can we use groc instead")),
          lambda s: "groc" not in s.lower() and "groq" not in s.lower())
    check("swimming hint survives the rewrite",
          hint_line(hard_apply("the swimming pipeline drops frames")),
          lambda s: '"swimming" -> streaming' in s)
    both = hint_line("use sat cn or for the buttons")
    check("shorter hint is dropped when the longer phrase is the one said", both,
          lambda s: '"sat cn or" ->' in s and '"sat cn" ->' not in s)
    check("accepted names are applied",
          hard_apply("hyperlan kitty max and the saddle bar toogle was spunning"),
          lambda s: "Hyprland" in s and "toggle" in s and "spinning" in s
          and "hyperlan" not in s.lower() and "toogle" not in s.lower()
          # Ordinary English stays for the model, as a hint.
          and "kitty max" in s and "saddle bar" in s)
    check("your becomes you're",
          constrain("make sure your on the latest branch before you rebase",
                    "Make sure you're on the latest branch before you rebase.", pairs=[("your", "you're")]),
          lambda s: "you're" in s.lower() and "your on" not in s.lower())
    check("list marker and a name are both kept",
          constrain("Number one, group port API number two Grog users number three cursor",
                    "1. Group port API\n2. Groq users\n3. Cursor", pairs=[("grog", "Groq")]),
          lambda s: "groq" in s.lower() and "grog" not in s.lower() and "\n2." in s and "\n3." in s)
    check("a bad word does not ride along with a list marker",
          constrain("number two things to fix", "2. tasks to fix."),
          lambda s: "things" in s.lower() and "tasks" not in s.lower())
    check("playback still blocked beside an allowed name",
          constrain("check grog playback", "Check Groq playback is working.", pairs=[("grog", "Groq")]),
          lambda s: "groq" in s.lower() and "playback is working" not in s.lower())

    for cls, title, screen, want in [
        ("org.keepassxc.KeePassXC", "Passwords.kdbx", "", True),
        ("zen", "Sign in - Google Accounts — Zen Browser", "", True),
        ("zen", "Enter verification code | GitHub", "", True),
        ("zen", "Hyprland wiki — Zen Browser", "", False),
        ("cursor", "login.ts - rice - Cursor", "", False),
        ("kitty", "zsh", "$ sudo pacman -Syu\n[sudo] password for me: ", True),
        ("kitty", "ssh", "me@host's password:", True),
        ("kitty", "gpg", "Enter passphrase for key:", True),
        ("kitty", "nvim", "the password field is broken: fix it\n-- INSERT --", False),
        ("kitty", "claude", "> tell me about the login page\n  ? for shortcuts", False),
    ]:
        got = private_reason(cls, title, screen)
        check(f"private {cls} {title[:20]!r}", got, lambda g, w=want: bool(g) == w)
    table = {"my email": "me@example.com", "sign off": "Thanks,\nM"}
    check("snippet said alone", snippet("My email.", table) or "", lambda s: s == "me@example.com")
    check("snippet with insert and please", snippet("Insert sign off, please.", table) or "",
          lambda s: s == "Thanks,\nM")
    check("snippet inside a sentence is not a trigger", snippet("send it to my email today", table) or "",
          lambda s: s == "")
    for heard, model, want in [
        ("we need three things first fix the login bug second update the docs third ship the release",
         "We need three things:\n1. Fix the login bug\n2. Update the docs\n3. Ship the release", None),
        ("here are the items bullet fix login bullet update docs bullet ship release",
         "Here are the items:\n- Fix login\n- Update docs\n- Ship release", None),
        ("number eleven check the logs", "11. Check the logs", None),
        ("I do not want the blue button no wait make it green", "Make it green.", None),
        ("I do not want the blue button make it green", "Make it green.", "I do not want the blue button make it green."),
    ]:
        check(f"list/take-back {heard[:30]!r}", constrain(heard, model), lambda g, m=model, w=want: g == (w or m))
    for said, want in [
        ("Send it to my email today.", "Send it to me@example.com today."),
        ("You can reach me at my email address.", "You can reach me at me@example.com."),
        ("My email is broken again.", "My email is broken again."),
        ("I need to change my email.", "I need to change my email."),
        ("The problem is my email keeps bouncing.", "The problem is my email keeps bouncing."),
        ("Send the sign off to my emails folder.", "Send the sign off to my emails folder."),
    ]:
        check(f"inline snippet {said!r}", expand_inline(said, table), lambda g, w=want: g == w)
    check("t3code login thread not private", private_reason("com.t3tools.T3Code", "Fix login password bug", ""),
          lambda s: s == "")
    check("sentence-initial and may go where the model starts a sentence",
          constrain("to do this and also think about it", "to do this. Also think about it."),
          lambda s: s == "to do this. Also think about it.")
    old_st = os.environ.get("PP_SCREEN_TERMS")
    try:
        os.environ["PP_SCREEN_TERMS"] = "kuwai Autotabi"
        check("screen term allows kuwai",
              constrain("fix the huai config", "Fix the kuwai config."),
              lambda s: "kuwai" in s and "huai" not in s)
    finally:
        if old_st is None:
            os.environ.pop("PP_SCREEN_TERMS", None)
        else:
            os.environ["PP_SCREEN_TERMS"] = old_st

    prep = prepare_payload({
        "raw": "open the kite eye scheduler in hyprland",
        "mode": "terminal",
        "cls": "Cursor",
        "title": "kaitai-inference/src/scheduler.rs",
        "screen_raw": "export API_KEY=sk-abcdefghijklmnopqrstuv\nfn dispatch_waybar()",
        "app_ctx": True,
        "screen_ctx": True,
        "private_guard": True,
    })
    check("prepare single-call batch", str(prep), lambda _: (
        prep["private_why"] == ""
        and prep["title_pair"] == "kite eye\tkaitai"
        and "sk-abc" not in prep["screen"]
        and "dispatchwaybar" in prep["screen_terms"]
    ))

    # Tier 1 regression cases: negation flips, digit flips, spoken number value mismatch, tag neutralization
    check("negation cant->can blocked",
          constrain("I can't make it on Friday", "I can make it on Friday."),
          lambda s: "can't" in s.lower())
    check("negation dont->do blocked",
          constrain("we don't need the cache", "We do need the cache."),
          lambda s: "don't" in s.lower())
    check("negation isnt->is blocked",
          constrain("it isn't working", "It is working."),
          lambda s: "isn't" in s.lower())
    check("number fifteen->50 blocked",
          constrain("fifteen seconds", "50 seconds"),
          lambda s: "fifteen" in s.lower() and "50" not in s)
    check("number fifteen->15 allowed",
          constrain("fifteen seconds", "15 seconds"),
          lambda s: "15" in s and "fifteen" not in s.lower())
    check("digit 15->16 blocked",
          constrain("15 seconds", "16 seconds"),
          lambda s: "15" in s and "16" not in s)
    check("whole-output negation invariant",
          str(output_invariants_ok("I can't make it", "I can make it.")),
          lambda s: s == "False")
    check("whole-output self-correction negation allowed",
          str(output_invariants_ok("I don't think no wait I do think it works", "I do think it works.")),
          lambda s: s == "True")
    check("whole-output invented first-person blocked",
          str(output_invariants_ok("Fix the build error", "I fixed the build error.")),
          lambda s: s == "False")
    check("tag neutralization escapes reserved only",
          neutralize_tags("<div>keep</div> </screen> <dictation>x</dictation> Vec<T>"),
          lambda s: "<div>keep</div>" in s and "Vec<T>" in s and "</screen>" not in s and "<dictation>" not in s)
    check("rejected replacement keeps the period after it",
          constrain("we need the tasks then we deploy", "We need the things. Then we deploy."),
          lambda s: s == "We need the tasks. Then we deploy.")
    check("spoken digits inside names allowed",
          constrain("deploy to e c two then ping me", "Deploy to EC2. Then ping me."),
          lambda s: s == "Deploy to EC2. Then ping me.")
    check("not actually cut blocked",
          str(output_invariants_ok("it's not actually broken", "It's broken.")
              or "not" not in constrain("it's not actually broken", "It's broken.")),
          lambda s: s == "False")
    check("no actually self-correction allowed",
          str(output_invariants_ok("no actually use the cache", "Use the cache.")),
          lambda s: s == "True")
    check("lemme is first person",
          str(output_invariants_ok("lemme check the logs", "Let me check the logs.")),
          lambda s: s == "True")
    check("with out respelled",
          constrain("ship it with out tests", "Ship it without tests."),
          lambda s: "without" in s)
    check("sentence-initial and dropped cleanly",
          constrain("you can do this and also think about it", "You can do this. Also, think about it."),
          lambda s: s == "You can do this. Also, think about it.")
    check("two items are not a false start",
          constrain("fix the header fix the footer", "Fix the footer."),
          lambda s: "header" in s)
    check("trailing well kept, trailing okay dropped",
          constrain("it works well", "It works.") + " | " + constrain("we need to fix it okay", "We need to fix it."),
          lambda s: s == "It works well. | We need to fix it.")
    check("like before an article kept",
          constrain("make it like the old one", "Make it the old one."),
          lambda s: "like the" in s)
    check("interleaved stutter dropped",
          constrain("only one disk is being shown shown also also there is one", "Only one disk is being shown. Also, there is one."),
          lambda s: s == "Only one disk is being shown. Also, there is one.")
    check("like stays unless it glues a new sentence",
          constrain("we are going to completely like improve it", "We are going to completely improve it.")
          + " | " + constrain("it looks like a bug", "It looks a bug.")
          + " | " + constrain("I like the red one", "I the red one.")
          + " | " + constrain("we ship it like we fix the docs", "We ship it. We fix the docs."),
          lambda s: s == "We are going to completely like improve it. | It looks like a bug. | I like the red one."
                       " | We ship it. We fix the docs.")
    check("false start opening with okay dropped",
          constrain("fix it okay before that before starting that I need things",
                    "Fix it. Before starting that, I need things."),
          lambda s: s == "Fix it. Before starting that, I need things.")
    check("false start dropped",
          constrain("fix all the things we have we need to fix", "Fix all the things we need to fix."),
          lambda s: s == "Fix all the things we need to fix.")
    check("reversal across a negation kept",
          constrain("I don't I do want it", "I do want it."),
          lambda s: "don't" in s)
    check("mid-sentence and still restored",
          constrain("apples and oranges", "Apples, oranges."),
          lambda s: "and" in s)
    check("number values keep sign and separators",
          " | ".join(constrain(r, m) for r, m in [
              ("set it to 1.25 volts now", "Set it to 125 volts now."),
              ("it was -5 degrees outside", "It was 5 degrees outside."),
              ("use one point five volts", "Use 15 volts."),
              ("use one point five volts", "Use 1.5 volts."),
              ("open port four zero", "Open port 4."),
              ("meet at three thirty", "Meet at 3:30."),
              ("about two fifty for lunch", "About 250 for lunch."),
              ("in nineteen eighty four", "In 1984."),
          ]),
          lambda s: s == "Set it to 1.25 volts now. | It was -5 degrees outside. | Use one point five volts."
                       " | Use 1.5 volts. | Open port four zero. | Meet at three thirty."
                       " | About two fifty for lunch. | In 1984.")
    check("content the deletion rules must keep",
          " | ".join(constrain(r, m) for r, m in [
              ("we should not scratch that or move it", "We should move it."),
              ("send to Alice then send to Bob", "Send to Bob."),
              ("if the path fails turn right", "If the path fails turn."),
              ("compare lakes like Erie and Ontario", "Compare lakes Erie and Ontario."),
              ("I don't want scratch that I want the red one", "I want the red one."),
          ]),
          lambda s: s == "We should not scratch that or move it. | Send to Alice then send to Bob."
                       " | If the path fails turn right. | Compare lakes like Erie and Ontario."
                       " | I want the red one.")
    check("grok review: contractions, items, like, tags, so, doubles",
          " | ".join(constrain(r, m) for r, m in [
              ("I'd like to ship it today", "I like to ship it today."),
              ("I'll check the logs now", "I check the logs now."),
              ("we'll ship it Friday", "Well ship it Friday."),
              ("we're late for the meeting", "were late for the meeting."),
              ("buy milk buy eggs", "Buy eggs."),
              ("we have we need to fix this", "We need to fix this."),
              ("works like magic", "Works magic."),
              ("that's okay", "That's."),
              ("so much better this way", "Much better this way."),
              ("apples and oranges", "Apples, oranges."),
              ("I had had enough of it", "I had enough of it."),
              ("no no no don't do that", "No, don't do that."),
              ("we need need to fix it", "We need to fix it."),
              ("all the disks in the fast fast fast fetch", "All the disks in the fastfetch."),
          ]),
          lambda s: s == "I'd like to ship it today. | I'll check the logs now. | We'll ship it Friday."
                       " | We're late for the meeting. | Buy milk buy eggs. | We need to fix this."
                       " | Works like magic. | That's okay. | So much better this way. | Apples and oranges."
                       " | I had had enough of it. | No no no, don't do that. | We need to fix it."
                       " | All the disks in the fastfetch.")
    check("a restart said word for word goes; numbers and two items stay",
          " | ".join(constrain(r, m) for r, m in [
              ("What is the what is the current situation of this", "What is the current situation of this?"),
              ("so the idea is so the idea is we cache the tokens", "So the idea is we cache the tokens."),
              ("I do not want I do not want blue", "I do not want blue."),
              ("my code is 1 2 3 1 2 3", "My code is 1 2 3."),
              ("fix the header fix the footer", "Fix the footer."),
          ]),
          lambda s: s == "What is the current situation of this? | So the idea is we cache the tokens."
                       " | I do not want blue. | My code is 1 2 3 1 2 3. | Fix the header fix the footer.")
    check("trivial short takes",
          f"{is_trivial('Apple Music')},{is_trivial('New thread.')},{is_trivial('um okay')},"
          f"{is_trivial('the the')},{is_trivial('Go home', hints='x')},{is_trivial('erase a PR')}",
          lambda s: s == "True,True,False,False,False,False")
    check("numbers only detection",
          f"{is_numbers_only('192.168.1.1')},{is_numbers_only('three hundred')},{is_numbers_only('42 89')}",
          lambda s: s == "True,False,True")

    if fails:
        print("\n".join(fails))
        return 1
    print(f"gate selftest ok")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
