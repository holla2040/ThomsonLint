"""The path-scoped rules in .claude/rules/ load only for the files their
``paths:`` names (CLAUDE.md, "Keep the rules' paths: up to date"): every
tool, root script, test and doc must be named by a rule, the add-kb-content
skill or a listed exception, and no rule may load during a review."""
import re
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
RULES = REPO / ".claude" / "rules"
SKILL = REPO / ".claude" / "skills" / "add-kb-content" / "SKILL.md"

# Files a review reads (docs/REVIEWER_INSTRUCTIONS.md sends the reviewer to
# them): a rule matching one would load framework detail into every review.
REVIEW_READS = [
    "docs/REVIEWER_INSTRUCTIONS.md",
    "docs/AI_Hardware_Design_Review_KnowledgeBase.md",
    "ontology/ontology.json",
    "examples/examples.json",
    "tests/findings_schema.json",
    "tests/sample_findings.json",
    "exports/Demo/Demo-thomson-export-sch.json",
    "exports/Demo/Demo-img-sch-p1.png",
    "exports/_shared/datasheets/x.pdf",
    "exports/_shared/copper.json",
]

# Knowledge-base files: the add-kb-content skill covers them, and names them.
IN_THE_SKILL = {"tools/yt-transcript.py", "tests/test_eseries_kb.py"}

# Docs no rule needs, with the reason.
NO_RULE = {
    "docs/Multi_Agent_Reasoning_Spec.md": "design spec for a future architecture; no code yet",
    "docs/Future_Direction_and_Roadmap.md": "roadmap for people, not working detail",
    "README.md": "the user's guide; every rule's area points into it",
    "TODO.md": "the backlog, read when planning, not when editing an area",
    "CLAUDE.md": "always loaded",
}

# The tests rule names every test; a test must also be in its area's rule.
CATCH_ALL = "tests/**/*.py"


def _glob_re(glob: str) -> re.Pattern:
    """A ``paths:`` glob, read the stricter way: a pattern without ``/``
    matches at any depth (as in .gitignore), a leading ``/`` ties it to the
    repo root, ``**`` spans folders, ``*`` and ``?`` stay within one,
    ``{a,b}`` is either, ``[!a]`` is anything but."""
    if "/" not in glob.rstrip("/"):
        prefix = "(?:.*/)?"
    else:
        prefix, glob = "", glob.lstrip("/")
    return re.compile(prefix + _glob_body(glob) + r"\Z")


def _glob_body(glob: str) -> str:
    out, i = "", 0
    while i < len(glob):
        if glob.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif glob.startswith("**", i):
            out, i = out + ".*", i + 2
        elif glob[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif glob[i] == "?":
            out, i = out + "[^/]", i + 1
        elif glob[i] == "{":
            end = glob.index("}", i)
            out += "(?:" + "|".join(_glob_body(a) for a in glob[i + 1:end].split(",")) + ")"
            i = end + 1
        elif glob[i] == "[":
            end = glob.index("]", i + 2)
            body = glob[i + 1:end]
            out += "[" + ("^" + body[1:] if body.startswith("!") else body) + "]"
            i = end + 1
        else:
            out, i = out + re.escape(glob[i]), i + 1
    return out


def _globs(front: str) -> list[str]:
    """``paths:`` as a YAML list, or as one comma-separated string."""
    m = re.search(r"^paths:[ \t]*(.*)$", front, re.M)
    assert m, "no paths:"
    if m.group(1).strip():
        return [g.strip().strip("\"'") for g in m.group(1).split(",") if g.strip().strip("\"'")]
    globs = []
    for line in front[m.end():].lstrip("\n").split("\n"):
        if not line.startswith((" ", "\t")):
            break                       # the next key: its list is not paths
        item = re.match(r"[ \t]+-[ \t]*(.+?)[ \t]*$", line)
        if item:
            globs.append(item.group(1).strip("\"'"))
    return globs


def _rules() -> dict[str, list[tuple[str, re.Pattern]]]:
    rules = {}
    for f in sorted(RULES.glob("*.md")):
        text = f.read_text(encoding="utf-8")
        assert text.startswith("---\n"), f"{f.name}: no frontmatter, so it loads in every session"
        globs = _globs(text.split("---\n", 2)[1])
        assert globs, f"{f.name}: no paths:, so it loads in every session"
        rules[f.name] = [(g, _glob_re(g)) for g in globs]
    return rules


def _matching(path: str, rules, skip=()) -> list[str]:
    return [name for name, pats in rules.items()
            if any(p.match(path) for g, p in pats if g not in skip)]


def _repo_files() -> list[str]:
    """The repo's files as git sees them (tracked, or new and not ignored), so a
    leftover or a second checkout under the tree can't hide a stale glob."""
    try:
        out = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard"],
                             cwd=REPO, capture_output=True, text=True, check=True).stdout
        return [f for f in out.splitlines() if (REPO / f).is_file()]
    except (OSError, subprocess.CalledProcessError):
        return [p.relative_to(REPO).as_posix() for p in REPO.rglob("*")
                if p.is_file() and not any(part in (".git", ".venv", "exports", "node_modules")
                                           for part in p.relative_to(REPO).parts)]


