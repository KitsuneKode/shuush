#!/usr/bin/env python3
"""How a word of yours sounds, so the recogniser's guess becomes its spelling.

~/.config/voxtype/sounds-like.tsv, one term a line, beside vocabulary.txt:

    kuwai<TAB>kawaii, kowai
    shiori<TAB>she or he

apply() rewrites each heard phrase to its term before the model sees the
text: whole words only (never inside a longer word or a hyphenated one), any
spacing between a phrase's words, and the case the speaker gave it ("Kawaii"
at a sentence start becomes "Kuwai", "KAWAII" becomes "KUWAI"); a term with a
capital of its own (Hyprland) is always written its way. One pass, longest
phrase first, so a rewrite is never rewritten again.

A phrase that would change what was said is refused when it is added and
skipped when it is read: a negation, a number, a single function word, two
function words, the term itself. Those are the gate's invariants; a phrase
that broke them would make every take with it fall back to the heard words.

    shuush_sounds_like.py apply      stdin -> stdout
    shuush_sounds_like.py list       term<TAB>phrases
    shuush_sounds_like.py add TERM PHRASE[, PHRASE...]
    shuush_sounds_like.py remove TERM
"""
from __future__ import annotations

import os
import re
import sys
import tempfile
from pathlib import Path
from typing import NamedTuple

MAX_WORDS = 4
MAX_CHARS = 40
MAX_PHRASES = 12
MAX_RULES = 500

HEADER = ("# Sounds like: a term, a tab, then what the recogniser hears instead,\n"
          "# separated by commas. Rewritten before the model sees the text.\n")

NEGATIONS = frozenset(
    "no not nor never none nobody nothing nowhere neither without cannot cant "
    "dont doesnt didnt isnt arent wasnt werent wont wouldnt shouldnt couldnt "
    "hasnt havent hadnt aint".split())
NUMBERS = frozenset(
    "zero oh one two three four five six seven eight nine ten eleven twelve thirteen "
    "fourteen fifteen sixteen seventeen eighteen nineteen twenty thirty forty fifty "
    "sixty seventy eighty ninety hundred thousand million billion first second third "
    "half quarter double triple".split())
FUNCTION = frozenset(
    "a an the i you he she it we they me him her us them my your his its our their "
    "to of in on at by for with from as and or but if so is are was were be been am "
    "do does did have has had will would can could should may might this that these "
    "those there here what who how why when where yes yeah ok okay uh um".split())

_WORD = re.compile(r"[^\W_]+(?:['’][^\W_]+)*")


class Rule(NamedTuple):
    term: str
    phrases: tuple[str, ...]


def path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "voxtype" / "sounds-like.tsv"


def norm(phrase: str) -> str:
    return " ".join(w.lower().replace("’", "'") for w in _WORD.findall(phrase or ""))


def _key(word: str) -> str:
    return word.replace("'", "")


def term_problem(term: str) -> str:
    t = (term or "").strip()
    if not t:
        return "empty"
    if len(t) > MAX_CHARS:
        return "too long"
    if any(c in t for c in "\t\n\r#,"):
        return "a tab, a comma or a #"
    if not _WORD.search(t):
        return "no letters"
    return ""


def phrase_problem(term: str, phrase: str) -> str:
    """Why `phrase` may not be rewritten to `term`, or ""."""
    p = norm(phrase)
    words = p.split()
    if not words:
        return "empty"
    if len(words) > MAX_WORDS or len(p) > MAX_CHARS:
        return "too long"
    if re.search(r"\d", p):
        return "a number"
    keys = [_key(w) for w in words]
    if any(k in NEGATIONS or w.endswith("n't") for w, k in zip(words, keys)):
        return "a negation"
    if any(k in NUMBERS for k in keys):
        return "a number"
    if p == norm(term):
        return "the term itself"
    if len(words) <= 2 and all(k in FUNCTION for k in keys):
        return "ordinary words"
    if len(re.sub(r"[^0-9a-z]", "", p)) < 3:
        return "too short"
    return ""


def _split_phrases(field: str) -> list[str]:
    return [p.strip() for p in re.split(r"[,;]", field or "") if p.strip()]


def parse(text: str) -> list[Rule]:
    """The rules in a sounds-like.tsv's text; a bad phrase or line is skipped,
    a phrase already claimed by an earlier term stays with that term."""
    rules: list[Rule] = []
    claimed: set[str] = set()
    terms: dict[str, int] = {}
    for line in (text or "").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        term, _, rest = line.partition("\t")
        term = term.strip()
        if term_problem(term):
            continue
        kept = []
        for ph in _split_phrases(rest):
            n = norm(ph)
            if n in claimed or phrase_problem(term, ph):
                continue
            claimed.add(n)
            kept.append(n)
        kept = kept[:MAX_PHRASES]
        if not kept:
            continue
        at = terms.get(term.lower())
        if at is not None:
            old = rules[at]
            rules[at] = Rule(old.term, (old.phrases + tuple(kept))[:MAX_PHRASES])
            continue
        if len(rules) >= MAX_RULES:
            break
        terms[term.lower()] = len(rules)
        rules.append(Rule(term, tuple(kept)))
    return rules


