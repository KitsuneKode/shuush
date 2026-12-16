#!/usr/bin/env python3
"""Per-take monotonic timing recorder and summarizer for Shuush.

Records monotonic timestamps (CLOCK_MONOTONIC, milliseconds) into a take's
directory ($XDG_RUNTIME_DIR/voxtype/takes/<take_id>/timing.jsonl) and
summarizes stage timestamps and durations into timing.json and history.jsonl.

Events tracked per take:
  - key_release          push-to-talk release or stop hotkey press (toggle script)
  - daemon_stop          command sent to voxtype record stop/toggle (after release tail)
  - transcript_ready     final transcript arrived at post-process stdin
  - cleanup_first_byte   first byte produced by cleanup (TTFB for streaming)
  - cleanup_last_byte    last byte produced by cleanup
  - delivery_start       delivery handed to the output driver (or daemon stdout)
  - delivery_done        delivery completed (driver finished or receipt received)

Spans (`{"event": "span", "span": {...}}` lines): one per stage or provider
attempt, each with its start and end on the same monotonic clock (shell
callers stamp the wall clock and the summary moves it over). An attempt says
its provider, its number in the take, its outcome (ok, restored, guard,
timeout, error, cancelled), Ollama's load time when the answer had one, and
its first byte (null when nothing streamed). The summary adds the stages the
marks already bound (ears: key up to transcript; delivery) and
`unexplained_ms`: release to text minus the time some span covers. Numbers
and fixed labels only, never words.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import time
from pathlib import Path

EVENTS = (
    "key_release",
    "daemon_stop",
    "transcript_ready",
    "cleanup_first_byte",
    "cleanup_last_byte",
    "delivery_start",
    "delivery_done",
)

OUTCOME_LABELS = {
    "outcome": frozenset("delivered clipboard_only window_closed recovered failed private cancelled empty no_speech too_short no_input error audio_kept unknown".split()),
    "driver": frozenset("ime paste type clipboard clipboard_fallback file recovered failed".split()),
    "target": frozenset("same other closed unknown".split()),
    # Whether the app read a paste: the fork serves it and sees the read.
    "landing": frozenset("read not_read replaced unchecked".split()),
}
OUTCOME_COUNTS = (
    "live_chars", "final_pass_chars", "delivered_chars", "acknowledged_chars",
    "audio_secs", "speech_secs", "focus_changes", "kept_words_removed",
)
OUTCOME_STAGES = (
    "stop_to_transcript_ms", "capture_stop_ms", "final_pass_wait_ms",
    "final_pass_decode_ms", "final_pass_retry_ms", "handoff_ms",
    "final_pass_pieces", "final_pass_tail_secs",
)

TERMINAL_CLASSES = {
    "ghostty", "kitty", "alacritty", "foot", "wezterm", "konsole", "xterm", "neovide",
    "st", "urxvt", "terminator", "tilix", "rio", "contour", "warp",
}
EDITOR_PREFIXES = (
    "code", "cursor", "zed", "dev.zed", "com.t3tools.t3code", "devin-desktop",
    "jetbrains-", "obsidian", "sublime", "emacs", "helix", "nvim", "windsurf",
)
BROWSER_PREFIXES = (
    "zen", "firefox", "librewolf", "chromium", "google-chrome", "brave",
    "vivaldi", "microsoft-edge", "thorium", "epiphany", "qutebrowser", "floorp",
)
CHAT_PREFIXES = (
    "zapzap", "slack", "discord", "vesktop", "webcord", "telegram", "whatsapp",
    "signal", "beeper", "ferdium", "franz", "element", "cinny", "armcord",
)

SPAN_KINDS = frozenset("stage attempt request spec spec_attempt".split())
SPAN_OUTCOMES = frozenset("ok restored guard timeout error cancelled skipped".split())
SPAN_LABEL = re.compile(r"[A-Za-z0-9_.:/-]{1,64}")
SPAN_NUMBERS = (
    "attempt", "load_ms", "ttfb_ms", "chunk", "chunks", "cleaned", "rc", "segments", "segments_done",
    "segments_failed", "segments_retried", "clauses", "clauses_standing", "words_reused", "words_total",
    "words_kept", "excluded", "wait_ms",
)
SPAN_LABELS = ("name", "provider", "outcome", "route", "stopped", "stop_reason", "verdict", "source")

LENGTH_BANDS = (
    ("short (<80c)", 0, 80),
    ("medium (80-299c)", 80, 300),
    ("long (>=300c)", 300, None),
)


def mono_ms() -> int:
    """Monotonic milliseconds from CLOCK_MONOTONIC, shared across processes."""
    return time.clock_gettime_ns(time.CLOCK_MONOTONIC) // 1_000_000


def from_wall_ms(wall_ms: int) -> int:
    """The monotonic ms of a wall-clock moment a shell caller stamped
    earlier: callers mark in the background, off the path to the field,
    and the event keeps its own time."""
    return mono_ms() - (time.time_ns() // 1_000_000 - int(wall_ms))


def classify_app_family(app_class: str = "", mode: str = "") -> str:
    """Normalize a window class into a coarse app family for latency breakdowns."""
    cls = (app_class or "").strip().lower()
    if cls:
        if cls in TERMINAL_CLASSES or "terminal" in cls:
            return "terminal"
        if any(cls == p or cls.startswith(p) for p in EDITOR_PREFIXES):
            return "editor"
        if any(cls == p or cls.startswith(p) for p in BROWSER_PREFIXES):
            return "browser"
        if any(cls == p or cls.startswith(p) for p in CHAT_PREFIXES):
            return "chat"
        return "other"
    return "unknown"


def length_band(chars: int) -> str:
    n = max(0, int(chars))
    for label, lo, hi in LENGTH_BANDS:
        if n >= lo and (hi is None or n < hi):
            return label
    return LENGTH_BANDS[-1][0]


def _write_line(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    line = (json.dumps(payload, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        os.write(fd, line)
    finally:
        os.close(fd)


def _clean_span(raw: dict, offset: int) -> dict | None:
    """A span line as the summary keeps it: its kind, start and end on the
    monotonic clock (`offset` moves shell stamps over), and only known
    numbers and labels."""
    kind = raw.get("kind")
    if kind not in SPAN_KINDS:
        return None
    start, end = raw.get("start_ms"), raw.get("end_ms")
    if start is None and isinstance(raw.get("start_wall_ms"), (int, float)):
        start = int(raw["start_wall_ms"]) + offset
    if end is None and isinstance(raw.get("end_wall_ms"), (int, float)):
        end = int(raw["end_wall_ms"]) + offset
    if not isinstance(start, (int, float)) or not isinstance(end, (int, float)) or end < start:
        return None
    span: dict = {"kind": kind, "start_ms": int(start), "end_ms": int(end), "ms": int(end) - int(start)}
    for key in SPAN_LABELS:
        value = raw.get(key)
        if isinstance(value, str) and SPAN_LABEL.fullmatch(value):
            span[key] = value
    if span.get("outcome") not in SPAN_OUTCOMES:
        span.pop("outcome", None)
    for key in SPAN_NUMBERS:
        value = raw.get(key)
        if type(value) in (int, float) and math.isfinite(value) and value >= 0:
            span[key] = int(value)
    if "ttfb_ms" in raw and raw["ttfb_ms"] is None:
        span["ttfb_ms"] = None
    if type(raw.get("partial")) is bool:
        span["partial"] = raw["partial"]
    return span


def record_span(take_dir: Path | str, span: dict, *, take_id: str | None = None) -> None:
    """Append one span (start_ms/end_ms on this monotonic clock) to the take's timing.jsonl."""
    d = Path(take_dir)
    if not d.is_dir():
        return
    clean = _clean_span(span, 0)
    if clean is None:
        return
    clean.pop("ms", None)
    tid = take_id or (d.name if re.fullmatch(r"[0-9]+", d.name) else "")
    _write_line(d / "timing.jsonl", {"take_id": tid, "event": "span", "span": clean})


