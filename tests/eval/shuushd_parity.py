#!/usr/bin/env python3
"""Parity: every synthetic take through the cleanup twice, once as today (each
step a `python3 -I` command) and once with shuushd (PP_DAEMON=1), in two
identical sandboxes. Everything the take produces must be byte-identical:
what is typed, the exit status, every request to the provider, and, for a
live take, the clipboard, the history row, pp_final, pp_result, the
disposition and pp.log (times and numbers masked). docs/shuushd.md.

    shuushd_parity.py [--suites a,b] [--strategies expect,echo,mangle,fail] [--modes worker,live]
                      [--jobs 4] [--standin qwen3:1.7b] [--limit N] [--out rows.jsonl]

The provider is a fake (no network): `expect` answers the case's expected
text, `echo` the heard words, `mangle` a reply the gate must refuse or repair
(a preamble, an inserted "not", a dropped word, a doubled answer), `fail` a
500. `standin` asks a local Ollama model on the CPU (only while voxtype is
idle) and gives side B the answer side A got for the same request, so any
difference in what the cleanup sent shows up. Prints counts and case ids
only: the cases are synthetic, and no take's text is ever printed.
"""
from __future__ import annotations

import argparse
import collections
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(HERE))
import shuush_eval as ev  # noqa: E402

SUITES = ["accuracy-synthetic", "disfluencies", "disfluencies-heldout", "selfcorrect", "selfcorrect-heldout", "clipboard"]
APP = {"chat": "slack", "email": "thunderbird", "code": "code", "agent": "com.t3tools.t3code"}
VOLATILE = re.compile(r"(^|_)(ms|ts|t0|at|time|id)$")


def load(suite: str) -> list[dict]:
    out = []
    for line in (HERE / f"{suite}.jsonl").read_text().splitlines():
        if not line.strip() or line.lstrip().startswith("//"):
            continue
        c = json.loads(line)
        if "profile" in c:  # the disfluency sets
            fix = {"id": c["id"], "mode": c["profile"], "raw": c["raw"], "expect": c.get("expected", ""),
                   "app": {"class": c.get("cls", APP.get(c["profile"], "")), "title": ""},
                   "ctx": {"screen": c.get("screen", "")}}
            fix["mode"] = {"email": "default", "code": "terminal", "agent": "terminal"}.get(fix["mode"], fix["mode"])
        else:
            fix = {"id": c["id"], "mode": c.get("mode", "default"), "raw": c["raw"], "expect": c.get("expect", ""),
                   "app": c.get("app") or {}, "ctx": c.get("ctx") or {}}
        fix["suite"] = suite
        out.append(fix)
    return out


# ── the fake provider ──────────────────────────────────────────────────────

def heard(body: dict) -> str:
    last = body["messages"][-1]["content"]
    m = re.search(r"<(?:dictation|instruction)>(.*?)</(?:dictation|instruction)>", last, re.S)
    return m.group(1) if m else last


def mangle(text: str, key: str) -> str:
    k = int(hashlib.sha256(key.encode()).hexdigest(), 16) % 5
    words = text.split()
    if k == 0:
        return "Sure! Here is the cleaned text: " + text
    if k == 1 and words:
        return " ".join(words[:1] + ["not"] + words[1:])
    if k == 2 and len(words) > 1:
        return " ".join(words[:-1])
    if k == 3:
        return text + " " + text
    return (text[:1].upper() + text[1:]).rstrip(".") + "."


def norm_body(raw: bytes) -> str:
    return re.sub(r"<now>[^<]*</now>", "<now>-</now>", raw.decode("utf-8", "replace"))


class Fake(BaseHTTPRequestHandler):
    record: Path
    cases: dict[str, dict]
    standin_model = ""
    cache: dict[str, str] = {}
    lock = threading.Lock()

    def log_message(self, *_):
        pass

    def do_POST(self):
        # /<side>/<strategy>/<mode>/<suite>/<id>/openai/v1/chat/completions
        parts = self.path.strip("/").split("/")
        side, strategy, mode, suite, cid = parts[:5]
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        with self.lock:
            with open(self.record / f"{side}.{strategy}.{mode}.{suite}.{cid}.req", "ab") as f:
                f.write(norm_body(raw).encode() + b"\n\x1e\n")
        if strategy == "fail":
            self.send_error(500)
            return
        body = json.loads(raw)
        case = self.cases[f"{suite}/{cid}"]
        said = heard(body)
        if strategy == "expect":
            answer = case["expect"] or said
        elif strategy == "echo":
            answer = said
        elif strategy == "mangle":
            answer = mangle(said, f"{suite}/{cid}/{mode}")
        else:
            answer = self.standin(body, side)
        data = json.dumps({"choices": [{"message": {"content": answer}}], "model": "fake"}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def standin(self, body: dict, side: str) -> str:
        key = hashlib.sha256(norm_body(json.dumps(body["messages"], ensure_ascii=False).encode()).encode()).hexdigest()
        with self.lock:
            if key in self.cache:
                return self.cache[key]
        if side == "B":  # side A never sent this request: the difference shows up as a mismatch
            return "STANDIN MISS"
        while not voxtype_idle():
            time.sleep(2)
        req = {"model": self.standin_model, "messages": body["messages"], "stream": False, "think": False,
               "keep_alive": "10m", "options": {"num_gpu": 0, "temperature": 0, "num_predict": 512, "num_ctx": 4096}}
        try:
            r = urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:11434/api/chat", json.dumps(req).encode(),
                                                              {"Content-Type": "application/json"}), timeout=120)
            answer = json.load(r).get("message", {}).get("content", "")
        except OSError:
            answer = ""
        with self.lock:
            self.cache[key] = answer
        return answer


