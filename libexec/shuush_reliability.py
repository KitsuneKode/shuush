#!/usr/bin/env python3
"""shuush stats reliability — how often a take ends where it was meant to.

Every take ends one way, and every way leaves a receipt: delivered into the
field, left on the clipboard, recovered (kept for `shuush recover` because its
window changed), failed, private-and-not-inserted, cancelled, nothing heard
(the daemon discarded it), a silent microphone (the audio was all zeros), the
daemon died while it ran, or, last, no receipt at all. This module counts them
from what Shuush keeps, and never reads or stores dictated text:

  history.jsonl      rows written after delivery carry `outcome`, `take_id`,
                     `app_class`, `app_family` (voxtype-review.py)
  outcomes.jsonl     the take journal ($XDG_STATE_HOME/shuush/outcomes.jsonl, 0600,
                     survives a reboot): a `start` row when a take begins (id, time,
                     window class and address, profile, the daemon's pid, the boot),
                     then its receipt: the daemon's outcome.json (`record`), Shuush's
                     own (`receipt`, `settle`), or a scan of take directories and
                     start rows that never got one. Private takes and takes that
                     fail before cleanup are only here.

    shuush stats reliability [--days 7] [--json] [--history PATH] [--outcomes PATH]
    shuush_reliability.py start TAKE     the toggle, as a take begins (background)
    shuush_reliability.py receipt TAKE KIND   a take's end Shuush saw itself (cancel)
    shuush_reliability.py settle TAKE    the toggle, at stop (background): waits for the
                                         take's end and writes the receipt the daemon
                                         didn't (nothing heard, silent mic, daemon died)
    shuush_reliability.py record         called in the background by the toggle
    shuush_reliability.py journal [--last 5] [--json]   the last takes and where each ended
    shuush_reliability.py doctor         what `shuush doctor` prints (JSON)

Rates. `started` is every take, whatever its end: the true denominator, and
`unaccounted` (no receipt) is the number to drive to zero. `attempted` is every
take that reached delivery or should have: delivered, clipboard_only, recovered,
failed, private_not_inserted, silent, daemon_died and no_receipt.
`delivered_rate` is delivered / attempted. `failure_rate` counts failed, silent,
daemon_died and no_receipt takes: the ones where the words were at risk of being
lost, which is what `shuush doctor` warns about (SHUUSH_RELIABILITY_WARN_PCT,
default 10, over the last day, with at least SHUUSH_RELIABILITY_MIN takes,
default 5). Cancelled takes are the user's choice and nothing-heard takes had
nothing to land: they count in neither.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import subprocess
import sys
import time
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

ATTEMPTED = ("delivered", "clipboard_only", "recovered", "failed", "private_not_inserted",
             "silent", "daemon_died", "no_receipt")
LOST = ("failed", "silent", "daemon_died", "no_receipt")
BUCKETS = ATTEMPTED + ("cancelled", "empty")
# What the daemon, the shuush worker and older daemons call a take's end -> one of BUCKETS.
CANON = {
    "delivered": "delivered", "ok": "delivered",
    "clipboard_only": "clipboard_only",
    "recovered": "recovered",
    "failed": "failed", "error": "failed", "output_failed": "failed",
    "no_input": "silent", "silent": "silent",
    "daemon_died": "daemon_died",
    "private_not_inserted": "private_not_inserted",
    "cancelled": "cancelled",
    "empty": "empty", "no_speech": "empty", "too_short": "empty",
    "no_receipt": "no_receipt", "unknown": "no_receipt",
}
GRACE_S = 150          # a take directory younger than this may still be running
SETTLE_TIMEOUT_S = 180 # settle gives up after this; the next take's scan takes over
SETTLE_QUIET_S = 1.5   # idle this long with no receipt: the daemon dropped the take
SILENT_PEAK = 2        # int16 peak at or under this: the microphone sent zeros
FAMILY_FALLBACK = "unknown"


def state_dir() -> Path:
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")


def runtime_dir() -> Path:
    return Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}") / "voxtype"


def default_history() -> Path:
    return state_dir() / "voxtype" / "history.jsonl"


def default_outcomes() -> Path:
    return state_dir() / "shuush" / "outcomes.jsonl"


def _rows(path: Path) -> list[dict]:
    out: list[dict] = []
    try:
        with path.open(encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if isinstance(d, dict):
                    out.append(d)
    except OSError:
        pass
    return out


def _epoch(ts) -> float | None:
    if isinstance(ts, (int, float)):
        return float(ts)
    if isinstance(ts, str):
        try:
            return datetime.datetime.fromisoformat(ts).timestamp()
        except ValueError:
            return None
    return None


def _family(app_class: str, mode: str = "") -> str:
    try:
        import shuush_timing
        return shuush_timing.classify_app_family(app_class, mode)
    except Exception:
        return FAMILY_FALLBACK


# ── record: the ledger ───────────────────────────────────────────────────────────


def _take_window(take_dir: Path) -> dict:
    try:
        w = json.loads((take_dir / "target_window").read_text(encoding="utf-8"))
        return w if isinstance(w, dict) else {}
    except (OSError, ValueError):
        return {}


def _take_class(take_dir: Path) -> str:
    return str(_take_window(take_dir).get("class") or "")


def check_field(folder: Path, scratch: str | None = None) -> bool:
    if scratch is None and not any((folder / f).exists() for f in ("target_field", "kitty_pane")):
        return True
    mode = "--check-field" if scratch is None else "--scratch"
    try:
        result = subprocess.run([sys.executable, "-I", str(Path(__file__).with_name("voxtype_screen_ctx.py")),
                                 mode, str(folder)], input=scratch or "", text=True, timeout=0.8, capture_output=True)
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def boot_id() -> str:
    return _read(Path("/proc/sys/kernel/random/boot_id"))


def _alive(pid: str) -> bool:
    if not pid.isdigit():
        return False
    try:
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except OSError:
        return True


def _iso(t: float) -> str:
    return datetime.datetime.fromtimestamp(t).astimezone().isoformat(timespec="seconds")


def _append(outcomes: Path, rows: list[dict]) -> None:
    if not rows:
        return
    outcomes.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(outcomes, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    try:
        os.chmod(outcomes, 0o600)
    except OSError:
        pass


def _died(daemon_pid: str, boot: str, runtime: Path) -> bool:
    """The daemon that ran a take is gone: another boot, or its pid no longer the daemon's."""
    if boot and boot != boot_id():
        return True
    if not daemon_pid.isdigit():
        return False
    return not _alive(daemon_pid) or (_read(runtime / "pid") not in ("", daemon_pid))


