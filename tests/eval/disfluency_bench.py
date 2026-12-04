#!/usr/bin/env python3
"""Replay synthetic cleanup cases through the real postprocessor in a scratch XDG tree.

Run inside a network namespace for model tests, with Ollama on its loopback.
Rules-only and local inference share the same cases and never load live config.
"""
from __future__ import annotations

import argparse
import collections
import json
import socket
import re
import shutil
import statistics
import subprocess
from pathlib import Path

import shuush_eval as ev

CASES = Path(__file__).with_name("disfluencies.jsonl")
APP = {"chat": "slack", "email": "thunderbird", "code": "code", "agent": "com.t3tools.t3code"}


def cases(path=CASES):
    return [json.loads(line) for line in Path(path).read_text().splitlines() if line.strip()]


def expected_output(case, output):
    expected = case["expected"]
    output = output.strip()
    if case["category"] == "literal":
        return output == expected or output.rstrip(".") == expected.rstrip(".")
    if case["category"] == "context":
        return output.rstrip(".") == expected.rstrip(".")
    return output.rstrip(".").casefold() == expected.rstrip(".").casefold()


def run(root, model="", per_group=0, path=CASES):
    box = ev.make_sandbox(False, root)
    groups = collections.Counter()
    rows = []
    try:
        conf = box / "config/voxtype/postprocess.env"
        with conf.open("a") as f:
            if model:
                assert re.fullmatch(r"[\w./:-]+", model)
                f.write(f'PP_ORDER="local"\nPP_LOCAL_URL="http://127.0.0.1:17434"\n'
                        f'PP_LOCAL_MODEL="{model}"\nPP_LOCAL_TIMEOUT=18\nPP_BUDGET_MS=19500\n')
            else:
                f.write("PP_LOCAL_FALLBACK=0\n")
        for case in cases(path):
            group = case["category"]
            if per_group and groups[group] >= per_group:
                continue
            groups[group] += 1
            if model and subprocess.run(["pgrep", "-x", "cargo"], stdout=subprocess.DEVNULL).returncode == 0:
                raise SystemExit("Cargo build running. Inference stopped.")
            fixture = {
                "mode": case["profile"], "raw": case["raw"],
                "app": {"class": case.get("cls", APP[case["profile"]]), "title": ""},
                "ctx": {"screen": case.get("screen", "")},
            }
            result = ev.run_case(root, box, fixture)
            rows.append({"id": case["id"], "category": group, "profile": case["profile"],
                         "pass": expected_output(case, result["out"]), **result})
    finally:
        shutil.rmtree(box)
    return rows


def summarize(rows):
    def counts(key):
        tally = collections.defaultdict(lambda: [0, 0])
        for row in rows:
            tally[row[key]][0] += row["pass"]
            tally[row[key]][1] += 1
        return dict(sorted(tally.items()))

    model_ms = sorted(row["llm_ms"] for row in rows if row["via"] == "local")
    return {"category": counts("category"), "profile": counts("profile"),
            "routes": collections.Counter(row["via"] for row in rows),
            "passed": sum(row["pass"] for row in rows), "total": len(rows),
            "p50_ms": round(statistics.median(row["ms"] for row in rows), 1),
            "model_p50_ms": statistics.median(model_ms) if model_ms else None,
            "model_p95_ms": model_ms[(95 * len(model_ms) + 99) // 100 - 1] if model_ms else None}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=ev.REPO)
    parser.add_argument("--model", default="")
    parser.add_argument("--per-group", type=int, default=0)
    parser.add_argument("--cases", type=Path, default=CASES, help="a JSONL set (disfluencies-heldout.jsonl: phrasings the rules were not tuned on)")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.model and any(name != "lo" for _, name in socket.if_nameindex()):
        parser.error("run model tests in an isolated network namespace")
    rows = run(args.repo.resolve(), args.model, args.per_group, args.cases.resolve())
    if args.output:
        args.output.write_text(json.dumps(rows, indent=2) + "\n")
    print(json.dumps(summarize(rows), indent=2))


if __name__ == "__main__":
    main()
