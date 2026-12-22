"""Visual perception and experience-driven fast policy for 《悠悠时光》 (com.knqly.yysg)."""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Optional

import numpy as np
from PIL import Image

from .controller import (
    DeviceController,
    ForbiddenZone,
    ForbiddenZoneGuard,
    FrameSnapshot,
    compute_roi_diff,
)
from .coordinate_profiles import lookup_coordinate_profile
from .experience_db import ExperienceDB, LayeredExperienceDB, PopupReflex

PACKAGE_NAME = "com.knqly.yysg"
REF_W = 720
REF_H = 1506

DEFAULT_UNKNOWN_DIR = Path("/tmp/fast_agent_unknown")

DEFAULT_FORBIDDEN_ZONES: tuple[ForbiddenZone, ...] = (
    ForbiddenZone("top_withdrawal_bars", 0, 0, 720, 145),
    ForbiddenZone("daily_checkin_ad", 615, 190, 720, 275),
    ForbiddenZone("cash_5000_ad", 615, 280, 720, 355),
    ForbiddenZone("global_speedup_ad", 50, 1230, 215, 1315),
)

PLOTS: tuple[tuple[str, int, int, int, int], ...] = (
    ("plot_1_1", 1, 1, 98, 750),
    ("plot_1_2", 1, 2, 246, 750),
    ("plot_1_3", 1, 3, 470, 750),
    ("plot_1_4", 1, 4, 620, 750),
    ("plot_2_1", 2, 1, 98, 910),
    ("plot_2_2", 2, 2, 246, 910),
    ("plot_2_3", 2, 3, 470, 910),
    ("plot_2_4", 2, 4, 620, 910),
)

FISH_POND_COORD = (155, 1085)
LIVESTOCK_PEN_COORD = (565, 1085)
BREW_MORTAR_COORD = (65, 388)
NAV_BUILD_COORD = (102, 1415)
NAV_BREW_COORD = (270, 1415)
NAV_DAILY_COORD = (448, 1415)
NAV_HERB_COORD = (622, 1415)
ORDER_SUBMIT_COORD = (530, 245)


def make_yysg_guard() -> ForbiddenZoneGuard:
    return ForbiddenZoneGuard(DEFAULT_FORBIDDEN_ZONES, ref_w=REF_W, ref_h=REF_H)


def make_yysg_modal_guard() -> ForbiddenZoneGuard:
    """Modal guard allows modal top-right X (e.g. 665,125 / 666,250) while blocking status-bar/speedup traps."""
    modal_zones = (
        ForbiddenZone("top_status_guard", 0, 0, 720, 95),
        ForbiddenZone("global_speedup_ad", 50, 1230, 215, 1315),
    )
    return ForbiddenZoneGuard(modal_zones, ref_w=REF_W, ref_h=REF_H)


@dataclass
class PlotState:
    slot_id: str
    row: int
    col: int
    x: int
    y: int
    roi: tuple[int, int, int, int]
    visual_state: str  # empty_seed | empty_soil | harvest_cash | pest | growing_timer | unknown
    confidence: float
    metrics: dict[str, float] = field(default_factory=dict)


@dataclass
class SlotState:
    slot_id: str
    x: int
    y: int
    roi: tuple[int, int, int, int]
    visual_state: str
    confidence: float
    metrics: dict[str, float] = field(default_factory=dict)


@dataclass
class BoardState:
    scene: str  # courtyard | modal_popup | subpage | unknown
    scene_confidence: float
    anchor_scores: dict[str, Any]
    plots: list[PlotState]
    fish_pond: SlotState
    livestock_pen: SlotState
    brew_ready: bool
    brew_mortar_bubble: bool
    order_ready: bool
    analysis_ms: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "scene": self.scene,
            "scene_confidence": round(self.scene_confidence, 3),
            "anchor_scores": self.anchor_scores,
            "plots": [asdict(p) for p in self.plots],
            "fish_pond": asdict(self.fish_pond),
            "livestock_pen": asdict(self.livestock_pen),
            "brew_ready": self.brew_ready,
            "brew_mortar_bubble": self.brew_mortar_bubble,
            "order_ready": self.order_ready,
            "analysis_ms": round(self.analysis_ms, 2),
        }


