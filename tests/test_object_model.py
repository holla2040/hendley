"""The object-model reader (Fusion 2707.1.23): one read-only script instead of
row reads. Offline — a fake bridge answers ``execute_script`` with the JSON the
script would print. The live half of the parity gate is
``scripts/reader_parity.py``.
"""

import ast
import json
import re

import pytest
import test_pcba_golden as golden

from hendley.cli import main
from hendley.ingestion.fusion import object_model as om
from hendley.ingestion.fusion.bridge import BridgeError
from hendley.ingestion.fusion.live_design import (
    extract_design,
    extract_design_script,
    extract_schematic,
    reader_choice,
)
from hendley.requirements import requirements_from_design

U = om.UNITS_PER_MM  # 320,000 internal units per mm (measured)

SCRIPTS = {"context": om.CONTEXT_SCRIPT, "snapshot": om.SNAPSHOT_SCRIPT,
           "detail": om.DETAIL_SCRIPT, "preflight": om.PREFLIGHT_SCRIPT,
           "library": om.LIBRARY_SCRIPT}


# -- the no-edit rule ---------------------------------------------------------

@pytest.mark.parametrize("name", sorted(SCRIPTS))
def test_scripts_are_getters_only(name):
    """Hendley never changes a design. Nothing in a script may assign to an
    object's property or call a method that edits, runs a check, saves or
    switches the view."""
    source = SCRIPTS[name]
    for line in source.splitlines():
        code = line.split("#", 1)[0]
        # obj.prop = value / obj.prop += value (never ==, never a keyword arg)
        assert not re.search(r"\b\w+\.\w+\s*[-+*/]?=(?!=)", code), line
    banned = (r"\.add\w*\(", r"\.create\w*Input", r"deleteMe", r"deleteEntities", r"\.route\w*\(",
              r"runDrc", r"executeCommands", r"executeTextCommand", r"get3dPcbDesign",
              r"\.save\w*\(", r"\.activate\(", r"\.close\(", r"\.open\(", r"resetToDefault",
              r"selectObjects", r"clearSelection", r"\.connect\(", r"\.disconnect\(",
              r"commandDefinitions", r"\bopen\(", r"import os", r"subprocess")
    for pattern in banned:
        assert not re.search(pattern, source), f"{name} script uses {pattern}"


def test_library_script_reads_only_through_the_select_only_query_call():
    assert "manager.executeQuery(" in om.LIBRARY_SCRIPT
    for query in om.library_queries(mpn="X", lcsc="C1", text="t", package="p", library="l"):
        assert query[1].lstrip().upper().startswith("SELECT ")
        assert ";" not in query[1]


# -- a fake Fusion that answers scripts ---------------------------------------

def golden_snapshot(board: bool = True, active: str = "schematic") -> dict:
    """test_pcba_golden's design as the snapshot script prints it: object-model
    names, coordinates in INTERNAL UNITS."""
    packages, by_row = [], {}
    for row in golden.PACKAGES:
        by_row[row["object_id"]] = row["name"]
    # schematic-side packages: device.package_object_id → a library package.
    names = {412: "R-0603", 413: "C-0603", 414: "DO-214AC(SMA)", 415: "TP-1MM",
             416: "HDR-2.54", 417: "FRAME"}
    for object_id, name in names.items():
        packages.append({"object_id": object_id, "name": name, "headline": "", "library": "lib",
                         "library_urn": "", "urn": "", "locally_modified": False,
                         "library_locally_modified": False, "smds": [], "pads": []})
    devices, seen = [], set()
    for row in golden.DEVICES:
        if row["object_id"] not in seen:
            seen.add(row["object_id"])
            devices.append({**row, "device_set_object_id": 0, "library_urn": "",
                            "library_version": 1})
    parts = [{**row, "deviceset_object_id": 0,
              "attributes": [[k, v, False] for k, v in golden.ATTRS[row["object_id"]].items()],
              "gates": []} for row in golden.PARTS]
    elements = [{"name": e["name"], "x": round(e["x"] * U), "y": round(e["y"] * U),
                 "angle": float(e["angle"]), "mirror": bool(e["mirror"]),
                 "populate": bool(e["populate"]), "locked": False,
                 "package": by_row[e["package_object_id"]]} for e in golden.ELEMENTS]
    return {
        "context": {"fusionVersion": "2707.1.23", "activeDocument": "golden sch",
                    "activeKind": active, "documents": [], "notes": [],
                    "schematicPath": "C:/Temp/Neutron/sch-1/golden sch.sch",
                    "boardPath": "C:/Temp/Neutron/brd-1/golden brd.brd" if board else None},
        "sheets": [{"number": 1, "name": ""}], "parts": parts, "devices": devices,
        "deviceSets": [], "packages": packages, "elements": elements if board else None}


def script_name(source: str) -> str:
    """Which of Hendley's scripts this is, whatever request it carries."""
    marks = {"def _hendley_snapshot(": "snapshot", "def _hendley_detail(": "detail",
             "airWires": "preflight", "manager.executeQuery(": "library"}
    return next((name for mark, name in marks.items() if mark in source), "context")


