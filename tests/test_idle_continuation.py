"""Smart join and the daemon's word on whether the user acted between takes.

voxtype-fork-live tells the cleanup, through VOXTYPE_USER_ACTED_SINCE_LAST_TAKE,
whether the user typed, clicked or moved the pointer between the last
delivered take and this one (ext_idle_notifier_v1): "1", "0", or unset when
it cannot know. On "1" the cursor may be in another field, so a field read
left from before this take never decides the join; on "0" and unset the join
is exactly what it always was. Nothing here reaches the live session."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LIBEXEC = ROOT / "libexec"
sys.path.insert(0, str(LIBEXEC))

import shuush_caps  # noqa: E402
import shuush_deliver as sd  # noqa: E402

ENV = sd.USER_ACTED_ENV
JOINED = " but it works"
AS_IS = "But it works"


def test_the_variable_is_the_one_the_fork_sets() -> None:
    assert ENV == "VOXTYPE_USER_ACTED_SINCE_LAST_TAKE"
    assert shuush_caps.CAPS["user_acted"][0] == f"mark:{ENV}"


@pytest.mark.parametrize("value, want", [
    ("1", True), ("0", False), (" 1\n", True), (None, None), ("", None), ("yes", None), ("true", None), ("2", None),
])
def test_the_answer_is_yes_no_or_unknown(value, want) -> None:
    env = {} if value is None else {ENV: value}
    assert sd.user_acted(env) is want


def _take(tmp_path: Path, *, field: str | None, field_after_start: bool, caret: str | None = None) -> tuple[Path, Path]:
    """A runtime dir and a take that started at target_window's mtime, with
    the input method's field file written before or after that."""
    rt = tmp_path / "rt" / "voxtype"
    cap = rt / "takes" / "1800000000000000000"
    cap.mkdir(parents=True)
    start = cap / "target_window"
    start.write_text('{"address":"0x1","class":"org.gnome.TextEditor","pid":1}')
    if caret is not None:
        (cap / "take_screen_ctx.json").write_text(json.dumps({"before_caret": caret}))
    if field is not None:
        f = rt / "field_text.json"
        f.write_text(json.dumps({"before": field, "after": ""}))
        t = start.stat().st_mtime_ns
        when = t + 1_000_000_000 if field_after_start else t - 60_000_000_000
        os.utime(f, ns=(when, when))
    return rt, cap


def _join(rt: Path, cap: Path | None, acted: bool | None, text: str = AS_IS) -> str:
    return sd.apply_smart_join(text, rt, cap, mode="default", enabled=True, acted=acted)


def test_acted_true_never_joins_onto_a_field_read_from_before_the_take(tmp_path: Path) -> None:
    rt, cap = _take(tmp_path, field="The build passed", field_after_start=False)
    assert _join(rt, cap, True) == AS_IS


def test_acted_false_continues_the_take_before(tmp_path: Path) -> None:
    rt, cap = _take(tmp_path, field="The build passed", field_after_start=False)
    assert _join(rt, cap, False) == JOINED


def test_an_unknown_answer_keeps_the_join_it_always_had(tmp_path: Path) -> None:
    rt, cap = _take(tmp_path, field="The build passed", field_after_start=False)
    assert _join(rt, cap, None) == JOINED
    assert sd.apply_smart_join(AS_IS, rt, cap, mode="default", enabled=True) == JOINED


def test_acted_true_still_fits_a_field_read_for_this_take(tmp_path: Path) -> None:
    """The field the user clicked into, read after the take started, is
    where the cursor is: that join is right whatever happened before."""
    rt, cap = _take(tmp_path, field="The build passed", field_after_start=True)
    assert _join(rt, cap, True) == JOINED
    rt2, cap2 = _take(tmp_path / "b", field="Done.", field_after_start=True)
    assert _join(rt2, cap2, True, "next thing.") == " Next thing."


def test_acted_true_falls_back_to_this_takes_own_snapshot(tmp_path: Path) -> None:
    rt, cap = _take(tmp_path, field="Done.", field_after_start=False, caret="We shipped it")
    assert _join(rt, cap, True) == JOINED
    # The stale field would have said a sentence ended there.
    assert _join(rt, cap, None) == " But it works"


def test_acted_true_without_a_take_has_nothing_to_join_onto(tmp_path: Path) -> None:
    rt, _ = _take(tmp_path, field="The build passed", field_after_start=True)
    assert _join(rt, None, True) == AS_IS
    assert _join(rt, None, None) == JOINED
    assert _join(rt, None, False) == JOINED


