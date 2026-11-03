"""Official November reward artwork and shared presentation metadata.

Source: https://act.supercore.qq.com/activity/supercore/31015/4db97a52c0d204217f1281aabaee88bd.jpg
Original: 750 × 8276, SHA256 0b1118c126722a719d42662ad5e5cf7a3d684448a0ebdc4e4f300cbf0fb0c36a.
Downloaded 2026-11-03 into dist/issue2-official-rewards-original.jpg.
Pillow crop boxes (left, top, right, bottom), original pixels, excluding text/buttons:
  dessert: (89, 5712, 222, 5826)
  dye-box: (309, 5712, 442, 5826)
  bound-rose-gem: (529, 5712, 662, 5826)
The provided layout WebP was a coordinate guide only, never the pixel source.
Art belongs to the official activity; update crops and metadata when the activity changes.
"""

from __future__ import annotations

import base64
from functools import lru_cache
from pathlib import Path
from typing import Any

TIER_VALUES = (10, 50, 100, 200, 300)
_REWARDS = (
    (10, "超元气甜品", 2, "dessert"),
    (50, "染色材料盒", 2, "dye-box"),
    (100, "绑定蔷薇宝石", 150, "bound-rose-gem"),
    (200, "绑定蔷薇宝石", 200, "bound-rose-gem"),
    (300, "绑定蔷薇宝石", 250, "bound-rose-gem"),
)
_ASSETS = Path(__file__).resolve().parent.parent / "pages" / "manage" / "rewards"


@lru_cache(maxsize=3)
def _embedded_image(name: str) -> str:
    return "data:image/jpeg;base64," + base64.b64encode(
        (_ASSETS / f"{name}.jpg").read_bytes()
    ).decode("ascii")


def tier_metadata(points: int, *, embedded: bool = False) -> list[dict[str, Any]]:
    """Return panel-relative artwork URLs, or card-safe embedded artwork.

    Threshold attainment is team-wide. Personal claims stay on each member's
    reward_claims map; this function never equates attainment with a claim.
    """
    result = []
    previous = 0
    for value, name, quantity, asset in _REWARDS:
        reached = points >= value
        current = not reached and points >= previous
        result.append(
            {
                "value": value,
                "name": name,
                "quantity": quantity,
                "image": _embedded_image(asset) if embedded else f"rewards/{asset}.jpg",
                "state": "reached" if reached else "current" if current else "locked",
                "fill": 1
                if reached
                else round(max(0, points - previous) / (value - previous), 3),
                "note": "已达成"
                if reached
                else f"{points}/{value}"
                if current
                else f"差 {value - points}",
            }
        )
        previous = value
    return result


def group_tiers(tiers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group the flat reward view by official item, preserving every tier and its order."""
    groups: list[dict[str, Any]] = []
    for tier in tiers:
        if not groups or groups[-1]["name"] != tier["name"]:
            groups.append({"name": tier["name"], "image": tier["image"], "tiers": []})
        groups[-1]["tiers"].append(tier)
    return groups
