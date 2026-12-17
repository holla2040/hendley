"""Live Fusion design extraction — schematic parts and board placements.

The read side of the ``hendley pcba`` flow: pull the open design over the HTTP
bridge (parts + part-scoped attributes), request schematic sheet 1 when needed
(``EDIT .S1;``), read it, switch to the board (``EDIT .brd;``), and read the
placements. Every switch is probed first: a no-op EDIT latches Fusion's script
channel (see "Editor switching" below). The current MCP proxy may wedge on a later return from board, so
callers should read schematic data first. All state stays in memory; turning the
extraction into JLCPCB order files is the provider adapter's job
(:mod:`hendley.providers.jlcpcb.order_files`).

Extraction rules (verified live, documented in ``docs/fusion-notes.md``):

- Part attributes come from ``electronics.PartAttribute`` (one unscoped
  read). Fusion 2707.1.23 removed ``electronics.Attribute``; on builds that
  still have it, its reads MUST be scoped by ``part_object_id`` — unscoped
  reads return empty, not an error. See :func:`read_part_attributes`.
- GND/supply pseudo-parts (their library device carries **no footprint** —
  ``electronics.Device.package_object_id`` = 0) and the title-block / logo
  part (``U$…`` with no LCSC/MPN) are excluded. Only the 2D footprint
  matters; 3D models are irrelevant to this tool (a real part whose device
  has no 3D model, e.g. a fresh library variant, must never be filtered).
- Parts marked do-not-populate — the schematic ``DNP`` attribute set to
  anything but ``0`` (test points, mount holes, programming pads), a part
  VALUE of literally ``DNP``, or the board element's ``populate`` flag off —
  are carried but flagged via :func:`is_dnp` / ``Placement.populate``.
- The JLC code is the ``LCSC`` attribute; the MPN is ``MPN`` and **only** ``MPN``.
  The legacy ``MP``/``MF`` attributes are stale SnapEDA imports and are NEVER an
  identity (they said ``MB6S`` — 600 V — on a part whose VALUE said ``MB10S`` —
  1000 V).
- The library FOOTPRINT and its geometry come from ``electronics.Device`` →
  ``electronics.Package`` (``name`` + ``headline``), read schematic-side with no
  board switch. The headline is what distinguishes a 150-mil ``SO16`` from a
  300-mil one; the name alone cannot.
- Board entities read empty until the board is the engine's current drawing;
  ``EDIT .brd;`` switches to it (the switch ThomsonLint verified).
  ``EDIT .S1;`` can request schematic sheet 1, but some MCP sessions wedge on a
  board return.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass

from .bridge import BridgeError, FusionBridge
from .object_model import (
    check_rows_match_active_design,
    read_details,
    read_snapshot,
    snapshot_elements,
    snapshot_rows,
)
from .parts_json import DesignPart


@dataclass
class Placement:
    """One placed package on the board (an ``electronics.Element`` row)."""

    designator: str
    x: float  # mm, relative to the board origin (may be negative)
    y: float
    angle: float  # degrees, Fusion's raw value
    mirror: bool = False  # True = bottom side
    populate: bool = True
    footprint: str | None = None  # library package name, e.g. "DO-214AC(SMA)"


def natural_key(designator: str):
    """Sort R2 before R13 (letters, then numeric suffix)."""
    m = re.match(r"([^\d]*)(\d*)", designator)
    return (m.group(1), int(m.group(2)) if m.group(2) else -1)


# ---------------------------------------------------------------------------
# Schematic side
# ---------------------------------------------------------------------------

def is_pseudo_part(part_row: dict, attrs: dict[str, str], has_footprint: bool) -> bool:
    """True for rows that are not real components (GND/supply symbols, title block).

    ``has_footprint`` is whether the part's library device carries a 2D
    footprint (``electronics.Device.package_object_id`` != 0) — the one
    honest discriminator: supply symbols have none, every orderable part
    has one.
    """
    if not has_footprint:
        return True  # GND / supply pseudo-parts carry no footprint
    has_part_id = attrs.get("LCSC") or attrs.get("MPN") or attrs.get("MP")
    return part_row["name"].startswith("U$") and not has_part_id  # title block / logo


def is_dnp(part: DesignPart) -> bool:
    """True when the schematic marks the part do-not-populate.

    Two spellings count: the ``DNP`` attribute set to anything other than
    empty or ``0`` (matching the loose way libraries fill it in — ``1``,
    ``true``, ``yes``), or the part's VALUE being literally ``DNP`` (a common
    schematic shorthand, e.g. a resistor whose value reads ``DNP``).
    """
    if (part.attributes or {}).get("DNP", "").strip() not in ("", "0"):
        return True
    return (part.value or "").strip().upper() == "DNP"


def part_from_row(part_row: dict, attrs: dict[str, str],
                  footprint: dict | None = None,
                  library_identity: dict | None = None,
                  schematic_context: dict | None = None,
                  library_device: dict | None = None) -> DesignPart:
    """Map a Part row + its attributes onto the :class:`DesignPart` contract.

    The MPN is the ``MPN`` attribute and **only** that. The legacy ``MP`` is NOT
    an identity and is never read here (Craig, 2026-07-13 — it is being retired):
    on a real board it said ``MB6S`` where the schematic VALUE said ``MB10S``, and
    those are a 600 V part and a 1000 V part. A stale SnapEDA import must not get
    to decide what gets soldered down.
    """
    footprint = footprint or {}
    return DesignPart(
        designator=part_row["name"],
        manufacturer_part=attrs.get("MPN"),
        jlc_code=attrs.get("LCSC"),
        value=part_row.get("value"),
        package=attrs.get("PACKAGE"),
        footprint=footprint.get("name"),
        footprint_headline=footprint.get("headline"),
        footprint_geometry=footprint.get("geometry"),
        schematic_context=schematic_context,
        library_identity=library_identity,
        library_device=library_device,
        quantity=1,
        attributes=dict(attrs),
    )


# ---------------------------------------------------------------------------
# Editor switching
# ---------------------------------------------------------------------------
#
# A no-op EDIT (opening the editor or sheet that is already open) arms Fusion's
# dialog latch: every later script is refused with "Cannot perform 'script'
# while a command dialog is open", no dialog is visible, and only Esc in the
# Fusion window clears it. A real switch does not latch. (Isolated by A/B test
# in holla2040/ThomsonLint, 2026-08-28; it latched a 2026-10-19 Refresh here.)
# So probe the active editor with a read — reads are never latched — and
# switch only when the probe says the target is not already current.

LATCHED = ("Fusion's script channel is latched (an invisible dialog — a known "
           "Fusion bug). Press Esc once in the Fusion window, then retry.")


def _readable(bridge: FusionBridge, entity_type: str) -> bool:
    probe = bridge.read(entity_type, {"pagination": {"limit": 1, "offset": 0}})
    return bool(probe.get("items"))


def _switch(bridge: FusionBridge, command: str, entity_type: str) -> None:
    result = bridge.run_eagle(command) or {}
    if result.get("success") is False:
        detail = result.get("error") or result.get("message") or result
        hint = f" {LATCHED}" if "command dialog is open" in str(detail) else ""
        raise BridgeError(f"Fusion refused {command} {detail}{hint}")
    for _ in range(20):  # Fusion changes Electronics context asynchronously.
        if _readable(bridge, entity_type):
            return
        time.sleep(0.5)
    raise BridgeError(f"{command} was accepted but {entity_type} never became "
                      "readable")


def ensure_schematic(bridge: FusionBridge) -> None:
    """Make the schematic the current editor, firing ``EDIT .S1;`` only if it
    is not. Sheet 1 necessarily exists in a paired schematic; never probe
    higher numbers because EDIT creates a missing sheet."""
    if not _readable(bridge, "electronics.Sheet"):
        _switch(bridge, "EDIT .S1;", "electronics.Sheet")


def ensure_board(bridge: FusionBridge) -> None:
    """Make the board the current editor, firing ``EDIT .brd;`` only if it is
    not (``electronics.Board`` reads empty from the schematic editor)."""
    if not _readable(bridge, "electronics.Board"):
        _switch(bridge, "EDIT .brd;", "electronics.Board")


def read_part_attributes(bridge: FusionBridge, part_rows: list[dict]) -> dict:
    """Every part's attributes, as ``{part object_id: {name: value}}``.

    Fusion 2707.1.23 removed ``electronics.Attribute`` from the read tool; its
    replacement ``electronics.PartAttribute`` reads unscoped, so one call
    covers the design (132 rows in 32 ms on a 52-part board, and equal to
    ``Part.attributes`` on all of them). Builds without ``PartAttribute`` keep
    the old read: ``electronics.Attribute``, one call per part, because that
    one returns nothing unless scoped by ``part_object_id``.

    Both refused is an error, never an empty answer: a design read without
    its attributes has no LCSC code, no MPN and no DNP flag, and looks exactly
    like a design that never had them.
    """
    try:
        rows = bridge.read_all("electronics.PartAttribute")
        refused = None
    except Exception as exc:  # noqa: BLE001 — an older build; try the old entity
        rows, refused = [], exc
    out: dict = {}
    for a in rows:
        out.setdefault(a.get("part_object_id"), {})[a["name"]] = a["value"]
    if out:
        return out
    try:
        for row in part_rows:
            attr_rows = bridge.read_all(
                "electronics.Attribute",
                {"filters": [{"property": "part_object_id", "op": "eq",
                              "value": row["object_id"]}]},
            )
            if attr_rows:
                out[row["object_id"]] = {a["name"]: a["value"] for a in attr_rows}
    except Exception as exc:
        if refused is not None:
            raise BridgeError(
                "part attributes are not readable on this Fusion build: "
                f"electronics.PartAttribute failed ({refused}) and "
                f"electronics.Attribute failed ({exc})") from exc
        return {}  # PartAttribute answered: the design simply has no attributes
    return out


def extract_schematic(bridge: FusionBridge) -> tuple[str, list[DesignPart]]:
    """Read the open design's name and real parts (schematic must be current first)."""
    part_rows = bridge.read_all("electronics.Part")
    if not part_rows:
        # Verified live 2026-07-15: EDIT .S1 works across editor contexts and
        # makes schematic entities readable while the layout is frontmost.
        ensure_schematic(bridge)
        part_rows = bridge.read_all("electronics.Part")
    if not part_rows:
        raise BridgeError(
            "no schematic parts readable — the schematic is empty, or a modal "
            "dialog is open in Fusion"
        )
    # The name only after the schematic is current: from the board,
    # electronics.Schematic reads empty and the fallback is the BOARD document's
    # name ("comet brd", measured 2026-10-19).
    design = "unknown"
    schematics = bridge.read_all("electronics.Schematic")
    if schematics:
        # name is a temp path ending in "<design> sch.sch"
        design = design_name_from_path(schematics[0].get("name"))
    if design == "unknown":
        # electronics.Schematic can be empty even while Part rows are readable.
        # A shared "unknown" draft namespace would leak one design's typed
        # searches into another, so ask Fusion for the active document name.
        read_name = getattr(bridge, "active_document_name", None)
        if read_name:
            design = str(read_name() or "").strip() or "unknown"
    check_rows_match_active_design(
        bridge, "schematic", schematics[0].get("name") if schematics else None)
    try:
        device_set_rows = bridge.read_all("electronics.DeviceSet")
    except Exception:
        # Older bridge schemas (and minimal offline fixtures) may not expose
        # DeviceSet. Identity then stays suggestion-only instead of breaking BOM
        # intake, which must remain useful without this enrichment.
        device_set_rows = []
    parts = parts_from_rows(
        part_rows, read_part_attributes(bridge, part_rows),
        bridge.read_all("electronics.Device"), device_set_rows,
        bridge.read_all("electronics.Package"))
    return design, parts


