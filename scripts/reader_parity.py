#!/usr/bin/env python3
"""Compare Hendley's two Fusion readers on the design that is open right now.

The row reader (``fusion_mcp_electronics_read``, the default) and the
single-script reader (``--reader script``, the object model) must describe the
same design: same parts, same attributes, same library identity, same
placements in millimetres, and byte-identical ``bom.csv`` / ``cpl.csv``. This
is the live half of the gate; ``tests/test_pcba_golden.py`` is the offline half.

Read-only. Start with the SCHEMATIC tab active. The row reader switches Fusion
to the board; this script switches back to the schematic when it is done.

    python scripts/reader_parity.py            # exit 0 = identical
"""

from __future__ import annotations

import argparse
import sys
import tempfile
import time
from dataclasses import asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from hendley.ingestion.fusion.bridge import FusionBridge
from hendley.ingestion.fusion.live_design import (
    ensure_schematic,
    extract_board,
    extract_design_script,
    extract_schematic,
)
from hendley.providers.cpl import (
    CPL_FIELDS,
    build_cpl_rows,
    load_rotation_table,
    write_csv,
)
from hendley.providers.jlcpcb.order_files import BOM_FIELDS, build_bom_rows

SCRIPT_ONLY = ("footprint_geometry", "schematic_context")  # the row reader has neither


def _csv_bytes(parts, placements, folder: Path) -> tuple[bytes, bytes]:
    bom, cpl = folder / "bom.csv", folder / "cpl.csv"
    write_csv(build_bom_rows(parts, placements), BOM_FIELDS, bom)
    corrections = load_rotation_table("jlcpcb").corrections
    write_csv(build_cpl_rows(parts, placements, corrections)[0], CPL_FIELDS, cpl)
    return bom.read_bytes(), cpl.read_bytes()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--host")
    args = parser.parse_args()
    bridge = FusionBridge(host=args.host)
    problems: list[str] = []

    t = time.time()
    s_design, s_parts, s_place = extract_design_script(bridge, details=True)
    t_script = time.time() - t
    t = time.time()
    r_design, r_parts = extract_schematic(bridge)
    r_place = extract_board(bridge)
    t_rows = time.time() - t
    try:
        ensure_schematic(bridge)  # put Fusion back on the schematic
    except Exception as exc:  # noqa: BLE001
        print(f"WARN  could not return to the schematic: {exc}")

    print(f"script reader: {len(s_parts)} parts, {len(s_place or [])} placements, "
          f"{t_script:.2f}s")
    print(f"row reader:    {len(r_parts)} parts, {len(r_place)} placements, {t_rows:.2f}s")
    if s_design != r_design:
        problems.append(f"design name: script {s_design!r} vs rows {r_design!r}")
    if s_place is None:
        problems.append("script reader could not read the board (board tab closed?)")
        s_place = []

    rows_by = {p.designator: p for p in r_parts}
    script_by = {p.designator: p for p in s_parts}
    for name in sorted(set(rows_by) ^ set(script_by)):
        problems.append(f"part {name}: only in the "
                        f"{'row' if name in rows_by else 'script'} reader")
    for name in sorted(set(rows_by) & set(script_by)):
        a, b = asdict(rows_by[name]), asdict(script_by[name])
        for key in a:
            if key not in SCRIPT_ONLY and a[key] != b[key]:
                problems.append(f"part {name}.{key}: rows {a[key]!r} vs script {b[key]!r}")
    rp = {p.designator: p for p in r_place}
    sp = {p.designator: p for p in s_place}
    for name in sorted(set(rp) ^ set(sp)):
        problems.append(f"placement {name}: only in the "
                        f"{'row' if name in rp else 'script'} reader")
    for name in sorted(set(rp) & set(sp)):
        a, b = asdict(rp[name]), asdict(sp[name])
        for key in a:
            if a[key] != b[key] or type(a[key]) is not type(b[key]):
                problems.append(f"placement {name}.{key}: rows {a[key]!r} vs script {b[key]!r}")

    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "rows").mkdir()
        (Path(tmp) / "script").mkdir()
        try:
            r_csv = _csv_bytes(r_parts, r_place, Path(tmp) / "rows")
            s_csv = _csv_bytes(s_parts, s_place, Path(tmp) / "script")
            for label, a, b in zip(("bom.csv", "cpl.csv"), r_csv, s_csv):
                if a != b:
                    problems.append(f"{label}: bytes differ ({len(a)} vs {len(b)})")
                else:
                    print(f"PASS  {label} byte-identical ({len(a)} bytes)")
        except Exception as exc:  # noqa: BLE001
            problems.append(f"CSV build failed: {type(exc).__name__}: {exc}")

    with_land = sum(1 for p in s_parts if p.footprint_geometry)
    with_ctx = sum(1 for p in s_parts if p.schematic_context)
    print(f"INFO  script reader adds: measured land on {with_land} parts, "
          f"symbol/net context on {with_ctx}")
    for problem in problems:
        print(f"FAIL  {problem}")
    if not problems:
        print("PASS  the two readers agree")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
