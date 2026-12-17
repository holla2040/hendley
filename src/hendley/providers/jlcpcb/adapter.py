"""The JLCPCB Provider Adapter — one gate, one exporter for JLC order files.

Unifies the two emit paths that grew separately: the resolution-driven BOM
(``hendley bom``, columns ``…, LCSC Part #``) and the live-design order files
(``hendley pcba``: ``bom.csv`` with ``JLCPCB Part #`` + ``cpl.csv`` with
rotation corrections). The adapter formats and gates; it never selects parts
(architecture invariant 5).

- :meth:`JLCPCBAdapter.validate` — the blocking-check gate over a resolution
  document (error-severity checks + synthesized ``unresolved``).
- :meth:`JLCPCBAdapter.export` — writes ``bom.csv`` (and ``cpl.csv`` when the
  document carries ``placements``) in the exact pcba byte format, applying
  JLCPCB's own rotation table (``data/cpl-rotations/jlcpcb.json``).

The resolution document's optional top-level ``placements`` list carries the
board side of a live extraction::

    {"designator": "R1", "x": 1.0, "y": 2.0, "angle": 90,
     "mirror": false, "populate": true, "footprint": "R-0603"}
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from ...domain.model import Check
from ...pinout import require_confirmed
from ..cpl import RotationTable, export_cpl, load_rotation_table, write_csv
from .bom_csv import BomLine, blocking_checks
from .order_files import BOM_FIELDS, natural_key


def _bom_lines(resolution: dict) -> list[BomLine]:
    return [BomLine.from_dict(x) for x in resolution.get("lines") or []]


class JLCPCBAdapter:
    """Formats approved resolutions into JLCPCB upload files."""

    provider = "jlcpcb"

    def validate(self, resolution: dict) -> list[Check]:
        """Every reason this order must not be uploaded (empty = clean)."""
        return [Check(check=c["check"], severity=c["severity"],
                      message=c.get("message", ""))
                for _, c in blocking_checks(_bom_lines(resolution))]

    def export(self, resolution: dict, outdir: Path, *,
               rotations: str | Path | RotationTable | None = None,
               on_note: Callable[[str], None] | None = None) -> list[Path]:
        """Write bom.csv (+ cpl.csv when placements are present); returns paths.

        Emits in the pcba byte format (``JLCPCB Part #`` header, CRLF rows).
        ``rotations`` is a table file or a loaded table (default: JLCPCB's own).
        ``on_note`` receives human-readable notes (rotation corrections
        applied, and whose table was used) as they happen.
        """
        require_confirmed(resolution)  # before the folder or a byte is written
        outdir = Path(outdir).expanduser()
        outdir.mkdir(parents=True, exist_ok=True)
        note = on_note or (lambda _msg: None)

        bom_rows = self._bom_rows(resolution)
        paths = [outdir / "bom.csv"]
        write_csv(bom_rows, BOM_FIELDS, paths[0])

        if resolution.get("placements"):
            table = (rotations if isinstance(rotations, RotationTable)
                     else load_rotation_table(self.provider, rotations))
            paths.append(outdir / "cpl.csv")
            export_cpl(resolution, paths[1], table, note)
        return paths

    def _bom_rows(self, resolution: dict) -> list[dict]:
        """Group populated lines into JLC BOM rows (comment, footprint, ref)."""
        groups: dict[tuple[str, str, str], list[str]] = {}
        for line in _bom_lines(resolution):
            if line.dnp:
                continue
            key = (line.comment or "", line.footprint or "", line.ref or "")
            groups.setdefault(key, []).extend(line.designators)
        rows = [
            {
                "Comment": comment,
                "Designator": ",".join(sorted(desigs, key=natural_key)),
                "Footprint": footprint,
                "JLCPCB Part #": ref,
            }
            for (comment, footprint, ref), desigs in groups.items()
        ]
        rows.sort(key=lambda r: natural_key(r["Designator"].split(",")[0]))
        return rows
