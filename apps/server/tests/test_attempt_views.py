"""Crossing evidence, context isolation and read compatibility."""

import sqlite3
import sys
from pathlib import Path

import pytest

from telemetry_coach.attempts import project
from telemetry_coach.protocol import Fields
from telemetry_coach.store import Store


def test_segments_keep_their_own_conditions_and_roles() -> None:
    points: list[Fields] = [
        {
            "lap": 2,
            "overall_frame": i,
            "session_time_s": i / 20,
            "distance_m": i % 11 * 10,
            "driver_status": [3, 2, 1][i // 11],
            "ers_deployed_j": i % 11 * 15,
            "weather": i // 11,
            "fuel_kg": 16 - i / 10,
            "visual_compound": 16 + i // 11,
        }
        for i in range(33)
    ]
    view = project(
        points, {"session_type": 4, "track_length_m": 100}, {"valid_flags": 15}, ["pit"], 550, 1.65
    )
    parts = view["segments"]
    assert [s["role"] for s in parts] == ["out_lap", "in_lap", "timed"]
    assert [s["conditions_start"]["weather"] for s in parts] == [0, 1, 2]
    assert [s["energy"]["ers_deployed_j"] for s in parts] == [150] * 3
    assert view["context"]["visual_compound"] == 18
    assert view["context"]["energy"]["fuel_start_kg"] == 13.8


def test_backward_gap_excludes_energy_and_reference() -> None:
    points: list[Fields] = [
        {"lap": 1, "session_time_s": i / 20, "distance_m": x, "ers_deployed_j": i * 25}
        for i, x in enumerate([80, 20])
    ]
    view = project(
        points, {"session_type": 4, "track_length_m": 100}, {"valid_flags": 15}, [], 100, 0.1
    )
    assert view["sporting_valid"] is True
    assert not view["telemetry_complete"]
    assert "ambiguous_boundary" in view["reasons"]
    assert view["context"]["energy"]["ers_deployed_j"] is None


def test_rebuild_keeps_source_and_never_overwrites(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3] / "tools"))
    from reprocess_sessions import rebuild

    source = tmp_path / "old.sqlite"
    copy = tmp_path / "new.sqlite"
    with Store(source) as store:
        sid = store.start("123", "driver", 20, {})
        store.append(sid, 1, 0, [{"lap": 1, "distance_m": 1, "session_time_s": 0.0}])
        store.finish_lap(sid, 1, 0, 1.0, None, ["incomplete"], {})
    with sqlite3.connect(source) as db:
        db.execute("UPDATE laps SET metadata='{}'")
    db.close()
    original = source.read_bytes()
    assert rebuild(source, copy)[0]["laps"][0]["metadata"]["goal"] == "unknown"
    if sys.platform != "win32":
        assert copy.stat().st_mode & 0o077 == 0
    assert source.read_bytes() == original
    with pytest.raises(FileExistsError):
        rebuild(source, copy)
