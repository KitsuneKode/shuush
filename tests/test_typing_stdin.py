"""Dictated words reach the typing tool on stdin, never in its argv (audit 2026-11-29, B5)."""
import json
import sys

from test_dictation_pass import LIBEXEC

sys.path.insert(0, str(LIBEXEC))


# ── B5: words never go on a command line ─────────────────────────────────────────


def test_typed_words_go_on_stdin_never_argv(tmp_path, monkeypatch):
    import shuush_deliver as dl
    log = tmp_path / "log.jsonl"
    bins = tmp_path / "bin"
    bins.mkdir()
    for tool in ("wtype", "ydotool", "dotool"):
        p = bins / tool
        p.write_text(f"#!{sys.executable}\nimport json, sys\n"
                     f"open({str(log)!r}, 'a').write(json.dumps({{'tool': {tool!r}, 'argv': sys.argv[1:], "
                     "'stdin': sys.stdin.read()}) + '\\n')\n")
        p.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bins}:/usr/bin:/bin")
    secret = "my secret words\nsecond line"
    for driver in ("wtype", "ydotool", "dotool"):
        ok, err = dl.type_text(secret, {"SHUUSH_TYPE_DRIVER": driver})
        assert ok, err
    rows = [json.loads(l) for l in log.read_text().splitlines()]
    assert [r["tool"] for r in rows] == ["wtype", "ydotool", "dotool"]
    for r in rows:
        assert not any("secret" in a for a in r["argv"]), r
    assert rows[0]["stdin"] == secret and rows[0]["argv"] == ["-"]
    assert rows[1]["stdin"] == secret and rows[1]["argv"][-2:] == ["--file", "-"]
    assert rows[2]["stdin"] == "type my secret words\nkey enter\ntype second line\n"


def test_a_line_break_in_dictated_words_is_never_a_dotool_command():
    import shuush_deliver as dl
    assert dl.dotool_script("hi\nkey super+l") == "type hi\nkey enter\ntype key super+l\n"
