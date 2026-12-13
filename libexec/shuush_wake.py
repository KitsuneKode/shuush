"""Opt-in local navigation. The wake microphone can never answer a card."""
import argparse
import fcntl
import json
import os
import re
import select
import signal
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import shuush_command_desktop as grammar  # noqa: E402
import shuush_do as do  # noqa: E402

COMMANDS = ("open launcher", "open settings", "show shortcuts", "show system",
            "show calendar", "show displays", "open controls", "show sound")
RATE = 16000
WINDOW = 5
CUSTOM = "hey kuwai"
SPEAKING = "wake-speaking.json"
REPLIES = {"open launcher": "What shall we open?", "open settings": "Settings are open.",
           "show shortcuts": "Here are your shortcuts.", "show system": "Here's your system.",
           "show calendar": "Here's your calendar.", "show displays": "Here are your displays.",
           "open controls": "Here are your controls.", "show sound": "Here are your sound controls."}


def locked(rt):
    session = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")
    return not session or (rt.parent / "kuwai" / f"locked-{session}").exists()


def unlocked(rt):
    if locked(rt):
        return False
    code, state = do._run(["qs", "ipc", "-p", do.kuwai_shell(), "call", "lock", "state"], timeout=1)
    return code == 0 and state == "unlocked" and not locked(rt)


def idle(rt):
    return (do.commands_on() and do._read(rt / "state") == "idle"
            and do._read(rt / "meeting_state") in ("", "idle")
            and not any((rt / name).exists() for name in ("do_down", "do_take", "sensitive_field", "start_requested"))
            and not do.pending_ask(rt))


def current(rt, turn):
    if locked(rt) or not idle(rt):
        return False
    if turn is None:
        return True
    stamp, deadline = turn
    return time.clock_gettime(time.CLOCK_BOOTTIME) <= deadline and do._read(rt / "wake.cancel") != stamp


def propose(rt, words, turn=None):
    if words not in COMMANDS or not idle(rt) or not unlocked(rt) or not current(rt, turn):
        return
    return do.ask(rt, "", "", words.capitalize() + "?", [{"do": "wake", "command": words}],
                  verb="wake", voice=True, wake_turn=turn)


def confirmed(plan, rt, ad, *, hands_free=False, turn=None):
    words = plan.get("command")
    parsed = grammar.parse(words) if words in COMMANDS else None
    if not parsed or not unlocked(rt) or not current(rt, turn):
        if hands_free:
            return None
        return do.emit("not", rt=rt, verb="wake", say=do.CHANGED)
    if parsed["verb"] == "panel":
        fn, arg = "open", parsed["name"]
    elif parsed["verb"] == "settings":
        fn, arg = "settings", parsed["page"]
    else:
        return do.emit("not", rt=rt, verb="wake", say=do.CHANGED)
    return do.act({"do": "ipc", "target": "island", "fn": fn, "args": [arg],
                   "verb": "wake", "say": words.capitalize()}, rt, ad)


def navigate(rt, words, ad=None, turn=None):
    if words not in COMMANDS:
        return None
    try:
        with do._lock(rt, flags=fcntl.LOCK_EX | fcntl.LOCK_NB):
            if not current(rt, turn):
                return None
            return confirmed({"command": words}, rt, ad or do.adapter(), hands_free=True, turn=turn)
    except BlockingIOError:
        return None


class Detector:
    def __init__(self, phrase, model=None):
        from pocketsphinx import Decoder, Endpointer
        self.phrase = phrase
        self.model = None
        if phrase == CUSTOM:
            from shuush_wake_model import Classifier
            self.model = model or Classifier()
        else:
            self.decoder = Decoder(keyphrase=phrase, kws_threshold=1e-45, loglevel="ERROR")
            self.decoder.add_jsgf_string("navigation", "#JSGF V1.0; grammar nav; public <cmd> = "
                                         + " | ".join(COMMANDS) + ";")
        self.endpoint = Endpointer
        self.reset()

    def reset(self):
        self.vad = self.endpoint(sample_rate=RATE)
        self.left = 0
        self.segment = 0
        self.audio = bytearray()

    def feed(self, frame):
        if self.left:
            self.left -= len(frame)
            if self.left <= 0:
                if self.segment and not self.model:
                    self.decoder.end_utt()
                self.reset()
                return "timeout"
        speech = self.vad.process(frame)
        if speech is None:
            return None
        if not self.segment and not self.model:
            self.decoder.activate_search("navigation" if self.left else None)
            self.decoder.start_utt()
        self.segment += len(speech)
        # Ignore continuous speech until a fresh silence boundary.
        if self.segment <= RATE * 2 * WINDOW:
            if self.model:
                self.audio.extend(speech)
            else:
                self.decoder.process_raw(speech)
        if self.vad.in_speech:
            return None
        if self.model:
            words = self.model.predict(self.audio) if self.segment == len(self.audio) else ""
            self.audio.clear()
        else:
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


