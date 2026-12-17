"""Controlled 20 Hz laps for the single-attempt observations in FR-20a."""

from pathlib import Path

import pytest

from telemetry_coach.driving import analyze
from telemetry_coach.protocol import Fields
from telemetry_coach.store import Store

WHEELS = ("rl", "rr", "fl", "fr")
WHEELSPIN = {"slip_ratio_rl": 0.35, "slip_ratio_rr": 0.37}
REAR_SLIDE = {"slip_angle_rl_rad": 0.3, "slip_angle_rr_rad": 0.32}
FRONT_SLIDE = {"slip_angle_fl_rad": 0.3, "slip_angle_fr_rad": 0.32}


def _rows(first: int = 0, count: int = 16, **signals: int | float) -> list[Fields]:
    return [
        {
            "distance_m": 100 + 2 * tick,
            "current_lap_ms": 2000 + 50 * tick,
            "session_time_s": 12 + tick / 20,
            "overall_frame": 900 + tick,
            "lap": 1,
            "lap_invalid": 0,
            "pit": 0,
            "speed_kmh": 144,
            "steer": 0,
            "lateral_g": 0,
            "longitudinal_g": 0.1,
            "throttle": 0.8,
            "brake": 0,
            **{f"slip_ratio_{wheel}": 0.02 for wheel in WHEELS},
            **{f"slip_angle_{wheel}_rad": 0.02 for wheel in WHEELS},
            **{f"surface_{wheel}": 0 for wheel in WHEELS},
            **signals,
        }
        for tick in range(first, first + count)
    ]


@pytest.mark.parametrize(
    ("expected", "signals"),
    [
        ("wheelspin", WHEELSPIN),
        ("oversteer", {"steer": 0.4, "lateral_g": 1.4, **REAR_SLIDE}),
        ("understeer", {"steer": 0.85, "lateral_g": 0.2, **FRONT_SLIDE}),
        ("countersteer", {"steer": -0.5, "lateral_g": 1.3, **REAR_SLIDE}),
        ("off_track", {f"surface_{wheel}": 7 for wheel in WHEELS}),
        (
            "traction_loss",
            {
                "throttle": 0.1,
                "lateral_g": 1.4,
                "steer": -0.5,
                "slip_angle_rl_rad": 0.45,
                "slip_angle_rr_rad": 0.47,
            },
        ),
    ],
)
def test_supported_observations_have_sample_bounds_and_evidence(
    expected: str, signals: dict[str, int | float]
) -> None:
    rows = _rows(count=4) + _rows(first=4, **signals) + _rows(first=20, count=4)
    report = analyze(rows)
    matching = [event for event in report["events"] if expected in event["types"]]
    assert len(matching) == 1
    (event,) = matching
    assert 108 <= event["start_m"] < event["end_m"] <= 140
    assert 2200 <= event["start_ms"] < event["end_ms"] <= 3000
    assert event["confidence"]
    assert event["facts"]
    assert all(isinstance(value, (int, float)) for value in event["facts"].values())
    assert event["caution"]
    assert analyze([row.copy() for row in rows]) == report


def test_related_wheelspin_and_correction_form_one_incident() -> None:
    report = analyze(_rows(steer=-0.5, lateral_g=1.3, **WHEELSPIN, **REAR_SLIDE))
    (event,) = report["events"]
    assert {"wheelspin", "oversteer", "countersteer", "traction_loss"} <= set(event["types"])
    assert "time_loss_ms" not in event


def test_chicane_kerb_and_throttle_lift_without_slide_are_not_events() -> None:
    rows = (
        _rows(count=12, steer=0.65, lateral_g=1.5, surface_rl=1, surface_fl=1)
        + _rows(first=12, count=5, steer=-0.65, lateral_g=1.5, throttle=0, longitudinal_g=-0.7)
        + _rows(first=17, count=12, steer=-0.65, lateral_g=-1.5, surface_rr=1, surface_fr=1)
    )
    assert analyze(rows)["events"] == []


def test_absent_slip_and_surface_channels_are_reported_without_events() -> None:
    rows = [
        {
            key: value
            for key, value in row.items()
            if not key.startswith(("slip_ratio_", "slip_angle_", "surface_"))
        }
        for row in _rows(steer=-0.7, lateral_g=1.5)
    ]
    report = analyze(rows)
    assert report["events"] == []
    assert {"slip_ratio_rl", "slip_angle_fl_rad", "surface_rr"} <= set(report["missing"])


