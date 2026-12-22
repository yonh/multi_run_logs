"""Reusable Farming Archetype SOP and skin-adaptive dynamic bubble perception."""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

import numpy as np
from PIL import Image

from .controller import DeviceController, FrameSnapshot
from .experience_db import ExperienceDB, LayeredExperienceDB, PopupReflex
from .yysg_skill import (
    DEFAULT_UNKNOWN_DIR,
    BoardState,
    PlannedAction,
    _classify_scene,
    _execute_popup_reflex,
    _is_productive_drawer_reflex,
    _save_unknown_modal,
    _slice_metrics,
    analyze_frame,
    plan_fast_actions,
)

REF_W = 720
REF_H = 1506


@dataclass
class DynamicBubble:
    slot_id: str
    slot_type: str  # plot | fish_pond | livestock_pen
    visual_state: str  # harvest_cash | empty_seed | restock_bubble
    x: int
    y: int
    roi: tuple[int, int, int, int]
    score: float


def classify_scene_adaptive(img: Image.Image) -> tuple[str, float, dict[str, Any]]:
    """Skin-adaptive scene classification tolerating reskinned grass/soil/pond colors."""
    rgb = img if img.mode == "RGB" else img.convert("RGB")
    if rgb.size != (REF_W, REF_H):
        rgb = rgb.resize((REF_W, REF_H), Image.Resampling.BILINEAR)
    arr = np.asarray(rgb, dtype=np.int16)

    scene, conf, diag = _classify_scene(arr)
    if scene == "courtyard":
        return scene, conf, diag

    # Generalized reskin check: top_left currency bar + top_right withdrawal bar + 4 bottom nav icons.
    tl = _slice_metrics(arr, 20, 65, 345, 130)
    tr = _slice_metrics(arr, 365, 65, 700, 130)
    nav_boxes = (
        (55, 1365, 150, 1465),
        (220, 1365, 320, 1465),
        (398, 1365, 498, 1465),
        (572, 1365, 672, 1465),
    )
    nav_hits = sum(1 for box in nav_boxes if _slice_metrics(arr, *box)["v_mean"] >= 0.55)
    top_left_ok = tl["v_mean"] >= 0.72 and tl["w"] >= 0.15
    top_right_ok = tr["v_mean"] >= 0.72 and (tr["yp"] >= 0.15 or tr["wg"] >= 0.08 or tr["w"] >= 0.15)
    bottom_nav_ok = nav_hits >= 3

    reskin_hits = int(top_left_ok) + int(top_right_ok) + int(bottom_nav_ok)
    if reskin_hits == 3:
        return "courtyard", 0.85, {**diag, "reskin_hud_match": True, "nav_hits": nav_hits}

    # Check if dynamic bubbles exist or top withdrawal HUD matches a darker/5-nav reskin (e.g. 爷爷的农院).
    c1 = _slice_metrics(arr, 10, 55, 110, 125)
    c4 = _slice_metrics(arr, 595, 1370, 705, 1470)
    center = _slice_metrics(arr, 140, 420, 580, 1080)
    edge_v = (c1["v_mean"] + c4["v_mean"]) / 2.0
    if (
        tl["ro"] >= 0.15
        and tr["wg"] >= 0.10
        and edge_v >= 0.55
        and center["w"] < 0.18
    ):
        return "courtyard", 0.82, {**diag, "reskin_withdrawal_hud": True}
    if edge_v >= 0.58 and (top_left_ok or bottom_nav_ok):
        bubbles = scan_dynamic_bubbles(arr)
        if bubbles:
            return "courtyard", 0.78, {**diag, "dynamic_bubble_hud": len(bubbles)}

    return scene, conf, diag