@dataclass
class PlannedAction:
    slot_id: str
    slot_type: str  # plot | fish_pond | livestock_pen | brew | order
    visual_state: str
    category: str  # plot_tap | nav_switch | popup_close
    x: int
    y: int
    roi: tuple[int, int, int, int]
    priority: int
    q_value: float
    reason: str


def _slice_metrics(arr: np.ndarray, x1: int, y1: int, x2: int, y2: int) -> dict[str, float]:
    h, w, _ = arr.shape
    sub = arr[max(0, y1) : min(h, y2), max(0, x1) : min(w, x2)]
    if sub.size == 0:
        return {
            "v_mean": 0.0,
            "w": 0.0,
            "wg": 0.0,
            "og": 0.0,
            "gl": 0.0,
            "ro": 0.0,
            "br": 0.0,
            "yp": 0.0,
            "cy": 0.0,
        }
    r = sub[:, :, 0]
    g = sub[:, :, 1]
    b = sub[:, :, 2]
    mx = np.maximum(np.maximum(r, g), b) / 255.0
    return {
        "v_mean": round(float(mx.mean()), 4),
        "w": round(float(((r > 230) & (g > 230) & (b > 230)).mean()), 4),
        "wg": round(float(((g > 165) & (g - r > 55) & (g - b > 35)).mean()), 4),
        "og": round(float(((g > 110) & (g - r > 12) & (g - b > 25)).mean()), 4),
        "gl": round(float(((g > 110) & (g - r > 15) & (g - b > 20)).mean()), 4),
        "ro": round(float(((r > 185) & (r - g > 55) & (r - b > 80)).mean()), 4),
        "br": round(
            float(
                (
                    (r > 105)
                    & (r < 195)
                    & (g > 60)
                    & (g < 145)
                    & (b < 105)
                    & (r - b > 35)
                ).mean()
            ),
            4,
        ),
        "yp": round(
            float(((r > 220) & (g > 205) & (b < 150) & (r - b > 80)).mean()), 4
        ),
        "cy": round(float(((b > 170) & (g > 170) & (r < 110)).mean()), 4),
    }


def _classify_scene(arr: np.ndarray) -> tuple[str, float, dict[str, Any]]:
    tl = _slice_metrics(arr, 20, 65, 345, 130)
    tr = _slice_metrics(arr, 365, 65, 700, 130)
    sp = _slice_metrics(arr, 15, 1230, 250, 1315)
    fp = _slice_metrics(arr, 30, 1120, 280, 1190)
    nav1 = _slice_metrics(arr, 55, 1365, 150, 1465)
    nav4 = _slice_metrics(arr, 572, 1365, 672, 1465)

    hits = {
        "top_left_bill": (
            tl["v_mean"] >= 0.80 and tl["w"] >= 0.25 and tl["ro"] >= 0.08
        ),
        "top_right_wechat": (
            tr["v_mean"] >= 0.78 and tr["yp"] >= 0.25 and tr["wg"] >= 0.08
        ),
        "speedup_btn": sp["v_mean"] >= 0.55 and sp["gl"] >= 0.55,
        "fish_pond_water": fp["v_mean"] >= 0.65 and fp["cy"] >= 0.50,
        "nav_corners": nav1["v_mean"] >= 0.55 and nav4["v_mean"] >= 0.55,
    }
    hit_count = sum(1 for v in hits.values() if v)
    if hit_count >= 4 and (hits["speedup_btn"] or hits["fish_pond_water"]):
        return (
            "courtyard",
            hit_count / 5.0,
            {"hits": hits, "hit_count": hit_count},
        )

    c1 = _slice_metrics(arr, 10, 55, 110, 125)
    c2 = _slice_metrics(arr, 610, 55, 710, 125)
    c3 = _slice_metrics(arr, 15, 1370, 125, 1470)
    c4 = _slice_metrics(arr, 595, 1370, 705, 1470)
    edge_v = (c1["v_mean"] + c2["v_mean"] + c3["v_mean"] + c4["v_mean"]) / 4.0
    center = _slice_metrics(arr, 140, 420, 580, 1080)

    diag = {
        "hits": hits,
        "hit_count": hit_count,
        "edge_v": round(edge_v, 3),
        "center_v": round(center["v_mean"], 3),
        "center_w": round(center["w"], 3),
    }
    if edge_v < 0.06 and center["v_mean"] < 0.06:
        return "unknown", 0.9, diag
    if edge_v < 0.52 and (
        center["v_mean"] > edge_v + 0.08 or center["w"] >= 0.10 or hit_count >= 1
    ):
        return "modal_popup", 0.92, diag
    return "subpage", 0.8, diag


