"""The switch that makes a missing tool fail a run (tests/conftest.py)."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize("required, failed, skipped", [("1", 1, 1), ("", 0, 2)])
def test_a_missing_tool_fails_only_when_tools_are_required(tmp_path, required, failed, skipped):
    shutil.copy2(Path(__file__).parent / "conftest.py", tmp_path / "conftest.py")
    (tmp_path / "test_x.py").write_text(
        "import pytest\n"
        "def test_tool(): pytest.skip('node not installed')\n"
        "@pytest.mark.platform_only\n"
        "def test_other_platform(): pytest.skip('Windows only')\n"
        "@pytest.mark.xfail(strict=True)\n"
        "def test_known(): assert False\n", encoding="utf-8")
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(tmp_path)],
                       capture_output=True, text=True, cwd=tmp_path,
                       env=dict(os.environ, THOMSONLINT_REQUIRE_TOOLS=required))
    tally = f"{failed} failed, " if failed else ""
    assert f"{tally}{skipped} skipped, 1 xfailed" in r.stdout, r.stdout
    assert ("node not installed" in r.stdout) is bool(failed)
