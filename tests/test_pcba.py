"""Tests for the JLCPCB order-file (BOM + CPL) builders — offline, no bridge."""

import csv
import json
from pathlib import Path

import pytest

from hendley.ingestion.fusion.bridge import BridgeError
from hendley.ingestion.fusion.live_design import (
    Placement,
    extract_board,
    extract_schematic,
    is_dnp,
    is_pseudo_part,
    natural_key,
    part_from_row,
)
from hendley.ingestion.fusion.parts_json import DesignPart
from hendley.providers.cpl import (
    CPL_FIELDS,
    RotationTable,
    build_cpl_rows,
    export_cpl,
    format_preview_check,
    forget_seen,
    load_rotation_table,
    mark_seen,
    orientation_matters,
    preview_check,
    rotation_for,
    write_csv,
)
from hendley.providers.jlcpcb.order_files import BOM_FIELDS, build_bom_rows


def _r(designator, code, value="10k", footprint="R-0603", x=1.0, y=2.0, angle=0):
    part = DesignPart(designator, jlc_code=code, value=value)
    placement = Placement(designator, x=x, y=y, angle=angle, footprint=footprint)
    return part, placement


def test_natural_key_orders_r2_before_r13():
    desigs = ["R13", "R2", "C1", "U1", "R1"]
    assert sorted(desigs, key=natural_key) == ["C1", "R1", "R2", "R13", "U1"]


def test_pseudo_part_rules():
    # GND/supply symbols: their device carries no footprint
    assert is_pseudo_part({"name": "GND1"}, {}, has_footprint=False)
    # title block: U$ prefix and no part identity (even with a footprint)
    assert is_pseudo_part({"name": "U$1"}, {}, has_footprint=True)
    # ...but a U$-named part WITH an LCSC code is real
    assert not is_pseudo_part({"name": "U$2"}, {"LCSC": "C1"}, has_footprint=True)
    # a real part is real regardless of 3D models — the footprint is the signal
    assert not is_pseudo_part({"name": "R10", "value": "81K"}, {}, has_footprint=True)


def test_part_from_row_maps_attributes():
    p = part_from_row(
        {"name": "R6", "value": "220", "object_id": 5},
        {"LCSC": "C29719", "MPN": "4D03WGJ0221T5E", "PACKAGE": "0603x4"},
    )
    assert p.jlc_code == "C29719"
    assert p.manufacturer_part == "4D03WGJ0221T5E"
    assert p.value == "220" and p.package == "0603x4"


def test_the_legacy_mp_attribute_is_never_an_identity():
    # MP is a stale SnapEDA import and is being retired. On a real board it read
    # MB6S — a 600V bridge — on a part whose schematic VALUE said MB10S, a 1000V
    # one. It must not get to decide what is soldered down.
    p = part_from_row(
        {"name": "U4", "value": "MB10S", "object_id": 9},
        {"MP": "MB6S", "MF": "ON Semiconductor", "PACKAGE": "SOIC-4"},
    )
    assert p.manufacturer_part is None      # NOT "MB6S"
    assert p.value == "MB10S"               # the design's own word stands
    assert p.attributes["MP"] == "MB6S"     # still carried, just never obeyed


def test_the_footprints_geometry_is_carried_not_thrown_away():
    # "SO16" is a local name that cannot tell a 3.9mm body from a 7.5mm one. The
    # headline can, and it is the only thing that can.
    p = part_from_row(
        {"name": "U1", "value": "ULN2003", "object_id": 3}, {},
        {"name": "SO16", "headline": "Small Outline package 150 mil"},
    )
    assert p.footprint == "SO16"
    assert p.footprint_headline == "Small Outline package 150 mil"


