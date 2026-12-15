"""`shuush commands`: the owner's own F10 commands, recorded with consent and kept private; and the
eval that replays them (tests/eval/f10_owner.py) on the synthetic seed. No microphone, daemon or
kuwai is reached: the recorder is a stand-in that writes a WAV, the executor tests/fixtures/fake-kuwai."""
import json
import os
import stat
import struct
import sys
import wave
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "libexec"))
sys.path.insert(0, str(ROOT / "tests" / "eval"))
import shuush_commands as cmds  # noqa: E402


@pytest.fixture(autouse=True)
def private(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "rt"))
    monkeypatch.setenv("SHUUSH_KUWAI_BIN", str(tmp_path / "no-kuwai"))
    monkeypatch.setenv("SHUUSH_TRANSCRIBE_SOCK", str(tmp_path / "no.sock"))


def recorder(tmp_path):
    """A stand-in for pw-record: writes one second of silence to its last argument."""
    script = tmp_path / "rec"
    script.write_text("#!/usr/bin/env python3\nimport sys, wave\nw = wave.open(sys.argv[-1], 'wb')\n"
                      "w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)\nw.writeframes(b'\\0\\0' * 16000)\n"
                      "w.close()\n")
    script.chmod(0o755)
    return ("pw-record", [str(script)])


class Args:
    recorder = None
    device = None
    category = None
    only = None
    again = False
    json = False


def answers(*xs):
    """Typed answers in order; at "● recording" the stand-in is given time to write its clip, as a person would."""
    it = iter(xs)

    def inp(prompt=""):
        if prompt.strip().startswith("●"):
            import time
            end = time.monotonic() + 5
            audio = cmds.root() / "audio"
            while time.monotonic() < end and not any(f.stat().st_size > 1000 for f in audio.glob("*.wav")
                                                      if f.name not in seen):
                time.sleep(0.01)
            seen.update(f.name for f in audio.glob("*.wav"))
        return next(it)
    seen: set = set()
    return inp


def test_about_150_prompts_each_with_a_meaning():
    ps = cmds.prompts()
    assert 140 <= len(ps) <= 160 and len({p["id"] for p in ps}) == len(ps)
    cats = {p["category"] for p in ps}
    assert cats == {"single", "multi", "none", "undo"}
    for p in ps:
        if p["category"] in ("single", "multi"):
            assert p["expect"]["steps"] and all("action" in s for s in p["expect"]["steps"])
    assert sum(p["category"] == "multi" for p in ps) >= 30 and sum(p["category"] == "none" for p in ps) >= 10


def test_nothing_is_recorded_without_a_yes(tmp_path):
    a = Args()
    a.only = "s001"
    assert cmds.cmd_record(a, inp=answers("no"), rec=recorder(tmp_path)) == 1
    assert not cmds.root().exists()


def test_a_recording_is_private_and_kept_with_what_it_means(tmp_path):
    a = Args()
    a.only = "s001,m094"
    rc = cmds.cmd_record(a, inp=answers("yes", "", "", "", "", "", ""), rec=recorder(tmp_path))
    assert rc == 0
    root = cmds.root()
    assert stat.S_IMODE(os.stat(root).st_mode) == 0o700
    assert stat.S_IMODE(os.stat(root / "audio").st_mode) == 0o700
    for f in [root / "set.jsonl", root / "consent.json", *(root / "audio").iterdir()]:
        assert stat.S_IMODE(os.stat(f).st_mode) == 0o600, f
    rows = cmds.load()
    assert [r["id"] for r in rows] == ["s001", "m094"]
    assert rows[0]["expect"] == {"steps": [{"action": "workspace.go", "args": {"workspace": 1}}]}
    assert rows[0]["heard"] is None and rows[0]["dur_s"] == 1.0 and (root / rows[0]["audio"]).is_file()


def test_consent_is_asked_once_and_recorded_prompts_are_skipped(tmp_path):
    a = Args()
    a.only = "s001"
    cmds.cmd_record(a, inp=answers("yes", "", "", ""), rec=recorder(tmp_path))
    assert cmds.cmd_record(a, inp=answers(), rec=recorder(tmp_path)) == 0


def test_a_skipped_or_redone_take_keeps_no_audio(tmp_path):
    a = Args()
    a.only = "s002"
    cmds.cmd_record(a, inp=answers("yes", "", "", "s"), rec=recorder(tmp_path))
    assert cmds.load() == [] and not list((cmds.root() / "audio").iterdir())


def test_forget_deletes_everything_only_on_yes(tmp_path):
    a = Args()
    a.only = "s001"
    cmds.cmd_record(a, inp=answers("yes", "", "", ""), rec=recorder(tmp_path))
    assert cmds.cmd_forget(a, inp=answers("no")) == 1 and cmds.root().exists()
    assert cmds.cmd_forget(a, inp=answers("yes")) == 0 and not cmds.root().exists()


def test_the_eval_runs_on_the_seed_and_the_act_router_does_nothing_unmeant(tmp_path):
    import f10_owner
    rows, kind = f10_owner.load_set(None)
    assert kind == "synthetic" and len(rows) >= 140
    rep = f10_owner.run(rows, f10_owner.FakeCheck())
    act, old = rep["routers"]["act"], rep["routers"]["grammar"]
    assert act["false_actions"] == {"total": 0, "above_navigation": 0}
    assert act["none"]["right"] == act["none"]["of"]
    assert act["multi"]["right"] > old["multi"]["right"] and act["overall"]["pct"] > old["overall"]["pct"]
    lat = f10_owner.latency(rows, 5)
    assert lat["fake_route_ms"]["n"] >= 3 and lat["fake_route_ms"]["p50"] < 2000


def test_the_eval_prefers_the_owners_set_once_there_is_one(tmp_path):
    import f10_owner
    root = cmds.root()
    root.mkdir(parents=True)
    (root / "set.jsonl").write_text(json.dumps({"id": "s001", "category": "single", "heard": "workspace one",
                                                "expect": {"steps": [{"action": "workspace.go", "args": {"workspace": 1}}]}}) + "\n")
    rows, kind = f10_owner.load_set(None)
    assert kind == "owner" and len(rows) == 1
    rep = f10_owner.run(rows, f10_owner.FakeCheck())
    assert rep["routers"]["act"]["single"] == {"right": 1, "of": 1, "pct": 100.0}
