"""Exercise the CLI with synthetic F1 25 packets independent of the decoder."""

import json
import struct
from pathlib import Path

import pytest

from telemetry_coach import cli
from telemetry_coach.capture import Datagram, write_capture


def header(packet_id: int, *, year: int = 2025, version: int = 1) -> bytes:
    return struct.pack(
        "<H5BQfIIBB", year, 25, 1, 0, version, packet_id, 2**64 - 2, 1.25, 100, 200, 21, 255
    )


def telemetry(speed: int, gear: int) -> bytes:
    # EA v3, Car Telemetry v1. Last player slot, different from slot zero.
    packet = bytearray(header(6).ljust(1352, b"\0"))
    struct.pack_into("<HfffBb", packet, 29 + 21 * 60, speed, 0.5, -0.5, 0.0, 0, gear)
    return bytes(packet)


def test_replay_jsonl_is_deterministic_and_recovers_after_bad_packets(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cases = [
        (telemetry(303, 8), "decoded"),
        (b"\x00", "invalid"),
        (header(6, year=2024).ljust(1352, b"\0"), "invalid"),
        (header(6, version=99).ljust(1352, b"\0"), "invalid"),
        (telemetry(303, 8)[:-1], "invalid"),
        (telemetry(303, 8) + b"x", "invalid"),
        (header(250), "unknown"),
        (header(8).ljust(1042, b"\0"), "ignored"),
        (telemetry(17, -1), "decoded"),
    ]
    path = tmp_path / "session.bin"
    with path.open("wb") as stream:
        write_capture(stream, (Datagram(i * 17, data) for i, (data, _) in enumerate(cases)))

    def run() -> str:
        assert cli.main(["replay", str(path), "--speed", "0", "--jsonl"]) == 0
        return capsys.readouterr().out

    output = run()
    assert output == run()
    rows = [json.loads(line) for line in output.splitlines()]
    assert [row["status"] for row in rows] == [status for _, status in cases]
    assert [row["elapsed_ns"] for row in rows] == [i * 17 for i in range(len(cases))]
    assert rows[0]["packet_id"] == 6
    assert (rows[0]["speed_kmh"], rows[0]["gear"]) == (303, 8)
    assert (rows[-1]["speed_kmh"], rows[-1]["gear"]) == (17, -1)


def test_step_prints_each_packet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "steps.f1cap"
    with path.open("wb") as stream:
        write_capture(
            stream, [Datagram(0, telemetry(100, 3)), Datagram(1000000, telemetry(101, 3))]
        )
    monkeypatch.setattr("builtins.input", lambda: "")
    assert cli.main(["replay", str(path), "--step"]) == 0
    assert [json.loads(row)["speed_kmh"] for row in capsys.readouterr().out.splitlines()] == [
        100,
        101,
    ]


def test_diagnostics_reset_and_bound_event_keys() -> None:
    diag = cli.Diagnostics()
    diag.observe(Datagram(0, telemetry(120, 4)))
    session = bytearray(header(1).ljust(753, b"\0"))
    struct.pack_into("<Q", session, 7, 111)
    diag.observe(Datagram(1, bytes(session)))
    assert "speed_kmh" not in diag.last_seen
    diag.observe(Datagram(2, telemetry(80, 2)))
    diag.observe(Datagram(3, (header(3) + b"FLBK").ljust(45, b"\0")))
    assert not diag.last_seen
    for i in range(100):
        diag.observe(Datagram(4 + i, (header(3) + struct.pack("<I", i)).ljust(45, b"\0")))
    assert diag.counts["event_other"] == 100
    assert len(diag.counts) < 10
