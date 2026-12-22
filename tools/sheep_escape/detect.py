#!/usr/bin/env python3
"""Detect sheep positions + facing in a 抓一只羊 frame (720x1574 jpeg).

Method:
1. find dark blobs (eyes) inside the board area
2. pair nearby eye-blobs -> one sheep head per pair; pair axis perpendicular to body
3. facing = direction from body centroid (pink/white/grey pixels near head) toward eyes
4. wolf (grey body) tagged X; sheep tagged with facing L/R/U/D

Outputs solver.py-compatible JSON on stdout. --debug writes an annotated png.
"""
import json
import sys
from collections import deque

import numpy as np
from PIL import Image, ImageDraw

# board area in 720-wide frame coords
BOARD = (60, 395, 645, 1245)


def blobs(mask):
    """connected components of a boolean numpy array -> list of (n, ys, xs)"""
    h, w = mask.shape
    visited = np.zeros_like(mask, dtype=bool)
    out = []
    ys_all, xs_all = np.nonzero(mask)
    seeds = set(zip(ys_all.tolist(), xs_all.tolist()))
    for sy, sx in zip(ys_all.tolist(), xs_all.tolist()):
        if visited[sy, sx]:
            continue
        q = deque([(sy, sx)])
        visited[sy, sx] = True
        ys, xs = [], []
        while q:
            y, x = q.popleft()
            ys.append(y)
            xs.append(x)
            for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                ny, nx = y + dy, x + dx
                if 0 <= ny < h and 0 <= nx < w and mask[ny, nx] and not visited[ny, nx]:
                    visited[ny, nx] = True
                    q.append((ny, nx))
        out.append((len(ys), np.array(ys), np.array(xs)))
    return out


def detect(img_path):
    im = np.asarray(Image.open(img_path).convert("RGB")).astype(int)
    x0, y0, x1, y1 = BOARD
    bd = im[y0:y1, x0:x1]
    r, g, b = bd[:, :, 0], bd[:, :, 1], bd[:, :, 2]

    dark = (r < 110) & (g < 110) & (b < 110)
    # body masks
    pink = (r > 200) & (r - g > 40) & (b - g > 10)
    white = (r > 215) & (g > 215) & (b > 205) & ((np.maximum.reduce([r, g, b]) - np.minimum.reduce([r, g, b])) < 28)
    grey = (r > 90) & (r < 175) & (abs(r - g) < 25) & (abs(g - b) < 25) & ~dark
    body = pink | white | grey

    eyes = []
    for n, ys, xs in blobs(dark):
        if 4 <= n <= 120:
            eyes.append((float(ys.mean()), float(xs.mean()), n))

    # greedy pair eyes: pairs are 8-32px apart
    used = [False] * len(eyes)
    pairs = []
    for i in range(len(eyes)):
        if used[i]:
            continue
        best, bd_ = -1, 1e9
        for j in range(i + 1, len(eyes)):
            if used[j]:
                continue
            d = ((eyes[i][0] - eyes[j][0]) ** 2 + (eyes[i][1] - eyes[j][1]) ** 2) ** 0.5
            if 8 <= d <= 34 and d < bd_:
                best, bd_ = j, d
        if best >= 0:
            used[i] = used[best] = True
            pairs.append((eyes[i], eyes[best]))

    sheep = []
    H, W = body.shape
    for e1, e2 in pairs:
        cy = (e1[0] + e2[0]) / 2
        cx = (e1[1] + e2[1]) / 2
        dx = abs(e1[1] - e2[1])
        dy = abs(e1[0] - e2[0])
        # window around head
        wy0, wy1 = max(0, int(cy) - 50), min(H, int(cy) + 50)
        wx0, wx1 = max(0, int(cx) - 50), min(W, int(cx) + 50)
        win = body[wy0:wy1, wx0:wx1]
        ys, xs = np.nonzero(win)
        if len(ys) < 30:
            continue
        is_grey = grey[wy0:wy1, wx0:wx1][ys, xs].mean() > 0.75
        if dx >= dy:  # eyes side-by-side horizontally -> vertical body -> U/D
            bc = ys.mean() + wy0
            d = "U" if cy < bc else "D"
        else:  # vertical pair -> horizontal body -> L/R
            bc = xs.mean() + wx0
            d = "L" if cx < bc else "R"
        sheep.append({
            "x": round(cx + x0), "y": round(cy + y0),
            "d": "X" if is_grey else d,
        })
    return sheep


def main():
    sheep = detect(sys.argv[1])
    if "--debug" in sys.argv:
        im = Image.open(sys.argv[1]).convert("RGB")
        dr = ImageDraw.Draw(im)
        for s in sheep:
            dr.ellipse([s["x"] - 8, s["y"] - 8, s["x"] + 8, s["y"] + 8], outline=(255, 0, 0) if s["d"] == "X" else (0, 0, 255), width=3)
            dr.text((s["x"] + 8, s["y"] - 8), s["d"], fill=(255, 0, 0))
        im.save("/tmp/sheep_debug.png")
    print(json.dumps(sheep))


if __name__ == "__main__":
    main()