def design_name_from_path(path: str | None) -> str:
    """``…/<design> sch.sch`` (Fusion's temp file for the drawing) → ``<design>``."""
    stem = (path or "").replace("\\", "/").rsplit("/", 1)[-1]
    return stem.removesuffix(".sch").removesuffix(" sch").strip() or "unknown"


def parts_from_rows(part_rows: list[dict], part_attrs: dict, devices: list[dict],
                    device_set_rows: list[dict], package_rows: list[dict],
                    contexts: dict | None = None) -> list[DesignPart]:
    """The design's real parts from its tables. One rule for both readers: the
    row reader's ``electronics.*`` tables, and the same tables rebuilt from the
    object-model snapshot (:func:`object_model.snapshot_rows`)."""
    # The library FOOTPRINT, read schematic-side — no board switch needed. The
    # device already names its package; joining electronics.Package gives us the
    # footprint's NAME and, crucially, its HEADLINE, which is where the geometry
    # lives ("Small Outline package 150 mil"). This used to be thrown away — the
    # package id was coerced to bool() and discarded — leaving "SO16" as the only
    # evidence of a land, which is not enough to tell a 3.9mm body from a 7.5mm one.
    packages = {p["object_id"]: {**p, "name": p.get("name"),
                                 "headline": (p.get("headline") or "").strip() or None}
                for p in package_rows}
    # Whether the part is REAL stays keyed on the package id, exactly as before —
    # never on the joined row. The geometry is an enrichment, and an enrichment
    # that fails must not delete the BOM: if electronics.Package reads empty, we
    # lose the headline and still ship every part.
    device_footprint = {d["object_id"]: bool(d.get("package_object_id")) for d in devices}
    device_package = {d["object_id"]: packages.get(d.get("package_object_id"))
                      for d in devices}
    device_sets = {d["object_id"]: d for d in device_set_rows}
    def stable_identity(device: dict, package: dict | None,
                        device_set: dict | None) -> dict | None:
        """Keep Fusion library identity while deliberately dropping object ids."""
        device_set = device_set or {}
        library_urn = (device_set.get("library_urn") or device.get("library_urn")
                       or (package or {}).get("library_urn"))
        set_urn = (device_set.get("urn") or device.get("device_set_urn")
                   or device.get("deviceSetUrn") or device.get("deviceset_urn"))
        # Current Fusion returns an empty DeviceSet.urn but does expose a stable
        # library file URN plus the library-authored DeviceSet name. Their pair
        # is stable across designs; neither Fusion object id participates.
        if not set_urn and library_urn and device_set.get("name"):
            set_urn = f"{library_urn}#deviceset:{device_set['name']}"
        out = {
            "deviceSetUrn": set_urn,
            "libraryVersion": device_set.get("library_version",
                                               device.get("library_version")),
            "deviceVariant": device.get("name"),
            "packageVariant": (package or {}).get("name"),
            "libraryName": (device_set.get("library") or device.get("library")),
            "locallyModified": bool(device_set.get("locally_modified")
                                    or device_set.get("library_locally_modified")
                                    or device.get("is_local")
                                    or (package or {}).get("locally_modified")
                                    or (package or {}).get("library_locally_modified")),
        }
        out = {k: v for k, v in out.items() if v not in (None, "")}
        if package:
            out.setdefault("packageVariant", package.get("name"))
        # A URN is the minimum stable global identity. Names alone are local.
        return out if out.get("deviceSetUrn") else None
    def device_names(device: dict, device_set: dict | None) -> dict | None:
        if not (device_set or {}).get("name"):
            return None
        return {"device": device_set["name"], "version": device.get("name") or "",
                "library": device_set.get("library") or device.get("library"),
                "libraryVersion": device_set.get("library_version",
                                                 device.get("library_version"))}
    device_rows = {d["object_id"]: d for d in devices}
    parts: list[DesignPart] = []
    for row in part_rows:
        attrs = part_attrs.get(row["object_id"], {})
        has_footprint = device_footprint.get(row.get("device_object_id"), False)
        if not is_pseudo_part(row, attrs, has_footprint):
            device = device_rows.get(row.get("device_object_id"), {})
            package = device_package.get(row.get("device_object_id"))
            device_set = device_sets.get(row.get("deviceset_object_id")
                                         or device.get("device_set_object_id"))
            parts.append(part_from_row(row, attrs, package,
                                       stable_identity(device, package, device_set),
                                       (contexts or {}).get(row["object_id"]),
                                       device_names(device, device_set)))
    parts.sort(key=lambda p: natural_key(p.designator))
    return parts


