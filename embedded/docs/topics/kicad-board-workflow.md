---
title: KiCad board workflow: layout, sync with the Windows copy, freeze on order, JLCPCB pre-order checks
date: 2026-12-07
tags: kicad,jlcpcb,pcba,process,hardware
---

# KiCad board workflow

How a PCB lives in a project repo under `embedded/`, from first schematic to a JLCPCB order. The
tools are in [`embedded/toolchain/kicad/`](../../toolchain/kicad/). KiCad runs on Windows and is
driven from WSL (`kicad-cli.exe`, and KiCad's own `python.exe` for pcbnew); see
[`embedded/toolchain/README.md`](../../toolchain/README.md).

## Layout

```
<project>/hardware/
  README.md                  index: every board, its source, whether it was ordered
  .gitignore                 KiCad's per-user and scratch files (below)
  <family>/                  one product: the thing the boards are versions of
    <board>/                 one design, e.g. widget, widget_v2
    <board>_v2/
    perfboard_<name>/        a hand-wired build (perfboard-layout skill); no KiCad, no Windows copy
    photos/                  build photos shared by the family's boards
```

- `hardware/<family>/<board>` mirrors `Documents\KiCad\projects\<family>\<board>` on Windows: same
  names, so either side finds the other.
- A board that grows a dedicated module (a sensor front end, a power stage) gets its own family
  when it will be ordered on its own; until then it is part of its board.
- Firmware and source code stay outside `hardware/`.
- `hardware/.gitignore`: `*.kicad_prl`, `*.lck`, `~*`, `*-backups/`, `_autosave-*`,
  `#auto_saved_files#`, `fp-info-cache`, `.history/`.

## The board README

Every KiCad board folder has a `README.md` whose frontmatter drives the sync script:

```yaml
---
kicad-windows: <family>/<board>        # its folder under Documents\KiCad\projects
source: generator                      # or kicad-gui: which copy is edited
ordered: 2026-12-06                    # or no; set when the order is placed
sync-ignore: *.net, test_drc.*         # optional: file globs never synced
---
```

Below the frontmatter: what the board is, its status, how to build it, and, once ordered, an
**Ordering** section (date, quantity, cost, every fix made in the JLC preview).

## Source of truth

- **generator:** a script in the board's `gen/` folder writes the schematic, board, rules and fab
  outputs (`python3 gen/build.py`). The Windows copy is output only: open it to look, never to
  edit. A rebuild must be deterministic: unchanged sources give a byte-identical board file.
- **kicad-gui:** the board is edited in KiCad on Windows. The repo holds snapshots, taken with the
  sync script, and the README.

Generator gotchas:
- pcbnew's `SaveBoard(path, board)` also rewrites the `.kicad_pro` beside it. Pass
  `SaveBoard(path, board, True)` (skip the settings) unless the project file is meant to change.
- A `.kicad_pro` copied from a template keeps the template's root sheet under
  `schematic.top_level_sheets`. KiCad fixes it silently when the project is opened, and the
  difference then shows as a sync conflict. Write the board's own schematic name there.

## Sync

```bash
T=<workspace>/embedded/toolchain/kicad
python3 $T/kicad_sync.py status <family>/*/     # from hardware/: what changed, on which side
python3 $T/kicad_sync.py sync <family>/<board>/
```

- Design and fab files go from the source side to the other side; `*.md` always goes repo →
  Windows.
- A file is copied only if its destination is unchanged since the last sync. Anything else is a
  conflict and is not written: look at both copies, then `--force`. The first sync of a board has
  no history, so every difference is a conflict.
- Nothing is written while KiCad has the project open (its `*.lck` files): close it first.
- Nothing is deleted. Files on only one side are listed.
- Sync history is per machine, in `~/.local/state/kicad-sync/`.
- Renders and PDFs are regenerated on both sides. When one is a conflict, compare file dates
  against the design file it was made from, and keep the one made after the last design change.

## Freeze on order

Once a board is ordered, its folder is frozen: it is the record of what was made.

- Set `ordered:` in the README and fill in its Ordering section: date, quantity, quoted cost, and
  every correction made in the JLC preview, as seen.
- Commit the board as ordered, then sync it to Windows.
- Changes after that go in a new folder `<board>_v<N+1>`: copy the folder, rename the KiCad files,
  set `ordered: no`. The frozen board is never edited again, apart from its README (build notes,
  test results).
- For a generator board, a rebuild of the frozen folder must not change its board or fab files. If
  it does (a tool upgrade, a generator fix), keep the committed outputs and say why in the commit.

## Pre-order checklist (JLCPCB assembly)

1. DRC: 0 violations and 0 unconnected items; schematic parity clean. ERC reviewed. A custom
   `.kicad_dru` with a unitless number is dropped silently by `kicad-cli`: check that its rules
   actually fired.
2. BOM: every placed part has an LCSC number, in stock for the quantity. Open each LCSC listing:
   the chip it ships can differ from the part named in the listing.
3. Print the 1:1 fit-check PDF and set the real connectors and modules on it.
4. Gerbers and drill from the committed board. CPL from `jlc_cpl.py` (below), so JLC's known
   rotation and offset errors arrive already fixed.
5. Upload. In the placement preview, top side, take a screenshot with the whole board in view,
   then run `jlc_preview_check.py` on it (below). Fix every FLAG, look at every CHECK, and look at
   the annotated image for parts whose leads sit off their pads.
6. Record every correction made in the preview in the board README. When a correction fixes a
   default (the preview before any hand fixes), also add it to `jlc_corrections.csv`.
7. Order, then freeze the board (above).

## Preview check

```bash
python3 $T/jlc_preview_check.py <board>.kicad_pcb <screenshot>.png [--out=DIR] [--bbox=x0,y0,x1,y1]
```

It finds the board in the screenshot by its green solder mask, puts KiCad's pads on it, and reads
JLC's purple markers:
- parts with 3 or more pin numbers: JLC's purple dot (its model's pin 1) must sit by KiCad's pad 1;
- 2-pin diodes and LEDs (`D*`, `LED*`): JLC's purple "−" marks the cathode and "+" the anode;
  KiCad's pad 1 is the cathode. A grey band on the body is the cathode too, and KiCad marks the
  cathode end by closing the silk outline.