def test_the_switches_and_command_mode_still_win(tmp_path: Path) -> None:
    rt, cap = _take(tmp_path, field="The build passed", field_after_start=True)
    for acted in (True, False, None):
        assert sd.apply_smart_join(AS_IS, rt, cap, mode="default", enabled=False, acted=acted) == AS_IS
        assert sd.apply_smart_join(AS_IS, rt, cap, mode="command", enabled=True, acted=acted) == AS_IS


# ── the delivery worker carries the answer from the handoff to the join ──────


@pytest.mark.parametrize("value, want", [("1", True), ("0", False), (None, None)])
def test_the_handoff_sends_the_daemons_answer(monkeypatch, value, want) -> None:
    sent: list[dict] = []
    monkeypatch.setattr(sd, "config_allows_handoff", lambda: (True, ""))
    monkeypatch.setattr(sd, "rpc", lambda payload, sock=None: sent.append(payload) or {"ok": True})
    monkeypatch.setattr(sys, "stdin", io.StringIO("but it works"))
    if value is None:
        monkeypatch.delenv(ENV, raising=False)
    else:
        monkeypatch.setenv(ENV, value)
    args = sd.argparse.Namespace(take_id="1", mode="default", profile="", session_id="", capture_dir="",
                                 transcript_ready_ms=0, bad_id=False, tagged=False, socket="")
    assert sd.cmd_enqueue(args) == 0
    assert sent[0]["user_acted"] is want


@pytest.mark.parametrize("sent, want", [(True, True), (False, False), (None, None), ("1", None), (1, None)])
def test_the_worker_keeps_only_a_yes_or_no(tmp_path: Path, monkeypatch, sent, want) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "rt"))
    srv = sd.DeliveryServer(tmp_path / "sock")
    jobs: list[sd.TakeJob] = []
    monkeypatch.setattr(srv, "_run_job_wrapper", lambda job: jobs.append(job))
    req = {"cmd": "enqueue", "take_id": "7", "raw": "x", "user_acted": sent}
    assert srv.enqueue(req)["ok"]
    for t in list(srv._threads):
        t.join(timeout=5)
    assert jobs and jobs[0].user_acted is want


@pytest.mark.parametrize("acted, want", [(True, "1"), (False, "0"), (None, None)])
def test_the_cleanup_it_runs_hears_the_same_answer(tmp_path: Path, monkeypatch, acted, want) -> None:
    # The worker's own environment never speaks for a take.
    monkeypatch.setenv(ENV, "1")
    srv = sd.DeliveryServer(tmp_path / "sock")
    job = sd.TakeJob(take_id="7", seq=1, raw="x", mode="default", profile="", session_id="", capture_dir=None,
                     transcript_ready_ms=0, user_acted=acted)
    assert srv._cleanup_env(job, tmp_path / "meta.json", False).get(ENV) == want


def test_the_whole_delivery_joins_by_the_takes_answer(tmp_path: Path, monkeypatch) -> None:
    rt, cap = _take(tmp_path, field="The build passed", field_after_start=False)
    typed: list[str] = []
    monkeypatch.setattr(sd, "target_still_focused", lambda *a, **k: True)
    monkeypatch.setattr(sd, "type_text", lambda text, env: typed.append(text) or (True, ""))
    monkeypatch.setattr(sd, "is_private_take", lambda *a: False)
    srv = sd.DeliveryServer(tmp_path / "sock")
    monkeypatch.setattr(srv, "_finalize_result", lambda *a, **k: None)
    for acted in (True, False, None):
        job = sd.TakeJob(take_id="1800000000000000000", seq=1, raw=AS_IS, mode="default", profile="",
                         session_id="s", capture_dir=cap, transcript_ready_ms=0, user_acted=acted)
        srv._deliver_whole(job, AS_IS, {}, {"PP_SMART_JOIN": "1"}, rt, {})
    assert typed == [AS_IS, JOINED, JOINED]


# ── the cleanup script's own smart_join and its no-take snapshot ─────────────