def scan_dynamic_bubbles(
    img_or_arr: Image.Image | np.ndarray,
    include_fruit_baskets: bool = False,
    include_cream_bubbles: bool = False,
) -> list[DynamicBubble]:
    """Coarse 24x24 grid scan over (50..670, 460..1180) to find harvest & seed bubbles."""
    if isinstance(img_or_arr, np.ndarray):
        arr = img_or_arr
    else:
        rgb = img_or_arr if img_or_arr.mode == "RGB" else img_or_arr.convert("RGB")
        if rgb.size != (REF_W, REF_H):
            rgb = rgb.resize((REF_W, REF_H), Image.Resampling.BILINEAR)
        arr = np.asarray(rgb, dtype=np.int16)

    r = arr[:, :, 0]
    g = arr[:, :, 1]
    b = arr[:, :, 2]

    w_mask = (
        (r > 205) & (g > 195) & (b > 170)
        if include_cream_bubbles
        else (r > 230) & (g > 230) & (b > 230)
    )
    wg_mask = (g > 165) & (g - r > 55) & (g - b > 35)
    yp_mask = (r > 220) & (g > 205) & (b < 150) & (r - b > 80)
    og_mask = (g > 110) & (g - r > 12) & (g - b > 25)
    ro_mask = (r > 185) & (r - g > 55) & (r - b > 80)
    sr_mask = (r > 150) & (r - g > 70) & (r - b > 90)
    br_mask = (r > 70) & (r < 190) & (g > 35) & (g < 140) & (b < 100) & (r - b > 20)
    pu_mask = (r > 80) & (b > 90) & (b - g > 15) & (r - g > 5)
    bk_mask = (r < 80) & (g < 80) & (b < 80)
    yc_mask = (r > 200) & (g > 160) & (b < 100)
    v_map = np.maximum(np.maximum(r, g), b) / 255.0

    cash_cells: list[tuple[float, int, int]] = []
    seed_cells: list[tuple[float, int, int]] = []

    for cy in range(484, 1157, 24):
        y1, y2 = cy - 24, cy + 24
        py1, py2 = min(1490, cy + 32), min(1502, cy + 100)
        rt1, rt2 = max(430, cy - 56), max(442, cy - 44)
        rb1, rb2 = min(1210, cy + 44), min(1222, cy + 56)
        for cx in range(74, 647, 24):
            x1, x2 = cx - 24, cx + 24
            rl1, rl2 = max(20, cx - 56), max(32, cx - 44)
            rr1, rr2 = min(688, cx + 44), min(700, cx + 56)

            wg_frac = float(wg_mask[y1:y2, x1:x2].mean())
            w_frac = float(w_mask[y1:y2, x1:x2].mean())
            if wg_frac >= 0.22 and w_frac >= 0.05:
                cash_cells.append((wg_frac + w_frac, cx, cy))
                continue

            if include_fruit_baskets and 840 <= cy <= 1140:
                ro_frac = float(ro_mask[y1:y2, x1:x2].mean())
                if ro_frac >= 0.12 and w_frac >= 0.01:
                    cash_cells.append((ro_frac + w_frac, cx, cy))
                    continue

            if cy >= 520 and w_frac >= 0.32 and wg_frac < 0.14:
                og_frac = float(og_mask[y1:y2, x1:x2].mean())
                ro_frac = float(ro_mask[y1:y2, x1:x2].mean())
                if include_cream_bubbles:
                    # Reskinned cream bubbles in 爷爷的农院 need semantic filtering:
                    # red ladybug pest bubbles are ad traps, purple fruit bubbles are order hints,
                    # black text speech bubbles and white clothing/path highlights are not actions.
                    sr_frac = float(sr_mask[y1:y2, x1:x2].mean())
                    br_frac = float(br_mask[y1:y2, x1:x2].mean())
                    pu_frac = float(pu_mask[y1:y2, x1:x2].mean())
                    bk_frac = float(bk_mask[y1:y2, x1:x2].mean())
                    yc_frac = float(yc_mask[y1:y2, x1:x2].mean())
                    if sr_frac >= 0.035 or pu_frac >= 0.04 or bk_frac >= 0.08 or yc_frac >= 0.04:
                        continue
                    seedling_icon = og_frac >= 0.055 and 0.06 <= br_frac <= 0.22
                    feed_icon = 850 <= cy <= 1040 and (cx <= 180 or cx >= 540) and 0.035 <= br_frac <= 0.22 and og_frac < 0.045
                    if seedling_icon:
                        # A real plant bubble floats over empty brown soil. Pest/speedup bubbles
                        # float over green crops; NPC/order bubbles float over stone/path tiles.
                        sx1, sx2 = max(0, cx - 42), min(REF_W, cx + 42)
                        sy1, sy2 = min(REF_H, cy + 38), min(REF_H, cy + 92)
                        if sy2 <= sy1:
                            continue
                        sub = arr[sy1:sy2, sx1:sx2]
                        sr, sg, sb = sub[:, :, 0], sub[:, :, 1], sub[:, :, 2]
                        soil_frac = float(
                            ((sr > 70) & (sr < 190) & (sg > 35) & (sg < 135) & (sb < 95) & (sr - sg > 10)).mean()
                        )
                        plant_frac = float(
                            ((sg > 90) & (sg - sr > 10) & (sg - sb > 15)).mean()
                        )
                        seedling_icon = soil_frac >= 0.40 and plant_frac <= 0.08
                    if not (seedling_icon or feed_icon):
                        continue
                elif og_frac >= 0.12 or ro_frac >= 0.08:
                    continue
                if py2 > py1 and float(yp_mask[py1:py2, max(0, cx - 36) : min(REF_W, cx + 36)].mean()) >= 0.08:
                    continue
                # Surround ring check: bubble sits on darker background rather than a solid white panel.
                ring_w = (
                    float(w_mask[rt1:rt2, max(0, cx - 44) : min(REF_W, cx + 44)].mean())
                    + float(w_mask[rb1:rb2, max(0, cx - 44) : min(REF_W, cx + 44)].mean())
                    + float(w_mask[max(0, cy - 44) : min(REF_H, cy + 44), rl1:rl2].mean())
                    + float(w_mask[max(0, cy - 44) : min(REF_H, cy + 44), rr1:rr2].mean())
                ) / 4.0
                ring_v = (
                    float(v_map[rt1:rt2, max(0, cx - 44) : min(REF_W, cx + 44)].mean())
                    + float(v_map[rb1:rb2, max(0, cx - 44) : min(REF_W, cx + 44)].mean())
                    + float(v_map[max(0, cy - 44) : min(REF_H, cy + 44), rl1:rl2].mean())
                    + float(v_map[max(0, cy - 44) : min(REF_H, cy + 44), rr1:rr2].mean())
                ) / 4.0
                if ring_v < 0.85 and ring_w < 0.35:
                    seed_cells.append((w_frac - ring_w * 0.5, cx, cy))

    def _cluster(
        cells: list[tuple[float, int, int]], state: str
    ) -> list[DynamicBubble]:
        cells_sorted = sorted(cells, key=lambda item: item[0], reverse=True)
        used = [False] * len(cells_sorted)
        bubbles: list[DynamicBubble] = []
        for idx, (score, cx, cy) in enumerate(cells_sorted):
            if used[idx]:
                continue
            members = [(score, cx, cy)]
            used[idx] = True
            for jdx in range(idx + 1, len(cells_sorted)):
                if used[jdx]:
                    continue
                _, nx, ny = cells_sorted[jdx]
                if abs(nx - cx) <= 68 and abs(ny - cy) <= 68:
                    used[jdx] = True
                    if abs(nx - cx) <= 48 and abs(ny - cy) <= 48:
                        members.append(cells_sorted[jdx])
            w_sum = sum(m[0] for m in members)
            mx = int(round(sum(m[0] * m[1] for m in members) / max(1e-6, w_sum)))
            my = int(round(sum(m[0] * m[2] for m in members) / max(1e-6, w_sum)))
            if state == "empty_seed":
                cy1, cy2 = min(1490, my + 32), min(1502, my + 92)
                if cy2 > cy1 and float(
                    yp_mask[cy1:cy2, max(0, mx - 44) : min(REF_W, mx + 44)].mean()
                ) >= 0.06:
                    continue
                center_yc = float(
                    yc_mask[
                        max(0, my - 32) : min(REF_H, my + 32),
                        max(0, mx - 32) : min(REF_W, mx + 32),
                    ].mean()
                )
                if center_yc >= 0.05:
                    continue
            if state == "empty_seed" and 850 <= my <= 1040 and (mx <= 180 or mx >= 540):
                slot_type = "fish_pond" if mx <= 180 else "livestock_pen"
                b_state = "restock_bubble"
            elif state == "empty_seed" and my >= 980:
                slot_type = "fish_pond" if mx < 360 else "livestock_pen"
                b_state = "restock_bubble"
            else:
                slot_type = "plot"
                b_state = state
            bubbles.append(
                DynamicBubble(
                    slot_id=f"dyn_{b_state}_{mx}_{my}",
                    slot_type=slot_type,
                    visual_state=b_state,
                    x=mx,
                    y=my,
                    roi=(max(0, mx - 56), max(0, my - 64), min(REF_W, mx + 56), min(REF_H, my + 72)),
                    score=round(score, 3),
                )
            )
        return bubbles

    out = _cluster(cash_cells, "harvest_cash") + _cluster(seed_cells, "empty_seed")
    return out


