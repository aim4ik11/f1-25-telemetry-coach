"""Reordered FLBK and telemetry cache boundaries through the frame assembler."""

import struct
from pathlib import Path

from test_core import Run

from telemetry_coach.core import Core
from telemetry_coach.protocol import Fields
from telemetry_coach.store import Store


def test_late_flashback_keeps_both_resumed_frames(tmp_path: Path) -> None:
    frames: list[Fields] = []
    rewinds: list[int] = []
    with Store(tmp_path / "late.sqlite") as db:
        core = Core(
            db, on_sample=lambda values, *_: frames.append(values), on_rewind=rewinds.append
        )
        run = Run(core)
        run.session(mode=4)
        for tick in range(78):
            run.frame(tick)

        # The first resumed time shares the retained sample's 20 Hz slot.
        lap = bytearray(1285 - 29)
        car = struct.pack("<HfffBbH", 190, 0.5, 0, 0, 0, 4, 8000).ljust(1352 - 29, b"\0")
        for game_s, distance in ((3.533, 76.65), (3.55, 77.5)):
            struct.pack_into("<f", lap, 20, distance)
            lap[33] = 2
            run.send(2, game_s, lap)
            run.send(6, game_s, car)
            run.wall_ns += 17_000_000
            run.overall += 1
        run.overall = 78
        # Run uses round(game_s * 60) as the game frame; 3.533 and 3.55 are 212 and 213.
        marker = struct.pack("<4sIf", b"FLBK", 212, 3.501).ljust(16, b"\0")
        run.send(3, 3.85, marker)
        run.send(3, 3.85, marker)
        run.overall = 80
        run.frame(72, speed=195)
        (sid,) = core.close()

        assert rewinds == [sid]
        assert [row["overall_frame"] for row in frames if row["speed_kmh"] == 190] == [78, 79]
        resumed = [row for row in db.raw_samples(sid, 2) if row["overall_frame"] >= 78]
        assert [(row["overall_frame"], row["speed_kmh"]) for row in resumed] == [
            (78, 190),
            (79, 190),
            (80, 195),
        ]


def test_first_timed_frame_cannot_reuse_pit_telemetry_or_status(tmp_path: Path) -> None:
    frames: list[Fields] = []
    with Store(tmp_path / "pit.sqlite") as db:
        core = Core(db, on_sample=lambda values, *_: frames.append(values))
        run = Run(core)
        run.session(mode=4)

        lap = bytearray(1285 - 29)
        struct.pack_into("<f", lap, 20, -1.0)
        lap[33] = 1
        lap[44] = 3
        run.send(2, 0, lap)
        car = struct.pack("<HfffBbH", 100, 0.5, 0, 0, 0, 4, 8000).ljust(1352 - 29, b"\0")
        run.send(6, 0, car)
        status = bytearray(1239 - 29)
        status[25] = 16
        run.send(7, 0, status)

        run.overall = 1
        struct.pack_into("<f", lap, 20, 1.5)
        lap[44] = 1
        run.send(2, 0.05, lap)
        run.overall = 2
        run.frame(2, speed=180)
        (sid,) = core.close()

        outlap, timed = frames
        assert outlap["speed_kmh"] == 100
        assert outlap["compound"] == 16
        assert timed["speed_kmh"] == 180
        assert "compound" not in timed
        assert [row["overall_frame"] for row in db.raw_samples(sid, 1)] == [2]


def test_same_number_wrap_starts_fresh_live_attempt_and_preserves_raw_flags(tmp_path: Path) -> None:
    class SameNumber(Run):
        def send(self, kind: int, game_s: float, payload: bytes) -> None:
            if kind == 2:
                frame = bytearray(payload)
                frame[33] = 1
                frame[44] = 2 if frame[34] else 1
                payload = bytes(frame)
            super().send(kind, game_s, payload)

    live: list[tuple[int, bool]] = []
    with Store(tmp_path / "wrap.sqlite") as db:

        def collect(values: Fields, *_: int) -> None:
            assert core.active is not None
            live.append((int(values["overall_frame"]), core.active.live_valid))

        core = Core(db, on_sample=collect)
        run = SameNumber(core)
        run.session(mode=4)
        for tick in range(40):
            run.frame(tick, pit=1, invalid=1)
        run.frame(40)
        (sid,) = core.close()

        assert live[-2:] == [(39, False), (40, True)]
        rows = list(db.raw_samples(sid, 1))
        assert rows[39]["pit"] == rows[39]["lap_invalid"] == 1
        assert rows[40]["pit"] == rows[40]["lap_invalid"] == 0


def test_delayed_marker_after_three_resumed_frames(tmp_path: Path) -> None:
    with Store(tmp_path / "late3.sqlite") as db:
        core = Core(db)
        run = Run(core)
        run.session(mode=4)
        for tick in range(78):
            run.frame(tick)
        for tick in range(71, 75):
            run.frame(tick, speed=195)
        run.overall = 78
        run.send(3, 3.85, struct.pack("<4sIf", b"FLBK", 213, 3.5).ljust(16, b"\0"))
        run.overall = 82
        run.frame(75, speed=195)
        (sid,) = core.close()
        resumed = [p["overall_frame"] for p in db.samples(sid, 2) if p["speed_kmh"] == 195]
        assert resumed == [78, 79, 80, 81, 82]


def test_official_invalid_history_before_session_end(tmp_path: Path) -> None:
    with Store(tmp_path / "history.sqlite") as db:
        updates = []
        core = Core(db, on_lap_closed=lambda lap: updates.append(lap.number))
        run = Run(core)
        run.session()
        for tick in range(43):
            run.frame(tick)
        assert db.lap_result(core.sid, 1)[0]
        record = bytearray(1460 - 29)
        record[1] = 1
        struct.pack_into("<I", record, 7, 2000)
        record[20] = 14
        run.send(11, 2.2, record)
        run.send(11, 2.2, record)
        assert db.lap_result(core.sid, 1) == (False, ["invalid"])
        assert updates == [1, 1]
        core.close()


def test_late_marker_missing_resumed_frames_invalidates_old_branch(tmp_path: Path) -> None:
    with Store(tmp_path / "lost.sqlite") as db:
        core = Core(db)
        run = Run(core)
        run.session(mode=4)
        for tick in range(78):
            run.frame(tick)
        # Entire return path missing: the game clock has already caught up.
        run.overall = 105
        run.frame(79)
        run.overall = 78
        run.send(3, 3.85, struct.pack("<4sIf", b"FLBK", 210, 3.5).ljust(16, b"\0"))
        run.overall = 106
        for tick in range(80, 84):
            run.frame(tick)
        (sid,) = core.close()
        lap = db.summary(sid)["laps"][1]
        assert "missing_resume" in lap["reasons"]
        assert not lap["valid"] and not lap["telemetry_complete"]
        assert all(float(p["session_time_s"]) <= 3.5 for p in db.raw_samples(sid, 2))
