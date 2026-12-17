"""Read-only scripts run inside Fusion: the ``adsk.electron`` object model.

The row reader (:mod:`live_design`) asks ``fusion_mcp_electronics_read`` for
tables. This module asks one script (``fusion_mcp_execute``) to walk the
object model and print one JSON document. Measured on Fusion 2707.1.23
(``C:\\Users\\holla\\fusion\\api-probe-2707.1.23.md``):

- The object model reads the **board while the schematic is the active tab**
  (``Schematic.linkedBoard``) and the reverse, as long as the other tab is
  open. The row reader cannot: its tables follow the active tab.
- It knows **which design it is reading**. The row reader, with a design
  (``.fprj``) tab active and several designs open, returns another design's
  schematic with no error. :func:`active_context` is the guard for that.
- Coordinates are integers in internal units, **320,000 per mm**. Everything
  leaving this module is in millimetres.

⛔ **No script may read many pins, nets or pads.** On 2026-12-16 Fusion 2707.1.23
hung and Windows closed it while another project's script read every pin-to-pad
connection of 15 ICs back to back, a 100-pin one among them. So the snapshot
(all that ``bom.csv`` and ``cpl.csv`` need) reads no pin, net or library pad.
Whoever needs those calls :func:`read_details`, which asks for one part per
script and at most ``DETAIL_PIECE`` pins or pads at a time, each script with its
own ``PIECE_TIMEOUT``. If Fusion does not answer, nothing more is sent
(:class:`FusionNotAnswering`). The preflight's lists are paged the same way.

⛔ Every script here is **getters only**. Hendley never changes a design: no
setter, no ``add…``, no ``deleteMe``, no ``route…``, no ``runDrc``, no
``executeCommands``, no ``get3dPcbDesign``. ``tests/test_object_model.py``
holds that line by scanning the script text.
"""

from __future__ import annotations

import json
import urllib.error
from collections import Counter

from .bridge import BridgeError

UNITS_PER_MM = 320000

# See the module docstring: large reads hung Fusion on 2026-12-16.
DETAIL_PIECE = 40  # pins or pads of ONE part per script
PREFLIGHT_PIECE = 100  # unrouted connections and errors per script
PIECE_TIMEOUT = 15  # seconds for each of these small scripts

# Error.errorType as Fusion returns it (measured; the ErrorTypes enum is off by
# one: it says 0/1/2/3). Error.state matches its enum.
ERROR_TYPES = {1: "warning", 2: "error", 4: "airwire"}
ERROR_STATES = {0: "active", 1: "processed", 2: "approved"}

# Shared by every script. Fusion runs script text in one persistent __main__
# namespace shared with every other client, so every name is prefixed and each
# script defines its own run(): a script without one re-runs the last client's.
_PRELUDE = r'''
import json
import adsk.core
import adsk.electron

def _hendley_context():
    """Find the schematic and board of the ACTIVE document's design."""
    E = adsk.electron
    app = adsk.core.Application.get()
    doc = app.activeDocument
    ctx = {"fusionVersion": app.version, "activeDocument": doc.name if doc else None,
           "activeKind": "other", "documents": [], "notes": []}
    for i in range(app.documents.count):
        d = app.documents.item(i)
        ctx["documents"].append({"name": d.name, "type": d.objectType.split("::")[-1],
                                 "modified": bool(d.isModified)})
    sch = brd = None
    if doc is not None:
        kind = doc.objectType.split("::")[-1]
        if kind == "SchematicDocument":
            ctx["activeKind"] = "schematic"
            sch = E.SchematicDocument.cast(doc).schematic
            try:
                brd = sch.linkedBoard
            except Exception as exc:
                ctx["notes"].append("board not readable: %s" % str(exc).splitlines()[0])
        elif kind == "BoardDocument":
            ctx["activeKind"] = "board"
            brd = E.BoardDocument.cast(doc).board
            try:
                sch = brd.linkedSchematic
            except Exception as exc:
                ctx["notes"].append("schematic not readable: %s" % str(exc).splitlines()[0])
        elif kind == "EcadDesignDocument":
            ctx["activeKind"] = "design"
            design = E.EcadDesignDocument.cast(doc).ecadDesign
            for attr in ("schematic", "board"):
                try:
                    if attr == "schematic":
                        sch = design.schematic
                    else:
                        brd = design.board
                except Exception as exc:
                    ctx["notes"].append("%s not readable: %s" % (attr, str(exc).splitlines()[0]))
    ctx["schematicPath"] = sch.name if sch else None
    ctx["boardPath"] = brd.name if brd else None
    return ctx, sch, brd
'''

