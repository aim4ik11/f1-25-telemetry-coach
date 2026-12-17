"""Deterministic, distance-aligned corner coaching rules."""

from math import ceil, isclose, isfinite
from typing import Any

_LOSS_S = 0.05
_PEDAL_M = 5
_APEX_GEAR_WINDOW_M = 5
_SIMILAR_SPEED_KMH = 3
_STEER_DELTA = 0.08
_SLIP_CALIBRATION_MIN_ROWS = 100
_SLIP_CALIBRATION_PERCENTILE = 0.90
_SLIP_GROWTH_RAD = 0.03
_INSTABILITY_SPEED_KMH = 10
_INSTABILITY_SLIP_SHARE = 0.25
_INSTABILITY_SLIP_SHARE_DELTA = 0.15
_EARLY_WINDOW_M = 10

# Rule codes are localization keys. Advice describes whole-corner timing separately.
_ADVICE = {
    "late_brake": (
        "Brake started {brake_onset_delta_m:.0f} m later and minimum speed was "
        "{min_speed_delta_kmh:+.1f} km/h versus the reference. Try moving your brake "
        "marker toward the reference and compare your minimum speed."
    ),
    "early_brake": (
        "Brake started {brake_onset_delta_m:+.0f} m relative to the reference and minimum "
        "speed was {min_speed_delta_kmh:+.1f} km/h. Move your brake marker a little later "
        "if you can still hold your line."
    ),
    "early_throttle": (
        "Throttle rose {throttle_onset_delta_m:+.0f} m relative to the reference, followed "
        "by {exit_change}. Try feeding in throttle more gradually as you unwind the wheel."
    ),
    "late_throttle": (
        "Throttle rose {throttle_onset_delta_m:.0f} m later at a similar minimum speed "
        "({min_speed_delta_kmh:+.1f} km/h). Try picking up throttle closer to the reference "
        "point once the car is settled."
    ),
    "low_apex_speed": (
        "Minimum speed was {min_speed_delta_kmh:+.1f} km/h with similar pedal timing. "
        "Try a smoother brake release and compare minimum speed while holding your line."
    ),
    "excess_steer": (
        "Peak steering input was {peak_abs_steer_delta:+.2f} on the normalized scale at "
        "a similar minimum speed. Compare your line with the reference and try a smoother "
        "steering input."
    ),
    "wrong_gear": (
        "You used gear {gear_a:.0f} at the apex, versus {gear_b:.0f} on the reference. "
        "Try the reference gear if it suits your engine speed and compare the exit."
    ),
    "unstable": (
        "Front slip exceeded {front_slip_threshold_rad:.2f} rad over {front_slip_share_a:.0%} "
        "of the corner, versus {front_slip_share_b:.0%} on the reference. Review that section "
        "and try a smoother pedal or steering input."
    ),
    "no_significant_loss": "Measured corner time difference was {elapsed_delta_s:+.3f} s.",
}


def _number(value: object) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(value):
        return float(value)
    return None


def _series(rows: list[dict[str, Any]], key: str) -> list[float] | None:
    values = []
    for row in rows:
        number = _number(row.get(key))
        if number is None:
            return None
        values.append(number)
    return values


def _front(values: list[float | None], threshold: float) -> int | None:
    if not values or values[0] is None or values[0] > threshold:
        return None
    for index, value in enumerate(values[1:], 1):
        if value is None:
            return None
        if value > threshold:
            return index
    return None


def _front_slip(row: dict[str, Any]) -> float | None:
    left = _number(row.get("slip_angle_fl_rad"))
    right = _number(row.get("slip_angle_fr_rad"))
    if left is not None and right is not None:
        return abs(left) / 2 + abs(right) / 2
    return None


def calibrate_slip(rows: list[dict[str, Any]]) -> float | None:
    """Measure the nearest-rank 90th percentile on a valid reference lap."""
    angles = []
    for row in rows:
        speed = _number(row.get("speed_kmh"))
        angle = _front_slip(row)
        if speed is not None and speed > 0 and angle is not None:
            angles.append(angle)
    if len(angles) < _SLIP_CALIBRATION_MIN_ROWS:
        return None
    angles.sort()
    return angles[ceil(_SLIP_CALIBRATION_PERCENTILE * len(angles)) - 1]


