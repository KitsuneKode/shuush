#!/usr/bin/env python3
"""A meeting's echo: the call's own audio heard again by the microphone.

voxtype's meeting mode transcribes two sources: the call (loopback) and you
(the microphone). On speakers, or a headset that leaks, the microphone hears
the call too, and its transcript says the remote words a second time, under
your name. This finds those microphone segments and leaves everything else.

A microphone segment is an echo of a call segment when

  - they happen at the same time: the mic segment starts no earlier than
    `window_ms` before the call segment and no later than `window_ms` after
    it ends (the two sources are chunked and timed apart, so their clocks
    drift by up to a chunk's alignment);
  - and its words are the call's: of 5 words or more, at least `threshold`
    of them found in the call segment, a word matching a near spelling of
    itself (the recogniser hears an echo a little differently); of 3 or 4
    words, every one of them; of 1 or 2 ("yes", "okay"), only the exact
    same words, overlapping in time within `short_ms`, never a reply.

Only microphone segments are ever dropped: the call's stream is the clean
copy. A segment of yours that adds words of its own to the echo stays.

    shuush_echo_gate.py < export.json      the meeting's JSON export, echoes out
"""
from __future__ import annotations

import difflib
import json
import re
import sys
from collections import deque
from dataclasses import dataclass, field

WINDOW_MS = 1500
SHORT_MS = 400
THRESHOLD = 0.7
NEAR = 0.8

LOCAL = "microphone"
REMOTE = "loopback"

_WORD = re.compile(r"[^\W_]+(?:['’][^\W_]+)*")


@dataclass(frozen=True)
class Segment:
    start_ms: int
    end_ms: int
    text: str
    source: str = ""
    id: int = 0
    words: tuple[str, ...] = field(default=(), compare=False)

    @staticmethod
    def of(start_ms: int, end_ms: int, text: str, source: str = "", id: int = 0) -> "Segment":
        s = max(0, int(start_ms))
        return Segment(s, max(s, int(end_ms)), str(text or ""), str(source or "").lower(), int(id), words(text))


def words(text: str) -> tuple[str, ...]:
    return tuple(w.lower().replace("’", "").replace("'", "") for w in _WORD.findall(text or ""))


def near(a: str, b: str) -> bool:
    if a == b:
        return True
    if min(len(a), len(b)) < 4:
        return False
    if a.rstrip("s") == b.rstrip("s"):
        return True
    return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio() >= NEAR


def matched(local: tuple[str, ...], remote: tuple[str, ...]) -> int:
    """How many of `local`'s words the remote words cover, each used once."""
    left = list(remote)
    n = 0
    for w in local:
        for i, r in enumerate(left):
            if near(w, r):
                del left[i]
                n += 1
                break
    return n


def overlap(local: Segment, remote: Segment, slack_ms: int) -> bool:
    return local.start_ms <= remote.end_ms + slack_ms and local.end_ms >= remote.start_ms - slack_ms


def echoes(local: Segment, remote: Segment, window_ms: int = WINDOW_MS, threshold: float = THRESHOLD,
           short_ms: int = SHORT_MS) -> bool:
    """Is `local` (heard by the mic) the call's `remote` heard again?"""
    lw, rw = local.words, remote.words
    if not lw or not rw:
        return False
    if len(lw) <= 2:
        return lw == rw and overlap(local, remote, short_ms)
    if not overlap(local, remote, window_ms):
        return False
    hit = matched(lw, rw)
    if len(lw) <= 4:
        return hit == len(lw)
    return hit / len(lw) >= threshold


class EchoGate:
    """The gate over a live meeting: call segments go in with `remote`, each
    microphone segment is asked with `local`. A call segment is forgotten
    once a later segment starts more than `window_ms` after it ended."""

    def __init__(self, window_ms: int = WINDOW_MS, threshold: float = THRESHOLD, short_ms: int = SHORT_MS):
        self.window_ms, self.threshold, self.short_ms = window_ms, threshold, short_ms
        self.recent: deque[Segment] = deque()

    def _expire(self, now_ms: int) -> None:
        reach = max(self.window_ms, self.short_ms)
        self.recent = deque(r for r in self.recent if r.end_ms + reach >= now_ms)

    def remote(self, seg: Segment) -> None:
        self._expire(seg.start_ms)
        self.recent.append(seg)

    def local(self, seg: Segment) -> bool:
        """True when `seg` is an echo, to be dropped."""
        self._expire(seg.start_ms)
        return any(echoes(seg, r, self.window_ms, self.threshold, self.short_ms) for r in self.recent)


def positions(segments: list[Segment], window_ms: int = WINDOW_MS, threshold: float = THRESHOLD,
              short_ms: int = SHORT_MS) -> set[int]:
    """Where the echoes are in a whole meeting. Whichever of the two sources
    was written first, each mic segment is held against every call segment
    near it in time."""
    remotes = sorted((s for s in segments if s.source == REMOTE), key=lambda s: s.start_ms)
    reach = max(window_ms, short_ms)
    return {i for i, s in enumerate(segments) if s.source == LOCAL and any(
        echoes(s, r, window_ms, threshold, short_ms) for r in remotes
        if r.start_ms - reach <= s.end_ms and r.end_ms + reach >= s.start_ms)}


def split(segments: list[Segment], window_ms: int = WINDOW_MS, threshold: float = THRESHOLD,
          short_ms: int = SHORT_MS) -> tuple[list[Segment], list[Segment]]:
    """(kept, echoes) of a whole meeting, in the order given."""
    gone = positions(segments, window_ms, threshold, short_ms)
    return ([s for i, s in enumerate(segments) if i not in gone],
            [s for i, s in enumerate(segments) if i in gone])


def _int(v, default: int = 0) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def from_export(doc: dict) -> list[Segment]:
    """The segments of voxtype's meeting JSON export (`startMs`, `endMs`, `source`),
    one for each object in its list."""
    tr = doc.get("transcript") if isinstance(doc, dict) and isinstance(doc.get("transcript"), dict) else {}
    out = []
    for s in tr.get("segments") or []:
        if not isinstance(s, dict):
            continue
        start = _int(s.get("startMs"))
        out.append(Segment.of(start, _int(s.get("endMs"), start), str(s.get("text") or ""),
                              str(s.get("source") or ""), _int(s.get("id"))))
    return out


def main() -> int:
    try:
        doc = json.load(sys.stdin)
    except ValueError:
        print("shuush_echo_gate: not a meeting export", file=sys.stderr)
        return 2
    kept, dropped = split(from_export(doc))
    for s in kept:
        print(f"{s.start_ms}\t{s.source}\t{s.text}")
    print(f"{len(dropped)} echoes dropped", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
