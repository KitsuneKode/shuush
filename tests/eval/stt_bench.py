#!/usr/bin/env python3
"""CPU streaming speech-to-text for a battery mode, on the clips the accuracy bench uses (no microphone).

    python3 -I tests/eval/stt_bench.py --engine nemotron --model-dir D --clips DIR [--extra a.wav=ref] --out R.json
    python3 -I tests/eval/stt_bench.py --engine moonshine --model-dir D --clips DIR --out R.json

Audio is fed in 160 ms chunks as fast as the engine takes it. Reported per clip: compute time,
RTF, when the first partial appeared (audio position of the chunk that produced it plus that chunk's
compute: what a live caption would show in real time), and finalize time (input finished to final
text). WER uses shuush_bench's normaliser, the same one `shuush bench` scores Parakeet with.
"""
from __future__ import annotations

import argparse
import json
import resource
import sys
import time
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "libexec"))
import shuush_bench as sb  # noqa: E402

CHUNK = 2560  # 160 ms at 16 kHz


def rss_mib() -> float:
    with open("/proc/self/status") as f:
        for line in f:
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) / 1024
    return 0.0


def read(path: Path) -> np.ndarray:
    with wave.open(str(path)) as w:
        assert w.getframerate() == 16000 and w.getnchannels() == 1
        return np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32) / 32768


class Nemotron:
    def __init__(self, d: Path, threads: int) -> None:
        import sherpa_onnx
        self.r = sherpa_onnx.OnlineRecognizer.from_transducer(
            tokens=str(d / "tokens.txt"), encoder=str(d / "encoder.int8.onnx"),
            decoder=str(d / "decoder.int8.onnx"), joiner=str(d / "joiner.int8.onnx"),
            num_threads=threads, sample_rate=16000, feature_dim=128, decoding_method="greedy_search",
            provider="cpu", model_type="nemo_transducer")

    def run(self, x: np.ndarray):
        s = self.r.create_stream()
        first = None
        compute = 0.0
        for i in range(0, len(x), CHUNK):
            t = time.perf_counter()
            s.accept_waveform(16000, x[i:i + CHUNK])
            while self.r.is_ready(s):
                self.r.decode_stream(s)
            dt = time.perf_counter() - t
            compute += dt
            if first is None and self.r.get_result(s).strip():
                first = (min(i + CHUNK, len(x)) / 16000 + dt) * 1000
        t = time.perf_counter()
        s.input_finished()
        while self.r.is_ready(s):
            self.r.decode_stream(s)
        text = self.r.get_result(s)
        fin = time.perf_counter() - t
        return text, compute + fin, first, fin * 1000


class Moonshine:
    def __init__(self, d: Path, threads: int, arch: str, every: int = 1) -> None:
        from moonshine_voice import ModelArch, Transcriber
        self.every = every
        self.t = Transcriber(str(d), ModelArch[arch], update_interval=0.16,
                             options=None)

    def run(self, x: np.ndarray):
        s = self.t.create_stream()
        s.start()
        first = None
        compute = 0.0
        for i in range(0, len(x), CHUNK):
            t = time.perf_counter()
            s.add_audio(x[i:i + CHUNK].tolist(), 16000)
            tr = s.update_transcription() if (i // CHUNK) % self.every == self.every - 1 else None
            dt = time.perf_counter() - t
            compute += dt
            if first is None and tr is not None and any((ln.text or "").strip() for ln in tr.lines):
                first = (min(i + CHUNK, len(x)) / 16000 + dt) * 1000
        t = time.perf_counter()
        s.stop()
        tr = s.update_transcription(self.t.MOONSHINE_FLAG_FORCE_UPDATE)
        fin = time.perf_counter() - t
        text = " ".join((ln.text or "").strip() for ln in tr.lines).strip()
        s.close()
        return text, compute + fin, first, fin * 1000


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--engine", choices=("nemotron", "moonshine"), required=True)
    ap.add_argument("--model-dir", required=True)
    ap.add_argument("--arch", default="MEDIUM_STREAMING")
    ap.add_argument("--threads", type=int, default=4)
    ap.add_argument("--update-every", type=int, default=1, help="Moonshine: update the transcript every N 160 ms chunks")
    ap.add_argument("--clips", required=True)
    ap.add_argument("--extra", action="append", default=[], help="WAV=reference text")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    clips = [json.loads(l) for l in (Path(a.clips) / "manifest.jsonl").read_text().splitlines() if l.strip()]
    items = [(Path(a.clips) / c["wav"], c["reference"]) for c in clips]
    for e in a.extra:
        w, ref = e.split("=", 1)
        items.append((Path(w), ref))
    out = {"engine": a.engine, "threads": a.threads, "update_every": a.update_every, "rss_start_mib": round(rss_mib(), 1)}
    t = time.perf_counter()
    eng = Nemotron(Path(a.model_dir), a.threads) if a.engine == "nemotron" else Moonshine(Path(a.model_dir), a.threads, a.arch, a.update_every)
    out["load_ms"] = round((time.perf_counter() - t) * 1000, 1)
    out["rss_after_load_mib"] = round(rss_mib(), 1)
    rows = []
    edits = refw = 0
    cpu0 = time.process_time()
    for path, ref in items:
        x = read(path)
        text, comp, first, fin = eng.run(x)
        rw, hw = sb.normalize_words(ref), sb.normalize_words(text)
        s_, d_, i_, n = sb.word_edit_ops(rw, hw)
        edits += s_ + d_ + i_
        refw += n
        rows.append({"clip": path.name, "dur_s": round(len(x) / 16000, 2), "compute_ms": round(comp * 1000, 1),
                     "rtf": round(comp / (len(x) / 16000), 4), "first_partial_ms": round(first, 1) if first else None,
                     "finalize_ms": round(fin, 1), "edits": s_ + d_ + i_, "ref_words": n, "ref": ref, "hyp": text})
    q = lambda xs, p: round(sorted(xs)[min(len(xs) - 1, int(round(p * (len(xs) - 1))))], 1) if xs else None
    lib = [r for r in rows if r["clip"] != "kaliko_hesitated.wav"]
    le = sum(r["edits"] for r in lib)
    lw = sum(r["ref_words"] for r in lib)
    total_audio = sum(r["dur_s"] for r in rows)
    out.update({
        "clips": len(rows), "audio_s": round(total_audio, 1),
        "wer_all_pct": round(100 * edits / refw, 2), "wer_librispeech_pct": round(100 * le / lw, 2) if lw else None,
        "rtf": round(sum(r["compute_ms"] for r in rows) / 1000 / total_audio, 4),
        "first_partial_p50_ms": q([r["first_partial_ms"] for r in rows if r["first_partial_ms"]], 0.5),
        "first_partial_p95_ms": q([r["first_partial_ms"] for r in rows if r["first_partial_ms"]], 0.95),
        "finalize_p50_ms": q([r["finalize_ms"] for r in rows], 0.5),
        "finalize_p95_ms": q([r["finalize_ms"] for r in rows], 0.95),
        "cpu_s_per_audio_s": round((time.process_time() - cpu0) / total_audio, 3),
        "peak_rss_mib": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1),
        "rows": rows,
    })
    Path(a.out).write_text(json.dumps(out, indent=1))
    print(json.dumps({k: v for k, v in out.items() if k != "rows"}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
