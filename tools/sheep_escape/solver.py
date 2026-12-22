#!/usr/bin/env python3
"""抓一只羊 / sheep-escape solver.

Input: JSON list of sheep on the board, each {"x": img_x, "y": img_y, "d": "L|R|U|D"}
(img coords = the 720x1574 frame pixels). Special non-sheep blockers (wolf, chick)
use {"x":..,"y":..,"d":"X"} — they block corridors but never exit.

Rule assumed: a sheep can exit iff no other piece lies in the corridor it faces,
from its cell to the board edge.

Output: device coords (img * 1.5) of all free sheep, in a suggested tap order
(exit-clearing order doesn't matter much — freeing can't block others; still we
emit them sorted by distance so closer exits go first).
"""
import json, sys

IMG_W = 720.0
SCALE = 1080.0 / IMG_W  # device px per img px (y ~1.5006, close enough)
CELL = 57.0           # approx cell size in img px; corridor half-width


def free_sheep(pieces):
    out = []
    for s in pieces:
        if s["d"] == "X":
            continue
        dx, dy = {"L": (-1, 0), "R": (1, 0), "U": (0, -1), "D": (0, 1)}[s["d"]]
        blocked = False
        for o in pieces:
            if o is s:
                continue
            rx, ry = o["x"] - s["x"], o["y"] - s["y"]
            if dx:  # horizontal corridor: same row, ahead in x
                if abs(ry) < CELL * 0.62 and rx * dx > CELL * 0.3:
                    blocked = True
                    break
            else:
                if abs(rx) < CELL * 0.62 and ry * dy > CELL * 0.3:
                    blocked = True
                    break
        if not blocked:
            out.append(s)
    return out


def main():
    pieces = json.loads(sys.stdin.read())
    free = free_sheep(pieces)
    if "--json" in sys.argv:
        print(json.dumps(free))
        return
    for s in free:
        print(f'{{"type":"tap","args":{{"x":{round(s["x"]*SCALE)},"y":{round(s["y"]*SCALE)}}}}}  # img({s["x"]},{s["y"]}) faces {s["d"]}')
    print(f"# {len(free)} free / {sum(1 for p in pieces if p['d']!='X')} sheep", file=sys.stderr)


if __name__ == "__main__":
    main()
