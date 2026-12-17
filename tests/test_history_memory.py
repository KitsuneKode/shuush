import json
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "bin/shuush"
sys.path.insert(0, str(ROOT / "libexec"))


def box(tmp_path):
    path = tmp_path / "state/voxtype/history.jsonl"
    path.parent.mkdir(parents=True)
    config = tmp_path / "config/voxtype"
    config.mkdir(parents=True)
    cmds = tmp_path / "bin"
    cmds.mkdir()
    env = {"HOME": str(tmp_path), "XDG_STATE_HOME": str(path.parent.parent),
           "XDG_CONFIG_HOME": str(config.parent), "XDG_RUNTIME_DIR": str(tmp_path / "runtime"),
           "PATH": f"{cmds}:/usr/bin:/bin", "PP_FORMAT": "0"}
    return path, config, cmds, env


def write_rows(path, rows):
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))


def run(env, *args):
    return subprocess.run([CLI, *args], env=env, capture_output=True, text=True, timeout=15)


def stub(path, code):
    path.write_text("#!/bin/sh\n" + code)
    path.chmod(0o755)


def test_dictation_actions_keep_legacy_identity_and_exclude_private_rows(tmp_path):
    path, _, cmds, env = box(tmp_path)
    draft = {"ts": "2026-01-01T00:00:00Z", "raw": "sample words", "clean": "Sample words.", "via": "passthrough"}
    private = {"via": "private", "raw": "synthetic private"}
    edit = {"mode": "command", "clean": "synthetic edit"}
    write_rows(path, [draft, private, edit])
    clip = tmp_path / "fake-clip"
    stub(cmds / "wl-copy", f'[ "$*" = "--sensitive --type text/plain" ] && cat > "{clip}"\n')
    item, = json.loads(run(env, "history", "list").stdout)
    assert item["retry"] and item["preview"] == draft["clean"]
    for field in ("raw", "clean"):
        result = run(env, "history", "copy", item["id"], field)
        assert result.returncode == 0 and not result.stdout
        assert clip.read_text() == draft[field]
    assert run(env, "history", "delete", "missing").returncode == 1
    assert run(env, "history", "delete", item["id"]).returncode == 0
    assert json.loads(run(env, "history", "list").stdout) == []
    write_rows(path, [draft, private, edit])
    assert run(env, "history", "clear").returncode == 0
    marker = {"history_id": item["id"], "deleted": True}
    assert [json.loads(line) for line in path.read_text().splitlines()] == [private, edit, marker]
    clip.unlink()
    assert run(env, "last").returncode == 0
    assert not clip.exists()


def test_retry_only_uses_local_provider_and_keeps_raw(tmp_path):
    path, config, cmds, env = box(tmp_path)
    row = {"history_id": "retry", "mode": "default", "raw": "repeat this this sentence",
           "clean": "repeat this this sentence", "via": "passthrough", "cleanup_reason": "budget"}
    write_rows(path, [row])
    (config / "postprocess.env").write_text("PP_ORDER=groq\nPP_LOCAL_URL=http://example.invalid\n")
    called = tmp_path / "called"
    stub(cmds / "curl", f'''
    case "$*" in *http://127.0.0.1:11434/api/generate*) ;; *) exit 9 ;; esac
    jq -e '.model == "hf.co/superwhisper/s1-mini-GGUF:Q4_K_M"' >/dev/null || exit 9
    touch "{called}"
    printf '%s' '{{"response":"Repeat this sentence."}}'
    ''')
    result = run(env, "history", "retry", "retry")
    assert result.returncode == 0 and called.exists(), result.stderr
    stored = json.loads(path.read_text())
    assert stored["clean"] == "Repeat this sentence."
    assert stored["raw"] == row["raw"] and stored["original_clean"] == row["clean"]
    assert not json.loads(run(env, "history", "list").stdout)[0]["retry"]


