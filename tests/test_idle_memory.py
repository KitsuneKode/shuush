#!/usr/bin/env python3
"""Focused fake-fixture tests for voxtype idle recognition memory tooling.

Everything here uses synthetic procfs directories, synthetic XDG runtime/config
trees, fake-voxtype (tests/fixtures/fake-voxtype), and an in-process fake
restart callback. Nothing touches real daemons, real /proc, systemctl, audio,
desktop sessions, or user files.
"""
from __future__ import annotations

import fcntl
import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
LIBEXEC = ROOT / "libexec"
FIX = ROOT / "tests" / "fixtures"
FAKE = FIX / "fake-voxtype"
STOCK = FIX / "schema-stock.json"
FORK = FIX / "schema-fork.json"

sys.path.insert(0, str(LIBEXEC))
import shuush_caps  # noqa: E402
import shuush_idle_memory as im  # noqa: E402
import shuush_speed  # noqa: E402
import shuush_wire  # noqa: E402


# ── Fake fixture builders ────────────────────────────────────────────────────


def make_fork_mem_schema(tmp_path: Path) -> Path:
    """Extend schema-fork.json with kitsune/live's decoder_on_cpu & cuda_memory_limit_mb."""
    doc = json.loads(FORK.read_text(encoding="utf-8"))
    existing = {k["key"] for k in doc["keys"]}
    if "parakeet.decoder_on_cpu" not in existing:
        doc["keys"].append({
            "compiled": True,
            "file_value": None,
            "key": "parakeet.decoder_on_cpu",
            "type": "bool",
            "value": True,
        })
    if "parakeet.cuda_memory_limit_mb" not in existing:
        doc["keys"].append({
            "compiled": True,
            "file_value": None,
            "key": "parakeet.cuda_memory_limit_mb",
            "max": 65536,
            "min": 256,
            "type": "int",
            "value": None,
        })
    out = tmp_path / "schema-fork-mem.json"
    out.write_text(json.dumps(doc), encoding="utf-8")
    return out


def make_fake_proc(
    proc_root: Path,
    pid: int,
    *,
    exe_name: str = "/usr/local/bin/voxtype",
    pss_mib: float | None = 1152.0,
    swap_pss_mib: float | None = 0.0,
    swap_mib: float = 0.0,
    rss_mib: float = 1200.0,
    use_status_only: bool = False,
) -> Path:
    pdir = proc_root / str(pid)
    pdir.mkdir(parents=True, exist_ok=True)
    os.symlink(exe_name, pdir / "exe")
    (pdir / "comm").write_text(os.path.basename(exe_name) + "\n", encoding="utf-8")
    if use_status_only:
        (pdir / "status").write_text(
            f"Name:\t{os.path.basename(exe_name)}\n"
            f"VmRSS:\t{int(rss_mib * 1024)} kB\n"
            f"VmSwap:\t{int(swap_mib * 1024)} kB\n",
            encoding="utf-8",
        )
    elif pss_mib is not None:
        lines = [
            f"Rss:                {int(rss_mib * 1024)} kB",
            f"Pss:                {int(pss_mib * 1024)} kB",
            f"Swap:               {int(swap_mib * 1024)} kB",
        ]
        if swap_pss_mib is not None:
            lines.append(f"SwapPss:            {int(swap_pss_mib * 1024)} kB")
        (pdir / "smaps_rollup").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return pdir


def make_env(
    tmp_path: Path,
    *,
    schema: Path = FORK,
    config_text: str = 'engine = "parakeet"\n\n[parakeet]\nmodel = "parakeet-tdt-0.6b-v3"\nidle_unload_secs = 120\n',
    pid: int | None = 4242,
    state: str | None = "idle",
    idle_age_secs: float = 240.0,
    now: float = 1_800_000_000.0,
) -> tuple[dict[str, str], Path, Path, Path]:
    rt = tmp_path / "rt"
    vt_rt = rt / "voxtype"
    sh_rt = rt / "shuush"
    cfg_dir = tmp_path / "config" / "voxtype"
    proc_root = tmp_path / "proc"
    for d in (vt_rt, sh_rt, cfg_dir, proc_root, tmp_path / "home", tmp_path / "state"):
        d.mkdir(parents=True, exist_ok=True)
    cfg = cfg_dir / "config.toml"
    cfg.write_text(config_text, encoding="utf-8")
    mtime = now - idle_age_secs
    os.utime(cfg, (mtime - 10, mtime - 10))
    if pid is not None:
        (vt_rt / "pid").write_text(f"{pid}\n", encoding="utf-8")
    if state is not None:
        st = vt_rt / "state"
        st.write_text(f"{state}\n", encoding="utf-8")
        os.utime(st, (mtime, mtime))
    ver = vt_rt / "version"
    ver.write_text("1.3.1+g828874e2\n", encoding="utf-8")
    os.utime(ver, (mtime - 60, mtime - 60))

    env = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(tmp_path / "home"),
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "XDG_STATE_HOME": str(tmp_path / "state"),
        "XDG_RUNTIME_DIR": str(rt),
        "SHUUSH_VOXTYPE_BIN": str(FAKE),
        "FAKE_SCHEMA": str(schema),
        "LC_ALL": "C.UTF-8",
    }
    return env, rt, proc_root, cfg


