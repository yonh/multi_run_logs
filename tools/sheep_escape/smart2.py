#!/usr/bin/env python3
"""Play verified, unobstructed moves on the realme 抓一只羊 board."""
import argparse
from pathlib import Path
import sys
import time

import numpy as np

from facedetect import REFERENCE, detect_frame, pixels
from gridmodel import Board, COLS, ROWS, cell_center, footprint, target
from uifeatures import find_yellow_button

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fast_agent.controller import DeviceController

REALME = "be35fb84-7224-492f-bd22-0db1f48ba21b"
PACKAGE = "com.hnscsj.zyzy"
REWARD = pixels(Path(__file__).with_name("f11.jpg"))


AD_HEADER = pixels(Path(__file__).with_name("ad_header.png"))
AD_EXIT = pixels(Path(__file__).with_name("ad_exit.png"))


def ad_action(image, closed):
    img = np.asarray(image, dtype=np.int16)
    header = img[78:160]
    # Check X strokes and speaker independently; a plain white bar is not enough.
    for scale, action in ((1, "close"), (0.5, "exit")):
        diff = np.abs(header - AD_HEADER * scale)
        if diff[22:55, 40:73].mean() > 12 or diff[:, 628:704].mean() > 12:
            continue
        if action == "close":
            return action
        if closed and np.abs(img[1000:1067, 285:435] - AD_EXIT).mean() < 9:
            return action
    return None


def small_reward_visible(image):
    """Match the actual text, card edge and dimmed game footer, not a yellow pill alone."""
    img = np.asarray(image, dtype=np.int16)
    if img.shape != REWARD.shape:
        return False
    for roi in (np.s_[1065:1101, 300:420], np.s_[565:735, 70:140], np.s_[1450:1510, 330:390]):
        if np.abs(img[roi] - REWARD[roi]).mean() > 10:
            return False
    button = find_yellow_button(img)
    return button is not None and 920 <= button[1] <= 980


def occupied_cells(img):
    """Only a patch of the expected checker color proves a square is empty."""
    occupied = set()
    for r in ROWS:
        for c in COLS:
            x, y = cell_center(c, r)
            # Rounded board corners cut into the outer squares.
            if c in (0, 11) and r in (-1, 16):
                x += 5 if c == 0 else -5
                y += 5 if r == -1 else -5
            patch = img[y-7:y+8:2, x-7:x+8:2]
            color = (193, 178, 85) if (c + r) % 2 else (253, 185, 120)
            if (np.abs(patch - color).max(axis=2) < 30).mean() < 0.75:
                occupied.add((c, r))
    return occupied


def read_board(image):
    img = np.asarray(image, dtype=np.int16)
    if img.shape != REFERENCE.shape:
        raise ValueError(f"Unsupported frame shape {img.shape}")
    # Both fixed game controls dim underneath overlays. Never click them.
    for x, y in ((625, 1470), (330, 1450)):
        roi = np.s_[y:y+60, x:x+60]
        if np.abs(img[roi] - REFERENCE[roi]).mean() > 12:
            return None
    if find_yellow_button(img):
        return None
    return Board(detect_frame(img), occupied_cells(img))


def confirmed_moves(first, second, failed):
    eligible = set(first.free_cells()) - failed
    return [m for m in second.free_cells() if m in eligible]


def departed(move, first, second):
    return all(cell not in board.cells for cell in footprint(move) for board in (first, second))


def guarded_tap(device, x, y, frame):
    meta = device.fetch_meta(force=True)
    if (not meta.raw.get("accessibility") or not meta.raw.get("capture")
            or meta.raw.get("active_package") not in (None, "", PACKAGE)
            or (meta.screen_w, meta.screen_h) != (1080, 2362)):
        print("stop: incompatible device or foreground app")
        return None
    return device.execute_tap(x, y, before_frame=frame, check_settle=False)


