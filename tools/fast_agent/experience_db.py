"""RL-like experience store: Q-table, AIMD latency tuner, and 3-tier skin-invariant popup memory."""

from __future__ import annotations

import json
import os
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Optional

import numpy as np
from PIL import Image


DEFAULT_REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_TRAJECTORY_DIR = Path("/tmp/fast_agent_trajectories")
CARD_CROP_REF = (110, 320, 610, 1280)
REF_W = 720
REF_H = 1506


def default_experience_path(pkg: str, repo_root: Optional[Path] = None) -> Path:
    root = repo_root or DEFAULT_REPO_ROOT
    return root / "docs" / "game-skills" / f"{pkg}.experience.json"


def _dhash_256(img: Image.Image) -> str:
    gray_16 = img.convert("L").resize((16, 16), Image.Resampling.BILINEAR)
    arr = np.asarray(gray_16, dtype=np.float32)
    # 16x15=240 horizontal diffs + 15 vertical diffs + 1 diagonal = 256 bits (64 hex chars).
    h_bits = (arr[:, :-1] > arr[:, 1:]).reshape(-1)
    v_bits = (arr[:-1, 0] > arr[1:, 0]).reshape(-1)
    bits = np.concatenate([h_bits, v_bits, np.array([arr[0, 0] > arr[-1, -1]])])
    val = 0
    for bit in bits:
        val = (val << 1) | int(bool(bit))
    return f"{val:064x}"


def compute_card_dhash(frame: Image.Image) -> str:
    """Compute 16x16 256-bit dHash over the central modal-card region (110, 320, 610, 1280)."""
    w, h = frame.size
    x1 = max(0, int(round(CARD_CROP_REF[0] * w / float(REF_W))))
    y1 = max(0, int(round(CARD_CROP_REF[1] * h / float(REF_H))))
    x2 = min(w, int(round(CARD_CROP_REF[2] * w / float(REF_W))))
    y2 = min(h, int(round(CARD_CROP_REF[3] * h / float(REF_H))))
    if x2 <= x1 or y2 <= y1:
        return _dhash_256(frame)
    return _dhash_256(frame.crop((x1, y1, x2, y2)))


def compute_popup_signature(frame: Image.Image) -> tuple[str, list[float]]:
    """Compute a fast 16x16 dHash (256-bit / 64-hex-char) + center-crop RGB signature."""
    dhash_hex = _dhash_256(frame)
    w, h = frame.size
    crop = frame.convert("RGB").crop(
        (int(w * 0.2), int(h * 0.25), int(w * 0.8), int(h * 0.75))
    )
    rgb_arr = np.asarray(crop, dtype=np.float32)
    center_rgb = [round(float(v), 2) for v in rgb_arr.mean(axis=(0, 1))]
    return dhash_hex, center_rgb


def compute_popup_signatures(frame: Image.Image) -> tuple[str, str, list[float]]:
    """Compute (full_dhash_hex, card_dhash_hex, center_rgb)."""
    dhash_hex, center_rgb = compute_popup_signature(frame)
    card_dhash_hex = compute_card_dhash(frame)
    return dhash_hex, card_dhash_hex, center_rgb


def hamming_distance_hex(hex_a: str, hex_b: str) -> int:
    return (int(hex_a, 16) ^ int(hex_b, 16)).bit_count()


@dataclass
class QEntry:
    slot_type: str
    visual_state: str
    attempts: int = 0
    effective_count: int = 0
    noop_count: int = 0
    popup_count: int = 0
    trap_count: int = 0
    q_value: float = 0.0
    ema_diff: float = 0.0


@dataclass
class AIMDDelayState:
    category: str
    delay_ms: int = 650
    min_ms: int = 140
    max_ms: int = 2000
    successes: int = 0
    backoffs: int = 0


@dataclass
class PopupReflex:
    reflex_id: str
    dhash_hex: str
    center_rgb: list[float]
    action_type: str  # "tap" | "back"
    x: Optional[int] = None
    y: Optional[int] = None
    label: str = ""
    notes: str = ""
    hits: int = 0
    created_at: float = field(default_factory=time.time)
    card_dhash_hex: str = ""