def voxtype_idle() -> bool:
    rt = os.environ.get("PARITY_LIVE_RT") or f"/run/user/{os.getuid()}"
    try:
        return Path(rt, "voxtype/state").read_text().strip() == "idle"
    except OSError:
        return True


# ── one take ───────────────────────────────────────────────────────────────

def mask(v):
    """A history row's nested times (the `timing` block) differ run to run:
    their keys stay, so a missing or extra event still shows, their values go."""
    if isinstance(v, dict):
        return {k: "~" if VOLATILE.search(k) else mask(x) for k, x in sorted(v.items())}
    if isinstance(v, list):
        return [mask(x) for x in v]
    return v


def make_box(root: Path, name: str) -> tuple[Path, dict]:
    box = root / name
    shim = box / "shim"
    shim.mkdir(parents=True)
    for c in ev.SHIMS:
        (shim / c).write_text("#!/bin/sh\nexit 1\n")
        (shim / c).chmod(0o755)
    (shim / "hyprctl").write_text('#!/bin/sh\n[ "$1" = activewindow ] && cat "$HOME/window"\n')
    (shim / "wl-copy").write_text('#!/bin/sh\ncat > "$HOME/copied"\n')
    for c in ("hyprctl", "wl-copy"):
        (shim / c).chmod(0o755)
    conf = box / "config/voxtype"
    conf.mkdir(parents=True)
    shutil.copy(HERE / "vocabulary.txt", conf / "vocabulary.txt")
    shutil.copy(REPO / "tests/fixtures/corrections.tsv", conf / "corrections.tsv")
    (conf / "snippets").write_text("")
    for d in ("rt", "state/voxtype", "cache", "home"):
        (box / d).mkdir(parents=True)
    env = {
        "PATH": f"{shim}:/usr/local/bin:/usr/bin:/bin", "HOME": str(box / "home"), "LC_ALL": "C.UTF-8",
        "XDG_CONFIG_HOME": str(box / "config"), "XDG_RUNTIME_DIR": str(box / "rt"),
        "XDG_STATE_HOME": str(box / "state"), "XDG_CACHE_HOME": str(box / "cache"),
        "SHUUSH_VOXTYPE_BIN": str(REPO / "tests/fixtures/fake-voxtype"), "VOXTYPE_STREAM_OUTPUT": "0",
        "TZ": "UTC",
    }
    return box, env


def write_conf(box: Path, url: str, live: bool) -> None:
    (box / "config/voxtype/postprocess.env").write_text("\n".join([
        'PP_ORDER="groq"', f'PP_GROQ_PROXY="{url}"', 'PP_LOCAL_URL="http://127.0.0.1:9"',
        "PP_APP_CONTEXT=1", "PP_SCREEN_CONTEXT=1", "PP_CLIPBOARD_CONTEXT=1", "PP_PRIVATE_GUARD=1",
        f"PP_KEEP_ON_CLIPBOARD={1 if live else 0}", "PP_WATCH_EDITS=0", "PP_HEDGE_MS=0", ""]))


def settle(sid: int, limit: float = 6.0) -> None:
    """Wait for the take's background work (history, clipboard) to finish."""
    end = time.monotonic() + limit
    while time.monotonic() < end:
        r = subprocess.run(["pgrep", "-s", str(sid)], capture_output=True)
        if r.returncode != 0:
            return
        time.sleep(0.05)
    subprocess.run(["pkill", "-KILL", "-s", str(sid)], capture_output=True)


