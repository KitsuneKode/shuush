"""Speculation never gives up on a take.

Replays the shapes of the eight long takes whose speculation stopped on
12-15/16 (five on a failed segment, three on a colon or slash): the real
number of clause lines, words per line, which lines had the cue, and how the
first segment ended; the words are synthetic. Seven shapes are the take
folders still on disk on 12-17 (counts only were read); the eighth layout take
was gone, so its shape is made up the same way (a cue in the first line). A
fake provider stands in for the model."""
import json
import re

import pytest

from test_dictation_pass import LIBEXEC, _load_module
from test_speed import box, make_take, model, one_shot, run_final  # noqa: F401  (fixtures)

sp = _load_module("shuush_speed_resume", LIBEXEC / "shuush_speed.py")

POOL = ("check the queue worker before lunch and then write down which errors it retries "
        "keep both result sets apart so the morning run stays separate from the evening one "
        "tell me when the build finishes and what failed in the logs today").split()

# (stopped, words per clause line, lines with a colon or slash, how the first segment ended)
SHAPES = {
    "failed-15": ("failed", [9, 24, 11, 24, 10, 13, 6, 9, 12, 19, 14, 27, 16, 5, 9], [9]),
    "layout-28": ("layout", [6, 3, 12, 5, 3, 10, 15, 39, 35, 16, 9, 4, 4, 7, 15, 14, 7, 6, 6, 14, 8, 11, 4, 8,
                             7, 32, 14, 17], [2, 7, 8]),
    "failed-17": ("failed", [12, 9, 4, 36, 11, 12, 17, 9, 20, 6, 15, 13, 5, 6, 10, 17, 9], [14]),
    "failed-46": ("failed", [2, 6, 19, 15, 5, 28, 5, 5, 25, 10, 4, 31, 13, 27, 13, 13, 6, 6, 16, 10, 5, 4, 12, 7,
                             3, 7, 25, 13, 15, 7, 9, 4, 3, 4, 5, 3, 19, 7, 2, 6, 2, 3, 3, 3, 5, 6], [39, 43, 44]),
    "failed-13": ("failed", [7, 9, 22, 7, 19, 8, 14, 2, 3, 4, 12, 9, 4], [4]),
    "layout-159": ("layout", [2, 19, 6, 7, 11, 11, 6, 11, 5, 4, 6, 13, 6, 7, 3, 2, 2, 4, 2, 12, 9, 11, 2, 4, 3, 2,
                              1, 1, 2, 2, 3, 7, 2, 2, 8, 8, 2, 9, 7, 7, 5, 7, 8, 6, 19, 16, 8, 1, 10, 7, 7, 5, 8,
                              20, 7, 7, 1, 7, 3, 6, 8, 15, 18, 16, 7, 7, 6, 2, 9, 13, 9, 5, 7, 14, 6, 4, 32, 6, 20,
                              5, 5, 26, 7, 9, 5, 8, 26, 4, 7, 23, 8, 29, 9, 4, 4, 11, 8, 20, 16, 13, 17, 6, 4, 11,
                              7, 8, 7, 3, 6, 6, 2, 3, 3, 5, 12, 16, 6, 7, 11, 2, 1, 8, 9, 3, 14, 13, 11, 7, 10, 10,
                              13, 9, 18, 7, 9, 3, 15, 10, 9, 5, 15, 6, 23, 15, 11, 9, 10, 9, 4, 18, 13, 15, 10, 9,
                              11, 20, 7, 10, 8], [24, 25, 30, 100, 106, 107, 118]),
    "failed-4": ("failed", [20, 17, 5, 44], []),
    "layout-8": ("layout", [14, 8, 22, 11, 9, 17, 6, 12], [0]),
}


def clause_lines(sizes: list[int], cues: list[int]) -> list[str]:
    """Synthetic clause lines: `n` plain words each, a sentence when long
    enough, a colon (or a slash) in the lines that had one."""
    out, at = [], 0
    for i, n in enumerate(sizes):
        words = [POOL[(at + j) % len(POOL)] for j in range(n)]
        at += n
        if i in cues:
            if n >= 2:
                words[0] += ":" if i % 2 else ""
                if not i % 2:
                    words[0] = words[0] + "/" + words[1]
                    del words[1]
                    words.insert(1, POOL[(at + 7) % len(POOL)])
            else:
                words[0] += ":"
        words[0] = words[0][:1].upper() + words[0][1:]
        out.append(" ".join(words) + ("." if n >= 5 else ","))
    return out


