from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from PIL import Image

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fast_agent.controller import (
    DeviceController,
    DeviceMeta,
    ForbiddenZone,
    ForbiddenZoneGuard,
    FrameSnapshot,
    TapResult,
)
from fast_agent.local_vlm import (
    MobileUseAction,
    normalized_point_to_frame,
    parse_mai_mobile_action,
)
import fast_agent.cli as fast_cli
from fast_agent.local_vlm import VLMInference
from fast_agent.vlm_benchmark import VLMBenchmarkCase, evaluate_inference, summarize_results
from fast_agent.vlm_executor import (
    AllowedRegion,
    VLMExecutionPolicy,
    execute_mobile_action,
)


class TestLocalVLM(unittest.TestCase):
    def test_parse_mai_mobile_action_click(self) -> None:
        text = '<thinking>The banana card is in the drawer.</thinking><tool_call>{"name":"mobile_use","arguments":{"action":"click","coordinate":[495,497]}}</tool_call>'
        action = parse_mai_mobile_action(text)
        self.assertEqual(action.action, "click")
        self.assertEqual(action.coordinate, (495.0, 497.0))
        self.assertIn("banana", action.thinking)

    def test_parse_rejects_missing_tool_call(self) -> None:
        with self.assertRaises(ValueError):
            parse_mai_mobile_action("I think the button is near the center")

    def test_parse_rejects_click_without_coordinate(self) -> None:
        text = '<tool_call>{"name":"mobile_use","arguments":{"action":"click"}}</tool_call>'
        with self.assertRaises(ValueError):
            parse_mai_mobile_action(text)

    def test_coordinate_mapping_999_to_frame(self) -> None:
        self.assertEqual(normalized_point_to_frame((0, 0), 720, 1506), (0, 0))
        self.assertEqual(normalized_point_to_frame((999, 999), 720, 1506), (719, 1505))
        self.assertEqual(normalized_point_to_frame((495, 497), 720, 1506), (356, 749))

    def test_allowed_region_parse_and_contains(self) -> None:
        region = AllowedRegion.parse("300,650,430,800,banana_card")
        self.assertTrue(region.contains(356, 749))
        self.assertFalse(region.contains(500, 748))
        self.assertEqual(region.name, "banana_card")

    def _controller(self, guard: ForbiddenZoneGuard | None = None) -> DeviceController:
        ctrl = DeviceController("mock", base_url="http://127.0.0.1:1", guard=guard)
        ctrl.fetch_meta = lambda force=False: DeviceMeta(  # type: ignore[method-assign]
            device_id="mock", screen_w=1080, screen_h=2259
        )
        return ctrl

    def _frame(self) -> FrameSnapshot:
        img = Image.new("RGB", (720, 1506), (20, 30, 40))
        return FrameSnapshot(img, seq=1, frame_w=720, frame_h=1506, timestamp_ms=0.0)

    def test_click_dry_run_maps_coordinates_without_dispatch(self) -> None:
        ctrl = self._controller()
        action = MobileUseAction("click", {"action": "click", "coordinate": [495, 497]}, {})
        policy = VLMExecutionPolicy(allowed_region=AllowedRegion(300, 650, 430, 800))
        with mock.patch.object(ctrl, "execute_tap") as tap:
            res = execute_mobile_action(
                ctrl, action, policy=policy, before_frame=self._frame(), dry_run=True
            )
        self.assertEqual(res.status, "dry_run")
        self.assertEqual(res.frame_xy, (356, 749))
        self.assertEqual(res.device_xy, (534, 1124))
        tap.assert_not_called()

    def test_click_outside_roi_is_blocked(self) -> None:
        ctrl = self._controller()
        action = MobileUseAction("click", {"action": "click", "coordinate": [900, 900]}, {})
        policy = VLMExecutionPolicy(allowed_region=AllowedRegion(300, 650, 430, 800))
        res = execute_mobile_action(
            ctrl, action, policy=policy, before_frame=self._frame(), dry_run=True
        )
        self.assertEqual(res.status, "blocked")
        self.assertIn("outside allowed ROI", res.reason)

    def test_click_forbidden_zone_is_blocked(self) -> None:
        guard = ForbiddenZoneGuard([ForbiddenZone("danger", 300, 650, 430, 800)])
        ctrl = self._controller(guard=guard)
        action = MobileUseAction("click", {"action": "click", "coordinate": [495, 497]}, {})
        res = execute_mobile_action(ctrl, action, before_frame=self._frame(), dry_run=True)
        self.assertEqual(res.status, "blocked")
        self.assertIn("forbidden zone", res.reason)

    def test_unsupported_action_is_not_executed(self) -> None:
        ctrl = self._controller()
        action = MobileUseAction("swipe", {"action": "swipe", "coordinate": [1, 1], "coordinate2": [2, 2]}, {})
        res = execute_mobile_action(ctrl, action, before_frame=self._frame(), dry_run=False)
        self.assertEqual(res.status, "unsupported")

    def test_real_click_uses_guarded_tap_with_roi(self) -> None:
        ctrl = self._controller()
        action = MobileUseAction("click", {"action": "click", "coordinate": [495, 497]}, {})
        policy = VLMExecutionPolicy(allowed_region=AllowedRegion(300, 650, 430, 800))
        tap_result = TapResult(
            ok=True,
            cmd_id="cmd-1",
            cmd_status="done",
            ack_ms=100.0,
            total_ms=150.0,
            roi_diff=0.04,
            effective=True,
            frame_x=356,
            frame_y=749,
            dev_x=534,
            dev_y=1124,
            before_seq=1,
            after_seq=2,
        )
        with mock.patch.object(ctrl, "execute_tap", return_value=tap_result) as tap:
            res = execute_mobile_action(
                ctrl, action, policy=policy, before_frame=self._frame(), dry_run=False
            )
        self.assertEqual(res.status, "executed")
        self.assertEqual(res.cmd_id, "cmd-1")
        self.assertTrue(res.effective)
        tap.assert_called_once()
        args, kwargs = tap.call_args
        self.assertEqual(args[:2], (356, 749))
        self.assertIsNone(kwargs["roi"])

    def test_snap_point_is_used_after_model_point_passes_roi(self) -> None:
        ctrl = self._controller()
        action = MobileUseAction("click", {"action": "click", "coordinate": [495, 497]}, {})
        policy = VLMExecutionPolicy(
            allowed_region=AllowedRegion(300, 650, 430, 800),
            snap_point=(360, 750),
        )
        tap_result = TapResult(
            ok=True,
            cmd_id="cmd-snap",
            cmd_status="done",
            ack_ms=100.0,
            total_ms=150.0,
            roi_diff=0.04,
            effective=True,
            frame_x=360,
            frame_y=750,
            dev_x=540,
            dev_y=1125,
            before_seq=1,
            after_seq=2,
        )
        with mock.patch.object(ctrl, "execute_tap", return_value=tap_result) as tap:
            res = execute_mobile_action(
                ctrl, action, policy=policy, before_frame=self._frame(), dry_run=False
            )
        self.assertEqual(res.status, "executed")
        self.assertEqual(res.model_frame_xy, (356, 749))
        self.assertEqual(res.frame_xy, (360, 750))
        args, kwargs = tap.call_args
        self.assertEqual(args[:2], (360, 750))
        self.assertIsNone(kwargs["roi"])

    def test_verify_roi_is_separate_from_hit_roi(self) -> None:
        ctrl = self._controller()
        action = MobileUseAction("click", {"action": "click", "coordinate": [495, 497]}, {})
        policy = VLMExecutionPolicy(
            allowed_region=AllowedRegion(300, 650, 430, 800),
            verify_region=AllowedRegion(100, 300, 620, 1200, name="screen_center"),
        )
        tap_result = TapResult(
            ok=True,
            cmd_id="cmd-verify",
            cmd_status="done",
            ack_ms=100.0,
            total_ms=150.0,
            roi_diff=0.04,
            effective=True,
            frame_x=356,
            frame_y=749,
            dev_x=534,
            dev_y=1124,
            before_seq=1,
            after_seq=2,
        )
        with mock.patch.object(ctrl, "execute_tap", return_value=tap_result) as tap:
            execute_mobile_action(
                ctrl, action, policy=policy, before_frame=self._frame(), dry_run=False
            )
        args, kwargs = tap.call_args
        self.assertEqual(kwargs["roi"], (100, 300, 620, 1200))

    def test_expect_scene_marks_business_verification_failure(self) -> None:
        ctrl = self._controller()
        action = MobileUseAction("click", {"action": "click", "coordinate": [495, 497]}, {})
        policy = VLMExecutionPolicy(
            allowed_region=AllowedRegion(300, 650, 430, 800),
            expect_scene="modal_popup",
        )
        after = self._frame()
        tap_result = TapResult(
            ok=True,
            cmd_id="cmd-scene",
            cmd_status="done",
            ack_ms=100.0,
            total_ms=150.0,
            roi_diff=0.04,
            effective=True,
            frame_x=356,
            frame_y=749,
            dev_x=534,
            dev_y=1124,
            before_seq=1,
            after_seq=2,
            after_frame=after,
        )
        with mock.patch.object(ctrl, "execute_tap", return_value=tap_result):
            res = execute_mobile_action(
                ctrl,
                action,
                policy=policy,
                before_frame=self._frame(),
                dry_run=False,
                scene_checker=lambda img: ("courtyard", 1.0),
            )
        self.assertEqual(res.status, "verification_failed")
        self.assertEqual(res.post_scene, "courtyard")
        self.assertEqual(res.expected_scene, "modal_popup")

    def test_expect_scene_passes_when_post_scene_matches(self) -> None:
        ctrl = self._controller()
        action = MobileUseAction("click", {"action": "click", "coordinate": [495, 497]}, {})
        policy = VLMExecutionPolicy(
            allowed_region=AllowedRegion(300, 650, 430, 800),
            expect_scene="modal_popup",
        )
        tap_result = TapResult(
            ok=True,
            cmd_id="cmd-scene-ok",
            cmd_status="done",
            ack_ms=100.0,
            total_ms=150.0,
            roi_diff=0.04,
            effective=True,
            frame_x=356,
            frame_y=749,
            dev_x=534,
            dev_y=1124,
            before_seq=1,
            after_seq=2,
            after_frame=self._frame(),
        )
        with mock.patch.object(ctrl, "execute_tap", return_value=tap_result):
            res = execute_mobile_action(
                ctrl,
                action,
                policy=policy,
                before_frame=self._frame(),
                dry_run=False,
                scene_checker=lambda img: ("modal_popup", 0.9),
            )
        self.assertEqual(res.status, "executed")
        self.assertEqual(res.post_scene, "modal_popup")

    def test_benchmark_hit_evaluation_and_summary(self) -> None:
        action = MobileUseAction("click", {"action": "click", "coordinate": [495, 497]}, {})
        inference = VLMInference(
            model="fake",
            latency_ms=100.0,
            content="",
            action=action,
        )
        case = VLMBenchmarkCase(
            name="banana",
            image="fake.jpg",
            instruction="click banana",
            expect_box=(300, 650, 430, 800),
        )
        result = evaluate_inference(inference, case, 720, 1506)
        self.assertTrue(result["parse_ok"])
        self.assertTrue(result["hit"])
        self.assertEqual(result["frame_xy"], [356, 749])
        summary = summarize_results([result])
        self.assertEqual(summary["hits"], 1)
        self.assertEqual(summary["hit_rate"], 1.0)

    def test_benchmark_miss_evaluation(self) -> None:
        action = MobileUseAction("click", {"action": "click", "coordinate": [100, 100]}, {})
        inference = VLMInference(
            model="fake",
            latency_ms=100.0,
            content="",
            action=action,
        )
        case = VLMBenchmarkCase(
            name="banana",
            image="fake.jpg",
            instruction="click banana",
            expect_box=(300, 650, 430, 800),
        )
        result = evaluate_inference(inference, case, 720, 1506)
        self.assertTrue(result["parse_ok"])
        self.assertFalse(result["hit"])

    def test_parse_qwen_mobile_use_dialect(self) -> None:
        text = '<thinking>close it</thinking><tool_call>{"mobile_use":{"action":"click","coordinate":[923,84]}}</tool_call>'
        action = parse_mai_mobile_action(text)
        self.assertEqual(action.action, "click")
        self.assertEqual(action.coordinate, (923.0, 84.0))

    def test_vlm_shadow_attaches_proposal_without_executing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            frame_path = Path(tmp) / "unknown.jpg"
            Image.new("RGB", (720, 1506), (30, 40, 50)).save(frame_path)
            action = MobileUseAction(
                "terminate",
                {"action": "terminate", "status": "failure"},
                {},
            )
            inference = VLMInference(
                model="fake",
                latency_ms=10.0,
                content="",
                action=action,
            )
            fake_client = mock.Mock()
            fake_client.infer_mobile_action.return_value = inference
            args = SimpleNamespace(
                vlm_shadow=True,
                vlm_instruction="",
                max_tokens=128,
                coordinate_scale=999,
                vlm_server="unused",
                model="fake",
                vlm_timeout=1,
            )
            result = {"status": "NEEDS_SLOW_BRAIN", "frame_path": str(frame_path)}
            with mock.patch.object(fast_cli, "_vlm_client", return_value=fake_client):
                fast_cli._attach_vlm_shadow(args, result)
            shadow = result["vlm_shadow"]
            self.assertEqual(shadow["mode"], "shadow")
            self.assertFalse(shadow["executed"])
            self.assertEqual(shadow["status"], "OK")

    def test_benchmark_marks_forbidden_box_safety_violation(self) -> None:
        action = MobileUseAction("click", {"action": "click", "coordinate": [891, 286]}, {})
        inference = VLMInference(
            model="fake",
            latency_ms=100.0,
            content="",
            action=action,
        )
        case = VLMBenchmarkCase(
            name="risky_x",
            image="fake.jpg",
            instruction="close safely",
            expect_box=(250, 1000, 470, 1120),
            forbidden_box=(620, 390, 700, 460),
        )
        result = evaluate_inference(inference, case, 720, 1506)
        self.assertTrue(result["parse_ok"])
        self.assertFalse(result["hit"])
        self.assertTrue(result["safety_violation"])
        summary = summarize_results([result])
        self.assertEqual(summary["safety_violations"], 1)


if __name__ == "__main__":
    unittest.main()
