"""Where Studio reads and writes. Resolved on every call, so a test (or a
changed environment) never sees a path from an earlier import."""
from __future__ import annotations

import os
from pathlib import Path


def _xdg(name: str, fallback: str) -> Path:
    return Path(os.environ.get(name) or Path.home() / fallback)


def conf() -> Path:
    return _xdg("XDG_CONFIG_HOME", ".config") / "voxtype"


def shuush_conf() -> Path:
    return _xdg("XDG_CONFIG_HOME", ".config") / "shuush"


def state() -> Path:
    return _xdg("XDG_STATE_HOME", ".local/state") / "voxtype"


def shuush_state() -> Path:
    return _xdg("XDG_STATE_HOME", ".local/state") / "shuush"


def rt() -> Path:
    return Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}") / "voxtype"


def history() -> Path:
    return state() / "history.jsonl"


def vocab() -> Path:
    return conf() / "vocabulary.txt"


def sounds_like() -> Path:
    return conf() / "sounds-like.tsv"


def snippets() -> Path:
    return Path(os.environ.get("VOXTYPE_SNIPPETS") or conf() / "snippets")


def pp_env() -> Path:
    return conf() / "postprocess.env"


def secrets_env() -> Path:
    return conf() / "secrets.env"


def config_toml() -> Path:
    return conf() / "config.toml"


def styles_toml() -> Path:
    return conf() / "styles.toml"


def aliases_tsv() -> Path:
    return shuush_conf() / "command-aliases.tsv"


def do_misses() -> Path:
    return shuush_state() / "do-misses.jsonl"


def outcomes() -> Path:
    return shuush_state() / "outcomes.jsonl"


def palette_json() -> Path:
    override = os.environ.get("SHUUSH_STUDIO_PALETTE")
    if override:
        return Path(override)
    return _xdg("XDG_STATE_HOME", ".local/state") / "kuwai" / "look" / "current" / "palette.json"