def _shell_join(tmp_path: Path, text: str, acted: str | None, *, take: bool, field: str | None = None,
                caret: str | None = None) -> str:
    """smart_join() from voxtype-postprocess.sh on its own, as tests/test_sandbox.sh runs it."""
    rt = tmp_path / "voxtype"
    rt.mkdir(parents=True)
    capture = rt
    if take:
        capture = rt / "takes" / "1"
        capture.mkdir(parents=True)
    if field is not None:
        (rt / "field_text.json").write_text(json.dumps({"before": field, "after": ""}))
    if caret is not None:
        (capture / "take_screen_ctx.json").write_text(json.dumps({"before_caret": caret}))
    script = (LIBEXEC / "voxtype-postprocess.sh").read_text()
    start = script.index("smart_join() {")
    body = script[start:script.index("\n}\n", start) + 3]
    env = {"PATH": "/usr/bin:/bin", "MODE": "default", "RT": str(rt), "CONF": str(tmp_path),
           "CAPTURE": str(capture), "TAKE": "1" if take else ""}
    if acted is not None:
        env[ENV] = acted
    p = subprocess.run(["bash", "-c", body + '\ntext="$1"; smart_join; printf "%s" "$text"', "_", text],
                       capture_output=True, text=True, env=env, timeout=10)
    assert p.returncode == 0, p.stderr
    return p.stdout


@pytest.mark.parametrize("acted, want", [("1", AS_IS), ("0", JOINED), (None, JOINED)])
def test_the_scripts_join_without_a_take_reads_no_field_after_the_user_acted(tmp_path: Path, acted, want) -> None:
    assert _shell_join(tmp_path, AS_IS, acted, take=False, field="The build passed") == want
    assert _shell_join(tmp_path / "b", AS_IS, acted, take=False, caret="The build passed") == want


@pytest.mark.parametrize("acted", ["1", "0", None])
def test_the_scripts_join_with_a_take_uses_its_own_snapshot(tmp_path: Path, acted) -> None:
    assert _shell_join(tmp_path, AS_IS, acted, take=True, field="Done.", caret="The build passed") == JOINED


def _daemon_run(tmp_path: Path, raw: str, acted: str | None, *, caret: str | None = None,
                field: dict | None = None) -> str:
    """voxtype-postprocess.sh as the daemon runs it, offline: with a take
    whose field the input method read, or with no take and the shared
    record-start snapshot in the runtime dir."""
    shim = tmp_path / "shim"
    shim.mkdir(parents=True)
    for c in ("wl-paste", "wl-copy", "hyprctl", "niri", "swaymsg", "notify-send", "kitten"):
        (shim / c).write_text("#!/bin/sh\nexit 1\n")
        (shim / c).chmod(0o755)
    conf = tmp_path / "config/voxtype"
    conf.mkdir(parents=True)
    (conf / "postprocess.env").write_text('PP_ORDER="offline"\nPP_KEEP_ON_CLIPBOARD=0\n')
    rt = tmp_path / "rt/voxtype"
    rt.mkdir(parents=True)
    capture = rt
    if field is not None:
        capture = rt / "takes/1"
        capture.mkdir(parents=True)
        (rt / "current_capture").write_text("1")
        (capture / "target_window").write_text('{"address":"0x1","class":"com.t3tools.t3code","pid":1}')
        (capture / "take_window").touch()
        (rt / "field_text.json").write_text(json.dumps(field))
    ctx = {"password": False, "private": False, "known": "atspi", "draft": "", "screen": ""}
    if caret is not None:
        ctx["before_caret"] = caret
    (capture / "take_screen_ctx.json").write_text(json.dumps(ctx))
    env = {"PATH": f"{shim}:/usr/bin:/bin", "HOME": str(tmp_path), "XDG_CONFIG_HOME": str(tmp_path / "config"),
           "XDG_RUNTIME_DIR": str(tmp_path / "rt"), "XDG_STATE_HOME": str(tmp_path / "state"),
           "SHUUSH_VOXTYPE_BIN": str(ROOT / "tests/fixtures/fake-voxtype"), "SHUUSH_LOCAL_URL": "http://127.0.0.1:9"}
    if acted is not None:
        env[ENV] = acted
    p = subprocess.run(["bash", str(LIBEXEC / "voxtype-postprocess.sh")], input=raw, text=True,
                       capture_output=True, env=env, timeout=60)
    return p.stdout


@pytest.mark.parametrize("acted, want", [("1", "But it works."), ("0", " but it works."), (None, " but it works.")])
def test_the_daemon_path_without_a_take_drops_the_shared_snapshot_after_the_user_acted(tmp_path, acted, want):
    assert _daemon_run(tmp_path, "But it works", acted, caret="The build passed") == want


@pytest.mark.parametrize("acted", ["1", "0", None])
def test_the_daemon_path_fits_a_field_read_for_this_take_whatever_the_answer(tmp_path, acted):
    out = _daemon_run(tmp_path, "But the tests cost twenty five dollars", acted,
                      field={"before": "The build passed", "after": ""})
    assert out == " but the tests cost $25."
