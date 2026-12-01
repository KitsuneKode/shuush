#!/usr/bin/env python3
"""Replay recorded takes through the stop -> text path, before and after the
speed paths, with a fake model whose latency follows the measured one.

    python3 tests/bench_speed.py [--history F] [--runs N] [--revise P] [--seed S]
    python3 tests/bench_speed.py --timed [--prep-delta-ms N] [--spec-model-scale N]

Reads history.jsonl (read only) and prints only aggregate numbers: no take's
text leaves this process. Nothing is sent anywhere.

The stages after the key goes up, and where each number comes from:

  release tail   the fork's adaptive tail: 70 ms when the take is already
                 silent, else until 150 ms of silence, capped at 400 ms
                 (src/audio/release_tail.rs); half and half assumed
  final pass     Parakeet over the whole take on CUDA: 40 ms + 3 ms per
                 second of audio (estimate; not recorded yet)
  cleanup        script overhead (pp_ms - llm_ms, measured per length band)
                 + the model: base + 0.46 ms per output character, base drawn
                 from the measured takes (llm_ms - 0.46 * len(clean))
  delivery       an input-method commit or a paste (~20 / ~150 ms); typing
                 into a field without one adds ~8.5 ms a character (measured
                 120 characters a second)

Speech: 2.5 words a second, a pause of 100-900 ms before the key goes up.
`--revise P`: the chance that the final pass changes a word in a sentence
the live text showed differently (the stitch then cleans from there on).
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import random
import re
import statistics
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "libexec"))
import shuush_speed as sp  # noqa: E402

PER_CHAR = 0.46
WPS = 2.5
BANDS = (("short (<80c)", 0, 80), ("medium (80-299c)", 80, 300), ("long (>=300c)", 300, 10 ** 9))
PROVIDERS = ("groq", "groq2", "openrouter", "groq-partial")


def band(n: int) -> str:
    return next(name for name, lo, hi in BANDS if lo <= n < hi)


def q(values, p):
    v = sorted(values)
    return v[min(len(v) - 1, int(p * len(v)))] if v else 0


class Model:
    """Latency drawn from the measured takes."""

    def __init__(self, rows, rng):
        self.rng = rng
        self.base = [r["llm_ms"] - PER_CHAR * len(r["clean"]) for r in rows if r.get("via") == "groq"]
        self.over = {b[0]: [max(0, r["pp_ms"] - r["llm_ms"]) for r in rows
                            if r.get("via") == "groq" and band(len(r["raw"])) == b[0]] for b in BANDS}

    def llm(self, chars_out: int) -> float:
        return max(150.0, self.rng.choice(self.base) + PER_CHAR * chars_out)

    def overhead(self, chars: int) -> float:
        return self.rng.choice(self.over[band(chars)])


def stage_ms(rng, words: int) -> tuple[float, float]:
    tail = 70.0 if rng.random() < 0.5 else rng.uniform(150, 400)
    asr = 40 + 3 * (words / WPS)
    return tail, asr


def delivery_ms(chars: int, typed: bool) -> float:
    if chars >= 300:
        return 150.0
    return 8.5 * chars if typed else 20.0


def baseline(r, model, rng, skip=False):
    raw, clean = r["raw"], r["clean"]
    words = len(raw.split())
    tail, asr = stage_ms(rng, words)
    over = model.overhead(len(raw))
    needs = r.get("via") in PROVIDERS and not (skip and sp.already_clean(raw.strip(), mode=r.get("mode", "default")))
    llm = model.llm(len(clean)) if needs else 0.0
    return tail + asr + over + llm


def sentence_ranges(raw: str, clean: str):
    """The recorded cleanup's sentences, each with the transcript words it
    came from (how a model would cut this take)."""
    words = sp.keys(raw)
    pieces = sp.clean_sentences(clean)
    out, cursor = [], 0
    for n, (_, sentence) in enumerate(pieces):
        hits, first, last = sp.align(sp.keys(sentence), words[cursor:])
        if last is None:
            return []
        out.append([sentence, cursor, cursor + last + 1])
        cursor += last + 1
    if out:
        out[-1][2] = len(words)
    for n in range(len(out) - 1):
        out[n][2] = out[n + 1][1] if out[n + 1][1] > out[n][1] else out[n][2]
    return out


def speculative(r, model, rng, revise: float, skip=True, *, stages=None, base=None, model_scale=1.0):
    """Drive the real Speculator and plan on a simulated clock."""
    raw, clean = r["raw"].strip(), r["clean"]
    if base is None:
        base = baseline(r, model, rng, skip)
    if r.get("via") not in PROVIDERS or r.get("mode") == "command":
        return base, 0, 0
    ratio = len(clean) / max(1, len(raw))
    words = sp.keys(raw)
    ranges = sentence_ranges(raw, clean)
    if not ranges:
        return base, 0, 0
    # What the live text showed: the final pass may change a word anywhere.
    live_words = list(words)
    for _, a, b in ranges:
        if b > a and rng.random() < revise:
            live_words[rng.randrange(a, b)] = "xx"
    clock = [0.0]
    calls = []
    s = sp.Speculator("1", Path("/nonexistent"), Path("/nonexistent"), clock=lambda: clock[0])
    s.save = lambda: None

    def fake_clean(seg):
        # Where this chunk sits in the take, then the recorded sentences in it.
        a = sum(len(x["keys"]) for x in s.state["segments"] if x["status"] == "done")
        b = a + len(seg["keys"])
        out = [sent for sent, x, y in ranges if x >= a and y <= b]
        rest = [w for w in seg["keys"][(max([y for _, x, y in ranges if x >= a and y <= b], default=a) - a):]]
        if rest:
            out.append(" ".join(rest).capitalize() + ".")
        return " ".join(out)

    t_words = [i / WPS * 1000 for i in range(len(live_words))]
    t_end = (t_words[-1] if t_words else 0) + rng.uniform(100, 900)
    pending: list = []   # (segment, done at, its cleanup)

    def launch(seg, now):
        out = model.overhead(len(seg["raw"])) + model.llm(int(len(seg["raw"]) * ratio)) * model_scale
        calls.append(seg)
        pending.append((seg, now + out, fake_clean(seg)))

    def settle(now):
        for item in list(pending):
            if now >= item[1]:
                s.finish(item[0], item[2], "groq")
                pending.remove(item)

    t = 0.0
    while t <= t_end:
        clock[0] = t
        live = " ".join(w for w, tw in zip(live_words, t_words) if tw <= t)
        settle(t)
        if live:
            seg = s.observe(live, recording=True)
            if seg:
                launch(seg, t)
        t += 50
    # The speculator sees the key go up (the toggle's key_release mark, ~40 ms
    # to write, its own 50 ms poll): one look, the flush. Words still being
    # said then (a release tail over 70 ms) are not in it yet: a second look
    # when the daemon stops, alongside the first.
    tail, asr = stages if stages is not None else stage_ms(rng, len(words))
    at_flush = live_words[:-1] if tail > 70 and len(live_words) > 1 else live_words
    for t_look, seen in ((t_end + 70, at_flush), (t_end + tail + 50, live_words)):
        clock[0] = t_look
        settle(t_look)
        seg = s.observe(" ".join(seen), recording=False)
        if seg:
            launch(seg, t_look)
    over = model.overhead(len(raw))
    t_stitch = t_end + tail + asr + over
    settle(t_stitch)
    live_pend = [x for x in pending if x[0]["status"] == "pending"]
    if live_pend:
        p = sp.plan(raw, s.state["segments"])
        item = live_pend[0]
        rest = words[p["reused_words"]:]
        match = item[0].get("final") and rest == item[0]["keys"]
        if match and item[1] <= t_stitch + sp.setting_int("PP_SPEC_WAIT_MS", 80):
            t_stitch = max(t_stitch, item[1])
            settle(t_stitch)
    p = sp.plan(raw, s.state["segments"])
    stitch_ms = 60.0 if p["reused"] else 0.0
    if not p["reused"]:
        return base, len(calls), 0
    if not p["tail"].strip():
        return t_stitch + stitch_ms - t_end, len(calls), 1
    return (t_stitch + stitch_ms + model.llm(int(len(p["tail"]) * ratio)) - t_end), len(calls), 0


class TimedModel:
    """Preserve each take's measured script time and model time."""

    def __init__(self, take, prep_delta_ms):
        self.model_ms = take["llm_ms"]
        self.overhead_ms = max(0, take["timing"]["cleanup_ms"] - self.model_ms + prep_delta_ms)
        self.chars = len(take["clean"])

    def overhead(self, _chars):
        return self.overhead_ms

    def llm(self, chars):
        # Preserve this take's first-token cost. Only scale generated text.
        return max(100, self.model_ms + PER_CHAR * (chars - self.chars))


