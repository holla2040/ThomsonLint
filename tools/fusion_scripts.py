#!/usr/bin/env python3
"""In-Fusion script templates for ThomsonLint — every ``adsk.electron`` call lives here.

The capture's base is ``fusion_mcp_electronics_read`` rows (``fusion_export.py``).
These scripts are sent through ``FusionBridge.execute_script()`` and add what
rows cannot give, or give only for the active editor. The Electronics Python
API is a preview: keeping all of it in this one module means an API change
breaks one file (plan risk R5).

Rules every script here follows:

- **Read-only unless its name says otherwise.** ``SUPPLEMENT_SCRIPT`` and
  ``ERC_READ_SCRIPT`` change nothing. ``RUN_DRC_SCRIPT`` calls ``Board.runDrc()``
  with no rules file (measured on 2707.1.23: does not set ``isModified``).
  ``ERC_SCRIPT`` reads ``Schematic.errors`` and dispatches ``ERC;`` only when
  asked to. ``COMMANDS_SCRIPT`` runs the EAGLE commands it is given.
- **Object-model lengths are integers in internal units, 320,000 per mm.**
  Every script converts to mm itself (``Units.u2mm``), so nothing downstream
  mixes them with row values (which arrive in the grid unit).
- **Feature-detect.** A member this build lacks is listed in ``missing``; a
  member that raises is listed in ``errors``. Neither stops the script.
- **One marked output line.** stdout comes back as the result message; a
  crashed earlier script can leak its stdout into the next response
  (2707.1.23), so parsers take the *last* marked line and ignore the rest.
- **The design is found from the active document**, never by name, and each
  script reports which schematic / board file it read so the caller can check
  it is the design the rows came from.
"""

from __future__ import annotations

import json
import os
import re

MARK_SUPP = "THOMSONLINT_SUPP "
MARK_DRC = "THOMSONLINT_DRC "
MARK_ERC = "THOMSONLINT_ERC "
MARK_CMD = "THOMSONLINT_CMD "