CONTEXT_SCRIPT = _PRELUDE + r'''
def run(_context):
    ctx, _sch, _brd = _hendley_context()
    print("HENDLEY-JSON:" + json.dumps(ctx))
'''

SNAPSHOT_SCRIPT = _PRELUDE + r'''
def _hendley_snapshot():
    ctx, sch, brd = _hendley_context()
    out = {"context": ctx, "sheets": [], "parts": [], "devices": [], "deviceSets": [],
           "packages": [], "elements": None}
    if sch is None:
        return out
    pkg_ids, dev_ids, set_ids = {}, {}, {}

    def note(text):
        if len(ctx["notes"]) < 20:
            ctx["notes"].append(text)

    def package_id(pkg):
        if pkg is None:
            return 0
        key = (pkg.library, pkg.name)
        if key not in pkg_ids:
            pkg_ids[key] = len(pkg_ids) + 1
            row = {
                "object_id": pkg_ids[key], "name": pkg.name, "headline": pkg.headline,
                "library": pkg.library, "library_urn": pkg.libraryUrn, "urn": pkg.urn,
                "locally_modified": bool(pkg.locallyModified),
                "library_locally_modified": bool(pkg.libraryLocallyModified)}
            out["packages"].append(row)
        return pkg_ids[key]

    def deviceset_id(ds):
        if ds is None:
            return 0
        key = (ds.library, ds.name)
        if key not in set_ids:
            set_ids[key] = len(set_ids) + 1
            out["deviceSets"].append({
                "object_id": set_ids[key], "name": ds.name, "library": ds.library,
                "library_urn": ds.libraryUrn, "library_version": ds.libraryVersion,
                "urn": ds.urn, "locally_modified": bool(ds.locallyModified),
                "library_locally_modified": bool(ds.libraryLocallyModified),
                "prefix": ds.prefix})
        return set_ids[key]

    def device_id(dev, ds):
        if dev is None:
            return 0
        key = (ds.library if ds else "", ds.name if ds else "", dev.name)
        if key not in dev_ids:
            dev_ids[key] = len(dev_ids) + 1
            out["devices"].append({
                "object_id": dev_ids[key], "name": dev.name,
                "package_object_id": package_id(dev.package),
                "device_set_object_id": deviceset_id(ds),
                "library_urn": dev.libraryUrn, "library_version": dev.libraryVersion})
        return dev_ids[key]

    sheets = sch.sheets
    for i in range(sheets.count):
        s = sheets.item(i)
        out["sheets"].append({"number": s.number, "name": s.name})
    parts = sch.parts
    for i in range(parts.count):
        p = parts.item(i)
        ds, dev = p.deviceset, p.device
        attrs = p.attributes
        row = {"object_id": i + 1, "name": p.name, "value": p.value,
               "deviceset_object_id": deviceset_id(ds), "device_object_id": device_id(dev, ds),
               "attributes": [[a.name, a.value, bool(a.fromDevice)]
                              for a in (attrs.item(j) for j in range(attrs.count))]}
        out["parts"].append(row)
    if brd is not None:
        out["elements"] = []
        els = brd.elements
        for i in range(els.count):
            e = els.item(i)
            out["elements"].append({
                "name": e.name, "x": e.x, "y": e.y, "angle": e.angle,
                "mirror": bool(e.mirror), "populate": bool(e.populate),
                "locked": bool(e.locked), "package": e.package.name if e.package else None})
    return out

def run(_context):
    print("HENDLEY-JSON:" + json.dumps(_hendley_snapshot()))
'''

# One part's pins ("pins") or its library package's pads ("land"), items
# start..start+limit only. Never widen this to several parts.
DETAIL_SCRIPT = _PRELUDE + r'''
def _hendley_detail(request):
    ctx, sch, brd = _hendley_context()
    part = None
    if sch is not None and request["index"] < sch.parts.count:
        part = sch.parts.item(request["index"])
    if part is None or part.name != request["name"]:
        return {"error": "the design changed while it was being read"}
    first, last = request["start"], request["start"] + request["limit"]
    out = {"total": 0}

    def piece(items):
        """The items of this list that fall inside first..last."""
        base = out["total"]
        out["total"] = base + items.count
        for i in range(max(first - base, 0), min(last - base, items.count)):
            yield items.item(i)

    if request["what"] == "land":
        pkg = part.device.package
        out["smds"] = [[s.name, s.x, s.y, s.dx, s.dy, s.angle, s.layer] for s in piece(pkg.smds)]
        out["pads"] = [[p.name, p.x, p.y, p.drill, p.diameter] for p in piece(pkg.pads)]
        return out
    out["gates"] = []
    insts = part.instances
    for j in range(insts.count):
        inst = insts.item(j)
        gate = inst.gate
        sheet = inst.sheet  # a sheet NUMBER on 2707.1.23
        pins = []
        for q in piece(inst.pins):
            net = q.net
            pins.append([q.name, net.name if net else None, list(q.padNumbers),
                         bool(q.isUnconnectMarked)])
        out["gates"].append({
            "instance": inst.name,
            "sheet": sheet if isinstance(sheet, int) else getattr(sheet, "number", None),
            "symbol": gate.symbol.name if gate and gate.symbol else None,
            "pins": pins})
    return out

def run(_context):
    request = json.loads(__HENDLEY_REQUEST__)
    try:
        out = _hendley_detail(request)
    except Exception as exc:
        out = {"error": str(exc).splitlines()[0] if str(exc) else type(exc).__name__}
    print("HENDLEY-JSON:" + json.dumps(out))
'''