It reports OK, FLAG (wrong: fix it) or CHECK (couldn't tell: look), and writes
`preview_check.png`, with each pin 1 circled and each part boxed in its verdict's colour. Exit code 1
if anything is FLAG. It does not check positions. Parts with no pad 1 (USB-C), and parts whose dot
it can't find within 2.5 mm of their pads (some modules, or a part placed far off), come out as
CHECK.

If the board isn't found, or the warning says its shape doesn't match the PCB, give `--bbox` with
the board's pixel corners. Tested on four screenshots from two boards, before and after hand fixes:
it flagged 27 of the 28 wrong parts found by eye (the 28th, a SOT-223 whose dot sat 6.7 mm off,
came out CHECK), and nothing on the two corrected previews.

## Corrections table

```bash
python3 $T/jlc_cpl.py <board>.kicad_pcb <bom>.csv <out_cpl>.csv [--origin=aux|page]
```

- `jlc_cpl.py` writes the CPL from KiCad's position export (top side, the BOM's parts only) and
  applies `jlc_corrections.csv`.
- `--origin` must match the Gerbers: `aux` (the drill/place file origin) or `page`.
- Each row of `jlc_corrections.csv` matches an LCSC part number on any footprint. A row without one
  matches a footprint.
  - `rotate_cw` is the turn the part needed, clockwise as seen in the top view.
  - `dx`/`dy` is the move it needed, in mm, in the footprint's own axes (x right, y down, at
    rotation 0). A different footprint for the same part can have different axes.
  - `evidence` says which preview showed it and when.
- ⚠ unverified: which way JLC's rotation numbers turn. `jlc_cpl.py` assumes counter-clockwise
  positive, like KiCad (`JLC_CCW`). The first order placed with a corrected CPL settles it: if the
  corrected parts come out turned the wrong way in the preview, flip `JLC_CCW` and note it in the
  script.
- Only add rows from a preview you saw, with the date. Offsets read off a screenshot are
  approximate, so always run the preview check as well.

Known JLC placement errors, and how to read the markers:
[the JLC placement preview note](../notes/jlcpcb-placement-preview-kicad-10-footprints-that-came-out-r.md).
