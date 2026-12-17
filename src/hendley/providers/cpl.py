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

Position corrections
--------------------
A ``partOnly`` entry may also carry ``"positionOffsetMm": {"x": 0, "y": -1.0}``,
for a house that draws the part off its pads. It is the move in mm in the
FOOTPRINT'S OWN FRAME at board angle 0, seen from the top; it is turned by the
element's board angle (not the corrected CPL angle) and added to the position.
Bottom-side parts are NOT moved: how a house reads a mirrored part's angle has
not been measured, so the direction would be a guess. The notes say so each time.

Seen, guess, unknown
--------------------
A house's zero angle can differ between two parts on ONE footprint (JLCPCB holds
PCA9685PW and SC16IS752IPW 90 degrees apart on ``IC-TSSOP-28``), so a footprint's
correction is only a guess for a part nobody has looked at. A ``partOnly`` entry
with a ``seen`` date is the record that a person checked that part on that
footprint in the house's placement preview. ``confirmed`` says how:
``as-shipped`` = the preview showed this final angle; ``worked-out`` = measured
from an upload at another angle, and the correction calculated. Only
:func:`mark_seen` writes a record, and only a person's say-so calls it.
"""

from __future__ import annotations

import csv
import json
import math
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Callable

from ..ingestion.fusion.live_design import Placement, is_dnp, natural_key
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
        if c.get("seen") and not c.get("partOnly"):
            raise ValueError(f"{path}: only a partOnly entry can be marked seen: "
                             f"{json.dumps(c, ensure_ascii=False)}")
        if "positionOffsetMm" in c:
            off = c["positionOffsetMm"]
            if not (c.get("partOnly") and isinstance(off, dict) and set(off) == {"x", "y"}
                    and all(type(v) in (int, float) and math.isfinite(v)
                            for v in off.values())):
                raise ValueError(f"{path}: 'positionOffsetMm' needs a partOnly entry and "
                                 "numbers for exactly 'x' and 'y': "
                                 f"{json.dumps(c, ensure_ascii=False)}")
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
# The preview record
# ---------------------------------------------------------------------------

CONFIRMED = ("as-shipped", "worked-out")
# the record is kept by LCSC code, which only JLCPCB uses
PREVIEW_HOUSES = ("jlcpcb",)

_PLAIN_PREFIXES = {"R", "C", "L", "FB"}
_PLAIN_FOOTPRINT = re.compile(
    r"(?:R|C|L|FB)?[-_ ]?(?:01005|0201|0402|0603|0805|1206|1210|1812|2010|2512)", re.I)
_POLARIZED = re.compile(r"tant|elec|polar|alum", re.I)


def orientation_matters(designator: str, footprint: str | None, value: str | None) -> bool:
    """False only for a plain two-terminal chip: an R, C, L or FB designator on a
    footprint named as nothing but a chip size. Anything else — an array, a
    can, a wound inductor, an unfamiliar name — counts as mattering."""
    prefix = re.match(r"[A-Za-z]*", designator or "").group(0).upper()
    return not (prefix in _PLAIN_PREFIXES
                and _PLAIN_FOOTPRINT.fullmatch((footprint or "").strip())
                and not _POLARIZED.search(value or ""))


def preview_check(resolution: dict, table: RotationTable) -> dict:
    """Which placements a person has really seen in this house's preview.

    One row per placement that ships and whose orientation matters: ``seen``
    (this part on this footprint is on record), ``guess`` (an unrecorded part;
    some other correction applies) or ``unknown`` (nothing applies, the board's
    own angle ships). A warning for a person, never a gate.
    """
    by_desig = {d: line for line in resolution.get("lines") or []
                for d in line.get("designators") or []}
    supported = table.house in PREVIEW_HOUSES
    rows, plain = [], 0
    for pl in resolution.get("placements") or []:
        line = by_desig.get(pl["designator"]) or {}
        if line.get("dnp") or not pl.get("populate", True):
            continue
        part = line.get("comment") or line.get("mpn") or ""
        if not orientation_matters(pl["designator"], pl.get("footprint"), part):
            plain += 1
            continue
        code = line.get("ref") if supported else None
        entry = rotation_for(table.corrections, code, pl.get("footprint"))
        state = ("unknown" if entry is None
                 else "seen" if entry.get("seen") else "guess")
        rows.append({
            "designator": pl["designator"], "part": part, "code": code,
            "footprint": pl.get("footprint"), "state": state,
            "offset": entry["rotationOffsetDeg"] if entry else 0,
            "seen": (entry or {}).get("seen") if state == "seen" else None,
            "confirmed": (entry or {}).get("confirmed") if state == "seen" else None,
        })
    return {"provider": table.house, "house": table.label, "supported": supported,
            "rows": rows, "plain": plain}


def format_preview_check(check: dict) -> str:
    """The list a person works through in the house's preview."""
    house, rows = check["house"], check["rows"]
    if not check["supported"]:
        return (f"preview check: not supported for {house} yet (the record is kept by "
                f"LCSC number) — check pin 1 of all {len(rows)} part(s) whose "
                "orientation matters")
    tail = f"; {check['plain']} plain R/C/L left out" if check["plain"] else ""
    groups: dict[tuple, list[str]] = {}
    for r in rows:
        if r["state"] != "seen":
            key = (r["state"], r["part"], r["code"] or "", r["footprint"] or "", r["offset"])
            groups.setdefault(key, []).append(r["designator"])
    seen = sum(r["state"] == "seen" for r in rows)
    if not groups:
        return (f"preview check: all {seen} part(s) whose orientation matters have been "
                f"seen in {house}'s preview{tail}")
    out = [f"preview check: {len(rows) - seen} part(s) not yet seen in {house}'s preview "
           f"— check pin 1 there ({seen} already seen{tail})"]
    table = [(state.upper(), ",".join(desigs), part or "?", code or "no LCSC number",
              footprint or "no footprint",
              f"correction {offset:+d}°, not checked for this part" if state == "guess"
              else "no correction on record, board angle used")
             for (state, part, code, footprint, offset), desigs in sorted(
                 groups.items(), key=lambda g: (g[0][0], natural_key(g[1][0])))]
    widths = [max(len(row[i]) for row in table) for i in range(5)]
    out += ["  " + "  ".join(c.ljust(w) for c, w in zip(row, widths)) + "  " + row[5]
            for row in table]
    out.append("once you have checked one: hendley seen LCSC FOOTPRINT CORRECTION")
    return "\n".join(out)


