#!/usr/bin/env python3
"""What an always-on wake spotter costs on this CPU, fed a recorded 16 kHz stream (never a microphone).

    python3 -I tests/eval/wake_cost.py build --clips DIR --phrase-wavs A.wav,B.wav --out stream.wav
    python3 -I tests/eval/wake_cost.py run --engine oww|mww|kws --stream stream.wav [--kws-dir D] --out R.json
    python3 -I tests/eval/wake_cost.py stage2 --kws-dir D --phrase-wavs A.wav,B.wav --out R.json

"run" pushes the whole stream through the spotter in its real frame size (80 ms openWakeWord, 10 ms
microWakeWord, 100 ms sherpa-onnx KWS) on one thread and reports CPU seconds per second of audio,
i.e. % of one core, plus resident memory. "stage2" times sherpa-onnx's keyword spotter on a buffered
2 s window ending at each trigger, the way a second stage would run only after stage 1 fires.
Stock pretrained models only ("hey jarvis"); a custom phrase's accuracy is a later job.
"""
from __future__ import annotations

import argparse
import json
import os
import resource
import time
import wave
from pathlib import Path

import numpy as np


def rss_mib() -> float:
    with open("/proc/self/status") as f:
        for line in f:
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) / 1024
    return 0.0


def read16k(path: Path) -> np.ndarray:
    with wave.open(str(path)) as w:
        x = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32)
        sr = w.getframerate()
        if w.getnchannels() > 1:
            x = x.reshape(-1, w.getnchannels()).mean(axis=1)
    if sr != 16000:
        x = np.interp(np.arange(0, len(x), sr / 16000), np.arange(len(x)), x)
    return x.astype(np.int16)