def test_schematic_read_returns_from_frontmost_board_with_edit_s1(monkeypatch):
    sleeps = []
    monkeypatch.setattr("hendley.ingestion.fusion.live_design.time.sleep",
                        sleeps.append)
    class BoardFrontBridge:
        def __init__(self):
            self.schematic = False
            self.commands = []

        def active_document_name(self):
            return "hendley test brd"   # the board is the front document

        def read_all(self, entity_type, obj=None, page=1000):
            if entity_type == "electronics.Schematic":
                # reads empty from the board (measured 2026-10-19)
                return [{"name": "hendley test sch.sch"}] if self.schematic else []
            if entity_type == "electronics.Part":
                return ([{"object_id": 1, "name": "C3", "value": "10u/25V",
                          "device_object_id": 10}] if self.schematic else [])
            if entity_type == "electronics.Package":
                return [{"object_id": 20, "name": "C-E-10",
                         "headline": "Aluminium Electrolytic Capacitor"}]
            if entity_type == "electronics.Device":
                return [{"object_id": 10, "package_object_id": 20}]
            if entity_type == "electronics.PartAttribute":
                return []
            return []

        def read(self, entity_type, obj=None):
            ready = entity_type == "electronics.Sheet" and self.schematic
            return {"items": [{"number": 1}] if ready else []}

        def run_eagle(self, command):
            self.commands.append(command)
            self.schematic = command == "EDIT .S1;"

    bridge = BoardFrontBridge()
    design, parts = extract_schematic(bridge)

    assert bridge.commands == ["EDIT .S1;"]
    assert sleeps == []  # the probe after the switch already reads the sheet
    assert design == "hendley test" and [p.designator for p in parts] == ["C3"]


def test_empty_schematic_fires_no_edit():
    """A no-op EDIT latches Fusion's script channel, so an empty schematic
    that is already current must fail with no command at all."""
    class EmptySchematic:
        def __init__(self):
            self.commands = []

        def read(self, entity_type, obj=None):
            return {"items": [{"number": 1}] if entity_type == "electronics.Sheet"
                    else []}

        def read_all(self, entity_type, obj=None, page=1000):
            return []

        def run_eagle(self, command):
            self.commands.append(command)

    bridge = EmptySchematic()
    with pytest.raises(BridgeError, match="schematic is empty"):
        extract_schematic(bridge)
    assert bridge.commands == []


def test_schematic_name_falls_back_to_active_fusion_document():
    class NoSchematicRow:
        def active_document_name(self):
            return "hendley test"

        def read_all(self, entity_type, obj=None, page=1000):
            if entity_type == "electronics.Schematic":
                return []
            if entity_type == "electronics.Part":
                return [{"object_id": 1, "name": "C3", "value": "10u/25V",
                         "device_object_id": 10}]
            if entity_type == "electronics.Package":
                return [{"object_id": 20, "name": "C-E-5"}]
            if entity_type == "electronics.Device":
                return [{"object_id": 10, "package_object_id": 20}]
            if entity_type == "electronics.PartAttribute":
                return []
            return []

    design, _ = extract_schematic(NoSchematicRow())
    assert design == "hendley test"


def test_board_switch_surfaces_fusions_actual_rejection():
    class DialogOpen:
        def read(self, entity_type, obj=None):
            return {"items": []}

        def run_eagle(self, command):
            return {"success": False, "error": "command dialog is open"}

    with pytest.raises(BridgeError, match="command dialog is open.*Press Esc"):
        extract_board(DialogOpen())


def test_bom_groups_identical_parts_and_sorts_designators():
    p1, pl1 = _r("R13", "C31850", value="22k")
    p2, pl2 = _r("R2", "C31850", value="22k")
    p3, pl3 = _r("C1", "C15849", value="1u", footprint="C-0603")
    rows = build_bom_rows([p1, p2, p3], [pl1, pl2, pl3])
    assert len(rows) == 2
    r22k = next(r for r in rows if r["JLCPCB Part #"] == "C31850")
    assert r22k["Designator"] == "R2,R13"  # natural order, not lexicographic
    assert r22k["Footprint"] == "R-0603"


def test_bom_comment_falls_back_to_mpn():
    part = DesignPart("D6", jlc_code="C19077482", value="", manufacturer_part="1SMA4744A")
    placement = Placement("D6", x=0, y=0, angle=0, footprint="DO-214AC(SMA)")
    rows = build_bom_rows([part], [placement])
    assert rows[0]["Comment"] == "1SMA4744A"


def test_dnp_parts_are_left_out_of_bom_and_cpl():
    p1, pl1 = _r("R1", "C1")
    p2, pl2 = _r("R2", "C1")
    pl2.populate = False
    bom = build_bom_rows([p1, p2], [pl1, pl2])
    assert bom[0]["Designator"] == "R1"
    cpl, _ = build_cpl_rows([p1, p2], [pl1, pl2])
    assert [r["Designator"] for r in cpl] == ["R1"]


