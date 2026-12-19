"""Independent FR-20a/21 repeated incident checks using synthetic telemetry."""

import asyncio
from pathlib import Path

import pytest
from test_dashboard import dashboard
from test_driving import REAR_SLIDE, WHEELSPIN, _rows

from telemetry_coach import partial, recurrences
from telemetry_coach.store import Store


def _lap(store: Store, sid: int, lap: int, onset: int, *, invalid: bool = False) -> None:
    rows = _rows(count=4) + _rows(first=4, steer=-0.5, lateral_g=1.3, **WHEELSPIN, **REAR_SLIDE)
    rows += _rows(first=20, count=4)
    for row in rows:
        row["lap"] = lap
        row["distance_m"] += onset - 108
        row["session_time_s"] += lap * 100
    store.append(sid, lap, 0, rows[:20])
    store.append(sid, lap, 0, rows[20:])
    store.finish_lap(sid, lap, 0, lap * 100 + 99, 90000 - lap, ["invalid"] if invalid else [], {})


@pytest.mark.parametrize("spread, expected", [(50, True), (51, False)])
def test_distinct_laps_group_priority_and_span(tmp_path: Path, spread: int, expected: bool) -> None:
    with Store(tmp_path / "sessions.sqlite") as store:
        sid = store.start("1", "driver", 20, {})
        for lap, onset in enumerate((108, 133, 108 + spread), start=1):
            _lap(store, sid, lap, onset)
        _lap(store, sid, 4, 115, invalid=True)
        store.finish(sid, {"reason": "session_end"})
        before = store.summary(sid)
        assert before["stats"]["valid"] == 3
        result = recurrences.report(store, sid)
        assert result["valid_laps"] == 3
        assert result["excluded_laps"] == 1
        assert result["analyzed_laps"] == 3
        assert result["coverage"] == []
        if expected:
            (pattern,) = result["patterns"]
            assert pattern["kind"] == "traction_loss"
            assert pattern["corner_id"] is None
            assert pattern["severity"] is None
            assert pattern["priority"] is None
            assert pattern["hits"] == [
                {"lap": lap, "distance_m": distance}
                for lap, distance in enumerate((108, 133, 108 + spread), start=1)
            ]
        else:
            assert result["patterns"] == []
        assert recurrences.report(store, sid) == result
        assert store.summary(sid) == before


def test_endpoint_auth_and_empty_result(tmp_path: Path) -> None:
    with Store(tmp_path / "sessions.sqlite") as store:
        sid = store.start("1", "driver", 20, {})
        _lap(store, sid, 1, 108)
        store.finish(sid, {"reason": "session_end"})

    async def run() -> None:
        async with dashboard(tmp_path) as (client, token):
            path = f"/api/sessions/{sid}/recurrences"
            assert (await client.get(path)).status == 401
            headers = {"Authorization": f"Bearer {token}"}
            async with client.get(path, headers=headers) as response:
                assert response.status == 200
                assert response.headers["Cache-Control"] == "no-store"
                data = await response.json()
                assert data["valid_laps"] == 1
                assert data["patterns"] == []
            assert (
                await client.get("/api/sessions/999/recurrences", headers=headers)
            ).status == 404

    asyncio.run(run())


