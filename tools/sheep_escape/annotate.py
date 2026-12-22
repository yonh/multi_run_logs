#!/usr/bin/env python3
"""Draw body centers and facing arrows. Optional crop uses original frame pixels."""
import argparse

from PIL import Image, ImageDraw

from facedetect import detect

DIRECTIONS = {'L': (-1, 0), 'R': (1, 0), 'U': (0, -1), 'D': (0, 1)}


def annotate(frame):
    image = Image.open(frame).convert('RGB')
    draw = ImageDraw.Draw(image)
    for piece in detect(frame):
        x, y, direction = piece['x'], piece['y'], piece['d']
        if direction == 'X':
            for width, color in [(7, 'black'), (4, 'yellow')]:
                for offset in (-9, 9):
                    draw.line((x - 9, y - offset, x + 9, y + offset), color, width)
            continue
        dx, dy = DIRECTIONS[direction]
        tip = (x + 21 * dx, y + 21 * dy)
        wings = [(x + 13 * dx + side * dy, y + 13 * dy - side * dx)
                 for side in (-7, 7)]
        for width, color in [(7, 'white'), (4, '#0038b8')]:
            draw.line([(x, y), tip], color, width)
            draw.line([wings[0], tip, wings[1]], color, width, joint='curve')
        draw.ellipse((x - 4, y - 4, x + 4, y + 4), '#0038b8', outline='white')
    return image


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('frame')
    parser.add_argument('output')
    parser.add_argument('--crop', type=int, nargs=4, metavar=('LEFT', 'TOP', 'RIGHT', 'BOTTOM'))
    args = parser.parse_args()
    image = annotate(args.frame)
    if args.crop:
        image = image.crop(args.crop)
    image.save(args.output)
