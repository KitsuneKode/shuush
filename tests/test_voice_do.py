"""Voice first, phases 0 and 1: every take ends with a receipt, the durable journal, voice
share, and the Do key (a tap sends Enter into the last take's own window, or does nothing
and says why). Fakes only: no compositor, no daemon, no key reaches anything."""
import json
import os
import struct
import subprocess
import sys
import time
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "libexec"))
import shuush_do as do  # noqa: E402
import shuush_reliability as rel  # noqa: E402
import shuush_voice as voice  # noqa: E402

NOW = 1_800_000_000.0


def rows(path):
    return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


def take_dir(rt, take, cls="kitty", addr="0xabc", pid=None):
    d = rt / "takes" / take
    d.mkdir(parents=True)
    (d / "target_window").write_text(json.dumps({"class": cls, "address": addr, "title": "secret title", "pid": 7}))
    if pid is not None:
        (d / "daemon_pid").write_text(f"{pid}\n")
    return d


def wav(path, samples):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(struct.pack(f"<{len(samples)}h", *samples))


def take_id(age_s=1.0):
    return str(int((time.time() - age_s) * 1e9))


# ── phase 0: receipts ────────────────────────────────────────────────────────────


def test_a_cancel_is_its_own_receipt(tmp_path):
    rt, o = tmp_path / "voxtype", tmp_path / "o.jsonl"
    take_dir(rt, "5")
    assert rel.receipt("5", "cancelled", runtime=rt, outcomes=o, now=NOW) == 0
    assert (rt / "takes" / "5" / "disposition").read_text().strip() == "cancelled"
    [row] = rows(o)
    assert row["outcome"] == "cancelled" and row["source"] == "shuush" and row["app_class"] == "kitty"
    r = rel.report(tmp_path / "h.jsonl", o, days=1, now=NOW + 60)
    assert r["started"] == 1 and r["with_receipt"] == 1 and r["totals"]["cancelled"] == 1 and r["attempted"] == 0


def test_settle_names_a_silent_microphone_from_the_takes_own_audio(tmp_path):
    rt, o = tmp_path / "voxtype", tmp_path / "o.jsonl"
    t = take_id()
    take_dir(rt, t)
    (rt / "state").write_text("idle")
    wav(rt / "last_take.wav", [0] * 16000)
    clock = iter(x * 0.5 for x in range(100))
    assert rel.settle(t, runtime=rt, outcomes=o, clock=lambda: next(clock), sleep=lambda s: None, worker=lambda _t: False) == "silent"
    [row] = rows(o)
    assert row["outcome"] == "silent" and row["why"] == "the microphone sent only zeros"
    assert row["audio"] == str(rt / "last_take.wav")


def test_settle_calls_audio_with_sound_but_no_words_nothing_heard(tmp_path):
    rt, o = tmp_path / "voxtype", tmp_path / "o.jsonl"
    t = take_id()
    take_dir(rt, t)
    (rt / "state").write_text("idle")
    wav(rt / "last_take.wav", [0, 900, -1200, 40] * 4000)
    clock = iter(x * 0.5 for x in range(100))
    assert rel.settle(t, runtime=rt, outcomes=o, clock=lambda: next(clock), sleep=lambda s: None, worker=lambda _t: False) == "no_speech"
    assert rows(o)[0]["outcome"] == "empty"


def test_settle_waits_while_shuushs_own_worker_still_holds_the_take(tmp_path):
    rt, o = tmp_path / "voxtype", tmp_path / "o.jsonl"
    t = take_id()
    take_dir(rt, t)
    (rt / "state").write_text("idle")
    asked = []

    def worker(take):
        asked.append(take)
        if len(asked) == 3:
            (rt / "outcome.json").write_text(json.dumps({"take_id": t, "outcome": "delivered", "at_ms": 1}))
        return True

    clock = iter(x * 0.5 for x in range(200))
    assert rel.settle(t, runtime=rt, outcomes=o, clock=lambda: next(clock), sleep=lambda s: None, worker=worker) == ""
    assert asked and rows(o) == []


def test_settle_leaves_a_take_that_got_the_daemons_receipt_alone(tmp_path):
    rt, o = tmp_path / "voxtype", tmp_path / "o.jsonl"
    t = take_id()
    take_dir(rt, t)
    (rt / "state").write_text("idle")
    (rt / "outcome.json").write_text(json.dumps({"take_id": t, "outcome": "delivered", "at_ms": 1}))
    assert rel.settle(t, runtime=rt, outcomes=o, sleep=lambda s: None) == ""
    assert rows(o) == []