def detect_generic_modal_action(
    img: Image.Image, scene: Optional[str] = None
) -> Optional[PopupReflex]:
    """High-confidence heuristic fallback for generic withdrawal back arrows or safe batch pills."""
    rgb = img if img.mode == "RGB" else img.convert("RGB")
    if rgb.size != (REF_W, REF_H):
        rgb = rgb.resize((REF_W, REF_H), Image.Resampling.BILINEAR)
    arr = np.asarray(rgb, dtype=np.int16)

    if scene is None:
        scene, _, _ = classify_scene_adaptive(rgb)
    if scene == "courtyard":
        return None

    # 1. White-header subpage top-left '<' back arrow at (62, 102)
    header = _slice_metrics(arr, 120, 70, 620, 130)
    arrow_sub = arr[82:122, 40:84]
    dark_frac = float((arrow_sub.max(axis=2) < 120).mean())
    if header["w"] >= 0.55 and header["v_mean"] >= 0.82 and 0.03 <= dark_frac <= 0.45:
        return PopupReflex(
            reflex_id="heuristic_back_arrow",
            dhash_hex="",
            center_rgb=[],
            action_type="tap",
            x=62,
            y=102,
            label="heuristic_back_arrow",
            notes="Generic white-header top-left back arrow",
        )

    # 2. Safe non-video bottom pill button (一键种植/一键养殖) at (250..470, 1190..1285)
    if scene == "modal_popup":
        pill = _slice_metrics(arr, 250, 1190, 470, 1285)
        if (pill["gl"] >= 0.35 or pill["yp"] >= 0.35) and pill["ro"] < 0.12:
            return PopupReflex(
                reflex_id="heuristic_batch_pill",
                dhash_hex="",
                center_rgb=[],
                action_type="tap",
                x=360,
                y=1240,
                label="heuristic_batch_pill",
                notes="Generic safe green/yellow batch button without video badge",
            )

    return None