def record_events(
    take_dir: Path | str,
    events: list[str],
    *,
    ts_ms: int | None = None,
    meta: dict | None = None,
    take_id: str | None = None,
) -> int:
    """Append one or more monotonic timestamp events to <take_dir>/timing.jsonl."""
    d = Path(take_dir)
    if not d.is_dir():
        return ts_ms if ts_ms is not None else mono_ms()
    t = mono_ms() if ts_ms is None else int(ts_ms)
    tid = take_id or (d.name if re.fullmatch(r"[0-9]+", d.name) else "")
    jpath = d / "timing.jsonl"
    for ev in events:
        rec: dict = {"take_id": tid, "event": ev, "mono_ms": t}
        if meta:
            rec["meta"] = meta
        _write_line(jpath, rec)
    if not events and meta:
        _write_line(jpath, {"take_id": tid, "event": "meta", "mono_ms": t, "meta": meta})
    return t


def _outcome_record(rec: dict) -> dict:
    """Keep only the fork's counts and fixed labels, even on unexpected input."""
    outcome = rec.get("outcome")
    if outcome == "private":
        return {"outcome": "private"}
    result = {}
    for key, labels in OUTCOME_LABELS.items():
        value = rec.get(key)
        if isinstance(value, str) and value in labels:
            result[key] = value
    if "outcome" not in result:
        return {}
    for key in ("fell_back", "visited"):
        if type(rec.get(key)) is bool:
            result[key] = rec[key]
    for key, fields in (("counts", OUTCOME_COUNTS), ("stages_ms", OUTCOME_STAGES)):
        values = rec.get(key)
        if not isinstance(values, dict):
            continue
        numbers = {}
        for field in fields:
            value = values.get(field)
            if type(value) is int and value >= 0:
                numbers[field] = value
            elif field.endswith("_secs") and type(value) is float and math.isfinite(value) and value >= 0:
                numbers[field] = value
        if numbers:
            result[key] = numbers
    return result


