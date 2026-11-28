#!/usr/bin/env python3
"""shuush stats voice — how much of the day is spoken (docs/VOICE-FIRST.md, section 5).

Voice share is one number:

    spoken actions / (spoken actions + counted key actions that have a spoken form)

  spoken actions      takes that were typed (history.jsonl, or the journal's receipts)
                      and Do-key sends (do.jsonl)
  key actions         the compositor binds that fired, from the desktop's bind counter
                      (kuwai writes $XDG_STATE_HOME/kuwai/bind-counts.tsv: day, bind,
                      count, group, description; counts only, no keystrokes). The
                      dictation keys themselves (group "Dictation") are left out. Every
                      bind has a spoken form: the router runs a bind by its description.
                      Keys outside the compositor (Enter in an app, typing) are never
                      counted, so the share is an upper bound until commands exist.

Beside it, prompt text by voice, where it can be measured: characters dictated
into terminals against characters of the prompts the terminal agents logged
themselves (Claude Code's and Codex's history files; lengths only). Those logs
hold the dictated prompts too, so the share is dictated ÷ logged, and "at most":
a take into a terminal may have gone to a shell, not an agent. Agents that keep
no prompt log (T3 Code's composer) are outside it.

    shuush stats voice [--days 7] [--json]
    SHUUSH_BIND_COUNTS=PATH  another bind counter (same TSV)
    SHUUSH_PROMPT_LOGS=a:b   other prompt logs (JSONL with display / text / prompt)
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import shuush_reliability as rel  # noqa: E402

VOICE_GROUPS = ("Dictation",)
TYPED = ("delivered", "clipboard_only")


def bind_counts_path() -> Path:
    p = os.environ.get("SHUUSH_BIND_COUNTS")
    return Path(p) if p else rel.state_dir() / "kuwai" / "bind-counts.tsv"


def prompt_logs() -> list[Path]:
    p = os.environ.get("SHUUSH_PROMPT_LOGS")
    if p is not None:
        return [Path(x) for x in p.split(":") if x]
    home = Path.home()
    out = [home / ".claude" / "history.jsonl", home / ".codex" / "history.jsonl"]
    cfg = os.environ.get("CLAUDE_CONFIG_DIR")
    if cfg:
        out.append(Path(cfg) / "history.jsonl")
    out += sorted(home.glob(".claude_*/history.jsonl"))
    seen, uniq = set(), []
    for x in out:
        try:
            k = x.resolve()
        except OSError:
            k = x
        if k not in seen:
            seen.add(k)
            uniq.append(x)
    return uniq


def _day(t: float) -> str:
    return datetime.datetime.fromtimestamp(t).strftime("%Y-%m-%d")


def binds(path: Path, since: float) -> dict:
    """{total, by_group, top} of the key actions since then, the voice keys left out."""
    first = _day(since)
    total, by_group, by_bind = 0, {}, {}
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return {"total": None, "by_group": {}, "top": []}
    for line in lines:
        f = line.split("\t")
        if len(f) < 3 or not f[2].isdigit() or f[0] < first:
            continue
        group = f[3] if len(f) > 3 else ""
        if group.split("|")[0] in VOICE_GROUPS:
            continue
        n = int(f[2])
        total += n
        g = group.split("|")[0] or "Other"
        by_group[g] = by_group.get(g, 0) + n
        name = f[4] if len(f) > 4 and f[4] else f[1]
        by_bind[name] = by_bind.get(name, 0) + n
    top = sorted(by_bind.items(), key=lambda kv: -kv[1])[:8]
    return {"total": total, "by_group": dict(sorted(by_group.items(), key=lambda kv: -kv[1])), "top": top}


def takes(history: Path, outcomes: Path, since: float) -> dict:
    """Typed takes and their characters (lengths only)."""
    n, chars, term, seen = 0, 0, 0, set()
    for r in rel._rows(history):
        t = rel._epoch(r.get("ts"))
        if t is None or t < since:
            continue
        out = rel.CANON.get(str(r.get("outcome") or ""), "delivered" if r.get("clean") or r.get("raw") else "")
        if out not in TYPED:
            continue
        n += 1
        c = r.get("chars")
        c = c if isinstance(c, int) else len(str(r.get("clean") or r.get("raw") or ""))
        chars += c
        if _family(r) == "terminal":
            term += c
        if r.get("take_id"):
            seen.add(str(r["take_id"]))
    for r in rel._rows(outcomes):
        t = rel._epoch(r.get("ts"))
        tid = str(r.get("take_id") or "")
        if t is None or t < since or not tid or tid in seen:
            continue
        if rel.CANON.get(str(r.get("outcome") or "")) in TYPED and r.get("source") in ("outcome", "shuush"):
            seen.add(tid)
            n += 1
    return {"n": n, "chars": chars, "terminal_chars": term}


def _family(r: dict) -> str:
    fam = str(r.get("app_family") or "")
    if fam:
        return fam
    if not r.get("app_class"):
        return "terminal" if r.get("mode") == "terminal" else ""
    try:
        import shuush_timing
        return shuush_timing.classify_app_family(str(r.get("app_class") or ""), str(r.get("mode") or ""))
    except Exception:
        return ""


def sends(path: Path, since: float, result: str = "sent") -> int:
    return sum(1 for r in rel._rows(path) if r.get("result") == result and (rel._epoch(r.get("ts")) or 0) >= since)


def prompt_chars(paths: list[Path], since: float) -> dict:
    total, n, found = 0, 0, []
    for p in paths:
        rows = rel._rows(p)
        if not rows:
            continue
        found.append(str(p))
        for r in rows:
            ts = r.get("timestamp") or r.get("ts")
            if isinstance(ts, (int, float)):
                t = ts / 1000 if ts > 1e11 else float(ts)
            else:
                t = rel._epoch(ts)
            if t is None or t < since:
                continue
            text = r.get("display") or r.get("text") or r.get("prompt") or ""
            if isinstance(text, str) and text.strip():
                total += len(text)
                n += 1
    return {"chars": total, "n": n, "logs": found}


def _pct(a: int, b: int):
    return round(100.0 * a / b, 1) if b else None


def report(days: float = 7.0, now: float | None = None, history: Path | None = None, outcomes: Path | None = None,
           do_log: Path | None = None, counts: Path | None = None, logs: list[Path] | None = None) -> dict:
    now = time.time() if now is None else now
    since = now - days * 86400
    history = history or rel.default_history()
    outcomes = outcomes or rel.default_outcomes()
    do_log = do_log or rel.state_dir() / "shuush" / "do.jsonl"
    counts = counts or bind_counts_path()
    tk = takes(history, outcomes, since)
    sent = sends(do_log, since)
    done = sends(do_log, since, "did")
    keys = binds(counts, since)
    spoken = tk["n"] + sent + done
    share = _pct(spoken, spoken + keys["total"]) if keys["total"] is not None else None
    prompts = prompt_chars(logs if logs is not None else prompt_logs(), since)
    text_share = min(100.0, _pct(tk["terminal_chars"], prompts["chars"]) or 0.0) if prompts["chars"] else None
    return {
        "days": days,
        "voice_share_pct": share,
        "spoken": {"takes": tk["n"], "sends": sent, "commands": done, "total": spoken},
        "keys": {"counted": keys["total"], "by_group": keys["by_group"], "top": keys["top"], "source": str(counts)},
        "text": {"dictated_chars": tk["chars"], "terminal_chars": tk["terminal_chars"],
                 "prompt_chars": prompts["chars"], "prompts": prompts["n"],
                 "share_at_most_pct": text_share, "logs": prompts["logs"]},
    }


def headline(rep: dict) -> str:
    s = rep["spoken"]
    if rep["voice_share_pct"] is None:
        return (f"Voice share: not measured yet ({s['total']} spoken actions; no bind counter at "
                f"{rep['keys']['source']})")
    return (f"Voice share: {rep['voice_share_pct']:g}%  ({s['total']} spoken of "
            f"{s['total'] + rep['keys']['counted']} counted actions, last {rep['days']:g} day(s))")


def format_report(rep: dict) -> str:
    s, k, t = rep["spoken"], rep["keys"], rep["text"]
    L = [headline(rep), ""]
    L.append(f"  spoken    {s['total']:>6}   {s['takes']} takes typed, {s['sends']} sent with the Do key, "
             f"{s.get('commands', 0)} spoken commands")
    if k["counted"] is None:
        L.append("  keys        none   (the desktop keeps no bind counter here)")
    else:
        L.append(f"  keys      {k['counted']:>6}   compositor binds that fired, the dictation keys left out")
        for g, n in list(k["by_group"].items())[:6]:
            L.append(f"              {n:>6}   {g}")
    L.append("")
    if t["share_at_most_pct"] is None:
        L.append(f"  Prompt text by voice: not measured (no agent prompt logs); {t['dictated_chars']:,} characters dictated")
    else:
        L.append(f"  Prompt text by voice: {t['share_at_most_pct']:g}% at most  ({t['terminal_chars']:,} characters "
                 f"dictated into terminals, {t['prompt_chars']:,} in {t['prompts']} terminal-agent prompts)")
    L.append("  (Enter and typing in apps are never counted: no keystroke is logged)")
    return "\n".join(L)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="shuush-voice")
    ap.add_argument("--days", type=float, default=7.0)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--history", default="")
    ap.add_argument("--outcomes", default="")
    a = ap.parse_args(argv)
    rep = report(a.days, history=Path(a.history) if a.history else None,
                 outcomes=Path(a.outcomes) if a.outcomes else None)
    print(json.dumps(rep, indent=2) if a.json else format_report(rep))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
