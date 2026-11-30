#!/usr/bin/env python3
"""What is wrong in the takes already typed: rates from the owner's history.

Reads `$XDG_STATE_HOME/voxtype/history.jsonl` (raw and clean pairs), the
learned vocabulary and corrections, and nothing else. No model runs and
nothing leaves the machine. Examples are printed redacted: every content
word becomes a placeholder (w1, W2 for a capitalised one, <term> for a
vocabulary term, N for a number), so the report shows the shape of a
mistake and none of what was said.

    python3 tests/eval/history_audit.py                 # counts and rates
    python3 tests/eval/history_audit.py --examples 3    # + redacted examples
    python3 tests/eval/history_audit.py --since 2026-11-15 --json
"""
from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent / "libexec"))

STATE = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
CONF = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "voxtype"

WORD = re.compile(r"[A-Za-z0-9]+(?:['’][A-Za-z]+)*")
FILLER_SOUNDS = frozenset("um umm uh uhh uhm erm er ah hmm mhm".split())
SOFT_FILLERS = ("you know", "basically", "kind of", "sort of", "i guess")
# A marker that takes words back on its own.
STRONG_CUES = ("no wait", "wait no", "oh wait", "scratch that", "strike that", "or rather",
               "let me rephrase", "no actually", "actually no", "no i mean", "no sorry", "sorry no",
               "no make it", "no make that", "make that")
WEAK_CUES = ("actually", "i mean", "sorry", "i meant")
CUE_WORDS = frozenset(w for c in STRONG_CUES + WEAK_CUES for w in c.split())
WEEKDAYS = frozenset("monday tuesday wednesday thursday friday saturday sunday today tomorrow tonight yesterday".split())
MONTHS = frozenset("january february march april may june july august september october november december".split())
NUMWORDS = frozenset(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
    "seventeen eighteen nineteen twenty thirty forty fifty sixty seventy eighty ninety hundred thousand "
    "million half noon midnight".split())
QUESTION_START = frozenset(
    "what why how when where who which whose can could would will should shall is are am was were do does "
    "did have has".split())
SHELL_WORDS = frozenset(
    "git ls cd cat rm mv cp npm npx pnpm bun yarn cargo make sudo systemctl journalctl docker kubectl "
    "python python3 pip uv grep rg find ssh curl wget tar chmod chown mkdir touch echo export source "
    "claude codex gh brew pacman yay paru nvim vim code shuush voxtype kuwai hyprctl".split())
NEGATIONS = frozenset(
    "no not never none nothing nobody without cannot cant dont doesnt didnt isnt arent wasnt werent wont "
    "wouldnt couldnt shouldnt havent hasnt hadnt".split())
ENUM_RE = re.compile(
    r"\b(?:number|point|step|item|option)\s+(?:one|1)\b.*\b(?:number|point|step|item|option)\s+(?:two|2)\b"
    r"|\bfirst(?:ly)?\b.{3,200}?\bsecond(?:ly)?\b.{3,200}?\bthird(?:ly)?\b"
    r"|\bbullet(?: point)?\b.*\bbullet(?: point)?\b", re.I | re.S)
LIST_LINE = re.compile(r"(?m)^\s*(?:\d+[.)]|[-*•])\s+\S")


def _keys(text: str) -> list[str]:
    return [w.lower().replace("’", "'").replace("'", "") for w in WORD.findall(text)]


def _function_words() -> frozenset[str]:
    try:
        import voxtype_pp_gate as g
        base = set(g.STOP) | set(g.DISCOURSE)
    except Exception:  # noqa: BLE001 - the audit runs without the gate too
        base = set()
    base |= set(
        "a an the in on to is it of and or for as at be by do if we he she me my so no not but from with that "
        "this was are were you your its i am been being have has had does did can will just than then them "
        "they their there here what when where who how into over also too very really some any all more "
        "about would could should let lets im ive ill id dont doesnt didnt isnt arent wasnt cant wont thats "
        "whats theres its youre were theyre okay ok yeah like well now up out get got go going want need "
        "make one two".split())
    return frozenset(base)


FUNCTION = _function_words()