PREFLIGHT_SCRIPT = _PRELUDE + r'''
def run(_context):
    request = json.loads(__HENDLEY_REQUEST__)
    first, last = request["start"], request["start"] + request["limit"]
    ctx, sch, brd = _hendley_context()
    out = {"context": ctx, "board": None, "schematic": None}
    if brd is not None:
        air = brd.airWires
        by_signal = {}
        for i in range(first, min(last, air.count)):
            name = air.item(i).signal.name
            by_signal[name] = by_signal.get(name, 0) + 1
        errs = brd.errors
        out["board"] = {
            "checked": bool(brd.checked), "airwires": air.count, "airwiresBySignal": by_signal,
            "errorCount": errs.count,
            "errors": [[e.errorType, e.state, e.code, e.description, e.layer, e.x, e.y]
                       for e in (errs.item(i) for i in range(first, min(last, errs.count)))]}
    if sch is not None:
        errs = sch.errors
        out["schematic"] = {
            "checked": bool(sch.checked), "errorCount": errs.count,
            "errors": [[e.errorType, e.state, e.code, e.description, e.sheet, e.s1, e.s2, e.s3]
                       for e in (errs.item(i) for i in range(first, min(last, errs.count)))]}
    print("HENDLEY-JSON:" + json.dumps(out))
'''

LIBRARY_SCRIPT = _PRELUDE + r'''
def run(_context):
    E = adsk.electron
    request = json.loads(__HENDLEY_REQUEST__)
    out = {"queries": []}
    try:
        manager = E.LibraryManager.get()
    except Exception as exc:
        manager = None
        out["error"] = str(exc)
    if manager is not None:
        for name, sql, limit in request["queries"]:
            try:
                result = manager.executeQuery(sql, limit)
                out["queries"].append({"name": name, "rows": json.loads(result.toJson()),
                                       "truncated": bool(result.truncated)})
            except Exception as exc:
                out["queries"].append({"name": name, "error": str(exc)})
    print("HENDLEY-JSON:" + json.dumps(out))
'''


class FusionNotAnswering(BridgeError):
    """Fusion hung or went away. Send it nothing more in this run."""


def _with_request(script: str, request: dict) -> str:
    return script.replace("__HENDLEY_REQUEST__", repr(json.dumps(request)))


def _execute(bridge, source: str, timeout: int | None, doing: str) -> dict:
    """``execute_script`` with its own time limit, and a hang said in words."""
    usual = getattr(bridge, "timeout", None)
    if timeout and usual:
        bridge.timeout = min(timeout, usual)
    limit = getattr(bridge, "timeout", None)
    try:
        return bridge.execute_script(source) or {}
    except (TimeoutError, ConnectionError, urllib.error.URLError) as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, TimeoutError):
            what = f"did not answer within {limit} s" if limit else "did not answer"
        elif isinstance(exc, urllib.error.URLError):
            raise  # never reached: the CLI explains the setup
        else:
            what = "closed the connection"
        raise FusionNotAnswering(
            f"Fusion {what} while {doing}. Stopped; nothing more was sent. Look at the "
            "Fusion window: it may be hung, or waiting on a dialog") from exc
    finally:
        if timeout and usual:
            bridge.timeout = usual


def run_script(bridge, source: str, timeout: int | None = None,
               doing: str = "running a read-only script") -> dict:
    """Run one read-only script and return the JSON document it printed.

    The marker is searched for, never assumed to be first: a script that
    crashed Fusion's handler leaves its output at the start of the next
    client's response (probe 7.3).
    """
    result = _execute(bridge, source, timeout, doing)
    if result.get("success") is False:
        detail = str(result.get("error") or result.get("message") or result)
        if "command dialog is open" in detail:
            detail += (" — Fusion's script channel is latched; press Esc once in "
                       "the Fusion window, then retry")
        raise BridgeError(f"Fusion refused the read-only script: {detail}")
    message = str(result.get("message") or "")
    for line in reversed(message.splitlines()):
        if line.startswith("HENDLEY-JSON:"):
            return json.loads(line[len("HENDLEY-JSON:"):])
    if "exceeded 1 MiB" in message:
        raise BridgeError("the design snapshot exceeded Fusion's 1 MiB script output limit")
    raise BridgeError(f"the read-only script returned no data: {message[:200]!r}")


