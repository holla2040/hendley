"""JLCPCB order files — the BOM builder behind ``hendley pcba``.

The manufacturing side of the pcba flow: take the extracted design
(:mod:`hendley.ingestion.fusion.live_design`) and format JLCPCB's upload BOM.
Selection never happens here — DNP exclusion and grouping are the only
transformations, both driven by data already on the parts. The CPL half and the
rotation tables are shared by every house and live in
:mod:`hendley.providers.cpl`.
"""

from __future__ import annotations

from ...ingestion.fusion.live_design import Placement, is_dnp, natural_key
from ...ingestion.fusion.parts_json import DesignPart

BOM_FIELDS = ("Comment", "Designator", "Footprint", "JLCPCB Part #")


# ---------------------------------------------------------------------------
# BOM assembly
# ---------------------------------------------------------------------------

def build_bom_rows(parts: list[DesignPart], placements: list[Placement]) -> list[dict]:
    """Group parts into JLC BOM lines by identical (comment, footprint, JLC code).

    Comment is the schematic value, falling back to the MPN. Footprint is the
    board's library package name (falling back to the PACKAGE attribute).
    Do-not-populate parts — the ``DNP`` attribute or the board's ``populate``
    flag — are left out (matching their absence from the CPL).
    """
    place_by_desig = {pl.designator: pl for pl in placements}
    groups: dict[tuple[str, str, str], list[str]] = {}
    for part in parts:
        placed = place_by_desig.get(part.designator)
        if is_dnp(part) or (placed is not None and not placed.populate):
            continue
        footprint = (placed.footprint if placed else None) or part.package or ""
        comment = (part.value or "").strip() or (part.manufacturer_part or "")
        key = (comment, footprint, part.jlc_code or "")
        groups.setdefault(key, []).append(part.designator)

    rows = [
        {
            "Comment": comment,
            "Designator": ",".join(sorted(desigs, key=natural_key)),
            "Footprint": footprint,
            "JLCPCB Part #": code,
        }
        for (comment, footprint, code), desigs in groups.items()
    ]
    rows.sort(key=lambda r: natural_key(r["Designator"].split(",")[0]))
    return rows