def apply_monkey_env(monkeypatch: pytest.MonkeyPatch, env: dict[str, str]) -> None:
    for k in ("HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_RUNTIME_DIR", "SHUUSH_VOXTYPE_BIN", "FAKE_SCHEMA", "PP_LOCAL_KEEP_ALIVE"):
        if k in env:
            monkeypatch.setenv(k, env[k])
        else:
            monkeypatch.delenv(k, raising=False)


# ── 1. Procfs memory parsing & PID identity ──────────────────────────────────


def test_proc_memory_parses_pss_plus_swappss_and_fallbacks(tmp_path: Path) -> None:
    vt_rt = tmp_path / "rt" / "voxtype"
    vt_rt.mkdir(parents=True)
    proc = tmp_path / "proc"

    # Primary: PSS + SwapPss = 900 + 252 = 1152 MiB (matches real over-budget case)
    (vt_rt / "pid").write_text("1001\n")
    make_fake_proc(proc, 1001, pss_mib=900.0, swap_pss_mib=252.0, swap_mib=400.0)
    m = im.read_proc_memory(vt_rt, proc_root=proc)
    assert m.running and m.verified_voxtype and m.source == "smaps_rollup"
    assert m.total_mib == 1152.0

    # Without SwapPss line: falls back to Swap
    (vt_rt / "pid").write_text("1002\n")
    make_fake_proc(proc, 1002, pss_mib=700.0, swap_pss_mib=None, swap_mib=150.0)
    m2 = im.read_proc_memory(vt_rt, proc_root=proc)
    assert m2.total_mib == 850.0

    # Without smaps_rollup: falls back to status VmRSS + VmSwap
    (vt_rt / "pid").write_text("1003\n")
    make_fake_proc(proc, 1003, rss_mib=600.0, swap_mib=250.0, use_status_only=True)
    m3 = im.read_proc_memory(vt_rt, proc_root=proc)
    assert m3.source == "status_rss_swap" and m3.total_mib == 850.0

    # Reused PID pointing at a non-voxtype executable is rejected
    (vt_rt / "pid").write_text("1004\n")
    make_fake_proc(proc, 1004, exe_name="/usr/bin/bash", pss_mib=1500.0)
    m4 = im.read_proc_memory(vt_rt, proc_root=proc)
    assert not m4.running and m4.error == "pid_not_voxtype"


# ── 2. Capabilities, config audit, tune, and wire integration ────────────────


def test_caps_detects_new_fork_memory_keys(tmp_path: Path) -> None:
    schema = make_fork_mem_schema(tmp_path)
    env, _, _, _ = make_env(tmp_path, schema=schema)
    doc = json.loads(
        subprocess.run(
            [sys.executable, "-I", str(LIBEXEC / "shuush_caps.py")],
            env=env, capture_output=True, text=True, check=True,
        ).stdout
    )
    assert doc["caps"]["idle_unload"] is True
    assert doc["caps"]["decoder_on_cpu"] is True
    assert doc["caps"]["cuda_memory_limit"] is True

    env_stock, _, _, _ = make_env(tmp_path / "stock", schema=STOCK)
    doc_stock = json.loads(
        subprocess.run(
            [sys.executable, "-I", str(LIBEXEC / "shuush_caps.py")],
            env=env_stock, capture_output=True, text=True, check=True,
        ).stdout
    )
    assert doc_stock["caps"]["idle_unload"] is False
    assert doc_stock["caps"]["decoder_on_cpu"] is False
    assert doc_stock["caps"]["cuda_memory_limit"] is False


