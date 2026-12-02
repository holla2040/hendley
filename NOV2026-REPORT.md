# Nov2026 run report: Hendley on Fusion Electronics API 2707.1.23

Unattended run, 2026-12-01, branch `Nov2026`, Fusion Insider 2707.1.23 on
native Windows. Plan: `API-2707.1.23-PLAN.md`. Measured API facts:
`C:\Users\holla\fusion\api-probe-2707.1.23.md` and `docs/fusion-notes.md` →
"Fusion 2707.1.23".

## Read this first

1. **Hendley was broken on 1.23, and it is fixed.** Fusion removed
   `electronics.Attribute`. Hendley read the refusal as "no rows", so every
   part lost its LCSC code, MPN and DNP flag with no error. Verified live
   before the fix; the fix is covered by tests and by a live read of the
   replacement entity, but **the fixed `hendley pcba` has not been run in
   Fusion** (item 2).
2. **Fusion became unusable at 22:07 and stayed that way.** Another agent's
   script crashed Fusion at 21:56. It restarted into a modal **"Open recovery
   document instead?"** dialog (for `temp 3D.f3d`, auto-saved 07:13 PM) plus the
   "Fusion Error Report" window. Every call timed out after that. I did not
   answer either dialog: "No" deletes the recovery document, and "Send Report"
   sends data to Autodesk. **Both are still on screen and need you.**
3. Because of item 2, **none of the new object-model scripts has run inside
   Fusion.** They are tested offline against a stand-in object model built from
   the API's docstring names. Treat the script reader, preflight and library
   lookup as unproven until `bridge-check.py` and `scripts/reader_parity.py`
   pass (section 7).
4. Nothing was pushed. No real design was edited or saved. Nothing was sent to
   JLCPCB. No order was placed.

## 1. What was built

| Commit | What |
|---|---|
| `b81b559` | **The 1.23 fix.** `FusionBridge.read()` raises `BridgeError` when Fusion refuses a read. `extract_schematic` reads `electronics.PartAttribute` once for the whole design (`read_part_attributes`), falls back to the old part-scoped `electronics.Attribute` read on builds without it, and raises when both are refused. The fake bridges in the tests now serve `PartAttribute`, as the live build does. |
| `ac40611` | **`ingestion/fusion/object_model.py`: read-only scripts run inside Fusion.** (a) Wrong-design guard, on by default. (b) Single-script reader, off by default. (c) Measured land geometry. (d) Symbol and pin-net context. (e) Order preflight, warn-only, on by default in `hendley pcba`. (f) Fusion library lookup. Plus `scripts/reader_parity.py`, the live parity check. |
| `43b7a18` | **Wiring.** Refresh honours the reader flag and returns the preflight; the overview shows a "Board check" card. The measured land joins the footprint headline given to `interpret_footprint` / `read_family`; the `read_part` dossier gains `measuredLand`, `symbols`, `pins`. `hendley mcp` gains `fusion_library_lookup` and `board_preflight`. `approve_part` with the script reader checks the board's populate flag. |
| `3f43ed8` | **`bridge-check.py`** now reads the attributes, reports the Fusion version and active document, and refuses another design's rows. Before this, every check passed while the attribute read was refused. |
| `c9bc13b` | **Docs.** `docs/fusion-notes.md` (new 2707.1.23 section), `CLAUDE.md`, `docs/cli.md`, `docs/mcp.md`, `HANDOFF.md`. The no-edit rule now names the `add…` / `deleteMe` / `route…` / `runDrc` / `save` families. |
| (this commit) | This report. |

### What each piece does

**Wrong-design guard (on by default).** The row tool and the object model name
a drawing by the same temp-file path. After reading `electronics.Schematic` (and
`electronics.Board`), Hendley asks a small script which design is active and
compares. A mismatch raises:
`Fusion returned the schematic of another open design: the rows are from
'X sch.sch' but the active document 'comet project' belongs to 'comet sch.sch'.
Nothing was read. The design tab is active: click the design's schematic tab in
Fusion and run again.` If the script channel does not answer, the read goes
ahead unchecked, as before. Cost: one extra script call per schematic read and
one per board read.

**Single-script reader (off by default).** `HENDLEY_FUSION_READER=script`, or
`hendley pcba --reader script`. One script returns parts, attributes, library
identity, board placements, pads, symbols and pin nets as JSON. It reads the
board through `Schematic.linkedBoard`, so Fusion's active tab does not change.
If the board tab is closed it falls back to the row read (which switches).
Both readers build parts through one function, `parts_from_rows`, and
placements through `placements_from_rows`. Internal units (320,000 per mm)
become mm; whole angles become integers, because the CPL prints the number as
it stands. `EDIT`, `BOARD` and the image capture are untouched: images still
switch editors.

