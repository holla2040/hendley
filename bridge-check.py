#!/usr/bin/env python3
"""Check that Hendley can communicate with Fusion's Electronics bridge."""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path


# Allow this script to run from a source checkout without installing Hendley.
ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))

from hendley.ingestion.fusion.bridge import (  # noqa: E402
    DEFAULT_PORT,
    BridgeError,
    FusionBridge,
)
from hendley.ingestion.fusion.live_design import read_part_attributes  # noqa: E402
from hendley.ingestion.fusion.object_model import (  # noqa: E402
    active_context,
    check_rows_match_active_design,
)


def check_attributes(bridge: FusionBridge, parts: list[dict]) -> None:
    """Attributes are where the LCSC codes live. Fusion 2707.1.23 removed the
    entity they were read from, and every other check here still passed."""
    attrs = read_part_attributes(bridge, parts)  # raises when Fusion refuses both reads
    coded = sum(1 for a in attrs.values() if a.get("LCSC"))
    print(f"PASS  part attributes readable ({len(attrs)} of {len(parts)} parts carry "
          f"attributes, {coded} with an LCSC code)")


def check_design(bridge: FusionBridge) -> None:
    """Say which design Fusion has active, and refuse another design's rows."""
    ctx = active_context(bridge)
    if not ctx:
        print("WARN  script channel did not answer; cannot confirm which design was read")
        return
    print(f"INFO  Fusion {ctx.get('fusionVersion')}, active document "
          f"'{ctx.get('activeDocument')}' ({ctx.get('activeKind')})")
    schematics = bridge.read_all("electronics.Schematic")
    check_rows_match_active_design(
        bridge, "schematic", schematics[0].get("name") if schematics else None)
    print("PASS  rows come from the active design")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--host",
        help="Fusion host (default: HENDLEY_FUSION_HOST, else 127.0.0.1, "
        "else the WSL gateway under WSL)",
    )
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--timeout", type=int, default=10)
    parser.add_argument(
        "--settle",
        type=float,
        default=1.0,
        help="seconds to wait after changing Fusion context (default: 1.0)",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        bridge = FusionBridge(host=args.host, port=args.port, timeout=args.timeout)
    except BridgeError as exc:  # nothing reachable
        print(f"FAIL  {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    started_on_board = False

    try:
        print(f"Checking {bridge.url} ...")

        # These reads also perform and validate the initialize handshake.
        parts = bridge.read_all("electronics.Part")
        elements = bridge.read_all("electronics.Element")
        started_on_board = bool(elements) and not parts

        print("PASS  MCP session established")
        print(f"INFO  active context: {'board' if started_on_board else 'schematic'}")

        if started_on_board:
            print(f"PASS  board read returned {len(elements)} elements")

            command = bridge.run_eagle("EDIT .S1;")
            if not command.get("success"):
                raise RuntimeError(f"EDIT .S1 command failed: {command!r}")
            time.sleep(args.settle)

            sheets = bridge.read_all("electronics.Sheet")
            parts = bridge.read_all("electronics.Part")
            if not sheets or not parts:
                raise RuntimeError(
                    f"schematic read was empty ({len(sheets)} sheets, {len(parts)} parts)"
                )
            print(f"PASS  schematic read returned {len(sheets)} sheets and {len(parts)} parts")
            check_design(bridge)
            check_attributes(bridge, parts)
        else:
            sheets = bridge.read_all("electronics.Sheet")
            if not sheets or not parts:
                raise RuntimeError(
                    f"schematic read was empty ({len(sheets)} sheets, {len(parts)} parts)"
                )
            print(f"PASS  schematic read returned {len(sheets)} sheets and {len(parts)} parts")
            check_design(bridge)
            check_attributes(bridge, parts)

            command = bridge.run_eagle("BOARD;")
            if not command.get("success"):
                detail = command.get("error") or command.get("message") or command
                raise RuntimeError(f"BOARD command failed: {detail}")
            time.sleep(args.settle)
            elements = bridge.read_all("electronics.Element")
            if not elements:
                raise RuntimeError("board read was empty after BOARD command")
            print(f"PASS  board read returned {len(elements)} elements")

        print("PASS  Fusion bridge is running correctly")
        return 0
    except Exception as exc:
        print(f"FAIL  {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    finally:
        if started_on_board:
            try:
                restored = bridge.run_eagle("BOARD;")
                time.sleep(args.settle)
                if not restored.get("success"):
                    print("WARN  could not restore the board view", file=sys.stderr)
                else:
                    print("INFO  restored board view")
            except Exception as exc:
                print(f"WARN  could not restore the board view: {exc}", file=sys.stderr)
        else:
            try:
                restored = bridge.run_eagle("EDIT .S1;")
                time.sleep(args.settle)
                if not restored.get("success"):
                    print("WARN  could not restore schematic sheet 1", file=sys.stderr)
                else:
                    print("INFO  restored schematic sheet 1")
            except Exception as exc:
                print(f"WARN  could not restore schematic sheet 1: {exc}", file=sys.stderr)


if __name__ == "__main__":
    raise SystemExit(main())
