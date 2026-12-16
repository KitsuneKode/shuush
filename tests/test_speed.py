"""Speed paths: skipping clean takes, speculative cleanup and its stitch,
the proxy pool. Only disposable directories, fake commands and a loopback
provider; nothing here reaches the live session or a real model."""
import json
import random
import re
import shutil
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from test_dictation_pass import LIBEXEC, ROOT, _load_module, _sandbox_env, _write_exec

sp = _load_module("shuush_speed", LIBEXEC / "shuush_speed.py")


# ── A cleanup that works sentence by sentence ──────────────────────────────
# What a model does to each sentence on its own: fillers out, a capital, an
# ending. It knows where SENTENCES end, so it can punctuate a transcript that
# came without punctuation (most do). A chunk that ends mid-sentence comes
# back with that piece as a last "sentence", the way a model cuts it off.
# With it, one cleanup of the whole take and the stitched speculative cleanup
# must give the same text.

FILLER = re.compile(r"\b(um|uh)\b,?\s*", re.I)

SENTENCES = [
    "So um we need to fix the login page today.",
    "The button does not respond on mobile.",
    "uh the signup form loses its state when you go back.",
    "Can you check the session cookie as well?",
    "Also the footer links point to the old domain.",
    "Let me know when it is done.",
    "I think the cache is the problem here.",
    "We should add a test for the redirect.",
]


def clean_sentence(s: str) -> str:
    s = FILLER.sub("", s).strip()
    if not s:
        return ""
    s = s[0].upper() + s[1:]
    return s if s[-1] in ".?!" else s + "."


def words_of(text: str) -> list[str]:
    return [w for w in sp.keys(text) if w not in ("um", "uh")]


KNOWN = [(words_of(s), clean_sentence(s)) for s in SENTENCES]
KNOWN += [(words_of(s.replace("old domain", "new domain")), clean_sentence(s.replace("old domain", "new domain")))
          for s in SENTENCES if "old domain" in s]
KNOWN += [(words_of(s.replace("login page", "logout page")), clean_sentence(s.replace("login page", "logout page")))
          for s in SENTENCES if "login page" in s]


def one_shot(text: str) -> str:
    words = words_of(text)
    out, i = [], 0
    while i < len(words):
        for k, cleaned in sorted(KNOWN, key=lambda kc: -len(kc[0])):
            if words[i:i + len(k)] == k:
                out.append(cleaned)
                i += len(k)
                break
        else:
            out.append(clean_sentence(" ".join(words[i:])))
            break
    return " ".join(out)


def fake_segment(seg, draft):
    return one_shot(seg["raw"]), "groq"


def plain(take: str) -> str:
    """The transcript as Parakeet usually gives it: no punctuation, lowercase."""
    return re.sub(r"[.,?!]", "", take).lower()


def speak(spec, take: str, clock, step_ms=180, pause_ms=0, revise=None):
    """Feed a take word by word, as Parakeet's live text grows, then stop."""
    live = ""
    for n, word in enumerate(take.split(" ")):
        live = (live + " " + word).strip()
        if revise and n == revise[0]:
            live = live.replace(revise[1], revise[2])
        clock[0] += step_ms
        spec.step(live, True)
    if pause_ms:
        clock[0] += pause_ms
        spec.step(live, True)
    clock[0] += 50
    spec.step(live, False)
    return live


def stitched(final: str, segments) -> tuple[str, dict]:
    p = sp.plan(final, segments)
    return sp.join_clean([p["prefix"], one_shot(p["tail"])]), p


@pytest.fixture
def spec(tmp_path):
    clock = [0]
    take = tmp_path / "take"
    take.mkdir()
    s = sp.Speculator("1", take, tmp_path, run_segment=fake_segment, clock=lambda: clock[0])
    s.min_words = 10
    return s, clock


@pytest.mark.parametrize("seed", range(12))
@pytest.mark.parametrize("form", ["punctuated", "plain"])
def test_stitch_equals_one_shot_for_stable_sentences(spec, seed, form):
    s, clock = spec
    rng = random.Random(seed)
    take = " ".join(rng.sample(SENTENCES, rng.randint(3, len(SENTENCES))))
    take = plain(take) if form == "plain" else take
    speak(s, take, clock, pause_ms=rng.choice([0, 900]))
    out, p = stitched(take, s.state["segments"])
    assert p["reused"] >= 1
    assert out == one_shot(take)


def test_all_reused_needs_no_model_at_stop(spec):
    s, clock = spec
    take = " ".join(SENTENCES[:4])
    speak(s, take, clock, pause_ms=900)
    p = sp.plan(take, s.state["segments"])
    assert p["tail"] == "" and p["reused_words"] == p["total_words"]
    assert p["prefix"] == one_shot(take)


