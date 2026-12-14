"""KB Appendix Q: the E-series tables the reviewer must pick values from (#43)."""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
KB = REPO / "docs" / "AI_Hardware_Design_Review_KnowledgeBase.md"


def _series() -> dict[str, list[float]]:
    text = KB.read_text(encoding="utf-8")
    app = text[text.index("## Appendix Q: Standard Component Values (E-Series)"):]
    out = {}
    for m in re.finditer(r"\*\*(E\d+) \([^)]*\):\*\*(.*?)(?=\n\*\*E\d+ |\Z)", app, re.S):
        out[m.group(1)] = [float(v) for v in re.findall(r"\d+\.\d+", m.group(2))]
    return out


def _formula(n: int) -> list[float]:
    vals = [round(10 ** (i / n) * 100) / 100 for i in range(n)]
    return [9.20 if n == 192 and abs(v - 9.19) < 1e-9 else v for v in vals]


def test_every_series_is_complete_and_standard():
    s = _series()
    assert {k: len(v) for k, v in s.items()} == {
        "E6": 6, "E12": 12, "E24": 24, "E48": 48, "E96": 96, "E192": 192}
    assert s["E24"][:6] == [1.0, 1.1, 1.2, 1.3, 1.5, 1.6] and s["E24"][-1] == 9.1
    assert s["E12"] == s["E24"][::2] and s["E6"] == s["E24"][::4]
    for n in (48, 96, 192):
        assert s[f"E{n}"] == _formula(n)
    assert s["E48"] == s["E96"][::2] and s["E96"] == s["E192"][::2]


def test_the_values_from_issue_43():
    s = _series()
    assert 6.34 in s["E96"] and 6.49 in s["E96"] and 1.10 in s["E96"]
    assert all(6.43 not in v for v in s.values())     # "64.3 kΩ (E96)" was wrong
