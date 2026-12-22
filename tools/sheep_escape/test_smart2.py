import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from facedetect import pixels
from gridmodel import Board, target
from smart2 import confirmed_moves, departed, play, read_board, small_reward_visible


def frame(number):
    return pixels(Path(__file__).with_name(f"f{number}.jpg"))


class BoardTests(unittest.TestCase):
    def test_slide_unlocks_two_and_avoids_bomb(self):
        pieces = [dict(x=449, y=1078, d="L"), dict(x=287, y=1054, d="U"),
                  dict(x=426, y=870, d="D"), dict(x=472, y=916, d="D")]
        board = Board(pieces)
        move = (7, 13, "L")
        self.assertEqual(board.slides()[move], (5, 13, "L"))
        self.assertEqual(board.unlock_score(move, board.slides()[move]), 2)
        pieces[1]["special"] = True
        self.assertNotIn(move, Board(pieces).slides())
        self.assertNotIn(move, Board(pieces[:1], {(4, 13)}).slides())

    def test_perpendicular_tail_blocks(self):
        # Right-facing row 0 crosses the tail of an up-facing top-row sheep.
        board = Board([dict(x=125, y=476, d="R"), dict(x=241, y=452, d="U")])
        self.assertEqual(board.free_cells(), [(3, -1, "U")])
        self.assertEqual(target((3, -1, "U")), (241, 453))

    def test_unknown_and_wolf_block(self):
        sheep = dict(x=125, y=476, d="R")
        self.assertFalse(Board([sheep], {(4, 0)}).free_cells())
        self.assertFalse(Board([sheep, dict(x=287, y=499, d="X")]).free_cells())

    def test_real_departures(self):
        before, after = (read_board(frame(n)) for n in (12, 13))
        self.assertEqual((len(before.moves), len(after.moves)), (34, 32))
        self.assertEqual(set(before.free_cells()), before.moves - after.moves)
        for move in before.free_cells():
            self.assertTrue(departed(move, after, after))
            self.assertFalse(departed(move, before, after))

    def test_glove_occlusion(self):
        covered, clear = (read_board(frame(n)) for n in (19, 20))
        self.assertFalse(confirmed_moves(clear, covered, set()))
        for move in clear.moves - covered.moves:
            self.assertFalse(departed(move, covered, covered))

    def test_special_sheep(self):
        img = frame(20).copy()
        for name, x, y in (("rocket", 311, 753), ("number", 589, 893)):
            img[y-20:y+21, x-40:x+41] = pixels(Path(__file__).with_name(name + ".png"))
        img[745:761, 300:321] = 255
        self.assertTrue({(5, 6, "R"), (10, 9, "L")} <= read_board(img).moves)

    def test_ad_exit_requires_context(self):
        from smart2 import AD_HEADER, AD_EXIT, ad_action
        img = frame(11).copy()
        img[78:160] = AD_HEADER
        self.assertEqual(ad_action(img, 0), "close")
        img[78:160] = AD_HEADER // 2
        self.assertIsNone(ad_action(img, 1))
        img[1000:1067, 285:435] = AD_EXIT
        self.assertIsNone(ad_action(img, 0))
        self.assertEqual(ad_action(img, 1), "exit")

    def test_popup(self):
        for n in (11, 18):
            self.assertIsNone(read_board(frame(n)))
            self.assertTrue(small_reward_visible(frame(n)))
        obscured = frame(11).copy()
        obscured[1065:1101, 300:420] = 0
        self.assertFalse(small_reward_visible(obscured))
        self.assertFalse(small_reward_visible(frame(12)))


class LoopTests(unittest.TestCase):
    def setUp(self):
        self.device = Mock()
        self.device.fetch_meta.return_value = SimpleNamespace(
            raw=dict(accessibility=True, capture=True), screen_w=1080, screen_h=2362)
        self.device.execute_tap.return_value = SimpleNamespace(ok=True, after_seq=0)

    @patch("smart2.time.sleep")
    def test_popup_resume(self, sleep):
        before, popup, after = frame(12), frame(11), frame(13)
        frames = iter((before, before, popup, popup, after, after))
        self.device.wait_for_frame_advance.side_effect = lambda s: SimpleNamespace(seq=s+1, image=next(frames))
        self.assertEqual(play(self.device, 1), (1, 1))
        self.assertEqual([c.args for c in self.device.execute_tap.call_args_list],
                         [(380, 545), (360, 1083)])

    def test_stale(self):
        self.device.wait_for_frame_advance.return_value = SimpleNamespace(seq=1)
        self.assertEqual(play(self.device, 4), (0, 0))
        self.device.execute_tap.assert_not_called()

    @patch("smart2.time.sleep")
    def test_late_exit(self, sleep):
        before, after = frame(12), frame(13)
        frames = iter((before, before, before, after, after, after))
        self.device.wait_for_frame_advance.side_effect = lambda s: SimpleNamespace(seq=s+1, image=next(frames))
        self.assertEqual(play(self.device, 1), (1, 1))
        self.device.execute_tap.assert_called_once()

    @patch("smart2.time.sleep")
    def test_stuck(self, sleep):
        img = frame(12)
        self.device.wait_for_frame_advance.side_effect = lambda s: SimpleNamespace(seq=s+1, image=img)
        self.assertEqual(play(self.device, 10), (2, 0))
        self.assertEqual(len({c.args for c in self.device.execute_tap.call_args_list}), 2)


if __name__ == "__main__":
    unittest.main()
