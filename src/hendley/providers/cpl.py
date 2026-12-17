"""Placement files (CPL) and the per-house rotation tables behind them.

Shared by every provider adapter; knows no concrete provider.

Rotation tables
---------------
Some library footprints are drawn with a zero-orientation that differs from
what an assembly house expects, so those parts need the same hand-rotation on
every submission to that house. Each house has its OWN table,
``data/cpl-rotations/<house>.json`` (``jlcpcb.json``, ``pcbway.json``), because
houses disagree about where pin 1 sits at zero. A house with no table ships the
board's own angles: there is no fallback to another house's corrections, ever.

A table records each correction once, keyed by library footprint name (LCSC
code when no footprint is recorded), never designator. When one part on a
footprint needs a different angle from the rest, an entry with ``"partOnly":
true`` names that LCSC code AND that footprint, and wins for exactly that pair.
``build_cpl_rows`` applies the result: ``rotation = (angle + rotationOffsetDeg) % 360``, positive =
counterclockwise.
"""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from ..ingestion.fusion.live_design import Placement, is_dnp
from ..ingestion.fusion.parts_json import DesignPart

CPL_FIELDS = ("Designator", "Mid X", "Mid Y", "Layer", "Rotation")
ROTATIONS_DIR = Path("data") / "cpl-rotations"
HOUSES = {"jlcpcb": "JLCPCB", "pcbway": "PCBWay"}  # provider key → printed name


# ---------------------------------------------------------------------------
# Rotation tables
# ---------------------------------------------------------------------------

@dataclass
class RotationTable:
    """One house's corrections. ``path`` is None when the house has no table."""

    house: str
    path: Path | None = None
    corrections: list[dict] = field(default_factory=list)

    @property
    def label(self) -> str:
        return HOUSES.get(self.house, self.house)


def find_rotations_dir(explicit: str | Path | None = None) -> Path | None:
    """Locate ``data/cpl-rotations/``: explicit path, else walk up from cwd."""
    if explicit:
        return Path(explicit)
    here = Path.cwd()
    for candidate in (here, *here.parents):
        p = candidate / ROTATIONS_DIR
        if p.is_dir():
            return p
    return None


def load_rotation_table(house: str, path: str | Path | None = None,
                        directory: str | Path | None = None) -> RotationTable:
    """The table for ``house``: an explicit file, else ``<directory>/<house>.json``.

    No file means an empty table with ``path=None``. A file that says it belongs
    to a different house is refused rather than applied.
    """
    if house not in HOUSES:
        raise ValueError(f"unknown PCBA house {house!r} (known: {', '.join(HOUSES)})")
    if path is None:
        folder = find_rotations_dir(directory)
        if folder is None or not (folder / f"{house}.json").exists():
            return RotationTable(house)
        path = folder / f"{house}.json"
    path = Path(path)
    doc = json.loads(path.read_text(encoding="utf-8"))
    owner = doc.get("house")
    if owner and owner != house:
        raise ValueError(f"{path} is the rotation table for {HOUSES.get(owner, owner)}, "
                         f"not {HOUSES[house]} — refusing to apply it")
    corrections = doc.get("corrections", [])
    for c in corrections:
        if c.get("partOnly") and not (c.get("lcsc") and c.get("footprint")):
            raise ValueError(f"{path}: a partOnly correction needs both 'lcsc' and "
                             f"'footprint': {json.dumps(c, ensure_ascii=False)}")
    return RotationTable(house, path, corrections)


def new_table_doc(house: str) -> dict:
    """The starting document for a house that has no table yet."""
    label = HOUSES[house]
    return {
        "schemaVersion": 1,
        "house": house,
        "description": f"CPL rotation corrections for {label} only. Each PCBA house has "
                       "its own table in this folder; one house's corrections are never "
                       "applied to another's order.",
        "convention": "rotationOffsetDeg is degrees COUNTERCLOCKWISE, added to the board "
                      "angle (mod 360).",
        "corrections": [],
    }


