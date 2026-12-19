"""End-to-end synthetic UDP sequences with independent game and arrival clocks."""

import struct
from pathlib import Path

import pytest

from telemetry_coach import core, store
from telemetry_coach.capture import Datagram

UID = 2**64 - 17


class Run:
    """A 100 m circuit at 180 km/h, with a frame every 50 ms unless specified."""

    def __init__(self, engine: core.Core) -> None:
        self.engine = engine
        self.uid = UID
        self.wall_ns = 0
        self.overall = 0

    def send(self, kind: int, game_s: float, payload: bytes) -> None:
        header = struct.pack(
            "<H5BQfIIBB",
            2025,
            25,
            1,
            0,
            1,
            kind,
            self.uid,
            game_s,
            round(game_s * 60),
            self.overall,
            0,
            255,
        )
        self.engine.feed(Datagram(self.wall_ns, header + payload))

    def session(self, game_s: float = 0, *, mode: int = 1) -> None:
        payload = struct.pack("<BbbBHBb", 0, 40, 23, 10, 100, mode, 11)
        self.send(1, game_s, payload.ljust(753 - 29, b"\0"))

    def frame(
        self,
        tick: int,
        *,
        invalid: int = 0,
        pit: int = 0,
        speed: int = 180,
        last: int = 2000,
        rate: int = 20,
    ) -> None:
        game_s = tick / rate
        lap, phase = divmod(tick, 2 * rate)
        lap_data = bytearray(1285 - 29)
        struct.pack_into("<II", lap_data, 0, last if lap else 0, round(phase * 1000 / rate))
        struct.pack_into("<ff", lap_data, 20, phase * 50 / rate, game_s * 50)
        lap_data[33:38] = bytes([lap + 1, pit, 0, 0, invalid])
        lap_data[-2:] = b"\xff\xff"
        self.send(2, game_s, lap_data)
        car = struct.pack("<HfffBbH", speed, 0.75, -0.25, 0.0, 0, 5, 9000)
        self.send(6, game_s, car.ljust(1352 - 29, b"\0"))
        self.wall_ns += round(1e9 / rate)
        self.overall += 1


def test_ignore_data_without_session(tmp_path: Path) -> None:
    with store.Store(tmp_path / "empty.sqlite") as db:
        engine = core.Core(db)
        run = Run(engine)
        engine.feed(Datagram(0, b"bad"))
        run.frame(0)
        assert engine.close() == []


def test_session_change_isolates_samples_after_reopen(tmp_path: Path) -> None:
    path = tmp_path / "switch.sqlite"
    with store.Store(path) as db:
        engine = core.Core(db, profile="main", device="wheel", platform="PS5", hz=20)
        run = Run(engine)
        for i in range(2):
            run.uid = UID - i
            run.session()
            for tick in range(43):
                run.frame(tick, speed=180 - i)
        ids = engine.close()
    with store.Store(path) as db:
        assert len(set(ids)) == 2
        for i, sid in enumerate(ids):
            summary = db.summary(sid)
            assert summary["uid"] == str(UID - i)
            assert summary["profile"] == "main"
            assert summary["hz"] == 20
            assert {s["speed_kmh"] for s in db.samples(sid, 1)} == {180 - i}


@pytest.mark.parametrize("problem", ["invalid", "pit", "gap", "none"])
def test_full_lap_validity(tmp_path: Path, problem: str) -> None:
    with store.Store(tmp_path / "lap.sqlite") as db:
        engine = core.Core(db)
        run = Run(engine)
        run.session()
        for tick in range(83):
            if problem == "gap" and 52 <= tick < 60:
                run.wall_ns += 50_000_000
                continue
            run.frame(
                tick,
                invalid=int(problem == "invalid" and 50 <= tick < 80),
                pit=int(problem == "pit" and 50 <= tick < 55),
            )
        (sid,) = engine.close()
        (lap,) = [row for row in db.summary(sid)["laps"] if row["number"] == 2]
        assert lap["time_ms"] == 2000
        assert lap["valid"] is (problem == "none")
        assert bool(lap["reasons"]) is (problem != "none")
        if problem != "none":
            assert problem in lap["reasons"]
        assert lap["sample_count"] == len(list(db.samples(sid, 2))) > 0


