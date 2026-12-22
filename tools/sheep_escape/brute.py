#!/usr/bin/env python3
"""brute-force tap pass: tap every detected sheep once, log departures empirically."""
import json, sys, time
sys.path.insert(0, '.')
import play
from facedetect import detect as fd

DEV = "be35fb84-7224-492f-bd22-0db1f48ba21b"

def count(img):
    try:
        return len(fd(img))
    except Exception:
        return -1

def main():
    random_order = json.load(open('f15_detect.json'))
    print(f"pass start: {len(random_order)} pieces", flush=True)
    for i, p in enumerate(random_order):
        if p['d'] == 'X':
            continue
        # refresh frame each tap: positions of remaining sheep static, but popups must be caught
        if not play.fetch_frame(DEV):
            time.sleep(2); continue
        if play.popup_detected("/tmp/realme_frame.jpg"):
            play.api("POST", f"/{DEV}/commands", {"type":"tap","args":{"x":542,"y":1618}})
            print(f"[{i}] popup claim", flush=True)
            time.sleep(4)
        before = count("/tmp/realme_frame.jpg")
        x, y = round(p['x']*1.5), round(p['y']*1.5)
        play.api("POST", f"/{DEV}/commands", {"type":"tap","args":{"x":x,"y":y}})
        time.sleep(3)
        print(f"[{i}] tap img({p['x']},{p['y']}) {p['d']} pieces_before={before}", flush=True)
    print("pass done", flush=True)

main()