def _growth(values: list[float] | None, front: int) -> float | None:
    if values is None:
        return None
    before = values[max(0, front - _EARLY_WINDOW_M) : front]
    after = values[front + 1 : front + _EARLY_WINDOW_M + 1]
    return max(after) - max(before) if before and after else None


def _features(
    rows: list[dict[str, Any]], start: int, apex: int, slip_threshold_rad: float | None
) -> dict[str, float]:
    features: dict[str, float] = {}
    speed = _series(rows, "speed_kmh")
    if speed is not None and min(speed) > 0:
        speed_min = min(speed)
        features["min_speed_kmh"] = speed_min
        features["min_speed_m"] = start + speed.index(speed_min)
    gear = _number(rows[apex].get("gear"))
    if gear is not None and gear > 0 and gear.is_integer():
        features["gear"] = gear
    for channel, feature in (
        ("brake", "peak_brake"),
        ("steer", "peak_abs_steer"),
        ("lateral_g", "peak_abs_lateral_g"),
    ):
        series = _series(rows, channel)
        if series is not None:
            features[feature] = max(map(abs, series))
    for channel, threshold, begin, boundary in (
        ("brake", 0.2, 0, "start"),
        ("throttle", 0.5, apex, "apex"),
    ):
        pedal = [_number(row.get(channel)) for row in rows[begin:]]
        if pedal[0] is not None:
            features[f"{channel}_active_at_{boundary}"] = float(pedal[0] > threshold)
        index = _front(pedal, threshold)
        if index is not None:
            features[f"{channel}_onset_m"] = start + begin + index

    angles = [_front_slip(row) for row in rows]
    slip = [angle for angle in angles if angle is not None]
    complete_slip = len(slip) == len(rows)
    if complete_slip and slip_threshold_rad is not None:
        features["front_slip_share"] = sum(angle > slip_threshold_rad for angle in slip) / len(slip)
    throttle_m = features.get("throttle_onset_m")
    if throttle_m is not None:
        front = int(throttle_m) - start
        steer = _series(rows, "steer")
        for key, values in (
            ("post_throttle_steer_growth", None if steer is None else list(map(abs, steer))),
            ("post_throttle_slip_growth_rad", slip if complete_slip else None),
        ):
            growth = _growth(values, front)
            if growth is not None:
                features[key] = growth
    return features


def _facts(target: dict[str, float], reference: dict[str, float]) -> dict[str, float]:
    facts = {}
    for side, features in (("a", target), ("b", reference)):
        for name, value in features.items():
            if name.endswith(("_m", "_kmh")):
                feature, unit = name.rsplit("_", 1)
                facts[f"{feature}_{side}_{unit}"] = value
            else:
                facts[f"{name}_{side}"] = value
    for name in (
        "brake_onset_m",
        "throttle_onset_m",
        "min_speed_kmh",
        "peak_abs_steer",
        "peak_brake",
        "peak_abs_lateral_g",
        "front_slip_share",
    ):
        if name in target and name in reference:
            delta, unit = name.rsplit("_", 1)
            key = f"{delta}_delta_{unit}" if unit in {"m", "kmh"} else f"{name}_delta"
            facts[key] = target[name] - reference[name]
    return facts


def _stable_apex_gear(rows: list[dict[str, Any]], apex: int, gear: float | None) -> bool:
    start = apex - _APEX_GEAR_WINDOW_M
    end = apex + _APEX_GEAR_WINDOW_M
    return (
        gear is not None
        and start >= 0
        and end < len(rows)
        and all(_number(row.get("gear")) == gear for row in rows[start : end + 1])
    )


