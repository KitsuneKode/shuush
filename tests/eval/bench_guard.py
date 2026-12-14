#!/usr/bin/env python3
"""Run a benchmark at nice 10 and freeze it while voxtype is busy, so the owner's dictation never waits.

    python3 -I tests/eval/bench_guard.py [--gpu-margin-mib 1024 --gpu-need-mib N] -- CMD ...

Every 200 ms it reads $XDG_RUNTIME_DIR/voxtype/state. When the state is not "idle" the whole
process group gets SIGSTOP, and SIGCONT once it is idle again for two seconds. With --gpu-need-mib
it refuses to start unless nvidia-smi shows that much free memory plus the margin, and stops the run
(exit 75) if the owner starts dictating, because a GPU bench must not share the card with a take.
Pauses are written to stderr with timestamps, so latencies measured across one can be dropped.
"""
from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

STATE = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")) / "voxtype" / "state"


def state() -> str:
    try:
        return STATE.read_text().strip() or "idle"
    except FileNotFoundError:
        return "idle"


def gpu_free() -> int:
    out = subprocess.check_output(["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
                                  text=True, timeout=10)
    return int(out.strip().splitlines()[0])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--gpu-need-mib", type=int, default=0)
    ap.add_argument("--gpu-margin-mib", type=int, default=1024)
    ap.add_argument("cmd", nargs=argparse.REMAINDER)
    a = ap.parse_args()
    cmd = a.cmd[1:] if a.cmd and a.cmd[0] == "--" else a.cmd
    gpu = a.gpu_need_mib > 0
    if gpu:
        if state() != "idle":
            print("guard: voxtype is busy; not starting a GPU run", file=sys.stderr)
            return 75
        free = gpu_free()
        if free < a.gpu_need_mib + a.gpu_margin_mib:
            print(f"guard: {free} MiB free < {a.gpu_need_mib} + {a.gpu_margin_mib}; not starting", file=sys.stderr)
            return 75
    p = subprocess.Popen(["nice", "-n", "10", *cmd], start_new_session=True)
    paused_at = 0.0
    idle_since = time.time()
    pauses = 0
    while p.poll() is None:
        s = state()
        now = time.time()
        if s != "idle":
            idle_since = now
            if gpu:
                print(f"guard: voxtype {s} at {time.strftime('%H:%M:%S')}; stopping the GPU run", file=sys.stderr)
                os.killpg(p.pid, signal.SIGTERM)
                p.wait()
                return 75
            if not paused_at:
                os.killpg(p.pid, signal.SIGSTOP)
                paused_at = now
                pauses += 1
                print(f"guard: paused at {time.strftime('%H:%M:%S')} (voxtype {s})", file=sys.stderr, flush=True)
        elif paused_at and now - idle_since > 2:
            os.killpg(p.pid, signal.SIGCONT)
            print(f"guard: resumed after {now - paused_at:.1f} s", file=sys.stderr, flush=True)
            paused_at = 0.0
        time.sleep(0.2)
    print(f"guard: done, {pauses} pause(s)", file=sys.stderr)
    return p.returncode


if __name__ == "__main__":
    raise SystemExit(main())