@pytest.mark.parametrize(
    ("hit_speeds", "control_speeds", "expected", "reverse"),
    [
        ([80, 90, 100], [100, 120, 140], 12.5, False),
        ([0, 0, 0], [100, 120, 140], 50, True),
        ([140, 150, 160], [100, 120, 140], 0, False),
        ([80, 90, 100], [100, 120], None, False),
        ([80, 90, 100], [0, 0, 0], None, False),
    ],
)
def test_speed_severity(
    tmp_path: Path,
    hit_speeds: list[int],
    control_speeds: list[int],
    expected: float | None,
    reverse: bool,
) -> None:
    with Store(tmp_path / "sessions.sqlite") as store:
        sid = store.start("1", "driver", 20, {})
        for lap, speed in enumerate(hit_speeds + control_speeds, start=1):
            rows = _rows(count=4)
            if lap <= 3:
                rows += _rows(first=4, steer=-0.5, lateral_g=1.3, **WHEELSPIN, **REAR_SLIDE)
            else:
                rows += _rows(first=4)
            rows += _rows(first=20, count=60)
            for row in rows:
                row["lap"] = lap
                row["session_time_s"] += lap * 100
                if row["distance_m"] >= 150:
                    row["speed_kmh"] = speed
                elif lap > 3:
                    row["speed_kmh"] = 200
                if reverse and lap <= 3 and row["distance_m"] == 172:
                    row["distance_m"] = 168
            for start in range(0, len(rows), 20):
                store.append(sid, lap, 0, rows[start : start + 20])
            store.finish_lap(sid, lap, 0, lap * 100 + 99, 90000, [], {})
        store.finish(sid, {"reason": "session_end"})
        (pattern,) = recurrences.report(store, sid)["patterns"]
        assert pattern["priority"] is None  # Unknown corner cannot be prioritized.
        severity = pattern["severity"]
        if expected is None:
            assert severity is None
        else:
            assert severity is not None
            assert severity["start_m"] == 108
            assert severity["end_m"] == 248
            assert severity["controls"] == 3
            assert severity["baseline_kmh"] == 120
            assert severity["typical_kmh"] == min(144, sorted(hit_speeds)[1])
            assert severity["score"] == pytest.approx(expected)


@pytest.mark.parametrize("defect", ["start", "end", "gap", "pit", "nan", "missing"])
def test_unmeasurable_speed_window(defect: str) -> None:
    rows = _rows(count=71)
    if defect == "start":
        rows = rows[6:]
    elif defect == "end":
        rows = rows[:-6]
    elif defect == "gap":
        rows = rows[:20] + rows[28:]
    elif defect == "pit":
        rows[20]["pit"] = 1
    elif defect == "nan":
        rows[20]["speed_kmh"] = float("nan")
    else:
        del rows[20]["speed_kmh"]
    assert recurrences._minimum([recurrences._speed_point(row) for row in rows], 100, 240) is None


def test_rank_limits_distinct_corners_and_overlapping_windows() -> None:
    specs = [
        (1, 100, 10),
        (2, 200, 20),  # Overlaps the first window.
        (1, 400, 30),  # Same corner.
        (None, 600, 40),
        (3, 800, 50),
        (4, 1000, 60),
        (5, 1200, 70),  # Fourth eligible priority.
        (6, 1400, 100),  # Zero score.
        (7, 1800, 50),  # Missing coverage.
    ]
    patterns: list[recurrences.Pattern] = [
        {
            "kind": "traction_loss",
            "corner_id": corner,
            "hits": [{"lap": lap, "distance_m": start} for lap in [1, 2, 3]],
            "severity": None,
            "priority": None,
        }
        for corner, start, _ in reversed(specs)
    ]
    laps: dict[int, list[recurrences.SpeedPoint]] = {
        lap: [
            (distance, speed if lap <= 3 else 100)
            for _, start, speed in specs[:-1]
            for distance in range(start, start + 141, 10)
            if not (start == 100 and distance >= 200)
        ]
        for lap in range(1, 7)
    }
    # Keep samples ordered through overlapping windows; preserve the first window's lower minimum.
    for points in laps.values():
        points.sort(key=lambda point: point[0] or 0)
    recurrences._rank(patterns, laps)
    assert [p["corner_id"] for p in patterns] == [1, 2, 1, None, 3, 4, 5, 6, 7]
    assert [p["priority"] for p in patterns] == [1, None, None, None, 2, 3, None, None, None]
    assert patterns[-1]["severity"] is None