def _matches(facts: dict[str, float], stable_apex_gears: bool) -> list[list[str]]:
    """Rank evidence by specificity. A tie within the leading group abstains."""
    brake = facts.get("brake_onset_delta_m")
    throttle = facts.get("throttle_onset_delta_m")
    speed = facts["min_speed_delta_kmh"]
    similar_speed = abs(speed) <= _SIMILAR_SPEED_KMH
    steer = facts.get("peak_abs_steer_delta")
    steer_growth = facts.get("post_throttle_steer_growth_a")
    slip_growth = facts.get("post_throttle_slip_growth_rad_a")
    exit_growth = (steer_growth is not None and steer_growth >= _STEER_DELTA) or (
        slip_growth is not None and slip_growth >= _SLIP_GROWTH_RAD
    )
    slip_share = facts.get("front_slip_share_a")
    slip_share_delta = facts.get("front_slip_share_delta")
    gear_a, gear_b = facts.get("gear_a"), facts.get("gear_b")
    pedal = [
        code
        for code, matched in (
            ("late_brake", brake is not None and brake > _PEDAL_M and speed < 0),
            ("early_brake", brake is not None and brake < -_PEDAL_M and speed >= 0),
            (
                "early_throttle",
                throttle is not None and throttle < 0 and exit_growth,
            ),
            ("late_throttle", throttle is not None and throttle > _PEDAL_M and similar_speed),
        )
        if matched
    ]
    apex_speed = (
        ["low_apex_speed"]
        if speed < -_SIMILAR_SPEED_KMH
        and brake is not None
        and abs(brake) <= _PEDAL_M
        and throttle is not None
        and abs(throttle) <= _PEDAL_M
        else []
    )
    observations = [
        code
        for code, matched in (
            ("excess_steer", steer is not None and steer >= _STEER_DELTA and similar_speed),
            ("wrong_gear", stable_apex_gears and gear_a != gear_b),
            (
                "unstable",
                abs(speed) <= _INSTABILITY_SPEED_KMH
                and slip_share is not None
                and slip_share >= _INSTABILITY_SLIP_SHARE
                and slip_share_delta is not None
                and slip_share_delta >= _INSTABILITY_SLIP_SHARE_DELTA,
            ),
        )
        if matched
    ]
    return [pedal, apex_speed, observations]


def coach(
    points: list[dict[str, Any]],
    corners: list[dict[str, int | float | None]],
    goal: str | None,
    eligible: bool,
    *,
    slip_threshold_rad: float | None = None,
) -> list[dict[str, Any]]:
    """Return one advisory result per corner in input order."""
    by_distance = {point["distance_m"]: point for point in points}
    threshold = _number(slip_threshold_rad)
    if threshold is not None and threshold < 0:
        threshold = None
    results = [_corner(by_distance, corner, goal, eligible, threshold) for corner in corners]
    group_start = 0
    for index in range(1, len(corners)):
        if not _linked(corners[index - 1], corners[index]):
            _apply_linked_loss(results[group_start:index], corners[group_start], corners[index - 1])
            group_start = index
    if corners:
        _apply_linked_loss(results[group_start:], corners[group_start], corners[-1])
    return results


def _linked(left: dict[str, int | float | None], right: dict[str, int | float | None]) -> bool:
    start, boundary, next_start, end = (
        left.get("start_m"),
        left.get("end_m"),
        right.get("start_m"),
        right.get("end_m"),
    )
    return (
        type(start) is int
        and type(boundary) is int
        and type(next_start) is int
        and type(end) is int
        and start < boundary == next_start < end
    )


def _apply_linked_loss(
    results: list[dict[str, Any]],
    first: dict[str, int | float | None],
    last: dict[str, int | float | None],
) -> None:
    if len(results) < 2:
        return
    classifiable = all(
        result["reason"] in {None, "no_matching_rule", "ambiguous_evidence"} for result in results
    )
    elapsed = [
        result["facts"]["elapsed_delta_s"]
        for result in results
        if "elapsed_delta_s" in result["facts"]
    ]
    total = sum(elapsed) if len(elapsed) == len(results) else None
    complete = classifiable and total is not None
    for result in results:
        facts = result["facts"]
        facts.update(linked_start_m=first["start_m"], linked_end_m=last["end_m"])
        if total is not None:
            facts["linked_elapsed_delta_s"] = total
            if complete and not _within_loss_threshold(total):
                continue
        if (
            result["code"] in {None, "no_significant_loss"}
            and result["reason"] != "ambiguous_evidence"
        ):
            continue
        result.update(
            code=None,
            advice=None,
            reason="no_matching_rule" if complete else "insufficient_data",
            secondary=[],
            confidence="none",
        )


