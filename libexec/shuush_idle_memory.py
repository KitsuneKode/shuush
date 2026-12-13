#!/usr/bin/env python3
"""shuush-idle-memory: inspect, tune, and safely reclaim voxtype idle memory.

Targets recognition memory held by the voxtype daemon at rest (PSS + Swap vs a
budget, default 800 MiB) without ever affecting active takes, performing blind
restarts, or degrading the back-to-back dictation hot path.

    shuush_idle_memory.py status [--budget-mib 800] [--idle-secs 120] [--json]
    shuush_idle_memory.py tune   [--idle-secs 120] [--cuda-limit-mb N] [--dry-run] [--force] [--json]
    shuush_idle_memory.py reclaim [--budget-mib 800] [--grace-secs 60] [--cooldown-secs 600] [--dry-run] [--json]

Config changes go strictly through `voxtype config set` and are recorded in
`$XDG_CONFIG_HOME/shuush/wired.json` so `shuush wire --status` and `shuush unwire`
track and reverse them cleanly. Never sets `on_demand_loading = true`, which
would reload the model on every take and degrade the hot path.

Guarded reclaim refuses to restart voxtype unless every safety gate holds:
  1. The daemon PID belongs to a `voxtype*` process and PSS + Swap > budget.
  2. Idle unload is configured (`parakeet.idle_unload_secs > 0`, or on-demand
     loading is already on), so a fresh daemon will NOT immediately preload the
     model back into memory at startup (no blind restarts).
  3. The runtime is strictly idle under `shuush-start.lock`: `state == "idle"`,
     no `start_requested`, no `do_take`, no active meeting or trigger, no
     pending Shuush delivery, and no active `shuush-ime` socket.
  4. Uninterrupted idle dwell >= max(min_dwell_secs, idle_unload_secs + grace),
     so the daemon's native idle unload gets first chance and hot back-to-back
     dictation is never interrupted.
  5. Outside the anti-thrash cooldown window since the last reclaim.
"""
from __future__ import annotations

import argparse
import datetime
import fcntl
import json
import math
import os
import re
import subprocess
import sys
import time
import tomllib
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import shuush_caps  # noqa: E402
import shuush_speed  # noqa: E402
import shuush_wire  # noqa: E402

DEFAULT_BUDGET_MIB = 800.0
DEFAULT_IDLE_SECS = 120
MIN_IDLE_SECS = 30
MAX_IDLE_SECS = 3600
DEFAULT_GRACE_SECS = 60
DEFAULT_MIN_DWELL_SECS = 180
DEFAULT_COOLDOWN_SECS = 600
MIN_CUDA_LIMIT_MB = 512
MAX_CUDA_LIMIT_MB = 65536

ACTIVITY_FILES = (
    "state",
    "recording.json",
    "outcome.json",
    "session_start",
    "output_done",
    "pp_result",
    "current_capture",
    "engine_backend",
    "version",
    "meeting_state",
    "live_text",
)

TRIGGER_FILES = (
    "start_requested",
    "do_down",
    "do_take",
    "meeting_start",
    "meeting_stop",
    "recover",
    "cancel",
)

TAKE_ID_RE = re.compile(r"^[0-9]{1,24}$")


def runtime_root() -> Path:
    return Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")


def voxtype_runtime_dir(rt_root: Path | None = None) -> Path:
    return (rt_root or runtime_root()) / "voxtype"


def shuush_runtime_dir(rt_root: Path | None = None) -> Path:
    return (rt_root or runtime_root()) / "shuush"


def reclaim_state_path(rt_root: Path | None = None) -> Path:
    return shuush_runtime_dir(rt_root) / "idle-reclaim.json"


# ── Process & memory inspection (procfs, injectable for fake fixtures) ────────


@dataclass
class ProcMemory:
    pid: int | None = None
    running: bool = False
    verified_voxtype: bool = False
    exe: str | None = None
    source: str | None = None
    pss_kib: int | None = None
    swap_pss_kib: int | None = None
    swap_kib: int | None = None
    rss_kib: int | None = None
    total_kib: int | None = None
    total_mib: float | None = None
    error: str | None = None


def read_daemon_pid(vt_rt: Path) -> int | None:
    try:
        raw = (vt_rt / "pid").read_text(encoding="utf-8", errors="replace").split()
        if not raw:
            return None
        pid = int(raw[0])
        return pid if pid > 0 else None
    except (OSError, ValueError):
        return None


def verify_voxtype_pid(pid: int, proc_root: Path = Path("/proc")) -> tuple[bool, str | None, bool]:
    """Return (exists, exe_or_comm, is_voxtype) without touching live daemons."""
    pdir = proc_root / str(pid)
    if not pdir.is_dir():
        return False, None, False
    exe_link = pdir / "exe"
    try:
        target = os.readlink(exe_link).removesuffix(" (deleted)")
        base = os.path.basename(target)
        return True, target, base.startswith("voxtype")
    except OSError:
        pass
    try:
        comm = (pdir / "comm").read_text(encoding="utf-8", errors="replace").strip()
        if comm:
            return True, comm, comm.startswith("voxtype")
    except OSError:
        pass
    return True, None, False