def _classify_plot(
    arr: np.ndarray, slot_id: str, row: int, col: int, cx: int, cy: int
) -> PlotState:
    core = _slice_metrics(arr, cx - 36, cy - 42, cx + 36, cy + 30)
    pill = _slice_metrics(arr, cx - 45, cy + 58, cx + 45, cy + 88)
    plant = _slice_metrics(arr, cx - 50, cy + 20, cx + 50, cy + 65)
    roi = (cx - 58, cy - 75, cx + 58, cy + 92)

    if core["wg"] >= 0.14:
        state = "harvest_cash"
        conf = min(0.99, 0.70 + core["wg"])
    elif core["br"] >= 0.45 and core["w"] < 0.05 and plant["og"] < 0.04:
        state = "empty_soil"
        conf = min(0.99, 0.55 + core["br"] * 0.5)
    elif core["w"] >= 0.25 and plant["og"] < 0.05 and pill["br"] >= 0.70:
        state = "empty_seed"
        conf = min(0.99, 0.70 + core["w"] * 0.5)
    elif (
        core["w"] >= 0.12
        and core["og"] >= 0.15
        and core["ro"] <= 0.015
        and plant["og"] >= 0.18
        and pill["yp"] < 0.04
    ):
        state = "pest"
        conf = min(0.98, 0.65 + core["og"])
    elif (
        pill["yp"] >= 0.05
        or (core["w"] >= 0.15 and core["ro"] >= 0.08 and plant["og"] >= 0.08)
        or (plant["og"] >= 0.10 and core["w"] >= 0.15)
    ):
        state = "growing_timer"
        conf = 0.92 if pill["yp"] >= 0.05 or core["ro"] >= 0.08 else 0.75
    else:
        state = "unknown"
        conf = 0.4

    return PlotState(
        slot_id=slot_id,
        row=row,
        col=col,
        x=cx,
        y=cy,
        roi=roi,
        visual_state=state,
        confidence=round(conf, 3),
        metrics={
            "core_w": core["w"],
            "core_wg": core["wg"],
            "core_og": core["og"],
            "core_ro": core["ro"],
            "core_br": core["br"],
            "pill_yp": pill["yp"],
            "pill_br": pill["br"],
            "plant_og": plant["og"],
        },
    )