def load_vocab() -> list[str]:
    terms: list[str] = []
    for p in [CONF / "vocabulary.txt", *sorted((CONF / "vocabulary.d").glob("*.txt"))]:
        try:
            for line in p.read_text(encoding="utf-8").splitlines():
                line = line.split("#", 1)[0].strip()
                if line:
                    terms.extend(t.strip() for t in line.split(",") if t.strip())
        except OSError:
            continue
    return terms


def load_pairs() -> list[tuple[str, str, str]]:
    out = []
    try:
        lines = (CONF / "corrections.tsv").read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    for line in lines:
        if not line.strip() or line.startswith("#"):
            continue
        f = line.split("\t")
        if len(f) >= 2 and f[0].strip() and f[1].strip():
            out.append((f[0].strip().lower(), f[1].strip(), f[2].strip() if len(f) > 2 else ""))
    return out


# ── Redaction ────────────────────────────────────────────────────────────

def redactor(vocab: list[str]):
    vocab_keys = {re.sub(r"[^a-z0-9]", "", t.lower()) for t in vocab}
    keep = FUNCTION | CUE_WORDS | FILLER_SOUNDS | NUMWORDS | WEEKDAYS | MONTHS | QUESTION_START | frozenset(
        "number point step item first second third firstly secondly thirdly bullet".split())

    def make():
        names: dict[str, str] = {}

        def red(text: str) -> str:
            def sub(m: re.Match) -> str:
                w = m.group(0)
                k = w.lower().replace("’", "'")
                if re.fullmatch(r"\d+", w):
                    return "N"
                if re.sub(r"[^a-z0-9]", "", k) in vocab_keys:
                    return "<term>"
                if k.replace("'", "") in keep or k in keep:
                    return w
                if k not in names:
                    names[k] = f"w{len(names) + 1}"
                tag = names[k]
                return tag.upper() if w[:1].isupper() else tag
            return WORD.sub(sub, text)
        return red
    return make


# ── Detectors ────────────────────────────────────────────────────────────

def _is_command(clean: str) -> bool:
    k = _keys(clean)
    return bool(k) and (k[0] in SHELL_WORDS or "/" in clean.split()[0] or clean.lstrip().startswith(("-", "~", "./")))


def fillers_left(raw: str, clean: str) -> dict:
    ck = _keys(clean)
    sounds = [w for w in ck if w in FILLER_SOUNDS]
    # "what kind of", "do you know", "you know what" are words, not filler.
    soft = [p for p in SOFT_FILLERS
            if re.search(rf"(?<!what )(?<!which )(?<!this )(?<!that )(?<!some )(?<!any )(?<!the )(?<!a )"
                         rf"(?<!do )(?<!did )(?<!if )(?<!don't )(?<![\w']){p}(?![\w'])"
                         rf"(?! (?:what|how|if|that|where|who|when|why|the|a|an|it|this|him|her|them))", clean, re.I)]
    stutter = [m.group(1).lower() for m in re.finditer(r"(?<![\w'])([A-Za-z']+)[ ,]+(\1)(?![\w'])", clean, re.I)
               if m.group(1).lower() in FUNCTION
               and m.group(1).lower() not in ("had", "that", "no", "yeah", "very", "so", "bye", "hello")]
    return {"sounds": sounds, "soft": soft, "stutter": stutter}


def _kind(w: str) -> str:
    w = w.lower().strip(".,!?")
    if re.fullmatch(r"\$?\d+(?:[.:]\d+)?(?:st|nd|rd|th|am|pm|%)?", w) or w in NUMWORDS:
        return "num"
    if w in WEEKDAYS:
        return "day"
    if w in MONTHS:
        return "month"
    return ""


def corrections(raw: str, clean: str) -> dict:
    """A self-correction cue in what was said, and whether the clean text
    still carries both versions."""
    rl, cl = raw.lower(), clean.lower()
    found = []
    for cue in STRONG_CUES:
        if re.search(rf"(?<![\w']){cue.replace(' ', r'[\s,]+')}(?![\w'])", rl):
            kept = bool(re.search(rf"(?<![\w']){cue.replace(' ', r'[\s,.]+')}(?![\w'])", cl))
            found.append({"cue": cue, "strong": True, "kept_cue": kept, "both_kept": kept})
    if not found:
        for cue in WEAK_CUES:
            for m in re.finditer(rf"(?<![\w']){cue}(?![\w'])[,.]?\s+(\S+)", rl):
                before = rl[:m.start()].split()[-1:] or [""]
                after = m.group(1)
                kind = _kind(after)
                # "at 3, actually 4", "Friday, I mean Monday": the same kind of
                # thing on both sides is a correction.
                if kind and _kind(before[0]) == kind:
                    b, a = before[0].strip(".,"), after.strip(".,")
                    both = _present(b, cl) and _present(a, cl)
                    found.append({"cue": cue, "strong": False, "kept_cue": cue in cl, "both_kept": both})
    return {"found": found}