def _corner(
    by_distance: dict[int, dict[str, Any]],
    corner: dict[str, int | float | None],
    goal: str | None,
    eligible: bool,
    slip_threshold_rad: float | None,
) -> dict[str, Any]:
    facts: dict[str, float] = {}
    result: dict[str, Any] = {
        "code": None,
        "advice": None,
        "reason": "insufficient_data",
        "facts": facts,
        "secondary": [],
        "confidence": "none",
    }
    elapsed = _number(corner.get("elapsed_delta_s"))
    if elapsed is not None:
        facts["elapsed_delta_s"] = elapsed
    start, apex, end = (corner.get(key) for key in ("start_m", "apex_m", "end_m"))
    stable_apex_gears = False
    if isinstance(start, int) and isinstance(apex, int) and isinstance(end, int):
        if start < apex < end:
            rows = [by_distance.get(distance) for distance in range(start, end + 1)]
            if all(row is not None for row in rows):
                target_rows, reference_rows = (
                    [row[side] for row in rows if row is not None] for side in ("a", "b")
                )
                apex_index = apex - start
                a = _features(target_rows, start, apex_index, slip_threshold_rad)
                b = _features(reference_rows, start, apex_index, slip_threshold_rad)
                stable_apex_gears = _stable_apex_gear(
                    target_rows, apex_index, a.get("gear")
                ) and _stable_apex_gear(reference_rows, apex_index, b.get("gear"))
                facts.update(_facts(a, b))
                if slip_threshold_rad is not None and (
                    "front_slip_share_a" in facts or "front_slip_share_b" in facts
                ):
                    facts["front_slip_threshold_rad"] = slip_threshold_rad
    if not eligible:
        result["reason"] = "ineligible_reference"
    elif goal not in {"push", "qualifying"}:
        result["reason"] = "strategic_goal"
    elif (
        elapsed is not None
        and "min_speed_delta_kmh" in facts
        and ("speed_delta_s" not in corner or corner["speed_delta_s"] is not None)
    ):
        _classify(result, facts, elapsed, stable_apex_gears)
    return result


def _within_loss_threshold(elapsed: float) -> bool:
    return elapsed <= _LOSS_S or isclose(elapsed, _LOSS_S, rel_tol=0, abs_tol=1e-12)


def _classify(
    result: dict[str, Any], facts: dict[str, float], elapsed: float, stable_apex_gears: bool
) -> None:
    if _within_loss_threshold(elapsed):
        result.update(
            code="no_significant_loss",
            advice=_ADVICE["no_significant_loss"].format_map(facts),
            reason=None,
            confidence="medium",
        )
        return
    groups = _matches(facts, stable_apex_gears)
    leading = next((group for group in groups if group), [])
    matches = [code for group in groups for code in group]
    if not leading:
        result["reason"] = "no_matching_rule"
        return
    if len(leading) > 1:
        result.update(reason="ambiguous_evidence", secondary=matches)
        return
    code = leading[0]
    advice_values: dict[str, str | float] = dict(facts)
    if code == "early_throttle":
        growth = facts.get("post_throttle_steer_growth_a")
        if growth is not None and growth >= _STEER_DELTA:
            advice_values["exit_change"] = f"a {growth:.2f} rise in normalized steering input"
        else:
            slip_growth = facts["post_throttle_slip_growth_rad_a"]
            advice_values["exit_change"] = f"a {slip_growth:.2f} rad rise in front slip"
    result.update(
        code=code,
        advice=(
            _ADVICE[code].format_map(advice_values)
            + f" Measured corner time difference was {elapsed:+.3f} s."
        ),
        reason=None,
        confidence="medium" if leading is groups[0] else "low",
        secondary=matches[1:],
    )
