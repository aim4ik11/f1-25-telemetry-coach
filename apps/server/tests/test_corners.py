"""FR-19/25. Synthetic checks for draft corner definitions and measurements."""

from pathlib import Path

import pytest

from telemetry_coach.comparison import compare
from telemetry_coach.segments import corner_metrics
from telemetry_coach.store import Store


def monza_points() -> list[dict]:
    return [
        {
            "distance_m": distance,
            "delta_ms": 600 + 10 * (distance - 780),
            "a": {"speed_kmh": 72},
            "b": {"speed_kmh": 90},
        }
        for distance in range(780, 961)
    ]


@pytest.mark.parametrize(
    ("track_id", "length_m", "count"),
    [
        (11, 5798, 11),
        (3, 5408, 15),
        (7, 5890, 18),
        (10, 7007, 19),
        (16, 4294, 15),
        (6, 4371, 14),
    ],
)
def test_catalogue_defines_ordered_nonoverlapping_corners(
    track_id: int, length_m: int, count: int
) -> None:
    corners = corner_metrics(track_id, length_m, monza_points())

    assert [corner["id"] for corner in corners] == list(range(1, count + 1))
    previous_end = 0
    for corner in corners:
        start, apex, end = (corner[key] for key in ("start_m", "apex_m", "end_m"))
        assert previous_end <= start < apex < end <= length_m
        previous_end = end


def test_unmatched_catalogues_and_empty_comparison_return_no_corners() -> None:
    assert corner_metrics(99, 5798, monza_points()) == []
    assert corner_metrics(11, 5800, monza_points()) == []
    assert corner_metrics(11, 5798, []) == []


def test_corner_deltas_use_local_boundaries_and_report_both_apex_speeds() -> None:
    first, second, *_ = corner_metrics(11, 5798, monza_points())

    assert (first["start_m"], first["apex_m"], first["end_m"]) == (780, 934, 960)
    assert first["elapsed_delta_s"] == pytest.approx(1.8)
    assert first["speed_delta_s"] == pytest.approx(1.8)
    assert first["apex_speed_a_kmh"] == 72
    assert first["apex_speed_b_kmh"] == 90
    for key in ("elapsed_delta_s", "speed_delta_s", "apex_speed_a_kmh", "apex_speed_b_kmh"):
        assert second[key] is None


@pytest.mark.parametrize("speed_kmh", [None, 0])
def test_unusable_apex_speed_preserves_elapsed_and_other_lap(speed_kmh: int | None) -> None:
    points = monza_points()
    at_apex = next(point for point in points if point["distance_m"] == 934)
    at_apex["a"] = {} if speed_kmh is None else {"speed_kmh": speed_kmh}

    first, *_ = corner_metrics(11, 5798, points)

    assert first["elapsed_delta_s"] == pytest.approx(1.8)
    assert first["speed_delta_s"] is None
    assert first["apex_speed_a_kmh"] == speed_kmh
    assert first["apex_speed_b_kmh"] == 90