def cmd_build(a) -> int:
    rng = np.random.default_rng(7)
    speech = [read16k(p) for p in sorted(Path(a.clips).glob("*.wav"))]
    phrases = [read16k(Path(p)) for p in a.phrase_wavs.split(",")]
    out, marks = [], []
    total = 0
    target = int(a.minutes * 60 * 16000)
    i = 0
    while total < target:
        seg = speech[i % len(speech)]
        out.append(seg)
        total += len(seg)
        gap = np.zeros(int(16000 * rng.uniform(0.5, 3.0)), np.int16)
        out.append(gap)
        total += len(gap)
        if i % 6 == 5:
            ph = phrases[(i // 6) % len(phrases)]
            marks.append(round(total / 16000, 2))
            out.append(ph)
            total += len(ph)
            out.append(np.zeros(16000, np.int16))
            total += 16000
        i += 1
    x = np.concatenate(out)[:target].astype(np.float32)
    x += rng.normal(0, 60, len(x)).astype(np.float32)
    x = np.clip(x, -32768, 32767).astype("<i2")
    with wave.open(a.out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(x.tobytes())
    Path(a.out + ".marks.json").write_text(json.dumps(marks))
    print(f"{len(x) / 16000:.0f} s, {len(marks)} phrases")
    return 0


def kws_spotter(kws_dir: Path, threads: int, keywords: list[str]):
    import sherpa_onnx
    d = kws_dir
    tokens = sherpa_onnx.text2token(keywords, tokens=str(d / "tokens.txt"), tokens_type="bpe",
                                    bpe_model=str(d / "bpe.model"))
    kw_file = Path(os.environ.get("TMPDIR", "/tmp")) / f"kw-{os.getpid()}.txt"
    kw_file.write_text("\n".join(" ".join(t) + f" @{k.replace(' ', '_')}" for t, k in zip(tokens, keywords)) + "\n")
    pick = lambda stem: str(next(d.glob(f"{stem}-*.int8.onnx")))
    return sherpa_onnx.KeywordSpotter(
        tokens=str(d / "tokens.txt"), encoder=pick("encoder"), decoder=pick("decoder"), joiner=pick("joiner"),
        keywords_file=str(kw_file), num_threads=threads, keywords_score=1.5, keywords_threshold=0.2,
        provider="cpu")


def cmd_run(a) -> int:
    x = read16k(Path(a.stream))
    dur = len(x) / 16000
    out = {"engine": a.engine, "audio_s": round(dur, 1), "rss_start_mib": round(rss_mib(), 1)}
    t = time.perf_counter()
    hits = 0
    if a.engine == "oww":
        from openwakeword.model import Model
        m = Model(wakeword_models=["hey_jarvis"], inference_framework="onnx")
        frame = 1280
        out["load_ms"] = round((time.perf_counter() - t) * 1000, 1)
        out["rss_after_load_mib"] = round(rss_mib(), 1)
        c0, w0 = time.process_time(), time.perf_counter()
        last = -10.0
        for i in range(0, len(x) - frame, frame):
            p = m.predict(x[i:i + frame])
            if max(p.values()) > 0.5 and i / 16000 - last > 2:
                hits += 1
                last = i / 16000
    elif a.engine == "mww":
        from pymicro_wakeword import MicroWakeWord, MicroWakeWordFeatures, Model
        m = MicroWakeWord.from_builtin(Model.HEY_JARVIS)
        feats = MicroWakeWordFeatures()
        frame = 160
        out["load_ms"] = round((time.perf_counter() - t) * 1000, 1)
        out["rss_after_load_mib"] = round(rss_mib(), 1)
        c0, w0 = time.process_time(), time.perf_counter()
        b = x.tobytes()
        last = -10.0
        for i in range(0, len(b) - frame * 2, frame * 2):
            for f in feats.process_streaming(b[i:i + frame * 2]):
                if m.process_streaming(f) and i / 32000 - last > 2:
                    hits += 1
                    last = i / 32000
    else:
        kws = kws_spotter(Path(a.kws_dir), 1, ["HEY JARVIS"])
        s = kws.create_stream()
        frame = 1600
        out["load_ms"] = round((time.perf_counter() - t) * 1000, 1)
        out["rss_after_load_mib"] = round(rss_mib(), 1)
        c0, w0 = time.process_time(), time.perf_counter()
        xf = x.astype(np.float32) / 32768
        for i in range(0, len(xf) - frame, frame):
            s.accept_waveform(16000, xf[i:i + frame])
            while kws.is_ready(s):
                kws.decode_stream(s)
                if kws.get_result(s):
                    hits += 1
                    kws.reset_stream(s)
    cpu = time.process_time() - c0
    wall = time.perf_counter() - w0
    out.update({
        "frame_ms": frame / 16,
        "cpu_s": round(cpu, 2), "wall_s": round(wall, 2),
        "pct_one_core": round(100 * cpu / dur, 3),
        "us_per_frame": round(1e6 * cpu / (len(x) / frame), 1),
        "hits": hits,
        "peak_rss_mib": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1),
    })
    Path(a.out).write_text(json.dumps(out, indent=1))
    print(json.dumps(out))
    return 0


def cmd_stage2(a) -> int:
    t = time.perf_counter()
    r0 = rss_mib()
    kws = kws_spotter(Path(a.kws_dir), a.threads, ["HEY JARVIS", "HEY KUWAI", "HEY KITSUNE"])
    load_ms = (time.perf_counter() - t) * 1000
    rss_load = rss_mib()
    lat, found = [], 0
    clips = [read16k(Path(p)).astype(np.float32) / 32768 for p in a.phrase_wavs.split(",")]
    for rep in range(a.reps):
        for clip in clips:
            pad = np.zeros(max(0, 32000 - len(clip)), np.float32)
            window = np.concatenate([pad, clip, np.zeros(4800, np.float32)])
            t = time.perf_counter()
            s = kws.create_stream()
            s.accept_waveform(16000, window)
            s.input_finished()
            hit = ""
            while kws.is_ready(s):
                kws.decode_stream(s)
                r = kws.get_result(s)
                if r:
                    hit = r
                    kws.reset_stream(s)
            lat.append((time.perf_counter() - t) * 1000)
            found += bool(hit)
    q = lambda xs, p: round(sorted(xs)[min(len(xs) - 1, int(round(p * (len(xs) - 1))))], 1)
    out = {"load_ms": round(load_ms, 1), "rss_before_mib": round(r0, 1), "rss_after_load_mib": round(rss_load, 1),
           "threads": a.threads, "window_s": 2.3, "per_trigger_p50_ms": q(lat, 0.5), "per_trigger_p95_ms": q(lat, 0.95),
           "found": f"{found}/{len(lat)}",
           "peak_rss_mib": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)}
    Path(a.out).write_text(json.dumps(out, indent=1))
    print(json.dumps(out))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--clips", required=True)
    b.add_argument("--phrase-wavs", required=True)
    b.add_argument("--minutes", type=float, default=10)
    b.add_argument("--out", required=True)
    r = sub.add_parser("run")
    r.add_argument("--engine", choices=("oww", "mww", "kws"), required=True)
    r.add_argument("--stream", required=True)
    r.add_argument("--kws-dir", default="")
    r.add_argument("--out", required=True)
    s = sub.add_parser("stage2")
    s.add_argument("--kws-dir", required=True)
    s.add_argument("--phrase-wavs", required=True)
    s.add_argument("--threads", type=int, default=1)
    s.add_argument("--reps", type=int, default=5)
    s.add_argument("--out", required=True)
    a = ap.parse_args()
    return {"build": cmd_build, "run": cmd_run, "stage2": cmd_stage2}[a.cmd](a)


if __name__ == "__main__":
    raise SystemExit(main())