class FarmingArchetypeRunner:
    """Generic Farming SOP runner: CLEAR_POPUPS -> HARVEST -> PLANT -> RESTOCK -> CRAFT -> ORDER_SUBMIT -> COOLDOWN_EXIT."""

    SOP_STAGES = (
        "CLEAR_POPUPS",
        "HARVEST",
        "PLANT",
        "RESTOCK",
        "CRAFT",
        "ORDER_SUBMIT",
        "COOLDOWN_EXIT",
    )

    def __init__(
        self,
        pkg: str,
        db: ExperienceDB | LayeredExperienceDB,
        layout: str = "auto",
        allow_heuristic_reflex: bool = False,
        unknown_dir: Path = DEFAULT_UNKNOWN_DIR,
    ) -> None:
        self.pkg = pkg
        self.db = db
        self.layout = layout
        self.allow_heuristic_reflex = allow_heuristic_reflex
        self.unknown_dir = unknown_dir

    def inspect_board(self, img: Image.Image) -> tuple[BoardState, list[PlannedAction], str]:
        """Analyze frame using fixed courtyard_4x2 or dynamic_bubbles depending on layout."""
        t0 = time.monotonic()
        board = analyze_frame(img)
        effective_layout = self.layout

        if self.layout != "courtyard_4x2":
            adaptive_scene, adaptive_conf, adaptive_diag = classify_scene_adaptive(img)
            if board.scene != "courtyard" and adaptive_scene == "courtyard":
                board.scene = adaptive_scene
                board.scene_confidence = adaptive_conf
                board.anchor_scores = adaptive_diag

        if board.scene != "courtyard":
            return board, [], effective_layout

        fixed_actions = plan_fast_actions(board, self.db)
        known_fixed_plots = sum(
            1 for p in board.plots if p.visual_state not in ("unknown",)
        )
        is_fixed_4x2_hud = int(board.anchor_scores.get("hit_count", 0)) >= 4

        use_dynamic = False
        if self.layout == "dynamic_bubbles":
            use_dynamic = True
        elif (
            self.layout == "auto"
            and not fixed_actions
            and (not is_fixed_4x2_hud or known_fixed_plots < 2)
        ):
            use_dynamic = True

        if not use_dynamic:
            return board, fixed_actions, "courtyard_4x2"

        bubbles = scan_dynamic_bubbles(
            img,
            include_fruit_baskets=(self.pkg == "com.nndsgd.neet"),
            include_cream_bubbles=(self.pkg == "com.hnscsj.yydny"),
        )
        dyn_actions: list[PlannedAction] = []
        prio = {"harvest_cash": 100, "empty_seed": 80, "restock_bubble": 60}
        for b in bubbles:
            if b.visual_state != "harvest_cash" and self.db.should_prune(
                b.slot_type, b.visual_state
            ):
                continue
            dyn_actions.append(
                PlannedAction(
                    slot_id=b.slot_id,
                    slot_type=b.slot_type,
                    visual_state=b.visual_state,
                    category="plot_tap",
                    x=b.x,
                    y=b.y,
                    roi=b.roi,
                    priority=prio.get(b.visual_state, 50),
                    q_value=self.db.get_q_value(b.slot_type, b.visual_state, default=0.5),
                    reason=f"dynamic {b.slot_type}:{b.visual_state}",
                )
            )
        dyn_actions.sort(key=lambda a: (a.priority, a.q_value), reverse=True)
        board.analysis_ms = round((time.monotonic() - t0) * 1000.0, 2)
        return board, dyn_actions, "dynamic_bubbles"

    def _resolve_popup(self, img: Image.Image, scene: str) -> Optional[PopupReflex]:
        reflex = self.db.match_popup_reflex(img)
        if reflex is None and self.allow_heuristic_reflex:
            reflex = detect_generic_modal_action(img, scene=scene)
        return reflex

    def run(
        self,
        controller: DeviceController,
        max_cycles: int = 5,
        use_macro_if_supported: bool = False,
    ) -> dict[str, Any]:
        t0 = time.monotonic()
        steps_log: list[dict[str, Any]] = []
        reflex_hits = 0
        layout_used = self.layout

        for cycle in range(1, max_cycles + 1):
            frame = controller.fetch_frame()
            board, actions, layout_used = self.inspect_board(frame.image)

            if board.scene != "courtyard":
                reflex = self._resolve_popup(frame.image, board.scene)
                if reflex is None:
                    time.sleep(0.28)
                    settled_frame = controller.fetch_frame()
                    settled_board, settled_actions, layout_used = self.inspect_board(
                        settled_frame.image
                    )
                    if settled_board.scene == "courtyard":
                        frame = settled_frame
                        board = settled_board
                        actions = settled_actions
                    else:
                        reflex = self._resolve_popup(settled_frame.image, settled_board.scene)
                        if reflex is not None:
                            frame = settled_frame
                            board = settled_board

                if board.scene != "courtyard":
                    if reflex is None:
                        saved = _save_unknown_modal(frame, self.pkg, self.unknown_dir)
                        self.db.save()
                        return {
                            "status": "NEEDS_SLOW_BRAIN",
                            "pkg": self.pkg,
                            "archetype": "farming",
                            "layout_used": layout_used,
                            "stage": "CLEAR_POPUPS",
                            "cycle": cycle,
                            "scene": board.scene,
                            "frame_path": str(saved),
                            "reason": f"Unrecognized non-courtyard screen ({board.scene})",
                            "reflex_hits": reflex_hits,
                            "steps_executed": len(steps_log),
                            "steps": steps_log,
                            "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2),
                        }
                    reflex_hits += 1
                    eff, _ = _execute_popup_reflex(controller, reflex, frame, self.db)
                    steps_log.append(
                        {
                            "cycle": cycle,
                            "stage": "CLEAR_POPUPS",
                            "kind": "popup_reflex",
                            "label": reflex.label,
                            "effective": eff,
                        }
                    )
                    continue

            if not actions:
                self.db.save()
                return {
                    "status": "IDLE_NO_ACTIONS",
                    "pkg": self.pkg,
                    "archetype": "farming",
                    "layout_used": layout_used,
                    "stage": "COOLDOWN_EXIT",
                    "cycle": cycle,
                    "scene": board.scene,
                    "reflex_hits": reflex_hits,
                    "steps_executed": len(steps_log),
                    "steps": steps_log,
                    "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2),
                }

            seq_res = controller.execute_sequence(
                actions,
                initial_frame=frame,
                expected_scene="courtyard",
                scene_checker=lambda img: classify_scene_adaptive(img)[0],
                delay_provider=lambda act: self.db.get_delay_ms(act.category),
                stop_on_scene_change=True,
                use_macro_if_supported=use_macro_if_supported,
            )

            interrupted_popup = seq_res.stopped_reason.startswith("scene_changed")
            inter_frame = seq_res.interrupted_frame if interrupted_popup else None
            inter_board: Optional[BoardState] = None
            matched_reflex: Optional[PopupReflex] = None
            if interrupted_popup and inter_frame is not None:
                inter_board, _, _ = self.inspect_board(inter_frame.image)
                matched_reflex = self._resolve_popup(inter_frame.image, inter_board.scene)
                if matched_reflex is None:
                    time.sleep(0.28)
                    settled_frame = controller.fetch_frame()
                    settled_board, _, _ = self.inspect_board(settled_frame.image)
                    if settled_board.scene == "courtyard":
                        interrupted_popup = False
                        inter_frame = None
                    else:
                        inter_frame = settled_frame
                        inter_board = settled_board
                        matched_reflex = self._resolve_popup(
                            settled_frame.image, settled_board.scene
                        )

            productive_drawer = _is_productive_drawer_reflex(matched_reflex)
            for idx, res in enumerate(seq_res.results):
                act = actions[idx]
                is_last_popup = interrupted_popup and (idx == len(seq_res.results) - 1)
                step_effective = res.effective
                step_roi_diff = res.roi_diff
                if is_last_popup and productive_drawer:
                    step_effective = True
                    step_roi_diff = max(step_roi_diff, self.db.NOOP_DIFF_THRESHOLD)
                    penalize_popup = False
                elif is_last_popup and act.visual_state == "harvest_cash" and res.effective:
                    penalize_popup = False
                else:
                    penalize_popup = is_last_popup

                q_entry, reward = self.db.update_q(
                    act.slot_type,
                    act.visual_state,
                    effective=step_effective,
                    roi_diff=step_roi_diff,
                    popup=penalize_popup,
                )
                new_delay = self.db.record_timing(
                    act.category, clean_effective=(step_effective and not penalize_popup)
                )
                self.db.record_action_latency(res.total_ms)
                stage = {
                    "harvest_cash": "HARVEST",
                    "empty_seed": "PLANT",
                    "restock_bubble": "RESTOCK",
                    "brew_ready": "CRAFT",
                    "order_ready": "ORDER_SUBMIT",
                }.get(act.visual_state, "HARVEST")
                step_entry = {
                    "cycle": cycle,
                    "stage": stage,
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
                self.db.append_trajectory(step_entry)

            if interrupted_popup and inter_frame is not None:
                if matched_reflex is None:
                    assert inter_board is not None
                    saved = _save_unknown_modal(inter_frame, self.pkg, self.unknown_dir)
                    self.db.save()
                    return {
                        "status": "NEEDS_SLOW_BRAIN",
                        "pkg": self.pkg,
                        "archetype": "farming",
                        "layout_used": layout_used,
                        "stage": "CLEAR_POPUPS",
                        "cycle": cycle,
                        "scene": inter_board.scene,
                        "frame_path": str(saved),
                        "reason": f"Mid-burst popup ({seq_res.stopped_reason})",
                        "reflex_hits": reflex_hits,
                        "steps_executed": len(steps_log),
                        "steps": steps_log,
                        "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2),
                    }
                reflex_hits += 1
                eff, _ = _execute_popup_reflex(
                    controller, matched_reflex, inter_frame, self.db
                )
                steps_log.append(
                    {
                        "cycle": cycle,
                        "stage": "CLEAR_POPUPS",
                        "kind": "popup_reflex",
                        "label": matched_reflex.label,
                        "effective": eff,
                    }
                )

        self.db.save()
        return {
            "status": "COMPLETED",
            "pkg": self.pkg,
            "archetype": "farming",
            "layout_used": layout_used,
            "stage": "COOLDOWN_EXIT",
            "cycles": max_cycles,
            "reflex_hits": reflex_hits,
            "steps_executed": len(steps_log),
            "steps": steps_log,
            "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2),
        }
