"""The Do key keeps no heard words over a field it does not know (audit 2026-11-29, B3)."""
import json
import os
import sys
from types import SimpleNamespace

from test_dictation_pass import LIBEXEC

sys.path.insert(0, str(LIBEXEC))

KNOWN = {"password": False, "private": False, "known": "atspi"}
UNKNOWN = {"password": False, "private": True, "known": "", "why": "unknown: no focused field"}


# ── B3: the Do key keeps no words over a field it does not know ──────────────────


def test_a_command_take_starts_private_and_only_a_known_field_lifts_it(tmp_path, monkeypatch):
    import shuush_do as do
    rt = tmp_path / "voxtype"
    d = rt / "takes" / "5"
    d.mkdir(parents=True)
    (d / "command_private").write_text("1")
    answers = iter([json.dumps(UNKNOWN), "", json.dumps(KNOWN)])
    monkeypatch.setattr(do.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout=next(answers)))
    win = {"pid": 1, "class": "x", "title": "y"}
    do.field_known(d, win)
    assert (d / "command_private").exists()
    do.field_known(d, win)
    assert (d / "command_private").exists()
    (rt / "sensitive_field").touch()
    do.field_known(d, win)
    assert (d / "command_private").exists(), "the input method says the field is sensitive"
    (rt / "sensitive_field").unlink()
    answers = iter([json.dumps(KNOWN)])
    do.field_known(d, win)
    assert not (d / "command_private").exists()


def test_a_hold_over_an_unknown_field_logs_no_heard_words(tmp_path, monkeypatch):
    import shuush_do as do
    import shuush_reliability as rel
    rt = tmp_path / "rt/voxtype"
    rt.mkdir(parents=True)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "rt"))
    monkeypatch.setattr(do, "cap", lambda *n: True)
    monkeypatch.setattr(do, "muted", lambda: False)
    (rt / "state").write_text("idle")
    stamp = str(do.now_ms())
    (rt / "do_down").write_text(stamp)
    (rt / "do_target.json").write_text(json.dumps({"stamp": stamp, "window": {"address": "0xa", "class": "x", "pid": 1}}))
    started = []
    do.arm(stamp, rt, sleep=lambda s: None, start=lambda d: started.append(d) or True,
           snap=lambda d: [], ask_field=lambda d, w: None)
    [d] = started
    assert (d / "command_private").exists()
    (d / "heard.txt").write_text("my password is hunter two")
    (d / "heard.txt.done").write_text('{"status":"ok"}')
    r = do.hear(rt, {"take": d.name}, None, stop=lambda: None, sleep=lambda s: None)
    assert r["result"] == "miss" and "heard" not in r
    assert not (tmp_path / "state/shuush/do-misses.jsonl").exists()
    assert "hunter" not in (rt / "do.json").read_text()
    assert rel is not None


def test_a_command_take_names_its_window_as_the_takes_target(tmp_path, monkeypatch):
    """The host seats the pill and draws the ring from target_window: a
    command take must publish its own window there, not leave the last
    dictation's (commands use the same seats as dictation)."""
    import shuush_do as do
    rt = tmp_path / "rt/voxtype"
    rt.mkdir(parents=True)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "rt"))
    monkeypatch.setattr(do, "cap", lambda *n: True)
    monkeypatch.setattr(do, "muted", lambda: False)
    old = rt / "takes/1"
    old.mkdir(parents=True)
    (old / "target_window").write_text(json.dumps({"address": "0xold", "class": "kitty"}))
    os.symlink(old / "target_window", rt / "target_window")
    (rt / "state").write_text("idle")
    stamp = str(do.now_ms())
    (rt / "do_down").write_text(stamp)
    (rt / "do_target.json").write_text(json.dumps({"stamp": stamp, "window": {"address": "0xa", "class": "com.t3tools.T3Code", "pid": 1}}))
    started = []
    do.arm(stamp, rt, sleep=lambda s: None, start=lambda d: started.append(d) or True,
           snap=lambda d: [], ask_field=lambda d, w: None)
    [d] = started
    assert (rt / "target_window").is_symlink()
    assert json.loads((rt / "target_window").read_text())["address"] == "0xa"
    assert os.path.realpath(rt / "target_window") == str(d / "target_window")