def _edit_table(house: str, path: str | Path | None, directory: str | Path | None,
                edit: Callable[[list[dict]], None]) -> RotationTable:
    table = load_rotation_table(house, path, directory)
    target = table.path
    if target is None:
        folder = find_rotations_dir(directory)
        if folder is None or not folder.is_dir():
            raise ValueError("data/cpl-rotations not found — run from the repo")
        target = folder / f"{house}.json"
    doc = (json.loads(target.read_text(encoding="utf-8")) if table.path
           else new_table_doc(house))
    edit(doc.setdefault("corrections", []))
    target.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n",
                      encoding="utf-8", newline="")
    return load_rotation_table(house, target)


def mark_seen(house: str, code: str, footprint: str, offset: int, *,
              confirmed: str = "as-shipped", seen: str | None = None,
              mpn: str | None = None, note: str | None = None,
              path: str | Path | None = None,
              directory: str | Path | None = None) -> tuple[dict, RotationTable]:
    """Record that a person saw this part on this footprint in the preview."""
    if house not in PREVIEW_HOUSES:
        raise ValueError(f"a preview record is not supported for {HOUSES.get(house, house)} "
                         "yet: it is kept by LCSC number")
    code, footprint = code.strip().upper(), footprint.strip()
    if not re.fullmatch(r"C\d+", code) or not footprint:
        raise ValueError("an LCSC number (C12345) and a footprint are both required")
    if confirmed not in CONFIRMED:
        raise ValueError(f"confirmed must be one of {', '.join(CONFIRMED)}")
    seen = date.fromisoformat(seen).isoformat() if seen else date.today().isoformat()
    record: dict = {}

    def edit(corrections: list[dict]) -> None:
        nonlocal record
        record = next((c for c in corrections if c.get("partOnly")
                       and c["lcsc"] == code and c["footprint"] == footprint), None)
        if record is None:
            record = {"lcsc": code}
            corrections.append(record)
        if mpn:
            record["mpn"] = mpn
        record.update(footprint=footprint, partOnly=True,
                      rotationOffsetDeg=int(offset) % 360, seen=seen, confirmed=confirmed,
                      verified=note or f"{seen} marked as seen in {HOUSES[house]}'s "
                                       "placement preview")

    table = _edit_table(house, path, directory, edit)
    return record, table


