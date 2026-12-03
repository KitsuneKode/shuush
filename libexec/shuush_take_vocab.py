"""Build the local recognition vocabulary from an already captured, public take."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
import time
import tomllib

# Also support the toggle's isolated Python invocation.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import voxtype_learn as learn
from voxtype_pp_gate import screen_block
from voxtype_storage import atomic_write

MAX_CONTEXT_TERMS = 24
MAX_PROFILE_TERMS = 64
TERMS_FILE = "terminal-vocabulary.json"  # Existing configured path, shared by dictation profiles.
_TOKEN = re.compile(r"(?<![\w@.])@?[^\W_][\w]*(?:[.-][\w]+)*(?![\w@])")
_ADDRESS = re.compile(r"\w+://\S+|[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}")
_FILE_ENDINGS = frozenset(
    "c cc cfg cpp css csv go h html ini java js json jsx log lua md mk mts pdf png py qml rs "
    "sh sql svg toml ts tsx txt wav webm xml yaml yml zig zsh".split()
)
_LABELS = frozenset(
    "sidebar settings recent today yesterday file edit view open close save share window "
    "info debug warn error note trace fixme todo redacted secret hidden".split()
)
PUBLIC_CONTEXT_WAIT = 0.12


def context_terms(draft: str, screen: str) -> list[str]:
    """Prefer identifiers near the caret, then distinctive names from the screen."""
    common = learn._common_words() | learn._FALLBACK_COMMON | _LABELS
    candidates: dict[str, tuple[str, int, int]] = {}
    for source, text in enumerate((draft, screen)):
        text = _ADDRESS.sub(" ", screen_block(text, lines=80, limit=8000))
        for match in _TOKEN.finditer(text):
            name = match[0]
            if not 3 <= len(name) <= 40 or not any(c.isalpha() for c in name):
                continue
            plain = name.casefold()
            if plain in common:
                continue
            prefix, dot, suffix = name.rpartition(".")
            if dot and (suffix.casefold() not in _FILE_ENDINGS or not any(c.isalpha() for c in prefix)):
                continue
            identifier = bool(dot or name.startswith("@") or "_" in name or "-" in name
                              or (any(c.islower() for c in name) and any(c.isupper() for c in name[1:])))
            proper = name[0].isupper() and (name[1:].islower() or (name.isupper() and len(name) <= 6))
            if identifier or proper:
                candidates.setdefault(plain, (name, source, 0 if identifier else 1))
    ranked = sorted(candidates.values(), key=lambda item: item[1:])
    return [term for term, _, _ in ranked[:MAX_CONTEXT_TERMS]]


def merge_terms(*sources: list[str]) -> list[str]:
    terms: dict[str, str] = {}
    for source in sources:
        for value in source:
            if not isinstance(value, str):
                continue
            term = value.strip()
            key = "".join(c for c in term.casefold() if c.isalnum())
            if key and len(term) <= 64 and term.isprintable():
                terms.setdefault(key, term)
                if len(terms) == MAX_PROFILE_TERMS:
                    return list(terms.values())
    return list(terms.values())


def public_take(take: Path, wait: float) -> bool:
    deadline = time.monotonic() + wait
    while not (take / "pp_private").exists():
        try:
            verdict = (take / "privacy").read_text().strip()
            if verdict.startswith("known:"):
                return True
            if verdict != "pending":
                break
        except OSError:
            pass
        if time.monotonic() >= deadline:
            break
        time.sleep(0.015)
    return False


def capture_context(take: Path) -> None:
    if not public_take(take, wait=0):
        return
    try:
        ctx = json.loads((take / "take_screen_ctx.json").read_text())
    except (OSError, ValueError):
        return
    if not isinstance(ctx, dict) or ctx.get("private") is not False or ctx.get("password") is not False:
        return
    draft, screen = (ctx.get(key) for key in ("draft", "screen"))
    terms = context_terms(draft if isinstance(draft, str) else "", screen if isinstance(screen, str) else "")
    if terms and not (take / "pp_private").exists():
        atomic_write(take / "context-vocabulary.json", json.dumps(terms, ensure_ascii=False) + "\n")


def personal_terms(profile: str, app: str) -> tuple[list[str], list[str]]:
    try:
        vocab = learn.vocab_terms_for(profile, app)
    except OSError:
        vocab = []
    try:
        approved = [
            entry["meant"] for entry in learn.load_entries()
            if entry["status"] == "active" and entry["origin_source"] in {"user", "edit-watch"}
            and learn.scope_matches(entry["scope"], profile, app)
            and learn.is_mishearing(entry["heard"], entry["meant"])
        ]
    except (OSError, ValueError):
        approved = []
    return vocab, approved


def shell_terms(pid: str, pane_pid: str | None, tty: str) -> list[str]:
    args = [sys.executable, "-I", str(Path(__file__).with_name("shuush_shell_ctx.py")), "--terms", pid]
    if pane_pid is not None:
        args += ["--pane", pane_pid, tty]
    try:
        run = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, timeout=0.2)
        terms = json.loads(run.stdout)
        return terms if isinstance(terms, list) else []
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return []


def configured_profile(path: Path, terms_path: Path, profile: str) -> bool:
    try:
        with path.open("rb") as stream:
            profiles = tomllib.load(stream).get("profiles", {})
        file = profiles.get(profile, {}).get("vocabulary", {}).get("terms_file")
        return isinstance(file, str) and Path(file) == terms_path
    except (OSError, AttributeError, ValueError):
        return False


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("take", type=Path)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--profile", default="")
    parser.add_argument("--handoff", action="store_true")
    parser.add_argument("--pane-pid")
    parser.add_argument("--tty", default="")
    parser.add_argument("--capture-context", action="store_true")
    args = parser.parse_args()
    take = args.take
    if args.capture_context:
        capture_context(take)
        return
    if args.config is None:
        parser.error("--config is required to publish recognition terms")
    terms_path = take.parent.parent / TERMS_FILE
    apply_profile = "default" if args.handoff else args.profile or "default"
    configured = configured_profile(args.config, terms_path, apply_profile)
    if not configured and (args.handoff or args.profile != "terminal"):
        return

    terms, terminal = [], []
    if public_take(take, wait=PUBLIC_CONTEXT_WAIT):
        try:
            target = json.loads((take / "target_window").read_text())
        except (OSError, ValueError):
            target = {}
        if not isinstance(target, dict):
            target = {}
        terminal = (shell_terms(str(target.get("pid") or 0), args.pane_pid, args.tty)
                    if args.profile == "terminal" else [])
        vocab, approved = personal_terms(args.profile, target.get("class") or "")
        # The fork applies profile vocabulary acoustically and as a spelling rewrite.
        # Pass established vocabulary here. Visible terms only restore exact token casing.
        terms = merge_terms(terminal, approved, vocab)
    if (take / "pp_private").exists():
        terms = terminal = []
    if terminal:
        atomic_write(take / TERMS_FILE, json.dumps(terminal, ensure_ascii=False) + "\n")
    atomic_write(terms_path, json.dumps(terms, ensure_ascii=False) + "\n")
    if configured:
        print(apply_profile)


if __name__ == "__main__":
    main()
