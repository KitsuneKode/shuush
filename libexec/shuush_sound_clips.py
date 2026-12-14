#!/usr/bin/env python3
"""Sound clips in dictation (PP_SOUND_CLIPS=1, off by default; docs/sound-clips.md).

A take can hold sounds that are not words: "give me like a… krouuu", "it
should growl, like grrrr", "whenever you block, bonk". After the take, each
such sound is cut from the take's own audio into a WAV clip, the text gets a
placeholder where it was made (`[bonk]`), and the clips go where the text went
(attached in an agent's composer, as paths in a terminal, a receipt elsewhere).

Detection (`detect`) compares the words' times with an energy track of the
take's audio:

- a span where the voice was loud and voiced but no word was heard (at least
  `MIN_MS`, gaps closer than `MERGE_MS` joined), and
- a word the recogniser spelled as a sound ("grrr", "bonk", "brrr", "pew"):
  sound words by their spelling (a consonant held, no vowel at all) or from a
  short list of onomatopoeia when they stand alone ("block, bonk, whenever").

Pauses, breaths, coughs and room noise are turned away by loudness against
the take's own speech, voicing (periodicity) and duration: a breath is quiet
and unvoiced, a cough short and mostly unvoiced, noise at the floor. This is a
heuristic: a long unvoiced hiss said on purpose can be missed, and a loud
voiced non-word (a sigh with voice, a hum) can be taken for a sound.
`tests/eval/sound_clips_eval.py` measures it.

Word times come from, in order: the take's `words.json` (`voxtype transcribe
--json --words` shape), the fork's warm-model socket (`transcribe.sock`,
spoken directly so a busy daemon is never replaced by loading the model
again: the daemon only answers while idle, i.e. with PP_DELIVERY=shuush),
or an estimate that spreads the heard words over the take's voiced islands.

Clips are never cut for a take whose field is not known to be safe (the
toggle's `privacy` verdict must be `known:*`), a private or sensitive field,
a shared screen (kuwai's pill wish says `hide`), or without the take's own
kept audio (the daemon keeps none for a field it could not vouch for).
Clips live in `$XDG_DATA_HOME/shuush/clips/<take>/` (folders 0700, files
0600) for `PP_SOUND_CLIPS_DAYS` days (7) within `PP_SOUND_CLIPS_MAX_MB` (200).
"""
from __future__ import annotations

import argparse
import dataclasses
import difflib
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import time
import unicodedata
import wave
from pathlib import Path

try:
    import numpy as np
except ImportError:  # pragma: no cover - numpy ships with shuush's other audio steps
    np = None

HOP_MS = 10
WIN_MS = 40
MIN_MS = 200
MERGE_MS = 150
PAD_MS = 60
VOICED = 0.4
COVER_MS = 40
DEFAULT_MAX = 6
DEFAULT_MAX_MS = 3000
DEFAULT_DAYS = 7
DEFAULT_MAX_MB = 200
PEAK = 0.891  # -1 dBFS
FADE_MS = 10
SOCKET_WAIT_S = 2.5
ESTIMATE_MAX_WORDS = 220
ESTIMATE_MAX_ISLANDS = 90

FILLERS = frozenset(
    "um umm uh uhh uhm erm er ah ahh eh oh ohh hmm hm mm mmm mhm uh-huh huh ha haha hah".split())
# Spellings that are only ever sounds, and words that are sounds only when
# said as one ("Bang!", "like, boom", "block, bonk, whenever").
PURE_SOUNDS = frozenset("""
bonk boink boing kaboom kablam kablooey kablow kablowie kapow kerplunk kerplop pew zoink whoosh swoosh woosh
whoomp thwack shpank ka-ching kaching bleep boop bloop vroom zing rawr ribbit oink woof meow brrt pfft psst
tsk yeet hiyah hyah ratatat rat-a-tat ding-dong ba-dum badum tsss bwah bwahaha nyoom zoop
""".split())
WORD_SOUNDS = frozenset("""
bang bam blam boom pow zap zoom thud thump thunk clunk clank clang clink crash smash splat splash plop drip
whack smack wham slap biff bop pop snap crunch chomp gulp hiss buzz honk beep ding dong ping toot tick tock
roar growl moo quack tweet whir whirr zip
""".split())
EMPHASIS = frozenset(
    "so no yes yeah yay oh ah wow cool nice please what why hey hi okay ok sure really very too go good "
    "soo noo yess heyy".split())
VOWELS = set("aeiouy")
VOWELLESS = re.compile(r"[bgkptv]r{2,}t?|s?h{2,}|sh{2,}|p?s{2,}t?|pf+t+|pf{2,}|tsk|ts{2,}|z{3,}|bz{2,}")
SOUND_LEADS = frozenset("like goes go went says say said".split())

TERMINAL_APPS = re.compile(
    r"^(?:kitty|ghostty|.*\.ghostty|alacritty|.*\.alacritty|foot|footclient|.*\.foot|wezterm|.*\.wezterm|"
    r"konsole|.*\.konsole|xterm|.*terminal.*|.*-term|tilix|.*\.tilix|terminator|ptyxis|.*\.ptyxis|kgx)$", re.I)
AGENT_APPS = re.compile(r"^(?:com\.t3tools\.t3code|t3[-_ ]?code.*)$", re.I)


# ── where things are ─────────────────────────────────────────────────────────


def runtime_dir() -> Path:
    return Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}") / "voxtype"


def clips_root() -> Path:
    override = os.environ.get("SHUUSH_CLIPS_DIR", "").strip()
    if override:
        return Path(override)
    data = os.environ.get("XDG_DATA_HOME", "").strip() or str(Path.home() / ".local/share")
    return Path(data) / "shuush" / "clips"


