"""Regression cases for v0.2 timing, rewind, disk failure and database protection."""

import sqlite3
import struct
from contextlib import closing
from pathlib import Path

import pytest
from test_core import Run

from telemetry_coach.core import Core
from telemetry_coach.store import Store


def test_lap_two_restart_preserves_completed_lap_one(tmp_path: Path) -> None:
    db_path = tmp_path / "restart.sqlite"
    with Store(db_path) as db:
        engine = Core(db)
        run = Run(engine)
        run.session(mode=18)
        for tick in range(65):
            run.frame(tick, invalid=int(tick >= 40))
        # The discarded attempt has both a persisted block and unflushed samples.
        before_line = bytearray(1285 - 29)
        struct.pack_into("<f", before_line, 20, -40.0)
        before_line[33] = 2
        run.send(2, 65 / 20, before_line)
        run.wall_ns += 50_000_000
        run.overall += 1
        for tick in range(40, 82):
            run.frame(tick, speed=190)
        (sid,) = engine.close()
    with Store(db_path) as db:
        laps = db.summary(sid)["laps"]
        (first,) = [row for row in laps if row["number"] == 1]
        assert first["valid"] and first["time_ms"] == 2000
        assert first["sample_count"] == 40
        (second,) = [row for row in laps if row["number"] == 2]
        assert second["valid"] and second["revision"] > 0
        replacement = list(db.samples(sid, 2))
        assert len(replacement) == second["sample_count"] == 40
        assert {sample["speed_kmh"] for sample in replacement} == {190}


def test_float32_game_clock_does_not_skip_20hz_frames(tmp_path: Path) -> None:
    class LateRun(Run):
        def send(self, kind: int, game_s: float, payload: bytes) -> None:
            super().send(kind, 1000.0 + game_s, payload)

    with Store(tmp_path / "clock.sqlite") as db:
        engine = Core(db, hz=20)
        run = LateRun(engine)
        run.session()
        for tick in range(41):
            run.frame(tick)
        (sid,) = engine.close()
        assert [row["overall_frame"] for row in db.samples(sid, 1)] == list(range(40))


def test_missing_first_25m_of_car_telemetry_invalidates_lap(tmp_path: Path) -> None:
    class MissingTelemetryRun(Run):
        def send(self, kind: int, game_s: float, payload: bytes) -> None:
            if kind != 6 or game_s >= 0.5:
                super().send(kind, game_s, payload)

    with Store(tmp_path / "missing.sqlite") as db:
        engine = Core(db)
        run = MissingTelemetryRun(engine)
        run.session()
        for tick in range(41):
            run.frame(tick)
        (sid,) = engine.close()
        (lap,) = [row for row in db.summary(sid)["laps"] if row["number"] == 1]
        assert next(db.samples(sid, 1))["distance_m"] == 25
        assert lap["valid"] is False
        assert lap["reasons"]


def test_live_disk_failure_keeps_recent_frames_bounded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail_write(*args: object) -> None:
        raise sqlite3.OperationalError("disk is full")

    with Store(tmp_path / "full.sqlite") as db:
        monkeypatch.setattr(db, "append", fail_write)
        engine = Core(db, live=True)
        run = Run(engine)
        run.session()
        for tick in range(720):
            run.frame(tick)
        engine.close()
        assert engine.error and "disk is full" in engine.error
        assert 0 < len(engine.recent) <= 600
        assert engine.recent[-1]["overall_frame"] == 719
        assert engine.recent[0]["overall_frame"] >= 119


def test_duplicate_in_transaction_requires_explicit_replacement(tmp_path: Path) -> None:
    with Store(tmp_path / "duplicate.sqlite") as db:
        sid = db.start("900", "driver", 20, {"track_id": 11})
        db.finish_lap(sid, 1, 0, 2.0, 2000, [], {})
        before = db.summary(sid)
        with db.atomic(), pytest.raises(ValueError):
            db.start("900", "driver", 20, {"track_id": 8})
        assert db.summary(sid) == before


def test_refuse_foreign_version_zero_without_mutation(tmp_path: Path) -> None:
    path = tmp_path / "foreign.sqlite"
    with closing(sqlite3.connect(path)) as other:
        other.execute("CREATE TABLE unrelated (id INTEGER PRIMARY KEY)")
        other.execute("INSERT INTO unrelated VALUES (42)")
        other.commit()
        assert other.execute("PRAGMA user_version").fetchone() == (0,)
    before = path.read_bytes()
    with pytest.raises(ValueError), Store(path):
        pytest.fail("A foreign database must never be treated as an empty database")
    assert path.read_bytes() == before