def start(take: str, runtime: Path | None = None, outcomes: Path | None = None, now: float | None = None) -> int:
    """The journal's first line for a take: when, which window, which daemon. No text."""
    runtime = runtime or runtime_dir()
    outcomes = outcomes or default_outcomes()
    if not take.isdigit():
        return 2
    d = runtime / "takes" / take
    now = time.time() if now is None else now
    pid = _read(runtime / "pid")
    if pid.isdigit():
        try:
            (d / "daemon_pid").write_text(pid + "\n")
        except OSError:
            pass
    w = _take_window(d)
    addr = str(w.get("address") or "")
    _append(outcomes, [{
        "ts": _iso(now), "take_id": take, "outcome": "started", "source": "start", "at_ms": int(now * 1000),
        "app_class": str(w.get("class") or ""), "address": addr if addr.startswith("0x") else "",
        "profile": _read(d / "target_profile"), "daemon_pid": pid if pid.isdigit() else "", "boot": boot_id(),
        "private": (d / "pp_private").exists(),
    }])
    return 0


def receipt(take: str, kind: str, runtime: Path | None = None, outcomes: Path | None = None,
            now: float | None = None, why: str = "") -> int:
    """A take's end that Shuush saw itself: the disposition beside the take, and the journal row."""
    runtime = runtime or runtime_dir()
    outcomes = outcomes or default_outcomes()
    if not take.isdigit() or kind not in CANON:
        return 2
    now = time.time() if now is None else now
    d = runtime / "takes" / take
    if d.is_dir() and not (d / "disposition").exists():
        try:
            (d / "disposition").write_text(kind + "\n")
        except OSError:
            pass
    row = {"ts": _iso(now), "take_id": take, "outcome": CANON[kind], "source": "shuush", "at_ms": int(now * 1000),
           "app_class": _take_class(d), "private": (d / "pp_private").exists()}
    if why:
        row["why"] = why
    audio = runtime / "last_take.wav"
    if CANON[kind] in ("silent", "empty") and _wav_after(audio, int(take) / 1e9):
        row["audio"] = str(audio)
    _append(outcomes, [row])
    return 0


