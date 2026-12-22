"""reward-ad watching flow for 抓一只羊.

entered intentionally (10倍领取). strategy:
1. poll frames; red packet countdown badge bottom-right = still watching
2. when badge disappears or board/popup returns -> ad finished
3. if timeout (~40s) or badge gone but ad still up -> tap corner X
4. retention dialog (继续浏览/坚持退出) -> 坚持退出 (better out than stuck)
5. deep-link to shopping app (no X, no badge, no board for many polls) -> recents rescue
"""
import time
import numpy as np
from PIL import Image

import play
from uifeatures import find_ad_x, load


def badge_present(img):
    """red packet countdown badge bottom-right ~img(570-680, 1230-1400)."""
    reg = img[1230:1400, 560:700]
    red = (reg[:, :, 0] > 180) & (reg[:, :, 1] < 110) & (reg[:, :, 2] < 110)
    return red.sum() > 300


def frame_kind(path, board_visible_fn):
    img = load(path)
    if board_visible_fn():
        return "board"
    if badge_present(img):
        return "ad_counting"
    if find_ad_x(path):
        return "ad_closable"
    return "unknown"


def watch_ad(dev, timeout=60, board_visible_fn=None, popup_fn=None, log=print):
    """block until back in game. returns outcome string."""
    start = time.time()
    x_tapped = False
    while time.time() - start < timeout:
        if not play.fetch_frame(dev):
            time.sleep(2)
            continue
        img = load("/tmp/realme_frame.jpg")
        if board_visible_fn and board_visible_fn():
            log("watch_ad: board visible - back in game")
            return "board"
        if popup_fn and popup_fn("/tmp/realme_frame.jpg"):
            log("watch_ad: popup visible - back in game")
            return "popup"
        if badge_present(img):
            x_tapped = False
            log("watch_ad: counting...")
            time.sleep(3)
            continue
        x = find_ad_x("/tmp/realme_frame.jpg")
        if x and not x_tapped:
            dx, dy = round(x[0] * 1.5), round(x[1] * 1.5)
            play.api("POST", f"/{dev}/commands", {"type": "tap", "args": {"x": dx, "y": dy}})
            log(f"watch_ad: badge gone, tap X at img{x}")
            x_tapped = True
            time.sleep(3)
            continue
        # unknown content: maybe retention dialog -> try 坚持退出 position
        if x_tapped:
            play.api("POST", f"/{dev}/commands", {"type": "tap", "args": {"x": 542, "y": 1552}})
            log("watch_ad: retention escape tap")
            time.sleep(3)
            continue
        time.sleep(3)
    log("watch_ad: timeout")
    return "timeout"