def mm(units: float) -> float:
    """Internal units → millimetres (320,000 per mm, measured)."""
    return units / UNITS_PER_MM


# ---------------------------------------------------------------------------
# Which design is this?
# ---------------------------------------------------------------------------

def active_context(bridge) -> dict | None:
    """What Fusion has active, or ``None`` when the script channel cannot say."""
    if not hasattr(bridge, "execute_script"):
        return None
    try:
        return run_script(bridge, CONTEXT_SCRIPT)
    except Exception:  # noqa: BLE001 — the guard is advisory when scripts are down
        return None


def _same_file(a: str | None, b: str | None) -> bool:
    """Same drawing? Compares the file name without folder or extension:
    after a Fusion restart the object model names the drawing by its document
    name (``temp sch``) while the rows still carry ``temp sch.sch``."""
    if not (a and b):
        return False

    def stem(path: str) -> str:
        leaf = path.replace("\\", "/").rsplit("/", 1)[-1].lower()
        return leaf.rsplit(".", 1)[0] if leaf.endswith((".sch", ".brd")) else leaf

    return stem(a) == stem(b)


def check_rows_match_active_design(bridge, entity: str, row_path: str | None) -> None:
    """Refuse rows that came from a design other than the active one.

    Measured on 2707.1.23: with a design (``.fprj``) tab active and several
    designs open, ``fusion_mcp_electronics_read`` returned the schematic of a
    *different* open design, with no error. The object model does know which
    design is active, and both sides name the drawing by the same temp-file
    path, so the two are compared. No answer from the script channel (an
    older build, a latched channel) means no check, as before.
    """
    if not row_path:
        return
    ctx = active_context(bridge)
    if not ctx:
        return
    expected = ctx.get("schematicPath" if entity == "schematic" else "boardPath")
    if not expected or _same_file(expected, row_path):
        return

    def leaf(path: str) -> str:
        return path.replace("\\", "/").rsplit("/", 1)[-1]

    hint = (" The design tab is active: click the design's schematic tab in "
            "Fusion and run again." if ctx.get("activeKind") == "design" else "")
    raise BridgeError(
        f"Fusion returned the {entity} of another open design: the rows are from "
        f"'{leaf(row_path)}' but the active document '{ctx.get('activeDocument')}' "
        f"belongs to '{leaf(expected)}'. Nothing was read.{hint}")


# ---------------------------------------------------------------------------
# The single-script reader
# ---------------------------------------------------------------------------

def read_snapshot(bridge) -> dict:
    """What the BOM and the placement file need — parts, attributes, library
    identity and board placements — in one read-only script. No pins, nets or
    library pads: see :func:`read_details` and the module docstring."""
    snap = run_script(bridge, SNAPSHOT_SCRIPT, doing="reading the parts and placements")
    ctx = snap.get("context") or {}
    if not ctx.get("schematicPath"):
        raise BridgeError(
            "no schematic readable from the active Fusion document "
            f"'{ctx.get('activeDocument')}' ({ctx.get('activeKind')}); open the "
            "design's schematic tab" + "".join(f"; {n}" for n in ctx.get("notes") or []))
    return snap


def _read_pieces(bridge, index: int, name: str, what: str, doing: str) -> list[dict]:
    """Every piece of one part's pins or land, one small script each."""
    pieces, start = [], 0
    while True:
        out = run_script(bridge, _with_request(DETAIL_SCRIPT, {
            "index": index, "name": name, "what": what, "start": start,
            "limit": DETAIL_PIECE}), timeout=PIECE_TIMEOUT, doing=doing)
        if out.get("error"):
            raise BridgeError(out["error"])
        pieces.append(out)
        start += DETAIL_PIECE
        if start >= out["total"]:
            return pieces