def env_int(env: dict, key: str, default: int, lo: int = 0, hi: int = 10**9) -> int:
    raw = str(env.get(key, "") or "").strip()
    try:
        return max(lo, min(hi, int(raw))) if raw else default
    except ValueError:
        return default


def load_env() -> dict[str, str]:
    """postprocess.env under the process environment (the environment wins)."""
    conf = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "voxtype" / "postprocess.env"
    vals: dict[str, str] = {}
    try:
        for line in conf.read_text(encoding="utf-8", errors="replace").splitlines():
            m = re.match(r"^\s*(?:export\s+)?(PP_SOUND_CLIPS[A-Z_]*|PP_KEEP_ON_CLIPBOARD|PP_PASTE_KEYS)=(.*)$", line)
            if m:
                v = m.group(2).strip()
                q = re.match(r"""^(["'])(.*?)\1""", v)
                vals[m.group(1)] = q.group(2) if q else v.split("#", 1)[0].strip()
    except OSError:
        pass
    vals.update({k: v for k, v in os.environ.items() if k.startswith("PP_")})
    return vals


def enabled(env: dict | None = None) -> bool:
    return str((env if env is not None else load_env()).get("PP_SOUND_CLIPS", "0")).strip() == "1"


# ── audio ────────────────────────────────────────────────────────────────────


def read_wav(path: Path):
    """(samples as float32 mono in [-1, 1], sample rate) of a 16-bit PCM WAV."""
    with wave.open(str(path), "rb") as w:
        ch, width, rate, n = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
        if width != 2 or rate <= 0 or ch < 1:
            raise ValueError("not 16-bit PCM")
        data = w.readframes(n)
    x = np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768.0
    if ch > 1:
        x = x[: len(x) - len(x) % ch].reshape(-1, ch).mean(axis=1)
    return x, rate