def rotation_for(corrections: list[dict], jlc_code: str | None, footprint: str | None) -> dict | None:
    """Match a correction: this part on this footprint, else the footprint,
    else the LCSC code.

    A ``partOnly`` entry applies to its LCSC code on its footprint and nothing
    else, and beats the footprint's own entry wherever it is listed. An offset
    of 0 there means this part needs no correction. Without the flag, an
    ``lcsc`` beside a ``footprint`` only records which part it was seen on.

    The error belongs to the footprint's drawing, so a correction that names a
    footprint applies only to that footprint. A redrawn footprint gets a new
    name and must not inherit the old one's correction through the part's LCSC
    code: C19077439 needs 180 degrees on ``D-SOD323`` and none on
    ``D-SOD-323``. The LCSC code decides only when the correction or the
    placement has no footprint.
    """
    if footprint and jlc_code:
        for c in corrections:
            if (c.get("partOnly") and c.get("lcsc") == jlc_code
                    and c.get("footprint") == footprint):
                return c
    for c in corrections:
        if c.get("partOnly"):
            continue
        if footprint and c.get("footprint"):
            if c["footprint"] == footprint:
                return c
        elif jlc_code and c.get("lcsc") == jlc_code:
            return c
    return None


# ---------------------------------------------------------------------------
# CPL assembly
# ---------------------------------------------------------------------------

def build_cpl_rows(
    parts: list[DesignPart], placements: list[Placement], corrections: list[dict] | None = None
) -> tuple[list[dict], list[dict]]:
    """One CPL row per populated placement (DNP parts skipped), corrections applied.

    Returns ``(rows, applied)`` where ``applied`` records each correction that
    fired (designator, raw angle, corrected rotation, matched key) so callers
    can surface what changed.
    """
    corrections = corrections or []
    part_by_desig = {p.designator: p for p in parts}
    rows: list[dict] = []
    applied: list[dict] = []
    for pl in placements:
        part = part_by_desig.get(pl.designator)
        if not pl.populate or (part is not None and is_dnp(part)):
            continue
        rotation = pl.angle
        c = rotation_for(corrections, part.jlc_code if part else None, pl.footprint)
        if c:
            rotation = (rotation + c["rotationOffsetDeg"]) % 360
            applied.append(
                {
                    "designator": pl.designator,
                    "rawAngle": pl.angle,
                    "rotation": rotation,
                    "matched": (f"{c['lcsc']} on {c['footprint']} only"
                                if c.get("partOnly")
                                else c.get("lcsc") or c.get("footprint")),
                }
            )
        rows.append(
            {
                "Designator": pl.designator,
                "Mid X": f"{pl.x}mm",
                "Mid Y": f"{pl.y}mm",
                "Layer": "Bottom" if pl.mirror else "Top",
                "Rotation": rotation,
            }
        )
    return rows, applied


def export_cpl(resolution: dict, path: Path, table: RotationTable,
               note: Callable[[str], None]) -> None:
    """Write the resolution's placements to ``path`` with ``table`` applied,
    noting each correction and, always, whose table was used."""
    parts = [
        DesignPart(designator=desig,
                   # an LCSC code is JLC's key; no other house's ref is one
                   jlc_code=line.get("ref") if table.house == "jlcpcb" else None,
                   attributes={"DNP": "1"} if line.get("dnp") else {})
        for line in resolution.get("lines") or []
        for desig in line.get("designators") or []
    ]
    placements = [
        Placement(
            designator=p["designator"],
            x=p["x"], y=p["y"], angle=p["angle"],
            mirror=bool(p.get("mirror", False)),
            populate=bool(p.get("populate", True)),
            footprint=p.get("footprint"),
        )
        for p in resolution.get("placements") or []
    ]
    rows, applied = build_cpl_rows(parts, placements, table.corrections)
    for a in applied:
        if a["rotation"] == a["rawAngle"]:  # a partOnly 0: the footprint's entry is off
            note(f"rotation kept: {a['designator']} {a['rawAngle']}° "
                 f"(matched {a['matched']})")
            continue
        note(f"rotation corrected: {a['designator']} {a['rawAngle']}° → "
             f"{a['rotation']}° (matched {a['matched']})")
    if table.path is None:
        note(f"rotation table: none for {table.label} — {path.name} carries the "
             "board's own angles; no other house's corrections were used")
    else:
        note(f"rotation table: {table.label} ({table.path}) — "
             f"{sum(a['rotation'] != a['rawAngle'] for a in applied)} of "
             f"{len(rows)} placement(s) corrected")
    write_csv(rows, CPL_FIELDS, path)


def write_csv(rows: list[dict], fields: tuple[str, ...], path: Path) -> None:
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(fields))
        writer.writeheader()
        writer.writerows(rows)