def script_request(source: str) -> dict:
    """The request a script carries: json.loads('...')."""
    return json.loads(ast.literal_eval(re.search(r"json\.loads\(('.*')\)", source).group(1)))


class ScriptBridge:
    """Answers scripts; refuses every row read and every EAGLE command. A
    detail request is answered from the snapshot document's gates and pads."""

    def __init__(self, host=None, port=27182, timeout=60, **documents):
        self.documents = documents or {"snapshot": golden_snapshot()}
        self.scripts = []

    def execute_script(self, source):
        name = script_name(source)
        self.scripts.append(name)
        if name == "snapshot" and name in self.documents:
            # what the real script no longer reads must not arrive with it
            doc = json.loads(json.dumps(self.documents[name]))
            for row in doc["packages"]:
                row.pop("smds", None), row.pop("pads", None)
            for row in doc["parts"]:
                row.pop("gates", None)
        elif name == "detail":
            doc = self.detail(script_request(source))
        elif name in self.documents:
            doc = self.documents[name]
        else:
            return {"success": False, "error": f"no {name} document in this fake"}
        return {"success": True, "message": "HENDLEY-JSON:" + json.dumps(doc) + "\n"}

    def detail(self, request):
        snap = self.documents["snapshot"]
        part = snap["parts"][request["index"]]
        assert part["name"] == request["name"]
        if request["what"] == "pins":
            return {"total": 0, "gates": part["gates"]}
        device = next(d for d in snap["devices"] if d["object_id"] == part["device_object_id"])
        package = next(p for p in snap["packages"]
                       if p["object_id"] == device["package_object_id"])
        return {"total": 0, "smds": package["smds"], "pads": package["pads"]}

    def read(self, entity_type, obj=None):
        raise AssertionError(f"the script reader must not read rows ({entity_type})")

    read_all = read

    def run_eagle(self, command):
        raise AssertionError(f"the script reader must not switch editors ({command})")


# -- parity with the golden CSVs: units and CPL -------------------------------

def test_pcba_script_reader_emits_the_golden_csvs(tmp_path, monkeypatch, capsys):
    """The parity gate. Read through the object model (internal units, one
    script, no editor switch), `hendley pcba` must write the very bytes the row
    reader writes in test_pcba_golden.

    One difference is deliberate: the golden fixture's rows hold whole
    millimetres as floats (``8.0``), but the live 2707.1.23 row tool returns
    them as integers (``8``), measured 2026-12-02 by scripts/reader_parity.py.
    The script reader matches the live tool, so whole numbers print ``8mm``."""
    import hendley.ingestion.fusion.bridge as bridge_mod

    monkeypatch.setattr(bridge_mod, "FusionBridge", ScriptBridge)
    rotations = tmp_path / "rotations.json"
    rotations.write_text(json.dumps(golden.ROTATIONS), encoding="utf-8")
    outdir = tmp_path / "out"
    rc = main(["pcba", "--no-verify", "--no-preflight", "--reader", "script",
               "--outdir", str(outdir), "--rotations", str(rotations)])
    assert rc == 0
    assert (outdir / "bom.csv").read_bytes() == golden.GOLDEN_BOM.encode()
    live_cpl = re.sub(r"(-?[0-9]+)[.]0mm", lambda m: m.group(1) + "mm", golden.GOLDEN_CPL)
    assert (outdir / "cpl.csv").read_bytes() == live_cpl.encode()
    assert "active tab was not changed" in capsys.readouterr().err


def test_the_reader_is_rows_unless_asked(monkeypatch):
    monkeypatch.delenv("HENDLEY_FUSION_READER", raising=False)
    assert reader_choice() == "rows"
    monkeypatch.setenv("HENDLEY_FUSION_READER", "script")
    assert reader_choice() == "script"
    assert reader_choice("rows") == "rows"  # the argument outranks the environment
    with pytest.raises(BridgeError, match="unknown Fusion reader"):
        reader_choice("telepathy")


def test_internal_units_become_the_millimetres_the_row_reader_gives():
    snap = golden_snapshot()
    by_name = {e["name"]: e for e in om.snapshot_elements(snap)}
    assert (by_name["C1"]["x"], by_name["C1"]["y"]) == (-4.5, 6.25)
    # whole millimetres come out as integers, as the live row tool gives them
    assert by_name["R1"]["x"] == 1 and isinstance(by_name["R1"]["x"], int)
    assert om.mm(1920000) == 6.0  # the probe's own example: Element.x 1920000 = 6.0 mm
    # 12.7 mm is not exact in binary; the conversion must still print as 12.7
    assert om.snapshot_elements({"elements": [
        {"name": "X", "x": 4064000, "y": 0, "angle": 0.0, "mirror": False,
         "populate": True}]})[0]["x"] == 12.7


