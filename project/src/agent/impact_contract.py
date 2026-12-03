"""Per-entity impact in the Article Lane record (draft ADR-0028, contract ``article-compact-v3``).

The model rates every entity it lists in ``e``: one ``x`` item per rated entity,
``[surface, group, dir, sev, horizon, channel, why]``, on the monorepo's news-watch rubric
(r3, decision U12; r2 was validated at direction kappa 0.77). Code later resolves ``surface`` to a
catalog id and applies the exclude gate; the model never emits ids or gate values.

Accepted grammar (deny the rest):
    surface, group: must equal one ``e`` pair (case-insensitive surface), so ``x`` cannot rate an
        entity the record did not list.
    dir: ``+``, ``-``, ``0``. sev: integer 0..3; sev 0 requires dir ``0``.
    horizon: ``s`` (short) or ``l`` (long). channel: one of ``CHANNELS``.
    why: 1..240 characters after trimming.
    At most one item per (surface, group).
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from typing import Any

CONTRACT_VERSION_V3 = "article-compact-v3"
RUBRIC_VERSION = "r3"
DIRS = ("+", "-", "0")
HORIZONS = {"s": "short", "l": "long"}
CHANNELS = ("earnings", "dividend", "capital", "legal", "policy", "flows", "operations", "other")
WHY_MAX = 240


def validate_impacts(items: Any, entities: list[list[str]]) -> tuple[list[dict] | None, list[str]]:
    """Validate ``x`` against the record's normalized entity pairs.

    Returns:
        ``(impacts, [])`` with ``{surface, group, dir, sev, horizon, channel, why}`` dicts, or
        ``(None, errors)`` with one error code per first violation.
    """
    if not isinstance(items, list):
        return None, ["type:x"]
    listed = {(s.lower(), g) for s, g in entities}
    out: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for item in items:
        if not isinstance(item, (list, tuple)) or len(item) != 7:
            return None, ["shape:x"]
        surface, group, d, sev, horizon, channel, why = item
        if not isinstance(surface, str) or not isinstance(group, str):
            return None, ["shape:x"]
        key = (surface.strip().lower(), group)
        if key not in listed:
            return None, [f"unlisted:x:{surface}"]
        if key in seen:
            return None, [f"duplicate:x:{surface}"]
        seen.add(key)
        if d not in DIRS:
            return None, [f"enum:x.dir:{d!r}"]
        if type(sev) is not int or sev not in (0, 1, 2, 3):
            return None, [f"enum:x.sev:{sev!r}"]
        if sev == 0 and d != "0":
            return None, ["rule:x.sev0_dir"]
        if horizon not in HORIZONS:
            return None, [f"enum:x.horizon:{horizon!r}"]
        if channel not in CHANNELS:
            return None, [f"enum:x.channel:{channel!r}"]
        if not isinstance(why, str) or not why.strip() or len(why.strip()) > WHY_MAX:
            return None, ["text:x.why"]
        out.append({"surface": surface.strip(), "group": key[1], "dir": d, "sev": sev,
                    "horizon": HORIZONS[horizon], "channel": channel, "why": why.strip()})
    return out, []


def prompt_hash(prompt_text: str) -> str:
    """First 16 hex of the SHA-256 of the system prompt the batch ran with."""
    return hashlib.sha256(prompt_text.encode("utf-8")).hexdigest()[:16]


def stamps(*, prompt_text: str, runner: str, model: str, now: datetime | None = None) -> dict[str, str]:
    """Per-row provenance written next to every LLM field (GLB-DEC-076 §4)."""
    return {"contract_version": CONTRACT_VERSION_V3, "rubric_version": RUBRIC_VERSION,
            "prompt_hash": prompt_hash(prompt_text), "runner": runner, "model": model,
            "processed_at": (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")}
