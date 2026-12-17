import json
import socket
import struct
import sys
from pathlib import Path

import pytest

from telemetry_coach import cli, session_cli
from telemetry_coach.capture import Datagram, write_capture
from telemetry_coach.store import Store


def packets() -> list[Datagram]:
    result = []
    for kind, length in ((1, 753), (2, 1285), (6, 1352)):
        data = bytearray(length)
        struct.pack_into("<H5BQfIIBB", data, 0, 2025, 25, 1, 1, 1, kind, 999, 1.0, 1, 1, 0, 255)
        if kind == 2:
            data[29 + 33] = 1
            data[-2:] = b"\xff\xff"
        if kind == 6:
            struct.pack_into("<H", data, 29, 258)
        result.append(Datagram(10, bytes(data)))
    return result


def test_import_reopen_rates_and_atomic_failure(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    src = tmp_path / "test.f1cap"
    with src.open("wb") as file:
        write_capture(file, packets())
    db = tmp_path / "sessions.sqlite"
    args = ["ingest", str(src), "--db", str(db), "--profile", "p"]
    for mode in ("60", "mixed", "20"):
        assert cli.main([*args, "--rate", mode]) == 0
    capsys.readouterr()
    assert cli.main(args) == 2
    with Store(db) as store:
        before = [store.summary(i) for i in store.sessions()]
        assert len(before) == 3
    src.write_bytes(src.read_bytes()[:-3])
    assert cli.main([*args, "--replace"]) == 2
    assert cli.main(["history", "--db", str(db)]) == 0
    assert json.loads(capsys.readouterr().out) == before
    assert cli.main(["history", "--db", str(db), "--session", "1", "--lap", "1"]) == 0
    assert json.loads(capsys.readouterr().out)["speed_kmh"] == 258


def test_missing_codec_before_socket_or_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "zstandard", None)
    db = tmp_path / "fail.sqlite"
    assert cli.main(["listen", "--db", str(db), "--duration", "0.1"]) == 2
    assert not db.exists()


def test_listener_saves_partial_lap_on_socket_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(sock, stream, stop, duration, observe, idle):
        for packet in packets():
            observe(packet)
        raise OSError("receiver failed")

    monkeypatch.setattr(session_cli, "record", fail)
    monkeypatch.setattr(socket.socket, "bind", lambda *args: None)
    db = tmp_path / "partial.sqlite"
    assert cli.main(["listen", "--db", str(db)]) == 2
    with Store(db) as store:
        assert store.summary(1)["laps"][0]["reasons"] == ["incomplete"]
        assert next(store.samples(1, 1))["speed_kmh"] == 258


def test_rate_comparison_without_motion_ex(monkeypatch: pytest.MonkeyPatch) -> None:
    from collections import Counter

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3] / "tools"))
    from validate_sessions import compare

    rows = [dict(speed_kmh=70, brake=0, throttle=0, session_time_s=0, distance_m=0)]
    counts = Counter()
    errors = {"min_speed_kmh": []}
    compare(rows, rows, errors, counts)
    assert counts["laps_without_slip"] == 1
    assert errors["min_speed_kmh"] == [0]