**Measured land.** `land_geometry()` turns a package's SMDs and pads into
numbers: pad counts, pitch (commonest neighbour distance), the span of the pad
centres per axis, copper extent, commonest pad size, the largest pad when it is
at least four times the typical area, and drill sizes. Python measures; it does
not name the package. It reaches the agent as text after the headline, for
example `measured land: 16 SMD pad(s), pitch 1.27 mm, pad centres span 5.4 x
8.89 mm, copper extent 6.95 x 9.49 mm, pad 1.55 x 0.6 mm`.

**Symbol and net context.** Per part: the library's symbol name(s), the sheet,
and for each pin its net, pad numbers and no-connect mark. It is carried on the
requirement line per designator and added to the `read_part` dossier. The
prompt says a symbol name is evidence of class and a net name is only a label.
Nothing in Python parses either.

**Preflight (warn-only).** Reads `Board.airWires`, `Board.errors`,
`Board.checked`, `Schematic.errors` and each document's `isModified`. It runs
nothing: no DRC, no ERC. Warnings: unrouted connections by net, DRC errors not
approved, DRC not run since the last change, ERC errors not approved, unsaved
documents. `hendley pcba` prints them to stderr; the files and the exit code do
not change. `--no-preflight` skips them. In the app they are a card on the
overview; the Export gate does not read them.

**Library lookup.** `fusion_library_lookup(mpn?, lcsc?, text?, package?,
library?, limit?)` composes SELECTs over Fusion's library index and returns
library, component, device, technology, package, description and `ref`, each
with the search that found it. It places nothing.

### Behaviour that changed by default

- A refused Fusion read is now an error instead of an empty result.
- `hendley pcba` and Refresh make up to three extra script calls (two guard
  checks, one preflight) and `pcba` prints preflight lines on stderr.
- `hendley mcp` lists two more tools.
- `bridge-check.py` prints three more lines and can now fail on attributes.

Everything else new is behind `HENDLEY_FUSION_READER=script` / `--reader script`.

## 2. What was verified live, and how

All on the `temp` design (hub project `tmp`; a copy of Comet: 52 Part rows, 33
real parts, 33 board elements, 2 sheets). Fusion was left on `temp sch`, nothing
modified, after each batch.

| When | What | Result |
|---|---|---|
| 21:48 | `python bridge-check.py` (unchanged code) | **PASS**: session, 2 sheets and 52 parts, `BOARD;` → 33 elements, `EDIT .S1;` restore. Channel open afterwards. No latch. |
| 21:49 | `hendley pcba --no-verify` (unchanged code) | **FAIL, silently.** `design 'temp': 33 part(s)`, `33 placement(s)`, then eight `error: D1 names family “SMF7.0A” on D-SOD123; no exact approved part has been selected` lines (D1–D5, Q3, U1, U2), no files written. All eight carry an LCSC code in the design. |
| 21:49 | Raw `electronics.Attribute` read | `{"error":"Validation failed with 2 error(s):\n  1. At '/<root>/[\"entity_type\"]': Failed to match against any enum values.\n  2. At '/<root>': Failed to validate against schema associated with property name 'entity_type'."}`, `isError: true`, no `items`. |
| 21:49 | `electronics.PartAttribute`, unfiltered | 132 rows in 0.032 s, covering 34 parts. `R1` filtered by `part_object_id`: `LCSC C31850`, `MPN 0603WAF2202T5E`, `MANUFACTURER UNI-ROYAL` (and `ZZTEST HELLO123`, see section 7). |
| 21:49 | Row shapes Hendley joins on | `Part`, `Device`, `DeviceSet`, `Package`, `Sheet`, `Schematic` all have the fields `live_design.py` reads. `electronics.Board` reads `[]` from the schematic, as before. |

**Not verified live** (Fusion blocked from 22:07): the fixed `hendley pcba`;
the wrong-design guard against two open designs; the snapshot, preflight and
library scripts; `scripts/reader_parity.py`; a Refresh; `approve_part`.

## 3. Tests

- `pytest`: **418 passed** (378 before the branch). Run after every commit.
- New: `tests/test_object_model.py` (30 tests), `tests/test_object_model_app.py`
  (5), four in `tests/test_pcba.py`, one in `tests/test_mcpserver.py`.
