"""The pinout stop: parts whose library device is wired differently per package.

One library device can serve parts whose pins are in different orders. ``VREG``
is one symbol for any three-pin regulator, so an AMS1117 and a 78M05 can both
fit a footprint that is wired for only one of them. Nothing in the BOM, the stock
check or the house's placement preview shows that mistake.

``data/pinout/flagged.json`` names such devices and each version's pins. When a
design uses one, NO order file is written until a person has compared the chosen
part number's datasheet with those pins. :func:`require_confirmed` is called by
every path that writes or prints an order file, before its first byte.

An answer is kept in ``data/pinout/confirmed.json``, for one part number on one
device version and the exact note the person was shown. A different part number,
version or note asks again. Only a person may answer: the terminal prompt and the
app's button are the only callers of :func:`confirm`. This has nothing to do with
the rotation table's ``seen`` record: right in the preview says nothing about pins.

A line that does not say which device it came from (an old or hand-written file)
is matched on its footprint name instead, and stops if a flagged version uses it.
"""

from __future__ import annotations

import json
import os
from datetime import date
from pathlib import Path

CHECK = "pinout-unverified"
_VERSION_KEYS = ("version", "footprint", "pins", "suits")


class PinoutNotConfirmed(ValueError):
    """Order files refused: a person has not checked these parts' pinouts."""

    def __init__(self, items: list[dict]):
        self.items = items
        super().__init__("no order files written: " + "; ".join(map(summary, items)))


def summary(item: dict) -> str:
    what = item["code"] or "no part number chosen yet"
    return (f"{','.join(item['designators'])} ({what} on {item['device']}"
            f"{item['version']}): a person must check the pinout first")


def pinout_dir() -> Path:
    """``HENDLEY_PINOUT_DIR``, else ``data/pinout`` beside the source, else above
    the working folder. Not finding it is an error: skipping would be a silent pass."""
    if os.environ.get("HENDLEY_PINOUT_DIR"):
        return Path(os.environ["HENDLEY_PINOUT_DIR"])
    for base in (Path(__file__).resolve().parents[2], Path.cwd(), *Path.cwd().parents):
        if (base / "data" / "pinout" / "flagged.json").is_file():
            return base / "data" / "pinout"
    raise ValueError("data/pinout/flagged.json not found, so pinouts cannot be checked "
                     "and no order files can be written: run from the Hendley repo, or "
                     "set HENDLEY_PINOUT_DIR")


def load_flagged() -> list[dict]:
    path = pinout_dir() / "flagged.json"
    try:
        devices = json.loads(path.read_text(encoding="utf-8"))["devices"]
        for d in devices:
            if not (d["device"] and d["reason"]):
                raise ValueError("'device' and 'reason' must not be empty")
            for v in d["versions"]:
                if not all(v[k] for k in _VERSION_KEYS):
                    raise ValueError(f"{d['device']}: a version needs {_VERSION_KEYS}")
    except (OSError, KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"{path} cannot be used, so no order files can be written: "
                         f"{exc!r}")
    return devices


def _read_confirmed(path: Path) -> list[dict]:
    if not path.exists():
        return []
    try:
        records = json.loads(path.read_text(encoding="utf-8"))["confirmed"]
        return [{**r, "code": str(r["code"])} for r in records]
    except (OSError, KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"{path} cannot be read: {exc!r}")


def library_device(identity: dict | None) -> dict | None:
    """Device name, version and library out of a stable library identity."""
    if not identity:
        return None
    _, found, name = str(identity.get("deviceSetUrn") or "").partition("#deviceset:")
    if not found or not name:
        return None
    return {"device": name, "version": identity.get("deviceVariant") or "",
            "library": identity.get("libraryName"),
            "libraryVersion": identity.get("libraryVersion")}


def _fold(text) -> str:
    return str(text or "").strip().casefold()


def _wiring(entry: dict, version: str, footprint: str | None) -> dict | None:
    """The recorded pins for the footprint on the board. The version name decides
    only between entries sharing a footprint, or when no footprint is known: an old
    board can carry a footprint that was wired differently under the same version."""
    found = entry["versions"]
    if footprint:
        found = [v for v in found if _fold(v["footprint"]) == _fold(footprint)]
        if len(found) == 1:
            return found[0]
    return next((v for v in found if _fold(v["version"]) == _fold(version)), None)


