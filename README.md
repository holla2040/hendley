# Hendley

Validated searches can carry across designs for the exact same stable Fusion
library identity. Hendley reuses the approved specification and complete
alternate list, live-verifies them for the new build, and automatically mounts
the first stocked choice. It also searches the current live catalog again;
similar identities remain optional suggestions.

<img src="image/hendley.png" alt="Hendley — James Garner as Hendley, 'the Scrounger', in The Great Escape" width="160" align="right">

Hendley turns an Autodesk Fusion Electronics design into a ready-to-upload
JLCPCB PCBA order. It reads the open design, checks every part against live
JLC stock, helps you pick verified alternates when something is short —
remembering the parts you approve so the next order reuses them — and exports
`bom.csv` + `cpl.csv`, all from one page in your browser.

> Named after James Garner's character in *The Great Escape*: "the Scrounger",
> who finds what the team needs.

## Setup

Hendley runs natively on the same machine as Fusion — **Windows or macOS** —
and the commands are the same on both. No WSL and no port-forward.

**1. Prerequisites:** Python 3.10 or newer, and git.

**2. Clone and install:**

```text
git clone https://github.com/holla2040/hendley.git
cd hendley
python -m venv .venv
```

Activate the venv — Windows PowerShell: `.venv\Scripts\Activate.ps1`; macOS:
`source .venv/bin/activate` — then:

```text
pip install -e .
hendley app
```

(On macOS use `python3` for the `venv` step if `python` isn't found. If
PowerShell refuses to run `Activate.ps1`, skip activation and run
`.venv\Scripts\hendley.exe app` instead.)

The app serves `http://127.0.0.1:8341/` and opens your browser. Claude Code
(`claude -p`) is the agent interpreter; launch with
`hendley app --interpreter codex` to use Codex for that run
(`--model gpt-5.6-terra` picks its model and implies Codex).

**3. Add your JLCPCB credentials.** Create a git-ignored file named `.keys`
in the repo folder, using the OpenAPI keys from JLCPCB's developer portal:

```text
JLCAPI:
    AppID:     <your-app-id>
    Accesskey: <your-access-key>
    SecretKey: <your-secret-key>
```

The app starts without it, but live stock checks and searches need it. Never
commit `.keys` or any secret.

**4. Install Claude Code and log in.** Hendley runs `claude -p` when you open
an uncached red/yellow part or type a search. It rides your Claude Code
login—no separate API key. Without it the app still works, but leaves new
ambiguous parts unresolved. Codex is the alternative backend
(`HENDLEY_INTERPRETER=codex`, after `codex login`); today it is the only one
that also sends the schematic crop images (ADR-0009).

**5. Connect Fusion** (needed for the Refresh button to read your design): in
Fusion, open your Electronics document and enable **Preferences > General >
API > Fusion MCP Server**, with no dialog open. Hendley finds it at
`127.0.0.1:27182` by itself (`--fusion-host` or `HENDLEY_FUSION_HOST`
overrides). Hendley attempts to activate schematic sheet 1 automatically.
This Fusion MCP build can occasionally wedge when returning from board
context; if a Refresh reports empty Electronics reads/recursive proxy
failure, toggle the MCP server or restart Fusion once.

### Troubleshooting: Refresh can't reach Fusion

