#!/usr/bin/env python3
"""Stop-path timing with shuushd off and on (docs/shuushd.md): synthetic takes
through the whole cleanup as voxtype runs it (a live take with its own id),
the two settings interleaved take by take so machine load hits both alike.

    shuushd_bench.py [--takes 60] [--llm-ms 0,450] [--out FILE]

The provider is a fake that answers each case's expected text after
--llm-ms. With 0 the script's wall time is its own overhead (everything but
the model); with 450 (the live p50 of a Groq call) it is stop->done as far
as Shuush decides it: voxtype types as soon as the script exits. Also counts
the processes each take starts (strace, when installed). Prints numbers only.
"""
from __future__ import annotations

import argparse
import json
import random
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(HERE))
import shuushd_parity as sp  # noqa: E402


class Slow(BaseHTTPRequestHandler):
    cases: dict[str, dict] = {}

    def log_message(self, *_):
        pass

    def do_POST(self):
        # /<llm_ms>/<suite>/<id>/openai/v1/chat/completions
        ms, suite, cid = self.path.strip("/").split("/")[:3]
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
        time.sleep(int(ms) / 1000)
        case = self.cases[f"{suite}/{cid}"]
        data = json.dumps({"choices": [{"message": {"content": case["expect"] or sp.heard(body)}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def pct(v: list[float], p: float) -> float:
    s = sorted(v)
    return s[min(len(s) - 1, round(p * (len(s) - 1)))]


def timed(box: Path, env: dict, case: dict, url: str, trace: Path | None) -> tuple[float, int]:
    sp.write_conf(box, url, True)
    take = sp.ev.stage_case(box, case)
    rt = box / "rt/voxtype"
    (box / "home/window").write_text((take / "target_window").read_text())
    (take / "take_identity").touch()
    (take / "privacy").write_text("known:atspi")
    (rt / "current_capture").write_text("1")
    (rt / "outcome.json").unlink(missing_ok=True)
    e = dict(env, VOXTYPE_TAKE_ID="1")
    cmd = ["bash", str(REPO / "libexec/voxtype-postprocess.sh"), "default"]
    if trace:
        cmd = ["strace", "-f", "-qq", "-e", "trace=execve", "-o", str(trace)] + cmd
    t0 = time.perf_counter()
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=e,
                         start_new_session=True)
    out, _ = p.communicate(case["raw"].encode(), timeout=60)
    ms = (time.perf_counter() - t0) * 1000
    # voxtype's receipt once it has typed: the history writer waits for it.
    (rt / "outcome.json").write_text(json.dumps({"take_id": "1", "outcome": "delivered" if out.strip() else "cancelled"}))
    sp.settle(p.pid)
    procs = 0
    if trace and trace.exists():
        procs = sum(1 for line in trace.read_text().splitlines() if "execve(" in line and "= 0" in line)
        trace.unlink()
    return ms, procs


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--takes", type=int, default=60)
    ap.add_argument("--llm-ms", default="0,450")
    ap.add_argument("--trace", type=int, default=5, help="takes per setting counted under strace")
    ap.add_argument("--out", default="")
    a = ap.parse_args(argv)
    cases = [c for s in sp.SUITES for c in sp.load(s)]
    random.Random(7).shuffle(cases)
    # Some at a terminal's shell: those take the cmdfix step too.
    cases = cases[:a.takes]
    for i, c in enumerate(cases):
        if i % 4 == 0:
            c["mode"] = "terminal"
            c["app"] = {"class": "kitty", "title": "zsh"}
    Slow.cases = {f"{c['suite']}/{c['id']}": c for c in cases}
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Slow)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    root = Path(tempfile.mkdtemp(prefix="sdbench."))
    client = root / "shuush-call"
    rustc = shutil.which("rustc") or str(Path.home() / ".cargo/bin/rustc")
    subprocess.run([rustc, "--edition", "2021", "-C", "opt-level=2", "-C", "panic=abort", "-o", str(client),
                    str(REPO / "ime/src/bin/shuush-call.rs")], check=True, timeout=120)
    box_a, env_a = sp.make_box(root, "a")
    box_b, env_b = sp.make_box(root, "b")
    sock = root / "d.sock"
    daemon = sp.start_daemon(env_b, sock)
    env_b.update(PP_DAEMON="1", SHUUSH_CALL=str(client), SHUUSHD_SOCK=str(sock))
    strace = shutil.which("strace")
    results: dict = {}
    try:
        # One untimed take each: first-run caches (bytecode, caps) are not what a take pays.
        for box, env in ((box_a, env_a), (box_b, env_b)):
            timed(box, env, cases[0], f"http://127.0.0.1:{srv.server_port}/0/{cases[0]['suite']}/{cases[0]['id']}", None)
        for llm in [int(x) for x in a.llm_ms.split(",")]:
            off, on, procs_off, procs_on = [], [], [], []
            for i, c in enumerate(cases):
                url = f"http://127.0.0.1:{srv.server_port}/{llm}/{c['suite']}/{c['id']}"
                tr = root / "trace" if strace and i < a.trace and llm == 0 else None
                order = [(box_a, env_a, off, procs_off), (box_b, env_b, on, procs_on)]
                if i % 2:
                    order.reverse()
                for box, env, out, procs in order:
                    ms, n = timed(box, env, c, url, tr)
                    if tr is None:
                        out.append(ms)
                    else:
                        procs.append(n)
            results[llm] = {
                "off": {"p50": round(statistics.median(off)), "p90": round(pct(off, 0.9)), "n": len(off)},
                "on": {"p50": round(statistics.median(on)), "p90": round(pct(on, 0.9)), "n": len(on)},
                "processes_off": procs_off, "processes_on": procs_on,
            }
            print(f"model {llm} ms: off p50 {results[llm]['off']['p50']} p90 {results[llm]['off']['p90']} | "
                  f"on p50 {results[llm]['on']['p50']} p90 {results[llm]['on']['p90']} (ms, {len(off)} takes)"
                  + (f" | processes per take off {procs_off} on {procs_on}" if procs_off else ""))
        st = sp.daemon_status(env_b, sock)
        results["daemon"] = {k: st.get(k) for k in ("served", "cold", "misses", "steps")}
        print("daemon steps (ms in the child):", json.dumps(st.get("steps", {})))
    finally:
        daemon.send_signal(signal.SIGTERM)
        daemon.wait(10)
        srv.shutdown()
        shutil.rmtree(root, ignore_errors=True)
    if a.out:
        Path(a.out).write_text(json.dumps(results, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
