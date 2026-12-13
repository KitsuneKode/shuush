"""Opt-in local wake phrase. Audio can propose navigation, never answer a card."""
import argparse
import fcntl
import os
import re
import select
import subprocess
import sys
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import shuush_command_desktop as grammar  # noqa: E402
import shuush_do as do  # noqa: E402

COMMANDS = ("open launcher", "open settings", "show shortcuts", "show system",
            "show calendar", "show displays", "open controls", "show sound")
RATE = 16000
WINDOW = 5


def unlocked(rt):
    session = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")
    if not session or (rt.parent / "kuwai" / f"locked-{session}").exists():
        return False
    code, state = do._run(["qs", "ipc", "-p", do.kuwai_shell(), "call", "lock", "state"], timeout=1)
    return code == 0 and state == "unlocked"


def idle(rt):
    return (do.commands_on() and do._read(rt / "state") == "idle"
            and not any((rt / name).exists() for name in ("do_down", "do_take", "sensitive_field", "start_requested"))
            and not do.pending_ask(rt))


def propose(rt, words):
    if words not in COMMANDS or not idle(rt) or not unlocked(rt):
        return
    return do.ask(rt, "", "", words.capitalize() + "?", [{"do": "wake", "command": words}],
                  verb="wake", voice=True)


def confirmed(plan, rt, ad):
    words = plan.get("command")
    parsed = grammar.parse(words) if words in COMMANDS else None
    if not parsed or not unlocked(rt) or (rt / "sensitive_field").exists() or not do.commands_on():
        return do.emit("not", rt=rt, verb="wake", say=do.CHANGED)
    if parsed["verb"] == "panel":
        fn, arg = "open", parsed["name"]
    elif parsed["verb"] == "settings":
        fn, arg = "settings", parsed["page"]
    else:
        return do.emit("not", rt=rt, verb="wake", say=do.CHANGED)
    return do.act({"do": "ipc", "target": "island", "fn": fn, "args": [arg],
                   "verb": "wake", "say": words.capitalize()}, rt, ad)


class Detector:
    def __init__(self, phrase):
        from pocketsphinx import Decoder, Endpointer
        self.phrase = phrase
        self.decoder = Decoder(keyphrase=phrase, kws_threshold=1e-45, loglevel="ERROR")
        self.decoder.add_jsgf_string("navigation", "#JSGF V1.0; grammar nav; public <cmd> = "
                                     + " | ".join(COMMANDS) + ";")
        self.endpoint = Endpointer
        self.reset()

    def reset(self):
        self.vad = self.endpoint(sample_rate=RATE)
        self.left = 0
        self.segment = 0

    def feed(self, frame):
        if self.left:
            self.left -= len(frame)
            if self.left <= 0:
                if self.segment:
                    self.decoder.end_utt()
                self.reset()
                return "timeout"
        speech = self.vad.process(frame)
        if speech is None:
            return None
        if not self.segment:
            self.decoder.activate_search("navigation" if self.left else None)
            self.decoder.start_utt()
        self.segment += len(speech)
        # Ignore continuous speech until a fresh silence boundary.
        if self.segment <= RATE * 2 * WINDOW:
            self.decoder.process_raw(speech)
        if self.vad.in_speech:
            return None
        self.decoder.end_utt()
        hyp = self.decoder.hyp() if self.segment <= RATE * 2 * WINDOW else None
        words = hyp.hypstr.strip() if hyp else ""
        self.segment = 0
        if self.left:
            self.left = 0
            return words if words in COMMANDS else "timeout"
        if words == self.phrase:
            self.left = RATE * 2 * WINDOW
            return "wake"
        return None


def listen(detector, rt):
    if not idle(rt) or not unlocked(rt):
        raise SystemExit("Unlock kuwai and finish the current dictation or card first.")
    session = os.environ["HYPRLAND_INSTANCE_SIGNATURE"]
    flag = rt.parent / "kuwai" / f"locked-{session}"
    cmd = ["setpriv", "--pdeathsig", "TERM", "pw-record", "--raw", "--rate=16000",
           "--channels=1", "--format=s16", "--latency=120ms", "-"]
    with do._lock(rt, "wake.lock", fcntl.LOCK_EX | fcntl.LOCK_NB), subprocess.Popen(cmd, stdout=subprocess.PIPE) as mic:
        print(f'Listening locally for "{detector.phrase}". Ctrl+C stops the microphone.', flush=True)
        pending = bytearray()
        size = detector.vad.frame_bytes
        try:
            while not flag.exists() and idle(rt):
                if not select.select([mic.stdout], [], [], 0.25)[0]:
                    continue
                data = os.read(mic.stdout.fileno(), size * 4)
                if not data:
                    raise SystemExit("Microphone stream ended.")
                pending.extend(data)
                while len(pending) >= size:
                    result = detector.feed(bytes(pending[:size]))
                    del pending[:size]
                    if result == "wake":
                        if not idle(rt) or not unlocked(rt):
                            return
                        do.emit("listening", rt=rt, verb="wake")
                        print("Say one navigation command.", flush=True)
                    elif result == "timeout":
                        if idle(rt):
                            do.emit("cancelled", rt=rt, verb="wake", say="No command")
                        return
                    elif result:
                        propose(rt, result)
                        return
        finally:
            mic.terminate()


def main():
    parser = argparse.ArgumentParser(description=__doc__, epilog="Commands: " + ", ".join(COMMANDS))
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="load the detector without recording")
    mode.add_argument("--listen", action="store_true", help="listen until a card, lock, busy recorder or Ctrl+C")
    mode.add_argument("--wav", type=Path, help="offline dry run on a mono 16 kHz PCM WAV; never dispatch")
    parser.add_argument("--phrase", default="hey desktop")
    args = parser.parse_args()
    phrase = " ".join(args.phrase.lower().split())
    if not re.fullmatch(r"[a-z]+(?: [a-z]+){1,3}", phrase):
        parser.error("Use two to four English words.")
    try:
        detector = Detector(phrase)
        if args.check:
            print(f'Offline detector ready: "{phrase}". No microphone opened.')
        elif args.wav:
            with wave.open(str(args.wav), "rb") as audio:
                if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) != (1, 2, RATE):
                    parser.error("Expected mono 16 kHz signed 16-bit PCM.")
                size = detector.vad.frame_bytes
                while len(frame := audio.readframes(size // 2)) == size:
                    result = detector.feed(frame)
                    if result:
                        print(result)
        else:
            listen(detector, do.runtime())
    except ImportError:
        parser.error("Install the optional pocketsphinx 5.1.1 package in your Python environment.")
    except (OSError, ValueError, RuntimeError, wave.Error) as exc:
        parser.error(str(exc))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