1. **Is Fusion's server up?** `curl http://127.0.0.1:27182/mcp` (in Windows
   PowerShell type `curl.exe`). Any error *response* (e.g. "Server does not
   offer an SSE stream" / `{"error": "Not Found"}`) means it's **up**. A
   connection refused means it's down — enable the Fusion MCP Server
   preference and make sure an Electronics document is open.
2. **Full read-only health check** — schematic rows, the board transition,
   placement rows, and context restoration:

   ```text
   python bridge-check.py
   ```

   Unlike a bare HTTP check, this reports Fusion command rejections such as an
   open command dialog instead of reducing them to an empty-placement symptom.

## Running under WSL2 (legacy)

Hendley used to run only inside WSL2, talking to Fusion on the Windows side.
That still works (Hendley probes loopback first, then the WSL gateway), but
it needs the port-forward below. The git tag **`wsl-final`** marks the last
WSL-only version.

**1. Install WSL** (skip if you already have it). In PowerShell as
Administrator:

```powershell
wsl --install
```

Reboot when prompted and let Ubuntu finish creating your Linux user.

**2. Install the prerequisites** inside Ubuntu (Python 3.10+ is required;
Ubuntu 22.04 and later ship it):

```bash
sudo apt update && sudo apt install -y git python3 python3-venv
```

**3. Clone and run.** The `./hendley` launcher bootstraps everything else
itself on first run (~30 seconds); after that it starts immediately:

```bash
git clone https://github.com/holla2040/hendley.git
cd hendley
./hendley app
```

The Windows browser reaches `http://127.0.0.1:8341/` directly. Credentials
and Claude Code are as in Setup above, installed inside WSL.

**4. Forward Fusion's port so WSL can reach it** (NAT-mode WSL; mirrored-mode
WSL shares the Windows loopback and needs no forward). Get the gateway IP
inside WSL — `ip route | grep default` (e.g. `172.17.64.1`) — then in
PowerShell as Administrator:

```powershell
netsh interface portproxy add v4tov4 listenaddress=172.17.64.1 listenport=27182 connectaddress=127.0.0.1 connectport=27182
```

Substitute your gateway IP, and **never use `listenaddress=0.0.0.0`** (it
breaks Fusion's own connections). The gateway IP can change after a WSL
restart — re-check it if Refresh stops working. Details and troubleshooting:
[`docs/fusion-notes.md`](docs/fusion-notes.md).

Image evidence: Fusion writes `C:\tmp\hendley-visual` and Hendley reads
`~/tmp/hendley-visual`, which must be the same folder (`~/tmp` a symlink to
`/mnt/c/tmp`), or set `HENDLEY_VISUAL_DIR=/mnt/c/tmp/hendley-visual`.

### Troubleshooting under WSL: Refresh can't reach Fusion

The app's **Refresh** reads the design over this bridge. When it fails (or a
manual check from WSL returns `000` / connection refused instead of `200`), work
this checklist top to bottom — it's ordered by how often each one is the cause.

Manual up/down check from WSL (`200` = up, `000` = down):

```bash
GW=$(ip route | grep default | awk '{print $3}')
curl -s -m5 -o /dev/null -w '%{http_code}\n' -H 'Host: 127.0.0.1:27182' \
  "http://$GW:27182/mcp" -X POST -H 'Content-Type: application/json' \
  -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"ping","version":"0"}}}'
```

For a complete read-only health check run `./bridge-check.py`.

1. **Is Tailscale running? Turn it off.** This is the one that bites most often.
   Tailscale hijacks the Windows loopback the port-forward relies on, so the
   forward accepts nothing even though every rule looks correct (same failure
   mode as a `0.0.0.0` portproxy rule). In PowerShell:

   ```powershell
   tailscale down
   ```

2. **Is Fusion's server actually up?** On Windows:

   ```powershell
   curl http://127.0.0.1:27182/mcp
   ```

   Any error *response* (e.g. "Server does not offer an SSE stream" /
   `{"error": "Not Found"}`) means it's **up**. A connection refused / closed
   means it's down — enable **Preferences > General > API > Fusion MCP Server**
   and make sure an Electronics document is open.

3. **Is the port-forward actually listening?** On Windows:

   ```powershell
   netstat -ano | findstr :27182
   ```

   You need **two** `LISTENING` lines: `127.0.0.1:27182` (Fusion) **and**
   `<gateway>:27182` (the proxy). If only the `127.0.0.1` line shows, the proxy
   rule exists in the registry but its socket never bound — continue to 4 and 5.