def test_same_uid_pause_freezes_game_clock_without_losing_lap(tmp_path: Path) -> None:
    with store.Store(tmp_path / "pause.sqlite") as db:
        engine = core.Core(db)
        run = Run(engine)
        run.session()
        for tick in range(83):
            if tick == 60:
                run.wall_ns += 12_650_000_000
                run.session(59 / 20)
            run.frame(tick)
        (sid,) = engine.close()
        (lap,) = [row for row in db.summary(sid)["laps"] if row["number"] == 2]
        assert lap["valid"] is True
        assert lap["time_ms"] == 2000


def test_flashback_across_finish_replaces_old_lap_and_future_samples(tmp_path: Path) -> None:
    path = tmp_path / "rewind.sqlite"
    with store.Store(path) as db:
        engine = core.Core(db)
        run = Run(engine)
        run.session()
        for tick in range(87):
            run.frame(tick)
        run.send(3, 3.5, struct.pack("<4sIf", b"FLBK", 210, 3.5).ljust(16, b"\0"))
        for tick in range(71, 84):
            run.frame(tick, speed=185, last=1990)
        (sid,) = engine.close()
    with store.Store(path) as db:
        laps = db.summary(sid)["laps"]
        (lap,) = [row for row in laps if row["number"] == 2]
        assert lap["time_ms"] == 1990
        assert lap["valid"] is True
        assert lap["revision"] > 0
        samples = list(db.samples(sid, 2))
        assert {s["speed_kmh"] for s in samples if s["session_time_s"] < 3.4} == {180}
        assert {s["speed_kmh"] for s in samples if s["session_time_s"] > 3.6} == {185}
        assert all(s["overall_frame"] >= 87 for s in db.samples(sid, 3))


def test_downsample_60_hz_to_20_hz(tmp_path: Path) -> None:
    with store.Store(tmp_path / "rate.sqlite") as db:
        engine = core.Core(db, hz=20)
        run = Run(engine)
        run.session()
        for tick in range(245):
            run.frame(tick, rate=60)
        (sid,) = engine.close()
        samples = list(db.samples(sid, 2))
        assert 39 <= len(samples) <= 41
        times = [s["session_time_s"] for s in samples]
        assert times == sorted(set(times))


def test_real_timeout_and_incomplete_final_lap(tmp_path: Path) -> None:
    with store.Store(tmp_path / "timeout.sqlite") as db:
        engine = core.Core(db)
        run = Run(engine)
        run.session()
        for tick in range(90):
            if tick == 60:
                run.wall_ns += 6_000_000_000
            if 60 <= tick < 65:
                continue
            run.frame(tick)
        (sid,) = engine.close()
        laps = db.summary(sid)["laps"]
        (interrupted,) = [row for row in laps if row["number"] == 2]
        assert interrupted["valid"] is False
        assert "timeout" in interrupted["reasons"]
        (partial,) = [row for row in laps if row["number"] == 3]
        assert partial["valid"] is False
        assert partial["time_ms"] is None
        assert "incomplete" in partial["reasons"]


def test_pending_restart_publishes_rewind_on_idle(tmp_path: Path) -> None:
    rewinds: list[int] = []
    with store.Store(tmp_path / "restart.sqlite") as db:
        engine = core.Core(db, on_rewind=rewinds.append)
        run = Run(engine)
        run.session(mode=18)
        run.frame(0)
        run.frame(1)
        lap = bytearray(1285 - 29)
        struct.pack_into("<f", lap, 20, -25)
        lap[33] = 1
        run.send(2, 0.1, lap)
        engine.flush_pending()
        assert rewinds == [engine.sid]
        engine.close()


def test_player_penalties_are_scoped_deduplicated_and_rewound(tmp_path: Path) -> None:
    with store.Store(tmp_path / "penalties.sqlite") as db:
        engine = core.Core(db)
        run = Run(engine)
        run.session()

        def pena(code: int, vehicle: int, lap: int) -> bytes:
            return (b"PENA" + bytes([code, 7, vehicle, 255, 0, lap, 0])).ljust(16, b"\0")

        for tick in range(80):
            run.frame(tick)
            if tick == 30:
                for code, car in [(12, 0), (13, 1), (13, 0), (13, 0), (2, 0)]:
                    run.send(3, 1.5, pena(code, car, 1))
                run.uid += 1
                run.send(3, 1.5, pena(11, 0, 1))
                run.uid -= 1
        run.send(3, 3.8, pena(13, 0, 2))
        run.send(3, 3.9, struct.pack("<4sIf", b"FLBK", 180, 3.0).ljust(16, b"\0"))
        (sid,) = engine.close()
        assert db.summary(sid)["metadata"]["player_penalties"] == [
            {"lap": 1, "code": code, "frame": 31, "time_s": 1.5} for code in (12, 13)
        ]
