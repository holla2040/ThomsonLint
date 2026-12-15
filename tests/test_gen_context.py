"""gen_context.sh and tools/gen_context.py, run for real on the same inputs."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from staging import stage_repo


def find_bash():
    """bash, but not Windows' own bash.exe, which starts WSL."""
    if os.name != "nt":
        return shutil.which("bash")
    git = shutil.which("git")
    for root in ([Path(git).parents[1], Path(git).parents[2]] if git else []) + [
            Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git"]:
        if (root / "bin" / "bash.exe").is_file():
            return str(root / "bin" / "bash.exe")
    return None


BASH = find_bash()


@pytest.mark.skipif(not BASH, reason="gen_context.sh needs bash")
def test_both_context_generators_agree(tmp_path):
    stage_repo(tmp_path)
    # Not the committed inputs: both must read the files, not a copy.
    doc = tmp_path / "docs/REVIEWER_INSTRUCTIONS.md"
    doc.write_bytes("Maß $HOME `x` \\ 'q'\nno newline at end".encode("utf-8"))
    sh = subprocess.run([BASH, "./gen_context.sh"], cwd=tmp_path, capture_output=True)
    assert sh.returncode == 0, sh.stderr
    for cli in (["-o", "out.txt"], []):
        py = subprocess.run([sys.executable, "tools/gen_context.py", *cli], cwd=tmp_path,
                            capture_output=True)
        assert py.returncode == 0, py.stderr
        got = (tmp_path / "out.txt").read_bytes() if cli else py.stdout
        assert got == sh.stdout and got.startswith("Maß $HOME".encode("utf-8"))
    doc.unlink()
    py = subprocess.run([sys.executable, "tools/gen_context.py"], cwd=tmp_path, capture_output=True)
    assert py.returncode == 1 and b"REVIEWER_INSTRUCTIONS" in py.stderr and not py.stdout
