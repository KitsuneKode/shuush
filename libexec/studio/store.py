"""Small, atomic readers and writers for the files Studio edits: postprocess.env,
secrets.env (0600), config.toml keys, snippets, vocabulary, sounds-like and profiles."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tomllib
from pathlib import Path

from . import paths


def _atomic_write(path: Path, text: str, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp.{os.getpid()}")
    if mode is None:
        tmp.write_text(text, encoding="utf-8")
    else:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(tmp, mode)
    tmp.replace(path)


def _lines(path: Path) -> list[str]:
    try:
        return path.read_text(errors="replace").splitlines(keepends=True)
    except OSError:
        return []


def wl_copy(text: str) -> None:
    try:
        subprocess.Popen(["wl-copy", "--", text], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        pass


def read_env_flag(name: str, default: str = "", path: Path | None = None) -> str:
    val = default
    for line in _lines(path or paths.pp_env()):
        m = re.match(rf"^{re.escape(name)}=(?:\"([^\"]*)\"|'([^']*)'|([^\s#]+))", line.strip())
        if m:
            val = next(g for g in m.groups() if g is not None)
    return val


def write_env_flag(name: str, value: str, quoted: bool = False, path: Path | None = None) -> None:
    p = path or paths.pp_env()
    rendered = f'{name}="{value}"\n' if (quoted or " " in value) else f"{name}={value}\n"
    out, found = [], False
    for line in _lines(p):
        if re.match(rf"^{re.escape(name)}=", line.strip()):
            out.append(rendered)
            found = True
        else:
            out.append(line)
    if not found:
        if out and not out[-1].endswith("\n"):
            out[-1] += "\n"
        out.append(rendered)
    _atomic_write(p, "".join(out))


def configured_secret_keys(path: Path | None = None) -> set[str]:
    keys = set()
    for line in _lines(path or paths.secrets_env()):
        m = re.match(r"^([A-Z0-9_]+)\s*=\s*\S+", line.strip())
        if m:
            keys.add(m.group(1))
    return keys


def write_secret_key(name: str, value: str, path: Path | None = None) -> None:
    p = path or paths.secrets_env()
    val = value.strip()
    out, found = [], False
    for line in _lines(p):
        if re.match(rf"^{re.escape(name)}\s*=", line.strip()):
            if val and not found:
                out.append(f'{name}="{val}"\n')
                found = True
            continue
        out.append(line)
    if val and not found:
        if out and not out[-1].endswith("\n"):
            out[-1] += "\n"
        out.append(f'{name}="{val}"\n')
    _atomic_write(p, "".join(out), mode=0o600)


_SECTION = re.compile(r"^\[([^\]]+)\]$")


def _read_toml_value(section: str, key: str, value_re: str, path: Path | None) -> str | None:
    cur, val = "", None
    for line in _lines(path or paths.config_toml()):
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        sm = _SECTION.match(s)
        if sm:
            cur = sm.group(1).strip()
            continue
        if cur == section:
            km = re.match(rf"^{re.escape(key)}\s*=\s*{value_re}", s)
            if km:
                val = km.group(1)
    return val


def _write_toml_value(section: str, key: str, value_re: str, rendered: str, path: Path | None) -> bool:
    p = path or paths.config_toml()
    if not p.exists():
        return False
    lines = _lines(p)
    cur, hit, sec_end = "", -1, -1
    for i, line in enumerate(lines):
        s = line.strip()
        sm = _SECTION.match(s)
        if sm:
            if cur == section and sec_end == -1:
                sec_end = i
            cur = sm.group(1).strip()
            continue
        if cur == section and re.match(rf"^{re.escape(key)}\s*=\s*{value_re}", s):
            hit = i
    if hit >= 0:
        lines[hit] = re.sub(rf"^(\s*{re.escape(key)}\s*=\s*){value_re}",
                            lambda m: m.group(1) + rendered, lines[hit])
    elif section == "":
        first = next((i for i, ln in enumerate(lines) if _SECTION.match(ln.strip())), len(lines))
        lines.insert(first, f"{key} = {rendered}\n")
    elif sec_end >= 0:
        lines.insert(sec_end, f"{key} = {rendered}\n")
    elif cur == section:
        if lines and not lines[-1].endswith("\n"):
            lines[-1] += "\n"
        lines.append(f"{key} = {rendered}\n")
    else:
        if lines and not lines[-1].endswith("\n"):
            lines[-1] += "\n"
        lines.append(f"\n[{section}]\n{key} = {rendered}\n")
    _atomic_write(p, "".join(lines))
    return True


def read_toml_bool(section: str, key: str, default: bool = False, path: Path | None = None) -> bool:
    v = _read_toml_value(section, key, r"(true|false)\b", path)
    return default if v is None else v == "true"


def write_toml_bool(section: str, key: str, value: bool, path: Path | None = None) -> bool:
    return _write_toml_value(section, key, r"(true|false)\b", "true" if value else "false", path)


def read_toml_str(section: str, key: str, default: str = "", path: Path | None = None) -> str:
    v = _read_toml_value(section, key, r'"([^"]*)"', path)
    return default if v is None else v


def write_toml_str(section: str, key: str, value: str, path: Path | None = None) -> bool:
    esc = value.replace("\\", "\\\\").replace('"', '\\"')
    return _write_toml_value(section, key, r'"[^"]*"', f'"{esc}"', path)


def read_snippets_raw(path: Path | None = None) -> list[tuple[str, str]]:
    rows = []
    for line in _lines(path or paths.snippets()):
        line = line.rstrip("\n")
        if not line.strip() or line.lstrip().startswith("#") or ":" not in line:
            continue
        trig, _, val = line.partition(":")
        if trig.strip() and val.strip():
            rows.append((trig.strip(), val.strip().replace("\\n", "\n")))
    return rows


def save_snippet(trigger: str, body: str, path: Path | None = None) -> bool:
    p = path or paths.snippets()
    trig = re.sub(r"[:\n\r]+", " ", trigger).strip()
    enc = body.strip().replace("\r\n", "\n").replace("\n", "\\n")
    if not trig or not enc:
        return False
    new_line = f"{trig}: {enc}\n"
    replaced, out = False, []
    for line in _lines(p):
        if not line.lstrip().startswith("#") and ":" in line:
            t, _, _ = line.partition(":")
            if t.strip().lower() == trig.lower():
                if not replaced:
                    out.append(new_line)
                    replaced = True
                continue
        out.append(line)
    if not replaced:
        if out and not out[-1].endswith("\n"):
            out[-1] += "\n"
        out.append(new_line)
    _atomic_write(p, "".join(out))
    return True


def delete_snippet(trigger: str, path: Path | None = None) -> str | None:
    p = path or paths.snippets()
    want = trigger.strip().lower()
    out, old_body = [], None
    for line in _lines(p):
        if not line.lstrip().startswith("#") and ":" in line:
            t, _, v = line.partition(":")
            if t.strip().lower() == want and old_body is None:
                old_body = v.strip().replace("\\n", "\n")
                continue
        out.append(line)
    if old_body is not None:
        _atomic_write(p, "".join(out))
    return old_body


def read_vocab_entries(scope: str = "", path: Path | None = None) -> list[str]:
    import voxtype_learn as learn
    p = path or paths.vocab()
    if not scope and p != learn.VOCAB_FILE:
        return [ln.split("#", 1)[0].strip() for ln in _lines(p) if ln.split("#", 1)[0].strip()]
    return learn.read_vocab(scope)


def add_vocab_term(term: str, scope: str = "", path: Path | None = None) -> bool:
    import voxtype_learn as learn
    p = path or paths.vocab()
    if not scope and p != learn.VOCAB_FILE:
        learn.VOCAB_FILE = p
    return learn.add_vocab_term(term, scope=scope, sync_parakeet=True)


def remove_vocab_term(term: str, scope: str = "", path: Path | None = None) -> bool:
    import voxtype_learn as learn
    p = path or paths.vocab()
    if not scope and p != learn.VOCAB_FILE:
        learn.VOCAB_FILE = p
    return learn.remove_vocab_term(term, scope=scope, sync_parakeet=True)


def read_sounds_like(path: Path | None = None) -> list[tuple[str, tuple[str, ...]]]:
    import shuush_sounds_like as sl
    return [(r.term, r.phrases) for r in sl.load(path or paths.sounds_like())]


def add_sounds_like(term: str, phrases: str, path: Path | None = None) -> tuple[list[str], list[tuple[str, str]]]:
    """Added phrases, and the refused ones with why."""
    import shuush_sounds_like as sl
    return sl.add(term, phrases, path or paths.sounds_like())


def remove_sounds_like(term: str, phrase: str = "", path: Path | None = None) -> tuple[str, ...]:
    """The phrases removed (all of the term's without `phrase`)."""
    import shuush_sounds_like as sl
    gone = sl.remove(term, phrase, path or paths.sounds_like())
    return gone.phrases if gone else ()


def available_profiles(config_path: Path | None = None) -> list[str]:
    """Cleanup profiles from config.toml, always starting with 'default'."""
    cfg = config_path or paths.config_toml()
    profiles = ["default"]
    try:
        data = tomllib.loads(cfg.read_text(encoding="utf-8", errors="replace"))
        raw = data.get("profiles")
        if isinstance(raw, dict):
            for name in raw:
                if isinstance(name, str) and name.strip() and name not in profiles:
                    profiles.append(name.strip())
    except (OSError, tomllib.TOMLDecodeError):
        pass
    if len(profiles) == 1:
        profiles.extend(["terminal", "chat"])
    return profiles


def daemon_status(rt: Path | None = None) -> tuple[bool, str]:
    st = "unknown"
    try:
        active = subprocess.run(["systemctl", "--user", "is-active", "voxtype.service"],
                                capture_output=True, text=True, timeout=1).stdout.strip()
        if active == "active":
            return True, "active"
        if active:
            st = active
    except (OSError, subprocess.SubprocessError):
        pass
    pid_file = (rt or paths.rt()) / "pid"
    try:
        os.kill(int(pid_file.read_text(encoding="utf-8").strip()), 0)
        return True, "running"
    except (ValueError, OSError):
        pass
    return False, st


def a11y_enabled() -> bool:
    try:
        out = subprocess.check_output(
            ["busctl", "--user", "get-property", "org.a11y.Bus", "/org/a11y/bus", "org.a11y.Status", "IsEnabled"],
            text=True, timeout=1)
        return "true" in out.lower()
    except (OSError, subprocess.SubprocessError):
        return False


def gpu_present() -> str:
    if shutil.which("nvidia-smi"):
        return "NVIDIA / CUDA"
    if Path("/dev/kfd").exists():
        return "AMD / ROCm·Vulkan"
    if any(Path("/dev/dri").glob("renderD*")):
        return "Vulkan / iGPU"
    return ""


def engine_backend(rt: Path | None = None) -> str:
    try:
        return ((rt or paths.rt()) / "engine_backend").read_text(encoding="utf-8").strip()
    except OSError:
        return ""
