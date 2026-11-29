"""Unit and real-frame calibration tests for tools/fast_agent."""

from __future__ import annotations

import http.server
import io
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fast_agent.cli import main as cli_main
from fast_agent.controller import (
    DeviceController,
    ForbiddenZoneViolation,
    compute_roi_diff,
)
from fast_agent.experience_db import (
    ExperienceDB,
    compute_popup_signature,
    hamming_distance_hex,
)
from fast_agent.yysg_skill import (
    PACKAGE_NAME,
    analyze_frame,
    make_yysg_guard,
    plan_fast_actions,
    run_fast_episode,
)

PROBE_0_PATH = Path("/tmp/yoyo_probe_0.jpg")
PROBE_1_PATH = Path("/tmp/yoyo_probe_1.jpg")


def _encode_jpeg(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def _make_modal_overlay(base_img: Image.Image) -> Image.Image:
    """Create a realistic darkened modal popup over a courtyard screenshot."""
    arr = np.asarray(base_img.convert("RGB"), dtype=np.float32) * 0.30
    dimmed = Image.fromarray(arr.astype(np.uint8), mode="RGB")
    draw = ImageDraw.Draw(dimmed)
    # Bright central dialog card + close button at (360, 1140)
    draw.rounded_rectangle((110, 420, 610, 1020), radius=24, fill=(252, 246, 232))
    draw.rectangle((160, 470, 560, 560), fill=(245, 165, 65))
    draw.ellipse((325, 1105, 395, 1175), fill=(240, 240, 240))
    return dimmed


class _MockDeviceState:
    def __init__(self, frames: list[Image.Image], capabilities: list[str] | None = None):
        self.frames_bytes = [_encode_jpeg(f) for f in frames]
        self.frame_idx = 0
        self.seq = 10
        self.capabilities = capabilities or []
        self.commands: list[dict[str, Any]] = []
        self.cancelled = 0
        self.lock = threading.Lock()


def _start_mock_server(state: _MockDeviceState) -> tuple[http.server.ThreadingHTTPServer, str]:
    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(self, code: int, payload: Any) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path.endswith("/meta"):
                self._send_json(
                    200,
                    {
                        "device_id": "mock-dev",
                        "screenWidth": 1080,
                        "screenHeight": 2259,
                        "capabilities": state.capabilities,
                    },
                )
                return
            if path.endswith("/frame"):
                with state.lock:
                    raw = state.frames_bytes[state.frame_idx]
                    seq = state.seq
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("X-Frame-Seq", str(seq))
                self.end_headers()
                self.wfile.write(raw)
                return
            if path.endswith("/commands"):
                with state.lock:
                    cmds = list(reversed(state.commands[-5:]))
                self._send_json(200, {"commands": cmds})
                return
            self._send_json(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0") or "0")
            body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            path = self.path.split("?", 1)[0]
            if path.endswith("/commands/cancel_pending"):
                with state.lock:
                    state.cancelled += 1
                self._send_json(200, {"cancelled": True})
                return
            if path.endswith("/commands"):
                with state.lock:
                    cmd_id = f"cmd-{len(state.commands) + 1}"
                    state.commands.append(
                        {"id": cmd_id, "status": "done", "payload": body}
                    )
                    if state.frame_idx + 1 < len(state.frames_bytes):
                        state.frame_idx += 1
                    state.seq += 1
                self._send_json(200, {"id": cmd_id, "status": "queued"})
                return
            self._send_json(404, {"error": "not found"})

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    return server, f"http://{host}:{port}"


class TestFastAgent(unittest.TestCase):
    def test_forbidden_zone_blocks_zero_network(self) -> None:
        guard = make_yysg_guard()
        # Pointing to unreachable port ensures any network attempt would fail/be noticed;
        # ForbiddenZoneViolation must trigger before touching network.
        ctrl = DeviceController("dev1", base_url="http://127.0.0.1:1", guard=guard)
        forbidden_pts = [
            (180, 95),   # top_withdrawal_bars
            (660, 230),  # daily_checkin_ad
            (660, 315),  # cash_5000_ad
            (130, 1270), # global_speedup_ad
        ]
        for x, y in forbidden_pts:
            with self.assertRaises(ForbiddenZoneViolation):
                ctrl.execute_tap(x, y)

        # Swipe starting OR ending inside forbidden zone must also fail before network.
        with self.assertRaises(ForbiddenZoneViolation):
            ctrl.execute_swipe(130, 1270, 360, 700)
        with self.assertRaises(ForbiddenZoneViolation):
            ctrl.execute_swipe(360, 700, 660, 230)
        ctrl.close()

    def test_coordinate_scaling_720x1506_to_1080x2259(self) -> None:
        img = Image.new("RGB", (720, 1506), (120, 120, 120))
        state = _MockDeviceState([img])
        server, url = _start_mock_server(state)
        try:
            with DeviceController("mock-dev", base_url=url, guard=make_yysg_guard()) as ctrl:
                self.assertEqual(ctrl.frame_to_device(98, 750), (147, 1125))
                self.assertEqual(ctrl.frame_to_device(246, 750), (369, 1125))
                self.assertEqual(ctrl.frame_to_device(720, 1506), (1079, 2258))
                self.assertEqual(ctrl.frame_to_device(0, 0), (0, 0))
        finally:
            server.shutdown()
            server.server_close()

    def test_q_learning_pruning_and_aimd_convergence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.experience.json"
            traj_dir = Path(tmp) / "traj"
            db = ExperienceDB(PACKAGE_NAME, path=db_path, trajectory_dir=traj_dir)

            # 2 consecutive no-ops on growing_timer => q_value < -0.25 and pruned.
            e1, r1 = db.update_q("plot", "growing_timer", effective=False, roi_diff=0.002)
            self.assertEqual(r1, -0.4)
            self.assertFalse(db.should_prune("plot", "growing_timer"))
            e2, r2 = db.update_q("plot", "growing_timer", effective=False, roi_diff=0.004)
            self.assertEqual(r2, -0.4)
            self.assertLess(e2.q_value, -0.25)
            self.assertTrue(db.should_prune("plot", "growing_timer"))

            # Popup trap penalty -1.5.
            e_trap, r_trap = db.update_q(
                "plot", "trap_slot", effective=False, roi_diff=0.25, popup=True
            )
            self.assertEqual(r_trap, -1.5)
            self.assertEqual(e_trap.popup_count, 1)

            # Positive reward on harvest_cash.
            e_good, r_good = db.update_q(
                "plot", "harvest_cash", effective=True, roi_diff=0.18
            )
            self.assertEqual(r_good, 1.0)
            self.assertGreater(e_good.q_value, 0.5)

            # AIMD convergence: 650ms -> converges down to 140ms min floor.
            self.assertEqual(db.get_delay_ms("plot_tap"), 650)
            for _ in range(15):
                d = db.record_timing("plot_tap", clean_effective=True)
            self.assertEqual(d, 140)
            d_back = db.record_timing("plot_tap", clean_effective=False)
            self.assertEqual(d_back, int(140 * 1.35))

            db.save()
            db2 = ExperienceDB(PACKAGE_NAME, path=db_path, trajectory_dir=traj_dir)
            self.assertTrue(db2.should_prune("plot", "growing_timer"))
            self.assertEqual(db2.get_delay_ms("plot_tap"), d_back)

    def test_popup_dhash_matching_and_cli_teach(self) -> None:
        self.assertTrue(PROBE_1_PATH.exists(), f"Missing {PROBE_1_PATH}")
        base = Image.open(PROBE_1_PATH).convert("RGB")
        modal_a = _make_modal_overlay(base)
        # Slightly perturbed modal (noise / minor text change) must still match within Hamming <= 10.
        modal_b = modal_a.copy()
        draw = ImageDraw.Draw(modal_b)
        draw.rectangle((220, 620, 480, 660), fill=(210, 80, 70))

        sig_a, _ = compute_popup_signature(modal_a)
        sig_b, _ = compute_popup_signature(modal_b)
        self.assertEqual(len(sig_a), 64)
        self.assertLessEqual(hamming_distance_hex(sig_a, sig_b), 10)

        with tempfile.TemporaryDirectory() as tmp:
            modal_path = Path(tmp) / "modal.jpg"
            modal_a.save(modal_path, format="JPEG")
            db_path = Path(tmp) / "exp.json"

            rc = cli_main(
                [
                    "teach-popup",
                    "--image",
                    str(modal_path),
                    "--action",
                    "tap",
                    "--x",
                    "360",
                    "--y",
                    "1140",
                    "--label",
                    "close_reward_modal",
                    "--db-path",
                    str(db_path),
                ]
            )
            self.assertEqual(rc, 0)

            db = ExperienceDB(PACKAGE_NAME, path=db_path)
            matched = db.match_popup_reflex(modal_b)
            self.assertIsNotNone(matched)
            assert matched is not None
            self.assertEqual(matched.label, "close_reward_modal")
            self.assertEqual((matched.x, matched.y), (360, 1140))

            # Unrelated bright courtyard screen must NOT false-match the dark modal reflex.
            self.assertIsNone(db.match_popup_reflex(base))

    def test_real_probe_frames_calibration(self) -> None:
        self.assertTrue(PROBE_0_PATH.exists(), f"Missing {PROBE_0_PATH}")
        self.assertTrue(PROBE_1_PATH.exists(), f"Missing {PROBE_1_PATH}")

        img0 = Image.open(PROBE_0_PATH).convert("RGB")
        img1 = Image.open(PROBE_1_PATH).convert("RGB")

        # Warm call latency check (<25ms)
        _ = analyze_frame(img0)
        board0 = analyze_frame(img0)
        board1 = analyze_frame(img1)
        self.assertLess(board0.analysis_ms, 25.0)
        self.assertLess(board1.analysis_ms, 25.0)

        self.assertEqual(board0.scene, "courtyard")
        self.assertEqual(board1.scene, "courtyard")

        p0 = {p.slot_id: p.visual_state for p in board0.plots}
        p1 = {p.slot_id: p.visual_state for p in board1.plots}

        # probe_0 expectations
        self.assertEqual(p0["plot_1_1"], "growing_timer")
        self.assertEqual(p0["plot_1_2"], "empty_seed")
        self.assertEqual(p0["plot_2_1"], "pest")
        self.assertEqual(p0["plot_2_3"], "growing_timer")
        self.assertTrue(board0.brew_ready)
        self.assertFalse(board0.order_ready)

        # probe_1 expectations: Plot (1,1) transitioned to harvest_cash!
        self.assertEqual(p1["plot_1_1"], "harvest_cash")
        self.assertEqual(p1["plot_1_2"], "empty_seed")
        self.assertEqual(p1["plot_2_1"], "pest")
        self.assertTrue(board1.brew_ready)

        # ROI diff detects Plot (1,1) changed while Plot (2,2) stayed identical
        roi_1_1 = board0.plots[0].roi
        roi_2_2 = board0.plots[5].roi
        self.assertGreater(compute_roi_diff(img0, img1, roi=roi_1_1), 0.08)
        self.assertLess(compute_roi_diff(img0, img1, roi=roi_2_2), 0.01)

        # Darkened modal overlay must be rejected as modal_popup (not courtyard)
        modal_board = analyze_frame(_make_modal_overlay(img1))
        self.assertEqual(modal_board.scene, "modal_popup")

        # Policy prioritization on probe_1
        with tempfile.TemporaryDirectory() as tmp:
            db = ExperienceDB(PACKAGE_NAME, path=Path(tmp) / "exp.json")
            actions = plan_fast_actions(board1, db)
            self.assertGreater(len(actions), 0)
            self.assertEqual(actions[0].slot_id, "plot_1_1")
            self.assertEqual(actions[0].visual_state, "harvest_cash")
            # growing_timer plots must NOT appear in fast actions
            self.assertFalse(
                any(a.visual_state == "growing_timer" for a in actions)
            )

    def test_guarded_sequence_cancels_on_mid_burst_popup_and_uses_reflex(self) -> None:
        img1 = Image.open(PROBE_1_PATH).convert("RGB")
        modal = _make_modal_overlay(img1)
        # Sequence of frames: courtyard -> modal pops up after 1st tap -> back to courtyard (with plot_1_1 cleared to empty_soil)
        cleared = img1.copy()
        draw = ImageDraw.Draw(cleared)
        draw.rectangle((45, 690, 155, 810), fill=(156, 102, 59))  # cleared soil

        state = _MockDeviceState([img1, modal, cleared], capabilities=["macro"])
        server, url = _start_mock_server(state)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                db_path = Path(tmp) / "exp.json"
                traj_dir = Path(tmp) / "traj"
                unknown_dir = Path(tmp) / "unknown"
                db = ExperienceDB(PACKAGE_NAME, path=db_path, trajectory_dir=traj_dir)
                db.timings["plot_tap"].delay_ms = 140
                db.register_popup_reflex(
                    modal, action_type="tap", x=360, y=1140, label="dismiss_modal"
                )

                with DeviceController(
                    "mock-dev",
                    base_url=url,
                    guard=make_yysg_guard(),
                    poll_interval_ms=5,
                ) as ctrl:
                    # 1. Test guarded sequence stops on mid-burst popup & executes reflex
                    res = run_fast_episode(
                        ctrl,
                        db,
                        max_cycles=1,
                        unknown_dir=unknown_dir,
                        use_macro_if_supported=False,
                    )
                    self.assertEqual(res["status"], "COMPLETED")
                    self.assertEqual(res["reflex_hits"], 1)
                    self.assertGreaterEqual(state.cancelled, 1)

                    # 2. Test macro command path when supported
                    state.frame_idx = 0
                    seq = ctrl.execute_sequence(
                        [{"x": 98, "y": 750, "roi": (40, 680, 155, 820)}],
                        use_macro_if_supported=True,
                    )
                    self.assertTrue(seq.used_macro)
                    self.assertEqual(state.commands[-1]["payload"]["type"], "macro")
        finally:
            server.shutdown()
            server.server_close()

    def test_unknown_modal_returns_needs_slow_brain(self) -> None:
        img1 = Image.open(PROBE_1_PATH).convert("RGB")
        modal = _make_modal_overlay(img1)
        state = _MockDeviceState([modal])
        server, url = _start_mock_server(state)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                db = ExperienceDB(
                    PACKAGE_NAME,
                    path=Path(tmp) / "exp.json",
                    trajectory_dir=Path(tmp) / "traj",
                )
                unknown_dir = Path(tmp) / "unknown"
                with DeviceController(
                    "mock-dev", base_url=url, guard=make_yysg_guard(), poll_interval_ms=5
                ) as ctrl:
                    res = run_fast_episode(
                        ctrl, db, max_cycles=2, unknown_dir=unknown_dir
                    )
                    self.assertEqual(res["status"], "NEEDS_SLOW_BRAIN")
                    self.assertTrue(Path(res["frame_path"]).exists())
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