def store_corner_lap(
    store: Store,
    sid: int,
    lap: int,
    speed_kmh: int,
    ms_per_m: int,
    interruption: str | None = None,
    *,
    sub_metre_gap_ms: int | None = None,
    length_m: int = 5798,
) -> None:
    started_s = lap * 300
    samples = []

    def add_sample(distance: int | float, elapsed_ms: int, speed: int | None) -> None:
        sample = {
            "lap": lap,
            "distance_m": distance,
            "session_time_s": started_s + elapsed_ms / 1000,
            "current_lap_ms": elapsed_ms,
        }
        if speed is not None:
            sample["speed_kmh"] = speed
        samples.append(sample)

    delay_ms = 0
    for distance in range(0, length_m + 1, 2):
        add_sample(distance, distance * ms_per_m + delay_ms, speed_kmh)
        if sub_metre_gap_ms is not None and distance == 800:
            add_sample(800.1, 800 * ms_per_m + 5, speed_kmh)
            add_sample(800.9, 800 * ms_per_m + 5 + sub_metre_gap_ms, speed_kmh)
            delay_ms = sub_metre_gap_ms
        if interruption and distance == 800:
            if interruption == "reverse":
                add_sample(798, 800 * ms_per_m + 20, speed_kmh)
            else:
                stopped_speed = {"stop": 0, "missing_speed": None, "stale_speed": speed_kmh}
                add_sample(800, 800 * ms_per_m + 20, stopped_speed[interruption])
            delay_ms = 40
    if length_m % 2:
        add_sample(length_m, length_m * ms_per_m + delay_ms, speed_kmh)
    for index in range(0, len(samples), 10):
        store.append(sid, lap, 0, samples[index : index + 10])
    finish_ms = length_m * ms_per_m + delay_ms
    store.finish_lap(sid, lap, 0, started_s + finish_ms / 1000, finish_ms, [], {})


def start_monza_session(store: Store, *, track_id: int = 11, length_m: int = 5798) -> int:
    return store.start(
        "1",
        "Driver",
        20,
        {
            "track_id": track_id,
            "track_length_m": length_m,
            "device": "wheel",
            "session_type": 5,
            "goal": "push",
            "role": "player",
            "formula": 0,
            "team_id": 2,
            "compound": 16,
            "visual_compound": 16,
            "game_year": 25,
            "game_major": 1,
            "game_minor": 0,
            "packet_format": 2025,
            "traction_control": 0,
            "anti_lock_brakes": 0,
            "steering_assist": 0,
            "braking_assist": 0,
            "gearbox_assist": 0,
            "pit_assist": 0,
            "pit_release_assist": 0,
            "ers_assist": 0,
            "drs_assist": 0,
            "dynamic_racing_line": 0,
        },
    )


def test_compare_returns_repeatable_metrics_and_empty_without_reference(tmp_path: Path) -> None:
    with Store(tmp_path / "sessions.sqlite") as store:
        sid = start_monza_session(store)
        store_corner_lap(store, sid, 1, 90, 40)
        store_corner_lap(store, sid, 2, 72, 50)
        assert compare(store, sid, 1)["corners"] == []
        result = compare(store, sid, 2)
        assert result == compare(store, sid, 2)
        assert result["eligible"] is True
        first = result["corners"][0].copy()
        report = first.pop("coaching")
        assert report["facts"]["elapsed_delta_s"] == pytest.approx(1.8)
        assert first == {
            "id": 1,
            "start_m": 780,
            "apex_m": 934,
            "end_m": 960,
            "elapsed_delta_s": pytest.approx(1.8),
            "speed_delta_s": pytest.approx(1.8),
            "apex_speed_a_kmh": 72,
            "apex_speed_b_kmh": 90,
        }


@pytest.mark.parametrize("interruption", ["stop", "missing_speed", "stale_speed", "reverse"])
def test_raw_motion_interruption_suppresses_corner_estimate(
    tmp_path: Path, interruption: str
) -> None:
    with Store(tmp_path / "sessions.sqlite") as store:
        sid = start_monza_session(store)
        store_corner_lap(store, sid, 1, 90, 40)
        store_corner_lap(store, sid, 2, 72, 50, interruption)
        result = compare(store, sid, 2)

    first, second, *_ = result["corners"]
    assert first["elapsed_delta_s"] == pytest.approx(1.84)
    assert first["speed_delta_s"] is None
    assert second["speed_delta_s"] == pytest.approx(1.7)
    assert result["eligible"] is False
    assert any(
        "stop" in reason.lower() or "revers" in reason.lower() for reason in result["reasons"]
    )


