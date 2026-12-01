"""libexec/*.sh under shellcheck (warning and error severity): no finding beyond tests/shellcheck-baseline.json.

The baseline holds the findings of 2026-12-01 per file and SC code; a script absent from it may have none.
Fix a real finding; mark a false one with `# shellcheck disable=SCnnnn` on the line above it. When a fix
lowers a count, lower it in the baseline too, so it can't come back."""
import json
import shutil
import subprocess
from collections import Counter
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
BASELINE = ROOT / "tests/shellcheck-baseline.json"


@pytest.mark.skipif(not shutil.which("shellcheck"), reason="needs shellcheck")
def test_no_new_shellcheck_findings_in_libexec():
    files = sorted(str(p.relative_to(ROOT)) for p in (ROOT / "libexec").glob("*.sh"))
    r = subprocess.run(["shellcheck", "-S", "warning", "-f", "json1", *files], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode in (0, 1), r.stderr
    found = json.loads(r.stdout)["comments"]
    counts = Counter((c["file"], f"SC{c['code']}") for c in found)
    base = json.loads(BASELINE.read_text())
    new = [f"{c['file']}:{c['line']}: SC{c['code']} {c['message']}" for c in found
           if counts[(c["file"], f"SC{c['code']}")] > base.get(c["file"], {}).get(f"SC{c['code']}", 0)]
    assert not new, "shellcheck findings beyond tests/shellcheck-baseline.json:\n" + "\n".join(new)