def read_events(take_dir: Path | str) -> tuple[dict[str, int], dict]:
    """Read timing.jsonl from take_dir into (timestamps_ms, merged_meta); its
    spans go in meta["spans"]."""
    d = Path(take_dir)
    jpath = d / "timing.jsonl"
    ts: dict[str, int] = {}
    meta: dict = {}
    if not jpath.is_file():
        return ts, meta
    try:
        lines = jpath.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ts, meta
    take_outcome = {}
    spans: list[dict] = []
    offset = mono_ms() - time.time_ns() // 1_000_000
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if not isinstance(rec, dict):
            continue
        ev = rec.get("event")
        if ev == "take_outcome":
            take_outcome = _outcome_record(rec)
            continue
        if ev == "span":
            span = _clean_span(rec.get("span") if isinstance(rec.get("span"), dict) else {}, offset)
            if span:
                spans.append(span)
            continue
        val = rec.get("mono_ms")
        if isinstance(ev, str) and ev in EVENTS and isinstance(val, (int, float)):
            # Keep the first timestamp for start-like events and the latest for end-like events.
            if ev in ("key_release", "transcript_ready", "cleanup_first_byte", "delivery_start"):
                ts.setdefault(ev, int(val))
            else:
                ts[ev] = int(val)
        m = rec.get("meta")
        if isinstance(m, dict):
            meta.update(m)
    meta.pop("take_outcome", None)
    meta.pop("spans", None)
    if take_outcome:
        meta["take_outcome"] = take_outcome
    if spans:
        meta["spans"] = sorted(spans, key=lambda x: (x["start_ms"], x["end_ms"]))
    return ts, meta


def stage_spans(ts: dict[str, int]) -> list[dict]:
    """The stages the marks bound on their own: the ears (key up to the
    transcript: release tail and final pass, inside the engine) and delivery."""
    out = []
    for name, a, b in (("ears", "key_release", "transcript_ready"), ("delivery", "delivery_start", "delivery_done")):
        if a in ts and b in ts and 0 <= ts[b] - ts[a] <= 3_600_000:
            out.append({"kind": "stage", "name": name, "start_ms": ts[a], "end_ms": ts[b], "ms": ts[b] - ts[a]})
    return out


def covered_ms(spans: list[dict], start: int, end: int) -> int:
    """How much of [start, end] at least one span covers. Spans overlap (a
    hedge runs two providers at once; a chunk sits inside its attempt), so
    this is the union, not a sum."""
    total, reach = 0, start
    for span in sorted(spans, key=lambda x: x["start_ms"]):
        a, b = max(span["start_ms"], reach), min(span["end_ms"], end)
        if b > a:
            total += b - a
            reach = b
    return total


def explain(ts: dict[str, int], spans: list[dict]) -> dict:
    """release_to_text_ms, explained_ms and unexplained_ms: the wait from key
    up to text in the field that no stage or attempt accounts for."""
    a, b = ts.get("key_release"), ts.get("delivery_done")
    if a is None or b is None or not 0 <= b - a <= 3_600_000:
        return {}
    explained = covered_ms(stage_spans(ts) + list(spans), a, b)
    return {"release_to_text_ms": b - a, "explained_ms": explained, "unexplained_ms": b - a - explained}