def test_corner_coverage_keeps_invalid_passes_separate_from_ranking(tmp_path: Path) -> None:
    """Monza T1 is covered on some excluded laps, but no gap may be bridged."""
    with Store(tmp_path / "sessions.sqlite") as store:
        sid = store.start("1", "driver", 20, {"track_id": 11, "track_length_m": 5798})
        scenarios = [
            ([], None, None),
            (["invalid"], 700, None),
            (["invalid"], 850, None),
            (["invalid"], 1000, None),
            (["invalid"], 0, None),
            (["invalid"], None, None),
            (["gap"], None, (1200, 1300)),
            (["invalid", "gap"], 700, (850, 900)),
            (["gap"], None, (780, 850)),
            (["pit"], None, None),
            (["invalid", "gap"], 1000, (1200, 1300)),
        ]
        for lap, (reasons, invalid_at, gap) in enumerate(scenarios, start=1):
            rows = _rows(count=2900)
            if lap == 10:
                rows[0]["pit"] = 1
            for row in rows:
                distance = row["distance_m"] - 100
                row.update(
                    distance_m=distance, lap=lap, session_time_s=row["session_time_s"] + lap * 200
                )
                if invalid_at is not None and distance >= invalid_at:
                    row["lap_invalid"] = 1
                if 800 <= distance <= 830:
                    row.update(steer=-0.5, lateral_g=1.3, **WHEELSPIN, **REAR_SLIDE)
            for start in range(0, len(rows), 20):
                batch = rows[start : start + 20]
                if gap:
                    batch = [row for row in batch if not gap[0] <= row["distance_m"] <= gap[1]]
                store.append(sid, lap, 0, batch)
            store.finish_lap(sid, lap, 0, lap * 200 + 157, 145000, reasons, {})
        store.finish(sid, {"reason": "session_end"})
        before = store.summary(sid)
        result = recurrences.report(store, sid)
        assert result["valid_laps"] == 1
        assert result["patterns"] == []
        assert [corner["corner_id"] for corner in result["coverage"]] == list(range(1, 12))
        first = result["coverage"][0]
        assert [
            (entry["lap"], entry["status"], entry["invalidation"]) for entry in first["passes"]
        ] == [
            (1, "valid", "none"),
            (2, "invalid", "before"),
            (3, "invalid", "during"),
            (4, "invalid", "after"),
            (5, "invalid", "at_start"),
            (6, "invalid", "unknown"),
            (7, "gap", "none"),
            (11, "invalid_gap", "after"),
        ]
        assert first["skipped_laps"] == [8, 9, 10]
        assert all("traction_loss" in entry["events"] for entry in first["passes"])
        assert recurrences.report(store, sid) == result
        assert store.summary(sid) == before


@pytest.mark.parametrize("boundary", [780, 960])
@pytest.mark.parametrize("offset", [1, 10])
def test_invalidation_transition_across_unobserved_corner_boundary(
    boundary: int, offset: int
) -> None:
    rows = _rows(count=2)
    rows[0].update(distance_m=boundary - offset, lap_invalid=0)
    rows[1].update(distance_m=boundary + offset, lap_invalid=1)
    assert partial._invalidation(rows, True, 780, 960) == "unknown"


@pytest.mark.parametrize("code, expected", [(11, 1), (13, 1), (12, None), (14, None), (15, None)])
def test_incomplete_coverage_and_player_carry(
    tmp_path: Path, code: int, expected: int | None
) -> None:
    with Store(tmp_path / "partial.sqlite") as db:
        sid = db.start("2", "driver", 20, {"track_id": 11, "track_length_m": 5798})
        rows = _rows(count=492, lap=2, lap_invalid=1)
        for i, row in enumerate(rows):
            row["distance_m"] = i * 2
        for start in range(0, len(rows), 20):
            db.append(sid, 2, 0, rows[start : start + 20])
        db.finish_lap(sid, 2, 0, 37, None, ["incomplete", "gap", "invalid"], {})
        event = {"lap": 1, "code": code, "frame": 899, "time_s": 11.9}
        db.finish(sid, {"player_penalties": [event]})
        result = recurrences.report(db, sid)
        assert result["carried_laps"] == ([2] if expected else [])
        assert result["analyzed_laps"] == 0 and not result["patterns"]
        (entry,) = result["coverage"][0]["passes"]
        assert entry["incomplete"] and entry["carry_from"] == expected
        assert result["coverage"][1]["skipped_laps"] == [2]
        assert partial.carry_from(2, rows, None) is None
        assert partial.carry_from(2, rows, [dict(event, frame=901)]) is None
        assert partial.carry_from(2, rows, [dict(event, time_s=13)]) is None
        assert partial.carry_from(2, rows, [dict(event, lap=2)]) is None
        rows[0]["lap_invalid"] = 0
        assert partial.carry_from(2, rows, [event]) is None