- What the new tests hold:
  - Every script is scanned: no assignment to an object property, no `add…`,
    `deleteMe`, `route…`, `runDrc`, `executeCommands`, `get3dPcbDesign`, `save`,
    `activate`, `close`, `open`.
  - **Parity gate:** the script reader, fed `test_pcba_golden`'s design in
    internal units, makes `hendley pcba` write the same `bom.csv` and `cpl.csv`
    bytes as the row reader, without a row read or an editor switch.
  - Units: `1920000` → `6.0`, `4064000` → `12.7`, negative coordinates.
  - The real script text is executed against a stand-in object model and its
    output is fed through the reader, the preflight and the library lookup.
  - Rows from another open design are refused; a dead script channel is not a
    failure; a refused attribute read is an error, not an empty BOM.
  - Preflight changes neither the CSV bytes nor the exit code.
- `ruff check .` with the venv's Ruff: 72 findings before the branch, 79 after.
  The seven new ones are style findings in new tests and `bridge-check.py`
  (`ISC004`, `RUF059`, `RUF100`, `I001`). I did not fix old or new ones.

## 4. Failures and blocks

| Time | Call | Symptom |
|---|---|---|
| 21:56 | (another agent) | Fusion crashed during a ThomsonLint diagnostic script; that agent restarted it at 21:57. |
| 22:07:17 | First call of my second batch, a 12-line state script | `TimeoutError: timed out` after 120 s. |
| 22:09 | `fusion_mcp_read {queryType: activeCommand}`, `{queryType: document, operation: open}`, `electronics.Part`, `electronics.Board`, 20 s timeout each | all `TimeoutError: timed out`. Port 27182 listening, connections stuck in `CloseWait`. |
| 22:09 | Screenshot | Fusion on `temp project` with a modal **"Open recovery document instead? A recovery document exists for temp 3D.f3d, because Fusion closed unexpectedly the last time it was open. … Auto-saved at 07:13 PM, December 1, 2026. If you do not open the recovery document, it will be deleted."** (Yes / No), and a separate **"Fusion Error Report"** window with your e-mail filled in. |
| 22:17 | One retry: `fusion_mcp_read {queryType: activeCommand}`, 15 s | `TimeoutError: timed out`. Dialogs still up at 22:18. I stopped there. |

Lock: held 21:48–21:49 (Phase 0), 22:07–22:11 (blocked), 22:17 (15 s). No
stale lock was deleted. No lock is held now.

Other things that went wrong:

- **Line endings.** My first four commits rewrote whole files with CRLF
  (Python `write_text` on Windows). I rebuilt those four commits with LF
  before going further; the old hashes (`0ee0a9e`, `257cf8e`, `051c562`,
  `ca133af`) are gone from the branch. Nothing had been pushed.
- **Shared scratch folder.** All three agents got the same scratch directory,
  and another agent overwrote my `lock.sh` there. No harm: its "release"
  refused to remove my lock. I moved to a subfolder.
- **Commit trailer.** `NOV2026-RUN.md` asks for `Co-Authored-By: Claude Opus
  5.5`. This session runs as Claude Fable 5.2, so the commits say that. The
  session link is the one the run file gives.

## 5. Plan items not done

| Item | Why |
|---|---|
| Phase 0: Refresh, `approve_part`, post-fix `pcba`, compare CSVs with last known good | Fusion blocked. |
| Phase 0: wrong-design trap reproduced against the guard | Fusion blocked. The harness (open `probe-2707-agentic-run2`, activate `temp project`, read, close) is written but was never run. |
| E3: design name from `EcadDesign.name` | Measured as `"comet project"`, the document name, not `comet`. The temp-path rule gives the right name on both readers, so I kept it. |
| E4: image export through `executeCommands` | `CLAUDE.md` forbids `executeCommands` by name. The probe shows it would give a real result and work on an inactive tab. Decision 8 below. |
| E5: schematic PDF | Not started. It needs a file export, which belongs with the Gerber decision. |
| A5: show whether an attribute is a library default | The snapshot reads `fromDevice` and then drops it. Display only; small. |
| A6: assembly variants | The probe shows `Element.populate` follows the active variant, so DNP is already right. A variant that changes a part's **value** is not handled. No design here has variants. |
| A7, F4, F5, F6 | Unscheduled in the plan. |
| Retire editor switching (`ensure_board`, `EDIT`) | Needs the script reader to be the default (decision 6), and images still need the switch. |
| FPGA land from geometry (HANDOFF "Remaining work" 3) | Needs the `pte` design open and the script reader proven. |
| Third unseen-design audit before changing the dossier | Not run. **The dossier and the `read_part` prompt did change** (a paragraph on `measuredLand` / `symbols` / `pins`). With the default reader none of those fields is present, so readings should not change, but the prompt text is different. If you want the audit's first pass on the old prompt, revert that paragraph in `ai/claude_cli.py` first. |

