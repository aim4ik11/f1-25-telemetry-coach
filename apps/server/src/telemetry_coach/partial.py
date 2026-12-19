"""Measure reference-free corner coverage independently of whole-lap validity."""

from typing import Literal, TypedDict

from .driving import (
    _CHANNELS,
    _IDENTITY,
    _MIN_SPEED_KMH,
    _POSITION,
    _continuous,
    _number,
    _Sample,
    analyze,
)
from .protocol import Fields

Status = Literal["valid", "invalid", "gap", "invalid_gap"]
Invalidation = Literal["none", "before", "during", "after", "at_start", "unknown"]


class Pass(TypedDict):
    lap: int
    status: Status
    incomplete: bool
    carry_from: int | None
    invalidation: Invalidation
    events: list[str]


class Coverage(TypedDict):
    corner_id: int
    passes: list[Pass]
    skipped_laps: list[int]


def _chunks(rows: list[Fields]) -> list[list[_Sample]]:
    chunks: list[list[_Sample]] = []
    current: list[_Sample] = []
    for row in rows:
        channels = {
            key: value
            for key in (*_POSITION, *_CHANNELS)
            if (value := _number(row, key)) is not None
        }
        distance, time, speed = (channels.get(key) for key in _POSITION)
        required = (
            _CHANNELS
            if row.get("status_skipped") != 1
            else tuple(key for key in _CHANNELS if not key.startswith("slip_"))
        )
        if (
            distance is None
            or distance < 0
            or time is None
            or time < 0
            or speed is None
            or speed < _MIN_SPEED_KMH
            or row.get("pit", 0) != 0
            or row.get("driver_status") in (2, 3)
            or any(key not in channels for key in required)
        ):
            if current:
                chunks.append(current)
                current = []
            continue
        sample = _Sample(distance, int(time), row, channels)
        if current and not _continuous(current[-1], sample):
            chunks.append(current)
            current = []
        current.append(sample)
    if current:
        chunks.append(current)
    return chunks


def _brackets(samples: list[_Sample], start: int, end: int) -> bool:
    return bool(samples and samples[0].distance_m <= start and samples[-1].distance_m >= end)


def _covered(chunk: list[_Sample], start: int, end: int) -> bool:
    if not _brackets(chunk, start, end):
        return False
    # Mixed sampling intentionally omits slip channels on some rows.
    slip = [sample for sample in chunk if sample.source.get("status_skipped") != 1]
    if not _brackets(slip, start, end):
        return False
    return all(
        _continuous(a, b)
        for a, b in zip(slip, slip[1:], strict=False)
        if a.distance_m < end and b.distance_m > start
    )


def _invalidation(rows: list[Fields], invalid: bool, start: int, end: int) -> Invalidation:
    if not invalid:
        return "none"
    for index, row in enumerate(rows):
        if not row.get("lap_invalid"):
            continue
        distance = _number(row, "distance_m")
        if index == 0:
            return "at_start" if distance is not None and 0 <= distance <= 15 else "unknown"
        previous_row = rows[index - 1]
        if (
            distance is None
            or previous_row.get("lap_invalid") != 0
            or any(previous_row.get(key) != row.get(key) for key in _IDENTITY)
        ):
            return "unknown"
        previous = _number(previous_row, "distance_m")
        if previous is None or previous > distance:
            return "unknown"
        if previous < start <= distance or previous < end <= distance:
            return "unknown"
        if distance < start:
            return "before"
        if distance < end:
            return "during"
        return "after"
    return "unknown"


def eligible_lap(reasons: list[str], completed: bool) -> bool:
    allowed = {"invalid", "gap"}
    if not completed:
        allowed.update({"incomplete", "partial_start"})
    return not (set(reasons) - allowed)


def carry_from(lap: int, rows: list[Fields], penalties: object) -> int | None:
    """Require the player's two-lap penalty and an already invalid start."""
    if lap <= 1 or not rows or not isinstance(penalties, list):
        return None
    first = rows[0]
    distance = _number(first, "distance_m")
    frame = _number(first, "overall_frame")
    time = _number(first, "session_time_s")
    if (
        first.get("lap_invalid") != 1
        or distance is None
        or not 0 <= distance <= 15
        or frame is None
        or time is None
    ):
        return None
    for event in penalties:
        if (
            not isinstance(event, dict)
            or event.get("lap") != lap - 1
            or event.get("code") not in (11, 13)
        ):
            continue
        previous = _number(event, "frame")
        when = _number(event, "time_s")
        if previous is not None and 0 <= previous <= frame and when is not None and when <= time:
            return lap - 1
    return None


def add_lap(
    coverage: list[Coverage],
    corners: list[dict[str, int]],
    lap: int,
    rows: list[Fields],
    reasons: list[str],
    completed: bool,
    carry: int | None = None,
) -> None:
    eligible = eligible_lap(reasons, completed)
    invalid, gap = "invalid" in reasons, "gap" in reasons
    status: Status = (
        "invalid_gap"
        if invalid and gap
        else ("invalid" if invalid else ("gap" if gap else "valid"))
    )
    chunks = _chunks(rows) if eligible else []
    observations = [
        item
        for chunk in chunks
        for event in analyze([sample.source for sample in chunk])["events"]
        for item in event["observations"]
    ]
    for corner, result in zip(corners, coverage, strict=True):
        start, end = corner["start_m"], corner["end_m"]
        overlapping = [
            chunk for chunk in chunks if chunk[0].distance_m < end and chunk[-1].distance_m > start
        ]
        if len(overlapping) != 1 or not _covered(overlapping[0], start, end):
            result["skipped_laps"].append(lap)
            continue
        kinds = {
            kind
            for item in observations
            if start <= item["start_m"] < end
            for kind in item["types"]
        }
        result["passes"].append(
            {
                "lap": lap,
                "status": status,
                "incomplete": not completed,
                "carry_from": carry,
                "invalidation": _invalidation(rows, invalid, start, end),
                "events": sorted(kinds),
            }
        )
