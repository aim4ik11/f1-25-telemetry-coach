"""Synthetic reference comparisons for the corner coaching rules in §16.4–16.5."""

from time import perf_counter
from typing import Any

import pytest

from telemetry_coach.coaching import calibrate_slip, coach


def corner_trace(
    *,
    brake_onset: int = 20,
    throttle_onset: int = 70,
    min_speed: int = 80,
    peak_steer: float = -0.25,
    gear: int = 3,
    front_slip: float = 0.02,
) -> list[dict[str, int | float]]:
    return [
        {
            "speed_kmh": min_speed + abs(50 - metre),
            "brake": 0.7 if brake_onset <= metre < 45 else 0.0,
            "throttle": 0.8 if metre >= throttle_onset else 0.2,
            "steer": peak_steer if 55 <= metre <= 65 else -0.2,
            "gear": gear,
            "lateral_g": 1.8,
            "slip_angle_fl_rad": front_slip,
            "slip_angle_fr_rad": -front_slip,
        }
        for metre in range(101)
    ]


def comparison(
    *,
    lap: list[dict[str, int | float]] | None = None,
    loss_s: float | None = 0.2,
    count: int = 1,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    target = corner_trace() if lap is None else lap
    reference = corner_trace()
    points = []
    corners = []
    for index in range(count):
        start = index * 200
        corners.append(
            {
                "id": index + 1,
                "start_m": start,
                "apex_m": start + 50,
                "end_m": start + 100,
                "elapsed_delta_s": loss_s,
                "speed_delta_s": loss_s,
            }
        )
        points.extend(
            {"distance_m": start + metre, "a": a.copy(), "b": b.copy()}
            for metre, (a, b) in enumerate(zip(target, reference, strict=True))
        )
    return points, corners


@pytest.mark.parametrize(
    ("changes", "code", "fact"),
    [
        ({"brake_onset": 30, "min_speed": 75}, "late_brake", ("brake_onset_delta_m", 10)),
        ({"brake_onset": 10, "min_speed": 81}, "early_brake", ("brake_onset_delta_m", -10)),
        (
            {"throttle_onset": 53, "peak_steer": -0.45},
            "early_throttle",
            ("throttle_onset_delta_m", -17),
        ),
        ({"throttle_onset": 81}, "late_throttle", ("throttle_onset_delta_m", 11)),
        ({"min_speed": 74}, "low_apex_speed", ("min_speed_delta_kmh", -6)),
        ({"peak_steer": -0.45}, "excess_steer", ("peak_abs_steer_delta", 0.2)),
        ({"gear": 4}, "wrong_gear", ("gear_a", 4)),
        ({"front_slip": 0.24}, "unstable", ("front_slip_share_a", 1.0)),
    ],
)
def test_individual_rule_reports_code_and_measured_evidence(
    changes: dict[str, Any], code: str, fact: tuple[str, float]
) -> None:
    points, corners = comparison(lap=corner_trace(**changes))
    [result] = coach(points, corners, "push", True, slip_threshold_rad=0.14)

    assert result["code"] == code
    assert result["reason"] is None
    assert isinstance(result["advice"], str)
    assert any(character.isdigit() for character in result["advice"])
    key, value = fact
    assert result["facts"][key] == pytest.approx(value)


@pytest.mark.parametrize("loss_s", [-0.8, 0.0, 0.05])
def test_loss_threshold_overrides_other_signals(loss_s: float) -> None:
    points, corners = comparison(lap=corner_trace(brake_onset=30, min_speed=75), loss_s=loss_s)

    [result] = coach(points, corners, "push", True)

    assert result["code"] == "no_significant_loss"
    assert result["facts"]["brake_onset_delta_m"] == 10


@pytest.mark.parametrize(
    ("elapsed_s", "integral_s", "code"),
    [(0.05, 0.18, "no_significant_loss"), (0.18, -0.02, "late_throttle")],
)
def test_classification_uses_elapsed_boundary_time_when_estimates_disagree(
    elapsed_s: float, integral_s: float, code: str
) -> None:
    points, corners = comparison(lap=corner_trace(throttle_onset=81), loss_s=elapsed_s)
    corners[0]["speed_delta_s"] = integral_s

    [result] = coach(points, corners, "push", True)

    assert result["code"] == code
    assert result["facts"]["elapsed_delta_s"] == elapsed_s


def test_brake_onset_requires_more_than_five_metres_to_trigger() -> None:
    points, corners = comparison(lap=corner_trace(brake_onset=25, min_speed=78))

    [result] = coach(points, corners, "push", True)

    assert result["code"] is None
    assert result["advice"] is None
    assert result["reason"] == "no_matching_rule"
    assert result["facts"]["brake_onset_delta_m"] == 5


def test_pedal_values_equal_to_activation_thresholds_are_not_onsets() -> None:
    lap = corner_trace(brake_onset=30, throttle_onset=81, min_speed=75)
    for channels in lap[20:30]:
        channels["brake"] = 0.2
    for channels in lap[70:81]:
        channels["throttle"] = 0.5

    [result] = coach(*comparison(lap=lap), "push", True)

    assert result["facts"]["brake_onset_delta_m"] == 10
    assert result["facts"]["throttle_onset_delta_m"] == 11


def test_candidate_priority_retains_secondary_signal() -> None:
    points, corners = comparison(lap=corner_trace(throttle_onset=81, gear=4))

    [result] = coach(points, corners, "push", True)

    assert result["code"] == "late_throttle"
    assert result["secondary"] == ["wrong_gear"]
    assert isinstance(result["advice"], str)
    assert "gear" not in result["advice"].lower()
    assert result["facts"]["gear_a"] == 4


def test_conflicting_pedal_signals_abstain_with_both_candidates() -> None:
    points, corners = comparison(
        lap=corner_trace(brake_onset=30, min_speed=76, throttle_onset=53, peak_steer=-0.45)
    )

    [result] = coach(points, corners, "push", True)

    assert result["code"] is None
    assert result["advice"] is None
    assert result["reason"] == "ambiguous_evidence"
    assert {"late_brake", "early_throttle"} <= set(result["secondary"])
    assert result["facts"]["brake_onset_delta_m"] == 10
    assert result["facts"]["throttle_onset_delta_m"] == -17


@pytest.mark.parametrize("goal", ["unknown", "race_pace", "tyre_management", "energy_management"])
def test_same_telemetry_retains_measurements_without_strategic_advice(goal: str) -> None:
    points, corners = comparison(lap=corner_trace(throttle_onset=81))
    [push] = coach(points, corners, "push", True)
    [strategy] = coach(points, corners, goal, True)

    assert push["code"] == "late_throttle"
    assert strategy["code"] is None
    assert strategy["advice"] is None
    assert strategy["reason"]
    assert strategy["facts"] == push["facts"]


def test_ineligible_reference_retains_measurements_without_advice() -> None:
    points, corners = comparison(lap=corner_trace(throttle_onset=81))
    [eligible] = coach(points, corners, "push", True)
    [ineligible] = coach(points, corners, "push", False)

    assert ineligible["code"] is None
    assert ineligible["advice"] is None
    assert ineligible["reason"] == "ineligible_reference"
    assert ineligible["facts"] == eligible["facts"]


@pytest.mark.parametrize(
    "invalid_input", ["missing_point", "missing_speed", "zero_speed", "no_time"]
)
def test_insufficient_data_cannot_produce_a_class(invalid_input: str) -> None:
    points, corners = comparison(lap=corner_trace(throttle_onset=81))
    if invalid_input == "missing_point":
        points.pop(45)
    elif invalid_input == "missing_speed":
        points[45]["a"].pop("speed_kmh")
    elif invalid_input == "zero_speed":
        points[45]["a"]["speed_kmh"] = 0
    else:
        corners[0].update(elapsed_delta_s=None, speed_delta_s=None)

    [result] = coach(points, corners, "push", True)

    assert result["code"] is None
    assert result["advice"] is None
    assert result["reason"] == "insufficient_data"
    if invalid_input != "no_time":
        assert "min_speed_delta_kmh" not in result["facts"]


def test_absent_optional_channel_is_not_fabricated() -> None:
    lap = corner_trace(throttle_onset=81)
    for channels in lap:
        channels.pop("slip_angle_fr_rad")
        channels.pop("slip_angle_fl_rad")

    [result] = coach(*comparison(lap=lap), "push", True)

    assert result["code"] == "late_throttle"
    assert "front_slip_share_a" not in result["facts"]


def test_missing_apex_gear_does_not_create_wrong_gear_evidence() -> None:
    lap = corner_trace(gear=4)
    lap[50].pop("gear")

    [result] = coach(*comparison(lap=lap), "push", True)

    assert result["code"] is None
    assert result["advice"] is None
    assert "wrong_gear" not in result["secondary"]
    assert "gear_a" not in result["facts"]


def test_front_slip_calibration_uses_nearest_rank_for_complete_moving_rows() -> None:
    rows = [
        {"speed_kmh": 100, "slip_angle_fl_rad": index / 1000, "slip_angle_fr_rad": -index / 500}
        for index in range(100, 0, -1)
    ]
    unusable = [
        {"speed_kmh": 0, "slip_angle_fl_rad": 1.0, "slip_angle_fr_rad": 1.0},
        {"slip_angle_fl_rad": 1.0, "slip_angle_fr_rad": 1.0},
        {"speed_kmh": 100, "slip_angle_fl_rad": 1.0},
    ]

    assert calibrate_slip(rows[1:] + unusable) is None
    assert calibrate_slip(rows + unusable) == pytest.approx((0.090 + 0.180) / 2)
    assert calibrate_slip(list(reversed(rows))) == calibrate_slip(rows)


def test_front_slip_share_and_unstable_require_calibration() -> None:
    points, corners = comparison(lap=corner_trace(front_slip=0.24))

    [uncalibrated] = coach(points, corners, "push", True)
    [calibrated] = coach(points, corners, "push", True, slip_threshold_rad=0.18)
    [higher_threshold] = coach(points, corners, "push", True, slip_threshold_rad=0.25)

    assert uncalibrated["code"] is None
    assert uncalibrated["advice"] is None
    assert "front_slip_share_a" not in uncalibrated["facts"]
    assert calibrated["code"] == "unstable"
    assert calibrated["facts"]["front_slip_threshold_rad"] == pytest.approx(0.18)
    assert calibrated["facts"]["front_slip_share_a"] == 1
    assert calibrated["facts"]["front_slip_share_b"] == 0
    assert higher_threshold["code"] is None
    assert higher_threshold["facts"]["front_slip_share_a"] == 0


def test_early_throttle_can_use_local_slip_growth_without_calibration() -> None:
    lap = corner_trace(throttle_onset=53)
    for channels in lap[55:60]:
        channels["slip_angle_fl_rad"] = 0.1
        channels["slip_angle_fr_rad"] = -0.1

    [result] = coach(*comparison(lap=lap), "push", True)

    assert result["code"] == "early_throttle"
    assert result["facts"]["post_throttle_slip_growth_rad_a"] == pytest.approx(0.08)
    assert "front_slip_share_a" not in result["facts"]


@pytest.mark.parametrize(
    ("pedal", "boundary", "end", "flag", "delta"),
    [
        ("brake", 0, 20, "brake_active_at_start", "brake_onset_delta_m"),
        ("throttle", 50, 70, "throttle_active_at_apex", "throttle_onset_delta_m"),
    ],
)
def test_pedal_already_active_at_boundary_is_not_an_observed_onset(
    pedal: str, boundary: int, end: int, flag: str, delta: str
) -> None:
    lap = corner_trace()
    for channels in lap[boundary:end]:
        channels[pedal] = 0.8

    [result] = coach(*comparison(lap=lap), "push", True)

    assert result["code"] is None
    assert result["reason"] == "no_matching_rule"
    assert result["facts"][f"{flag}_a"] == 1.0
    assert result["facts"][f"{flag}_b"] == 0.0
    assert delta not in result["facts"]


def test_twenty_corner_reports_are_deterministic_within_five_seconds() -> None:
    points, corners = comparison(lap=corner_trace(throttle_onset=81, gear=4), count=20)

    start = perf_counter()
    first = coach(points, corners, "push", True)
    duration = perf_counter() - start
    second = coach(points, corners, "push", True)

    assert len(first) == 20
    assert all(result["code"] == "late_throttle" for result in first)
    assert first == second
    assert duration <= 5, f"Synthetic corner computation took {duration:.3f} s"


def linked_comparison(
    deltas: tuple[float | None, ...],
    *,
    lap: list[dict[str, int | float]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    points, corners = comparison(lap=lap, count=len(deltas))
    for index, (corner, delta) in enumerate(zip(corners, deltas, strict=True)):
        for boundary in ("start_m", "apex_m", "end_m"):
            corner[boundary] -= index * 100
        corner["elapsed_delta_s"] = delta
    for index, point in enumerate(points):
        point["distance_m"] -= (index // 101) * 100
    return [point for index, point in enumerate(points) if index == 0 or index % 101], corners


@pytest.mark.parametrize(
    ("deltas", "expected_reason", "expected_total"),
    [
        ((0.103, -0.153), "no_matching_rule", -0.05),
        ((0.2, -0.15), "no_matching_rule", 0.05),
        ((0.2, -0.149), None, 0.051),
        ((0.2, None), "insufficient_data", None),
        ((0.2, -0.3, 0.2), None, 0.1),
    ],
)
def test_linked_corners_use_total_elapsed_delta(
    deltas: tuple[float | None, ...],
    expected_reason: str | None,
    expected_total: float | None,
) -> None:
    points, corners = linked_comparison(deltas, lap=corner_trace(throttle_onset=81, gear=4))
    results = coach(points, corners, "push", True)

    assert results == coach(points, corners, "push", True)
    first, second = results[:2]
    assert first["reason"] == expected_reason
    assert first["facts"]["elapsed_delta_s"] == deltas[0]
    assert first["facts"]["throttle_onset_delta_m"] == 11
    if expected_reason is None:
        assert first["code"] == "late_throttle"
        assert first["secondary"] == ["wrong_gear"]
    else:
        assert first["code"] is None
        assert first["advice"] is None
        assert first["secondary"] == []
        assert first["confidence"] == "none"
    assert second["code"] == ("no_significant_loss" if deltas[1] is not None else None)
    for result in results:
        facts = result["facts"]
        assert facts["linked_start_m"] == 0
        assert facts["linked_end_m"] == len(deltas) * 100
        if expected_total is None:
            assert "linked_elapsed_delta_s" not in facts
        else:
            assert facts["linked_elapsed_delta_s"] == pytest.approx(expected_total)


def test_linked_total_includes_ambiguous_and_unmatched_corners() -> None:
    lap = corner_trace(brake_onset=30, min_speed=76, throttle_onset=53, peak_steer=-0.45)
    points, corners = linked_comparison((0.2, 0.08, -0.3), lap=lap)
    for point in points[101:201]:
        point["a"] = point["b"].copy()

    first, second, third = coach(points, corners, "push", True)

    assert all(
        result["facts"]["linked_elapsed_delta_s"] == pytest.approx(-0.02)
        for result in (first, second, third)
    )
    assert first["reason"] == second["reason"] == "no_matching_rule"
    assert first["secondary"] == []
    assert first["confidence"] == "none"
    assert third["code"] == "no_significant_loss"


@pytest.mark.parametrize(
    ("goal", "eligible", "reason"),
    [
        ("race_pace", True, "strategic_goal"),
        ("push", False, "ineligible_reference"),
    ],
)
def test_linked_suppression_preserves_existing_advice_gate(
    goal: str, eligible: bool, reason: str
) -> None:
    points, corners = linked_comparison((0.103, -0.153), lap=corner_trace(throttle_onset=81))

    first, second = coach(points, corners, goal, eligible)

    assert first["reason"] == second["reason"] == reason
    assert first["advice"] is None
    assert first["facts"]["elapsed_delta_s"] == 0.103
    for result in (first, second):
        assert result["facts"]["linked_elapsed_delta_s"] == pytest.approx(-0.05)


def test_linked_total_is_available_when_speed_is_missing() -> None:
    points, corners = linked_comparison((0.2, -0.1), lap=corner_trace(throttle_onset=81))
    points[145]["b"].pop("speed_kmh")

    first, second = coach(points, corners, "push", True)

    for result in (first, second):
        assert result["reason"] == "insufficient_data"
        assert result["code"] is None
        assert result["advice"] is None
        assert result["facts"]["linked_elapsed_delta_s"] == pytest.approx(0.1)


@pytest.mark.parametrize(
    ("side", "metre", "value"),
    [
        ("a", 45, 3),
        ("b", 55, 4),
        ("a", 48, None),
        ("b", 52, 0),
        ("a", 49, 4.5),
    ],
)
def test_wrong_gear_requires_both_laps_stable_across_full_apex_window(
    side: str, metre: int, value: float | None
) -> None:
    points, corners = comparison(lap=corner_trace(throttle_onset=81, gear=4))
    if value is None:
        points[metre][side].pop("gear")
    else:
        points[metre][side]["gear"] = value

    [result] = coach(points, corners, "push", True)

    assert result["code"] == "late_throttle"
    assert "wrong_gear" not in result["secondary"]
    assert result["facts"]["gear_a"] == 4
    assert result["facts"]["gear_b"] == 3


def test_wrong_gear_requires_apex_window_inside_corner() -> None:
    points, corners = comparison(lap=corner_trace(gear=4))
    corners[0]["apex_m"] = 4

    [result] = coach(points, corners, "push", True)

    assert result["code"] is None
    assert result["reason"] == "no_matching_rule"
    assert result["facts"]["gear_a"] == 4
    assert result["facts"]["gear_b"] == 3