def _files(*patterns: str) -> list[str]:
    return sorted({p.relative_to(REPO).as_posix() for pattern in patterns
                   for p in REPO.glob(pattern) if p.is_file()})


def test_every_tool_test_and_doc_is_named_somewhere():
    rules = _rules()
    files = _files("tools/*.py", "tools/*.ulp", "*.py", "*.sh", "*.md", "tests/*.py",
                   "tests/*.json", "tests/fixtures/**/*", "docs/*.md", ".claude/commands/*.md",
                   ".github/**/*")
    missing = [f for f in files
               if f not in IN_THE_SKILL and f not in NO_RULE and f not in REVIEW_READS
               and not _matching(f, rules, skip=(CATCH_ALL,))]
    assert not missing, (
        "name these in the paths: of the .claude/rules/ file for their area (a test in its "
        "area's rule, not only tests-ci.md); a knowledge-base file goes in the add-kb-content "
        "skill and IN_THE_SKILL instead (CLAUDE.md, \"Keep the rules' paths: up to date\"): "
        f"{missing}")
    skill = SKILL.read_text(encoding="utf-8")
    assert all(f in skill for f in IN_THE_SKILL), "the skill must name its files"


def test_no_rule_loads_during_a_review():
    rules = _rules()
    hits = {f: _matching(f, rules) for f in REVIEW_READS}
    assert not any(hits.values()), {f: r for f, r in hits.items() if r}


def test_every_rule_glob_still_names_a_file():
    """A glob left behind by a rename covers nothing."""
    files = _repo_files()
    stale = [f"{name}: {g}" for name, pats in _rules().items()
             for g, p in pats if not any(p.match(f) for f in files)]
    assert not stale, stale


def test_the_exception_lists_are_current():
    for f in list(IN_THE_SKILL) + list(NO_RULE):
        assert (REPO / f).is_file(), f"{f} no longer exists: take it off the list"


def test_globs_are_read_as_claude_code_reads_them():
    assert _glob_re("tests/**/*.py").match("tests/test_x.py")
    assert _glob_re("tests/**/*.py").match("tests/sub/test_x.py")
    assert not _glob_re("tests/**/*.py").match("tests/findings_schema.json")
    assert not _glob_re("tools/*.ulp").match("tools/sub/x.ulp")
    assert _glob_re("requirements.txt").match("sub/requirements.txt")   # any depth
    assert _glob_re("*.md").match("docs/REVIEWER_INSTRUCTIONS.md")
    assert not _glob_re("/*.md").match("docs/REVIEWER_INSTRUCTIONS.md")  # root only
    assert _glob_re("/*.md").match("README.md")
    assert _glob_re("tools/*.{py,ulp}").match("tools/x.ulp")
    assert _glob_re("tests/test_[ab].py").match("tests/test_a.py")
    assert _globs('paths: "tools/a.py, tests/**/*.py"\n') == ["tools/a.py", "tests/**/*.py"]
    assert _globs('paths:\n  - "tools/a.py"\n  - tests/b.py\n') == ["tools/a.py", "tests/b.py"]
    assert _globs('paths: "a.py", "b.py"\n') == ["a.py", "b.py"]
    assert _globs('paths:\n  - a.py\nother:\n  - b.py\n') == ["a.py"]
    assert _glob_re("tools/{*.py,*.ulp}").match("tools/x.ulp")
    assert not _glob_re("tools/{*.py,*.ulp}").match("tools/*.ulp_")
    assert not _glob_re("tests/test_[!a].py").match("tests/test_a.py")
    assert _glob_re("tests/test_[!a].py").match("tests/test_b.py")