def test_is_dnp_reads_the_schematic_attribute():
    assert is_dnp(DesignPart("M+", attributes={"DNP": "1"}))
    assert is_dnp(DesignPart("JP", attributes={"DNP": "true"}))
    # empty or "0" means populate; so does no DNP attribute at all
    assert not is_dnp(DesignPart("R1", attributes={"DNP": ""}))
    assert not is_dnp(DesignPart("R1", attributes={"DNP": "0"}))
    assert not is_dnp(DesignPart("R1"))


def test_is_dnp_reads_a_dnp_value():
    # a VALUE of literally "DNP" is the other schematic spelling
    assert is_dnp(DesignPart("R3", value="DNP"))
    assert is_dnp(DesignPart("R4", value="dnp"))
    assert is_dnp(DesignPart("R5", value=" DNP "))
    # only the exact word — real values that merely contain it still populate
    assert not is_dnp(DesignPart("R6", value="10k"))
    assert not is_dnp(DesignPart("R7", value="DNP 10k"))


def test_dnp_attribute_excludes_part_from_bom_and_cpl():
    p1, pl1 = _r("R1", "C1")
    p2, pl2 = _r("M+", None, value="", footprint="TPTHRU-SLOT-1-3")
    p2.attributes = {"DNP": "1"}
    bom = build_bom_rows([p1, p2], [pl1, pl2])
    assert [r["Designator"] for r in bom] == ["R1"]
    cpl, _ = build_cpl_rows([p1, p2], [pl1, pl2])
    assert [r["Designator"] for r in cpl] == ["R1"]


def test_cpl_rows_and_layer_mapping():
    part, placement = _r("R1", "C1", x=-11.5, y=-5.2, angle=120)
    placement.mirror = True
    rows, applied = build_cpl_rows([part], [placement])
    assert rows == [
        {"Designator": "R1", "Mid X": "-11.5mm", "Mid Y": "-5.2mm",
         "Layer": "Bottom", "Rotation": 120}
    ]
    assert applied == []


def test_rotation_correction_matches_lcsc_or_footprint_and_wraps():
    corrections = [
        {"lcsc": "C19077482", "footprint": "DO-214AC(SMA)", "rotationOffsetDeg": 90},
        {"footprint": "SOT-23", "rotationOffsetDeg": 180},
    ]
    assert rotation_for(corrections, "C19077482", None)["rotationOffsetDeg"] == 90
    assert rotation_for(corrections, None, "SOT-23")["rotationOffsetDeg"] == 180
    assert rotation_for(corrections, "C999", "R-0603") is None

    part, placement = _r("D6", "C19077482", angle=300, footprint="DO-214AC(SMA)")
    rows, applied = build_cpl_rows([part], [placement], corrections)
    assert rows[0]["Rotation"] == 30  # (300 + 90) % 360
    assert applied[0]["designator"] == "D6" and applied[0]["rawAngle"] == 300


def test_redrawn_footprint_does_not_inherit_the_old_correction():
    corrections = [
        {"lcsc": "C19077439", "footprint": "D-SOD323", "rotationOffsetDeg": 180},
        {"lcsc": "C970025", "rotationOffsetDeg": 270},
    ]
    assert rotation_for(corrections, "C19077439", "D-SOD323")["rotationOffsetDeg"] == 180
    assert rotation_for(corrections, "C19077439", "D-SOD-323") is None
    # another part on the old footprint still gets the footprint's correction
    assert rotation_for(corrections, "C1", "D-SOD323")["rotationOffsetDeg"] == 180
    # an entry with no footprint is still keyed by the code alone
    assert rotation_for(corrections, "C970025", "ANY")["rotationOffsetDeg"] == 270

    part, placement = _r("D5", "C19077439", angle=90, footprint="D-SOD-323")
    rows, applied = build_cpl_rows([part], [placement], corrections)
    assert rows[0]["Rotation"] == 90 and applied == []