4. **Does the rule's `listenaddress` match the *current* gateway?** The WSL
   gateway can change after a reboot. In WSL, `ip route | grep default` gives the
   live gateway; on Windows, `netsh interface portproxy show v4tov4` shows what
   the rule points at. If they differ, re-add the rule with the right address
   (and delete any stale one). Never use `listenaddress=0.0.0.0`.

5. **Force the proxy to bind.** If the rule is correct but step 3 still shows one
   listener, restart the IP Helper service so it re-reads the store:

   ```powershell
   Restart-Service iphlpsvc -Force
   ```

6. **Firewall.** If the Windows listener responds locally (step 2) but WSL still
   can't reach `<gateway>:27182`, allow the inbound port once:

   ```powershell
   New-NetFirewallRule -DisplayName "WSL Fusion MCP 27182" -Direction Inbound -LocalPort 27182 -Protocol TCP -Action Allow
   ```

After any fix, re-run the WSL check above (or just hit Refresh).

## Using it

Everything happens in the app: click **Refresh** to read the design and check
live stock, click any red part to search and approve an alternate, set the
board quantity, and **Export BOM/CPL** when every row is green. Before each
Refresh, ensure the Electronics design is active and no dialog is open.
Hendley requests schematic sheet 1 automatically, captures all sheets, then
leaves the engine in board context. If the MCP proxy is wedged on a return,
toggle the server or restart Fusion once. The guide is
[`docs/app.md`](docs/app.md).

### Pinout stop

