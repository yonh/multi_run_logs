"""Realme 720px board. A sprite is centered BETWEEN its two occupied cells."""
import json

X0, Y0, PITCH = 102.0, 476.0, 46.3
COLS, ROWS = range(12), range(-1, 17)
STEP = {"L": (-1, 0), "R": (1, 0), "U": (0, -1), "D": (0, 1)}


def to_cell(x, y):
    return round((x - X0) / PITCH), round((y - Y0) / PITCH)


def cell_center(col, row):
    return round(X0 + col * PITCH), round(Y0 + row * PITCH)


def footprint(move):
    """Move identity is the head cell and heading, stable across JPEG jitter."""
    c, r, d = move
    dc, dr = STEP[d]
    return (c, r), (c - dc, r - dr)


def target(move):
    head, tail = footprint(move)
    return cell_center((head[0] + tail[0]) / 2, (head[1] + tail[1]) / 2)


def corridor(move):
    c, r, d = move
    dc, dr = STEP[d]
    c, r = c + dc, r + dr
    while c in COLS and r in ROWS:
        yield c, r
        c, r = c + dc, r + dr


class Board:
    def __init__(self, pieces, occupied=()):
        self.cells = dict.fromkeys(occupied, "X")
        self.moves = set()
        self.special = set()
        self.rockets = set()
        self.buffer = set()
        for p in pieces:
            d = p["d"]
            # Wolf template spans two vertical squares.
            dc, dr = STEP["U" if d == "X" else d]
            c, r = to_cell(p["x"] + dc * PITCH / 2, p["y"] + dr * PITCH / 2)
            move = c, r, "U" if d == "X" else d
            x, y = target(move)
            if abs(x - p["x"]) > 8 or abs(y - p["y"]) > 8:
                continue
            if any(i not in COLS or j not in ROWS for i, j in footprint(move)):
                continue
            for cell in footprint(move):
                self.cells[cell] = d
            if d != "X":
                self.moves.add(move)
                if p.get("special"):
                    self.special.add(move)
                    if p["special"] == "rocket":
                        self.rockets.add(move)
                    elif p.get("remaining", 0) >= 2:
                        self.buffer.update(footprint(move))

    def slides(self):
        """Stop just before a known ordinary blocker. Never target a bomb as the blocker."""
        ordinary = {cell for m in self.moves - self.special for cell in footprint(m)}
        options = {}
        for move in sorted(self.moves):
            dest = None
            for cell in corridor(move):
                if cell in self.cells:
                    if dest and (cell in ordinary or (cell in self.buffer and move not in self.special)):
                        options[move] = dest
                    break
                dest = (*cell, move[2])
        return options

    def unlock_score(self, move, dest):
        occupied = (self.cells.keys() - set(footprint(move))) | set(footprint(dest))
        return sum(occupied.isdisjoint(corridor(m)) for m in self.moves - {move} - set(self.free_cells()))

    def free_cells(self):
        return sorted((m for m in self.moves if self.cells.keys().isdisjoint(corridor(m))),
                      key=lambda m: (m not in self.special, len(list(corridor(m))), m))

    def ascii(self):
        symbols = {"L": "<", "R": ">", "U": "^", "D": "v", "X": "#"}
        return "\n".join(f"{r:2d} " + "".join(symbols.get(self.cells.get((c, r)), ".")
                                               for c in COLS) for r in ROWS)


if __name__ == "__main__":
    import sys
    with open(sys.argv[1]) as src:
        board = Board(json.load(src))
    print(board.ascii())
    print("free:", board.free_cells())