def render(rules: list[Rule]) -> str:
    return HEADER + "".join(f"{r.term}\t{', '.join(r.phrases)}\n" for r in rules)


def load(p: Path | None = None) -> list[Rule]:
    try:
        return parse((p or path()).read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return []


def save(rules: list[Rule], p: Path | None = None) -> None:
    target = p or path()
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(target.parent), prefix=".sounds-like.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(render(rules))
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def add(term: str, phrases: list[str] | str, p: Path | None = None) -> tuple[list[str], list[tuple[str, str]]]:
    """Add `phrases` to `term`. Returns (added, [(phrase, why refused)])."""
    term = (term or "").strip()
    why = term_problem(term)
    items = _split_phrases(phrases) if isinstance(phrases, str) else [x for x in phrases if x and x.strip()]
    if why:
        return [], [(x, why) for x in items] or [("", why)]
    rules = load(p)
    owner = {ph: r.term for r in rules for ph in r.phrases}
    added: list[str] = []
    refused: list[tuple[str, str]] = []
    mine = next((r for r in rules if r.term.lower() == term.lower()), None)
    have = list(mine.phrases) if mine else []
    for ph in items:
        n = norm(ph)
        why = phrase_problem(term, ph)
        if not why and n in owner and owner[n].lower() != term.lower():
            why = f"already sounds like {owner[n]}"
        if not why and (n in have or n in added):
            why = "already there"
        if not why and len(have) + len(added) >= MAX_PHRASES:
            why = "too many for one term"
        if why:
            refused.append((ph, why))
        else:
            added.append(n)
    if added:
        if mine:
            rules = [Rule(r.term, r.phrases + tuple(added)) if r is mine else r for r in rules]
        else:
            rules.append(Rule(term, tuple(added)))
        save(rules, p)
    return added, refused


def remove(term: str, phrase: str = "", p: Path | None = None) -> Rule | None:
    """Remove a term's whole rule, or one phrase of it. Returns what was removed."""
    rules = load(p)
    want = (term or "").strip().lower()
    for i, r in enumerate(rules):
        if r.term.lower() != want:
            continue
        if phrase:
            n = norm(phrase)
            if n not in r.phrases:
                return None
            left = tuple(x for x in r.phrases if x != n)
            rules[i:i + 1] = [Rule(r.term, left)] if left else []
            save(rules, p)
            return Rule(r.term, (n,))
        del rules[i]
        save(rules, p)
        return r
    return None


def cased(term: str, got: str) -> str:
    """`term` in the case the speaker gave `got`, unless the term has its own."""
    if any(c.isupper() for c in term):
        return term
    letters = [c for c in got if c.isalpha()]
    if len(letters) > 1 and all(c.isupper() for c in letters):
        return term.upper()
    if got[:1].isupper():
        return term[:1].upper() + term[1:]
    return term


def _pattern(phrase: str) -> str:
    words = [re.escape(w).replace("'", "['’]") for w in phrase.split()]
    return r"\s+".join(words)


_CACHE: dict[tuple[Rule, ...], tuple[re.Pattern, dict[str, str]] | None] = {}


def _compiled(rules: list[Rule]) -> tuple[re.Pattern, dict[str, str]] | None:
    key = tuple(rules)
    if key in _CACHE:
        return _CACHE[key]
    table: dict[str, str] = {}
    for r in rules:
        for ph in r.phrases:
            table.setdefault(ph, r.term)
    if not table:
        _CACHE[key] = None
        return None
    order = sorted(table, key=lambda ph: (-len(ph.split()), -len(ph)))
    body = "|".join(_pattern(ph) for ph in order)
    pat = re.compile(r"(?<![\w\-])(?<!\w['’])(?:" + body + r")(?![\w])(?!-\w)", re.I)
    if len(_CACHE) > 16:
        _CACHE.clear()
    _CACHE[key] = (pat, table)
    return _CACHE[key]


def apply(text: str, rules: list[Rule] | None = None) -> str:
    """Each heard phrase in `text` written as its term (see the module doc)."""
    if not text:
        return text
    got = _compiled(load() if rules is None else rules)
    if got is None:
        return text
    pat, table = got

    def swap(m: re.Match) -> str:
        term = table.get(norm(m.group(0)))
        return cased(term, m.group(0)) if term else m.group(0)

    return pat.sub(swap, text)


def main(argv: list[str]) -> int:
    cmd = argv[1] if len(argv) > 1 else ""
    if cmd == "apply":
        sys.stdout.write(apply(sys.stdin.read()))
    elif cmd == "list":
        for r in load():
            print(f"{r.term}\t{', '.join(r.phrases)}")
    elif cmd == "add" and len(argv) >= 4:
        added, refused = add(argv[2], " ".join(argv[3:]))
        for ph in added:
            print(f"{argv[2]} ← {ph}")
        for ph, why in refused:
            print(f"not added: {ph} ({why})", file=sys.stderr)
        return 0 if added else 1
    elif cmd == "remove" and len(argv) == 3:
        return 0 if remove(argv[2]) else 1
    else:
        print("usage: shuush_sounds_like.py apply | list | add TERM PHRASE[, PHRASE...] | remove TERM",
              file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
