"""Health: reliability over the take journal's true denominator, and the
short list of things that are not green right now."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from . import paths, store

LIBEXEC = Path(__file__).resolve().parents[1]

PHRASES = (
    ("clipboard_only", "on the clipboard", "on the clipboard"),
    ("recovered", "kept for recovery", "kept for recovery"),
    ("private_not_inserted", "private, not typed", "private, not typed"),
    ("failed", "failed", "failed"),
    ("silent", "silent mic", "silent mic"),
    ("daemon_died", "daemon restart", "daemon restarts"),
    ("no_receipt", "unaccounted", "unaccounted"),
    ("empty", "nothing heard", "nothing heard"),
    ("cancelled", "cancelled", "cancelled"),
)


def report(days: float = 7.0, history: Path | None = None, outcomes: Path | None = None,
           now: float | None = None) -> dict:
    import shuush_reliability as rel
    return rel.report(history or paths.history(), outcomes or paths.outcomes(), days, now)


def sentence(rep: dict) -> str:
    """"97 of 100 landed · 2 nothing heard · 1 daemon restart": every take
    started is in the denominator, whatever its end."""
    started = int(rep.get("started") or 0)
    if not started:
        return "No takes with a recorded outcome yet"
    t = rep.get("totals") or {}
    parts = [f"{int(t.get('delivered') or 0)} of {started} landed"]
    for key, one, many in PHRASES:
        n = int(t.get(key) or 0)
        if n:
            parts.append(f"{n} {one if n == 1 else many}")
    return " · ".join(parts)


def provider_issue(order: list[str] | None = None) -> str:
    try:
        import shuush_providers as pool
        rows = pool.status(order)
    except Exception:
        return ""
    used = [r for r in rows if r.get("in_use")]
    if not used or used[0].get("state") == "ready":
        return ""
    first = used[0]
    ready = next((r for r in used if r.get("state") == "ready"), None)
    back = f" until {first['reset']}" if first.get("reset") else ""
    if ready:
        return f"Backup provider active: {first['label']} is {first['state']}{back}; using {ready['label']}"
    return f"Cleanup is off: {first['label']} is {first['state']}{back}; words are typed as heard"


def mic_status(timeout: float = 4.0) -> dict:
    """`shuush mic --json`, run as its own process so a slow PipeWire never blocks Studio."""
    try:
        out = subprocess.run([sys.executable, "-I", str(LIBEXEC / "shuush_mic.py"), "--json"],
                             capture_output=True, text=True, timeout=timeout)
        doc = json.loads(out.stdout or "{}")
        return doc if isinstance(doc, dict) else {}
    except (OSError, subprocess.SubprocessError, ValueError):
        return {}


def mic_issue(doc: dict) -> str:
    if not doc or doc.get("ok", True):
        return ""
    return "Microphone: " + (doc.get("say") or doc.get("why") or "not reaching dictation") + \
        (f" ({doc['detail']})" if doc.get("detail") else "")


def gpu_issue(rt: Path | None = None) -> str:
    backend = store.engine_backend(rt)
    gpu = store.gpu_present()
    if backend and gpu and "cpu" in backend.lower() and "gpu" not in backend.lower():
        return f"Speech engine is on the CPU although a GPU is present ({gpu})"
    return ""


def daemon_issue(rep_day: dict | None, running: bool, state: str) -> str:
    if not running:
        return f"The voxtype daemon is {state}"
    died = int(((rep_day or {}).get("totals") or {}).get("daemon_died") or 0)
    if died:
        return f"The daemon restarted during {died} take{'s' if died != 1 else ''} today"
    return ""


def issues(*, provider: str = "", mic: str = "", gpu: str = "", daemon: str = "") -> list[str]:
    """The health line's items, in the order they matter; empty when all is green."""
    return [x for x in (daemon, mic, provider, gpu) if x]