@pytest.mark.parametrize("gap_ms", [40, 160])
def test_sub_metre_raw_gap_is_not_hidden_by_complete_grid(tmp_path: Path, gap_ms: int) -> None:
    with Store(tmp_path / "sessions.sqlite") as store:
        sid = start_monza_session(store)
        store_corner_lap(store, sid, 1, 80, 45)
        store_corner_lap(store, sid, 2, 90, 40, sub_metre_gap_ms=gap_ms)
        result = compare(store, sid, 2)
        blind = compare(store, sid, 2, blind=True)

    for comparison in (result, blind):
        assert comparison["eligible"] is True
        points = {point["distance_m"]: point for point in comparison["points"]}
        assert points[800].get("break_before", False) is False
        assert points[801].get("break_before", False) is (gap_ms == 160)
        assert points[802].get("break_before", False) is False
        breaks = [p["distance_m"] for p in points.values() if p.get("break_before")]
        assert breaks == ([801] if gap_ms == 160 else [])

    first, second, *_ = result["corners"]
    metres = {
        point["distance_m"] for point in result["points"] if 780 <= point["distance_m"] <= 960
    }
    assert metres == set(range(780, 961))
    assert result["eligible"] is True
    assert second["elapsed_delta_s"] == pytest.approx(-0.85)
    assert second["coaching"]["code"] == "no_significant_loss"
    if gap_ms == 160:
        assert first["elapsed_delta_s"] is None
        assert first["speed_delta_s"] is None
        assert first["coaching"]["code"] is None
        assert first["coaching"]["reason"] == "insufficient_data"
    else:
        assert first["elapsed_delta_s"] == pytest.approx(-0.86)
        assert first["speed_delta_s"] == pytest.approx(-0.9)
        assert first["coaching"]["code"] == "no_significant_loss"


@pytest.mark.parametrize(
    ("track_id", "length_m", "count", "linked"),
    [(10, 7007, 19, (2, 3, 4)), (16, 4294, 15, (1, 2, 3)), (6, 4371, 14, (1, 2))],
)
def test_experiment_catalogues_compare_and_annotations(
    tmp_path: Path, track_id: int, length_m: int, count: int, linked: tuple[int, ...]
) -> None:
    from telemetry_coach.annotations import annotations

    path = tmp_path / "sessions.sqlite"
    with Store(path) as store:
        sid = start_monza_session(store, track_id=track_id, length_m=length_m)
        store_corner_lap(store, sid, 1, 90, 40, length_m=length_m)
        store_corner_lap(store, sid, 2, 72, 50, length_m=length_m)
        store.finish(sid, {"reason": "session_end"})
        result = compare(store, sid, 2)
        assert result == compare(store, sid, 2)
        assert result["eligible"] is True
        assert result["reference"] == {"session_id": sid, "number": 1}

    corners = result["corners"]
    assert [corner["id"] for corner in corners] == list(range(1, count + 1))
    for corner in corners:
        expected = (corner["end_m"] - corner["start_m"]) * 0.01
        assert corner["elapsed_delta_s"] == pytest.approx(expected)
        assert corner["speed_delta_s"] == pytest.approx(expected)
        assert corner["coaching"]["facts"]["elapsed_delta_s"] == pytest.approx(expected)
    for first, second in zip(linked, linked[1:], strict=False):
        assert corners[first - 1]["end_m"] == corners[second - 1]["start_m"]

    for wrong_length in (length_m - 1, length_m + 1):
        assert corner_metrics(track_id, wrong_length, result["points"]) == []

    blind = annotations(path, sid, 2)
    assert blind["track_id"] == track_id
    assert blind["reference"] == result["reference"]
    assert blind["corners"] == [
        {key: value for key, value in corner.items() if key != "coaching"} for corner in corners
    ]
    label = {"corner_id": linked[-1], "code": "uncertain", "note": "Synthetic review"}
    assert annotations(path, sid, 2, {"dataset": blind["dataset"], **label}) == {"labels": [label]}
    assert annotations(path, sid, 2)["labels"] == [label]
