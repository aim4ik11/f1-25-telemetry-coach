"""Synthetic checks for capture-scoped macOS idle sleep protection."""

import asyncio
import queue
import struct
from collections.abc import Callable
from pathlib import Path
from typing import BinaryIO
from unittest.mock import Mock

import pytest

from telemetry_coach import cli, live, power
from telemetry_coach.capture import Datagram, read_capture, write_capture


@pytest.fixture
def process(monkeypatch: pytest.MonkeyPatch) -> Mock:
    monkeypatch.setattr(power.sys, "platform", "darwin")
    monkeypatch.setattr(power.os, "getpid", lambda: 12345)
    child = Mock()
    child.poll.return_value = None
    spawn = Mock(return_value=child)
    monkeypatch.setattr(power.subprocess, "Popen", spawn)
    return spawn


def test_guard_is_idempotent_and_releases_on_exception(process: Mock) -> None:
    child = process.return_value
    with pytest.raises(RuntimeError, match="capture failed"), power.SleepGuard() as guard:
        guard.set_active(False)
        process.assert_not_called()
        guard.set_active(True)
        guard.set_active(True)
        process.assert_called_once()
        assert process.call_args.args[0] == ["/usr/bin/caffeinate", "-i", "-w", "12345"]
        assert process.call_args.kwargs["start_new_session"] is True
        raise RuntimeError("capture failed")
    child.terminate.assert_called_once()
    child.wait.assert_called()


def test_guard_starts_again_after_release(process: Mock) -> None:
    with power.SleepGuard() as guard:
        guard.set_active(True)
        guard.set_active(False)
        guard.set_active(False)
        assert process.return_value.terminate.call_count == 1
        guard.set_active(True)
        assert process.call_count == 2
    assert process.return_value.terminate.call_count == 2


def test_guard_is_noop_off_macos(process: Mock, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(power.sys, "platform", "linux")
    with power.SleepGuard() as guard:
        guard.set_active(True)
    process.assert_not_called()


def test_caffeinate_unavailable_is_nonfatal(process: Mock) -> None:
    process.side_effect = FileNotFoundError("caffeinate unavailable")
    with power.SleepGuard() as guard:
        guard.set_active(True)
        guard.set_active(False)
    process.assert_called()


def test_record_protects_bound_capture_until_failure(
    process: Mock, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sock = Mock()
    sock.__enter__ = Mock(return_value=sock)
    sock.__exit__ = Mock(return_value=False)
    monkeypatch.setattr(cli.socket, "socket", Mock(return_value=sock))

    def fail_record(*args: object) -> tuple[int, int]:
        sock.bind.assert_called_once()
        process.assert_called_once()
        process.return_value.terminate.assert_not_called()
        raise OSError("capture failed")

    monkeypatch.setattr(cli, "record", fail_record)
    assert cli.main(["record", str(tmp_path / "session.f1cap")]) != 0
    process.return_value.terminate.assert_called_once()


def data(kind: int, uid: int = 555, event: bytes = b"") -> bytes:
    sizes = {1: 753, 3: 45, 6: 1352}
    return (struct.pack("<H5BQfIIBB", 2025, 25, 1, 0, 1, kind, uid, 0, 0, 0, 0, 255) + event).ljust(
        sizes[kind], b"\x00"
    )


def test_live_standby_idle_reconnect_and_end(
    process: Mock, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async def check() -> None:
        clock = 0
        monkeypatch.setattr(live.time, "monotonic_ns", lambda: clock * 1_000_000_000)
        worker = live.Ingest(
            lambda _: None, tmp_path / "live.sqlite", None, lambda db: db.profile()
        )
        child = process.return_value

        def receive(timeout: float) -> Datagram:
            nonlocal clock
            clock, payload, starts, stops = next(steps)
            assert process.call_count == starts
            assert child.terminate.call_count == stops
            if payload is None:
                raise queue.Empty
            if payload == b"stop":
                worker.stop()
                raise queue.Empty
            return Datagram(clock * 1_000_000_000, payload)

        steps = iter(
            [
                (1, b"junk", 0, 0),
                (2, data(6), 0, 0),
                (3, data(1), 0, 0),
                (20, data(6), 1, 0),
                (35, data(6, uid=999), 1, 0),
                (49, b"junk", 1, 0),
                (50, struct.pack("<H", 2024).ljust(753, b"\0"), 1, 0),
                (52, data(6), 1, 1),
                (53, data(3, event=b"SEND"), 2, 1),
                (54, data(1, uid=556), 2, 2),
                (85, None, 3, 2),
                (86, data(6, uid=556), 3, 3),
                (87, b"stop", 4, 3),
            ]
        )
        monkeypatch.setattr(worker.pending, "get", receive)
        worker.run()
        assert child.terminate.call_count == 4

    asyncio.run(check())


def test_simulation_never_acquires_guard(process: Mock, tmp_path: Path) -> None:
    path = tmp_path / "simulation.f1cap"
    with path.open("wb") as stream:
        write_capture(stream, [Datagram(0, data(1)), Datagram(1, data(6))])

    async def check() -> None:
        worker = live.Ingest(
            lambda _: None, tmp_path / "simulation.sqlite", path, lambda db: db.profile()
        )
        worker.subscribed.set()
        worker.run()
        process.assert_not_called()

    asyncio.run(check())


@pytest.mark.parametrize("idle", [False, True])
def test_record_continues_when_caffeinate_exits(
    process: Mock,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    idle: bool,
) -> None:
    sock = Mock()
    sock.__enter__ = Mock(return_value=sock)
    sock.__exit__ = Mock(return_value=False)
    monkeypatch.setattr(cli.socket, "socket", Mock(return_value=sock))
    clock = 0.0
    monkeypatch.setattr(cli.time, "monotonic", lambda: clock)
    packets = [Datagram(i, data(6)) for i in range(3)]

    def capture(
        sock: object,
        stream: BinaryIO,
        stop: object,
        duration: float,
        observe: Callable[[Datagram], None],
        check_idle: Callable[[], None],
    ) -> tuple[int, int]:
        nonlocal clock
        process.assert_called_once()
        observe(packets[0])
        clock = 1.1
        process.return_value.poll.return_value = 1
        if idle:
            check_idle()
        else:
            observe(packets[1])
        assert capsys.readouterr().err.count("Unable to prevent macOS idle sleep") == 1
        clock = 3.0
        check_idle()
        observe(packets[2])
        process.assert_called_once()
        return write_capture(stream, packets), 0

    monkeypatch.setattr(cli, "record", capture)
    path = tmp_path / "session.f1cap"
    assert cli.main(["record", str(path)]) == 0
    with path.open("rb") as stream:
        assert list(read_capture(stream)) == packets
    assert "Unable to prevent macOS idle sleep" not in capsys.readouterr().err