def _parse_kib_fields(text: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for line in text.splitlines():
        m = re.match(r"^([A-Za-z0-9_]+):\s*(\d+)\s*kB\b", line)
        if m:
            out[m.group(1)] = int(m.group(2))
    return out


def read_proc_memory(vt_rt: Path, proc_root: Path = Path("/proc")) -> ProcMemory:
    pid = read_daemon_pid(vt_rt)
    if pid is None:
        return ProcMemory(running=False, error="pid_missing")
    exists, exe, is_vt = verify_voxtype_pid(pid, proc_root)
    if not exists:
        return ProcMemory(pid=pid, running=False, error="pid_not_running")
    if not is_vt:
        return ProcMemory(pid=pid, running=False, verified_voxtype=False, exe=exe, error="pid_not_voxtype")

    pdir = proc_root / str(pid)
    smaps = pdir / "smaps_rollup"
    try:
        fields = _parse_kib_fields(smaps.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        fields = {}
    if "Pss" in fields:
        pss = fields["Pss"]
        swap_pss = fields.get("SwapPss")
        swap_raw = fields.get("Swap", 0)
        eff_swap = swap_pss if swap_pss is not None else swap_raw
        total = pss + eff_swap
        return ProcMemory(
            pid=pid,
            running=True,
            verified_voxtype=True,
            exe=exe,
            source="smaps_rollup",
            pss_kib=pss,
            swap_pss_kib=swap_pss,
            swap_kib=swap_raw,
            rss_kib=fields.get("Rss"),
            total_kib=total,
            total_mib=round(total / 1024.0, 1),
        )

    status = pdir / "status"
    try:
        st_fields = _parse_kib_fields(status.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        st_fields = {}
    if "VmRSS" in st_fields:
        rss = st_fields["VmRSS"]
        swap_raw = st_fields.get("VmSwap", 0)
        total = rss + swap_raw
        return ProcMemory(
            pid=pid,
            running=True,
            verified_voxtype=True,
            exe=exe,
            source="status_rss_swap",
            pss_kib=None,
            swap_pss_kib=None,
            swap_kib=swap_raw,
            rss_kib=rss,
            total_kib=total,
            total_mib=round(total / 1024.0, 1),
        )

    return ProcMemory(
        pid=pid,
        running=True,
        verified_voxtype=True,
        exe=exe,
        error="memory_unreadable",
    )


# ── Strict runtime idle & safety gates ────────────────────────────────────────


@dataclass
class IdleSafety:
    safe: bool
    state: str | None
    blockers: list[str] = field(default_factory=list)
    last_activity_ts: float | None = None
    idle_age_secs: float | None = None
    daemon_started_ts: float | None = None
    engine_backend: str | None = None


def _read_small(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None


def _lock_contended(lock_path: Path) -> bool:
    if not lock_path.parent.is_dir():
        return False
    fd = None
    try:
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    except OSError:
        return True
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass


def assess_idle_safety(
    vt_rt: Path,
    sh_rt: Path,
    *,
    now: float | None = None,
    check_lock: bool = True,
) -> IdleSafety:
    ts_now = time.time() if now is None else now
    blockers: list[str] = []

    state = _read_small(vt_rt / "state")
    if state is None:
        blockers.append("state_missing")
    elif state != "idle":
        blockers.append(f"state={state}")

    for trig in TRIGGER_FILES:
        if (vt_rt / trig).exists():
            blockers.append(f"trigger:{trig}")

    meeting_state = _read_small(vt_rt / "meeting_state")
    if meeting_state and meeting_state != "idle":
        blockers.append(f"meeting={meeting_state.split()[0]}")

    cur_take = _read_small(vt_rt / "current_capture")
    if cur_take and TAKE_ID_RE.fullmatch(cur_take):
        take_dir = vt_rt / "takes" / cur_take
        if (take_dir / "shuush_delivery").exists():
            blockers.append("delivery_pending")
        if _read_small(take_dir / "privacy") == "pending":
            blockers.append("privacy_pending")

    if (sh_rt / "ime.sock").exists():
        blockers.append("ime_active")

    if check_lock and _lock_contended(vt_rt / "shuush-start.lock"):
        blockers.append("start_lock_held")

    mtimes: list[float] = []
    for name in ACTIVITY_FILES:
        try:
            mtimes.append((vt_rt / name).stat().st_mtime)
        except OSError:
            pass
    last_ts = max(mtimes) if mtimes else None
    idle_age = max(0.0, ts_now - last_ts) if last_ts is not None else None

    daemon_started: float | None = None
    try:
        daemon_started = (vt_rt / "version").stat().st_mtime
    except OSError:
        pass

    backend: str | None = None
    backend_path = vt_rt / "engine_backend"
    try:
        b_mtime = backend_path.stat().st_mtime
        if daemon_started is None or b_mtime >= daemon_started:
            b_txt = _read_small(backend_path)
            if b_txt:
                backend = b_txt[:40]
    except OSError:
        pass

    return IdleSafety(
        safe=not blockers,
        state=state,
        blockers=blockers,
        last_activity_ts=last_ts,
        idle_age_secs=round(idle_age, 1) if idle_age is not None else None,
        daemon_started_ts=daemon_started,
        engine_backend=backend,
    )


def load_reclaim_state(rt_root: Path | None = None) -> dict:
    try:
        doc = json.loads(reclaim_state_path(rt_root).read_text(encoding="utf-8"))
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def save_reclaim_state(doc: dict, rt_root: Path | None = None) -> None:
    p = reclaim_state_path(rt_root)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f"{p.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, p)


# ── Configuration audit & hot-path-preserving tuning plan ─────────────────────


def _read_toml_dict(cfg_path: Path) -> dict:
    try:
        return tomllib.loads(cfg_path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return {}


def _effective(file_val, schema_meta: dict | None, default):
    if file_val is not None:
        return file_val
    if schema_meta and schema_meta.get("value") is not None:
        return schema_meta["value"]
    return default


def audit_config(
    *,
    schema_keys: dict[str, dict],
    file_values: dict[str, object],
    cfg_path: Path,
    target_idle_secs: int = DEFAULT_IDLE_SECS,
    daemon_started_ts: float | None = None,
) -> dict:
    raw_toml = _read_toml_dict(cfg_path)
    engine = file_values.get("engine") or raw_toml.get("engine") or _effective(None, schema_keys.get("engine"), "whisper")
    engine = str(engine).lower()

    pk_idle_supported = "parakeet.idle_unload_secs" in schema_keys
    pk_idle_file = file_values.get("parakeet.idle_unload_secs")
    pk_idle_eff = int(_effective(pk_idle_file, schema_keys.get("parakeet.idle_unload_secs"), 0))
    pk_on_demand = bool(_effective(file_values.get("parakeet.on_demand_loading"), schema_keys.get("parakeet.on_demand_loading"), False))
    pk_decoder_supported = "parakeet.decoder_on_cpu" in schema_keys
    pk_decoder_cpu = (
        bool(_effective(file_values.get("parakeet.decoder_on_cpu"), schema_keys.get("parakeet.decoder_on_cpu"), True))
        if pk_decoder_supported else None
    )
    pk_cuda_limit_supported = "parakeet.cuda_memory_limit_mb" in schema_keys
    pk_cuda_limit = file_values.get("parakeet.cuda_memory_limit_mb") if pk_cuda_limit_supported else None

    wh_cold_supported = "whisper.cold_model_timeout_secs" in schema_keys
    wh_cold_eff = int(_effective(file_values.get("whisper.cold_model_timeout_secs"), schema_keys.get("whisper.cold_model_timeout_secs"), 300))
    wh_on_demand = bool(_effective(file_values.get("whisper.on_demand_loading"), schema_keys.get("whisper.on_demand_loading"), False))
    wh_max_loaded = int(_effective(file_values.get("whisper.max_loaded_models"), schema_keys.get("whisper.max_loaded_models"), 2))

    engine_on_demand = bool(
        _effective(file_values.get(f"{engine}.on_demand_loading"), schema_keys.get(f"{engine}.on_demand_loading"), False)
    )

    config_newer = False
    if daemon_started_ts is not None:
        try:
            config_newer = cfg_path.stat().st_mtime > daemon_started_ts
        except OSError:
            pass

    local_ka = shuush_speed.local_keep_alive(cfg_path.parent)

    findings: list[dict[str, str]] = []
    if engine == "parakeet":
        if pk_idle_supported:
            if pk_idle_eff == 0:
                findings.append({
                    "id": "idle_unload_disabled",
                    "severity": "high",
                    "message": "parakeet.idle_unload_secs is 0 (model preloads at startup and stays resident indefinitely)",
                    "recommendation": f"set parakeet.idle_unload_secs = {target_idle_secs}",
                })
            elif pk_idle_eff > target_idle_secs:
                findings.append({
                    "id": "idle_unload_high",
                    "severity": "medium",
                    "message": f"parakeet.idle_unload_secs is {pk_idle_eff}s (keeps model resident longer than {target_idle_secs}s)",
                    "recommendation": f"lower parakeet.idle_unload_secs to {target_idle_secs}",
                })
            if pk_on_demand:
                findings.append({
                    "id": "on_demand_degrades_hot_path",
                    "severity": "medium",
                    "message": "parakeet.on_demand_loading is true (unloads after every take, degrading back-to-back latency)",
                    "recommendation": "set parakeet.on_demand_loading = false and rely on parakeet.idle_unload_secs",
                })
        else:
            findings.append({
                "id": "stock_no_idle_unload",
                "severity": "info",
                "message": "this voxtype build has no parakeet.idle_unload_secs; keeping on_demand_loading=false to preserve the hot path",
                "recommendation": "use a voxtype build with parakeet.idle_unload_secs for hot-path-safe idle unload",
            })
        if pk_decoder_supported and pk_decoder_cpu is False:
            findings.append({
                "id": "decoder_on_gpu",
                "severity": "medium",
                "message": "parakeet.decoder_on_cpu is false (keeps a second CUDA ORT session/arena)",
                "recommendation": "set parakeet.decoder_on_cpu = true",
            })
    elif engine == "whisper":
        if wh_cold_supported and (wh_cold_eff == 0 or wh_cold_eff > target_idle_secs):
            findings.append({
                "id": "whisper_cold_timeout_high",
                "severity": "medium",
                "message": f"whisper.cold_model_timeout_secs is {wh_cold_eff}s",
                "recommendation": f"set whisper.cold_model_timeout_secs = {target_idle_secs}",
            })
        if wh_on_demand:
            findings.append({
                "id": "whisper_on_demand_hot_path",
                "severity": "info",
                "message": "whisper.on_demand_loading is true (reloads primary model on every take)",
                "recommendation": "leave false unless idle RAM matters more than take start latency",
            })

    return {
        "engine": engine,
        "config_path": str(cfg_path),
        "config_exists": cfg_path.is_file(),
        "config_newer_than_daemon": config_newer,
        "local_keep_alive": local_ka,
        "parakeet": {
            "idle_unload_supported": pk_idle_supported,
            "idle_unload_secs": pk_idle_eff,
            "idle_unload_file_value": pk_idle_file,
            "on_demand_loading": pk_on_demand,
            "decoder_on_cpu_supported": pk_decoder_supported,
            "decoder_on_cpu": pk_decoder_cpu,
            "cuda_memory_limit_supported": pk_cuda_limit_supported,
            "cuda_memory_limit_mb": pk_cuda_limit,
        },
        "whisper": {
            "cold_model_timeout_supported": wh_cold_supported,
            "cold_model_timeout_secs": wh_cold_eff,
            "max_loaded_models": wh_max_loaded,
            "on_demand_loading": wh_on_demand,
        },
        "engine_on_demand_loading": engine_on_demand,
        "findings": findings,
    }


def validate_idle_secs(value: int) -> int:
    if value < MIN_IDLE_SECS or value > MAX_IDLE_SECS:
        raise ValueError(
            f"idle_secs must be between {MIN_IDLE_SECS} and {MAX_IDLE_SECS} "
            f"(got {value}; shorter values thrash the hot path)"
        )
    return value


def validate_cuda_limit_mb(value: int | None) -> int | None:
    if value is None:
        return None
    if value < MIN_CUDA_LIMIT_MB or value > MAX_CUDA_LIMIT_MB:
        raise ValueError(f"cuda_memory_limit_mb must be between {MIN_CUDA_LIMIT_MB} and {MAX_CUDA_LIMIT_MB} (got {value})")
    return value


def plan_idle_keys(
    *,
    schema_keys: dict[str, dict],
    file_values: dict[str, object],
    cfg_path: Path,
    idle_secs: int = DEFAULT_IDLE_SECS,
    cuda_limit_mb: int | None = None,
    force: bool = False,
) -> list[dict]:
    """Build hot-path-safe config items for `voxtype config set`.

    Never proposes `on_demand_loading = true`. Only proposes keys the active
    binary's schema actually compiles in. Respects tighter positive user values
    unless `force=True`.
    """
    idle_secs = validate_idle_secs(idle_secs)
    cuda_limit_mb = validate_cuda_limit_mb(cuda_limit_mb)
    audit = audit_config(
        schema_keys=schema_keys,
        file_values=file_values,
        cfg_path=cfg_path,
        target_idle_secs=idle_secs,
    )
    engine = audit["engine"]
    items: list[dict] = []

    if engine == "parakeet":
        if "parakeet.idle_unload_secs" in schema_keys:
            cur = file_values.get("parakeet.idle_unload_secs")
            # Keep an already-tighter positive user setting unless forced.
            if not force and isinstance(cur, int) and 0 < cur <= idle_secs:
                items.append({
                    "key": "parakeet.idle_unload_secs",
                    "value": cur,
                    "keep_tighter": True,
                    "note": f"already tighter ({cur}s <= {idle_secs}s)",
                })
            else:
                items.append({"key": "parakeet.idle_unload_secs", "value": idle_secs})
        if force and "parakeet.decoder_on_cpu" in schema_keys and audit["parakeet"]["decoder_on_cpu"] is False:
            items.append({"key": "parakeet.decoder_on_cpu", "value": True})
        if cuda_limit_mb is not None and "parakeet.cuda_memory_limit_mb" in schema_keys:
            items.append({"key": "parakeet.cuda_memory_limit_mb", "value": cuda_limit_mb})
    elif engine == "whisper":
        if "whisper.cold_model_timeout_secs" in schema_keys:
            cur = file_values.get("whisper.cold_model_timeout_secs")
            if not force and isinstance(cur, int) and 0 < cur <= idle_secs:
                items.append({
                    "key": "whisper.cold_model_timeout_secs",
                    "value": cur,
                    "keep_tighter": True,
                    "note": f"already tighter ({cur}s <= {idle_secs}s)",
                })
            else:
                items.append({"key": "whisper.cold_model_timeout_secs", "value": idle_secs})
    return items


# ── Guarded reclaim decision (pure, deterministic) ────────────────────────────


def decide_reclaim(
    *,
    proc: ProcMemory,
    safety: IdleSafety,
    cfg_audit: dict,
    budget_mib: float = DEFAULT_BUDGET_MIB,
    grace_secs: int = DEFAULT_GRACE_SECS,
    min_dwell_secs: int = DEFAULT_MIN_DWELL_SECS,
    cooldown_secs: int = DEFAULT_COOLDOWN_SECS,
    last_reclaim_ts: float | None = None,
    now: float | None = None,
) -> dict:
    ts_now = time.time() if now is None else now
    engine = cfg_audit["engine"]
    if not math.isfinite(budget_mib) or budget_mib <= 0:
        raise ValueError("Memory budget must be positive and finite")
    if grace_secs < 0 or min_dwell_secs <= 0 or cooldown_secs <= 0:
        raise ValueError("Grace cannot be negative; dwell and cooldown must be positive")
    pk = cfg_audit["parakeet"]
    eff_idle = pk["idle_unload_secs"] if engine == "parakeet" else 0
    required_dwell = max(min_dwell_secs, (eff_idle + grace_secs) if eff_idle > 0 else min_dwell_secs)
    cooldown_rem = 0.0
    if last_reclaim_ts is not None:
        cooldown_rem = max(0.0, cooldown_secs - (ts_now - last_reclaim_ts))

    base = {
        "eligible": False,
        "budget_mib": budget_mib,
        "total_mib": proc.total_mib,
        "over_budget": bool(proc.total_mib is not None and proc.total_mib > budget_mib),
        "required_dwell_secs": required_dwell,
        "idle_age_secs": safety.idle_age_secs,
        "cooldown_remaining_secs": round(cooldown_rem, 1),
        "retained_after_unload": False,
    }

    if not proc.running:
        return {**base, "action": "noop", "reason": proc.error or "daemon_not_running", "reasons": [proc.error or "daemon_not_running"]}
    if not proc.verified_voxtype:
        return {**base, "action": "blocked", "reason": "pid_not_voxtype", "reasons": ["pid_not_voxtype"]}
    if proc.total_mib is None or proc.pss_kib is None:
        return {**base, "action": "blocked", "reason": "memory_unreadable", "reasons": ["memory_unreadable"]}
    if proc.total_mib <= budget_mib:
        return {**base, "action": "noop", "reason": "within_budget", "reasons": ["within_budget"]}

    if not safety.safe:
        return {
            **base,
            "action": "defer",
            "reason": "active_take_or_busy",
            "reasons": list(safety.blockers),
        }

    # No blind restarts: only allow recycle when a fresh daemon will start
    # unloaded rather than immediately preloading the model back into memory.
    restarts_unloaded = False
    config_block_reason = "engine_preloads_at_startup"
    if engine == "parakeet":
        if pk["idle_unload_supported"]:
            if pk["idle_unload_secs"] > 0 or pk["on_demand_loading"]:
                restarts_unloaded = True
            else:
                config_block_reason = "idle_unload_not_configured"
        elif pk["on_demand_loading"]:
            restarts_unloaded = True
        else:
            config_block_reason = "stock_no_idle_unload"
    elif cfg_audit["engine_on_demand_loading"]:
        restarts_unloaded = True
    elif engine == "whisper":
        config_block_reason = "whisper_preloads_at_startup"

    if not restarts_unloaded:
        return {
            **base,
            "action": "blocked",
            "reason": config_block_reason,
            "reasons": [config_block_reason],
        }

    if safety.idle_age_secs is None:
        return {**base, "action": "defer", "reason": "idle_age_unknown", "reasons": ["idle_age_unknown"]}
    if safety.idle_age_secs < required_dwell:
        return {
            **base,
            "action": "defer",
            "reason": "recently_active",
            "reasons": [f"idle_age={safety.idle_age_secs:.0f}s < required_dwell={required_dwell}s"],
        }

    # Past the native idle_unload_secs window + grace while still over budget:
    # the daemon retained freed heap/driver memory (e.g. glibc trim ordering or
    # process-lifetime CUDA/ORT driver arenas).
    base["retained_after_unload"] = True

    if cooldown_rem > 0:
        return {
            **base,
            "action": "defer",
            "reason": "cooldown_active",
            "reasons": [f"cooldown_remaining={cooldown_rem:.0f}s"],
        }

    return {
        **base,
        "eligible": True,
        "action": "reclaim",
        "reason": "idle_over_budget_past_unload_window",
        "reasons": [
            f"total_mib={proc.total_mib:.1f} > budget_mib={budget_mib:.1f}",
            f"idle_age={safety.idle_age_secs:.0f}s >= required_dwell={required_dwell}s",
        ],
    }


# ── Commands ──────────────────────────────────────────────────────────────────


def _load_schema_safe(vox: shuush_wire.Voxtype | None) -> tuple[dict[str, dict], dict[str, object], str | None]:
    if vox is None:
        return {}, {}, "voxtype not found"
    try:
        keys, fvals = vox.schema()
        return keys, fvals, None
    except (RuntimeError, ValueError, KeyError, OSError, subprocess.SubprocessError) as e:
        return {}, {}, str(e)


def _find_voxtype_optional() -> tuple[shuush_wire.Voxtype | None, str | None]:
    try:
        return shuush_wire.find_voxtype(), None
    except RuntimeError as e:
        return None, str(e)


def collect_status(
    *,
    budget_mib: float = DEFAULT_BUDGET_MIB,
    target_idle_secs: int = DEFAULT_IDLE_SECS,
    grace_secs: int = DEFAULT_GRACE_SECS,
    min_dwell_secs: int = DEFAULT_MIN_DWELL_SECS,
    cooldown_secs: int = DEFAULT_COOLDOWN_SECS,
    rt_root: Path | None = None,
    proc_root: Path = Path("/proc"),
    cfg_path: Path | None = None,
    vox: shuush_wire.Voxtype | None = None,
    now: float | None = None,
    check_lock: bool = True,
) -> dict:
    ts_now = time.time() if now is None else now
    vt_rt = voxtype_runtime_dir(rt_root)
    sh_rt = shuush_runtime_dir(rt_root)
    cfg = cfg_path or (shuush_wire.conf_dir() / "config.toml")

    proc = read_proc_memory(vt_rt, proc_root=proc_root)
    safety = assess_idle_safety(vt_rt, sh_rt, now=ts_now, check_lock=check_lock)
    err = None
    if vox is None:
        vox, err = _find_voxtype_optional()
    schema_keys, file_values, schema_err = _load_schema_safe(vox)
    cfg_audit = audit_config(
        schema_keys=schema_keys,
        file_values=file_values,
        cfg_path=cfg,
        target_idle_secs=target_idle_secs,
        daemon_started_ts=safety.daemon_started_ts,
    )
    prev = load_reclaim_state(rt_root)
    last_ts = prev.get("last_reclaim_ts") if isinstance(prev.get("last_reclaim_ts"), (int, float)) else None
    decision = decide_reclaim(
        proc=proc,
        safety=safety,
        cfg_audit=cfg_audit,
        budget_mib=budget_mib,
        grace_secs=grace_secs,
        min_dwell_secs=min_dwell_secs,
        cooldown_secs=cooldown_secs,
        last_reclaim_ts=last_ts,
        now=ts_now,
    )
    if decision["retained_after_unload"]:
        cfg_audit["findings"].append({
            "id": "retained_after_unload",
            "severity": "high",
            "message": (
                f"voxtype still holds {proc.total_mib:.1f} MiB PSS+swap after {safety.idle_age_secs:.0f}s idle "
                f"(budget {budget_mib:.0f} MiB; idle_unload_secs={cfg_audit['parakeet']['idle_unload_secs']}s)"
            ),
            "recommendation": "check the active daemon's unload settings and preview with shuush idle-memory reclaim --dry-run",
        })
    return {
        "binary": vox.binary if vox else None,
        "binary_error": err or schema_err,
        "process": asdict(proc),
        "safety": asdict(safety),
        "config": cfg_audit,
        "decision": decision,
    }


def run_guarded_reclaim(
    *,
    budget_mib: float = DEFAULT_BUDGET_MIB,
    target_idle_secs: int = DEFAULT_IDLE_SECS,
    grace_secs: int = DEFAULT_GRACE_SECS,
    min_dwell_secs: int = DEFAULT_MIN_DWELL_SECS,
    cooldown_secs: int = DEFAULT_COOLDOWN_SECS,
    dry_run: bool = False,
    rt_root: Path | None = None,
    proc_root: Path = Path("/proc"),
    cfg_path: Path | None = None,
    vox: shuush_wire.Voxtype | None = None,
    restart_fn: Callable[[], tuple[bool, str]] | None = None,
    now_fn: Callable[[], float] = time.time,
) -> tuple[int, dict]:
    """Check gates, lock `shuush-start.lock`, re-verify under lock, then recycle."""
    vt_rt = voxtype_runtime_dir(rt_root)
    pre = collect_status(
        budget_mib=budget_mib,
        target_idle_secs=target_idle_secs,
        grace_secs=grace_secs,
        min_dwell_secs=min_dwell_secs,
        cooldown_secs=cooldown_secs,
        rt_root=rt_root,
        proc_root=proc_root,
        cfg_path=cfg_path,
        vox=vox,
        now=now_fn(),
        check_lock=True,
    )
    if not pre["decision"]["eligible"]:
        return 0, {**pre, "executed": False, "dry_run": dry_run}

    lock_path = vt_rt / "shuush-start.lock"
    if not vt_rt.is_dir():
        pre["decision"].update({"eligible": False, "action": "defer", "reason": "runtime_dir_missing"})
        return 0, {**pre, "executed": False, "dry_run": dry_run}

    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            pre["decision"].update({
                "eligible": False,
                "action": "defer",
                "reason": "active_take_or_busy",
                "reasons": ["start_lock_held"],
            })
            return 0, {**pre, "executed": False, "dry_run": dry_run}

        # Re-verify every gate under the exclusive start lock so a take that
        # raced between pre-check and flock can never be interrupted.
        ts_now = now_fn()
        locked = collect_status(
            budget_mib=budget_mib,
            target_idle_secs=target_idle_secs,
            grace_secs=grace_secs,
            min_dwell_secs=min_dwell_secs,
            cooldown_secs=cooldown_secs,
            rt_root=rt_root,
            proc_root=proc_root,
            cfg_path=cfg_path,
            vox=vox,
            now=ts_now,
            check_lock=False,
        )
        if not locked["decision"]["eligible"] or locked["process"]["pid"] != pre["process"]["pid"]:
            if locked["decision"]["eligible"]:
                locked["decision"].update({
                    "eligible": False,
                    "action": "defer",
                    "reason": "pid_changed_during_check",
                    "reasons": ["pid_changed_during_check"],
                })
            return 0, {**locked, "executed": False, "dry_run": dry_run}

        if dry_run:
            return 0, {**locked, "executed": False, "dry_run": True}

        if restart_fn is None:
            cmd = ["systemctl", "--user", "try-restart", "voxtype.service"]
            def _exec() -> tuple[bool, str]:
                try:
                    r = subprocess.run(cmd, capture_output=True, text=True, timeout=15, stdin=subprocess.DEVNULL)
                except (OSError, subprocess.SubprocessError) as e:
                    return False, str(e)
                if r.returncode == 0:
                    return True, ""
                msg = (r.stderr.strip() or r.stdout.strip()).splitlines()
                return False, msg[0] if msg else f"exit {r.returncode}"
            ok, err = _exec()
        else:
            ok, err = restart_fn()

        save_reclaim_state(
            {
                "last_reclaim_ts": ts_now,
                "last_reclaim_at": datetime.datetime.fromtimestamp(ts_now).astimezone().isoformat(timespec="seconds"),
                "before_pid": locked["process"]["pid"],
                "before_mib": locked["process"]["total_mib"],
                "budget_mib": budget_mib,
                "ok": ok,
                "error": err or None,
            },
            rt_root=rt_root,
        )
        if not ok:
            locked["decision"].update({"action": "failed", "reason": err or "restart_failed"})
            return 1, {**locked, "executed": False, "dry_run": False, "error": err}
        locked["decision"].update({"action": "reclaimed", "reason": "guarded_idle_recycle"})
        return 0, {**locked, "executed": True, "dry_run": False}
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            os.close(fd)
        except OSError:
            pass


def run_tune(
    *,
    idle_secs: int = DEFAULT_IDLE_SECS,
    cuda_limit_mb: int | None = None,
    dry_run: bool = False,
    force: bool = False,
    vox: shuush_wire.Voxtype | None = None,
    cfg_path: Path | None = None,
) -> tuple[int, dict]:
    idle_secs = validate_idle_secs(idle_secs)
    cuda_limit_mb = validate_cuda_limit_mb(cuda_limit_mb)
    cfg = cfg_path or (shuush_wire.conf_dir() / "config.toml")
    if not cfg.exists():
        return 1, {"error": f"No {cfg} found: run 'voxtype setup' first."}

    if vox is None:
        try:
            vox = shuush_wire.find_voxtype()
        except RuntimeError as e:
            return 1, {"error": str(e)}

    try:
        schema_keys, file_values = vox.schema()
    except (RuntimeError, ValueError, KeyError, OSError, subprocess.SubprocessError) as e:
        return 1, {"error": str(e)}

    audit = audit_config(
        schema_keys=schema_keys,
        file_values=file_values,
        cfg_path=cfg,
        target_idle_secs=idle_secs,
    )
    items = plan_idle_keys(
        schema_keys=schema_keys,
        file_values=file_values,
        cfg_path=cfg,
        idle_secs=idle_secs,
        cuda_limit_mb=cuda_limit_mb,
        force=force,
    )
    man = shuush_wire.load_manifest()
    rows: list[dict] = []
    for it in items:
        key = it["key"]
        cur = file_values.get(key)
        entry = man["keys"].get(key)
        if it.get("keep_tighter"):
            rows.append({**it, "action": "ok", "why": it["note"], "now": cur})
            continue
        action, why = shuush_wire.decide(it, cur, entry, force)
        rows.append({**it, "action": action, "why": why, "now": cur})

    if not items and audit["engine"] == "parakeet" and not audit["parakeet"]["idle_unload_supported"]:
        rows.append({
            "key": "parakeet.idle_unload_secs",
            "value": idle_secs,
            "action": "skip",
            "why": "this voxtype does not support parakeet.idle_unload_secs (not enabling on_demand_loading to protect the hot path)",
            "now": None,
        })

    if dry_run:
        return 0, {
            "dry_run": True,
            "binary": vox.binary,
            "engine": audit["engine"],
            "manifest": str(shuush_wire.manifest_path()),
            "keys": rows,
            "findings": audit["findings"],
        }

    todo = [r for r in rows if r["action"] in ("set", "unset")]
    bak = shuush_wire.backup() if todo else None
    if bak and not man["keys"]:
        man["backup"] = str(bak)
    failed = 0
    for r in rows:
        if r["action"] not in ("set", "unset"):
            if r["action"] == "ok" and not r.get("keep_tighter") and r["key"] in man["keys"]:
                man["keys"][r["key"]]["new"] = r["value"]
            continue
        entry = man["keys"].get(r["key"])
        old = entry["old"] if entry else r["now"]
        err = vox.unset(r["key"]) if r["action"] == "unset" else vox.set(r["key"], r["value"])
        if err:
            r["action"], r["why"] = "failed", err
            failed += 1
            continue
        man["keys"][r["key"]] = {"old": old, "new": r["value"], "via": "voxtype"}

    if any(r["action"] in ("set", "unset") for r in rows):
        man.update({
            "version": shuush_wire.MANIFEST_VERSION,
            "binary": vox.binary,
            "wired_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        })
        shuush_wire.save_manifest(man)

    return (1 if failed else 0), {
        "dry_run": False,
        "binary": vox.binary,
        "engine": audit["engine"],
        "backup": str(bak) if bak else None,
        "changed": sum(1 for r in rows if r["action"] in ("set", "unset")),
        "keys": rows,
        "findings": audit["findings"],
    }


def _print_status(doc: dict) -> None:
    p = doc["process"]
    s = doc["safety"]
    c = doc["config"]
    d = doc["decision"]
    if p["running"]:
        mem = f"{p['total_mib']:.1f} MiB" if p["total_mib"] is not None else "unknown"
        print(f"voxtype pid={p['pid']} engine={c['engine']} memory={mem} (budget {d['budget_mib']:.0f} MiB, source={p['source'] or 'none'})")
    else:
        print(f"voxtype not running ({p['error'] or 'no pid'}); engine={c['engine']}")
    idle_s = f"{s['idle_age_secs']:.0f}s" if s["idle_age_secs"] is not None else "unknown"
    blk = ", ".join(s["blockers"]) if s["blockers"] else "none"
    print(f"  state={s['state'] or 'missing'} idle_age={idle_s} blockers={blk}")
    if c["engine"] == "parakeet":
        pk = c["parakeet"]
        print(
            f"  parakeet.idle_unload_secs={pk['idle_unload_secs']} "
            f"(supported={pk['idle_unload_supported']}) on_demand_loading={pk['on_demand_loading']} "
            f"local_keep_alive={c['local_keep_alive']}"
        )
    elif c["engine"] == "whisper":
        wh = c["whisper"]
        print(
            f"  whisper.cold_model_timeout_secs={wh['cold_model_timeout_secs']} "
            f"max_loaded_models={wh['max_loaded_models']} on_demand_loading={wh['on_demand_loading']}"
        )
    print(f"  decision={d['action']} ({d['reason']})")
    for f in c["findings"]:
        print(f"  [{f['severity']}] {f['message']} -> {f['recommendation']}")


def _print_tune(doc: dict) -> None:
    if "error" in doc:
        print(f"shuush-idle-memory tune: {doc['error']}", file=sys.stderr)
        return
    if doc["dry_run"]:
        print(f"shuush-idle-memory tune --dry-run: nothing is written ({doc['binary']}, engine={doc['engine']})")
    for r in doc["keys"]:
        if r["action"] == "set":
            print(f"  set   {r['key']} = {json.dumps(r['value'])}   (now: {shuush_wire.show(r['now'])}; voxtype config set {r['key']} {shuush_wire.fmt(r['value'])})")
        else:
            print(f"  {r['action']:<5} {r['key']}   ({r['why']})")
    if not doc["dry_run"] and doc.get("changed"):
        print("Restart voxtype when idle for the new idle unload window to apply.")


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="shuush-idle-memory", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="action", required=True)

    p_st = sub.add_parser("status", help="audit voxtype idle memory, config, and reclaim eligibility")
    p_st.add_argument("--budget-mib", type=float, default=DEFAULT_BUDGET_MIB)
    p_st.add_argument("--idle-secs", type=int, default=DEFAULT_IDLE_SECS)
    p_st.add_argument("--grace-secs", type=int, default=DEFAULT_GRACE_SECS)
    p_st.add_argument("--min-dwell-secs", type=int, default=DEFAULT_MIN_DWELL_SECS)
    p_st.add_argument("--cooldown-secs", type=int, default=DEFAULT_COOLDOWN_SECS)
    p_st.add_argument("--json", action="store_true")

    p_tu = sub.add_parser("tune", help="configure hot-path-safe idle unload via voxtype config set")
    p_tu.add_argument("--idle-secs", type=int, default=DEFAULT_IDLE_SECS)
    p_tu.add_argument("--cuda-limit-mb", type=int, default=None)
    p_tu.add_argument("--dry-run", action="store_true")
    p_tu.add_argument("--force", action="store_true")
    p_tu.add_argument("--json", action="store_true")

    p_rc = sub.add_parser("reclaim", help="guarded idle recycle when PSS+swap exceeds budget past unload window")
    p_rc.add_argument("--budget-mib", type=float, default=DEFAULT_BUDGET_MIB)
    p_rc.add_argument("--idle-secs", type=int, default=DEFAULT_IDLE_SECS)
    p_rc.add_argument("--grace-secs", type=int, default=DEFAULT_GRACE_SECS)
    p_rc.add_argument("--min-dwell-secs", type=int, default=DEFAULT_MIN_DWELL_SECS)
    p_rc.add_argument("--cooldown-secs", type=int, default=DEFAULT_COOLDOWN_SECS)
    p_rc.add_argument("--dry-run", action="store_true")
    p_rc.add_argument("--json", action="store_true")

    a = ap.parse_args(argv)
    try:
        if a.action == "status":
            validate_idle_secs(a.idle_secs)
            doc = collect_status(
                budget_mib=a.budget_mib,
                target_idle_secs=a.idle_secs,
                grace_secs=a.grace_secs,
                min_dwell_secs=a.min_dwell_secs,
                cooldown_secs=a.cooldown_secs,
            )
            if a.json:
                print(json.dumps(doc, indent=2))
            else:
                _print_status(doc)
            return 0
        if a.action == "tune":
            rc, doc = run_tune(
                idle_secs=a.idle_secs,
                cuda_limit_mb=a.cuda_limit_mb,
                dry_run=a.dry_run,
                force=a.force,
            )
            if a.json:
                print(json.dumps(doc, indent=2))
            else:
                _print_tune(doc)
            return rc
        if a.action == "reclaim":
            validate_idle_secs(a.idle_secs)
            rc, doc = run_guarded_reclaim(
                budget_mib=a.budget_mib,
                target_idle_secs=a.idle_secs,
                grace_secs=a.grace_secs,
                min_dwell_secs=a.min_dwell_secs,
                cooldown_secs=a.cooldown_secs,
                dry_run=a.dry_run,
            )
            if a.json:
                print(json.dumps(doc, indent=2))
            else:
                _print_status(doc)
            return rc
    except ValueError as e:
        print(f"shuush-idle-memory: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