def analyze_frame(img: Image.Image) -> BoardState:
    """Classify courtyard scene and all actionable slots in <25ms."""
    t0 = time.monotonic()
    rgb = img if img.mode == "RGB" else img.convert("RGB")
    if rgb.size != (REF_W, REF_H):
        rgb = rgb.resize((REF_W, REF_H), Image.Resampling.BILINEAR)
    arr = np.asarray(rgb, dtype=np.int16)

    scene, scene_conf, anchor_scores = _classify_scene(arr)
    plots = [
        _classify_plot(arr, slot_id, row, col, cx, cy)
        for slot_id, row, col, cx, cy in PLOTS
    ]

    fp_bubble = _slice_metrics(arr, 100, 1020, 215, 1135)
    fp_water = _slice_metrics(arr, 30, 1120, 280, 1190)
    fp_pill = _slice_metrics(arr, 100, 1162, 215, 1196)
    if fp_bubble["wg"] >= 0.15:
        fp_state = "harvest_cash"
    elif fp_pill["yp"] >= 0.04:
        fp_state = "growing_timer"
    elif fp_bubble["w"] >= 0.20:
        fp_state = "restock_bubble"
    elif fp_water["cy"] >= 0.40:
        fp_state = "active"
    else:
        fp_state = "unknown"
    fish_pond = SlotState(
        slot_id="fish_pond",
        x=FISH_POND_COORD[0],
        y=FISH_POND_COORD[1],
        roi=(100, 1020, 215, 1150),
        visual_state=fp_state,
        confidence=0.9 if fp_state != "unknown" else 0.4,
        metrics={
            "bubble_w": fp_bubble["w"],
            "bubble_wg": fp_bubble["wg"],
            "water_cy": fp_water["cy"],
            "pill_yp": fp_pill["yp"],
        },
    )

    lp_bubble = _slice_metrics(arr, 505, 1015, 625, 1125)
    lp_pill = _slice_metrics(arr, 505, 1162, 625, 1196)
    if lp_bubble["wg"] >= 0.15:
        lp_state = "harvest_cash"
    elif lp_pill["yp"] >= 0.04:
        lp_state = "growing_timer"
    elif lp_bubble["w"] >= 0.12:
        lp_state = "restock_bubble"
    else:
        lp_state = "active"
    livestock_pen = SlotState(
        slot_id="livestock_pen",
        x=LIVESTOCK_PEN_COORD[0],
        y=LIVESTOCK_PEN_COORD[1],
        roi=(505, 1015, 625, 1135),
        visual_state=lp_state,
        confidence=0.88,
        metrics={
            "bubble_w": lp_bubble["w"],
            "bubble_wg": lp_bubble["wg"],
            "pill_yp": lp_pill["yp"],
        },
    )

    nav2_badge = _slice_metrics(arr, 240, 1325, 330, 1365)
    brew_ready = nav2_badge["ro"] >= 0.16
    mortar_roi = _slice_metrics(arr, 20, 345, 110, 430)
    brew_mortar_bubble = mortar_roi["w"] >= 0.30

    pill_boxes = (
        (45, 250, 128, 276),
        (148, 250, 232, 276),
        (252, 250, 336, 276),
        (356, 250, 440, 276),
    )
    all_items_ready = True
    for bx1, by1, bx2, by2 in pill_boxes:
        sub = arr[by1:by2, bx1:bx2]
        yellow_frac = float(
            ((sub[:, :, 0] > 210) & (sub[:, :, 1] > 170) & (sub[:, :, 2] < 130)).mean()
        )
        if yellow_frac < 0.25:
            all_items_ready = False
            break
    order_btn = _slice_metrics(arr, 460, 215, 595, 275)
    order_ready = all_items_ready and order_btn["ro"] >= 0.35

    analysis_ms = (time.monotonic() - t0) * 1000.0
    return BoardState(
        scene=scene,
        scene_confidence=scene_conf,
        anchor_scores=anchor_scores,
        plots=plots,
        fish_pond=fish_pond,
        livestock_pen=livestock_pen,
        brew_ready=brew_ready,
        brew_mortar_bubble=brew_mortar_bubble,
        order_ready=order_ready,
        analysis_ms=analysis_ms,
    )


