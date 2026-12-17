"""The pinout stop: no order file for a flagged device until a person answers."""

import io
import json
import shutil
import sys
from pathlib import Path

import pytest

from hendley import pinout
from hendley.app.server import ApiError, HendleyApp
from hendley.cli import main
from hendley.domain.model import RequirementLine
from hendley.ingestion.fusion.live_design import parts_from_rows
from hendley.providers.jlcpcb.adapter import JLCPCBAdapter
from hendley.providers.pcbway.adapter import PCBWayAdapter
from hendley.requirements import requirements_from_design

DATA = Path(__file__).parents[1] / "data" / "pinout"


@pytest.fixture(autouse=True)
def folder(tmp_path, monkeypatch):
    """The committed list, and confirmations that never reach the repo."""
    d = tmp_path / "pinout"
    d.mkdir()
    shutil.copy(DATA / "flagged.json", d)
    monkeypatch.setenv("HENDLEY_PINOUT_DIR", str(d))
    return d


def line(refs=("U1",), code="C6186", version="-SOT-223", device="VREG", **more):
    footprint = {"-SIP3": "VREG-SIP3", "-SIP3-ALT": "VREG-SIP3-ALT"}.get(
        version, version.lstrip("-"))
    return {"designators": list(refs), "comment": "3.3V", "footprint": footprint,
            "ref": code, "mpn": "AMS1117-3.3",
            "libraryDevice": {"device": device, "version": version, "library": "holla",
                              "libraryVersion": 859}, **more}


def doc(*lines):
    return {"design": "t", "provider": "jlcpcb", "lines": list(lines), "placements": [
        {"designator": d, "x": 1, "y": 2, "angle": 0, "footprint": x["footprint"]}
        for x in lines for d in x["designators"]]}


class Terminal(io.StringIO):
    def isatty(self):
        return True


# -- what is asked ------------------------------------------------------------

@pytest.mark.parametrize("version,pins", [
    ("-SOT-223", "GND 1, VOUT 2 and tab (4), VIN 3; on older boards pad 2 has no pin (suits 1117 types)"),
    ("-DPAK-TO252", "VIN 1 (left lead), VOUT 2 (right lead), GND 3 (tab) (suits 78xx types)"),
    ("-D2PAK-TO263-3", "VIN 1, GND 2 (tab), VOUT 3 (suits 78xx types)"),
    ("-TO-220V", "VIN 1, GND 2, VOUT 3 (suits 78xx types)"),
    ("-TO-220H", "VIN 1, GND 2, VOUT 3 (suits 78xx types)"),
    ("-SIP3", "VIN 1, GND 2, VOUT 3 (suits 78xx types)"),
    ("-SIP3-ALT", "VIN 1, GND 2, VOUT 3 (suits 78xx types)"),
])
def test_every_vreg_version_is_asked_with_its_own_pins(version, pins):
    item, = pinout.pending(doc(line(version=version)))
    assert item["pins"] == pins
    text = pinout.describe(item)
    for shown in ("U1", "3.3V", "AMS1117-3.3", "C6186", f"VREG{version}", pins, "AMS1117 in a"):
        assert shown in text


def test_a_version_not_on_the_list_still_stops():
    item, = pinout.pending(doc(line(version="-TO-247")))
    assert "not on record for this version" in item["pins"]


def test_the_pins_follow_the_footprint_on_the_board_not_the_version_name():
    old = {**line(code="C55509", version="-DPAK-TO252"), "footprint": "DPAK"}
    new = line(code="C55509", version="-DPAK-TO252")
    old_item, new_item = pinout.pending(doc(old))[0], pinout.pending(doc(new))[0]
    assert old_item["pins"].startswith("VIN 1, GND 2 (tab), VOUT 3")
    assert new_item["pins"].startswith("VIN 1 (left lead), VOUT 2 (right lead), GND 3")
    pinout.confirm(new_item, via="app")
    assert pinout.pending(doc(old))  # checked against the new wiring only
    pinout.confirm(old_item, via="app")
    assert pinout.pending(doc(old, new)) == []
    odd, = pinout.pending(doc({**new, "footprint": "DPAK-MINE"}))
    assert "not on record" in odd["pins"]


@pytest.mark.parametrize("footprint", ["DPAK", "D2PAK", "VREG-SIP3", "VREG-SIP3-ALT",
                                       "SOT-223", "TO-220V", "TO-220H", "D2PAK-TO263-3",
                                       "DPAK-TO252"])
