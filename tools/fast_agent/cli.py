"""CLI entrypoint for fast_agent perception, execution, popup teaching, playlist, and stats."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Optional

from PIL import Image, ImageDraw, ImageFont

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from fast_agent.archetypes import FarmingArchetypeRunner
    from fast_agent.controller import DeviceController
    from fast_agent.coordinate_profiles import lookup_coordinate_profile, upsert_coordinate_profile
    from fast_agent.experience_db import LayeredExperienceDB
    from fast_agent.game_registry import GameRegistry
    from fast_agent.local_vlm import LMStudioError, LMStudioVLMClient, normalized_point_to_frame
    from fast_agent.playlist import run_playlist
    from fast_agent.vlm_benchmark import load_benchmark_cases, run_benchmark
    from fast_agent.vlm_executor import AllowedRegion, VLMExecutionPolicy, execute_mobile_action
    from fast_agent.yysg_skill import (
        PACKAGE_NAME,
        analyze_frame,
        make_yysg_guard,
        make_yysg_modal_guard,
        run_fast_episode,
    )
else:
    from .archetypes import FarmingArchetypeRunner
    from .controller import DeviceController
    from .coordinate_profiles import lookup_coordinate_profile, upsert_coordinate_profile
    from .experience_db import LayeredExperienceDB
    from .game_registry import GameRegistry
    from .local_vlm import LMStudioError, LMStudioVLMClient, normalized_point_to_frame
    from .playlist import run_playlist
    from .vlm_benchmark import load_benchmark_cases, run_benchmark
    from .vlm_executor import AllowedRegion, VLMExecutionPolicy, execute_mobile_action
    from .yysg_skill import (
        PACKAGE_NAME,
        analyze_frame,
        make_yysg_guard,
        make_yysg_modal_guard,
        run_fast_episode,
    )


def _make_db(args: argparse.Namespace) -> LayeredExperienceDB:
    reg = GameRegistry()
    entry = reg.resolve(args.pkg)
    archetype = getattr(args, "archetype", None) or entry.archetype
    return LayeredExperienceDB(
        args.pkg,
        archetype=archetype,
        pkg_path=getattr(args, "db_path", None),
    )


def cmd_inspect(args: argparse.Namespace) -> int:
    reg = GameRegistry()
    entry = reg.resolve(args.pkg)
    db = _make_db(args)
    if args.image == "live":
        if not args.device:
            raise SystemExit("--device is required when --image live")
        with DeviceController(
            args.device, base_url=args.server, guard=make_yysg_guard()
        ) as ctrl:
            snap = ctrl.fetch_frame()
            img = snap.image
    else:
        img = Image.open(args.image).convert("RGB")

    runner = FarmingArchetypeRunner(args.pkg, db, layout=entry.layout)
    board, actions, layout_used = runner.inspect_board(img)
    out = board.to_dict()
    out["layout_used"] = layout_used
    out["archetype"] = entry.archetype
    out["planned_actions"] = [
        {
            "slot_id": a.slot_id,
            "slot_type": a.slot_type,
            "visual_state": a.visual_state,
            "x": a.x,
            "y": a.y,
            "priority": a.priority,
            "q_value": a.q_value,
            "reason": a.reason,
        }
        for a in actions
    ]
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    reg = GameRegistry()
    entry = reg.resolve(args.pkg)
    if entry.archetype != "farming":
        print(
            json.dumps(
                {
                    "status": "UNSUPPORTED_ARCHETYPE",
                    "pkg": args.pkg,
                    "label": entry.label,
                    "archetype": entry.archetype,
                    "reason": "fast_agent run currently only supports farming archetype runners",
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 2
    db = _make_db(args)
    with DeviceController(
        args.device,
        base_url=args.server,
        guard=make_yysg_guard(),
        jitter_px=args.jitter_px,
        delay_jitter_ratio=args.delay_jitter,
    ) as ctrl:
        if entry.layout == "courtyard_4x2":
            result = run_fast_episode(
                ctrl,
                db,
                max_cycles=args.max_cycles,
                use_macro_if_supported=args.macro,
            )
        else:
            runner = FarmingArchetypeRunner(args.pkg, db, layout=entry.layout)
            result = runner.run(
                ctrl,
                max_cycles=args.max_cycles,
                use_macro_if_supported=args.macro,
            )
    _attach_vlm_shadow(args, result)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("status") != "NEEDS_SLOW_BRAIN" else 2


COMBOS_PATH = Path(__file__).resolve().parents[2] / "docs" / "game-skills" / "combos.json"
TRACKER_PKG = "com.example.multi_run_logs"


def _load_combos() -> dict:
    if not COMBOS_PATH.exists():
        return {}
    return json.loads(COMBOS_PATH.read_text(encoding="utf-8"))


def cmd_combo(args: argparse.Namespace) -> int:
    """Replay a verified multi-step action combo for a game (frame coords).

    Each step: {"op":"tap","xy":[x,y],"wait":s,"verify":bool,"note":str}
               {"op":"key","key":"back"} / {"op":"wait","wait":s}
               {"op":"launch","pkg":"..."} / {"op":"switch","pkg":"..."} (tracker->launch)
    Aborts on the first ineffective verified tap or failed command; prints
    NEEDS_SLOW_BRAIN so the caller can fall back to vision mode.
    """
    combos = _load_combos()
    game = combos.get(args.pkg, {})
    if args.list:
        print(json.dumps({args.pkg: sorted(game.keys())}, ensure_ascii=False))
        return 0
    combo = game.get(args.name)
    if not combo:
        print(json.dumps({"status": "UNKNOWN_COMBO", "pkg": args.pkg,
                          "name": args.name, "known": sorted(game.keys())},
                         ensure_ascii=False))
        return 2
    steps = list(combo.get("steps", []))
    # optional one-off prefix taps, e.g. a bubble position that varies
    for pre in args.prefix or []:
        px, py = (float(v) for v in pre.split(","))
        steps.insert(0, {"op": "tap", "xy": [px, py], "wait": 2.0, "note": "prefix"})

    log = []
    status = "completed"
    with DeviceController(
        args.device,
        base_url=args.server,
        jitter_px=args.jitter_px,
        delay_jitter_ratio=args.delay_jitter,
    ) as ctrl:
        for i, st in enumerate(steps):
            op = st.get("op", "tap")
            wait = float(st.get("wait", 1.5))
            entry = {"i": i, "op": op, "note": st.get("note", "")}
            if op == "tap":
                x, y = st["xy"]
                if args.dry:
                    entry["result"] = "dry"
                    log.append(entry)
                    continue
                r = ctrl.execute_tap(x, y)
                entry["result"] = {"ok": r.ok, "effective": r.effective}
                if not r.ok or (st.get("verify") and not r.effective):
                    status = f"NEEDS_SLOW_BRAIN:step{i}:{st.get('note','tap')}:{r.cmd_status}"
                    log.append(entry)
                    break
            elif op == "key":
                if args.dry:
                    entry["result"] = "dry"
                    log.append(entry)
                    continue
                ok = ctrl.execute_key(st["key"]) if hasattr(ctrl, "execute_key") else ctrl.execute_back()
                entry["result"] = ok
                if not ok:
                    status = f"NEEDS_SLOW_BRAIN:step{i}:key"
                    log.append(entry)
                    break
            elif op == "wait":
                pass
            elif op == "launch":
                cid, stt, _ = ctrl.launch_app(st["pkg"])
                entry["result"] = stt
                if stt != "done":
                    status = f"NEEDS_SLOW_BRAIN:step{i}:launch:{stt}"
                    log.append(entry)
                    break
            elif op == "switch":
                cid, stt, _ = ctrl.launch_app(TRACKER_PKG)
                entry["tracker"] = stt
                import time as _t
                _t.sleep(float(st.get("tracker_wait", 3.5)))
                cid, stt, _ = ctrl.launch_app(st["pkg"])
                entry["result"] = stt
                if stt != "done":
                    status = f"NEEDS_SLOW_BRAIN:step{i}:switch:{stt}"
                    log.append(entry)
                    break
            log.append(entry)
            if wait > 0:
                import time as _t
                _t.sleep(wait)
    print(json.dumps({"status": status, "pkg": args.pkg,
                      "combo": args.name, "steps": log}, ensure_ascii=False, indent=2))
    return 0 if status == "completed" else 3


def cmd_teach_popup(args: argparse.Namespace) -> int:
    img = Image.open(args.image).convert("RGB")
    scene = analyze_frame(img).scene
    guard = make_yysg_modal_guard() if scene != "courtyard" else make_yysg_guard()
    if args.action == "tap":
        if args.x is None or args.y is None:
            raise SystemExit("--x and --y are required when --action tap")
        guard.assert_tap_safe(args.x, args.y, frame_w=img.width, frame_h=img.height)

    db = _make_db(args)
    reflex, target_db = db.register_popup_reflex(
        img,
        action_type=args.action,
        x=args.x,
        y=args.y,
        label=args.label,
        notes=args.notes or "",
        scope=args.scope,
    )
    target_db.save()
    print(
        json.dumps(
            {
                "status": "OK",
                "scope": args.scope,
                "db_path": str(target_db.path),
                "reflex": {
                    "reflex_id": reflex.reflex_id,
                    "dhash_hex": reflex.dhash_hex,
                    "card_dhash_hex": reflex.card_dhash_hex,
                    "center_rgb": reflex.center_rgb,
                    "action_type": reflex.action_type,
                    "x": reflex.x,
                    "y": reflex.y,
                    "label": reflex.label,
                },
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def _load_preview_font(size: int) -> ImageFont.ImageFont:
    for path in (
        "/System/Library/Fonts/PingFang.ttc",
        "/System/Library/Fonts/STHeiti Light.ttc",
        "/Library/Fonts/Arial Unicode.ttf",
    ):
        try:
            return ImageFont.truetype(path, size)
        except Exception:
            pass
    return ImageFont.load_default()


def _parse_preview_point(spec: str) -> tuple[float, float, str]:
    parts = spec.split(",", 2)
    if len(parts) < 2:
        raise SystemExit(f"bad --point {spec!r}; expected x,y[,label]")
    try:
        x = float(parts[0].strip())
        y = float(parts[1].strip())
    except ValueError as exc:
        raise SystemExit(f"bad --point {spec!r}; x/y must be numeric") from exc
    label = parts[2].strip() if len(parts) > 2 else ""
    return x, y, label


def cmd_save_tap_profile(args: argparse.Namespace) -> int:
    if args.coord_space == "device":
        x = int(round(args.x * args.frame_w / float(args.screen_w)))
        y = int(round(args.y * args.frame_h / float(args.screen_h)))
    else:
        x = int(round(args.x))
        y = int(round(args.y))
    entry = upsert_coordinate_profile(
        device_id=args.device,
        pkg=args.pkg,
        action=args.action,
        x=x,
        y=y,
        notes=args.notes,
        method=args.method,
        screen_w=args.screen_w,
        screen_h=args.screen_h,
        frame_w=args.frame_w,
        frame_h=args.frame_h,
    )
    print(
        json.dumps(
            {
                "status": "OK",
                "device": args.device,
                "pkg": args.pkg,
                "action": args.action,
                "entry": entry,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def cmd_preview_tap(args: argparse.Namespace) -> int:
    screen_w = args.screen_w
    screen_h = args.screen_h
    if args.image == "live":
        if not args.device:
            raise SystemExit("--device is required when --image live")
        with DeviceController(args.device, base_url=args.server) as ctrl:
            snap = ctrl.fetch_frame()
            img = snap.image.copy()
            try:
                meta = ctrl.fetch_meta()
                screen_w = meta.screen_w
                screen_h = meta.screen_h
            except Exception:
                pass
    else:
        img = Image.open(args.image).convert("RGB")

    fw, fh = img.size
    points = []
    for idx, spec in enumerate(args.point, 1):
        raw_x, raw_y, label = _parse_preview_point(spec)
        if args.coord_space == "device":
            dev_x = int(round(raw_x))
            dev_y = int(round(raw_y))
            fx = raw_x * fw / float(screen_w)
            fy = raw_y * fh / float(screen_h)
        else:
            fx = raw_x
            fy = raw_y
            dev_x = int(round(raw_x * screen_w / float(fw)))
            dev_y = int(round(raw_y * screen_h / float(fh)))
        fx_i = int(round(fx))
        fy_i = int(round(fy))
        points.append(
            {
                "index": idx,
                "label": label or f"p{idx}",
                "input": {"x": raw_x, "y": raw_y, "space": args.coord_space},
                "frame": {"x": fx_i, "y": fy_i},
                "device": {"x": dev_x, "y": dev_y},
            }
        )

    crosshaired = img.copy().convert("RGB")
    cross_draw = ImageDraw.Draw(crosshaired)
    font = _load_preview_font(18)
    small_font = _load_preview_font(13)

    if args.grid:
        for gx in range(100, fw, 100):
            cross_draw.line((gx, 0, gx, fh), fill=(255, 255, 255), width=1)
            cross_draw.text((gx + 2, 4), str(gx), fill=(255, 255, 255), font=small_font)
        for gy in range(100, fh, 100):
            cross_draw.line((0, gy, fw, gy), fill=(255, 255, 255), width=1)
            cross_draw.text((4, gy + 2), str(gy), fill=(255, 255, 255), font=small_font)

    # Crosshairs belong on both full image and crops; text labels stay on the full image
    # or on a bottom strip so they never cover the target being validated.
    for item in points:
        idx = item["index"]
        x = item["frame"]["x"]
        y = item["frame"]["y"]
        color = (255, 45, 45) if idx == 1 else (255, 170, 0)
        cross_draw.line((x - 28, y, x + 28, y), fill=color, width=3)
        cross_draw.line((x, y - 28, x, y + 28), fill=color, width=3)
        cross_draw.ellipse((x - 15, y - 15, x + 15, y + 15), outline=color, width=3)
        cross_draw.ellipse((x - 4, y - 4, x + 4, y + 4), fill=(255, 255, 0))

    annotated = crosshaired.copy()
    draw = ImageDraw.Draw(annotated)
    for item in points:
        idx = item["index"]
        x = item["frame"]["x"]
        y = item["frame"]["y"]
        label = item["label"]
        text = f"{idx}:{label} f({x},{y}) d({item['device']['x']},{item['device']['y']})"
        bbox = draw.textbbox((0, 0), text, font=font)
        tw = bbox[2] - bbox[0]
        th = bbox[3] - bbox[1]
        tx = min(max(4, x + 18), max(4, fw - tw - 12))
        ty = min(max(4, y - 34), max(4, fh - th - 12))
        draw.rectangle((tx - 4, ty - 3, tx + tw + 5, ty + th + 6), fill=(0, 0, 0))
        draw.text((tx, ty), text, fill=(255, 255, 255), font=font)

    crop_paths = []
    for item in points:
        idx = item["index"]
        x = item["frame"]["x"]
        y = item["frame"]["y"]
        label = item["label"]
        crop_w = min(args.crop_w, fw)
        crop_h = min(args.crop_h, fh)
        left = min(max(0, x - crop_w // 2), fw - crop_w)
        top = min(max(0, y - crop_h // 2), fh - crop_h)
        crop = crosshaired.crop((left, top, left + crop_w, top + crop_h))
        scale = args.zoom
        crop = crop.resize((crop_w * scale, crop_h * scale), Image.Resampling.NEAREST)
        text = f"{idx}:{label} f({x},{y}) d({item['device']['x']},{item['device']['y']})"
        strip_h = 30
        with_strip = Image.new("RGB", (crop.width, crop.height + strip_h), (0, 0, 0))
        with_strip.paste(crop, (0, strip_h))
        strip_draw = ImageDraw.Draw(with_strip)
        strip_draw.text((6, 5), text, fill=(255, 255, 255), font=small_font)
        crop_path = str(Path(args.output).with_name(f"{Path(args.output).stem}_p{idx}.png"))
        with_strip.save(crop_path)
        item["crop_path"] = crop_path
        crop_paths.append(crop_path)

    Path(args.output).parent.mkdir(parents=True, exist_ok=True)
    annotated.save(args.output, quality=92)
    print(
        json.dumps(
            {
                "status": "OK",
                "image": args.image,
                "output": args.output,
                "frame_size": {"w": fw, "h": fh},
                "device_size": {"w": screen_w, "h": screen_h},
                "coord_space": args.coord_space,
                "points": points,
                "crop_paths": crop_paths,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


VLM_SHADOW_DEFAULT_INSTRUCTION = (
    "这是一个未知游戏弹层或子页面。请只判断下一步最安全的关闭/返回动作："
    "优先找右上角真正的 X 或左上角返回箭头；绝对不要点击提现、安装、视频奖励、"
    "领取、直接打款、立即获取或第三方跳转按钮。如果没有安全动作，输出 terminate failure。"
)


def _vlm_shadow_for_frame(args: argparse.Namespace, frame_path: str) -> dict[str, object]:
    try:
        img = Image.open(frame_path).convert("RGB")
    except Exception as exc:
        return {"status": "IMAGE_ERROR", "frame_path": frame_path, "error": str(exc)}
    client = _vlm_client(args)
    instruction = getattr(args, "vlm_instruction", "") or VLM_SHADOW_DEFAULT_INSTRUCTION
    try:
        inference = client.infer_mobile_action(
            img,
            instruction,
            max_tokens=getattr(args, "max_tokens", 384),
        )
    except LMStudioError as exc:
        return {"status": "VLM_ERROR", "frame_path": frame_path, "error": str(exc)}
    payload: dict[str, object] = {
        "status": "OK" if inference.ok else "PARSE_ERROR",
        "frame_path": frame_path,
        "instruction": instruction,
        "inference": inference.to_dict(),
        "executed": False,
        "mode": "shadow",
    }
    if inference.action is not None:
        mapping = _coordinate_mapping_payload(
            inference.action,
            img.width,
            img.height,
            getattr(args, "coordinate_scale", 999),
        )
        if mapping is not None:
            payload["coordinate_mapping"] = mapping
    return payload


def _attach_vlm_shadow(args: argparse.Namespace, result: dict[str, object]) -> None:
    if not getattr(args, "vlm_shadow", False):
        return
    targets: list[tuple[dict[str, object], str]] = []
    frame_path = str(result.get("frame_path") or "")
    if result.get("status") == "NEEDS_SLOW_BRAIN" and frame_path:
        targets.append((result, frame_path))
    for item in result.get("results") or []:
        if not isinstance(item, dict):
            continue
        item_frame = str(item.get("frame_path") or "")
        if item.get("status") == "NEEDS_SLOW_BRAIN" and item_frame:
            targets.append((item, item_frame))
    seen: set[str] = set()
    for target, path in targets:
        if path in seen:
            continue
        seen.add(path)
        target["vlm_shadow"] = _vlm_shadow_for_frame(args, path)


def cmd_playlist(args: argparse.Namespace) -> int:
    pkgs: Optional[list[str]] = None
    if args.packages:
        pkgs = [p.strip() for p in args.packages.split(",") if p.strip()]
    result = run_playlist(
        device_id=args.device,
        base_url=args.server,
        packages=pkgs,
        genre=args.genre,
        max_cycles_per_game=args.max_cycles,
        load_timeout_s=args.load_timeout,
        default_cooldown_s=args.cooldown,
        on_unknown=args.on_unknown,
        ignore_cooldown=args.ignore_cooldown,
        allow_heuristic_reflex=args.allow_heuristic_reflex,
        jitter_px=args.jitter_px,
        delay_jitter_ratio=args.delay_jitter,
    )
    _attach_vlm_shadow(args, result)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("status") != "STOPPED_ON_UNKNOWN" else 2


def _vlm_guard(args: argparse.Namespace):
    if getattr(args, "guard_mode", "modal") == "courtyard":
        return make_yysg_guard()
    return make_yysg_modal_guard()


def _yysg_scene_checker(img: Image.Image) -> tuple[str, float]:
    board = analyze_frame(img)
    return board.scene, board.scene_confidence


def _vlm_client(args: argparse.Namespace) -> LMStudioVLMClient:
    return LMStudioVLMClient(
        base_url=args.vlm_server,
        model=args.model,
        timeout_s=args.vlm_timeout,
    )


def _coordinate_mapping_payload(
    inference_action: object,
    frame_w: int,
    frame_h: int,
    coordinate_scale: int,
    ctrl: Optional[DeviceController] = None,
) -> Optional[dict[str, object]]:
    coordinate = getattr(inference_action, "coordinate", None)
    if coordinate is None:
        return None
    frame_xy = normalized_point_to_frame(
        coordinate, frame_w, frame_h, coordinate_scale=coordinate_scale
    )
    out: dict[str, object] = {
        "normalized_xy": [coordinate[0], coordinate[1]],
        "coordinate_scale": coordinate_scale,
        "frame_xy": [frame_xy[0], frame_xy[1]],
    }
    if ctrl is not None:
        dev_xy = ctrl.frame_to_device(frame_xy[0], frame_xy[1], frame_w=frame_w, frame_h=frame_h)
        out["device_xy"] = [dev_xy[0], dev_xy[1]]
    return out


def cmd_vlm_probe(args: argparse.Namespace) -> int:
    ctrl: Optional[DeviceController] = None
    try:
        if args.image == "live":
            if not args.device:
                raise SystemExit("--device is required when --image live")
            ctrl = DeviceController(
                args.device,
                base_url=args.server,
                guard=_vlm_guard(args),
                jitter_px=0.0,
            )
            snap = ctrl.fetch_frame()
            img = snap.image
        else:
            img = Image.open(args.image).convert("RGB")
        client = _vlm_client(args)
        try:
            inference = client.infer_mobile_action(
                img,
                args.instruction,
                max_tokens=args.max_tokens,
            )
        except LMStudioError as exc:
            print(json.dumps({"status": "VLM_ERROR", "error": str(exc)}, ensure_ascii=False, indent=2))
            return 4
        payload: dict[str, object] = {
            "status": "OK" if inference.ok else "PARSE_ERROR",
            "instruction": args.instruction,
            "image": args.image,
            "frame_size": {"w": img.width, "h": img.height},
            "inference": inference.to_dict(),
        }
        if inference.action is not None:
            mapping = _coordinate_mapping_payload(
                inference.action,
                img.width,
                img.height,
                args.coordinate_scale,
                ctrl=ctrl,
            )
            if mapping is not None:
                payload["coordinate_mapping"] = mapping
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0 if inference.ok else 3
    finally:
        if ctrl is not None:
            ctrl.close()


def cmd_vlm_act(args: argparse.Namespace) -> int:
    region = AllowedRegion.parse(args.roi) if args.roi else None
    verify_region = AllowedRegion.parse(args.verify_roi) if args.verify_roi else None
    snap_point = None
    if args.snap_point:
        parts = [p.strip() for p in args.snap_point.split(",") if p.strip()]
        if len(parts) != 2:
            raise SystemExit("--snap-point must be x,y in frame coordinates")
        snap_point = (int(float(parts[0])), int(float(parts[1])))
    elif args.profile_action:
        profile = lookup_coordinate_profile(args.device, args.pkg, args.profile_action)
        if profile is None:
            raise SystemExit(f"No validated coordinate profile for {args.pkg}:{args.profile_action}")
        snap_point = (int(profile["x"]), int(profile["y"]))
    elif args.snap_roi_center and region is not None:
        snap_point = ((region.x1 + region.x2) // 2, (region.y1 + region.y2) // 2)
    with DeviceController(
        args.device,
        base_url=args.server,
        guard=_vlm_guard(args),
        jitter_px=0.0,
    ) as ctrl:
        before = ctrl.fetch_frame()
        client = _vlm_client(args)
        try:
            inference = client.infer_mobile_action(
                before.image,
                args.instruction,
                max_tokens=args.max_tokens,
            )
        except LMStudioError as exc:
            print(json.dumps({"status": "VLM_ERROR", "error": str(exc)}, ensure_ascii=False, indent=2))
            return 4
        if not inference.ok or inference.action is None:
            print(
                json.dumps(
                    {
                        "status": "PARSE_ERROR",
                        "instruction": args.instruction,
                        "inference": inference.to_dict(),
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 3
        if args.execute and inference.action.action == "click" and region is None:
            execution_payload = {
                "status": "blocked",
                "reason": "executing a VLM click requires an explicit --roi x1,y1,x2,y2 safety region",
                "action": inference.action.action,
            }
        else:
            policy = VLMExecutionPolicy(
                allowed_region=region,
                coordinate_scale=args.coordinate_scale,
                snap_point=snap_point,
                verify_region=verify_region,
                expect_scene=args.expect_scene,
            )
            execution_payload = execute_mobile_action(
                ctrl,
                inference.action,
                policy=policy,
                before_frame=before,
                dry_run=not args.execute,
                scene_checker=_yysg_scene_checker,
            ).to_dict()
        payload = {
            "status": execution_payload.get("status"),
            "instruction": args.instruction,
            "frame_size": {"w": before.frame_w, "h": before.frame_h},
            "inference": inference.to_dict(),
            "execution": execution_payload,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        status = str(execution_payload.get("status"))
        if status in ("dry_run", "executed"):
            if status == "executed" and execution_payload.get("cmd_status") not in ("", "done"):
                return 7
            return 0
        if status == "verification_failed":
            return 8
        if status == "blocked":
            return 5
        if status == "unsupported":
            return 6
        return 7


def cmd_vlm_benchmark(args: argparse.Namespace) -> int:
    cases = load_benchmark_cases(args.cases)
    client = _vlm_client(args)
    report = run_benchmark(client, cases, max_tokens=args.max_tokens)
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        Path(args.output).write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0 if report["summary"]["parse_rate"] > 0 else 4


def cmd_stats(args: argparse.Namespace) -> int:
    db = _make_db(args)
    print(json.dumps(db.summary(), ensure_ascii=False, indent=2))
    return 0


def _add_vlm_shadow_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--vlm-shadow", action="store_true", help="On NEEDS_SLOW_BRAIN, ask the local VLM for a proposed safe close/back action but never execute it")
    parser.add_argument(
        "--vlm-server",
        default=os.environ.get("FAST_AGENT_LMSTUDIO_URL", "http://192.168.66.67:1234/v1"),
    )
    parser.add_argument("--model", default=os.environ.get("FAST_AGENT_VLM_MODEL", "mai-ui-2b-v2"))
    parser.add_argument("--vlm-instruction", default="")
    parser.add_argument("--coordinate-scale", type=int, default=999)
    parser.add_argument("--max-tokens", type=int, default=384)
    parser.add_argument("--vlm-timeout", type=float, default=45.0)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fast_agent",
        description="Experience-driven fast phone agent CLI",
    )
    sub = parser.add_subparsers(dest="subcommand", required=True)

    p_ins = sub.add_parser("inspect", help="Inspect a frame in <50ms")
    p_ins.add_argument("--image", required=True, help="Image path or 'live'")
    p_ins.add_argument("--device", default=None, help="Device ID for live capture")
    p_ins.add_argument("--server", default="http://127.0.0.1:8080")
    p_ins.add_argument("--pkg", default=PACKAGE_NAME)
    p_ins.add_argument("--archetype", default=None)
    p_ins.add_argument("--db-path", default=None)
    p_ins.set_defaults(func=cmd_inspect)

    p_run = sub.add_parser("run", help="Run closed-loop fast episodes")
    p_run.add_argument("--device", required=True, help="Device ID")
    p_run.add_argument("--server", default="http://127.0.0.1:8080")
    p_run.add_argument("--pkg", default=PACKAGE_NAME)
    p_run.add_argument("--archetype", default=None)
    p_run.add_argument("--max-cycles", type=int, default=5)
    p_run.add_argument("--macro", action="store_true")
    p_run.add_argument("--jitter-px", type=float, default=6.0)
    p_run.add_argument("--delay-jitter", type=float, default=0.18)
    p_run.add_argument("--db-path", default=None)
    _add_vlm_shadow_args(p_run)
    p_run.set_defaults(func=cmd_run)

    p_teach = sub.add_parser("teach-popup", help="Register a System-1 popup reflex")
    p_teach.add_argument("--image", required=True)
    p_teach.add_argument("--action", required=True, choices=("tap", "back"))
    p_teach.add_argument("--x", type=int, default=None)
    p_teach.add_argument("--y", type=int, default=None)
    p_teach.add_argument("--label", required=True)
    p_teach.add_argument("--notes", default="")
    p_teach.add_argument("--pkg", default=PACKAGE_NAME)
    p_teach.add_argument("--archetype", default="farming")
    p_teach.add_argument(
        "--scope",
        default="pkg",
        choices=("pkg", "archetype", "global"),
        help="Tier to save reflex into (pkg | archetype | global)",
    )
    p_teach.add_argument("--db-path", default=None)
    p_teach.set_defaults(func=cmd_teach_popup)


    p_prof = sub.add_parser(
        "save-tap-profile",
        help="Persist a validated tap coordinate by device + package + function",
    )
    p_prof.add_argument("--device", required=True, help="Device ID")
    p_prof.add_argument("--pkg", required=True, help="Package name")
    p_prof.add_argument("--action", required=True, help="Functional action name")
    p_prof.add_argument("--x", type=float, required=True)
    p_prof.add_argument("--y", type=float, required=True)
    p_prof.add_argument(
        "--coord-space",
        default="frame",
        choices=("frame", "device"),
        help="Coordinate space of --x/--y; profiles are always stored in frame space",
    )
    p_prof.add_argument("--screen-w", type=int, default=1080)
    p_prof.add_argument("--screen-h", type=int, default=2259)
    p_prof.add_argument("--frame-w", type=int, default=720)
    p_prof.add_argument("--frame-h", type=int, default=1506)
    p_prof.add_argument("--method", default="manual_validated")
    p_prof.add_argument("--notes", default="")
    p_prof.set_defaults(func=cmd_save_tap_profile)

    p_preview = sub.add_parser(
        "preview-tap",
        help="Annotate candidate tap points on a frame before executing them",
    )
    p_preview.add_argument("--image", required=True, help="Image path or 'live'")
    p_preview.add_argument("--device", default=None, help="Device ID for live capture")
    p_preview.add_argument("--server", default="http://127.0.0.1:8080")
    p_preview.add_argument(
        "--point",
        action="append",
        required=True,
        help="Candidate point as x,y[,label]; repeatable",
    )
    p_preview.add_argument(
        "--coord-space",
        default="frame",
        choices=("frame", "device"),
        help="Interpret --point as 720x1506 frame coordinates or physical device coordinates",
    )
    p_preview.add_argument("--screen-w", type=int, default=1080)
    p_preview.add_argument("--screen-h", type=int, default=2259)
    p_preview.add_argument("--output", default="/tmp/fast_agent_tap_preview.jpg")
    p_preview.add_argument("--grid", action="store_true")
    p_preview.add_argument("--crop-w", type=int, default=180)
    p_preview.add_argument("--crop-h", type=int, default=120)
    p_preview.add_argument("--zoom", type=int, default=3)
    p_preview.set_defaults(func=cmd_preview_tap)

    p_play = sub.add_parser("playlist", help="Rotate across multiple farming games")
    p_play.add_argument("--device", required=True, help="Device ID")
    p_play.add_argument("--server", default="http://127.0.0.1:8080")
    p_play.add_argument(
        "--packages",
        default=None,
        help="Comma-separated package names (default: auto-discover from /status)",
    )
    p_play.add_argument("--genre", default=None, help="Filter by archetype, e.g. farming")
    p_play.add_argument("--max-cycles", type=int, default=5)
    p_play.add_argument("--load-timeout", type=float, default=12.0)
    p_play.add_argument("--cooldown", type=int, default=150)
    p_play.add_argument("--ignore-cooldown", action="store_true")
    p_play.add_argument(
        "--on-unknown", default="skip", choices=("skip", "stop")
    )
    p_play.add_argument("--allow-heuristic-reflex", action="store_true")
    p_play.add_argument("--jitter-px", type=float, default=6.0)
    p_play.add_argument("--delay-jitter", type=float, default=0.18)
    _add_vlm_shadow_args(p_play)
    p_play.set_defaults(func=cmd_playlist)


    p_vlm_probe = sub.add_parser("vlm-probe", help="Probe a local VLM mobile_use proposal without executing it")
    p_vlm_probe.add_argument("--image", required=True, help="Image path or 'live'")
    p_vlm_probe.add_argument("--device", default=None, help="Device ID for live capture")
    p_vlm_probe.add_argument("--server", default="http://127.0.0.1:8080")
    p_vlm_probe.add_argument(
        "--vlm-server",
        default=os.environ.get("FAST_AGENT_LMSTUDIO_URL", "http://192.168.66.67:1234/v1"),
    )
    p_vlm_probe.add_argument("--model", default=os.environ.get("FAST_AGENT_VLM_MODEL", "mai-ui-2b-v2"))
    p_vlm_probe.add_argument("--instruction", required=True)
    p_vlm_probe.add_argument("--coordinate-scale", type=int, default=999)
    p_vlm_probe.add_argument("--max-tokens", type=int, default=384)
    p_vlm_probe.add_argument("--vlm-timeout", type=float, default=45.0)
    p_vlm_probe.add_argument("--guard-mode", default="modal", choices=("modal", "courtyard"))
    p_vlm_probe.set_defaults(func=cmd_vlm_probe)

    p_vlm_act = sub.add_parser("vlm-act", help="Dry-run or execute one guarded local VLM mobile_use action")
    p_vlm_act.add_argument("--device", required=True, help="Device ID")
    p_vlm_act.add_argument("--server", default="http://127.0.0.1:8080")
    p_vlm_act.add_argument(
        "--vlm-server",
        default=os.environ.get("FAST_AGENT_LMSTUDIO_URL", "http://192.168.66.67:1234/v1"),
    )
    p_vlm_act.add_argument("--model", default=os.environ.get("FAST_AGENT_VLM_MODEL", "mai-ui-2b-v2"))
    p_vlm_act.add_argument("--instruction", required=True)
    p_vlm_act.add_argument("--pkg", default=PACKAGE_NAME)
    p_vlm_act.add_argument("--profile-action", default=None, help="Use a validated coordinate profile as the execution snap point")
    p_vlm_act.add_argument("--coordinate-scale", type=int, default=999)
    p_vlm_act.add_argument("--max-tokens", type=int, default=384)
    p_vlm_act.add_argument("--vlm-timeout", type=float, default=45.0)
    p_vlm_act.add_argument("--guard-mode", default="modal", choices=("modal", "courtyard"))
    p_vlm_act.add_argument(
        "--roi",
        default=None,
        help="Required for real click execution: x1,y1,x2,y2[,name] in frame coordinates",
    )
    p_vlm_act.add_argument("--verify-roi", default=None, help="Optional post-action verification ROI x1,y1,x2,y2[,name]; default uses full-frame diff")
    p_vlm_act.add_argument("--expect-scene", default=None, choices=("courtyard", "modal_popup", "subpage", "unknown"), help="Require the post-action frame to classify as this scene")
    p_vlm_act.add_argument("--snap-point", default=None, help="Validated frame-space execution point x,y used after the model point passes ROI/guard checks")
    p_vlm_act.add_argument("--snap-roi-center", action="store_true", help="Execute at the ROI center after the model point passes ROI/guard checks")
    p_vlm_act.add_argument("--execute", action="store_true", help="Actually dispatch the action after all checks pass")
    p_vlm_act.set_defaults(func=cmd_vlm_act)

    p_vlm_bench = sub.add_parser("vlm-benchmark", help="Run offline GUI grounding benchmark cases against a local VLM")
    p_vlm_bench.add_argument("--cases", required=True, help="JSON/JSONL cases with image, instruction, expect_box")
    p_vlm_bench.add_argument(
        "--vlm-server",
        default=os.environ.get("FAST_AGENT_LMSTUDIO_URL", "http://192.168.66.67:1234/v1"),
    )
    p_vlm_bench.add_argument("--model", default=os.environ.get("FAST_AGENT_VLM_MODEL", "mai-ui-2b-v2"))
    p_vlm_bench.add_argument("--max-tokens", type=int, default=384)
    p_vlm_bench.add_argument("--vlm-timeout", type=float, default=45.0)
    p_vlm_bench.add_argument("--output", default=None)
    p_vlm_bench.set_defaults(func=cmd_vlm_benchmark)

    p_combo = sub.add_parser(
        "combo", help="Replay a verified multi-step action combo (docs/game-skills/combos.json)",
    )
    p_combo.add_argument("--device", required=True, help="Device ID")
    p_combo.add_argument("--server", default="http://127.0.0.1:8080")
    p_combo.add_argument("--pkg", default=PACKAGE_NAME)
    p_combo.add_argument("--name", default=None, help="Combo name")
    p_combo.add_argument("--list", action="store_true", help="List combos for --pkg")
    p_combo.add_argument(
        "--prefix", action="append", default=None,
        help="One-off tap x,y executed before combo steps (e.g. variable bubble position); repeatable",
    )
    p_combo.add_argument("--dry", action="store_true", help="Print steps without executing")
    p_combo.add_argument("--jitter-px", type=float, default=4.0)
    p_combo.add_argument("--delay-jitter", type=float, default=0.15)
    p_combo.set_defaults(func=cmd_combo)

    p_stats = sub.add_parser("stats", help="Print learned speedups & Q-table")
    p_stats.add_argument("--pkg", default=PACKAGE_NAME)
    p_stats.add_argument("--archetype", default=None)
    p_stats.add_argument("--db-path", default=None)
    p_stats.set_defaults(func=cmd_stats)

    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
