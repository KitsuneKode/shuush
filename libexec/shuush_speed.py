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
   off by default). `speculate` follows one take's words and, as
   finished sentences pile up, runs them through voxtype-postprocess.sh in
   worker mode (the same prompt, context, gate and privacy checks as the
   take itself), one segment at a time, each with the text cleaned so far as
   the <draft> before it. At stop, `stitch` lines the final transcript up
   with those segments: segments whose words the final pass did not change
   are reused, and only the rest (the tail) goes to the model, with the
   reused text as its <draft>. All reused: no model call at stop.

   The words come from the fork's finished clauses (takes/<id>/clauses.txt,
   final-pass text, every line but the last) when the daemon writes them, and
   from the live preview otherwise (PP_SPEC_SOURCE=auto|clauses|live). From
   clauses, a group goes to the model once it ends a sentence (10 words or
   more) or reaches PP_SPEC_GROUP_WORDS (25); a sentence the clauses leave
   open waits for the next group. The last line counts once it is
   PP_SPEC_CLAUSE_SETTLE_MS (3500) old while the take still records: the
   fork decodes it again only when the take ends within 3 s of it. At stop
   a group is reused only inside the clause lines that are, exactly, the
   start of the transcript; any other difference cleans from there on.

   Never for a private take, command mode, or a take that turns private.
   Spoken layout or structure (lists, tables, new lines, a colon, a slash, a
   path) keeps only its clause from the model; a segment the model fails is
   tried once more, then keeps its heard words; the clauses after either go
   on. At stop every segment that still stands is reused; a self-correction
   ("no wait", "actually") takes the segment before it back, so the
   correction can reach what it corrects.

    shuush_speed.py classify            stdin text -> exit 0 when already clean
    shuush_speed.py local-load MODEL    JSON keep_alive + load options every local call sends
    shuush_speed.py prewarm-body MODEL  JSON body that loads MODEL with those options
    shuush_speed.py spawn TAKE DIR      start `speculate` for a take (toggle)
    shuush_speed.py speculate TAKE DIR  follow one take's live words
    shuush_speed.py stitch DIR MODE CLS PPX_RAW=final transcript -> JSON plan
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
import tomllib
from pathlib import Path

LIBEXEC = Path(__file__).resolve().parent