def test_settle_waits_while_the_daemon_is_still_writing(tmp_path):
    rt, o = tmp_path / "voxtype", tmp_path / "o.jsonl"
    t = take_id()
    take_dir(rt, t)
    (rt / "state").write_text("transcribing")
    clock = iter(x * 10.0 for x in range(100))
    assert rel.settle(t, runtime=rt, outcomes=o, timeout=60, clock=lambda: next(clock), sleep=lambda s: None) == "timeout"
    assert rows(o) == []


def test_a_take_whose_daemon_died_is_named_at_the_next_start(tmp_path):
    rt, o, h = tmp_path / "voxtype", tmp_path / "o.jsonl", tmp_path / "h.jsonl"
    dead = 2 ** 22 + 12345
    take_dir(rt, "100", pid=dead)
    take_dir(rt, "200")
    (rt / "current_capture").write_text("200")
    (rt / "pid").write_text(str(os.getpid()))
    assert rel.record(rt, o, h, now=time.time()) == 1
    [row] = rows(o)
    assert row["take_id"] == "100" and row["outcome"] == "daemon_died"


def test_the_journal_survives_a_reboot_and_still_counts_the_lost_take(tmp_path):
    rt, o, h = tmp_path / "voxtype", tmp_path / "o.jsonl", tmp_path / "h.jsonl"
    take_dir(rt, "300", cls="com.t3tools.T3Code")
    (rt / "target_profile").write_text("agent")
    (rt / "pid").write_text("4242")
    assert rel.start("300", runtime=rt, outcomes=o, now=NOW) == 0
    [st] = rows(o)
    assert st["source"] == "start" and st["address"] == "0xabc" and st["daemon_pid"] == "4242" and st["boot"]
    assert "secret" not in o.read_text()
    after_reboot = tmp_path / "fresh-runtime"
    lines = o.read_text().replace(st["boot"], "an-older-boot")
    o.write_text(lines)
    assert rel.record(after_reboot, o, h, now=NOW + 3600) == 1
    assert rows(o)[-1]["outcome"] == "daemon_died"
    r = rel.report(h, o, days=1, now=NOW + 3600)
    assert r["started"] == 1 and r["totals"]["daemon_died"] == 1 and r["failure_rate_pct"] == 100.0


def test_report_prints_the_true_denominator(tmp_path):
    o, h = tmp_path / "o.jsonl", tmp_path / "h.jsonl"
    o.write_text("".join(json.dumps(r) + "\n" for r in [
        {"ts": rel._iso(NOW - 60), "take_id": "1", "outcome": "delivered", "source": "outcome"},
        {"ts": rel._iso(NOW - 50), "take_id": "2", "outcome": "cancelled", "source": "shuush"},
        {"ts": rel._iso(NOW - 40), "take_id": "3", "outcome": "silent", "source": "shuush"},
        {"ts": rel._iso(NOW - 30), "take_id": "4", "outcome": "empty", "source": "shuush"},
    ]))
    r = rel.report(h, o, days=1, now=NOW)
    text = rel.format_report(r, h, o)
    assert "takes started: 4, with a receipt: 4  (every take accounted for)" in text
    assert r["n"] == 2 and r["delivered_rate"] == 0.5 and r["failure_rate_pct"] == 50.0


def test_recover_lists_the_last_takes_and_brings_back_one(tmp_path):
    rt, o, h = tmp_path / "voxtype", tmp_path / "o.jsonl", tmp_path / "h.jsonl"
    d = take_dir(rt, "10")
    (d / "recovered.txt").write_text("kept words")
    take_dir(rt, "11")
    (rt / "takes" / "11" / "pp_private").write_text("")
    (rt / "takes" / "11" / "recovered.txt").write_text("a password")
    for t in ("10", "11", "12"):
        rel.start(t, runtime=rt, outcomes=o, now=NOW + int(t))
    rel.receipt("10", "recovered", runtime=rt, outcomes=o, now=NOW + 20)
    h.write_text(json.dumps({"ts": rel._iso(NOW + 30), "take_id": "12", "outcome": "delivered", "clean": "typed words"}) + "\n")
    j = rel.journal(o, h, rt, last=5)
    assert [x["take_id"] for x in j] == ["12", "11", "10"]
    assert j[0]["words_in"] == "history" and "words_in" not in j[1] and j[2]["words_in"] == "kept"
    assert rel.words_of("10", h, rt) == "kept words" and rel.words_of("11", h, rt) is None
    out = subprocess.run([sys.executable, "-I", str(ROOT / "libexec/shuush_reliability.py"), "words", "1",
                          "--outcomes", str(o), "--history", str(h), "--runtime", str(rt)], capture_output=True, text=True)
    assert out.returncode == 0 and out.stdout == "typed words"
    listed = rel.format_journal(j)
    assert "shuush recover 1" in listed and "typed words" not in listed and "kept words" not in listed


