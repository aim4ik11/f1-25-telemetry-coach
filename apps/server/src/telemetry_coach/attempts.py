"""Project archived game lap numbers into physical crossings and timed attempts."""

from itertools import pairwise
from typing import Any

from . import energy
from .protocol import Fields

GOALS = (
    "unknown",
    "push",
    "qualifying",
    "race_pace",
    "tyre_management",
    "energy_management",
    "consistency",
    "free_practice",
)
PRACTICE = frozenset({1, 2, 3, 4})


def is_crossing(before_m: float, after_m: float, length: float) -> bool:
    margin = min(15.0, length * 0.1)
    return length > 0 and length - margin <= before_m <= length + margin and 0 <= after_m <= margin


def crossings(samples: list[Fields], length: float) -> list[int]:
    """A forward crossing must touch both ends of a known track."""
    if length <= 0:
        return []
    return [
        i
        for i, (before, after) in enumerate(pairwise(samples), 1)
        if is_crossing(float(before["distance_m"]), float(after["distance_m"]), length)
        and float(before["session_time_s"]) < float(after["session_time_s"])
    ]


def _quality(rows: list[Fields], length: float) -> list[str]:
    reasons = []
    if float(rows[0]["distance_m"]) > 15:
        reasons.append("partial_start")
    if length - float(rows[-1]["distance_m"]) > 15 or any(
        abs(float(b["distance_m"]) - float(a["distance_m"])) > 15 for a, b in pairwise(rows)
    ):
        reasons.append("gap")
    if any(p.get("pit") or p.get("driver_status") in (2, 3) for p in rows):
        reasons.append("pit")
    if any(p.get("lap_invalid") for p in rows):
        reasons.append("invalid")
    return reasons


_CONDITIONS = (
    "weather",
    "track_temp_c",
    "air_temp_c",
    "formula",
    "team_id",
    "game_major",
    "game_minor",
    "game_year",
    "packet_format",
    "session_type",
    "compound",
    "visual_compound",
    "tyre_age_laps",
    "traction_control",
    "anti_lock_brakes",
    "ers_assist",
    "gearbox_assist",
)


def _conditions(point: Fields) -> Fields:
    return {name: point[name] for name in _CONDITIONS if name in point}


def _role(
    part: list[Fields], timed: bool, pit: bool, after_line: bool, before_line: bool
) -> tuple[str, str]:
    if timed:
        return "timed", "timing"
    statuses = {p.get("driver_status") for p in part}
    if 3 in statuses and 2 not in statuses:
        return "out_lap", "driver_status"
    if 2 in statuses and 3 not in statuses:
        return "in_lap", "driver_status"
    if pit and len(part) > 1:
        # Legacy journals lack per-frame pit flags. Require corroborating speed evidence.
        first, last = part[0].get("speed_kmh"), part[-1].get("speed_kmh")
        if first is not None and last is not None:
            if after_line and float(first) <= 100 and float(last) > 100 and before_line:
                return "out_lap", "inferred"
            if float(first) > 100 and float(last) <= 100:
                return "in_lap", "inferred"
            if after_line and float(last) == 0 and not before_line:
                return "pit", "inferred"
    return "unknown", "unknown"


def project(
    samples: list[Fields],
    session: dict[str, Any],
    metadata: dict[str, Any],
    reasons: list[str],
    time_ms: int | None,
    end_s: float,
) -> dict[str, Any]:
    """Keep the original observations, selecting a timed suffix only with timing evidence."""
    length = float(metadata.get("track_length_m") or session.get("track_length_m") or 0)
    mode = metadata.get("session_type") or session.get("session_type")
    flags = metadata.get("valid_flags")
    goal = session.get("goal", "unknown")
    offsets = crossings(samples, length) if mode in PRACTICE else []
    selected = 0
    effective = list(reasons)
    if offsets and time_ms:
        start = offsets[-1]
        duration = end_s - float(samples[start]["session_time_s"])
        if abs(duration - time_ms / 1000) <= 0.15:
            selected = start
            # Recompute local flags. Legacy pit flags can only be cleared with official
            # history or observed pit status throughout the selected interval.
            clean = samples[start:]
            removable = {"gap", "partial_start"}
            if flags is not None or all("pit" in p for p in clean):
                removable.add("pit")
            if flags is not None:
                removable.add("invalid")
            effective = sorted((set(reasons) - removable) | set(_quality(clean, length)))
        else:
            effective = sorted(set(reasons) | {"ambiguous_boundary"})
    if flags is not None and not (int(flags) & 1) and "invalid" not in effective:
        effective.append("invalid")
    rows = samples[selected:]
    if (
        time_ms
        and rows
        and any(float(a["distance_m"]) - float(b["distance_m"]) > 15 for a, b in pairwise(rows))
    ):
        effective = sorted(set(effective) | {"ambiguous_boundary"})
    segments = []
    bounds = [0, *offsets, len(samples)]
    for a, b in pairwise(bounds):
        if a == b:
            continue
        part = samples[a:b]
        timed = bool(time_ms and a == selected and (selected or not offsets))
        role, source = _role(part, timed, "pit" in reasons, a > 0, b < len(samples))
        segments.append(
            {
                "start": a,
                "count": b - a,
                "role": role,
                "role_source": source,
                "first_frame": part[0].get("overall_frame"),
                "last_frame": part[-1].get("overall_frame"),
                "gap": "gap" in _quality(part, length),
                "conditions_start": _conditions(part[0]),
                "conditions_end": _conditions(part[-1]),
                "goal": goal,
                "goal_source": session.get("goal_source", "unknown"),
                "energy": energy.summary(part),
            }
        )
    context: dict[str, Any] = {
        "goal": goal,
        "goal_source": session.get("goal_source", "unknown"),
        "role": "unknown",
        "role_source": "unknown",
        "energy": energy.summary([]),
    }
    if segments:
        primary = segments[-1] if selected else segments[0]
        context.update(
            {
                k: primary[k]
                for k in ("role", "role_source", "energy", "conditions_start", "conditions_end")
            }
        )
    if len(segments) > 1 and not selected:
        # Never combine counters across unfinished or ambiguous crossings.
        context["energy"] = energy.summary([])
    if selected:
        context["flashback"] = rows[0].get("_revision") != rows[-1].get("_revision")
    for key in (
        "compound",
        "visual_compound",
        "tyre_age_laps",
        "traction_control",
        "anti_lock_brakes",
    ):
        value = next((p[key] for p in reversed(rows) if key in p), None)
        if value is not None:
            context[key] = value
    return {
        "start": selected,
        "count": len(rows),
        "segments": segments,
        "context": context,
        "reasons": effective,
        "sporting_valid": bool(int(flags) & 1) if flags is not None else None,
        "telemetry_complete": bool(rows)
        and not set(effective).intersection(
            {
                "gap",
                "partial_start",
                "timeout",
                "missing_resume",
                "incomplete",
                "ambiguous_boundary",
            }
        ),
    }
