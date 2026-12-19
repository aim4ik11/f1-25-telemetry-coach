"""Repeated reference-free handling observations within one session."""

from collections import defaultdict
from math import isfinite
from statistics import median
from typing import Any, TypedDict, cast

from .driving import analyze
from .partial import Coverage, add_lap, carry_from, eligible_lap
from .protocol import Fields
from .segments import _load_corners
from .store import Store

_PRIORITY = ("traction_loss", "oversteer", "wheelspin", "understeer", "off_track")


class Hit(TypedDict):
    lap: int
    distance_m: float


class Severity(TypedDict):
    start_m: float
    end_m: float
    baseline_kmh: float
    typical_kmh: float
    controls: int
    score: float


class Pattern(TypedDict):
    kind: str
    corner_id: int | None
    hits: list[Hit]
    severity: Severity | None
    priority: int | None


class Report(TypedDict):
    valid_laps: int
    excluded_laps: int
    analyzed_laps: int
    patterns: list[Pattern]
    coverage: list[Coverage]
    carried_laps: list[int]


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


# Retain distance, speed and pit validity only, once per analyzed lap.
SpeedPoint = tuple[float | None, float | None]


def _number(value: object) -> float | None:
    if isinstance(value, (int, float)) and isfinite(value):
        return float(value)
    return None


def _speed_point(row: Fields) -> SpeedPoint:
    distance = _number(row.get("distance_m"))
    speed = _number(row.get("speed_kmh"))
    if row.get("pit") or row.get("driver_status") in (2, 3) or speed is None or speed < 0:
        speed = None
    return distance, speed


def _minimum(points: list[SpeedPoint], start: float, end: float) -> float | None:
    distances: list[float] = []
    speeds: list[float] = []
    for distance, speed in points:
        if distance is None:
            return None
        if start <= distance <= end:
            if speed is None:
                return None
            if distances and abs(distance - distances[-1]) > 15:
                return None
            distances.append(distance)
            speeds.append(speed)
    distances.sort()
    if not distances or distances[0] - start > 10 or end - distances[-1] > 10:
        return None
    if any(
        not 0 <= right - left <= 15 for left, right in zip(distances, distances[1:], strict=False)
    ):
        return None
    return min(speeds)


def _severity(pattern: Pattern, laps: dict[int, list[SpeedPoint]]) -> Severity | None:
    start = min(hit["distance_m"] for hit in pattern["hits"])
    end = start + 140
    hit_laps = {hit["lap"] for hit in pattern["hits"]}
    hits: list[float] = []
    controls: list[float] = []
    for lap, points in laps.items():
        minimum = _minimum(points, start, end)
        if minimum is not None:
            (hits if lap in hit_laps else controls).append(minimum)
    if len(hits) != len(hit_laps) or len(controls) < 3:
        return None
    baseline, typical = median(controls), median(hits)
    if baseline <= 0:
        return None
    return {
        "start_m": start,
        "end_m": end,
        "baseline_kmh": baseline,
        "typical_kmh": typical,
        "controls": len(controls),
        "score": 100 * max(0, 1 - typical / baseline) * len(hits) / len(laps),
    }


def _rank(patterns: list[Pattern], laps: dict[int, list[SpeedPoint]]) -> None:
    for pattern in patterns:
        pattern["severity"] = _severity(pattern, laps)
    patterns.sort(
        key=lambda pattern: -pattern["severity"]["score"] if pattern["severity"] else float("inf")
    )
    selected: list[Severity] = []
    corners: set[int] = set()
    for pattern in patterns:
        severity, corner = pattern["severity"], pattern["corner_id"]
        if severity is None or severity["score"] <= 0 or corner is None or corner in corners:
            continue
        if any(
            severity["start_m"] <= other["end_m"] and other["start_m"] <= severity["end_m"]
            for other in selected
        ):
            continue
        selected.append(severity)
        corners.add(corner)
        pattern["priority"] = len(selected)
        if len(selected) == 3:
            break


def report(store: Store, sid: int) -> Report:
    """Read selected attempts and group event onsets deterministically."""
    summary = store.summary(sid)
    laps = cast(list[dict[str, Any]], summary["laps"])
    metadata = cast(dict[str, Any], summary["metadata"])
    track_id, length = metadata.get("track_id"), metadata.get("track_length_m")
    corners = (
        _load_corners(track_id, length)
        if isinstance(track_id, int) and isinstance(length, int)
        else []
    )
    coverage: list[Coverage] = [
        {"corner_id": corner["id"], "passes": [], "skipped_laps": []} for corner in corners
    ]
    valid = [lap for lap in laps if lap["valid"]]
    groups: dict[tuple[str, int | None], list[Hit]] = defaultdict(list)
    speeds: dict[int, list[SpeedPoint]] = {}
    carried_laps: list[int] = []
    penalties = metadata.get("player_penalties")
    for lap in laps:
        invalid = "invalid" in lap["reasons"]
        rows = (
            list(store.samples(sid, lap["number"], include_revision=True))
            if lap["valid"]
            or (invalid and penalties)
            or (corners and eligible_lap(lap["reasons"], bool(lap["time_ms"])))
            else []
        )
        carry = carry_from(lap["number"], rows, penalties) if invalid else None
        if carry is not None:
            carried_laps.append(lap["number"])
        if corners:
            add_lap(
                coverage,
                corners,
                lap["number"],
                rows,
                lap["reasons"],
                bool(lap["time_ms"]),
                carry,
            )
        if not lap["valid"]:
            continue
        if not rows:
            continue
        speeds[lap["number"]] = [_speed_point(row) for row in rows]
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
            {"kind": kind, "corner_id": corner, "hits": window, "severity": None, "priority": None}
            for window in _windows(hits)
        )
    patterns.sort(key=lambda pattern: (pattern["kind"] != "traction_loss", -len(pattern["hits"])))
    _rank(patterns, speeds)
    return {
        "valid_laps": len(valid),
        "excluded_laps": len(laps) - len(valid),
        "analyzed_laps": len(speeds),
        "patterns": patterns,
        "coverage": coverage,
        "carried_laps": carried_laps,
    }
