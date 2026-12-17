"""PCBWay Provider Adapter — the MPN-based upload BOM, plus the placement file."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Callable

from ...domain.model import Check
from ...pinout import require_confirmed
from ..cpl import RotationTable, export_cpl, load_rotation_table

# PCBWay's assembly BOM template, per-board quantities.
CSV_COLUMNS = ("Item", "Designator", "Qty", "MPN", "Manufacturer",
               "Description", "Package")


class PCBWayAdapter:
    """Formats approved resolutions into a PCBWay-compatible BOM CSV."""

    provider = "pcbway"

    def validate(self, resolution: dict) -> list[Check]:
        """Blockers: error checks + populated lines with no MPN and no ref."""
        out: list[Check] = []
        for line in resolution.get("lines") or []:
            for c in line.get("checks") or []:
                if c.get("severity") == "error":
                    out.append(Check(check=c["check"], severity="error",
                                     message=c.get("message", "")))
            if not line.get("dnp") and not line.get("mpn") and not line.get("ref"):
                desigs = ",".join(line.get("designators") or [])
                out.append(Check(check="unresolved", severity="error",
                                 message=f"{desigs}: no MPN and no PCBWay ref"))
        return out

    def export(self, resolution: dict, outdir: Path, *,
               rotations: str | Path | RotationTable | None = None,
               on_note: Callable[[str], None] | None = None) -> list[Path]:
        """Write pcbway_bom.csv (+ pcbway_cpl.csv when placements are present).

        ``rotations`` is a table file or a loaded table (default: PCBWay's own,
        never another house's).
        """
        require_confirmed(resolution)  # before the folder or a byte is written
        outdir = Path(outdir).expanduser()
        outdir.mkdir(parents=True, exist_ok=True)
        path = outdir / "pcbway_bom.csv"
        path.write_text(render_pcbway_csv(resolution), encoding="utf-8", newline="")
        paths = [path]
        if resolution.get("placements"):
            table = (rotations if isinstance(rotations, RotationTable)
                     else load_rotation_table(self.provider, rotations))
            paths.append(outdir / "pcbway_cpl.csv")
            export_cpl(resolution, paths[1], table, on_note or (lambda _msg: None))
        return paths


def render_pcbway_csv(resolution: dict) -> str:
    """Render a resolution's populated lines as the PCBWay BOM template."""
    import io

    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(CSV_COLUMNS)
    item = 0
    for line in resolution.get("lines") or []:
        if line.get("dnp"):
            continue
        item += 1
        designators = line.get("designators") or []
        qty = len(designators) * int(line.get("quantityPer") or 1)
        writer.writerow((
            item,
            ",".join(designators),
            qty,
            line.get("mpn") or "",
            line.get("manufacturer") or "",
            line.get("comment") or "",
            line.get("footprint") or "",
        ))
    return buf.getvalue()