def write_wav(path: Path, x, rate: int) -> None:
    """16-bit mono WAV, created 0600 and never over an existing file."""
    pcm = (np.clip(x, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as fh, wave.open(fh, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)


@dataclasses.dataclass
class Track:
    """Per 10 ms frame: level (dB), periodicity (0..1), spectral flatness (0..1)."""
    db: object
    per: object
    flat: object
    hop_ms: int = HOP_MS

    @property
    def n(self) -> int:
        return len(self.db)


def track(x, rate: int) -> Track:
    hop = max(1, rate * HOP_MS // 1000)
    win = max(hop, rate * WIN_MS // 1000)
    if len(x) < win:
        z = np.zeros(0, dtype=np.float32)
        return Track(z, z, z)
    n = 1 + (len(x) - win) // hop
    idx = np.arange(win)[None, :] + hop * np.arange(n)[:, None]
    raw = x[idx]
    raw = raw - raw.mean(axis=1, keepdims=True)
    hann = np.hanning(win).astype(np.float32)
    frames = raw * hann[None, :]
    energy = (frames.astype(np.float64) ** 2).mean(axis=1)
    db = 10.0 * np.log10(energy + 1e-10)
    nfft = 1 << int(np.ceil(np.log2(2 * win)))
    spec = np.abs(np.fft.rfft(frames, n=nfft, axis=1)) ** 2
    ac = np.fft.irfft(spec, n=nfft, axis=1)
    # The window's own autocorrelation divided out (Boersma 1993), so a low
    # voice (a growl at 80 Hz, a long lag) is not read as less periodic.
    wac = np.fft.irfft(np.abs(np.fft.rfft(hann, n=nfft)) ** 2, n=nfft)
    lo, hi = max(1, rate // 500), min(win // 2, rate // 60)
    r0 = ac[:, :1] + 1e-12
    norm_ac = (ac[:, lo:hi] / r0) / (wac[lo:hi] / wac[0])[None, :]
    per = np.clip(norm_ac.max(axis=1), 0.0, 1.0)
    f_lo, f_hi = int(100 * nfft / rate), max(int(100 * nfft / rate) + 2, int(4000 * nfft / rate))
    band = spec[:, f_lo:f_hi] + 1e-12
    flat = np.exp(np.log(band).mean(axis=1)) / band.mean(axis=1)
    return Track(db.astype(np.float32), per.astype(np.float32), flat.astype(np.float32))


def runs(mask) -> list[tuple[int, int]]:
    """[start, end) frame runs where mask is true."""
    if len(mask) == 0:
        return []
    m = np.concatenate(([False], np.asarray(mask, dtype=bool), [False]))
    d = np.diff(m.astype(np.int8))
    return list(zip(np.flatnonzero(d == 1).tolist(), np.flatnonzero(d == -1).tolist()))


def levels(t: Track) -> tuple[float, float]:
    """(noise floor, speech level) in dB."""
    if t.n == 0:
        return -100.0, -100.0
    return float(np.percentile(t.db, 10)), float(np.percentile(t.db, 97))


def activity(t: Track, hole_ms: int = 60, blip_ms: int = 50):
    """Frames that hold sound above the take's own floor, small holes filled."""
    floor, level = levels(t)
    thr = max(floor + 9.0, level - 42.0)
    act = np.asarray(t.db > thr)
    for s, e in runs(~act):
        if s > 0 and e < t.n and (e - s) * t.hop_ms <= hole_ms:
            act[s:e] = True
    for s, e in runs(act):
        if (e - s) * t.hop_ms <= blip_ms:
            act[s:e] = False
    return act


# ── words ────────────────────────────────────────────────────────────────────


@dataclasses.dataclass
class Word:
    word: str
    start_ms: int
    end_ms: int


def norm(token: str) -> str:
    t = unicodedata.normalize("NFKD", token).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9'-]", "", t).strip("'-")


def syllables(token: str) -> int:
    t = norm(token)
    if not t:
        return 1
    if t.isdigit():
        return max(1, len(t))
    groups = re.findall(r"[aeiouy]+", t)
    n = len(groups) - (1 if t.endswith("e") and len(groups) > 1 and not t.endswith("le") else 0)
    return max(1, n)


def is_sound_token(token: str, before: str = "", after: str = "") -> bool:
    """Whether the recogniser's word is a sound, not a word: its spelling
    (a consonant held three times, no vowel at all) or a listed onomatopoeia
    that stands alone (punctuation around it, or after "like", "goes", …)."""
    raw = token.strip()
    t = norm(raw)
    letters = re.sub(r"[^a-z]", "", t)
    if len(letters) < 2 or t in FILLERS or re.fullmatch(r"h+m+|m+h*m*|u+h+m*|u+m+|a+h+|o+h+|e+h+|e+r+m*|h+a+(h+a+)*", letters):
        return False
    if re.search(r"([b-df-hj-np-tv-xz])\1\1", letters):
        return True
    if re.search(r"([aeiouy])\1\1\1", letters) and re.sub(r"(.)\1+", r"\1", letters) not in EMPHASIS:
        return True
    if VOWELLESS.fullmatch(letters):
        return True
    if letters in PURE_SOUNDS:
        return True
    if letters in WORD_SOUNDS:
        own_mark = bool(re.search(r"[!…]$", raw)) or (bool(re.search(r"[,.;:?]$", raw)) and (
            not before or bool(re.search(r"[!,.…?;:—-]$", before))))
        lead = norm(before) in SOUND_LEADS
        return own_mark or (lead and (not after or bool(re.search(r"[!,.…?;:]$", raw))))
    return False


def words_from_json(doc: dict) -> tuple[list[Word], str]:
    out = []
    for w in doc.get("words") or []:
        try:
            out.append(Word(str(w["word"]), int(w["start_ms"]), int(w["end_ms"])))
        except (KeyError, TypeError, ValueError):
            continue
    return out, str(doc.get("timing_source") or "")


def ask_daemon(wav: Path, sock: Path, timeout: float = SOCKET_WAIT_S) -> dict | None:
    """The take's words from the daemon's warm model, or None. Only an idle
    daemon answers; a busy one, an old one or none at all is never replaced by
    loading the model here."""
    engine = os.environ.get("SHUUSH_TRANSCRIBE_ENGINE", "parakeet")
    deadline = time.monotonic() + timeout
    for _ in range(2):
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(max(0.1, deadline - time.monotonic()))
                s.connect(str(sock))
                s.sendall((json.dumps({"v": 1, "path": str(wav.resolve()), "engine": engine}) + "\n").encode())
                buf = b""
                while time.monotonic() < deadline:
                    s.settimeout(max(0.05, deadline - time.monotonic()))
                    chunk = s.recv(65536)
                    if not chunk:
                        break
                    buf += chunk
                    while b"\n" in buf:
                        line, buf = buf.split(b"\n", 1)
                        reply = json.loads(line or b"{}")
                        status = reply.get("status")
                        if status == "accepted":
                            continue
                        if status == "done":
                            return reply.get("transcript") or None
                        m = re.search(r"transcribes with (\w[\w-]*), not", str(reply.get("message", "")))
                        if status == "rejected" and m and m.group(1) != engine:
                            engine = m.group(1)
                            raise _Retry
                        return None
                return None
        except _Retry:
            continue
        except (OSError, ValueError):
            return None
    return None


class _Retry(Exception):
    pass


def empty_weight(t: Track, s: int, e: int, level: float) -> float:
    """What leaving an island without words costs, per ms: cheap for one
    that is quiet (a breath), steady in level and voicing (a held growl, a
    glide, a hiss) and dear for one that changes like syllables do (speech
    turns voicing on and off ~10 times a second and swings in level)."""
    db = t.db[s:e]
    if float(np.median(db)) < level - 22:
        return 0.2
    v = t.per[s:e] > VOICED
    if len(v) >= 5:
        # a rough voice (a growl, a trill) flickers in and out of voicing
        # many times a second; syllables do so a few times
        v = np.convolve(v.astype(np.float32), np.ones(5, dtype=np.float32) / 5, mode="same") > 0.5
    trans = float(np.abs(np.diff(v.astype(np.int8))).sum()) / max(0.05, (e - s) * t.hop_ms / 1000)
    frac = float(v.mean())
    like = (trans < 5.0) + (float(np.std(db)) < 7.5) + (frac > 0.92 or frac < 0.1)
    return (1.6, 1.1, 0.45, 0.25)[like]


def estimate_words(t: Track, act, text: str) -> list[Word]:
    """Times for the heard words without a recogniser's: the words are laid
    over the take's voiced islands (runs of sound split at pauses) so each
    island's length matches its words' expected length, an island may hold
    none (a sound, a cough), and each island's words share it by syllables."""
    tokens = text.split()
    isl = [(s, e) for s, e in runs(act) if (e - s) * t.hop_ms >= 60]
    if not tokens or not isl or len(tokens) > ESTIMATE_MAX_WORDS or len(isl) > ESTIMATE_MAX_ISLANDS:
        return []
    exp = [60.0 + 70.0 * syllables(w) for w in tokens]
    cum = [0.0]
    for e in exp:
        cum.append(cum[-1] + e)
    dur = [(e - s) * t.hop_ms for s, e in isl]
    _, level = levels(t)
    empty_k = [empty_weight(t, s, e, level) for s, e in isl]
    # The speaking rate from the islands that sound like speech: one that
    # sounds like a sound would stretch it and pull words into itself.
    speechy = sum(d for d, k in zip(dur, empty_k) if k > 0.45) or sum(dur)
    scale = max(speechy, 0.9 * sum(dur)) / max(1.0, cum[-1])
    best = None
    for _ in range(3):
        n_i, n_w = len(isl), len(tokens)
        inf = float("inf")
        f = [[inf] * (n_w + 1) for _ in range(n_i + 1)]
        back = [[0] * (n_w + 1) for _ in range(n_i + 1)]
        f[0][0] = 0.0
        for i in range(1, n_i + 1):
            d = dur[i - 1]
            empty = d * empty_k[i - 1]
            held = d * max(0.0, 0.9 - empty_k[i - 1])
            cap = int(d / max(1.0, scale * 60.0)) + 2
            for j in range(0, n_w + 1):
                best_c, best_k = f[i - 1][j] + empty, j
                for k in range(max(0, j - cap), j):
                    if f[i - 1][k] == inf:
                        continue
                    want = scale * (cum[j] - cum[k])
                    c = f[i - 1][k] + abs(d - want) * (1.0 if want <= d else 1.6) + held
                    if c < best_c:
                        best_c, best_k = c, k
                f[i][j], back[i][j] = best_c, best_k
        if f[n_i][n_w] == inf:
            return []
        assign = []
        j = n_w
        for i in range(n_i, 0, -1):
            k = back[i][j]
            assign.append((i - 1, k, j))
            j = k
        assign.reverse()
        used = sum(dur[i] for i, k, j in assign if j > k)
        new = used / max(1.0, cum[-1])
        best = assign
        if abs(new - scale) < 0.01 * scale:
            break
        scale = new
    out: list[Word] = []
    for i, k, j in best or []:
        if j <= k:
            continue
        s, e = isl[i]
        t0, span = s * t.hop_ms, (e - s) * t.hop_ms
        total = cum[j] - cum[k]
        for w in range(k, j):
            a = t0 + span * (cum[w] - cum[k]) / total
            b = t0 + span * (cum[w + 1] - cum[k]) / total
            out.append(Word(tokens[w], int(a), int(b)))
    return out


# ── detection ────────────────────────────────────────────────────────────────


@dataclasses.dataclass
class Span:
    start_ms: int
    end_ms: int
    kind: str                # "gap" (no word heard) or "token" (heard as a sound word)
    token: str = ""          # the recogniser's spelling, for a name
    word_index: int = -1     # token: its word; gap: the word before it (-1: before all)
    score: float = 0.0

    @property
    def ms(self) -> int:
        return self.end_ms - self.start_ms


def judge(t: Track, s: int, e: int, level: float) -> tuple[bool, float]:
    """Whether frames [s, e) sound like a vocal sound rather than a breath,
    a cough, a pause or room noise; and how sure (0..1)."""
    ms = (e - s) * t.hop_ms
    if ms < MIN_MS:
        return False, 0.0
    db = t.db[s:e]
    loud = float(np.median(db))
    voiced = float(np.mean(t.per[s:e] > VOICED))
    flat = float(np.median(t.flat[s:e]))
    if loud < level - 20.0:
        return False, 0.0                       # a breath, room noise, a far voice
    if voiced >= 0.35:
        if ms < 450 and voiced < 0.5 and flat > 0.25:
            return False, 0.0                   # a cough: short, half noise
        return True, min(1.0, voiced + (loud - level + 20.0) / 40.0)
    if ms >= 350 and loud >= level - 12.0 and float(np.std(db)) < 6.0:
        return True, 0.4                        # a held hiss or "shhh", said on purpose
    return False, 0.0


def detect(t: Track, words: list[Word], timing: str, *, max_count: int = DEFAULT_MAX,
           max_ms: int = DEFAULT_MAX_MS, total_ms: int | None = None) -> list[Span]:
    if t.n == 0:
        return []
    total_ms = total_ms if total_ms is not None else t.n * t.hop_ms + WIN_MS
    floor, level = levels(t)
    spans: list[Span] = []
    sound_idx = set()
    for i, w in enumerate(words):
        before = words[i - 1].word if i > 0 else ""
        after = words[i + 1].word if i + 1 < len(words) else ""
        if is_sound_token(w.word, before, after):
            sound_idx.add(i)
            s, e = w.start_ms, max(w.end_ms, w.start_ms + 1)
            fs, fe = s // t.hop_ms, max(s // t.hop_ms + 1, e // t.hop_ms)
            loud = float(np.median(t.db[fs:fe])) if fe <= t.n and fe > fs else level
            if loud >= max(floor + 6.0, level - 30.0):
                spans.append(Span(s, e, "token", norm(w.word), i, 0.9))
    if timing in ("tdt", "rnnt", "whisper", "aligned", "words"):
        act = activity(t)
        covered = np.zeros(t.n, dtype=bool)
        for i, w in enumerate(words):
            if i in sound_idx:
                continue
            a = max(0, (w.start_ms - COVER_MS) // t.hop_ms)
            b = min(t.n, (w.end_ms + COVER_MS) // t.hop_ms + 1)
            covered[a:b] = True
        cand = act & ~covered
        merged: list[list[int]] = []
        for s, e in runs(cand):
            if merged and (s - merged[-1][1]) * t.hop_ms < MERGE_MS and not covered[merged[-1][1]:s].any():
                merged[-1][1] = e
            else:
                merged.append([s, e])
        for s, e in merged:
            ok, score = judge(t, s, e, level)
            # Estimated word times can leave a spoken island empty: there a
            # gap must also sound like a sound (steady, not syllables).
            if not ok or (timing == "aligned" and empty_weight(t, s, e, level) > 0.25):
                continue
            start, end = s * t.hop_ms, e * t.hop_ms
            before = -1
            for i, w in enumerate(words):
                if w.end_ms <= start + COVER_MS:
                    before = i
            if any(sp.kind == "token" and sp.start_ms < end + MERGE_MS and sp.end_ms > start - MERGE_MS for sp in spans):
                for sp in spans:
                    if sp.kind == "token" and sp.start_ms < end + MERGE_MS and sp.end_ms > start - MERGE_MS:
                        sp.start_ms, sp.end_ms = min(sp.start_ms, start), max(sp.end_ms, end)
                continue
            spans.append(Span(start, end, "gap", "", before, score))
    spans.sort(key=lambda sp: sp.start_ms)
    out: list[Span] = []
    for sp in spans:
        sp.start_ms = max(0, sp.start_ms - PAD_MS)
        sp.end_ms = min(total_ms, sp.end_ms + PAD_MS)
        if sp.ms < MIN_MS:
            grow = (MIN_MS - sp.ms + 1) // 2
            sp.start_ms, sp.end_ms = max(0, sp.start_ms - grow), min(total_ms, sp.end_ms + grow)
        if sp.ms < MIN_MS - PAD_MS:
            continue
        if sp.ms > max_ms:
            sp.end_ms = sp.start_ms + max_ms
        out.append(sp)
    return out[:max_count]


# ── names and text ───────────────────────────────────────────────────────────


def slug(token: str) -> str:
    t = unicodedata.normalize("NFKD", token).encode("ascii", "ignore").decode().lower()
    t = re.sub(r"[^a-z0-9-]+", "-", t)
    t = re.sub(r"-{2,}", "-", t).strip("-")
    return t[:32].strip("-")


def names(spans: list[Span]) -> list[str]:
    out, seen, n = [], set(), 0
    for sp in spans:
        base = slug(sp.token) if sp.token else ""
        if not base:
            n += 1
            base = f"sound-{n}"
        name, k = base, 2
        while name in seen:
            name, k = f"{base}-{k}", k + 1
        seen.add(name)
        out.append(name)
    return out


def map_indices(src: list[str], dst: list[str]) -> dict[int, int]:
    """src word index -> dst word index, for words the two texts share (and
    same-length rewrites, word for word)."""
    a, b = [norm(w) for w in src], [norm(w) for w in dst]
    out: dict[int, int] = {}
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag == "equal" or (tag == "replace" and i2 - i1 == j2 - j1):
            for k in range(i2 - i1):
                out[i1 + k] = j1 + k
    return out


def place(text: str, raw: str, items: list[dict]) -> str:
    """The cleaned text with each sound's placeholder where it was said.
    `items`: {"kind", "raw_index", "render"} with raw_index a word of the raw
    transcript (a token's own word, or the word a gap follows; -1: the start).
    Placed after the gate and every cleanup path, so no model or rule can
    paraphrase, drop or move a placeholder."""
    raw_words = raw.split()
    toks = [(m.start(), m.end(), m.group()) for m in re.finditer(r"\S+", text)]
    mapping = map_indices(raw_words, [t[2] for t in toks])
    edits: list[tuple[int, int, str]] = []
    for it in items:
        ri, render = int(it.get("raw_index", -1)), str(it["render"])
        if it.get("kind") == "token" and ri in mapping:
            s, e, tok = toks[mapping[ri]]
            core = re.search(r"[\w'-]+(?:[\w'-]+)*", tok)
            if core:
                edits.append((s + core.start(), s + core.end(), render))
                continue
        prev = max((mapping[k] for k in mapping if k <= (ri - 1 if it.get("kind") == "token" else ri)), default=None)
        if prev is not None:
            pos = toks[prev][1]
            edits.append((pos, pos, " " + render))
        else:
            nxt = min((mapping[k] for k in mapping if k > ri), default=None)
            if nxt is not None:
                pos = toks[nxt][0]
                edits.append((pos, pos, render + " "))
            elif toks:
                edits.append((toks[-1][1], toks[-1][1], " " + render))
            else:
                edits.append((0, 0, render))
    for s, e, rep in sorted(edits, key=lambda x: (x[0], x[1]), reverse=True):
        text = text[:s] + rep + text[e:]
    return text


def to_raw_index(span: Span, source_words: list[Word], raw: str) -> int:
    if span.word_index < 0:
        return -1
    mapping = map_indices([w.word for w in source_words], raw.split())
    if span.word_index in mapping:
        return mapping[span.word_index]
    earlier = [mapping[k] for k in mapping if k < span.word_index]
    return max(earlier) if earlier else -1


# ── privacy, destination, storage ────────────────────────────────────────────


def clips_allowed(take_dir: Path, rt: Path | None = None) -> tuple[bool, str]:
    """Fail closed: only a take whose field the toggle knew to be safe, with
    no private or sensitive marker, while the screen is not being shared."""
    rt = rt or runtime_dir()
    try:
        verdict = (take_dir / "privacy").read_text(encoding="utf-8").strip()
    except OSError:
        verdict = ""
    if not verdict.startswith("known"):
        return False, "privacy_" + (verdict.split(":", 1)[0] or "none")
    if (take_dir / "pp_private").exists() or (rt / "sensitive_field").exists() or (take_dir / "sensitive_field").exists():
        return False, "private"
    pill = rt.parent / "kuwai" / "voxtype-pill.json"
    if pill.exists():
        try:
            wish = json.loads(pill.read_text(encoding="utf-8") or "{}")
        except (OSError, ValueError):
            return False, "share_unknown"
        if not isinstance(wish, dict) or wish.get("hide") is not False and wish.get("hide") is not None:
            return False, "screen_shared"
    return True, ""


def destination(app_class: str, profile: str = "", mode: str = "") -> str:
    """attach (an agent's composer that takes files), path (a terminal), or
    receipt (anything else)."""
    cls = (app_class or "").strip()
    if AGENT_APPS.match(cls):
        return "attach"
    if TERMINAL_APPS.match(cls) or profile == "terminal" or mode == "terminal":
        return "path"
    return "receipt"


def private_dir(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path, 0o700)


def prune(root: Path | None = None, *, days: int = DEFAULT_DAYS, max_mb: int = DEFAULT_MAX_MB,
          now: float | None = None, keep: str = "") -> list[str]:
    """Remove takes older than `days`, then the oldest until the rest fit in
    `max_mb`; never the take `keep`. Returns the removed take ids."""
    root = root or clips_root()
    now = time.time() if now is None else now
    if not root.is_dir():
        return []
    takes = []
    for d in root.iterdir():
        if d.is_dir() and not d.is_symlink() and re.fullmatch(r"[0-9A-Za-z-]{1,64}", d.name):
            size = sum(f.stat().st_size for f in d.iterdir() if f.is_file() and not f.is_symlink())
            takes.append((d.stat().st_mtime, d, size))
    takes.sort(key=lambda x: x[0])
    removed = []
    total = sum(t[2] for t in takes)
    for mtime, d, size in takes:
        old = days > 0 and now - mtime > days * 86400
        over = max_mb > 0 and total > max_mb * 1024 * 1024
        if d.name != keep and (old or over):
            shutil.rmtree(d, ignore_errors=True)
            total -= size
            removed.append(d.name)
    return removed


def take_audio(take_dir: Path, take: str, rt: Path) -> Path | None:
    """The take's own audio, never another take's (last_take.wav is whichever
    take ended last)."""
    for p in (take_dir / "audio.wav", take_dir / "take.wav", rt / "recent_takes" / f"{take}.wav"):
        if p.is_file() and not p.is_symlink() and p.stat().st_size > 44:
            return p
    return None


# ── the steps ────────────────────────────────────────────────────────────────


def run_detect(take_dir: Path, take: str, raw: str, rt: Path, env: dict) -> dict:
    """Find the take's sounds; their spans and raw-word positions go to the
    take's sounds.json (runtime, 0600). No clip is cut here."""
    result: dict = {"take": take, "sounds": [], "why": ""}
    if np is None:
        result["why"] = "no_numpy"
        return result
    wav = take_audio(take_dir, take, rt)
    if wav is None:
        result["why"] = "no_audio"
        return result
    try:
        x, rate = read_wav(wav)
    except (OSError, ValueError, wave.Error, EOFError):
        result["why"] = "bad_audio"
        return result
    t = track(x, rate)
    words, timing = [], ""
    wj = take_dir / "words.json"
    if wj.is_file():
        try:
            words, timing = words_from_json(json.loads(wj.read_text(encoding="utf-8")))
            timing = timing or "words"
        except (OSError, ValueError):
            words = []
    if not words and env.get("PP_SOUND_CLIPS_DAEMON", "1") != "0":
        sock = Path(os.environ.get("SHUUSH_TRANSCRIBE_SOCK") or rt / "transcribe.sock")
        if sock.exists():
            doc = ask_daemon(wav, sock, env_int(env, "PP_SOUND_CLIPS_DAEMON_MS", 2500, 200, 10000) / 1000)
            if doc:
                words, timing = words_from_json(doc)
    if not words or timing == "estimated":
        words = estimate_words(t, activity(t), raw)
        timing = "aligned" if words else ""
    spans = detect(t, words, timing, max_count=env_int(env, "PP_SOUND_CLIPS_MAX", DEFAULT_MAX, 0, 20),
                   max_ms=env_int(env, "PP_SOUND_CLIPS_MAX_MS", DEFAULT_MAX_MS, 300, 15000),
                   total_ms=int(len(x) * 1000 / rate))
    for sp, name in zip(spans, names(spans)):
        result["sounds"].append({
            "name": name, "kind": sp.kind, "start_ms": sp.start_ms, "end_ms": sp.end_ms,
            "raw_index": to_raw_index(sp, words, raw), "score": round(sp.score, 2),
            "peaks": peaks(x, rate, sp),
        })
    result.update(timing=timing, audio=str(wav), rate=rate)
    return result


def peaks(x, rate: int, sp: Span, n: int = 8) -> list[int]:
    """The clip's loudness in `n` steps (0..7), for the pill's waveform chip."""
    seg = x[int(sp.start_ms * rate / 1000): int(sp.end_ms * rate / 1000)]
    if len(seg) < n:
        return [0] * n
    parts = np.array_split(np.abs(seg), n)
    lv = np.array([float(p.max()) for p in parts])
    top = float(lv.max()) or 1.0
    return [int(round(7 * v / top)) for v in lv]


def cut_clips(det: dict, take: str, root: Path) -> list[dict]:
    x, rate = read_wav(Path(det["audio"]))
    private_dir(root)
    folder = root / take
    if folder.exists():
        shutil.rmtree(folder, ignore_errors=True)
    private_dir(folder)
    fade = max(1, rate * FADE_MS // 1000)
    out = []
    for s in det["sounds"]:
        seg = x[int(s["start_ms"] * rate / 1000): int(s["end_ms"] * rate / 1000)].astype(np.float32).copy()
        if len(seg) < 2 * fade:
            continue
        top = float(np.abs(seg).max())
        if top > 0:
            seg *= PEAK / top
        ramp = np.linspace(0.0, 1.0, fade, dtype=np.float32)
        seg[:fade] *= ramp
        seg[-fade:] *= ramp[::-1]
        path = folder / f"{s['name']}.wav"
        write_wav(path, seg, rate)
        out.append(dict(s, path=str(path)))
    return out


def render_for(dest: str, name: str, path: str) -> str:
    ph = f"[{name}]"
    if dest == "path":
        return f"{ph} {shlex.quote(path)}"
    return ph


def run_apply(text: str, take_dir: Path, take: str, raw: str, rt: Path, env: dict, *,
              app_class: str, profile: str, mode: str) -> tuple[str, dict]:
    """The text with its placeholders, and the receipt (sound_clips.json in
    the take and the runtime folder: what the pill and the attach step read)."""
    receipt = {"take": take, "count": 0, "dest": "", "folder": "", "names": [], "why": "", "at_ms": int(time.time() * 1000)}
    allowed, why = clips_allowed(take_dir, rt)
    if not allowed:
        receipt["why"] = why
        return text, receipt
    try:
        det = json.loads((take_dir / "sounds.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        det = {"why": "not_detected"}
    if not det.get("sounds") or det.get("take") != take:
        receipt["why"] = det.get("why") or "none"
        return text, receipt
    root = clips_root()
    prune(root, days=env_int(env, "PP_SOUND_CLIPS_DAYS", DEFAULT_DAYS), max_mb=env_int(env, "PP_SOUND_CLIPS_MAX_MB", DEFAULT_MAX_MB), keep=take)
    try:
        clips = cut_clips(det, take, root)
    except (OSError, ValueError, wave.Error, EOFError):
        receipt["why"] = "cut_failed"
        return text, receipt
    if not clips:
        receipt["why"] = "none"
        return text, receipt
    dest = destination(app_class, profile, mode)
    if dest == "attach" and env.get("PP_SOUND_CLIPS_AGENT", "attach") == "path":
        dest = "path"
    items = [{"kind": c["kind"], "raw_index": c["raw_index"], "render": render_for(dest, c["name"], c["path"])} for c in clips]
    text = place(text, raw, items)
    receipt.update(count=len(clips), dest=dest, folder=str(root / take), names=[c["name"] for c in clips],
                   paths=[c["path"] for c in clips], peaks=[c.get("peaks", []) for c in clips],
                   positions=[c["raw_index"] for c in clips])
    return text, receipt


def write_receipt(receipt: dict, take_dir: Path, rt: Path) -> None:
    """The take's copy keeps the text for the attach step's clipboard; the
    runtime copy (what the pill reads) carries counts, names and shapes only."""
    pill = {k: v for k, v in receipt.items() if k not in ("text", "paths", "folder")}
    for dest, doc in ((take_dir / "sound_clips.json", receipt), (rt / "sound_clips.json", pill)):
        data = json.dumps(doc, separators=(",", ":"))
        try:
            tmp = dest.with_name(dest.name + f".tmp.{os.getpid()}")
            fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(data)
            os.replace(tmp, dest)
        except OSError:
            pass


def uri_list(paths: list[str]) -> bytes:
    from urllib.parse import quote
    return "".join("file://" + quote(p) + "\r\n" for p in paths).encode()


def attach(take_dir: Path, rt: Path, env: dict, *, wait_s: float = 25.0) -> str:
    """Put the take's clips into the agent's composer: once the take's text
    is in (the daemon left "transcribing"; the worker calls this after its own
    insert), and only while the take's own window and field still have focus.
    The clipboard holds the files alone (text/uri-list, no text/plain, so T3
    Code's composer takes them as file attachments rather than text), the
    paste keys go to the window, then the clipboard gets the take's text (the
    PP_KEEP_ON_CLIPBOARD default) or what was there before."""
    import shuush_deliver as deliver
    try:
        receipt = json.loads((take_dir / "sound_clips.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "no_receipt"
    if receipt.get("dest") != "attach" or not receipt.get("paths"):
        return "not_attach"
    ok, why = clips_allowed(take_dir, rt)
    if not ok:
        return why
    paths = [p for p in receipt["paths"] if Path(p).is_file() and not Path(p).is_symlink()]
    if not paths:
        return "gone"
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        try:
            state = (rt / "state").read_text(encoding="utf-8").strip()
        except OSError:
            state = ""
        if state != "transcribing":
            break
        time.sleep(0.05)
    if not deliver.target_still_focused(take_dir, tagged=True):
        return "focus_moved"
    status, old, old_mime = deliver.snapshot_clipboard()
    if status == "secret":
        return "clipboard_secret"
    if not deliver.wl_copy_bytes(uri_list(paths), "text/uri-list"):
        return "clipboard_failed"
    time.sleep(0.08)
    combo = deliver.resolve_paste_keys(env, "agent", deliver.read_voxtype_toml())
    sent, _err = deliver.send_paste_keys(combo, env)
    time.sleep(env_int(env, "PP_SOUND_CLIPS_RESTORE_MS", 350, 50, 5000) / 1000)
    text = str(receipt.get("text") or "")
    if env.get("PP_KEEP_ON_CLIPBOARD", "1") != "0" and text:
        deliver.record_self_clipboard_hash(rt, text)
        deliver.wl_copy_text(text)
    elif status == "ok" and old is not None:
        deliver.wl_copy_bytes(old, old_mime)
    else:
        deliver.wl_clear()
    return "attached" if sent else "keys_failed"


def notify_receipt(receipt: dict) -> None:
    n = int(receipt.get("count") or 0)
    if n <= 0 or receipt.get("dest") != "receipt":
        return
    title = f"{n} sound{'s' if n != 1 else ''} saved"
    body = str(receipt.get("folder") or "")
    nbin = Path(os.environ.get("KUWAI_ROOT") or Path.home() / ".local/share/kuwai") / "bin/kuwai-notify"
    cmd = [str(nbin)] if os.access(nbin, os.X_OK) else ["notify-send"] if shutil.which("notify-send") else []
    if cmd:
        try:
            subprocess.Popen(cmd + ["-a", "Shuush", "-i", "audio-x-generic", title, body], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        except OSError:
            pass


# ── shuush clips ─────────────────────────────────────────────────────────────


def list_clips(root: Path | None = None) -> list[dict]:
    root = root or clips_root()
    out = []
    if not root.is_dir():
        return out
    for d in sorted((p for p in root.iterdir() if p.is_dir() and not p.is_symlink()), key=lambda p: p.stat().st_mtime, reverse=True):
        files = sorted(f for f in d.iterdir() if f.suffix == ".wav" and f.is_file())
        out.append({"take": d.name, "at": int(d.stat().st_mtime), "folder": str(d),
                    "clips": [{"name": f.stem, "path": str(f), "bytes": f.stat().st_size} for f in files]})
    return out


def cli(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="shuush clips", description="Sound clips cut from dictation (PP_SOUND_CLIPS=1).")
    sub = ap.add_subparsers(dest="cmd")
    ls = sub.add_parser("list", help="Takes with clips, newest first")
    ls.add_argument("--json", action="store_true")
    op = sub.add_parser("open", help="Open the clips folder (or one take's)")
    op.add_argument("take", nargs="?")
    cl = sub.add_parser("clear", help="Delete every clip (or one take's)")
    cl.add_argument("take", nargs="?")
    sub.add_parser("prune", help="Apply the retention limits now")
    sub.add_parser("path", help="Print the clips folder")
    det = sub.add_parser("detect")
    det.add_argument("--take-dir", required=True)
    det.add_argument("--take", required=True)
    det.add_argument("--raw-file")
    apl = sub.add_parser("apply")
    apl.add_argument("--take-dir", required=True)
    apl.add_argument("--take", required=True)
    apl.add_argument("--raw-file", required=True)
    apl.add_argument("--app-class", default="")
    apl.add_argument("--profile", default="")
    apl.add_argument("--mode", default="")
    att = sub.add_parser("attach")
    att.add_argument("--take-dir", required=True)
    args = ap.parse_args(argv)
    env = load_env()
    root = clips_root()
    rt = runtime_dir()
    if args.cmd in (None, "list"):
        rows = list_clips(root)
        if getattr(args, "json", False):
            print(json.dumps(rows))
        elif not rows:
            print("No sound clips." + ("" if enabled(env) else " Sound clips are off (PP_SOUND_CLIPS=1 turns them on)."))
        else:
            for r in rows:
                stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(r["at"]))
                print(f"{stamp}  {r['take']}  " + " ".join(c["name"] + ".wav" for c in r["clips"]))
            print(f"\n{root}")
        return 0
    if args.cmd == "path":
        print(root)
        return 0
    if args.cmd == "open":
        target = root / args.take if args.take else root
        if args.take and not re.fullmatch(r"[0-9A-Za-z-]{1,64}", args.take):
            print("No such take.", file=sys.stderr)
            return 2
        private_dir(root)
        if not target.is_dir():
            print("No such take.", file=sys.stderr)
            return 1
        opener = shutil.which("xdg-open") or shutil.which("gio")
        if not opener:
            print(target)
            return 0
        cmd = [opener, str(target)] if opener.endswith("xdg-open") else [opener, "open", str(target)]
        subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        return 0
    if args.cmd == "clear":
        if args.take:
            if not re.fullmatch(r"[0-9A-Za-z-]{1,64}", args.take) or not (root / args.take).is_dir():
                print("No such take.", file=sys.stderr)
                return 1
            shutil.rmtree(root / args.take)
            print("Deleted 1 take's clips.")
            return 0
        n = len(list_clips(root))
        if root.is_dir():
            for d in root.iterdir():
                if d.is_dir() and not d.is_symlink():
                    shutil.rmtree(d, ignore_errors=True)
        print(f"Deleted {n} take{'s' if n != 1 else ''}' clips." if n else "No sound clips.")
        return 0
    if args.cmd == "prune":
        gone = prune(root, days=env_int(env, "PP_SOUND_CLIPS_DAYS", DEFAULT_DAYS), max_mb=env_int(env, "PP_SOUND_CLIPS_MAX_MB", DEFAULT_MAX_MB))
        print(f"Removed {len(gone)} take{'s' if len(gone) != 1 else ''}.")
        return 0
    take_dir = Path(args.take_dir)
    if args.cmd == "attach":
        print(attach(take_dir, rt, env))
        return 0
    if not re.fullmatch(r"[0-9]{1,40}", args.take) or not take_dir.is_dir():
        if args.cmd == "apply":
            sys.stdout.write(sys.stdin.read())
        return 0
    raw = Path(args.raw_file).read_text(encoding="utf-8") if args.raw_file else ""
    if args.cmd == "detect":
        res = run_detect(take_dir, args.take, raw, rt, env)
        tmp = take_dir / f"sounds.json.tmp.{os.getpid()}"
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(res, fh)
        os.replace(tmp, take_dir / "sounds.json")
        return 0
    text = sys.stdin.read()
    try:
        out, receipt = run_apply(text, take_dir, args.take, raw, rt, env,
                                 app_class=args.app_class, profile=args.profile, mode=args.mode)
    except Exception:  # never lose the take's words to a clip
        out, receipt = text, {"take": args.take, "count": 0, "why": "error"}
    receipt["text"] = out if receipt.get("dest") == "attach" else ""
    write_receipt(receipt, take_dir, rt)
    notify_receipt(receipt)
    sys.stdout.write(out)
    return 0


def main(argv: list[str] | None = None) -> int:
    return cli(sys.argv[1:] if argv is None else argv)


if __name__ == "__main__":
    raise SystemExit(main())