_NUM = {"one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6", "seven": "7",
        "eight": "8", "nine": "9", "ten": "10", "eleven": "11", "twelve": "12"}


def _present(word: str, text: str) -> bool:
    cands = {word, _NUM.get(word, word)}
    cands |= {k for k, v in _NUM.items() if v == word}
    return any(re.search(rf"(?<![\w']){re.escape(c)}(?![\w'])", text) for c in cands)


def punctuation(clean: str, mode: str) -> list[str]:
    issues = []
    text = clean.strip()
    if not text:
        return issues
    words = _keys(text)
    command = _is_command(text)
    if len(words) >= 4 and text[:1].islower() and not command:
        issues.append("lowercase start")
    if re.search(r"[.!?]\s+[a-z]", text) and not re.search(r"https?://|\w\.\w+/", text):
        issues.append("lowercase after sentence end")
    if re.search(r"(?<![\w'’/.-])i(?![\w'’/.-])", text) and not command:
        issues.append("lowercase i")
    if re.search(r"[a-z]{2}[.!?][A-Z][a-z]", text) and not re.search(r"\w\.[A-Z][a-z]+\.", text):
        issues.append("no space after sentence end")
    if any(a.lower() == b.lower() and a != b for a, b in re.findall(r"(?=\b([a-z]{2,}) ([A-Z][a-z]+)\b)", text)):
        issues.append("word doubled across a capital")
    if re.search(r"\s[,.;:!?](?!\w)", text):
        issues.append("space before punctuation")
    if re.search(r"(?<!\.)[,;:]{2,}|(?<!\.)\.\.(?!\.)|[.!?][,;]|,\.", text):
        issues.append("doubled punctuation")
    lines = [l for l in text.splitlines() if l.strip()]
    if len(words) >= 6 and not command and lines and lines[-1].rstrip()[-1:].isalnum() \
            and not LIST_LINE.match(lines[-1]):
        issues.append("no closing punctuation")
    if len(words) >= 45 and not re.search(r"[.!?\n]", text.rstrip(".!? ")):
        issues.append("run-on (45+ words, one sentence)")
    for s in re.split(r"(?<=[.!?])\s+|\n", text):
        sk = _keys(s)
        if 3 <= len(sk) <= 25 and sk[0] in QUESTION_START and s.rstrip().endswith(".") \
                and sk[0] not in ("what", "how", "when", "where", "which", "who") and len(sk) > 1 \
                and sk[1] in ("you", "we", "i", "it", "they", "there", "he", "she"):
            issues.append("question ending in a period")
            break
    return issues


def list_missed(raw: str, clean: str) -> bool | None:
    if not ENUM_RE.search(raw):
        return None
    return not LIST_LINE.search(clean)


def misspelt(clean: str, vocab: list[str], pairs: list[tuple[str, str, str]], mode: str) -> list[tuple[str, str]]:
    """Known terms written another way: a corrections.tsv heard form left in
    place, or a vocabulary term in other casing or split in two."""
    out = []
    cl = clean.lower()
    for heard, meant, kind in pairs:
        if kind == "hint" or heard == meant.lower():
            continue
        if re.search(rf"(?<![\w'/.-]){re.escape(heard)}(?![\w'/.-])", cl) and meant.lower() not in cl:
            out.append(("heard form kept", kind or "pair"))
    for term in vocab:
        if len(term) < 3 or not re.search(r"[A-Za-z]", term):
            continue
        flat = re.sub(r"[^a-z0-9]", "", term.lower())
        for m in re.finditer(r"(?<![\w/.@-])([A-Za-z0-9]+(?:[ -][A-Za-z0-9]+)?)(?![\w/.@-])", clean):
            got = m.group(1)
            if re.sub(r"[^a-z0-9]", "", got.lower()) != flat or got == term:
                continue
            if " " in got or "-" in got:
                if " " not in term and "-" not in term:
                    out.append(("split in two", "vocab"))
            elif term != term.lower() and mode != "terminal":
                out.append(("casing", "vocab"))
            elif term != term.lower() and mode == "terminal" and got[:1].islower() and got != got.lower():
                out.append(("casing", "vocab"))
            elif term != term.lower() and mode == "terminal" and not _is_command(clean):
                out.append(("casing", "vocab"))
    return out