def play(device, limit, dry_run=False, trace=None):
    if trace:
        trace.mkdir(parents=True, exist_ok=True)
    claimed = False
    ad_rounds = 0
    ad_closes = 0
    previous_seq = 0
    failed = set()
    pending = destination = None
    rechecked = False
    taps = successes = misses = idle = 0
    while True:
        first = device.wait_for_frame_advance(previous_seq)
        second = device.wait_for_frame_advance(first.seq)
        if not previous_seq < first.seq < second.seq:
            print("stop: stale frames")
            break
        if trace:
            for frame in (first, second):
                (trace / f"{frame.seq}.jpg").write_bytes(frame.raw_bytes)
        previous_seq = second.seq
        a, b = read_board(first.image), read_board(second.image)
        if a is None or b is None:
            action = ad_action(second.image, ad_closes)
            if action and action == ad_action(first.image, ad_closes):
                if dry_run or ad_rounds >= 2 or (action == "close" and ad_closes >= 2):
                    break
                point = (56, 117) if action == "close" else (360, 1037)
                print(f"seq={second.seq} ad {action}", flush=True)
                result = guarded_tap(device, *point, second)
                if not result or not result.ok:
                    break
                if action == "close":
                    ad_closes += 1
                else:
                    ad_rounds += 1
                    ad_closes = 0
                    claimed = False
                previous_seq = max(previous_seq, result.after_seq)
                time.sleep(1.5)
                continue
            if small_reward_visible(first.image) and small_reward_visible(second.image):
                print(f"seq={second.seq} 少量领取", flush=True)
                if dry_run or claimed:
                    break
                result = guarded_tap(device, 360, 1083, second)
                if not result or not result.ok:
                    break
                claimed = True
                previous_seq = max(previous_seq, result.after_seq)
                time.sleep(1.2)
                continue
            idle += 1
            if idle >= 6:
                print("stop: overlay or unknown screen, no tap")
                break
            time.sleep(1)
            continue
        claimed = False
        ad_rounds = ad_closes = 0
        if pending is not None:
            if destination and destination in a.moves and destination in b.moves:
                successes += 1
                misses = 0
                print(f"verified slide {pending} -> {destination}", flush=True)
            elif not destination and departed(pending, a, b):
                successes += 1
                misses = 0
                print(f"verified exit {pending}", flush=True)
            elif not rechecked:
                # A departing sprite can still cover its original square in frame one.
                rechecked = True
                continue
            else:
                failed.add(pending)
                misses += 1
                print(f"unconfirmed {pending}", flush=True)
            pending = None
        if misses >= 3:
            print("stop: three consecutive unconfirmed moves")
            break
        if taps >= limit:
            break
        moves = confirmed_moves(a, b, failed)
        destination = None
        if not moves and not a.free_cells() and not b.free_cells():
            options = dict(a.slides().items() & b.slides().items())
            moves = sorted(options.keys() - failed,
                           key=lambda m: (-b.unlock_score(m, options[m]), m in b.special, m))
            if moves:
                destination = options[moves[0]]
        if not moves:
            idle += 1
            if idle >= 6:
                print("stop: no verified route")
                break
            time.sleep(0.5)
            continue
        idle = 0
        move = moves[0]
        x, y = target(move)
        print(f"seq={second.seq} sheep={len(b.moves)} options={len(moves)} dest={destination} move={move} img=({x},{y})", flush=True)
        if dry_run:
            break
        result = guarded_tap(device, x, y, second)
        if result is None:
            break
        taps += 1
        if not result.ok:
            print(f"stop: command {result.cmd_id} {result.cmd_status}")
            break
        previous_seq = max(previous_seq, result.after_seq)
        pending = move
        rechecked = False
        time.sleep(0.50)
    print(f"taps={taps} verified={successes} unconfirmed={taps-successes}")
    return taps, successes


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("device", nargs="?", default=REALME)
    parser.add_argument("--max-taps", type=int, default=500)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--trace", type=Path, help="Save decision frames for replay")
    args = parser.parse_args()
    client = DeviceController(args.device)
    try:
        play(client, args.max_taps, args.dry_run, args.trace)
    finally:
        client.close()