def run_take(box: Path, env: dict, case: dict, mode: str, url: str) -> dict:
    write_conf(box, url, mode == "live")
    take = ev.stage_case(box, case)
    rt = box / "rt/voxtype"
    for f in ("copied", "window"):
        (box / "home" / f).unlink(missing_ok=True)
    (box / "home/window").write_text((take / "target_window").read_text())
    hist = box / "state/voxtype/history.jsonl"
    hist.unlink(missing_ok=True)
    e = dict(env)
    if mode == "worker":
        e.update(PP_WORKER_CLEANUP="1", PP_TAKE_ID_OVERRIDE="1", PP_TAKE_DIR_OVERRIDE=str(take),
                 PP_META_OUT=str(box / "meta.json"))
        (box / "meta.json").unlink(missing_ok=True)
    else:
        (take / "take_identity").touch()
        (take / "privacy").write_text("known:atspi")
        (rt / "current_capture").write_text("1")
        (rt / "outcome.json").unlink(missing_ok=True)
        e["VOXTYPE_TAKE_ID"] = "1"
    p = subprocess.Popen(["bash", str(REPO / "libexec/voxtype-postprocess.sh"), "default"], stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=e, start_new_session=True)
    out, err = p.communicate(case["raw"].encode(), timeout=60)
    if mode == "live":
        # voxtype's receipt once it has typed the answer (or had nothing to
        # type): the history writer waits for it (voxtype_delivery.await_receipt).
        (rt / "outcome.json").write_text(json.dumps({"take_id": "1", "outcome": "delivered" if out.strip() else "cancelled"}))
    settle(p.pid)
    res = {"rc": p.returncode, "stdout": out.decode("utf-8", "replace")}
    if mode == "worker":
        try:
            meta = json.loads((box / "meta.json").read_text())
        except (OSError, ValueError):
            meta = {}
        res["meta"] = {k: v for k, v in sorted(meta.items()) if not VOLATILE.search(k) and not k.endswith("_ms")}
    else:
        res["clipboard"] = (box / "home/copied").read_text() if (box / "home/copied").exists() else None
        rows = hist.read_text().splitlines() if hist.exists() else []
        row = json.loads(rows[-1]) if rows else {}
        res["history"] = {k: mask(v) for k, v in sorted(row.items()) if not VOLATILE.search(k) and k != "history_id"}
        final = rt / "pp_final"
        res["pp_final"] = final.read_text().split("\n", 1)[-1] if final.exists() else None
        result = rt / "pp_result"
        res["pp_result"] = result.read_text().split(" ", 1)[-1] if result.exists() else None
        disp = take / "disposition"
        res["disposition"] = disp.read_text() if disp.exists() else None
    try:
        log = (rt / "pp.log").read_text().splitlines()
    except OSError:
        log = []
    res["pp_log"] = [re.sub(r"\d+(\.\d+)?", "0", re.sub(r"^\d\d:\d\d:\d\d  ", "", l)) for l in log]
    return res