def _wav_after(path: Path, since: float) -> bool:
    try:
        return path.stat().st_mtime >= since - 1
    except OSError:
        return False


def wav_peak(path: Path) -> int | None:
    """The loudest sample of the daemon's 16-bit WAV, or None when it can't be read."""
    import array
    import wave
    try:
        with wave.open(str(path), "rb") as w:
            if w.getsampwidth() != 2:
                return None
            peak = 0
            while True:
                buf = w.readframes(65536)
                if not buf:
                    return peak
                a = array.array("h")
                a.frombytes(buf[: len(buf) - len(buf) % 2])
                if sys.byteorder == "big":
                    a.byteswap()
                if a:
                    peak = max(peak, max(a), -min(a))
    except (OSError, EOFError, wave.Error):
        return None


def _has_receipt(take: str, runtime: Path) -> bool:
    d = runtime / "takes" / take
    if (d / "disposition").exists():
        return True
    try:
        doc = json.loads((runtime / "outcome.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(doc, dict) or str(doc.get("take_id") or "") != take or not doc.get("outcome"):
        return False
    transient = CANON.get(str(doc["outcome"])) == "cancelled" and doc.get("delivery_mode") is None and (d / "shuush_delivery").exists()
    return not transient


def _later_take_ended(take: str, runtime: Path) -> bool:
    """The daemon already answered for a take started after this one: this one was dropped."""
    try:
        doc = json.loads((runtime / "outcome.json").read_text(encoding="utf-8"))
        later = str(doc.get("take_id") or "")
        return later.isdigit() and int(later) > int(take)
    except (OSError, ValueError, AttributeError):
        return False


def classify_dropped(take: str, runtime: Path) -> tuple[str, str]:
    """What a take the daemon ended without a word was: the daemon gone, a silent microphone
    (its audio all zeros), or nothing heard."""
    d = runtime / "takes" / take
    if _died(_read(d / "daemon_pid"), "", runtime):
        return "daemon_died", "the daemon stopped while the take ran"
    audio = runtime / "last_take.wav"
    if _wav_after(audio, int(take) / 1e9):
        peak = wav_peak(audio)
        if peak is not None and peak <= SILENT_PEAK:
            return "silent", "the microphone sent only zeros"
        if peak is not None:
            return "no_speech", "the daemon heard no speech"
    return "no_speech", "the daemon ended it without a receipt"


def worker_has(take: str) -> bool:
    """Shuush's delivery worker holds this take (cleaning or typing it): its receipt is coming.
    The worker marks a take only when it ends, so it is asked."""
    import subprocess
    try:
        p = subprocess.run([sys.executable, "-I", str(Path(__file__).with_name("shuush_deliver.py")), "status"],
                           capture_output=True, text=True, timeout=2)
        doc = json.loads(p.stdout or "{}")
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return False
    if not isinstance(doc, dict):
        return False
    held = [str(doc.get("active") or "")] + [str(x) for x in (doc.get("queue") or [])]
    return take in held


def settle(take: str, runtime: Path | None = None, outcomes: Path | None = None,
           timeout: float = SETTLE_TIMEOUT_S, quiet: float = SETTLE_QUIET_S, poll: float = 0.25,
           clock=time.monotonic, sleep=time.sleep, worker=None) -> str:
    """Wait for a stopped take's end; when the daemon goes idle without one, write it.
    Returns the receipt written, "" when the take had its own, "timeout" when it never settled."""
    runtime = runtime or runtime_dir()
    outcomes = outcomes or default_outcomes()
    if not take.isdigit():
        return ""
    d = runtime / "takes" / take
    end = clock() + timeout
    idle_since = None
    while clock() < end:
        if _has_receipt(take, runtime):
            return ""
        if _died(_read(d / "daemon_pid"), "", runtime):
            break
        if _later_take_ended(take, runtime):
            break
        state = _read(runtime / "state")
        if state in ("", "idle") and not (d / "shuush_delivery").exists():
            idle_since = idle_since if idle_since is not None else clock()
            if clock() - idle_since >= quiet:
                if (worker or worker_has)(take):
                    idle_since = None
                else:
                    break
        else:
            idle_since = None
        sleep(poll)
    else:
        return "timeout"
    if _has_receipt(take, runtime):
        return ""
    kind, why = classify_dropped(take, runtime)
    receipt(take, kind, runtime=runtime, outcomes=outcomes, why=why)
    return kind


def record(runtime: Path | None = None, outcomes: Path | None = None, history: Path | None = None,
           now: float | None = None) -> int:
    """Append what is new: outcome.json if it names a take not yet recorded, every take
    directory with no receipt anywhere (a dead daemon at once, the rest after GRACE_S), and
    every journal start row whose take is gone with no receipt (a reboot). Idempotent."""
    runtime = runtime or runtime_dir()
    outcomes = outcomes or default_outcomes()
    history = history or default_history()
    now = time.time() if now is None else now
    ledger = _rows(outcomes)
    known = {(r.get("take_id"), r.get("outcome")) for r in ledger if r.get("take_id")}
    have_receipt = {r.get("take_id") for r in ledger if r.get("take_id") and r.get("source") in ("outcome", "shuush", "scan")}
    have_receipt |= {r.get("take_id") for r in _rows(history) if r.get("take_id") and r.get("outcome")}
    new: list[dict] = []

    try:
        doc = json.loads((runtime / "outcome.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        doc = None
    if isinstance(doc, dict) and doc.get("take_id") and doc.get("outcome"):
        tid = str(doc["take_id"])
        kind = CANON.get(str(doc["outcome"]), "")
        # In shuush delivery the daemon first writes "cancelled" (it handed over an empty string)
        # and the worker's own receipt follows: only the worker's counts as the take's end.
        transient = kind == "cancelled" and doc.get("delivery_mode") is None and (runtime / "takes" / tid / "shuush_delivery").exists()
        if (runtime / "takes" / tid / "command").exists():
            transient = True
        if kind and not transient and (tid, kind) not in known:
            new.append({
                "ts": datetime.datetime.fromtimestamp((doc.get("at_ms") or now * 1000) / 1000).astimezone().isoformat(timespec="seconds"),
                "take_id": tid, "outcome": kind, "source": "outcome", "at_ms": doc.get("at_ms"),
                "app_class": _take_class(runtime / "takes" / tid),
                "private": bool(doc.get("private")) or (runtime / "takes" / tid / "pp_private").exists(),
            })
            have_receipt.add(tid)

    current = _read(runtime / "current_capture")
    takes = runtime / "takes"
    seen_dirs: set[str] = set()
    if takes.is_dir():
        for d in sorted(takes.iterdir()):
            if not d.is_dir() or not d.name.isdigit():
                continue
            seen_dirs.add(d.name)
            if d.name in have_receipt or (d / "command").exists():
                continue
            try:
                age = now - d.stat().st_mtime
            except OSError:
                continue
            disp = _read(d / "disposition")
            died = d.name != current and _died(_read(d / "daemon_pid"), "", runtime)
            if disp:
                kind = CANON.get(disp, "")
            elif died:
                kind = "daemon_died"
            elif age >= GRACE_S:
                # a take whose start never reached the daemon leaves a directory too: no_receipt is the point
                kind = "no_receipt"
            else:
                continue
            if not kind or (d.name, kind) in known:
                continue
            new.append({
                "ts": datetime.datetime.fromtimestamp(d.stat().st_mtime).astimezone().isoformat(timespec="seconds"),
                "take_id": d.name, "outcome": kind, "source": "scan",
                "app_class": _take_class(d), "private": (d / "pp_private").exists(),
            })
            have_receipt.add(d.name)

    for r in ledger:
        tid = str(r.get("take_id") or "")
        if r.get("source") != "start" or not tid or tid in have_receipt or tid in seen_dirs:
            continue
        t = _epoch(r.get("ts"))
        if t is None or now - t < GRACE_S:
            continue
        kind = "daemon_died" if _died(str(r.get("daemon_pid") or ""), str(r.get("boot") or ""), runtime) else "no_receipt"
        if (tid, kind) in known:
            continue
        new.append({"ts": r.get("ts"), "take_id": tid, "outcome": kind, "source": "scan",
                    "app_class": str(r.get("app_class") or ""), "private": bool(r.get("private"))})
        have_receipt.add(tid)
    _append(outcomes, new)
    return len(new)


def journal(outcomes: Path | None = None, history: Path | None = None, runtime: Path | None = None,
            last: int = 5) -> list[dict]:
    """The last takes, newest first: when, where, how each ended, and whether its words can
    still be brought back (a kept take's text, or what history holds). No text is returned."""
    outcomes = outcomes or default_outcomes()
    history = history or default_history()
    runtime = runtime or runtime_dir()
    takes: dict[str, dict] = {}
    order: list[str] = []
    for r in _rows(outcomes):
        tid = str(r.get("take_id") or "")
        if not tid:
            continue
        if tid not in takes:
            takes[tid] = {"take_id": tid, "ts": r.get("ts"), "app_class": "", "outcome": "", "private": False}
            order.append(tid)
        t = takes[tid]
        if r.get("app_class"):
            t["app_class"] = r["app_class"]
        t["private"] = t["private"] or bool(r.get("private"))
        if r.get("source") == "start":
            t["ts"] = r.get("ts") or t["ts"]
            continue
        kind = CANON.get(str(r.get("outcome") or ""), "")
        if kind:
            t["outcome"] = kind
            if r.get("audio"):
                t["audio"] = r["audio"]
    for r in _rows(history):
        tid = str(r.get("take_id") or "")
        if tid in takes:
            takes[tid]["private"] |= bool(r.get("private"))
            kind = CANON.get(str(r.get("outcome") or ""), "")
            if kind:
                takes[tid]["outcome"] = kind
            if (r.get("clean") or r.get("raw")) and not takes[tid]["private"]:
                takes[tid]["words_in"] = "history"
    for tid, t in takes.items():
        d = runtime / "takes" / tid
        t["private"] |= (d / "pp_private").exists() or t["outcome"] == "private_not_inserted"
        if t["private"]:
            t.pop("words_in", None)
        elif (d / "recovered.txt").is_file():
            t["words_in"] = "kept"
        if not t["outcome"]:
            t["outcome"] = "running" if (d.is_dir() and _read(runtime / "current_capture") == tid) else "no_receipt"
    order.sort(key=lambda k: int(k) if k.isdigit() else 0)
    return [takes[k] for k in reversed(order)][: max(1, last)]


def words_of(take: str, history: Path | None = None, runtime: Path | None = None,
             outcomes: Path | None = None, *, kept_only: bool = False) -> str | None:
    """The words of one take for `shuush recover TAKE`: the kept text, else history's."""
    history = history or default_history()
    runtime = runtime or runtime_dir()
    d = runtime / "takes" / take
    if not take.isdigit() or (d / "pp_private").exists() or _read(d / "disposition") == "private_not_inserted":
        return None
    found = None
    for path in (outcomes or default_outcomes(), history):
        for r in _rows(path):
            if str(r.get("take_id") or "") != take:
                continue
            if r.get("private") or r.get("outcome") == "private_not_inserted":
                return None
            if path == history:
                found = r.get("clean") or r.get("raw") or found
    try:
        t = (d / "recovered.txt").read_text(encoding="utf-8")
        if t.strip():
            return t
    except OSError:
        pass
    return None if kept_only else found


# ── report ────────────────────────────────────────────────────────────────────────


def collect(history: Path, outcomes: Path, since: float) -> list[dict]:
    """One row per take: {take_id, outcome (bucket), ts, app_class, app_family}. The history row
    wins (it is written after delivery), then the newest receipt in the ledger, then a scan."""
    by_take: dict[str, dict] = {}
    anon: list[dict] = []

    def put(key, row, rank):
        row["_rank"] = rank
        if not key:
            anon.append(row)
            return
        cur = by_take.get(key)
        if cur is None or (rank, row.get("_at") or 0) >= (cur["_rank"], cur.get("_at") or 0):
            by_take[key] = row

    for r in _rows(history):
        kind = CANON.get(str(r.get("outcome") or ""), "")
        t = _epoch(r.get("ts"))
        if not kind or t is None:
            continue   # older rows carry no outcome: not counted, not guessed
        cls = str(r.get("app_class") or "")
        put(str(r.get("take_id") or ""), {
            "outcome": kind, "t": t, "app_class": cls,
            "app_family": str(r.get("app_family") or "") or (_family(cls, str(r.get("mode") or "")) if cls else FAMILY_FALLBACK),
            "_at": t * 1000,
        }, 3)
    for r in _rows(outcomes):
        kind = CANON.get(str(r.get("outcome") or ""), "")
        t = _epoch(r.get("ts"))
        if not kind or t is None:
            continue
        cls = str(r.get("app_class") or "")
        put(str(r.get("take_id") or ""), {
            "outcome": kind, "t": t, "app_class": cls,
            "app_family": _family(cls) if cls else FAMILY_FALLBACK,
            "_at": float(r.get("at_ms") or t * 1000),
        }, 2 if r.get("source") in ("outcome", "shuush") else 1)
    rows = list(by_take.values()) + anon
    return [r for r in rows if r["t"] >= since]


def summarise(rows: list[dict], days: float, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    totals = {b: 0 for b in BUCKETS}
    by_app: dict[str, dict] = defaultdict(lambda: {b: 0 for b in BUCKETS})
    by_family: dict[str, dict] = defaultdict(lambda: {b: 0 for b in BUCKETS})
    by_day: dict[str, dict] = defaultdict(lambda: {b: 0 for b in BUCKETS})
    for r in rows:
        k = r["outcome"]
        totals[k] += 1
        by_app[r["app_class"] or "(unknown app)"][k] += 1
        by_family[r["app_family"] or FAMILY_FALLBACK][k] += 1
        by_day[datetime.datetime.fromtimestamp(r["t"]).strftime("%Y-%m-%d")][k] += 1

    def fin(d: dict) -> dict:
        d = dict(d)
        att = sum(d[b] for b in ATTEMPTED)
        d["started"] = sum(d[b] for b in BUCKETS)
        d["attempted"] = att
        d["delivered_rate_pct"] = round(100.0 * d["delivered"] / att, 1) if att else None
        d["failure_rate_pct"] = round(100.0 * sum(d[b] for b in LOST) / att, 1) if att else None
        return d

    t = fin(totals)
    return {
        "days": days,
        "since": datetime.datetime.fromtimestamp(now - days * 86400).isoformat(timespec="seconds"),
        "totals": {k: v for k, v in t.items() if k in BUCKETS or k in ("attempted", "started")},
        "started": t["started"],
        "with_receipt": t["started"] - t["no_receipt"],
        "attempted": t["attempted"],
        "n": t["attempted"],
        "delivered_rate": round(t["delivered"] / t["attempted"], 4) if t["attempted"] else None,
        "delivered_rate_pct": t["delivered_rate_pct"],
        "failure_rate_pct": t["failure_rate_pct"],
        "by_app": {k: fin(v) for k, v in sorted(by_app.items(), key=lambda kv: -sum(kv[1].values()))},
        "by_family": {k: fin(v) for k, v in sorted(by_family.items(), key=lambda kv: -sum(kv[1].values()))},
        "by_day": {k: fin(v) for k, v in sorted(by_day.items())},
    }


def report(history: Path, outcomes: Path, days: float = 7.0, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    return summarise(collect(history, outcomes, now - days * 86400), days, now)


def _pct(v) -> str:
    return "–" if v is None else f"{v:g}%"


def format_report(rep: dict, history: Path, outcomes: Path) -> str:
    t = rep["totals"]
    L = [f"Shuush dictation reliability, last {rep['days']:g} day(s)  ({history}, {outcomes})", ""]
    if not rep["started"]:
        L.append("  No takes with a recorded outcome yet.")
        L.append("  (older history rows carry no outcome; `shuush toggle` starts recording them from now on)")
        return "\n".join(L)
    L.append(f"  takes started: {rep['started']}, with a receipt: {rep['with_receipt']}"
             + ("" if t["no_receipt"] else "  (every take accounted for)"))
    L.append(f"  takes that should have landed: {rep['attempted']}")
    L.append(f"    delivered            {t['delivered']:>5}   {_pct(rep['delivered_rate_pct'])}")
    L.append(f"    clipboard only       {t['clipboard_only']:>5}   (typing failed; the words are on the clipboard)")
    L.append(f"    recovered            {t['recovered']:>5}   (window changed; `shuush recover` brings them back)")
    L.append(f"    private, not typed   {t['private_not_inserted']:>5}   (window changed; nothing kept, by design)")
    L.append(f"    failed               {t['failed']:>5}")
    L.append(f"    silent microphone    {t['silent']:>5}   (the audio was all zeros)")
    L.append(f"    daemon died          {t['daemon_died']:>5}   (found at the next take's start)")
    L.append(f"    no receipt           {t['no_receipt']:>5}   (nothing says how it ended)")
    L.append(f"  cancelled              {t['cancelled']:>5}   (your choice; not counted)")
    L.append(f"  nothing heard          {t['empty']:>5}   (no speech; not counted)")
    L.append(f"  failure rate (failed, silent, daemon died, no receipt): {_pct(rep['failure_rate_pct'])}")

    def table(title: str, groups: dict) -> None:
        if not groups:
            return
        L.append("")
        L.append(f"  {title}")
        L.append(f"    {'':<22s} {'takes':>5s} {'delivered':>10s} {'recovered':>10s} {'failed':>7s} {'no rcpt':>8s}")
        for k, d in groups.items():
            L.append(f"    {k:<22.22s} {d['attempted']:>5d} {_pct(d['delivered_rate_pct']):>10s} {d['recovered']:>10d} {d['failed'] + d['silent'] + d['daemon_died']:>7d} {d['no_receipt']:>8d}")

    table("by app", rep["by_app"])
    table("by app family", rep["by_family"])
    table("by day", rep["by_day"])
    return "\n".join(L)


def doctor(history: Path | None = None, outcomes: Path | None = None, runtime: Path | None = None, now: float | None = None) -> dict:
    """The line for `shuush doctor`: ok, or warn when the last day's failure rate is above the threshold."""
    history = history or default_history()
    outcomes = outcomes or default_outcomes()
    try:
        record(runtime=runtime, outcomes=outcomes, history=history, now=now)
    except OSError:
        pass
    warn_pct = float(os.environ.get("SHUUSH_RELIABILITY_WARN_PCT", "10") or 10)
    min_n = int(os.environ.get("SHUUSH_RELIABILITY_MIN", "5") or 5)
    rep = report(history, outcomes, days=1.0, now=now)
    t = rep["totals"]
    n = rep["attempted"]
    if n == 0:
        return {"status": "ok", "label": "dictation reliability: no takes with a recorded outcome in the last 24 h", "hint": "", "report": rep}
    bad = sum(t[b] for b in LOST)
    rate = rep["failure_rate_pct"]
    bits = [f"{t['delivered']}/{n} delivered"]
    for key, name in (("recovered", "recovered"), ("clipboard_only", "clipboard only"), ("failed", "failed"),
                      ("silent", "silent mic"), ("daemon_died", "daemon died"), ("no_receipt", "no receipt")):
        if t[key]:
            bits.append(f"{t[key]} {name}")
    label = f"dictation reliability (24 h): {', '.join(bits)}"
    if n >= min_n and rate is not None and rate > warn_pct:
        return {"status": "warn", "label": f"{label}; {rate:g}% lost or unaccounted for (limit {warn_pct:g}%)",
                "hint": "shuush stats reliability --days 1 (what failed and where); shuush recover", "report": rep}
    return {"status": "ok", "label": label, "hint": "", "report": rep}


def format_journal(rows: list[dict]) -> str:
    if not rows:
        return "No takes in the journal yet."
    names = {"delivered": "typed", "clipboard_only": "on the clipboard", "recovered": "kept (window changed)",
             "failed": "failed", "private_not_inserted": "private, not typed", "silent": "silent microphone",
             "daemon_died": "daemon died", "no_receipt": "no receipt", "cancelled": "cancelled",
             "empty": "nothing heard", "running": "running"}
    L = []
    for i, r in enumerate(rows, 1):
        t = str(r.get("ts") or "")[11:16]
        back = {"kept": "  · shuush recover %d" % i, "history": "  · shuush recover %d" % i}.get(r.get("words_in", ""), "")
        L.append(f"  {i}. {t}  {(r.get('app_class') or '?')[:22]:<22s} {names.get(r['outcome'], r['outcome'])}{back}")
    return "\n".join(L)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="shuush-reliability")
    ap.add_argument("action", nargs="?", default="report",
                    choices=("report", "record", "doctor", "start", "receipt", "settle", "journal", "words", "kept"))
    ap.add_argument("take", nargs="?", default="")
    ap.add_argument("kind", nargs="?", default="")
    ap.add_argument("--days", type=float, default=7.0)
    ap.add_argument("--last", type=int, default=5)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--history", default="")
    ap.add_argument("--outcomes", default="")
    ap.add_argument("--runtime", default="")
    a = ap.parse_args(argv)
    history = Path(a.history) if a.history else default_history()
    outcomes = Path(a.outcomes) if a.outcomes else default_outcomes()
    runtime = Path(a.runtime) if a.runtime else None
    if a.action == "start":
        return start(a.take, runtime=runtime, outcomes=outcomes)
    if a.action == "receipt":
        return receipt(a.take, a.kind, runtime=runtime, outcomes=outcomes)
    if a.action == "settle":
        settle(a.take, runtime=runtime, outcomes=outcomes)
        return 0
    if a.action == "journal":
        rows = journal(outcomes, history, runtime, a.last)
        print(json.dumps(rows, indent=2) if a.json else format_journal(rows))
        return 0
    if a.action in ("words", "kept"):
        pick = a.take
        if not pick.isdigit() or len(pick) > 24 or int(pick) == 0:
            return 1
        if a.action == "words" and len(pick) < 6:
            rows = journal(outcomes, history, runtime, max(a.last, int(pick)))
            if int(pick) > len(rows):
                return 1
            pick = rows[int(pick) - 1]["take_id"]
        w = words_of(pick, history, runtime, outcomes, kept_only=a.action == "kept")
        if not w:
            return 1
        sys.stdout.write(w)
        return 0
    if a.action == "record":
        record(runtime=runtime, outcomes=outcomes, history=history)
        return 0
    if a.action == "doctor":
        print(json.dumps(doctor(history, outcomes, runtime)))
        return 0
    try:
        record(runtime=runtime, outcomes=outcomes, history=history)   # the last take is not in the ledger yet
    except OSError:
        pass
    rep = report(history, outcomes, a.days)
    if a.json:
        print(json.dumps({"history": str(history), "outcomes": str(outcomes), **rep}, indent=2))
    else:
        print(format_report(rep, history, outcomes))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