def test_both_readers_build_the_same_parts():
    script_design, script_parts, placements = extract_design_script(ScriptBridge())
    row_bridge = golden.FakeBridge()
    row_design, row_parts = extract_schematic(row_bridge)
    assert script_design == row_design == "golden"
    # (the golden fixture's schematic-side package ids join to no name, so the
    # footprint is compared live, by scripts/reader_parity.py)
    assert [(p.designator, p.value, p.jlc_code, p.manufacturer_part, p.attributes)
            for p in script_parts] == [
           (p.designator, p.value, p.jlc_code, p.manufacturer_part, p.attributes)
           for p in row_parts]
    assert len(placements) == len(golden.ELEMENTS)


def test_a_closed_board_tab_falls_back_to_the_row_read():
    class ClosedBoard(ScriptBridge):
        switched = False

        def read(self, entity_type, obj=None):
            if entity_type in ("electronics.Element", "electronics.Board") and not self.switched:
                return {"items": []}
            return {"items": self.read_all(entity_type)}

        def read_all(self, entity_type, obj=None, page=1000):
            rows = {"electronics.Element": golden.ELEMENTS, "electronics.Package": golden.PACKAGES,
                    "electronics.Board": [{"name": "C:/Temp/Neutron/brd-1/golden brd.brd"}]}
            return list(rows[entity_type]) if self.switched else []

        def run_eagle(self, command):
            assert command == "EDIT .brd;"
            self.switched = True
            self.documents["context"] = golden_snapshot()["context"]
            return {}

    bridge = ClosedBoard(snapshot=golden_snapshot(board=False))
    _, _, placements = extract_design(bridge, "script")
    assert len(placements) == len(golden.ELEMENTS) and bridge.switched


# -- the wrong-design trap ----------------------------------------------------

class TwoDesignsOpen(golden.FakeBridge):
    """Measured on 2707.1.23: with a design (.fprj) tab active and two designs
    open, the row tool answers with the OTHER design's schematic."""

    def __init__(self, active_schematic):
        super().__init__()
        self.active_schematic = active_schematic

    def execute_script(self, source):
        ctx = {"activeDocument": "comet project", "activeKind": "design",
               "schematicPath": self.active_schematic, "boardPath": None, "notes": []}
        return {"success": True, "message": "HENDLEY-JSON:" + json.dumps(ctx)}


def test_rows_from_another_open_design_are_refused():
    bridge = TwoDesignsOpen("C:/Temp/Neutron/sch-9/comet sch.sch")
    with pytest.raises(BridgeError) as err:
        extract_schematic(bridge)
    message = str(err.value)
    assert "another open design" in message
    assert "golden sch.sch" in message and "comet sch.sch" in message
    assert "click the design's schematic tab" in message


def test_rows_from_the_active_design_pass_whatever_the_slashes():
    # the row tool and the object model spell the same temp path differently
    bridge = TwoDesignsOpen("c:/temp/GOLDEN SCH.sch")
    design, parts = extract_schematic(bridge)
    assert design == "golden" and parts


def test_no_script_channel_means_no_check_not_a_failure():
    class Latched(golden.FakeBridge):
        def execute_script(self, source):
            return {"success": False,
                    "error": "Cannot perform 'script' while a command dialog is open"}

    design, _ = extract_schematic(Latched())
    assert design == "golden"


# -- run_script ---------------------------------------------------------------

def test_run_script_finds_its_marker_behind_another_scripts_leaked_output():
    class Leaky:
        def execute_script(self, source):
            return {"success": True,
                    "message": 'someone else\'s output {"x": 1}\nHENDLEY-JSON:{"ok": true}\n'}

    assert om.run_script(Leaky(), "x") == {"ok": True}


def test_run_script_reports_the_latch_and_an_empty_answer():
    class Latched:
        def execute_script(self, source):
            return {"success": False,
                    "error": "Cannot perform 'script' while a command dialog is open"}

    with pytest.raises(BridgeError, match="press Esc once"):
        om.run_script(Latched(), "x")

    class Silent:
        def execute_script(self, source):
            return {"success": True, "message": ""}

    with pytest.raises(BridgeError, match="returned no data"):
        om.run_script(Silent(), "x")


# -- measured land ------------------------------------------------------------

def soic(pins: int, row_mm: float) -> dict:
    """A two-row gull-wing land: 1.27 mm pitch, 0.6 x 1.55 mm pads, rows on X."""
    per_side = pins // 2
    smds = []
    for i in range(per_side):
        y = round((i - (per_side - 1) / 2) * 1.27 * U)
        smds.append([str(i + 1), round(-row_mm / 2 * U), -y, round(1.55 * U), round(0.6 * U),
                     0.0, 1])
        smds.append([str(pins - i), round(row_mm / 2 * U), -y, round(1.55 * U), round(0.6 * U),
                     0.0, 1])
    return {"smds": smds, "pads": []}


