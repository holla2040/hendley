"""Manufacturing commands — fusion (parts-JSON ingest), stock, pcba."""

from __future__ import annotations

import sys

from .common import print_json


def cmd_fusion(client, args) -> int:
    """Ingest a Fusion parts-export JSON and (optionally) enrich against JLC."""
    from ..ingestion.fusion.parts_json import load_parts_json
    from ..reporting.stock import enrich_with_jlc

    parts = load_parts_json(args.parts_json)
    if args.no_enrich:
        print_json([
            {
                "designator": p.designator,
                "manufacturerPart": p.manufacturer_part,
                "jlcCode": p.jlc_code,
                "value": p.value,
                "package": p.package,
                "quantity": p.quantity,
            }
            for p in parts
        ])
        print(f"\n{len(parts)} part(s) parsed; "
              f"{sum(1 for p in parts if p.jlc_code)} carry a JLC code.", file=sys.stderr)
        return 0
    print_json(enrich_with_jlc(parts, client))
    return 0


def cmd_stock(client, args) -> int:
    """Inventory check: flag out-of-stock / problem parts before a board submission."""
    from ..ingestion.fusion.parts_json import load_parts_json
    from ..reporting.stock import STOCK_BLOCKERS, check_stock, format_stock_report

    parts = load_parts_json(args.parts_json)
    rows = check_stock(parts, client, min_stock=args.min_stock)
    if args.json:
        print_json(rows)
    else:
        print(format_stock_report(rows, min_stock=args.min_stock))
    # Nonzero exit when any part is out of stock or missing from the catalog, so
    # this can gate a submission step (e.g. `hendley stock bom.json && submit`).
    return 1 if any(r["status"] in STOCK_BLOCKERS for r in rows) else 0


def _ask_pinouts(resolution: dict, client=None) -> bool:
    """Stop until a PERSON has confirmed every flagged pinout (``hendley.pinout``).

    False means write nothing. The answer is typed at a terminal; with nobody at
    one (a pipe, a script, an assistant's shell) the answer is always no.
    """
    from ..pinout import confirm, describe, pending

    items = pending(resolution)
    if not items:
        return True
    if client is not None:
        from ..datasources.jlc.source import JLCDataSource

        try:  # what the number really is, beside what the design says
            facts = JLCDataSource(client).verify([x["code"] for x in items if x["code"]])
            for x in items:
                fact = facts.get(x["code"])
                x["jlcMpn"] = (fact.mpn if fact and fact.found
                               else f"{x['code']} is not in JLC's catalog")
        except Exception as exc:  # noqa: BLE001 - the stop stands without it
            print(f"JLC part names not available: {exc}", file=sys.stderr)
    person = sys.stdin.isatty() and sys.stderr.isatty()
    left = 0
    for x in items:
        print("\n" + describe(x), file=sys.stderr)
        if not x["code"]:
            print("  Choose a part number first, then check its pinout.", file=sys.stderr)
            left += 1
        elif person:
            print(f"  Compare these pins with the datasheet. If they match, type {x['code']} "
                  "and press Enter. Anything else stops: ",
                  file=sys.stderr, end="", flush=True)
            if sys.stdin.readline().strip().upper() == x["code"]:
                record = confirm(x, via="terminal")
                print(f"  recorded: {x['code']} on {x['device']}{x['version']}, "
                      f"{record['confirmed']}", file=sys.stderr)
            else:
                left += 1
        else:
            left += 1
    if not left:
        return True
    print(f"\nerror: no order files written: {left} pinout(s) not confirmed by a person.",
          file=sys.stderr)
    if not person:
        print("Nobody could be asked here. Run this command in your own terminal, or "
              "confirm in `hendley app`. An assistant or script must not answer for you.",
              file=sys.stderr)
    return False


def cmd_bom(client, args) -> int:
    """Render a resolution JSON into the provider's upload BOM CSV."""
    from pathlib import Path

    from ..providers.jlcpcb.bom_csv import (
        blocking_checks,
        format_resolution_report,
        load_resolution_json,
        render_bom_csv,
    )

    if getattr(args, "provider", "jlcpcb") == "pcbway":
        return _cmd_bom_pcbway(args)

    design, production_quantity, lines, raw_doc = load_resolution_json(args.resolution_json)
    if not _ask_pinouts(raw_doc):
        return 1
    csv_text = render_bom_csv(lines)
    if args.output:
        Path(args.output).write_text(csv_text, encoding="utf-8", newline="")
        rendered = sum(1 for x in lines if not x.dnp)
        print(f"wrote {rendered} BOM line(s) to {args.output}", file=sys.stderr)
    else:
        print(csv_text, end="")
    if args.report:
        print(format_resolution_report(design, lines, production_quantity),
              file=sys.stderr)
    blockers = blocking_checks(lines)
    if blockers:  # every blocker in one pass — no fix-one-class-rerun loop
        for line, check in blockers:
            print(f"error: {check['check']}: {check.get('message', '')}",
                  file=sys.stderr)
        print(f"error: {len(blockers)} blocker(s) — do not upload this BOM.",
              file=sys.stderr)
        return 1
    # Clean emit to a file → record the immutable fact of what was ordered.
    if args.output and not args.no_snapshot:
        from ..reporting.snapshot import write_release_snapshot

        snap = write_release_snapshot(raw_doc, args.output)
        print(f"release snapshot: {snap}", file=sys.stderr)
    return 0


