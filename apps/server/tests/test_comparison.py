"""FR-17/24/25. Independent synthetic lap and distance-grid examples."""

from pathlib import Path

import pytest

from telemetry_coach.comparison import _grid, compare
from telemetry_coach.store import Store


def session(db: Store, profile: str = "Driver", **changes: object) -> int:
    return db.start(
        str(100 + len(db.sessions())),
        profile,
        20,
        {
            "track_id": 11,
            "track_length_m": 100,
            "device": "wheel",
            "session_type": 4,
            "goal": "push",
            "team_id": 2,
            "compound": 16,
            "traction_control": 1,
            **changes,
        },
    )


def lap(
    db: Store, sid: int, number: int, ms: int, invalid: bool = False, **channels: float
) -> None:
    start = number * 3
    rows = [
        {
            "lap": number,
            "distance_m": i * 5,
            "session_time_s": start + ms * i / 20000,
            "overall_frame": number * 100 + i,
            "speed_kmh": 180 + i,
            **channels,
        }
        for i in range(21)
    ]
    db.append(sid, number, 0, rows[:10])
    db.append(sid, number, 0, rows[10:])
    db.finish_lap(sid, number, 0, start + ms / 1000, ms, ["invalid"] if invalid else [], {})


def test_grid_interpolates_without_inventing_missing_channels_or_bridging_gap() -> None:
    grid = _grid(
        [
            {"distance_m": 2, "session_time_s": 1.02, "speed_kmh": 100, "throttle": 0.3},
            {"distance_m": 6, "session_time_s": 1.1, "speed_kmh": 120},
            {"distance_m": 30, "session_time_s": 1.15, "speed_kmh": 130},
        ],
        1.0,
    )
    assert grid[3]["elapsed_ms"] == pytest.approx(40)
    assert grid[3]["speed_kmh"] == pytest.approx(105)
    assert grid[3].get("throttle") is None
    assert 1 not in grid and 18 not in grid and 31 not in grid


def test_fastest_previous_valid_lap_and_repeatable_delta(tmp_path: Path) -> None:
    with Store(tmp_path / "db") as db:
        sid = session(db)
        lap(db, sid, 1, 1200)
        lap(db, sid, 2, 1000)
        lap(db, sid, 3, 800, invalid=True)
        lap(db, sid, 4, 1100)
        lap(db, sid, 5, 700)
        assert compare(db, sid, 1)["reference"] is None
        result = compare(db, sid, 4)
        assert result == compare(db, sid, 4)
        assert result["strategy"] == "fastest"
        assert result["reference"]["number"] == 2
        point = next(p for p in result["points"] if p["distance_m"] == 50)
        assert point["delta_ms"] == pytest.approx(50)
        for ref in (3, 4):
            with pytest.raises(ValueError):
                compare(db, sid, 4, sid, ref)


@pytest.mark.parametrize(
    "change",
    [
        {"profile": "Other"},
        {"device": "gamepad"},
        {"session_type": 1},
        {"goal": "race_pace"},
        {"track_id": 12},
        {"team_id": 3},
        {"compound": 17},
        {"traction_control": 2},
        {"imported": True, "source": "import"},
    ],
)
def test_auto_selection_skips_faster_incompatible_lap(tmp_path: Path, change: dict) -> None:
    with Store(tmp_path / "db") as db:
        own = session(db)
        lap(db, own, 1, 1100)
        other = session(db, **change)
        lap(db, other, 1, 900)
        current = session(db)
        lap(db, current, 1, 1200)
        assert compare(db, current, 1)["reference"]["session_id"] == own


def test_manual_import_requires_same_track_and_reports_differences(tmp_path: Path) -> None:
    with Store(tmp_path / "db") as db:
        remote = session(db, source="import", imported=True, device="gamepad", traction_control=2)
        lap(db, remote, 1, 1000)
        current = session(db)
        lap(db, current, 1, 1100)
        assert compare(db, current, 1)["reference"] is None
        result = compare(db, current, 1, remote, 1)
        assert result["strategy"] == "manual"
        assert result["reference"]["session_id"] == remote
        reasons = " ".join(result["reasons"])
        assert "device" in reasons and "traction_control" in reasons
        wrong = session(db, track_id=12)
        lap(db, wrong, 1, 1200)
        with pytest.raises(ValueError):
            compare(db, wrong, 1, remote, 1)


def test_race_pace_uses_median_of_valid_preceding_laps(tmp_path: Path) -> None:
    with Store(tmp_path / "db") as db:
        sid = session(db, goal="race_pace")
        for number, ms in enumerate((800, 1300, 1100, 900, 1200), 1):
            lap(db, sid, number, ms, invalid=number == 4)
        result = compare(db, sid, 5)
        assert result["strategy"] == "median"
        assert result["reference"]["number"] == 3


def test_explains_rejected_compound_and_formats_practice_conditions(tmp_path: Path) -> None:
    with Store(tmp_path / "db") as db:
        sid = session(db)
        lap(db, sid, 1, 1000, compound=16, fuel_kg=5.2839999, ers_j=3163000.1)
        lap(db, sid, 4, 1100, compound=17, fuel_kg=5.3970002, ers_j=3784000.3)
        assert compare(db, sid, 4)["reference"] is None
        reasons = " ".join(compare(db, sid, 4)["reasons"])
        assert "compound: 17 vs 16" in reasons
        manual = " ".join(compare(db, sid, 4, sid, 1)["reasons"])
        assert "5.397 kg vs 5.284 kg" in manual
        assert "3.784 MJ vs 3.163 MJ" in manual


def test_new_recording_uses_game_timer(tmp_path: Path) -> None:
    from test_core import Run

    from telemetry_coach.core import Core

    with Store(tmp_path / "db") as db:
        engine = Core(db, hz=20)
        run = Run(engine)
        run.session()
        for tick in range(83):
            if tick != 40:
                run.frame(tick)
        engine.close()
        sid = db.sessions()[0]
        assert next(db.samples(sid, 2))["current_lap_ms"] == 50
        result = compare(db, sid, 2, sid, 1)
        assert result["points"][0]["delta_ms"] == 0
        assert not result["estimated"]
        assert "Estimated timing" not in " ".join(result["reasons"])


def test_timer_ignores_next_packet_delay_and_skips_revision_boundaries() -> None:
    rows = [
        {
            "session_time_s": i / 20 + 20,
            "distance_m": i * 5,
            "current_lap_ms": i * 51,
            "revision": int(i >= 2),
        }
        for i in range(4)
    ]
    grid = _grid(rows, None)
    assert grid[5]["elapsed_ms"] == 51
    assert 8 not in grid
    assert grid[15]["elapsed_ms"] == 153


def test_legacy_start_estimate_and_reverse_practice_warning(tmp_path: Path) -> None:
    with Store(tmp_path / "db") as db:
        sid = session(db)
        lap(db, sid, 1, 1000, fuel_kg=5)
        other = session(db, session_type=18)
        rows = [
            {"lap": 1, "session_time_s": 3 + i / 20, "distance_m": 5 * i, "fuel_kg": 10}
            for i in range(1, 21)
        ]
        db.append(other, 1, 0, rows)
        db.finish_lap(other, 1, 0, 4.016, 1000, [], {})
        result = compare(db, other, 1, sid, 1)
        assert result["points"][0]["delta_ms"] == 0
        assert result["estimated"]
        assert "Estimated timing" in " ".join(result["reasons"])
        assert "10.000 kg vs 5.000 kg" in " ".join(result["reasons"])
        assert not result["eligible"]
