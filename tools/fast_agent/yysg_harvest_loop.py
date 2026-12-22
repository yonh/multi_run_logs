"""Foreground watchdog loop for 《悠悠时光》 planting / fishery / ranch harvesting."""

from __future__ import annotations

import argparse
import json
import sys
import time
import traceback
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from fast_agent.controller import DeviceController
    from fast_agent.experience_db import LayeredExperienceDB
    from fast_agent.yysg_skill import PACKAGE_NAME, analyze_frame, make_yysg_guard, run_fast_episode
else:
    from .controller import DeviceController
    from .experience_db import LayeredExperienceDB
    from .yysg_skill import PACKAGE_NAME, analyze_frame, make_yysg_guard, run_fast_episode


def _log(obj: dict) -> None:
    print(json.dumps(obj, ensure_ascii=False), flush=True)


def _home_relaunch(ctrl: DeviceController, pkg: str) -> dict:
    ctrl.execute_key("home")
    time.sleep(1.0)
    cmd_id, status, ack_ms = ctrl.launch_app(pkg)
    time.sleep(0.8)
    return {"cmd_id": cmd_id, "status": status, "ack_ms": round(ack_ms, 2)}


def run_one_cycle(device_id: str, server: str, pkg: str, max_cycles: int) -> dict:
    db = LayeredExperienceDB(pkg, archetype="farming")
    with DeviceController(
        device_id,
        base_url=server,
        guard=make_yysg_guard(),
        jitter_px=6.0,
        delay_jitter_ratio=0.18,
    ) as ctrl:
        cmd_id, launch_status, launch_ack_ms = ctrl.launch_app(pkg)
        launch_fallback = None
        if launch_status != "done":
            launch_fallback = _home_relaunch(ctrl, pkg)
            launch_status = str(launch_fallback["status"])
        launch = {
            "cmd_id": cmd_id,
            "status": launch_status,
            "ack_ms": round(launch_ack_ms, 2),
            "fallback": launch_fallback,
        }
        if launch_status != "done":
            return {"status": "LAUNCH_FAILED", "launch": launch}

        result = run_fast_episode(ctrl, db, max_cycles=max_cycles)

        # Harvest/planting success overlays can look like a dark subpage for a
        # second. Give those transitions time to settle before treating a real
        # Honor split-screen as unrecoverable and restarting the activity.
        if result.get("status") == "NEEDS_SLOW_BRAIN" and result.get("scene") in ("subpage", "unknown"):
            time.sleep(1.2)
            settled_scene = analyze_frame(ctrl.fetch_frame().image).scene
            recovery: dict = {"settled_scene_before_relaunch": settled_scene}
            if settled_scene == "courtyard":
                retry = run_fast_episode(ctrl, db, max_cycles=max_cycles)
                recovery["mode"] = "transient_settled"
            else:
                recovery_launch = _home_relaunch(ctrl, pkg)
                recovery["mode"] = "home_relaunch"
                recovery["launch"] = recovery_launch
                retry = {"status": "NEEDS_SLOW_BRAIN", "steps": []}
                if recovery_launch["status"] == "done":
                    retry = run_fast_episode(ctrl, db, max_cycles=max_cycles)
            recovery["retry_status"] = retry.get("status")
            recovery["retry_steps"] = len(retry.get("steps", []))
            if retry.get("status") != "NEEDS_SLOW_BRAIN":
                retry["launch"] = launch
                retry["recovered_from"] = {
                    "scene": result.get("scene"),
                    "frame_path": result.get("frame_path"),
                    "mode": recovery.get("mode"),
                }
                return retry
            result["recovery"] = recovery

        result["launch"] = launch
        return result


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--device", required=True)
    ap.add_argument("--server", default="http://127.0.0.1:8080")
    ap.add_argument("--pkg", default=PACKAGE_NAME)
    ap.add_argument("--interval", type=float, default=120.0)
    ap.add_argument("--max-cycles", type=int, default=8)
    ap.add_argument("--once", action="store_true")
    args = ap.parse_args()

    cycle = 0
    while True:
        cycle += 1
        started = time.time()
        _log({"event": "cycle_start", "cycle": cycle, "ts": time.strftime("%Y-%m-%d %H:%M:%S")})
        try:
            result = run_one_cycle(args.device, args.server, args.pkg, args.max_cycles)
            result.update({"event": "cycle_result", "cycle": cycle})
            _log(result)
        except Exception as exc:
            _log({
                "event": "cycle_error",
                "cycle": cycle,
                "error": repr(exc),
                "traceback": traceback.format_exc(limit=3),
            })
        if args.once:
            return 0
        elapsed = time.time() - started
        sleep_s = max(5.0, args.interval - elapsed)
        _log({"event": "cycle_sleep", "cycle": cycle, "sleep_s": round(sleep_s, 2)})
        time.sleep(sleep_s)


if __name__ == "__main__":
    raise SystemExit(main())