def read_details(bridge, snap: dict) -> None:
    """Add each part's symbols and pin nets, and each package's pads, to a
    snapshot. Evidence for the app's readings, never needed for the order files.

    One part per script, a big part in several. What cannot be read is noted and
    left out, but a Fusion that stops answering stops the whole read.
    """
    notes = snap["context"].setdefault("notes", [])
    devices = {d["object_id"]: d for d in snap.get("devices") or []}
    packages = {p["object_id"]: p for p in snap.get("packages") or []}
    measured = set()
    for index, part in enumerate(snap.get("parts") or []):
        package_id = (devices.get(part.get("device_object_id")) or {}).get("package_object_id")
        if not package_id:
            continue  # a supply symbol or a frame: not a part
        name = part["name"]
        try:
            pieces = _read_pieces(bridge, index, name, "pins", f"reading the pins of {name}")
            gates = pieces[0]["gates"]
            for later in pieces[1:]:
                for gate, more in zip(gates, later["gates"]):
                    gate["pins"] += more["pins"]
            part["gates"] = gates
        except FusionNotAnswering:
            raise
        except BridgeError as exc:
            notes.append(f"symbol/pins of {name} not readable: {exc}")
        package = packages.get(package_id)
        if package is None or package_id in measured:
            continue
        measured.add(package_id)
        try:
            pieces = _read_pieces(bridge, index, name, "land",
                                  f"reading the pads of {package['name']} ({name})")
            for key in ("smds", "pads"):
                package[key] = [row for piece in pieces for row in piece[key]]
        except FusionNotAnswering:
            raise
        except BridgeError as exc:
            notes.append(f"land of {package['name']} not readable: {exc}")


def land_geometry(package: dict) -> dict | None:
    """Measure a library package's land from its pads. Python measures and
    compares; it never names the package (the catalog does that).

    All lengths in mm. ``pitch`` is the commonest centre-to-centre distance
    between neighbouring pads; ``rowSpan`` the extent of the pad centres on
    each axis (for a two-row package, the row-to-row distance is one of them);
    ``copper`` the extent of the copper itself. ``largestPad`` is reported
    only when one pad is at least four times the area of the typical pad — an
    exposed/thermal pad.
    """
    lands = []
    for name, x, y, dx, dy, angle, layer in package.get("smds") or []:
        w, h = (dy, dx) if round(angle) % 180 == 90 else (dx, dy)
        lands.append({"name": name, "x": mm(x), "y": mm(y), "w": mm(w), "h": mm(h),
                      "smd": True, "layer": layer})
    for name, x, y, drill, diameter in package.get("pads") or []:
        size = mm(diameter) if diameter else None  # 0 = set by the design rules
        lands.append({"name": name, "x": mm(x), "y": mm(y), "w": size, "h": size,
                      "smd": False, "drill": mm(drill)})
    if not lands:
        return None

    def r(value: float) -> float:
        return round(value, 4)

    nearest = []
    for a in lands:
        d = min((((a["x"] - b["x"]) ** 2 + (a["y"] - b["y"]) ** 2) ** 0.5
                 for b in lands if b is not a), default=None)
        if d:
            nearest.append(round(d, 3))
    xs, ys = [p["x"] for p in lands], [p["y"] for p in lands]
    sized = [p for p in lands if p["w"]]
    out: dict = {
        "pads": len(lands),
        "smdPads": sum(1 for p in lands if p["smd"]),
        "throughHolePads": sum(1 for p in lands if not p["smd"]),
        "rowSpan": {"x": r(max(xs) - min(xs)), "y": r(max(ys) - min(ys))},
    }
    if nearest:
        out["pitch"] = Counter(nearest).most_common(1)[0][0]
    if sized:
        out["copper"] = {
            "x": r(max(p["x"] + p["w"] / 2 for p in sized) - min(p["x"] - p["w"] / 2 for p in sized)),
            "y": r(max(p["y"] + p["h"] / 2 for p in sized) - min(p["y"] - p["h"] / 2 for p in sized))}
        common = Counter((r(p["w"]), r(p["h"])) for p in sized).most_common(1)[0][0]
        out["padSize"] = {"x": common[0], "y": common[1]}
        big = max(sized, key=lambda p: p["w"] * p["h"])
        if len(sized) > 2 and big["w"] * big["h"] >= 4 * common[0] * common[1]:
            out["largestPad"] = {"name": big["name"], "x": r(big["w"]), "y": r(big["h"])}
    drills = sorted({r(p["drill"]) for p in lands if not p["smd"]})
    if drills:
        out["drills"] = drills
    return out


