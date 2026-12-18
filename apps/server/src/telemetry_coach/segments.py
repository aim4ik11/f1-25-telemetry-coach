import json
from collections.abc import Sequence
from math import fsum, isfinite
from pathlib import Path
from typing import Any

_TRACK_DIR = Path(__file__).resolve().parents[4] / "data" / "tracks"
_TRACKS = {
    3: ("bahrain", 5408),
    6: ("montreal", 4371),
    7: ("silverstone", 5890),
    10: ("spa", 7007),
    11: ("monza", 5798),
    16: ("interlagos", 4294),
}


def _load_corners(track_id: int, track_length_m: int) -> list[dict[str, int]]:
    track = _TRACKS.get(track_id)
    if track is None or track_length_m != track[1]:
        return []
    try:
        catalog = json.loads((_TRACK_DIR / f"{track[0]}.draft.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if (
        not isinstance(catalog, dict)
        or catalog.get("version") != 1
        or catalog.get("track_id") != track_id
        or catalog.get("track_length_m") != track_length_m
        or not isinstance(catalog.get("corners"), list)
    ):
        return []

    corners: list[dict[str, int]] = []
    seen_ids: set[int] = set()
    previous_end_m = 0
    fields = ("id", "start_m", "apex_m", "end_m")
    for corner in catalog["corners"]:
        if not isinstance(corner, dict) or any(type(corner.get(key)) is not int for key in fields):
            return []
        number, start_m, apex_m, end_m = (corner[key] for key in fields)
        if not (number > 0 and previous_end_m <= start_m < apex_m < end_m <= track_length_m):
            return []
        if number in seen_ids:
            return []
        corners.append({key: corner[key] for key in fields})
        seen_ids.add(number)
        previous_end_m = end_m
    return corners


def _apex_speed(channels: dict[str, Any]) -> float | None:
    speed = channels.get("speed_kmh")
    if isinstance(speed, (int, float)) and isfinite(speed) and speed >= 0:
        return float(speed)
    return None


def corner_metrics(
    track_id: int | None,
    track_length_m: int | None,
    points: list[dict[str, Any]],
    *,
    gaps: Sequence[tuple[float, float]] = (),
) -> list[dict[str, int | float | None]]:
    """Measure target minus reference time and sample each lap's speed at the apex."""
    if not points or track_id is None or track_length_m is None:
        return []
    corners = _load_corners(track_id, track_length_m)
    by_distance = {point["distance_m"]: point for point in points}
    result: list[dict[str, int | float | None]] = []
    for corner in corners:
        apex = by_distance.get(corner["apex_m"], {})
        result.append(
            {
                **corner,
                **measure(points, corner["start_m"], corner["end_m"], gaps=gaps),
                "apex_speed_a_kmh": _apex_speed(apex.get("a", {})),
                "apex_speed_b_kmh": _apex_speed(apex.get("b", {})),
            }
        )
    return result


def measure(
    points: list[dict[str, Any]],
    start_m: int,
    end_m: int,
    *,
    gaps: Sequence[tuple[float, float]] = (),
) -> dict[str, float | None]:
    """Measure target minus reference time over a contiguous metre grid."""
    if start_m > end_m:
        raise ValueError("Segment start must be at or before its end.")

    result: dict[str, float | None] = {"elapsed_delta_s": None, "speed_delta_s": None}
    # A rejected raw interval can fall entirely between consecutive grid points.
    if any(max(start_m, left) < min(end_m, right) for left, right in gaps):
        return result
    segment = [point for point in points if start_m <= point["distance_m"] <= end_m]
    if len(segment) != end_m - start_m + 1 or any(
        point["distance_m"] != distance_m for distance_m, point in enumerate(segment, start_m)
    ):
        return result

    result["elapsed_delta_s"] = (segment[-1]["delta_ms"] - segment[0]["delta_ms"]) / 1000
    speed_deltas_s = []
    for point in segment[:-1]:
        target_kmh = point["a"].get("speed_kmh")
        reference_kmh = point["b"].get("speed_kmh")
        if any(
            speed is None or not isfinite(speed) or speed <= 0
            for speed in (target_kmh, reference_kmh)
        ):
            return result
        speed_deltas_s.append(3.6 / target_kmh - 3.6 / reference_kmh)
    result["speed_delta_s"] = fsum(speed_deltas_s)
    return result