def test_tune_fork_parakeet_lowers_600_to_120_and_unwire_restores(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    orig = (
        'engine = "parakeet"\n\n'
        '[parakeet]\n'
        'model = "parakeet-tdt-0.6b-v3"\n'
        'idle_unload_secs = 600\n'
    )
    env, _, _, cfg = make_env(tmp_path, schema=FORK, config_text=orig)
    apply_monkey_env(monkeypatch, env)

    # Dry-run writes nothing
    rc_dry, dry = im.run_tune(idle_secs=120, dry_run=True)
    assert rc_dry == 0 and dry["dry_run"] is True
    assert cfg.read_text() == orig
    assert not shuush_wire.manifest_path().exists()

    # Apply lowers 600 -> 120 via voxtype config set and records in wired.json
    rc, res = im.run_tune(idle_secs=120)
    assert rc == 0 and res["changed"] == 1
    assert tomllib.loads(cfg.read_text())["parakeet"]["idle_unload_secs"] == 120
    man = shuush_wire.load_manifest()["keys"]
    assert man["parakeet.idle_unload_secs"] == {"old": 600, "new": 120, "via": "voxtype"}
    assert "parakeet.on_demand_loading" not in man

    # shuush unwire restores 600 cleanly
    un = subprocess.run(
        [sys.executable, "-I", str(LIBEXEC / "shuush_wire.py"), "unwire"],
        env=env, capture_output=True, text=True, check=True,
    )
    assert un.returncode == 0
    assert tomllib.loads(cfg.read_text())["parakeet"]["idle_unload_secs"] == 600


def test_tune_preserves_tighter_user_value_and_decoder_cuda_options(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    schema = make_fork_mem_schema(tmp_path)
    orig = (
        'engine = "parakeet"\n\n'
        '[parakeet]\n'
        'model = "parakeet-tdt-0.6b-v3"\n'
        'idle_unload_secs = 60\n'
        'decoder_on_cpu = false\n'
    )
    env, _, _, cfg = make_env(tmp_path, schema=schema, config_text=orig)
    apply_monkey_env(monkeypatch, env)

    rc, res = im.run_tune(idle_secs=120, cuda_limit_mb=1800)
    assert rc == 0
    data = tomllib.loads(cfg.read_text())
    # Tighter positive user setting (60 <= 120) is preserved
    assert data["parakeet"]["idle_unload_secs"] == 60
    assert data["parakeet"]["decoder_on_cpu"] is False
    assert data["parakeet"]["cuda_memory_limit_mb"] == 1800
    assert not any(r["key"] == "parakeet.on_demand_loading" for r in res["keys"])


def test_tune_stock_parakeet_never_enables_on_demand_loading(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    orig = 'engine = "parakeet"\n\n[parakeet]\nmodel = "parakeet-tdt-0.6b-v3"\n'
    env, _, _, cfg = make_env(tmp_path, schema=STOCK, config_text=orig)
    apply_monkey_env(monkeypatch, env)

    rc, res = im.run_tune(idle_secs=120)
    assert rc == 0 and res["changed"] == 0
    assert cfg.read_text() == orig
    assert "on_demand_loading" not in cfg.read_text()
    assert any(r["action"] == "skip" and "hot path" in r["why"] for r in res["keys"])


def test_tune_whisper_tunes_cold_model_timeout_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    orig = 'engine = "whisper"\n\n[whisper]\nmodel = "large-v3-turbo"\ncold_model_timeout_secs = 300\n'
    env, _, _, cfg = make_env(tmp_path, schema=STOCK, config_text=orig)
    apply_monkey_env(monkeypatch, env)

    rc, res = im.run_tune(idle_secs=120)
    assert rc == 0 and res["changed"] == 1
    data = tomllib.loads(cfg.read_text())
    assert data["whisper"]["cold_model_timeout_secs"] == 120
    assert data["whisper"].get("on_demand_loading", False) is False


def test_tune_rejects_hot_path_thrashing_idle_secs(tmp_path: Path) -> None:
    env, _, _, _ = make_env(tmp_path, schema=FORK)
    r = subprocess.run(
        [sys.executable, "-I", str(LIBEXEC / "shuush_idle_memory.py"), "tune", "--idle-secs", "5"],
        env=env, capture_output=True, text=True,
    )
    assert r.returncode == 2 and "thrash the hot path" in r.stderr


def test_wire_opt_in_idle_unload_secs_and_unwire(tmp_path: Path) -> None:
    orig = 'engine = "parakeet"\n\n[parakeet]\nmodel = "parakeet-tdt-0.6b-v3"\n\n[output]\nmode = "type"\n'
    env, _, _, cfg = make_env(tmp_path, schema=FORK, config_text=orig)
    r = subprocess.run(
        [sys.executable, "-I", str(LIBEXEC / "shuush_wire.py"), "wire",
         "--command", "/opt/shuush/libexec/voxtype-postprocess.sh", "--idle-unload-secs", "120"],
        env=env, capture_output=True, text=True,
    )
    assert r.returncode == 0, r.stderr
    assert tomllib.loads(cfg.read_text())["parakeet"]["idle_unload_secs"] == 120
    st = json.loads(
        subprocess.run(
            [sys.executable, "-I", str(LIBEXEC / "shuush_wire.py"), "status", "--json"],
            env=env, capture_output=True, text=True, check=True,
        ).stdout
    )
    assert any(k["key"] == "parakeet.idle_unload_secs" and k["state"] == "ok" for k in st["keys"])
    assert subprocess.run(
        [sys.executable, "-I", str(LIBEXEC / "shuush_wire.py"), "unwire"],
        env=env, capture_output=True, text=True,
    ).returncode == 0
    assert "idle_unload_secs" not in tomllib.loads(cfg.read_text()).get("parakeet", {})


def test_local_keep_alive_is_section_aware(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PP_LOCAL_KEEP_ALIVE", raising=False)
    conf = tmp_path / "voxtype"
    conf.mkdir()
    (conf / "config.toml").write_text("[other]\nidle_unload_secs = 999\n\n[parakeet]\nidle_unload_secs = 120\n")
    assert shuush_speed.local_keep_alive(conf) == "120s"
    (conf / "config.toml").write_text("[other]\nidle_unload_secs = 999\n")
    assert shuush_speed.local_keep_alive(conf) == "120s"


# ── 3. Guarded idle reclaim: strict safety gates & no blind restarts ─────────


def test_reclaim_executes_only_when_all_gates_pass_and_enforces_cooldown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = 1_800_000_000.0
    env, rt, proc, cfg = make_env(tmp_path, schema=FORK, pid=4242, state="idle", idle_age_secs=240.0, now=now)
    apply_monkey_env(monkeypatch, env)
    make_fake_proc(proc, 4242, pss_mib=1152.0, swap_pss_mib=0.0)
    vox = shuush_wire.Voxtype(str(FAKE))

    calls: list[int] = []
    def fake_restart() -> tuple[bool, str]:
        calls.append(1)
        return True, ""

    # Dry-run: eligible, does not call restart
    rc_dry, dry = im.run_guarded_reclaim(
        budget_mib=800.0, grace_secs=60, cooldown_secs=600, dry_run=True,
        rt_root=rt, proc_root=proc, cfg_path=cfg, vox=vox, restart_fn=fake_restart, now_fn=lambda: now,
    )
    assert rc_dry == 0 and dry["decision"]["eligible"] is True and dry["executed"] is False
    assert dry["decision"]["retained_after_unload"] is True
    assert calls == []

    # Real guarded reclaim: runs once and records cooldown state
    rc, res = im.run_guarded_reclaim(
        budget_mib=800.0, grace_secs=60, cooldown_secs=600, dry_run=False,
        rt_root=rt, proc_root=proc, cfg_path=cfg, vox=vox, restart_fn=fake_restart, now_fn=lambda: now,
    )
    assert rc == 0 and res["executed"] is True and res["decision"]["action"] == "reclaimed"
    assert calls == [1]
    assert im.reclaim_state_path(rt).is_file()

    # Second run inside cooldown window (100s later): deferred, no thrashing
    rc2, res2 = im.run_guarded_reclaim(
        budget_mib=800.0, grace_secs=60, cooldown_secs=600, dry_run=False,
        rt_root=rt, proc_root=proc, cfg_path=cfg, vox=vox, restart_fn=fake_restart, now_fn=lambda: now + 100.0,
    )
    assert rc2 == 0 and res2["executed"] is False and res2["decision"]["reason"] == "cooldown_active"
    assert calls == [1]


def test_rss_only_is_diagnostic_not_permission_to_restart(tmp_path, monkeypatch):
    now = 1_800_000_000.0
    env, rt, proc, cfg = make_env(tmp_path, schema=FORK, idle_age_secs=600, now=now)
    apply_monkey_env(monkeypatch, env)
    make_fake_proc(proc, 4242, use_status_only=True, rss_mib=1200)
    rc, report = im.run_guarded_reclaim(
        rt_root=rt, proc_root=proc, cfg_path=cfg, vox=shuush_wire.Voxtype(str(FAKE)),
        restart_fn=lambda: pytest.fail("RSS counts shared pages in full"), now_fn=lambda: now,
    )
    assert rc == 0 and not report["executed"]
    assert report["process"]["rss_kib"] == 1200 * 1024
    assert report["decision"]["action"] == "blocked"


def test_reclaim_noop_when_within_budget(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    now = 1_800_000_000.0
    env, rt, proc, cfg = make_env(tmp_path, schema=FORK, pid=4242, state="idle", idle_age_secs=300.0, now=now)
    apply_monkey_env(monkeypatch, env)
    make_fake_proc(proc, 4242, pss_mib=72.4, swap_pss_mib=0.0)
    vox = shuush_wire.Voxtype(str(FAKE))
    called = False

    def fake_restart() -> tuple[bool, str]:
        nonlocal called
        called = True
        return True, ""

    rc, res = im.run_guarded_reclaim(
        budget_mib=800.0, rt_root=rt, proc_root=proc, cfg_path=cfg, vox=vox,
        restart_fn=fake_restart, now_fn=lambda: now,
    )
    assert rc == 0 and res["decision"]["action"] == "noop" and res["decision"]["reason"] == "within_budget"
    assert called is False


@pytest.mark.parametrize("setup_kind", [
    "recording",
    "streaming",
    "transcribing",
    "outputting",
    "state_missing",
    "start_requested",
    "do_take",
    "meeting_recording",
    "meeting_start_trigger",
    "delivery_pending",
    "privacy_pending",
    "ime_sock",
    "start_lock_held",
])
def test_reclaim_never_affects_active_or_pending_take(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, setup_kind: str
) -> None:
    now = 1_800_000_000.0
    init_state = None if setup_kind == "state_missing" else (
        setup_kind if setup_kind in ("recording", "streaming", "transcribing", "outputting") else "idle"
    )
    env, rt, proc, cfg = make_env(tmp_path, schema=FORK, pid=4242, state=init_state, idle_age_secs=400.0, now=now)
    apply_monkey_env(monkeypatch, env)
    make_fake_proc(proc, 4242, pss_mib=1152.0)
    vt_rt = rt / "voxtype"
    sh_rt = rt / "shuush"
    held_fd = None

    try:
        if setup_kind == "start_requested":
            (vt_rt / "start_requested").write_text("1\n")
        elif setup_kind == "do_take":
            (vt_rt / "do_take").write_text("1\n")
        elif setup_kind == "meeting_recording":
            (vt_rt / "meeting_state").write_text("recording 42\n")
        elif setup_kind == "meeting_start_trigger":
            (vt_rt / "meeting_start").write_text("1\n")
        elif setup_kind == "delivery_pending":
            (vt_rt / "current_capture").write_text("1700000001\n")
            tdir = vt_rt / "takes" / "1700000001"
            tdir.mkdir(parents=True)
            (tdir / "shuush_delivery").write_text("pending\n")
        elif setup_kind == "privacy_pending":
            (vt_rt / "current_capture").write_text("1700000002\n")
            tdir = vt_rt / "takes" / "1700000002"
            tdir.mkdir(parents=True)
            (tdir / "privacy").write_text("pending\n")
        elif setup_kind == "ime_sock":
            (sh_rt / "ime.sock").write_text("")
        elif setup_kind == "start_lock_held":
            held_fd = os.open(vt_rt / "shuush-start.lock", os.O_RDWR | os.O_CREAT, 0o600)
            fcntl.flock(held_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

        called = False
        def fake_restart() -> tuple[bool, str]:
            nonlocal called
            called = True
            return True, ""

        rc, res = im.run_guarded_reclaim(
            budget_mib=800.0, rt_root=rt, proc_root=proc, cfg_path=cfg,
            vox=shuush_wire.Voxtype(str(FAKE)), restart_fn=fake_restart, now_fn=lambda: now,
        )
        assert rc == 0
        assert res["executed"] is False
        assert res["decision"]["action"] == "defer"
        assert res["decision"]["reason"] == "active_take_or_busy"
        assert called is False
    finally:
        if held_fd is not None:
            fcntl.flock(held_fd, fcntl.LOCK_UN)
            os.close(held_fd)


@pytest.mark.parametrize("schema, cfg_text, want_reason", [
    (FORK, 'engine = "parakeet"\n\n[parakeet]\nmodel = "parakeet-tdt-0.6b-v3"\nidle_unload_secs = 0\n', "idle_unload_not_configured"),
    (STOCK, 'engine = "parakeet"\n\n[parakeet]\nmodel = "parakeet-tdt-0.6b-v3"\n', "stock_no_idle_unload"),
    (STOCK, 'engine = "whisper"\n\n[whisper]\nmodel = "large-v3-turbo"\n', "whisper_preloads_at_startup"),
])
def test_reclaim_refuses_blind_restart_when_daemon_would_preload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, schema: Path, cfg_text: str, want_reason: str
) -> None:
    now = 1_800_000_000.0
    env, rt, proc, cfg = make_env(tmp_path, schema=schema, config_text=cfg_text, pid=4242, state="idle", idle_age_secs=500.0, now=now)
    apply_monkey_env(monkeypatch, env)
    make_fake_proc(proc, 4242, pss_mib=1152.0)

    called = False
    def fake_restart() -> tuple[bool, str]:
        nonlocal called
        called = True
        return True, ""

    rc, res = im.run_guarded_reclaim(
        budget_mib=800.0, rt_root=rt, proc_root=proc, cfg_path=cfg,
        vox=shuush_wire.Voxtype(str(FAKE)), restart_fn=fake_restart, now_fn=lambda: now,
    )
    assert rc == 0 and res["executed"] is False
    assert res["decision"]["action"] == "blocked"
    assert res["decision"]["reason"] == want_reason
    assert called is False


def test_reclaim_defers_within_dwell_window_to_protect_hot_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = 1_800_000_000.0
    cfg_text = 'engine = "parakeet"\n\n[parakeet]\nmodel = "parakeet-tdt-0.6b-v3"\nidle_unload_secs = 240\n'
    env, rt, proc, cfg = make_env(tmp_path, schema=FORK, config_text=cfg_text, pid=4242, state="idle", idle_age_secs=250.0, now=now)
    apply_monkey_env(monkeypatch, env)
    make_fake_proc(proc, 4242, pss_mib=1152.0)

    called = False
    def fake_restart() -> tuple[bool, str]:
        nonlocal called
        called = True
        return True, ""

    # 240s idle_unload + 60s grace = 300s required dwell; 250s is still too fresh
    rc, res = im.run_guarded_reclaim(
        budget_mib=800.0, grace_secs=60, rt_root=rt, proc_root=proc, cfg_path=cfg,
        vox=shuush_wire.Voxtype(str(FAKE)), restart_fn=fake_restart, now_fn=lambda: now,
    )
    assert rc == 0 and res["executed"] is False
    assert res["decision"]["action"] == "defer"
    assert res["decision"]["reason"] == "recently_active"
    assert res["decision"]["required_dwell_secs"] == 300
    assert called is False


def test_reclaim_aborts_if_take_starts_during_locked_recheck(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = 1_800_000_000.0
    env, rt, proc, cfg = make_env(tmp_path, schema=FORK, pid=4242, state="idle", idle_age_secs=300.0, now=now)
    apply_monkey_env(monkeypatch, env)
    make_fake_proc(proc, 4242, pss_mib=1152.0)
    vt_rt = rt / "voxtype"

    ticks = {"n": 0}
    def racing_now() -> float:
        ticks["n"] += 1
        if ticks["n"] == 2:
            # Simulate a take starting right between pre-check and locked re-check
            (vt_rt / "state").write_text("recording\n")
        return now

    called = False
    def fake_restart() -> tuple[bool, str]:
        nonlocal called
        called = True
        return True, ""

    rc, res = im.run_guarded_reclaim(
        budget_mib=800.0, rt_root=rt, proc_root=proc, cfg_path=cfg,
        vox=shuush_wire.Voxtype(str(FAKE)), restart_fn=fake_restart, now_fn=racing_now,
    )
    assert rc == 0 and res["executed"] is False
    assert res["decision"]["action"] == "defer"
    assert res["decision"]["reason"] == "active_take_or_busy"
    assert called is False


def test_systemd_idle_reclaim_unit_templates_are_guarded_and_low_priority() -> None:
    svc = (ROOT / "config" / "shuush-idle-reclaim.service").read_text(encoding="utf-8")
    tmr = (ROOT / "config" / "shuush-idle-reclaim.timer").read_text(encoding="utf-8")
    assert "Type=oneshot" in svc
    assert "Nice=10" in svc and "IOSchedulingClass=idle" in svc
    assert "shuush_idle_memory.py reclaim" in svc and "--budget-mib 800" in svc
    assert "Unit=shuush-idle-reclaim.service" in tmr
