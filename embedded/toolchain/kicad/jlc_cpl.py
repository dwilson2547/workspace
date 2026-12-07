#!/usr/bin/env python3
"""Write a JLCPCB placement file (CPL) from a KiCad board, with JLC's known corrections applied.

    jlc_cpl.py <board.kicad_pcb> <bom.csv> <out_cpl.csv> [--origin=aux|page]

<bom.csv> is the JLCPCB BOM (columns Designator and LCSC Part #): only its parts are placed, and
the run fails if one of them isn't on the board. --origin must match the Gerbers: aux (KiCad's
drill/place file origin, the default) or page.

Corrections come from jlc_corrections.csv beside this script: a row with an LCSC part number
matches that part on any footprint (its footprint column says where it was seen), a row without
one matches the footprint. Columns:
- rotate_cw: degrees the part had to be turned clockwise in JLC's top-view preview;
- dx, dy: mm the part had to move, in the footprint's own axes at rotation 0 (KiCad's: x right,
  y down). A different footprint for the same part can have different axes: check the preview.
Add a row only from a preview you saw corrected, with the date in its evidence column.
JLC_CCW below says which way JLC's rotation numbers turn. It is not verified yet: if parts
corrected by rotate_cw come out turned the wrong way in the preview, flip it and record that
here. Always check the preview (jlc_preview_check.py) before paying.

$KICAD_CLI: kicad-cli, default "/mnt/c/Program Files/KiCad/10.0/bin/kicad-cli.exe".
"""

import csv
import math
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
KICAD_CLI = os.environ.get("KICAD_CLI", "/mnt/c/Program Files/KiCad/10.0/bin/kicad-cli.exe")
JLC_CCW = True   # ⚠ unverified: JLC's rotation assumed counter-clockwise-positive, like KiCad's


def winpath(p):
    if not KICAD_CLI.lower().endswith(".exe"):
        return p
    return subprocess.run(["wslpath", "-w", p], capture_output=True, text=True, check=True).stdout.strip()


def positions(pcb, origin):
    out = os.path.join(tempfile.mkdtemp(prefix="jlc_cpl_"), "pos.csv")
    cmd = [KICAD_CLI, "pcb", "export", "pos", "--side", "front", "--format", "csv", "--units", "mm",
           "--exclude-dnp", "-o", winpath(out), winpath(os.path.abspath(pcb))]
    if origin == "aux":
        cmd.insert(-3, "--use-drill-file-origin")
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode or not os.path.exists(out):
        sys.exit(f"kicad-cli pos export failed:\n{r.stdout}{r.stderr}")
    return list(csv.DictReader(open(out, encoding="utf-8")))


def corrections():
    rows = list(csv.DictReader(open(os.path.join(HERE, "jlc_corrections.csv"), encoding="utf-8")))
    by_lcsc = {r["lcsc"]: r for r in rows if r["lcsc"]}
    by_fp = {r["footprint"]: r for r in rows if r["footprint"] and not r["lcsc"]}
    return by_lcsc, by_fp


def main(argv):
    args = [a for a in argv if not a.startswith("--")]
    opts = dict(a[2:].split("=", 1) for a in argv if a.startswith("--") and "=" in a)
    if len(args) != 3:
        sys.exit(__doc__)
    pcb, bom, out = args
    origin = opts.get("origin", "aux")
    lcsc = {}
    for row in csv.DictReader(open(bom, encoding="utf-8-sig")):
        for ref in row["Designator"].split(","):
            if ref.strip():
                lcsc[ref.strip()] = row.get("LCSC Part #", "").strip()
    pos = {r["Ref"]: r for r in positions(pcb, origin)}
    missing = sorted(set(lcsc) - set(pos))
    if missing:
        sys.exit(f"BOM parts not on the board's top side: {', '.join(missing)}")
    by_lcsc, by_fp = corrections()
    rows, applied = [], []
    for ref in sorted(lcsc, key=lambda r: (r.rstrip("0123456789"), int("0" + r[len(r.rstrip("0123456789")):]))):
        p = pos[ref]
        x, y, rot = float(p["PosX"]), float(p["PosY"]), float(p["Rot"])
        fix = by_lcsc.get(lcsc[ref]) or by_fp.get(p["Package"])
        if fix:
            cw = float(fix["rotate_cw"] or 0)
            dx, dy = float(fix["dx"] or 0), float(fix["dy"] or 0)
            t = math.radians(rot)   # footprint axes -> board (KiCad: y down, rotation counter-clockwise)
            bdx, bdy = dx * math.cos(t) + dy * math.sin(t), -dx * math.sin(t) + dy * math.cos(t)
            x, y = x + bdx, y - bdy  # the pos file's y points up
            rot = rot - cw if JLC_CCW else rot + cw
            applied.append(f"{ref} ({fix['lcsc'] or fix['footprint']}): turn {cw:g} cw, move {dx:g},{dy:g} mm")
        rows.append([ref, f"{x:.4f}mm", f"{y:.4f}mm", "Top", f"{rot % 360:g}"])
    with open(out, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["Designator", "Mid X", "Mid Y", "Layer", "Rotation"])
        w.writerows(rows)
    print(f"{out}: {len(rows)} parts, {len(applied)} corrected")
    for a in applied:
        print("  ", a)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