def _item(line: dict, flagged: list[dict]) -> dict | None:
    """The question this line raises, or None when its device is not flagged."""
    dev = line.get("libraryDevice") or library_device(line.get("libraryIdentity"))
    if dev and dev.get("device"):
        entry = next((d for d in flagged if _fold(d["device"]) == _fold(dev["device"])), None)
        if entry is None:
            return None
        name, version = entry["device"], str(dev.get("version") or "")
        listed = _wiring(entry, version, line.get("footprint"))
        matched = "device"
    else:
        dev, matched = {}, "footprint"
        entry, listed = next(
            ((d, v) for d in flagged for v in d["versions"]
             if _fold(v["footprint"]) == _fold(line.get("footprint"))), (None, None))
        if entry is None:
            return None
        name, version = entry["device"], listed["version"]
    pins = (f"{listed['pins']} (suits {listed['suits']})" if listed else
            "not on record for this version: read them from the symbol and footprint in Fusion")
    note = f"{name}{version}: {pins}. {entry['reason']}"
    if matched == "footprint":
        note = (f"This design data does not say which library device this is; its footprint "
                f"is one {name} uses. If it is {note}")
    code = line.get("ref") or line.get("lcsc") or line.get("mpn")
    return {
        "designators": list(line.get("designators") or []),
        "value": line.get("comment"), "footprint": line.get("footprint"),
        "mpn": line.get("mpn"), "designMpn": line.get("designMpn"),
        "code": str(code).strip().upper() if code else None,
        "device": name, "version": version, "matchedOn": matched,
        "library": dev.get("library"), "libraryVersion": dev.get("libraryVersion"),
        "recordedIn": entry.get("library"), "asOf": entry.get("asOf"),
        "pins": pins, "reason": entry["reason"], "note": note,
    }


def _same(record: dict, item: dict) -> bool:
    return (record["code"] == item["code"] and record.get("device") == item["device"]
            and record.get("version") == item["version"]
            and record.get("note") == item["note"])


def pending(resolution: dict) -> list[dict]:
    """Every populated flagged part no person has confirmed, one row per
    part number and device version."""
    flagged = load_flagged()
    done = _read_confirmed(pinout_dir() / "confirmed.json")
    out: list[dict] = []
    for line in resolution.get("lines") or []:
        item = None if line.get("dnp") else _item(line, flagged)
        if item is None or (item["code"] and any(_same(r, item) for r in done)):
            continue
        twin = next((x for x in out if item["code"] and _same(x, item)
                     and x["value"] == item["value"]), None)
        if twin:
            twin["designators"] += item["designators"]
        else:
            out.append(item)
    return out


def require_confirmed(resolution: dict) -> None:
    """Raise :class:`PinoutNotConfirmed` unless every flagged part is confirmed."""
    items = pending(resolution)
    if items:
        raise PinoutNotConfirmed(items)


def confirm(item: dict, *, via: str, today: str | None = None) -> dict:
    """Keep a PERSON's answer that ``item``'s pins match its part's datasheet."""
    if not item.get("code"):
        raise ValueError(f"{','.join(item['designators'])}: choose a part number before "
                         "confirming its pinout")
    path = pinout_dir() / "confirmed.json"
    records = [r for r in _read_confirmed(path) if not _same(r, item)]
    record = {"code": item["code"], "mpn": item.get("mpn") or item.get("designMpn"),
              "device": item["device"], "version": item["version"],
              "matchedOn": item["matchedOn"],
              "confirmed": today or date.today().isoformat(), "via": via,
              "note": item["note"]}
    records.append(record)
    path.write_text(json.dumps({
        "schemaVersion": 1,
        "description": "Pinouts a PERSON checked against the part's datasheet, written by "
                       "the hendley terminal prompt and the app. Never add one by hand, "
                       "script or assistant. Delete an entry to be asked again.",
        "confirmed": records}, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8", newline="")
    return record


def describe(item: dict) -> str:
    """The question, as the terminal shows it."""
    library = item["library"] or "library not stated"
    if item["libraryVersion"]:
        library += f" version {item['libraryVersion']}"
    rows = [
        ("value", item["value"] or "(none)"),
        ("part number", item["code"] or "none chosen yet"),
        ("MPN", item["mpn"] or (f"{item['designMpn']} (as typed in the design)"
                                if item["designMpn"] else "not stated")),
        ("version", f"{item['device']}{item['version']} ({library})"
                    + ("" if item["matchedOn"] == "device" else ", matched on footprint only")),
        ("its pins", item["pins"]),
        ("pins read from", item["asOf"] or "?"),
        ("why", item["reason"]),
    ]
    if item.get("jlcMpn"):
        rows.insert(3, ("JLC's MPN", item["jlcMpn"]))
    if item["matchedOn"] == "footprint":
        rows.append(("note", "this data does not say which library device this is; "
                     + f"{item['footprint']} is a footprint {item['device']} uses"))
    if item["library"] and item["recordedIn"] and _fold(item["library"]) != _fold(
            item["recordedIn"]):
        rows.append(("warning", f"the pins above are for library {item['recordedIn']}, "
                     + f"not {item['library']}"))
    return "\n".join([f"STOP - check the pinout of {','.join(item['designators'])}"]
                     + [f"  {k + ':':<15} {v}" for k, v in rows])
