"""Publish one take's recognition terms, in tiers, while the take records.

The toggle starts this in the background right after `voxtype record start`,
so building the list never delays the recording. The fork reads the profile's
`terms_file` again just before its final pass (the fork's
docs/PROFILE-VOCABULARY.md), so the list only has to be there by the time the
speaker lets go.

    shuush_take_vocab.py TAKE_DIR --profile P [--config config.toml] [--terminal] [--wait S]

Tiers, strongest first:
  owner    approved vocabulary and learned corrections (the owner's own words)
  project  the shell's folder, branch, file, script and command names (terminals)
  screen   names and identifiers in the field and on screen

The owner tier is written at once unless the field is private: it holds
nothing from the screen. The project and screen tiers follow when the
toggle's context capture is done (`context_done`) and the field is known not
to be private. Every write is for this take only: it is skipped once another
take has started, and a private take publishes an empty list. A daemon
without tiers (`vocab_tiers`) gets plain strings without screen terms,
because it would give them the full boost.

The take directory also gets `context-vocabulary.json` (screen terms, for the
cleanup's exact spellings) and, in a terminal, `terminal-vocabulary.json`.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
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
MAX_PROJECT_TERMS = 16
MAX_PROFILE_TERMS = 64  # the fork's profile budget
TERMS_FILE = "terminal-vocabulary.json"
CONTEXT_WAIT_S = 3.0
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


def _key(term: str) -> str:
    return "".join(c for c in term.casefold() if c.isalnum())


def _usable(value: object) -> str:
    term = value.strip() if isinstance(value, str) else ""
    return term if _key(term) and len(term) <= 64 and term.isprintable() else ""


def merge_terms(*sources: list[str]) -> list[str]:
    """Plain terms, the first spelling of each kept, at most the profile budget."""
    terms: dict[str, str] = {}
    for source in sources:
        for value in source:
            term = _usable(value)
            if term:
                terms.setdefault(_key(term), term)
                if len(terms) == MAX_PROFILE_TERMS:
                    return list(terms.values())
    return list(terms.values())


def tiered_terms(owner: list[str], project: list[str], screen: list[str]) -> list[dict]:
    """Owner, project, then screen terms in the fork's format. A spelling keeps
    its strongest tier. The owner tier gives up places so the take's own names
    fit the fork's budget, which keeps the strongest tiers first."""
    seen: set[str] = set()

    def fresh(values: list[str], limit: int) -> list[str]:
        out = []
        for value in values:
            term = _usable(value)
            if term and _key(term) not in seen and len(out) < limit:
                seen.add(_key(term))
                out.append(term)
        return out

    owner_terms = fresh(owner, MAX_PROFILE_TERMS)
    project_terms = fresh(project, MAX_PROJECT_TERMS)
    screen_terms = fresh(screen, MAX_CONTEXT_TERMS)
    owner_terms = owner_terms[:MAX_PROFILE_TERMS - len(project_terms) - len(screen_terms)]
    return ([{"text": t, "tier": "owner"} for t in owner_terms]
            + [{"text": t, "tier": "project"} for t in project_terms]
            + [{"text": t, "tier": "screen"} for t in screen_terms])


def privacy(take: Path) -> str:
    if (take / "pp_private").exists():
        return "private"
    try:
        return (take / "privacy").read_text().strip() or "pending"
    except OSError:
        return "pending"


def public_take(take: Path) -> bool:
    return privacy(take).startswith("known:")


def owner_terms(profile: str, app: str) -> list[str]:
    """Approved corrections, then the vocabulary in scope for this take."""
    try:
        approved = [
            entry["meant"] for entry in learn.load_entries()
            if entry["status"] == "active" and entry["origin_source"] in {"user", "edit-watch"}
            and learn.scope_matches(entry["scope"], profile, app)
            and learn.is_mishearing(entry["heard"], entry["meant"])
        ]
    except (OSError, ValueError, KeyError):
        approved = []
    try:
        vocab = learn.vocab_terms_for(profile, app)
    except OSError:
        vocab = []
    return merge_terms(approved, vocab)