def _cmd_bom_pcbway(args) -> int:
    """PCBWay render path: MPN-based BOM, same gate/snapshot semantics."""
    import json
    from pathlib import Path

    from ..providers.pcbway.adapter import PCBWayAdapter, render_pcbway_csv

    raw_doc = json.loads(Path(args.resolution_json).read_text(encoding="utf-8"))
    if not isinstance(raw_doc, dict):
        raw_doc = {"lines": raw_doc}
    if not _ask_pinouts(raw_doc):
        return 1
    csv_text = render_pcbway_csv(raw_doc)
    if args.output:
        Path(args.output).write_text(csv_text, encoding="utf-8", newline="")
        rendered = sum(1 for x in raw_doc.get("lines") or [] if not x.get("dnp"))
        print(f"wrote {rendered} BOM line(s) to {args.output}", file=sys.stderr)
    else:
        print(csv_text, end="")
    blockers = PCBWayAdapter().validate(raw_doc)
    if blockers:
        for check in blockers:
            print(f"error: {check.check}: {check.message}", file=sys.stderr)
        print(f"error: {len(blockers)} blocker(s) — do not upload this BOM.",
              file=sys.stderr)
        return 1
    if args.output and not args.no_snapshot:
        from ..reporting.snapshot import write_release_snapshot

        snap = write_release_snapshot(raw_doc, args.output)
        print(f"release snapshot: {snap}", file=sys.stderr)
    return 0


def _print_preflight(bridge) -> None:
    """Board readiness, read from Fusion and reported as warnings only. It
    never blocks and never fails the run: a bridge that cannot answer (a fake,
    an older build, a latched script channel) costs one line."""
    from ..ingestion.fusion.object_model import read_preflight

    if not hasattr(bridge, "execute_script"):
        return
    try:
        report = read_preflight(bridge)
    except Exception as exc:  # noqa: BLE001 — advisory; never break the order files
        print(f"preflight: not available ({exc})", file=sys.stderr)
        return
    if not report["warnings"]:
        print("preflight: board fully routed, no unapproved DRC errors, DRC is current",
              file=sys.stderr)
    for warning in report["warnings"]:
        print(f"preflight warning: {warning}", file=sys.stderr)