# ── phase 1: the Do key ──────────────────────────────────────────────────────────


class Fake:
    name = "fake"

    def __init__(self, windows=("0xabc",), focus="0xabc", ok=True):
        self.windows, self.focus, self.ok, self.sent = list(windows), focus, ok, []

    def valid(self, a):
        return a.startswith("0x")

    def exists(self, a):
        return a in self.windows

    def focused(self):
        return self.focus

    def send_enter(self, a):
        self.sent.append(a)
        return self.ok, "fake"

    def active(self):
        return {"address": self.focus or "", "class": "kitty", "pid": 7}


def idle_world(tmp_path, monkeypatch):
    rt = tmp_path / "voxtype"
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    t = take_id()
    take_dir(rt, t, cls="com.t3tools.T3Code")
    (rt / "takes" / t / "disposition").write_text("delivered\n")
    (rt / "current_capture").write_text(t)
    (rt / "state").write_text("idle")
    return rt, t


def test_a_tap_sends_enter_into_the_last_takes_window(tmp_path, monkeypatch):
    rt, t = idle_world(tmp_path, monkeypatch)
    ad = Fake()
    r = do.tap(rt, ad)
    assert r["result"] == "sent" and ad.sent == ["0xabc"]
    doc = json.loads((rt / "do.json").read_text())
    assert doc["result"] == "sent" and doc["class"] == "com.t3tools.T3Code" and doc["take_id"] == t
    [row] = rows(tmp_path / "state/shuush/do.jsonl")
    assert row == {"ts": row["ts"], "result": "sent", "app_class": "com.t3tools.T3Code", "via": "fake"}


def test_a_tap_does_nothing_when_the_window_closed(tmp_path, monkeypatch):
    rt, _ = idle_world(tmp_path, monkeypatch)
    ad = Fake(windows=[], focus="0xdef")
    assert do.tap(rt, ad)["result"] == "gone" and ad.sent == []
    assert json.loads((rt / "do.json").read_text())["result"] == "gone"


def test_send_refuses_a_reused_address_or_changed_field(tmp_path, monkeypatch):
    rt, t = idle_world(tmp_path, monkeypatch)
    ad = Fake()
    monkeypatch.setattr(ad, "active", lambda: {"address": "0xabc", "pid": 88})
    assert do.tap(rt, ad)["result"] == "moved" and not ad.sent
    (rt / "takes" / t / "target_field").touch()
    ad = Fake()
    monkeypatch.setattr(do.rel, "check_field", lambda d: False)
    assert do.tap(rt, ad)["result"] == "moved" and not ad.sent


def test_a_tap_does_nothing_when_another_window_has_focus(tmp_path, monkeypatch):
    rt, _ = idle_world(tmp_path, monkeypatch)
    ad = Fake(windows=["0xabc", "0xdef"], focus="0xdef")
    assert do.tap(rt, ad)["result"] == "moved" and ad.sent == []


