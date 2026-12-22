"""Device/package/function scoped tap coordinate profiles.

Coordinates are stored in reference-frame space (normally 720x1506), because all
fast-agent perception runs in that space. Device conversion happens at execution
time through DeviceController.frame_to_device().
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Optional

DEFAULT_REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_PROFILE_PATH = (
    DEFAULT_REPO_ROOT / "docs" / "game-skills" / "coordinate_profiles.json"
)


def load_coordinate_profiles(path: Optional[Path | str] = None) -> dict[str, Any]:
    profile_path = Path(path) if path is not None else DEFAULT_PROFILE_PATH
    if not profile_path.exists():
        return {"version": 1, "devices": {}}
    try:
        with profile_path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception:
        return {"version": 1, "devices": {}}
    if not isinstance(data, dict):
        return {"version": 1, "devices": {}}
    data.setdefault("version", 1)
    data.setdefault("devices", {})
    return data


def lookup_coordinate_profile(
    device_id: str,
    pkg: str,
    action: str,
    path: Optional[Path | str] = None,
) -> Optional[dict[str, Any]]:
    """Return the validated frame-space coordinate entry for device+package+action."""
    if not device_id or not pkg or not action:
        return None
    data = load_coordinate_profiles(path)
    entry = (
        data.get("devices", {})
        .get(device_id, {})
        .get("packages", {})
        .get(pkg, {})
        .get("actions", {})
        .get(action)
    )
    if not isinstance(entry, dict):
        return None
    if entry.get("coord_space", "frame") != "frame":
        return None
    if not isinstance(entry.get("x"), (int, float)) or not isinstance(entry.get("y"), (int, float)):
        return None
    return entry


def upsert_coordinate_profile(
    device_id: str,
    pkg: str,
    action: str,
    x: int,
    y: int,
    notes: str = "",
    method: str = "manual_validated",
    screen_w: int = 1080,
    screen_h: int = 2259,
    frame_w: int = 720,
    frame_h: int = 1506,
    path: Optional[Path | str] = None,
) -> dict[str, Any]:
    """Insert or update a validated frame-space coordinate profile."""
    profile_path = Path(path) if path is not None else DEFAULT_PROFILE_PATH
    data = load_coordinate_profiles(profile_path)
    devices = data.setdefault("devices", {})
    dev = devices.setdefault(device_id, {})
    dev["screen"] = {
        "device_w": screen_w,
        "device_h": screen_h,
        "frame_w": frame_w,
        "frame_h": frame_h,
    }
    pkg_entry = dev.setdefault("packages", {}).setdefault(pkg, {})
    actions = pkg_entry.setdefault("actions", {})
    old = actions.get(action) if isinstance(actions.get(action), dict) else {}
    validation_count = int(old.get("validation_count", 0) or 0) + 1
    entry = {
        "x": int(round(x)),
        "y": int(round(y)),
        "coord_space": "frame",
        "validated_at": time.time(),
        "validation_count": validation_count,
        "method": method,
        "notes": notes,
    }
    actions[action] = entry
    profile_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = profile_path.with_suffix(f".tmp.{time.time_ns()}")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    tmp.replace(profile_path)
    return entry
