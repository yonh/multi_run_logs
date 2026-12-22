#!/usr/bin/env python3
"""Autoplay loop for 抓一只羊: frame -> detect -> solve -> batch tap, repeat.

usage: python3 play.py <device_id> [rounds]
"""
import json
import subprocess
import sys
import time
import urllib.request

sys.path.insert(0, "/Users/yonh/workspaces/flutter/multi_run_logs/tools/sheep_escape")
from detect import blobs, BOARD  # noqa: E402
from facedetect import detect as fd_detect  # noqa: E402

import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402

BASE = "http://localhost:8080/api/v1/devices"
SCALE = 1080.0 / 720.0
CELL = 57.0


def api(method, path, payload=None):
    url = BASE + path
    data = json.dumps(payload).encode() if payload else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.read()
    except Exception as e:
        print("api err", e, file=sys.stderr)
        return None


def fetch_frame(dev, path="/tmp/realme_frame.jpg"):
    data = api("GET", f"/{dev}/frame")
    if data and len(data) > 1000:
        open(path, "wb").write(data)
        return True
    return False


def detect2(img_path):
    im = np.asarray(Image.open(img_path).convert("RGB")).astype(int)
    x0, y0, x1, y1 = BOARD
    bd = im[y0:y1, x0:x1]
    r, g, b = bd[:, :, 0], bd[:, :, 1], bd[:, :, 2]
    eye = (r < 170) & (g < 130) & (b < 120) & (r - g > 25) & (r - b > 25)
    pink = (r > 200) & (r - g > 40) & (b - g > 10)
    white = (r > 215) & (g > 215) & (b > 205)
    grey = (r > 90) & (r < 175) & (abs(r - g) < 25) & (abs(g - b) < 25) & ~eye
    body = pink | white | grey
    cands = []
    for n, ys, xs in blobs(eye):
        w = xs.max() - xs.min() + 1
        h = ys.max() - ys.min() + 1
        if 10 <= n <= 30 and w <= 8 and h <= 8:
            cands.append((ys.mean(), xs.mean()))
    used = [False] * len(cands)
    pairs = []
    for i in range(len(cands)):
        if used[i]:
            continue
        best, bd_ = -1, 1e9
        for j in range(i + 1, len(cands)):
            if used[j]:
                continue
            d = ((cands[i][0] - cands[j][0]) ** 2 + (cands[i][1] - cands[j][1]) ** 2) ** .5
            if 8 <= d <= 26 and d < bd_:
                best, bd_ = j, d
        if best >= 0:
            used[i] = used[best] = True
            pairs.append((cands[i], cands[best]))
    H, W = body.shape
    heads = []
    for e1, e2 in pairs:
        cy, cx = (e1[0] + e2[0]) / 2, (e1[1] + e2[1]) / 2
        dx = abs(e1[1] - e2[1])
        dy = abs(e1[0] - e2[0])
        wy0, wy1 = max(0, int(cy) - 50), min(H, int(cy) + 50)
        wx0, wx1 = max(0, int(cx) - 50), min(W, int(cx) + 50)
        win = body[wy0:wy1, wx0:wx1]
        ys, xs = np.nonzero(win)
        if len(ys) < 30:
            continue
        is_grey = grey[wy0:wy1, wx0:wx1][ys, xs].mean() > 0.75
        if dx >= dy:
            bc = ys.mean() + wy0
            d = "U" if cy < bc else "D"
        else:
            bc = xs.mean() + wx0
            d = "L" if cx < bc else "R"
        heads.append({"x": cx + x0, "y": cy + y0, "d": "X" if is_grey else d,
                      "mass": len(ys)})
    heads.sort(key=lambda h: -h["mass"])
    kept = []
    for h in heads:
        if all((h["x"] - k["x"]) ** 2 + (h["y"] - k["y"]) ** 2 > 30 ** 2 for k in kept):
            kept.append(h)
    return kept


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
            if dx:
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



