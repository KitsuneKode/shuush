"""Rules: which destination formats how, as chips in ~/.config/voxtype/styles.toml.

Each family is a table with `apps` (window classes or patterns), `sites`
(words in a browser title) and `recipients` (a person or chat named in the
title). Everything else a table holds (guide, shots, flags) is kept as is."""
from __future__ import annotations

import collections
import json
import math
import os
import re
import tomllib
from pathlib import Path

from . import paths

FAMILIES = ("agent", "code", "chat", "email", "docs")
KINDS = ("apps", "sites", "recipients")
FAMILY_LABELS = {"agent": "AI agents", "code": "Code & terminal", "chat": "Chat", "email": "Email",
                 "docs": "Documents", "default": "Everything else"}


def read(path: Path | None = None) -> dict:
    p = path or paths.styles_toml()
    try:
        data = tomllib.loads(p.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError, UnicodeError):
        return {}
    return data if isinstance(data, dict) else {}


def chips(cfg: dict) -> dict[str, dict[str, list[str]]]:
    """{family: {kind: [values]}} for the built-in families and any custom one."""
    out: dict[str, dict[str, list[str]]] = {f: {k: [] for k in KINDS} for f in FAMILIES}
    for fam, spec in cfg.items():
        if not isinstance(spec, dict):
            continue
        out.setdefault(fam, {k: [] for k in KINDS})
        for k in KINDS:
            vals = spec.get(k)
            if isinstance(vals, list):
                out[fam][k] = [v for v in vals if isinstance(v, str) and v.strip()]
    return out


_BARE = re.compile(r"^[A-Za-z0-9_-]+$")


def _key(k: str) -> str:
    return k if _BARE.match(k) else _str(k)


def _str(s: str) -> str:
    return json.dumps(s, ensure_ascii=False)


def _value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        if math.isnan(v) or math.isinf(v):
            raise ValueError("not representable")
        return repr(v)
    if isinstance(v, str):
        return _str(v)
    if isinstance(v, list):
        return "[" + ", ".join(_value(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{ " + ", ".join(f"{_key(str(k))} = {_value(x)}" for k, x in v.items()) + " }"
    raise ValueError(f"unsupported TOML value {type(v).__name__}")


def dumps(cfg: dict) -> str:
    """TOML for styles.toml's shape: top-level tables of plain values."""
    top = [f"{_key(k)} = {_value(v)}" for k, v in cfg.items() if not isinstance(v, dict)]
    blocks = ["\n".join(top)] if top else []
    for fam, spec in cfg.items():
        if not isinstance(spec, dict):
            continue
        lines = [f"[{_key(fam)}]"]
        nested = []
        for k, v in spec.items():
            if isinstance(v, dict):
                nested.append((k, v))
            else:
                lines.append(f"{_key(k)} = {_value(v)}")
        for k, v in nested:
            lines.append(f"{_key(k)} = {_value(v)}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks) + "\n"


def write(cfg: dict, path: Path | None = None) -> None:
    p = path or paths.styles_toml()
    try:
        head = p.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        head = []
    keep = []
    for ln in head:
        if ln.startswith("#") or (not ln.strip() and keep):
            keep.append(ln)
        else:
            break
    text = ("\n".join(keep).rstrip() + "\n\n" if keep else "") + dumps(cfg)
    tomllib.loads(text)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + f".tmp.{os.getpid()}")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(p)


def add_chip(family: str, kind: str, value: str, path: Path | None = None) -> bool:
    value = value.strip()
    if kind not in KINDS or not value or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", family):
        return False
    cfg = read(path)
    spec = cfg.setdefault(family, {})
    if not isinstance(spec, dict):
        return False
    vals = [v for v in spec.get(kind) or [] if isinstance(v, str)]
    if value.lower() in (v.lower() for v in vals):
        return False
    for fam, other in cfg.items():
        if fam != family and isinstance(other, dict) and isinstance(other.get(kind), list):
            other[kind] = [v for v in other[kind] if not (isinstance(v, str) and v.lower() == value.lower())]
    spec[kind] = vals + [value]
    write(cfg, path)
    return True


def remove_chip(family: str, kind: str, value: str, path: Path | None = None) -> bool:
    cfg = read(path)
    spec = cfg.get(family)
    if not isinstance(spec, dict) or not isinstance(spec.get(kind), list):
        return False
    before = len(spec[kind])
    spec[kind] = [v for v in spec[kind] if not (isinstance(v, str) and v.lower() == value.lower())]
    if len(spec[kind]) == before:
        return False
    write(cfg, path)
    return True


def suggestions(history_rows: list[dict], cfg: dict | None = None, limit: int = 8) -> list[dict]:
    """Window classes from real dictation history that no rule names yet,
    with the family Shuush would pick for them and how often they came up."""
    import shuush_format as fmt
    cfg = read() if cfg is None else cfg
    named = {v.lower() for spec in cfg.values() if isinstance(spec, dict)
             for v in spec.get("apps") or [] if isinstance(v, str)}
    counts: collections.Counter[str] = collections.Counter()
    for r in history_rows:
        cls = str(r.get("app_class") or "").strip()
        if cls and cls.lower() not in named:
            counts[cls] += 1
    out = []
    for cls, n in counts.most_common(limit):
        fam = fmt.resolve_style(cls, "", "", cfg)
        out.append({"app_class": cls, "family": fam if fam in FAMILIES else "default", "count": n})
    return out


def resolve(cls: str, title: str = "", mode: str = "", cfg: dict | None = None) -> str:
    import shuush_format as fmt
    return fmt.resolve_style(cls, title, mode, read() if cfg is None else cfg)