def test_part_only_correction_wins_for_that_part_on_that_footprint():
    corrections = [
        {"lcsc": "C1", "footprint": "SO08", "rotationOffsetDeg": 270},
        {"lcsc": "C2", "footprint": "SO08", "partOnly": True, "rotationOffsetDeg": 90},
        {"lcsc": "C3", "footprint": "SO08", "partOnly": True, "rotationOffsetDeg": 0},
    ]
    for order in (corrections, corrections[::-1]):  # never decided by file order
        def deg(code, footprint, order=order):
            hit = rotation_for(order, code, footprint)
            return hit and hit["rotationOffsetDeg"]
        assert deg("C2", "SO08") == 90
        assert deg("C3", "SO08") == 0  # a real answer, not "no entry"
        assert deg("C1", "SO08") == deg("C9", "SO08") == deg(None, "SO08") == 270
        # the same part on a redrawn footprint inherits nothing
        assert deg("C2", "IC-SOIC-8") is None and deg("C1", "IC-SOIC-8") is None
        assert deg("C2", None) is None


def test_part_only_correction_needs_both_keys(tmp_path):
    path = tmp_path / "t.json"
    path.write_text(json.dumps({"corrections": [
        {"lcsc": "C2", "partOnly": True, "rotationOffsetDeg": 90}]}))
    with pytest.raises(ValueError, match="needs both"):
        load_rotation_table("jlcpcb", path)


def test_a_zero_correction_still_writes_an_angle_within_0_to_359():
    part, _ = _r("U1", "C2")
    place = Placement("U1", x=1, y=2, angle=-90, footprint="SO08")
    rows, _ = build_cpl_rows([part], [place], [
        {"lcsc": "C2", "footprint": "SO08", "partOnly": True, "rotationOffsetDeg": 0}])
    assert rows[0]["Rotation"] == 270


def test_orientation_is_ignored_only_for_plain_chips():
    for desig, footprint in (("R1", "R-0603"), ("C1", "C-0603"), ("L1", "L-0805"),
                             ("FB2", "0603"), ("C9", "C0402")):
        assert not orientation_matters(desig, footprint, "x")
    for desig, footprint, value in (
            ("D1", "LED-0603-CHIP", "red"), ("C5", "C-E-5", "47u"), ("R6", "EXB38V", "10k"),
            ("R7", "0603x4", "330"), ("L2", "L-SMD-7.3X6.6", "10u"), ("U1", "SO08", ""),
            ("C3", "C-1206", "10u tantalum"), ("RN1", "R-0603", "1k"), ("C4", None, "1u"),
            ("LED1", "0603", "")):
        assert orientation_matters(desig, footprint, value), (desig, footprint)


def _preview_fixture(tmp_path):
    path = tmp_path / "jlcpcb.json"
    path.write_text(json.dumps({"house": "jlcpcb", "corrections": [
        {"lcsc": "C1", "footprint": "SO08", "rotationOffsetDeg": 270},
        {"lcsc": "C5", "footprint": "SO08", "partOnly": True, "rotationOffsetDeg": 90}]}))
    lines = [("U1", "C2", "SO08"), ("U2", "C1", "SO08"), ("U3", "C2", "NEW"),
             ("U4", "C5", "SO08"), ("R1", "C9", "R-0603"), ("J1", None, "HDR")]
    resolution = {
        "lines": [{"designators": [d], "comment": d + "-part", "ref": ref} for d, ref, _ in lines]
        + [{"designators": ["U9"], "ref": "C2", "dnp": True}],
        "placements": [{"designator": d, "x": 0, "y": 0, "angle": 0, "footprint": f}
                       for d, _, f in lines]
        + [{"designator": "U9", "x": 0, "y": 0, "angle": 0, "footprint": "SO08"}]}
    return path, resolution