def shell_terms(pid: str, pane_pid: str | None, tty: str) -> list[str]:
    args = [sys.executable, "-I", str(Path(__file__).with_name("shuush_shell_ctx.py")), "--terms", pid]
    if pane_pid is not None:
        args += ["--pane", pane_pid, tty]
    try:
        run = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, timeout=0.3)
        terms = json.loads(run.stdout)
        return terms if isinstance(terms, list) else []
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return []


def screen_context(take: Path) -> tuple[str, str]:
    try:
        ctx = json.loads((take / "take_screen_ctx.json").read_text())
    except (OSError, ValueError):
        return "", ""
    if not isinstance(ctx, dict) or ctx.get("private") is not False or ctx.get("password") is not False:
        return "", ""
    draft, screen = ctx.get("draft"), ctx.get("screen")
    return (draft if isinstance(draft, str) else ""), (screen if isinstance(screen, str) else "")


def terms_path(config: Path | None, profile: str) -> Path | None:
    """The terms_file the recording profile reads, when it names one."""
    if config is None or not profile:
        return None
    try:
        with config.open("rb") as stream:
            profiles = tomllib.load(stream).get("profiles", {})
        file = profiles.get(profile, {}).get("vocabulary", {}).get("terms_file")
    except (OSError, AttributeError, ValueError):
        return None
    return Path(os.path.expanduser(file)) if isinstance(file, str) and file else None


def tiers_supported() -> bool:
    try:
        import shuush_caps
        return bool(shuush_caps.capabilities()["caps"].get("vocab_tiers"))
    except Exception:  # noqa: BLE001 - an unknown daemon gets the safe format
        return False


class Publisher:
    """Writes the profile's terms file for one take, never over a later take's."""

    def __init__(self, take: Path, path: Path | None, tiers: bool):
        self.take, self.path, self.tiers = take, path, tiers
        self.runtime = take.parent.parent

    def publish(self, owner: list[str], project: list[str], screen: list[str]) -> bool:
        if self.path is None:
            return False
        body: list = (tiered_terms(owner, project, screen) if self.tiers
                      else merge_terms(owner, project))
        with open(self.runtime / "terms.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                current = (self.runtime / "current_capture").read_text().strip()
            except OSError:
                current = ""
            if current != self.take.name:
                return False
            if privacy(self.take) == "private":
                body = []
            atomic_write(self.path, json.dumps(body, ensure_ascii=False) + "\n")
        return True


def wait_for_context(take: Path, wait: float) -> None:
    deadline = time.monotonic() + wait
    while not (take / "context_done").exists() and time.monotonic() < deadline:
        time.sleep(0.02)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("take", type=Path)
    parser.add_argument("--profile", default="", help="the profile voxtype records with")
    parser.add_argument("--config", type=Path)
    parser.add_argument("--terminal", action="store_true", help="the target is a terminal")
    parser.add_argument("--wait", type=float, default=CONTEXT_WAIT_S)
    args = parser.parse_args(argv)
    take = args.take
    try:
        target = json.loads((take / "target_window").read_text())
    except (OSError, ValueError):
        target = {}
    if not isinstance(target, dict):
        target = {}
    try:
        cleanup_profile = (take / "target_profile").read_text().strip()
    except OSError:
        cleanup_profile = ""
    app = str(target.get("class") or "")
    pub = Publisher(take, terms_path(args.config, args.profile), tiers_supported())
    owner = owner_terms(cleanup_profile or args.profile, app) if privacy(take) != "private" else []
    pub.publish(owner, [], [])

    wait_for_context(take, args.wait)
    if not public_take(take):
        pub.publish(owner, [], [])
        return
    project: list[str] = []
    if args.terminal:
        pane_pid, tty = None, ""
        try:
            pane_pid, tty = (take / "shell_pane").read_text().split("\t")[:2]
        except (OSError, ValueError):
            pass
        project = merge_terms(shell_terms(str(target.get("pid") or 0), pane_pid, tty.strip()))[:MAX_PROJECT_TERMS]
        if project and public_take(take):
            atomic_write(take / TERMS_FILE, json.dumps(project, ensure_ascii=False) + "\n")
    screen = context_terms(*screen_context(take))
    if screen and public_take(take):
        atomic_write(take / "context-vocabulary.json", json.dumps(screen, ensure_ascii=False) + "\n")
    pub.publish(owner, project, screen)


if __name__ == "__main__":
    main()
