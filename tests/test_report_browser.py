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
    chrome = next((shutil.which(name) for name in ("google-chrome", "chrome", "msedge", "chromium")
                   if shutil.which(name)), None)
    if not chrome:
        for folder, exe in (("ProgramFiles", "Google/Chrome/Application/chrome.exe"),
                            ("ProgramFiles(x86)", "Microsoft/Edge/Application/msedge.exe")):
            candidate = Path(os.environ.get(folder, "")) / exe
            if candidate.is_file():
                chrome = str(candidate)
                break
    mac = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
    if not chrome and mac.is_file():
        chrome = str(mac)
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
                          capture_output=True, encoding="utf-8", errors="replace", timeout=90)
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
let file, saved;
URL.createObjectURL = blob => {file = blob; return "about:blank";};
HTMLAnchorElement.prototype.click = function() { saved = [this.download, this.isConnected]; };
q("#btnExportFile").click();
return {html: await file.text(), type: file.type, saved, stats: q("#stats").textContent,
        rows: document.querySelectorAll("#summaryTable tbody tr").length,
        href: q("#sourceDocs a").getAttribute("href"),
        literal: q("#findings .card-summary").textContent};
""")
    assert result["rows"] == 1 and "Accepted: 1" in result["stats"] and "Open: 1" in result["stats"]
    assert result["href"] == "sample_brd-img-cu-L1-Top.png"
    assert result["literal"] == doc["issues"][0]["summary"]
    name, connected = result["saved"]
    assert re.fullmatch(r"sample-review-shared-\d{8}-\d{4}\.html", name) and connected
    assert result["type"] == "text/html"
    shared = tmp_path / "shared.html"
    shared.write_text(result["html"], encoding="utf-8")
    # Reopen with no live statuses. A stale localStorage value must not rescue a broken export.
    reopened = run_page(shared, """
const accepted = document.querySelector("#findings .status-Accept .card-summary").textContent;
document.querySelector("#findings .status-Accept [data-status=Ignore]").click();
return [accepted, document.querySelector("#stats").textContent, localStorage.getItem("thomsonlint-review-sample")];
""", profile="recipient")
    assert reopened[0] == result["literal"] and "Ignored: 1" in reopened[1] and reopened[2] is None


def test_image_sources_with_spaces_link_to_the_file(tmp_path):
    """A KiCad project keeps its spaces in the export file names; the whole
    name must reach the link, not just the part after the last space."""
    doc = json.loads((ROOT / "tests/sample_findings.json").read_bytes())
    doc["issues"] = doc["issues"][:1]
    page = render(tmp_path, doc)
    cases = {
        "exports/Motor Left/Motor Left-img-sch-p1.png": "Motor Left-img-sch-p1.png",
        "exports/Motor Left/Motor Left-img-cu-L1-F_Cu.png — pour gap near C12": "Motor Left-img-cu-L1-F_Cu.png",
        "Motor Left-img-silk-top.png": "Motor Left-img-silk-top.png",
        "sample_brd-img-cu-L2-GND.png — pour gap visible near C12": "sample_brd-img-cu-L2-GND.png",
        "Fig. 3 — sample_brd-img-silk-top.png": "sample_brd-img-silk-top.png",
        "see note: sample_brd-img-silk-bot.png": "sample_brd-img-silk-bot.png",
        "exports/_shared/datasheets/Boost - MT3608 - SOT23-6.pdf p.4": None,
    }
    result = run_page(page, "return %s.map(s => imageHrefFromSource(s));" % json.dumps(list(cases)))
    assert result == list(cases.values())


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
    assert selected == first["summary"]
    # Reloaded, then with the issues in the other order: exactly that one.
    for _ in range(2):
        got = run_page(render(tmp_path, doc), ACCEPTED)
        assert got == [first["summary"]]
        doc["issues"].reverse()


def sample():
    return json.loads((ROOT / "tests/sample_findings.json").read_bytes())


ACCEPTED = """
return Array.from(document.querySelectorAll("#findings .status-Accept .card-summary"), e => e.textContent);
"""

# Closes the script element, opens a comment that would swallow it, and names
# a template placeholder.
HOSTILE = "Literal </script><!--<script> {{DESIGN_INFO}} </title> symbol"


def test_text_that_looks_like_html_stays_text(tmp_path):
    doc = sample()
    for section in ("issues", "verified_checks", "cross_checks"):
        doc[section][0]["summary"] = section + HOSTILE
    doc["source_documents"][0]["label"] = HOSTILE
    doc["project_name"] = HOSTILE
    (tmp_path / "x-thomson-export-sch.json").write_text(json.dumps({"project": {"document": {
        "available": True, "name": HOSTILE}}}), encoding="utf-8")
    look = """
