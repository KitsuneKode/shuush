"""Sound clips in dictation (PP_SOUND_CLIPS=1, docs/sound-clips.md).

Synthetic audio only (numpy), fake desktop commands and a fake transcribe
socket: nothing here records, plays, types into a window or reaches the live
daemon. tests/eval/sound_clips_eval.py measures detection on a larger set.
"""
from __future__ import annotations

import json
import os
import socket
import stat
import subprocess
import sys
import threading
import time
import wave
from pathlib import Path

import numpy as np
import pytest

from test_dictation_pass import LIBEXEC, ROOT, _sandbox_env, _write_exec

sys.path.insert(0, str(LIBEXEC))
import shuush_sound_clips as sc  # noqa: E402

RATE = 16000


# ── synthetic takes ──────────────────────────────────────────────────────────


def voiced(sec: float, f0: float, rate: int = RATE, am: float = 0.0, formants=(500, 1500)) -> np.ndarray:
    t = np.arange(int(sec * rate)) / rate
    x = np.zeros_like(t)
    for k in range(1, 20):
        fk = k * f0
        if fk >= rate / 2:
            break
        x += sum(np.exp(-((fk - f) ** 2) / (2 * 300.0 ** 2)) for f in formants) * np.sin(2 * np.pi * fk * t)
    if am:
        x *= 0.55 + 0.45 * np.sin(2 * np.pi * am * t)
    env = np.minimum(1, np.minimum(t / 0.02, (t[-1] - t) / 0.03 + 1e-9))
    return (x / (np.abs(x).max() + 1e-9) * env).astype(np.float32)


def noise(sec: float, rng, lo=300.0, hi=2500.0, rate: int = RATE) -> np.ndarray:
    n = int(sec * rate)
    spec = np.fft.rfft(rng.standard_normal(n))
    f = np.fft.rfftfreq(n, 1 / rate)
    spec[(f < lo) | (f > hi)] = 0
    x = np.fft.irfft(spec, n)
    return (x / (np.abs(x).max() + 1e-9)).astype(np.float32)


def word_audio(rng, rate: int = RATE) -> np.ndarray:
    """A word-like burst: a consonant, a vowel, a consonant."""
    return np.concatenate([noise(0.04, rng, 2000, 6000, rate) * 0.3,
                           voiced(rng.uniform(0.14, 0.24), rng.uniform(110, 150), rate),
                           noise(0.03, rng, 1500, 5000, rate) * 0.25])


