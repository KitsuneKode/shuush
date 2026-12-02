#!/usr/bin/env python3
"""Compare two Groq cleanup models on the fixed synthetic corpus, at most 20 calls."""
from __future__ import annotations

import argparse
from collections import defaultdict
from http.client import HTTPSConnection, HTTPException
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import shutil
import statistics
import threading
import time

import shuush_eval as ev

MODELS = ("qwen/qwen3.8-27b", "openai/gpt-oss-20b")
# Fixed matched set. Cover each kind of error and include two longer takes.
CASE_IDS = (
    "names-01", "jargon-02", "identifiers-03", "lists-01", "corrections-02",
    "quantities-04", "negation-05", "faithfulness-02", "faithfulness-05", "faithfulness-07",
)
MAX_CALLS = 20


def compare(key: str, pause: float) -> dict:
    selected = {c["id"]: c for c in ev.load_cases(ev.default_cases()) if c["src"] == "synthetic"}
    if any(case not in selected for case in CASE_IDS):
        raise ValueError("Synthetic benchmark set is incomplete")
    calls: list[tuple[str, int, float]] = []

    class Relay(BaseHTTPRequestHandler):
        """One direct API request, with no proxy rotation, redirects or retries."""

        def do_POST(self):
            payload = self.rfile.read(int(self.headers["Content-Length"]))
            request_model = json.loads(payload).get("model")
            if request_model not in MODELS or len(calls) >= MAX_CALLS:
                self.send_error(429)
                return
            started = time.perf_counter()
            upstream = HTTPSConnection("api.groq.com", timeout=8)
            status, body = 502, b"{}"
            try:
                upstream.request("POST", "/openai/v1/chat/completions", payload, {
                    "Authorization": "Bearer " + key, "Content-Type": "application/json",
                })
                response = upstream.getresponse()
                status, body = response.status, response.read(1 << 20)
            except (OSError, HTTPException):
                pass
            finally:
                upstream.close()
                calls.append((request_model, status, (time.perf_counter() - started) * 1000))
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            try:
                self.wfile.write(body)
            except OSError:
                pass

        def log_message(self, *_):
            pass

    server = HTTPServer(("127.0.0.1", 0), Relay)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    box = ev.make_sandbox(False, ev.REPO)
    conf = box / "config/voxtype/postprocess.env"
    original = conf.read_text()
    rows = defaultdict(list)
    try:
        for i, case_id in enumerate(CASE_IDS):
            case = selected[case_id]
            ordered = MODELS if i % 2 == 0 else MODELS[::-1]
            for model in ordered:
                conf.write_text(original + f'PP_ORDER=groq\nPP_GROQ_MODEL="{model}"\n'
                                f'PP_GROQ_PROXY="http://127.0.0.1:{server.server_port}"\n'
                                'PP_LOCAL_FALLBACK=0\nPP_GROQ_TIMEOUT_MS=9000\nPP_BUDGET_MS=10000\n')
                attempted = len(calls)
                row = ev.run_case(ev.REPO, box, case)
                row.update(id=case_id, cat=case["cat"], **ev.check(case, row["out"]), **ev.faithfulness(case, row))
                rows[model].append(row)
                if len(calls) > attempted and pause:
                    time.sleep(pause)
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
        shutil.rmtree(box)

    matched = set.intersection(*(set(r["id"] for r in rows[m] if r["via"] == "groq") for m in MODELS))
    report = {"requests": len(calls), "matched_cases": len(matched), "models": {}}
    for model in MODELS:
        complete = [r for r in rows[model] if r["id"] in matched]
        timings = sorted(ms for m, status, ms in calls if m == model and status == 200)
        report["models"][model] = {
            "answered": sum(r["via"] == "groq" for r in rows[model]),
            "request_errors": sum(status != 200 for m, status, _ in calls if m == model),
            "provider_p50_ms": round(statistics.median(timings), 1) if timings else None,
            "provider_p90_ms": round(timings[(9 * len(timings) - 1) // 10], 1) if timings else None,
            "matched_exact": sum(r["exact"] for r in complete),
            "matched_quality": ev.cleanup_summary([r["faithfulness"] for r in complete]),
        }
    return report


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--key-file", type=Path, required=True, help="read a separate file containing only the API key")
    ap.add_argument("--pause", type=float, default=18, help="minimum pause between requests, in seconds")
    args = ap.parse_args()
    if args.key_file.resolve().name == "secrets.env":
        ap.error("Use a separately provided key file")
    key = args.key_file.read_text().strip()
    if not key or any(c.isspace() for c in key):
        ap.error("Expected one API key")
    print(json.dumps(compare(key, max(0, args.pause)), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
