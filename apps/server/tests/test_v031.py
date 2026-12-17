"""Synthetic acceptance scenarios for attempt boundaries and available energy channels."""

import sqlite3
import struct
from contextlib import closing
from pathlib import Path

import pytest
from test_core import Run
from test_protocol import packet

from telemetry_coach.channels import enrich
from telemetry_coach.core import Core
from telemetry_coach.protocol import Decoder, Fields
from telemetry_coach.store import Store


def test_practice_outlap_is_visible_without_starting_timed_lap(tmp_path: Path) -> None:
    live: list[Fields] = []
    with Store(tmp_path / "outlap.sqlite") as db:
        engine = Core(db, live=True, on_sample=lambda values, *_: live.append(values))
        run = Run(engine)
        run.session(mode=4)
        lap = bytearray(1285 - 29)
        struct.pack_into("<f", lap, 20, -40.0)
        lap[33] = 1
        lap[44] = 3  # Out lap
        run.send(2, 0, lap)
        car = struct.pack("<HfffBbH", 120, 0.5, 0, 0, 0, 4, 8000)
        run.send(6, 0, car.ljust(1352 - 29, b"\0"))
        engine.flush_pending()

        assert [(sample["distance_m"], sample["speed_kmh"]) for sample in live] == [(-40, 120)]
        assert engine.active is None
        run.wall_ns += 50_000_000
        run.overall += 1
        for tick in range(1, 41):
            run.frame(tick)
        (sid,) = engine.close()
        recorded = list(db.samples(sid, 1))
        assert [sample["distance_m"] for sample in recorded] == [
            tick * 2.5 for tick in range(1, 40)
        ]


def test_double_flashback_keeps_only_the_final_branch(tmp_path: Path) -> None:
    path = tmp_path / "double-rewind.sqlite"
    rewinds: list[int] = []
    with Store(path) as db:
        engine = Core(db, on_rewind=rewinds.append)
        run = Run(engine)
        run.session(mode=4)
        for tick in range(87):
            run.frame(tick)

        first_event = struct.pack("<4sIf", b"FLBK", 210, 3.5).ljust(16, b"\0")
        run.send(3, 4.3, first_event)
        for tick in range(71, 84):
            run.frame(tick, speed=185, last=1990)

        second_event = struct.pack("<4sIf", b"FLBK", 180, 3.0).ljust(16, b"\0")
        # A resumed frame can arrive before the event with the same overall frame ID.
        run.frame(61, speed=190, last=1980)
        run.overall -= 1
        run.send(3, 4.15, second_event)
        run.send(3, 4.15, second_event)
        run.overall += 1
        for tick in range(62, 84):
            run.frame(tick, speed=190, last=1980)
        (sid,) = engine.close()
        assert rewinds == [sid, sid]

    with Store(path) as db:
        (lap,) = [row for row in db.summary(sid)["laps"] if row["number"] == 2]
        assert lap["time_ms"] == 1980
        assert lap["valid"] is True
        assert lap["revision"] == 2
        samples = list(db.samples(sid, 2))
        assert [sample["session_time_s"] for sample in samples] == pytest.approx(
            [tick / 20 for tick in range(40, 80)]
        )
        assert [sample["speed_kmh"] for sample in samples] == [180] * 21 + [190] * 19
        assert {sample["speed_kmh"] for sample in db.samples(sid, 3)} == {190}


