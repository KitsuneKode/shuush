"""Notify Shiori File Finder after a history transaction, outside the CLI's lifetime."""

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path


def notify(key):
    scope = ["--all"] if key is None else ["--id", key]
    try:
        subprocess.Popen(
            [sys.executable, "-I", __file__, *scope],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except (OSError, ValueError):
        pass


def revoke(scope):
    for name in ("shiori", "kura"):
        binary = shutil.which(name)
        if not binary:
            continue
        try:
            path = Path(binary).resolve(strict=True)
            info = path.stat()
            if info.st_uid not in (0, os.getuid()) or info.st_mode & 0o022:
                continue
            # The unrelated Go bookmark manager also installs a "shiori".
            version = subprocess.run([path, "--version"], stdout=subprocess.PIPE, timeout=1)
            if version.returncode or not re.fullmatch(
                rb"(?:shiori|kura) \S+ \(shiori-finder\)", version.stdout.strip()
            ):
                continue
            result = subprocess.run([path, "revoke-source", "dictation", *scope], timeout=5)
            if result.returncode == 0:
                return
        except (OSError, ValueError, subprocess.TimeoutExpired):
            continue


if __name__ == "__main__":
    args = sys.argv[1:]
    if args == ["--all"] or (len(args) == 2 and args[0] == "--id"):
        revoke(args)
