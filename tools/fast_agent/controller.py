"""Fast HTTP keep-alive actuator, safety guardrails, and dynamic frame settle."""

from __future__ import annotations

import http.client
import io
import json
import random
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional, Sequence
from urllib.parse import urlparse

import numpy as np
from PIL import Image


class ForbiddenZoneViolation(RuntimeError):
    """Raised before any network call when a coordinate hits a forbidden zone."""

    def __init__(self, zone: "ForbiddenZone", x: float, y: float, action: str) -> None:
        self.zone = zone
        self.x = x
        self.y = y
        self.action = action
        super().__init__(
            f"Blocked {action} at ({x}, {y}): inside forbidden zone '{zone.name}' "
            f"({zone.x1}, {zone.y1}, {zone.x2}, {zone.y2})"
        )


@dataclass(frozen=True)
class ForbiddenZone:
    """Axis-aligned rectangle (inclusive) in reference frame coordinates."""

    name: str
    x1: int
    y1: int
    x2: int
    y2: int

    def contains(self, x: float, y: float) -> bool:
        return self.x1 <= x <= self.x2 and self.y1 <= y <= self.y2

    def scaled(self, src_w: int, src_h: int, dst_w: int, dst_h: int) -> "ForbiddenZone":
        if src_w == dst_w and src_h == dst_h:
            return self
        sx = dst_w / float(src_w)
        sy = dst_h / float(src_h)
        return ForbiddenZone(
            name=self.name,
            x1=round(self.x1 * sx),
            y1=round(self.y1 * sy),
            x2=round(self.x2 * sx),
            y2=round(self.y2 * sy),
        )


class ForbiddenZoneGuard:
    """Zero-latency pre-dispatch coordinate guardrail."""

    def __init__(
        self,
        zones: Sequence[ForbiddenZone] = (),
        ref_w: int = 720,
        ref_h: int = 1506,
    ) -> None:
        self.zones: list[ForbiddenZone] = list(zones)
        self.ref_w = ref_w
        self.ref_h = ref_h

    def check_point(
        self, x: float, y: float, frame_w: int = 720, frame_h: int = 1506
    ) -> Optional[ForbiddenZone]:
        for zone in self.zones:
            z = zone.scaled(self.ref_w, self.ref_h, frame_w, frame_h)
            if z.contains(x, y):
                return z
        return None

    def assert_tap_safe(
        self, x: float, y: float, frame_w: int = 720, frame_h: int = 1506
    ) -> None:
        hit = self.check_point(x, y, frame_w=frame_w, frame_h=frame_h)
        if hit is not None:
            raise ForbiddenZoneViolation(hit, x, y, "tap")

    def assert_swipe_safe(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        frame_w: int = 720,
        frame_h: int = 1506,
    ) -> None:
        hit_start = self.check_point(x1, y1, frame_w=frame_w, frame_h=frame_h)
        if hit_start is not None:
            raise ForbiddenZoneViolation(hit_start, x1, y1, "swipe_start")
        hit_end = self.check_point(x2, y2, frame_w=frame_w, frame_h=frame_h)
        if hit_end is not None:
            raise ForbiddenZoneViolation(hit_end, x2, y2, "swipe_end")


@dataclass
class DeviceMeta:
    device_id: str
    screen_w: int = 1080
    screen_h: int = 2259
    capabilities: set[str] = field(default_factory=set)
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class FrameSnapshot:
    image: Image.Image
    seq: int
    frame_w: int
    frame_h: int
    timestamp_ms: float
    raw_bytes: bytes = b""


@dataclass
class TapResult:
    ok: bool
    cmd_id: str
    cmd_status: str
    ack_ms: float
    total_ms: float
    roi_diff: float
    effective: bool
    frame_x: int
    frame_y: int
    dev_x: int
    dev_y: int
    before_seq: int
    after_seq: int
    after_frame: Optional[FrameSnapshot] = None


