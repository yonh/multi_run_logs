"""feature-based UI recognition for 抓一只羊 popups/ads.

replaces fixed-coordinate tapping with detected positions:
- find_claim_pos: locate yellow video-button, then white 少量领取 text below it
- find_modal_x: small round pink X on cream modals (提现记录 etc)
- find_ad_x: white X close button in top corners of video ads
"""
import numpy as np
from PIL import Image


def load(path):
    return np.array(Image.open(path).convert("RGB")).astype(int)


def find_yellow_button(img):
    """wide orange-yellow pill (十倍领取/10倍领取). returns img (cx, cy) of button CENTER."""
    rows = []
    for y in range(700, 1340):  # cap: bottom 洗牌 button (fixed ~1414) must not match
        row = img[y, 250:470]
        mask = (row[:, 0] > 215) & (row[:, 1] > 135) & (row[:, 1] < 205) & (row[:, 2] < 100)
        # require a CONTIGUOUS wide run: the pill is ~200px solid, checkerboard squares ~46px
        run = best_run = end_at = 0
        for i, v in enumerate(mask):
            if v:
                run += 1
                if run > best_run:
                    best_run = run
                    end_at = i
            else:
                run = 0
        if best_run > 100:
            cx = 250 + end_at - best_run // 2
            rows.append((y, cx, best_run))
    if not rows:
        return None
    # group rows into bands with gap tolerance (text/glow punch holes in the pill)
    bands = []
    cur = [rows[0]]
    for r in rows[1:]:
        if r[0] - cur[-1][0] <= 15:
            cur.append(r)
        else:
            bands.append(cur)
            cur = [r]
    bands.append(cur)
    band = max(bands, key=lambda b: sum(r[2] for r in b))
    cy = (band[0][0] + band[-1][0]) // 2
    cx = max(band, key=lambda r: r[2])[1]
    return cx, cy


def find_white_text_below(img, btn_x, btn_y):
    """少量领取 white text below the yellow button. scan rows for small white clusters."""
    x1, x2 = max(btn_x - 70, 0), min(btn_x + 70, img.shape[1])
    for y in range(btn_y + 45, min(btn_y + 300, img.shape[0] - 4)):
        band = img[y:y + 4, x1:x2]
        mask = (band[:, :, 0] > 205) & (band[:, :, 1] > 205) & (band[:, :, 2] > 205)
        rowsum = mask.sum()
        if 6 < rowsum < 80:  # text strokes: a handful of white pixels per row band
            return btn_x, y + 6
    return None


def find_claim_pos(path):
    """locate 少量领取 by feature. returns img (x,y) or None."""
    img = load(path)
    btn = find_yellow_button(img)
    if not btn:
        return None
    txt = find_white_text_below(img, btn[0], btn[1])
    if txt:
        return txt
    # fallback: fixed offset below button (img 140px)
    return btn[0], btn[1] + 140


def find_modal_x(img):
    """small round pink-red X button on cream modals. scan upper half."""
    h, w = img.shape[:2]
    for y in range(260, min(900, h - 30), 6):
        for x in range(w - 200, w - 40, 6):
            patch = img[y:y + 30, x:x + 30]
            mask = (patch[:, :, 0] > 195) & (patch[:, :, 1] < 120) & (patch[:, :, 2] < 135)
            frac = mask.sum() / 900.0
            if frac > 0.45:  # mostly-filled pink circle
                return x + 15, y + 15
    return None


def _dilate(mask):
    out = mask.copy()
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            out |= np.roll(np.roll(mask, dy, 0), dx, 1)
    return out


def find_ad_x(path):
    """X close button in top corners of video ads. two variants:
    - white/light X strokes on dark circle
    - black/dark X strokes on light/white bar
    scan corners, collect candidate windows, pick best-aligned; verify stroke purity."""
    img = load(path)
    regions = [(10, 25, 170, 175), (img.shape[1] - 170, 25, img.shape[1] - 10, 175)]
    best = None
    for x1, y1, x2, y2 in regions:
        for y in range(y1, y2 - 32, 3):
            for x in range(x1, x2 - 32, 3):
                win = img[y:y + 32, x:x + 32]
                light = (win[:, :, 0] > 190) & (win[:, :, 1] > 190) & (win[:, :, 2] > 190)
                dark_raw = (win[:, :, 0] < 100) & (win[:, :, 1] < 100) & (win[:, :, 2] < 100)
                dark = _dilate(dark_raw)
                for mask, bg, rawmax in ((light, None, 10**9), (dark, light, 320)):
                    diag1 = sum(mask[i, i] for i in range(6, 26))
                    diag2 = sum(mask[i, 31 - i] for i in range(6, 26))
                    if diag1 < 9 or diag2 < 9:
                        continue
                    if bg is not None and (bg.sum() < 300 or dark_raw.sum() > rawmax):
                        continue
                    # purity: fraction of mask pixels lying on/near either diagonal
                    neardiag = 0
                    total = int(mask.sum())
                    ys, xs = np.where(mask)
                    for py, px in zip(ys, xs):
                        if abs(px - py) <= 2 or abs(px - (31 - py)) <= 2:
                            neardiag += 1
                    if total == 0 or neardiag / total < 0.55:
                        continue
                    score = diag1 + diag2
                    if best is None or score > best[2]:
                        best = (x + 16, y + 16, score)
    if best:
        return best[0], best[1]
    return None


def find_back_arrow(img):
    """dark navy circle w/ white left-arrow at img(46,107) - game-internal pages only.
    feature: ring of dark pixels around center, light arrow pixels in middle."""
    cx, cy, r = 46, 107, 22
    dark = light = 0
    for a in range(0, 360, 15):
        import math
        x = int(cx + r * math.cos(math.radians(a)))
        y = int(cy + r * math.sin(math.radians(a)))
        p = img[y, x]
        if sum(p) < 330:
            dark += 1
    inner = img[cy - 8:cy + 8, cx - 10:cx + 10]
    lightm = (inner[:, :, 0] > 180) & (inner[:, :, 1] > 180) & (inner[:, :, 2] > 180)
    return (cx, cy) if dark >= 18 and lightm.sum() > 12 else None


if __name__ == "__main__":
    import sys
    p = sys.argv[1] if len(sys.argv) > 1 else "/tmp/f32.jpg"
    img = load(p)
    print("yellow btn:", find_yellow_button(img))
    print("claim pos:", find_claim_pos(p))
    print("modal X:", find_modal_x(img))
    print("ad X:", find_ad_x(p))