def build(parts, rate: int = RATE, seed: int = 3):
    """parts: words (str) and events ("growl", "breath", "cough", "pause");
    returns (audio, words with times, events with times)."""
    rng = np.random.default_rng(seed)
    out = [np.zeros(int(0.2 * rate), np.float32)]
    pos = len(out[0])
    words, events = [], []
    for p in parts:
        if p in ("growl", "breath", "cough", "pause"):
            lead = np.zeros(int(0.15 * rate), np.float32)
            x = {"growl": lambda: voiced(0.7, 85, rate, am=26, formants=(450, 1100)) * 0.8,
                 "breath": lambda: noise(0.5, rng, rate=rate) * np.hanning(int(0.5 * rate)).astype(np.float32) * 0.03,
                 "cough": lambda: noise(0.2, rng, 150, 5000, rate) * np.exp(-np.arange(int(0.2 * rate)) / (0.06 * rate)).astype(np.float32),
                 "pause": lambda: np.zeros(int(0.9 * rate), np.float32)}[p]()
            out += [lead, x, np.zeros(int(0.15 * rate), np.float32)]
            events.append({"kind": p, "start_ms": (pos + len(lead)) * 1000 // rate, "end_ms": (pos + len(lead) + len(x)) * 1000 // rate,
                           "after": len(words) - 1})
            pos += len(lead) + len(x) + int(0.15 * rate)
            continue
        x = word_audio(rng, rate) * (0.9 if p.lower().strip("!.,") != "bonk" else 1.0)
        words.append({"word": p, "start_ms": pos * 1000 // rate, "end_ms": (pos + len(x)) * 1000 // rate})
        gap = np.zeros(int(0.03 * rate), np.float32)
        out += [x, gap]
        pos += len(x) + len(gap)
    out.append(np.zeros(int(0.3 * rate), np.float32))
    y = np.concatenate(out) * 0.5
    y = y + (rng.standard_normal(len(y)) * 3e-4).astype(np.float32)
    return y.astype(np.float32), words, events


def write_wav(path: Path, x: np.ndarray, rate: int = RATE) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((np.clip(x, -1, 1) * 32767).astype("<i2").tobytes())


def timed(words):
    return [sc.Word(w["word"], w["start_ms"], w["end_ms"]) for w in words]


# ── the word rules ───────────────────────────────────────────────────────────


def test_sound_words_match_the_shared_list_the_pill_also_reads():
    cases = json.loads((ROOT / "tests/fixtures/sound-tokens.json").read_text())
    assert [(c["word"], sc.is_sound_token(c["word"], c["before"], c["after"])) for c in cases] == \
           [(c["word"], c["sound"]) for c in cases]


@pytest.mark.parametrize("word,before,after,sound", [
    ("grrrr", "like", "", True), ("Brrr.", "", "", True), ("krouuuu", "a", "", True), ("bonk,", "block,", "whenever", True),
    ("growl", "also", "when", False), ("banging", "always", "on", False), ("hmm", "", "", False), ("Ummm.", "", "", False),
    ("sooo", "is", "good", False), ("npm", "run", "", False), ("PR", "the", "", False), ("Mr.", "", "Smith", False),
])
def test_a_sound_word_is_told_from_an_ordinary_one(word, before, after, sound):
    assert sc.is_sound_token(word, before, after) is sound


# ── detection ────────────────────────────────────────────────────────────────


def test_a_growl_between_words_is_one_sound_after_the_word_before_it():
    y, words, events = build(["make", "the", "monster", "roar", "like", "growl", "and", "then", "hit", "it"])
    t = sc.track(y, RATE)
    spans = sc.detect(t, timed(words), "tdt", total_ms=len(y) * 1000 // RATE)
    assert len(spans) == 1
    sp, ev = spans[0], events[0]
    assert sp.kind == "gap" and sp.word_index == 4
    assert sp.start_ms <= ev["start_ms"] and sp.end_ms >= ev["end_ms"] - 50
    assert sp.ms >= sc.MIN_MS


@pytest.mark.parametrize("event", ["breath", "cough", "pause"])
def test_breaths_coughs_and_pauses_are_not_sounds(event):
    y, words, _ = build(["give", "me", "a", "second", event, "then", "run", "the", "tests"])
    spans = sc.detect(sc.track(y, RATE), timed(words), "tdt", total_ms=len(y) * 1000 // RATE)
    assert spans == []


def test_a_word_heard_as_a_sound_is_a_clip_named_by_its_spelling():
    y, words, _ = build(["whenever", "you", "block,", "Bonk!", "whenever", "you", "hit"])
    spans = sc.detect(sc.track(y, RATE), timed(words), "tdt", total_ms=len(y) * 1000 // RATE)
    assert [(s.kind, s.token, s.word_index) for s in spans] == [("token", "bonk", 3)]
    assert sc.names(spans) == ["bonk"]


def test_count_and_length_are_capped():
    y, words, _ = build(["a", "growl", "b", "growl", "c", "growl", "d"])
    t = sc.track(y, RATE)
    assert len(sc.detect(t, timed(words), "tdt", max_count=2)) == 2
    assert all(s.ms <= 300 for s in sc.detect(t, timed(words), "tdt", max_ms=300))


def test_without_word_times_the_estimate_still_finds_a_held_growl():
    y, words, events = build(["make", "the", "monster", "louder", "growl", "then", "run", "the", "tests", "again"], seed=5)
    t = sc.track(y, RATE)
    est = sc.estimate_words(t, sc.activity(t), " ".join(w["word"] for w in words))
    assert [w.word for w in est] == [w["word"] for w in words]
    spans = sc.detect(t, est, "aligned", total_ms=len(y) * 1000 // RATE)
    assert len(spans) == 1 and spans[0].start_ms <= events[0]["start_ms"] + 100


def test_names_are_sanitised_and_unique():
    spans = [sc.Span(0, 300, "token", "Bonk!"), sc.Span(400, 700, "token", "bonk"), sc.Span(800, 1100, "gap"),
             sc.Span(1200, 1500, "token", "Grrr…/../x"), sc.Span(1600, 1900, "gap")]
    assert sc.names(spans) == ["bonk", "bonk-2", "sound-1", "grrr-x", "sound-2"]


# ── placeholders ─────────────────────────────────────────────────────────────


def test_placeholders_survive_any_cleanup_rewording():
    raw = "whenever you block bonk whenever you hit um whenever you kick"
    clean = "Whenever you block, bonk, whenever you hit, whenever you kick."
    items = [{"kind": "token", "raw_index": 3, "render": "[bonk]"}, {"kind": "gap", "raw_index": 6, "render": "[kablow]"},
             {"kind": "gap", "raw_index": 10, "render": "[shpank]"}]
    assert sc.place(clean, raw, items) == "Whenever you block, [bonk], whenever you hit, [kablow] whenever you kick. [shpank]"


def test_a_sound_word_the_cleanup_dropped_comes_back_where_it_was():
    raw = "give me like a grrrr okay"
    assert sc.place("Give me, like, a, okay.", raw, [{"kind": "token", "raw_index": 4, "render": "[grrrr]"}]) == \
           "Give me, like, a, [grrrr] okay."
    assert sc.place("Okay then.", "grr okay then", [{"kind": "gap", "raw_index": -1, "render": "[sound-1]"}]) == \
           "[sound-1] Okay then."


def test_a_terminal_gets_the_clip_path_quoted():
    assert sc.render_for("path", "bonk", "/home/u/.local/share/shuush/clips/1/bonk.wav") == \
           "[bonk] /home/u/.local/share/shuush/clips/1/bonk.wav"
    assert sc.render_for("path", "bonk", "/home/my u/clips/bonk.wav") == "[bonk] '/home/my u/clips/bonk.wav'"
    assert sc.render_for("attach", "bonk", "/x/bonk.wav") == "[bonk]"


@pytest.mark.parametrize("cls,profile,dest", [("com.t3tools.t3code", "", "attach"), ("kitty", "", "path"),
                                               ("com.mitchellh.ghostty", "", "path"), ("firefox", "", "receipt"),
                                               ("", "terminal", "path"), ("slack", "chat", "receipt")])
def test_where_the_clips_go_follows_the_destination(cls, profile, dest):
    assert sc.destination(cls, profile) == dest


# ── privacy and storage ──────────────────────────────────────────────────────


@pytest.mark.parametrize("verdict,marker,wish,ok", [
    ("known:atspi", None, None, True), ("known:ime", None, '{"hide": false}', True),
    ("pending", None, None, False), ("unknown:no_tree", None, None, False), ("private", None, None, False), (None, None, None, False),
    ("known:atspi", "pp_private", None, False), ("known:atspi", "sensitive_field", None, False),
    ("known:atspi", None, '{"hide": true}', False), ("known:atspi", None, "{", False),
])
def test_clips_fail_closed(tmp_path, verdict, marker, wish, ok):
    rt = tmp_path / "voxtype"
    d = rt / "takes" / "7"
    d.mkdir(parents=True)
    if verdict:
        (d / "privacy").write_text(verdict)
    if marker == "pp_private":
        (d / "pp_private").touch()
    elif marker == "sensitive_field":
        (rt / "sensitive_field").touch()
    if wish is not None:
        (tmp_path / "kuwai").mkdir()
        (tmp_path / "kuwai/voxtype-pill.json").write_text(wish)
    assert sc.clips_allowed(d, rt)[0] is ok


def test_clips_keep_the_rate_are_normalised_faded_and_private(tmp_path):
    rate = 48000
    y, words, _ = build(["give", "me", "like", "growl", "please"], rate=rate)
    wav = tmp_path / "take.wav"
    write_wav(wav, y * 0.3, rate)
    x, r = sc.read_wav(wav)
    spans = sc.detect(sc.track(x, r), timed(words), "tdt", total_ms=len(x) * 1000 // r)
    det = {"audio": str(wav), "sounds": [{"name": "sound-1", "kind": s.kind, "start_ms": s.start_ms, "end_ms": s.end_ms,
                                          "raw_index": 2} for s in spans]}
    root = tmp_path / "clips"
    clips = sc.cut_clips(det, "42", root)
    assert len(clips) == 1
    path = Path(clips[0]["path"])
    assert stat.S_IMODE(root.stat().st_mode) == 0o700 and stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    with wave.open(str(path)) as w:
        assert (w.getframerate(), w.getsampwidth(), w.getnchannels()) == (rate, 2, 1)
        pcm = np.frombuffer(w.readframes(w.getnframes()), "<i2")
    assert 0.85 < np.abs(pcm).max() / 32767 < 0.9
    assert abs(int(pcm[0])) < 200 and abs(int(pcm[-1])) < 200


def test_retention_drops_old_takes_then_the_oldest_over_the_size_cap(tmp_path):
    root = tmp_path / "clips"
    now = time.time()
    for name, age_days, size in (("1", 9, 10), ("2", 3, 600_000), ("3", 2, 600_000), ("4", 0, 10)):
        d = root / name
        d.mkdir(parents=True)
        (d / "a.wav").write_bytes(b"x" * size)
        os.utime(d, (now - age_days * 86400, now - age_days * 86400))
    gone = sc.prune(root, days=7, max_mb=1, now=now, keep="2")
    assert gone == ["1", "3"]
    assert sorted(p.name for p in root.iterdir()) == ["2", "4"]


def test_the_clips_command_lists_and_clears_and_refuses_odd_names(tmp_path):
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "XDG_DATA_HOME": str(tmp_path / "data"),
           "XDG_CONFIG_HOME": str(tmp_path / "config"), "XDG_RUNTIME_DIR": str(tmp_path / "rt"), "LC_ALL": "C.UTF-8"}
    d = tmp_path / "data/shuush/clips/77"
    d.mkdir(parents=True)
    (d / "bonk.wav").write_bytes(b"RIFF")
    (tmp_path / "outside").mkdir()
    run = lambda *a: subprocess.run([sys.executable, "-I", str(LIBEXEC / "shuush_sound_clips.py"), *a], env=env,
                                    capture_output=True, text=True, timeout=10)
    listed = json.loads(run("list", "--json").stdout)
    assert listed[0]["take"] == "77" and listed[0]["clips"][0]["name"] == "bonk"
    assert run("path").stdout.strip() == str(tmp_path / "data/shuush/clips")
    assert run("clear", "../../outside").returncode != 0 and (tmp_path / "outside").is_dir()
    assert run("clear", "77").returncode == 0 and not d.exists()
    assert "No sound clips" in run("list").stdout


# ── word times from the daemon ───────────────────────────────────────────────


class FakeTranscribeSocket:
    """The fork's transcribe.sock: one JSON line each way."""

    def __init__(self, path: Path, replies):
        self.path, self.replies, self.requests = path, replies, []
        self.srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.srv.bind(str(path))
        self.srv.listen(4)
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def serve(self):
        while True:
            try:
                conn, _ = self.srv.accept()
            except OSError:
                return
            with conn:
                req = json.loads(conn.makefile().readline())
                self.requests.append(req)
                for line in self.replies(req):
                    conn.sendall((json.dumps(line) + "\n").encode())

    def close(self):
        self.srv.close()


def test_the_daemon_gives_word_times_when_idle_and_its_engine_is_learned(tmp_path):
    wav = tmp_path / "t.wav"
    write_wav(wav, np.zeros(1600, np.float32))

    def replies(req):
        if req["engine"] != "whisper":
            return [{"status": "rejected", "message": "the daemon transcribes with whisper, not parakeet"}]
        return [{"status": "accepted"}, {"status": "done", "transcript": {
            "text": "hi", "timing_source": "whisper", "words": [{"word": "hi", "start_ms": 0, "end_ms": 90}]}}]

    srv = FakeTranscribeSocket(tmp_path / "s.sock", replies)
    try:
        doc = sc.ask_daemon(wav, tmp_path / "s.sock", timeout=2)
    finally:
        srv.close()
    assert [r["engine"] for r in srv.requests] == ["parakeet", "whisper"]
    assert sc.words_from_json(doc) == ([sc.Word("hi", 0, 90)], "whisper")


def test_a_busy_daemon_is_never_replaced_by_loading_the_model(tmp_path, monkeypatch):
    wav = tmp_path / "t.wav"
    write_wav(wav, np.zeros(1600, np.float32))
    calls = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: calls.append(a) or None)
    srv = FakeTranscribeSocket(tmp_path / "s.sock", lambda req: [{"status": "busy", "message": "dictating"}])
    try:
        assert sc.ask_daemon(wav, tmp_path / "s.sock", timeout=1) is None
    finally:
        srv.close()
    assert sc.ask_daemon(wav, tmp_path / "missing.sock", timeout=0.3) is None
    assert calls == []


# ── through the cleanup ──────────────────────────────────────────────────────


@pytest.fixture
def box(tmp_path):
    commands = tmp_path / "bin"
    commands.mkdir()
    env = _sandbox_env(tmp_path, commands)
    fake = commands / "voxtype-fork"
    _write_exec(fake, (ROOT / "tests/fixtures/fake-voxtype").read_text() +
                "\n# Runtime protocol strings: VOXTYPE_TAKE_ID recovered.txt sensitive_field\n")
    env.update(SHUUSH_VOXTYPE_BIN=str(fake), FAKE_SCHEMA=str(ROOT / "tests/fixtures/schema-fork.json"),
               SHUUSH_TRANSCRIBE_SOCK=str(tmp_path / "no.sock"))
    for name in ("wpctl", "notify-send", "kuwai-notify", "wl-paste", "niri", "swaymsg", "qs", "kitten", "wtype", "setsid"):
        _write_exec(commands / name, "#!/bin/sh\nexit 1\n")
    _write_exec(commands / "hyprctl", '#!/bin/sh\n[ "$1" = activewindow ] && cat "$HOME/window"\n')
    _write_exec(commands / "wl-copy", '#!/bin/sh\ncat > "$HOME/copied"\n')
    _write_exec(commands / "voxtype", '#!/bin/sh\nprintf "%s\\n" "$*" >> "$HOME/commands"\n')
    (tmp_path / "home/window").write_text(json.dumps({"address": "0xa", "pid": 1, "class": "kitty"}))
    return env


def take_with_a_growl(tmp_path, box, *, privacy="known:atspi", cls=None):
    rt = tmp_path / "rt/voxtype"
    subprocess.run([str(LIBEXEC / "voxtype-toggle.sh"), "hold"], env=box, capture_output=True, timeout=15, check=True)
    take = (rt / "take_id").read_text().strip()
    d = rt / "takes" / take
    (d / "take_screen_ctx.json").write_text('{"password":false,"private":false,"known":"atspi"}')
    if privacy:
        (d / "privacy").write_text(privacy)
    (d / "claimed").touch()
    if cls:
        if cls not in ("kitty",):
            (d / "target_profile").unlink(missing_ok=True)
        tw = json.loads((d / "target_window").read_text())
        tw["class"] = cls
        (d / "target_window").write_text(json.dumps(tw))
        (tmp_path / "home/window").write_text(json.dumps({"address": tw.get("address", "0xa"), "pid": tw.get("pid", 1), "class": cls}))
    y, words, _ = build(["make", "the", "monster", "louder", "like", "growl", "and", "then", "run", "the", "tests"])
    (rt / "recent_takes").mkdir(exist_ok=True)
    write_wav(rt / "recent_takes" / f"{take}.wav", y)
    (d / "words.json").write_text(json.dumps({"timing_source": "tdt", "words": words}))
    raw = " ".join(w["word"] for w in words)
    return take, d, raw


def cleanup(box, take, raw, **extra):
    env = dict(box, VOXTYPE_TAKE_ID=take, SHUUSH_NO_ATSPI="1", **extra)
    return subprocess.run([str(LIBEXEC / "voxtype-postprocess.sh")], input=raw, env=env,
                          capture_output=True, text=True, timeout=30, check=True).stdout


def test_off_by_default_nothing_is_cut(tmp_path, box):
    (tmp_path / "config/voxtype/postprocess.env").write_text("PP_SCREEN_CONTEXT=0\nPP_KEEP_ON_CLIPBOARD=0\nPP_ORDER=offline\n")
    take, d, raw = take_with_a_growl(tmp_path, box)
    out = cleanup(box, take, raw)
    assert "[" not in out
    assert not (d / "sounds.json").exists() and not (tmp_path / "home/.local/share/shuush/clips").exists()


@pytest.mark.parametrize("cls,expect", [("firefox", "like [sound-1] and then"), ("kitty", "like [sound-1] /")])
def test_a_take_with_a_growl_gets_its_clip_and_placeholder(tmp_path, box, cls, expect):
    (tmp_path / "config/voxtype/postprocess.env").write_text(
        "PP_SCREEN_CONTEXT=0\nPP_KEEP_ON_CLIPBOARD=0\nPP_ORDER=offline\nPP_SOUND_CLIPS=1\n")
    take, d, raw = take_with_a_growl(tmp_path, box, cls=cls)
    out = cleanup(box, take, raw)
    clip = tmp_path / f"home/.local/share/shuush/clips/{take}/sound-1.wav"
    assert expect in out and clip.is_file()
    if cls == "kitty":
        assert str(clip) in out
    receipt = json.loads((tmp_path / "rt/voxtype/sound_clips.json").read_text())
    assert receipt["take"] == take and receipt["count"] == 1 and "text" not in receipt and "paths" not in receipt
    assert not (d / "sound_raw.txt").exists()


def test_the_placeholder_survives_a_cloud_cleanup_that_rewrites_the_words(tmp_path, box):
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class Endpoint(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.end_headers()
            body = {"choices": [{"message": {"content": "Make the monster louder, like and then run the tests."}}]}
            self.wfile.write(json.dumps(body).encode())

        def log_message(self, *_):
            pass

    server = HTTPServer(("127.0.0.1", 0), Endpoint)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        (tmp_path / "config/voxtype/postprocess.env").write_text(
            f"PP_SCREEN_CONTEXT=0\nPP_KEEP_ON_CLIPBOARD=0\nPP_ORDER=groq\nPP_GROQ_PROXY=http://127.0.0.1:{server.server_port}\n"
            "PP_SOUND_CLIPS=1\n")
        (tmp_path / "config/voxtype/secrets.env").write_text("GROQ_API_KEY=test\n")
        take, d, raw = take_with_a_growl(tmp_path, box, cls="firefox")
        out = cleanup(box, take, raw)
    finally:
        server.shutdown()
        server.server_close()
    assert "like [sound-1]" in out
    assert out.startswith("Make the monster louder")


@pytest.mark.parametrize("privacy", ["unknown:no_tree", "pending", None])
def test_a_take_whose_field_is_not_known_safe_keeps_its_words_and_drops_the_audio(tmp_path, box, privacy):
    (tmp_path / "config/voxtype/postprocess.env").write_text(
        "PP_SCREEN_CONTEXT=0\nPP_KEEP_ON_CLIPBOARD=0\nPP_ORDER=offline\nPP_SOUND_CLIPS=1\n")
    take, d, raw = take_with_a_growl(tmp_path, box, privacy=privacy, cls="firefox")
    out = cleanup(box, take, raw)
    assert "[" not in out and "monster" in out
    assert not (tmp_path / f"home/.local/share/shuush/clips/{take}").exists()


def test_placement_comes_after_speculation_and_the_gate(tmp_path):
    src = (LIBEXEC / "voxtype-postprocess.sh").read_text()
    body = src[src.index("\nemit() {"):src.index("\nemit_private() {")]
    assert body.index("speed_join") < body.index('"$GATE" finish') < body.index("smart_join\n") < body.index("sound_clips_place")
    assert body.index("sound_clips_place") < body.index('PP_NO_HISTORY:-0}" = 1 ]; then')


# ── attaching to an agent's composer ─────────────────────────────────────────


def attach_box(tmp_path, *, focused=True, private=False):
    commands = tmp_path / "bin"
    commands.mkdir()
    log = tmp_path / "log"
    _write_exec(commands / "wl-copy", f'#!/bin/sh\nprintf "copy %s\\n" "$*" >> {log}\ncat >> {log}\nprintf "\\n" >> {log}\n')
    _write_exec(commands / "wl-paste", '#!/bin/sh\n[ "$1" = --list-types ] && echo text/plain && exit 0\nprintf before\n')
    _write_exec(commands / "wtype", f'#!/bin/sh\nprintf "keys %s\\n" "$*" >> {log}\n')
    window = {"address": "0xt3" if focused else "0xother", "pid": 5, "class": "com.t3tools.t3code"}
    _write_exec(commands / "hyprctl", f"#!/bin/sh\necho '{json.dumps(window)}'\n")
    rt = tmp_path / "rt/voxtype"
    d = rt / "takes" / "9"
    d.mkdir(parents=True)
    (d / "privacy").write_text("private" if private else "known:ime")
    (d / "target_window").write_text(json.dumps({"address": "0xt3", "pid": 5, "class": "com.t3tools.t3code"}))
    clip = tmp_path / "clips/9/bonk.wav"
    clip.parent.mkdir(parents=True)
    clip.write_bytes(b"RIFF")
    (d / "sound_clips.json").write_text(json.dumps({"take": "9", "count": 1, "dest": "attach", "paths": [str(clip)],
                                                     "text": "Whenever you block, [bonk]"}))
    env = {"PATH": f"{commands}:/usr/bin:/bin", "HOME": str(tmp_path), "XDG_RUNTIME_DIR": str(tmp_path / "rt"),
           "XDG_CONFIG_HOME": str(tmp_path / "config"), "LC_ALL": "C.UTF-8"}
    return env, d, log, clip


def run_attach(env, d):
    code = ("import sys, json; sys.path.insert(0, sys.argv[1]); import shuush_deliver as dl; "
            "print(dl.attach_sound_clips(__import__('pathlib').Path(sys.argv[2]), json.loads(sys.argv[3]), {}, "
            "__import__('pathlib').Path(sys.argv[4])))")
    meta = json.dumps({"sounds": 1, "sound_dest": "attach"})
    return subprocess.run([sys.executable, "-I", "-c", code, str(LIBEXEC), str(d), meta, str(d.parent.parent)],
                          env=env, capture_output=True, text=True, timeout=20).stdout.strip()


def test_the_worker_attaches_the_clips_as_files_then_puts_the_text_back(tmp_path):
    env, d, log, clip = attach_box(tmp_path)
    assert run_attach(env, d) == "attached"
    lines = log.read_bytes().decode()
    assert f"copy --type text/uri-list\nfile://{clip}\r\n" in lines
    assert lines.index("text/uri-list") < lines.index("keys -M ctrl -k v -m ctrl") < lines.index("Whenever you block, [bonk]")


@pytest.mark.parametrize("focused,private,why", [(False, False, "focus_moved"), (True, True, "privacy_private")])
def test_no_attach_when_focus_moved_or_the_take_is_private(tmp_path, focused, private, why):
    env, d, log, _ = attach_box(tmp_path, focused=focused, private=private)
    assert run_attach(env, d) == why
    assert not log.exists()
