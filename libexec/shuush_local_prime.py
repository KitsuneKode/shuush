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
CPU_MODEL = "hf.co/superwhisper/s1-mini-GGUF:Q4_K_M"
AUTO_PREWARM_MODELS = frozenset({CPU_MODEL})

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)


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


def prime_endpoint(model: str) -> str:
    import shuush_speed as speed

    return "/api/generate" if speed.is_s1_mini(model) else "/api/chat"


def prime_body(model: str, config: str | None = None) -> bytes:
    import shuush_speed as speed

    keep_alive = speed.local_keep_alive(env_text=config)
    if speed.is_s1_mini(model):
        return json.dumps({
            "model": model,
            "prompt": speed.s1_prompt("Ready.", style="default", mode="default"),
            "raw": True,
            "stream": False,
            "keep_alive": keep_alive,
            "options": {"temperature": 0, "num_ctx": 2048, "num_predict": 1,
                        "stop": ["<|im_end|>", "<|endoftext|>"], **speed.local_gpu_option(config)},
        }).encode()
    messages = json.loads(PREFIX.read_text())
    messages.append({"role": "user", "content": "<dictation>Ready.</dictation>"})
    return json.dumps({
        "model": model, "messages": messages, "stream": False, "think": False, "keep_alive": keep_alive,
        "options": {"temperature": 0, "num_ctx": 4096, "num_predict": 1, **speed.local_gpu_option(config)},
    }).encode()


def prime(runtime: Path, take: str, config: str) -> None:
    import shuush_speed as speed

    model = setting(config, "PP_LOCAL_MODEL", CPU_MODEL)
    auto = "1" if (model in AUTO_PREWARM_MODELS or speed.is_s1_mini(model)) else "0"
    enabled = setting(config, "PP_LOCAL_PREWARM", auto)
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
    body = prime_body(model, config=config)
    if not take_current(runtime, take) or not idle():
        return
    with subprocess.Popen(
        ["curl", "-q", "-fs", "--noproxy", "*", "--connect-timeout", "0.2", "--max-time", "12",
         "-H", "Content-Type: application/json", "--data-binary", "@-", url + prime_endpoint(model)],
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