def _close(a: str, pool: set[str]) -> bool:
    if a in pool:
        return True
    for b in pool:
        if len(a) >= 4 and len(b) >= 4 and difflib.SequenceMatcher(a=a, b=b).ratio() >= 0.72:
            return True
        if len(a) >= 4 and (a.startswith(b) or b.startswith(a)) and min(len(a), len(b)) >= 4:
            return True
    return False


LIST_WORDS = frozenset("number point step item bullet first second third firstly secondly thirdly".split())


def meaning(raw: str, clean: str, vocab_keys: set[str]) -> dict:
    """Content words the cleanup dropped or added, from a word alignment.
    A word swapped for another in the same place is a repair, not a drop;
    words a cue takes back, fillers, list words, numbers and a phrase said
    twice are not counted."""
    rk, ck = _keys(raw), _keys(clean)
    taken: set[int] = set()
    for i, w in enumerate(rk):
        two = " ".join(rk[i:i + 2])
        if w in ("actually", "sorry") or two in ("no wait", "wait no", "i mean", "or rather", "oh wait",
                                                  "make that", "no not"):
            taken |= set(range(max(0, i - 4), i))
        if two in ("scratch that", "strike that"):
            taken |= set(range(max(0, i - 12), i))

    def content(w: str) -> bool:
        return (w not in FUNCTION and w not in FILLER_SOUNDS and w not in CUE_WORDS and w not in LIST_WORDS
                and len(w) >= 3 and not w.isdigit() and w not in NUMWORDS)

    dropped: list[str] = []
    added: list[str] = []
    sm = difflib.SequenceMatcher(a=rk, b=ck, autojunk=False)
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal":
            continue
        a = [(i, rk[i]) for i in range(i1, i2) if content(rk[i]) and i not in taken]
        b = [ck[j] for j in range(j1, j2) if content(ck[j]) and ck[j] not in vocab_keys]
        if op == "replace" and (i2 - i1) <= 3 and (j2 - j1) <= 3:
            continue  # a repair in place ("w5" -> "W23"), or a word swapped
        # Said twice, written once: the word is still in the clean text.
        a = [w for i, w in a if w not in ck[max(0, j1 - 40):j2 + 40]]
        b = [w for w in b if w not in rk[max(0, i1 - 40):i2 + 40]]
        if op in ("delete", "replace"):
            dropped += [w for w in a if not _close(w, set(ck[max(0, j1 - 3):j2 + 3]))]
        if op in ("insert", "replace"):
            added += [w for w in b if not _close(w, set(rk[max(0, i1 - 3):i2 + 3]))]
    neg_raw = [i for i, w in enumerate(rk) if w in NEGATIONS and i not in taken
               and not (w == "no" and rk[i + 1:i + 2] == ["not"])]
    neg_lost = len(neg_raw) > sum(w in NEGATIONS for w in ck)
    return {"dropped": dropped, "added": added, "negation_lost": neg_lost}


# ── Report ───────────────────────────────────────────────────────────────

