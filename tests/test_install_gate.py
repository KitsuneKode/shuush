"""install.sh runs the tests first and installs nothing when one fails; --check only runs them."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def source_tree(tmp_path, test_body):
    src = tmp_path / "src"
    (src / "tests/hud").mkdir(parents=True)
    shutil.copy(ROOT / "install.sh", src / "install.sh")
    (src / "tests/hud/ok.test.mjs").write_text('import { test, expect } from "bun:test";\ntest("ok", () => expect(1).toBe(1));\n')
    (src / "tests/test_one.py").write_text(test_body)
    return src


def install(src, tmp_path, *args, **env):
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    full = {**os.environ, "HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config"), "XDG_DATA_HOME": str(home / ".local/share"),
            "SHUUSH_PREFIX": str(home / "prefix"), "SHUUSH_BIN_DIR": str(home / "bin"), **env}
    return subprocess.run(["bash", str(src / "install.sh"), *args], capture_output=True, text=True, env=full, timeout=120)


@pytest.mark.skipif(not shutil.which("bun"), reason="needs bun")
def test_a_failing_test_installs_nothing_and_names_the_test(tmp_path):
    src = source_tree(tmp_path, "def test_broken():\n    assert 1 == 2\n")
    r = install(src, tmp_path)
    assert r.returncode == 1
    assert "FAILED tests/test_one.py::test_broken" in r.stdout
    assert "Not installed" in r.stderr
    assert not (tmp_path / "home/prefix").exists() and not (tmp_path / "home/bin").exists()


@pytest.mark.skipif(not shutil.which("bun"), reason="needs bun")
def test_check_runs_the_tests_and_installs_nothing(tmp_path):
    src = source_tree(tmp_path, "def test_fine():\n    assert True\n")
    r = install(src, tmp_path, "--check")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "Checks passed" in r.stdout
    assert not (tmp_path / "home/prefix").exists()


def test_the_escape_skips_the_tests():
    text = (ROOT / "install.sh").read_text()
    gate = text.index('[ "${SHUUSH_INSTALL_SKIP_TESTS:-0}" != 1 ] && ! verify')
    assert gate < text.index('mkdir -p "$PREFIX/bin"')