def compute_durations(ts: dict[str, int]) -> dict[str, int]:
    """Derive non-negative stage durations (ms) from monotonic timestamps."""
    pairs = (
        ("release_tail_ms", "key_release", "daemon_stop"),
        ("asr_ms", "daemon_stop", "transcript_ready"),
        ("cleanup_ttfb_ms", "transcript_ready", "cleanup_first_byte"),
        ("cleanup_ms", "transcript_ready", "cleanup_last_byte"),
        ("cleanup_stream_ms", "cleanup_first_byte", "cleanup_last_byte"),
        ("queue_wait_ms", "cleanup_last_byte", "delivery_start"),
        ("delivery_ms", "delivery_start", "delivery_done"),
        ("stop_to_first_ms", "daemon_stop", "cleanup_first_byte"),
        ("stop_to_done_ms", "daemon_stop", "delivery_done"),
        ("release_to_done_ms", "key_release", "delivery_done"),
        ("transcript_to_done_ms", "transcript_ready", "delivery_done"),
    )
    out: dict[str, int] = {}
    for name, a, b in pairs:
        if a in ts and b in ts:
            delta = ts[b] - ts[a]
            if 0 <= delta <= 3_600_000:
                out[name] = int(delta)
    return out


def summarize(
    take_dir: Path | str | None,
    *,
    take_id: str = "",
    delivery_mode: str = "",
    delivery_method: str = "",
    app_class: str = "",
    mode: str = "",
    text_chars: int | None = None,
    extra_ts: dict[str, int] | None = None,
    write_file: bool = True,
    outcome_wait: float = 0,
) -> dict:
    """Build (and optionally persist) timing.json for a take."""
    ts: dict[str, int] = {}
    meta: dict = {}
    d = Path(take_dir) if take_dir else None
    if d and d.is_dir():
        ts, meta = read_events(d)
        # The fork writes its record after the delivery receipt, off the delivery path.
        deadline = time.monotonic() + outcome_wait
        while "take_outcome" not in meta and time.monotonic() < deadline:
            time.sleep(0.02)
            ts, meta = read_events(d)
        if not take_id and re.fullmatch(r"[0-9]+", d.name):
            take_id = d.name
    if extra_ts:
        for k, v in extra_ts.items():
            if k in EVENTS and isinstance(v, (int, float)):
                ts[k] = int(v)
    take_outcome = meta.get("take_outcome")
    if take_outcome == {"outcome": "private"}:
        return {"take_outcome": take_outcome}
    d_mode = delivery_mode or str(meta.get("delivery_mode") or "")
    d_method = delivery_method or str(meta.get("delivery_method") or "")
    a_class = app_class or str(meta.get("app_class") or "")
    a_family = classify_app_family(a_class, mode=mode)
    durations: dict = compute_durations(ts)
    if "cleanup_last_byte" in ts and "cleanup_first_byte" not in ts:
        durations["cleanup_ttfb_ms"] = None   # nothing streamed: there was no first byte
    spans = meta.get("spans") or []
    if spans:   # a take from before spans were recorded has nothing to explain its gaps with
        durations.update(explain(ts, spans))
    doc: dict = {
        "take_id": take_id,
        "timestamps_ms": ts,
        "durations_ms": durations,
    }
    if spans:
        doc["spans"] = stage_spans(ts) + spans
    if take_outcome:
        doc["take_outcome"] = take_outcome
    if d_mode:
        doc["delivery_mode"] = d_mode
    if d_method:
        doc["delivery_method"] = d_method
    if a_class:
        doc["app_class"] = a_class
    doc["app_family"] = a_family
    if text_chars is not None:
        doc["text_chars"] = int(text_chars)
        doc["length_band"] = length_band(int(text_chars))
    if write_file and d and d.is_dir():
        out_path = d / "timing.json"
        tmp = d / f"timing.json.tmp.{os.getpid()}"
        try:
            fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                os.write(fd, (json.dumps(doc, indent=2, sort_keys=True) + "\n").encode("utf-8"))
            finally:
                os.close(fd)
            os.replace(tmp, out_path)
        except OSError:
            pass
    return doc