## 6. Decisions waiting on Craig

Each has a design and my recommendation. None is built unless it says so.

**1. Gerbers in `hendley pcba`.**
Design: `--gerbers` (off by default) calls
`board.exportManager.createCamExportOptions(<cam file>)`, sets `outputFolder`
to `~/tmp/hendley_output/gerbers/`, runs `executeCamExport`, then copies only
`GerberFiles/*` and `DrillFiles/*` out of the nested
`<hub>/<project>/CAMOutputs/` tree and deletes Fusion's own `Assembly/` BOM and
pick-and-place, so `bom.csv` and `cpl.csv` stay the only BOM and CPL. Guards:
refuse when the board document `isModified` (CAM reads the **saved** file, and
Hendley reads the live one); warn when `Board.checked` is false. The `.cam` job
is a path we pass, so it would be a JLC job file kept in `data/`.
Recommendation: **yes, behind `--gerbers`, refusing on unsaved changes.** It is
a file export, not a design edit. It needs a JLC `.cam` file you trust; I
would not ship a stock one unreviewed. "Exactly two files" becomes "two files,
plus `gerbers/` when asked".

**2. Writing `LCSC` / `MPN` back onto a placed part.**
Design: after `approve_part`, `part.attributes.add('LCSC', code)` or set the
value. One call, one undo step, unsaved until you save. The result is exact
(no `.scr`, no echo problem).
Recommendation: **no. Keep it retired.** The schematic pin is already only a
default: an approved list outranks it. Write-back would make Hendley an editor
of real designs for a convenience. If you want it later, make it an explicit
MCP tool that reports the before and after and never saves.

**3. Library-part creation.**
Design: a separate spike, in a scratch library in `tmp` only: `Packages.add`,
`Smds.add`, `Symbols.add`, `Pins.add`, `DeviceSets.add`, `Device.connect`,
`MetaAttributes.add`. The probe did not test any of it.
Recommendation: **allow a spike, with its own ADR, and rule that the no-edit
rule covers designs but not a scratch library.** The measured-land code here is
the checking half of it: a created footprint can be measured and compared with
the datasheet numbers before anyone uses it. Do not let it write to `holla`
until a created part has been ordered and soldered once.

**4. `Board.runDrc()` on real designs.**
Facts: no argument = the board's own rules, 0.02–0.24 s, no dialog,
`isModified` stays false, `checked` becomes true, it adds what live DRC skips
(wire stubs). Whether it adds an undo step is unmeasured. With a `.dru` file it
replaces the board's rules.
Recommendation: **never with a rules file. Without one: off by default, behind
a flag (`--run-drc`).** Preflight already says "DRC has not been run"; you
press the button. If the one unmeasured point (undo step) comes back clean, I
would turn it on by default.

