"""The object-model reader wired into the app and the MCP server: Refresh
carries the preflight as warnings, the script reader gives the same intake as
the row reader, and the measured land reaches the agent as evidence."""

import json

import test_pcba_golden as golden
from test_object_model import ScriptBridge, preflight_document, soic

from hendley.ingestion.fusion import object_model as om


def _app(tmp_path, bridge):
    from hendley.app.server import HendleyApp

    return HendleyApp(db_path=tmp_path / "parts.db", outdir=tmp_path / "out",
                      bridge_factory=lambda host: bridge,
                      interpreter_factory=lambda: None,
                      draft_path=tmp_path / "draft.json",
                      cache_path=tmp_path / "design-cache.json")


def test_refresh_carries_the_preflight_and_never_depends_on_it(tmp_path, monkeypatch):
    monkeypatch.delenv("HENDLEY_FUSION_READER", raising=False)

    class WithPreflight(golden.FakeBridge):
        def execute_script(self, source):
            if "airWires" not in source:
                return {"success": False, "error": "not in this fake"}
            return {"success": True, "message": "HENDLEY-JSON:" + json.dumps(
                preflight_document(airwires=2, airwiresBySignal={"GND": 2}))}

    out = _app(tmp_path, WithPreflight()).api_intake({"productionQuantity": 1})
    assert out["preflight"]["warnings"] == ["2 unrouted connection(s): GND (2)"]
    # a bridge that cannot run scripts: the same intake, no preflight key
    plain = _app(tmp_path, golden.FakeBridge()).api_intake({"productionQuantity": 1})
    assert "preflight" not in plain
    assert plain["requirements"] == out["requirements"]


def test_refresh_through_the_script_reader_matches_the_row_reader(tmp_path, monkeypatch):
    monkeypatch.delenv("HENDLEY_FUSION_READER", raising=False)
    rows = _app(tmp_path, golden.FakeBridge()).api_intake({"productionQuantity": 1})
    monkeypatch.setenv("HENDLEY_FUSION_READER", "script")
    script = _app(tmp_path, ScriptBridge()).api_intake({"productionQuantity": 1})
    assert script["placements"] == rows["placements"]

    def essentials(doc):
        return [(ln["designators"], ln.get("comment"), ln.get("providerRefs"), ln.get("dnp"))
                for ln in doc["requirements"]["lines"]]

    assert essentials(script) == essentials(rows)


def test_refresh_stops_when_fusion_hangs_in_the_preflight(tmp_path, monkeypatch):
    import pytest

    from hendley.app.server import ApiError

    monkeypatch.delenv("HENDLEY_FUSION_READER", raising=False)
    after = []

    class Hangs(golden.FakeBridge):
        hung = False

        def execute_script(self, source):
            if self.hung:
                after.append(source)
            if "airWires" not in source:
                return {"success": False, "error": "not in this fake"}
            self.hung = True
            raise TimeoutError("timed out")

        def read_all(self, *args, **kw):
            if self.hung:
                after.append(args)
            return super().read_all(*args, **kw)

    with pytest.raises(ApiError, match="Fusion did not answer"):
        _app(tmp_path, Hangs()).api_intake({"productionQuantity": 1})
    assert after == []


def test_the_page_shows_the_board_check_as_warnings_only():
    from hendley.app.ui import PAGE_HTML

    assert "function preflightHtml()" in PAGE_HTML
    assert "nothing here blocks the export" in PAGE_HTML
    # the export gate does not read the preflight
    gate = PAGE_HTML[PAGE_HTML.index("function renderExport()"):
                     PAGE_HTML.index("function renderMain()")]
    assert "preflight" not in gate


def test_measured_land_joins_the_headline_as_evidence():
    from hendley.app.server import _land_evidence

    geometry = om.land_geometry(soic(16, 5.4))
    assert _land_evidence("Small Outline package 150 mil", None) == (
        "Small Outline package 150 mil")
    text = _land_evidence("Small Outline package 150 mil", geometry)
    assert text.startswith("Small Outline package 150 mil; measured land: 16 SMD pad(s)")
    assert _land_evidence(None, None) == ""


def test_mcp_tools_answer_instead_of_raising():
    from hendley import mcpserver

    class Down:
        def execute_script(self, source):
            raise OSError("connection refused")

    assert mcpserver.fusion_library_lookup(text="LDO", bridge=Down())["available"] is False
    assert "error" in mcpserver.board_preflight(bridge=Down())
    report = mcpserver.board_preflight(bridge=ScriptBridge(preflight=preflight_document()))
    assert report["warnings"] == []