def test_a_revised_sentence_is_cleaned_again(spec):
    s, clock = spec
    take = " ".join(SENTENCES[:5])
    # Mid-take, the live text rewrites a word the first segment was cleaned with.
    speak(s, take, clock, revise=(30, "login page", "logout page"), pause_ms=900)
    final = take.replace("login page", "logout page")
    assert any(seg["status"] == "stale" for seg in s.state["segments"])
    out, p = stitched(final, s.state["segments"])
    assert out == one_shot(final)
    assert "logout" in out and "login" not in out


def test_the_final_pass_changing_a_settled_sentence_cleans_it_again_and_keeps_the_rest(spec):
    s, clock = spec
    take = " ".join(SENTENCES[:6])
    speak(s, take, clock, pause_ms=900)
    final = take.replace("old domain", "new domain")
    # Without a way to clean a run in the middle, the tail starts at the revised sentence.
    out, p = stitched(final, s.state["segments"])
    assert out == one_shot(final)
    assert p["reused_words"] == len(sp.keys(" ".join(SENTENCES[:4])))
    assert "old domain" not in out and "new domain" in p["tail"]
    # With one (the stop cleans it side by side), the sentences after it stand too.
    gaps = []
    p = sp.plan(final, s.state["segments"],
                resolve=lambda runs: gaps.extend(runs) or [one_shot(g["raw"]) for g in runs])
    assert [g["raw"] for g in gaps] == ["Also the footer links point to the new domain."]
    assert gaps[0]["draft"] == one_shot(" ".join(SENTENCES[:4]))
    assert p["redone_words"] == 9 and p["reused_words"] == len(sp.keys(final)) - 9
    assert sp.join_clean([p["prefix"], one_shot(p["tail"])]) == one_shot(final)


def test_a_new_quote_or_question_at_stop_is_cleaned_as_a_whole_take():
    segments = [{"clean": "We should go now.", "keys": sp.keys("we should go now"),
                 "status": "done", "last": True}]
    for final in ('We should go "now".', "We should go now?"):
        result = sp.plan(final, segments)
        assert result["reused"] == 0 and result["tail"] == final


def test_a_correction_takes_back_the_segment_it_corrects():
    segs = [{"raw": "Meet on Tuesday at noon.", "keys": sp.keys("Meet on Tuesday at noon."),
             "clean": "Meet on Tuesday at noon.", "status": "done"}]
    p = sp.plan("Meet on Tuesday at noon. No wait, Wednesday.", segs)
    assert p["reused"] == 0 and p["tail"].startswith("Meet on Tuesday")


def test_a_segment_never_ends_right_before_a_correction(spec):
    s, clock = spec
    s.min_words = 3
    speak(s, "Meet on Tuesday at noon for lunch. No wait, make it Wednesday instead.", clock)
    raws = [seg["raw"] for seg in s.state["segments"]]
    assert "Meet on Tuesday at noon for lunch." not in raws


def test_spoken_layout_keeps_only_its_clauses_from_the_model(spec):
    s, clock = spec
    take = "Things to do this weekend. Number one call the bank. Number two book the train."
    speak(s, take, clock)
    assert s.state["stopped"] == ""
    statuses = [(g["status"], g["raw"]) for g in s.state["segments"]]
    assert ("done", "") in [(st, "") for st, _ in statuses]
    assert all("Number" not in raw for st, raw in statuses if st in ("pending", "done", "failed"))
    p = sp.plan(take, s.state["segments"])
    # The list at the end is finished whole, with the tail; what came before it is reused.
    assert p["prefix"] == "Things to do this weekend." and p["tail"] == "Number one call the bank. Number two book the train."


def test_segment_boundaries_and_paragraphs():
    assert sp.join_clean(["Lead in:", "1. One.", "2. Two."]) == "Lead in:\n1. One.\n2. Two."
    long = " ".join(["word"] * 85) + "."
    assert sp.join_clean([long, "Also fix the footer."]) == long + "\n\nAlso fix the footer."
    assert sp.join_clean(["Short one.", "Also fix the footer."]) == "Short one. Also fix the footer."


def test_private_take_is_never_speculated(tmp_path):
    rt = tmp_path / "rt"
    take = rt / "takes" / "5"
    take.mkdir(parents=True)
    (rt / "state").write_text("recording")
    (rt / "current_capture").write_text("5")
    (rt / "live_text").write_text(" ".join(SENTENCES))
    (take / "pp_private").touch()
    assert sp.speculate("5", take, rt, poll_s=0.01) == 0
    assert not (take / "spec").exists()
    calls = []
    s = sp.Speculator("5", take, rt, run_segment=lambda seg, d: calls.append(seg) or ("x", "groq"))
    s.step(" ".join(SENTENCES), True)
    assert calls == [] and not (take / "spec").exists()
    assert sp.stitch(take, " ".join(SENTENCES)) is None