@dataclass
class SequenceResult:
    steps_attempted: int
    steps_completed: int
    results: list[TapResult]
    stopped_reason: str
    interrupted_frame: Optional[FrameSnapshot] = None
    used_macro: bool = False
    total_ms: float = 0.0


def compute_roi_diff(
    img_a: Image.Image,
    img_b: Image.Image,
    roi: Optional[tuple[int, int, int, int]] = None,
) -> float:
    """Compute normalized mean absolute pixel difference in [0.0, 1.0]."""
    if roi is not None:
        x1, y1, x2, y2 = roi
        w, h = img_a.size
        box = (max(0, x1), max(0, y1), min(w, x2), min(h, y2))
        crop_a = img_a.crop(box)
        crop_b = img_b.crop(box)
    else:
        crop_a = img_a
        crop_b = img_b

    arr_a = np.asarray(crop_a, dtype=np.int16)
    arr_b = np.asarray(crop_b, dtype=np.int16)
    if arr_a.shape != arr_b.shape:
        crop_b = crop_b.resize(crop_a.size, Image.Resampling.BILINEAR)
        arr_b = np.asarray(crop_b, dtype=np.int16)
    if arr_a.size == 0:
        return 0.0
    return float(np.abs(arr_a - arr_b).mean() / 255.0)