def timed(rows, args, rng):
    import voxtype_pp_gate as gate

    since = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=7)
    eligible = [r for r in rows if r.get("timing") and datetime.datetime.fromisoformat(r["ts"]) >= since]
    skip = {}
    skipped = [0, 0]
    for r in eligible:
        if r.get("via") not in PROVIDERS:
            continue
        request = {"raw": r["raw"], "mode": r.get("mode"), "cls": r.get("app_class")}
        prepared = gate.prepare_payload(request, clipboard_reader=lambda: None)
        if prepared.get("trivial") or prepared.get("numbers_only"):
            skip[id(r)] = True
            skipped[0] += 1
            finished = gate.finish(prepared["hard"], mode=request["mode"], cls=request["cls"])
            skipped[1] += finished.strip() == r["clean"].strip()

    rows = [r for r in eligible if "release_to_done_ms" in r["timing"]]
    if not rows:
        raise SystemExit("No complete release timings in the last seven days.")
    fixed = {k: [] for k in ("recorded", "zero cleanup", "+rules", "+batch")}
    scenarios = []
    for _ in range(args.runs):
        spec = []
        all_reused = calls = 0
        for r in rows:
            t = r["timing"]
            model = TimedModel(r, args.prep_delta_ms)
            before = t["transcript_ready_ms"] - t["key_release_ms"]
            after = t["release_to_done_ms"] - before - t["cleanup_ms"]
            skip_model = skip.get(id(r), False)
            with_rules = t["cleanup_ms"] - (r["llm_ms"] if skip_model else 0)
            batch = max(0, with_rules + args.prep_delta_ms)
            if not scenarios:
                for name, value in zip(fixed, (t["release_to_done_ms"], before + after,
                                               before + with_rules + after, before + batch + after)):
                    fixed[name].append(value)
            release_tail = t.get("release_tail_ms", 0)
            if skip_model:
                spec.append(before + batch + after)
                continue
            elapsed, extra, whole = speculative(
                r, model, rng, args.revise, stages=(release_tail, before - release_tail),
                base=before + batch, model_scale=args.spec_model_scale)
            spec.append(elapsed + after)
            calls += extra
            all_reused += whole
        scenarios.append((q(spec, .5), q(spec, .9), all_reused, calls))
    print(f"{len(rows)} complete takes, {len(eligible)} timed in seven days")
    print(f"Rules skip {skipped[0]} of {sum(r.get('via') in PROVIDERS for r in eligible)} historical model calls"
          f" ({skipped[1]} match recorded cleaned text before field joining)")
    for name, values in fixed.items():
        print(f"{name:<15} {q(values, .5):.0f}/{q(values, .9):.0f} ms p50/p90")
    for name, values in zip(("spec p50 ms", "spec p90 ms", "whole reuses", "extra calls"), zip(*scenarios)):
        print(f"{name:<15} {statistics.median(values):.0f} (range {min(values):.0f}–{max(values):.0f})")
    print(f"Replay assumptions: {args.runs} runs, revision probability {args.revise}, "
          f"preparation delta {args.prep_delta_ms} ms, speculative model latency ×{args.spec_model_scale}")
    return 0



