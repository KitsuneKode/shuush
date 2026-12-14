#!/usr/bin/env python3
"""Speech-out engines on this CPU: load, time to first audio, real-time factor, memory. Writes WAVs only.

    python3 -I tests/eval/tts_bench.py --engine piper --model en_US-lessac-medium.onnx --out R.json --wav-dir DIR
    python3 -I tests/eval/tts_bench.py --engine kokoro --model kokoro-v1.0.int8.onnx --voices voices-v1.0.bin ...
    python3 -I tests/eval/tts_bench.py --engine pocket [--pocket-lang english] ...

Each engine runs in its own process. Nothing is played: audio goes to WAV files for a human to listen to later.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import resource
import statistics
import time
import wave
from pathlib import Path

import numpy as np

SHORT = "Opening Firefox on the big screen."
LINES = [
    SHORT,
    "Done. Workspace four is on the laptop.",
    "I couldn't find WhatsApp. Did you mean Zen?",
    "Claude wants to run the tests. Allow?",
    "Muted. Say my name when you need me.",
]
PARA = ("Your build finished with two warnings. The installer test passed, but the greeter check timed out "
        "after thirty seconds. I left the logs in the cache folder and paused the next job until you look at them.")


def rss_mib() -> float:
    with open("/proc/self/status") as f:
        for line in f:
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) / 1024
    return 0.0


def write_wav(path: Path, audio: np.ndarray, sr: int) -> None:
    a = np.clip(audio, -1, 1)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes((a * 32767).astype("<i2").tobytes())


class Piper:
    def __init__(self, model: str, threads: int) -> None:
        from piper import PiperVoice
        self.v = PiperVoice.load(model)
        self.sr = self.v.config.sample_rate

    def stream(self, text):
        for ch in self.v.synthesize(text):
            yield ch.audio_float_array


class Kokoro:
    def __init__(self, model: str, voices: str, threads: int, voice: str, gpu: bool) -> None:
        import onnxruntime as rt
        from kokoro_onnx import Kokoro as K
        so = rt.SessionOptions()
        so.intra_op_num_threads = threads
        so.inter_op_num_threads = 1
        prov = ["CUDAExecutionProvider", "CPUExecutionProvider"] if gpu else ["CPUExecutionProvider"]
        sess = rt.InferenceSession(model, sess_options=so, providers=prov)
        self.providers = sess.get_providers()
        self.k = K.from_session(sess, voices)
        self.voice = voice
        self.sr = 24000

    def stream(self, text):
        q: list = []
        t0 = time.perf_counter()
        asyncio.run(_drain(self.k, text, self.voice, q))
        for ts, audio in q:
            yield (ts - t0, audio)


async def _drain(k, text, voice, q):
    async for audio, _sr in k.create_stream(text, voice=voice, speed=1.0, lang="en-us"):
        q.append((time.perf_counter(), audio))


class Pocket:
    def __init__(self, lang: str, threads: int, voice: str, quantize: bool) -> None:
        import torch
        from pocket_tts import TTSModel
        torch.set_num_threads(threads)
        self.m = TTSModel.load_model(language=lang, quantize=quantize)
        self.state = self.m.get_state_for_audio_prompt(voice)
        self.sr = self.m.sample_rate

    def stream(self, text):
        for ch in self.m.generate_audio_stream(self.state, text):
            yield ch.reshape(-1).numpy()


def run_line(eng, text):
    t0 = time.perf_counter()
    first = None
    chunks = []
    for item in eng.stream(text):
        if isinstance(item, tuple):
            rel, audio = item
            first = rel if first is None else first
        else:
            audio = item
            first = time.perf_counter() - t0 if first is None else first
        chunks.append(np.asarray(audio, dtype=np.float32).reshape(-1))
    total = time.perf_counter() - t0
    audio = np.concatenate(chunks) if chunks else np.zeros(1, np.float32)
    return first * 1000, total * 1000, audio


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--engine", choices=("piper", "kokoro", "pocket"), required=True)
    ap.add_argument("--model", default="")
    ap.add_argument("--voices", default="")
    ap.add_argument("--voice", default="")
    ap.add_argument("--label", default="")
    ap.add_argument("--threads", type=int, default=4)
    ap.add_argument("--gpu", action="store_true")
    ap.add_argument("--quantize", action="store_true")
    ap.add_argument("--pocket-lang", default="english")
    ap.add_argument("--reps", type=int, default=10)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--wav-dir", type=Path, required=True)
    a = ap.parse_args()
    a.wav_dir.mkdir(parents=True, exist_ok=True)
    out = {"engine": a.engine, "label": a.label or a.engine, "threads": a.threads, "rss_start_mib": round(rss_mib(), 1)}
    cpu0 = time.process_time()
    t = time.perf_counter()
    if a.engine == "piper":
        eng = Piper(a.model, a.threads)
    elif a.engine == "kokoro":
        eng = Kokoro(a.model, a.voices, a.threads, a.voice or "af_heart", a.gpu)
        out["providers"] = eng.providers
    else:
        eng = Pocket(a.pocket_lang, a.threads, a.voice or "alba", a.quantize)
    out["load_ms"] = round((time.perf_counter() - t) * 1000, 1)
    out["rss_after_load_mib"] = round(rss_mib(), 1)
    cold_first, cold_total, audio = run_line(eng, SHORT)
    out["cold_ttfa_ms"] = round(cold_first, 1)
    out["cold_total_ms"] = round(cold_total, 1)
    write_wav(a.wav_dir / f"{out['label']}-short.wav", audio, eng.sr)
    ttfa, totals, rtfs, cpus = [], [], [], []
    for i in range(a.reps):
        line = LINES[i % len(LINES)]
        c = time.process_time()
        f, tot, audio = run_line(eng, line)
        cpus.append(time.process_time() - c)
        ttfa.append(f)
        totals.append(tot)
        rtfs.append(tot / 1000 / (len(audio) / eng.sr))
        if i < len(LINES):
            write_wav(a.wav_dir / f"{out['label']}-line{i + 1}.wav", audio, eng.sr)
    f, tot, audio = run_line(eng, PARA)
    write_wav(a.wav_dir / f"{out['label']}-para.wav", audio, eng.sr)
    q = lambda xs, p: round(sorted(xs)[min(len(xs) - 1, int(round(p * (len(xs) - 1))))], 1)
    out.update({
        "warm_ttfa_p50_ms": q(ttfa, 0.5), "warm_ttfa_p95_ms": q(ttfa, 0.95),
        "warm_total_p50_ms": q(totals, 0.5), "rtf_short_p50": round(statistics.median(rtfs), 3),
        "para_ttfa_ms": round(f, 1), "para_total_ms": round(tot, 1),
        "para_audio_s": round(len(audio) / eng.sr, 2), "rtf_para": round(tot / 1000 / (len(audio) / eng.sr), 3),
        "cpu_s_per_line_p50": round(statistics.median(cpus), 3),
        "cpu_s_total": round(time.process_time() - cpu0, 1),
        "peak_rss_mib": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1),
        "sample_rate": eng.sr,
    })
    a.out.write_text(json.dumps(out, indent=1), encoding="utf-8")
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