const q = s => document.querySelector(s), n = s => document.querySelectorAll(s).length;
const out = {title: document.title, heading: q("#projectName").textContent,
  cards: [n("#findings .card"), n("#verifiedSection .card"), n("#crossSection .card")],
  first: ["#findings", "#verifiedSection", "#crossSection"].map(s => Array.from(
      document.querySelectorAll(s + " .card-summary"), e => e.textContent)),
  source: q("#sourceDocs").textContent};
"""
    result = run_page(render(tmp_path, doc), look + """
let file;
URL.createObjectURL = blob => {file = blob; return "about:blank";};
HTMLAnchorElement.prototype.click = () => {};
statuses["x"] = "<" + "/script><b>";         // as an edited or damaged store could hold
q("#btnExportFile").click();
out.html = await file.text();
return out;
""")
    shared = tmp_path / "shared.html"
    shared.write_text(result.pop("html"), encoding="utf-8")
    for got in (result, run_page(shared, look + "return out;", profile="recipient")):
        assert got["cards"] == [len(doc[s]) for s in ("issues", "verified_checks", "cross_checks")]
        for texts, section in zip(got["first"], ("issues", "verified_checks", "cross_checks")):
            assert sorted(texts) == sorted(f["summary"] for f in doc[section])
        assert got["title"] == "ThomsonLint Review — " + HOSTILE and got["heading"] == HOSTILE
        assert HOSTILE in got["source"]


def test_cards_show_their_details(tmp_path):
    """Visible text, after the click a reader makes: not the page's source."""
    doc = sample()
    page = render(tmp_path, doc)
    got = run_page(page, """
await new Promise(r => setTimeout(r, 50));        // the static cards bind late
return Object.fromEntries(["findings", "verifiedSection", "crossSection"].map(id => [id,
  Array.from(document.querySelectorAll("#" + id + " .card"), card => {
    const before = card.innerText;
    card.querySelector(".toggle-details").click();
    const details = card.querySelector(".card-details");
    return {summary: card.querySelector(".card-summary").textContent, before, after: card.innerText,
            rows: Array.from(details.querySelectorAll(".evidence-table tbody tr"),
                             r => Array.from(r.cells, c => c.textContent)),
            notes: Array.from(details.querySelectorAll(".evidence-notes li"), e => e.textContent)};
  })]));
""")
    for section, where in (("issues", "findings"), ("verified_checks", "verifiedSection"),
                           ("cross_checks", "crossSection")):
        cards = {c["summary"]: c for c in got[where]}
        assert len(got[where]) == len(doc[section]) and doc[section]
        for item in doc[section]:
            card = cards[item["summary"]]
            squash = lambda s: " ".join(s.split())
            shown, hidden = squash(card["after"]), squash(card["before"])
            wanted = [item.get("description")] + (item.get("recommended_actions") or [])
            for text in filter(None, wanted):
                assert squash(text) in shown and squash(text) not in hidden
            rows = [e for e in item["evidence"] if e.get("label") and
                    (e.get("datasheet") or e.get("design") or e.get("margin") or e.get("verdict"))]
            assert len(card["rows"]) == len(rows)
            for e, cells in zip(rows, card["rows"]):
                assert cells[0].startswith(e["label"])
                assert cells[1:5] == [e.get(k, "") for k in ("datasheet", "design", "margin", "verdict")]
                assert cells[5] == e["source"]
            notes = [e for e in item["evidence"] if e not in rows]
            assert card["notes"] == [f"{e['note']} [{e['source']}]" for e in notes]
    assert any(i.get("recommended_actions") for i in doc["issues"])