# ---------------------------------------------------------------------------
# Board side
# ---------------------------------------------------------------------------

def extract_board(bridge: FusionBridge) -> list[Placement]:
    """Read all board placements, switching the engine to the board if needed.

    Read the schematic first for a coherent snapshot. Do not depend on a later
    board-to-schematic return in the same MCP session.
    """
    if not _readable(bridge, "electronics.Element"):
        ensure_board(bridge)
    elements = bridge.read_all("electronics.Element")
    if not elements:
        raise BridgeError(
            "no board placements readable even after switching to the board — "
            "is a board part of this design, and is Fusion free of modal dialogs?"
        )
    if hasattr(bridge, "execute_script"):  # the guard needs the script channel
        boards = bridge.read_all("electronics.Board")
        check_rows_match_active_design(
            bridge, "board", boards[0].get("name") if boards else None)
    packages = {p["object_id"]: p.get("name") for p in bridge.read_all("electronics.Package")}
    return placements_from_rows(
        [{**e, "package": packages.get(e.get("package_object_id"))} for e in elements])


def placements_from_rows(elements: list[dict]) -> list[Placement]:
    """Element rows (millimetres, ``package`` = the footprint name) → placements."""
    placements = [
        Placement(
            designator=e["name"],
            x=e["x"],
            y=e["y"],
            angle=e["angle"],
            mirror=bool(e.get("mirror", 0)),
            populate=bool(e.get("populate", 1)),
            footprint=e.get("package"),
        )
        for e in elements
    ]
    placements.sort(key=lambda p: natural_key(p.designator))
    return placements


