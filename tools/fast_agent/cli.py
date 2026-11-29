"""CLI entrypoint for fast_agent perception, execution, popup teaching, playlist, and stats."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Optional

from PIL import Image

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from fast_agent.archetypes import FarmingArchetypeRunner
    from fast_agent.controller import DeviceController
    from fast_agent.experience_db import LayeredExperienceDB
    from fast_agent.game_registry import GameRegistry
    from fast_agent.playlist import run_playlist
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
    from .experience_db import LayeredExperienceDB
    from .game_registry import GameRegistry
    from .playlist import run_playlist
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
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("status") != "NEEDS_SLOW_BRAIN" else 2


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
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("status") != "STOPPED_ON_UNKNOWN" else 2


def cmd_stats(args: argparse.Namespace) -> int:
    db = _make_db(args)
    print(json.dumps(db.summary(), ensure_ascii=False, indent=2))
    return 0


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
    p_play.set_defaults(func=cmd_playlist)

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
