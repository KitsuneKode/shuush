"""Exercise the installed CLI without starting GTK or touching the desktop."""
import json
import re
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def cli(path, *args):
    result = subprocess.run([path, *args], env={"HOME": str(path.parent), "PATH": "/usr/bin:/bin"},
                            capture_output=True, text=True, timeout=5, check=True)
    assert not result.stderr
    return result.stdout


def test_version_from_checkout_and_installer(tmp_path):
    version = cli(ROOT / "bin/shuush", "--version")
    assert re.fullmatch(r"shuush [0-9.]+\+[a-z0-9]+\n", version)
    assert cli(ROOT / "bin/shuush", "-V") == version
    (tmp_path / "libexec").mkdir()
    (tmp_path / "bin").mkdir()
    script = tmp_path / "bin/shuush"
    shutil.copy(ROOT / "bin/shuush", script)
    (tmp_path / "install.json").write_text(json.dumps({"commit": "123abcd" + "0" * 33, "commit_date": "2026-12-17T12:00:00Z"}))
    assert cli(script, "-V") == "shuush 2026.12.17+123abcd\n"


def test_package_ships_studio_and_prefers_its_helpers(tmp_path):
    recipe = ROOT / "packaging/aur/shuush-git/PKGBUILD"
    (tmp_path / "shuush-git").symlink_to(ROOT)
    pkg = tmp_path / "package"
    # Stub the compiler and source revision so this works in a source archive too.
    subprocess.run(["bash", "-ec", '''
        source "$1"
        srcdir=$2
        pkgdir=$3
        git() { echo 2026-12-18+abc1234; }
        rustc() { :; }
        package
    ''', "package", recipe, tmp_path, pkg], check=True, timeout=30,
                   env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"})
    prefix = pkg / "usr"
    script = prefix / "bin/shuush"
    (prefix / "libexec").mkdir()
    installed = prefix / "lib/shuush/libexec"
    modules = {p.relative_to(ROOT / "libexec") for p in (ROOT / "libexec/studio").rglob("*.py")}
    assert modules and modules == {p.relative_to(installed) for p in (installed / "studio").rglob("*.py")}
    assert cli(script, "--version") == "shuush 2026.12.18+abc1234\n"
    assert cli(script, "history", "list") == "[]"
    shutil.move(installed, prefix / "share/shuush/libexec")
    assert cli(script, "history", "list") == "[]"
