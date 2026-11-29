"""Game package registry mapping package names to labels, archetypes, and layouts."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .experience_db import DEFAULT_REPO_ROOT


DEFAULT_REGISTRY_DATA: dict[str, object] = {
    "packages": {
        "com.knqly.yysg": {
            "label": "悠悠时光",
            "archetype": "farming",
            "layout": "courtyard_4x2",
        },
        "com.hnscsj.yydny": {
            "label": "爷爷的农院",
            "archetype": "farming",
            "layout": "auto",
        },
        "com.hxy.fyzs": {
            "label": "丰衣足食",
            "archetype": "farming",
            "layout": "auto",
        },
        "com.ys.tlhsj": {
            "label": "桃李好时节",
            "archetype": "farming",
            "layout": "auto",
        },
        "com.nndsgd.neet": {
            "label": "奶奶的水果店",
            "archetype": "farming",
            "layout": "auto",
        },
    },
    "default": {
        "label": "未知农场游戏",
        "archetype": "farming",
        "layout": "auto",
    },
}


@dataclass(frozen=True)
class GameEntry:
    pkg: str
    label: str
    archetype: str
    layout: str
    known: bool = True


class GameRegistry:
    """Loads docs/game-skills/game_registry.json and resolves package metadata."""

    def __init__(
        self,
        path: Optional[Path | str] = None,
        repo_root: Optional[Path] = None,
    ) -> None:
        root = Path(repo_root) if repo_root is not None else DEFAULT_REPO_ROOT
        self.path = Path(path) if path is not None else root / "docs" / "game-skills" / "game_registry.json"
        if self.path.exists():
            with self.path.open("r", encoding="utf-8") as fh:
                raw = json.load(fh)
        else:
            raw = DEFAULT_REGISTRY_DATA
        self._packages: dict[str, dict[str, str]] = dict(raw.get("packages") or {})
        self._default: dict[str, str] = dict(
            raw.get("default")
            or {"label": "未知农场游戏", "archetype": "farming", "layout": "auto"}
        )

    def resolve(self, pkg: str) -> GameEntry:
        item = self._packages.get(pkg)
        if item is not None:
            return GameEntry(
                pkg=pkg,
                label=str(item.get("label", pkg)),
                archetype=str(item.get("archetype", "farming")),
                layout=str(item.get("layout", "auto")),
                known=True,
            )
        return GameEntry(
            pkg=pkg,
            label=str(self._default.get("label", pkg)),
            archetype=str(self._default.get("archetype", "farming")),
            layout=str(self._default.get("layout", "auto")),
            known=False,
        )

    def list_packages(self, archetype: Optional[str] = None) -> list[GameEntry]:
        entries = [self.resolve(pkg) for pkg in self._packages]
        if archetype is not None:
            entries = [e for e in entries if e.archetype == archetype]
        return entries