def test_preview_check_sorts_seen_guess_unknown(tmp_path):
    path, resolution = _preview_fixture(tmp_path)

    def states():
        check = preview_check(resolution, load_rotation_table("jlcpcb", path))
        return {r["designator"]: (r["state"], r["offset"]) for r in check["rows"]}, check

    got, check = states()
    # an lcsc beside a footprint is no proof (U2), nor is an undated partOnly (U4)
    assert got == {"U1": ("guess", 270), "U2": ("guess", 270), "U3": ("unknown", 0),
                   "U4": ("guess", 90), "J1": ("unknown", 0)}
    assert check["plain"] == 1

    record, _ = mark_seen("jlcpcb", "c2", "SO08", 0, confirmed="worked-out",
                          seen="2026-12-16", path=path)
    assert (record["lcsc"], record["confirmed"]) == ("C2", "worked-out")
    got, check = states()
    # seen at its own angle; the same part on another footprint is still not seen
    assert got["U1"] == ("seen", 0) and got["U3"] == ("unknown", 0)
    text = format_preview_check(check)
    assert "4 part(s) not yet seen in JLCPCB's preview" in text
    assert "U1" not in text and "no LCSC number" in text
    assert "correction +270°, not checked for this part" in text

    resolution["lines"][0]["ref"] = "C77"  # swapped part: not seen
    assert states()[0]["U1"] == ("guess", 270)
    forget_seen("jlcpcb", "C2", "SO08", path=path)
    with pytest.raises(ValueError, match="no entry for"):
        forget_seen("jlcpcb", "C2", "SO08", path=path)


def test_preview_record_refuses_what_it_cannot_mean(tmp_path):
    path, resolution = _preview_fixture(tmp_path)
    before = path.read_bytes()
    for house, code, footprint, kw in (("pcbway", "C2", "SO08", {}),
                                       ("jlcpcb", "LM358", "SO08", {}),
                                       ("jlcpcb", "C2", " ", {}),
                                       ("jlcpcb", "C2", "SO08", {"seen": "yesterday"}),
                                       ("jlcpcb", "C2", "SO08", {"confirmed": "maybe"})):
        with pytest.raises(ValueError):
            mark_seen(house, code, footprint, 0, path=path, **kw)
    assert path.read_bytes() == before
    text = format_preview_check(preview_check(resolution, load_rotation_table(
        "pcbway", directory=tmp_path)))
    assert "not supported for PCBWay yet" in text
    path.write_text(json.dumps({"corrections": [
        {"footprint": "X", "rotationOffsetDeg": 90, "seen": "2026-12-16"}]}))
    with pytest.raises(ValueError, match="only a partOnly entry"):
        load_rotation_table("jlcpcb", path)


