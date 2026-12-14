#!/usr/bin/env python3
"""Cleanup benchmark on llama.cpp's llama-server, CPU or Vulkan, through shuush's real formatter and gate.

Runs the same cases and scoring as local_bench.py, but talks to a private llama-server
started per candidate, so models that Ollama does not carry (Stream-1 Mini, Granite 4.0,
Qwen3.5) are compared with S1-mini under one runtime. Synthetic cases only; no history,
no cloud provider, no shared Ollama.

    python3 -I tests/eval/llama_bench.py --server DIR/llama-server --out OUT.json \
        --cand s1=PATH.gguf --cand stream1=PATH.gguf --cand chat:granite=PATH.gguf \
        [--gpu-server DIR/llama-server --device gpu] [--threads 6] [--suites accuracy,hard,long]
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import local_bench as lb  # noqa: E402

SUITES = {
    "accuracy": "accuracy-synthetic.jsonl",
    "hard": "cleanup-hard.jsonl",
    "long": "cleanup-long.jsonl",
    "selfcorrect": "selfcorrect.jsonl",
    "selfcorrect-cues": "selfcorrect-cues.jsonl",
    "selfcorrect-heldout": "selfcorrect-heldout.jsonl",
}
WER_SUITES = {"accuracy", "hard", "long"}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def proc_stat(pid: int) -> tuple[float, int, int]:
    """CPU seconds (utime+stime), VmRSS KiB, VmHWM KiB."""
    with open(f"/proc/{pid}/stat") as f:
        parts = f.read().rsplit(")", 1)[1].split()
    tick = os.sysconf("SC_CLK_TCK")
    cpu = (int(parts[11]) + int(parts[12])) / tick
    rss = hwm = 0
    with open(f"/proc/{pid}/status") as f:
        for line in f:
            if line.startswith("VmRSS:"):
                rss = int(line.split()[1])
            elif line.startswith("VmHWM:"):
                hwm = int(line.split()[1])
    return cpu, rss, hwm


def gpu_used_mib() -> int:
    try:
        out = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"], text=True, timeout=10)
        return int(out.strip().splitlines()[0])
    except Exception:
        return -1


class Server:
    def __init__(self, binary: str, model: str, device: str, threads: int, ctx: int,
                 extra: list[str], log: Path) -> None:
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        args = [binary, "-m", model, "--host", "127.0.0.1", "--port", str(self.port),
                "-c", str(ctx), "-b", "256", "-t", str(threads), "-np", "1",
                "-ngl", "0" if device == "cpu" else "99", "--jinja", *extra]
        self.gpu_before = gpu_used_mib() if device == "gpu" else -1
        self.t0 = time.perf_counter()
        self.log = log.open("w")
        env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG", "XDG_RUNTIME_DIR")}
        env["LD_LIBRARY_PATH"] = str(Path(binary).parent)
        self.p = subprocess.Popen(["nice", "-n", "10", *args], stdout=self.log, stderr=subprocess.STDOUT,
                                  env=env, start_new_session=True)
        self.load_ms = self._wait_ready()
        self.cpu_after_load, _, _ = proc_stat(self._pid())

    def _pid(self) -> int:
        return self.p.pid

    def _wait_ready(self) -> float:
        deadline = time.time() + 180
        while time.time() < deadline:
            if self.p.poll() is not None:
                raise RuntimeError(f"llama-server exited {self.p.returncode}")
            try:
                with urllib.request.urlopen(self.url + "/health", timeout=2) as r:
                    if json.load(r).get("status") == "ok":
                        return (time.perf_counter() - self.t0) * 1000
            except Exception:
                pass
            time.sleep(0.05)
        raise RuntimeError("llama-server never became ready")

    def post(self, path: str, payload: dict, timeout: float) -> dict:
        req = urllib.request.Request(self.url + path, json.dumps(payload).encode(),
                                     {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)

    def stats(self) -> dict:
        cpu, rss, hwm = proc_stat(self._pid())
        out = {"cpu_s": cpu, "rss_mib": round(rss / 1024, 1), "hwm_mib": round(hwm / 1024, 1)}
        if self.gpu_before >= 0:
            out["vram_delta_mib"] = gpu_used_mib() - self.gpu_before
        return out

    def stop(self) -> None:
        try:
            os.killpg(self.p.pid, signal.SIGTERM)
            self.p.wait(timeout=15)
        except Exception:
            try:
                os.killpg(self.p.pid, signal.SIGKILL)
            except Exception:
                pass
        self.log.close()


STATE: dict = {}


def stream1_messages(prep: dict, mode: str, with_vocab: bool) -> list[dict]:
    sys.path.insert(0, str(STATE["stream1_dir"]))
    from vocabulary_contract import render_messages  # type: ignore
    prompts = STATE.setdefault("stream1_prompts", json.loads(
        (STATE["stream1_dir"] / "prompts.json").read_text(encoding="utf-8")))
    style = prep.get("style", "") or mode
    sysmsg = prompts["email" if style == "email" else "chat"]
    vocab: list[str] = []
    if with_vocab:
        for key in ("names", "screen_terms"):
            for t in (prep.get(key) or "").replace("\n", ",").split(","):
                t = t.strip()
                if t and t not in vocab and len(vocab) < 32:
                    vocab.append(t)
        try:
            render_messages(sysmsg, prep["hard"], vocab)
        except ValueError:
            vocab = vocab[:8]
    return render_messages(sysmsg, prep["hard"], vocab)


def call_llama(url, model, kind, prep, mode, num_gpu, timeout):
    srv: Server = STATE["server"]
    words = len((prep["hard"] or "").split())
    maxtok = max(128, min(512, words * 2 + 48))
    t0 = time.perf_counter()
    try:
        if kind == "s1":
            styling, structure, context = lb.s1_control_for(prep.get("style", ""), mode)
            prompt = (
                "<|im_start|>system\n" + lb.S1_SYSTEM + "<|im_end|>\n"
                f"<|im_start|>user\n[Styling: {styling}] [Structure: {structure}] [Context: {context}]\n"
                f"{prep['hard']}<|im_end|>\n"
                "<|im_start|>assistant\n<think>\n\n</think>\n\n"
            )
            res = srv.post("/completion", {"prompt": prompt, "n_predict": maxtok, "temperature": 0,
                                           "top_k": 1, "cache_prompt": True,
                                           "stop": ["<|im_end|>", "<|endoftext|>"]}, timeout)
            text = res.get("content", "")
            STATE.setdefault("timings", []).append(res.get("timings") or {})
            if res.get("stop_type") == "limit" or res.get("truncated"):
                return "", (time.perf_counter() - t0) * 1000, 0.0, "length"
        else:
            if kind in ("stream1", "stream1v"):
                msgs = stream1_messages(prep, mode, kind == "stream1v")
            else:
                msgs = lb.build_chat_messages(prep, mode)
            res = srv.post("/v1/chat/completions", {
                "messages": msgs, "temperature": 0, "top_k": 1, "top_p": 1, "repeat_penalty": 1,
                "max_tokens": maxtok, "cache_prompt": True,
                "chat_template_kwargs": {"enable_thinking": False}}, timeout)
            ch = res["choices"][0]
            STATE.setdefault("timings", []).append(res.get("timings") or {})
            text = ch["message"].get("content") or ""
            if ch.get("finish_reason") != "stop":
                return "", (time.perf_counter() - t0) * 1000, 0.0, "length"
    except Exception as e:
        return "", (time.perf_counter() - t0) * 1000, 0.0, type(e).__name__
    wall = (time.perf_counter() - t0) * 1000
    STATE.setdefault("per_call_cpu", []).append(srv.stats()["cpu_s"])
    return lb.strip_think(text), wall, 0.0, ""


def load_cases(suites: list[str]) -> list[dict]:
    cases = []
    for name in suites:
        for line in (HERE / SUITES[name]).read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("//"):
                continue
            c = json.loads(line)
            c["_suite"] = name
            c.setdefault("expect", c["raw"])
            c.setdefault("cat", name)
            cases.append(c)
    return cases


def summarise(res: dict, server_stats: dict, load_ms: float, cpu_load_s: float) -> dict:
    rows = res["rows"]
    wrows = [r for r in rows if r["suite"] in WER_SUITES]
    edits = sum(r["edits"] for r in wrows)
    ref = sum(r["ref_words"] for r in wrows)
    calls = STATE.get("per_call_cpu", [])
    cpu_per_call = [b - a for a, b in zip(calls, calls[1:])]
    long_ms = sorted(r["llm_ms"] for r in rows if r["suite"] == "long" and r["llm_ms"] > 0)
    out = {k: v for k, v in res.items() if k != "rows"}
    tim = STATE.get("timings", [])
    for key, name in (("predicted_per_second", "decode_tok_s_p50"), ("prompt_per_second", "prompt_tok_s_p50"),
                      ("predicted_n", "out_tokens_p50"), ("prompt_n", "prompt_tokens_p50")):
        vals = sorted(t[key] for t in tim if t.get(key))
        out[name] = round(vals[len(vals) // 2], 1) if vals else 0
    out.update({
        "wer_pct": round(100.0 * edits / ref, 2) if ref else 0.0,
        "server_load_ms": round(load_ms, 1),
        "cold_total_ms": round(load_ms + res.get("cold_ms", 0), 1),
        "cpu_s_load": round(cpu_load_s, 2),
        "cpu_s_per_call_p50": round(sorted(cpu_per_call)[len(cpu_per_call) // 2], 3) if cpu_per_call else 0,
        "cpu_s_total": round(server_stats["cpu_s"], 1),
        "peak_rss_mib": server_stats["hwm_mib"],
        "vram_delta_mib": server_stats.get("vram_delta_mib"),
        "long_p50_ms": lb_pct(long_ms, 0.5),
        "long_p95_ms": lb_pct(long_ms, 0.95),
    })
    return out


def lb_pct(xs, q):
    if not xs:
        return 0.0
    s = sorted(xs)
    return round(s[min(len(s) - 1, int(round(q * (len(s) - 1))))], 1)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--server", required=True, help="llama-server binary for this device")
    ap.add_argument("--device", choices=("cpu", "gpu"), default="cpu")
    ap.add_argument("--threads", type=int, default=6)
    ap.add_argument("--ctx", type=int, default=4096)
    ap.add_argument("--cand", action="append", default=[], help="KIND[:label]=PATH.gguf; KIND s1|stream1|stream1v|chat|rules")
    ap.add_argument("--suites", default="accuracy,hard,long,selfcorrect,selfcorrect-cues,selfcorrect-heldout")
    ap.add_argument("--timeout", type=float, default=60.0)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()

    cases = load_cases(args.suites.split(","))
    tmp = Path(tempfile.mkdtemp(prefix="shuush-llama-bench."))
    conf = tmp / "voxtype"
    conf.mkdir()
    shutil.copy(HERE / "vocabulary.txt", conf / "vocabulary.txt")
    shutil.copy(HERE.parent / "fixtures/corrections.tsv", conf / "corrections.tsv")
    (conf / "snippets").write_text("", encoding="utf-8")
    lb.call_ollama = call_llama
    lb.unload_all = lambda url: None
    results = []
    rules_pass: dict[str, bool] = {}
    try:
        for spec in ["rules=-"] + args.cand:
            kind_label, path = spec.split("=", 1)
            kind, _, label = kind_label.partition(":")
            label = label or kind
            STATE.clear()
            if kind == "rules":
                res = lb.run_candidate(cases, "", "rules-only", "rules", "cpu", args.timeout, conf)
                rules_pass = {r["id"]: r["pass"] for r in res["rows"]}
                out = summarise(res, {"cpu_s": 0, "hwm_mib": 0}, 0, 0)
                out["candidate"] = "rules-only"
            else:
                if kind.startswith("stream1"):
                    STATE["stream1_dir"] = Path(path).parent
                extra = []
                srv = Server(args.server, path, args.device, args.threads, args.ctx, extra,
                             tmp / f"{label}.log")
                STATE["server"] = srv
                lb.read_ps = lambda url: (srv.stats()["rss_mib"], float(srv.stats().get("vram_delta_mib") or 0))
                try:
                    res = lb.run_candidate(cases, srv.url, label, kind, args.device, args.timeout, conf)
                    stats = srv.stats()
                finally:
                    srv.stop()
                out = summarise(res, stats, srv.load_ms, srv.cpu_after_load)
                out["candidate"] = f"{label} ({args.device}, {args.threads}t)"
                out["fixes_vs_rules"] = sum(1 for r in res["rows"] if r["pass"] and not rules_pass.get(r["id"]))
                out["regressions_vs_rules"] = sum(1 for r in res["rows"] if not r["pass"] and rules_pass.get(r["id"]))
            out["rows"] = res["rows"]
            results.append(out)
            bs = " ".join(f"{k}={v['pass']}/{v['n']}" for k, v in out["by_suite"].items())
            print(f"{out['candidate']:<34} pass={out['pass']}/{out['n']} WER={out['wer_pct']}% {bs} "
                  f"rej={out['gate_rejected']}+{out['sane_rejected']} rst={out['gate_restored']} err={out['errors']} "
                  f"load={out['server_load_ms']:.0f} cold={out['cold_ms']:.0f} p50={out['warm_p50_ms']:.0f} "
                  f"p95={out['warm_p95_ms']:.0f} long={out['long_p50_ms']:.0f}/{out['long_p95_ms']:.0f} "
                  f"cpu/call={out['cpu_s_per_call_p50']}s rss={out['peak_rss_mib']} vram={out['vram_delta_mib']}",
                  flush=True)
            args.out.write_text(json.dumps(results, indent=1), encoding="utf-8")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