# Shared prelude: locate the schematic and board of the active document's
# design without switching tabs, and helpers for guarded access.
_PRELUDE = r'''import adsk.core, adsk.electron, json, time
def _tl_ctx():
    E = adsk.electron
    app = adsk.core.Application.get()
    out = {"fusion_build": app.version, "missing": [], "errors": []}
    U = getattr(E, "Units", None)
    if U is not None and hasattr(U, "u2mm"):
        mm = lambda v: round(U.u2mm(int(v)), 6)
    else:
        out["missing"].append("Units.u2mm")
        mm = lambda v: round(v / 320000.0, 6)
    def g(obj, name, default=None):
        """getattr that records a missing or failing member instead of raising."""
        if obj is None:
            return default
        try:
            return getattr(obj, name)
        except AttributeError:
            key = type(obj).__name__ + "." + name
            if key not in out["missing"]:
                out["missing"].append(key)
        except Exception as e:
            key = "%s.%s: %s" % (type(obj).__name__, name, str(e).replace("\n", " ")[:120])
            if key not in out["errors"] and len(out["errors"]) < 40:
                out["errors"].append(key)
        return default
    def items(coll):
        if coll is None:
            return []
        try:
            return [coll.item(i) for i in range(coll.count)]
        except Exception as e:
            out["errors"].append("iterate %s: %s" % (type(coll).__name__, str(e)[:120]))
            return []
    doc = app.activeDocument
    sch = brd = None
    out["active_document"] = doc.name if doc else None
    t = doc.objectType if doc else ""
    out["active_type"] = t.rsplit("::", 1)[-1]
    try:
        if t.endswith("SchematicDocument"):
            sch = E.SchematicDocument.cast(doc).schematic
        elif t.endswith("BoardDocument"):
            brd = E.BoardDocument.cast(doc).board
        elif t.endswith("EcadDesignDocument"):
            ed = E.EcadDesignDocument.cast(doc).ecadDesign
            try: sch = ed.schematic
            except Exception as e: out["errors"].append("EcadDesign.schematic: " + str(e)[:120])
            try: brd = ed.board
            except Exception as e: out["errors"].append("EcadDesign.board: " + str(e)[:120])
    except Exception as e:
        out["errors"].append("cast active document: " + str(e)[:120])
    # The other editor: needs its tab open (not active). A closed tab raises
    # InternalValidationError; a never-saved design returns None.
    if sch is not None and brd is None:
        try: brd = sch.linkedBoard
        except Exception as e: out["linked_board_error"] = str(e)[:160]
    if brd is not None and sch is None:
        try: sch = brd.linkedSchematic
        except Exception as e: out["linked_schematic_error"] = str(e)[:160]
    return E, app, out, mm, g, items, sch, brd
def _tl_emit(mark, out, path):
    js = json.dumps(out)
    # Too much output is discarded whole by the server: nominally over 1 MiB,
    # but 10,000 characters in a session that had run many scripts (measured
    # 2026-12-15). Anything sizeable goes through a file.
    if path and len(js) > 2000:
        with open(path, "w", encoding="utf-8") as f:
            f.write(js)
        js = json.dumps({"file": path, "bytes": len(js)})
    print(mark + js)
def _tl_msgs(r, g):
    return [str(getattr(m, "text", m))[:300] for m in list(g(r, "messages", []) or [])]
def _tl_errors(coll, mm, g, items, limit=5000):
    rows = []
    for e in items(coll)[:limit]:
        rows.append({"code": g(e, "code"), "description": g(e, "description", ""),
                     "type": g(e, "errorType"), "state": g(e, "state"),
                     "layer": g(e, "layer"), "sheet": g(e, "sheet"),
                     "x_mm": mm(g(e, "x", 0)), "y_mm": mm(g(e, "y", 0)),
                     "signature": g(e, "signature", ""),
                     "module": g(e, "moduleName", ""),
                     "s": [g(e, "s%d" % i, "") for i in range(1, 7)]})
    return rows
'''

# ---------------------------------------------------------------------------
# The read-only supplement: what the row reads cannot say, for both editors,
# from whichever tab is active.
# ---------------------------------------------------------------------------