def test_load_rotations_missing_db_is_empty(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # nothing to walk up to
    table = load_rotation_table("jlcpcb")
    assert table.corrections == [] and table.path is None


def test_load_rotations_walks_up_from_cwd(tmp_path, monkeypatch):
    folder = tmp_path / "data" / "cpl-rotations"
    folder.mkdir(parents=True)
    (folder / "jlcpcb.json").write_text(
        json.dumps({"corrections": [{"lcsc": "C1", "rotationOffsetDeg": 90}]})
    )
    nested = tmp_path / "a" / "b"
    nested.mkdir(parents=True)
    monkeypatch.chdir(nested)
    assert load_rotation_table("jlcpcb").corrections[0]["lcsc"] == "C1"
    # a house without a table never borrows its neighbour's
    other = load_rotation_table("pcbway")
    assert other.corrections == [] and other.path is None


def test_a_table_is_refused_by_any_other_house(tmp_path):
    path = tmp_path / "table.json"
    path.write_text(json.dumps({"house": "jlcpcb", "corrections": []}))
    assert load_rotation_table("jlcpcb", path).path == path
    with pytest.raises(ValueError, match="table for JLCPCB, not PCBWay"):
        load_rotation_table("pcbway", path)
    with pytest.raises(ValueError, match="unknown PCBA house"):
        load_rotation_table("../evil")


def test_every_committed_table_says_whose_it_is():
    folder = Path(__file__).resolve().parent.parent / "data" / "cpl-rotations"
    names = [p.stem for p in folder.glob("*.json")]
    assert "jlcpcb" in names
    for name in names:
        assert json.loads((folder / f"{name}.json").read_text(
            encoding="utf-8"))["house"] == name


def test_write_csv_headers_and_rows(tmp_path):
    part, placement = _r("R1", "C1")
    rows, _ = build_cpl_rows([part], [placement])
    out = tmp_path / "cpl.csv"
    write_csv(rows, CPL_FIELDS, out)
    with out.open() as f:
        parsed = list(csv.reader(f))
    assert parsed[0] == list(CPL_FIELDS)
    assert parsed[1] == ["R1", "1.0mm", "2.0mm", "Top", "0"]

    bom = build_bom_rows([part], [placement])
    write_csv(bom, BOM_FIELDS, tmp_path / "bom.csv")
    with (tmp_path / "bom.csv").open() as f:
        assert next(csv.reader(f)) == list(BOM_FIELDS)


def test_write_csv_is_utf8_with_crlf_rows_on_every_platform(tmp_path):
    from hendley.providers.cpl import write_csv

    path = tmp_path / "bom.csv"
    write_csv([{"Comment": "10kΩ", "Designator": "R1"}], ("Comment", "Designator"), path)
    assert path.read_bytes() == "Comment,Designator\r\n10kΩ,R1\r\n".encode()

# -- part attributes across Fusion builds (2707.1.23 removed electronics.Attribute)

class _AttrBridge:
    """One real part, R1. ``entities`` says which attribute entity this build has."""

    def __init__(self, entities):
        self.entities = entities
        self.reads = []

    def read_all(self, entity_type, obj=None, page=1000):
        self.reads.append(entity_type)
        if entity_type == "electronics.Schematic":
            return [{"name": "demo sch.sch"}]
        if entity_type == "electronics.Part":
            return [{"object_id": 10, "name": "R1", "value": "22k", "device_object_id": 100},
                    {"object_id": 11, "name": "R2", "value": "22k", "device_object_id": 100}]
        if entity_type == "electronics.Device":
            return [{"object_id": 100, "package_object_id": 412}]
        if entity_type == "electronics.Package":
            return [{"object_id": 412, "name": "R-0603"}]
        if entity_type == "electronics.DeviceSet":
            return []
        if entity_type in ("electronics.PartAttribute", "electronics.Attribute"):
            if entity_type not in self.entities:
                raise BridgeError(f"{entity_type} read refused by Fusion: Validation failed")
            rows = [{"part_object_id": 10, "name": "LCSC", "value": "C31850"},
                    {"part_object_id": 11, "name": "LCSC", "value": "C31850"},
                    {"part_object_id": 11, "name": "DNP", "value": "1"}]
            if entity_type == "electronics.Attribute":
                [flt] = obj["filters"]  # the old entity answers only when scoped
                rows = [r for r in rows if r["part_object_id"] == flt["value"]]
            return rows
        raise AssertionError(entity_type)


def test_attributes_come_from_one_partattribute_read_on_2707_1_23():
    bridge = _AttrBridge({"electronics.PartAttribute"})
    _, parts = extract_schematic(bridge)
    assert [p.jlc_code for p in parts] == ["C31850", "C31850"]
    assert parts[1].attributes == {"LCSC": "C31850", "DNP": "1"}
    assert bridge.reads.count("electronics.PartAttribute") == 1
    assert "electronics.Attribute" not in bridge.reads  # the removed entity is never asked


def test_attributes_fall_back_to_the_scoped_read_on_an_older_build():
    bridge = _AttrBridge({"electronics.Attribute"})
    _, parts = extract_schematic(bridge)
    assert [p.jlc_code for p in parts] == ["C31850", "C31850"]
    assert bridge.reads.count("electronics.Attribute") == 2  # one per part


def test_unreadable_attributes_are_an_error_not_an_empty_bom():
    # The 2707.1.23 regression: electronics.Attribute was refused, the refusal
    # read as "no rows", and every part lost its LCSC code without a word.
    with pytest.raises(BridgeError, match="part attributes are not readable"):
        extract_schematic(_AttrBridge(set()))


def test_a_refused_read_raises_instead_of_reading_as_empty(monkeypatch):
    from hendley.ingestion.fusion.bridge import FusionBridge

    bridge = FusionBridge(host="127.0.0.1")
    monkeypatch.setattr(bridge, "call_tool", lambda name, args: {
        "error": "Validation failed with 2 error(s): Failed to match against any enum values."})
    with pytest.raises(BridgeError, match="electronics.Attribute read refused"):
        bridge.read("electronics.Attribute")
    monkeypatch.setattr(bridge, "call_tool", lambda name, args: {"items": []})
    assert bridge.read("electronics.Board") == {"items": []}  # empty stays empty


# -- position corrections -----------------------------------------------------

DPAK_SHIFT = {"lcsc": "C99124", "footprint": "DPAK-TO252", "partOnly": True,
              "rotationOffsetDeg": 90, "positionOffsetMm": {"x": 0, "y": -1.0}}


def _cpl(code, x, y, angle, corrections, mirror=False):
    rows, applied = build_cpl_rows(
        [DesignPart(designator="Q1", jlc_code=code)],
        [Placement("Q1", x, y, angle, mirror=mirror, footprint="DPAK-TO252")], corrections)
    return (rows[0]["Mid X"], rows[0]["Mid Y"], rows[0]["Rotation"]), applied


@pytest.mark.parametrize("ref,code,board,expected", [
    ("Q1", "C99124", (16, 106, 0), ("16mm", "105mm", 90)),
    ("Q2", "C99124", (41, 106, 90), ("42mm", "106mm", 180)),
    ("Q3", "C28969", (66, 106, 0), ("66mm", "105mm", 90)),
    ("Q4", "C28969", (91, 106, 90), ("92mm", "106mm", 180)),
    ("U1", "C55509", (16, 78, 0), ("16mm", "77mm", 0)),
    ("U2", "C55509", (41, 78, 90), ("42mm", "78mm", 90)),
])
def test_the_dpak_parts_move_toward_their_leads(ref, code, board, expected):
    """The committed JLCPCB entries on steinmetz-jlc-power-test-2."""
    table = load_rotation_table(
        "jlcpcb", directory=Path(__file__).parents[1] / "data" / "cpl-rotations")
    assert _cpl(code, *board, table.corrections)[0] == expected


def test_a_position_offset_turns_with_the_board_angle_not_the_corrected_one():
    assert _cpl("C99124", 10, 10, 180, [DPAK_SHIFT])[0] == ("10mm", "11mm", 270)
    assert _cpl("C99124", 10, 10, 270, [DPAK_SHIFT])[0] == ("9mm", "10mm", 0)
    assert _cpl("C99124", 10, 10, 30, [DPAK_SHIFT])[0] == ("10.5mm", "9.133975mm", 120)


def test_no_position_offset_leaves_the_position_exactly_as_read():
    plain = {k: v for k, v in DPAK_SHIFT.items() if k != "positionOffsetMm"}
    got, applied = _cpl("C99124", 10.1234567, -3.0, 0, [plain])
    assert got == ("10.1234567mm", "-3.0mm", 90) and "shift" not in applied[0]
    assert _cpl("C1", 10, 10, 0, [DPAK_SHIFT])[0] == ("10mm", "10mm", 0)


def test_moves_are_printed_and_the_bottom_side_is_refused_out_loud(tmp_path):
    resolution = {
        "lines": [{"designators": ["Q1", "Q2"], "ref": "C99124"}],
        "placements": [
            {"designator": "Q1", "x": 16, "y": 106, "angle": 0, "footprint": "DPAK-TO252"},
            {"designator": "Q2", "x": 41, "y": 106, "angle": 90, "mirror": True,
             "footprint": "DPAK-TO252"}]}
    notes: list[str] = []
    export_cpl(resolution, tmp_path / "cpl.csv",
               RotationTable("jlcpcb", tmp_path / "t.json", [DPAK_SHIFT]), notes.append)
    assert any(n.startswith("position corrected: Q1 16,106 → 16,105 mm") for n in notes)
    assert any(n.startswith("position NOT corrected: Q2 is on the bottom") for n in notes)
    assert "Q2,41mm,106mm,Bottom,180" in (tmp_path / "cpl.csv").read_text(encoding="utf-8")


@pytest.mark.parametrize("change", [
    {"partOnly": False}, {"positionOffsetMm": {"y": -1.0}}, {"positionOffsetMm": None},
    {"positionOffsetMm": {"x": 0, "y": "-1"}}, {"positionOffsetMm": {"x": 0, "y": 1, "z": 0}},
])
def test_a_malformed_position_offset_is_refused(tmp_path, change):
    path = tmp_path / "jlcpcb.json"
    path.write_text(json.dumps({"house": "jlcpcb", "corrections": [{**DPAK_SHIFT, **change}]}))
    with pytest.raises(ValueError, match="positionOffsetMm"):
        load_rotation_table("jlcpcb", path)
