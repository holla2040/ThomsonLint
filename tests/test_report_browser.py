"""Run the generated page in a disposable headless Chromium profile."""
import base64
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import gen_report


def run_page(path, script, profile="profile"):
    chrome = next((shutil.which(name) for name in ("chromium", "google-chrome", "chrome", "msedge")
                   if shutil.which(name)), None)
    if not chrome:
        for folder, exe in (("ProgramFiles", "Google/Chrome/Application/chrome.exe"),
                            ("ProgramFiles(x86)", "Microsoft/Edge/Application/msedge.exe")):
            candidate = Path(os.environ.get(folder, "")) / exe
            if candidate.is_file():
                chrome = str(candidate)
                break
    if not chrome:
        pytest.skip("requires Chromium, Chrome or Edge")
    # Add the driver after the report script so it is absent from PRISTINE_HTML.
    driver = """
<script>
(async () => {
  const result = await (async () => { %s })();
  document.body.textContent = "TEST_RESULT=" + btoa(unescape(encodeURIComponent(JSON.stringify(result))));
})().catch(e => document.body.textContent = "FAIL " + e.stack);
</script>
""" % script
    path.write_text(path.read_text(encoding="utf-8") + driver, encoding="utf-8")
    proc = subprocess.run([chrome, "--headless", "--disable-gpu", "--no-first-run",
                           "--disable-background-networking", "--disable-extensions",
                           "--user-data-dir=" + str(path.parent / profile),
                           "--virtual-time-budget=3000", "--dump-dom", path.as_uri()],
                          capture_output=True, encoding="utf-8", errors="replace", timeout=30)
    match = re.search(r"TEST_RESULT=([a-zA-Z0-9+/=]+)\s*</body>", proc.stdout)
    if proc.returncode or not match:
        pytest.fail("Browser driver failed: " + proc.stdout[-700:] + proc.stderr[-300:])
    return json.loads(base64.b64decode(match[1]))


def render(tmp_path, doc):
    findings = tmp_path / "sample-findings.json"
    findings.write_text(json.dumps(doc), encoding="utf-8")
    return Path(gen_report.render_report(str(findings)))


def test_filter_export_and_reopen(tmp_path):
    doc = json.loads((ROOT / "tests/sample_findings.json").read_bytes())
    doc["issues"] = doc["issues"][:2]
    doc["issues"][0]["summary"] = "const EMBEDDED = null; <b>text</b>"
    page = render(tmp_path, doc)
    result = run_page(page, """
const q = s => document.querySelector(s);
const card = Array.from(document.querySelectorAll("#findings .card")).find(
    c => c.querySelector(".card-summary").textContent.includes("EMBEDDED"));
card.querySelector('[data-status="Accept"]').click();
const filter = q("#filterStatus");
filter.value = "Accept";
filter.dispatchEvent(new Event("change"));
let file;
URL.createObjectURL = blob => {file = blob; return "about:blank";};
HTMLAnchorElement.prototype.click = () => {};
q("#btnExportFile").click();
return {html: await file.text(), stats: q("#stats").textContent,
        rows: document.querySelectorAll("#summaryTable tbody tr").length,
        href: q("#sourceDocs a").getAttribute("href"),
        literal: q("#findings .card-summary").textContent};
""")
    assert result["rows"] == 1 and "Accepted: 1" in result["stats"] and "Open: 1" in result["stats"]
    assert result["href"] == "sample_brd-img-cu-L1-Top.png"
    assert result["literal"] == doc["issues"][0]["summary"]
    shared = tmp_path / "shared.html"
    shared.write_text(result["html"], encoding="utf-8")
    # Reopen with no live statuses. A stale localStorage value must not rescue a broken export.
    reopened = run_page(shared, """
const accepted = document.querySelector("#findings .status-Accept .card-summary").textContent;
document.querySelector("#findings .status-Accept [data-status=Ignore]").click();
return [accepted, document.querySelector("#stats").textContent, localStorage.getItem("thomsonlint-review-sample")];
""", profile="recipient")
    assert reopened[0] == result["literal"] and "Ignored: 1" in reopened[1] and reopened[2] is None


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="Rule plus array index transfers triage to another issue on reorder")
def test_reordered_issues_do_not_inherit_each_others_status(tmp_path):
    doc = json.loads((ROOT / "tests/sample_findings.json").read_bytes())
    doc["issues"] = doc["issues"][:2]
    first, second = doc["issues"]
    second["rule_id"] = first["rule_id"]
    first["severity"] = second["severity"] = "Major"
    page = render(tmp_path, doc)
    selected = run_page(page, """
document.querySelector("#findings [data-status=Accept]").click();
return document.querySelector("#findings .status-Accept .card-summary").textContent;
""")
    if selected != first["summary"]:
        pytest.fail("Could not select the first issue before reordering")
    doc["issues"].reverse()
    got = run_page(render(tmp_path, doc), """
return Array.from(document.querySelectorAll("#findings .status-Accept .card-summary"), e => e.textContent);
""")
    assert second["summary"] not in got
