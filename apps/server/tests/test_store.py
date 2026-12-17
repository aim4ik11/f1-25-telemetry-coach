"""Public storage contract, isolated in a temporary SQLite database per test."""

from pathlib import Path

import pytest

from telemetry_coach import store
from telemetry_coach.protocol import Fields

UID = str(2**64 - 17)


def samples(lap: int, *ticks: int) -> list[Fields]:
    return [
        {
            "session_time_s": tick / 20,
            "distance_m": (tick % 40) * 2.5,
            "overall_frame": 100 + tick,
            "lap": lap,
            "speed_kmh": 180,
            "throttle": 0.75,
            "gear": 5,
        }
        for tick in ticks
    ]


def test_reopen_keeps_order_metadata_and_invalid_lap(tmp_path: Path) -> None:
    db = tmp_path / "session.sqlite"
    block = samples(1, 0, 1, 2)
    with store.Store(db) as storage:
        session = storage.start(UID, "Driver α", 20, {"track_id": 11})
        storage.append(session, 1, 0, block)
        storage.finish_lap(session, 1, 0, 2.0, 2000, ["pit"], {"compound": 16})
        storage.finish(session, {"packets": 17})
    with store.Store(db) as storage:
        summary = storage.summary(session)
        assert (summary["uid"], summary["profile"], summary["hz"]) == (UID, "Driver α", 20)
        assert summary["metadata"]["packets"] == 17
        (lap,) = summary["laps"]
        assert lap["number"] == 1
        assert lap["valid"] is False
        assert lap["reasons"] == ["pit"]
        assert lap["metadata"]["compound"] == 16
        assert lap["sample_count"] == 3
        assert list(storage.samples(session, 1)) == block


def test_rollback_splits_block_keeps_boundary_and_isolates_sessions(tmp_path: Path) -> None:
    db = tmp_path / "sessions.sqlite"
    prefix = samples(1, 15, 16, 17)
    split = samples(1, 20, 21, 22)
    future = samples(2, 40, 41)
    with store.Store(db) as storage:
        session = storage.start(UID, "main", 20, {})
        other = storage.start(UID, "second", 20, {})
        for sid in (session, other):
            storage.append(sid, 1, 0, prefix)
            storage.append(sid, 1, 0, split)
            storage.finish_lap(sid, 1, 0, 2.0, 2000, [], {})
            storage.append(sid, 2, 0, future)
            storage.finish_lap(sid, 2, 0, 2.1, None, ["incomplete"], {})
        with storage.atomic():
            storage.rollback(session, 1.05)
    with store.Store(db) as storage:
        assert list(storage.samples(session, 1)) == prefix + split[:2]
        assert list(storage.samples(session, 2)) == []
        assert storage.summary(session)["laps"] == []
        assert list(storage.samples(other, 1)) == prefix + split
        assert list(storage.samples(other, 2)) == future
        assert len(storage.summary(other)["laps"]) == 2

        replacement = samples(1, 22, 23)
        replacement[0]["overall_frame"] = 150
        replacement[1]["overall_frame"] = 151
        storage.append(session, 1, 1, replacement)
        storage.finish_lap(session, 1, 1, 1.95, 1950, [], {})
        (lap,) = storage.summary(session)["laps"]
        assert (lap["revision"], lap["time_ms"], lap["sample_count"]) == (1, 1950, 7)
        assert lap["valid"] is True
        assert list(storage.samples(session, 1)) == prefix + split[:2] + replacement


def test_failed_atomic_rewind_restores_original_summary_and_samples(tmp_path: Path) -> None:
    db = tmp_path / "transaction.sqlite"
    original = samples(1, 1, 2, 3)
    with store.Store(db) as storage:
        session = storage.start(UID, "main", 20, {})
        storage.append(session, 1, 0, original)
        storage.finish_lap(session, 1, 0, 2.0, 2000, [], {})
        with pytest.raises(RuntimeError, match="abort"):
            with storage.atomic():
                storage.rollback(session, 0.05)
                storage.append(session, 1, 1, samples(1, 4))
                raise RuntimeError("abort")
    with store.Store(db) as storage:
        assert list(storage.samples(session, 1)) == original
        (lap,) = storage.summary(session)["laps"]
        assert (lap["time_ms"], lap["sample_count"], lap["revision"]) == (2000, 3, 0)