def hint_circle(img_path):
    """detect the yellow hint ellipse inside board; return (x,y) img coords or None"""
    im = np.asarray(Image.open(img_path).convert("RGB")).astype(int)
    x0, y0, x1, y1 = BOARD
    bd = im[y0:y1, x0:x1]
    r, g, b = bd[:, :, 0], bd[:, :, 1], bd[:, :, 2]
    yellow = (r > 220) & (g > 190) & (b < 100) & (r - b > 130) & (g - b > 100)
    # dilate ~9px to merge ring fragments (scipy-free)
    dil = yellow.copy()
    for _ in range(5):
        d2 = dil.copy()
        d2[1:, :] |= dil[:-1, :]
        d2[:-1, :] |= dil[1:, :]
        d2[:, 1:] |= dil[:, :-1]
        d2[:, :-1] |= dil[:, 1:]
        dil = d2
    best = None
    for n, ys, xs in blobs(dil):
        if n < 400:
            continue
        w = xs.max() - xs.min() + 1
        h = ys.max() - ys.min() + 1
        fill = n / (w * h)
        # ring after dilation: wide ellipse w>70, hollow fill low; chick: compact dense
        if w > 70 and w / max(h, 1) > 1.15 and fill < 0.55:
            # centroid of ORIGINAL yellow pixels inside bbox, not dilated mass
            xb0, xb1 = xs.min(), xs.max() + 1
            yb0, yb1 = ys.min(), ys.max() + 1
            sub = yellow[yb0:yb1, xb0:xb1]
            sy, sx = np.nonzero(sub)
            if len(sy) < 30:
                continue
            cy, cx = sy.mean() + yb0 + y0, sx.mean() + xb0 + x0
            if best is None or n > best[0]:
                best = (n, cx, cy, w, h, fill)
    if best:
        return {"x": best[1], "y": best[2], "w": best[3], "h": best[4], "fill": best[5]}
    return None



def detect_hand(img_path):
    """white glove = huge pure-white blob in board; returns (x,y) img or None"""
    im = np.asarray(Image.open(img_path).convert("RGB")).astype(int)
    x0, y0, x1, y1 = BOARD
    bd = im[y0:y1, x0:x1]
    r, g, b = bd[:, :, 0], bd[:, :, 1], bd[:, :, 2]
    pw = (r > 246) & (g > 246) & (b > 246)
    for n, ys, xs in blobs(pw):
        if n > 600:
            return (float(xs.mean() + x0), float(ys.mean() + y0), n)
    return None


def yellow_cluster(img_path, anchor=None):
    """centroid of small yellow fragments (ring pieces), excluding chick-like dense blob"""
    im = np.asarray(Image.open(img_path).convert("RGB")).astype(int)
    x0, y0, x1, y1 = BOARD
    bd = im[y0:y1, x0:x1]
    r, g, b = bd[:, :, 0], bd[:, :, 1], bd[:, :, 2]
    yellow = (r > 220) & (g > 190) & (b < 100) & (r - b > 130) & (g - b > 100)
    frags = []
    for n, ys, xs in blobs(yellow):
        w = xs.max() - xs.min() + 1
        h = ys.max() - ys.min() + 1
        fill = n / (w * h)
        if n >= 300 and fill > 0.45 and w < 50:
            continue  # chick
        if n < 8:
            continue
        frags.extend(zip(ys.tolist(), xs.tolist()))
    if len(frags) < 25:
        return None
    ys = np.array([f[0] + y0 for f in frags], dtype=float)
    xs = np.array([f[1] + x0 for f in frags], dtype=float)
    if anchor is not None:
        d2 = (xs - anchor[0]) ** 2 + (ys - anchor[1]) ** 2
        keep = d2 < 130 ** 2
        if keep.sum() < 15:
            return None
        xs, ys = xs[keep], ys[keep]
    return (float(xs.mean()), float(ys.mean()))



# grid geometry measured from checkerboard (f14)
GRID_X0, GRID_Y0, GRID_PITCH = 79.0, 453.0, 46.3


def snap(v, origin):
    return int(round((v - origin) / GRID_PITCH))