def test_every_footprint_name_old_and_new_is_caught_without_a_device_name(footprint):
    x = {**line(), "footprint": footprint}
    del x["libraryDevice"]
    assert pinout.pending(doc(x))[0]["matchedOn"] == "footprint"


def test_other_devices_and_dnp_are_not_asked():
    assert pinout.pending(doc(line(device="FET-NCH"), line(device="VREG-MT3608"),
                              line(dnp=True))) == []


def test_without_a_device_name_the_footprint_is_matched_and_says_so():
    x = line()
    del x["libraryDevice"]
    item, = pinout.pending(doc(x))
    assert item["matchedOn"] == "footprint" and "does not say which library device" in item["note"]
    assert pinout.pending(doc({**x, "footprint": "SOIC-8"})) == []
    urn = {"deviceSetUrn": "urn:x#deviceset:FET-NCH", "deviceVariant": "-SOT-223"}
    assert pinout.pending(doc({**x, "libraryIdentity": urn})) == []


# -- what an answer covers ------------------------------------------------------

def test_an_answer_covers_one_part_on_one_version_and_one_note(folder):
    item, = pinout.pending(doc(line()))
    pinout.confirm(item, via="terminal", today="2026-12-17")
    assert pinout.pending(doc(line(refs=("U9",)))) == []
    assert pinout.pending(doc(line(code="C55509")))
    assert pinout.pending(doc(line(version="-DPAK-TO252")))
    bare = line()
    del bare["libraryDevice"]
    assert pinout.pending(doc(bare))
    record, = json.loads((folder / "confirmed.json").read_text("utf-8"))["confirmed"]
    assert (record["code"], record["confirmed"], record["via"]) == (
        "C6186", "2026-12-17", "terminal")

    flagged = json.loads((folder / "flagged.json").read_text("utf-8"))
    flagged["devices"][0]["versions"][0]["pins"] = "VIN 1, VOUT 2, GND 3"
    (folder / "flagged.json").write_text(json.dumps(flagged), "utf-8")
    assert pinout.pending(doc(line()))


def test_a_part_not_chosen_yet_stops_and_cannot_be_confirmed():
    item, = pinout.pending(doc(line(code=None, mpn=None)))
    with pytest.raises(ValueError, match="choose a part number"):
        pinout.confirm(item, via="app")


def test_an_unusable_list_is_an_error_never_a_pass(folder):
    (folder / "flagged.json").write_text("{}", "utf-8")
    with pytest.raises(ValueError, match="no order files"):
        pinout.pending(doc(line(device="R")))
    (folder / "flagged.json").unlink()
    with pytest.raises(ValueError, match="no order files"):
        pinout.pending(doc(line(device="R")))


# -- nothing is written ---------------------------------------------------------

@pytest.mark.parametrize("adapter", [JLCPCBAdapter, PCBWayAdapter])
def test_the_adapters_write_nothing_until_confirmed(adapter, tmp_path):
    out = tmp_path / "out"
    with pytest.raises(pinout.PinoutNotConfirmed):
        adapter().export(doc(line()), out)
    assert not out.exists()
    pinout.confirm(pinout.pending(doc(line()))[0], via="app")
    assert len(adapter().export(doc(line()), out)) == 2


@pytest.mark.parametrize("provider", ["jlcpcb", "pcbway"])
def test_hendley_bom_prints_and_writes_nothing_when_nobody_is_there(
        provider, tmp_path, monkeypatch, capsys):
    res = tmp_path / "res.json"
    res.write_text(json.dumps(doc(line())))
    monkeypatch.setattr(sys, "stdin", io.StringIO("C6186\n"))  # a script piping the answer
    assert main(["bom", str(res), "--provider", provider]) == 1
    assert main(["bom", str(res), "--provider", provider, "-o", str(tmp_path / "b.csv")]) == 1
    got = capsys.readouterr()
    assert got.out == "" and not (tmp_path / "b.csv").exists()
    assert "Nobody could be asked here" in got.err