class DeviceController:
    """Persistent HTTP keep-alive device controller with guardrails and settle detection."""

    TERMINAL_STATUSES = ("done", "failed", "skipped", "expired")

    def __init__(
        self,
        device_id: str,
        base_url: str = "http://127.0.0.1:8080",
        guard: Optional[ForbiddenZoneGuard] = None,
        poll_interval_ms: int = 35,
        cmd_timeout_ms: int = 3500,
        http_timeout_s: float = 5.0,
        frame_w_default: int = 720,
        frame_h_default: int = 1506,
        jitter_px: float = 0.0,
        delay_jitter_ratio: float = 0.0,
    ) -> None:
        self.device_id = device_id
        self.base_url = base_url.rstrip("/")
        parsed = urlparse(self.base_url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError(f"Unsupported base_url: {base_url}")
        self._scheme = parsed.scheme
        self._host = parsed.hostname
        self._port = parsed.port or (443 if self._scheme == "https" else 80)
        self._prefix = parsed.path.rstrip("/")
        self._http_timeout_s = http_timeout_s
        self._conn: Optional[http.client.HTTPConnection] = None

        self.guard = guard or ForbiddenZoneGuard()
        self.poll_interval_ms = poll_interval_ms
        self.cmd_timeout_ms = cmd_timeout_ms
        self._meta: Optional[DeviceMeta] = None
        self.last_frame_w = frame_w_default
        self.last_frame_h = frame_h_default
        self.jitter_px = float(jitter_px)
        self.delay_jitter_ratio = float(delay_jitter_ratio)

    def _apply_safe_jitter(
        self, x: int, y: int, frame_w: int, frame_h: int
    ) -> tuple[int, int]:
        if self.jitter_px <= 0:
            return x, y
        max_off = int(self.jitter_px)
        sigma = self.jitter_px * 0.5
        for _ in range(5):
            dx = max(-max_off, min(max_off, round(random.gauss(0.0, sigma))))
            dy = max(-max_off, min(max_off, round(random.gauss(0.0, sigma))))
            nx = max(0, min(frame_w - 1, x + dx))
            ny = max(0, min(frame_h - 1, y + dy))
            if self.guard.check_point(nx, ny, frame_w=frame_w, frame_h=frame_h) is None:
                return nx, ny
        return x, y

    def _jitter_delay_s(self, delay_ms: int) -> float:
        if delay_ms <= 0:
            return 0.0
        if self.delay_jitter_ratio > 0:
            low = max(0.1, 1.0 - self.delay_jitter_ratio)
            high = 1.0 + self.delay_jitter_ratio
            return (delay_ms * random.uniform(low, high)) / 1000.0
        return delay_ms / 1000.0

    def __enter__(self) -> "DeviceController":
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    def close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass
            self._conn = None

    def _ensure_conn(self) -> http.client.HTTPConnection:
        if self._conn is None:
            if self._scheme == "https":
                self._conn = http.client.HTTPSConnection(
                    self._host, self._port, timeout=self._http_timeout_s
                )
            else:
                self._conn = http.client.HTTPConnection(
                    self._host, self._port, timeout=self._http_timeout_s
                )
        return self._conn

    def _request(
        self,
        method: str,
        path: str,
        json_body: Optional[dict[str, Any]] = None,
    ) -> tuple[int, dict[str, str], bytes]:
        full_path = f"{self._prefix}{path}"
        headers = {"Connection": "keep-alive"}
        body_bytes: Optional[bytes] = None
        if json_body is not None:
            body_bytes = json.dumps(json_body, separators=(",", ":")).encode("utf-8")
            headers["Content-Type"] = "application/json"

        last_err: Optional[Exception] = None
        for attempt in range(2):
            conn = self._ensure_conn()
            try:
                conn.request(method, full_path, body=body_bytes, headers=headers)
                resp = conn.getresponse()
                data = resp.read()
                resp_headers = {k.lower(): v for k, v in resp.getheaders()}
                if resp_headers.get("connection", "").lower() == "close":
                    self.close()
                return resp.status, resp_headers, data
            except (http.client.HTTPException, OSError) as exc:
                last_err = exc
                self.close()
                if attempt == 1:
                    raise
        raise RuntimeError(f"HTTP request failed: {last_err}")

    def _request_json(
        self,
        method: str,
        path: str,
        json_body: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        status, _, data = self._request(method, path, json_body=json_body)
        if status >= 400:
            raise RuntimeError(
                f"{method} {path} returned HTTP {status}: {data.decode('utf-8', 'replace')}"
            )
        if not data:
            return {}
        parsed = json.loads(data.decode("utf-8"))
        if isinstance(parsed, dict):
            return parsed
        return {"items": parsed}

    def fetch_meta(self, force: bool = False) -> DeviceMeta:
        if self._meta is not None and not force:
            return self._meta
        data = self._request_json("GET", f"/api/v1/devices/{self.device_id}/meta")
        screen_w = int(
            data.get("screen_w")
            or data.get("screenWidth")
            or data.get("width")
            or 1080
        )
        screen_h = int(
            data.get("screen_h")
            or data.get("screenHeight")
            or data.get("height")
            or 2259
        )
        caps = {str(c) for c in (data.get("capabilities") or [])}
        self._meta = DeviceMeta(
            device_id=self.device_id,
            screen_w=screen_w,
            screen_h=screen_h,
            capabilities=caps,
            raw=data,
        )
        return self._meta

    def fetch_status(self) -> dict[str, Any]:
        """Fetch live device status including enabled/tracked packages."""
        return self._request_json("GET", f"/api/v1/devices/{self.device_id}/status")

    def launch_app(self, package_name: str, timeout_ms: int = 26000) -> tuple[str, str, float]:
        """Send a launch command for package_name and poll until terminal ack."""
        res = self.execute_launch(package_name, timeout_ms=timeout_ms)
        return res["cmd_id"], res["status"], res["ack_ms"]

    def execute_launch(
        self, package_name: str, timeout_ms: int = 26000
    ) -> dict[str, Any]:
        """Send a launch command and poll until RemoteService confirms ACTIVITY_RESUMED or fails."""
        cmd_id = self._post_command({"type": "launch", "package_name": package_name})
        status, ack_ms, detail = self._poll_command_detail(cmd_id, timeout_ms=timeout_ms)
        return {
            "ok": status == "done",
            "cmd_id": cmd_id,
            "status": status,
            "ack_ms": ack_ms,
            "detail": detail,
        }

    def fetch_frame(self) -> FrameSnapshot:
        status, headers, data = self._request(
            "GET", f"/api/v1/devices/{self.device_id}/frame"
        )
        if status >= 400:
            raise RuntimeError(f"GET /frame returned HTTP {status}")
        seq_raw = headers.get("x-frame-seq", "0")
        try:
            seq = int(seq_raw)
        except ValueError:
            seq = 0
        img = Image.open(io.BytesIO(data)).convert("RGB")
        fw, fh = img.size
        self.last_frame_w = fw
        self.last_frame_h = fh
        return FrameSnapshot(
            image=img,
            seq=seq,
            frame_w=fw,
            frame_h=fh,
            timestamp_ms=time.monotonic() * 1000.0,
            raw_bytes=data,
        )

    def frame_to_device(
        self,
        x: float,
        y: float,
        frame_w: Optional[int] = None,
        frame_h: Optional[int] = None,
    ) -> tuple[int, int]:
        meta = self.fetch_meta()
        fw = frame_w or self.last_frame_w
        fh = frame_h or self.last_frame_h
        dev_x = round(x * meta.screen_w / float(fw))
        dev_y = round(y * meta.screen_h / float(fh))
        dev_x = max(0, min(meta.screen_w - 1, dev_x))
        dev_y = max(0, min(meta.screen_h - 1, dev_y))
        return dev_x, dev_y

    def cancel_pending(self) -> dict[str, Any]:
        return self._request_json(
            "POST",
            f"/api/v1/devices/{self.device_id}/commands/cancel_pending",
            json_body={},
        )

    def _post_command(self, payload: dict[str, Any]) -> str:
        resp = self._request_json(
            "POST",
            f"/api/v1/devices/{self.device_id}/commands",
            json_body=payload,
        )
        cmd_id = resp.get("id") or resp.get("commandId") or resp.get("cmd_id") or ""
        return str(cmd_id)

    def _poll_command_detail(
        self, cmd_id: str, timeout_ms: Optional[int] = None
    ) -> tuple[str, float, str]:
        t0 = time.monotonic()
        deadline = t0 + (timeout_ms or self.cmd_timeout_ms) / 1000.0
        sleep_s = self.poll_interval_ms / 1000.0
        while True:
            data = self._request_json(
                "GET", f"/api/v1/devices/{self.device_id}/commands?limit=5"
            )
            items = data.get("commands")
            if items is None:
                items = data.get("items", [])
            for item in items:
                item_id = str(
                    item.get("id") or item.get("commandId") or item.get("cmd_id") or ""
                )
                if not cmd_id or item_id == cmd_id:
                    status = str(item.get("status", "pending")).lower()
                    if status in self.TERMINAL_STATUSES:
                        detail = str(item.get("detail") or item.get("error") or "")
                        return status, (time.monotonic() - t0) * 1000.0, detail
                    break
            if time.monotonic() >= deadline:
                return "timeout", (time.monotonic() - t0) * 1000.0, "poll_timeout"
            time.sleep(sleep_s)

    def _poll_command(
        self, cmd_id: str, timeout_ms: Optional[int] = None
    ) -> tuple[str, float]:
        status, ack_ms, _ = self._poll_command_detail(cmd_id, timeout_ms=timeout_ms)
        return status, ack_ms

    def wait_for_frame_advance(
        self, prev_seq: int, timeout_ms: int = 1200, poll_ms: int = 35
    ) -> FrameSnapshot:
        deadline = time.monotonic() + timeout_ms / 1000.0
        latest = self.fetch_frame()
        while latest.seq <= prev_seq and time.monotonic() < deadline:
            time.sleep(poll_ms / 1000.0)
            latest = self.fetch_frame()
        return latest

    def wait_for_settle(
        self,
        prev_frame: FrameSnapshot,
        roi: Optional[tuple[int, int, int, int]] = None,
        settle_diff_thresh: float = 0.008,
        max_wait_ms: int = 1000,
        poll_ms: int = 60,
    ) -> tuple[FrameSnapshot, float]:
        deadline = time.monotonic() + max_wait_ms / 1000.0
        cur = self.wait_for_frame_advance(
            prev_frame.seq, timeout_ms=max_wait_ms, poll_ms=min(35, poll_ms)
        )
        while time.monotonic() < deadline:
            time.sleep(poll_ms / 1000.0)
            nxt = self.fetch_frame()
            inter_diff = compute_roi_diff(cur.image, nxt.image, roi=roi)
            cur = nxt
            if inter_diff <= settle_diff_thresh:
                break
        total_diff = compute_roi_diff(prev_frame.image, cur.image, roi=roi)
        return cur, total_diff

    def execute_tap(
        self,
        x: int,
        y: int,
        roi: Optional[tuple[int, int, int, int]] = None,
        before_frame: Optional[FrameSnapshot] = None,
        post_delay_ms: int = 0,
        check_settle: bool = True,
        noop_diff_thresh: float = 0.015,
    ) -> TapResult:
        t0 = time.monotonic()
        fw = before_frame.frame_w if before_frame else self.last_frame_w
        fh = before_frame.frame_h if before_frame else self.last_frame_h
        self.guard.assert_tap_safe(x, y, frame_w=fw, frame_h=fh)

        if before_frame is None:
            before_frame = self.fetch_frame()
            fw, fh = before_frame.frame_w, before_frame.frame_h
            self.guard.assert_tap_safe(x, y, frame_w=fw, frame_h=fh)

        tx, ty = self._apply_safe_jitter(x, y, fw, fh)
        dev_x, dev_y = self.frame_to_device(tx, ty, frame_w=fw, frame_h=fh)
        cmd_id = self._post_command({"type": "tap", "x": dev_x, "y": dev_y})
        cmd_status, ack_ms = self._poll_command(cmd_id)

        if check_settle:
            after_frame, roi_diff = self.wait_for_settle(before_frame, roi=roi)
        else:
            after_frame = self.wait_for_frame_advance(before_frame.seq, timeout_ms=400)
            roi_diff = compute_roi_diff(before_frame.image, after_frame.image, roi=roi)

        if post_delay_ms > 0:
            time.sleep(self._jitter_delay_s(post_delay_ms))

        total_ms = (time.monotonic() - t0) * 1000.0
        ok = cmd_status == "done"
        effective = ok and (roi_diff >= noop_diff_thresh)
        return TapResult(
            ok=ok,
            cmd_id=cmd_id,
            cmd_status=cmd_status,
            ack_ms=ack_ms,
            total_ms=total_ms,
            roi_diff=roi_diff,
            effective=effective,
            frame_x=tx,
            frame_y=ty,
            dev_x=dev_x,
            dev_y=dev_y,
            before_seq=before_frame.seq,
            after_seq=after_frame.seq,
            after_frame=after_frame,
        )

    def execute_swipe(
        self,
        x1: int,
        y1: int,
        x2: int,
        y2: int,
        duration_ms: int = 250,
        before_frame: Optional[FrameSnapshot] = None,
        check_settle: bool = True,
        noop_diff_thresh: float = 0.015,
    ) -> TapResult:
        t0 = time.monotonic()
        fw = before_frame.frame_w if before_frame else self.last_frame_w
        fh = before_frame.frame_h if before_frame else self.last_frame_h
        self.guard.assert_swipe_safe(x1, y1, x2, y2, frame_w=fw, frame_h=fh)

        if before_frame is None:
            before_frame = self.fetch_frame()
            fw, fh = before_frame.frame_w, before_frame.frame_h
            self.guard.assert_swipe_safe(x1, y1, x2, y2, frame_w=fw, frame_h=fh)

        dx1, dy1 = self.frame_to_device(x1, y1, frame_w=fw, frame_h=fh)
        dx2, dy2 = self.frame_to_device(x2, y2, frame_w=fw, frame_h=fh)
        cmd_id = self._post_command(
            {
                "type": "swipe",
                "x1": dx1,
                "y1": dy1,
                "x2": dx2,
                "y2": dy2,
                "duration_ms": duration_ms,
            }
        )
        cmd_status, ack_ms = self._poll_command(cmd_id)
        if check_settle:
            after_frame, roi_diff = self.wait_for_settle(before_frame)
        else:
            after_frame = self.wait_for_frame_advance(before_frame.seq, timeout_ms=500)
            roi_diff = compute_roi_diff(before_frame.image, after_frame.image)

        total_ms = (time.monotonic() - t0) * 1000.0
        ok = cmd_status == "done"
        return TapResult(
            ok=ok,
            cmd_id=cmd_id,
            cmd_status=cmd_status,
            ack_ms=ack_ms,
            total_ms=total_ms,
            roi_diff=roi_diff,
            effective=ok and (roi_diff >= noop_diff_thresh),
            frame_x=x1,
            frame_y=y1,
            dev_x=dx1,
            dev_y=dy1,
            before_seq=before_frame.seq,
            after_seq=after_frame.seq,
            after_frame=after_frame,
        )

    def execute_key(
        self,
        key: str,
        before_frame: Optional[FrameSnapshot] = None,
        check_settle: bool = True,
        noop_diff_thresh: float = 0.015,
    ) -> TapResult:
        t0 = time.monotonic()
        if before_frame is None and check_settle:
            before_frame = self.fetch_frame()
        cmd_id = self._post_command({"type": "key", "key": key})
        cmd_status, ack_ms = self._poll_command(cmd_id)
        if check_settle and before_frame is not None:
            after_frame, roi_diff = self.wait_for_settle(before_frame)
            before_seq = before_frame.seq
            after_seq = after_frame.seq
        else:
            after_frame = None
            roi_diff = 0.0
            before_seq = before_frame.seq if before_frame else 0
            after_seq = before_seq
        total_ms = (time.monotonic() - t0) * 1000.0
        ok = cmd_status == "done"
        return TapResult(
            ok=ok,
            cmd_id=cmd_id,
            cmd_status=cmd_status,
            ack_ms=ack_ms,
            total_ms=total_ms,
            roi_diff=roi_diff,
            effective=ok and (roi_diff >= noop_diff_thresh),
            frame_x=0,
            frame_y=0,
            dev_x=0,
            dev_y=0,
            before_seq=before_seq,
            after_seq=after_seq,
            after_frame=after_frame,
        )

    def execute_back(
        self,
        before_frame: Optional[FrameSnapshot] = None,
        check_settle: bool = True,
        noop_diff_thresh: float = 0.015,
    ) -> TapResult:
        return self.execute_key(
            "back",
            before_frame=before_frame,
            check_settle=check_settle,
            noop_diff_thresh=noop_diff_thresh,
        )

    def execute_sequence(
        self,
        steps: Sequence[Any],
        initial_frame: Optional[FrameSnapshot] = None,
        expected_scene: str = "courtyard",
        scene_checker: Optional[Callable[[Image.Image], str]] = None,
        delay_provider: Optional[Callable[[Any], int]] = None,
        stop_on_scene_change: bool = True,
        use_macro_if_supported: bool = False,
        noop_diff_thresh: float = 0.015,
    ) -> SequenceResult:
        t0 = time.monotonic()
        if not steps:
            return SequenceResult(0, 0, [], "empty_plan", total_ms=0.0)

        current_frame = initial_frame or self.fetch_frame()
        fw, fh = current_frame.frame_w, current_frame.frame_h

        for step in steps:
            sx = int(step.x if hasattr(step, "x") else step["x"])
            sy = int(step.y if hasattr(step, "y") else step["y"])
            self.guard.assert_tap_safe(sx, sy, frame_w=fw, frame_h=fh)

        meta = self.fetch_meta()
        if use_macro_if_supported and "macro" in meta.capabilities:
            macro_steps = []
            for idx, step in enumerate(steps):
                sx = int(step.x if hasattr(step, "x") else step["x"])
                sy = int(step.y if hasattr(step, "y") else step["y"])
                dx, dy = self.frame_to_device(sx, sy, frame_w=fw, frame_h=fh)
                delay_ms = delay_provider(step) if (delay_provider and idx > 0) else 0
                macro_steps.append(
                    {"type": "tap", "x": dx, "y": dy, "delayMs": delay_ms}
                )
            cmd_id = self._post_command({"type": "macro", "steps": macro_steps})
            cmd_status, ack_ms = self._poll_command(
                cmd_id, timeout_ms=max(self.cmd_timeout_ms, len(steps) * 1200)
            )
            after_frame, roi_diff = self.wait_for_settle(current_frame)
            ok = cmd_status == "done"
            res = TapResult(
                ok=ok,
                cmd_id=cmd_id,
                cmd_status=cmd_status,
                ack_ms=ack_ms,
                total_ms=(time.monotonic() - t0) * 1000.0,
                roi_diff=roi_diff,
                effective=ok and (roi_diff >= noop_diff_thresh),
                frame_x=int(steps[0].x if hasattr(steps[0], "x") else steps[0]["x"]),
                frame_y=int(steps[0].y if hasattr(steps[0], "y") else steps[0]["y"]),
                dev_x=macro_steps[0]["x"],
                dev_y=macro_steps[0]["y"],
                before_seq=current_frame.seq,
                after_seq=after_frame.seq,
                after_frame=after_frame,
            )
            return SequenceResult(
                steps_attempted=len(steps),
                steps_completed=len(steps) if ok else 0,
                results=[res],
                stopped_reason="macro_completed" if ok else f"macro_{cmd_status}",
                interrupted_frame=after_frame,
                used_macro=True,
                total_ms=(time.monotonic() - t0) * 1000.0,
            )

        results: list[TapResult] = []
        stopped_reason = "completed"
        interrupted_frame: Optional[FrameSnapshot] = None

        for idx, step in enumerate(steps):
            if scene_checker is not None:
                cur_scene = scene_checker(current_frame.image)
                if cur_scene != expected_scene:
                    self.cancel_pending()
                    stopped_reason = f"scene_changed_before_step:{cur_scene}"
                    interrupted_frame = current_frame
                    break

            sx = int(step.x if hasattr(step, "x") else step["x"])
            sy = int(step.y if hasattr(step, "y") else step["y"])
            roi = step.roi if hasattr(step, "roi") else step.get("roi")

            res = self.execute_tap(
                sx,
                sy,
                roi=roi,
                before_frame=current_frame,
                post_delay_ms=0,
                check_settle=True,
                noop_diff_thresh=noop_diff_thresh,
            )
            results.append(res)
            if res.after_frame is not None:
                current_frame = res.after_frame

            if stop_on_scene_change and scene_checker is not None:
                post_scene = scene_checker(current_frame.image)
                if post_scene != expected_scene:
                    self.cancel_pending()
                    stopped_reason = f"scene_changed_after_step:{post_scene}"
                    interrupted_frame = current_frame
                    break

            if idx + 1 < len(steps) and delay_provider is not None:
                delay_ms = max(0, int(delay_provider(step)))
                if delay_ms > 0:
                    time.sleep(self._jitter_delay_s(delay_ms))
                    current_frame = self.fetch_frame()

        return SequenceResult(
            steps_attempted=len(results),
            steps_completed=sum(1 for r in results if r.ok),
            results=results,
            stopped_reason=stopped_reason,
            interrupted_frame=interrupted_frame or current_frame,
            used_macro=False,
            total_ms=(time.monotonic() - t0) * 1000.0,
        )
