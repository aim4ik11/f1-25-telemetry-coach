"""Distance-aligned descriptive lap comparisons."""

import hashlib
import json
from itertools import pairwise
from math import ceil, floor, isfinite
from statistics import median
from typing import Any

from .attempts import PRACTICE
from .coaching import calibrate_slip, coach
from .protocol import Fields
from .segments import corner_metrics
from .store import SessionNotFoundError, Store

Record = dict[str, Any]
_COACH_CHANNELS = ("gear", "lateral_g", "slip_angle_fl_rad", "slip_angle_fr_rad")
_CHANNELS = (*_COACH_CHANNELS, "speed_kmh", "throttle", "brake", "steer", "ers_j", "x_m", "z_m")
_TRACK = ("track_id", "track_length_m")
_MATCH = (
    *_TRACK,
    "profile",
    "device",
    "session_type",
    "goal",
    "role",
    "formula",
    "team_id",
    "compound",
    "visual_compound",
    "game_year",
    "game_major",
    "game_minor",
    "packet_format",
    "traction_control",
    "anti_lock_brakes",
    "steering_assist",
    "braking_assist",
    "gearbox_assist",
    "pit_assist",
    "pit_release_assist",
    "ers_assist",
    "drs_assist",
    "dynamic_racing_line",
)
_PRACTICE = (
    "tyre_age_laps",
    "fuel_start_kg",
    "ers_start_j",
    "ers_modes",
    "weather",
    "track_temp_c",
    "air_temp_c",
)
_LONG = {"race_pace", "tyre_management", "energy_management", "consistency"}


def _continuous(a: Fields, b: Fields) -> bool:
    return (
        0 < float(b["distance_m"]) - float(a["distance_m"]) <= 15
        and 0 < float(b["session_time_s"]) - float(a["session_time_s"]) < 0.15
        and all(a.get(key) == b.get(key) for key in ("lap", "revision", "_revision", "session_uid"))
        and (
            "overall_frame" not in a
            or "overall_frame" not in b
            or int(b["overall_frame"]) > int(a["overall_frame"])
        )
    )


def _estimated_start(rows: list[Fields]) -> float | None:
    # Old captures lack the game timer. Project only the first short interval
    # back to the line. The first packet of the *next* lap is not a finish time.
    if len(rows) < 2 or not _continuous(rows[0], rows[1]):
        return None
    a, b = rows[:2]
    t = float(a["session_time_s"])
    x = float(a["distance_m"])
    delay = x * (float(b["session_time_s"]) - t) / (float(b["distance_m"]) - x)
    return t - delay if 0 <= x <= 15 and 0 <= delay < 0.15 else None


def _grid(
    rows: list[Fields], start_s: float | None, *, gaps: list[tuple[float, float]] | None = None
) -> dict[int, dict[str, float]]:
    grid: dict[int, dict[str, float]] = {}
    for a, b in pairwise(rows):
        x, y = float(a["distance_m"]), float(b["distance_m"])
        if not _continuous(a, b):
            if gaps is not None and x < y:
                gaps.append((x, y))
            continue
        if start_s is None:
            t, u = float(a["current_lap_ms"]), float(b["current_lap_ms"])
            if not (0 <= t < u and u - t < 150):
                if gaps is not None:
                    gaps.append((x, y))
                continue
        else:
            t = (float(a["session_time_s"]) - start_s) * 1000
            u = (float(b["session_time_s"]) - start_s) * 1000
        for d in range(max(0, ceil(x)), min(65535, floor(y)) + 1):
            if d in grid:
                continue
            ratio = (d - x) / (y - x)
            point = {"elapsed_ms": t + ratio * (u - t)}
            for key in _CHANNELS:
                left, right = a.get(key), b.get(key)
                if d == x:
                    right = left
                elif d == y:
                    left = right
                if (
                    isinstance(left, (float, int))
                    and isinstance(right, (float, int))
                    and isfinite(left)
                    and isfinite(right)
                ):
                    if key == "gear":
                        point[key] = left if ratio < 0.5 else right
                    else:
                        point[key] = left + ratio * (right - left)
            grid[d] = point
    return grid


def _laps(store: Store, sid: int) -> list[Record]:
    try:
        session: Record = store.summary(sid)
    except SessionNotFoundError as exc:
        raise KeyError(sid) from exc
    result = []
    for lap in session["laps"]:
        meta = lap["metadata"]
        context = session["metadata"] | meta.get("conditions_start", {}) | meta | meta["energy"]
        context.update(
            profile=session["profile"], imported=session["metadata"].get("imported", False)
        )
        result.append(lap | {"session_id": sid, "context": context})
    return result