def test_land_geometry_tells_a_narrow_soic_from_a_wide_one():
    narrow, wide = om.land_geometry(soic(16, 5.4)), om.land_geometry(soic(16, 9.3))
    assert narrow["pads"] == wide["pads"] == 16 and narrow["smdPads"] == 16
    assert narrow["pitch"] == wide["pitch"] == 1.27
    assert narrow["rowSpan"] == {"x": 5.4, "y": 8.89}
    assert wide["rowSpan"]["x"] == 9.3
    assert narrow["padSize"] == {"x": 1.55, "y": 0.6}
    assert narrow["copper"] == {"x": 6.95, "y": 9.49}
    assert "largestPad" not in narrow
    text = om.land_summary(narrow)
    assert text.startswith("measured land: 16 SMD pad(s), pitch 1.27 mm")
    assert "5.4 x 8.89" in text


def test_land_geometry_reports_an_exposed_pad_a_rotated_pad_and_drills():
    package = soic(8, 5.4)
    package["smds"].append(["EP", 0, 0, round(2.4 * U), round(3.1 * U), 90.0, 1])
    package["pads"] = [["MH", 0, round(6 * U), round(1.0 * U), 0]]  # diameter 0 = by the rules
    g = om.land_geometry(package)
    assert g["smdPads"] == 9 and g["throughHolePads"] == 1
    assert g["largestPad"] == {"name": "EP", "x": 3.1, "y": 2.4}  # rotated 90°: swapped
    assert g["drills"] == [1.0]
    assert om.land_geometry({"smds": [], "pads": []}) is None
    assert om.land_summary(None) == ""


def test_geometry_and_context_reach_the_requirement_line():
    snap = golden_snapshot()
    snap["packages"][0].update(soic(8, 5.4))  # R-0603's package, for the sake of numbers
    snap["parts"][0]["gates"] = [{"instance": "R1", "sheet": 2, "symbol": "R",
                                  "pins": [["1", "VIN", ["1"], False], ["2", None, ["2"], True]]}]
    _, plain, _ = extract_design_script(ScriptBridge(snapshot=snap))
    assert all(p.footprint_geometry is None and p.schematic_context is None for p in plain)
    design, parts, placements = extract_design_script(ScriptBridge(snapshot=snap), details=True)
    r1 = parts[[p.designator for p in parts].index("R1")]
    assert r1.footprint_geometry["pads"] == 8
    assert r1.schematic_context == {
        "symbols": ["R"], "sheets": [2],
        "pins": [{"pin": "1", "net": "VIN", "pads": ["1"]},
                 {"pin": "2", "net": None, "pads": ["2"], "noConnect": True}]}
    line = next(ln for ln in requirements_from_design(design, parts, 1, placements).lines
                if "R1" in ln.designators)
    doc = line.to_dict()
    assert doc["footprintGeometry"]["pitch"] == 1.27
    assert list(doc["schematicContext"]) == ["R1"]  # R2 shares the line, has no context
    assert type(line).from_dict(doc).footprint_geometry == line.footprint_geometry


def test_the_row_reader_adds_neither_field():
    design, parts = extract_schematic(golden.FakeBridge())
    assert all(p.footprint_geometry is None and p.schematic_context is None for p in parts)
    doc = requirements_from_design(design, parts, 1).to_dict()
    assert all("footprintGeometry" not in ln and "schematicContext" not in ln
               for ln in doc["lines"])


# -- preflight ----------------------------------------------------------------

def preflight_document(**board):
    base = {"checked": True, "airwires": 0, "airwiresBySignal": {}, "errors": []}
    base.update(board)
    return {"context": {"activeDocument": "demo sch", "notes": [],
                        "documents": [{"name": "demo brd", "modified": False}]},
            "board": base, "schematic": {"checked": False, "errors": []}}


def test_a_clean_board_has_no_warnings():
    report = om.read_preflight(ScriptBridge(preflight=preflight_document()))
    assert report["warnings"] == []
    assert report["board"]["checked"] is True


def test_preflight_names_unrouted_nets_unapproved_errors_and_a_stale_drc():
    doc = preflight_document(
        checked=False, airwires=3, airwiresBySignal={"GND": 2, "VIN": 1},
        errors=[[2, 0, 7, "Clearance", 1, 320000, 640000],      # error, active
                [2, 2, 4, "Board Outline Clearance", 20, 0, 0],  # error, approved
                [1, 0, 30, "Wire Stub", 1, 0, 0],                # warning, active
                [4, 0, 0, "Airwire", 0, 0, 0]])                  # airwire row: not an error
    doc["context"]["documents"] = [{"name": "demo brd", "modified": True}]
    report = om.read_preflight(ScriptBridge(preflight=doc))
    assert [e["description"] for e in report["board"]["errors"]] == [
        "Clearance", "Board Outline Clearance", "Wire Stub"]
    assert report["board"]["errors"][0] == {
        "type": "error", "state": "active", "code": 7, "description": "Clearance",
        "layer": 1, "x": 1.0, "y": 2.0}
    assert report["warnings"] == [
        "3 unrouted connection(s): GND (2), VIN (1)",
        "2 board DRC error(s) not approved: Clearance ×1, Wire Stub ×1",
        "DRC has not been run since the board last changed (Fusion's own flag); "
        "the error list may be incomplete",
        "unsaved changes in demo brd: Gerbers exported from Fusion come from the saved "
        "file and would not match this BOM/CPL"]