def cmd_pcba(client, args) -> int:
    """Generate one PCBA house's order files (BOM + CPL) from the live design.

    The pcba fast path: live extraction → Requirements BOM (normalizer) → an
    explicit-ref resolution document → the house's adapter (``--provider``,
    default jlcpcb), which applies only that house's rotation table. No knowledge-store
    resolution here — the design's own LCSC attributes are the picks.
    """
    from pathlib import Path

    from ..ingestion.fusion import bridge as bridge_mod
    from ..ingestion.fusion.live_design import (
        extract_board,
        extract_design_script,
        extract_schematic,
        is_dnp,
        reader_choice,
    )
    from ..pinout import library_device
    from ..providers.cpl import format_preview_check, load_rotation_table, preview_check
    from ..reporting.stock import STOCK_BLOCKERS, check_stock, format_stock_report
    from ..requirements import requirements_from_design

    provider = getattr(args, "provider", "jlcpcb")
    if provider == "pcbway":
        from ..providers.pcbway.adapter import PCBWayAdapter as Adapter
    else:
        from ..providers.jlcpcb.adapter import JLCPCBAdapter as Adapter

    bridge = bridge_mod.FusionBridge(host=args.fusion_host)
    placements = None
    if reader_choice(getattr(args, "reader", None)) == "script":
        design, parts, placements = extract_design_script(bridge)
        print(f"design '{design}': {len(parts)} part(s) read from the schematic "
              "(one read-only script)", file=sys.stderr)
        if placements is not None:
            print(f"{len(placements)} placement(s) read from the board "
                  "(Fusion's active tab was not changed)", file=sys.stderr)
    else:
        design, parts = extract_schematic(bridge)
        print(f"design '{design}': {len(parts)} part(s) read from the schematic",
              file=sys.stderr)
    if placements is None:
        placements = extract_board(bridge)
        print(f"{len(placements)} placement(s) read from the board "
              "(Fusion's engine is now on the board context)", file=sys.stderr)
    if not getattr(args, "no_preflight", False):
        _print_preflight(bridge)

    dnp = [p.designator for p in parts if is_dnp(p)]
    if dnp:
        print(f"DNP (excluded from BOM, CPL, and stock check): {', '.join(dnp)}",
              file=sys.stderr)

    placed = {p.designator for p in placements}
    unplaced = [p.designator for p in parts if p.designator not in placed]
    orphans = sorted(placed - {p.designator for p in parts})
    if unplaced:
        print(f"warning: in schematic but not on board: {', '.join(unplaced)}", file=sys.stderr)
    if orphans:
        print(f"warning: on board but not in schematic: {', '.join(orphans)}", file=sys.stderr)

    requirements = requirements_from_design(design, parts, 1, placements)
    unresolved_families = [
        ln for ln in requirements.lines
        if ln.family and not ln.dnp and not ln.provider_ref("jlcpcb")
    ]
    if unresolved_families:
        for line in unresolved_families:
            print(
                "error: " + ",".join(line.designators) +
                f" names family “{line.family}” on {line.footprint or 'an unknown land'}; "
                "no exact approved part has been selected",
                file=sys.stderr,
            )
        print(
            "error: family selection is an engineering decision — use `hendley app` "
            "to search and approve each part before generating order files.",
            file=sys.stderr,
        )
        return 1
    resolution = {
        "design": design,
        "productionQuantity": 1,
        "provider": provider,
        "lines": [
            {
                "designators": ln.designators,
                "comment": ln.comment,
                "footprint": ln.footprint,
                "ref": ln.provider_ref(provider),
                "lcsc": ln.provider_ref("jlcpcb"),
                "mpn": ln.mpn,
                "designMpn": ln.attributes.get("MPN"),
                "libraryDevice": ln.library_device or library_device(ln.library_identity),
                "manufacturer": ln.manufacturer,
                "dnp": ln.dnp,
                "quantityPer": ln.quantity_per,
                "source": "explicit" if ln.provider_ref(provider) else None,
            }
            for ln in requirements.lines
        ],
        "placements": [
            {"designator": p.designator, "x": p.x, "y": p.y, "angle": p.angle,
             "mirror": p.mirror, "populate": p.populate, "footprint": p.footprint}
            for p in placements
        ],
    }

    outdir = Path(args.outdir).expanduser()
    if not _ask_pinouts(resolution, None if args.no_verify else client):
        old = [p.name for p in (outdir / f for f in (
            "bom.csv", "cpl.csv", "pcbway_bom.csv", "pcbway_cpl.csv")) if p.exists()]
        if old:
            print(f"warning: {', '.join(old)} in {outdir} are from an EARLIER run; "
                  "do not upload them for this design.", file=sys.stderr)
        return 1
    paths = Adapter().export(
        resolution, outdir, rotations=args.rotations,
        on_note=lambda msg: print(msg, file=sys.stderr))
    counts = [max(0, sum(1 for _ in p.open(encoding="utf-8")) - 1) for p in paths]
    print(f"wrote {paths[0]} ({counts[0]} lines) and "
          f"{paths[1]} ({counts[1]} placements)", file=sys.stderr)

    try:
        if provider == "pcbway":
            # no JLC stock check: it says nothing about what PCBWay can source
            blockers = Adapter().validate(resolution)
            for check in blockers:
                print(f"error: {check.check}: {check.message}", file=sys.stderr)
            print("stock: not checked — PCBWay has no live stock source", file=sys.stderr)
            return 1 if blockers else 0
        if args.no_verify:
            return 0
        rows = check_stock([p for p in parts if not is_dnp(p)], client, min_stock=args.min_stock)
        print(format_stock_report(rows, min_stock=args.min_stock))
        # Same gate as `stock`: nonzero exit when a part would block the order.
        return 1 if any(r["status"] in STOCK_BLOCKERS for r in rows) else 0
    finally:  # last, whatever the stock check did: the files are already written
        sys.stdout.flush()
        table = load_rotation_table(provider, args.rotations)
        print(format_preview_check(preview_check(resolution, table)), file=sys.stderr)


def cmd_seen(client, args) -> int:
    """Record that a part was checked in the house's placement preview."""
    from ..providers.cpl import forget_seen, mark_seen

    if args.remove:
        table = forget_seen(args.provider, args.lcsc, args.footprint, path=args.rotations)
        print(f"forgotten: {args.lcsc} on {args.footprint} ({table.path})")
        return 0
    if args.correction is None:
        raise ValueError("CORRECTION is required (degrees added to the board angle, "
                         "counterclockwise; 0 = none needed)")
    record, table = mark_seen(
        args.provider, args.lcsc, args.footprint, args.correction,
        confirmed="worked-out" if args.worked_out else "as-shipped",
        seen=args.date, mpn=args.mpn, note=args.note, path=args.rotations)
    print(f"seen: {record['lcsc']} on {record['footprint']}, correction "
          f"{record['rotationOffsetDeg']}°, {record['seen']}, {record['confirmed']} "
          f"({table.path})")
    return 0