def land_summary(geometry: dict | None) -> str:
    """The measured land as one line of evidence for the agent, e.g.
    ``measured land: 16 SMD pads, pitch 1.27 mm, pad centres span 5.4 x 8.89 mm,
    pad 0.6 x 1.55 mm``. Numbers only: it does not name a package."""
    if not geometry:
        return ""
    smd, th = geometry.get("smdPads", 0), geometry.get("throughHolePads", 0)
    kinds = " + ".join(x for x in (f"{smd} SMD" if smd else "",
                                   f"{th} through-hole" if th else "") if x)
    bits = [f"{kinds} pad(s)"]
    if geometry.get("pitch"):
        bits.append(f"pitch {geometry['pitch']:g} mm")
    span = geometry.get("rowSpan") or {}
    bits.append(f"pad centres span {span.get('x', 0):g} x {span.get('y', 0):g} mm")
    if geometry.get("copper"):
        bits.append(f"copper extent {geometry['copper']['x']:g} x {geometry['copper']['y']:g} mm")
    if geometry.get("padSize"):
        bits.append(f"pad {geometry['padSize']['x']:g} x {geometry['padSize']['y']:g} mm")
    if geometry.get("largestPad"):
        big = geometry["largestPad"]
        bits.append(f"largest pad {big['name']} {big['x']:g} x {big['y']:g} mm")
    if geometry.get("drills"):
        bits.append("drill " + "/".join(f"{d:g}" for d in geometry["drills"]) + " mm")
    return "measured land: " + ", ".join(bits)


def _schematic_context(part_row: dict) -> dict | None:
    """The library author's symbol name(s) and what each pin connects to."""
    gates = part_row.get("gates") or []
    symbols = [g["symbol"] for g in gates if g.get("symbol")]
    pins = []
    for gate in gates:
        for name, net, pad_numbers, no_connect in gate.get("pins") or []:
            pin = {"pin": name, "net": net}
            if pad_numbers:
                pin["pads"] = pad_numbers
            if no_connect:
                pin["noConnect"] = True
            pins.append(pin)
    if not symbols and not pins:
        return None
    return {"symbols": list(dict.fromkeys(symbols)), "pins": pins,
            "sheets": sorted({g["sheet"] for g in gates if g.get("sheet") is not None})}


def snapshot_rows(snap: dict) -> dict:
    """The snapshot as the tables the row reader works on, so both readers
    share one part-building rule (:func:`live_design.parts_from_rows`)."""
    geometry = {p["object_id"]: land_geometry(p) for p in snap.get("packages") or []}
    return {
        "parts": [{k: v for k, v in p.items() if k not in ("attributes", "gates")}
                  for p in snap.get("parts") or []],
        "attributes": {p["object_id"]: {name: value for name, value, _ in p["attributes"]}
                       for p in snap.get("parts") or [] if p.get("attributes")},
        "devices": snap.get("devices") or [],
        "deviceSets": snap.get("deviceSets") or [],
        "packages": [{**{k: v for k, v in p.items() if k not in ("smds", "pads")},
                      "geometry": geometry[p["object_id"]]}
                     for p in snap.get("packages") or []],
        "context": {p["object_id"]: _schematic_context(p) for p in snap.get("parts") or []},
    }


def _plain(number: float):
    """320000-ths → the number the row reader prints.

    Measured live 2026-12-02: the rows give whole millimetres as integers
    (``8``, not ``8.0``) and everything else at full precision
    (``7.80430625``). A multiple of 1/320000 terminates within 9 decimals,
    so rounding to 9 only removes float noise."""
    value = round(number, 9)
    return int(value) if value.is_integer() else value


def _angle(degrees: float):
    """Element.angle is a float carrying noise (``302.90000000000003`` where the
    rows say ``302.9``); whole angles print as integers (``90``, not ``90.0``)."""
    value = round(float(degrees), 6)
    return int(value) if value.is_integer() else value


def snapshot_elements(snap: dict) -> list[dict] | None:
    """Board elements in millimetres, shaped like ``electronics.Element`` rows
    (``None`` when the board tab is closed)."""
    if snap.get("elements") is None:
        return None
    return [{"name": e["name"], "x": _plain(mm(e["x"])), "y": _plain(mm(e["y"])),
             "angle": _angle(e["angle"]), "mirror": e["mirror"], "populate": e["populate"],
             "locked": e.get("locked", False), "package": e.get("package")}
            for e in snap["elements"]]


# ---------------------------------------------------------------------------
# Order preflight
# ---------------------------------------------------------------------------

def _preflight_piece(bridge, start: int) -> dict:
    return run_script(bridge, _with_request(PREFLIGHT_SCRIPT, {
        "start": start, "limit": PREFLIGHT_PIECE}), timeout=PIECE_TIMEOUT,
        doing="reading the board's unrouted connections and errors")


def _preflight_rows(raw: dict) -> int:
    """The longest list the preflight still has to page through."""
    board, schematic = raw.get("board") or {}, raw.get("schematic") or {}
    return max(board.get("airwires", 0), board.get("errorCount", 0),
               schematic.get("errorCount", 0))