def audit(rows: list[dict], vocab: list[str], pairs, n_examples: int = 0) -> dict:
    make_red = redactor(vocab)
    vocab_keys = {re.sub(r"[^a-z0-9]", "", t.lower()) for t in vocab} | {
        re.sub(r"[^a-z0-9]", "", m.lower()) for _, m, _ in pairs}
    stats: dict[str, dict] = {}
    examples: dict[str, list] = {}

    def hit(name: str, row: dict, denom_ok: bool = True, detail: str = "") -> None:
        s = stats.setdefault(name, {"n": 0, "of": 0})
        s["n"] += 1
        if n_examples and len(examples.setdefault(name, [])) < n_examples:
            red = make_red()
            examples[name].append({"raw": red(row["raw"]), "clean": red(row["clean"]), "detail": detail})

    def seen(name: str) -> None:
        stats.setdefault(name, {"n": 0, "of": 0})["of"] += 1

    takes = [r for r in rows if r.get("raw", "").strip() and r.get("clean", "").strip()]
    by_via: dict[str, dict[str, int]] = {}
    for r in takes:
        raw, clean, mode = r["raw"], r["clean"], r.get("mode", "default")
        if r.get("via") in ("passthrough",):
            continue
        for k in ("fillers: sounds left", "fillers: stutter left", "fillers: soft phrase kept",
                  "punctuation/caps: any issue", "names/terms: misspelt but known", "meaning: content words dropped (2+)",
                  "meaning: content words added (2+)", "meaning: negation lost"):
            seen(k)
        f = fillers_left(raw, clean)
        if f["sounds"]:
            hit("fillers: sounds left", r, detail=",".join(f["sounds"]))
        if f["stutter"]:
            hit("fillers: stutter left", r, detail=",".join(f["stutter"]))
        if f["soft"]:
            hit("fillers: soft phrase kept", r, detail=",".join(f["soft"]))
        c = corrections(raw, clean)
        for x in c["found"]:
            name = "self-correction: strong cue" if x["strong"] else "self-correction: weak cue, same kind both sides"
            seen(name)
            if x["both_kept"]:
                hit(name, r, detail=x["cue"])
        p = punctuation(clean, mode)
        v = by_via.setdefault(str(r.get("via") or "unrecorded"), {"takes": 0, "punct": 0})
        v["takes"] += 1
        v["punct"] += bool(p)
        if p:
            hit("punctuation/caps: any issue", r, detail=",".join(p))
            for issue in p:
                stats.setdefault(f"  punct: {issue}", {"n": 0, "of": None})["n"] += 1
        lm = list_missed(raw, clean)
        if lm is not None:
            seen("lists: enumerated, not formatted")
            if lm:
                hit("lists: enumerated, not formatted", r)
        ms = misspelt(clean, vocab, pairs, mode)
        if ms:
            hit("names/terms: misspelt but known", r, detail=",".join(sorted({a for a, _ in ms})))
            for why, _ in ms:
                stats.setdefault(f"  terms: {why}", {"n": 0, "of": None})["n"] += 1
        mg = meaning(raw, clean, vocab_keys)
        if len(mg["dropped"]) >= 2:
            hit("meaning: content words dropped (2+)", r, detail=f"{len(mg['dropped'])} dropped")
        if len(mg["added"]) >= 2:
            hit("meaning: content words added (2+)", r, detail=f"{len(mg['added'])} added")
        if mg["negation_lost"]:
            hit("meaning: negation lost", r)
    return {"takes": len(takes), "stats": stats, "examples": examples, "by_via": by_via}


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--history", default=str(STATE / "voxtype/history.jsonl"))
    ap.add_argument("--since", default="", help="only takes on or after this date (YYYY-MM-DD)")
    ap.add_argument("--examples", type=int, default=0, help="redacted examples per finding")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    rows = []
    for line in Path(a.history).read_text(encoding="utf-8").splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if a.since and str(r.get("ts", "")) < a.since:
            continue
        rows.append(r)
    res = audit(rows, load_vocab(), load_pairs(), a.examples)
    if a.json:
        print(json.dumps(res, indent=1, ensure_ascii=False))
        return 0
    print(f"{res['takes']} takes ({a.history}{', since ' + a.since if a.since else ''})")
    order = ["fillers", "self-correction", "punctuation", "  punct", "lists", "names", "  terms", "meaning"]
    for name, s in sorted(res["stats"].items(), key=lambda kv: next(
            (i for i, p in enumerate(order) if kv[0].startswith(p)), 99)):
        if s["of"] is None:
            print(f"    {name:<52} {s['n']:>4}")
        else:
            rate = f"{100 * s['n'] / s['of']:5.1f}%" if s["of"] else "   - "
            print(f"  {name:<54} {s['n']:>4} / {s['of']:<4} {rate}")
        for ex in res["examples"].get(name, []):
            print(f"      raw:   {ex['raw']}")
            print(f"      clean: {ex['clean']}   [{ex['detail']}]")
    print("  punctuation/caps by path (via): " + ", ".join(
        f"{k} {v['punct']}/{v['takes']}" for k, v in sorted(res["by_via"].items(), key=lambda kv: -kv[1]["takes"])))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
