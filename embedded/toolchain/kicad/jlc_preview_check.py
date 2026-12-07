#!/usr/bin/env python3
"""Check a JLCPCB placement-preview screenshot against the board: pin 1 and diode polarity.

    jlc_preview_check.py <board.kicad_pcb> <screenshot.png> [--out DIR] [--bbox x0,y0,x1,y1]

Take the screenshot from JLC's placement preview, top side, with the whole board in view. The
script finds the board in it (its green solder mask; --bbox gives the board's pixel corners if
that fails), puts KiCad's pads on it, and reads JLC's purple markers:

- parts with 3 or more pin numbers (ICs, transistors, modules, connectors): the purple pin-1 dot
  must sit by KiCad's pad 1;
- diodes and LEDs (D*, LED*): the purple "-" marks the cathode, "+" the anode; KiCad's pad 1 is
  the cathode.

Verdicts: OK, FLAG (wrong), CHECK (couldn't tell: look). Positions are not checked: parts whose
leads sit off their pads (modules, USB-C, u.FL) show only in the annotated image, so always look
at it. Writes <out>/preview_check.png (every checked pin 1 or cathode circled, verdicts by colour)
and prints the report; exit code 1 if anything is FLAG.

Needs Pillow, and KiCad's Python for the pad dump: $KICAD_PYTHON, default
"/mnt/c/Program Files/KiCad/10.0/bin/python.exe" (WSL paths are converted for a .exe).
"""

import json
import math
import os
import subprocess
import sys
import tempfile

from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
KICAD_PYTHON = os.environ.get("KICAD_PYTHON", "/mnt/c/Program Files/KiCad/10.0/bin/python.exe")
COLOUR = {"OK": (40, 200, 60), "FLAG": (255, 40, 40), "CHECK": (255, 200, 0)}


def winpath(p):
    return subprocess.run(["wslpath", "-w", p], capture_output=True, text=True, check=True).stdout.strip()


def dump(pcb):
    out = os.path.join(tempfile.mkdtemp(prefix="jlc_check_"), "board.json")
    args = [os.path.join(HERE, "kicad_board_dump.py"), os.path.abspath(pcb), out]
    if KICAD_PYTHON.lower().endswith(".exe"):
        args = [winpath(a) for a in args]
    r = subprocess.run([KICAD_PYTHON] + args, capture_output=True, text=True)
    if r.returncode or not os.path.exists(out):
        sys.exit(f"pad dump failed:\n{r.stdout}{r.stderr}")
    return json.load(open(out))


def board_box(im):
    """Pixel box of the board: the green solder mask. Each row's first and last green pixel,
    and each column's, taken at a low/high percentile: parts hanging over an edge (connectors,
    module antennas) push some rows inward, but most rows reach the true edge."""
    W, H = im.size
    px = im.load()
    green = [[(lambda p: p[1] > 70 and p[1] > p[0] + 25 and p[1] > p[2] + 20)(px[x, y]) for x in range(W)]
             for y in range(H)]
    firsts, lasts, tops, bottoms = [], [], [], []
    for y in range(H):
        xs = [x for x in range(W) if green[y][x]]
        if len(xs) > W // 4:
            firsts.append(xs[0]); lasts.append(xs[-1])
    for x in range(W):
        ys = [y for y in range(H) if green[y][x]]
        if len(ys) > H // 4:
            tops.append(ys[0]); bottoms.append(ys[-1])
    if not (firsts and tops):
        sys.exit("no green board found in the screenshot: give --bbox x0,y0,x1,y1")
    pct = lambda v, f: sorted(v)[int((len(v) - 1) * f)]
    return pct(firsts, 0.1), pct(tops, 0.1), pct(lasts, 0.9), pct(bottoms, 0.9)


def purple_blobs(im, max_px):
    """Connected patches of JLC's marker purple: (cx, cy, w, h, n)."""
    W, H = im.size
    px = im.load()
    todo = {(x, y) for y in range(H) for x in range(W)
            if px[x, y][0] > 190 and px[x, y][2] > 190 and px[x, y][1] < 110}
    blobs = []
    while todo:
        stack = [todo.pop()]
        pts = []
        while stack:
            x, y = stack.pop()
            pts.append((x, y))
            for n in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
                if n in todo:
                    todo.remove(n)
                    stack.append(n)
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        w, h = max(xs) - min(xs) + 1, max(ys) - min(ys) + 1
        if max(w, h) <= max_px and len(pts) >= 2:   # outlines of a selected part are not markers
            blobs.append((sum(xs) / len(xs), sum(ys) / len(ys), w, h, len(pts)))
    return blobs


def nearest_pad(pads, x, y):
    return min(pads, key=lambda p: math.dist((p["sx"], p["sy"]), (x, y)))


def relevant(fp):
    """Parts with a pin 1 to check: 3 or more pin numbers, or a 2-pin diode or LED."""
    nums = {p["num"] for p in fp["pads"] if p["num"]}
    return len(nums) >= 3 or (len(nums) == 2 and fp["ref"].upper().startswith(("D", "LED")))


