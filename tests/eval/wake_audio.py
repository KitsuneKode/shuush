"""Build / evaluate the keyword model using synthetic audio only, never a microphone."""
import argparse
import io
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "libexec"))
from shuush_wake_model import COMMANDS, LABELS, MODEL, Classifier, features

TRAIN = ("en-us", "en-gb", "en-us+f2", "en-gb+m3", "en-us+f4", "en-gb-scotland",
         "en-us+f1", "en-gb-x-rp+m2", "en-gb-x-gbcwmd+f2", "en-029+f4")
WAKE_TRAIN = ("en-gb-x-gbcwmd+m3", "en-us-nyc+m2", "en-gb-x-gbclan+m1")
TEST = ("en-gb-x-gbclan+f5", "en-us+m5", "en-gb-x-gbcwmd", "en-gb-scotland+f1",
        "en-us-nyc+f2", "en-029+m4", "en-gb+f3", "en-us+m7")
EXTRA_TEST = ("en-us+f3", "en-gb-scotland+m2", "en-us-nyc+m1", "en-029+f1", "en-gb-x-rp+f5", "en-gb-x-gbclan+m6")
NEGATIVE = ("hey desktop", "hey", "kuwai", "hey guy", "hey siri", "okay why", "hey google",
            "please go away", "close window", "yes", "open terminal", "show me", "send", "cancel",
            "do not open settings", "allow always", "shut down", "turn the volume down",
            "hey could I", "hey cool guy", "hey who am I", "hey come by", "hey would I")
PROMPTS = (*LABELS, "hey koo why", *NEGATIVE)


def synth(text, voice, speed):
    data = subprocess.check_output(["espeak-ng", "--stdout", "-v", voice, "-s", str(speed), text])
    return resample(io.BytesIO(data))


def resample(source):
    with wave.open(source) as f:
        if f.getnchannels() != 1 or f.getsampwidth() != 2:
            raise ValueError("Expected mono signed 16-bit PCM WAV samples")
        x = np.frombuffer(f.readframes(f.getnframes()), dtype="<i2")
        return np.interp(np.arange(0, len(x), f.getframerate() / 16000), np.arange(len(x)), x).astype("<i2").tobytes()


def examples(voices):
    for voice in TRAIN:
        for speed in (135, 165, 195):
            for text in PROMPTS:
                yield text, synth(text, voice, speed)
    for voice in voices:
        for scale in (0.85, 1, 1.15):
            with tempfile.TemporaryDirectory() as tmp:
                subprocess.run(["piper", "-m", str(voice.resolve()), "-d", tmp, "--output-dir-naming", "text",
                                "--length-scale", str(scale), "--noise-scale", "0", "--noise-w-scale", "0"],
                               input="\n".join(PROMPTS), text=True, check=True, timeout=180)
                for text in PROMPTS:
                    yield text, resample(str(Path(tmp) / (text + ".wav")))
    for voice in WAKE_TRAIN:
        for speed in (135, 165, 195):
            for text in (LABELS[0], "hey koo why"):
                yield text, synth(text, voice, speed)


def train(path, voices):
    samples, targets = [], []
    for text, pcm in examples(voices):
        feature = features(pcm)
        if feature is None:
            continue
        samples.append(feature)
        targets.append(np.array(LABELS) == (LABELS[0] if text == "hey koo why" else text))
    x, y = np.array(samples), np.array(targets, dtype=float)
    # Quadratic kernel ridge distinguishes very similar onset and vowel pairs.
    templates = np.clip(np.rint(x * 512), -127, 127).astype("i1")
    x = templates.astype(float) / 512
    weights = np.linalg.solve((x @ x.T) ** 2 + 0.2 * np.eye(len(x)), y)
    np.savez_compressed(path, weights=weights.astype("<f4"), templates=templates, wake=y[:, 0].astype(bool), labels=LABELS)
    print(len(x), "training clips;", path.stat().st_size, "bytes")