def start_daemon(env: dict, sock: Path) -> subprocess.Popen:
    d = subprocess.Popen([sys.executable, "-I", str(REPO / "libexec/shuushd.py"), "serve"],
                         env=dict(env, SHUUSHD_SOCK=str(sock)), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    end = time.monotonic() + 10
    while not sock.exists() and time.monotonic() < end:
        time.sleep(0.02)
    return d


def daemon_status(env: dict, sock: Path) -> dict:
    r = subprocess.run([sys.executable, "-I", str(REPO / "libexec/shuushd.py"), "status"],
                       env=dict(env, SHUUSHD_SOCK=str(sock)), capture_output=True, text=True, timeout=10)
    try:
        return json.loads(r.stdout)
    except ValueError:
        return {}


def worker(a) -> int:
    cases = json.loads(Path(a.cases_file).read_text())
    mine = cases[a.worker::a.of]
    root = Path(tempfile.mkdtemp(prefix=f"par{a.worker}."))
    box_a, env_a = make_box(root, "a")
    box_b, env_b = make_box(root, "b")
    sock = root / "d.sock"
    env_b.update(PP_DAEMON="1", SHUUSH_CALL=a.client, SHUUSHD_SOCK=str(sock))
    daemon = start_daemon({k: v for k, v in env_b.items() if not k.startswith(("PP_", "SHUUSH_CALL"))}, sock)
    rows = []
    try:
        for case in mine:
            for mode in a.modes.split(","):
                for strat in a.strategies.split(","):
                    path = f"{strat}/{mode}/{case['suite']}/{case['id']}"
                    ra = run_take(box_a, env_a, case, mode, f"{a.url}/A/{path}")
                    rb = run_take(box_b, env_b, case, mode, f"{a.url}/B/{path}")
                    rec = Path(a.record)
                    for side, r in (("A", ra), ("B", rb)):
                        f = rec / f"{side}.{strat}.{mode}.{case['suite']}.{case['id']}.req"
                        r["requests"] = f.read_text() if f.exists() else ""
                    diffs = [k for k in ra if ra[k] != rb.get(k)]
                    if mode == "live" and ra["stdout"].strip() and not ra["history"]:
                        diffs.append("no_history_on_either_side")
                    rows.append({"suite": case["suite"], "id": case["id"], "mode": mode, "strategy": strat,
                                 "diffs": diffs, "via": (ra.get("meta") or ra.get("history") or {}).get("via", ""),
                                 "requests": ra["requests"].count("\x1e")})
        st = daemon_status(env_b, sock)
    finally:
        daemon.send_signal(signal.SIGTERM)
        daemon.wait(10)
        shutil.rmtree(root, ignore_errors=True)
    Path(a.rows).write_text(json.dumps({"rows": rows, "daemon": {k: st.get(k) for k in ("served", "cold", "misses", "steps")}}))
    return 0


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--suites", default=",".join(SUITES))
    ap.add_argument("--strategies", default="expect,echo,mangle,fail")
    ap.add_argument("--modes", default="worker,live")
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--standin", default="")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--out", default="")
    ap.add_argument("--worker", type=int, default=-1, help=argparse.SUPPRESS)
    ap.add_argument("--of", type=int, default=1, help=argparse.SUPPRESS)
    for x in ("cases-file", "client", "url", "record", "rows"):
        ap.add_argument("--" + x, default="", help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    if a.worker >= 0:
        return worker(a)
    cases = [c for s in a.suites.split(",") for c in load(s)]
    if a.limit:
        cases = cases[:a.limit]
    work = Path(tempfile.mkdtemp(prefix="parity."))
    client = work / "shuush-call"
    rustc = shutil.which("rustc") or str(Path.home() / ".cargo/bin/rustc")
    subprocess.run([rustc, "--edition", "2021", "-C", "opt-level=2", "-o", str(client),
                    str(REPO / "ime/src/bin/shuush-call.rs")], check=True, timeout=120)
    (work / "rec").mkdir()
    (work / "cases.json").write_text(json.dumps(cases))
    Fake.record = work / "rec"
    Fake.cases = {f"{c['suite']}/{c['id']}": c for c in cases}
    Fake.standin_model = a.standin
    strategies = a.strategies + (",standin" if a.standin else "")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_port}"
    t0 = time.monotonic()
    procs = []
    for i in range(a.jobs):
        procs.append(subprocess.Popen([sys.executable, __file__, "--worker", str(i), "--of", str(a.jobs),
                                       "--cases-file", str(work / "cases.json"), "--client", str(client),
                                       "--url", url, "--record", str(work / "rec"), "--rows", str(work / f"rows{i}.json"),
                                       "--modes", a.modes, "--strategies", strategies]))
    rcs = [p.wait() for p in procs]
    srv.shutdown()
    rows, served, cold, misses = [], 0, 0, collections.Counter()
    for i in range(a.jobs):
        f = work / f"rows{i}.json"
        if f.exists():
            data = json.loads(f.read_text())
            rows += data["rows"]
            served += data["daemon"].get("served") or 0
            cold += data["daemon"].get("cold") or 0
            misses.update(data["daemon"].get("misses") or {})
    tally = collections.defaultdict(lambda: [0, 0])
    fields = collections.Counter()
    for r in rows:
        k = (r["suite"], r["mode"], r["strategy"])
        tally[k][0] += not r["diffs"]
        tally[k][1] += 1
        fields.update(r["diffs"])
    for k, (same, n) in sorted(tally.items()):
        print(f"{k[0]:22s} {k[1]:6s} {k[2]:8s} {same}/{n} identical")
    bad = [r for r in rows if r["diffs"]]
    routes = collections.Counter(r["via"] for r in rows)
    print(f"takes compared: {len(rows)}  identical: {len(rows) - len(bad)}  different: {len(bad)}  "
          f"({time.monotonic() - t0:.0f} s, workers rc {rcs})")
    print(f"routes (side A): {dict(routes)}")
    print(f"daemon: {served} steps served, {cold} cold, misses {dict(misses)}")
    if fields:
        print(f"differing fields: {dict(fields)}")
        for r in bad[:20]:
            print(f"  {r['suite']}/{r['id']} {r['mode']} {r['strategy']}: {','.join(r['diffs'])}")
    if a.out:
        Path(a.out).write_text("".join(json.dumps(r) + "\n" for r in rows))
    shutil.rmtree(work, ignore_errors=True)
    return 1 if bad or any(rcs) or not rows else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
