"""Warm the CPU cleanup prefix while the same finished take is idle."""
from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

PREFIX = Path(__file__).with_name("shuush_local_prefix.json")
CPU_MODEL = "qwen3:1.7b"


def setting(config: str, name: str, default: str = "") -> str:
    pattern = rf"""(?m)^\s*{name}\s*=\s*["']?([a-zA-Z0-9_./,:\[\]-]+)["']?\s*(?:#.*)?$"""
    values = re.findall(pattern, config)
    return values[-1] if values else os.environ.get(name, default)


def take_current(runtime: Path, take: str) -> bool:
    try:
        if (runtime / "current_capture").read_text().strip() != take or (runtime / "start_requested").exists():
            return False
        with (runtime / "shuush-start.lock").open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except OSError:
        return False
    capture = runtime / "takes" / take
    return (capture / "privacy").is_file() and not (capture / "pp_private").exists() and not (
        runtime / "sensitive_field").exists()


def prime_body(model: str) -> bytes:
    messages = json.loads(PREFIX.read_text())
    messages.append({"role": "user", "content": "<dictation>Ready.</dictation>"})
    return json.dumps({
        "model": model, "messages": messages, "stream": False, "think": False, "keep_alive": "30m",
        "options": {"temperature": 0, "num_ctx": 4096, "num_gpu": 0, "num_predict": 1},
    }).encode()


def prime(runtime: Path, take: str, config: str) -> None:
    model = setting(config, "PP_LOCAL_MODEL")
    enabled = setting(config, "PP_LOCAL_PREWARM", "1" if model == CPU_MODEL else "0")
    url = setting(config, "PP_LOCAL_URL", "http://127.0.0.1:11434")
    if enabled != "1" or not model or model.lower().endswith((":cloud", "-cloud")):
        return
    if not re.fullmatch(r"http://(?:127\.0\.0\.1|\[::1\]|localhost)(?::[0-9]+)?", url):
        return

    def idle() -> bool:
        return (runtime / "state").read_text().strip() == "idle"

    deadline = time.monotonic() + 8
    while take_current(runtime, take) and time.monotonic() < deadline:
        if idle():
            break
        time.sleep(0.04)
    else:
        return
    body = prime_body(model)
    if not take_current(runtime, take) or not idle():
        return
    with subprocess.Popen(
        ["curl", "-q", "-fs", "--noproxy", "*", "--connect-timeout", "0.2", "--max-time", "12",
         "-H", "Content-Type: application/json", "--data-binary", "@-", url + "/api/chat"],
        stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    ) as request:
        try:
            request.stdin.write(body)
            request.stdin.close()
            while request.poll() is None and take_current(runtime, take) and idle():
                time.sleep(0.04)
        finally:
            if request.poll() is None:
                request.terminate()


def main() -> None:
    runtime = Path(sys.argv[1])
    take = sys.argv[2]
    if not re.fullmatch(r"[0-9]{1,24}", take):
        return
    conf = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "voxtype/postprocess.env"
    try:
        prime(runtime, take, conf.read_text())
    except (OSError, ValueError):
        return


if __name__ == "__main__":
    main()
