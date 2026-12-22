#!/usr/bin/env python3
"""Find sheep and the wolf in a 720-wide 抓一只羊 frame. Return body centers."""
import argparse
import json
from pathlib import Path

import numpy as np
from PIL import Image

from gridmodel import X0, Y0, PITCH, COLS, ROWS

# Crops from the reference frame, one per direction and wool color, plus wolf.
# Keep vertical sprites separate: the game draws more face on down-facing sheep.
EXAMPLES = [
    ('L', 357, 476), ('R', 357, 846), ('U', 380, 545), ('D', 611, 916),
    ('L', 450, 661), ('R', 218, 615), ('U', 334, 1054), ('D', 288, 498),
    ('X', 334, 684),
]


def pixels(path):
    with Image.open(path) as image:
        return np.asarray(image.convert('RGB'), dtype=np.int16)


REFERENCE = pixels(Path(__file__).with_name('f5.jpg'))


# Horizontal special sheep observed on level 8. Ignore changing timer digits.
SPECIAL = [
    ("R", pixels(Path(__file__).with_name("rocket.png"))),
    ("L", pixels(Path(__file__).with_name("number.png"))),
]


DIGITS = [pixels(Path(__file__).with_name(f"digit{i}.png")) for i in (1, 2)]
DIGITS.append(SPECIAL[1][1][9:32, 36:57])


def counter(frame, x, y):
    errors = [min(np.abs(frame[y-11+j:y+12+j, x-4+i:x+17+i] - digit).mean()
                  for i in range(-2, 3) for j in range(-2, 3)) for digit in DIGITS]
    return int(np.argmin(errors)) + 1 if min(errors) < 18 else 0


def match_error(frame, x, y, dx, dy, template):
    patches = frame[y[:, None] + dy, x[:, None] + dx]
    # Limit the influence of blinking eyes, anger marks and partial glove occlusion.
    return np.abs(patches - template).clip(max=55).mean(axis=(1, 2))


def detect(img_path):
    return detect_frame(pixels(img_path))


def detect_frame(frame):
    if frame.shape[1] != 720 or frame.shape[0] < 1245:
        raise ValueError('Expected a 720-wide frame containing the full board')
    candidates = []
    templates = [(d, REFERENCE, x, y) for d, x, y in EXAMPLES]
    templates.extend((d, sprite, 40, 20) for d, sprite in SPECIAL)
    for direction, source, cx, cy in templates:
        horizontal = direction in 'LR'
        # Sample the interior and the outline, skipping corners occupied by neighbors.
        along, across = np.mgrid[-40:41:5, -20:21:5]
        inside = (abs(along) + abs(across) <= 52)
        dy, dx = along[inside], across[inside]
        if horizontal:
            dy, dx = dx, dy
        if source is not REFERENCE:
            digits = (abs(dx - (0 if direction == "R" else 7)) < 19) & (abs(dy) < 13)
            dy, dx = dy[~digits], dx[~digits]
        template = source[cy + dy, cx + dx]
        # Sample legal half-cell centers directly, including the outermost row.
        cols = np.arange(COLS.start, COLS.stop - 1) + 0.5 if horizontal else np.array(COLS)
        rows = np.array(ROWS) if horizontal else np.arange(ROWS.start, ROWS.stop - 1) + 0.5
        xs = np.rint(X0 + cols * PITCH).astype(int)
        ys = np.rint(Y0 + rows * PITCH).astype(int)
        x, y = np.meshgrid(xs, ys)
        x, y = x.ravel(), y.ravel()
        # Refine grid predictions at single-pixel resolution.
        keep = match_error(frame, x, y, dx, dy, template) < 30
        ox, oy = np.mgrid[-2:3, -2:3]
        x = (x[keep, None] + ox.ravel()).ravel()
        y = (y[keep, None] + oy.ravel()).ravel()
        errors = match_error(frame, x, y, dx, dy, template)
        for index in np.flatnonzero(errors < 16):
            candidates.append((errors[index], int(x[index]), int(y[index]), direction, source is not REFERENCE))

    # Adjacent pieces are at least one square (~46 px) apart on one axis.
    pieces = []
    for error, x, y, direction, special in sorted(candidates):
        if any(abs(x - p['x']) < 32 and abs(y - p['y']) < 32 for p in pieces):
            continue
        piece = dict(x=x, y=y, d=direction)
        if special:
            piece["special"] = "rocket" if direction == "R" else "counter"
            if direction == "L":
                piece["remaining"] = counter(frame, x, y)
        pieces.append(piece)
    return sorted(pieces, key=lambda p: (p['y'], p['x']))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('frame')
    print(json.dumps(detect(parser.parse_args().frame)))