**5. Preflight: block or warn.**
Built: warn only.
Recommendation: **block the app's Export button on unrouted connections; warn
on everything else.** An unrouted net is never intended, and the live count is
exact. DRC errors can be deliberate (Comet has two approved "Board Outline
Clearance" errors), and `checked` is false every time a design is opened, so
blocking on it would block every first export. Keep `hendley pcba` warn-only
with a `--strict` flag for scripts.

**6. Script reads as the default channel.**
Built: `--reader script`, off.
Recommendation: **make it the default after one clean
`scripts/reader_parity.py` on Comet and on `hendley test`,** keeping `rows` as
the automatic fallback when the script is refused. It removes the
board-to-schematic switch for data, which is where the latch and the wedge
come from, and it knows which design it is reading. The cost is that a latched
script channel now stops the read instead of only the images. The probe saw no
latch in about 130 script calls on this build.

**7. Where inventory checks belong (probe S24).**
Recommendation: **in Hendley, and only there.** Stock is a live JLC fact tied
to the approved list and the run quantity, which Hendley owns. steinmetz and
ThomsonLint should ask Hendley (`hendley mcp` `part_detail`, or the resolution
JSON) instead of each calling JLC. One IP allowlist, one set of keys.

**8. `executeCommands` for read-only view and export commands (plan E4).**
Not on the list I was given, but it blocks E4. `CLAUDE.md` forbids
`executeCommands` outright; the same `WINDOW` / `DISPLAY` / `EXPORT IMAGE`
commands already run through `Electron.run`.
Recommendation: **allow it for the same four commands and nothing else.** It
returns a status per command, is synchronous, and works on an inactive tab, so
the sleeps and the sheet-switching in `visual.py` could go.

**9. The geometry in the prompts.**
Built behind the reader flag: the measured land is appended to the headline
for `interpret_footprint` and `read_family`. Those judgments are cached per
footprint, so a footprint already judged without geometry is **not** re-read.
Recommendation: when the script reader becomes the default, clear the
`footprint` and `family` interpretations whose `provenance` is `llm` once, so
they are re-read with numbers. User answers stay.

## 7. Things to check by hand

1. **Answer the two Fusion dialogs.** The recovery prompt is for
   `temp 3D.f3d`, auto-saved 07:13 PM. I do not know what that autosave
   holds. `temp sch` and `temp brd` were unmodified at 21:49.
2. `python bridge-check.py` with `temp sch` or Comet's schematic active. Expect
   the new lines `PASS  rows come from the active design` and
   `PASS  part attributes readable (34 of 52 parts carry attributes, N with an
   LCSC code)`.
3. `hendley pcba --no-verify --outdir <somewhere>` on Comet. Expect 24
   lines and 33 placements as on 2026-10-19, and compare with your last good
   `bom.csv` / `cpl.csv`. This is the check that the fix restores the old
   output; I could not run it.
4. `python scripts/reader_parity.py` with the schematic tab active. Expect
   `PASS  bom.csv byte-identical`, `PASS  cpl.csv byte-identical`,
   `PASS  the two readers agree`. The likeliest failures: a coordinate that
   differs in the last digit (the script reader rounds to 6 decimals), an
   angle printed `90.0` by one reader and `90` by the other, or
   `locallyModified` differing because the object model has no equivalent of
   the row field `Device.is_local`. Each prints the part and field.
5. Two designs open, the design (`.fprj`) tab active, then
   `python bridge-check.py`. Expect `FAIL  BridgeError: Fusion returned the
   schematic of another open design …`.
6. `hendley mcp` → `board_preflight` on Comet. Expect 0 unrouted, no
   unapproved DRC error (its two errors are approved), and "DRC has not been
   run since the board last changed".
7. `fusion_library_lookup(mpn="0603WAF2202T5E")` and `(lcsc="C31850")`. The
   SQL uses `LIKE … ESCAPE '\'` and `COLLATE NOCASE`; Fusion's query filter
   may refuse either, and the error text will say so.
8. `R1` in `temp` **and in Comet** carries an attribute `ZZTEST = HELLO123`.
   It was there before this run (the probe saw it on Comet at open). Hendley
   only carries it as an attribute, but it looks like a leftover test.
9. In the app, Refresh and look for the "Board check" card on the overview. It
   appears only when there are warnings; on any freshly opened design there
   will be at least the DRC-not-run line.

## 8. Live checks, 2026-12-02 (after the dialog was cleared)

Run from the main session on `temp` (hub project `tmp`), schematic tab active, one design open.

| check | result |
|---|---|
| `bridge-check.py` | First run: **FAIL**. The wrong-design guard rejected the right design: after the Fusion restart the object model names the drawing `temp sch` while the rows say `temp sch.sch`. Fixed in `bcd50e8` (compare names without folder/extension). Re-run: all PASS, 34 of 52 parts carry attributes, 28 with an LCSC code. |
| `hendley pcba --no-verify` | PASS: 33 parts, 33 placements; `bom.csv` 19 lines with every LCSC code present (the 1.23 bug is fixed live), `cpl.csv` 27 placements. Preflight warned only "DRC has not been run". |
| `scripts/reader_parity.py` | First run: bom.csv identical, **cpl.csv differed**: the script reader rounded to 6 decimals and printed `8.0` where the live rows print `8`. Fixed in `bcd50e8`. Re-run: **bom.csv and cpl.csv byte-identical**. The script reader took 0.09 s against the row reader's 1.35 s. The golden-fixture test now expects the live integer form (the fixture holds `8.0`). |
| `read_preflight` | Matches section 7 item 6: 0 airwires, the two approved Board Outline Clearance errors, "DRC not run". |
| `library_lookup` | Works for `text` and `package` (rows returned). `mpn` and `lcsc` return 0 rows for the section 7 parts: the library index evidently doesn't carry those attributes. |
| Refresh, `approve_part` | Not run (app UI). |

Tests: 419 pass.
