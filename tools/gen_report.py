#!/usr/bin/env python3
"""Generate a self-contained HTML review report from ThomsonLint findings JSON.

The report renders three sections:
- Issues — interactive Open/Accept/Ignore triage, persisted in browser localStorage.
- Verified checks — read-only list of analyses confirmed OK.
- Cross checks — read-only list of design-wide multi-rule analyses.

Per-entry evidence[] rows render as a proper HTML table (parameter comparisons)
with free-form notes as a bulleted list below.
"""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from html import escape
from pathlib import Path

import run_history

HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>ThomsonLint Review — {{PROJECT_NAME}}</title>
<style>
*, *::before, *::after { box-sizing: border-box; margin: 0; padding: 0; }
body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif; background: #f5f6f8; color: #1a1a1a; line-height: 1.5; }
.container { max-width: 1040px; margin: 0 auto; padding: 16px; }
header { background: #fff; border-bottom: 3px solid #2563eb; padding: 20px 24px; margin-bottom: 16px; border-radius: 8px; box-shadow: 0 1px 3px rgba(0,0,0,.08); }
header h1 { font-size: 1.4rem; color: #1e293b; }
header .meta { font-size: .85rem; color: #64748b; margin-top: 4px; }
.stats { display: flex; gap: 12px; flex-wrap: wrap; margin-top: 12px; }
.stat { padding: 6px 14px; border-radius: 6px; font-size: .85rem; font-weight: 600; background: #f1f5f9; }
.stat.critical { background: #fef2f2; color: #991b1b; }
.stat.major { background: #fff7ed; color: #9a3412; }
.stat.minor { background: #fefce8; color: #854d0e; }
.stat.advisory { background: #eff6ff; color: #1e40af; }
.stat.verified { background: #ecfdf5; color: #065f46; }
.stat.cross { background: #f5f3ff; color: #5b21b6; }
.toolbar { background: #fff; padding: 12px 16px; border-radius: 8px; margin-bottom: 16px; display: flex; gap: 12px; flex-wrap: wrap; align-items: center; box-shadow: 0 1px 3px rgba(0,0,0,.08); }
.toolbar label { font-size: .8rem; font-weight: 600; color: #475569; text-transform: uppercase; letter-spacing: .03em; }
.toolbar select { padding: 4px 8px; border: 1px solid #cbd5e1; border-radius: 4px; font-size: .85rem; background: #fff; }
.toolbar-right { margin-left: auto; display: flex; gap: 8px; }
.btn-sm { padding: 5px 12px; border: 1px solid #cbd5e1; border-radius: 4px; background: #fff; font-size: .8rem; cursor: pointer; font-weight: 500; }
.btn-sm:hover { background: #f1f5f9; }
.section { margin-top: 28px; }
.section-header { font-size: 1.1rem; padding: 10px 0; border-bottom: 2px solid #cbd5e1; margin-bottom: 12px; color: #1e293b; }
.section-intro { font-size: .85rem; color: #64748b; margin-bottom: 8px; }
.severity-group { margin-bottom: 20px; }
.severity-group h2 { font-size: 1rem; padding: 8px 0; border-bottom: 2px solid #e2e8f0; margin-bottom: 8px; color: #334155; }
.card { background: #fff; border-radius: 8px; padding: 14px 18px; margin-bottom: 8px; box-shadow: 0 1px 2px rgba(0,0,0,.06); border-left: 4px solid #94a3b8; }
.card.severity-Critical { border-left-color: #dc2626; }
.card.severity-Major { border-left-color: #ea580c; }
.card.severity-Minor { border-left-color: #ca8a04; }
.card.severity-Advisory { border-left-color: #2563eb; }
.card.kind-verified { border-left-color: #10b981; }
.card.kind-cross { border-left-color: #7c3aed; }
.card.status-Accept { opacity: .55; }
.card.status-Ignore { opacity: .35; }
.card-header { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.badge { display: inline-block; padding: 2px 8px; border-radius: 4px; font-size: .75rem; font-weight: 700; text-transform: uppercase; color: #fff; }
.badge.Critical { background: #dc2626; }
.badge.Major { background: #ea580c; }
.badge.Minor { background: #ca8a04; }
.badge.Advisory { background: #2563eb; }
.badge.Informational { background: #64748b; }
.badge.Verified { background: #10b981; }
.badge.Cross { background: #7c3aed; }
.rule-id { font-family: monospace; font-size: .82rem; color: #475569; }
.domain-tag { font-size: .72rem; background: #e2e8f0; color: #475569; padding: 1px 7px; border-radius: 3px; }
.scope-tag { font-size: .72rem; font-weight: 600; padding: 1px 7px; border-radius: 3px; }
.scope-Schematic { background: #ede9fe; color: #5b21b6; }
.scope-Board { background: #dcfce7; color: #166534; }
.card-summary { margin-top: 6px; font-size: .92rem; }
.card-details { margin-top: 10px; padding-top: 10px; border-top: 1px solid #e2e8f0; font-size: .85rem; color: #475569; display: none; }
.card-details.open { display: block; }
.card-details dt { font-weight: 600; margin-top: 10px; color: #334155; font-size: .8rem; text-transform: uppercase; letter-spacing: .03em; }
.card-details dd { margin-left: 0; margin-top: 4px; }
.card-details dd p.para { margin: 0 0 8px; }
.card-details dd p.para:last-child { margin-bottom: 0; }
.card-details dd p { margin-bottom: 4px; }
.card-details ul { margin-left: 24px; margin-top: 4px; }
.evidence-table { width: 100%; border-collapse: collapse; margin-top: 4px; font-size: .82rem; background: #fafbfc; border: 1px solid #e2e8f0; border-radius: 4px; overflow: hidden; }
.evidence-table th { background: #f1f5f9; text-align: left; padding: 5px 10px; font-weight: 600; color: #334155; font-size: .76rem; text-transform: uppercase; letter-spacing: .03em; border-bottom: 1px solid #e2e8f0; }
.evidence-table td { padding: 5px 10px; border-bottom: 1px solid #f1f5f9; vertical-align: top; }
.evidence-table tr:last-child td { border-bottom: none; }
.evidence-table .verdict { display: inline-block; padding: 1px 6px; border-radius: 3px; font-size: .72rem; font-weight: 600; text-transform: uppercase; }
.evidence-table .verdict-ok { background: #dcfce7; color: #166534; }
.evidence-table .verdict-marginal { background: #fef3c7; color: #92400e; }
.evidence-table .verdict-fail { background: #fee2e2; color: #991b1b; }
.evidence-table .verdict-unverified { background: #e0e7ff; color: #3730a3; }
.evidence-table .verdict-na { background: #f1f5f9; color: #64748b; }
.evidence-table .source { color: #64748b; font-size: .78rem; font-family: monospace; }
.evidence-notes { margin-top: 6px; }
.evidence-notes li { margin-left: 18px; font-size: .82rem; }
.evidence-notes .source { color: #64748b; font-size: .76rem; font-family: monospace; }
.evidence-thumb { max-width: 200px; max-height: 160px; display: block; margin: 4px 0; border: 1px solid #cbd5e1; border-radius: 3px; cursor: zoom-in; }
.source-docs .evidence-thumb { max-width: 80px; max-height: 60px; display: inline-block; margin: 2px 6px -4px 0; vertical-align: middle; }
.toggle-details { background: none; border: none; color: #2563eb; cursor: pointer; font-size: .8rem; margin-top: 4px; padding: 0; }
.toggle-details:hover { text-decoration: underline; }
.actions { display: flex; gap: 4px; margin-left: auto; }
.actions button { padding: 3px 10px; border: 1px solid #cbd5e1; border-radius: 4px; background: #fff; font-size: .78rem; cursor: pointer; font-weight: 500; }
.actions button:hover { background: #f1f5f9; }
.actions button.active-Open { background: #dbeafe; border-color: #93c5fd; color: #1e40af; }
.actions button.active-Accept { background: #dcfce7; border-color: #86efac; color: #166534; }
.actions button.active-Ignore { background: #f1f5f9; border-color: #94a3b8; color: #64748b; }
.storage-note { color: #9a3412; font-size: .85rem; font-weight: 600; margin-bottom: 8px; }
.empty { text-align: center; padding: 40px; color: #94a3b8; font-size: .95rem; }
.summary-table { width: 100%; border-collapse: collapse; margin-bottom: 16px; background: #fff; border-radius: 8px; overflow: hidden; box-shadow: 0 1px 3px rgba(0,0,0,.08); font-size: .85rem; }
.summary-table th { background: #f1f5f9; text-align: left; padding: 8px 12px; font-weight: 600; color: #334155; border-bottom: 2px solid #e2e8f0; }
.summary-table td { padding: 6px 12px; border-bottom: 1px solid #e2e8f0; }
.summary-table tr:last-child td { border-bottom: none; }
.summary-table .sev-badge { display: inline-block; padding: 1px 7px; border-radius: 3px; font-size: .75rem; font-weight: 700; text-transform: uppercase; color: #fff; }
.summary-table .sev-badge.Critical { background: #dc2626; }
.summary-table .sev-badge.Major { background: #ea580c; }
.summary-table .sev-badge.Minor { background: #ca8a04; }
.summary-table .sev-badge.Advisory { background: #2563eb; }
.summary-table .mono { font-family: monospace; font-size: .82rem; color: #475569; }
.source-docs { background: #fff; padding: 10px 16px; border-radius: 8px; margin-bottom: 16px; font-size: .82rem; box-shadow: 0 1px 3px rgba(0,0,0,.08); }
.source-docs h3 { font-size: .82rem; text-transform: uppercase; letter-spacing: .03em; color: #64748b; margin-bottom: 6px; }
.source-docs ul { list-style: none; }
.source-docs li { padding: 2px 0; font-family: monospace; color: #334155; }
.source-docs .kind { display: inline-block; min-width: 100px; color: #64748b; font-size: .75rem; }
</style>
</head>
<body>
<div class="container">
  <header>
    <h1>ThomsonLint Review — <span id="projectName"></span></h1>
    <div class="meta">Review date: <span id="reviewDate"></span></div>
    <div class="meta" id="designVersion"></div>
    <div class="stats" id="stats"></div>
  </header>
  <div id="sourceDocs"></div>
  <div id="summaryTable"></div>
  <div class="toolbar">
    <label>Domain</label>
    <select id="filterDomain"><option value="">All</option></select>
    <label>Severity</label>
    <select id="filterSeverity"><option value="">All</option></select>
    <label>Status</label>
    <select id="filterStatus"><option value="">All</option><option>Open</option><option>Accept</option><option>Ignore</option></select>
    <div class="toolbar-right">
      <button class="btn-sm" id="btnReset">Reset All</button>
      <button class="btn-sm" id="btnExport">Export Summary</button>
      <button class="btn-sm" id="btnExportFile" title="Save a copy of this report with the current Open/Accept/Ignore statuses built in, to share">Export File</button>
    </div>
  </div>
  <div id="storageNote" class="storage-note"></div>
  <div id="findings"></div>
  <div id="verifiedSection"></div>
  <div id="crossSection"></div>
</div>
<script>
const EMBEDDED = null;
// Issue #31: "Export File" saves this page with the statuses written into the
// line above. The copy is taken now, before anything is rendered into the page.
const PRISTINE_HTML = "<!DOCTYPE html>\n" + document.documentElement.outerHTML;
const FINDINGS_DATA = {{FINDINGS_JSON}};
const ISSUES = FINDINGS_DATA.issues || [];
const VERIFIED = FINDINGS_DATA.verified_checks || [];
const CROSS = FINDINGS_DATA.cross_checks || [];
const SOURCES = FINDINGS_DATA.source_documents || [];
const DESIGN_INFO = {{DESIGN_INFO}};
// The report's own folder as findings paths spell it ("exports/<design>" or
// "exports/<design>/history/<stamp>"), or null outside exports/.
const REPORT_DIR = {{REPORT_DIR}};

// The history/<stamp> folder name for a report in a run's history copy,
// null for the live report in the export folder.
const RUN_STAMP = {{RUN_STAMP}};

const SEVERITY_ORDER = ["Critical", "Major", "Minor", "Advisory", "Informational"];
// Triage statuses (issue #32). The live report keeps the original key, so its
// statuses carry over from run to run; each history copy has its own, so
// opening one never overwrites the live report's (or another run's).
const liveKey = "thomsonlint-review-" + FINDINGS_DATA.project_name;
// An exported file (#31) has its own key, so opening it changes nobody's own
// statuses; it starts from the statuses it was exported with.
// A browser may refuse storage (private window, policy, file:// setting). The
// report still works then; it says that statuses won't be kept.
let storageWorks = true;
function storageGet(key) {
  try { return localStorage.getItem(key); } catch(e) { storageWorks = false; return null; }
}
function storageSet(key, value) {
  try { localStorage.setItem(key, value); } catch(e) { storageWorks = false; }
}
const storageKey = (RUN_STAMP ? liveKey + "@" + RUN_STAMP : liveKey)
  + (EMBEDDED ? "!exported-" + EMBEDDED.exported_at : "");
// The export fingerprint of the run the live statuses were last opened with.
const liveFingerprintKey = liveKey + ":fingerprint";

function loadStatuses() {
  let raw = storageGet(storageKey);
  if (raw === null && EMBEDDED) return Object.assign({}, EMBEDDED.statuses);
  if (raw === null && RUN_STAMP && DESIGN_INFO.fingerprint
      && storageGet(liveFingerprintKey) === DESIGN_INFO.fingerprint) {
    // First open of the history copy of the run the live report shows:
    // start from its statuses, and keep them, so a later run doesn't change them.
    raw = storageGet(liveKey);
    if (raw !== null) storageSet(storageKey, raw);
  }
  try { return JSON.parse(raw) || {}; } catch(e) { return {}; }
}
function saveStatuses(s) { storageSet(storageKey, JSON.stringify(s)); }
if (!RUN_STAMP && !EMBEDDED && DESIGN_INFO.fingerprint) {
  storageSet(liveFingerprintKey, DESIGN_INFO.fingerprint);
}
let statuses = loadStatuses();

// An issue's triage key follows the issue, not its place in the list: the
// rule plus a hash of its summary, with #2, #3 ... for exact repeats. The old
// "rule:index" keys moved triage to another issue when a review reordered
// its issues.
function summaryHash(text) {
  let h = 5381;
  for (const ch of String(text || "")) h = ((h * 33) ^ ch.codePointAt(0)) >>> 0;
  return h.toString(36);
}
const ISSUE_KEYS = (() => {
  const seen = {};
  return ISSUES.map(issue => {
    const base = ruleIdStr(issue.rule_id || "_") + "~" + summaryHash(issue.summary);
    seen[base] = (seen[base] || 0) + 1;
    return seen[base] > 1 ? base + "#" + seen[base] : base;
  });
})();
function findingKey(issue, idx) { return ISSUE_KEYS[idx]; }

// Statuses saved under the old "rule:index" keys move once to the new keys
// of the issues at those positions, then the old keys are dropped.
function migrateStatuses(s) {
  let moved = false;
  ISSUES.forEach((issue, idx) => {
    const old = (issue.rule_id || "_") + ":" + idx;
    if (s[old] !== undefined) {
      if (s[ISSUE_KEYS[idx]] === undefined) s[ISSUE_KEYS[idx]] = s[old];
      moved = true;
    }
  });
  for (const k of Object.keys(s)) {
    if (/^[^~]*:\d+$/.test(k)) { delete s[k]; moved = true; }
  }
  return moved;
}
if (migrateStatuses(statuses)) saveStatuses(statuses);

function init() {
  document.getElementById("projectName").textContent = FINDINGS_DATA.project_name;
  document.getElementById("reviewDate").textContent = FINDINGS_DATA.export_date || FINDINGS_DATA.review_date || "N/A";
  renderDesignVersion();

  // Source documents block
  if (SOURCES.length) {
    const html = '<div class="source-docs"><h3>Source documents (' + SOURCES.length + ')</h3><ul>' +
      SOURCES.map(s => {
        const href = imageHrefFromSource(s.path);
        const thumb = href ? renderImageThumb(href, s.label || s.path) : '';
        return '<li><span class="kind">' + esc(s.kind || "—") + '</span>' + thumb + esc(s.path) + (s.label ? ' — ' + esc(s.label) : '') + '</li>';
      }).join("") +
      '</ul></div>';
    document.getElementById("sourceDocs").innerHTML = html;
  }

  // Populate domain filter (across all sections)
  const domains = [...new Set([...ISSUES, ...VERIFIED, ...CROSS].map(i => i.domain).filter(Boolean))].sort();
  const domainSel = document.getElementById("filterDomain");
  domains.forEach(d => { const o = document.createElement("option"); o.value = d; o.textContent = d; domainSel.appendChild(o); });

  // Populate severity filter
  const sevSel = document.getElementById("filterSeverity");
  SEVERITY_ORDER.forEach(s => { const o = document.createElement("option"); o.value = s; o.textContent = s; sevSel.appendChild(o); });

  render();

  domainSel.addEventListener("change", render);
  sevSel.addEventListener("change", render);
  document.getElementById("filterStatus").addEventListener("change", render);
  document.getElementById("btnReset").addEventListener("click", () => { if(confirm("Reset all statuses to Open?")) { statuses = {}; saveStatuses(statuses); render(); } });
  document.getElementById("btnExport").addEventListener("click", exportSummary);
  document.getElementById("btnExportFile").addEventListener("click", exportFile);
}

function getStatus(key) { return statuses[key] || "Open"; }

function render() {
  const domainF = document.getElementById("filterDomain").value;
  const sevF = document.getElementById("filterSeverity").value;
  const statusF = document.getElementById("filterStatus").value;

  const container = document.getElementById("findings");
  container.innerHTML = "";

  const counts = {total: 0, Critical: 0, Major: 0, Minor: 0, Advisory: 0, Informational: 0, Open: 0, Accept: 0, Ignore: 0};

  const grouped = {};
  SEVERITY_ORDER.forEach(s => grouped[s] = []);

  ISSUES.forEach((issue, idx) => {
    const key = findingKey(issue, idx);
    const st = getStatus(key);
    counts.total++;
    counts[issue.severity] = (counts[issue.severity] || 0) + 1;
    counts[st]++;

    if (domainF && issue.domain !== domainF) return;
    if (sevF && issue.severity !== sevF) return;
    if (statusF && st !== statusF) return;

    grouped[issue.severity || "Informational"].push({issue, idx, key, status: st});
  });

  document.getElementById("storageNote").textContent = storageWorks ? "" :
    "This browser isn't keeping the statuses: they are lost when the page closes. Use Export File to save them.";

  // Stats
  const statsEl = document.getElementById("stats");
  statsEl.innerHTML =
    `<span class="stat">Issues: ${counts.total}</span>` +
    SEVERITY_ORDER.filter(s => counts[s]).map(s => `<span class="stat ${s.toLowerCase()}">${s}: ${counts[s]}</span>`).join("") +
    `<span class="stat">Open: ${counts.Open}</span>` +
    `<span class="stat">Accepted: ${counts.Accept}</span>` +
    `<span class="stat">Ignored: ${counts.Ignore}</span>` +
    (VERIFIED.length ? `<span class="stat verified">Verified checks: ${VERIFIED.length}</span>` : "") +
    (CROSS.length ? `<span class="stat cross">Cross checks: ${CROSS.length}</span>` : "");

  // Summary table (issues only)
  const tableEl = document.getElementById("summaryTable");
  let thtml = '<table class="summary-table"><thead><tr><th>#</th><th>Severity</th><th>Rule ID</th><th>Summary</th></tr></thead><tbody>';
  let rowNum = 0;
  SEVERITY_ORDER.forEach(sev => {
    ISSUES.forEach((issue, idx) => {
      if (issue.severity !== sev) return;
      const key = findingKey(issue, idx);
      const st = getStatus(key);
      if (domainF && issue.domain !== domainF) return;
      if (sevF && issue.severity !== sevF) return;
      if (statusF && st !== statusF) return;
      rowNum++;
      thtml += `<tr><td>${rowNum}</td><td><span class="sev-badge ${issue.severity}">${issue.severity}</span></td><td class="mono">${esc(ruleIdStr(issue.rule_id))}</td><td>${esc(issue.summary)}</td></tr>`;
    });
  });
  thtml += '</tbody></table>';
  tableEl.innerHTML = rowNum ? thtml : '';

  let anyVisible = false;
  SEVERITY_ORDER.forEach(sev => {
    const items = grouped[sev];
    if (!items.length) return;
    anyVisible = true;

    const section = document.createElement("div");
    section.className = "severity-group";
    section.innerHTML = `<h2>${sev} (${items.length})</h2>`;

    items.forEach(({issue, idx, key, status}) => {
      const card = document.createElement("div");
      card.className = `card severity-${issue.severity} status-${status}`;
      card.innerHTML = buildIssueCard(issue, key, status);
      section.appendChild(card);
      attachCardHandlers(card, key);
    });

    container.appendChild(section);
  });

  if (!anyVisible && rowNum === 0) container.innerHTML = '<div class="empty">No issues match the current filters.</div>';

  // Static sections (verified_checks, cross_checks) — not filtered
  document.getElementById("verifiedSection").innerHTML = renderStaticSection(
    "Verified checks",
    "Analyses the reviewer performed where the result was OK. Read-only.",
    VERIFIED, "verified"
  );
  document.getElementById("crossSection").innerHTML = renderStaticSection(
    "Cross-cutting checks",
    "Design-wide analyses spanning multiple ontology rules. Read-only.",
    CROSS, "cross"
  );
}

function attachCardHandlers(card, key) {
  const toggleBtn = card.querySelector(".toggle-details");
  if (toggleBtn) {
    toggleBtn.addEventListener("click", function() {
      const det = card.querySelector(".card-details");
      det.classList.toggle("open");
      this.textContent = det.classList.contains("open") ? "Hide details" : "Show details";
    });
  }
  card.querySelectorAll(".actions button").forEach(btn => {
    btn.addEventListener("click", () => {
      statuses[key] = btn.dataset.status;
      saveStatuses(statuses);
      render();
    });
  });
}

function renderStaticSection(title, intro, items, kind) {
  if (!items.length) return "";
  const cards = items.map((it, idx) => {
    const inner = buildStaticCard(it, kind);
    return `<div class="card kind-${kind}">${inner}</div>`;
  }).join("");
  const html =
    `<div class="section"><div class="section-header">${esc(title)} (${items.length})</div>` +
    `<div class="section-intro">${esc(intro)}</div>` +
    cards + `</div>`;
  // Attach toggle handlers after insertion via setTimeout
  setTimeout(() => {
    document.querySelectorAll(`.card.kind-${kind} .toggle-details`).forEach(btn => {
      if (btn.dataset.bound) return;
      btn.dataset.bound = "1";
      btn.addEventListener("click", function() {
        const det = this.parentElement.querySelector(".card-details");
        det.classList.toggle("open");
        this.textContent = det.classList.contains("open") ? "Hide details" : "Show details";
      });
    });
  }, 0);
  return html;
}

function ruleIdStr(rid) {
  if (!rid) return "";
  if (Array.isArray(rid)) return rid.join(", ");
  return rid;
}

function renderDesignVersion() {
  // Which saved version of the design this review describes (from the
  // capture's export JSONs), plus a fingerprint of the export files.
  const el = document.getElementById("designVersion");
  const lines = [];
  (DESIGN_INFO.documents || []).forEach(d => {
    if (!d.available) { lines.push(`${d.role}: version unknown (${d.reason || "not recorded"})`); return; }
    let t = `${d.role}: ${d.name}`;
    // A KiCad document's version is its title block's revision.
    if (d.version != null) t += (d.tool === "kicad" ? ` — rev ${d.version}` : ` — version ${d.version}`) + (d.latest_version != null && d.latest_version !== d.version ? ` (latest is ${d.latest_version})` : "");
    if (d.saved_at) t += `, saved ${d.saved_at.replace("T", " ").replace("Z", " UTC")}`;
    if (d.saved_by) t += ` by ${d.saved_by}`;
    // KiCad captures (tools/kicad_capture.py): git state and whether KiCad had it open.
    if (d.git_commit) t += `, git ${d.git_commit}` + (d.git_uncommitted_changes ? " plus uncommitted changes" : "");
    if (d.open_in_kicad) t += " — open in KiCad at capture (edits not saved there are not in this review)";
    if (d.unsaved_changes) t += " — HAD UNSAVED CHANGES at capture (matches no saved version)";
    if (d.unsaved_changes_at_end && !d.unsaved_changes) t += " — capture left it modified";
    lines.push(t);
  });
  const scope = {schematic: "schematic only", board: "board layout only"}[FINDINGS_DATA.review_scope];
  if (scope) lines.unshift(`Review scope: ${scope} (partial review)`);
  // Which ThomsonLint made it, only when not main or a release (issue #40).
  const src = FINDINGS_DATA.thomsonlint_source;
  if (src && !src.release && src.branch !== "main")
    lines.push(`ThomsonLint: ${src.branch ? "branch " + src.branch : "detached HEAD"}, commit ${src.commit}`);
  if (EMBEDDED) lines.unshift(`Shared copy: exported ${EMBEDDED.exported_at.replace("T", " ").replace("Z", " UTC")} with its triage statuses`);
  if (DESIGN_INFO.fingerprint) lines.push(`Export fingerprint: ${DESIGN_INFO.fingerprint} (${DESIGN_INFO.files.length} export file${DESIGN_INFO.files.length === 1 ? "" : "s"})`);
  el.innerHTML = lines.map(esc).join("<br>");
  if (!lines.length) el.style.display = "none";
}

function imageHrefFromSource(s) {
  if (!s) return null;
  // A source names its file first, optionally followed by a locator
  // ("<file>.png — pour gap near C12"), and file names may contain spaces
  // ("exports/Motor Left/Motor Left-img-sch-p1.png"; KiCad keeps the
  // project's spaces). Take everything up to the first image extension,
  // unless that span holds a separator, i.e. the file comes after some text
  // ("Fig. 3 — foo.png"): then only the last whitespace-free word.
  const text = String(s);
  const whole = text.match(/^\s*\[?(.+?\.(?:png|jpe?g|svg))(?=$|[\s,;:)\]])/i);
  const m = whole && !/\s[—–-]\s|[:;,]\s/.test(whole[1]) ? whole : text.match(/(\S+\.(?:png|jpe?g|svg))/i);
  if (!m) return null;
  let href = m[1];
  // A path into the report's own folder resolves relative to the report —
  // also for a copy under history/<stamp>/, whose findings point at the copy.
  if (REPORT_DIR && href.indexOf(REPORT_DIR + "/") === 0) return href.substring(REPORT_DIR.length + 1);
  // The HTML report is generated alongside the PNGs in exports/, so paths
  // written as "exports/foo.png" (per the schema's repo-root convention)
  // need their leading "exports/" segment stripped to resolve correctly
  // against the report's own location.
  if (href.indexOf("exports/") === 0) {
    // ...and an export folder ("exports/<design>/foo.png") resolves the same
    // way, since the report is written into that folder.
    const parts = href.substring("exports/".length).split("/");
    if (parts.length > 1 && parts[0] !== "preview" && parts[0] !== "history") parts.shift();
    href = parts.join("/");
  }
  return href;
}

function renderImageThumb(href, alt) {
  return `<a href="${esc(href)}" target="_blank"><img src="${esc(href)}" class="evidence-thumb" loading="lazy" alt="${esc(alt || href)}"></a>`;
}

function renderSourceCell(s) {
  const href = imageHrefFromSource(s);
  if (!href) return esc(s || "");
  return `${renderImageThumb(href, s)}<div class="source">${esc(s)}</div>`;
}

function buildEvidenceHtml(evidence) {
  if (!evidence || !evidence.length) return "";
  const paramRows = evidence.filter(e => e.label && (e.datasheet || e.design || e.margin || e.verdict));
  const noteRows = evidence.filter(e => !(e.label && (e.datasheet || e.design || e.margin || e.verdict)));

  let html = "";
  if (paramRows.length) {
    html += '<table class="evidence-table"><thead><tr><th>Parameter</th><th>Datasheet / spec</th><th>Design</th><th>Margin</th><th>Verdict</th><th>Source</th></tr></thead><tbody>';
    paramRows.forEach(r => {
      const verdictKey = (r.verdict || "").replace("/", "");
      const verdictHtml = r.verdict ? `<span class="verdict verdict-${verdictKey}">${esc(r.verdict)}</span>` : "";
      const labelCell = esc(r.label) + (r.note ? `<br><span class="source">${esc(r.note)}</span>` : "");
      html += `<tr><td>${labelCell}</td><td>${esc(r.datasheet || "")}</td><td>${esc(r.design || "")}</td><td>${esc(r.margin || "")}</td><td>${verdictHtml}</td><td class="source">${renderSourceCell(r.source)}</td></tr>`;
    });
    html += '</tbody></table>';
  }
  if (noteRows.length) {
    html += '<ul class="evidence-notes">';
    noteRows.forEach(r => {
      const txt = r.note || r.label || "";
      const srcStr = r.source || "";
      const href = imageHrefFromSource(srcStr);
      const thumbHtml = href ? renderImageThumb(href, srcStr) : "";
      html += `<li>${esc(txt)} <span class="source">[${esc(srcStr)}]</span>${thumbHtml}</li>`;
    });
    html += '</ul>';
  }
  return html;
}

function paragraphs(text) {
  // Blank-line-separated paragraphs, one step each (issue #44); a single
  // newline is a line break.
  return String(text).split(/\n\s*\n/).map(p => p.trim()).filter(Boolean)
    .map(p => `<p class="para">${esc(p).replace(/\n/g, "<br>")}</p>`).join("");
}

function buildDetails(item) {
  let details = "";
  if (item.scope) details += `<dt>Scope</dt><dd>${esc(item.scope)}</dd>`;
  if (item.description) details += `<dt>Description</dt><dd>${paragraphs(item.description)}</dd>`;
  const evHtml = buildEvidenceHtml(item.evidence);
  if (evHtml) details += `<dt>Evidence</dt><dd>${evHtml}</dd>`;
  if (item.component_id && item.component_id.length) details += `<dt>Components</dt><dd>${item.component_id.map(esc).join(", ")}</dd>`;
  if (item.net_id && item.net_id.length) details += `<dt>Nets</dt><dd>${item.net_id.map(esc).join(", ")}</dd>`;
  if (item.recommended_actions && item.recommended_actions.length) details += `<dt>Recommended Actions</dt><dd><ul>${item.recommended_actions.map(a => "<li>" + esc(a) + "</li>").join("")}</ul></dd>`;
  if (item.kb_references && item.kb_references.length) details += `<dt>KB References</dt><dd>${item.kb_references.map(esc).join(", ")}</dd>`;
  return details;
}

function scopeTag(item) {
  // Schematic or board fix, visible without opening the card (issue #41).
  return ["Schematic", "Board"].includes(item.scope)
    ? `<span class="scope-tag scope-${item.scope}">${item.scope}</span>` : "";
}

function buildIssueCard(issue, key, status) {
  const details = buildDetails(issue);
  const hasDetails = details.length > 0;
  return `<div class="card-header">
    <span class="badge ${issue.severity}">${esc(issue.severity || "")}</span>
    <span class="rule-id">${esc(ruleIdStr(issue.rule_id))}</span>
    <span class="domain-tag">${esc(issue.domain || "")}</span>
    ${scopeTag(issue)}
    <div class="actions">
      <button data-status="Open" class="${status === 'Open' ? 'active-Open' : ''}">Open</button>
      <button data-status="Accept" class="${status === 'Accept' ? 'active-Accept' : ''}">Accept</button>
      <button data-status="Ignore" class="${status === 'Ignore' ? 'active-Ignore' : ''}">Ignore</button>
    </div>
  </div>
  <div class="card-summary">${esc(issue.summary || "")}</div>
  ${hasDetails ? '<button class="toggle-details">Show details</button>' : ''}
  <dl class="card-details">${details}</dl>`;
}

function buildStaticCard(item, kind) {
  const details = buildDetails(item);
  const hasDetails = details.length > 0;
  const badgeLabel = kind === "verified" ? "Verified" : "Cross";
  return `<div class="card-header">
    <span class="badge ${badgeLabel}">${badgeLabel}</span>
    <span class="rule-id">${esc(ruleIdStr(item.rule_id))}</span>
    <span class="domain-tag">${esc(item.domain || "")}</span>
  </div>
  <div class="card-summary">${esc(item.summary || "")}</div>
  ${hasDetails ? '<button class="toggle-details">Show details</button>' : ''}
  <dl class="card-details">${details}</dl>`;
}

function esc(s) { if (s === undefined || s === null) return ""; const d = document.createElement("div"); d.textContent = String(s); return d.innerHTML; }

function exportSummary() {
  let lines = [`ThomsonLint Review Summary — ${FINDINGS_DATA.project_name}`, `Date: ${FINDINGS_DATA.export_date || FINDINGS_DATA.review_date || "N/A"}`, ""];
  SEVERITY_ORDER.forEach(sev => {
    const items = ISSUES.map((issue, idx) => ({issue, key: findingKey(issue, idx)})).filter(x => x.issue.severity === sev);
    if (!items.length) return;
    lines.push(`## ${sev}`);
    items.forEach(({issue, key}) => {
      const st = getStatus(key);
      lines.push(`[${st}] ${ruleIdStr(issue.rule_id)}: ${issue.summary}`);
    });
    lines.push("");
  });
  if (VERIFIED.length) {
    lines.push("## Verified checks");
    VERIFIED.forEach(v => lines.push(`- ${ruleIdStr(v.rule_id) || "(no rule)"}: ${v.summary}`));
    lines.push("");
  }
  if (CROSS.length) {
    lines.push("## Cross checks");
    CROSS.forEach(c => lines.push(`- ${ruleIdStr(c.rule_id) || "(no rule)"}: ${c.summary}`));
    lines.push("");
  }
  const failed = () => alert("Failed to copy to clipboard.");
  if (!navigator.clipboard) { failed(); return; }
  navigator.clipboard.writeText(lines.join("\n")).then(() => alert("Summary copied to clipboard."), failed);
}

function exportFile() {
  // The page as it was generated, with the statuses in its EMBEDDED line.
  // "<" is escaped so nothing in a status can close the script element.
  const stamp = new Date().toISOString().replace(/\.\d+Z$/, "Z");
  const data = JSON.stringify({exported_at: stamp, statuses: statuses})
    .replace(/</g, "\\u003c");
  const html = PRISTINE_HTML.replace(/^const EMBEDDED = .*;$/m, () => "const EMBEDDED = " + data + ";");
  const name = FINDINGS_DATA.project_name.replace(/[^A-Za-z0-9._-]+/g, "_")
    + "-review-shared-" + stamp.slice(0, 16).replace(/[-:]/g, "").replace("T", "-") + ".html";
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([html], {type: "text/html"}));
  a.download = name;
  document.body.appendChild(a);
  a.click();
  setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 0);
}

init();
</script>
</body>
</html>"""


def _load_export(path: Path):
    raw = path.read_bytes()
    try:
        return json.loads(raw.decode("utf-8")), raw
    except (UnicodeDecodeError, json.JSONDecodeError):
        try:
            return json.loads(raw.decode("latin-1")), raw  # ULP exports are Latin-1
        except json.JSONDecodeError:
            return None, raw


def export_files(folder: Path) -> list[Path]:
    # By name, not Path order, which ignores case on Windows only.
    return sorted(folder.glob("*-thomson-export-*.json"), key=lambda p: p.name)


def own_exports(findings_path, project_name: str) -> list[Path]:
    """The ``*-thomson-export-*.json`` next to the findings file. In a shared
    (legacy flat) folder only the project's own files count."""
    exports = export_files(Path(findings_path).resolve().parent)
    if sum(p.name.endswith("-thomson-export-sch.json") for p in exports) > 1:
        owner = run_history.designs_of([p.name for p in exports])
        mine = run_history.match_design(set(owner.values()), project_name)
        if len(mine) > 1:       # can't tell which: name none rather than mix them
            mine = set()
        exports = [p for p in exports if owner.get(p.name) in mine]
    return exports


def export_digest(exports: list[Path]) -> str:
    """SHA-256 over names and contents; the review proof gives it whole, the
    report header its first 16 digits."""
    digest = hashlib.sha256()
    for p in exports:
        digest.update(p.name.encode("utf-8") + b"\0" + p.read_bytes())
    return digest.hexdigest()


def collect_design_info(findings_path: str, project_name: str) -> dict:
    """Design version + export fingerprint for the report header, from the
    capture's export JSONs."""
    exports = own_exports(findings_path, project_name)
    docs = []
    for p in exports:
        data, _ = _load_export(p)
        if not isinstance(data, dict):
            continue
        if p.name.endswith("-thomson-export-sch.json"):
            info = (data.get("project") or {}).get("document")
            role = "Schematic"
        elif p.name.endswith("-thomson-export-brd.json"):
            info = data.get("document")
            role = "Board"
        else:
            continue
        if isinstance(info, dict):
            design = info.get("design")
            docs.append({k: v for k, v in info.items() if k != "design"} | {"role": role})
            if isinstance(design, dict) and not any(
                    d["role"] == "Design" and d.get("file_id") == design.get("file_id")
                    for d in docs):
                docs.append(dict(design, role="Design", available=True))
    order = {"Design": 0, "Schematic": 1, "Board": 2}
    docs.sort(key=lambda d: order.get(d["role"], 3))  # design, schematic, board
    return {
        "documents": docs,
        "files": [p.name for p in exports],
        "fingerprint": ("sha256:" + export_digest(exports)[:16]) if exports else None,
    }


class ReportError(Exception):
    pass


def load_findings(findings_path: str) -> dict:
    try:
        with open(findings_path, encoding="utf-8") as f:
            findings = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError) as e:
        raise ReportError(f"Error reading {findings_path}: {e}") from e
    if "project_name" not in findings:
        raise ReportError("Error: findings JSON must contain 'project_name'.")
    if "issues" not in findings or not isinstance(findings["issues"], list):
        raise ReportError("Error: findings JSON must contain an 'issues' array.")
    try:
        import jsonschema
    except ImportError:
        return findings
    schema_path = os.path.join(os.path.dirname(__file__), "..", "tests", "findings_schema.json")
    if os.path.exists(schema_path):
        with open(schema_path, encoding="utf-8") as f:
            schema = json.load(f)
        try:
            jsonschema.validate(instance=findings, schema=schema)
        except jsonschema.exceptions.ValidationError as e:
            raise ReportError(f"Schema validation error: {e.message}") from e
    return findings


def safe_project_name(project_name: str) -> str:
    return run_history.file_name(project_name)


def script_json(value) -> str:
    """JSON for inside a <script> element. The HTML parser ends the element at
    "</script" (and "<!--" changes how it looks for the end) before any
    JavaScript runs, so no "<" may appear; \\u003c is the same string in JS."""
    return json.dumps(value, ensure_ascii=False).replace("<", "\\u003c")


def render_report(findings_path: str, output_dir: str | None = None) -> str:
    """Write ``<project>-review.html`` for a findings file; return its path.

    Default output: the findings file's folder. Raises ReportError.
    """
    findings = load_findings(findings_path)
    if output_dir is None:
        output_dir = os.path.dirname(os.path.abspath(findings_path))
    out = Path(output_dir).resolve()
    values = {
        "PROJECT_NAME": escape(findings["project_name"]),
        "FINDINGS_JSON": script_json(findings),
        "DESIGN_INFO": script_json(collect_design_info(findings_path, findings["project_name"])),
        "REPORT_DIR": script_json(run_history._repo_rel(Path(output_dir))),
        "RUN_STAMP": script_json(out.name if out.parent.name == "history" else None),
    }
    # In one pass: a finding may itself contain the text "{{DESIGN_INFO}}".
    html = re.sub(r"\{\{([A-Z_]+)\}\}", lambda m: values[m.group(1)], HTML_TEMPLATE)
    os.makedirs(output_dir, exist_ok=True)
    out_path = os.path.join(output_dir, safe_project_name(findings["project_name"]) + "-review.html")
    Path(out_path).write_bytes(html.encode("utf-8", "backslashreplace"))
    return out_path


def stamp_export_date(findings_path: str) -> None:
    """Give the findings file an ``export_date`` like every export has (#25),
    unless it already has one. ``review_date`` stays for older readers."""
    with open(findings_path, encoding="utf-8") as f:
        findings = json.load(f)
    if not isinstance(findings, dict) or findings.get("export_date"):
        return
    out = {}
    for k, v in findings.items():          # keep it beside review_date
        out[k] = v
        if k == "review_date":
            out["export_date"] = run_history.now_export_date()
    out.setdefault("export_date", run_history.now_export_date())
    run_history.write_json(Path(findings_path), out)


def git_source(repo: Path | None = None) -> dict | None:
    """Branch, short commit and release tag of the ThomsonLint checkout
    (issue #40); None when it is not a git checkout or git is missing."""
    repo = repo or Path(__file__).resolve().parent.parent

    def git(*args):
        try:
            r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True,
                               text=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            return None
        return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else None

    commit = git("rev-parse", "--short", "HEAD")
    if not commit:
        return None
    branch = git("rev-parse", "--abbrev-ref", "HEAD")
    return {"branch": None if branch in (None, "HEAD") else branch,
            "commit": commit,
            "release": git("describe", "--tags", "--exact-match", "HEAD")}


def stamp_source(findings_path: str, source: dict | None) -> None:
    """Record ``thomsonlint_source`` in the findings file unless it already
    has one: stored in the file, so a report regenerated later (history
    copies) still names the checkout that made the review."""
    if not source:
        return
    with open(findings_path, encoding="utf-8") as f:
        findings = json.load(f)
    if not isinstance(findings, dict) or "thomsonlint_source" in findings:
        return
    findings["thomsonlint_source"] = source
    run_history.write_json(Path(findings_path), findings)


def write_proof(findings_path: Path, stamped, args) -> None:
    """The review proof, for pull requests. Never fails a finished review."""
    try:
        import review_proof     # late: it imports this module
        proof = review_proof.write(findings_path, (stamped or {}).get("commit"),
                                   args.run_output, args.run_exit)
    except Exception as exc:
        print(f"WARNING: no review proof: {type(exc).__name__}: {exc}")
        old = findings_path.parent / run_history.PROOF_NAME
        try:
            old.unlink(missing_ok=True)
        except OSError:
            print(f"WARNING: {_shown(old)} is an earlier run's and can't be deleted; don't use it.")
        return
    if proof:
        print(f"Review proof (no design data, for pull requests): {_shown(proof)}")


def _shown(path) -> str:
    """A path for the console: relative to the repository when inside it."""
    return run_history._repo_rel(Path(path).resolve()) or str(path)


def main():
    parser = argparse.ArgumentParser(description="Generate an HTML review report from ThomsonLint findings JSON.")
    parser.add_argument("findings_json", help="Path to the findings JSON file.")
    parser.add_argument("--output", default=None,
                        help="Output directory (default: the findings file's folder).")
    # run_review.py: Claude's saved output and exit code, for the review proof.
    parser.add_argument("--run-output", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--run-exit", type=int, help=argparse.SUPPRESS)
    args = parser.parse_args()
    # Messages echo findings content; don't crash on a Windows code-page pipe.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")

    try:
        # check before touching the file
        stamped = load_findings(args.findings_json).get("thomsonlint_source")
        # Said once here, not in load_findings: render_report and the
        # history copy load it again (#33 saw it printed three times).
        print("Findings JSON validated against schema.")
        stamp_export_date(args.findings_json)
        stamp_source(args.findings_json, git_source())
        out_path = render_report(args.findings_json, args.output)
    except ReportError as e:
        print(e, file=sys.stderr)
        sys.exit(1)
    print(f"Report generated: {_shown(out_path)}")

    # The run is complete: copy it, findings and report included, to the
    # export folder's history/<stamp>/ (issue #24). Not for a report written
    # elsewhere (--output) or one regenerated inside history/.
    folder = Path(args.findings_json).resolve().parent
    if Path(out_path).resolve().parent == folder and folder.parent.name != "history":
        write_proof(Path(args.findings_json).resolve(), stamped, args)
        with open(args.findings_json, encoding="utf-8") as f:
            key = safe_project_name(json.load(f)["project_name"])
        kept = run_history.snapshot_run(folder, key)
        if kept:
            print(f"Run copied to: {_shown(kept)}")
        elif others := run_history.lookalikes(folder, key):
            review = run_history.keep_unclear(folder, key)
            print(f"Can't tell which exports are {key}'s ({', '.join(sorted(others))}); "
                  + (f"only the findings and report were copied, to: {_shown(review)}"
                     if review else "nothing was copied to history/"), file=sys.stderr)


if __name__ == "__main__":
    main()