def test_preflight_says_so_when_the_board_cannot_be_read():
    doc = preflight_document()
    doc["board"] = None
    report = om.read_preflight(ScriptBridge(preflight=doc))
    assert report["warnings"][0].startswith("board not readable")


def test_pcba_prints_preflight_warnings_and_still_writes_the_files(tmp_path, monkeypatch,
                                                                    capsys):
    """Warn-only: an unrouted board changes neither the exit code nor the CSVs."""
    import hendley.ingestion.fusion.bridge as bridge_mod

    class Unrouted(golden.FakeBridge):
        def execute_script(self, source):
            if "airWires" not in source:
                return {"success": False, "error": "not in this fake"}
            return {"success": True, "message": "HENDLEY-JSON:" + json.dumps(
                preflight_document(airwires=1, airwiresBySignal={"GND": 1}))}

    monkeypatch.setattr(bridge_mod, "FusionBridge", Unrouted)
    rotations = tmp_path / "rotations.json"
    rotations.write_text(json.dumps(golden.ROTATIONS), encoding="utf-8")
    outdir = tmp_path / "out"
    assert main(["pcba", "--no-verify", "--outdir", str(outdir),
                 "--rotations", str(rotations)]) == 0
    assert (outdir / "bom.csv").read_bytes() == golden.GOLDEN_BOM.encode()
    assert (outdir / "cpl.csv").read_bytes() == golden.GOLDEN_CPL.encode()
    assert "preflight warning: 1 unrouted connection(s): GND (1)" in capsys.readouterr().err


def test_pcba_preflight_failure_costs_one_line(tmp_path, monkeypatch, capsys):
    import hendley.ingestion.fusion.bridge as bridge_mod

    class NoScripts(golden.FakeBridge):
        def execute_script(self, source):
            return {"success": False,
                    "error": "Cannot perform 'script' while a command dialog is open"}

    monkeypatch.setattr(bridge_mod, "FusionBridge", NoScripts)
    rotations = tmp_path / "rotations.json"
    rotations.write_text(json.dumps(golden.ROTATIONS), encoding="utf-8")
    assert main(["pcba", "--no-verify", "--outdir", str(tmp_path / "out"),
                 "--rotations", str(rotations)]) == 0
    assert "preflight: not available" in capsys.readouterr().err


# -- library lookup -----------------------------------------------------------

def test_library_queries_quote_the_callers_words():
    [by_lcsc] = om.library_queries(lcsc="C31850")
    assert by_lcsc[0] == "lcsc" and "a.value = 'C31850' COLLATE NOCASE" in by_lcsc[1]
    assert "'OLDLCSC'" in by_lcsc[1]  # what Craig's library actually carries (measured)
    names = [q[0] for q in om.library_queries(mpn="MT3608", text="boost", package="SOT")]
    assert names == ["mpn", "mpn-in-name", "text"]
    [hostile] = om.library_queries(text="x' OR 1=1 --", library="o'brien")
    assert "LIKE '%x'' OR 1=1 --%'" in hostile[1] and "c.library = 'o''brien'" in hostile[1]
    [literal] = om.library_queries(text="100%_")
    assert r"'%100\%\_%' ESCAPE '\'" in literal[1]
    assert om.library_queries() == []
    assert om.library_queries(text="r", limit=100000)[0][2] == 200


def test_library_lookup_shapes_matches_and_keeps_the_first_reason():
    row = {"ref": "ref-1", "library": "holla", "component": "R-0603", "device": "-0603",
           "technology": "22K", "package": "R-0603", "description": "resistor",
           "has_smds": 1, "has_pads": 0, "is_generic": 0, "library_type": 2,
           "library_is_active": 1}
    document = {"queries": [
        {"name": "mpn", "rows": [{**row, "matched_attribute": "MPN",
                                  "matched_value": "0603WAF2202T5E"}], "truncated": False},
        {"name": "mpn-in-name", "rows": [row], "truncated": False}]}
    bridge = ScriptBridge(library=document)
    out = om.library_lookup(bridge, mpn="0603WAF2202T5E")
    assert out["available"] is True
    [match] = out["matches"]  # the same component found twice is listed once
    assert match["matchedBy"] == "mpn" and match["matchedAttribute"] == "MPN"
    assert match["hasSmds"] is True and match["hasPads"] is False
    assert [s["by"] for s in out["searched"]] == ["mpn", "mpn-in-name"]


def test_library_lookup_degrades_when_the_index_is_unavailable():
    signed_out = {"queries": [{"name": "text", "error": "3 : databaseUnavailable"}]}
    out = om.library_lookup(ScriptBridge(library=signed_out), text="LDO")
    assert out["available"] is False and out["matches"] == []
    assert "error" in om.library_lookup(ScriptBridge())  # nothing asked for