SUPPLEMENT_SCRIPT = _PRELUDE + r'''
def run(_context):
    t0 = time.time()
    E, app, out, mm, g, items, sch, brd = _tl_ctx()
    if sch is not None:
        s = {"name": g(sch, "name", ""), "checked": g(sch, "checked"),
             "error_count": len(items(g(sch, "errors")))}
        s["classes"] = [{"number": g(c, "number"), "name": g(c, "name", ""),
                         "width_mm": mm(g(c, "width", 0)), "drill_mm": mm(g(c, "drill", 0)),
                         "clearance_mm": (mm(c.clearance) if hasattr(c, "clearance") else None)}
                        for c in items(g(sch, "classes"))]
        if s["classes"] and s["classes"][0]["clearance_mm"] is None:
            out["missing"].append("Class.clearance")
        s["variant_defs"] = [{"name": g(v, "name", ""), "active": bool(g(v, "active", False))}
                             for v in items(g(sch, "variantDefs"))]
        active = [v["name"] for v in s["variant_defs"] if v["active"]]
        s["active_variant"] = active[0] if active else None
        pv = {}
        for p in items(g(sch, "parts")):
            vs = items(g(p, "variants"))
            if vs:
                pv[p.name] = [{"variant": g(g(v, "variantDef"), "name", ""),
                               "populate": bool(g(v, "populate", True)),
                               "value": g(v, "value", ""),
                               "technology": g(v, "technology", "")} for v in vs]
        s["part_variants"] = pv
        pins = []; marks = 0
        def sheet_pins(sheet, module):
            n = 0
            for inst in items(g(sheet, "instances")):
                part = g(inst, "part")
                gate = g(inst, "gate")
                for ip in items(g(inst, "pins")):
                    net = g(ip, "net")
                    pin = g(ip, "pin")
                    row = [g(part, "name", ""), g(inst, "name", ""), g(gate, "name", ""),
                           g(ip, "name", ""), list(g(ip, "padNumbers", []) or []),
                           (net.name if net is not None else None),
                           bool(g(ip, "isUnconnectMarked", False)),
                           g(pin, "direction"), g(sheet, "number"), module]
                    pins.append(row)
            um = g(sheet, "unconnectMarks")
            return um.count if um is not None else 0
        for sh in items(g(sch, "sheets")):
            marks += sheet_pins(sh, "")
        mods = g(sch, "modules")
        for m in items(mods):
            for sh in items(g(m, "sheets")):
                marks += sheet_pins(sh, g(m, "name", "?"))
        s["pin_columns"] = ["part", "instance", "gate", "pin", "pads", "net",
                            "unconnect_marked", "direction", "sheet", "module"]
        s["pins"] = pins
        s["unconnect_mark_count"] = marks
        s["counts"] = {"parts": len(items(g(sch, "parts"))), "nets": len(items(g(sch, "nets"))),
                       "sheets": len(items(g(sch, "sheets"))), "modules": len(items(mods))}
        out["schematic"] = s
    if brd is not None:
        b = {"name": g(brd, "name", ""), "checked": g(brd, "checked")}
        errs = items(g(brd, "errors"))
        by = {}
        for e in errs:
            k = "%s/%s" % (g(e, "errorType"), g(e, "state"))
            by[k] = by.get(k, 0) + 1
        b["error_count"] = len(errs); b["errors_by_type_state"] = by
        def cref(c):
            if c is None:
                return None
            el = g(c, "element"); ct = g(c, "contact")
            return {"ref": g(el, "name", ""), "pad": g(ct, "name", ""), "name": g(c, "name", "")}
        aws = []
        for a in items(g(brd, "airWires")):
            sp = g(a, "startPoint"); ep = g(a, "endPoint")
            aws.append({"signal": g(g(a, "signal"), "name", ""),
                        "from": cref(g(a, "startContact")), "to": cref(g(a, "endContact")),
                        "length_mm": mm(g(a, "length", 0)),
                        "x1_mm": mm(sp.x) if sp else None, "y1_mm": mm(sp.y) if sp else None,
                        "x2_mm": mm(ep.x) if ep else None, "y2_mm": mm(ep.y) if ep else None})
        b["airwires"] = aws
        b["elements"] = {e.name: [bool(g(e, "populate", True)), bool(g(e, "locked", False))]
                         for e in items(g(brd, "elements"))}
        sig = {}
        for s_ in items(g(brd, "signals")):
            aw = g(s_, "airWires"); pp = g(s_, "polyPours")
            sig[s_.name] = {"total_length_mm": mm(g(s_, "totalLength", 0)),
                            "airwire_count": aw.count if aw is not None else None,
                            "class": g(g(s_, "netClass"), "name", ""),
                            "pour_layers": [g(p, "layer") for p in items(pp)]}
        b["signals"] = sig
        b["classes"] = [{"number": g(c, "number"), "name": g(c, "name", ""),
                         "clearance_mm": (mm(c.clearance) if hasattr(c, "clearance") else None)}
                        for c in items(g(brd, "classes"))]
        b["variant_defs"] = [{"name": g(v, "name", ""), "active": bool(g(v, "active", False))}
                             for v in items(g(brd, "variantDefs"))]
        b["counts"] = {"elements": len(b["elements"]), "signals": len(sig)}
        out["board"] = b
    out["modified"] = {d.name: bool(d.isModified) for d in
                       [app.documents.item(i) for i in range(app.documents.count)]}
    out["seconds"] = round(time.time() - t0, 3)
    _tl_emit("THOMSONLINT_SUPP ", out, __TL_PATH__)
'''

