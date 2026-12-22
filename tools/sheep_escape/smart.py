#!/usr/bin/env python3
"""smart-brute player for 抓一只羊.

Invariant: positions of remaining sheep never change (verified empirically).
So: tap untested positions; blacklist failures; on any departure, clear blacklist
(new cascades may free previously-blocked sheep). Re-detect every step for
ground truth. Handle reward popups. Never press key-back, never blind-tap.
"""
import json
import sys
import time

sys.path.insert(0, ".")
import play
from facedetect import detect as fd

DEV = sys.argv[1] if len(sys.argv) > 1 else "be35fb84-7224-492f-bd22-0db1f48ba21b"
FRAME = "/tmp/realme_frame.jpg"


def tap(x, y):
    play.api("POST", f"/{DEV}/commands",
             {"type": "tap", "args": {"x": round(x * 1.5), "y": round(y * 1.5)}})


def pieces_now():
    try:
        return fd(FRAME)
    except Exception:
        return []



def correct_pos(p):
    """face-anchor -> body center correction"""
    x, y = p["x"], p["y"]
    if p["d"] == "L":
        x += 23.15
    elif p["d"] == "R":
        x -= 23.15
    elif p["d"] == "U":
        y += 23.1
    elif p["d"] == "D":
        y -= 23.1
    return x, y



def board_visible():
    """checkerboard present? sample strip across board mid-area"""
    import numpy as np
    from PIL import Image
    img = np.array(Image.open(FRAME).convert("RGB")).astype(int)
    hits = tot = 0
    for y in (700, 850, 1000):
        for x in range(150, 580, 12):
            r, g, b = img[y, x]
            orange = r > 190 and 120 < g < 200 and b < 130
            green = g > 140 and r < 200 and b < 140 and g > r
            if orange or green:
                hits += 1
            tot += 1
    return hits / tot > 0.3

def grid_free_cells(pieces):
    """corrected grid model: set of (col,row,d) theoretically free"""
    cells = {}
    for p in pieces:
        x, y = correct_pos(p)
        col, row = round((x - 102) / 46.3), round((y - 476) / 46.3)
        cells.setdefault((col, row), p["d"])
    out = set()
    for (col, row), d in cells.items():
        if d == "X":
            continue
        dc, dr = {"L": (-1, 0), "R": (1, 0), "U": (0, -1), "D": (0, 1)}[d]
        c, r = col + dc, row + dr
        blocked = False
        while -2 <= c <= 14 and -2 <= r <= 22:
            if (c, r) in cells:
                blocked = True
                break
            c += dc
            r += dr
        if not blocked:
            out.add((col, row))
    return out, cells


def key(p):
    return (round(p["x"] / 8), round(p["y"] / 8))  # 8px buckets tolerate jitter


def main():
    blacklist = set()
    taps = departures = 0
    last_count = None
    last_pos = None
    stuck_clears = 0
    no_board_streak = 0
    for step in range(400):
        if not play.fetch_frame(DEV):
            time.sleep(2)
            continue
        if play.popup_detected(FRAME):
            pop_streak = pop_streak + 1 if 'pop_streak' in dir() else 1
            if pop_streak > 4:
                print(f"[{step}] popup stuck x{pop_streak} - try modal X (960,740)", flush=True)
                play.api("POST", f"/{DEV}/commands", {"type": "tap", "args": {"x": 960, "y": 740}})
                time.sleep(2)
                play.api("POST", f"/{DEV}/commands", {"type": "tap", "args": {"x": 69, "y": 161}})
                time.sleep(3)
                pop_streak = 0
                continue
            play.api("POST", f"/{DEV}/commands", {"type": "tap", "args": {"x": 542, "y": 1618}})
            print(f"[{step}] popup claim", flush=True)
            time.sleep(4)
            continue
        pop_streak = 0
        pieces = pieces_now()
        sheep = [p for p in pieces if p["d"] != "X"]
        if len(sheep) < 3 and not play.popup_detected(FRAME) and not board_visible():
            no_board_streak += 1
            if no_board_streak < 3:
                print(f"[{step}] no board? streak {no_board_streak} - confirming", flush=True)
                time.sleep(3)
                continue
            print(f"[{step}] no board x{no_board_streak} - ad escape", flush=True)
            for ex, ey, wait in ((75, 161, 2.5), (975, 204, 2.5), (542, 1552, 2.5), (321, 1329, 3)):
                play.api("POST", f"/{DEV}/commands", {"type": "tap", "args": {"x": ex, "y": ey}})
                time.sleep(wait)
                if play.fetch_frame(DEV) and board_visible():
                    break
            time.sleep(2)
            continue
        no_board_streak = 0
        cur = {key(p) for p in sheep}
        cascade_rows, cascade_cols = set(), set()
        if last_pos is not None and len(cur) < len(last_pos):
            departures += 1
            gone = last_pos - cur
            for gk in gone:
                # clear blacklist entries in same row (dy<35px=4 buckets) or same col
                gx, gy = gk
                bl2 = set()
                for bk in blacklist:
                    same_row = abs(bk[1] - gy) <= 3
                    same_col = abs(bk[0] - gx) <= 3
                    if not (same_row or same_col):
                        bl2.add(bk)
                    else:
                        cascade_rows.add(gy)
                        cascade_cols.add(gx)
                blacklist = bl2
            print(f"[{step}] departure {sorted(gone)} count {len(last_pos)}->{len(cur)}, bl pruned to {len(blacklist)}", flush=True)
        last_pos = cur
        last_count = len(cur)
        # hint hand priority: if glove visible, tap its target immediately
        hand = play.detect_hand(FRAME)
        if hand:
            yc = play.yellow_cluster(FRAME, anchor=(hand[0], hand[1]))
            if yc:
                tx, ty = yc
            else:
                tx, ty = hand[0] - 68, hand[1] - 49
            tap(tx, ty)
            print(f"[{step}] HINT tap ({tx:.0f},{ty:.0f})", flush=True)
            time.sleep(2.8)
            continue
        todo = [p for p in sheep if key(p) not in blacklist]
        if not todo:
            stuck_clears += 1
            if stuck_clears > 4:
                print(f"[{step}] stuck after {stuck_clears} blacklist clears - stop", flush=True)
                break
            print(f"[{step}] all blacklisted - clearing ({stuck_clears})", flush=True)
            blacklist.clear()
            time.sleep(3)
            continue
        # prefer edge-most untested sheep (more likely free), then others
        free_cells, cells = grid_free_cells(sheep)
        def prio(p):
            x, y = correct_pos(p)
            col, row = round((x - 102) / 46.3), round((y - 476) / 46.3)
            k = key(p)
            in_casc = (k[1] in cascade_rows) or (k[0] in cascade_cols)
            edge = max(p["x"] - 60, 645 - p["x"], p["y"] - 395, 1245 - p["y"])
            gf = 0 if (col, row) in free_cells else 1
            return (gf, 0 if in_casc else 1, -edge)
        todo.sort(key=prio)
        p = todo[0]
        tap(p["x"], p["y"])
        taps += 1
        time.sleep(2.8)
        # optimistic blacklist; cleared on departure
        blacklist.add(key(p))
        print(f"[{step}] tap ({p['x']},{p['y']}){p['d']} sheep={len(cur)} bl={len(blacklist)} dep={departures}", flush=True)
    print(f"done: {taps} taps, {departures} departures", flush=True)


main()