def forget_seen(house: str, code: str, footprint: str, *, path: str | Path | None = None,
                directory: str | Path | None = None) -> RotationTable:
    """Drop the part's own entry; the footprint's correction applies again."""
    code, footprint = code.strip().upper(), footprint.strip()

    def edit(corrections: list[dict]) -> None:
        keep = [c for c in corrections if not (
            c.get("partOnly") and c["lcsc"] == code and c["footprint"] == footprint)]
        if len(keep) == len(corrections):
            raise ValueError(f"no entry for {code} on {footprint}")
        corrections[:] = keep

    return _edit_table(house, path, directory, edit)


# ---------------------------------------------------------------------------
# CPL assembly
# ---------------------------------------------------------------------------

def _shifted(value: float, delta: float) -> float:
    """``value`` moved by ``delta`` mm; untouched when there is no move."""
    if not delta:
        return value
    moved = round(value + delta, 6)
    return int(moved) if float(moved).is_integer() else moved


def _turned(offset: dict, angle: float) -> tuple[float, float]:
    """A footprint-frame offset as board x, y at ``angle`` degrees CCW."""
    a = math.radians(angle)
    # + 0.0 turns -0.0 into 0.0
    return (round(offset["x"] * math.cos(a) - offset["y"] * math.sin(a), 6) + 0.0,
            round(offset["x"] * math.sin(a) + offset["y"] * math.cos(a), 6) + 0.0)


def build_cpl_rows(
    parts: list[DesignPart], placements: list[Placement], corrections: list[dict] | None = None
) -> tuple[list[dict], list[dict]]:
    """One CPL row per populated placement (DNP parts skipped), corrections applied.

    Returns ``(rows, applied)`` where ``applied`` records each correction that
    fired (designator, raw angle, corrected rotation, matched key) so callers
    can surface what changed. An entry with a position offset adds ``shift``
    (board x, y in mm), or ``shiftRefused`` for a bottom-side part, which keeps
    its position.
    """
    corrections = corrections or []
    part_by_desig = {p.designator: p for p in parts}
    rows: list[dict] = []
    applied: list[dict] = []
    for pl in placements:
        part = part_by_desig.get(pl.designator)
        if not pl.populate or (part is not None and is_dnp(part)):
            continue
        rotation, x, y = pl.angle, pl.x, pl.y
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
            offset = c.get("positionOffsetMm")
            if offset and (offset["x"] or offset["y"]):
                if pl.mirror:
                    applied[-1]["shiftRefused"] = True
                else:
                    dx, dy = _turned(offset, pl.angle)
                    x, y = _shifted(pl.x, dx), _shifted(pl.y, dy)
                    applied[-1]["shift"] = (dx, dy)
                    applied[-1]["moved"] = ((pl.x, pl.y), (x, y))
        rows.append(
            {
                "Designator": pl.designator,
                "Mid X": f"{x}mm",
                "Mid Y": f"{y}mm",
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
    for a in applied:
        if a.get("shift"):
            (x0, y0), (x1, y1) = a["moved"]
            dx, dy = a["shift"]
            note(f"position corrected: {a['designator']} {x0},{y0} → {x1},{y1} mm "
                 f"(moved x {dx:+g}, y {dy:+g}; matched {a['matched']})")
        elif a.get("shiftRefused"):
            note(f"position NOT corrected: {a['designator']} is on the bottom side, where "
                 f"the correction's direction has not been checked; it ships at the board's "
                 f"own position — check it in {table.label}'s preview (matched {a['matched']})")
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