def check(fp, ppm):
    """(verdict, detail, marked pad) for one footprint, or None if it has no polarity."""
    nums = {p["num"] for p in fp["pads"] if p["num"]}
    pad1 = [p for p in fp["pads"] if p["num"] == "1"]
    near = fp["blobs"]
    is_diode = fp["ref"].upper().startswith(("D", "LED")) and len(nums) == 2
    if is_diode and pad1:
        marks = []
        for cx, cy, w, h, n in near:
            p = nearest_pad(fp["pads"], cx, cy)
            if math.dist((p["sx"], p["sy"]), (cx, cy)) > 1.0 * ppm:
                continue      # the body's arrow, not a pad's sign
            marks.append(("-" if max(w, h) >= 2 * min(w, h) else "+", p["num"]))
        cathode_ok = [s for s, num in marks if (s == "-") == (num == "1")]
        cathode_bad = [s for s, num in marks if (s == "-") != (num == "1")]
        if cathode_ok and not cathode_bad:
            return "OK", "cathode mark on pad 1", pad1[0]
        if cathode_bad and not cathode_ok:
            return "FLAG", "reversed: JLC's cathode is on pad 2; rotate 180", pad1[0]
        return "CHECK", "no clear +/- marks: compare the band with the cathode (circled)", pad1[0]
    if len(nums) < 3:
        return None
    if not pad1:
        return "CHECK", "no pad 1 (e.g. USB-C): check by eye", None
    if not near:
        return "CHECK", "no purple pin-1 dot found near it", pad1[0]
    best = min(near, key=lambda b: math.dist((nearest_pad(fp["pads"], b[0], b[1])["sx"],
                                              nearest_pad(fp["pads"], b[0], b[1])["sy"]), b[:2]))
    p = nearest_pad(fp["pads"], best[0], best[1])
    if p["num"] == "1":
        return "OK", "pin-1 dot by pad 1", pad1[0]
    off = math.dist((p["sx"], p["sy"]), (pad1[0]["sx"], pad1[0]["sy"])) / ppm
    return "FLAG", f"pin-1 dot by pad {p['num']}, {off:.1f} mm from pad 1", pad1[0]


def main(argv):
    args = [a for a in argv if not a.startswith("--")]
    opts = dict(a[2:].split("=", 1) for a in argv if a.startswith("--") and "=" in a)
    if len(args) != 2:
        sys.exit(__doc__)
    pcb, shot = args
    out = opts.get("out", os.path.dirname(os.path.abspath(shot)))
    data = dump(pcb)
    im = Image.open(shot).convert("RGB")
    bx = tuple(int(v) for v in opts["bbox"].split(",")) if "bbox" in opts else board_box(im)
    e = data["edge"]
    sx, sy = (bx[2] - bx[0]) / (e[2] - e[0]), (bx[3] - bx[1]) / (e[3] - e[1])
    ppm = (sx + sy) / 2
    print(f"board found at pixels {bx}, {sx:.2f} x {sy:.2f} px/mm")
    if abs(sx / sy - 1) > 0.03:
        print("  WARNING: the board's shape in the screenshot doesn't match the PCB: give --bbox")
    S = lambda x, y: (bx[0] + (x - e[0]) * sx, bx[1] + (y - e[1]) * sy)
    blobs = purple_blobs(im, 1.6 * ppm)
    results, checked = [], []
    for fp in data["footprints"]:
        if fp["side"] != "top" or not relevant(fp):
            continue
        for p in fp["pads"]:
            p["sx"], p["sy"] = S(p["x"], p["y"])
        (ax, ay), (bx2, by2) = S(fp["court"][0], fp["court"][1]), S(fp["court"][2], fp["court"][3])
        fp["box"] = (ax, ay, bx2, by2)
        fp["blobs"] = []
        checked.append(fp)
    # each purple marker belongs to the part with the nearest pad, within 2.5 mm (a turned model
    # can put its dot outside the footprint; courtyards can be huge, e.g. antenna keep-outs)
    for b in blobs:
        dist = lambda f: min(math.dist((p["sx"], p["sy"]), b[:2]) for p in f["pads"])
        owner = min(checked, key=dist, default=None)
        if owner and dist(owner) <= 2.5 * ppm:
            owner["blobs"].append(b)
    for fp in checked:
        r = check(fp, ppm)
        if r:
            results.append((fp, *r))
    K = 3
    big = im.resize((im.width * K, im.height * K), Image.LANCZOS)
    g = ImageDraw.Draw(big)
    font = ImageFont.load_default(size=max(14, int(1.4 * ppm * K / 3)))
    for fp, verdict, detail, pad in results:
        c = COLOUR[verdict]
        if pad:
            x, y = pad["sx"] * K, pad["sy"] * K
            g.ellipse([x - 10, y - 10, x + 10, y + 10], outline=(0, 255, 255), width=4)
        x0, y0, x1, y1 = (v * K for v in fp["box"])
        g.rectangle([x0, y0, x1, y1], outline=c, width=3 if verdict != "OK" else 1)
        g.text((x0 + 2, y0 - font.size - 2), f"{fp['ref']} {verdict}", fill=c, font=font)
    path = os.path.join(out, "preview_check.png")
    big.save(path)
    order = {"FLAG": 0, "CHECK": 1, "OK": 2}
    for fp, verdict, detail, _ in sorted(results, key=lambda r: (order[r[1]], r[0]["ref"])):
        print(f"  {verdict:5s} {fp['ref']:6s} {fp['footprint'][:38]:38s} {detail}")
    counts = {v: sum(1 for r in results if r[1] == v) for v in order}
    print(f"{counts['FLAG']} FLAG, {counts['CHECK']} CHECK, {counts['OK']} OK. Annotated: {path}")
    print("Positions aren't checked: look at the image for leads off their pads (modules, USB-C, u.FL).")
    return 1 if counts["FLAG"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