@pytest.mark.parametrize("final_time_ms,final_gap", [(2000, False), (1700, False), (2000, True)])
def test_practice_repeated_lap_number_selects_only_a_complete_unambiguous_attempt(
    tmp_path: Path, final_time_ms: int, final_gap: bool
) -> None:
    path = tmp_path / "practice.sqlite"
    samples: list[Fields] = [
        {
            "lap": 2,
            "session_time_s": tick / 20,
            "distance_m": ((tick % 40) * 99) / 39,
            "overall_frame": 100 + tick,
            "speed_kmh": 100 + 50 * (tick // 40),
            "pit": int(tick < 40),
        }
        for tick in range(120)
        if not 54 <= tick < 62 and not (final_gap and 99 <= tick < 107)
    ]
    with Store(path) as db:
        sid = db.start("200", "driver", 20, {"track_length_m": 100, "session_type": 4})
        for first in range(0, 120, 20):
            db.append(
                sid,
                2,
                0,
                [
                    sample
                    for sample in samples
                    if 100 + first <= sample["overall_frame"] < 120 + first
                ],
            )
        db.finish_lap(sid, 2, 0, 6.0, final_time_ms, ["pit", "gap"], {"valid_flags": 15})

    with Store(path) as db:
        (lap,) = db.summary(sid)["laps"]
        assert lap["time_ms"] == final_time_ms
        assert lap["sporting_valid"] is True
        assert lap["telemetry_complete"] is (final_time_ms == 2000 and not final_gap)
        assert lap["valid"] is (final_time_ms == 2000 and not final_gap)
        if lap["valid"]:
            assert lap["reasons"] == []
            assert lap["sample_count"] == 40
            assert list(db.samples(sid, 2)) == samples[-40:]
        assert list(db.raw_samples(sid, 2)) == samples


def test_legacy_recording_has_unknown_goal_after_reopen(tmp_path: Path) -> None:
    path = tmp_path / "legacy.sqlite"
    with Store(path) as db:
        sid = db.start("201", "driver", 20, {"session_type": 18})
        db.finish_lap(sid, 1, 0, 2.0, 2000, [], {})

    # Emulate only the metadata shape of the prior writer in a disposable database.
    with closing(sqlite3.connect(path)) as old_db, old_db:
        old_db.execute("UPDATE laps SET metadata = ? WHERE session_id = ?", ("{}", sid))
        old_db.execute(
            "UPDATE sessions SET metadata = ? WHERE id = ?", ('{"session_type":18}', sid)
        )

    with Store(path) as db:
        (lap,) = db.summary(sid)["laps"]
        assert lap["metadata"]["goal"] == "unknown"


def test_car_status_reads_player_compounds_fuel_and_energy_independently() -> None:
    data = packet(7, player=21)
    player = 29 + 21 * 55
    struct.pack_into("<f", data, player + 5, 5.25)
    data[player + 25 : player + 28] = bytes([16, 20, 3])
    struct.pack_into("<fBfff", data, player + 37, 3_000_000, 2, 200_000, 300_000, 400_000)
    raw = bytes(data)
    decoded = enrich(raw, Decoder().decode(raw))
    expected = {
        "compound": 16,
        "visual_compound": 20,
        "tyre_age_laps": 3,
        "fuel_kg": 5.25,
        "ers_j": 3_000_000,
        "ers_mode": 2,
        "ers_harvested_mguk_j": 200_000,
        "ers_harvested_mguh_j": 300_000,
        "ers_deployed_j": 400_000,
    }
    assert {key: decoded[key] for key in expected} == expected


def test_practice_persists_explicit_goal_and_measured_energy(tmp_path: Path) -> None:
    path = tmp_path / "practice-energy.sqlite"
    with Store(path) as db:
        engine = Core(db, goal="race_pace")
        run = Run(engine)
        run.session(mode=4)
        for tick in range(41):
            payload = bytearray(1239 - 29)
            struct.pack_into("<f", payload, 5, 6 - tick / 64)
            payload[25:28] = bytes([16, 20, 3])
            struct.pack_into("<fBfff", payload, 37, 3_000_000, 2, tick * 50, tick * 100, tick * 150)
            run.send(7, tick / 20, payload)
            run.frame(tick)
        (sid,) = engine.close()

    with Store(path) as db:
        (lap,) = [row for row in db.summary(sid)["laps"] if row["number"] == 1]
        assert lap["valid"] is True
        assert lap["sporting_valid"] is None
        assert lap["telemetry_complete"] is True
        metadata = lap["metadata"]
        assert (metadata["goal"], metadata["goal_source"]) == ("race_pace", "user")
        energy = metadata["energy"]
        assert (energy["fuel_start_kg"], energy["fuel_end_kg"]) == (6, 6 - 39 / 64)
        assert (energy["ers_start_j"], energy["ers_end_j"]) == (3_000_000, 3_000_000)
        assert energy["ers_deployed_j"] == 39 * 150
        assert energy["ers_harvested_mguk_j"] == 39 * 50
        assert energy["ers_harvested_mguh_j"] == 39 * 100
        assert energy["counters_complete"] is True


@pytest.mark.parametrize("total", [None, 0, 100])
def test_constant_charge_keeps_missing_zero_and_active_counters_distinct(total: int | None) -> None:
    from telemetry_coach.energy import summary

    samples: list[Fields] = [
        {"session_time_s": 0.0, "ers_j": 3_000_000, "fuel_kg": 5.25},
        {"session_time_s": 0.05, "ers_j": 3_000_000, "fuel_kg": 5.0},
    ]
    if total is not None:
        for sample, value in zip(samples, [0, total], strict=True):
            sample.update(
                ers_mode=2,
                ers_deployed_j=value,
                ers_harvested_mguk_j=value,
                ers_harvested_mguh_j=0,
            )
    result = summary(samples)
    assert (result["fuel_start_kg"], result["fuel_end_kg"]) == (5.25, 5.0)
    assert (result["ers_start_j"], result["ers_end_j"]) == (3_000_000, 3_000_000)
    assert result["ers_deployed_j"] == result["ers_harvested_mguk_j"] == total
    assert result["ers_harvested_mguh_j"] == (None if total is None else 0)
    assert result["counters_complete"] is (total is not None)


def test_energy_never_bridges_counter_reset_or_sector_packet_loss() -> None:
    from telemetry_coach.energy import summary

    samples: list[Fields] = [
        {
            "session_time_s": time_s,
            "ers_deployed_j": deployed,
            "ers_harvested_mguk_j": mguk,
            "ers_harvested_mguh_j": 0,
        }
        for time_s, deployed, mguk in [
            (0.0, 100, 50),
            (0.05, 110, 53),
            (0.10, 5, 100),  # Deployed resets, while the MGU-K counter increases.
            (0.15, 8, 102),
            (0.50, 200, 200),  # No frame coverage across a sector boundary.
            (0.55, 207, 204),
        ]
    ]
    result = summary(samples)
    assert result["ers_deployed_j"] == 10 + 3 + 7
    assert result["ers_harvested_mguk_j"] == 3 + 2 + 4
    assert result["counters_complete"] is False