def reply_path(words):
    cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return cache / "shuush" / "voice" / (words.replace(" ", "-") + ".wav")


def prepare_voice(model):
    if not model.is_file():
        raise ValueError("Choose an existing local Piper ONNX file.")
    for words in COMMANDS:
        path = reply_path(words)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".wav", delete=False) as f:
            tmp = Path(f.name)
        try:
            subprocess.run(["piper", "-m", str(model.resolve()), "-f", str(tmp), "--",
                            REPLIES[words]], check=True, timeout=30)
            with wave.open(str(tmp), "rb") as audio:
                if not 0 < audio.getnframes() <= 5 * audio.getframerate():
                    raise ValueError("Invalid voice reply.")
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


def capture(detector, rt, flag):
    detector.reset()
    cmd = ["setpriv", "--pdeathsig", "TERM", "pw-record", "--raw", "--rate=16000",
           "--channels=1", "--format=s16", "--latency=120ms", "-"]
    with subprocess.Popen(cmd, stdout=subprocess.PIPE) as mic:
        pending = bytearray()
        size = detector.vad.frame_bytes
        deadline = None
        stamp = ""
        last = time.clock_gettime(time.CLOCK_BOOTTIME)
        try:
            while not flag.exists() and idle(rt):
                now = time.clock_gettime(time.CLOCK_BOOTTIME)
                if now - last > 2 or (stamp and do._read(rt / "wake.cancel") == stamp):
                    return None
                last = now
                if deadline and now >= deadline:
                    return "timeout", None
                if not select.select([mic.stdout], [], [], 0.25)[0]:
                    continue
                data = os.read(mic.stdout.fileno(), size * 4)
                if not data:
                    raise SystemExit("Microphone stream ended.")
                pending.extend(data)
                while len(pending) >= size:
                    result = detector.feed(bytes(pending[:size]))
                    del pending[:size]
                    if not result:
                        continue
                    now = time.clock_gettime(time.CLOCK_BOOTTIME)
                    if now - last > 2 or not idle(rt) or flag.exists():
                        return None
                    if result == "wake":
                        if not unlocked(rt) or not idle(rt):
                            return None
                        deadline = now + WINDOW
                        stamp = str(do.emit("listening", rt=rt, verb="wake")["at_ms"])
                        print("Say one navigation command.", flush=True)
                    elif deadline and now <= deadline and do._read(rt / "wake.cancel") != stamp:
                        return result, (stamp, deadline)
                    else:
                        return None
        finally:
            mic.terminate()
            try:
                mic.wait(timeout=1)
            except subprocess.TimeoutExpired:
                mic.kill()