class Provider:
    """The model: gives each segment back as it came (the synthetic lines are
    already clean), except the first `fail` calls, which get no answer."""

    def __init__(self, fail: int = 0) -> None:
        self.fail = fail
        self.calls = []

    def __call__(self, seg, draft):
        self.calls.append(seg["raw"])
        if len(self.calls) <= self.fail:
            return "", "passthrough", False
        return seg["raw"], "local", False


def replay(tmp_path, sizes, cues, provider, wps=2.5):
    """Feed clause lines as the fork writes them: a line counts once the next
    one is there (the settle rule), at speaking pace; then the stop."""
    take = tmp_path / "take"
    take.mkdir(exist_ok=True)
    clock = [0]
    s = sp.Speculator("1", take, tmp_path, run_segment=provider, clock=lambda: clock[0])
    s.from_clauses, s.hold_back = True, 0
    s.state["source"] = "clauses"
    lines = clause_lines(sizes, cues)
    for i in range(1, len(lines) + 1):
        clock[0] += int(sizes[i - 1] / wps * 1000)
        settled = lines[:i - 1] if i < len(lines) else lines
        if not settled:
            continue
        s.state["clauses"] = settled
        s.step(" ".join(settled), True)
    return s, take, lines


@pytest.fixture
def quiet(tmp_path, monkeypatch):
    for k, v in (("XDG_RUNTIME_DIR", tmp_path / "rt"), ("XDG_CONFIG_HOME", tmp_path / "config"),
                 ("XDG_STATE_HOME", tmp_path / "state"), ("HOME", tmp_path / "home")):
        v.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv(k, str(v))
    redone = []
    monkeypatch.setattr(sp, "run_gaps", lambda take_dir, gaps, budget: redone.extend(gaps) or [None] * len(gaps))
    return redone


@pytest.mark.parametrize("name", sorted(SHAPES))
@pytest.mark.parametrize("retry", ["second try answers", "second try fails too"])
def test_every_stopped_take_now_reuses_what_was_cleaned(tmp_path, quiet, name, retry):
    stopped, sizes, cues = SHAPES[name]
    provider = Provider(fail=(1 if retry == "second try answers" else 2) if stopped == "failed" else 0)
    s, take, lines = replay(tmp_path, sizes, cues, provider)
    assert s.state["stopped"] == ""
    statuses = [g["status"] for g in s.state["segments"]]
    if stopped == "failed":
        assert statuses[0] == "failed" and s.state["segments"][1]["retried"] is True
        assert statuses[1] == ("done" if retry == "second try answers" else "kept")
    if cues and s.calls < s.max_calls:
        assert "excluded" in statuses
        # The model never saw a clause with the colon or slash.
        assert not any(re.search(r"[:/]", raw) for raw in provider.calls)

    final = " ".join(lines)
    report = {}
    plan = sp.stitch(take, final, report=report)
    assert plan is not None and plan["reused_words"] > 0
    assert report["words_reused"] == plan["reused_words"]
    # Every word once, in order: nothing lost, nothing typed twice.
    assert sp.keys(sp.join_clean([plan["prefix"], plan["tail"]])) == sp.keys(final)
    assert quiet == []   # no clause was revised: nothing to redo in the middle


def test_the_long_take_that_threw_away_159_clauses(tmp_path, quiet):
    _, sizes, cues = SHAPES["layout-159"]
    s, take, lines = replay(tmp_path, sizes, cues, Provider())
    plan = sp.stitch(take, " ".join(lines))
    # Before: stopped at the first colon (line 24) and reused nothing.
    assert plan["reused_words"] > sum(sizes[:24])
    assert "excluded" in [g["status"] for g in s.state["segments"]]


def test_a_private_take_reuses_nothing(tmp_path, quiet):
    _, sizes, cues = SHAPES["failed-15"]
    s, take, lines = replay(tmp_path, sizes, cues, Provider())
    assert any(g["status"] == "done" for g in s.state["segments"])
    (take / "pp_private").touch()
    assert sp.stitch(take, " ".join(lines)) is None
    # And speculation that sees the take turn private drops everything it had.
    s.step(" ".join(lines), True)
    assert s.state["stopped"] == "private" and not (take / "spec").exists()


def test_a_field_that_turns_private_during_the_stop_reuses_nothing(tmp_path, quiet, monkeypatch):
    _, sizes, cues = SHAPES["failed-13"]
    s, take, lines = replay(tmp_path, sizes, cues, Provider())
    real = sp.plan

    def plan_then_private(*a, **kw):
        out = real(*a, **kw)
        (take / "pp_private").touch()
        return out

    monkeypatch.setattr(sp, "plan", plan_then_private)
    assert sp.stitch(take, " ".join(lines)) is None


