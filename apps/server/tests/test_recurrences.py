"""Independent FR-20a/21 repeated incident checks using synthetic telemetry."""

import asyncio
from pathlib import Path

import pytest
from test_dashboard import dashboard
from test_driving import REAR_SLIDE, WHEELSPIN, _rows

from telemetry_coach import recurrences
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
        if expected:
            (pattern,) = result["patterns"]
            assert pattern["kind"] == "traction_loss"
            assert pattern["corner_id"] is None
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
