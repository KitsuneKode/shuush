#!/usr/bin/env python3
"""Speed paths for the cleanup.

1. Skip a take that is already clean (`already_clean`, used by the gate's
   `prepare`): short, every sentence capitalised and punctuated by the
   recognizer, every word an ordinary conversational word, no filler, glue
   word, stutter, correction, spoken formatting, number, name or known
   mishearing. A misheard word that is itself an ordinary word ("erase a
   PR") is the risk; the word list leaves out the words such mishearings
   land on in practice, and the length cap keeps the rest rare.

2. Speculative cleanup while the speaker is still talking (PP_SPECULATIVE=1,
   off by default). `speculate` follows the live words of one take and, as
   finished sentences pile up, runs them through voxtype-postprocess.sh in
   worker mode (the same prompt, context, gate and privacy checks as the
   take itself), one segment at a time, each with the text cleaned so far as
   the <draft> before it. At stop, `stitch` lines the final transcript up
   with those segments: segments whose words the final pass did not change
   are reused, and only the rest (the tail) goes to the model, with the
   reused text as its <draft>. All reused: no model call at stop.

   Never for a private take, command mode, a take that turns private, or a
   take with spoken layout (lists, tables, new lines): those need the whole
   take at once. A tail that starts with a self-correction ("no wait",
   "actually") takes the segment before it back, so the correction can
   reach what it corrects.

    shuush_speed.py classify            stdin text -> exit 0 when already clean
    shuush_speed.py spawn TAKE DIR      start `speculate` for a take (toggle)
    shuush_speed.py speculate TAKE DIR  follow one take's live words
    shuush_speed.py stitch DIR MODE CLS PPX_RAW=final transcript -> JSON plan
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

LIBEXEC = Path(__file__).resolve().parent

# Ordinary words only. No nouns that name things in code or on screen, no
# words seen as mishearings ("erase", "film", "bounce", "heater", "deluded",
# "race", "great" for "grate"...), no spoken punctuation ("period", "comma").
_PLAIN = frozenset("""
a about after again all also am an any anything are as ask asked at away
back be because been before being better both but by
can can't come coming could couldn't
did didn't do does doesn't doing don't done down
audible currently each else enough even ever everyone every everything
feel fine for from
get gets getting give go goes going gone good got
had hadn't has hasn't have haven't having he he's hello her here hey hi him his honest how
i i'd i'll i'm i've if in into is isn't it it's its
just keep kind know
last later let let's little long look looking looks lot lots
made make makes making many maybe me mean might more most much must my
need needs never new next no not nothing now
of off ok on once one only or other our out over own
please probably put
quite
rather ready really right
said same saw say says see seem seems she she's should shouldn't show so
some something soon still sure
take tell than thank thanks that that's the their them then there there's
these they they're thing things think this those through time to today
together tomorrow too told tried try trying
up us use used
very
want wanted wants was wasn't way we we'll we're we've well went were weren't
what what's when where which while who why will with without won't work
working works would wouldn't
yes yet you you'd you'll you're you've your
""".split())

# Words a cleanup drops or rewrites on their own.
_LOOSE = frozenset("""
um umm uh uhh er erm ah hmm mm like okay ok yeah alright basically actually
literally so and also anyway wait sorry mean scratch rather
""".split()) - {"so", "and", "also", "mean", "rather", "ok"}
# Sentence starters the prompt drops as glue ("And", "So", "Okay").
_GLUE_START = frozenset("and so okay ok also but like then".split())
_QUESTION = frozenset("""
am are can could did do does how is should was were what when where which who
whom whose why will would isn't aren't can't couldn't didn't doesn't don't
shouldn't wasn't weren't won't wouldn't
""".split())
# Cues the model acts on: self-correction, enumeration, spoken layout.
_CUES = re.compile(
    r"\b(no wait|wait no|i mean|or rather|scratch that|let me rephrase|"
    r"number (one|two|three)|first(ly)?|second(ly)?|bullet|new (line|paragraph)|"
    r"point (one|two)|table|colon|dash|quote)\b",
    re.I,
)
# Said twice on purpose ("Hello? Hello?"); a model keeps these.
_INTERJECTION = frozenset("hello hi hey yes no".split())
_SENTENCE = re.compile(r"[^.?!]+[.?!]")
_WORD = re.compile(r"[A-Za-z]+(?:'[a-z]+)?")
_ALLOWED_CHARS = re.compile(r"[A-Za-z' ,.?!’]+")
MAX_WORDS = 12


def already_clean(text: str, hints: str = "", title_pair: str = "", mode: str = "default") -> bool:
    """True when a cleanup model has nothing to change in `text`."""
    text = (text or "").strip().replace("’", "'")
    if mode == "command" or hints or title_pair or not text:
        return False
    if not _ALLOWED_CHARS.fullmatch(text) or text[-1] not in ".?!":
        return False
    if _CUES.search(text) or ",," in text or " ," in text:
        return False
    sentences = [s.strip() for s in _SENTENCE.findall(text)]
    if "".join(sentences).replace(" ", "") != text.replace(" ", ""):
        return False
    total = 0
    for sentence in sentences:
        prev = ""
        words = _WORD.findall(sentence)
        if len(words) < 2 and not (words and words[0].lower() in _INTERJECTION):
            return False
        lowered = [w.lower() for w in words]
        if any(lowered[i:i + 2] == lowered[i + 2:i + 4] for i in range(len(lowered) - 3)):
            return False   # "let me let me": a stutter the model drops
        first = words[0]
        if not first[0].isupper() or first.lower() in _GLUE_START:
            return False
        for i, w in enumerate(words):
            key = w.lower()
            if i and w != key and w != "I" and not w.startswith("I'"):
                return False
            if key not in _PLAIN or key in _LOOSE:
                return False
            if key == prev and key not in _INTERJECTION:
                return False
            prev = key
        asks = first.lower() in _QUESTION
        if asks != sentence.endswith("?") and not (first.lower() in _INTERJECTION and len(words) <= 3):
            return False
        total += len(words)
    return 0 < total <= MAX_WORDS


def skip_clean(text: str, hints: str = "", title_pair: str = "", mode: str = "default") -> bool:
    """`already_clean`, unless PP_SKIP_CLEAN=0."""
    return setting("PP_SKIP_CLEAN", "1") != "0" and already_clean(text, hints, title_pair, mode)


# ── Settings ───────────────────────────────────────────────────────────────


def conf_dir() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "voxtype"


def runtime_dir() -> Path:
    return Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}") / "voxtype"


def setting(name: str, default: str = "") -> str:
    """The environment first, then postprocess.env (its last assignment)."""
    if name in os.environ:
        return os.environ[name]
    value = default
    try:
        lines = (conf_dir() / "postprocess.env").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return value
    pat = re.compile(rf"^{re.escape(name)}=\"?([^\"#]*?)\"?\s*(?:#.*)?$")
    for line in lines:
        m = pat.match(line.strip())
        if m:
            value = m.group(1).strip()
    return value


def setting_int(name: str, default: int) -> int:
    try:
        return int(setting(name, str(default)))
    except ValueError:
        return default


def mono_ms() -> int:
    return time.clock_gettime_ns(time.CLOCK_MONOTONIC) // 1_000_000


# ── Sentences ──────────────────────────────────────────────────────────────

_BOUNDARY = re.compile(r"(?<=[.!?…])[\"')\]]*\s+")
_KEY = re.compile(r"[a-z0-9]+(?:'[a-z]+)?")
# A sentence that takes back what came before it.
CORRECTION_START = re.compile(
    r"^\W*(no,? wait|wait,? no|wait|no,? no|actually|i mean|sorry|scratch that|"
    r"or rather|rather|let me rephrase|correction|not that)\b",
    re.I,
)
# Spoken layout: the whole take decides lists, tables and line breaks.
LAYOUT_CUE = re.compile(
    r"\b(number (one|two|three|four|five|1|2|3)|bullet( point)?s?|new (line|paragraph)|"
    r"next (line|paragraph)|table|point (one|two|1|2)|first(ly)?,? second(ly)?|"
    r"heading|colon)\b",
    re.I,
)
# A sentence that moves on to a new request: a paragraph may start there.
TOPIC_START = re.compile(
    r"^\W*(also|one more( thing)?|another( thing)?|next|second(ly)?|third(ly)?|finally|lastly|"
    r"separately|apart from that|besides that|other than that|on another note|now)\b",
    re.I,
)
_LIST_LINE = re.compile(r"^\s*(\d+[.)]|[-*•])\s+")


def sentences(text: str) -> list[str]:
    return [s for s in (p.strip() for p in _BOUNDARY.split((text or "").strip())) if s]


def keys(text: str) -> list[str]:
    return _KEY.findall((text or "").lower().replace("’", "'"))


def ends_sentence(text: str) -> bool:
    return bool(re.search(r"[.!?…][\"')\]]*\s*$", text or ""))


def join_clean(parts: list[str]) -> str:
    """Join cleaned segments the way one cleanup would have laid them out."""
    out = ""
    words = 0
    for part in parts:
        part = (part or "").strip()
        if not part:
            continue
        if out:
            if out.endswith(":") or _LIST_LINE.match(part) or _LIST_LINE.match(out.rsplit("\n", 1)[-1]):
                sep = "\n"
            elif words > 80 and TOPIC_START.match(part):
                sep = "\n\n"
            else:
                sep = " "
            out += sep
        out += part
        words += len(part.split())
    return out


# ── The speculation record (<take>/spec/state.json) ─────────────────────────
# {"segments": [{"raw", "keys", "clean", "status": pending|done|failed|stale,
#                "t0", "t1"}], "stopped": ""}


def spec_dir(take_dir: Path) -> Path:
    return Path(take_dir) / "spec"


def load_state(take_dir: Path) -> dict:
    try:
        state = json.loads((spec_dir(take_dir) / "state.json").read_text(encoding="utf-8"))
        if isinstance(state, dict) and isinstance(state.get("segments"), list):
            return state
    except (OSError, ValueError):
        pass
    return {"segments": [], "stopped": ""}


def save_state(take_dir: Path, state: dict) -> None:
    d = spec_dir(take_dir)
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = d / f".state.{os.getpid()}"
    tmp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, d / "state.json")


def wipe(take_dir: Path) -> None:
    import shutil

    shutil.rmtree(spec_dir(take_dir), ignore_errors=True)


def is_private(take_dir: Path, rt: Path | None = None) -> bool:
    rt = rt or runtime_dir()
    return (Path(take_dir) / "pp_private").exists() or (rt / "sensitive_field").exists()


# ── Stitching at stop ───────────────────────────────────────────────────────


def live_segments(segments: list[dict]) -> list[dict]:
    """The segments that still stand (a revised one is stale, a failed one
    never answered), in the order they cover the take."""
    return [s for s in segments if s.get("status") in ("pending", "done")]


def plan(final_raw: str, segments: list[dict]) -> dict:
    """Which cleaned segments the final transcript can reuse, and the rest.

    A segment is reused when its words are exactly the final transcript's
    next words (case and punctuation aside) and it ends where a sentence of
    the final transcript ends. Reuse stops at the first segment that does not
    line up: everything from there on is the tail.
    """
    tokens = [(m.group(0), m.start()) for m in _KEY.finditer((final_raw or "").lower().replace("’", "'"))]
    words = [w for w, _ in tokens]
    starts = {0, len(words)}
    offset = 0
    for sent in sentences(final_raw):
        offset += len(keys(sent))
        starts.add(offset)
    pos = 0
    reused: list[dict] = []
    for seg in live_segments(segments):
        k = list(seg.get("keys") or [])
        if seg.get("status") != "done" or not k or not (seg.get("clean") or "").strip():
            break
        if words[pos:pos + len(k)] != k or (pos + len(k)) not in starts:
            break
        reused.append(seg)
        pos += len(k)

    def char_at(i: int) -> int:
        return tokens[i][1] if i < len(tokens) else len(final_raw)

    # A tail that opens with a correction must see what it corrects.
    while reused and pos < len(words) and CORRECTION_START.match(final_raw[char_at(pos):]):
        pos -= len(reused.pop()["keys"])
    tail = final_raw[char_at(pos):].strip() if pos < len(words) else ""
    if pos < len(words) and pos:
        # Start the tail at its sentence's first character (an opening quote).
        cut = char_at(pos)
        while cut > 0 and final_raw[cut - 1] not in " \n\t":
            cut -= 1
        tail = final_raw[cut:].strip()
    return {
        "prefix": join_clean([s["clean"] for s in reused]),
        "tail": tail,
        "reused": len(reused),
        "reused_words": pos,
        "total_words": len(words),
    }


def wait_for_pending(take_dir: Path, final_raw: str, wait_ms: int) -> dict:
    """Read the record; when the next segment the transcript needs is still
    with the model, wait for it (up to wait_ms) rather than ask again."""
    deadline = mono_ms() + max(0, wait_ms)
    while True:
        state = load_state(take_dir)
        segs = live_segments(state.get("segments") or [])
        p = plan(final_raw, segs)
        nxt = segs[p["reused"]] if p["reused"] < len(segs) else None
        if not nxt or nxt.get("status") != "pending" or mono_ms() >= deadline or state.get("stopped") == "private":
            return p
        words = keys(final_raw)[p["reused_words"]:]
        if words[:len(nxt.get("keys") or [])] != nxt.get("keys"):
            return p
        time.sleep(0.02)


def stitch(take_dir: Path, final_raw: str, mode: str = "default", cls: str = "") -> dict | None:
    """The plan for the take at stop, or None when nothing is reused."""
    take_dir = Path(take_dir)
    if mode == "command" or is_private(take_dir) or not (spec_dir(take_dir) / "state.json").is_file():
        return None
    state = load_state(take_dir)
    if state.get("stopped") in ("private", "layout"):
        return None
    p = wait_for_pending(take_dir, final_raw, setting_int("PP_SPEC_WAIT_MS", 700))
    if not p["reused"] or is_private(take_dir):
        return None
    sys.path.insert(0, str(LIBEXEC))
    import voxtype_pp_gate as gate  # noqa: E402

    tail = gate.strip_hallucinations(p["tail"]) if p["tail"] else ""
    if tail.strip() and gate.snippet(tail) is not None:
        return None   # a snippet trigger is a whole take, never a tail
    hard = gate.hard_apply(tail, mode=mode, cls=cls) if tail.strip() else ""
    ctx = p["prefix"][-800:]
    return {
        "prefix": p["prefix"],
        "context": gate.neutralize_tags(ctx),
        "tail": hard,
        "tail_framed": gate.neutralize_tags(hard),
        "all": not hard.strip(),
        "reused": p["reused"],
        "reused_words": p["reused_words"],
        "total_words": p["total_words"],
    }


# ── Following a take's live words ───────────────────────────────────────────

CONTEXT_FILES = ("target_window", "target_profile", "take_screen_ctx.json",
                 "take_selection", "take_clip", "take_clip_start")


class Speculator:
    """One take's speculative cleanup: one segment with the model at a time."""

    def __init__(self, take: str, take_dir: Path, rt: Path, *, run_segment=None, clock=mono_ms) -> None:
        self.take = take
        self.dir = Path(take_dir)
        self.rt = rt
        self.clock = clock
        self.run_segment = run_segment or self._run_script
        self.state = {"segments": [], "stopped": ""}
        self.seen: dict[str, int] = {}
        self.last_text = ""
        self.changed = clock()
        self.min_words = setting_int("PP_SPEC_MIN_WORDS", 20)
        self.max_words = setting_int("PP_SPEC_MAX_WORDS", 80)
        self.max_calls = setting_int("PP_SPEC_MAX_CALLS", 6)
        self.stable_ms = setting_int("PP_SPEC_STABLE_MS", 350)
        self.pause_ms = setting_int("PP_SPEC_PAUSE_MS", 600)
        self.calls = 0
        self.proc = None

    # The record is shared with `stitch` (another process) through the file.
    def save(self) -> None:
        save_state(self.dir, self.state)

    def stop(self, why: str) -> None:
        self.state["stopped"] = why
        if why == "private":
            self.state["segments"] = []
            wipe(self.dir)
            return
        self.save()

    def committed(self) -> list[dict]:
        return [s for s in self.state["segments"] if s["status"] in ("pending", "done")]

    def observe(self, text: str, recording: bool) -> dict | None:
        """Feed the live words; returns a segment to clean now, or None."""
        now = self.clock()
        if text != self.last_text:
            self.last_text = text
            self.changed = now
        sents = sentences(text)
        for s in sents:
            self.seen.setdefault(s, now)
        if self.state["stopped"]:
            return None
        live = keys(text)
        # Revisions: a committed segment whose words changed is stale.
        pos = 0
        standing = self.committed()
        for n, seg in enumerate(standing):
            if live[pos:pos + len(seg["keys"])] != seg["keys"]:
                for later in standing[n:]:
                    later["status"] = "stale"
                self.save()
                break
            pos += len(seg["keys"])
        if any(s["status"] == "pending" for s in self.state["segments"]) or self.calls >= self.max_calls:
            return None
        if LAYOUT_CUE.search(text):
            self.stop("layout")
            return None
        paused = not recording or now - self.changed >= self.pause_ms
        finished = sents if ends_sentence(text) and paused else sents[:-1]
        # Skip the sentences the committed segments cover.
        i, covered = 0, 0
        while i < len(finished) and covered < pos:
            covered += len(keys(finished[i]))
            i += 1
        if covered != pos:
            return None   # the sentences were split differently: wait
        group: list[str] = []
        count = 0
        for j in range(i, len(finished)):
            sent = finished[j]
            if now - self.seen.get(sent, now) < self.stable_ms and not paused:
                break
            n = len(keys(sent))
            if group and (count + n > self.max_words or (count >= 8 and TOPIC_START.match(sent))):
                break
            group.append(sent)
            count += n
        # A correction reaches back: never end a segment right before one.
        while group:
            j = i + len(group)
            nxt = finished[j] if j < len(finished) else (sents[j] if j < len(sents) else "")
            if nxt and CORRECTION_START.match(nxt):
                group.pop()
                continue
            break
        count = sum(len(keys(s)) for s in group)
        if not group or (count < self.min_words and not paused):
            return None
        raw = " ".join(group)
        seg = {"raw": raw, "keys": keys(raw), "clean": "", "status": "pending", "t0": now, "t1": 0}
        self.state["segments"].append(seg)
        self.calls += 1
        self.save()
        return seg

    def context(self) -> str:
        done = []
        for seg in self.state["segments"]:
            if seg["status"] != "done":
                break
            done.append(seg["clean"])
        sys.path.insert(0, str(LIBEXEC))
        import voxtype_pp_gate as gate  # noqa: E402
        return gate.neutralize_tags(join_clean(done)[-800:])

    def finish(self, seg: dict, clean: str, via: str) -> None:
        seg["t1"] = self.clock()
        if via == "private":
            self.stop("private")
            return
        if seg["status"] == "stale":
            self.save()
            return
        if via in ("groq", "groq2", "cerebras", "openrouter", "opencode", "local", "short") and clean.strip():
            seg["status"] = "done"
            seg["clean"] = clean.strip()
        else:
            # No model answer (or a snippet): the take is left to the stop.
            seg["status"] = "failed"
            self.state["stopped"] = "failed"
        self.save()

    # ── the real segment run ──
    def _ctx_dir(self) -> Path:
        d = spec_dir(self.dir) / "ctx"
        d.mkdir(mode=0o700, parents=True, exist_ok=True)
        import shutil

        for name in CONTEXT_FILES:
            src = self.dir / name
            if src.is_file():
                shutil.copy2(src, d / name)
        return d

    def _previous(self) -> str:
        """The previous dictation, as voxtype hands it over (under 60 s)."""
        try:
            stamp, _, text = (self.rt / "pp_final").read_text(encoding="utf-8").partition("\n")
            if time.time() * 1000 - int(stamp) < 60_000:
                return text
        except (OSError, ValueError):
            pass
        return ""

    def _run_script(self, seg: dict, draft: str) -> tuple[str, str]:
        import subprocess

        ctx = self._ctx_dir()
        meta = ctx / "meta.json"
        meta.unlink(missing_ok=True)
        profile = (self.dir / "target_profile").read_text().strip() if (self.dir / "target_profile").is_file() else ""
        arg = {"terminal": "terminal", "agent": "terminal", "chat": "chat"}.get(profile, "")
        env = dict(os.environ)
        for k in ("VOXTYPE_TAKE_ID", "PP_NO_HISTORY", "PP_FORCE_BAD_ID", "PP_TIMING_DIR"):
            env.pop(k, None)
        env.update(PP_WORKER_CLEANUP="1", PP_TAKE_DIR_OVERRIDE=str(ctx), PP_TAKE_ID_OVERRIDE="spec",
                   PP_SPEC_ROLE="segment", PP_SPEC_DRAFT=draft, PP_META_OUT=str(meta),
                   VOXTYPE_STREAM_OUTPUT="0", PP_ALLOW_STREAM_WITH_TAKE="0",
                   VOXTYPE_CONTEXT=self._previous(), PP_DELIVERY="daemon")
        cmd = [str(LIBEXEC / "voxtype-postprocess.sh")] + ([arg] if arg else [])
        try:
            r = subprocess.run(cmd, input=seg["raw"], capture_output=True, text=True, env=env,
                               timeout=setting_int("PP_SPEC_BUDGET_MS", 4000) / 1000 + 2)
        except (OSError, subprocess.TimeoutExpired):
            return "", "passthrough"
        try:
            via = json.loads(meta.read_text(encoding="utf-8")).get("via", "")
        except (OSError, ValueError):
            via = "passthrough"
        return r.stdout, via

    def step(self, text: str, recording: bool) -> None:
        if is_private(self.dir, self.rt):
            self.stop("private")
            return
        seg = self.observe(text, recording)
        if seg is None:
            return
        clean, via = self.run_segment(seg, self.context())
        if is_private(self.dir, self.rt):
            self.stop("private")
            return
        self.finish(seg, clean, via)


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def speculate(take: str, take_dir: Path, rt: Path | None = None, poll_s: float = 0.1) -> int:
    rt = rt or runtime_dir()
    take_dir = Path(take_dir)
    if not take_dir.is_dir() or is_private(take_dir, rt) or _read(take_dir / "target_profile") == "command":
        return 0
    spec = Speculator(take, take_dir, rt)
    spec.save()
    since_ns = int(take) if take.isdigit() else 0
    live = rt / "live_text"
    # A take is at most voxtype's max_duration; never outlive that.
    give_up = time.monotonic() + 960
    start_by = time.monotonic() + 5
    started = False
    while time.monotonic() < give_up:
        state = _read(rt / "state")
        recording = state in ("recording", "streaming") and _read(rt / "current_capture") == take
        if not started:
            if not recording:
                if time.monotonic() > start_by:
                    return 0
                time.sleep(poll_s)
                continue
            started = True
        text = ""
        try:
            if live.stat().st_mtime_ns >= since_ns:
                text = _read(live)
        except OSError:
            pass
        if not recording:
            # One last look at the words as they stood at the stop, then go.
            if text:
                spec.step(text, recording=False)
            return 0
        if text:
            spec.step(text, recording=True)
        if spec.state["stopped"] == "private":
            return 0
        time.sleep(poll_s)
    return 0


def main(argv: list[str]) -> int:
    cmd = argv[1] if len(argv) > 1 else ""
    if cmd == "classify":
        return 0 if already_clean(sys.stdin.read(), mode=argv[2] if len(argv) > 2 else "default") else 1
    if cmd == "spawn" and len(argv) == 4:
        if setting("PP_SPECULATIVE", "0") != "1":
            return 0
        return speculate(argv[2], Path(argv[3]))
    if cmd == "speculate" and len(argv) == 4:
        return speculate(argv[2], Path(argv[3]))
    if cmd == "stitch" and len(argv) >= 3:
        mode = argv[3] if len(argv) > 3 else "default"
        cls = argv[4] if len(argv) > 4 else ""
        p = stitch(Path(argv[2]), os.environ.get("PPX_RAW", ""), mode, cls)
        if not p:
            return 1
        print(json.dumps(p, ensure_ascii=False))
        return 0
    print(__doc__.strip().splitlines()[-4:], file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
