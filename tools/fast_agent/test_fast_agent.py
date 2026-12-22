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

from fast_agent.archetypes import (
    FarmingArchetypeRunner,
    classify_scene_adaptive,
    scan_dynamic_bubbles,
)
from fast_agent.cli import main as cli_main
from fast_agent.controller import (
    DeviceController,
    ForbiddenZoneViolation,
    compute_roi_diff,
)
from fast_agent.experience_db import (
    ExperienceDB,
    LayeredExperienceDB,
    compute_card_dhash,
    compute_popup_signature,
    hamming_distance_hex,
)
from fast_agent.game_registry import GameRegistry
from fast_agent.playlist import PlaylistStateStore, run_playlist
from fast_agent.yysg_skill import (
    PACKAGE_NAME,
    analyze_frame,
    make_yysg_guard,
    make_yysg_modal_guard,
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


PROBE_FIXTURE_TESTS = {
    "test_popup_dhash_matching_and_cli_teach",
    "test_real_probe_frames_calibration",
    "test_guarded_sequence_cancels_on_mid_burst_popup_and_uses_reflex",
    "test_unknown_modal_returns_needs_slow_brain",
    "test_pond_and_pen_timer_pill_classified_as_growing_timer",
    "test_productive_drawer_reflex_rewards_parent_action",
    "test_layered_experience_inherits_global_and_archetype_reflexes_and_q_priors",
    "test_playlist_runner_rotates_on_cooldown_and_skips_unknown_modal",
    "test_playlist_aborts_game_on_launch_failed_without_tapping_stale_screen",
    "test_safe_humanized_jitter_varies_coords_without_entering_forbidden_zone",
}


class TestFastAgent(unittest.TestCase):
    def setUp(self) -> None:
        if self._testMethodName in PROBE_FIXTURE_TESTS and not (
            PROBE_0_PATH.exists() and PROBE_1_PATH.exists()
        ):
            self.skipTest(
                f"optional real-frame fixtures missing: {PROBE_0_PATH}, {PROBE_1_PATH}"
            )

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

    def test_modal_guard_allows_top_right_close_over_courtyard_ad_zone(self) -> None:
        guard = make_yysg_modal_guard()
        self.assertIsNone(guard.check_point(667, 309))
        with self.assertRaises(ForbiddenZoneViolation):
            guard.assert_tap_safe(180, 95)
        with self.assertRaises(ForbiddenZoneViolation):
            guard.assert_tap_safe(130, 1270)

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


    def test_pond_and_pen_timer_pill_classified_as_growing_timer(self) -> None:
        base = Image.open(PROBE_0_PATH).convert("RGB")
        # Draw yellow countdown pills under fish_pond and livestock_pen (simulating active 300-speedup timers).
        with_timers = base.copy()
        draw = ImageDraw.Draw(with_timers)
        draw.rounded_rectangle((110, 1166, 205, 1192), radius=8, fill=(248, 224, 120))
        draw.rounded_rectangle((515, 1166, 610, 1192), radius=8, fill=(248, 224, 120))

        board = analyze_frame(with_timers)
        self.assertEqual(board.fish_pond.visual_state, "growing_timer")
        self.assertEqual(board.livestock_pen.visual_state, "growing_timer")

        with tempfile.TemporaryDirectory() as tmp:
            db = ExperienceDB(PACKAGE_NAME, path=Path(tmp) / "exp.json")
            actions = plan_fast_actions(board, db)
            self.assertFalse(
                any(a.slot_id in ("fish_pond", "livestock_pen") for a in actions)
            )

    def test_productive_drawer_reflex_rewards_parent_action(self) -> None:
        img0 = Image.open(PROBE_0_PATH).convert("RGB")
        # Construct an empty_seed-only board (remove pest on plot_2_1 so plot_1_2 empty_seed runs first).
        empty_seed_board = img0.copy()
        draw_clean = ImageDraw.Draw(empty_seed_board)
        draw_clean.rectangle((45, 845, 155, 975), fill=(156, 102, 59))
        drawer = _make_modal_overlay(empty_seed_board)

        # Case 1: Productive drawer (plant_all_herbs) -> rewards plot::empty_seed & reduces delay.
        state_good = _MockDeviceState([empty_seed_board, drawer, empty_seed_board])
        server, url = _start_mock_server(state_good)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                db = ExperienceDB(
                    PACKAGE_NAME,
                    path=Path(tmp) / "exp.json",
                    trajectory_dir=Path(tmp) / "traj",
                )
                db.register_popup_reflex(
                    drawer, action_type="tap", x=359, y=1240, label="plant_all_herbs"
                )
                with DeviceController(
                    "mock-dev", base_url=url, guard=make_yysg_guard(), poll_interval_ms=5
                ) as ctrl:
                    res = run_fast_episode(
                        ctrl, db, max_cycles=1, unknown_dir=Path(tmp) / "unknown"
                    )
                self.assertEqual(res["status"], "COMPLETED")
                q_seed = db.get_q("plot", "empty_seed")
                self.assertIsNotNone(q_seed)
                assert q_seed is not None
                self.assertGreater(q_seed.q_value, 0.5)
                self.assertLess(db.get_delay_ms("plot_tap"), 650)
        finally:
            server.shutdown()
            server.server_close()

        # Case 2: Ad-trap modal (close_pest_ad_modal) -> penalizes & prunes plot::pest after 2 hits.
        state_trap = _MockDeviceState([img0, drawer, img0, drawer, img0])
        server2, url2 = _start_mock_server(state_trap)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                db = ExperienceDB(
                    PACKAGE_NAME,
                    path=Path(tmp) / "exp.json",
                    trajectory_dir=Path(tmp) / "traj",
                )
                db.register_popup_reflex(
                    drawer, action_type="tap", x=643, y=444, label="close_pest_ad_modal"
                )
                with DeviceController(
                    "mock-dev", base_url=url2, guard=make_yysg_guard(), poll_interval_ms=5
                ) as ctrl:
                    res = run_fast_episode(
                        ctrl, db, max_cycles=2, unknown_dir=Path(tmp) / "unknown"
                    )
                self.assertEqual(res["status"], "COMPLETED")
                q_pest = db.get_q("plot", "pest")
                self.assertIsNotNone(q_pest)
                assert q_pest is not None
                self.assertLess(q_pest.q_value, -0.25)
                self.assertTrue(db.should_prune("plot", "pest"))
        finally:
            server2.shutdown()
            server2.server_close()

    def test_layered_experience_inherits_global_and_archetype_reflexes_and_q_priors(
        self,
    ) -> None:
        img0 = Image.open(PROBE_0_PATH).convert("RGB")
        img1 = Image.open(PROBE_1_PATH).convert("RGB")

        # Modal card filling (110, 320, 610, 1280) over courtyard probe_1
        card_modal = (np.asarray(img1, dtype=np.float32) * 0.30).astype(np.uint8)
        modal_orig = Image.fromarray(card_modal, mode="RGB")
        d1 = ImageDraw.Draw(modal_orig)
        d1.rounded_rectangle((110, 320, 610, 1280), radius=24, fill=(248, 240, 224))
        d1.rectangle((145, 355, 575, 445), fill=(235, 160, 60))
        d1.rounded_rectangle((220, 1170, 500, 1250), radius=20, fill=(85, 185, 80))

        # Reskinned outer background (bright purple/blue/green) + IDENTICAL central modal card
        modal_reskin = Image.new("RGB", (720, 1506), (30, 105, 175))
        d2 = ImageDraw.Draw(modal_reskin)
        d2.rectangle((0, 0, 720, 315), fill=(195, 70, 130))
        d2.rectangle((0, 1285, 720, 1506), fill=(25, 115, 50))
        d2.rounded_rectangle((110, 320, 610, 1280), radius=24, fill=(248, 240, 224))
        d2.rectangle((145, 355, 575, 445), fill=(235, 160, 60))
        d2.rounded_rectangle((220, 1170, 500, 1250), radius=20, fill=(85, 185, 80))

        # Distinct global redpacket ad modal
        global_ad = Image.new("RGB", (720, 1506), (45, 25, 25))
        d3 = ImageDraw.Draw(global_ad)
        d3.rounded_rectangle((130, 420, 590, 1040), radius=28, fill=(225, 65, 55))
        d3.ellipse((595, 420, 645, 470), fill=(245, 245, 245))

        full_dist = hamming_distance_hex(
            compute_popup_signature(modal_orig)[0],
            compute_popup_signature(modal_reskin)[0],
        )
        card_dist = hamming_distance_hex(
            compute_card_dhash(modal_orig),
            compute_card_dhash(modal_reskin),
        )
        self.assertGreater(full_dist, 24)
        self.assertLessEqual(card_dist, 22)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            traj_dir = root / "traj"
            seed_db = LayeredExperienceDB(
                PACKAGE_NAME, archetype="farming", repo_root=root, trajectory_dir=traj_dir
            )
            seed_db.register_popup_reflex(
                modal_orig,
                action_type="tap",
                x=359,
                y=1210,
                label="plant_all_herbs",
                scope="archetype",
            )
            assert seed_db.archetype_db is not None
            seed_db.archetype_db.update_q(
                "plot", "pest", effective=False, roi_diff=0.08, popup=True
            )
            seed_db.archetype_db.update_q(
                "plot", "pest", effective=False, roi_diff=0.08, popup=True
            )
            seed_db.register_popup_reflex(
                global_ad,
                action_type="tap",
                x=621,
                y=445,
                label="close_sky_redpacket_ad",
                scope="global",
            )
            seed_db.save(include_shared=True)

            # Brand-new farming reskin inherits BOTH reflexes and Q priors on Turn 1!
            new_farm_db = LayeredExperienceDB(
                "com.example.new_farm",
                archetype="farming",
                repo_root=root,
                trajectory_dir=traj_dir,
            )
            matched_card = new_farm_db.match_popup_reflex(modal_reskin)
            self.assertIsNotNone(matched_card)
            assert matched_card is not None
            self.assertEqual(matched_card.label, "plant_all_herbs")

            matched_global = new_farm_db.match_popup_reflex(global_ad)
            self.assertIsNotNone(matched_global)
            assert matched_global is not None
            self.assertEqual(matched_global.label, "close_sky_redpacket_ad")

            self.assertTrue(new_farm_db.is_pruned("plot", "pest"))
            board0 = analyze_frame(img0)
            actions = plan_fast_actions(board0, new_farm_db)
            self.assertFalse(any(a.visual_state == "pest" for a in actions))

    def test_dynamic_bubble_scanner_finds_harvest_and_seed_on_shifted_layout(
        self,
    ) -> None:
        # Build a completely reskinned green/earth courtyard with shifted plot positions
        img = Image.new("RGB", (720, 1506), (118, 156, 82))
        d = ImageDraw.Draw(img)
        # Generalized top-left currency & top-right WeChat bar
        d.rounded_rectangle((20, 65, 345, 130), radius=18, fill=(252, 248, 240))
        d.rounded_rectangle((365, 65, 700, 130), radius=18, fill=(248, 232, 110))
        d.ellipse((380, 75, 425, 120), fill=(40, 185, 75))
        # Bottom 4 nav icons
        for cx in (102, 270, 448, 622):
            d.ellipse((cx - 42, 1373, cx + 42, 1457), fill=(245, 225, 185))

        # Shifted Plot A at (180, 620): cash harvest bubble (WeChat bright green + white center)
        d.rectangle((120, 560, 240, 690), fill=(135, 92, 54))
        d.ellipse((142, 582, 218, 658), fill=(35, 195, 72))
        d.rectangle((165, 608, 195, 632), fill=(252, 252, 252))

        # Shifted Plot B at (530, 820): empty_seed bubble (white bubble over dark soil, no timer)
        d.rectangle((470, 760, 590, 900), fill=(135, 92, 54))
        d.ellipse((492, 782, 568, 858), fill=(252, 252, 252))
        d.ellipse((522, 812, 538, 828), fill=(155, 95, 45))

        # Shifted Plot C at (360, 620): growing_timer (white bubble + yellow pill below) -> must ignore!
        d.rectangle((300, 560, 420, 700), fill=(135, 92, 54))
        d.ellipse((322, 582, 398, 658), fill=(252, 252, 252))
        d.rounded_rectangle((318, 666, 402, 692), radius=8, fill=(248, 224, 115))

        scene, _, _ = classify_scene_adaptive(img)
        self.assertEqual(scene, "courtyard")

        bubbles = scan_dynamic_bubbles(img)
        cash_b = [b for b in bubbles if b.visual_state == "harvest_cash"]
        seed_b = [b for b in bubbles if b.visual_state == "empty_seed"]
        self.assertEqual(len(cash_b), 1)
        self.assertEqual(len(seed_b), 1)
        self.assertLessEqual(abs(cash_b[0].x - 180) + abs(cash_b[0].y - 620), 40)
        self.assertLessEqual(abs(seed_b[0].x - 530) + abs(seed_b[0].y - 820), 40)

        with tempfile.TemporaryDirectory() as tmp:
            db = LayeredExperienceDB(
                "com.example.shifted_farm",
                archetype="farming",
                repo_root=Path(tmp),
                trajectory_dir=Path(tmp) / "traj",
            )
            runner = FarmingArchetypeRunner(
                "com.example.shifted_farm", db, layout="auto"
            )
            board, actions, layout_used = runner.inspect_board(img)
            self.assertEqual(board.scene, "courtyard")
            self.assertEqual(layout_used, "dynamic_bubbles")
            self.assertEqual(len(actions), 2)
            self.assertEqual(actions[0].visual_state, "harvest_cash")
            self.assertEqual(actions[1].visual_state, "empty_seed")

    def test_playlist_runner_rotates_on_cooldown_and_skips_unknown_modal(self) -> None:
        img0 = Image.open(PROBE_0_PATH).convert("RGB")
        img1 = Image.open(PROBE_1_PATH).convert("RGB")

        # Idle courtyard (all plots cleared to soil / growing timer -> IDLE_NO_ACTIONS)
        idle_courtyard = img0.copy()
        d_idle = ImageDraw.Draw(idle_courtyard)
        # Clear empty_seed plot_1_2 and pest plot_2_1 to bare soil, and hide nav_2 badge
        d_idle.rectangle((190, 690, 300, 810), fill=(156, 102, 59))
        d_idle.rectangle((45, 845, 155, 975), fill=(156, 102, 59))
        d_idle.rectangle((240, 1325, 330, 1365), fill=(195, 175, 145))
        # Cover pond/pen restock bubbles with yellow timers so no actions remain
        d_idle.rounded_rectangle((110, 1166, 205, 1192), radius=8, fill=(248, 224, 120))
        d_idle.rounded_rectangle((515, 1166, 610, 1192), radius=8, fill=(248, 224, 120))

        # Game 3 starts with harvest_cash on plot_1_1, then transitions to idle_courtyard
        harvest_courtyard = idle_courtyard.copy()
        crop_cash = img1.crop((40, 680, 156, 842))
        harvest_courtyard.paste(crop_cash, (40, 680))

        unknown_modal = _make_modal_overlay(img1)

        per_app_frames = {
            "com.game.one": [_encode_jpeg(idle_courtyard)],
            "com.game.two": [_encode_jpeg(unknown_modal)],
            "com.game.three": [
                _encode_jpeg(harvest_courtyard),
                _encode_jpeg(idle_courtyard),
            ],
        }
        launched: list[str] = []
        active_pkg = ["com.game.one"]
        frame_idx = [0]
        seq = [100]
        commands: list[dict[str, Any]] = []
        lock = threading.Lock()

        class PlaylistHandler(http.server.BaseHTTPRequestHandler):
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
                        {"device_id": "mock-dev", "screenWidth": 1080, "screenHeight": 2259},
                    )
                    return
                if path.endswith("/status"):
                    self._send_json(
                        200,
                        {
                            "tracked_apps": [
                                {"package_name": "com.game.one", "enabled": True},
                                {"package_name": "com.game.two", "enabled": True},
                                {"package_name": "com.game.three", "enabled": True},
                            ]
                        },
                    )
                    return
                if path.endswith("/frame"):
                    with lock:
                        frames = per_app_frames[active_pkg[0]]
                        raw = frames[min(frame_idx[0], len(frames) - 1)]
                        cur_seq = seq[0]
                    self.send_response(200)
                    self.send_header("Content-Type", "image/jpeg")
                    self.send_header("Content-Length", str(len(raw)))
                    self.send_header("X-Frame-Seq", str(cur_seq))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                if path.endswith("/commands"):
                    with lock:
                        cmds = list(reversed(commands[-5:]))
                    self._send_json(200, {"commands": cmds})
                    return
                self._send_json(404, {"error": "not found"})

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0") or "0")
                body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
                path = self.path.split("?", 1)[0]
                if path.endswith("/commands/cancel_pending"):
                    self._send_json(200, {"cancelled": True})
                    return
                if path.endswith("/commands"):
                    with lock:
                        cmd_id = f"cmd-{len(commands) + 1}"
                        commands.append({"id": cmd_id, "status": "done", "payload": body})
                        if body.get("type") == "launch":
                            pkg = str(body["package_name"])
                            launched.append(pkg)
                            active_pkg[0] = pkg
                            frame_idx[0] = 0
                        else:
                            frames = per_app_frames[active_pkg[0]]
                            if frame_idx[0] + 1 < len(frames):
                                frame_idx[0] += 1
                        seq[0] += 1
                    self._send_json(200, {"id": cmd_id, "status": "queued"})
                    return
                self._send_json(404, {"error": "not found"})

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), PlaylistHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        host, port = server.server_address
        url = f"http://{host}:{port}"

        try:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                state_path = root / "playlist_state.json"
                unknown_dir = root / "unknown"
                traj_dir = root / "traj"
                reg = GameRegistry(repo_root=root)

                with DeviceController(
                    "mock-dev", base_url=url, guard=make_yysg_guard(), poll_interval_ms=5
                ) as ctrl:
                    res1 = run_playlist(
                        device_id="mock-dev",
                        base_url=url,
                        genre="farming",
                        max_cycles_per_game=2,
                        load_timeout_s=1.0,
                        default_cooldown_s=150,
                        on_unknown="skip",
                        registry=reg,
                        state_path=state_path,
                        repo_root=root,
                        unknown_dir=unknown_dir,
                        controller=ctrl,
                        poll_interval_s=0.05,
                        trajectory_dir=traj_dir,
                    )
                    self.assertEqual(res1["status"], "PLAYLIST_DONE")
                    self.assertEqual(
                        launched, ["com.game.one", "com.game.two", "com.game.three"]
                    )
                    statuses = {r["pkg"]: r["status"] for r in res1["results"]}
                    self.assertEqual(statuses["com.game.one"], "IDLE_NO_ACTIONS")
                    self.assertEqual(statuses["com.game.two"], "NEEDS_SLOW_BRAIN")
                    self.assertEqual(statuses["com.game.three"], "IDLE_NO_ACTIONS")
                    self.assertTrue(
                        Path(res1["results"][1]["frame_path"]).exists()
                    )

                    store = PlaylistStateStore(path=state_path)
                    self.assertTrue(store.is_on_cooldown("com.game.one"))
                    self.assertFalse(store.is_on_cooldown("com.game.two"))
                    self.assertTrue(store.is_on_cooldown("com.game.three"))

                    # Second pass: skips games 1 & 3 on cooldown, only launches game 2
                    launched.clear()
                    res2 = run_playlist(
                        device_id="mock-dev",
                        base_url=url,
                        genre="farming",
                        max_cycles_per_game=1,
                        load_timeout_s=1.0,
                        default_cooldown_s=150,
                        on_unknown="skip",
                        registry=reg,
                        state_path=state_path,
                        repo_root=root,
                        unknown_dir=unknown_dir,
                        controller=ctrl,
                        poll_interval_s=0.05,
                        trajectory_dir=traj_dir,
                    )
                    self.assertEqual(launched, ["com.game.two"])
                    statuses2 = {r["pkg"]: r["status"] for r in res2["results"]}
                    self.assertEqual(statuses2["com.game.one"], "SKIPPED_COOLDOWN")
                    self.assertEqual(statuses2["com.game.three"], "SKIPPED_COOLDOWN")
        finally:
            server.shutdown()
            server.server_close()

    def test_playlist_aborts_game_on_launch_failed_without_tapping_stale_screen(
        self,
    ) -> None:
        img0 = Image.open(PROBE_0_PATH).convert("RGB")
        stale_or_idle = img0.copy()
        d = ImageDraw.Draw(stale_or_idle)
        d.rectangle((190, 690, 300, 810), fill=(156, 102, 59))
        d.rectangle((45, 845, 155, 975), fill=(156, 102, 59))
        d.rectangle((240, 1325, 330, 1365), fill=(195, 175, 145))
        d.rounded_rectangle((110, 1166, 205, 1192), radius=8, fill=(248, 224, 120))
        d.rounded_rectangle((515, 1166, 610, 1192), radius=8, fill=(248, 224, 120))

        # Stale foreground screen happens to look like a harvestable courtyard,
        # so if launch failure were ignored, it would wrongly tap plot_1_1!
        img1 = Image.open(PROBE_1_PATH).convert("RGB")
        commands: list[dict[str, Any]] = []
        active_pkg = ["com.blocked.game"]
        seq = [1]
        lock = threading.Lock()

        class LaunchFailHandler(http.server.BaseHTTPRequestHandler):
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
                        {"device_id": "mock-dev", "screenWidth": 1080, "screenHeight": 2259},
                    )
                    return
                if path.endswith("/frame"):
                    frame_bytes = _encode_jpeg(
                        img1 if active_pkg[0] == "com.blocked.game" else stale_or_idle
                    )
                    self.send_response(200)
                    self.send_header("Content-Type", "image/jpeg")
                    self.send_header("Content-Length", str(len(frame_bytes)))
                    self.send_header("X-Frame-Seq", str(seq[0]))
                    self.end_headers()
                    self.wfile.write(frame_bytes)
                    return
                if path.endswith("/commands"):
                    with lock:
                        cmds = list(reversed(commands[-5:]))
                    self._send_json(200, {"commands": cmds})
                    return
                self._send_json(404, {"error": "not found"})

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0") or "0")
                body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
                if self.path.endswith("/commands"):
                    with lock:
                        cmd_id = f"cmd-{len(commands) + 1}"
                        status = "done"
                        detail = ""
                        if body.get("type") == "launch" and body.get("package_name") == "com.blocked.game":
                            status = "failed"
                            detail = "no_foreground_event"
                        elif body.get("type") == "launch":
                            active_pkg[0] = str(body["package_name"])
                        commands.append(
                            {
                                "id": cmd_id,
                                "status": status,
                                "detail": detail,
                                "payload": body,
                            }
                        )
                        seq[0] += 1
                    self._send_json(200, {"id": cmd_id, "status": "queued"})
                    return
                self._send_json(404, {"error": "not found"})

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), LaunchFailHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        host, port = server.server_address
        url = f"http://{host}:{port}"
        try:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                with DeviceController(
                    "mock-dev", base_url=url, guard=make_yysg_guard(), poll_interval_ms=5
                ) as ctrl:
                    res = run_playlist(
                        device_id="mock-dev",
                        base_url=url,
                        packages=["com.blocked.game", "com.game.good"],
                        max_cycles_per_game=2,
                        load_timeout_s=0.5,
                        home_retry_delay_s=0.01,
                        state_path=root / "playlist_state.json",
                        repo_root=root,
                        unknown_dir=root / "unknown",
                        controller=ctrl,
                        poll_interval_s=0.02,
                        trajectory_dir=root / "traj",
                    )
                self.assertEqual(res["status"], "PLAYLIST_DONE")
                by_pkg = {r["pkg"]: r for r in res["results"]}
                self.assertEqual(by_pkg["com.blocked.game"]["status"], "LAUNCH_FAILED")
                self.assertIn("SYSTEM_ALERT_WINDOW", by_pkg["com.blocked.game"]["hint"])
                self.assertEqual(by_pkg["com.game.good"]["status"], "IDLE_NO_ACTIONS")
                # Must have retried with key=home once, and emitted ZERO tap commands!
                types = [c["payload"].get("type") for c in commands]
                self.assertNotIn("tap", types)
                self.assertEqual(types.count("key"), 1)
                self.assertEqual(types.count("launch"), 3)
        finally:
            server.shutdown()
            server.server_close()

    def test_seeded_global_ad_sdk_modals_and_archetype_brew_reset(self) -> None:
        db = LayeredExperienceDB("com.example.reskin_probe", archetype="farming")
        # plot::pest remains pruned, while brew::brew_ready was reset to active (0.5).
        self.assertTrue(db.is_pruned("plot", "pest"))
        self.assertFalse(db.is_pruned("brew", "brew_ready"))

        yydny = Path("/tmp/reskin_yydny.jpg")
        if yydny.exists():
            m1 = db.match_popup_reflex(Image.open(yydny).convert("RGB"))
            self.assertIsNotNone(m1)
            assert m1 is not None
            self.assertEqual(m1.label, "close_playable_ad_exit_confirm")
            self.assertEqual((m1.x, m1.y), (360, 1025))

        fyzs = Path("/tmp/reskin_fyzs.jpg")
        if fyzs.exists():
            m2 = db.match_popup_reflex(Image.open(fyzs).convert("RGB"))
            self.assertIsNotNone(m2)
            assert m2 is not None
            self.assertEqual(m2.label, "close_15s_fast_reward_ad_modal")
            self.assertEqual((m2.x, m2.y), (644, 1448))

        reg = GameRegistry()
        self.assertEqual(len(reg.list_packages()), 28)

    def test_safe_humanized_jitter_varies_coords_without_entering_forbidden_zone(
        self,
    ) -> None:
        img = Image.open(PROBE_1_PATH).convert("RGB")
        state = _MockDeviceState([img])
        server, url = _start_mock_server(state)
        guard = make_yysg_guard()
        try:
            with DeviceController(
                "mock-dev",
                base_url=url,
                guard=guard,
                poll_interval_ms=5,
                jitter_px=6.0,
                delay_jitter_ratio=0.18,
            ) as ctrl:
                # 1. Near forbidden zone boundary: global_speedup_ad is (50, 1230, 215, 1315).
                # (218, 1270) is safe, only 3px right of x2=215. No jittered point may enter forbidden zone!
                near_pts = set()
                for _ in range(25):
                    res = ctrl.execute_tap(218, 1270, check_settle=False)
                    self.assertIsNone(
                        guard.check_point(res.frame_x, res.frame_y, frame_w=720, frame_h=1506)
                    )
                    self.assertLessEqual(abs(res.frame_x - 218), 6)
                    self.assertLessEqual(abs(res.frame_y - 1270), 6)
                    near_pts.add((res.frame_x, res.frame_y))
                self.assertGreater(len(near_pts), 1)

                # 2. Well inside safe playfield: coords vary organically across taps.
                safe_pts = set()
                for _ in range(25):
                    res = ctrl.execute_tap(360, 750, check_settle=False)
                    self.assertIsNone(
                        guard.check_point(res.frame_x, res.frame_y, frame_w=720, frame_h=1506)
                    )
                    self.assertLessEqual(abs(res.frame_x - 360), 6)
                    self.assertLessEqual(abs(res.frame_y - 750), 6)
                    safe_pts.add((res.frame_x, res.frame_y))
                self.assertGreater(len(safe_pts), 3)

                # 3. Delay jitter stays within [1 - 0.18, 1 + 0.18] and varies.
                delays = {round(ctrl._jitter_delay_s(500), 6) for _ in range(20)}
                self.assertGreater(len(delays), 3)
                for d in delays:
                    self.assertGreaterEqual(d, 0.5 * 0.82 - 1e-6)
                    self.assertLessEqual(d, 0.5 * 1.18 + 1e-6)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
