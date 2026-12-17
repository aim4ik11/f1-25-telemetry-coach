"""Lossless diagnostic captures and deterministic replay without a wall clock."""

from io import BytesIO

import pytest

from telemetry_coach.capture import Datagram, read_capture, replay, write_capture


def test_stream_round_trip_preserves_bytes_duplicates_and_nanoseconds() -> None:
    packets = [
        Datagram(0, b""),
        Datagram(5, b"\xff\x00"),
        Datagram(5, b"\xff\x00"),
        Datagram(2**53 + 1, bytes(range(256)) * 250),
    ]
    stream = BytesIO()
    assert write_capture(stream, iter(packets)) == len(packets)
    for _ in range(2):
        stream.seek(0)
        assert list(replay(read_capture(stream), speed=0)) == packets


def test_invalid_capture_never_silently_truncates_a_record() -> None:
    stream = BytesIO()
    write_capture(stream, [Datagram(100, b"body")])
    data = stream.getvalue()
    for bad in (b"", data[:2], data[:-1], data + b"\x00"):
        with pytest.raises(ValueError):
            list(read_capture(BytesIO(bad)))
    # Flip a bit in each field, including the timestamp and checksum.
    for index in range(len(data)):
        corrupted = bytearray(data)
        corrupted[index] ^= 1
        with pytest.raises(ValueError):
            list(read_capture(BytesIO(corrupted)))


@pytest.mark.parametrize(
    "packets",
    [
        [Datagram(-1, b"x")],
        [Datagram(10, b"x"), Datagram(9, b"y")],
        [Datagram(0, bytes(65536))],
    ],
)
def test_invalid_datagrams_are_not_encodable(packets: list[Datagram]) -> None:
    with pytest.raises(ValueError):
        write_capture(BytesIO(), packets)


@pytest.mark.parametrize("speed", [1.0, 2.0, 10.0])
def test_replay_preserves_timeline_across_loss_and_processing_delay(speed: float) -> None:
    packets = [Datagram(i * 1_000_000_000, bytes([i])) for i in range(5)]
    now = 5.0

    def advance(seconds: float) -> None:
        nonlocal now
        assert seconds >= 0
        now += seconds

    emitted = []
    times = []
    for packet in replay(packets, speed=speed, drop_every=2, clock=lambda: now, sleep=advance):
        emitted.append(packet)
        times.append(now)
        advance(0.01)
    assert emitted == packets[::2]
    assert times == pytest.approx([5, 5 + 2 / speed, 5 + 4 / speed])


def test_step_waits_once_before_each_emitted_packet() -> None:
    packets = [Datagram(0, b"a"), Datagram(10**9, b"b")]
    events: list[bytes] = []
    for packet in replay(
        packets,
        step=lambda: events.append(b"step"),
        sleep=lambda _: pytest.fail("No timed delays in step mode"),
    ):
        events.append(packet.data)
    assert events == [b"step", b"a", b"step", b"b"]


@pytest.mark.parametrize("speed", [-1.0, float("inf"), float("nan")])
def test_reject_invalid_speed(speed: float) -> None:
    with pytest.raises(ValueError):
        list(replay([Datagram(0, b"a")], speed=speed))


def test_reject_negative_drop_interval() -> None:
    with pytest.raises(ValueError):
        list(replay([Datagram(0, b"a")], drop_every=-1))


def test_empty_capture_is_complete_but_missing_footer_is_an_error() -> None:
    stream = BytesIO()
    assert write_capture(stream, []) == 0
    assert list(read_capture(BytesIO(stream.getvalue()))) == []
    with pytest.raises(ValueError):
        list(read_capture(BytesIO(stream.getvalue()[:8])))