# -- the scripts themselves, run against a stand-in object model ---------------
#
# Fusion is not available to the test suite, so these run the real script text
# against objects shaped like the adsk.electron names the scripts use (names
# taken from the 2707.1.23 docstring dump). They prove the scripts are sound
# Python and produce what the Python side expects; that Fusion's objects answer
# to those names is what scripts/reader_parity.py checks live.

class _Obj:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class _List:
    def __init__(self, items):
        self._items = list(items)

    @property
    def count(self):
        return len(self._items)

    def item(self, i):
        return self._items[i]


def _fake_design():
    pkg = _Obj(name="SO16", headline="Small Outline package 150 mil", library="holla",
               libraryUrn="urn:lib", urn="urn:pkg", locallyModified=False,
               libraryLocallyModified=False,
               smds=_List(_Obj(name=n, x=x, y=y, dx=dx, dy=dy, angle=a, layer=1)
                          for n, x, y, dx, dy, a, _ in soic(16, 5.4)["smds"]),
               pads=_List([]))
    ds = _Obj(name="ULN2003", library="holla", libraryUrn="urn:lib", libraryVersion=574,
              urn="", locallyModified=False, libraryLocallyModified=False, prefix="U")
    dev = _Obj(name="D", package=pkg, libraryUrn="", libraryVersion=574)
    supply_ds = _Obj(name="GND", library="holla", libraryUrn="urn:lib", libraryVersion=574,
                     urn="", locallyModified=False, libraryLocallyModified=False, prefix="")
    supply_dev = _Obj(name="", package=None, libraryUrn="", libraryVersion=574)
    net = _Obj(name="+24V")

    def part(name, value, device, deviceset, attrs, symbol, pins):
        gate = _Obj(symbol=_Obj(name=symbol))
        inst = _Obj(name=name, sheet=2, gate=gate, pins=_List(
            _Obj(name=pn, net=nt, padNumbers=pads, isUnconnectMarked=nc)
            for pn, nt, pads, nc in pins))
        return _Obj(name=name, value=value, device=device, deviceset=deviceset,
                    attributes=_List(_Obj(name=k, value=v, fromDevice=False)
                                     for k, v in attrs.items()),
                    instances=_List([inst]))

    parts = [part("U1", "ULN2003", dev, ds, {"LCSC": "C7512"}, "ULN2003",
                  [("COM", net, ["9"], False), ("NC", None, ["10"], True)]),
             part("U2", "ULN2003", dev, ds, {}, "ULN2003", []),
             part("GND1", "GND", supply_dev, supply_ds, {}, "GND", [("GND", None, [], False)])]
    board = _Obj(
        name="C:/Temp/brd-1/demo brd.brd", checked=False,
        elements=_List([
            _Obj(name="U1", x=1920000, y=-1440000, angle=90.0, mirror=False, populate=True,
                 locked=False, package=pkg),
            _Obj(name="U2", x=4064000, y=0, angle=22.5, mirror=True, populate=False,
                 locked=True, package=pkg)]),
        airWires=_List([_Obj(signal=_Obj(name="GND")), _Obj(signal=_Obj(name="GND"))]),
        errors=_List([_Obj(errorType=2, state=0, code=7, description="Clearance", layer=1,
                           x=320000, y=0),
                      _Obj(errorType=4, state=0, code=0, description="Airwire", layer=0,
                           x=0, y=0)]))
    schematic = _Obj(
        name="C:/Temp/sch-1/demo sch.sch", checked=True, linkedBoard=board,
        sheets=_List([_Obj(number=1, name=""), _Obj(number=2, name="power")]),
        parts=_List(parts),
        errors=_List([_Obj(errorType=2, state=0, code=104, description="POWER pin", sheet=1,
                           s1="U2", s2="VCC", s3="3V3")]))
    return schematic, board


def _run_in_fake_fusion(monkeypatch, capsys, queries=None, design=None):
    """A bridge that really runs each script it is sent, against the fake design."""
    import sys
    import types

    schematic, board = design or _fake_design()
    document = _Obj(name="demo sch", objectType="adsk::electron::SchematicDocument",
                    isModified=True, schematic=schematic)
    app = _Obj(version="2707.1.23", activeDocument=document, documents=_List([document]))

    def execute_query(sql, limit):
        queries.append((sql, limit))
        return _Obj(toJson=lambda: json.dumps([{"ref": "r1", "component": "R"}]),
                    truncated=False)

    core = types.ModuleType("adsk.core")
    core.Application = _Obj(get=lambda: app)
    electron = types.ModuleType("adsk.electron")
    electron.SchematicDocument = _Obj(cast=lambda d: d)
    electron.BoardDocument = _Obj(cast=lambda d: d)
    electron.EcadDesignDocument = _Obj(cast=lambda d: d)
    electron.LibraryManager = _Obj(get=lambda: _Obj(executeQuery=execute_query))
    adsk = types.ModuleType("adsk")
    adsk.core, adsk.electron = core, electron
    for name, module in (("adsk", adsk), ("adsk.core", core), ("adsk.electron", electron)):
        monkeypatch.setitem(sys.modules, name, module)

    class Running:
        timeout = 60

        def __init__(self):
            self.sent = []  # (script name, time limit)

        def execute_script(self, source):
            self.sent.append((script_name(source), self.timeout))
            namespace: dict = {}
            exec(compile(source, "<fusion script>", "exec"), namespace)  # noqa: S102
            namespace["run"](None)
            return {"success": True, "message": capsys.readouterr().out}

    return Running()