def _write_speaking(path, at_ms, words):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=f".{path.name}.", suffix=".tmp", delete=False) as f:
            tmp = Path(f.name)
            json.dump({"at_ms": at_ms, "command": words}, f)
        tmp.replace(path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def play_reply(rt, words, turn=None, *, cancel_stamps=()):
    marker = rt / SPEAKING
    marker.unlink(missing_ok=True)
    if words not in COMMANDS:
        return False
    stamps = {str(s) for s in cancel_stamps if s}
    if turn is not None and turn[0]:
        stamps.add(str(turn[0]))
    cancel_before = do._read(rt / "wake.cancel")
    if (cancel_before and cancel_before in stamps) or not current(rt, None) or not unlocked(rt) or not current(rt, None):
        return False
    cancel_after = do._read(rt / "wake.cancel")
    if cancel_after and (cancel_after != cancel_before or cancel_after in stamps):
        return False
    try:
        with subprocess.Popen(["setpriv", "--pdeathsig", "TERM", "pw-play", str(reply_path(words))]) as player:
            try:
                at_ms = do.now_ms()
                stamps.add(str(at_ms))
                _write_speaking(marker, at_ms, words)
                end = time.monotonic() + 7
                while player.poll() is None:
                    cancel = do._read(rt / "wake.cancel")
                    if (not current(rt, None)
                            or (cancel and (cancel != cancel_after or cancel in stamps))
                            or time.monotonic() >= end):
                        player.kill()
                        return False
                    time.sleep(0.05)
            except BaseException:
                kill = getattr(player, "kill", None)
                if kill is not None:
                    try:
                        kill()
                    except OSError:
                        pass
                raise
    except OSError:
        print("Voice reply unavailable.", file=sys.stderr)
    finally:
        marker.unlink(missing_ok=True)
    return True


def _stop(signum, frame):
    raise SystemExit(0)


def listen(detector, rt, *, hands_free=False, speak=False, repeat=False):
    if not idle(rt) or not unlocked(rt):
        raise SystemExit("Unlock kuwai and finish the current dictation or card first.")
    session = os.environ["HYPRLAND_INSTANCE_SIGNATURE"]
    flag = rt.parent / "kuwai" / f"locked-{session}"
    with do._lock(rt, "wake.lock", fcntl.LOCK_EX | fcntl.LOCK_NB):
        (rt / SPEAKING).unlink(missing_ok=True)
        try:
            print(f'Listening locally for "{detector.phrase}". Ctrl+C stops the microphone.', flush=True)
            while idle(rt) and not flag.exists():
                captured = capture(detector, rt, flag)
                if not captured or not idle(rt) or not unlocked(rt):
                    return
                result, turn = captured
                if result == "timeout":
                    do.emit("cancelled", rt=rt, verb="wake", say="No command")
                elif not hands_free:
                    propose(rt, result, turn)
                    return
                else:
                    receipt = navigate(rt, result, turn=turn)
                    if not receipt or receipt["result"] != "did":
                        return
                    if speak and not play_reply(rt, result, turn=turn,
                                                cancel_stamps=(str(receipt.get("at_ms", "")),)):
                        return
                if not repeat or not unlocked(rt):
                    return
        finally:
            (rt / SPEAKING).unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__, epilog="Commands: " + ", ".join(COMMANDS))
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="load the detector without recording")
    mode.add_argument("--listen", action="store_true", help="listen until a card, lock, busy recorder or Ctrl+C")
    mode.add_argument("--wav", type=Path, help="offline dry run on a mono 16 kHz PCM WAV; never dispatch")
    mode.add_argument("--prepare-voice", type=Path, metavar="MODEL", help="render eight local Piper replies without playing them")
    mode.add_argument("--cancel", type=int, metavar="STAMP", help=argparse.SUPPRESS)
    parser.add_argument("--phrase", default=CUSTOM)
    parser.add_argument("--hands-free", action="store_true", help="open only the eight known panels without a card")
    parser.add_argument("--speak", action="store_true", help="play a prepared reply after successful hands-free navigation")
    parser.add_argument("--repeat", action="store_true", help="stay in the foreground for another hands-free request")
    args = parser.parse_args()
    phrase = " ".join(args.phrase.lower().split())
    if not re.fullmatch(r"[a-z]+(?: [a-z]+){1,3}", phrase):
        parser.error("Use two to four English words.")
    if (args.speak or args.repeat) and not args.hands_free:
        parser.error("--speak and --repeat require --hands-free.")
    if args.hands_free and (not args.listen or phrase != CUSTOM):
        parser.error("--hands-free requires --listen with Hey Kuwai.")
    try:
        if args.cancel is not None:
            do._write(do.runtime() / "wake.cancel", str(args.cancel))
            return
        if args.prepare_voice:
            prepare_voice(args.prepare_voice)
            return
        if args.speak and not all(reply_path(word).is_file() for word in COMMANDS):
            print("No prepared voice; continuing silently.", file=sys.stderr)
            args.speak = False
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
            signal.signal(signal.SIGTERM, _stop)
            listen(detector, do.runtime(), hands_free=args.hands_free, speak=args.speak, repeat=args.repeat)
    except ImportError:
        parser.error("Install pocketsphinx 5.1.1 and numpy for Hey Kuwai.")
    except (OSError, ValueError, RuntimeError, wave.Error, subprocess.SubprocessError) as exc:
        parser.error(str(exc))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