# ── The rules of the stop (pure plan) ────────────────────────────────────────


def seg(raw, status="done", clean=None):
    return {"raw": raw, "keys": sp.keys(raw), "clean": raw if clean is None else clean, "status": status}


A = "Check the queue worker before lunch."
B = "Then write down which errors it retries."
C = "Tell me when the build finishes."


def test_a_layout_clause_in_the_middle_keeps_its_heard_words_and_the_rest_stands():
    mid = "Open src/queue.rs and the flag: dry run."
    final = " ".join([A, mid, B, C])
    p = sp.plan(final, [seg(A), seg(mid, "excluded", ""), seg(B), seg(C)],
                heard=lambda raw, before: f"<heard {raw}>")
    assert p["tail"] == "" and p["reused"] == 3 and p["kept_words"] == len(sp.keys(mid))
    assert p["prefix"] == f"{A} <heard {mid}> {B} {C}"


def test_a_correction_redoes_the_clause_and_the_one_it_reaches_back_into():
    fix = "No wait, after lunch."
    final = " ".join([A, B, fix, C])
    gaps = []
    p = sp.plan(final, [seg(A), seg(B), seg(fix), seg(C)],
                resolve=lambda runs: gaps.extend(runs) or ["Then write down which errors it retries after lunch."])
    assert [g["raw"] for g in gaps] == [f"{B} {fix}"] and gaps[0]["draft"] == A
    assert p["prefix"] == f"{A} Then write down which errors it retries after lunch. {C}"
    assert p["reused"] == 2 and p["redone_words"] == len(sp.keys(B + " " + fix))


def test_a_middle_run_without_an_answer_keeps_its_heard_words():
    final = " ".join([A, B.replace("retries", "repeats"), C])
    p = sp.plan(final, [seg(A), seg(B), seg(C)], resolve=lambda runs: [None] * len(runs),
                heard=lambda raw, before: raw.lower())
    assert p["prefix"] == f"{A} {B.replace('retries', 'repeats').lower()} {C}" and p["tail"] == ""


def test_a_failed_clause_at_the_end_is_finished_with_the_tail():
    p = sp.plan(" ".join([A, B, C]), [seg(A), seg(B), seg(C, "kept", "")])
    assert p["prefix"] == f"{A} {B}" and p["tail"] == C


def test_only_heard_words_and_no_cleaned_clause_goes_to_cleanup_whole():
    p = sp.plan(" ".join([A, B]), [seg(A, "kept", ""), seg(B, "excluded", "")])
    assert p["reused"] == 0 and p["tail"] == f"{A} {B}"


# ── At the stop, through the real cleanup (loopback model) ───────────────────


def test_the_stop_types_each_clause_once_around_a_layout_clause(tmp_path, box, model):
    _, requests = model
    rt, take = make_take(tmp_path)
    first = "So um we need to fix the login page today."
    mid = "The path is src/login.ts:"
    last = "The button does not respond on mobile."
    sp.save_state(take, {"stopped": "", "segments": [
        {"raw": first, "keys": sp.keys(first), "clean": one_shot(first), "status": "done", "t0": 1, "t1": 2},
        {"raw": mid, "keys": sp.keys(mid), "clean": "", "status": "excluded", "t0": 3, "t1": 3},
        {"raw": last, "keys": sp.keys(last), "clean": one_shot(last), "status": "done", "t0": 4, "t1": 5}]})
    tail = "Can you check the session cookie as well?"
    r = run_final(box, " ".join([first, mid, last, tail]), take)
    assert r.returncode == 0
    out = r.stdout.strip()
    assert out.startswith(one_shot(first) + " The path is src/login.ts")
    assert out.count("login page") == 1 and out.count("does not respond") == 1 and out.count("session cookie") == 1
    # Only the tail went to the model; the layout clause kept its heard words.
    (only,) = requests
    dictation = re.search(r"<dictation>(.*)</dictation>", only["messages"][-1]["content"], re.S).group(1)
    assert dictation.strip() == tail
    _ts = [json.loads(x) for x in (take / "timing.jsonl").read_text().splitlines() if '"spec"' in x]
    assert _ts and _ts[0]["span"]["excluded"] == 1 and _ts[0]["span"]["words_kept"] == len(sp.keys(mid))
