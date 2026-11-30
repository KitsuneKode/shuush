#!/usr/bin/env python3
"""Measure one cleanup provider on the synthetic eval sets, on a small budget.

    provider_bench.py PROVIDER [--model M] [--n 40] [--sleep S] [--save]

Each case goes through the real libexec/voxtype-postprocess.sh in the
offline sandbox of shuush_eval.py, with PP_ORDER set to the one provider, so
the prompt, the gate and the sanity checks are the ones a take gets. Only
the synthetic sets are used (clipboard, selfcorrect-heldout):
never the owner's history. Every call is appended to results/calls.log and
the run stops at --n calls.

It prints accuracy (the cases' must / must_not checks), how often the model
answered and was kept, how often it was rejected (a reply, not a cleanup, or
a changed number or negation) or failed in transport, and the model's
latency p50 / p95. --save writes the summary where `shuush providers` reads
measured quality and latency ($XDG_STATE_HOME/shuush/providers-measured.json).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import statistics
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import shuush_eval as ev  # noqa: E402

# The clipboard set first: the deterministic steps alone pass 6 of its 44, so
# it is where a model shows; then self-corrections, where a model can break one.
SETS = (("clipboard.jsonl", 34), ("selfcorrect-heldout.jsonl", 6))
MODEL_VAR = {"opencode": "PP_OPENCODE_MODEL", "openrouter": "PP_OPENROUTER_MODELS",
             "cerebras": "PP_CEREBRAS_MODEL", "groq": "PP_GROQ_MODEL", "groq2": "PP_GROQ_MODEL",
             "mistral": "PP_MISTRAL_MODEL", "cloudflare": "PP_CLOUDFLARE_MODEL", "gemini": "PP_GEMINI_MODEL", "deepinfra": "PP_DEEPINFRA_MODEL"}


def pick_cases(n: int) -> list[dict]:
    cases: list[dict] = []
    for name, k in SETS:
        cases += ev.load_cases(HERE / name)[:k]
    return cases[:n]


def pct(xs: list[float], q: float) -> float:
    if not xs:
        return 0.0
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(q * (len(xs) - 1))))]


def sandbox(provider: str, model: str) -> Path:
    box = ev.make_sandbox(True, ev.REPO)
    env = box / "config/voxtype/postprocess.env"
    # The local model would answer for a provider that failed.
    extra = [f'PP_ORDER="{provider}"', "PP_LOCAL_FALLBACK=0"]
    if model and provider in MODEL_VAR:
        extra.append(f'{MODEL_VAR[provider]}="{model}"')
    with env.open("a", encoding="utf-8") as f:
        f.write("\n".join(extra) + "\n")
    return box


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("provider")
    p.add_argument("--model", default="")
    p.add_argument("--n", type=int, default=40)
    p.add_argument("--sleep", type=float, default=1.0)
    p.add_argument("--save", action="store_true")
    a = p.parse_args(argv)
    if a.provider in ("groq", "groq2") and not os.environ.get("BENCH_ALLOW_GROQ"):
        print("groq is not measured by default (its daily quota is the owner's); set BENCH_ALLOW_GROQ=1", file=sys.stderr)
        return 2
    label = f"{a.provider}:{a.model or 'default'}"
    cases = pick_cases(a.n)
    box = sandbox(a.provider, a.model)
    rows = []
    try:
        for c in cases:
            r = ev.run_case(ev.REPO, box, c)
            ev.calls_log(f"bench:{label}:{c['id']}:{r['via'] or 'raw'}")
            r.update(id=c["id"], cat=c["cat"], **ev.check(c, r["out"]))
            r["kept"] = r["via"] in (a.provider, f"{a.provider}-partial")
            r["rejected"] = any("rejected" in x for x in r.get("log", []))
            rows.append(r)
            mark = "ok " if r["pass"] else "FAIL"
            print(f"{mark} {c['id']:<10} {r['via'] or 'raw':<11} {r['llm_ms']:>5}ms {r['out'][:70]!r}", flush=True)
            time.sleep(a.sleep)
    finally:
        shutil.rmtree(box, ignore_errors=True)
    lat = [r["llm_ms"] for r in rows if r["kept"]]
    s = {
        "provider": a.provider, "model": a.model, "n": len(rows),
        "pass": sum(r["pass"] for r in rows), "kept": sum(r["kept"] for r in rows),
        "rejected": sum(r["rejected"] for r in rows),
        "failed": sum(not r["kept"] and not r["rejected"] for r in rows),
        "sim": round(statistics.mean(r["sim"] for r in rows), 3) if rows else 0,
        "p50_ms": pct(lat, 0.5), "p95_ms": pct(lat, 0.95),
        "measured": time.strftime("%Y-%m-%d"),
    }
    s["quality"] = round(s["pass"] / s["n"], 3) if s["n"] else 0
    ev.RESULTS.mkdir(exist_ok=True)
    out = ev.RESULTS / f"bench-{a.provider}-{(a.model or 'default').replace('/', '_').replace(':', '_')}.jsonl"
    out.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    print(json.dumps(s))
    if a.save:
        dest = ev.STATE / "shuush/providers-measured.json"
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            known = json.loads(dest.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            known = {}
        known[a.provider] = s
        tmp = dest.with_suffix(".tmp")
        tmp.write_text(json.dumps(known, indent=1) + "\n", encoding="utf-8")
        tmp.replace(dest)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