# ---------------------------------------------------------------------------
# Fresh DRC. No rules file is ever passed: runDrc(file) replaces the board's
# rules. Measured on 2707.1.23: runDrc() takes 0.02-0.24 s, opens no dialog,
# leaves isModified False, keeps approved errors approved, does not refill
# pours whose fillVisible is False.
# ---------------------------------------------------------------------------

RUN_DRC_SCRIPT = _PRELUDE + r'''
def run(_context):
    E, app, out, mm, g, items, sch, brd = _tl_ctx()
    if brd is None:
        out["ran"] = False; out["reason"] = "no board reachable from the active document"
    elif not hasattr(brd, "runDrc"):
        out["ran"] = False; out["reason"] = "Board.runDrc is not in this Fusion build"
    else:
        before = {d.name: bool(d.isModified) for d in
                  [app.documents.item(i) for i in range(app.documents.count)]}
        out["board"] = g(brd, "name", "")
        out["checked_before"] = g(brd, "checked")
        out["error_count_before"] = len(items(g(brd, "errors")))
        t = time.time()
        try:
            brd.runDrc()
            out["ran"] = True
        except Exception as e:
            out["ran"] = False; out["reason"] = str(e)[:300]
        out["seconds"] = round(time.time() - t, 3)
        out["checked_after"] = g(brd, "checked")
        out["errors"] = _tl_errors(g(brd, "errors"), mm, g, items)
        after = {d.name: bool(d.isModified) for d in
                 [app.documents.item(i) for i in range(app.documents.count)]}
        out["modified_by_drc"] = sorted(n for n in after if after[n] and not before.get(n))
        pours = []
        for s_ in items(g(brd, "signals")):
            for p in items(g(s_, "polyPours")):
                pours.append(bool(g(p, "fillVisible", True)))
        out["pours"] = len(pours); out["pours_unfilled"] = pours.count(False)
    _tl_emit("THOMSONLINT_DRC ", out, __TL_PATH__)
'''

# ---------------------------------------------------------------------------
# ERC. There is no Schematic.runErc(); the ERC; command through
# executeCommands ran silently on 2707.1.23 and filled Schematic.errors.
# __TL_RUN__ False = read the existing list only (changes nothing at all).
# ---------------------------------------------------------------------------

ERC_SCRIPT = _PRELUDE + r'''
def run(_context):
    E, app, out, mm, g, items, sch, brd = _tl_ctx()
    out["ran"] = False
    if sch is None:
        out["reason"] = "no schematic reachable from the active document"
    else:
        out["schematic"] = g(sch, "name", "")
        out["checked_before"] = g(sch, "checked")
        if __TL_RUN__:
            before = {d.name: bool(d.isModified) for d in
                      [app.documents.item(i) for i in range(app.documents.count)]}
            t = time.time()
            try:
                ci = sch.createCommandInput()
                ci.add("ERC;")
                res = sch.executeCommands(ci)
                out["ran"] = bool(g(res, "success", False))
                out["command_status"] = [[g(r, "status"), _tl_msgs(r, g)]
                                         for r in list(g(res, "commandResults", []) or [])]
            except Exception as e:
                out["reason"] = str(e)[:300]
            out["seconds"] = round(time.time() - t, 3)
            after = {d.name: bool(d.isModified) for d in
                     [app.documents.item(i) for i in range(app.documents.count)]}
            out["modified_by_erc"] = sorted(n for n in after if after[n] and not before.get(n))
        out["checked_after"] = g(sch, "checked")
        out["errors"] = _tl_errors(g(sch, "errors"), mm, g, items)
    _tl_emit("THOMSONLINT_ERC ", out, __TL_PATH__)
'''

# ---------------------------------------------------------------------------
# EAGLE command batch with per-command status (EcadDrawing.executeCommands),
# the supported replacement for the undocumented Electron.run text command.
# __TL_TARGET__: "active" | "schematic" | "board" (works on an inactive tab).
# ---------------------------------------------------------------------------

