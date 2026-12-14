#!/usr/bin/env python3
"""Self-correction cases through the real voxtype-postprocess.sh, rules only or with S1-mini.

    selfcorrect_bench.py [--root DIR] [--cases F] [--out F]                       rules only
    selfcorrect_bench.py --model M --replay FIXTURE                               S1-mini as recorded
    selfcorrect_bench.py --model M --record FIXTURE --upstream http://127.0.0.1:11434
    ... --env PP_RULES_MAX_WORDS=0                                               every take to the model

The model is reached through a loopback stand-in for Ollama: --replay answers
each /api/generate from a fixture (a prompt not in it gets no answer, which the
cleanup treats as a model that is down); --record passes each call on to a
running Ollama and keeps the answer. Nothing else is called, the owner's
configuration is never read (the sandbox is shuush_eval's), and --record is
refused for anything but a loopback upstream.
"""
from __future__ import annotations

import argparse
import hashlib
import http.client
import http.server
import json
import re
import shutil
import socketserver
import sys
import threading
from pathlib import Path
from urllib.parse import urlsplit

import shuush_eval as ev

CASES = Path(__file__).with_name("selfcorrect-heldout-2026-12-15.jsonl")


def prompt_key(body: dict) -> str:
    text = body.get("prompt") or json.dumps(body.get("messages") or [], sort_keys=True)
    return hashlib.sha256(f"{body.get('model', '')}\n{text}".encode()).hexdigest()


class Stand(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True

    def __init__(self, fixture: dict, upstream: str = ""):
        super().__init__(("127.0.0.1", 0), Handler)
        self.fixture, self.upstream, self.calls, self.misses = fixture, upstream, 0, 0
        self.lock = threading.Lock()


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def _send(self, code: int, data: bytes) -> None:
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._send(200, b'{"models":[]}')

    def do_POST(self):
        srv: Stand = self.server  # type: ignore[assignment]
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if not self.path.startswith("/api/generate") and not self.path.startswith("/api/chat"):
            self._send(200, b"{}")
            return
        try:
            body = json.loads(raw)
        except ValueError:
            self._send(400, b"{}")
            return
        key = prompt_key(body)
        with srv.lock:
            srv.calls += 1
            hit = srv.fixture.get(key)
        if hit is None and srv.upstream:
            u = urlsplit(srv.upstream)
            conn = http.client.HTTPConnection(u.hostname, u.port or 80, timeout=60)
            conn.request("POST", self.path, raw, {"Content-Type": "application/json"})
            resp = conn.getresponse()
            data = resp.read()
            if resp.status == 200:
                answer = json.loads(data)
                hit = {"response": answer.get("response", ""), "message": answer.get("message"),
                       "model": answer.get("model", body.get("model", ""))}
                with srv.lock:
                    srv.fixture[key] = hit
        if hit is None:
            with srv.lock:
                srv.misses += 1
            self._send(503, b'{"error":"not recorded"}')
            return
        out = {"model": hit.get("model", ""), "response": hit.get("response", ""), "done": True}
        if hit.get("message"):
            out["message"] = hit["message"]
        self._send(200, json.dumps(out).encode())


def run(root: Path, cases: list[dict], model: str = "", fixture: dict | None = None, upstream: str = "",
        extra: list[str] | None = None) -> dict:
    stand = None
    box = ev.make_sandbox(False, root)
    try:
        with (box / "config/voxtype/postprocess.env").open("a") as f:
            if model:
                assert re.fullmatch(r"[\w./:-]+", model)
                stand = Stand(fixture if fixture is not None else {}, upstream)
                threading.Thread(target=stand.serve_forever, daemon=True).start()
                port = stand.server_address[1]
                f.write(f'PP_ORDER="local"\nPP_LOCAL_URL="http://127.0.0.1:{port}"\n'
                        f'PP_LOCAL_MODEL="{model}"\nPP_LOCAL_TIMEOUT=18\nPP_BUDGET_MS=19500\n'
                        'PP_INTERACTIVE_BUDGET_MS=19500\nPP_LOCAL_PREWARM=0\nPP_HEDGE_MS=0\n')
            else:
                f.write("PP_LOCAL_FALLBACK=0\n")
            for line in extra or []:
                assert re.fullmatch(r"PP_[A-Z0-9_]+=[\w.:-]*", line), line
                f.write(line + "\n")
        rows = []
        for case in cases:
            r = ev.run_case(root, box, case)
            v = ev.check(case, r["out"])
            rows.append({"id": case["id"], "cat": case["cat"], "raw": case["raw"], "out": r["out"].strip(),
                         "via": r["via"], "pass": v["pass"], "missing": v["missing"], "present": v["present"]})
        res = {"rows": rows, "calls": stand.calls if stand else 0, "misses": stand.misses if stand else 0}
        return res
    finally:
        if stand:
            stand.shutdown()
        shutil.rmtree(box, ignore_errors=True)


def summarize(rows: list[dict]) -> dict:
    out = {}
    for cat in sorted({r["cat"] for r in rows}):
        sub = [r for r in rows if r["cat"] == cat]
        out[cat] = f"{sum(r['pass'] for r in sub)}/{len(sub)}"
    out["all"] = f"{sum(r['pass'] for r in rows)}/{len(rows)}"
    return out


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--root", type=Path, default=ev.REPO)
    p.add_argument("--cases", type=Path, default=CASES)
    p.add_argument("--model", default="")
    p.add_argument("--replay", type=Path)
    p.add_argument("--record", type=Path)
    p.add_argument("--upstream", default="")
    p.add_argument("--out", type=Path)
    p.add_argument("--fails", action="store_true")
    p.add_argument("--env", action="append", default=[], help="PP_NAME=value for the sandbox's postprocess.env")
    a = p.parse_args(argv)
    fixture: dict = {}
    upstream = ""
    if a.model and not (a.replay or a.record):
        p.error("--model needs --replay or --record")
    if a.record:
        if not re.fullmatch(r"http://(127\.0\.0\.1|localhost|\[::1\])(:\d+)?", a.upstream or ""):
            p.error("--record needs a loopback --upstream")
        upstream = a.upstream
        if a.record.is_file():
            fixture = json.loads(a.record.read_text())
    elif a.replay:
        fixture = json.loads(a.replay.read_text())
    cases = ev.load_cases(a.cases)
    res = run(a.root.resolve(), cases, a.model, fixture, upstream, a.env)
    if a.record:
        a.record.write_text(json.dumps(fixture, indent=0, sort_keys=True) + "\n")
    summary = summarize(res["rows"])
    summary.update(model=a.model or "rules", calls=res["calls"], misses=res["misses"])
    if a.out:
        a.out.write_text(json.dumps({"summary": summary, "rows": res["rows"]}, indent=1) + "\n")
    print(json.dumps(summary))
    if a.fails:
        for r in res["rows"]:
            if not r["pass"]:
                print(f"  {r['id']} [{r['via']}] {r['raw']!r}\n    -> {r['out']!r}  missing={r['missing']} present={r['present']}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