def test_snapshot_script_runs_and_feeds_the_reader(monkeypatch, capsys):
    bridge = _run_in_fake_fusion(monkeypatch, capsys)
    design, parts, placements = extract_design_script(bridge, details=True)
    # U1 pins, its land, U2 pins; the land both share is read once, GND1 never
    assert bridge.sent == [("snapshot", 60)] + [("detail", om.PIECE_TIMEOUT)] * 3
    assert bridge.timeout == 60
    assert design == "demo"
    assert [p.designator for p in parts] == ["U1", "U2"]  # the supply symbol is not a part
    u1 = parts[0]
    assert (u1.value, u1.jlc_code, u1.footprint, u1.footprint_headline) == (
        "ULN2003", "C7512", "SO16", "Small Outline package 150 mil")
    assert u1.footprint_geometry["rowSpan"] == {"x": 5.4, "y": 8.89}
    assert u1.schematic_context == {
        "symbols": ["ULN2003"], "sheets": [2],
        "pins": [{"pin": "COM", "net": "+24V", "pads": ["9"]},
                 {"pin": "NC", "net": None, "pads": ["10"], "noConnect": True}]}
    assert u1.library_identity["deviceSetUrn"] == "urn:lib#deviceset:ULN2003"
    assert u1.library_identity["libraryVersion"] == 574
    by_name = {p.designator: p for p in placements}
    assert (by_name["U1"].x, by_name["U1"].y, by_name["U1"].angle) == (6.0, -4.5, 90)
    assert (by_name["U2"].x, by_name["U2"].angle, by_name["U2"].mirror,
            by_name["U2"].populate, by_name["U2"].footprint) == (12.7, 22.5, True, False, "SO16")


# -- small pieces: the 2026-12-16 hang ------------------------------------------

class _Untouchable:
    """Raises on any use: stands where a pin, net or pad list would be."""

    def __getattr__(self, name):
        raise AssertionError(f"the order-file reader touched .{name}")


def test_order_files_read_no_pins_nets_or_library_pads(monkeypatch, capsys):
    """Fusion 2707.1.23 hung while a script read many pins (2026-12-16)."""
    schematic, board = _fake_design()
    for part in schematic.parts._items:
        part.instances = _Untouchable()
        if part.device.package:
            part.device.package.smds = part.device.package.pads = _Untouchable()
    bridge = _run_in_fake_fusion(monkeypatch, capsys, design=(schematic, board))
    _, parts, placements = extract_design_script(bridge)
    assert len(parts) == len(placements) == 2
    assert [name for name, _ in bridge.sent] == ["snapshot"]
    for word in ("pins", "instances", "net", "smds", "pads", "padNumbers", "contacts"):
        assert not re.search(rf"\.{word}\b", om.SNAPSHOT_SCRIPT), word


