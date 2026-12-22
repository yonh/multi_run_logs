"""Guarded execution bridge for local VLM mobile_use proposals."""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass
from typing import Any, Callable, Optional, Sequence

from .controller import DeviceController, ForbiddenZoneViolation, FrameSnapshot
from .local_vlm import MobileUseAction, normalized_point_to_frame


@dataclass(frozen=True)
class AllowedRegion:
    x1: int
    y1: int
    x2: int
    y2: int
    name: str = "allowed_roi"

    def contains(self, x: int, y: int) -> bool:
        return self.x1 <= x <= self.x2 and self.y1 <= y <= self.y2

    def as_tuple(self) -> tuple[int, int, int, int]:
        return self.x1, self.y1, self.x2, self.y2

    @classmethod
    def parse(cls, spec: str) -> "AllowedRegion":
        parts = [p.strip() for p in spec.split(",") if p.strip()]
        if len(parts) not in (4, 5):
            raise ValueError("ROI must be x1,y1,x2,y2[,name]")
        x1, y1, x2, y2 = [int(float(v)) for v in parts[:4]]
        if x2 < x1 or y2 < y1:
            raise ValueError("ROI x2/y2 must be >= x1/y1")
        return cls(x1, y1, x2, y2, name=parts[4] if len(parts) == 5 else "allowed_roi")


@dataclass(frozen=True)
class VLMExecutionPolicy:
    allowed_actions: Sequence[str] = ("click", "wait", "system_button")
    allowed_region: Optional[AllowedRegion] = None
    allowed_system_buttons: Sequence[str] = ("back", "home")
    max_wait_s: float = 5.0
    coordinate_scale: int = 999
    snap_point: Optional[tuple[int, int]] = None
    verify_region: Optional[AllowedRegion] = None
    expect_scene: Optional[str] = None


@dataclass
class GuardedExecutionResult:
    status: str
    reason: str
    action: Optional[str] = None
    frame_xy: Optional[tuple[int, int]] = None
    model_frame_xy: Optional[tuple[int, int]] = None
    device_xy: Optional[tuple[int, int]] = None
    cmd_id: str = ""
    cmd_status: str = ""
    ack_ms: float = 0.0
    roi_diff: float = 0.0
    effective: bool = False
    before_seq: int = 0
    after_seq: int = 0
    duration_ms: float = 0.0
    region_name: Optional[str] = None
    post_scene: Optional[str] = None
    post_scene_confidence: float = 0.0
    expected_scene: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        return out


def _result(
    status: str,
    reason: str,
    action: MobileUseAction,
    started: float,
    **kwargs: Any,
) -> GuardedExecutionResult:
    return GuardedExecutionResult(
        status=status,
        reason=reason,
        action=action.action,
        duration_ms=(time.monotonic() - started) * 1000.0,
        **kwargs,
    )


def _classify_post_scene(
    after_frame: Optional[FrameSnapshot],
    scene_checker: Optional[Callable[[Any], tuple[str, float]]],
) -> tuple[Optional[str], float]:
    if after_frame is None or scene_checker is None:
        return None, 0.0
    try:
        scene, confidence = scene_checker(after_frame.image)
        return str(scene), float(confidence)
    except Exception:
        return "scene_check_error", 0.0


def _finish_tap_result(
    tap: Any,
    action: MobileUseAction,
    started: float,
    policy: VLMExecutionPolicy,
    frame_xy: Optional[tuple[int, int]] = None,
    model_frame_xy: Optional[tuple[int, int]] = None,
    device_xy: Optional[tuple[int, int]] = None,
    region_name: Optional[str] = None,
    scene_checker: Optional[Callable[[Any], tuple[str, float]]] = None,
) -> GuardedExecutionResult:
    post_scene, post_confidence = _classify_post_scene(tap.after_frame, scene_checker)
    status = "executed" if tap.ok else "failed"
    reason = f"{action.action} command status {tap.cmd_status}; roi_diff={tap.roi_diff:.4f}"
    if policy.expect_scene:
        if post_scene == policy.expect_scene:
            reason += f"; post_scene={post_scene}"
        elif tap.ok:
            status = "verification_failed"
            reason += f"; expected scene {policy.expect_scene}, got {post_scene}"
    return _result(
        status,
        reason,
        action,
        started,
        frame_xy=frame_xy,
        model_frame_xy=model_frame_xy,
        device_xy=device_xy,
        cmd_id=tap.cmd_id,
        cmd_status=tap.cmd_status,
        ack_ms=tap.ack_ms,
        roi_diff=tap.roi_diff,
        effective=tap.effective,
        before_seq=tap.before_seq,
        after_seq=tap.after_seq,
        region_name=region_name,
        post_scene=post_scene,
        post_scene_confidence=post_confidence,
        expected_scene=policy.expect_scene,
    )