def test_a_take_turning_private_drops_what_was_cleaned(tmp_path):
    take = tmp_path / "take"
    take.mkdir()
    clock = [0]

    def run(seg, draft):
        (take / "pp_private").touch()   # the field turned out to be a password field
        return one_shot(seg["raw"]), "groq"

    s = sp.Speculator("1", take, tmp_path, run_segment=run, clock=lambda: clock[0])
    s.min_words = 6
    speak(s, " ".join(SENTENCES[:3]), clock)
    assert not (take / "spec").exists()


def test_command_profile_is_never_speculated(tmp_path):
    rt = tmp_path / "rt"
    take = rt / "takes" / "6"
    take.mkdir(parents=True)
    (take / "target_profile").write_text("command")
    assert sp.speculate("6", take, rt, poll_s=0.01) == 0
    assert not (take / "spec").exists()
    assert sp.stitch(take, "make it shorter", mode="command") is None


# ── Speculating from the fork's finished clauses (takes/<id>/clauses.txt) ──


def test_only_whole_clause_lines_are_read(tmp_path):
    assert sp.read_clauses(tmp_path) is None
    (tmp_path / "clauses.txt").write_text("First clause.\nSecond cla")
    assert sp.read_clauses(tmp_path) == ["First clause."]
    (tmp_path / "clauses.txt").write_text("First clause.\nSecond clause.\n")
    lines = sp.read_clauses(tmp_path)
    assert lines == ["First clause.", "Second clause."]
    # The last line may be decoded again at the stop with the words after it.
    assert sp.clause_text(lines) == "First clause."


def clause_speculator(tmp_path):
    take = tmp_path / "take"
    take.mkdir()
    s = sp.Speculator("1", take, tmp_path, run_segment=fake_segment, clock=lambda: 0)
    s.from_clauses, s.hold_back = True, 0
    s.state["source"] = "clauses"
    return s, take


def test_a_clause_group_that_ends_a_sentence_keeps_it(tmp_path):
    s, _ = clause_speculator(tmp_path)
    first = " ".join(SENTENCES[:2])
    s.step(SENTENCES[0][:20], True)          # no sentence end, under 25 words
    assert s.state["segments"] == []
    s.step(first, True)
    done = [g for g in s.state["segments"] if g["status"] == "done"]
    assert sp.join_clean([g["clean"] for g in done]) == one_shot(first)
    final = " ".join(SENTENCES[:4])
    p = sp.plan(final, s.state["segments"])
    assert p["reused_words"] == len(sp.keys(first))
    assert sp.join_clean([p["prefix"], one_shot(p["tail"])]) == one_shot(final)


def test_a_clause_group_keeps_its_question_mark(tmp_path):
    s, _ = clause_speculator(tmp_path)
    text = " ".join(SENTENCES[2:4])          # ends with "as well?"
    s.step(text, True)
    done = [g for g in s.state["segments"] if g["status"] == "done"]
    assert sp.join_clean([g["clean"] for g in done]) == one_shot(text)
    assert done[-1]["clean"].endswith("?")


def test_an_open_sentence_waits_for_the_next_group(tmp_path):
    s, _ = clause_speculator(tmp_path)
    s.group_words = 12
    text = SENTENCES[0] + " " + " ".join(SENTENCES[1].split()[:4])   # ends mid-sentence
    s.step(text, True)
    done = [g for g in s.state["segments"] if g["status"] == "done"]
    assert [g["clean"] for g in done] == [one_shot(SENTENCES[0])]


def clause_state(take, clauses: list, *raws):
    sp.save_state(take, {"stopped": "", "source": "clauses", "clauses": clauses, "segments": [
        {"raw": r, "keys": sp.keys(r), "clean": one_shot(r), "status": "done", "t0": 0, "t1": 0} for r in raws]})


@pytest.mark.parametrize("final,reused", [
    (" ".join(SENTENCES[:4]), True),
    # A clause decoded again with new terms, or punctuated differently.
    (" ".join(SENTENCES[:4]).replace("login page", "logout page"), False),
    (" ".join(SENTENCES[:4]).replace("today.", "today,"), False),
    # Only the second line differs: the group inside the first still stands.
    (" ".join(SENTENCES[:4]).replace("mobile.", "mobile,"), True),
    # The streamed text was delivered instead of the final pass.
    ("so we need to fix the login page today the button does not respond", False),
])
def test_reuse_needs_the_clauses_to_be_the_start_of_the_transcript(tmp_path, final, reused):
    take = tmp_path / "take"
    take.mkdir()
    clause_state(take, SENTENCES[:2], SENTENCES[0])
    assert (sp.stitch(take, final) is not None) == reused
    assert oct((sp.spec_dir(take) / "state.json").stat().st_mode & 0o777) == "0o600"


def test_a_replaced_last_clause_drops_only_the_groups_it_touches(tmp_path):
    take = tmp_path / "take"
    take.mkdir()
    clause_state(take, SENTENCES[:3], SENTENCES[0], " ".join(SENTENCES[1:3]))
    # The last clause was decoded again with the words after it.
    final = " ".join(SENTENCES[:3]).replace("when you go back", "when you return") + " Thanks."
    plan = sp.stitch(take, final)
    assert plan["reused"] == 1 and plan["prefix"] == one_shot(SENTENCES[0])
    assert sp.clause_prefix_words("one two three", ["one two", "three four"]) == 2
    assert sp.clause_prefix_words("one twos", ["one two"]) == 0