def plan_fast_actions(
    board: BoardState,
    db: ExperienceDB | LayeredExperienceDB,
    include_empty_soil: bool = False,
) -> list[PlannedAction]:
    """Select prioritized safe courtyard actions, pruning low-Q states like growing_timer."""
    if board.scene != "courtyard":
        return []

    candidates: list[PlannedAction] = []
    priority_map = {
        "harvest_cash": 100,
        "pest": 90,
        "empty_seed": 80,
        "empty_soil": 20,
    }

    for plot in board.plots:
        state = plot.visual_state
        if state in ("growing_timer", "unknown"):
            continue
        if state == "empty_soil" and not include_empty_soil:
            continue
        if state != "harvest_cash" and db.should_prune("plot", state):
            continue
        q_val = db.get_q_value("plot", state, default=0.5)
        candidates.append(
            PlannedAction(
                slot_id=plot.slot_id,
                slot_type="plot",
                visual_state=state,
                category="plot_tap",
                x=plot.x,
                y=plot.y,
                roi=plot.roi,
                priority=priority_map.get(state, 10),
                q_value=q_val,
                reason=f"plot {state}",
            )
        )

    if board.order_ready and not db.should_prune("order", "order_ready"):
        candidates.append(
            PlannedAction(
                slot_id="order_submit",
                slot_type="order",
                visual_state="order_ready",
                category="plot_tap",
                x=ORDER_SUBMIT_COORD[0],
                y=ORDER_SUBMIT_COORD[1],
                roi=(460, 215, 595, 275),
                priority=95,
                q_value=db.get_q_value("order", "order_ready", default=0.8),
                reason="all 4 order items ready",
            )
        )

    if board.fish_pond.visual_state in ("harvest_cash", "restock_bubble"):
        st = board.fish_pond.visual_state
        if not db.should_prune("fish_pond", st):
            candidates.append(
                PlannedAction(
                    slot_id="fish_pond",
                    slot_type="fish_pond",
                    visual_state=st,
                    category="plot_tap",
                    x=board.fish_pond.x,
                    y=board.fish_pond.y,
                    roi=board.fish_pond.roi,
                    priority=75 if st == "harvest_cash" else 60,
                    q_value=db.get_q_value("fish_pond", st, default=0.4),
                    reason=f"fish_pond {st}",
                )
            )

    if board.livestock_pen.visual_state in ("harvest_cash", "restock_bubble"):
        st = board.livestock_pen.visual_state
        if not db.should_prune("livestock_pen", st):
            candidates.append(
                PlannedAction(
                    slot_id="livestock_pen",
                    slot_type="livestock_pen",
                    visual_state=st,
                    category="plot_tap",
                    x=board.livestock_pen.x,
                    y=board.livestock_pen.y,
                    roi=board.livestock_pen.roi,
                    priority=74 if st == "harvest_cash" else 59,
                    q_value=db.get_q_value("livestock_pen", st, default=0.4),
                    reason=f"livestock_pen {st}",
                )
            )

    if board.brew_ready and not db.should_prune("brew", "brew_ready"):
        candidates.append(
            PlannedAction(
                slot_id="nav_brew",
                slot_type="brew",
                visual_state="brew_ready",
                category="nav_switch",
                x=NAV_BREW_COORD[0],
                y=NAV_BREW_COORD[1],
                roi=(220, 1325, 330, 1465),
                priority=65,
                q_value=db.get_q_value("brew", "brew_ready", default=0.5),
                reason="制药 待领取 badge active",
            )
        )

    candidates.sort(key=lambda a: (a.priority, a.q_value), reverse=True)
    return candidates


def _is_productive_drawer_reflex(reflex: Optional[PopupReflex]) -> bool:
    """Return True when the matched screen is an intended in-game drawer rather than an ad/close trap."""
    if reflex is None:
        return False
    return not reflex.label.startswith("close_")


def _save_unknown_modal(frame: FrameSnapshot, pkg: str, unknown_dir: Path) -> Path:
    unknown_dir.mkdir(parents=True, exist_ok=True)
    out = unknown_dir / f"{pkg}_seq{frame.seq}_{int(time.time() * 1000)}.jpg"
    frame.image.save(out, format="JPEG", quality=90)
    return out