Some library devices, such as the three-pin regulator `VREG`, are wired differently from
one package to another, so a part that fits can still be wired wrong. When a design uses
one, Hendley writes no order files until you have checked the chosen part's datasheet and
confirmed it, in the terminal or the app. Details:
[Pinout stop](docs/cli.md#pinout-stop-parts-wired-differently-per-package).

### Part rotation, per PCBA house

Some footprints are drawn at a different zero angle from the one the assembly
house uses. Hendley records each correction once and adds it to every later
placement file for that house. Each house has its own table,
`data/cpl-rotations/<house>.json`. Only JLCPCB has one today; a house without a
table gets the board's own angles, never another house's corrections.

Set a correction in the part's **Placement (CPL)** panel in the app. It covers
every part on that footprint. For JLCPCB, **applies to** can limit it to one LCSC
code on that footprint, for a part that JLC holds at a different angle from the
rest.

An entry for one part can also move it, for a part the house draws off its pads.
Each move is printed; bottom-side parts are not moved.

JLC can hold two parts on one footprint at different angles, so each run ends with a
list of the parts nobody has checked in JLC's placement preview yet. It never blocks
the files. Record a part once you have checked it, in the app or with
`hendley seen LCSC FOOTPRINT CORRECTION`.

The app's house selector or `--provider` picks the house:

```text
hendley pcba                      # JLCPCB: bom.csv + cpl.csv
hendley pcba --provider pcbway    # pcbway_bom.csv + pcbway_cpl.csv
```

For PCBWay there is no stock check, and the placement file's columns have not been
checked against PCBWay's template yet. Details:
[CPL rotation corrections](docs/cli.md#cpl-rotation-corrections-one-table-per-house).

Image-derived intent still fails closed on ambiguous ratings: bare `18V TVS`
does not automatically mean reverse stand-off voltage and cannot resolve the
requirement until that parameter or an exact part/family is supplied.

### Refresh-to-approved-parts flow

```mermaid
flowchart TD
    clickRefresh([Engineer clicks Refresh])

    subgraph intake[Read the design without an AI call]
        readSchematic[Read Fusion schematic<br/>parts, values, attributes, devices, packages]
        readBoard[Switch to board and read placements<br/>x, y, rotation, mirror, populate]
        normalize[Normalize into requirement lines<br/>group identical parts and mark DNP]
        cachedMeaning[Apply deterministic meanings and<br/>previously cached or user-recorded SpecKeys]
        unresolved[Collect unresolved lines]
        capture[Best-effort visual capture<br/>all schematic sheets, clean board, unresolved-part crops]
        cacheDesign[Write design-cache.json<br/>requirements, placements, visual manifest]
    end

    clickRefresh --> readSchematic --> readBoard --> normalize --> cachedMeaning
    cachedMeaning --> unresolved --> capture --> cacheDesign

    subgraph initialResolution[Resolve what is already known]
        resolveKnown[Resolve each known requirement against<br/>its approved-parts list or schematic pin]
        verifyKnown[Batch live-verify catalog identity,<br/>stock, price, MPN and library class]
        chooseByRank[Choose the first in-stock approved part<br/>by rank; retain shortage and provenance]
        rail[Render design overview and colored rail<br/>green covered; red short or unpicked;<br/>amber unnamed; neutral unverifiable; dashed DNP]
    end

    cacheDesign --> resolveKnown --> verifyKnown --> chooseByRank --> rail

    open([Engineer opens a component])
    rail --> open
    open --> lineKind{What does the line already know?}

    lineKind -->|DNP| showDnp[Show DNP state and optional<br/>Populate this run action]
    lineKind -->|Exact schematic pin| verifyMounted[Live-verify the pinned or mounted part]
    lineKind -->|Deterministic or<br/>cached SpecKey| loadAvl[Load approved-parts list]
    lineKind -->|Incomplete family| familySearch[Run bounded family and footprint search]
    lineKind -->|Unresolved red or amber| lazyRead[Run one lazy part reading]

    subgraph interpretation[Lazy image-assisted interpretation]
        dossier[Build dossier<br/>designator, value, attributes, footprint,<br/>optional pinned catalog record and images]
        readIntent[Interpret family, subtype, polarity or channel,<br/>mount, visible cues and uncertainty]
        acceptRead{Confidence sufficient<br/>and canonical SpecKey returned?}
        saveRead[Cache reading by part facts,<br/>read-plan version and image digest]
        applySpec[Apply SpecKey to requirement<br/>and resolve the row again]
        leaveVisible[Leave line visibly unresolved<br/>for engineer judgment]
    end

    lazyRead --> dossier --> readIntent --> saveRead --> acceptRead
    acceptRead -->|yes| applySpec --> resolveKnown
    acceptRead -->|no| leaveVisible

    familySearch --> familyPlan[Interpret family plus footprint geometry<br/>into catalog package spellings]
    familyPlan --> executeSearch

    loadAvl --> verifyAvl[Live-verify the whole approved list<br/>in one batched catalog call]
    verifyAvl --> detail[Show mounted primary and checked alternates<br/>with current stock, price, package and class]
    verifyMounted --> detail
    chooseByRank --> loadAvl

    applySpec --> searchReady[Seed visible search words and proof terms]
    leaveVisible --> searchReady
    detail --> searchChoice{Need a new primary<br/>or more alternates?}
    searchChoice -->|no| covered[Keep automatic mounted choice]
    searchChoice -->|yes| searchReady

    subgraph search[Discover broadly, then prove narrowly]
        editTerms[Engineer accepts or edits visible terms,<br/>category and sieve constraints]
        pressSearch([Click Search])
        planSearch[Create or reuse a query plan<br/>engineer edits always outrank generated terms]
        executeSearch[Send coarse net to parts index<br/>keyword, package, code or one trusted value parameter]
        liveVerify[Live-verify every discovered code<br/>catalog class, parameters, stock and price]
        sieve[Prove every required term against<br/>typed index data or live catalog facts]
        proven{Every term proved?}
        candidates[Eligible candidates table]
        misses[Rejected table with failed or<br/>unprovable reason for each term]
    end

    searchReady --> editTerms --> pressSearch --> planSearch --> executeSearch
    executeSearch --> liveVerify --> sieve --> proven
    proven -->|yes| candidates
    proven -->|no| misses
    misses --> editTerms

    candidates --> selectAction{Engineer selection}

    subgraph approval[Selection saves immediately]
        radio[Select radio<br/>this part mounts]
        checkbox[Check alternate<br/>this part is approved]
        uncheck[Uncheck approved part<br/>remove it with audit history]
        needKey{Requirement already has<br/>a recorded SpecKey?}
        deriveKey[Name the requirement from the design,<br/>engineer terms and selected catalog part]
        firstPick{Approved list empty?}
        rankOne[Record selected part as rank 1<br/>permanent preferred primary]
        orderOverride[Store order-only override<br/>approved ranking is unchanged]
        appendAlt[Append alternate to approved list<br/>after existing ranked choices]
        removeAlt[Remove choice and close rank gap]
        resolveAgain[Re-resolve order from approved list,<br/>live stock and any order override]
    end

    selectAction -->|radio| radio --> needKey
    selectAction -->|check| checkbox --> needKey
    selectAction -->|uncheck| uncheck --> removeAlt --> resolveAgain
    needKey -->|no| deriveKey --> firstPick
    needKey -->|yes| firstPick
    firstPick -->|yes, radio pick| rankOne --> resolveAgain
    firstPick -->|no, radio differs| orderOverride --> resolveAgain
    firstPick -->|checkbox adds a backup| appendAlt --> resolveAgain

    resolveAgain --> automatic{Preferred primary has<br/>enough live stock?}
    automatic -->|yes| primary[Mount rank-1 primary]
    automatic -->|no| nextAlt[Try approved alternates in rank order]
    nextAlt --> stockAlt{An alternate has enough stock?}
    stockAlt -->|yes| substituted[Mount first stocked alternate automatically]
    stockAlt -->|no| short[Keep line red and show shortage]
    primary --> rail
    substituted --> rail
    short --> rail
    covered --> rail
```

## A representative Hendley validation design

Hendley is best tested with several small circuits on one schematic, not with a
random bag of symbols. The fixture below is an electrically plausible controller
board, but each block deliberately presents a different sourcing question:
exact provider part, complete MPN, incomplete family, functional label, local
shop convention, ordinary specification, custom footprint, DNP, and genuinely
missing information.

The goal is **not** for every line to turn green automatically. A legitimate
test includes lines Hendley must refuse until an engineer supplies the missing
electrical intent. Do the first Refresh before adding Hendley-specific metadata
or changing prompts; preserve that first-pass result as the generalization test.

### Fixture conventions

- Use the named reference designators, schematic `VALUE`, and footprint shape.
- Where the table says **no LCSC**, omit the `LCSC` attribute deliberately.
- Where it says **VALUE family**, put the text in the displayed VALUE and leave
  `MPN` empty. Where it says **MPN family**, put it in `MPN` as well; Hendley
  must still recognize that it is not necessarily an orderable part.
- For an **exact control**, choose a real part you already use and populate its
  `LCSC`, `MPN`, and `MANUFACTURER` attributes. The code itself is not prescribed
  here because stock and catalog choices change.
- Give custom footprints meaningful geometry/headlines where Fusion permits it.
  Hendley should reason from measured pitch/body/span, not a convenient name.
- These blocks may be laid out independently and joined only by `+12V`, `+5V`,
  `+3V3`, and ground. Test points make the electrical intent reviewable.

### 1. Input power, protection, and diode identity

This block exercises ordinary passives, MOSFET specifications, regulator
families, four diode classes, and the shop's Zener aliases.

| Ref | Circuit role and connection | Fusion VALUE | Footprint | Identity setup | Hendley must demonstrate |
|---|---|---|---|---|---|
| J1 | 12 V input, pins `VIN`/`GND` | `POWER IN` | 2-pin terminal block | no LCSC acceptable | unmatched connector remains visible, not invented |
| F1 | series input fuse | `750mA` | `1206` | no LCSC | specification interpretation and approval |
| Q1 | P-channel reverse-polarity device | `P-CH:40V` | `TO-252` | no LCSC | local transistor spec, not a literal family search |
| D1 | input TVS from protected 12 V to ground | `SMBJ18A` | `DO-214AA(SMB)` | exact MPN, no LCSC | complete MPN versus provider identity |
| U1 | 12 V to 5 V regulator module | `R-78E5.0-1.0` | 3-pin SIP, 2.54 mm pitch | VALUE family, no LCSC | same-land voltage/current traps and package vocabulary |
| U2 | 5 V to 3.3 V LDO | `AP2112K-3.3` | `SOT-23-5` | MPN family, no LCSC | suffix/package interpretation on an unseen regulator |
| C1,C2 | input/output bulk capacitors | `10u/25V` | radial or SMD can with dimensions | no LCSC | voltage “or better” and physical envelope |
| C3,C4 | regulator bypass | `1u` | `0603` | no LCSC | deterministic passive spec |
| FB1 | 3.3 V rail bead | `600` | `0603` | no LCSC | ferrite classification rather than inductor guess |
| D2 | 10 V Zener test, fed from +12 V through R1 | `VZ10` | `SOD-323` | no MPN/LCSC | shop alias becomes a proposed Zener spec |
| D3 | identical independent Zener test | `10Z0` | `SOD-323` | no MPN/LCSC | second explicit-Z spelling reaches the same reviewed requirement |
| D4 | ambiguous reverse-voltage test | `1000V` | `SOD-323` | no MPN/LCSC | voltage alone does not invent Zener class |
| D5 | small-signal clamp from a test input to +3V3 | `1N4148` | `SOD-323` | VALUE family, no LCSC | small-signal diode separated from Zener/Schottky |
| D6 | reverse-polarity/load Schottky | `SS14` | `SMA` | VALUE family, no LCSC | Schottky catalog class, not the broken index flag |
| R1,R2,R3 | Zener current limit, one per alias | `2.2k` | `0603` | no LCSC | grouping of identical specifications |
| TP1-TP4 | protected input, +5 V, +3V3, ground | blank | local test-pad footprint | DNP attribute | intentional DNP stays out of BOM/CPL |

Do not tie the diode tests to one node; give each its own resistor and test
point so the schematic records the distinct VALUE conventions without making
the circuit depend on their tolerance.

### 2. MCU, clocks, USB, I²C, and RS-485

This is the central identity test: one exact mounted part, several real
families, and one intentionally underspecified functional label.

| Ref | Circuit role | Fusion VALUE | Footprint | Identity setup | Expected behavior |
|---|---|---|---|---|---|
| U10 | controller | `STM32F103RET6` | `LQFP-64` | populate real LCSC/MPN/manufacturer | exact provider control; no discovery needed |
| Y1 | MCU crystal | `8MHz-20pF` | 4-pad 5.0 × 3.2 mm crystal | real LCSC control | exact part and placement path |
| C10,C11 | crystal loading | `20p` | `0603` | no LCSC | grouped passive spec |
| U11 | USB-to-UART bridge connected to MCU UART | `FT232RL` | `SSOP-28` | VALUE family, no LCSC | family/package suffix and FT232RNL migration warning |
| J10 | USB connector for U11 | `USB` | USB Mini-B or USB-C footprint | exact control if available | connector identity and CPL placement |
| U12 | I²C GPIO expander with A0-A2 straps | `PCF8574` | wide `SOIC-16-300mil` | VALUE family, no LCSC | PCF8574A address trap and body-width proof |
| U13 | precise 3.3 V half-duplex transceiver | `SP3485` | narrow `SOIC-8` | VALUE family, no LCSC | valid family search and 5 V/temperature traps |
| U14 | second half-duplex transceiver channel | `RS485` | same narrow `SOIC-8` | functional VALUE only | **must remain unresolved** until voltage/speed are stated |
| J11,J12 | A/B/GND bus connectors | `RS485 PORT` | 3-pin terminal block | no LCSC acceptable | manually fitted connector remains explicit |
| R10,R11 | RS-485 termination, one per channel | `120` | `0603` | no LCSC | ordinary grouped spec |
| R12-R15 | bus bias resistors | `680` | `0603` | no LCSC | quantity/grouping and stock resolution |
| U15 | I²C EEPROM on the same bus | `24LC256` | `SOIC-8` | MPN family, no LCSC | unseen memory-family handling |
| R16,R17 | I²C pull-ups | `4.7k` | `0603` | no LCSC | shared house part reuse |

`U13` and `U14` are intentionally similar. Hendley should find candidates for
`SP3485`; it should not pretend that the word `RS485` establishes 3.3 V versus
5 V, slew rate, duplex mode, unit load, or temperature grade.

### 3. Analog measurement block

This block adds op-amps, a reference, a sensor, tolerance/rating constraints,
and an exact-MPN-without-provider case.

| Ref | Circuit role | Fusion VALUE | Footprint | Identity setup | Expected behavior |
|---|---|---|---|---|---|
| U20 | dual op-amp: one divider buffer, one low-pass buffer | `LM358` | `SOIC-8` | VALUE family, no LCSC | popular 100-row family without truncation lies |
| U21 | 2.5 V reference feeding ADC test point | `MCP1525` | `SOT-23-3` | complete MPN in `MPN`, no LCSC | distinguish complete MPN from family/default |
| U22 | I²C temperature sensor | `TMP102` | `SOT-563` or the exact land you choose | VALUE family, no LCSC | new sensor family and exact geometry requirement |
| R20,R21 | 12 V divider into U20 | `100k`, `27k` | `0603` | no LCSC | distinct resistor house parts |
| R22,C20 | ADC low-pass | `10k`, `100n` | `0603` | no LCSC | mixed R/C deterministic inference |
| C21 | reference bypass | `1u` | `0603` | no LCSC | reuse existing approved capacitor |
| TP20,TP21 | buffered divider and 2.5 V reference | blank | local test pad | DNP attribute | DNP handling |

Use the actual package variant you intend for `TMP102`; do not rename a
different land to make the example convenient. A safe refusal is a valid test.

### 4. Drivers, isolation, and load outputs

This block tests same-land functional traps that package checking cannot catch.

| Ref | Circuit role | Fusion VALUE | Footprint | Identity setup | Expected behavior |
|---|---|---|---|---|---|
| U30 | seven-channel low-side driver from MCU GPIO | `ULN2003` | narrow `SOIC-16` | MPN family, no LCSC | suffix decoder excludes wide/TSSOP/DIP lands |
| D30-D32 | indicator LEDs on three driver outputs | `RED`, `GRN`, `AMBER` | `0603` | no LCSC | LED specs, not families |
| R30-R32 | LED series resistors | `1k` | `0603` | no LCSC | grouped approved choice |
| U31 | high-CTR optocoupler into an MCU input | `LTV-352T` | `SOP-4-2.54mm` land | VALUE family, no LCSC | CTR trap versus LTV-357T/EL357N |
| R33 | optocoupler LED resistor from +5 V | `1k` | `0603` | no LCSC | house-part reuse |
| R34 | optocoupler output pull-up | `10k` | `0603` | no LCSC | house-part reuse |
| U32 | digital isolator between two logic headers | `ISO7721DR` | `SOIC-8` | exact MPN text, no LCSC | complete orderable name without provider code |
| Q30 | low-side open-drain load output | `AO3400A` | `SOT-23` | VALUE family, no LCSC | MOSFET note gap and safe review |
| D33 | flyback diode across external inductive load | `SS14` | `SMA` | reuse D6 family | cross-designator family consistency |
| J30 | external load connector | `LOAD` | 2-pin terminal block | no LCSC acceptable | unmatched connector behavior |
| U33 | bridge rectifier feeding a lightly loaded test node | `MB10S` | physical MBS land named locally `SOIC-4` | VALUE family, no LCSC | library/catalog package vocabulary mismatch; MB6S trap |

The `MB10S` local footprint name should remain the library's natural name. Do
not rename it `MBS` merely to help Hendley—the mismatch is the test.

### 5. Negative controls and workflow edges

Add these last. They verify that Hendley reports uncertainty instead of making
the fixture artificially green.

| Ref | Setup | Expected behavior |
|---|---|---|
| D40 | blank VALUE, `SOD-323`, no attributes | asks what diode requirement this is; never invents a voltage/class |
| U40 | a real 144-pin FPGA in a custom footprint whose name omits body/pitch; include an accurate Fusion package headline or dimensions | proves geometry or refuses; never accepts a name-only alias |
| J40 | populated custom connector with no LCSC | remains visible as an intentionally unmatched/manual item |
| J41 | same connector with `DNP=1` | excluded from order files |
| R40 | `DNP` as the literal VALUE | excluded from order files |
| U41 | any known exact part with valid `LCSC`, but intentionally zero/insufficient live stock when available | exercises stock escalation without changing identity |
| U42 | exact MPN plus a deliberately stale legacy `MP` attribute naming a different part | `MPN` wins; `MP` is carried but never used as identity |
| TP40 | odd local test-pad footprint, DNP | pseudo/mechanical handling without catalog search |

### What to record from the first run

Before fixing anything, save the intake cache and classify every populated line:

1. **Correctly exact** — Hendley used the stated provider part or complete MPN.
2. **Correctly discovered** — family plus land produced relevant orderable rows.
3. **Safely unresolved** — information was genuinely missing or geometry unproved.
4. **Wrong candidate offered** — the dangerous category; capture query, package,
   catalog class, failed terms, and prompt/cache provenance.
5. **Local knowledge required** — a real shop convention that belongs in
   `docs/parts/`, scoped narrowly and confirmed by an engineer.

The fixture succeeds when Hendley distinguishes those five outcomes honestly.
“Every row green” is not the acceptance criterion.

### Image-assisted unresolved parts

Refresh captures schematic sheets, a clean board image, and dimensioned crops
for unresolved placements without invoking a model. Opening such a part lazily
uses those images to read symbol class, polarity/channel, mount, and visible
geometry. Search then proves that intent against live catalog class and
parameters; the third-party index remains discovery only. See
[ADR-0009](docs/adr/0009-schematic-images-are-intent-evidence.md) and the
[app guide](docs/app.md#lazy-image-assisted-intent).

A completed visual reading takes precedence over a provisional schematic
family label, so local aliases such as `VZ10` cannot leave a successfully read
part with an empty search box. Every unambiguous stated rating is proved using
the live catalog's exact parameter name; snake-case/index rating fields remain
discovery-only. Explicit SI conversion handles equivalent published scales
such as `1kV` and `1000V` without parsing component names.

## Documentation (for developers)

- [`docs/app.md`](docs/app.md) — the app: the single-page order workbench
- [`docs/cli.md`](docs/cli.md) — the CLI: commands, order files, the
  design-change workflow, the `.scr` format, the Python API
- [`docs/mcp.md`](docs/mcp.md) — `hendley mcp`: part search + DigiKey/Mouser
  availability as Claude Code tools, from any project
- [`docs/vision.md`](docs/vision.md) — why the project exists
- [`docs/PRD.md`](docs/PRD.md) — product scope, workflows, acceptance criteria
- [`docs/architecture.md`](docs/architecture.md) — modules, interfaces, and
  open decisions (with [`docs/architecture-principles.md`](docs/architecture-principles.md))
- [`docs/writing-a-provider.md`](docs/writing-a-provider.md) — adding a board
  house (strategy + adapter, PCBWay as the reference)
- [`docs/api-reference.md`](docs/api-reference.md) — the JLCPCB OpenAPI contract
- [`docs/fusion-notes.md`](docs/fusion-notes.md) — Fusion HTTP integration
  (handshake, reads, writes, legacy WSL2 networking)
- [`docs/adr/`](docs/adr/) — architecture decision records

## License

Proprietary. The vision calls for an eventual community-extensible
architecture, but the repository is not open source unless the license is
explicitly changed.