def test_a_last_clause_counts_once_it_has_settled(tmp_path, monkeypatch):
    monkeypatch.setenv("PP_SPEC_CLAUSE_SETTLE_MS", "100")
    rt, take, t = _follow(tmp_path, monkeypatch)
    (take / "clauses.txt").write_text(SENTENCES[0] + "\n")
    _wait(lambda: sp.load_state(take).get("clauses") == [SENTENCES[0]])
    (rt / "state").write_text("transcribing")
    t.join(5)


def _follow(tmp_path, monkeypatch):
    monkeypatch.setenv("PP_SPEC_SOURCE", "clauses")
    monkeypatch.setattr(sp.Speculator, "_run_script",
                        lambda self, seg, draft: (one_shot(seg["raw"]), "groq", False))
    rt = tmp_path / "rt"
    take = rt / "takes" / "7"
    take.mkdir(parents=True)
    (rt / "state").write_text("recording")
    (rt / "current_capture").write_text("7")
    (rt / "live_text").write_text("live preview words that must not be used")
    t = threading.Thread(target=sp.speculate, args=("7", take, rt), kwargs={"poll_s": 0.01})
    t.start()
    return rt, take, t


def _wait(cond, s=5.0):
    end = time.monotonic() + s
    while not cond() and time.monotonic() < end:
        time.sleep(0.01)
    assert cond()


def test_speculation_follows_the_clauses_and_the_stop_reuses_them(tmp_path, monkeypatch):
    rt, take, t = _follow(tmp_path, monkeypatch)
    clauses = take / "clauses.txt"
    clauses.write_text(SENTENCES[0] + "\n" + SENTENCES[1][:12])          # mid-write
    clauses.write_text(SENTENCES[0] + "\n" + SENTENCES[1] + "\n")
    _wait(lambda: any(g["status"] == "done" for g in sp.load_state(take)["segments"]))
    (rt / "state").write_text("transcribing")
    t.join(5)
    state = sp.load_state(take)
    assert state["clauses"] == [SENTENCES[0]]
    assert all("preview" not in g.get("raw", "") for g in state["segments"])
    final = " ".join(SENTENCES[:3])
    plan = sp.stitch(take, final)
    assert plan and plan["reused"] >= 1
    assert sp.join_clean([plan["prefix"], one_shot(plan["tail"])]) == one_shot(final)


def test_clauses_removed_mid_take_drop_everything(tmp_path, monkeypatch):
    rt, take, t = _follow(tmp_path, monkeypatch)
    (take / "clauses.txt").write_text(SENTENCES[0] + "\n" + SENTENCES[1] + "\n")
    _wait(lambda: any(g["status"] == "done" for g in sp.load_state(take)["segments"]))
    (take / "clauses.txt").unlink()   # the take turned private
    t.join(5)
    assert not t.is_alive()
    assert not sp.spec_dir(take).exists()
    assert sp.stitch(take, " ".join(SENTENCES[:3])) is None
    (rt / "state").write_text("idle")


# ── Skipping clean takes ────────────────────────────────────────────────────


@pytest.mark.parametrize("text", [
    "Can you see this?", "Thank you.", "Hello? Hello?", "I think that works.",
    "Let me know when you are ready.", "Yes, that is right.",
])
def test_already_clean(text):
    assert sp.already_clean(text)


@pytest.mark.parametrize("text,mode,hints", [
    ("can you check this", "default", ""),            # unpunctuated: the model adds it
    ("Can you check this", "default", ""),
    ("Um, can you check this?", "default", ""),       # filler
    ("And let me know.", "default", ""),              # glue
    ("Let me let me know.", "default", ""),           # stutter
    ("Tuesday, no wait, Wednesday.", "default", ""),  # correction
    ("Erase a PR for it.", "default", ""),            # word outside the plain list
    ("Send it to Groq.", "default", ""),              # a name
    ("It costs 25 a month.", "default", ""),          # a number
    ("Number one is done.", "default", ""),           # spoken layout
    ("Can you see this?", "command", ""),           # command mode
    ("Can you see this?", "default", "sea -> see"),
    ("What is going on.", "default", ""),             # a question without "?"
    ("Can you check this one more time and then let me know what you think about it?", "default", ""),
])
def test_not_already_clean(text, mode, hints):
    assert not sp.already_clean(text, hints=hints, mode=mode)


def test_skip_clean_can_be_turned_off(monkeypatch):
    monkeypatch.setenv("PP_SKIP_CLEAN", "0")
    assert not sp.skip_clean("Thank you.")
    monkeypatch.setenv("PP_SKIP_CLEAN", "1")
    assert sp.skip_clean("Thank you.")