def _pcba(monkeypatch, tmp_path, typed=None):
    """`hendley pcba` on the golden design with a VREG on it."""
    import test_pcba_golden as g

    import hendley.ingestion.fusion.bridge as bridge_mod

    class Bridge(g.FakeBridge):
        def _rows(self, entity_type, obj):
            extra = {
                "electronics.Part": [{"object_id": 90, "name": "U1", "value": "3.3V",
                                      "device_object_id": 91, "deviceset_object_id": 92}],
                "electronics.Device": [{"object_id": 91, "name": "-SOT-223",
                                        "package_object_id": 93}],
                "electronics.Package": [{"object_id": 93, "name": "SOT-223"}],
                "electronics.PartAttribute": [
                    {"part_object_id": 90, "name": "LCSC", "value": "C6186"},
                    {"part_object_id": 90, "name": "MPN", "value": "AMS1117-3.3"}],
                "electronics.Element": [{"object_id": 94, "name": "U1", "x": 5, "y": 5,
                                         "angle": 0, "mirror": 0, "populate": 1,
                                         "package_object_id": 93}],
            }
            if entity_type == "electronics.DeviceSet":  # no URN: the name must survive
                return [{"object_id": 92, "name": "VREG", "library": "holla"}]
            rows = super()._rows(entity_type, obj)
            return rows + extra.get(entity_type, []) if rows else rows

    monkeypatch.setattr(bridge_mod, "FusionBridge", Bridge)
    err = Terminal() if typed is not None else io.StringIO()
    monkeypatch.setattr(sys, "stdin", Terminal(typed) if typed is not None else io.StringIO())
    monkeypatch.setattr(sys, "stderr", err)
    rc = main(["pcba", "--no-verify", "-o", str(tmp_path / "out")])
    return rc, err.getvalue()


def test_pcba_stops_before_any_file_when_nobody_is_there(tmp_path, monkeypatch):
    rc, err = _pcba(monkeypatch, tmp_path)
    assert rc == 1 and not (tmp_path / "out").exists()
    assert "STOP - check the pinout of U1" in err
    assert "AMS1117-3.3 (as typed in the design)" in err
    assert "An assistant or script must not answer" in err


@pytest.mark.parametrize("typed", ["", "\n", "y\n", "yes\n", "C6187\n"])
def test_pcba_takes_only_the_part_number_for_an_answer(typed, tmp_path, monkeypatch, folder):
    rc, _ = _pcba(monkeypatch, tmp_path, typed)
    assert rc == 1 and not (tmp_path / "out").exists()
    assert not (folder / "confirmed.json").exists()


def test_pcba_writes_once_confirmed_and_does_not_ask_again(tmp_path, monkeypatch):
    rc, err = _pcba(monkeypatch, tmp_path, "c6186\n")
    assert rc == 0 and "recorded: C6186 on VREG-SOT-223" in err
    assert "U1" in (tmp_path / "out" / "cpl.csv").read_text()
    rc, err = _pcba(monkeypatch, tmp_path)
    assert rc == 0 and "STOP" not in err


def test_pcba_warns_that_files_already_there_are_old(tmp_path, monkeypatch):
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "bom.csv").write_text("old")
    rc, err = _pcba(monkeypatch, tmp_path)
    assert rc == 1 and "EARLIER run" in err
    assert (tmp_path / "out" / "bom.csv").read_text() == "old"


# -- the app --------------------------------------------------------------------

@pytest.fixture
def app(tmp_path):
    return HendleyApp(db_path=tmp_path / "parts.db", outdir=tmp_path / "out",
                      rotations_dir=tmp_path, draft_path=tmp_path / "draft.json")


def test_the_app_writes_nothing_until_the_button_is_pressed(app, tmp_path):
    body = {"resolution": doc(line())}
    got = app.api_emit(body)
    assert not got["readyToUpload"] and got["files"] == [] and not (tmp_path / "out").exists()
    assert got["blockers"][0]["check"] == "pinout-unverified"

    item, = app.api_pinout_check(body)["pinouts"]
    for wrong in ({"code": "C1", "note": item["note"]}, {"code": "C6186", "note": "other"}, {}):
        with pytest.raises(ApiError):
            app.api_pinout_confirm({**body, **wrong})
    assert app.api_pinout_confirm(
        {**body, "code": item["code"], "note": item["note"]})["pinouts"] == []
    assert app.api_emit(body)["readyToUpload"]


# -- the device name gets there -------------------------------------------------

def test_the_device_name_survives_from_fusion_to_the_requirement_file():
    part, = parts_from_rows(
        [{"object_id": 1, "name": "U1", "value": "5V", "device_object_id": 2,
          "deviceset_object_id": 3}], {1: {"LCSC": "C55509"}},
        [{"object_id": 2, "name": "-DPAK-TO252", "package_object_id": 4}],
        [{"object_id": 3, "name": "VREG", "library": "holla", "library_version": 859}],
        [{"object_id": 4, "name": "DPAK-TO252"}])
    want = {"device": "VREG", "version": "-DPAK-TO252", "library": "holla",
            "libraryVersion": 859}
    assert part.library_identity is None and part.library_device == want
    req, = requirements_from_design("d", [part], 1).lines
    assert RequirementLine.from_dict(req.to_dict()).library_device == want
