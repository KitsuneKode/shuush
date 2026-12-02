"""Copy explicitly approved, still-retained public takes into a private local eval folder."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from voxtype_storage import atomic_write, dictation_row, history_lines, locked


def public_take(path: Path) -> bool:
    try:
        return ((path / "privacy").read_text().strip().startswith("known:")
                and not any((path / marker).exists() for marker in
                            ("pp_private", "sensitive_field", "command", "no_history")))
    except OSError:
        return False


def contribute(take: str, runtime: Path, state: Path) -> bool:
    capture = runtime / "takes" / take
    audio = runtime / "recent_takes" / f"{take}.wav"
    if not public_take(capture):
        return False
    fd = os.open(audio, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or not info.st_size:
            return False
        history = state / "voxtype/history.jsonl"
        rows = [row for _, row in history_lines(history)
                if row and str(row.get("take_id") or "") == take]
        row = rows[-1] if rows else {}
        if not dictation_row(row) or not isinstance(row.get("raw"), str) or not row["raw"].strip():
            return False
        dest = state / "shuush/eval/contributions" / take
        with locked(dest):
            if dest.exists():
                return False
            staging = Path(tempfile.mkdtemp(dir=dest.parent, prefix=".contribute-"))
            try:
                with os.fdopen(os.open(staging / "audio.wav", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as out:
                    shutil.copyfileobj(source, out)
                atomic_write(staging / "raw.txt", row["raw"])
                outcome = row.get("outcome")
                delivered = outcome == "delivered" if outcome else None
                atomic_write(staging / "metadata.json", json.dumps({
                    "take_id": take, "delivery_success": delivered,
                }) + "\n")
                if not public_take(capture) or audio.stat(follow_symlinks=False).st_ino != info.st_ino:
                    return False
                staging.rename(dest)
            finally:
                shutil.rmtree(staging, ignore_errors=True)
    return True


def main() -> int:
    parser = argparse.ArgumentParser(prog="shuush eval")
    sub = parser.add_subparsers(dest="action", required=True)
    command = sub.add_parser("contribute")
    command.add_argument("take", nargs="+", help="explicit public take ID(s) with retained audio")
    args = parser.parse_args()
    if any(not re.fullmatch(r"[0-9]{1,24}", take) for take in args.take):
        parser.error("each take ID must contain only digits")
    if not sys.stdin.isatty():
        parser.error("contribution requires interactive confirmation for each take")
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")) / "voxtype"
    state = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
    os.umask(0o077)
    failed = False
    for take in dict.fromkeys(args.take):
        try:
            answer = input(f"Copy audio and raw text for public take {take} to your local eval folder? [y/N] ")
        except (EOFError, KeyboardInterrupt):
            return 1
        if answer.strip().lower() != "y":
            continue
        try:
            saved = contribute(take, runtime, state)
        except OSError:
            saved = False
        if saved:
            print(f"Saved take {take} locally.")
        else:
            print(f"Take {take} was unavailable, private, or already contributed.", file=sys.stderr)
            failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