def _execute_popup_reflex(
    controller: DeviceController,
    reflex: PopupReflex,
    frame: FrameSnapshot,
    db: ExperienceDB | LayeredExperienceDB,
) -> tuple[bool, FrameSnapshot]:
    delay_ms = db.get_delay_ms("popup_close")
    if reflex.action_type == "back":
        res = controller.execute_back(before_frame=frame, check_settle=True)
    else:
        assert reflex.x is not None and reflex.y is not None
        tap_x = reflex.x
        tap_y = reflex.y
        profile = lookup_coordinate_profile(
            controller.device_id,
            getattr(db, "pkg", ""),
            reflex.label,
        )
        if profile is not None:
            tap_x = int(round(float(profile["x"])))
            tap_y = int(round(float(profile["y"])))
        prev_guard = controller.guard
        try:
            if analyze_frame(frame.image).scene != "courtyard":
                controller.guard = make_yysg_modal_guard()
            res = controller.execute_tap(
                tap_x,
                tap_y,
                before_frame=frame,
                post_delay_ms=0,
                check_settle=True,
            )
        finally:
            controller.guard = prev_guard
    db.record_timing("popup_close", res.effective)
    db.record_action_latency(res.total_ms)
    db.append_trajectory(
        {
            "kind": "popup_reflex",
            "reflex_id": reflex.reflex_id,
            "label": reflex.label,
            "action_type": reflex.action_type,
            "x": tap_x if reflex.action_type != "back" else reflex.x,
            "y": tap_y if reflex.action_type != "back" else reflex.y,
            "reflex_x": reflex.x,
            "reflex_y": reflex.y,
            "coordinate_profile": bool(profile) if reflex.action_type != "back" else False,
            "ack_ms": round(res.ack_ms, 2),
            "total_ms": round(res.total_ms, 2),
            "roi_diff": round(res.roi_diff, 4),
            "effective": res.effective,
            "delay_after_ms": delay_ms,
        }
    )
    after = res.after_frame or controller.fetch_frame()
    # Allow modal/subpage close transition to finish so next cycle never double-taps onto courtyard.
    time.sleep(0.35)
    return res.effective, after


