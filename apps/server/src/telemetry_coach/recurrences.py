"""Repeated reference-free handling observations within one session."""

from collections import defaultdict
from typing import Any, TypedDict, cast

from .driving import analyze
from .segments import _load_corners
from .store import Store

_PRIORITY = ("traction_loss", "oversteer", "wheelspin", "understeer", "off_track")


class Hit(TypedDict):
    lap: int
    distance_m: float


class Pattern(TypedDict):
    kind: str
    corner_id: int | None
    hits: list[Hit]


class Report(TypedDict):
    valid_laps: int
    excluded_laps: int
    analyzed_laps: int
    patterns: list[Pattern]


def _windows(hits: list[Hit]) -> list[list[Hit]]:
    remaining = sorted(hits, key=lambda hit: (hit["distance_m"], hit["lap"]))
    result = []
    while remaining:
        best: list[Hit] = []
        best_rank = (0, 0.0, 0.0)
        for start, first in enumerate(remaining):
            unique: dict[int, Hit] = {}
            distance = first["distance_m"]
            for hit in remaining[start:]:
                if hit["distance_m"] - distance > 50:
                    break
                unique.setdefault(hit["lap"], hit)
                rank = (len(unique), distance - hit["distance_m"], -distance)
                if rank > best_rank:
                    best_rank = rank
                    best = list(unique.values())
        if len(best) < 3:
            break
        lower = best[0]["distance_m"]
        upper = best[-1]["distance_m"]
        remaining = [hit for hit in remaining if not lower <= hit["distance_m"] <= upper]
        result.append(sorted(best, key=lambda hit: hit["lap"]))
    return result


def report(store: Store, sid: int) -> Report:
    """Read selected completed attempts and group event onsets deterministically."""
    summary = store.summary(sid)
    laps = cast(list[dict[str, Any]], summary["laps"])
    metadata = cast(dict[str, Any], summary["metadata"])
    track_id, length = metadata.get("track_id"), metadata.get("track_length_m")
    corners = (
        _load_corners(track_id, length)
        if isinstance(track_id, int) and isinstance(length, int)
        else []
    )
    valid = [lap for lap in laps if lap["valid"]]
    groups: dict[tuple[str, int | None], list[Hit]] = defaultdict(list)
    analyzed = 0
    for lap in valid:
        rows = list(store.samples(sid, lap["number"], include_revision=True))
        if not rows:
            continue
        analyzed += 1
        for event in analyze(rows)["events"]:
            kind = next((kind for kind in _PRIORITY if kind in event["types"]), None)
            if kind is None:
                continue
            onset = min(
                (obs for obs in event["observations"] if kind in obs["types"]),
                key=lambda obs: (obs["start_ms"], obs["start_m"]),
            )["start_m"]
            corner = next((c["id"] for c in corners if c["start_m"] <= onset < c["end_m"]), None)
            groups[kind, corner].append({"lap": lap["number"], "distance_m": onset})
    patterns: list[Pattern] = []
    for (kind, corner), hits in sorted(
        groups.items(), key=lambda item: (_PRIORITY.index(item[0][0]), item[0][1] or 0)
    ):
        patterns.extend(
            {"kind": kind, "corner_id": corner, "hits": window} for window in _windows(hits)
        )
    patterns.sort(key=lambda pattern: (pattern["kind"] != "traction_loss", -len(pattern["hits"])))
    return {
        "valid_laps": len(valid),
        "excluded_laps": len(laps) - len(valid),
        "analyzed_laps": analyzed,
        "patterns": patterns,
    }
