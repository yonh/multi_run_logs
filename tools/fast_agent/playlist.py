"""Multi-game rotation scheduler with cooldown tracking and resilient unknown-modal skipping."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Optional, Sequence

from .archetypes import FarmingArchetypeRunner, classify_scene_adaptive
from .controller import DeviceController, FrameSnapshot, compute_roi_diff
from .experience_db import DEFAULT_REPO_ROOT, ExperienceDB, LayeredExperienceDB
from .game_registry import GameRegistry
from .yysg_skill import DEFAULT_UNKNOWN_DIR, make_yysg_guard


class PlaylistStateStore:
    """Persists per-package cooldowns and last run metadata in docs/game-skills/playlist_state.json."""

    def __init__(
        self,
        path: Optional[Path | str] = None,
        repo_root: Optional[Path] = None,
    ) -> None:
        root = Path(repo_root) if repo_root is not None else DEFAULT_REPO_ROOT
        self.path = (
            Path(path)
            if path is not None
            else root / "docs" / "game-skills" / "playlist_state.json"
        )
        self.games: dict[str, dict[str, Any]] = {}
        if self.path.exists():
            self.load()

    def load(self) -> None:
        if not self.path.exists():
            return
        with self.path.open("r", encoding="utf-8") as fh:
            raw = json.load(fh)
        self.games = dict(raw.get("games") or {})

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"updated_at": time.time(), "games": self.games}
        tmp_path = self.path.with_suffix(f".tmp.{os.getpid()}")
        with tmp_path.open("w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        os.replace(tmp_path, self.path)

    def is_on_cooldown(self, pkg: str, now: Optional[float] = None) -> bool:
        t = now if now is not None else time.time()
        entry = self.games.get(pkg)
        if not entry:
            return False
        return float(entry.get("cooldown_until", 0.0)) > t

    def record_result(
        self,
        pkg: str,
        status: str,
        steps_executed: int = 0,
        reflex_hits: int = 0,
        cooldown_s: float = 0.0,
        unknown_frame: str = "",
        reason: str = "",
    ) -> dict[str, Any]:
        now = time.time()
        entry = {
            "last_run_at": round(now, 3),
            "cooldown_until": round(now + max(0.0, cooldown_s), 3),
            "last_status": status,
            "steps_executed": int(steps_executed),
            "reflex_hits": int(reflex_hits),
        }
        if unknown_frame:
            entry["unknown_frame"] = unknown_frame
        if reason:
            entry["reason"] = reason
        self.games[pkg] = entry
        return entry


def _extract_packages_from_status(status_payload: dict[str, Any]) -> list[str]:
    raw_list = None
    for key in ("tracked_apps", "trackedApps", "enabled_apps", "apps", "packages"):
        if key in status_payload and isinstance(status_payload[key], list):
            raw_list = status_payload[key]
            break
    if not raw_list:
        return []

    packages: list[str] = []
    for item in raw_list:
        if isinstance(item, str):
            packages.append(item)
        elif isinstance(item, dict):
            if item.get("enabled") is False:
                continue
            pkg = (
                item.get("package_name")
                or item.get("packageName")
                or item.get("pkg")
                or item.get("id")
            )
            if pkg:
                packages.append(str(pkg))
    return packages


def wait_for_app_ready(
    controller: DeviceController,
    load_timeout_s: float = 12.0,
    poll_s: float = 1.0,
    db: Optional[ExperienceDB | LayeredExperienceDB] = None,
) -> tuple[FrameSnapshot, str]:
    """Poll /frame until courtyard or a dismissible/settled popup appears."""
    deadline = time.monotonic() + max(0.2, load_timeout_s)
    prev_snap: Optional[FrameSnapshot] = None
    latest = controller.fetch_frame()
    scene, _, _ = classify_scene_adaptive(latest.image)

    while True:
        if scene == "courtyard":
            return latest, scene
        if scene == "modal_popup":
            return latest, scene
        if db is not None and scene != "unknown":
            # Check reflex without inflating hit counts? match_popup_reflex is idempotent for action lookup.
            if db.match_popup_reflex(latest.image) is not None:
                return latest, scene
        if (
            prev_snap is not None
            and scene != "unknown"
            and compute_roi_diff(prev_snap.image, latest.image) < 0.02
        ):
            return latest, scene
        if time.monotonic() >= deadline:
            return latest, scene
        prev_snap = latest
        time.sleep(min(poll_s, max(0.05, deadline - time.monotonic())))
        latest = controller.fetch_frame()
        scene, _, _ = classify_scene_adaptive(latest.image)


def run_playlist(
    device_id: str,
    base_url: str = "http://127.0.0.1:8080",
    packages: Optional[Sequence[str]] = None,
    genre: Optional[str] = None,
    max_cycles_per_game: int = 5,
    load_timeout_s: float = 12.0,
    launch_timeout_ms: int = 26000,
    home_retry_delay_s: float = 0.8,
    default_cooldown_s: int = 150,
    on_unknown: str = "skip",
    ignore_cooldown: bool = False,
    registry: Optional[GameRegistry] = None,
    state_path: Optional[Path | str] = None,
    repo_root: Optional[Path] = None,
    unknown_dir: Path = DEFAULT_UNKNOWN_DIR,
    controller: Optional[DeviceController] = None,
    poll_interval_s: float = 1.0,
    allow_heuristic_reflex: bool = False,
    trajectory_dir: Optional[Path | str] = None,
    jitter_px: float = 0.0,
    delay_jitter_ratio: float = 0.0,
) -> dict[str, Any]:
    """Rotate across tracked farming games, applying layered experience and cooldowns."""
    if on_unknown not in ("skip", "stop"):
        raise ValueError(f"Unsupported on_unknown={on_unknown!r}; expected 'skip' or 'stop'")

    t0 = time.monotonic()
    root = Path(repo_root) if repo_root is not None else DEFAULT_REPO_ROOT
    reg = registry or GameRegistry(repo_root=root)
    state_store = PlaylistStateStore(path=state_path, repo_root=root)

    owns_controller = controller is None
    ctrl = controller or DeviceController(
        device_id,
        base_url=base_url,
        guard=make_yysg_guard(),
        jitter_px=jitter_px,
        delay_jitter_ratio=delay_jitter_ratio,
    )

    try:
        if packages:
            target_pkgs = [p for p in packages if p]
        else:
            status_payload = ctrl.fetch_status()
            target_pkgs = _extract_packages_from_status(status_payload)

        if genre:
            target_pkgs = [
                p for p in target_pkgs if reg.resolve(p).archetype == genre
            ]

        results: list[dict[str, Any]] = []
        stopped_early = False

        for pkg in target_pkgs:
            entry = reg.resolve(pkg)
            if entry.archetype != "farming":
                results.append(
                    {
                        "pkg": pkg,
                        "label": entry.label,
                        "archetype": entry.archetype,
                        "layout": entry.layout,
                        "status": "SKIPPED_UNSUPPORTED_ARCHETYPE",
                        "reason": "playlist currently only supports farming archetype runners",
                    }
                )
                continue
            if not ignore_cooldown and state_store.is_on_cooldown(pkg):
                cd_entry = state_store.games.get(pkg, {})
                results.append(
                    {
                        "pkg": pkg,
                        "label": entry.label,
                        "status": "SKIPPED_COOLDOWN",
                        "cooldown_until": cd_entry.get("cooldown_until"),
                    }
                )
                continue

            launch_res = ctrl.execute_launch(pkg, timeout_ms=launch_timeout_ms)
            if launch_res["status"] != "done":
                # Fallback: press Home via AccessibilityService and retry launch once.
                ctrl.execute_key("home", check_settle=False)
                if home_retry_delay_s > 0:
                    time.sleep(home_retry_delay_s)
                launch_res = ctrl.execute_launch(pkg, timeout_ms=launch_timeout_ms)

            launch_status = str(launch_res["status"])
            launch_ack_ms = float(launch_res["ack_ms"])
            launch_detail = str(launch_res.get("detail") or "")
            if launch_status != "done":
                hint = (
                    "Enable 悬浮窗权限 / SYSTEM_ALERT_WINDOW in multi_run_logs settings"
                )
                reason = (
                    f"Launch failed ({launch_status}"
                    f"{': ' + launch_detail if launch_detail else ''}); {hint}"
                )
                state_store.record_result(
                    pkg,
                    status="launch_failed",
                    steps_executed=0,
                    reflex_hits=0,
                    cooldown_s=0.0,
                    reason=reason,
                )
                results.append(
                    {
                        "pkg": pkg,
                        "label": entry.label,
                        "archetype": entry.archetype,
                        "layout": entry.layout,
                        "status": "LAUNCH_FAILED",
                        "launch_status": launch_status,
                        "launch_detail": launch_detail,
                        "launch_ack_ms": round(launch_ack_ms, 2),
                        "hint": hint,
                        "reason": reason,
                        "steps_executed": 0,
                        "reflex_hits": 0,
                    }
                )
                continue

            db = LayeredExperienceDB(
                pkg,
                archetype=entry.archetype,
                repo_root=root,
                trajectory_dir=trajectory_dir,
            )
            _, ready_scene = wait_for_app_ready(
                ctrl,
                load_timeout_s=load_timeout_s,
                poll_s=poll_interval_s,
                db=db,
            )

            runner = FarmingArchetypeRunner(
                pkg=pkg,
                db=db,
                layout=entry.layout,
                allow_heuristic_reflex=allow_heuristic_reflex,
                unknown_dir=unknown_dir,
            )
            ep_res = runner.run(ctrl, max_cycles=max_cycles_per_game)
            status = str(ep_res.get("status", "UNKNOWN"))
            steps_exec = int(ep_res.get("steps_executed", len(ep_res.get("steps") or [])))
            reflex_hits = int(ep_res.get("reflex_hits", 0))

            if status in ("IDLE_NO_ACTIONS", "COMPLETED"):
                state_store.record_result(
                    pkg,
                    status=status.lower(),
                    steps_executed=steps_exec,
                    reflex_hits=reflex_hits,
                    cooldown_s=float(default_cooldown_s),
                )
            elif status == "NEEDS_SLOW_BRAIN":
                state_store.record_result(
                    pkg,
                    status="needs_slow_brain",
                    steps_executed=steps_exec,
                    reflex_hits=reflex_hits,
                    cooldown_s=0.0,
                    unknown_frame=str(ep_res.get("frame_path", "")),
                    reason=str(ep_res.get("reason", "")),
                )
            else:
                state_store.record_result(
                    pkg,
                    status=status.lower(),
                    steps_executed=steps_exec,
                    reflex_hits=reflex_hits,
                    cooldown_s=0.0,
                )

            results.append(
                {
                    "pkg": pkg,
                    "label": entry.label,
                    "archetype": entry.archetype,
                    "layout": entry.layout,
                    "launch_status": launch_status,
                    "launch_ack_ms": round(launch_ack_ms, 2),
                    "ready_scene": ready_scene,
                    **ep_res,
                }
            )

            if status == "NEEDS_SLOW_BRAIN" and on_unknown == "stop":
                stopped_early = True
                break

        state_store.save()
        return {
            "status": "STOPPED_ON_UNKNOWN" if stopped_early else "PLAYLIST_DONE",
            "device_id": device_id,
            "packages_targeted": target_pkgs,
            "games_processed": len(results),
            "state_path": str(state_store.path),
            "results": results,
            "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2),
        }
    finally:
        if owns_controller:
            ctrl.close()