def evaluate(path, samples=None, voices=TEST):
    from shuush_wake import Detector
    model = Classifier(path)
    silence = bytes(16000)

    def run(*clips, armed=False):
        detector = Detector(LABELS[0], model=model)
        if armed:
            detector.left = 160000
        data = silence + silence.join(clips) + silence * 2
        size = detector.vad.frame_bytes
        return [event for i in range(0, len(data) - size + 1, size)
                if (event := detector.feed(data[i:i + size]))]

    if samples:
        def read_clip(label):
            return resample(str(samples / (label + ".wav")))

        keyword = read_clip("Hey Kuwai")
        hits = wrong = missed_wake = rejected = 0
        offsets = range(0, 30, 5)
        for command in COMMANDS:
            clip = read_clip(command.capitalize())
            correct = 0
            for ms in offsets:
                events = run(keyword, bytes(32 * ms) + clip)
                if events == ["wake", command]:
                    correct += 1
                elif "wake" not in events:
                    missed_wake += 1
                elif any(e in COMMANDS for e in events):
                    wrong += 1
                else:
                    rejected += 1
            hits += correct
            print(command, correct, "/", len(offsets))
        print("timing variants", hits, "/", len(COMMANDS) * len(offsets),
              "missed wake", missed_wake, "rejected command", rejected, "wrong navigation", wrong)
        return int(bool(wrong or rejected or missed_wake))

    negatives = [x.strip() for x in (Path(__file__).parents[1] / "commands/unsaid.txt").read_text().splitlines()
                 if x.strip() and not x.startswith("#")]
    negatives += [*NEGATIVE, "hey quite", "hey could we", "hey why", "hey where are you", "don't show displays",
                  "hey can we", "hey good night", "hey would you", "hey cool guys", "hey you guys",
                  "hey who are you", "hey come here", "hey goodbye", "hey go outside", "show a movie",
                  "open downloads", "send message", "confirm", "press enter", "restart computer"]
    wrong = false_wakes = false_commands = total = hits = trials = 0
    rng = np.random.default_rng(141)
    for voice in voices:
        missed_wake = rejected = 0
        for speed in (150, 180):
            wake = synth("hey koo why" if speed == 150 else LABELS[0], voice, speed)
            for command in COMMANDS:
                out = run(wake, synth(command, voice, speed))
                hits += out == ["wake", command]
                missed_wake += "wake" not in out
                rejected += "wake" in out and not any(event in COMMANDS for event in out)
                wrong += any(event in COMMANDS and event != command for event in out)
                total += 1
            for text in negatives:
                clip = synth(text, voice, speed)
                for pcm in (clip, (np.frombuffer(clip, "<i2") + rng.normal(0, 120, len(clip)//2)).astype("<i2").tobytes()):
                    woke = "wake" in run(pcm)
                    sent = any(event in COMMANDS for event in run(pcm, armed=True))
                    if woke or sent:
                        print("false wake" if woke else "false command", voice, speed, text)
                    false_wakes += woke
                    false_commands += sent
                    trials += 1
        print(voice, "missed wake", missed_wake, "rejected command", rejected, "cumulative pairs", hits, "/", total)
    print("wrong navigation", wrong, "false wakes", false_wakes, "false commands after wake", false_commands,
          "negative clips", trials)
    return int(bool(wrong or false_wakes or false_commands or hits < total * 0.9))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--train", action="store_true")
    mode.add_argument("--samples", type=Path, help="check a separate directory of nine WAV clips without training")
    mode.add_argument("--extra", action="store_true", help="run the additional synthetic accent set separately")
    parser.add_argument("--voice", action="append", type=Path, default=[], help="also train on a local Piper voice")
    parser.add_argument("--model", type=Path, default=MODEL)
    args = parser.parse_args()
    if args.train:
        train(args.model, args.voice)
    else:
        sys.exit(evaluate(args.model, args.samples, EXTRA_TEST if args.extra else TEST))