def test_a_big_part_is_read_in_pieces_and_put_back_together(monkeypatch, capsys):
    schematic, board = _fake_design()
    u1 = schematic.parts.item(0)
    reads = []

    class Counted(_List):
        def item(self, i):
            reads.append(i)
            return super().item(i)

    def pins(first, count):
        return Counted(_Obj(name=f"P{i}", net=_Obj(name=f"N{i}"), padNumbers=[str(i)],
                            isUnconnectMarked=False) for i in range(first, first + count))

    gates = [(1, 30), (31, 70)]  # 100 pins over two gates: a piece crosses them
    u1.instances = _List(_Obj(name=f"U1{i}", sheet=1, gate=_Obj(symbol=_Obj(name=f"S{i}")),
                              pins=pins(*span)) for i, span in enumerate(gates))
    u1.device.package.smds = _List(
        _Obj(name=str(i), x=i * U, y=0, dx=U // 2, dy=U, angle=0.0, layer=1)
        for i in range(1, 91))
    bridge = _run_in_fake_fusion(monkeypatch, capsys, design=(schematic, board))

    def counting(source, run=bridge.execute_script):
        reads.clear()
        out = run(source)
        assert len(reads) <= om.DETAIL_PIECE
        return out

    bridge.execute_script = counting
    _, parts, _ = extract_design_script(bridge, details=True)
    context = parts[0].schematic_context
    assert [p["pin"] for p in context["pins"]] == [f"P{i}" for i in range(1, 101)]
    assert context["pins"][99] == {"pin": "P100", "net": "N100", "pads": ["100"]}
    assert context["symbols"] == ["S0", "S1"]
    assert parts[0].footprint_geometry["pads"] == 90
    # U1: 3 scripts of pins, 3 of pads; U2: 1 of pins
    assert [name for name, _ in bridge.sent] == ["snapshot"] + ["detail"] * 7


def test_the_preflight_pages_its_lists(monkeypatch, capsys):
    schematic, board = _fake_design()
    board.airWires = _List(_Obj(signal=_Obj(name="GND" if i % 2 else "VIN"))
                           for i in range(250))
    board.errors = _List(_Obj(errorType=2, state=0, code=7, description=f"E{i}", layer=1,
                              x=0, y=0) for i in range(120))
    bridge = _run_in_fake_fusion(monkeypatch, capsys, design=(schematic, board))
    report = om.read_preflight(bridge)
    assert report["board"]["airwiresBySignal"] == {"VIN": 125, "GND": 125}
    assert [e["description"] for e in report["board"]["errors"]] == [f"E{i}" for i in range(120)]
    assert len(report["schematic"]["errors"]) == 1
    assert bridge.sent == [("preflight", om.PIECE_TIMEOUT)] * 3


@pytest.mark.parametrize(("failure", "words"), [
    (TimeoutError("timed out"), "did not answer within 15 s"),
    (ConnectionResetError("reset"), "closed the connection")])
def test_a_fusion_that_stops_answering_is_sent_nothing_more(monkeypatch, capsys, failure,
                                                            words):
    bridge = _run_in_fake_fusion(monkeypatch, capsys)

    def hang(source, run=bridge.execute_script):
        if script_name(source) == "detail":
            bridge.sent.append(("detail", bridge.timeout))
            raise failure
        return run(source)

    bridge.execute_script = hang
    with pytest.raises(om.FusionNotAnswering) as err:
        extract_design_script(bridge, details=True)
    assert words in str(err.value) and "reading the pins of U1" in str(err.value)
    assert [name for name, _ in bridge.sent] == ["snapshot", "detail"]
    assert bridge.timeout == 60


def test_pcba_says_so_when_fusion_hangs_and_writes_nothing(tmp_path, monkeypatch, capsys):
    import hendley.ingestion.fusion.bridge as bridge_mod

    class Hung(ScriptBridge):
        def execute_script(self, source):
            self.scripts.append(source)
            raise TimeoutError("timed out")

    monkeypatch.setattr(bridge_mod, "FusionBridge", Hung)
    outdir = tmp_path / "out"
    assert main(["pcba", "--no-verify", "--reader", "script", "--outdir", str(outdir)]) == 1
    assert "error: Fusion did not answer" in capsys.readouterr().err
    assert not outdir.exists()


def test_preflight_script_runs(monkeypatch, capsys):
    report = om.read_preflight(_run_in_fake_fusion(monkeypatch, capsys))
    assert report["board"]["airwires"] == 2
    assert report["board"]["airwiresBySignal"] == {"GND": 2}
    assert [e["description"] for e in report["board"]["errors"]] == ["Clearance"]
    assert report["schematic"]["errors"][0]["subject"] == ["U2", "VCC", "3V3"]
    assert report["warnings"] == [
        "2 unrouted connection(s): GND (2)",
        "1 board DRC error(s) not approved: Clearance ×1",
        "DRC has not been run since the board last changed (Fusion's own flag); "
        "the error list may be incomplete",
        "1 schematic ERC error(s) not approved: POWER pin ×1",
        "unsaved changes in demo sch: Gerbers exported from Fusion come from the saved "
        "file and would not match this BOM/CPL"]


def test_context_and_library_scripts_run(monkeypatch, capsys):
    ctx = om.active_context(_run_in_fake_fusion(monkeypatch, capsys))
    assert (ctx["activeKind"], ctx["activeDocument"]) == ("schematic", "demo sch")
    assert ctx["schematicPath"].endswith("demo sch.sch")
    assert ctx["boardPath"].endswith("demo brd.brd")

    asked: list = []
    queries = om.library_queries(text="it's 100%")
    source = om.LIBRARY_SCRIPT.replace("__HENDLEY_REQUEST__",
                                       repr(json.dumps({"queries": queries})))
    out = om.run_script(_run_in_fake_fusion(monkeypatch, capsys, asked), source)
    assert asked == [(queries[0][1], 25)]  # the SQL reaches Fusion exactly as composed
    assert out["queries"][0]["rows"] == [{"ref": "r1", "component": "R"}]


def test_same_file_matches_document_name_after_restart():
    """After a Fusion restart the object model names the drawing 'temp sch'
    while the rows still say 'temp sch.sch' (measured 2026-12-02)."""
    from hendley.ingestion.fusion.object_model import _same_file

    assert _same_file("temp sch", "temp sch.sch")
    assert _same_file("C:/x/Temp/temp sch.sch", "temp sch.sch")
    assert not _same_file("comet sch", "temp sch.sch")
    assert not _same_file(None, "temp sch.sch")