def _find(laps: list[Record], number: int) -> Record:
    for lap in laps:
        if lap["number"] == number:
            return lap
    raise KeyError(number)


def _automatic(store: Store, target: Record, typical: bool, reasons: list[str]) -> Record | None:
    sid, number = target["session_id"], target["number"]
    ctx = target["context"]
    if ctx["imported"] or ctx.get("track_id") in (None, -1):
        reasons.append("Automatic selection requires a local lap on a known track.")
        return None
    pool = []
    rejected: Record | None = None
    for previous in store.sessions():
        if previous > sid:
            continue
        for item in _laps(store, previous):
            other = item["context"]
            if (
                (previous == sid and item["number"] >= number)
                or not item["valid"]
                or other["imported"]
            ):
                continue
            if all(ctx.get(k) == other.get(k) for k in _MATCH):
                pool.append(item)
            elif all(ctx.get(k) == other.get(k) for k in _TRACK):
                rejected = item
    if len(pool) < (2 if typical else 1):
        if rejected is not None:
            other = rejected["context"]
            differences = ", ".join(
                _difference(k, ctx.get(k), other.get(k))
                for k in _MATCH
                if ctx.get(k) != other.get(k)
            )
            reasons.append(
                f"Session {rejected['session_id']}, lap {rejected['number']} excluded. "
                f"{differences}."
            )
        elif not pool:
            reasons.append("No earlier valid local lap on this track.")
    if typical:
        reasons.append(f"Median pace sample size: {len(pool)}.")
        if len(pool) < 2:
            return None
        pace = median(item["time_ms"] for item in pool)
        return min(pool, key=lambda p: (abs(p["time_ms"] - pace), -p["time_ms"]))
    return min(pool, key=lambda p: p["time_ms"], default=None)


def _difference(key: str, left: object, right: object) -> str:
    label = {"fuel_start_kg": "Starting fuel", "ers_start_j": "Starting ERS"}.get(key, key)

    def display(value: object) -> str:
        if value is None:
            return "unknown"
        if isinstance(value, (int, float)):
            if key == "fuel_start_kg":
                return f"{value:.3f} kg"
            if key == "ers_start_j":
                return f"{value / 1_000_000:.3f} MJ"
        return str(value)

    return f"{label}: {display(left)} vs {display(right)}"


def _warnings(a: Record, b: Record) -> list[str]:
    keys = _MATCH + (_PRACTICE if any(c.get("session_type") in PRACTICE for c in (a, b)) else ())
    reasons = []
    missing = []
    for key in keys:
        left, right = a.get(key), b.get(key)
        if left != right:
            reasons.append(_difference(key, left, right) + ".")
        elif left in (None, "unknown", []):
            missing.append(key)
    if missing:
        reasons.append("Unknown conditions: " + ", ".join(missing) + ".")
    if a["imported"] or b["imported"]:
        reasons.append("Imported data is excluded from training.")
    return reasons


def _mask_corner_speeds(
    corners: list[dict[str, int | float | None]], rows: list[Fields], apex_speed_key: str
) -> bool:
    stationary = [float(row["distance_m"]) for row in rows if row.get("speed_kmh") == 0]
    reversals = []
    repeated = set()
    for previous, current in pairwise(rows):
        current_m = float(current["distance_m"])
        previous_m = float(previous["distance_m"])
        if current_m < previous_m:
            reversals.append((current_m, previous_m))
        elif current_m == previous_m:
            repeated.add(current_m)
            if float(current["session_time_s"]) > float(previous["session_time_s"]):
                stationary.append(current_m)

    affected = False
    for corner in corners:
        start_m, apex_m, end_m = (corner[key] for key in ("start_m", "apex_m", "end_m"))
        assert start_m is not None and apex_m is not None and end_m is not None
        if any(start_m <= distance_m <= end_m for distance_m in stationary) or any(
            left <= end_m and right >= start_m for left, right in reversals
        ):
            corner["speed_delta_s"] = None
            affected = True
        if apex_m in repeated or any(left <= apex_m <= right for left, right in reversals):
            corner[apex_speed_key] = None
            affected = True
    return affected