class ExperienceDB:
    """Persistent experience store combining Q-table pruning, AIMD timing, and popup reflexes."""

    ALPHA = 0.3
    PRUNE_MIN_ATTEMPTS = 2
    PRUNE_Q_THRESHOLD = -0.25
    NOOP_DIFF_THRESHOLD = 0.015

    DEFAULT_CATEGORIES = ("plot_tap", "popup_close", "nav_switch")

    def __init__(
        self,
        pkg: str,
        path: Optional[Path | str] = None,
        trajectory_dir: Optional[Path | str] = None,
        repo_root: Optional[Path] = None,
    ) -> None:
        self.pkg = pkg
        self.path = (
            Path(path)
            if path is not None
            else default_experience_path(pkg, repo_root=repo_root)
        )
        self.trajectory_dir = (
            Path(trajectory_dir)
            if trajectory_dir is not None
            else DEFAULT_TRAJECTORY_DIR
        )
        self.q_table: dict[str, QEntry] = {}
        self.timings: dict[str, AIMDDelayState] = {
            cat: AIMDDelayState(category=cat) for cat in self.DEFAULT_CATEGORIES
        }
        self.popup_reflexes: list[PopupReflex] = []
        self.baseline_action_ms: float = 3000.0
        self.total_steps: int = 0
        self.total_step_ms: float = 0.0
        self.dirty: bool = False

        if self.path.exists():
            self.load()

    @staticmethod
    def _q_key(slot_type: str, visual_state: str) -> str:
        return f"{slot_type}::{visual_state}"

    def load(self) -> None:
        if not self.path.exists():
            return
        with self.path.open("r", encoding="utf-8") as fh:
            raw = json.load(fh)
        self.q_table = {
            k: QEntry(**v) for k, v in (raw.get("q_table") or {}).items()
        }
        loaded_timings = {
            k: AIMDDelayState(**v) for k, v in (raw.get("timings") or {}).items()
        }
        for cat in self.DEFAULT_CATEGORIES:
            loaded_timings.setdefault(cat, AIMDDelayState(category=cat))
        self.timings = loaded_timings
        self.popup_reflexes = [
            PopupReflex(**item) for item in (raw.get("popup_reflexes") or [])
        ]
        meta = raw.get("stats") or {}
        self.baseline_action_ms = float(meta.get("baseline_action_ms", 3000.0))
        self.total_steps = int(meta.get("total_steps", 0))
        self.total_step_ms = float(meta.get("total_step_ms", 0.0))
        self.dirty = False

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "pkg": self.pkg,
            "updated_at": time.time(),
            "q_table": {k: asdict(v) for k, v in self.q_table.items()},
            "timings": {k: asdict(v) for k, v in self.timings.items()},
            "popup_reflexes": [asdict(r) for r in self.popup_reflexes],
            "stats": {
                "baseline_action_ms": self.baseline_action_ms,
                "total_steps": self.total_steps,
                "total_step_ms": round(self.total_step_ms, 2),
                "avg_action_ms": round(self.avg_action_ms(), 2),
            },
        }
        tmp_path = self.path.with_suffix(f".tmp.{os.getpid()}")
        with tmp_path.open("w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        os.replace(tmp_path, self.path)
        self.dirty = False

    def get_q(self, slot_type: str, visual_state: str) -> Optional[QEntry]:
        return self.q_table.get(self._q_key(slot_type, visual_state))

    def get_q_value(self, slot_type: str, visual_state: str, default: float = 0.0) -> float:
        entry = self.get_q(slot_type, visual_state)
        return entry.q_value if entry is not None else default

    def should_prune(self, slot_type: str, visual_state: str) -> bool:
        entry = self.get_q(slot_type, visual_state)
        if entry is None:
            return False
        return (
            entry.attempts >= self.PRUNE_MIN_ATTEMPTS
            and entry.q_value < self.PRUNE_Q_THRESHOLD
        )

    def is_pruned(self, slot_type: str, visual_state: str) -> bool:
        return self.should_prune(slot_type, visual_state)

    def update_q(
        self,
        slot_type: str,
        visual_state: str,
        effective: bool,
        roi_diff: float,
        popup: bool = False,
        trap: bool = False,
    ) -> tuple[QEntry, float]:
        key = self._q_key(slot_type, visual_state)
        entry = self.q_table.get(key)
        if entry is None:
            entry = QEntry(slot_type=slot_type, visual_state=visual_state)
            self.q_table[key] = entry

        if popup or trap:
            reward = -1.5
        elif effective and roi_diff >= self.NOOP_DIFF_THRESHOLD:
            reward = 1.0
        else:
            reward = -0.4

        entry.attempts += 1
        if popup:
            entry.popup_count += 1
        if trap:
            entry.trap_count += 1
        if reward > 0:
            entry.effective_count += 1
        elif not popup and not trap:
            entry.noop_count += 1

        if entry.attempts == 1:
            entry.q_value = reward
            entry.ema_diff = float(roi_diff)
        else:
            entry.q_value = (1.0 - self.ALPHA) * entry.q_value + self.ALPHA * reward
            entry.ema_diff = (1.0 - self.ALPHA) * entry.ema_diff + self.ALPHA * float(
                roi_diff
            )
        entry.q_value = round(entry.q_value, 4)
        entry.ema_diff = round(entry.ema_diff, 5)
        self.dirty = True
        return entry, reward

    def get_delay_ms(self, category: str) -> int:
        state = self.timings.get(category)
        if state is None:
            state = AIMDDelayState(category=category)
            self.timings[category] = state
        return state.delay_ms

    def record_timing(self, category: str, clean_effective: bool) -> int:
        state = self.timings.get(category)
        if state is None:
            state = AIMDDelayState(category=category)
            self.timings[category] = state
        if clean_effective:
            state.successes += 1
            state.delay_ms = max(state.min_ms, int(state.delay_ms * 0.88))
        else:
            state.backoffs += 1
            state.delay_ms = min(state.max_ms, int(state.delay_ms * 1.35))
        self.dirty = True
        return state.delay_ms

    def record_action_latency(self, step_ms: float) -> None:
        self.total_steps += 1
        self.total_step_ms += float(step_ms)
        self.dirty = True

    def avg_action_ms(self) -> float:
        if self.total_steps <= 0:
            return float(self.get_delay_ms("plot_tap")) + 180.0
        return self.total_step_ms / float(self.total_steps)

    def register_popup_reflex(
        self,
        frame: Image.Image,
        action_type: str,
        x: Optional[int] = None,
        y: Optional[int] = None,
        label: str = "",
        notes: str = "",
    ) -> PopupReflex:
        if action_type not in ("tap", "back"):
            raise ValueError(f"Unsupported popup action_type: {action_type}")
        if action_type == "tap" and (x is None or y is None):
            raise ValueError("action_type='tap' requires x and y coordinates")

        dhash_hex, card_dhash_hex, center_rgb = compute_popup_signatures(frame)
        # Update existing near-identical reflex if same dhash or card_dhash.
        for existing in self.popup_reflexes:
            full_close = hamming_distance_hex(existing.dhash_hex, dhash_hex) <= 4
            card_close = (
                bool(existing.card_dhash_hex)
                and hamming_distance_hex(existing.card_dhash_hex, card_dhash_hex) <= 4
            )
            if full_close or (card_close and existing.label == label and bool(label)):
                existing.action_type = action_type
                existing.x = x
                existing.y = y
                existing.label = label or existing.label
                existing.notes = notes or existing.notes
                existing.center_rgb = center_rgb
                existing.card_dhash_hex = card_dhash_hex
                self.dirty = True
                return existing

        reflex = PopupReflex(
            reflex_id=uuid.uuid4().hex[:10],
            dhash_hex=dhash_hex,
            card_dhash_hex=card_dhash_hex,
            center_rgb=center_rgb,
            action_type=action_type,
            x=x,
            y=y,
            label=label,
            notes=notes,
        )
        self.popup_reflexes.append(reflex)
        self.dirty = True
        return reflex

    def match_popup_reflex(
        self,
        frame: Image.Image,
        max_hamming: int = 24,
        max_card_hamming: int = 22,
        max_rgb_l1: float = 95.0,
        max_card_rgb_l1: float = 55.0,
    ) -> Optional[PopupReflex]:
        if not self.popup_reflexes:
            return None
        dhash_hex, card_dhash_hex, center_rgb = compute_popup_signatures(frame)
        best: Optional[PopupReflex] = None
        best_score: tuple[int, int] = (10**6, 10**6)
        for reflex in self.popup_reflexes:
            full_dist = hamming_distance_hex(reflex.dhash_hex, dhash_hex)
            rgb_l1 = 0.0
            if reflex.center_rgb and len(reflex.center_rgb) == 3:
                rgb_l1 = (
                    sum(abs(a - b) for a, b in zip(reflex.center_rgb, center_rgb)) / 3.0
                )

            full_match = (full_dist <= max_hamming) and (rgb_l1 <= max_rgb_l1)
            card_match = False
            card_dist = 10**6
            if reflex.card_dhash_hex:
                card_dist = hamming_distance_hex(reflex.card_dhash_hex, card_dhash_hex)
                card_match = (card_dist <= max_card_hamming) and (
                    rgb_l1 < max_card_rgb_l1
                )

            if full_match or card_match:
                primary = full_dist if full_match else card_dist
                tie_breaker = 0 if full_match else 1
                score = (primary, tie_breaker)
                if score < best_score:
                    best = reflex
                    best_score = score

        if best is not None:
            best.hits += 1
            if not best.card_dhash_hex:
                best.card_dhash_hex = card_dhash_hex
            self.dirty = True
        return best

    def append_trajectory(self, record: dict[str, Any]) -> Path:
        self.trajectory_dir.mkdir(parents=True, exist_ok=True)
        out_path = self.trajectory_dir / f"{self.pkg}.jsonl"
        payload = {"ts": time.time(), "pkg": self.pkg, **record}
        with out_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, ensure_ascii=False) + "\n")
        return out_path

    def summary(self) -> dict[str, Any]:
        avg_ms = self.avg_action_ms()
        speedup = round(self.baseline_action_ms / max(1.0, avg_ms), 2)
        pruned = [
            f"{e.slot_type}::{e.visual_state}"
            for e in self.q_table.values()
            if self.should_prune(e.slot_type, e.visual_state)
        ]
        return {
            "pkg": self.pkg,
            "db_path": str(self.path),
            "total_steps": self.total_steps,
            "avg_action_ms": round(avg_ms, 2),
            "baseline_action_ms": self.baseline_action_ms,
            "speedup_vs_baseline": speedup,
            "q_table": {k: asdict(v) for k, v in sorted(self.q_table.items())},
            "pruned_actions": pruned,
            "timings": {k: asdict(v) for k, v in sorted(self.timings.items())},
            "popup_reflex_count": len(self.popup_reflexes),
            "popup_reflexes": [asdict(r) for r in self.popup_reflexes],
        }