# ── Through voxtype-postprocess.sh ──────────────────────────────────────────


@pytest.fixture
def model():
    """A loopback provider that cleans sentence by sentence and records
    every request it gets."""
    requests = []

    class Endpoint(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(body)
            user = body["messages"][-1]["content"]
            dictation = re.search(r"<dictation>(.*)</dictation>", user, re.S).group(1)
            out = json.dumps({"choices": [{"message": {"content": one_shot(dictation)}}]}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Endpoint)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", requests
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def box(tmp_path, model):
    commands = tmp_path / "bin"
    commands.mkdir()
    env = _sandbox_env(tmp_path, commands)
    fake = commands / "voxtype-fork"
    _write_exec(fake, (ROOT / "tests/fixtures/fake-voxtype").read_text() +
                "\n# Runtime protocol strings: VOXTYPE_TAKE_ID recovered.txt sensitive_field\n")
    env.update(SHUUSH_VOXTYPE_BIN=str(fake), FAKE_SCHEMA=str(ROOT / "tests/fixtures/schema-fork.json"))
    for name in ("wpctl", "notify-send", "wl-paste", "wl-copy", "niri", "swaymsg", "qs", "kitten"):
        _write_exec(commands / name, "#!/bin/sh\nexit 1\n")
    _write_exec(commands / "hyprctl", '#!/bin/sh\n[ "$1" = activewindow ] && cat "$HOME/window"\n')
    (tmp_path / "home/window").write_text(json.dumps({"address": "0xa", "pid": 1, "class": "zen"}))
    url, _ = model
    (tmp_path / "config/voxtype/postprocess.env").write_text(
        f"PP_SCREEN_CONTEXT=1\nPP_APP_CONTEXT=1\nPP_ORDER=\"groq openrouter\"\nPP_ROUTE_POLICY=order\nPP_GROQ_PROXY={url}\n"
        "PP_KEEP_ON_CLIPBOARD=0\nPP_SPECULATIVE=1\n")
    return env


def make_take(tmp_path, take_id="1700000000000000000"):
    rt = tmp_path / "rt/voxtype"
    take = rt / "takes" / take_id
    take.mkdir(parents=True)
    (take / "target_window").write_text(json.dumps({"address": "0xa", "pid": 1, "class": "zen", "title": "Notes"}))
    (take / "target_profile").write_text("default")
    (take / "take_screen_ctx.json").write_text(json.dumps({"password": False, "private": False, "known": "atspi", "draft": "", "screen": ""}))
    (rt / "current_capture").write_text(take_id)
    return rt, take


def test_segment_runs_use_the_takes_prompt_and_the_text_so_far(tmp_path, box, model, monkeypatch):
    _, requests = model
    rt, take = make_take(tmp_path)
    for k, v in box.items():
        monkeypatch.setenv(k, v)
    s = sp.Speculator(take.name, take, rt)
    first = {"raw": " ".join(SENTENCES[:2]), "keys": sp.keys(" ".join(SENTENCES[:2])), "status": "pending"}
    clean, via, _ = s._run_script(first, "")
    assert via == "groq" and clean == one_shot(first["raw"])
    second = {"raw": SENTENCES[2], "keys": sp.keys(SENTENCES[2]), "status": "pending"}
    clean2, via2, _ = s._run_script(second, clean)
    assert via2 == "groq" and clean2 == one_shot(SENTENCES[2])
    user = requests[-1]["messages"][-1]["content"]
    assert f"<draft>{clean}</draft>" in user and "<app>" in user
    # Same system prompt as the take itself gets; the first provider only.
    assert requests[0]["messages"][0] == requests[1]["messages"][0]
    assert len(requests) == 2
    # Nothing of the take's own record was touched.
    assert not (take / "timing.jsonl").exists() and not (tmp_path / "state/voxtype/history.jsonl").exists()


def run_final(box, raw, take, **extra):
    env = dict(box, VOXTYPE_TAKE_ID=take.name, **extra)
    return subprocess.run([str(LIBEXEC / "voxtype-postprocess.sh")], input=raw, capture_output=True,
                          text=True, env=env, timeout=20)


def seed_segments(take, *raws, status="done"):
    sp.save_state(take, {"stopped": "", "segments": [
        {"raw": r, "keys": sp.keys(r), "clean": one_shot(r), "status": status, "t0": 0, "t1": 0} for r in raws]})


def result(tmp_path):
    """What the take recorded: the path that answered, and the final text
    (history waits for the daemon's receipt, which a test has none of)."""
    rt = tmp_path / "rt/voxtype"
    via = (rt / "pp_result").read_text().split()[1]
    return via, (rt / "pp_final").read_text().split("\n", 1)[1]


def test_stop_cleans_only_the_tail(tmp_path, box, model):
    _, requests = model
    rt, take = make_take(tmp_path)
    seed_segments(take, " ".join(SENTENCES[:2]), SENTENCES[2])
    final = " ".join(SENTENCES[:5])
    r = run_final(box, final, take)
    assert r.stdout.strip() == one_shot(final)
    assert len(requests) == 1
    user = requests[0]["messages"][-1]["content"]
    sent = re.search(r"<dictation>(.*)</dictation>", user, re.S).group(1)
    assert sent == " ".join(SENTENCES[3:5])
    assert one_shot(" ".join(SENTENCES[:3])) in user   # the reused text, as <draft>
    assert result(tmp_path) == ("groq", one_shot(final))


def test_stop_with_everything_reused_asks_no_model(tmp_path, box, model):
    _, requests = model
    rt, take = make_take(tmp_path)
    seed_segments(take, " ".join(SENTENCES[:2]), " ".join(SENTENCES[2:4]))
    final = " ".join(SENTENCES[:4])
    r = run_final(box, final, take)
    assert r.stdout.strip() == one_shot(final)
    assert requests == []
    assert result(tmp_path) == ("spec", one_shot(final))


def test_an_already_clean_take_asks_no_model(tmp_path, box, model):
    _, requests = model
    rt, take = make_take(tmp_path)
    r = run_final(box, "Let me know when you are ready.", take)
    assert r.stdout.strip() == "Let me know when you are ready." and requests == []
    assert result(tmp_path)[0] == "short"
    r = run_final(box, "Let me know when you are ready.", take, PP_SKIP_CLEAN="0")
    assert len(requests) == 1


def test_simple_prose_can_be_punctuated_without_a_model(tmp_path, box, model):
    _, requests = model
    _, take = make_take(tmp_path)
    r = run_final(box, "i will see you later", take)
    assert r.stdout.strip() == "I will see you later."
    assert not requests


def test_stop_ignores_speculation_when_off_or_private(tmp_path, box, model):
    _, requests = model
    rt, take = make_take(tmp_path)
    seed_segments(take, " ".join(SENTENCES[:2]))
    final = " ".join(SENTENCES[:3])
    r = run_final(box, final, take, PP_SPECULATIVE="0")
    assert r.stdout.strip() == one_shot(final)
    # Fillers leave before the model (deterministic formatting), the rest is the take as heard.
    sent = re.search(r"<dictation>(.*)</dictation>", requests[-1]["messages"][-1]["content"], re.S).group(1)
    assert sent == re.sub(r"\b(um|uh) ", "", final)
    requests.clear()
    (take / "pp_private").touch()
    r = run_final(box, final, take)
    assert r.stdout == final and requests == []


def test_stop_without_a_model_keeps_the_reused_text(tmp_path, box, model):
    rt, take = make_take(tmp_path)
    seed_segments(take, " ".join(SENTENCES[:2]))
    conf = tmp_path / "config/voxtype/postprocess.env"
    conf.write_text(conf.read_text().replace(model[0], "http://127.0.0.1:9"))
    final = " ".join(SENTENCES[:3])
    r = run_final(box, final, take)
    # The reused text, then the tail as heard (fillers gone), as one
    # cleanup without a model would have typed it.
    assert r.stdout.strip() == one_shot(" ".join(SENTENCES[:2])) + " " + "The signup form loses its state when you go back."


def test_streaming_consumer_gets_the_reused_text_first(tmp_path, box, model):
    _, requests = model
    rt, take = make_take(tmp_path)
    seed_segments(take, " ".join(SENTENCES[:2]))
    final = " ".join(SENTENCES + SENTENCES[2:5])
    meta = tmp_path / "meta.json"
    env = dict(box, PP_WORKER_CLEANUP="1", PP_TAKE_ID_OVERRIDE=take.name, PP_TAKE_DIR_OVERRIDE=str(take),
               VOXTYPE_STREAM_OUTPUT="1", PP_ALLOW_STREAM_WITH_TAKE="1", PP_META_OUT=str(meta))
    p = subprocess.Popen([str(LIBEXEC / "voxtype-postprocess.sh")], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         env=env, text=True)
    p.stdin.write(final)
    p.stdin.close()
    first = p.stdout.read(len(one_shot(" ".join(SENTENCES[:2]))) + 1)
    assert first == one_shot(" ".join(SENTENCES[:2])) + " "
    rest = p.stdout.read()
    p.wait(timeout=20)
    # The loopback provider does not stream, so the tail comes as heard: once,
    # after the reused text, never the reused text again.
    assert sp.keys(first + rest) == [w for w in sp.keys(final) if w not in ("um", "uh")]
    assert json.loads(meta.read_text())["streamed"] is True


# ── The proxy ───────────────────────────────────────────────────────────────


def test_proxy_pool_serves_two_cleanups_at_once_and_routes_openrouter(tmp_path, monkeypatch):
    conf = tmp_path / "config/voxtype"
    conf.mkdir(parents=True)
    (conf / "secrets.env").write_text('GROQ_API_KEY="a"\nGROQ_API_KEY2="b"\nOPENROUTER_API_KEY="o"\n')
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    proxy = _load_module("proxy_under_test", LIBEXEC / "voxtype-llm-proxy.py")
    seen = []

    class Upstream(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            seen.append((self.path, self.headers["Authorization"]))
            time.sleep(0.3)
            status = 429 if self.headers["Authorization"] == "Bearer a" and "limited" in self.path else 200
            self.send_response(status)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_port

    class Plain(proxy.http.client.HTTPConnection):
        def __init__(self, host, timeout=10):
            super().__init__("127.0.0.1", port, timeout=timeout)

    monkeypatch.setattr(proxy.http.client, "HTTPSConnection", Plain)
    try:
        results = []
        t0 = time.monotonic()
        threads = [threading.Thread(target=lambda: results.append(proxy.UP.request("POST", "/openai/v1/x", b"{}")))
                   for _ in range(2)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        assert results == [(200, b"{}")] * 2
        assert time.monotonic() - t0 < 0.55        # side by side, not one after the other
        assert proxy.UP.request("POST", "/openai/v1/limited", b"{}")[0] == 200
        assert seen[-2:] == [("/openai/v1/limited", "Bearer a"), ("/openai/v1/limited", "Bearer b")]
        assert proxy.OPENROUTER.request("POST", "/v1/chat/completions", b"{}")[0] == 200
        assert seen[-1] == ("/api/v1/chat/completions", "Bearer o")
        assert len(proxy.UP.idle) <= proxy.POOL
    finally:
        server.shutdown()
        server.server_close()


# ── Shuush's delivery: a long take streams as two pastes ────────────────────


def test_long_streamed_take_is_pasted_in_two_parts(tmp_path):
    from test_delivery_and_timing import STOCK, DeliverWorker, make_env, read_events, run_cmd, wait_until

    env, p = make_env(tmp_path, schema=STOCK)
    sent_last_at: list[float] = []

    class StreamServer(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()

            def delta(txt, fin=None):
                chunk = {"choices": [{"delta": {"content": txt}, "finish_reason": fin}]}
                self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
                self.wfile.flush()

            delta("First sentence arrives now. ")
            delta("Second sentence follows quickly. ")
            time.sleep(0.3)
            sent_last_at.append(time.monotonic())
            delta("Third sentence finishes the take.")
            delta("", "stop")
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()

        def log_message(self, *_):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), StreamServer)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        (p["conf"] / "postprocess.env").write_text(
            f"PP_DELIVERY=shuush\nPP_SCREEN_CONTEXT=0\nPP_KEEP_ON_CLIPBOARD=1\n"
            f"PP_ORDER=groq\nPP_ROUTE_POLICY=order\nPP_GROQ_PROXY=http://127.0.0.1:{srv.server_port}\n"
            "PP_STREAM_TYPING=1\nPP_STREAM_MIN_WORDS=5\nPP_PASTE_OVER_CHARS=30\nPP_STREAM_PASTE=1\n")
        raw = "first sentence arrives now second sentence follows quickly third sentence finishes the take"
        with DeliverWorker(env):
            run_cmd(env, str(LIBEXEC / "voxtype-toggle.sh"), "hold")
            tid = (p["rt"] / "current_capture").read_text().strip()
            (p["rt"] / "takes" / tid / "take_screen_ctx.json").write_text('{"password":false,"private":false,"known":"atspi"}')
            (p["rt"] / "takes" / tid / "privacy").write_text("known:atspi")
            run_cmd(env, str(LIBEXEC / "voxtype-postprocess.sh"), text=raw)
            hist = p["state"] / "history.jsonl"
            wait_until(lambda: hist.is_file() and len(hist.read_text().splitlines()) == 1)
            evs = read_events(p["events"])
            copies = [e for e in evs if e["tool"] == "wl-copy"]
            keys = [e for e in evs if e["tool"] == "wtype"]
            # Two pastes, nothing typed key by key; the first before the model
            # finished. Then the whole take on the clipboard (PP_KEEP_ON_CLIPBOARD=1).
            assert len(keys) == 2 and all("-k" in e["args"] for e in keys)
            assert len(copies) == 3
            assert copies[0]["text"].startswith("First sentence arrives now.")
            assert copies[0]["t"] < sent_last_at[0] < copies[1]["t"]
            assert "Third sentence finishes the take." in copies[1]["text"]
            clean = json.loads(hist.read_text().splitlines()[0])["clean"]
            assert clean == copies[0]["text"] + copies[1]["text"] == copies[2]["text"]
    finally:
        srv.shutdown()
        srv.server_close()


# ── Off the path to the field: timing marks, the clipboard restore ──────────


def test_a_mark_from_a_wall_clock_stamp_keeps_its_time(tmp_path):
    timing = _load_module("shuush_timing_t", LIBEXEC / "shuush_timing.py")
    take = tmp_path / "123"
    take.mkdir()
    wall = time.time_ns() // 1_000_000 - 250   # it happened 250 ms ago
    mono_then = timing.mono_ms() - 250
    subprocess.run(["python3", "-I", str(LIBEXEC / "shuush_timing.py"), "mark", str(take), "delivery_start",
                    "--wall-ms", str(wall), "--take-id", "123"], check=True, capture_output=True)
    rec = json.loads((take / "timing.jsonl").read_text())
    assert rec["event"] == "delivery_start" and abs(rec["mono_ms"] - mono_then) <= 15


def test_the_script_still_marks_every_stage(tmp_path, box, model):
    rt, take = make_take(tmp_path)
    run_final(box, "we need to fix the login page today and the button too", take, PP_SPECULATIVE="0")
    deadline = time.monotonic() + 5
    want = {"transcript_ready", "cleanup_last_byte", "delivery_start"}
    seen = {}
    while time.monotonic() < deadline:
        if (take / "timing.jsonl").exists():
            seen = {rec["event"]: rec["mono_ms"]
                    for rec in map(json.loads, (take / "timing.jsonl").read_text().splitlines()) if "mono_ms" in rec}
        if want <= set(seen):
            break
        time.sleep(0.05)
    assert want <= set(seen)
    assert seen["transcript_ready"] <= seen["cleanup_last_byte"] <= seen["delivery_start"]
    # Nothing streamed: no first byte, so its TTFB is null rather than "when it was done".
    assert "cleanup_first_byte" not in seen
    timing = _load_module("shuush_timing_t", LIBEXEC / "shuush_timing.py")
    assert timing.summarize(take, write_file=False)["durations_ms"]["cleanup_ttfb_ms"] is None


def test_two_quick_pastes_give_back_the_users_clipboard(tmp_path, monkeypatch):
    import shuush_deliver as deliver
    clip = {"text": "user copied value"}
    monkeypatch.setattr(deliver.shutil, "which", lambda name: "/bin/" + name)
    monkeypatch.setattr(deliver, "snapshot_clipboard", lambda: ("ok", clip["text"].encode(), "text/plain"))
    monkeypatch.setattr(deliver, "wl_copy_text", lambda t: clip.update(text=t) or True)
    monkeypatch.setattr(deliver, "wl_copy_bytes", lambda b, m=None: clip.update(text=b.decode()) or True)
    monkeypatch.setattr(deliver, "send_paste_keys", lambda combo, env: (True, ""))
    monkeypatch.setattr(deliver, "record_self_clipboard_hash", lambda rt, t: None)

    class Done:
        returncode = 0

        def __init__(self):
            self.stdout = clip["text"]

    monkeypatch.setattr(deliver.subprocess, "run", lambda *a, **k: Done())
    env = {"PP_RESTORE_CLIPBOARD_DELAY_MS": "150"}
    t0 = time.monotonic()
    assert deliver.paste_text("First part.", tmp_path, env, app_family="other", toml_doc={},
                              keep_on_clipboard=False)[0]
    assert time.monotonic() - t0 < 0.1          # the restore does not hold up the paste
    deliver.paste_text(" Second part.", tmp_path, env, app_family="other", toml_doc={}, keep_on_clipboard=False)
    assert clip["text"] == " Second part."
    time.sleep(0.4)
    assert clip["text"] == "user copied value"   # the original, not the first part


# ── The take id's answer from record start (2026-11-30) ─────────────────────────


@pytest.mark.parametrize("marker", [True, False])
def test_the_cleanup_reads_the_take_ids_answer_from_the_take(tmp_path: Path, marker: bool) -> None:
    """The toggle asked voxtype at record start (take_identity in the take): the cleanup
    does not start Python to ask again. Without that answer it still asks, and the stock
    fake (no take ids) makes the take private, as before."""
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    _write_exec(fake_bin / "hyprctl", "#!/bin/sh\nexit 1\n")
    env = _sandbox_env(tmp_path, fake_bin)
    take = "1796000000000000001"
    d = tmp_path / "rt/voxtype/takes" / take
    d.mkdir(parents=True)
    (d / "target_window").write_text(json.dumps({"address": "0x1", "class": "zen", "title": "Docs", "pid": 0}))
    (d / "take_screen_ctx.json").write_text(json.dumps({"password": False, "private": False, "known": "atspi"}))
    (d / "privacy").write_text("known:atspi")
    if marker:
        (d / "take_identity").write_text("")
    (tmp_path / "rt/voxtype/current_capture").write_text(take)
    dump = tmp_path / "messages.json"
    env.update(VOXTYPE_TAKE_ID=take, VOXTYPE_STREAM_OUTPUT="1", PP_DUMP_MESSAGES=str(dump))
    p = subprocess.run(["bash", str(LIBEXEC / "voxtype-postprocess.sh"), "default"],
                       input="please check the build logs", text=True, capture_output=True, env=env, timeout=20)
    assert p.returncode == 0
    assert dump.exists() == marker