def compare(
    store: Store,
    sid: int,
    lap: int,
    ref_sid: int | None = None,
    ref_lap: int | None = None,
    *,
    blind: bool = False,
) -> dict[str, object]:
    if (ref_sid is None) != (ref_lap is None):
        raise ValueError("Provide both reference identifiers.")
    target = _find(_laps(store, sid), lap)
    ctx = target["context"]
    typical = ctx["goal"] in _LONG
    manual = ref_sid is not None
    reasons: list[str] = []
    result: Record = {
        "strategy": "manual" if manual else "median" if typical else "fastest",
        "reference": None,
        "eligible": False,
        "estimated": False,
        "points": [],
        "corners": [],
        "reasons": reasons,
    }
    if not target["valid"]:
        reasons.append("Select a valid, complete lap.")
        return result
    reference: Record | None
    if ref_sid is not None and ref_lap is not None:
        reference = _find(_laps(store, ref_sid), ref_lap)
        if (sid, lap) == (ref_sid, ref_lap) or not reference["valid"]:
            if blind:
                reasons.append("Select another valid reference lap.")
                return result
            raise ValueError("Select another valid reference lap.")
        if ctx.get("track_id") in (None, -1) or any(
            ctx.get(k) != reference["context"].get(k) for k in _TRACK
        ):
            if blind:
                reasons.append("Reference must use the same track configuration.")
                return result
            raise ValueError("Reference must use the same track configuration.")
    else:
        reference = _automatic(store, target, typical, reasons)
        if reference is None:
            reasons.append("Insufficient compatible previous valid laps.")
            return result
    warnings = _warnings(ctx, reference["context"])
    result["reference"] = {key: reference[key] for key in ("session_id", "number")}

    gaps: list[tuple[float, float]] = []

    def grid(rows: list[Fields]) -> dict[int, dict[str, float]]:
        if all("current_lap_ms" in row for row in rows):
            return _grid(rows, None, gaps=gaps)
        result["estimated"] = True
        note = "Estimated timing from start-line samples. Game lap timer unavailable."
        if note not in warnings:
            warnings.append(note)
        start = _estimated_start(rows)
        return _grid(rows, start, gaps=gaps) if start is not None else {}

    target_rows, reference_rows = (
        list(store.samples(item["session_id"], item["number"], include_revision=True))
        for item in (target, reference)
    )
    a, b = grid(target_rows), grid(reference_rows)
    result["points"] = [
        {
            "distance_m": d,
            "delta_ms": round(a[d]["elapsed_ms"] - b[d]["elapsed_ms"], 3),
            "a": a[d],
            "b": b[d],
        }
        for d in sorted(a.keys() & b.keys())
    ]
    # A rejected sub-metre interval can lie between two available grid points.
    # Reversals also break the displayed trace, even if a later pass fills the grid.
    trace_gaps = sorted(
        [*gaps]
        + [
            (float(current["distance_m"]), float(previous["distance_m"]))
            for rows in (target_rows, reference_rows)
            for previous, current in pairwise(rows)
            if float(current["distance_m"]) < float(previous["distance_m"])
        ]
    )
    gap_index = 0
    for previous_point, point in pairwise(result["points"]):
        previous_m, current_m = previous_point["distance_m"], point["distance_m"]
        while gap_index < len(trace_gaps) and trace_gaps[gap_index][1] <= previous_m:
            gap_index += 1
        if gap_index < len(trace_gaps) and trace_gaps[gap_index][0] < current_m:
            point["break_before"] = True

    corners = corner_metrics(
        ctx.get("track_id"), ctx.get("track_length_m"), result["points"], gaps=gaps
    )
    if corners:
        target_affected = _mask_corner_speeds(corners, target_rows, "apex_speed_a_kmh")
        reference_affected = _mask_corner_speeds(corners, reference_rows, "apex_speed_b_kmh")
        if target_affected or reference_affected:
            warnings.append(
                "Some corner speed metrics are unavailable because a lap stopped "
                "or passed the same distance more than once."
            )
    reasons.extend(warnings)
    if not result["points"]:
        reasons.append("No continuous overlapping telemetry.")
    elif (not manual or blind) and not warnings:
        result["eligible"] = True
    if blind:
        result["corners"] = corners
        result["track_id"] = ctx.get("track_id")
        result["goal"] = ctx.get("goal")
        payload = [sid, lap, target, reference, target_rows, reference_rows, corners]
        result["dataset"] = hashlib.sha256(
            json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
        ).hexdigest()
        for grid_data in (a, b):
            for point in grid_data.values():
                for channel in _COACH_CHANNELS:
                    if channel != "gear":
                        point.pop(channel, None)
        return result
    slip_threshold = calibrate_slip(reference_rows) if result["eligible"] and corners else None
    reports = coach(
        result["points"],
        corners,
        ctx.get("goal", "unknown"),
        result["eligible"],
        slip_threshold_rad=slip_threshold,
    )
    result["corners"] = [
        dict(corner, coaching=report) for corner, report in zip(corners, reports, strict=True)
    ]
    # Keep detailed inputs server-side. The client only plots the original channels.
    for grid_data in (a, b):
        for point in grid_data.values():
            for channel in _COACH_CHANNELS:
                point.pop(channel, None)
    return result
