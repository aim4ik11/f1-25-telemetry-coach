"""FR-19. Synthetic checks for segment time measurements."""

import pytest

from telemetry_coach.segments import measure


def point(distance_m: int, delta_ms: float, speed: float | None = 72, reference: float = 90):
    return {
        "distance_m": distance_m,
        "delta_ms": delta_ms,
        "a": {} if speed is None else {"speed_kmh": speed},
        "b": {"speed_kmh": reference},
    }


@pytest.mark.parametrize(
    ("speed", "reference", "expected_s"), [(72, 90, 1.0), (90, 72, -1.0), (90, 90, 0.0)]
)
def test_constant_speed_over_100_metres(speed: float, reference: float, expected_s: float):
    points = [
        point(distance, 200 + expected_s * 10 * (distance - 10), speed, reference)
        for distance in range(10, 111)
    ]

    result = measure(points, 10, 110)

    assert result["elapsed_delta_s"] == pytest.approx(expected_s)
    assert result["speed_delta_s"] == pytest.approx(expected_s)


def test_elapsed_uses_boundary_delta_and_integral_uses_left_metres():
    points = [
        point(9, -900, 3.6),
        point(10, 100),
        point(11, 130, 120),
        point(12, 160, 3.6),
        point(13, 900, 3.6),
    ]

    result = measure(points, 10, 12)

    assert result["elapsed_delta_s"] == pytest.approx(0.060)
    assert result["speed_delta_s"] == pytest.approx(0.0, abs=1e-12)


@pytest.mark.parametrize("distances", [(11, 12), (10, 12), (10, 11)])
def test_missing_metre_invalidates_both_measurements(distances: tuple[int, ...]):
    result = measure([point(distance, 10 * distance) for distance in distances], 10, 12)

    assert result["elapsed_delta_s"] is None
    assert result["speed_delta_s"] is None


@pytest.mark.parametrize(("speed", "reference"), [(None, 90), (0, 90), (72, -1)])
def test_unusable_speed_preserves_elapsed_delta(speed: float | None, reference: float):
    points = [point(10, 100), point(11, 120, speed, reference), point(12, 150)]

    result = measure(points, 10, 12)

    assert result["elapsed_delta_s"] == pytest.approx(0.050)
    assert result["speed_delta_s"] is None


def test_reversed_segment_is_rejected():
    with pytest.raises(ValueError):
        measure([point(10, 100), point(11, 120)], 11, 10)