def test_triage_survives_a_reload_until_it_is_reset(tmp_path):
    doc = sample()
    ids = [i["summary"] for i in doc["issues"]]
    state = """
const status = () => Object.fromEntries(Array.from(document.querySelectorAll("#findings .card"), c =>
    [c.querySelector(".card-summary").textContent, c.className.match(/status-(\\w+)/)[1]]));
const press = (text, s) => Array.from(document.querySelectorAll("#findings .card")).find(
    c => c.querySelector(".card-summary").textContent === text).querySelector(`[data-status=${s}]`).click();
""".replace("\\\\", "\\")
    first = run_page(render(tmp_path, doc), state + f"""
press({json.dumps(ids[0])}, "Accept"); press({json.dumps(ids[1])}, "Ignore");
return status();""")
    want = dict.fromkeys(ids, "Open")
    want.update({ids[0]: "Accept", ids[1]: "Ignore"})
    assert first == want
    assert run_page(render(tmp_path, doc), state + "return status();") == want
    # "Cancel" keeps them, "OK" clears them, also after another reload.
    assert run_page(render(tmp_path, doc), state + """
window.confirm = () => false;
document.querySelector("#btnReset").click();
const kept = status();
window.confirm = () => true;
document.querySelector("#btnReset").click();
return [kept, status()];""") == [want, dict.fromkeys(ids, "Open")]
    assert run_page(render(tmp_path, doc), state + "return status();") == dict.fromkeys(ids, "Open")


def test_summary_goes_to_the_clipboard(tmp_path):
    doc = sample()
    text, good, refused, absent = run_page(render(tmp_path, doc), """
const said = [];
window.alert = t => said.push(t);
let copied;
const clipboard = value => Object.defineProperty(navigator, "clipboard", {value, configurable: true});
const press = async () => { document.querySelector("#btnExport").click();
                            await new Promise(r => setTimeout(r, 20)); };
document.querySelector("#findings [data-status=Accept]").click();
clipboard({writeText: async t => { copied = t; }}); await press();
clipboard({writeText: async () => { throw new Error("denied"); }}); await press();
clipboard(undefined); await press();
return [copied, ...said];""")
    assert "copied" in good and "Failed" in refused and "Failed" in absent
    lines = text.splitlines()
    assert lines[0] == "ThomsonLint Review Summary — sample"
    for issue in doc["issues"]:
        assert sum(line.endswith(f"{issue['rule_id']}: {issue['summary']}") for line in lines) == 1
    assert sum(line.startswith("[Accept] ") for line in lines) == 1
    assert sum(line.startswith("[Open] ") for line in lines) == len(doc["issues"]) - 1
    for item in doc["verified_checks"] + doc["cross_checks"]:
        assert sum(line.startswith("- ") and line.endswith(": " + item["summary"])
                   for line in lines) == 1


@pytest.mark.parametrize("how", [
    'get() { throw new DOMException("denied", "SecurityError"); }',
    'value: {getItem: () => null, setItem() { throw new DOMException("full", "QuotaExceededError"); }}',
])
def test_the_report_works_without_storage(tmp_path, how):
    doc = sample()
    page = render(tmp_path, doc)
    html = page.read_text(encoding="utf-8")
    page.write_text(html.replace("<head>", "<head><script>Object.defineProperty(window, "
                                 f'"localStorage", {{{how}}});</script>', 1), encoding="utf-8")
    cards, accepted, note = run_page(page, """
document.querySelector("#findings [data-status=Accept]").click();
return [document.querySelectorAll("#findings .card").length,
        document.querySelectorAll("#findings .status-Accept").length,
        document.querySelector("#storageNote").innerText];""")
    assert cards == len(doc["issues"]) and accepted == 1 and "Export File" in note
    # With storage there is nothing to say.
    assert run_page(render(tmp_path, doc), """
document.querySelector("#findings [data-status=Accept]").click();
return document.querySelector("#storageNote").innerText;""") == ""