def read_preflight(bridge) -> dict:
    """What Fusion already knows about the board's readiness, read only.

    Nothing is run: no DRC, no ERC, no ratsnest. Airwires and most copper
    errors are live in Fusion (probe 4.4); ``checked`` says whether DRC has
    run since the last edit. The lists come ``PREFLIGHT_PIECE`` rows per script.
    """
    raw = _preflight_piece(bridge, 0)
    start = PREFLIGHT_PIECE
    while start < _preflight_rows(raw):
        more = _preflight_piece(bridge, start)
        if _preflight_rows(more) != _preflight_rows(raw):
            raise BridgeError("the design changed while its readiness was being read")
        for side in ("board", "schematic"):
            if raw.get(side):
                raw[side]["errors"] += more[side]["errors"]
        if raw.get("board"):
            nets = Counter(raw["board"]["airwiresBySignal"])
            nets.update(more["board"]["airwiresBySignal"])
            raw["board"]["airwiresBySignal"] = dict(nets)
        start += PREFLIGHT_PIECE
    ctx = raw.get("context") or {}
    out: dict = {"design": ctx.get("activeDocument"), "notes": list(ctx.get("notes") or []),
                 "unsaved": sorted(d["name"] for d in ctx.get("documents") or []
                                   if d.get("modified")),
                 "board": None, "schematic": None}
    board = raw.get("board")
    if board:
        errors = []
        for kind, state, code, description, layer, x, y in board["errors"]:
            if ERROR_TYPES.get(kind) == "airwire":
                continue  # counted from Board.airWires, which is live
            errors.append({"type": ERROR_TYPES.get(kind, f"type {kind}"),
                           "state": ERROR_STATES.get(state, f"state {state}"),
                           "code": code, "description": description, "layer": layer,
                           "x": _plain(mm(x)), "y": _plain(mm(y))})
        out["board"] = {"checked": board["checked"], "airwires": board["airwires"],
                        "airwiresBySignal": board["airwiresBySignal"], "errors": errors}
    schematic = raw.get("schematic")
    if schematic:
        out["schematic"] = {
            "checked": schematic["checked"],
            "errors": [{"type": ERROR_TYPES.get(kind, f"type {kind}"),
                        "state": ERROR_STATES.get(state, f"state {state}"),
                        "code": code, "description": description, "sheet": sheet,
                        "subject": [s for s in (s1, s2, s3) if s]}
                       for kind, state, code, description, sheet, s1, s2, s3
                       in schematic["errors"]]}
    out["warnings"] = preflight_warnings(out)
    return out


def preflight_warnings(report: dict) -> list[str]:
    """The preflight as sentences. Warnings only: whether any of these should
    block an export is the engineer's decision, not this function's."""
    warnings: list[str] = []
    board = report.get("board")
    if board is None:
        warnings.append("board not readable (is the board tab open?); "
                        "airwires and DRC errors were not checked")
    else:
        if board["airwires"]:
            worst = sorted(board["airwiresBySignal"].items(), key=lambda kv: (-kv[1], kv[0]))
            names = ", ".join(f"{name} ({n})" for name, n in worst[:6])
            more = f", and {len(worst) - 6} more nets" if len(worst) > 6 else ""
            warnings.append(f"{board['airwires']} unrouted connection(s): {names}{more}")
        active = [e for e in board["errors"] if e["state"] != "approved"]
        if active:
            kinds = Counter(e["description"] or f"code {e['code']}" for e in active)
            warnings.append(
                f"{len(active)} board DRC error(s) not approved: "
                + ", ".join(f"{name} ×{n}" for name, n in kinds.most_common()))
        if not board["checked"]:
            warnings.append("DRC has not been run since the board last changed "
                            "(Fusion's own flag); the error list may be incomplete")
    schematic = report.get("schematic")
    if schematic:
        active = [e for e in schematic["errors"]
                  if e["state"] != "approved" and e["type"] == "error"]
        if active:
            kinds = Counter(e["description"] or f"code {e['code']}" for e in active)
            warnings.append(
                f"{len(active)} schematic ERC error(s) not approved: "
                + ", ".join(f"{name} ×{n}" for name, n in kinds.most_common()))
    if report.get("unsaved"):
        warnings.append("unsaved changes in " + ", ".join(report["unsaved"])
                        + ": Gerbers exported from Fusion come from the saved file "
                        "and would not match this BOM/CPL")
    return warnings


# ---------------------------------------------------------------------------
# Fusion library lookup
# ---------------------------------------------------------------------------

def _sql_text(value: str) -> str:
    """A SQL string literal. The index is read-only (Fusion refuses anything
    but one SELECT over its views), so this guards the query's meaning."""
    return "'" + str(value).replace("'", "''") + "'"


def _like(value: str) -> str:
    """A LIKE pattern literal with the user's own % and _ taken literally."""
    escaped = str(value).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return "'%" + escaped.replace("'", "''") + "%' ESCAPE '\\'"


