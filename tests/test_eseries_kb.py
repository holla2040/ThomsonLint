"""KB Appendix Q: the E-series tables the reviewer must pick values from (#43)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
KB = REPO / "docs" / "AI_Hardware_Design_Review_KnowledgeBase.md"


def _series() -> dict[str, list[float]]:
    text = KB.read_text(encoding="utf-8")
    app = text[text.index("## Appendix Q: Standard Component Values (E-Series)"):]
    app = app.split("\n## ", 1)[0]
    return _tables(app)


def _tables(app: str) -> dict[str, list[float]]:
    """Each series once, and nothing in its table but values with a decimal."""
    out = {}
    for m in re.finditer(r"\*\*(E\d+) \([^)]*\):\*\*(.*?)(?=\n\*\*E\d+ |\Z)", app, re.S):
        assert m.group(1) not in out, f"{m.group(1)} has two tables"
        # The table ends at the first blank line after it has begun.
        body = m.group(2).strip().split("\n\n")[0]
        tokens = [t for t in re.split(r"[\s,|·]+", body) if t and not re.fullmatch(r"-{3,}", t)]
        bad = [t for t in tokens if not re.fullmatch(r"\d\.\d{1,2}", t)]
        assert not bad, f"{m.group(1)}: not a value: {bad}"
        out[m.group(1)] = [float(t) for t in tokens]
    return out


def _formula(n: int) -> list[float]:
    vals = [round(10 ** (i / n) * 100) / 100 for i in range(n)]
    return [9.20 if n == 192 and abs(v - 9.19) < 1e-9 else v for v in vals]


def test_every_series_is_complete_and_standard():
    s = _series()
    assert {k: len(v) for k, v in s.items()} == {
        "E6": 6, "E12": 12, "E24": 24, "E48": 48, "E96": 96, "E192": 192}
    assert s["E24"] == [
        1.0, 1.1, 1.2, 1.3, 1.5, 1.6, 1.8, 2.0, 2.2, 2.4, 2.7, 3.0,
        3.3, 3.6, 3.9, 4.3, 4.7, 5.1, 5.6, 6.2, 6.8, 7.5, 8.2, 9.1]
    assert s["E12"] == s["E24"][::2] and s["E6"] == s["E24"][::4]
    for n in (48, 96, 192):
        assert s[f"E{n}"] == _formula(n)
    assert s["E48"] == s["E96"][::2] and s["E96"] == s["E192"][::2]
    # Issue 43
    assert 6.34 in s["E96"] and 6.49 in s["E96"] and 1.10 in s["E96"]
    assert all(6.43 not in v for v in s.values())     # "64.3 kΩ (E96)" was wrong


def test_the_reader_notices_a_damaged_table():
    good = "**E6 (20 %):** 1.0, 1.5, 2.2, 3.3, 4.7, 6.8"
    assert _tables(good) == {"E6": [1.0, 1.5, 2.2, 3.3, 4.7, 6.8]}
    for bad, says in ((good + "\n" + good, "two tables"), (good.replace("2.2", "22"), "not a value"),
                      (good.replace("2.2", "2.2x"), "not a value")):
        with pytest.raises(AssertionError, match=says):
            _tables(bad)