def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--history", default=str(Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
                                             / "voxtype/history.jsonl"))
    ap.add_argument("--runs", type=int, default=20)
    ap.add_argument("--revise", type=float, default=0.15)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--typed", action="store_true", help="fields without an input method: typing, not a commit")
    ap.add_argument("--timed", action="store_true", help="use recorded release, cleanup and delivery timings")
    ap.add_argument("--prep-delta-ms", type=float, default=0, help="fixture-measured script delta for timed replay")
    ap.add_argument("--spec-model-scale", type=float, default=1, help="relative inference latency for speculative calls")
    a = ap.parse_args()
    rows = []
    for line in open(a.history, encoding="utf-8"):
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if isinstance(r, dict) and r.get("raw") and isinstance(r.get("pp_ms"), int) and r.get("via") != "private":
            rows.append(r)
    rng = random.Random(a.seed)
    if a.timed:
        return timed(rows, a, rng)
    model = Model(rows, rng)
    os.environ.setdefault("PP_SKIP_CLEAN", "1")
    res = {name: {"before": [], "skip": [], "spec": []} for name, _, _ in BANDS}
    spec_calls, all_reused, takes = [], 0, 0
    for _ in range(a.runs):
        for r in rows:
            b = band(len(r["raw"]))
            d = delivery_ms(len(r["clean"]), a.typed)
            res[b]["before"].append(baseline(r, model, rng) + d)
            res[b]["skip"].append(baseline(r, model, rng, skip=True) + d)
            ms, n, whole = speculative(r, model, rng, a.revise)
            res[b]["spec"].append(ms + d)
            if r.get("via") in PROVIDERS and len(r["raw"]) >= 300:
                spec_calls.append(n)
                all_reused += whole
                takes += 1
    print(f"{len(rows)} takes x {a.runs} runs, revise={a.revise}, delivery={'typed' if a.typed else 'commit/paste'}")
    print(f"{'key-up -> text in field (ms)':30} {'before p50/p90':>16} {'+skip p50/p90':>16} {'+spec p50/p90':>16}")
    for name, _, _ in BANDS:
        cells = [f"{q(res[name][k], .5):6.0f} /{q(res[name][k], .9):6.0f}" for k in ("before", "skip", "spec")]
        print(f"{name:30} " + " ".join(f"{c:>16}" for c in cells))
    if takes:
        print(f"long takes: {statistics.mean(spec_calls):.1f} speculative calls each (p90 {q(spec_calls, .9)}), "
              f"no model call at stop in {all_reused / takes:.0%}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
