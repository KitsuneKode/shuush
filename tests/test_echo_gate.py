"""The meeting echo gate (libexec/shuush_echo_gate.py): the microphone's
copy of the call is dropped, your own words never are. Pure; no voxtype."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "libexec"))

import shuush_echo_gate as eg  # noqa: E402

LINE = "we should ship the migration on friday after the review"


def remote(start, end, text):
    return eg.Segment.of(start, end, text, "loopback")


def mic(start, end, text):
    return eg.Segment.of(start, end, text, "microphone")


def test_exact_loopback_bleed_is_dropped():
    assert eg.echoes(mic(10_050, 13_100, LINE), remote(10_000, 13_000, LINE))


def test_echo_heard_with_asr_drift_is_dropped():
    drifted = "we should shipped a migration on friday after the reviews"
    assert eg.echoes(mic(10_200, 13_300, drifted), remote(10_000, 13_000, LINE))


def test_part_of_a_long_call_line_is_dropped():
    long_line = LINE + " and then we can talk about the rollout plan for the next quarter"
    assert eg.echoes(mic(14_000, 16_000, "talk about the rollout plan for the next"),
                     remote(10_000, 18_000, long_line))


def test_your_own_words_at_the_same_time_stay():
    mine = "sorry can you hear me my connection dropped for a second"
    assert not eg.echoes(mic(10_500, 12_500, mine), remote(10_000, 13_000, LINE))


def test_an_echo_with_words_of_your_own_added_stays():
    mixed = "the migration on friday is risky because the database team is still away"
    assert not eg.echoes(mic(10_500, 14_000, mixed), remote(10_000, 13_000, LINE))


def test_short_confirmations_stay_unless_an_exact_overlapping_copy():
    call = remote(10_000, 10_600, "Okay.")
    assert eg.echoes(mic(10_050, 10_650, "okay"), call)
    assert not eg.echoes(mic(11_500, 12_000, "okay"), call)
    assert not eg.echoes(mic(10_050, 10_600, "yes"), call)
    assert not eg.echoes(mic(10_050, 10_600, "okay sure"), call)
    assert not eg.echoes(mic(10_050, 10_600, "okay"), remote(10_000, 11_000, "okay let us start"))


def test_three_or_four_words_need_every_one():
    call = remote(5_000, 6_000, "ship it on friday")
    assert eg.echoes(mic(5_100, 6_100, "ship it on friday"), call)
    assert not eg.echoes(mic(5_100, 6_100, "ship it on monday"), call)


def test_outside_the_window_it_is_a_repeat_not_an_echo():
    call = remote(10_000, 13_000, LINE)
    assert eg.echoes(mic(14_400, 17_000, LINE), call)
    assert not eg.echoes(mic(14_600, 17_000, LINE), call)
    assert not eg.echoes(mic(6_000, 8_400, LINE), call)
    assert eg.echoes(mic(14_600, 17_000, LINE), call, window_ms=2_000)


def test_only_the_microphone_is_ever_dropped():
    segs = [remote(10_000, 13_000, LINE), eg.Segment.of(10_050, 13_000, LINE, "unknown"),
            remote(10_050, 13_000, LINE), mic(10_100, 13_100, LINE)]
    kept, dropped = eg.split(segs)
    assert [s.source for s in kept] == ["loopback", "unknown", "loopback"]
    assert [s.source for s in dropped] == ["microphone"]


def test_split_works_whichever_source_was_written_first():
    segs = [mic(10_100, 13_100, LINE), mic(20_000, 22_000, "that works for me thanks"),
            remote(10_000, 13_000, LINE), remote(19_000, 19_800, "does friday work for you")]
    kept, dropped = eg.split(segs)
    assert [s.text for s in dropped] == [LINE]
    assert [s.text for s in kept] == ["that works for me thanks", LINE, "does friday work for you"]
    assert eg.positions(segs) == {0}


def test_the_live_gate_forgets_old_call_lines():
    gate = eg.EchoGate(window_ms=1_500)
    gate.remote(remote(10_000, 13_000, LINE))
    assert gate.local(mic(10_100, 13_100, LINE))
    assert len(gate.recent) == 1
    gate.remote(remote(30_000, 31_000, "next topic please"))
    assert len(gate.recent) == 1
    assert not gate.local(mic(30_500, 33_000, LINE))
    assert gate.local(mic(30_100, 31_000, "next topic please"))


def test_words_and_near_spellings():
    assert eg.words("Don’t ship it, OK?") == ("dont", "ship", "it", "ok")
    assert eg.near("review", "reviews") and eg.near("migration", "migrations")
    assert not eg.near("ship", "shop")
    assert eg.matched(("a", "a", "b"), ("a", "b")) == 2


def test_empty_text_is_never_an_echo():
    assert not eg.echoes(mic(0, 100, ""), remote(0, 100, "hello there"))
    assert not eg.echoes(mic(0, 100, "hello there"), remote(0, 100, "  "))


EXPORT = {"transcript": {"segments": [
    {"id": 0, "startMs": 10_000, "endMs": 13_000, "text": LINE, "source": "loopback", "speaker": "Remote"},
    {"id": 1, "startMs": 10_120, "endMs": 13_090, "text": LINE.replace("review", "reviews"), "source": "microphone"},
    {"id": 2, "startMs": 14_000, "endMs": 15_000, "text": "Yes.", "source": "microphone"},
    {"id": 3, "startMs": "bad", "endMs": None, "text": "odd", "source": "microphone"},
    "not a segment",
], "speakers": ["Remote", "You"]}}


def test_studio_meetings_hide_the_echo():
    from studio import meetings
    segs = meetings.segments(EXPORT)
    assert [s["text"] for s in segs] == [LINE, "Yes.", "odd"]
    assert segs[0]["source"] == "loopback" and segs[0]["end_ms"] == 13_000
    assert meetings.echo_count(EXPORT) == 1
    assert len(meetings.segments(EXPORT, drop_echo=False)) == 4
    assert meetings.echo_count({}) == 0
    assert meetings.segments({"transcript": {"segments": [{"startMs": 1, "text": "hi", "source": "microphone"}]}}) \
        == [{"speaker": "microphone", "start_ms": 1, "end_ms": 1, "source": "microphone", "text": "hi"}]


def test_the_command_line():
    p = subprocess.run([sys.executable, "-I", str(ROOT / "libexec/shuush_echo_gate.py")],
                       input=json.dumps(EXPORT), capture_output=True, text=True)
    assert p.returncode == 0
    assert p.stdout.count("\n") == 3
    assert "1 echoes dropped" in p.stderr


@pytest.mark.parametrize("bad", ["", "not json"])
def test_the_command_line_refuses_what_is_not_an_export(bad):
    p = subprocess.run([sys.executable, "-I", str(ROOT / "libexec/shuush_echo_gate.py")],
                       input=bad, capture_output=True, text=True)
    assert p.returncode == 2
