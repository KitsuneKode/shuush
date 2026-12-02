"""At a terminal's shell, a short take that sounds like an installed command becomes it.

Ghostty's class is "com.mitchellh.ghostty": the toggle and the cleanup took only "ghostty" as a
terminal, so its takes were cleaned as plain text and "neofetch" stayed "New fetch".
"""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "libexec"))

import shuush_cmdfix as C  # noqa: E402
import test_dictation_pass as base  # noqa: E402

PP = ROOT / "libexec/voxtype-postprocess.sh"
SHELL_PROMPT = {"password": False, "private": False, "why": "terminal prompt", "screen": "~ ❯ "}
NAMES = {"neofetch", "lazygit", "btop", "git", "make", "ls", "htop", "nvim"}


def test_heard_commands_become_the_installed_one():
    assert C.fix("New fetch", NAMES) == "neofetch"
    assert C.fix("Neo Fetch", NAMES) == "neofetch"
    assert C.fix("Lazy git", NAMES) == "lazygit"
    assert C.fix("Btop.", NAMES) == "btop"


def test_sentences_real_commands_and_far_guesses_stay_as_heard():
    assert C.fix("git status", NAMES) is None
    assert C.fix("make it better", NAMES) is None
    assert C.fix("So if you see this, what do we do?", NAMES) is None
    assert C.fix("New batch", NAMES) is None
    assert C.fix("neofetch", NAMES) is None
    assert C.fix("one two three four five", NAMES) is None


def test_two_equally_close_commands_are_not_guessed():
    assert C.fix("New fetch", {"neofetch", "newfetca"}) is None


def test_only_a_terminals_shell_counts():
    assert C.is_shell("com.mitchellh.ghostty", "~")
    assert C.is_shell("kitty", "zsh")
    assert C.is_shell("float-term", "~/Projects")
    assert not C.is_shell("kitty", "✳ Claude Code")
    assert not C.is_shell("com.t3tools.t3code", "T3 Code")
    assert not C.is_shell("firefox", "neofetch - Search")


def test_history_first_words_count_as_commands(tmp_path):
    hist = tmp_path / "zsh_history"
    hist.write_text(": 1796000000:0;myscript --flag\n: 1796000001:0;fastfetch\nplain-command arg\n")
    assert C.history_commands(str(hist)) == {"myscript", "fastfetch", "plain-command"}


def _pp(tmp_path, raw, cls, title="~"):
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir(exist_ok=True)
    base._write_exec(fake_bin / "neofetch", "#!/bin/sh\n")
    proc, _, _, _ = base._run_pp_script(
        PP, tmp_path, raw, "default",
        target_win={"address": "0x1", "class": cls, "title": title, "pid": 0},
        screen_ctx=SHELL_PROMPT,
        extra_env={"HISTFILE": str(tmp_path / "no-history")},
    )
    return proc


def test_ghostty_takes_go_through_the_terminal_cleanup(tmp_path):
    proc = _pp(tmp_path, "New fetch", "com.mitchellh.ghostty")
    assert proc.stdout.strip() == "neofetch", proc.stderr[-800:]


def test_an_agent_in_a_terminal_keeps_its_words(tmp_path):
    proc = _pp(tmp_path, "New fetch", "kitty", "✳ Claude Code")
    assert proc.stdout.strip() != "neofetch"


def test_the_command_fix_can_be_turned_off(tmp_path):
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir(exist_ok=True)
    base._write_exec(fake_bin / "neofetch", "#!/bin/sh\n")
    proc, _, _, _ = base._run_pp_script(
        PP, tmp_path, "New fetch", "default",
        target_win={"address": "0x1", "class": "com.mitchellh.ghostty", "title": "~", "pid": 0},
        screen_ctx=SHELL_PROMPT,
        extra_env={"HISTFILE": str(tmp_path / "no-history"), "PP_TERMINAL_COMMANDS": "0"},
    )
    assert proc.stdout.strip() != "neofetch"


def test_the_toggle_takes_flatpak_style_terminal_ids_as_terminals():
    src = (ROOT / "libexec/voxtype-toggle.sh").read_text()
    case = next(line for line in src.splitlines() if "ghostty|" in line and "profile" not in line)
    for pattern in ("*.ghostty", "*.wezterm", "*-term"):
        assert pattern in case
    for cls, want in (("com.mitchellh.ghostty", True), ("org.wezfurlong.wezterm", True), ("float-term", True),
                      ("com.t3tools.t3code", False)):
        out = subprocess.run(["bash", "-c", f'case "$1" in {case.strip().rstrip(")")}) echo yes ;; *) echo no ;; esac',
                              "_", cls], capture_output=True, text=True).stdout.strip()
        assert (out == "yes") == want, cls