def compact_for_history(summary: dict) -> dict:
    """Compact timing object suitable for embedding in history.jsonl rows."""
    out: dict = {}
    for k, v in (summary.get("timestamps_ms") or {}).items():
        out[f"{k}_ms"] = v
    for k, v in (summary.get("durations_ms") or {}).items():
        out[k] = v
    take_outcome = summary.get("take_outcome", {})
    for key in OUTCOME_LABELS:
        if key in take_outcome:
            out[key] = take_outcome[key]
    stages = take_outcome.get("stages_ms", {})
    if "stop_to_transcript_ms" in stages:
        out["stop_to_transcript_ms"] = stages["stop_to_transcript_ms"]
    spans = summary.get("spans") or []
    attempts = [{k: v for k, v in sp.items() if k not in ("kind", "start_ms", "end_ms")}
                for sp in spans if sp.get("kind") == "attempt"]
    if attempts:
        out["attempts"] = attempts
        out["llm_all_ms"] = covered_ms([sp for sp in spans if sp.get("kind") == "attempt"],
                                       min(sp["start_ms"] for sp in spans), max(sp["end_ms"] for sp in spans))
    spec = next((sp for sp in spans if sp.get("kind") == "spec"), None)
    if spec:
        out["spec"] = {k: v for k, v in spec.items() if k not in ("kind", "start_ms", "end_ms")}
    return out


def _parse_kv(items: list[str]) -> dict:
    out: dict = {}
    for item in items:
        if "=" in item:
            k, v = item.split("=", 1)
            out[k] = v
    return out


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="shuush-timing")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_now = sub.add_parser("now", help="print monotonic ms")
    p_now.add_argument("--wall-ms", type=int, default=None,
                       help="the monotonic ms of this wall-clock ms instead (a stamp a caller took earlier)")

    p_mark = sub.add_parser("mark", help="append monotonic event(s) to take_dir/timing.jsonl")
    p_mark.add_argument("take_dir")
    p_mark.add_argument("events", nargs="*")
    p_mark.add_argument("--ts", type=int, default=None)
    p_mark.add_argument("--wall-ms", type=int, default=None,
                        help="when it happened, on the wall clock (bash: $EPOCHREALTIME), so the mark can run later")
    p_mark.add_argument("--take-id", default="")
    p_mark.add_argument("--kv", action="append", default=[])

    p_span = sub.add_parser("span", help="append one span (JSON, times on this monotonic clock) to take_dir/timing.jsonl")
    p_span.add_argument("take_dir")
    p_span.add_argument("json")
    p_span.add_argument("--take-id", default="")

    p_sum = sub.add_parser("summarize", help="summarize take_dir/timing.jsonl to timing.json")
    p_sum.add_argument("take_dir")
    p_sum.add_argument("--take-id", default="")
    p_sum.add_argument("--delivery-mode", default="")
    p_sum.add_argument("--delivery-method", default="")
    p_sum.add_argument("--app-class", default="")
    p_sum.add_argument("--mode", default="")
    p_sum.add_argument("--chars", type=int, default=None)
    p_sum.add_argument("--no-write", action="store_true")

    a = ap.parse_args(argv)
    if a.cmd == "now":
        print(mono_ms() if a.wall_ms is None else from_wall_ms(a.wall_ms))
        return 0
    if a.cmd == "mark":
        valid = [ev for ev in a.events if ev in EVENTS]
        meta = _parse_kv(a.kv)
        ts = a.ts if a.ts is not None or a.wall_ms is None else from_wall_ms(a.wall_ms)
        t = record_events(a.take_dir, valid, ts_ms=ts, meta=meta or None, take_id=a.take_id or None)
        print(t)
        return 0
    if a.cmd == "span":
        try:
            span = json.loads(a.json)
        except ValueError:
            return 2
        if isinstance(span, dict):
            record_span(a.take_dir, span, take_id=a.take_id or None)
        return 0
    if a.cmd == "summarize":
        doc = summarize(
            a.take_dir,
            take_id=a.take_id,
            delivery_mode=a.delivery_mode,
            delivery_method=a.delivery_method,
            app_class=a.app_class,
            mode=a.mode,
            text_chars=a.chars,
            write_file=not a.no_write,
        )
        print(json.dumps(doc, sort_keys=True))
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
