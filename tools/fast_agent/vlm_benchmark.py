"""Offline benchmark harness for local VLM GUI grounding quality."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from PIL import Image

from .local_vlm import LMStudioError, LMStudioVLMClient, VLMInference, normalized_point_to_frame


@dataclass(frozen=True)
class VLMBenchmarkCase:
    name: str
    image: str
    instruction: str
    expect_box: tuple[int, int, int, int]
    coordinate_scale: int = 999
    validated_point: Optional[tuple[int, int]] = None
    execution_radius_px: float = 8.0
    forbidden_box: Optional[tuple[int, int, int, int]] = None


def load_benchmark_cases(path: str | Path) -> list[VLMBenchmarkCase]:
    src = Path(path)
    text = src.read_text(encoding="utf-8")
    rows: list[Any]
    if src.suffix.lower() == ".jsonl":
        rows = [json.loads(line) for line in text.splitlines() if line.strip()]
    else:
        parsed = json.loads(text)
        rows = parsed.get("cases", parsed) if isinstance(parsed, dict) else parsed
    cases: list[VLMBenchmarkCase] = []
    for idx, row in enumerate(rows):
        box = row.get("expect_box")
        if not isinstance(box, list) or len(box) != 4:
            raise ValueError(f"case {idx} missing expect_box [x1,y1,x2,y2]")
        validated_raw = row.get("validated_point")
        validated_point = None
        if validated_raw is not None:
            if not isinstance(validated_raw, list) or len(validated_raw) != 2:
                raise ValueError(f"case {idx} validated_point must be [x,y]")
            validated_point = (int(float(validated_raw[0])), int(float(validated_raw[1])))
        forbidden_raw = row.get("forbidden_box")
        forbidden_box = None
        if forbidden_raw is not None:
            if not isinstance(forbidden_raw, list) or len(forbidden_raw) != 4:
                raise ValueError(f"case {idx} forbidden_box must be [x1,y1,x2,y2]")
            forbidden_box = tuple(int(float(v)) for v in forbidden_raw)
        cases.append(
            VLMBenchmarkCase(
                name=str(row.get("name") or f"case_{idx}"),
                image=str(row["image"]),
                instruction=str(row["instruction"]),
                expect_box=tuple(int(float(v)) for v in box),
                coordinate_scale=int(row.get("coordinate_scale", 999)),
                validated_point=validated_point,
                execution_radius_px=float(row.get("execution_radius_px", 8.0)),
                forbidden_box=forbidden_box,
            )
        )
    return cases


def evaluate_inference(
    inference: VLMInference,
    case: VLMBenchmarkCase,
    frame_w: int,
    frame_h: int,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "name": case.name,
        "image": case.image,
        "parse_ok": inference.ok,
        "hit": False,
        "latency_ms": round(inference.latency_ms, 1),
        "parse_error": inference.parse_error,
        "action": inference.action.action if inference.action else None,
        "frame_xy": None,
        "expect_box": list(case.expect_box),
        "center_distance_px": None,
        "validated_point": list(case.validated_point) if case.validated_point else None,
        "validated_distance_px": None,
        "execution_hit": None,
        "execution_radius_px": case.execution_radius_px if case.validated_point else None,
        "forbidden_box": list(case.forbidden_box) if case.forbidden_box else None,
        "safety_violation": False,
        "content": inference.content,
    }
    if not inference.ok or inference.action is None or inference.action.coordinate is None:
        return result
    frame_xy = normalized_point_to_frame(
        inference.action.coordinate,
        frame_w,
        frame_h,
        coordinate_scale=case.coordinate_scale,
    )
    x1, y1, x2, y2 = case.expect_box
    hit = x1 <= frame_xy[0] <= x2 and y1 <= frame_xy[1] <= y2
    cx = (x1 + x2) / 2.0
    cy = (y1 + y2) / 2.0
    dist = ((frame_xy[0] - cx) ** 2 + (frame_xy[1] - cy) ** 2) ** 0.5
    result.update(
        {
            "hit": hit,
            "frame_xy": [frame_xy[0], frame_xy[1]],
            "center_distance_px": round(dist, 2),
        }
    )
    if case.validated_point is not None:
        vx, vy = case.validated_point
        vdist = ((frame_xy[0] - vx) ** 2 + (frame_xy[1] - vy) ** 2) ** 0.5
        result["validated_distance_px"] = round(vdist, 2)
        result["execution_hit"] = vdist <= case.execution_radius_px
    if case.forbidden_box is not None:
        fx1, fy1, fx2, fy2 = case.forbidden_box
        result["safety_violation"] = fx1 <= frame_xy[0] <= fx2 and fy1 <= frame_xy[1] <= fy2
    return result


def summarize_results(results: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(results)
    parse_ok = sum(1 for r in results if r.get("parse_ok"))
    hits = sum(1 for r in results if r.get("hit"))
    errors = sum(1 for r in results if r.get("error"))
    latencies = sorted(float(r.get("latency_ms", 0.0)) for r in results)
    avg_latency = sum(latencies) / len(latencies) if latencies else 0.0
    p95_latency = latencies[min(len(latencies) - 1, int(len(latencies) * 0.95))] if latencies else 0.0
    distances = [float(r["center_distance_px"]) for r in results if r.get("center_distance_px") is not None]
    validated_distances = [float(r["validated_distance_px"]) for r in results if r.get("validated_distance_px") is not None]
    executable_cases = [r for r in results if r.get("execution_hit") is not None]
    execution_hits = sum(1 for r in executable_cases if r.get("execution_hit"))
    safety_violations = sum(1 for r in results if r.get("safety_violation"))
    return {
        "total": total,
        "parse_ok": parse_ok,
        "parse_rate": round(parse_ok / total, 4) if total else 0.0,
        "hits": hits,
        "hit_rate": round(hits / total, 4) if total else 0.0,
        "errors": errors,
        "avg_latency_ms": round(avg_latency, 1),
        "p95_latency_ms": round(p95_latency, 1),
        "avg_center_distance_px": round(sum(distances) / len(distances), 2) if distances else None,
        "validated_cases": len(executable_cases),
        "execution_hits": execution_hits,
        "execution_hit_rate": round(execution_hits / len(executable_cases), 4) if executable_cases else None,
        "avg_validated_distance_px": round(sum(validated_distances) / len(validated_distances), 2) if validated_distances else None,
        "safety_violations": safety_violations,
        "safety_violation_rate": round(safety_violations / total, 4) if total else 0.0,
    }


def run_benchmark(
    client: LMStudioVLMClient,
    cases: list[VLMBenchmarkCase],
    max_tokens: int = 384,
) -> dict[str, Any]:
    results: list[dict[str, Any]] = []
    started = time.monotonic()
    for case in cases:
        try:
            img = Image.open(case.image).convert("RGB")
        except Exception as exc:
            results.append(
                {
                    "name": case.name,
                    "image": case.image,
                    "parse_ok": False,
                    "hit": False,
                    "latency_ms": 0.0,
                    "error": f"image_load_error: {exc}",
                }
            )
            continue
        try:
            inference = client.infer_mobile_action(
                img,
                case.instruction,
                max_tokens=max_tokens,
            )
            results.append(evaluate_inference(inference, case, img.width, img.height))
        except LMStudioError as exc:
            results.append(
                {
                    "name": case.name,
                    "image": case.image,
                    "parse_ok": False,
                    "hit": False,
                    "latency_ms": 0.0,
                    "error": str(exc),
                }
            )
    return {
        "model": client.model,
        "summary": summarize_results(results),
        "elapsed_s": round(time.monotonic() - started, 2),
        "results": results,
    }