def test_a_tap_with_no_take_yet_says_so(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    rt = tmp_path / "voxtype"
    rt.mkdir()
    ad = Fake()
    assert do.tap(rt, ad)["result"] == "none" and ad.sent == []


def test_focus_that_cannot_be_read_sends_nothing(tmp_path, monkeypatch):
    rt, _ = idle_world(tmp_path, monkeypatch)
    ad = Fake(focus=None)
    assert do.tap(rt, ad)["result"] == "failed" and ad.sent == []


def test_a_hold_without_a_command_take_sends_nothing(tmp_path, monkeypatch):
    rt, _ = idle_world(tmp_path, monkeypatch)
    (rt / "do_down").write_text(str(do.now_ms() - 900))
    ad = Fake()
    assert do.release(rt, ad)["result"] == "failed" and ad.sent == []
    assert not (rt / "do_down").exists()
    monkeypatch.setenv("SHUUSH_DO_COMMANDS", "0")
    (rt / "do_down").write_text(str(do.now_ms() - 900))
    assert do.release(rt, ad)["result"] == "commands" and ad.sent == []


def test_a_quick_release_is_a_tap(tmp_path, monkeypatch):
    rt, _ = idle_world(tmp_path, monkeypatch)
    armed = []
    ad = Fake()
    do.press(rt, ad, arm=armed.append)
    assert len(armed) == 1
    assert do.release(rt, ad)["result"] == "sent"


def test_a_tap_in_a_hands_free_take_finishes_it_and_sends_once_it_is_typed(tmp_path, monkeypatch):
    rt, t = idle_world(tmp_path, monkeypatch)
    (rt / "takes" / t / "disposition").unlink()
    (rt / "state").write_text("recording")
    stops = []

    def finish(_rt):
        stops.append(1)
        (rt / "state").write_text("transcribing")

    monkeypatch.setattr(do, "finish_take", finish)
    monkeypatch.setenv("SHUUSH_DO_SETTLE_MS", "0")
    polls = []

    def sleep(_s):
        polls.append(1)
        if len(polls) == 3:
            (rt / "outcome.json").write_text(json.dumps({"take_id": t, "outcome": "delivered", "at_ms": 1}))

    ad = Fake()
    r = do.tap(rt, ad, sleep=sleep)
    assert stops == [1] and r["result"] == "sent" and ad.sent == ["0xabc"]
    assert len(polls) >= 3


def test_a_take_that_ends_without_typing_is_not_sent(tmp_path, monkeypatch):
    rt, t = idle_world(tmp_path, monkeypatch)
    (rt / "state").write_text("transcribing")
    (rt / "takes" / t / "disposition").write_text("recovered\n")
    ad = Fake()
    r = do.tap(rt, ad, sleep=lambda s: None)
    assert r["result"] == "unsent" and r["why"] == "recovered" and ad.sent == []


def test_a_second_tap_while_waiting_does_not_send_twice(tmp_path, monkeypatch):
    rt, t = idle_world(tmp_path, monkeypatch)
    (rt / "state").write_text("recording")
    (rt / "takes" / t / "send_after").write_text("")
    monkeypatch.setattr(do, "finish_take", lambda _rt: (_ for _ in ()).throw(AssertionError("stopped twice")))
    assert do.tap(rt, Fake())["result"] == "waiting"


def test_a_tap_sends_once_per_take(tmp_path, monkeypatch):
    rt, t = idle_world(tmp_path, monkeypatch)
    ad = Fake()
    assert do.tap(rt, ad)["result"] == "sent"
    r = do.tap(rt, ad)
    assert r["result"] == "none" and r["why"] == "already sent" and ad.sent == ["0xabc"]


def test_a_tap_long_after_the_take_sends_nothing(tmp_path, monkeypatch):
    rt, t = idle_world(tmp_path, monkeypatch)
    old = time.time() - do.SEND_FOR_S - 5
    os.utime(rt / "takes" / t / "disposition", (old, old))
    ad = Fake()
    r = do.tap(rt, ad)
    assert r["result"] == "none" and r["why"] == "the take is too old to send" and ad.sent == []


def test_a_tap_needs_the_takes_receipt(tmp_path, monkeypatch):
    rt, t = idle_world(tmp_path, monkeypatch)
    (rt / "takes" / t / "disposition").unlink()
    monkeypatch.setattr(do, "WAIT_S", 0)
    ad = Fake()
    assert do.tap(rt, ad)["result"] == "unsent" and ad.sent == []


def test_a_tap_finds_the_takes_receipt_in_the_journal_once_outcome_json_moved_on(tmp_path, monkeypatch):
    rt, t = idle_world(tmp_path, monkeypatch)
    (rt / "takes" / t / "disposition").unlink()
    (rt / "outcome.json").write_text(json.dumps({"take_id": "1", "outcome": "ok"}))
    j = tmp_path / "state/shuush/outcomes.jsonl"
    j.parent.mkdir(parents=True, exist_ok=True)
    j.write_text(json.dumps({"take_id": t, "outcome": "started", "ts": rel._iso(time.time() - 3)}) + "\n"
                 + json.dumps({"take_id": t, "outcome": "ok", "ts": rel._iso(time.time() - 2)}) + "\n")
    ad = Fake()
    assert do.tap(rt, ad)["result"] == "sent"
    t2 = take_id()
    take_dir(rt, t2, cls="com.t3tools.T3Code")
    (rt / "current_capture").write_text(t2)
    with j.open("a") as f:
        f.write(json.dumps({"take_id": t2, "outcome": "ok", "ts": rel._iso(time.time() - 120)}) + "\n")
    assert do.tap(rt, ad)["result"] == "none" and ad.sent == ["0xabc"]


def test_in_kitty_a_tap_sends_only_into_the_takes_own_pane(tmp_path, monkeypatch):
    rt, t = idle_world(tmp_path, monkeypatch)
    d = rt / "takes" / t
    (d / "target_window").write_text(json.dumps({"class": "kitty", "address": "0xabc", "pid": 7}))
    focus, sent = {"pane": "4"}, []
    monkeypatch.setattr(do, "_kitty_sock", lambda w: "/run/kitty")
    monkeypatch.setattr(do, "kitty_focus", lambda w: focus["pane"])
    monkeypatch.setattr(do, "kitty_enter", lambda w, pane: sent.append(pane) or True)
    ad = Fake()
    r = do.tap(rt, ad)
    assert r["result"] == "moved" and sent == [] and ad.sent == []
    (d / "kitty_pane").write_text("3")
    assert do.tap(rt, ad)["result"] == "moved" and sent == []
    focus["pane"] = "3"
    r = do.tap(rt, ad)
    assert r["result"] == "sent" and r.get("via") is None and sent == ["3"] and ad.sent == []
    assert do.tap(rt, ad)["result"] == "none" and sent == ["3"]


def test_a_command_take_never_released_stops_by_itself(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    rt = tmp_path / "voxtype"
    stamp = str(do.now_ms() - do.HEAR_S * 1000 - 10)
    take = "1800000000000000001"
    (rt / "takes" / take).mkdir(parents=True)
    (rt / "do_down").write_text(stamp)
    (rt / "do_take").write_text(json.dumps({"stamp": stamp, "take": take, "at_ms": int(stamp)}))
    stopped = []
    assert do.watch(rt, stamp, take, sleep=lambda s: None, stop=lambda: stopped.append(1)) is True
    assert stopped == [1] and json.loads((rt / "do.json").read_text())["say"] == "Stopped · Do was held too long"
    ad = Fake()
    r = do.release(rt, ad)
    assert r["result"] == "cancelled" and ad.sent == []


def test_a_released_command_take_is_left_alone(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    rt = tmp_path / "voxtype"
    rt.mkdir()
    stamp, take = str(do.now_ms()), "1800000000000000002"
    (rt / "do_take").write_text(json.dumps({"stamp": stamp, "take": take}))
    stopped = []
    assert do.watch(rt, stamp, take, sleep=lambda s: None, stop=lambda: stopped.append(1)) is False and stopped == []


def test_hyprland_sends_by_window_and_only_a_checked_address(monkeypatch):
    calls = []

    def run(cmd, timeout=2.0):
        calls.append(cmd)
        return 0, "ok"

    monkeypatch.setattr(do, "_run", run)
    h = do.Hyprland()
    assert h.send_enter("0x55d1c0a3e2b0") == (True, "send_shortcut")
    assert calls == [["hyprctl", "dispatch", 'hl.dsp.send_shortcut({ mods = "", key = "Return", window = "address:0x55d1c0a3e2b0" })']]
    assert not h.valid('0xabc" }) os.execute("x') and not h.valid("") and h.valid("0xABC123")


def test_the_cli_tap_through_the_key_adapter_never_types_without_a_focus_check(tmp_path):
    rt = tmp_path / "rt" / "voxtype"
    t = take_id()
    take_dir(rt, t)
    (rt / "current_capture").write_text(t)
    (rt / "state").write_text("idle")
    bins = tmp_path / "bin"
    bins.mkdir()
    (bins / "wtype").write_text(f"#!/bin/sh\necho typed >> {tmp_path}/typed\n")
    (bins / "wtype").chmod(0o755)
    env = {"PATH": f"{bins}:/usr/bin:/bin", "HOME": str(tmp_path), "XDG_RUNTIME_DIR": str(tmp_path / "rt"),
           "XDG_STATE_HOME": str(tmp_path / "state"), "SHUUSH_DO_ADAPTER": "key"}
    p = subprocess.run([str(ROOT / "bin/shuush"), "do", "tap"], env=env, capture_output=True, text=True)
    assert p.returncode == 1 and not (tmp_path / "typed").exists()
    assert json.loads((rt / "do.json").read_text())["result"] == "failed"


# ── voice share ──────────────────────────────────────────────────────────────────


def test_voice_share_is_spoken_actions_over_spoken_and_counted_keys(tmp_path):
    h, o, dl, counts = tmp_path / "h.jsonl", tmp_path / "o.jsonl", tmp_path / "do.jsonl", tmp_path / "binds.tsv"
    day = time.strftime("%Y-%m-%d", time.localtime(NOW))
    old = time.strftime("%Y-%m-%d", time.localtime(NOW - 30 * 86400))
    h.write_text("".join(json.dumps(r) + "\n" for r in [
        {"ts": rel._iso(NOW - 60), "outcome": "delivered", "clean": "x" * 40, "app_class": "kitty", "take_id": "1"},
        {"ts": rel._iso(NOW - 50), "outcome": "delivered", "chars": 60, "app_class": "zen", "take_id": "2"},
        {"ts": rel._iso(NOW - 40), "outcome": "cancelled", "take_id": "3"},
    ]))
    dl.write_text(json.dumps({"ts": rel._iso(NOW - 30), "result": "sent"}) + "\n"
                  + json.dumps({"ts": rel._iso(NOW - 25), "result": "did", "verb": "focus"}) + "\n"
                  + json.dumps({"ts": rel._iso(NOW - 20), "result": "moved"}) + "\n")
    counts.write_text(f"{day}\t|SUPER+1\t5\tWorkspaces\tWorkspace 1\n"
                      f"{day}\t|F9\t9\tDictation\tDictate while held\n"
                      f"{day}\t|SUPER+A\t2\tApps\tLauncher\n"
                      f"{old}\t|SUPER+1\t99\tWorkspaces\tWorkspace 1\n")
    logs = tmp_path / "claude.jsonl"
    logs.write_text(json.dumps({"display": "y" * 160, "timestamp": int((NOW - 10) * 1000)}) + "\n")
    r = voice.report(7, NOW, h, o, dl, counts, [logs])
    assert r["spoken"] == {"takes": 2, "sends": 1, "commands": 1, "total": 4}
    assert r["keys"]["counted"] == 7 and r["voice_share_pct"] == 36.4
    assert r["text"]["terminal_chars"] == 40 and r["text"]["share_at_most_pct"] == 25.0
    assert voice.headline(r).startswith("Voice share: 36.4%")
    assert "x" * 10 not in json.dumps(r) and "y" * 10 not in json.dumps(r)


def test_voice_share_without_a_bind_counter_says_it_is_not_measured(tmp_path):
    r = voice.report(7, NOW, tmp_path / "h", tmp_path / "o", tmp_path / "d", tmp_path / "none.tsv", [])
    assert r["voice_share_pct"] is None and "not measured yet" in voice.headline(r)


def test_the_daemons_handover_cancel_is_not_the_end_while_the_worker_holds_the_take(tmp_path, monkeypatch):
    rt, t = idle_world(tmp_path, monkeypatch)
    (rt / "state").write_text("transcribing")
    (rt / "outcome.json").write_text(json.dumps({"take_id": t, "outcome": "cancelled", "at_ms": 1}))
    held = {"n": 0}

    def worker(_take):
        held["n"] += 1
        if held["n"] == 3:
            (rt / "outcome.json").write_text(json.dumps({"take_id": t, "outcome": "delivered", "at_ms": 2, "delivery_mode": "shuush"}))
        return True

    monkeypatch.setattr(do, "worker", worker)
    monkeypatch.setenv("SHUUSH_DO_SETTLE_MS", "0")
    ad = Fake()
    assert do.tap(rt, ad, sleep=lambda s: None)["result"] == "sent" and ad.sent == ["0xabc"]


def test_a_tap_sends_nothing_while_a_kuwai_panel_has_the_keyboard(tmp_path, monkeypatch):
    rt, t = idle_world(tmp_path, monkeypatch)
    (tmp_path / "kuwai").mkdir()
    (tmp_path / "kuwai" / "keys").write_text("panel\n")
    ad = Fake()
    r = do.tap(rt, ad)
    assert r["result"] == "moved" and r["why"] == "a panel has the keyboard" and ad.sent == []
    (tmp_path / "kuwai" / "keys").write_text("\n")
    assert do.tap(rt, ad)["result"] == "sent" and ad.sent == ["0xabc"]
