"""End-to-end latency from each take's timing.json: the 7-event waterfall of
one take, and p50/p90 per stage over many."""
from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path

from . import paths

EVENTS = (
    ("key_release", "Key released"),
    ("daemon_stop", "Recording stopped"),
    ("transcript_ready", "Transcript ready"),
    ("cleanup_first_byte", "Cleanup first word"),
    ("cleanup_last_byte", "Cleanup done"),
    ("delivery_start", "Typing started"),
    ("delivery_done", "Typed"),
)

STAGES = (
    ("release_tail_ms", "Release tail"),
    ("asr_ms", "Speech to text"),
    ("cleanup_ttfb_ms", "Cleanup wait"),
    ("cleanup_stream_ms", "Cleanup stream"),
    ("queue_wait_ms", "Hand-off"),
    ("delivery_ms", "Typing"),
)

E2E = "release_to_done_ms"


def percentile(values: list[float], p: float) -> int | None:
    """Nearest-rank percentile (p in 0..100), or None for no values."""
    vals = sorted(v for v in values if v is not None)
    if not vals:
        return None
    k = max(1, -(-len(vals) * p // 100))
    return int(vals[int(min(len(vals), k)) - 1])


def read_take_timing(take_dir: Path) -> dict | None:
    """timing.json of a take, or a summary of its timing.jsonl when the
    summary was never written. None when the take kept no timing."""
    try:
        doc = json.loads((take_dir / "timing.json").read_text(encoding="utf-8"))
        if isinstance(doc, dict):
            return doc
    except (OSError, ValueError):
        pass
    if (take_dir / "timing.jsonl").is_file():
        import shuush_timing
        doc = shuush_timing.summarize(take_dir, write_file=False)
        return doc if doc.get("timestamps_ms") else None
    return None


def waterfall(doc: dict | None) -> list[dict]:
    """One row per event the take reached: when (from key release) and how
    long since the previous one."""
    ts = (doc or {}).get("timestamps_ms") or {}
    if not ts:
        return []
    origin = ts.get("key_release", min(ts.values()))
    rows, prev = [], None
    for key, label in EVENTS:
        if key not in ts:
            continue
        at = ts[key] - origin
        rows.append({"event": key, "label": label, "at_ms": max(0, at),
                     "dur_ms": max(0, at - prev) if prev is not None else 0})
        prev = at
    return rows


def end_to_end(doc: dict | None) -> int | None:
    d = (doc or {}).get("durations_ms") or {}
    v = d.get(E2E)
    return int(v) if isinstance(v, (int, float)) else None


def _from_history_row(row: dict) -> dict | None:
    t = row.get("timing")
    if not isinstance(t, dict):
        return None
    durations = {k: v for k, v in t.items() if k.endswith("_ms") and isinstance(v, int)
                 and not k.removesuffix("_ms") in dict(EVENTS)}
    return {"take_id": str(row.get("take_id") or ""), "durations_ms": durations}


def collect(rt: Path | None = None, history_rows: list[dict] | None = None,
            since: float | None = None) -> list[dict]:
    """Timing docs from takes/*/timing.json, then the compact timing history
    rows carry for takes whose folder is gone (one per take)."""
    rt = rt or paths.rt()
    docs: dict[str, dict] = {}
    takes = rt / "takes"
    if takes.is_dir():
        for d in takes.iterdir():
            if not d.is_dir() or (d / "command").exists():
                continue
            try:
                if since is not None and d.stat().st_mtime < since:
                    continue
            except OSError:
                continue
            doc = read_take_timing(d)
            if doc and doc.get("durations_ms"):
                docs[d.name] = doc
    for row in history_rows or []:
        tid = str(row.get("take_id") or "")
        if tid and tid in docs:
            continue
        if since is not None:
            try:
                if datetime.fromisoformat(row.get("ts") or "").timestamp() < since:
                    continue
            except ValueError:
                continue
        doc = _from_history_row(row)
        if doc and doc["durations_ms"]:
            docs[tid or f"row{len(docs)}"] = doc
    return list(docs.values())


def aggregate(docs: list[dict]) -> dict:
    """p50/p90 of end-to-end and of every stage."""
    e2e = [end_to_end(d) for d in docs]
    e2e = [v for v in e2e if v is not None]
    stages = []
    for key, label in STAGES:
        vals = [(d.get("durations_ms") or {}).get(key) for d in docs]
        vals = [v for v in vals if isinstance(v, (int, float))]
        stages.append({"key": key, "label": label, "n": len(vals),
                       "p50": percentile(vals, 50), "p90": percentile(vals, 90)})
    return {"n": len(e2e), "p50": percentile(e2e, 50), "p90": percentile(e2e, 90), "stages": stages}


def stacked_bar(agg: dict, which: str = "p50") -> list[tuple[str, str, float]]:
    """(key, label, fraction) of the stage medians, for a stacked bar."""
    parts = [(s["key"], s["label"], s[which] or 0) for s in agg["stages"]]
    total = sum(v for _, _, v in parts)
    if total <= 0:
        return []
    return [(k, lbl, v / total) for k, lbl, v in parts if v > 0]


def week(history_rows: list[dict], rt: Path | None = None, now: float | None = None, days: int = 7) -> dict:
    """This week's words, time saved against typing at 40 WPM, and latency."""
    now = time.time() if now is None else now
    since = now - days * 86400
    rows = []
    for r in history_rows:
        try:
            if datetime.fromisoformat(r.get("ts") or "").timestamp() >= since:
                rows.append(r)
        except ValueError:
            continue
    words = sum(len((r.get("clean") or r.get("raw") or "").split()) for r in rows)
    saved_s, timed = 0.0, 0
    for r in rows:
        try:
            audio_ms = int(r.get("audio_ms") or 0)
        except (TypeError, ValueError):
            audio_ms = 0
        if audio_ms <= 0:
            continue
        n = len((r.get("clean") or r.get("raw") or "").split())
        e2e = (r.get("timing") or {}).get(E2E) if isinstance(r.get("timing"), dict) else None
        spent = audio_ms / 1000 + (e2e or 0) / 1000
        saved_s += max(0.0, n * 60 / 40 - spent)
        timed += 1
    agg = aggregate(collect(rt, rows, since))
    return {"takes": len(rows), "words": words, "saved_s": saved_s, "timed": timed, "latency": agg}


def human_duration(seconds: float) -> str:
    s = int(round(seconds))
    if s < 60:
        return f"{s} s"
    m = s // 60
    if m < 60:
        return f"{m} min"
    return f"{m // 60} h {m % 60:02d} min"
