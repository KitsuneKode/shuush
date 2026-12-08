#!/usr/bin/env python3
"""Shuush Studio: takes, teaching, rules, meetings and health for Shuush.

The interface lives in libexec/studio/ (logic) and libexec/studio/ui/ (GTK4 +
Libadwaita). This file starts it, and keeps the helpers older callers and
tests import from here; their paths are this module's globals, read at call
time, so a caller can point them elsewhere."""
from __future__ import annotations

import os
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

from studio import store as _store  # noqa: E402
from studio import takes as _takes  # noqa: E402
from studio.providers import BY_ID as PROVIDER_BY_ID, PROVIDERS  # noqa: E402,F401
from studio.takes import (  # noqa: E402,F401
    build_ai_audit_prompt, build_inbox_items, compute_insights, diff_markup, format_learned_row,
    learn_from_pair, suggest_from_history, take_audio, take_wpm,
)
from studio.theme import CSS  # noqa: E402,F401
from voxtype_reclean import compute_swaps, run_reclean, update_history_entry  # noqa: E402,F401

CONF = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "voxtype"
STATE = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "voxtype"
RT = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")) / "voxtype"
HISTORY = STATE / "history.jsonl"
VOCAB = CONF / "vocabulary.txt"
SNIPPETS = Path(os.environ.get("VOXTYPE_SNIPPETS", CONF / "snippets"))
PP_ENV = CONF / "postprocess.env"
SECRETS_ENV = CONF / "secrets.env"
CONFIG_TOML = CONF / "config.toml"


def load_history(limit: int = 2000) -> list[dict]:
    return _takes.load_history(limit, HISTORY, RT)


def wl_copy(text: str) -> None:
    _store.wl_copy(text)


def read_env_flag(name: str, default: str = "") -> str:
    return _store.read_env_flag(name, default, PP_ENV)


def write_env_flag(name: str, value: str, quoted: bool = False) -> None:
    _store.write_env_flag(name, value, quoted, PP_ENV)


def configured_secret_keys() -> set[str]:
    return _store.configured_secret_keys(SECRETS_ENV)


def write_secret_key(name: str, value: str) -> None:
    _store.write_secret_key(name, value, SECRETS_ENV)


def read_toml_bool(section: str, key: str, default: bool = False) -> bool:
    return _store.read_toml_bool(section, key, default, CONFIG_TOML)


def write_toml_bool(section: str, key: str, value: bool) -> bool:
    return _store.write_toml_bool(section, key, value, CONFIG_TOML)


def read_toml_str(section: str, key: str, default: str = "") -> str:
    return _store.read_toml_str(section, key, default, CONFIG_TOML)


def write_toml_str(section: str, key: str, value: str) -> bool:
    return _store.write_toml_str(section, key, value, CONFIG_TOML)


def read_snippets_raw() -> list[tuple[str, str]]:
    return _store.read_snippets_raw(SNIPPETS)


def save_snippet(trigger: str, body: str) -> bool:
    return _store.save_snippet(trigger, body, SNIPPETS)


def delete_snippet(trigger: str) -> str | None:
    return _store.delete_snippet(trigger, SNIPPETS)


def read_vocab_entries(scope: str = "") -> list[str]:
    return _store.read_vocab_entries(scope, VOCAB)


def add_vocab_term(term: str, scope: str = "") -> bool:
    return _store.add_vocab_term(term, scope, VOCAB)


def remove_vocab_term(term: str, scope: str = "") -> bool:
    return _store.remove_vocab_term(term, scope, VOCAB)


def available_profiles(config_path: Path | None = None) -> list[str]:
    return _store.available_profiles(CONFIG_TOML if config_path is None else config_path)


def daemon_status() -> tuple[bool, str]:
    return _store.daemon_status(RT)


def parse_args(argv: list[str]) -> tuple[str, list[str]]:
    """(the view to open, the arguments GTK should see). `--tab` takes the
    old tab names too (history, corrections, vocab, snippets, providers…)."""
    view, rest, i = "today", [argv[0]] if argv else ["shuush-studio"], 1
    while i < len(argv):
        a = argv[i]
        if a in ("--tab", "--view") and i + 1 < len(argv):
            view = argv[i + 1]
            i += 2
            continue
        if a.startswith(("--tab=", "--view=")):
            view = a.split("=", 1)[1]
        else:
            rest.append(a)
        i += 1
    return view, rest


def main() -> int:
    view, args = parse_args(sys.argv)
    from studio.ui.app import StudioApp
    return StudioApp(initial=view).run(args)


if __name__ == "__main__":
    sys.exit(main())