# ---------------------------------------------------------------------------
# The single-script reader (off by default)
# ---------------------------------------------------------------------------
#
# HENDLEY_FUSION_READER=script (or `hendley pcba --reader script`) reads the
# whole design with one read-only script instead of some dozen HTTP reads, and
# reads the board without leaving the schematic. The row reader stays the
# default: making fusion_mcp_execute the main read channel is Craig's decision
# (API-2707.1.23-PLAN.md, section 6 item 7).

READERS = ("rows", "script")


def reader_choice(explicit: str | None = None) -> str:
    """``rows`` (default) or ``script``: explicit argument, else the
    ``HENDLEY_FUSION_READER`` environment variable."""
    import os

    choice = (explicit or os.environ.get("HENDLEY_FUSION_READER") or "rows").strip().lower()
    if choice not in READERS:
        raise BridgeError(f"unknown Fusion reader {choice!r}; use one of {', '.join(READERS)}")
    return choice


def extract_design_script(bridge: FusionBridge, details: bool = False
                          ) -> tuple[str, list[DesignPart], list[Placement] | None]:
    """Design name, parts and placements from one read-only script.

    Placements are ``None`` when the board is not readable from here (its tab
    is closed); the caller then reads the board the old way.

    ``details=True`` also reads the measured land (``footprint_geometry``) and
    the symbol and pin nets (``schematic_context``), in many small scripts. Only
    the app's readings use them. Leave it off for order files: pin reads are
    what hung Fusion on 2026-12-16 (:mod:`object_model`).
    """
    snap = read_snapshot(bridge)
    if details:
        read_details(bridge, snap)
    rows = snapshot_rows(snap)
    if not rows["parts"]:
        raise BridgeError("no schematic parts readable — the schematic is empty")
    design = design_name_from_path(snap["context"].get("schematicPath"))
    parts = parts_from_rows(rows["parts"], rows["attributes"], rows["devices"],
                            rows["deviceSets"], rows["packages"], rows["context"])
    elements = snapshot_elements(snap)
    return design, parts, (placements_from_rows(elements) if elements else None)


def extract_design(bridge: FusionBridge, reader: str | None = None
                   ) -> tuple[str, list[DesignPart], list[Placement]]:
    """The whole design by the chosen reader (see :func:`reader_choice`).

    With the row reader this leaves Fusion on the board, as before. With the
    script reader the active tab does not change unless the board tab was
    closed and had to be opened.
    """
    if reader_choice(reader) == "script":
        design, parts, placements = extract_design_script(bridge)
        if placements is None:
            placements = extract_board(bridge)
        return design, parts, placements
    design, parts = extract_schematic(bridge)
    return design, parts, extract_board(bridge)
