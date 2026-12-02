"""Distil recurring dictation vocabulary locally and expire old history."""

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import re
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from voxtype_storage import atomic_write, dictation_row, history_lines, locked

START = "<!-- shuush:generated -->"
END = "<!-- /shuush:generated -->"
TITLE = """# Dictation memory

## Vocabulary

<!-- Add one name or term per bullet. -->

## Style

<!-- Add punctuation, capitalization or layout preferences as bullets.
     Use a heading like "Style: chat" or "Style: terminal" for a destination. -->
"""
TOKEN = re.compile(r"[^\W\d_][\w+-]{1,47}", re.UNICODE)
ADDRESS = re.compile(r"(?:\S+@\S+|(?:https?://|www\.)\S+)", re.I)
RETENTION = 90
MAX_TERMS = 48
MAX_CORRECTIONS = 24


def read_memory(path):
    try:
        with path.open(encoding="utf-8", errors="replace") as stream:
            return stream.read(65537)
    except FileNotFoundError:
        return ""


def sections(doc):
    found = defaultdict(list)
    current = ""
    for line in doc.splitlines():
        if line.startswith("#"):
            current = line.lstrip("#").strip().lower()
        elif line.startswith("- "):
            found[current].append(line[2:].strip())
    return found


def recurring_terms(rows):
    from voxtype_learn import STOPWORDS, _common_words
    from voxtype_pp_gate import GENERIC, _is_identifier, looks_like_password, redact

    counts = Counter()
    for row in rows:
        if not dictation_row(row) or row.get("via") == "snippet":
            continue
        text = row.get("clean") or row.get("raw") or ""
        text = ADDRESS.sub(" ", redact(text))
        terms = set()
        for term in TOKEN.findall(text):
            plain = term.lower()
            if plain in STOPWORDS or plain in GENERIC or looks_like_password(term):
                continue
            if _is_identifier(term) or (term[0].isupper() and plain not in _common_words()):
                terms.add(term)
        counts.update(terms)
    return [term for term, n in sorted(counts.items(), key=lambda pair: (-pair[1], pair[0].casefold(), pair[0]))
            if n >= 3]


def generated_memory(doc, rows):
    from shuush_format import load_style_config
    from voxtype_learn import load_entries
    from voxtype_pp_gate import redact

    before, marker, tail = doc.partition(START)
    old, end, after = tail.partition(END)
    if marker and not end:
        raise ValueError("Memory has an incomplete generated section")
    if not doc:
        before = TITLE
    terms = sections(old).get("recurring terms", [])
    known = {term.casefold(): term for term in terms}
    for term in recurring_terms(rows):
        if len(known) >= MAX_TERMS:
            break
        known.setdefault(term.casefold(), term)

    corrections = []
    for rule in sorted(load_entries(), key=lambda entry: -entry["count"]):
        if rule["status"] not in {"active", "hint"}:
            continue
        heard, meant = rule["heard"], rule["meant"]
        if max(len(heard), len(meant)) > 64 or redact(heard) != heard or redact(meant) != meant:
            continue
        corrections.append(f'{heard} → {meant}' + (f' | {rule["scope"]}' if rule["scope"] else ""))
        if len(corrections) == MAX_CORRECTIONS:
            break

    block = ["## Recurring terms", *("- " + term for term in known.values()), "", "## Learned corrections",
             *("- " + pair for pair in corrections)]
    for scope, style in sorted(load_style_config().items()):
        guide = style.get("guide") if isinstance(style, dict) else None
        if re.fullmatch(r"[\w.-]{1,40}", scope) and isinstance(guide, str) and guide.strip():
            block.extend(["", f"## Configured style: {scope}", "- " + redact(" ".join(guide.split()))[:180]])
    return before.rstrip() + "\n\n" + START + "\n" + "\n".join(block) + "\n" + END + after.rstrip() + "\n"


def context(path, heard, mode, cls, style):
    from voxtype_learn import _phonetic_key, norm, scope_matches, words
    from voxtype_pp_gate import redact

    try:
        doc = read_memory(path)
    except OSError:
        return ""
    if not doc or len(doc) > 65536:
        return ""
    groups = sections(doc)
    normalized = norm(heard)
    tokens = words(normalized)
    spans = {" ".join(tokens[i:i + width]) for width in (1, 2, 3) for i in range(len(tokens) - width + 1)}
    phonetics = {_phonetic_key(span) for span in spans} - {""}
    vocab = []
    for term in groups["vocabulary"] + groups["recurring terms"]:
        if 3 <= len(term) <= 64 and (norm(term) in spans or _phonetic_key(term) in phonetics) and term not in vocab:
            vocab.append(term)
    hints = []
    for pair in groups["learned corrections"]:
        repair, _, scope = pair.partition(" | ")
        wrong, arrow, meant = repair.partition(" → ")
        if arrow and meant and wrong and scope_matches(scope, mode, cls) and f" {norm(wrong)} " in f" {normalized} ":
            hints.append(repair)
    preferences = groups["style"] + groups["style: " + mode]
    if style and style != mode:
        preferences += groups["style: " + style]
    if style:
        preferences += groups["configured style: " + style]
    data = (("Spellings", vocab[:8]), ("Possible corrections", hints[:4]), ("Formatting", preferences[:3]))
    return "\n".join(f"{label}: {redact('; '.join(values))[:240]}" for label, values in data if values)


def expired(row, cutoff):
    if not cutoff or not row:
        return False
    try:
        stamp = datetime.fromisoformat(row.get("ts") or "")
    except (ValueError, TypeError):
        return False
    return stamp.astimezone(timezone.utc) < cutoff


def refresh(history, memory, days, *, daily=False):
    marker = history.with_name("memory-refresh")
    with locked(marker):
        if daily and marker.exists() and time.time() - marker.stat().st_mtime < 86400:
            return
        memory.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        cutoff = datetime.now(timezone.utc) - timedelta(days=days) if days else None
        with locked(history):
            lines = list(history_lines(history))
            doc = read_memory(memory)
            if len(doc) > 65536:
                raise ValueError("Memory is larger than 64 KiB")
            updated = generated_memory(doc, (row for _, row in lines))
            kept = [line for line, row in lines if not expired(row, cutoff)]
            if updated != doc:
                atomic_write(memory, updated)
            if len(kept) != len(lines):
                atomic_write(history, "".join(kept))
        atomic_write(marker, "")


def retention_days(config):
    value = os.environ.get("PP_HISTORY_RETENTION_DAYS", "")
    if not value:
        try:
            settings = (config / "postprocess.env").read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            settings = ""
        found = re.findall(r"^\s*PP_HISTORY_RETENTION_DAYS\s*=\s*([0-9]{1,4})\s*(?:#.*)?$", settings, re.M)
        value = found[-1] if found else str(RETENTION)
    if not re.fullmatch(r"[0-9]{1,4}", value):
        raise ValueError("Retention must be 0–9999 days")
    return int(value)


def main():
    parser = argparse.ArgumentParser(prog="shuush memory")
    parser.add_argument("action", choices=("refresh",))
    parser.add_argument("--retention-days", type=int)
    args = parser.parse_args()
    config = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "voxtype"
    history = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "voxtype/history.jsonl"
    days = args.retention_days if args.retention_days is not None else retention_days(config)
    if not 0 <= days <= 9999:
        parser.error("Retention must be 0–9999 days")
    refresh(history, config / "memory.md", days)
    print("Dictation memory refreshed")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError):
        sys.exit("Could not refresh dictation memory")
