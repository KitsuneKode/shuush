"""A take dictated into any terminal gets its shell's folder, branch, file and script names and recent
command names as context (Ghostty's screen can't be read at all). Never command arguments."""
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "libexec"))

import shuush_shell_ctx as S  # noqa: E402


def project(tmp_path: Path) -> Path:
    p = tmp_path / "proj"
    (p / "src").mkdir(parents=True)
    (p / ".git").mkdir()
    (p / ".git" / "HEAD").write_text("ref: refs/heads/feat/voice-commands\n")
    (p / "README.md").write_text("x")
    (p / ".env").write_text("SECRET=1")
    (p / "package.json").write_text(json.dumps({"scripts": {"dev": "vite", "test:unit": "bun test"}}))
    (p / "Makefile").write_text("build:\n\tcc x\nVAR := 1\ninstall: build\n")
    (p / "justfile").write_text("deploy target:\n  echo\n")
    return p


def test_the_shells_folder_branch_files_and_scripts(tmp_path):
    p = project(tmp_path)
    hist = tmp_path / "hist"
    hist.write_text(": 1796000000:0;git push origin --force\n: 1796000001:0;export TOKEN=abc123\n"
                    ": 1796000002:0;neofetch\n")
    text = S.describe(str(p), history=str(hist))
    assert "(git branch voice-commands)" in text
    assert "files here: package.json README.md src/" in text or "files here: justfile Makefile package.json" in text
    assert ".env" not in text, "hidden files stay out"
    assert "project scripts: dev test:unit build install deploy" in text
    assert "recent commands: neofetch git" in text
    for secret in ("origin", "--force", "TOKEN", "abc123"):
        assert secret not in text, "a command's arguments never leave the history"


def test_a_worktree_branch_is_read_through_its_gitdir_file(tmp_path):
    real = tmp_path / "repo" / ".git" / "worktrees" / "wt"
    real.mkdir(parents=True)
    (real / "HEAD").write_text("ref: refs/heads/fix/terminal\n")
    wt = tmp_path / "wt"
    wt.mkdir()
    (wt / ".git").write_text(f"gitdir: {real}\n")
    assert S.git_branch(str(wt)) == "terminal"


def test_fish_history_is_read_too(tmp_path):
    hist = tmp_path / "fish_history"
    hist.write_text("- cmd: lazygit\n  when: 1796000000\n- cmd: btop --tree\n  when: 1796000001\n")
    assert S.recent_commands(str(hist)) == ["btop", "lazygit"]


def test_the_shell_is_found_under_the_terminal_process():
    kids = {10: [11, 12], 11: [13], 12: [14]}
    comms = {11: "ghostty-helper", 12: "zsh", 13: "bash", 14: "nvim"}
    real_read = S._read
    try:
        S._read = lambda path: comms.get(int(path.split("/")[2]), "") + "\n" if path.endswith("/comm") else ""
        assert sorted(S.shells_under(10, kids)) == [12, 13], "the shells, not what runs in them"
    finally:
        S._read = real_read


def test_no_shell_means_no_context():
    assert S.main(["x", str(2 ** 22 + 7)]) == 1
    assert S.main(["x", "not-a-pid"]) == 1


def test_home_is_shown_as_tilde(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "code").mkdir()
    assert S.describe(str(tmp_path / "code"), history=os.devnull).startswith("shell folder: ~/code")


def test_vocabulary_terms_are_names_without_extensions_and_no_arguments(tmp_path):
    p = project(tmp_path)
    hist = tmp_path / "hist"
    hist.write_text(": 1796000000:0;lazygit --path /secret/place\n")
    t = S.terms(str(p), history=str(hist))
    assert t[0] == "lazygit"
    for want in ("dev", "test:unit", "voice", "commands", "README", "package", "src"):
        assert want in t, want
    assert "/secret/place" not in t and "--path" not in t
    assert all(3 <= len(w) <= 30 for w in t)


def test_terms_mode_prints_an_empty_list_without_a_shell(capsys):
    assert S.main(["x", "--terms", str(2 ** 22 + 7)]) == 1
    assert capsys.readouterr().out.strip() == "[]"