def run_fast_episode(
    controller: DeviceController,
    db: ExperienceDB | LayeredExperienceDB,
    max_cycles: int = 5,
    unknown_dir: Path = DEFAULT_UNKNOWN_DIR,
    use_macro_if_supported: bool = False,
) -> dict[str, Any]:
    """Execute bounded closed-loop courtyard cycles with System-1 popup reflexes."""
    t0 = time.monotonic()
    steps_log: list[dict[str, Any]] = []
    reflex_hits = 0

    for cycle in range(1, max_cycles + 1):
        frame = controller.fetch_frame()
        board = analyze_frame(frame.image)

        if board.scene != "courtyard":
            reflex = db.match_popup_reflex(frame.image)
            if reflex is None:
                # Re-fetch once after 280ms in case modal fade-in was mid-transition.
                time.sleep(0.28)
                settled_frame = controller.fetch_frame()
                settled_board = analyze_frame(settled_frame.image)
                if settled_board.scene == "courtyard":
                    continue
                reflex = db.match_popup_reflex(settled_frame.image)
                if reflex is not None:
                    frame = settled_frame
                    board = settled_board
            if reflex is None:
                saved = _save_unknown_modal(frame, db.pkg, unknown_dir)
                db.save()
                return {
                    "status": "NEEDS_SLOW_BRAIN",
                    "cycle": cycle,
                    "scene": board.scene,
                    "frame_path": str(saved),
                    "reason": f"Unrecognized non-courtyard screen ({board.scene})",
                    "reflex_hits": reflex_hits,
                    "steps": steps_log,
                    "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2),
                }
            reflex_hits += 1
            eff, _ = _execute_popup_reflex(controller, reflex, frame, db)
            steps_log.append(
                {
                    "cycle": cycle,
                    "kind": "popup_reflex",
                    "label": reflex.label,
                    "effective": eff,
                }
            )
            continue

        actions = plan_fast_actions(board, db)
        if not actions:
            db.save()
            return {
                "status": "IDLE_NO_ACTIONS",
                "cycle": cycle,
                "scene": board.scene,
                "reflex_hits": reflex_hits,
                "steps": steps_log,
                "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2),
            }

        seq_res = controller.execute_sequence(
            actions,
            initial_frame=frame,
            expected_scene="courtyard",
            scene_checker=lambda img: analyze_frame(img).scene,
            delay_provider=lambda act: db.get_delay_ms(act.category),
            stop_on_scene_change=True,
            use_macro_if_supported=use_macro_if_supported,
        )

        interrupted_popup = seq_res.stopped_reason.startswith("scene_changed")
        inter_frame = seq_res.interrupted_frame if interrupted_popup else None
        inter_board: Optional[BoardState] = None
        matched_reflex: Optional[PopupReflex] = None
        if interrupted_popup and inter_frame is not None:
            inter_board = analyze_frame(inter_frame.image)
            matched_reflex = db.match_popup_reflex(inter_frame.image)
            if matched_reflex is None:
                time.sleep(0.28)
                settled_frame = controller.fetch_frame()
                settled_board = analyze_frame(settled_frame.image)
                if settled_board.scene == "courtyard":
                    interrupted_popup = False
                    inter_frame = None
                else:
                    inter_frame = settled_frame
                    inter_board = settled_board
                    matched_reflex = db.match_popup_reflex(settled_frame.image)

        productive_drawer = _is_productive_drawer_reflex(matched_reflex)

        for idx, res in enumerate(seq_res.results):
            act = actions[idx]
            is_last_popup = interrupted_popup and (idx == len(seq_res.results) - 1)
            step_effective = res.effective
            step_roi_diff = res.roi_diff
            if is_last_popup and productive_drawer:
                step_effective = True
                step_roi_diff = max(step_roi_diff, db.NOOP_DIFF_THRESHOLD)
                penalize_popup = False
            elif is_last_popup and act.visual_state == "harvest_cash" and res.effective:
                penalize_popup = False
            else:
                penalize_popup = is_last_popup

            q_entry, reward = db.update_q(
                act.slot_type,
                act.visual_state,
                effective=step_effective,
                roi_diff=step_roi_diff,
                popup=penalize_popup,
            )
            new_delay = db.record_timing(
                act.category, clean_effective=(step_effective and not penalize_popup)
            )
            db.record_action_latency(res.total_ms)
            step_entry = {
                "cycle": cycle,
                "slot_id": act.slot_id,
                "visual_state": act.visual_state,
                "ack_ms": round(res.ack_ms, 2),
                "total_ms": round(res.total_ms, 2),
                "roi_diff": round(step_roi_diff, 4),
                "effective": step_effective,
                "reward": reward,
                "q_value": q_entry.q_value,
                "next_delay_ms": new_delay,
            }
            steps_log.append(step_entry)
            db.append_trajectory(step_entry)

        if interrupted_popup and inter_frame is not None:
            if matched_reflex is None:
                assert inter_board is not None
                saved = _save_unknown_modal(inter_frame, db.pkg, unknown_dir)
                db.save()
                return {
                    "status": "NEEDS_SLOW_BRAIN",
                    "cycle": cycle,
                    "scene": inter_board.scene,
                    "frame_path": str(saved),
                    "reason": f"Mid-burst popup ({seq_res.stopped_reason})",
                    "reflex_hits": reflex_hits,
                    "steps": steps_log,
                    "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2),
                }
            reflex_hits += 1
            eff, _ = _execute_popup_reflex(controller, matched_reflex, inter_frame, db)
            steps_log.append(
                {
                    "cycle": cycle,
                    "kind": "popup_reflex",
                    "label": matched_reflex.label,
                    "effective": eff,
                }
            )

    db.save()
    return {
        "status": "COMPLETED",
        "cycles": max_cycles,
        "reflex_hits": reflex_hits,
        "steps": steps_log,
        "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2),
    }
