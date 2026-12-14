import json
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "bin/shuush"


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
    assert [json.loads(line) for line in path.read_text().splitlines()] == [private, edit]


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
