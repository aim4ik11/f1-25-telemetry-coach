"""Summarize measured fuel and energy for one ordered attempt."""

from math import isfinite

from .protocol import Fields

_COUNTERS = ("ers_deployed_j", "ers_harvested_mguk_j", "ers_harvested_mguh_j")
_MAX_GAP_S = 0.15
_MAX_DISTANCE_GAP_M = 15


def _number(sample: Fields, key: str) -> float | None:
    value = sample.get(key)
    if isinstance(value, (int, float)) and isfinite(value):
        return float(value)
    return None


def _continuous(before: Fields, after: Fields) -> bool:
    for key in ("lap", "_revision", "session_uid"):
        if before.get(key) != after.get(key):
            return False
    start, end = _number(before, "session_time_s"), _number(after, "session_time_s")
    if start is None or end is None or not 0 < end - start < _MAX_GAP_S:
        return False
    old_frame, new_frame = _number(before, "overall_frame"), _number(after, "overall_frame")
    if old_frame is not None and new_frame is not None and new_frame <= old_frame:
        return False
    old_distance, new_distance = _number(before, "distance_m"), _number(after, "distance_m")
    return (
        old_distance is None
        or new_distance is None
        or abs(new_distance - old_distance) <= _MAX_DISTANCE_GAP_M
    )


def summary(samples: list[Fields]) -> dict[str, object]:
    """Return observed endpoints and sums over adjacent usable counter readings.

    A partial sum can be present with counters_complete false. A null sum
    indicates that no interval could be measured for that counter.
    """
    starts: dict[str, float] = {}
    ends: dict[str, float] = {}
    totals: dict[str, float | None] = dict.fromkeys(_COUNTERS)
    modes: set[int] = set()
    previous_row: Fields | None = None
    previous_status: Fields | None = None
    complete = True
    charge_count = 0

    for sample in samples:
        if previous_row is not None and not _continuous(previous_row, sample):
            complete = False
            previous_status = None
        previous_row = sample
        if sample.get("status_skipped") == 1:
            continue
        for key in ("fuel_kg", "ers_j"):
            reading = _number(sample, key)
            if reading is not None:
                starts.setdefault(key, reading)
                ends[key] = reading
                if key == "ers_j":
                    charge_count += 1
        mode = sample.get("ers_mode")
        if isinstance(mode, int):
            modes.add(mode)
        current = [_number(sample, key) for key in _COUNTERS]
        if any(value is None or value < 0 for value in current):
            complete = False
        if previous_status is not None:
            previous = [_number(previous_status, key) for key in _COUNTERS]
            deltas = [
                end - start
                if start is not None and end is not None and min(start, end) >= 0
                else None
                for start, end in zip(previous, current, strict=True)
            ]
            if not _continuous(previous_status, sample) or any(
                delta is not None and delta < 0 for delta in deltas
            ):
                complete = False
            else:
                for key, delta in zip(_COUNTERS, deltas, strict=True):
                    if delta is not None:
                        totals[key] = (totals[key] or 0.0) + delta
        previous_status = sample

    charge_start, charge_end = starts.get("ers_j"), ends.get("ers_j")
    return {
        "fuel_start_kg": starts.get("fuel_kg"),
        "fuel_end_kg": ends.get("fuel_kg"),
        "ers_start_j": charge_start,
        "ers_end_j": charge_end,
        "ers_change_j": ends["ers_j"] - starts["ers_j"] if charge_count >= 2 else None,
        "ers_modes": sorted(modes),
        "counters_complete": complete and all(total is not None for total in totals.values()),
        **totals,
    }