class LayeredExperienceDB:
    """Three-tier hierarchical experience DB: [pkg, archetype_<genre>, shared_global]."""

    NOOP_DIFF_THRESHOLD = ExperienceDB.NOOP_DIFF_THRESHOLD

    def __init__(
        self,
        pkg: str,
        archetype: str = "farming",
        repo_root: Optional[Path] = None,
        pkg_path: Optional[Path | str] = None,
        trajectory_dir: Optional[Path | str] = None,
    ) -> None:
        self.pkg = pkg
        self.archetype = archetype
        self.repo_root = Path(repo_root) if repo_root is not None else DEFAULT_REPO_ROOT
        self.pkg_db = ExperienceDB(
            pkg,
            path=pkg_path,
            trajectory_dir=trajectory_dir,
            repo_root=self.repo_root,
        )
        self.archetype_db: Optional[ExperienceDB] = (
            ExperienceDB(
                f"archetype_{archetype}",
                trajectory_dir=trajectory_dir,
                repo_root=self.repo_root,
            )
            if archetype
            else None
        )
        self.global_db = ExperienceDB(
            "shared_global",
            trajectory_dir=trajectory_dir,
            repo_root=self.repo_root,
        )

    @property
    def path(self) -> Path:
        return self.pkg_db.path

    @property
    def q_table(self) -> dict[str, QEntry]:
        merged: dict[str, QEntry] = {}
        if self.archetype_db is not None:
            merged.update(self.archetype_db.q_table)
        merged.update(self.global_db.q_table)
        merged.update(self.pkg_db.q_table)
        return merged

    @property
    def timings(self) -> dict[str, AIMDDelayState]:
        return self.pkg_db.timings

    @property
    def popup_reflexes(self) -> list[PopupReflex]:
        out: list[PopupReflex] = []
        for db in self._tiers():
            out.extend(db.popup_reflexes)
        return out

    def _tiers(self) -> list[ExperienceDB]:
        tiers = [self.pkg_db]
        if self.archetype_db is not None:
            tiers.append(self.archetype_db)
        tiers.append(self.global_db)
        return tiers

    def load(self) -> None:
        for db in self._tiers():
            if db.path.exists():
                db.load()

    def save(self, include_shared: bool = False) -> None:
        self.pkg_db.save()
        if include_shared:
            if self.archetype_db is not None and self.archetype_db.dirty:
                self.archetype_db.save()
            if self.global_db.dirty:
                self.global_db.save()

    def get_q(self, slot_type: str, visual_state: str) -> Optional[QEntry]:
        local = self.pkg_db.get_q(slot_type, visual_state)
        if local is not None and local.attempts > 0:
            return local
        if self.archetype_db is not None:
            arch = self.archetype_db.get_q(slot_type, visual_state)
            if arch is not None and arch.attempts > 0:
                return arch
        glob = self.global_db.get_q(slot_type, visual_state)
        if glob is not None and glob.attempts > 0:
            return glob
        return local

    def get_q_value(self, slot_type: str, visual_state: str, default: float = 0.0) -> float:
        entry = self.get_q(slot_type, visual_state)
        return entry.q_value if entry is not None else default

    def should_prune(self, slot_type: str, visual_state: str) -> bool:
        entry = self.get_q(slot_type, visual_state)
        if entry is None:
            return False
        return (
            entry.attempts >= ExperienceDB.PRUNE_MIN_ATTEMPTS
            and entry.q_value < ExperienceDB.PRUNE_Q_THRESHOLD
        )

    def is_pruned(self, slot_type: str, visual_state: str) -> bool:
        return self.should_prune(slot_type, visual_state)

    def update_q(
        self,
        slot_type: str,
        visual_state: str,
        effective: bool,
        roi_diff: float,
        popup: bool = False,
        trap: bool = False,
    ) -> tuple[QEntry, float]:
        return self.pkg_db.update_q(
            slot_type,
            visual_state,
            effective=effective,
            roi_diff=roi_diff,
            popup=popup,
            trap=trap,
        )

    def get_delay_ms(self, category: str) -> int:
        if self.pkg_db.total_steps == 0 and self.archetype_db is not None:
            arch_state = self.archetype_db.timings.get(category)
            if arch_state is not None and arch_state.successes > 0:
                return arch_state.delay_ms
        return self.pkg_db.get_delay_ms(category)

    def record_timing(self, category: str, clean_effective: bool) -> int:
        return self.pkg_db.record_timing(category, clean_effective)

    def record_action_latency(self, step_ms: float) -> None:
        self.pkg_db.record_action_latency(step_ms)

    def avg_action_ms(self) -> float:
        return self.pkg_db.avg_action_ms()

    def register_popup_reflex(
        self,
        frame: Image.Image,
        action_type: str,
        x: Optional[int] = None,
        y: Optional[int] = None,
        label: str = "",
        notes: str = "",
        scope: str = "pkg",
    ) -> tuple[PopupReflex, ExperienceDB]:
        if scope == "pkg":
            target = self.pkg_db
        elif scope == "archetype":
            if self.archetype_db is None:
                raise ValueError("Cannot register archetype reflex when archetype is empty")
            target = self.archetype_db
        elif scope == "global":
            target = self.global_db
        else:
            raise ValueError(f"Unsupported scope: {scope!r} (expected pkg|archetype|global)")
        reflex = target.register_popup_reflex(
            frame,
            action_type=action_type,
            x=x,
            y=y,
            label=label,
            notes=notes,
        )
        return reflex, target

    def match_popup_reflex(
        self,
        frame: Image.Image,
        max_hamming: int = 24,
        max_card_hamming: int = 22,
        max_rgb_l1: float = 95.0,
        max_card_rgb_l1: float = 55.0,
    ) -> Optional[PopupReflex]:
        for tier in self._tiers():
            matched = tier.match_popup_reflex(
                frame,
                max_hamming=max_hamming,
                max_card_hamming=max_card_hamming,
                max_rgb_l1=max_rgb_l1,
                max_card_rgb_l1=max_card_rgb_l1,
            )
            if matched is not None:
                return matched
        return None

    def append_trajectory(self, record: dict[str, Any]) -> Path:
        return self.pkg_db.append_trajectory(record)

    def summary(self) -> dict[str, Any]:
        out = self.pkg_db.summary()
        inherited_q = [
            key
            for key in self.q_table
            if key not in self.pkg_db.q_table
        ]
        out["archetype"] = self.archetype
        out["layers"] = {
            "pkg_db": str(self.pkg_db.path),
            "pkg_reflex_count": len(self.pkg_db.popup_reflexes),
            "archetype_db": str(self.archetype_db.path) if self.archetype_db else None,
            "archetype_reflex_count": (
                len(self.archetype_db.popup_reflexes) if self.archetype_db else 0
            ),
            "global_db": str(self.global_db.path),
            "global_reflex_count": len(self.global_db.popup_reflexes),
            "inherited_q_keys": sorted(inherited_q),
        }
        out["pruned_actions"] = [
            f"{e.slot_type}::{e.visual_state}"
            for e in self.q_table.values()
            if self.should_prune(e.slot_type, e.visual_state)
        ]
        return out