def chick_cells(img_path):
    """yellow chicks are compact dense vivid-yellow blobs; returns img coords list"""
    im = np.asarray(Image.open(img_path).convert("RGB")).astype(int)
    x0, y0, x1, y1 = BOARD
    bd = im[y0:y1, x0:x1]
    r, g, b = bd[:, :, 0], bd[:, :, 1], bd[:, :, 2]
    yellow = (r > 220) & (g > 190) & (b < 100) & (r - b > 130) & (g - b > 100)
    out = []
    for n, ys, xs in blobs(yellow):
        w = xs.max() - xs.min() + 1
        h = ys.max() - ys.min() + 1
        fill = n / (w * h)
        if n >= 200 and fill > 0.4 and w < 55:
            out.append({"x": float(xs.mean() + x0), "y": float(ys.mean() + y0), "d": "X"})
    return out


def solve_grid(pieces):
    """snap to grid; a sheep is free iff no piece in the row/col ahead. returns free list with cell-center img coords"""
    grid = {}
    for p in pieces:
        c, r_ = snap(p["x"] - GRID_X0 + GRID_PITCH / 2, 0), None
        col = int(round((p["x"] - (GRID_X0 + GRID_PITCH / 2)) / GRID_PITCH))
        row = int(round((p["y"] - (GRID_Y0 + GRID_PITCH / 2)) / GRID_PITCH))
        grid.setdefault((col, row), p)
    free = []
    for (col, row), p in grid.items():
        if p["d"] == "X":
            continue
        dc, dr = {"L": (-1, 0), "R": (1, 0), "U": (0, -1), "D": (0, 1)}[p["d"]]
        blocked = False
        for (c2, r2), o in grid.items():
            if (c2, r2) == (col, row):
                continue
            if dc and r2 == row and (c2 - col) * dc > 0:
                blocked = True
                break
            if dr and c2 == col and (r2 - row) * dr > 0:
                blocked = True
                break
        if not blocked:
            cx = GRID_X0 + GRID_PITCH / 2 + col * GRID_PITCH
            cy = GRID_Y0 + GRID_PITCH / 2 + row * GRID_PITCH
            free.append({"x": cx, "y": cy, "d": p["d"], "col": col, "row": row})
    return free


def popup_detected(img_path):
    """reward popup = large cream card over center board"""
    im = np.asarray(Image.open(img_path).convert("RGB")).astype(int)
    reg = im[700:860, 250:470].reshape(-1, 3)
    cream = ((reg[:, 0] > 230) & (reg[:, 1] > 220) & (reg[:, 2] > 200)).mean()
    return cream > 0.5


def main():
    dev = sys.argv[1]
    rounds = int(sys.argv[2]) if len(sys.argv) > 2 else 4
    stuck = 0
    for rd in range(rounds):
        if not fetch_frame(dev):
            print(f"[r{rd}] no frame", flush=True)
            time.sleep(3)
            continue
        if popup_detected("/tmp/realme_frame.jpg"):
            api("POST", f"/{dev}/commands", {"type": "tap", "args": {"x": 542, "y": 1618}})
            print(f"[r{rd}] popup -> claim small", flush=True)
            time.sleep(4)
            continue
        try:
            pieces = fd_detect("/tmp/realme_frame.jpg")
        except Exception as e:
            print(f"[r{rd}] facedetect err {e}", flush=True)
            time.sleep(3)
            continue
        pieces += chick_cells("/tmp/realme_frame.jpg")
        total = sum(1 for p in pieces if p["d"] != "X")
        free = solve_grid(pieces)
        print(f"[r{rd}] {total} sheep, {len(free)} free", flush=True)
        if total < 8:
            # board occluded by something unknown - STOP, don't flail
            print(f"[r{rd}] too few sheep visible ({total}); stopping for safety", flush=True)
            break
        if not free:
            stuck += 1
            print(f"[r{rd}] no free sheep ({stuck})", flush=True)
            if stuck >= 5:
                print("STUCK: no free sheep for 5 rounds, needs shuffle or human", flush=True)
                break
            time.sleep(3)
            continue
        stuck = 0
        for s in free[:4]:
            api("POST", f"/{dev}/commands",
                {"type": "tap", "args": {"x": round(s["x"] * SCALE), "y": round(s["y"] * SCALE)}})
            print(f"[r{rd}] tap img({s['x']},{s['y']}) {s['d']}", flush=True)
            time.sleep(2.5)
        time.sleep(2)
    print("loop done", flush=True)


if __name__ == "__main__":
    main()