COMMANDS_SCRIPT = _PRELUDE + r'''
def run(_context):
    E, app, out, mm, g, items, sch, brd = _tl_ctx()
    target = __TL_TARGET__
    if target == "active":
        drawing = sch if out["active_type"] == "SchematicDocument" else brd
    else:
        drawing = sch if target == "schematic" else brd
    out["ran"] = False
    if drawing is None or not hasattr(drawing, "executeCommands"):
        out["reason"] = "no %s with executeCommands reachable" % target
    else:
        try:
            ci = drawing.createCommandInput()
            for c in __TL_COMMANDS__:
                ci.add(c)
            ci.stopOnError = True
            res = drawing.executeCommands(ci)
            out["ran"] = True
            out["success"] = bool(g(res, "success", False))
            out["started"] = g(res, "startedCommandCount")
            out["results"] = [{"command": g(r, "command", ""), "status": g(r, "status"),
                               "messages": _tl_msgs(r, g)}
                              for r in list(g(res, "commandResults", []) or [])]
        except Exception as e:
            out["reason"] = str(e)[:300]
    _tl_emit("THOMSONLINT_CMD ", out, None)
'''


def _fill(template: str, **values) -> str:
    """Substitute ``__TL_NAME__`` placeholders with Python literals (``repr``)."""
    src = template
    for key, value in values.items():
        src = src.replace(f"__TL_{key.upper()}__", repr(value))
    return src


def supplement_script(path: str | None = None) -> str:
    return _fill(SUPPLEMENT_SCRIPT, path=path)


def run_drc_script(path: str | None = None) -> str:
    return _fill(RUN_DRC_SCRIPT, path=path)


def erc_script(run: bool, path: str | None = None) -> str:
    return _fill(ERC_SCRIPT, run=bool(run), path=path)


def commands_script(commands: list[str], target: str = "active") -> str:
    if target not in ("active", "schematic", "board"):
        raise ValueError(f"target must be active, schematic or board, not {target!r}")
    return _fill(COMMANDS_SCRIPT, commands=list(commands), target=target)


def _local_path(path: str) -> str:
    """A path Fusion wrote to, as this side sees it: under WSL (legacy)
    ``C:/x`` is ``/mnt/c/x``."""
    if os.name != "nt" and re.match(r"[A-Za-z]:[\\/]", path):
        return f"/mnt/{path[0].lower()}/" + path[3:].replace("\\", "/")
    return path


def parse_marked(message: str, mark: str) -> dict | None:
    """The payload of the last ``mark`` line in a script result message.

    A payload of ``{"file": path}`` (more than stdout can be trusted with) is
    read from that file. Returns None when there is no marked line or it is not JSON.
    """
    found = None
    for line in (message or "").splitlines():
        if line.startswith(mark):
            found = line[len(mark):]
    if found is None:
        return None
    try:
        doc = json.loads(found)
        if isinstance(doc, dict) and set(doc) == {"file", "bytes"}:
            with open(_local_path(doc["file"]), encoding="utf-8") as f:
                doc = json.load(f)
    except (ValueError, OSError):
        return None
    return doc if isinstance(doc, dict) else None


def run_script(bridge, source: str, mark: str) -> dict:
    """Run one of the scripts; always returns a dict with ``available``.

    A latched execute channel, a crash or unparseable output gives
    ``{"available": False, "reason": ...}`` — the capture must carry on.
    """
    try:
        result = bridge.execute_script(source)
    except Exception as exc:  # BridgeError, timeouts, bad JSON from the server
        return {"available": False, "reason": str(exc)[:200]}
    doc = parse_marked(result.get("message", ""), mark) if result.get("success", True) else None
    if doc is None:
        reason = result.get("error") or result.get("message") or "no result"
        return {"available": False, "reason": str(reason)[:200]}
    doc["available"] = True
    return doc