# Ordinary words only. No nouns that name things in code or on screen, no
# words seen as mishearings ("erase", "film", "bounce", "heater", "deluded",
# "race", "great" for "grate"...), no new homophone of a word already here
# ("two", "four", "write", "hear", "past", "hour", "ten"), no spoken
# punctuation ("period", "comma").
_PLAIN = frozenset("""
a able about accept add added after again agree ahead all already also always am an
answer any anything appreciate are around as ask asked asking at away
back bad be because been before being better both busy but by
call called can can't care catch check checked clear close coffee come coming cool
could couldn't couple
day days deal did didn't different dinner do does doesn't doing don't done down
audible currently each early easy else end enough even evening ever everyone every
everything explain
fast feel few fine finish finished five fix fixed follow for forward free friend
friends from fun
get gets getting give glad go goes going gone good got guess
had hadn't half hand happen happened happy hard has hasn't have haven't having he he's
heard hello help helped helping her here hey hi him his hold home honest hope
how
i i'd i'll i'm i've idea if important in inside into is isn't it it's its
just keep kept kind know
last late later leave leaving left let let's line link list listen little long look
looking looks lot lots lunch
made mail make makes making many maybe me mean meet meeting message might minute minutes
miss missed moment money month more morning most move moved much must my
name near need needs never new next nice night no not note notes nothing now
of off ok on once one only open opened or other our out over own
part pass passed pay people person phone pick plan plans play please point probably
problem push pushed put
question quick quite
rather read ready really reason remember reply rest return review right room run running
safe said same save saved saw say says second see seem seems send sending sent set share
shared she she's short should shouldn't show side simple sleep slow small so some
something soon sound sounds speak spend spent start started stay stayed step steps still
stop stopped sure
take talk talking team tell thank thanks that that's the their them then there there's
these they they're thing things think this those thought three through time to today
together tomorrow tonight too took top touch track tried true try trying turn turned
understand up update updated us use used
very
want wanted wants was wasn't watch way we we'll we're we've week weeks well went were
weren't what what's when where which while who whole why will wish with without won't word
words work working works would wouldn't writing wrong
year years yes yet you you'd you'll you're you've your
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
MAX_WORDS = 14
ROUTER_LONG_WORDS = 18
DEFAULT_KEEP_ALIVE_SECS = 120

# "S1-mini" by "Superwhisper" (Apache-2.0 + attribution term): trained normalizer
# prompt and control-line mapping.
S1_SYSTEM = (
    "You are a text normalizer for speech-to-text transcripts. The input begins "
    "with a control line specifying the styling, structure, and context settings; "
    "clean the transcript to match those settings and output only the cleaned text."
)

# Restarts shuush_format's cues do not cover. The cues themselves ("no wait",
# "sorry, I meant", "actually") are asked of shuush_format.pending_correction,
# which knows "I mean it" and "it actually works" are not corrections.
_SELF_CORRECTION_RE = re.compile(
    r"\b(let\s+me\s+rephrase|start\s+over|never\s?mind)\b",
    re.I,
)
_BACKTRACK_RE = re.compile(
    r"\b(wait\s+if|maybe\s+no|no\s+let'?s|i\s+was\s+thinking\s+we\s+could)\b",
    re.I,
)
_LIST_CUE_RE = re.compile(
    r"\b(number\s+(?:one|two|three|four|five|1|2|3)|first(?:ly)?\b.*\bsecond(?:ly)?|"
    r"bullet(?:\s+point)?s?|point\s+(?:one|two|1|2)|item\s+(?:one|two|1|2)|"
    r"(?:two|three|four|five)\s+(?:things|steps|options|points|items))\b",
    re.I | re.S,
)
_FILLER_RE = re.compile(
    r"\b(um+|uh+|er|erm|ah|hmm|you\s+know|so\s+yeah|kind\s+of|sort\s+of|"
    r"basically|literally)\b",
    re.I,
)
_STUTTER_RE = re.compile(r"\b([a-z]{2,})\s+\1\b|\b([a-z]+\s+[a-z]+)\s+\2\b", re.I)
# A trailing spoken send ("looks good send") may need a sentence split before
# shuush_spoken_send decides whether to press Enter; keep it on the model path.
_TRAILING_SEND_RE = re.compile(r"\b(?:send(?:\s+(?:it|that))?|enter|return)[.!?]?\s*$", re.I)


def is_s1_mini(model: str) -> bool:
    return "s1-mini" in (model or "").lower()


def s1_control_for(style: str = "", mode: str = "default") -> tuple[str, str, str]:
    s = (style or mode or "default").lower()
    if s == "email":
        return "semi-formal", "prose", "email"
    if s == "docs":
        return "semi-formal", "lists", "general"
    return "semi-formal", "prose", "general"


def s1_prompt(transcript: str, style: str = "", mode: str = "default") -> str:
    styling, structure, context = s1_control_for(style, mode)
    transcript = (transcript or "").replace("<|", "<")
    return (
        "<|im_start|>system\n" + S1_SYSTEM + "<|im_end|>\n"
        f"<|im_start|>user\n[Styling: {styling}] [Structure: {structure}] [Context: {context}]\n"
        f"{transcript}<|im_end|>\n"
        "<|im_start|>assistant\n<think>\n\n</think>\n\n"
    )


def local_gpu_option(env_text: str | None = None) -> dict:
    """Ollama's num_gpu as voxtype-postprocess.sh sends it: PP_LOCAL_NUM_GPU gpu/auto/-1 leaves the
    choice to Ollama, a number is a layer count, anything else (the default) keeps the model on the CPU."""
    raw = os.environ.get("PP_LOCAL_NUM_GPU")
    if raw is None:
        found = re.findall(r'(?m)^\s*PP_LOCAL_NUM_GPU\s*=\s*["\']?([^"\'#\s]*)["\']?', env_text or "")
        raw = found[-1] if found else "0"
    raw = raw.strip().lower()
    if raw in ("gpu", "auto", "-1"):
        return {}
    if raw.isdigit():
        return {"num_gpu": int(raw)}
    return {"num_gpu": 0}


S1_NUM_CTX = 2048
CHAT_NUM_CTX = 4096


def local_load_options(model: str, env_text: str | None = None) -> dict:
    """The Ollama options that decide how the local model is loaded. Ollama
    reloads the runner when one of them differs from the loaded runner's
    ("runner options changed"), so every caller (the record-start pre-warm,
    the primer, the cleanup's own call, the chunk helper) sends exactly
    these: S1-mini at 2048 context, a chat model at 4096, and the placement
    PP_LOCAL_NUM_GPU asks for."""
    return {"num_ctx": S1_NUM_CTX if is_s1_mini(model) else CHAT_NUM_CTX, **local_gpu_option(env_text)}


def local_load(model: str, env_text: str | None = None, conf: Path | None = None) -> dict:
    """`keep_alive` and the load options: the part of a local request that
    every caller shares."""
    return {"keep_alive": local_keep_alive(conf, env_text), "options": local_load_options(model, env_text)}


def local_keep_alive(conf: Path | None = None, env_text: str | None = None) -> str:
    """Ollama keep_alive matched to voxtype's idle_unload_secs so the local
    model unloads at rest. PP_LOCAL_KEEP_ALIVE overrides."""
    explicit = os.environ.get("PP_LOCAL_KEEP_ALIVE", "").strip()
    if explicit:
        return explicit
    cdir = conf or conf_dir()
    if env_text is None:
        try:
            env_text = (cdir / "postprocess.env").read_text(encoding="utf-8", errors="replace")
        except OSError:
            env_text = ""
    found = re.findall(r'(?m)^\s*PP_LOCAL_KEEP_ALIVE\s*=\s*["\']?([^"\'#\s]+)["\']?', env_text or "")
    if found:
        return found[-1].strip()
    try:
        toml_text = (cdir / "config.toml").read_text(encoding="utf-8", errors="replace")
    except OSError:
        toml_text = ""
    if toml_text:
        try:
            parsed = tomllib.loads(toml_text)
            pk = parsed.get("parakeet")
            if isinstance(pk, dict):
                val = pk.get("idle_unload_secs")
                if isinstance(val, int) and not isinstance(val, bool) and val > 0:
                    return f"{val}s"
            return f"{DEFAULT_KEEP_ALIVE_SECS}s"
        except tomllib.TOMLDecodeError:
            pass
    return f"{DEFAULT_KEEP_ALIVE_SECS}s"


def already_clean(text: str, hints: str = "", title_pair: str = "", mode: str = "default") -> bool:
    """True when a cleanup model has nothing to change in `text`."""
    text = (text or "").strip().replace("’", "'")
    if mode == "command" or hints or title_pair or not text:
        return False
    if not _ALLOWED_CHARS.fullmatch(text) or text[-1] not in ".?!":
        return False
    if _CUES.search(text) or _TRAILING_SEND_RE.search(text) or ",," in text or " ," in text:
        return False
    if _pending_correction(text):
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


def _pending_correction(text: str) -> bool:
    """A self-correction the rules left as said ("Redis for the queue, I mean
    NATS"): only a model can tell what it replaces."""
    if str(LIBEXEC) not in sys.path:
        sys.path.insert(0, str(LIBEXEC))
    import shuush_format

    return shuush_format.pending_correction(text)


def _is_command(text: str) -> bool:
    if str(LIBEXEC) not in sys.path:
        sys.path.insert(0, str(LIBEXEC))
    import shuush_format

    return shuush_format.is_command(text)


def skip_clean(text: str, hints: str = "", title_pair: str = "", mode: str = "default") -> bool:
    """`already_clean`, unless PP_SKIP_CLEAN=0."""
    return setting("PP_SKIP_CLEAN", "1") != "0" and already_clean(text, hints, title_pair, mode)


# The route policy (owner decision 2026-12-15, docs/LOCAL-FIRST-2026-12-04.md):
# rules alone for short takes and shell commands, the local model (S1-mini on
# the CPU) for the rest, and the cloud only as a fallback for a long prompt to
# an agent's composer. shuush_route.py reports the same table for the doctor.
RULES_MAX_WORDS = 8
CLOUD_MIN_WORDS = 40


def cloud_fallback_ok(words: int, style: str = "", mode: str = "default") -> bool:
    """A long prompt to an agent's composer (T3 Code, Claude Code, Codex): the
    one dictation the cloud may clean when the local model did not."""
    if setting("PP_OFFLINE", "0").lower() in ("1", "on", "true", "yes"):
        return False
    agent = (style or "").lower() == "agent" or (mode or "").lower() == "agent"
    return agent and words >= setting_int("PP_CLOUD_MIN_WORDS", CLOUD_MIN_WORDS)


def route_take(
    text: str,
    raw: str = "",
    style: str = "",
    mode: str = "default",
    hints: str = "",
    title_pair: str = "",
    trivial: bool = False,
    numbers_only: bool = False,
) -> dict:
    """Route one take to the cheapest path that is good enough.

    Returns ``{"tier": "rules" | "local", "allow_cloud": bool, "reason": str}``.
    Rules alone: one or two words, numbers, an already clean sentence, a shell
    command, and any take of at most ``PP_RULES_MAX_WORDS`` (8) words the rules
    leave nothing in for a model (no self-correction they could not resolve,
    no sound-alike hint, not an email or a document). Everything else goes to
    the local model. ``allow_cloud`` is True only for a command edit and for a
    take of ``PP_CLOUD_MIN_WORDS`` (40) words or more into an agent's composer,
    and never with ``PP_OFFLINE=1``.
    """
    text = (text or "").strip()
    src = (raw or text).strip()
    offline = setting("PP_OFFLINE", "0").lower() in ("1", "on", "true", "yes")
    if mode == "command":
        return {"tier": "local", "allow_cloud": not offline, "reason": "command"}
    if numbers_only:
        return {"tier": "rules", "allow_cloud": False, "reason": "numbers_only"}
    words = text.split()
    st = (style or "").lower()
    cloud = cloud_fallback_ok(len(words), st, mode)
    if st in ("email", "docs") and len(words) > 2:
        return {"tier": "local", "allow_cloud": cloud, "reason": f"style_{st}"}
    if trivial:
        return {"tier": "rules", "allow_cloud": False, "reason": "trivial"}
    if (st == "code" or mode == "terminal") and _is_command(text):
        return {"tier": "rules", "allow_cloud": False, "reason": "terminal_command"}
    if hints or title_pair:
        return {"tier": "local", "allow_cloud": cloud, "reason": "hints"}
    pending = _pending_correction(text)
    if not pending and len(words) <= setting_int("PP_RULES_MAX_WORDS", RULES_MAX_WORDS):
        return {"tier": "rules", "allow_cloud": False, "reason": "short"}
    if _BACKTRACK_RE.search(src) or _BACKTRACK_RE.search(text):
        return {"tier": "local", "allow_cloud": cloud, "reason": "backtracking"}
    if pending or _SELF_CORRECTION_RE.search(src) or _pending_correction(src):
        return {"tier": "local", "allow_cloud": cloud, "reason": "self_correction"}
    if _LIST_CUE_RE.search(src) or _LIST_CUE_RE.search(text) or LAYOUT_CUE.search(src):
        return {"tier": "local", "allow_cloud": cloud, "reason": "list"}
    max_words = setting_int("PP_ROUTE_MAX_WORDS", ROUTER_LONG_WORDS)
    if len(words) > max_words:
        return {"tier": "local", "allow_cloud": cloud, "reason": "long"}
    fillers = _FILLER_RE.findall(src)
    if len(fillers) >= 2:
        return {"tier": "local", "allow_cloud": cloud, "reason": "filler_heavy"}
    if _FILLER_RE.search(text):
        return {"tier": "local", "allow_cloud": cloud, "reason": "filler"}
    if _STUTTER_RE.search(text):
        return {"tier": "local", "allow_cloud": cloud, "reason": "stutter"}
    if skip_clean(text, hints, title_pair, mode):
        return {"tier": "rules", "allow_cloud": False, "reason": "already_clean"}
    return {"tier": "local", "allow_cloud": cloud, "reason": "local_default"}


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
_KEY = re.compile(r"[^\W_]+(?:'[^\W_]+)?")
_STRUCTURED = re.compile(r'[\n`"“”()/\\@#_:;]|(?:^|\s)[-–—](?:\s|\w)|[\w-]\.[\w-]')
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


def _sep(out: str, part: str, words: int) -> str:
    if out.endswith(":") or _LIST_LINE.match(part) or _LIST_LINE.match(out.rsplit("\n", 1)[-1]):
        return "\n"
    if words > 80 and TOPIC_START.match(part):
        return "\n\n"
    return " "


def join_clean(parts: list) -> str:
    """Join cleaned pieces the way one cleanup would have laid them out. A
    piece may be (separator the model put before it, text)."""
    out = ""
    words = 0
    for part in parts:
        sep, part = part if isinstance(part, tuple) else (None, part)
        part = (part or "").strip()
        if not part:
            continue
        if out:
            out += sep if sep else _sep(out, part, words)
        out += part
        words += len(part.split())
    return out


_OUT_SPLIT = re.compile(r"(?<=[.!?…])[\"')\]]*(\s+)|(\n+)")


def clean_sentences(text: str) -> list[tuple[str, str]]:
    """A cleanup's sentences, each with the whitespace the model put before it."""
    pieces: list[tuple[str, str]] = []
    pos, sep = 0, ""
    text = (text or "").strip()
    for m in _OUT_SPLIT.finditer(text):
        piece = text[pos:m.start(1) if m.group(1) is not None else m.start()].strip()
        if piece:
            pieces.append((sep, piece))
        sep = m.group(0) if "\n" in m.group(0) else " "
        pos = m.end()
    if text[pos:].strip():
        pieces.append((sep, text[pos:].strip()))
    return pieces


def align(out_words: list[str], raw_words: list[str]) -> tuple[int, int | None, int | None]:
    """In-order alignment of a cleaned sentence with transcript words: hits,
    and the first and last transcript index matched."""
    n, m = len(out_words), len(raw_words)
    if not n or not m:
        return 0, None, None
    dp = [[0] * (m + 1) for _ in range(n + 1)]
    for a in range(n - 1, -1, -1):
        for b in range(m - 1, -1, -1):
            dp[a][b] = dp[a + 1][b + 1] + 1 if out_words[a] == raw_words[b] else max(dp[a + 1][b], dp[a][b + 1])
    a = b = 0
    first = last = None
    while a < n and b < m:
        if out_words[a] == raw_words[b] and dp[a][b] == dp[a + 1][b + 1] + 1:
            first = b if first is None else first
            last = b
            a += 1
            b += 1
        elif dp[a + 1][b] >= dp[a][b + 1]:
            a += 1
        else:
            b += 1
    return dp[0][0], first, last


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
    tmp = d / f".state.{os.getpid()}.{threading.get_ident()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(json.dumps(state, ensure_ascii=False))
    os.replace(tmp, d / "state.json")


def wipe(take_dir: Path) -> None:
    import shutil

    shutil.rmtree(spec_dir(take_dir), ignore_errors=True)


def privacy(take_dir: Path) -> str:
    """The toggle's verdict on the take's field: known, private, unknown,
    pending, or "" for a take it did not start (voxtype-toggle.sh)."""
    v = _read(Path(take_dir) / "privacy")
    return v.split(":", 1)[0] if v else ""


def is_private(take_dir: Path, rt: Path | None = None) -> bool:
    rt = rt or runtime_dir()
    return ((Path(take_dir) / "pp_private").exists() or (rt / "sensitive_field").exists()
            or privacy(take_dir) in ("private", "unknown"))


# ── Stitching at stop ───────────────────────────────────────────────────────


STANDING = ("pending", "done", "excluded", "kept")


def live_segments(segments: list[dict]) -> list[dict]:
    """The segments that still stand (a revised one is stale, a failed one is
    tried again), in the order they cover the take: done (cleaned), pending
    (with the model), excluded (a layout or structured clause the model was
    not given) and kept (the model failed it twice: its heard words)."""
    return [s for s in segments if s.get("status") in STANDING]


def _tokens(text: str) -> list[tuple[str, int, int]]:
    return [(m.group(0).lower(), m.start(), m.end()) for m in _KEY.finditer((text or "").replace("’", "'"))]


def _line_map(final_raw: str, tokens: list, lines: list[str]) -> dict[int, int]:
    """Speculation word index -> transcript word index, through the clause
    lines found verbatim (punctuation too) in the transcript, in order. A line
    decoded again at the stop is not found, and its words map nowhere."""
    starts = [t[1] for t in tokens]
    out: dict[int, int] = {}
    at, cursor, skipped = 0, 0, 0
    for line in lines:
        lk = keys(line)
        words = line.split()
        if not lk or not words:
            continue
        m = re.compile(r"\s+".join(map(re.escape, words))).search(final_raw, cursor)
        i0 = None
        if m:
            import bisect
            i0 = bisect.bisect_left(starts, m.start())
            before = len([1 for x in starts if cursor <= x < m.start()])
            if (i0 + len(lk) > len(tokens) or [t[0] for t in tokens[i0:i0 + len(lk)]] != lk
                    or before > 2 * skipped + 8):
                i0 = None
        if i0 is None:
            skipped += len(lk)
        else:
            for j in range(len(lk)):
                out[at + j] = i0 + j
            cursor, skipped = m.end(), 0
        at += len(lk)
    return out


def _key_map(spec_words: list[str], words: list[str]) -> dict[int, int]:
    """Speculation word index -> transcript word index where the words agree."""
    import difflib

    out: dict[int, int] = {}
    for a, b, n in difflib.SequenceMatcher(None, spec_words, words, autojunk=False).get_matching_blocks():
        for j in range(n):
            out[a + j] = b + j
    return out


def plan(final_raw: str, segments: list[dict], limit: int | None = None, *, lines: list[str] | None = None,
         resolve=None, heard=None) -> dict:
    """What the stop can reuse of the take's speculation, and what is left.

    Every segment that still stands in the final transcript is used, not only
    a prefix of them: a cleaned one gives its cleaned text; an excluded or kept
    one its heard words (through `heard(raw, before)`, the rules). A segment
    stands when its words are the transcript's at the place it covers (from
    clauses: inside clause lines found verbatim), and no quote, path or other
    structure came into them at the stop. Revised words, a segment and its
    neighbour across a correction ("no wait", "I meant"), and a last segment
    whose ending changed are cleaned again: the run at the end is the tail the
    cleanup gets; one in the middle goes to `resolve(gaps)` (a list of
    {"raw", "draft"} -> cleaned text or None, which keeps its heard words).
    Without `resolve`, the tail starts at the first such run.
    `limit` is unused (kept for callers): clause lines decide."""
    tokens = _tokens(final_raw)
    words = [t[0] for t in tokens]
    segs = [x for x in live_segments(segments) if x.get("keys")]
    spec_words: list[str] = []
    offsets = []
    for seg in segs:
        offsets.append(len(spec_words))
        spec_words.extend(seg["keys"])
    if lines:
        joined = keys(" ".join(lines))
        mapping = _line_map(final_raw, tokens, lines) if joined[:len(spec_words)] == spec_words else {}
    else:
        mapping = _key_map(spec_words, words)

    # Which segment, if any, covers each transcript word.
    label: list[tuple[str, int] | None] = [None] * len(words)
    for n, seg in enumerate(segs):
        a0, k = offsets[n], len(seg["keys"])
        f0 = mapping.get(a0)
        if f0 is None or any(mapping.get(a0 + j) != f0 + j for j in range(k)):
            continue
        f1 = f0 + k
        kind = {"done": "clean", "excluded": "heard", "kept": "heard"}.get(seg.get("status"))
        if kind is None or (kind == "clean" and not (seg.get("clean") or "").strip()):
            continue
        region = final_raw[tokens[f0][1]:tokens[f1 - 1][2]]
        if kind == "clean" and (_STRUCTURED.search(region) or (seg.get("last") and f1 != len(words))):
            continue
        for f in range(f0, f1):
            label[f] = (kind, n)

    # Runs: one per cleaned segment, merged runs of heard and of uncovered words.
    runs: list[dict] = []
    for f, lab in enumerate(label):
        kind = lab[0] if lab else "model"
        key = lab if kind == "clean" else kind
        if runs and runs[-1]["key"] == key:
            runs[-1]["end"] = f + 1
        else:
            runs.append({"key": key, "kind": kind, "start": f, "end": f + 1, "seg": lab[1] if lab else None})

    def char_at(i: int) -> int:
        return tokens[i][1] if i < len(tokens) else len(final_raw)

    # A correction takes back what came before it: the run it opens and the
    # one before are cleaned again, together.
    for i in range(1, len(runs)):
        if CORRECTION_START.match(final_raw[char_at(runs[i]["start"]):]):
            runs[i - 1]["kind"] = "model"
            runs[i]["kind"] = "model"
    # A question mark or exclamation the cleaned text does not end with.
    last = runs[-1] if runs else None
    if last and last["kind"] == "clean" and final_raw.rstrip().endswith(("?", "!")):
        if (segs[last["seg"]].get("clean") or "").rstrip()[-1:] != final_raw.rstrip()[-1]:
            last["kind"] = "model"
    # A layout or failed clause at the end is finished whole, with the tail.
    for run in reversed(runs):
        if run["kind"] == "clean":
            break
        run["kind"] = "model"
    merged: list[dict] = []
    for run in runs:
        if merged and run["kind"] != "clean" and merged[-1]["kind"] == run["kind"]:
            merged[-1]["end"] = run["end"]
        else:
            merged.append(dict(run))
    runs = merged

    tail_at = len(runs)
    if runs and runs[-1]["kind"] == "model":
        tail_at = len(runs) - 1
    middle = [r for r in runs[:tail_at] if r["kind"] == "model"]
    if middle and resolve is None:
        tail_at = runs.index(middle[0])
        middle = []

    def text_of(run: dict) -> str:
        # Its words and the punctuation after them, up to the space before the next run.
        stop = char_at(run["end"])
        cut = final_raw.rfind(" ", tokens[run["end"] - 1][2], stop)
        return final_raw[char_at(run["start"]):cut if cut >= 0 else stop].strip()

    if not any(r["kind"] == "clean" for r in runs[:tail_at]):
        tail_at = 0
        middle = []
    pieces: list = []
    answers: dict[int, str | None] = {}
    if middle:
        gaps, before = [], []
        for r in runs[:tail_at]:
            if r["kind"] == "model":
                gaps.append({"raw": text_of(r), "draft": join_clean(before)[-800:]})
            before.append((segs[r["seg"]].get("sep"), segs[r["seg"]]["clean"]) if r["kind"] == "clean" else text_of(r))
        got = resolve(gaps) or []
        model_runs = [i for i, r in enumerate(runs[:tail_at]) if r["kind"] == "model"]
        for i, n in enumerate(model_runs):
            answers[n] = got[i] if i < len(got) else None
    reused_words = kept_words = redone_words = 0
    reused = 0
    for i, r in enumerate(runs[:tail_at]):
        if r["kind"] == "clean":
            seg = segs[r["seg"]]
            pieces.append((seg.get("sep"), seg["clean"]))
            reused += 1
            reused_words += r["end"] - r["start"]
            continue
        before = join_clean(pieces)
        answer = answers.get(i) if r["kind"] == "model" else None
        if answer:
            pieces.append(answer)
            redone_words += r["end"] - r["start"]
        else:
            pieces.append(heard(text_of(r), before) if heard else text_of(r))
            kept_words += r["end"] - r["start"]
    prefix = join_clean(pieces) if reused else ""
    tail_start = runs[tail_at]["start"] if reused and tail_at < len(runs) else (len(words) if reused else 0)
    tail = final_raw.strip()
    if reused:
        tail = ""
        if tail_start < len(words):
            # Start the tail at its sentence's first character (an opening quote).
            cut = char_at(tail_start)
            while cut > 0 and final_raw[cut - 1] not in " \n\t":
                cut -= 1
            tail = final_raw[cut:].strip()
    if not reused:
        reused_words = kept_words = redone_words = 0
    return {
        "prefix": prefix,
        "context_used": any(segs[r["seg"]].get("context_used") is True
                            for r in runs[:tail_at] if r["kind"] == "clean") if reused else False,
        "tail": tail,
        "tail_start": tail_start,
        "reused": reused,
        "reused_words": reused_words,
        "kept_words": kept_words,
        "redone_words": redone_words,
        "total_words": len(words),
    }


def _matching(final_raw: str, lines: list[str]):
    """The joined clause lines that are, exactly, the start of the transcript."""
    final = " ".join(final_raw.split())
    for n in range(1, len(lines) + 1):
        joined = " ".join(" ".join(lines[:n]).split())
        if not (final == joined or final.startswith(joined + " ")):
            return
        yield joined


def clause_prefix_words(final_raw: str, lines: list[str]) -> int:
    """How many transcript words the matching clause lines cover."""
    last = ""
    for last in _matching(final_raw, lines):
        pass
    return len(keys(last))


def wait_for_pending(take_dir: Path, final_raw: str, wait_ms: int, lines: list[str] | None = None) -> dict:
    """Read the record; when the segment the tail needs is still with the
    model, wait for it (up to wait_ms) rather than ask again. Returns the
    record as it then stands."""
    deadline = mono_ms() + max(0, wait_ms)
    while True:
        state = load_state(take_dir)
        if mono_ms() >= deadline or state.get("stopped") == "private":
            return state
        segs = live_segments(state.get("segments") or [])
        pend = [x for x in segs if x.get("status") == "pending"]
        if not pend:
            return state
        p = plan(final_raw, segs, lines=lines)
        # An unfinished rolling chunk cannot cover the whole rest. Only
        # wait for a final chunk already doing exactly the work we'd repeat.
        nxt = pend[0]
        if not nxt.get("final") or keys(final_raw)[p["tail_start"]:] != nxt.get("keys"):
            return state
        time.sleep(0.02)


def spec_report(state: dict, final_raw: str) -> dict:
    """What speculation had for the take at stop, in counts (the spec span)."""
    segs = state.get("segments") or []
    lines = [x for x in state.get("clauses") or [] if isinstance(x, str)]
    return {
        "stopped": state.get("stopped") or "", "source": state.get("source") or "live",
        "segments": len(segs), "segments_done": sum(1 for x in segs if x.get("status") == "done"),
        "segments_failed": sum(1 for x in segs if x.get("status") in ("failed", "kept")),
        "segments_retried": sum(1 for x in segs if x.get("retried")),
        "excluded": sum(1 for x in segs if x.get("status") == "excluded"),
        "clauses": len(lines), "clauses_standing": sum(1 for _ in _matching(final_raw, lines)) if lines else 0,
        "words_reused": 0, "words_kept": 0, "words_total": len(keys(final_raw)),
    }


def record_spec_spans(take_dir: Path, report: dict, t0: int, t1: int) -> None:
    """The stop's look at speculation as a span, and each segment the model
    ran while the take recorded as a spec_attempt span (one clock: mono_ms).
    Counts and labels only."""
    try:
        sys.path.insert(0, str(LIBEXEC))
        import shuush_timing

        stopped = report.get("stopped") or ""
        span = {"kind": "spec", "start_ms": t0, "end_ms": t1, "stopped": stopped or "none",
                **{k: v for k, v in report.items() if k != "stopped" and isinstance(v, (int, str))}}
        shuush_timing.record_span(take_dir, span)
        seen = set()
        for seg in report.get("_segments") or []:
            if seg.get("status") == "excluded":
                continue   # never sent to a model
            a, b = seg.get("t0"), seg.get("t1") or t1
            if type(a) is not int or type(b) is not int or (a, b) in seen:
                continue
            seen.add((a, b))
            outcome = {"done": "ok", "failed": "error", "kept": "error", "stale": "cancelled"}.get(
                seg.get("status"), "cancelled")
            shuush_timing.record_span(take_dir, {"kind": "spec_attempt", "start_ms": a, "end_ms": max(a, b),
                                                 "outcome": outcome, "provider": seg.get("via") or "",
                                                 "attempt": 1 + int(bool(seg.get("retried")))})
    except Exception:  # noqa: BLE001 - timing never costs the take its words
        pass


class Abort(Exception):
    """A piece of the take may not be typed from speculation (a snippet, a
    private field): the whole take goes through cleanup."""


def stitch(take_dir: Path, final_raw: str, mode: str = "default", cls: str = "",
           report: dict | None = None) -> dict | None:
    """The plan for the take at stop, or None when nothing is reused.
    `report` gets the counts for the take's spec span."""
    take_dir = Path(take_dir)
    report = report if report is not None else {}
    if mode == "command" or is_private(take_dir) or not (spec_dir(take_dir) / "state.json").is_file():
        return None
    state = load_state(take_dir)
    report.update(spec_report(state, final_raw))
    report["_segments"] = list(state.get("segments") or [])
    # "layout" and "failed" are records from before speculation went on past them.
    if state.get("stopped") in ("private", "layout"):
        return None
    lines = None
    if state.get("source") == "clauses":
        # A clause decoded again (new terms), a replacement across a clause
        # boundary, a skipped final pass: that line's words are cleaned again.
        lines = [x for x in state.get("clauses") or [] if isinstance(x, str)]
        if report["clauses_standing"] < len(lines):
            print(f"{time.strftime('%T')}  spec  clause lines matching the transcript: "
                  f"{report['clauses_standing']} of {len(lines)}", file=sys.stderr)
    state = wait_for_pending(take_dir, final_raw, setting_int("PP_SPEC_WAIT_MS", 80), lines)
    if is_private(take_dir) or state.get("stopped") == "private":
        return None
    sys.path.insert(0, str(LIBEXEC))
    import voxtype_pp_gate as gate  # noqa: E402

    profile = _read(take_dir / "target_profile")

    def prepare(raw: str) -> str:
        prepared = gate.prepare_payload({"raw": raw, "mode": mode, "cls": cls, "profile": profile})
        if prepared.get("private_why") or prepared.get("snippet") is not None:
            raise Abort
        return prepared.get("hard", "")

    def heard(raw: str, before: str) -> str:
        # The rules, as a take they leave nothing in for a model is typed.
        text = gate.fallback_clean(prepare(raw)) or raw
        if before and not re.search(r"[.!?:]\s*$", before) and raw[:1].islower():
            text = text[:1].lower() + text[1:]
        return text

    def resolve(gaps: list[dict]) -> list[str | None]:
        return run_gaps(take_dir, gaps, setting_int("PP_SPEC_GAP_MS", 1500))

    try:
        p = plan(final_raw, state.get("segments") or [], lines=lines, resolve=resolve, heard=heard)
        if not p["reused"] or is_private(take_dir):
            return None
        hard = prepare(p["tail"]) if p["tail"] else ""
    except Abort:
        return None
    report["words_reused"] = p["reused_words"]
    report["words_kept"] = p["kept_words"]
    # The field may have turned private while the stop looked: nothing reused goes out then.
    if is_private(take_dir):
        return None
    ctx = p["prefix"][-800:]
    return {
        "prefix": p["prefix"],
        "context": gate.neutralize_tags(ctx),
        "context_used": p["context_used"],
        "tail": hard,
        "tail_framed": gate.neutralize_tags(hard),
        "all": not hard.strip(),
        "reused": p["reused"],
        "reused_words": p["reused_words"],
        "total_words": p["total_words"],
    }


def run_gaps(take_dir: Path, gaps: list[dict], budget_ms: int) -> list[str | None]:
    """Clean the middle runs the stop must redo (a revised clause, a clause and
    the one a correction reaches back into), side by side, each through the
    real cleanup in worker mode, as a segment is. None for a run without an
    answer in time: it keeps its heard words."""
    import subprocess

    take_dir = Path(take_dir)
    rt = runtime_dir()
    spec = Speculator(take_dir.name, take_dir, rt)
    procs = []
    for n, gap in enumerate(gaps):
        started = spec._segment_process({"raw": gap["raw"]}, gap.get("draft", ""), tag=f"gap{n}")
        procs.append(started)
    deadline = time.monotonic() + max(0, budget_ms) / 1000
    out: list[str | None] = []
    for started in procs:
        if started is None:
            out.append(None)
            continue
        proc, meta = started
        try:
            stdout, _ = proc.communicate(timeout=max(0.0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            out.append(None)
            continue
        try:
            via = json.loads(meta.read_text(encoding="utf-8")).get("via", "")
        except (OSError, ValueError):
            via = ""
        ok = via in MODEL_VIAS and (stdout or "").strip() and not is_private(take_dir, rt)
        out.append(stdout.strip() if ok else None)
    return out


# ── Following a take's live words ───────────────────────────────────────────

HOLD_BACK = 3   # the live edge's last words may still change
# A segment's cleanup came from a model (or the short path), not the rules or a snippet.
MODEL_VIAS = ("groq", "groq2", "cerebras", "mistral", "openrouter", "opencode", "local", "short")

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
        self.last_text = ""
        self.changed = clock()
        self.min_words = setting_int("PP_SPEC_MIN_WORDS", 20)
        self.max_words = setting_int("PP_SPEC_MAX_WORDS", 80)
        self.max_calls = setting_int("PP_SPEC_MAX_CALLS", 8)
        self.pause_ms = setting_int("PP_SPEC_PAUSE_MS", 600)
        self.per_minute = setting_int("PP_SPEC_PER_MINUTE", 3)
        self.min_take = setting_int("PP_SPEC_MIN_TAKE_WORDS", 4)
        # Words at the live edge that may still change. The fork's clauses
        # are final text, so a clause-fed speculator holds back none.
        self.hold_back = HOLD_BACK
        self.from_clauses = False
        self.group_words = setting_int("PP_SPEC_GROUP_WORDS", 25)
        self.calls = 0
        self.started: list[int] = []
        self.flushed = False
        self.flushed_text = ""
        self.flushes = 0
        self.retry = False        # the next segment tries again what the model just failed
        self.lock = threading.RLock()
        self.background = False   # speculate() runs each chunk in a thread
        self.threads: list[threading.Thread] = []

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
        return [s for s in self.state["segments"] if s["status"] in STANDING]

    def clause_spans(self, text: str) -> list[tuple[int, int]]:
        """Where each clause of `text` is: the fork's clause lines when the
        text is theirs, else its sentences."""
        lines = [x for x in self.state.get("clauses") or [] if isinstance(x, str)]
        spans, at = [], 0
        if self.from_clauses and lines and " ".join(lines) == text:
            for line in lines:
                spans.append((at, at + len(line)))
                at += len(line) + 1
            return spans
        for m in re.finditer(r"\S.*?(?:[.!?…][\"')\]]*(?=\s)|$)", text, re.S):
            spans.append((m.start(), m.end()))
        return spans

    def cue_clause(self, text: str, tokens: list, pos: int, recording: bool) -> tuple[int, int] | None:
        """The word range [first, end) of the first clause after `pos` with
        spoken layout or structure (a colon, a slash, a path, a version, a
        list), once that clause is complete; None when there is none yet."""
        if pos >= len(tokens):
            return None
        rest_at = tokens[pos][1]
        rest = text[rest_at:]
        hits = [m.start() for m in (LAYOUT_CUE.search(rest), _STRUCTURED.search(rest)) if m]
        if not hits:
            return None
        hit = rest_at + min(hits)
        span = next(((a, b) for a, b in self.clause_spans(text) if a <= hit < b or hit < a), None)
        if span is None:
            return None
        a, b = span
        if recording and b >= len(text.rstrip()) and not self.from_clauses:
            return (-1, -1)   # the live edge: that clause may still grow
        first = next((i for i, t in enumerate(tokens) if t[2] > a), len(tokens))
        end = next((i for i, t in enumerate(tokens) if t[1] >= b), len(tokens))
        return (max(first, pos), end)

    def observe(self, text: str, recording: bool) -> dict | None:
        """Feed the live words; returns a chunk to clean now, or None.

        Rolling: a chunk runs from the end of what is already cleaned to a few
        words behind the live edge (to the end once the take stopped). Of its
        cleanup, the sentences before the last one are kept (the last may not
        be finished), unless the take has stopped."""
        now = self.clock()
        if text != self.last_text:
            self.last_text = text
            self.changed = now
        if self.state["stopped"]:
            return None
        tokens = [(m.group(0).lower(), m.start(), m.end())
                  for m in _KEY.finditer(text.replace("’", "'"))]
        live = [w for w, _, _ in tokens]
        # More words came after the key went up (the release tail): a look
        # at all of them replaces the stop's first one, which may still run.
        pend = [s for s in self.state["segments"] if s["status"] == "pending"]
        if (pend and pend[-1].get("final") and not recording and text != self.flushed_text
                and self.flushes < 2):
            pend[-1]["status"] = "stale"
        # Revisions: a cleaned sentence whose words changed is stale.
        pos = 0
        standing = self.committed()
        for n, seg in enumerate(standing):
            if seg["status"] == "pending":
                break
            ends_short = seg.get("last") and pos + len(seg["keys"]) != len(live)
            if live[pos:pos + len(seg["keys"])] != seg["keys"] or ends_short:
                for later in standing[n:]:
                    later["status"] = "stale"
                self.save()
                break
            pos += len(seg["keys"])
        if any(s["status"] == "pending" for s in self.state["segments"]):
            return None   # one chunk at a time: the next one's <draft> is this one's text
        # The stop's own look (the flush) is never refused for the caps. The
        # per-minute one keeps Groq's free tier (~8K input tokens a minute
        # per key, ~2K a call) for the take's own cleanup.
        recent = [t for t in self.started if now - t < 60_000]
        if self.flushed and (recording or text == self.flushed_text or self.flushes >= 2):
            return None
        rest = text[tokens[pos][1]:] if pos < len(tokens) else ""
        # Spoken layout or structure (a colon, a slash, a path, a version, a
        # list): only the clause that has it is kept from the model; the stop
        # finishes it with the take's end or keeps its heard words, and the
        # clauses after it go on.
        cue = self.cue_clause(text, tokens, pos, recording) if rest else None
        limit = len(live)
        if cue == (-1, -1):
            return None
        if cue:
            first, cue_end = cue
            if first - pos < 4:
                # Too few words before it for a model call of their own: they keep their heard words too.
                seg = {"raw": text[tokens[pos][1]:tokens[cue_end - 1][2]], "keys": live[pos:cue_end], "clean": "",
                       "status": "excluded", "final": not recording, "t0": now, "t1": now}
                self.state["segments"].append(seg)
                self.save()
                return None
            limit = first
        if recording and (self.calls >= self.max_calls or len(recent) >= self.per_minute):
            return None
        paused = now - self.changed >= self.pause_ms
        if not recording and pos == 0 and (len(live) < self.min_take or skip_clean(rest)):
            return None
        end = limit if not recording or cue else max(pos, len(live) - self.hold_back)
        n = end - pos
        if cue:
            pass   # the clauses before a layout clause go as they are: the next one is not the model's
        elif self.from_clauses and recording:
            # Final text: a group is ready at a sentence end or at its size.
            if n <= 0 or not (n >= self.group_words or (n >= 10 and ends_sentence(text))):
                return None
        elif n <= 0 or (recording and n < self.min_words and not (paused and n >= 8)):
            return None
        n = min(n, self.max_words) if recording else n
        end = pos + n
        raw = text[tokens[pos][1]:tokens[end - 1][2]]
        if self.from_clauses and end == len(live):
            raw = text[tokens[pos][1]:].rstrip()   # its "?" or "." is the transcript's too
        seg = {"raw": raw, "keys": live[pos:end], "clean": "", "status": "pending",
               "final": not recording, "t0": now, "t1": 0, "retried": self.retry,
               # The clauses closed this group's last sentence, and the
               # transcript has the same punctuation: keep that sentence.
               "closed": bool(cue and end == limit) or (
                   self.from_clauses and end == len(live) and ends_sentence(text))}
        self.retry = False
        self.state["segments"].append(seg)
        self.calls += 1
        self.started.append(now)
        if not recording:
            self.flushed, self.flushed_text = True, text
            self.flushes += 1
        self.save()
        return seg

    def context(self) -> str:
        done = []
        for seg in self.state["segments"]:
            if seg["status"] == "done":
                done.append((seg.get("sep"), seg["clean"]))
            elif seg["status"] in ("excluded", "kept"):
                done.append(seg.get("raw", ""))
            elif seg["status"] == "pending":
                break
        sys.path.insert(0, str(LIBEXEC))
        import voxtype_pp_gate as gate  # noqa: E402
        return gate.neutralize_tags(join_clean(done)[-800:])

    def finish(self, seg: dict, clean: str, via: str, context_used: bool = False) -> None:
        """Turn one chunk's cleanup into cleaned sentences, each with the
        transcript words it covers."""
        seg["t1"] = self.clock()
        if via == "private":
            self.stop("private")
            return
        segs = self.state["segments"]
        at = next((i for i, x in enumerate(segs) if x is seg), -1)
        ok = via in MODEL_VIAS and clean.strip()
        seg["via"] = via if re.fullmatch(r"[a-z0-9]{1,16}", via or "") else ""
        if seg["status"] == "stale" or not ok:
            if not ok and seg["status"] != "stale":
                # No model answer (or a snippet): the next segment tries these
                # words once more; failed again, they keep their heard words
                # and the clauses after them go on.
                if seg.get("retried"):
                    seg["status"] = "kept"
                else:
                    seg["status"] = "failed"
                    self.retry = True
            self.save()
            return
        pieces = clean_sentences(clean)
        chunk = seg["keys"]
        kept: list[tuple[str, str, int, int]] = []   # sep, sentence, first, last
        cursor = 0
        for sep, sentence in pieces:
            out = keys(_LIST_LINE.sub("", sentence))
            hits, first, last = align(out, chunk[cursor:])
            if not out or last is None or hits < (1.0 if len(out) == 1 else 0.5) * len(out):
                break
            kept.append((sep, sentence, cursor + first, cursor + last))
            cursor += last + 1
        complete = len(kept) == len(pieces)
        if not (seg.get("final") or seg.get("closed")) or not complete:
            # The last sentence may run on; its words go to the next chunk.
            if complete:
                kept = kept[:-1]
            else:
                kept = kept[:-1] if len(kept) > 1 else []
        records = []
        start = 0
        for n, (sep, sentence, first, last) in enumerate(kept):
            stop = kept[n + 1][2] if n + 1 < len(kept) else None
            if stop is None:
                # The kept text ends where the next sentence's words begin.
                stop = (len(chunk) if (seg.get("final") or seg.get("closed")) and complete
                        else self._next_start(pieces, len(kept), chunk, last + 1))
            if stop is None or stop <= start:
                break
            records.append({"raw": "", "keys": chunk[start:stop], "clean": sentence, "sep": sep if n else None,
                            "status": "done", "t0": seg["t0"], "t1": seg["t1"], "context_used": context_used,
                            "retried": bool(seg.get("retried")), "via": seg.get("via", ""),
                            "last": bool(seg.get("final")) and stop == len(chunk)})
            start = stop
        if at >= 0:
            segs[at:at + 1] = records
        self.save()

    @staticmethod
    def _next_start(pieces, k, chunk, after) -> int | None:
        """Where the first sentence not kept starts in the chunk."""
        if k >= len(pieces):
            return None
        out = keys(_LIST_LINE.sub("", pieces[k][1]))
        hits, first, _ = align(out, chunk[after:])
        if first is None or hits < 0.5 * len(out):
            return None
        return after + first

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

    def _segment_process(self, seg: dict, draft: str, tag: str = ""):
        """Start the real cleanup in worker mode on one segment: (process,
        its receipt path), or None when the take may not go out."""
        import subprocess

        if is_private(self.dir, self.rt) or _read(self.rt / "current_capture") != self.take:
            return None
        ctx = self._ctx_dir()
        meta = ctx / (f"meta.{tag}.json" if tag else "meta.json")
        meta.unlink(missing_ok=True)
        profile = (self.dir / "target_profile").read_text().strip() if (self.dir / "target_profile").is_file() else ""
        arg = {"terminal": "terminal", "agent": "terminal", "chat": "chat"}.get(profile, "")
        env = dict(os.environ)
        for k in ("VOXTYPE_TAKE_ID", "PP_NO_HISTORY", "PP_FORCE_BAD_ID", "PP_TIMING_DIR"):
            env.pop(k, None)
        env.update(PP_WORKER_CLEANUP="1", PP_TAKE_DIR_OVERRIDE=str(ctx), PP_TAKE_ID_OVERRIDE="spec",
                   PP_SPEC_ROLE="segment", PP_SPEC_TAKE_ID=self.take, PP_SPEC_DRAFT=draft, PP_META_OUT=str(meta),
                   VOXTYPE_STREAM_OUTPUT="0", PP_ALLOW_STREAM_WITH_TAKE="0",
                   VOXTYPE_CONTEXT=self._previous(), PP_DELIVERY="daemon")
        cmd = [str(LIBEXEC / "voxtype-postprocess.sh")] + ([arg] if arg else [])
        try:
            proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    text=True, env=env)
        except OSError:
            return None
        try:
            proc.stdin.write(seg["raw"])
            proc.stdin.close()
        except OSError:
            pass
        proc.stdin = None
        return proc, meta

    def _run_script(self, seg: dict, draft: str) -> tuple[str, str, bool]:
        import subprocess

        if is_private(self.dir, self.rt):
            return "", "private", False
        started = self._segment_process(seg, draft)
        if started is None:
            return "", "passthrough", False
        proc, meta = started
        try:
            stdout, _ = proc.communicate(timeout=setting_int("PP_SPEC_BUDGET_MS", 4000) / 1000 + 2)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            return "", "passthrough", False
        try:
            receipt = json.loads(meta.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return "", "passthrough", False
        return stdout, receipt.get("via", ""), receipt.get("context_used") is True

    def step(self, text: str, recording: bool) -> None:
        if is_private(self.dir, self.rt):
            with self.lock:
                self.stop("private")
            return
        if privacy(self.dir) == "pending":
            return    # nothing goes out until the field is known
        with self.lock:
            seg = self.observe(text, recording)
            draft = self.context() if seg else ""
        if seg is None:
            return
        if self.background:
            t = threading.Thread(target=self._run, args=(seg, draft))
            t.start()
            self.threads.append(t)
        else:
            self._run(seg, draft)

    def _run(self, seg: dict, draft: str) -> None:
        result = self.run_segment(seg, draft)
        with self.lock:
            if is_private(self.dir, self.rt):
                self.stop("private")
                return
            if self.state["stopped"] != "private":
                self.finish(seg, *result)

    def wait(self, timeout_s: float) -> None:
        deadline = time.monotonic() + timeout_s
        for t in self.threads:
            t.join(max(0.0, deadline - time.monotonic()))


# ── Delivering a streamed cleanup (Shuush's own delivery) ────────────────────


def paste_in_parts(env: dict | None = None) -> bool:
    """Stream a long take too, as two pastes: on with speculation, where the
    reused text is ready at the stop (PP_STREAM_PASTE overrides)."""
    env = env or {}
    v = env.get("PP_STREAM_PASTE") or setting("PP_STREAM_PASTE", "")
    if not v:
        v = env.get("PP_SPECULATIVE") or setting("PP_SPECULATIVE", "0")
    return v == "1"


class PartWriter:
    """Streamed text into the field. A short take is typed piece by piece; a
    long one is pasted, so its first piece goes at once (one paste) and the
    rest waits for the end of the cleanup (a second paste): two steps to
    undo, not one per sentence. `put` says whether the text went in now."""

    def __init__(self, long: bool, type_fn, paste_fn) -> None:
        self.long = long
        self.type_fn = type_fn
        self.paste_fn = paste_fn
        self.first = True

    def put(self, text: str) -> tuple[bool, str, bool]:
        if not self.long:
            ok, err = self.type_fn(text)
            return ok, err, True
        if self.first:
            self.first = False
            ok, err = self.paste_fn(text)
            return ok, err, True
        return True, "", False

    def flush(self, text: str) -> tuple[bool, str]:
        return self.paste_fn(text) if text else (True, "")


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def key_released(take_dir: Path) -> bool:
    try:
        return b'"key_release"' in (Path(take_dir) / "timing.jsonl").read_bytes()
    except OSError:
        return False


CLAUSES = "clauses.txt"


def read_clauses(take_dir: Path) -> list[str] | None:
    """The take's finished clauses (the fork's takes/<id>/clauses.txt), or
    None when there is no file. Only whole lines: a last line without its
    newline was read mid-write and waits for the next look."""
    try:
        data = (Path(take_dir) / CLAUSES).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    return [line for line in data.split("\n")[:-1] if line.strip()]


def clause_text(lines: list[str]) -> str:
    """What a recording take's clauses say for sure: every line but the last,
    which the stop may decode again with the words after it."""
    return " ".join(lines[:-1])


def clauses_supported() -> bool:
    if setting("PP_SPEC_SOURCE", "auto") == "live":
        return False
    if setting("PP_SPEC_SOURCE", "auto") == "clauses":
        return True
    try:
        sys.path.insert(0, str(LIBEXEC))
        import shuush_caps

        return bool(shuush_caps.capabilities().get("caps", {}).get("take_clauses"))
    except Exception:  # noqa: BLE001 - no answer: the live words, as before
        return False


def speculate(take: str, take_dir: Path, rt: Path | None = None, poll_s: float = 0.05) -> int:
    rt = rt or runtime_dir()
    take_dir = Path(take_dir)
    if not take_dir.is_dir() or is_private(take_dir, rt) or _read(take_dir / "target_profile") == "command":
        return 0
    spec = Speculator(take, take_dir, rt)
    spec.background = True
    from_clauses = clauses_supported()
    if from_clauses:
        spec.hold_back = 0
        spec.from_clauses = True
        spec.state["source"] = "clauses"
    clauses_seen = False
    n_lines, line_at = 0, time.monotonic()
    settle_s = setting_int("PP_SPEC_CLAUSE_SETTLE_MS", 3500) / 1000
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
        if from_clauses:
            lines = read_clauses(take_dir)
            if lines is None and clauses_seen and recording:
                # The daemon removes a recording take's clauses when it turns
                # private: nothing cleaned from them may stay.
                with spec.lock:
                    spec.stop("private")
                break
            if lines is not None:
                clauses_seen = True
                if len(lines) != n_lines:
                    n_lines, line_at = len(lines), time.monotonic()
                if not (recording and time.monotonic() - line_at >= settle_s):
                    lines = lines[:-1]
                text = " ".join(lines)
                if lines and lines != spec.state.get("clauses"):
                    # What the stop checks the transcript against.
                    with spec.lock:
                        spec.state["clauses"] = lines
                        spec.save()
        else:
            try:
                if live.stat().st_mtime_ns >= since_ns:
                    text = _read(live)
            except OSError:
                pass
        # The key went up (the toggle marks it before it asks voxtype to
        # stop): look now, not after the release tail; and once more when
        # the daemon stops, if words came in the tail. Clauses have no such
        # look: the take's last words are not in them, and the stop cleans
        # them with the reused clauses as <draft>.
        if _read(rt / "current_capture") != take:
            break
        if text and not from_clauses and (not recording or key_released(take_dir)):
            spec.step(text, recording=False)
        if not recording:
            spec.wait(setting_int("PP_SPEC_BUDGET_MS", 4000) / 1000 + 2)
            return 0
        if text:
            spec.step(text, recording=True)
        if spec.state["stopped"] == "private":
            break
        time.sleep(poll_s)
    spec.wait(setting_int("PP_SPEC_BUDGET_MS", 4000) / 1000 + 2)
    return 0


def main(argv: list[str]) -> int:
    cmd = argv[1] if len(argv) > 1 else ""
    if cmd == "classify":
        return 0 if already_clean(sys.stdin.read(), mode=argv[2] if len(argv) > 2 else "default") else 1
    if cmd == "local-load" and len(argv) == 3:
        print(json.dumps(local_load(argv[2]), separators=(",", ":")))
        return 0
    if cmd == "prewarm-body" and len(argv) == 3:
        print(json.dumps({"model": argv[2], **local_load(argv[2])}, separators=(",", ":")))
        return 0
    if cmd == "spawn" and len(argv) == 4:
        if setting("PP_SPECULATIVE", "0") != "1":
            return 0
        return speculate(argv[2], Path(argv[3]))
    if cmd == "speculate" and len(argv) == 4:
        return speculate(argv[2], Path(argv[3]))
    if cmd == "stitch" and len(argv) >= 3:
        mode = argv[3] if len(argv) > 3 else "default"
        cls = argv[4] if len(argv) > 4 else ""
        report: dict = {}
        t0 = mono_ms()
        p = stitch(Path(argv[2]), os.environ.get("PPX_RAW", ""), mode, cls, report=report)
        if report and not is_private(Path(argv[2])):
            if not p:
                report["words_reused"] = 0
            record_spec_spans(Path(argv[2]), report, t0, mono_ms())
        if not p:
            return 1
        print(json.dumps(p, ensure_ascii=False))
        return 0
    print(__doc__.strip().splitlines()[-4:], file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
