"""Do-key misses: commands said that matched nothing (do-misses.jsonl), and
mapping one to a command in ~/.config/shuush/command-aliases.tsv."""
from __future__ import annotations

import json
import os
from pathlib import Path

from . import paths


def _normalise(text: str) -> str:
    import shuush_command
    return shuush_command.normalise(text)


def read_misses(path: Path | None = None, aliases_path: Path | None = None, limit: int = 30) -> list[dict]:
    """One row per distinct phrase, most recent first: {heard, count, last_ts, app_class, near}.
    Phrases that already have an alias are left out."""
    p = path or paths.do_misses()
    known = set(read_aliases(aliases_path))
    rows: dict[str, dict] = {}
    try:
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    for line in lines:
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if not isinstance(r, dict):
            continue
        heard = _normalise(str(r.get("heard") or ""))
        if not heard or heard in known:
            continue
        cur = rows.setdefault(heard, {"heard": heard, "count": 0, "last_ts": "", "app_class": "", "near": ""})
        cur["count"] += 1
        ts = str(r.get("ts") or "")
        if ts >= cur["last_ts"]:
            cur["last_ts"] = ts
            cur["app_class"] = str(r.get("app_class") or cur["app_class"])
            if r.get("near"):
                cur["near"] = _normalise(str(r["near"]))
    return sorted(rows.values(), key=lambda r: r["last_ts"], reverse=True)[:limit]


def read_aliases(path: Path | None = None) -> dict[str, str]:
    import shuush_command
    return shuush_command.aliases(path or paths.aliases_tsv())


def add_alias(heard: str, means: str, path: Path | None = None) -> bool:
    """Append `heard<TAB>means` (both normalised the way the matcher reads
    them). False when either is empty or the phrase is already mapped."""
    p = path or paths.aliases_tsv()
    h, m = _normalise(heard), _normalise(means)
    if not h or not m or h == m or "\t" in h or "\t" in m:
        return False
    if h in read_aliases(p):
        return False
    p.parent.mkdir(parents=True, exist_ok=True)
    try:
        prev = p.read_text(encoding="utf-8")
    except OSError:
        prev = ""
    if prev and not prev.endswith("\n"):
        prev += "\n"
    tmp = p.with_name(p.name + f".tmp.{os.getpid()}")
    tmp.write_text(prev + f"{h}\t{m}\n", encoding="utf-8")
    tmp.replace(p)
    return True


def remove_alias(heard: str, path: Path | None = None) -> bool:
    p = path or paths.aliases_tsv()
    h = _normalise(heard)
    try:
        lines = p.read_text(encoding="utf-8").splitlines(keepends=True)
    except OSError:
        return False
    keep = [ln for ln in lines if not ("\t" in ln and not ln.lstrip().startswith("#")
                                       and _normalise(ln.split("\t", 1)[0]) == h)]
    if len(keep) == len(lines):
        return False
    tmp = p.with_name(p.name + f".tmp.{os.getpid()}")
    tmp.write_text("".join(keep), encoding="utf-8")
    tmp.replace(p)
    return True


def command_suggestions(limit: int = 400) -> list[str]:
    """Phrases the Do key understands, for the mapping picker."""
    out: list[str] = []
    try:
        import shuush_do
        for group in shuush_do.command_groups():
            for item in group.get("items") or []:
                s = item if isinstance(item, str) else str(item.get("say") or "")
                if s and s not in out:
                    out.append(s)
    except Exception:
        pass
    return out[:limit]