def execute_mobile_action(
    ctrl: DeviceController,
    action: MobileUseAction,
    policy: Optional[VLMExecutionPolicy] = None,
    before_frame: Optional[FrameSnapshot] = None,
    dry_run: bool = True,
    scene_checker: Optional[Callable[[Any], tuple[str, float]]] = None,
) -> GuardedExecutionResult:
    started = time.monotonic()
    policy = policy or VLMExecutionPolicy()
    if action.action not in set(policy.allowed_actions):
        return _result(
            "unsupported",
            f"action {action.action!r} is not in executor allowlist",
            action,
            started,
        )

    if action.action == "wait":
        try:
            requested_wait = float(action.arguments.get("time", action.arguments.get("duration", 1.0)))
        except (TypeError, ValueError):
            requested_wait = 1.0
        wait_s = min(max(0.2, requested_wait), float(policy.max_wait_s))
        if not dry_run:
            time.sleep(wait_s)
        return _result(
            "dry_run" if dry_run else "executed",
            f"wait {wait_s:.1f}s",
            action,
            started,
        )

    if action.action == "system_button":
        button = str(action.arguments.get("button") or "").strip().lower()
        if button not in set(policy.allowed_system_buttons):
            return _result(
                "blocked",
                f"system_button {button!r} is not allowed",
                action,
                started,
            )
        if before_frame is None:
            before_frame = ctrl.fetch_frame()
        if dry_run:
            return _result(
                "dry_run",
                f"would press system button {button}",
                action,
                started,
                before_seq=before_frame.seq,
                after_seq=before_frame.seq,
            )
        tap = ctrl.execute_key(button, before_frame=before_frame)
        return _finish_tap_result(
            tap,
            action,
            started,
            policy,
            scene_checker=scene_checker,
        )

    if action.action != "click":
        return _result(
            "unsupported",
            f"action {action.action!r} is recognized but not implemented in safe executor v1",
            action,
            started,
        )

    point = action.coordinate
    if point is None:
        return _result("invalid", "click missing valid normalized coordinate", action, started)
    if before_frame is None:
        before_frame = ctrl.fetch_frame()
    model_frame_xy = normalized_point_to_frame(
        point,
        before_frame.frame_w,
        before_frame.frame_h,
        coordinate_scale=policy.coordinate_scale,
    )
    frame_xy = model_frame_xy
    region_name = policy.allowed_region.name if policy.allowed_region else None
    if policy.allowed_region is not None and not policy.allowed_region.contains(*frame_xy):
        return _result(
            "blocked",
            f"click {frame_xy} outside allowed ROI {policy.allowed_region.as_tuple()}",
            action,
            started,
            frame_xy=frame_xy,
            model_frame_xy=model_frame_xy,
            device_xy=None,
            region_name=region_name,
        )
    try:
        ctrl.guard.assert_tap_safe(
            frame_xy[0], frame_xy[1], frame_w=before_frame.frame_w, frame_h=before_frame.frame_h
        )
    except ForbiddenZoneViolation as exc:
        return _result(
            "blocked",
            f"forbidden zone: {exc}",
            action,
            started,
            frame_xy=frame_xy,
            model_frame_xy=model_frame_xy,
            device_xy=None,
            region_name=region_name,
        )

    if policy.snap_point is not None:
        snap_x, snap_y = policy.snap_point
        if policy.allowed_region is not None and not policy.allowed_region.contains(snap_x, snap_y):
            return _result(
                "blocked",
                f"snap point {policy.snap_point} outside allowed ROI {policy.allowed_region.as_tuple()}",
                action,
                started,
                frame_xy=(snap_x, snap_y),
                model_frame_xy=model_frame_xy,
                device_xy=None,
                region_name=region_name,
            )
        try:
            ctrl.guard.assert_tap_safe(
                snap_x, snap_y, frame_w=before_frame.frame_w, frame_h=before_frame.frame_h
            )
        except ForbiddenZoneViolation as exc:
            return _result(
                "blocked",
                f"snap point forbidden zone: {exc}",
                action,
                started,
                frame_xy=(snap_x, snap_y),
                model_frame_xy=model_frame_xy,
                device_xy=None,
                region_name=region_name,
            )
        frame_xy = (snap_x, snap_y)

    device_xy = ctrl.frame_to_device(
        frame_xy[0], frame_xy[1], frame_w=before_frame.frame_w, frame_h=before_frame.frame_h
    )
    if dry_run:
        return _result(
            "dry_run",
            "all safety checks passed; use execute mode to dispatch",
            action,
            started,
            frame_xy=frame_xy,
            model_frame_xy=model_frame_xy,
            device_xy=device_xy,
            before_seq=before_frame.seq,
            after_seq=before_frame.seq,
            region_name=region_name,
        )

    tap = ctrl.execute_tap(
        frame_xy[0],
        frame_xy[1],
        roi=policy.verify_region.as_tuple() if policy.verify_region else None,
        before_frame=before_frame,
    )
    return _finish_tap_result(
        tap,
        action,
        started,
        policy,
        frame_xy=frame_xy,
        model_frame_xy=model_frame_xy,
        device_xy=device_xy,
        region_name=region_name,
        scene_checker=scene_checker,
    )
