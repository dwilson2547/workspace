"""Dump a board's outline, footprints and pads to JSON. Runs under KiCad's own Python (pcbnew).

    <kicad python> kicad_board_dump.py <board.kicad_pcb> <out.json>

Coordinates are KiCad's, in mm (y down). Used by jlc_preview_check.py, which runs it for you.
"""

import json
import sys

import pcbnew


def main(pcb, out):
    board = pcbnew.LoadBoard(pcb)
    mm = pcbnew.ToMM
    edge = board.GetBoardEdgesBoundingBox()
    fps = []
    for fp in board.GetFootprints():
        court = fp.GetCourtyard(pcbnew.F_CrtYd if fp.GetLayer() == pcbnew.F_Cu else pcbnew.B_CrtYd)
        box = court.BBox() if court.OutlineCount() else fp.GetBoundingBox(False)
        fps.append({
            "ref": fp.GetReference(), "value": fp.GetValue(),
            "footprint": str(fp.GetFPID().GetUniStringLibItemName()),
            "x": mm(fp.GetPosition().x), "y": mm(fp.GetPosition().y),
            "rot": fp.GetOrientationDegrees(), "side": "top" if fp.GetLayer() == pcbnew.F_Cu else "bottom",
            "court": [mm(box.GetLeft()), mm(box.GetTop()), mm(box.GetRight()), mm(box.GetBottom())],
            "pads": [{"num": p.GetNumber(), "x": mm(p.GetPosition().x), "y": mm(p.GetPosition().y),
                      "net": p.GetNetname()} for p in fp.Pads()],
        })
    json.dump({"edge": [mm(edge.GetLeft()), mm(edge.GetTop()), mm(edge.GetRight()), mm(edge.GetBottom())],
               "footprints": fps}, open(out, "w"), indent=1)


if __name__ == "__main__":
    main(*sys.argv[1:3])