@pytest.mark.parametrize("interrupt", ["stop", "gap"])
def test_wheelspin_does_not_span_stop_or_missing_samples(interrupt: str) -> None:
    rows = _rows(**WHEELSPIN)
    if interrupt == "stop":
        stationary = _rows(first=16, count=4, speed_kmh=0, **WHEELSPIN)
        for row in stationary:
            row["distance_m"] = rows[-1]["distance_m"]
        rows += stationary
        resume = 20
    else:
        resume = 56
    rows += _rows(first=resume, **WHEELSPIN)
    events = [event for event in analyze(rows)["events"] if "wheelspin" in event["types"]]
    assert len(events) == 2
    first, second = events
    assert first["end_ms"] <= 2800
    assert second["start_ms"] >= 2000 + 50 * resume


def test_flashback_removes_observations_from_discarded_revision(tmp_path: Path) -> None:
    db_path = tmp_path / "flashback.sqlite"
    with Store(db_path) as store:
        sid = store.start("12", "driver", 20, {})
        store.append(sid, 1, 0, _rows(count=4) + _rows(first=4, **WHEELSPIN))
        assert any(
            "wheelspin" in event["types"]
            for event in analyze(list(store.raw_samples(sid, 1)))["events"]
        )
        store.rollback(sid, 12.15)
        store.append(sid, 1, 1, _rows(first=4))

    with Store(db_path) as store:
        revised = list(store.raw_samples(sid, 1))
        assert len(revised) == 20
        assert analyze(revised)["events"] == []


def test_repeated_source_frames_are_not_independent_measurements() -> None:
    rows = _rows(**WHEELSPIN)
    for row in rows:
        row["slip_frame"] = 88
    assert analyze(rows)["events"] == []
    legacy = analyze(_rows(**WHEELSPIN))["events"][0]
    assert not legacy["independent_frames"]
    assert legacy["confidence"] == "low"


def test_mixed_rate_keeps_sustained_slip_without_bridging_dropped_data() -> None:
    rows = _rows(count=22, **WHEELSPIN)
    for i, row in enumerate(rows):
        row["telemetry_frame"] = 900 + i
        row["current_lap_ms"] = 2000 + round(i * 1000 / 60)
        row["session_time_s"] = 12 + i / 60
        if i % 3:
            row["status_skipped"] = 1
            for key in list(row):
                if key.startswith("slip_"):
                    del row[key]
        else:
            row["slip_frame"] = 900 + i
    result = analyze(rows)
    assert not result["missing"]
    assert len(result["events"]) == 1
    assert result["events"][0]["independent_frames"]
    del rows[9]["slip_ratio_rr"]
    assert len(analyze(rows)["events"]) == 2


def test_correction_has_own_time_and_settling_evidence() -> None:
    rows = _rows(steer=0.4, **REAR_SLIDE)
    for row in rows[8:]:
        row["steer"] = -0.3
    rows.extend(_rows(first=16, count=5, throttle=0.45))
    group = analyze(rows)["events"][0]
    correction = next(o for o in group["observations"] if "countersteer" in o["types"])
    assert correction["start_ms"] == group["start_ms"] + 400
    assert correction["facts"]["throttle_min_after_slide"] == 0.45
    assert correction["facts"]["rear_slip_angle_settled_rad"] == pytest.approx(0.02)


def test_held_throttle_does_not_confirm_independent_wheelspin() -> None:
    rows = _rows(**WHEELSPIN)
    for i, row in enumerate(rows):
        row.update(telemetry_frame=0, slip_frame=i)
    event = analyze(rows)["events"][0]
    assert event["confidence"] == "low"
    assert not event["independent_frames"]


def test_held_throttle_limits_traction_loss_confidence() -> None:
    rows = _rows(**WHEELSPIN, slip_angle_rl_rad=0.09, slip_angle_rr_rad=0.09)
    for i, row in enumerate(rows):
        row.update(telemetry_frame=0, slip_frame=i)
    group = analyze(rows)["events"][0]
    traction = next(o for o in group["observations"] if "traction_loss" in o["types"])
    assert not traction["independent_frames"]
