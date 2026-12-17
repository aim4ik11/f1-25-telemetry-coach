"""Loopback only. No F1 installation or LAN access required."""

import json
import signal
import socket
import struct
import subprocess
import sys
from io import BytesIO
from pathlib import Path
from threading import Event

import pytest

from telemetry_coach.capture import read_capture
from telemetry_coach.receiver import record


def test_loopback_roundtrip() -> None:
    raw = [b"", b"bad", bytes(range(256)) * 5]
    stop = Event()
    stream = BytesIO()
    with (
        socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as receiver,
        socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender,
    ):
        receiver.bind(("127.0.0.1", 0))
        for payload in raw:
            sender.sendto(payload, receiver.getsockname())
        assert record(
            receiver, stream, stop, 1, lambda p: stop.set() if p.data == raw[-1] else None
        ) == (3, 0)
        assert receiver.gettimeout() is None
    stream.seek(0)
    assert [packet.data for packet in read_capture(stream)] == raw


def test_failed_disk_write_stops_receiver() -> None:
    class FullDisk(BytesIO):
        def write(self, data: bytes) -> int:
            raise OSError("disk full")

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("127.0.0.1", 0))
        with pytest.raises(OSError, match="disk full"):
            record(sock, FullDisk(), Event(), 1, lambda _: None)
        assert sock.gettimeout() is None


def test_cli_records_until_interrupt_then_replays(tmp_path: Path) -> None:
    script = Path(__file__).resolve().parents[3] / "tools/telemetry.py"
    path = tmp_path / "capture.f1cap"
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    command = [
        sys.executable,
        str(script),
        "record",
        str(path),
        "--port",
        str(port),
        "--bind",
        "127.0.0.1",
        "--duration",
        "5",
    ]
    packet = bytearray(1352)
    struct.pack_into("<H5B", packet, 0, 2025, 25, 1, 1, 1, 6)
    struct.pack_into("<H", packet, 29, 312)
    with subprocess.Popen(command, stderr=subprocess.PIPE) as proc:
        assert proc.stderr is not None
        assert b"Listening" in proc.stderr.readline()
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
            sender.sendto(packet, ("127.0.0.1", port))
        assert b"312" in proc.stderr.readline()
        if sys.platform != "win32":
            proc.send_signal(signal.SIGINT)
        assert proc.wait(timeout=7) == 0
    with path.open("rb") as stream:
        assert [p.data for p in read_capture(stream)] == [packet]
    play = [sys.executable, str(script), "replay", str(path), "--speed", "0", "--jsonl"]
    first = subprocess.check_output(play, timeout=5)
    assert first == subprocess.check_output(play, timeout=5)
    assert json.loads(first)["speed_kmh"] == 312
    assert subprocess.run(command, timeout=7).returncode == 2


def test_listen_saves_sqlite_without_raw_capture(tmp_path: Path) -> None:
    from telemetry_coach.store import Store

    script = Path(__file__).resolve().parents[3] / "tools/telemetry.py"
    path = tmp_path / "live.sqlite"
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    command = [
        sys.executable,
        str(script),
        "listen",
        "--db",
        str(path),
        "--port",
        str(port),
        "--bind",
        "127.0.0.1",
        "--duration",
        "1",
    ]
    with subprocess.Popen(command, stderr=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
        assert proc.stderr is not None
        assert b"Listening" in proc.stderr.readline()
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
            for kind, length in ((1, 753), (2, 1285), (6, 1352), (3, 45)):
                packet = bytearray(length)
                struct.pack_into("<H5B", packet, 0, 2025, 25, 1, 1, 1, kind)
                if kind == 2:
                    packet[62] = 1
                elif kind == 6:
                    struct.pack_into("<H", packet, 29, 270)
                elif kind == 3:
                    packet[29:33] = b"SEND"
                sender.sendto(packet, ("127.0.0.1", port))
        stdout, stderr = proc.communicate(timeout=6)
        assert proc.returncode == 0, stderr
        result = json.loads(stdout)
        assert result["received"] == 4 and result["dropped"] == 0
    with Store(path) as db:
        assert db.summary(1)["metadata"]["reason"] == "session_end"
        assert next(db.samples(1, 1))["speed_kmh"] == 270
    assert not list(tmp_path.glob("*.f1cap"))