def test_memory_refresh_distils_before_pruning_and_context_is_local(tmp_path):
    path, config, _, env = box(tmp_path)
    now = datetime.now(timezone.utc)
    old = (now - timedelta(days=40)).isoformat()
    rows = [{"ts": old, "clean": f"Ask NovaForge about {part}", "raw": "synthetic draft"}
            for part in ("copper", "silver", "gold")]
    rows.append({"ts": now.isoformat(), "clean": "Synthetic recent words"})
    write_rows(path, rows)
    (config / "corrections.tsv").write_text("nova forge\tNovaForge\tuser\t4\n")
    (config / "postprocess.env").write_text("PP_HISTORY_RETENTION_DAYS=30\n")
    memory = config / "memory.md"
    memory.write_text("# My memory\n\n## Style\n- Prefer short paragraphs.\n")
    result = run(env, "memory", "refresh")
    assert result.returncode == 0, result.stderr
    assert json.loads(path.read_text()) == rows[-1]
    assert "- NovaForge" in memory.read_text() and "nova forge → NovaForge" in memory.read_text()
    assert "- Prefer short paragraphs." in memory.read_text()
    assert run(env, "memory", "refresh").returncode == 0
    assert "- NovaForge" in memory.read_text()

    local, cloud = tmp_path / "local.json", tmp_path / "cloud.json"
    proc = subprocess.run([CLI, "postprocess"], input="there are several issues with nova forge today",
                          env=dict(env, PP_NO_HISTORY="1", PP_DUMP_MESSAGES=str(cloud),
                                   PP_DUMP_MESSAGES_LOCAL=str(local)), capture_output=True, text=True, timeout=10)
    assert proc.returncode == 0, proc.stderr
    assert "<memory>" not in cloud.read_text()
    prompt = json.loads(local.read_text())[-1]["content"]
    assert "<memory>Spellings: NovaForge" in prompt and "Prefer short paragraphs." in prompt


def wait_for(path, expected):
    end = time.monotonic() + 4
    while time.monotonic() < end:
        if path.exists() and path.read_text() == expected:
            return
        time.sleep(0.02)
    assert path.exists() and path.read_text() == expected


def test_delete_and_clear_notify_only_verified_finder_and_persist_markers(tmp_path):
    path, _, cmds, env = box(tmp_path)
    write_rows(path, [
        {"history_id": "first", "clean": "Original content"},
        {"history_id": "first", "clean": "Revised content"},
        {"history_id": "second", "clean": "Remaining content"},
    ])
    stub(cmds / "shiori", '''
    if [ "$1" = --version ]; then echo "shiori 1.7.0"; exit 0; fi
    touch "$HOME/wrong"
    ''')
    stub(cmds / "kura", '''
    if [ "$1" = --version ]; then echo "shiori 0.1.0 (shiori-finder)"; exit 0; fi
    printf '%s\\n' "$@" >> "$HOME/log"
    ''')
    assert run(env, "history", "delete", "first").returncode == 0
    delete = "revoke-source\ndictation\n--id\nfirst\n"
    wait_for(tmp_path / "log", delete)
    assert [r["id"] for r in json.loads(run(env, "history", "list").stdout)] == ["second"]
    assert run(env, "history", "clear").returncode == 0
    wait_for(tmp_path / "log", delete + "revoke-source\ndictation\n--all\n")
    assert not (tmp_path / "wrong").exists()
    assert path.stat().st_mode & 0o777 == 0o600
    assert [json.loads(line) for line in path.read_text().splitlines()] == [
        {"history_id": "first", "deleted": True}, {"history_id": "second", "deleted": True},
    ]
    assert run(env, "history", "clear").returncode == 0
    wait_for(tmp_path / "log", delete + "revoke-source\ndictation\n--all\n" * 2)
    assert json.loads(run(env, "history", "list").stdout) == []
    stub(cmds / "wl-copy", 'touch "$HOME/copied"')
    assert run(env, "last").returncode == 0
    assert not (tmp_path / "copied").exists()


def test_legacy_take_deletion_does_not_wait_for_finder(tmp_path):
    path, _, cmds, env = box(tmp_path)
    write_rows(path, [{"take_id": "123", "clean": "Legacy words"}])
    item, = json.loads(run(env, "history", "list").stdout)
    stub(cmds / "shiori", '''
    if [ "$1" = --version ]; then echo "shiori 0.1.0 (shiori-finder)"; exit 0; fi
    while [ ! -f "$HOME/released" ]; do sleep 0.02; done
    echo "$*" > "$HOME/log"
    exit 1
    ''')
    try:
        result = subprocess.run([CLI, "history", "delete", item["id"]], env=env,
                                capture_output=True, timeout=3)
        assert result.returncode == 0 and not result.stderr
        assert json.loads(path.read_text()) == {"history_id": "123", "deleted": True}
    finally:
        (tmp_path / "released").touch()
    wait_for(tmp_path / "log", "revoke-source dictation --id 123\n")


def test_offline_revocation_prevents_stale_reclean(tmp_path):
    from voxtype_reclean import update_history_entry
    from shuush_stats import load_rows

    path, _, cmds, env = box(tmp_path)
    row = {"history_id": "offline", "raw": "Private draft", "clean": "Private draft."}
    write_rows(path, [row])
    for name in ("shiori", "kura"):
        stub(cmds / name, 'exit 1')
    assert run(env, "history", "delete", "missing").returncode == 1
    assert json.loads(path.read_text()) == row
    assert run(env, "history", "delete", row["history_id"]).returncode == 0
    assert not update_history_entry(path, row, "A stale reply")
    assert json.loads(path.read_text()) == {"history_id": "offline", "deleted": True}
    assert load_rows(path) == []
