#!/usr/bin/env python3
"""F10 intent layers measured on this machine: the offline classifier (L1) and a small LM under a grammar (L2).

    python3 -I tests/eval/intent_bench.py l1 --out L1.json
    python3 -I tests/eval/intent_bench.py l2 --server .../llama-server --model X.gguf --label X --out L2.json

L1 pre-fits shuush_local_intent once, saves it, then in a fresh process measures import, load
and predict over f10_eval_cases.jsonl. L2 starts a private llama-server (CPU) and asks the model
for compact plan lines under a GBNF grammar built per request from the fake desk's apps, panels and
palette plus the words of the utterance (free text is copied, never spelled). The prompt prefix is
cached. Untrained, few-shot: this is the latency and the floor before any fine-tune. Offline: the
fake Desk from tests/commands, no network, no desktop actions.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import resource
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))


def rss_mib() -> float:
    with open("/proc/self/status") as f:
        for line in f:
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) / 1024
    return 0.0


def pct(xs, q):
    if not xs:
        return 0.0
    s = sorted(xs)
    return round(s[min(len(s) - 1, int(round(q * (len(s) - 1))))], 3)


# ── L1 ───────────────────────────────────────────────────────────────────────

def l1_child(model_path: str) -> dict:
    out: dict = {"rss_start_mib": round(rss_mib(), 1)}
    t0 = time.perf_counter()
    cpu0 = time.process_time()
    import f10_eval as fe  # noqa: E402  (imports shuush_local_intent, desk, numpy)
    li = fe.li
    out["import_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    out["rss_after_import_mib"] = round(rss_mib(), 1)
    t1 = time.perf_counter()
    model = li.TrainedIntentClassifier.load(Path(model_path))
    out["load_ms"] = round((time.perf_counter() - t1) * 1000, 1)
    out["rss_after_load_mib"] = round(rss_mib(), 1)
    out["params_bytes"] = model.parameter_bytes()
    cases = fe.load_cases()
    ad = fe.EvalDesk(kuwai=True)
    lat = []
    first = None
    for case in cases:
        ctx = fe._build_context(ad, case)
        t = time.perf_counter()
        li.predict(case["utterance"], ctx, model=model)
        ms = (time.perf_counter() - t) * 1000
        if first is None:
            first = ms
        else:
            lat.append(ms)
    out["first_predict_ms"] = round(first, 2)
    out["predict_p50_ms"] = pct(lat, 0.5)
    out["predict_p95_ms"] = pct(lat, 0.95)
    res = fe.evaluate_local_intent(cases, model=model, name="local_intent_hybrid")
    out["eval"] = {k: v for k, v in res.items() if not isinstance(v, (list, dict))}
    mo = fe.evaluate_local_intent(cases, model=model, verify_router_exec=False, name="model_only",
                                  policy=li.PolicyConfig(use_grammar_fastpath=False, confirm_model_single=False,
                                                         confirm_multistep=True))
    out["eval_model_only"] = {k: v for k, v in mo.items() if not isinstance(v, (list, dict))}
    out["cpu_s_total"] = round(time.process_time() - cpu0, 2)
    out["peak_rss_mib"] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)
    return out


def cmd_l1(args) -> int:
    with tempfile.TemporaryDirectory(prefix="intent-l1.") as td:
        path = Path(td) / "intent.json"
        fit_code = (
            "import sys,time,json;sys.path.insert(0,%r);sys.path.insert(0,%r);"
            "import shuush_local_intent as li;t=time.perf_counter();m=li.TrainedIntentClassifier().fit(li.TRAINING_EXAMPLES);"
            "ms=(time.perf_counter()-t)*1000;m.save(__import__('pathlib').Path(%r));"
            "print(json.dumps({'fit_ms':round(ms,1),'examples':len(li.TRAINING_EXAMPLES)}))"
        ) % (str(ROOT / "libexec"), str(HERE), str(path))
        fit = json.loads(subprocess.check_output(["nice", "-n", "10", sys.executable, "-I", "-c", fit_code], text=True).strip().splitlines()[-1])
        size = path.stat().st_size
        runs = []
        for _ in range(3):
            t = time.perf_counter()
            raw = subprocess.check_output(["nice", "-n", "10", sys.executable, "-I", __file__, "_l1child", str(path)], text=True)
            r = json.loads(raw.strip().splitlines()[-1])
            r["process_wall_ms"] = round((time.perf_counter() - t) * 1000, 1)
            runs.append(r)
    out = {"fit": fit, "model_file_bytes": size, "runs": runs}
    args.out.write_text(json.dumps(out, indent=1), encoding="utf-8")
    r = runs[-1]
    print(json.dumps({"fit_ms": fit["fit_ms"], "file_kb": round(size / 1024, 1), "import_ms": r["import_ms"],
                      "load_ms": r["load_ms"], "first_ms": r["first_predict_ms"], "p50": r["predict_p50_ms"],
                      "p95": r["predict_p95_ms"], "rss_import": r["rss_after_import_mib"],
                      "rss_load": r["rss_after_load_mib"], "peak": r["peak_rss_mib"],
                      "hybrid": {k: r["eval"].get(k) for k in ("overall_exact_pct", "positive_exact_pct", "negative_abstain_pct", "false_positive_rate_pct")},
                      "model_only": {k: r["eval_model_only"].get(k) for k in ("overall_exact_pct", "positive_exact_pct", "negative_abstain_pct")}},
                     indent=None))
    return 0


# ── L2 ───────────────────────────────────────────────────────────────────────

WINDOW_OPS = ["fullscreen", "maximise", "minimise", "float", "tile", "centre", "bigger", "smaller", "scratchpad", "pin"]
SCREENS = ["1", "2", "3", "laptop", "big", "left", "right", "next", "previous"]
KEYS = ["a", "c", "v", "x", "z", "q", "w", "t", "s", "Tab", "Return", "Escape", "Space", "BackSpace", "Delete", "Up", "Down", "Left", "Right"]
MODS = ["CTRL", "SHIFT", "ALT", "SUPER"]

SYSTEM = """You turn one spoken desktop command into plan lines. Output only the plan, steps joined by " ; ".
Steps (k=v slots):
workspace n=N | workspace_monitor n=N to=SCREEN | monitor to=SCREEN | move_monitor to=SCREEN | move_workspace n=N stay=true|false
open name=APP | close_app name=APP | new name=terminal | window op=OP | close | back | focus_dir dir=left|right|up|down | scroll to=up|down
volume op=up|down|mute|unmute times=N | brightness op=up|down times=N | dnd on=true|false | mic op=mute|unmute
media op=next|previous|play|pause | cider op=play|pause | cider op=search kind=albums|songs|artists query=WORDS
panel name=PANEL | settings page=PAGE | screenshot what=window|all|region | run name=PALETTE | agent_go n=N
keys mods=MOD+MOD key=KEY times=N | copy | paste | select_all | lock | none
SCREEN is a monitor number, laptop, big, left, right, next or previous. "none" means: not a desktop command, negated, or unsafe."""

SHOTS = [
    ("go to workspace seven", "workspace n=7"),
    ("put workspace two on the big screen", "workspace_monitor n=2 to=big"),
    ("launch obsidian", "open name=Obsidian"),
    ("make the window float", "window op=float"),
    ("louder twice", "volume op=up times=2"),
    ("show me the wifi menu", "panel name=wifi"),
    ("silence notifications", "dnd on=true"),
    ("skip this song", "media op=next"),
    ("press control shift t", "keys mods=CTRL+SHIFT key=t times=1"),
    ("send this window to workspace 6 and follow it", "move_workspace n=6 stay=false"),
    ("focus the laptop screen then open zen", "monitor to=laptop ; open name=Zen Browser"),
    ("search cider for the album random access memories", "cider op=search kind=albums query=random access memories"),
    ("i told him to open spotify yesterday", "none"),
    ("don't lock the screen", "none"),
]


def gbnf_quote(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def alt(items) -> str:
    items = [i for i in dict.fromkeys(items) if i]
    return "(" + " | ".join(gbnf_quote(i) for i in items) + ")"


def build_grammar(ctx, utterance: str, li) -> str:
    apps = [canon for canon, _ in li._known_apps(ctx)] or ["Firefox"]
    palette = [str(p.get("name") or "") for p in ctx.palette] or ["Next wallpaper"]
    panels = list(li.PANEL_SYNONYMS.keys()) + ["close", "calendar"]
    pages = list(getattr(li, "SETTINGS_PAGE_SYNONYMS", {"keyboard": ()}).keys()) or ["keyboard"]
    words = [w for w in re.findall(r"[a-z0-9']+", utterance.lower())][:40] or ["x"]
    rules = {
        "root": 'step (" ; " step)? (" ; " step)?',
        "num": '[1-9] | "10"',
        "times": '[1-9]',
        "screen": alt(SCREENS),
        "app": alt(apps),
        "uw": alt(words),
        "step": " | ".join([
            '"workspace n=" num', '"workspace_monitor n=" num " to=" screen', '"monitor to=" screen',
            '"move_monitor to=" screen', '"move_workspace n=" num " stay=" ("true" | "false")',
            '"open name=" app', '"close_app name=" app', '"new name=terminal"', '"window op=" ' + alt(WINDOW_OPS),
            '"close"', '"back"', '"focus_dir dir=" ("left" | "right" | "up" | "down")', '"scroll to=" ("up" | "down")',
            '"volume op=" ("up" | "down" | "mute" | "unmute") " times=" times',
            '"brightness op=" ("up" | "down") " times=" times', '"dnd on=" ("true" | "false")',
            '"mic op=" ("mute" | "unmute")', '"media op=" ("next" | "previous" | "play" | "pause")',
            '"cider op=" ("play" | "pause")',
            '"cider op=search kind=" ("albums" | "songs" | "artists") " query=" uw (" " uw)? (" " uw)? (" " uw)?',
            '"panel name=" ' + alt(panels), '"settings page=" ' + alt(pages),
            '"screenshot what=" ("window" | "all" | "region")', '"run name=" ' + alt(palette), '"agent_go n=" num',
            '"keys mods=" ' + alt(MODS) + ' ("+" ' + alt(MODS) + ')? " key=" ' + alt(KEYS) + ' " times=" times',
            '"copy"', '"paste"', '"select_all"', '"lock"', '"none"',
        ]),
    }
    return "\n".join(f"{k} ::= {v}" for k, v in rules.items())


def parse_plan(text: str) -> list[dict] | None:
    text = text.strip()
    if not text or text == "none":
        return []
    steps = []
    for part in text.split(" ; "):
        toks = part.split(" ", 1)
        verb = toks[0]
        slots: dict = {}
        rest = toks[1] if len(toks) > 1 else ""
        for m in re.finditer(r"(\w+)=(.*?)(?= \w+=|$)", rest):
            k, v = m.group(1), m.group(2).strip()
            if v in ("true", "false"):
                slots[k] = v == "true"
            elif re.fullmatch(r"\d+", v):
                slots[k] = int(v)
            else:
                slots[k] = v
        if verb == "keys":
            mods = str(slots.pop("mods", "")).split("+")
            slots = {"chord": {"mods": [m for m in mods if m], "key": slots.get("key")}, "times": slots.get("times", 1)}
        if verb in ("move_monitor", "monitor", "workspace_monitor") and isinstance(slots.get("to"), str) and slots["to"].isdigit():
            slots["to"] = int(slots["to"])
        if verb == "cider" and "query" in slots:
            slots["query"] = str(slots["query"]).lower()
        if verb == "none":
            continue
        steps.append({"verb": verb, "slots": slots})
    return steps


def slots_match(got: dict, want: dict) -> bool:
    for k, wv in want.items():
        gv = got.get(k)
        if isinstance(wv, str) and isinstance(gv, str):
            if gv.casefold() != wv.casefold():
                return False
        elif isinstance(wv, dict) and isinstance(gv, dict):
            if not slots_match(gv, wv):
                return False
        elif gv != wv:
            return False
    return True


def cmd_l2(args) -> int:
    import f10_eval as fe
    import llama_bench as lbm
    li = fe.li
    cases = fe.load_cases()
    ad = fe.EvalDesk(kuwai=True)
    srv = lbm.Server(args.server, args.model, "cpu", args.threads, 2048, [], Path(tempfile.mkstemp(prefix="intent-l2.", suffix=".log")[1]))
    prefix = [{"role": "system", "content": SYSTEM}]
    for u, p in SHOTS:
        prefix += [{"role": "user", "content": u}, {"role": "assistant", "content": p}]
    rows = []
    try:
        cpu_prev = srv.stats()["cpu_s"]
        for i, case in enumerate(cases):
            ctx = fe._build_context(ad, case)
            tg = time.perf_counter()
            grammar = build_grammar(ctx, case["utterance"], li)
            grammar_ms = (time.perf_counter() - tg) * 1000
            t = time.perf_counter()
            res = srv.post("/v1/chat/completions", {
                "messages": prefix + [{"role": "user", "content": case["utterance"]}],
                "grammar": grammar, "temperature": 0, "top_k": 1, "max_tokens": 40, "cache_prompt": True,
                "chat_template_kwargs": {"enable_thinking": False}}, 60)
            ms = (time.perf_counter() - t) * 1000
            st = srv.stats()
            text = (res["choices"][0]["message"].get("content") or "").strip()
            tim = res.get("timings") or {}
            got = parse_plan(text)
            want = case.get("expect_steps") or []
            positive = bool(want)
            exact = got is not None and len(got) == len(want) and all(
                g["verb"] == w["verb"] and slots_match(g["slots"], w.get("slots") or {}) for g, w in zip(got, want))
            rows.append({"id": case["id"], "cat": case["category"], "positive": positive, "out": text,
                         "exact": exact if positive else None, "abstained": not got,
                         "ms": round(ms, 1), "grammar_ms": round(grammar_ms, 2),
                         "out_tokens": tim.get("predicted_n"), "prompt_tokens": tim.get("prompt_n"),
                         "cpu_s": round(st["cpu_s"] - cpu_prev, 3), "first": i == 0})
            cpu_prev = st["cpu_s"]
        stats = srv.stats()
    finally:
        srv.stop()
    warm = [r for r in rows if not r["first"]]
    short = [r["ms"] for r in warm if (r["out_tokens"] or 99) <= 12]
    pos = [r for r in rows if r["positive"]]
    neg = [r for r in rows if not r["positive"]]
    summary = {
        "label": args.label, "threads": args.threads,
        "server_load_ms": round(srv.load_ms, 1), "first_call_ms": rows[0]["ms"],
        "warm_p50_ms": pct([r["ms"] for r in warm], 0.5), "warm_p95_ms": pct([r["ms"] for r in warm], 0.95),
        "le12tok_p50_ms": pct(short, 0.5), "le12tok_p95_ms": pct(short, 0.95), "le12tok_n": len(short),
        "out_tokens_p50": pct([r["out_tokens"] or 0 for r in warm], 0.5),
        "grammar_build_p50_ms": pct([r["grammar_ms"] for r in rows], 0.5),
        "cpu_s_per_call_p50": pct([r["cpu_s"] for r in warm], 0.5),
        "peak_rss_mib": stats["hwm_mib"],
        "positive_exact": f"{sum(r['exact'] for r in pos)}/{len(pos)}",
        "negative_none": f"{sum(r['abstained'] for r in neg)}/{len(neg)}",
    }
    args.out.write_text(json.dumps({"summary": summary, "rows": rows}, indent=1), encoding="utf-8")
    print(json.dumps(summary))
    return 0


def main() -> int:
    if len(sys.argv) > 2 and sys.argv[1] == "_l1child":
        print(json.dumps(l1_child(sys.argv[2]), default=str))
        return 0
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    a1 = sub.add_parser("l1")
    a1.add_argument("--out", type=Path, required=True)
    a2 = sub.add_parser("l2")
    a2.add_argument("--server", required=True)
    a2.add_argument("--model", required=True)
    a2.add_argument("--label", required=True)
    a2.add_argument("--threads", type=int, default=4)
    a2.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    return cmd_l1(args) if args.cmd == "l1" else cmd_l2(args)


if __name__ == "__main__":
    raise SystemExit(main())
