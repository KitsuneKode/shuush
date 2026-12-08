"""Meetings over `voxtype meeting` (list, export, label, summarize). Stock
voxtype has no `meeting`: `available()` says so and the page shows that."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess


def voxtype_bin() -> str | None:
    env = os.environ.get("SHUUSH_VOXTYPE_BIN")
    if env:
        return env if os.access(env, os.X_OK) else None
    return shutil.which("voxtype")


def _run(args: list[str], timeout: float = 10.0) -> tuple[int, str, str]:
    exe = voxtype_bin()
    if not exe:
        return 127, "", "voxtype is not installed"
    try:
        p = subprocess.run([exe, "meeting", *args], capture_output=True, text=True, timeout=timeout,
                           stdin=subprocess.DEVNULL)
        return p.returncode, p.stdout, p.stderr
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, "", str(exc)


def available() -> bool:
    code, out, err = _run(["--help"], timeout=5.0)
    return code == 0 and "list" in (out + err).lower()


def parse_list(text: str) -> list[dict]:
    """`voxtype meeting list` output: a title line, then indented ID, Date, Duration, Status."""
    out: list[dict] = []
    cur: dict | None = None
    for line in text.splitlines():
        if not line.strip() or set(line.strip()) == {"="} or line.strip() == "Recent Meetings":
            continue
        m = re.match(r"^\s+(ID|Date|Duration|Status):\s*(.*)$", line)
        if m and cur is not None:
            cur[m.group(1).lower()] = m.group(2).strip()
            continue
        if not line.startswith(" "):
            cur = {"title": line.strip(), "id": "", "date": "", "duration": "", "status": ""}
            out.append(cur)
    return [m for m in out if m["id"]]


def list_meetings(limit: int = 50) -> list[dict]:
    code, out, _ = _run(["list", "--limit", str(limit)])
    return parse_list(out) if code == 0 else []


def transcript(meeting_id: str) -> dict:
    """The meeting as JSON export (segments with speakers and times), or {}."""
    code, out, _ = _run(["export", meeting_id, "--format", "json", "--speakers", "--timestamps", "--metadata"],
                        timeout=20.0)
    if code != 0:
        return {}
    try:
        doc = json.loads(out)
    except ValueError:
        return {}
    return doc if isinstance(doc, dict) else {}


def export(meeting_id: str, fmt: str, dest: str) -> tuple[bool, str]:
    if fmt not in ("text", "markdown", "json"):
        return False, "Unknown format"
    code, out, err = _run(["export", meeting_id, "--format", fmt, "--speakers", "--timestamps",
                           "--metadata", "--output", dest], timeout=30.0)
    return code == 0, (out or err).strip()


def label_speaker(meeting_id: str, speaker: str, name: str) -> tuple[bool, str]:
    if not speaker.strip() or not name.strip():
        return False, "Give a speaker and a name"
    code, out, err = _run(["label", meeting_id, speaker.strip(), name.strip()])
    return code == 0, (out or err).strip()


def summarize(meeting_id: str) -> tuple[bool, str]:
    """Key points, action items and decisions. May call a model: only on an explicit click."""
    code, out, err = _run(["summarize", meeting_id, "--format", "markdown"], timeout=180.0)
    return code == 0, (out if code == 0 else err).strip()


def action_items(summary_md: str) -> list[str]:
    """The bullet lines under an "Action items" heading of a summary."""
    items, inside = [], False
    for line in summary_md.splitlines():
        if re.match(r"^\s*#+\s*action items", line, re.I) or re.match(r"^\s*\*\*action items", line, re.I):
            inside = True
            continue
        if inside and re.match(r"^\s*#+\s", line):
            break
        m = re.match(r"^\s*(?:[-*•]|\d+[.)]|- \[[ x]\])\s+(.*)$", line)
        if inside and m:
            items.append(m.group(1).strip())
    return items


def _echo_ids(doc: dict) -> set[int]:
    """Positions of the microphone segments that only repeat the call (shuush_echo_gate)."""
    import shuush_echo_gate as eg
    return eg.positions(eg.from_export(doc))


def segments(doc: dict, drop_echo: bool = True) -> list[dict]:
    """[{speaker, start_ms, end_ms, source, text}] from the fork's JSON export,
    without the microphone's echoes of the call unless `drop_echo` is False."""
    import shuush_echo_gate as eg
    tr = doc.get("transcript") if isinstance(doc.get("transcript"), dict) else {}
    raw = [s for s in tr.get("segments") or [] if isinstance(s, dict)]
    segs = eg.from_export(doc)
    skip = eg.positions(segs) if drop_echo else set()
    return [{"speaker": str(r.get("speaker") or r.get("source") or ""), "start_ms": s.start_ms,
             "end_ms": s.end_ms, "source": str(r.get("source") or ""), "text": str(r.get("text") or "")}
            for i, (r, s) in enumerate(zip(raw, segs)) if i not in skip]


def echo_count(doc: dict) -> int:
    return len(_echo_ids(doc))


def speakers(doc: dict) -> list[str]:
    tr = doc.get("transcript") if isinstance(doc.get("transcript"), dict) else {}
    return [s for s in tr.get("speakers") or [] if isinstance(s, str)]


def stored_action_items(doc: dict) -> list[str]:
    summ = doc.get("summary") if isinstance(doc.get("summary"), dict) else {}
    out = []
    for a in summ.get("actionItems") or []:
        if isinstance(a, dict) and a.get("description"):
            who = f" ({a['assignee']})" if a.get("assignee") else ""
            out.append(str(a["description"]) + who)
    return out


def clock(ms: int) -> str:
    s = max(0, int(ms)) // 1000
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"