_COMPONENT_COLUMNS = ("c.ref, c.library, c.component, c.device, c.technology, c.package, "
                      "c.description, c.has_smds, c.has_pads, c.is_generic, "
                      "c.library_type, c.library_is_active")


def library_queries(mpn: str | None = None, lcsc: str | None = None,
                    text: str | None = None, package: str | None = None,
                    library: str | None = None, limit: int = 25) -> list[list]:
    """The SELECTs for one lookup, most exact first. Composed here from the
    caller's own words; nothing is inferred."""
    limit = max(1, min(int(limit), 200))
    scope = f" AND c.library = {_sql_text(library)}" if library else ""
    scope += f" AND c.package LIKE {_like(package)}" if package else ""
    queries: list[list] = []

    def by_attribute(name: str, names: tuple[str, ...], value: str) -> None:
        listed = ", ".join(_sql_text(n) for n in names)
        queries.append([name, (
            f"SELECT {_COMPONENT_COLUMNS}, a.name AS matched_attribute, a.value AS matched_value "
            "FROM attributes_v1 a JOIN components_v1 c ON c.technology_id = a.technology_id "
            f"WHERE a.name IN ({listed}) AND a.value = {_sql_text(value)} COLLATE NOCASE{scope} "
            f"ORDER BY c.library_priority, c.library, c.component LIMIT {limit}"), limit])

    if lcsc:
        # Measured 2707.1.23: Craig's library index has no attribute named LCSC
        # (placed parts do); the library carries OLDLCSC.
        by_attribute("lcsc", ("LCSC", "OLDLCSC", "LCSC_PART", "JLCPCB_PART"), lcsc.strip())
    if mpn:
        by_attribute("mpn", ("MPN", "MANUFACTURER_PART_NUMBER", "MPN1"), mpn.strip())
        queries.append(["mpn-in-name", (
            f"SELECT {_COMPONENT_COLUMNS} FROM components_v1 c "
            f"WHERE (c.component LIKE {_like(mpn.strip())} OR c.technology LIKE {_like(mpn.strip())})"
            f"{scope} ORDER BY c.library_priority, c.library, c.component LIMIT {limit}"), limit])
    if text:
        queries.append(["text", (
            f"SELECT {_COMPONENT_COLUMNS} FROM components_v1 c "
            f"WHERE (c.component LIKE {_like(text.strip())} "
            f"OR c.description LIKE {_like(text.strip())}){scope} "
            f"ORDER BY c.library_priority, c.library, c.component LIMIT {limit}"), limit])
    if not queries and (package or library):
        queries.append(["package", (
            f"SELECT {_COMPONENT_COLUMNS} FROM components_v1 c WHERE 1 = 1{scope} "
            f"ORDER BY c.library_priority, c.library, c.component LIMIT {limit}"), limit])
    return queries


def library_lookup(bridge, mpn: str | None = None, lcsc: str | None = None,
                   text: str | None = None, package: str | None = None,
                   library: str | None = None, limit: int = 25) -> dict:
    """Which Fusion library component matches? Read-only over Fusion's
    library index (``LibraryManager.executeQuery``); places nothing."""
    queries = library_queries(mpn, lcsc, text, package, library, limit)
    if not queries:
        return {"error": "give at least one of mpn, lcsc, text, package or library"}
    raw = run_script(bridge, _with_request(LIBRARY_SCRIPT, {"queries": queries}))
    if raw.get("error"):
        return {"available": False,
                "error": f"Fusion library index not available: {raw['error']}"}
    out: dict = {"available": True, "matches": [], "searched": []}
    seen = set()
    for query in raw.get("queries") or []:
        if query.get("error"):
            unavailable = "databaseUnavailable" in query["error"]
            out["searched"].append({"by": query["name"], "error": query["error"]})
            if unavailable:
                out["available"] = False
            continue
        out["searched"].append({"by": query["name"], "rows": len(query["rows"]),
                                "truncated": query.get("truncated", False)})
        for row in query["rows"]:
            key = (row.get("ref"), row.get("technology"))
            if key in seen:
                continue
            seen.add(key)
            out["matches"].append({
                "matchedBy": query["name"], "library": row.get("library"),
                "component": row.get("component"), "device": row.get("device"),
                "technology": row.get("technology"), "package": row.get("package"),
                "description": row.get("description"), "ref": row.get("ref"),
                "hasSmds": bool(row.get("has_smds")), "hasPads": bool(row.get("has_pads")),
                "generic": bool(row.get("is_generic")),
                "libraryActive": bool(row.get("library_is_active")),
                **({"matchedAttribute": row["matched_attribute"],
                    "matchedValue": row["matched_value"]}
                   if row.get("matched_attribute") else {})})
    return out
