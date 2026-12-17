"""Streaming, versioned storage and playback of raw F1 UDP datagrams."""

import math
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from struct import Struct
from typing import BinaryIO
from zlib import crc32

_MAGIC = b"F1CAP\x01\r\n"
_HEADER = Struct("<QH")
_CHECKSUM = Struct("<I")
_MAX_PAYLOAD = 65_507  # Largest UDP payload in an IPv4 packet.
_END = 0xFFFF  # Reserved length. The timestamp field carries the final packet count.


@dataclass(frozen=True, slots=True)
class Datagram:
    elapsed_ns: int
    data: bytes


def _write(stream: BinaryIO, data: bytes) -> None:
    if stream.write(data) != len(data):
        raise OSError("Incomplete capture write")


def _read(stream: BinaryIO, size: int) -> bytes:
    data = stream.read(size)
    if len(data) != size:
        raise ValueError("Truncated capture")
    return data


def write_capture(stream: BinaryIO, packets: Iterable[Datagram]) -> int:
    """Write one complete capture to a buffered binary stream, leaving it open."""
    _write(stream, _MAGIC)
    count = 0
    previous_ns = 0
    for packet in packets:
        if not previous_ns <= packet.elapsed_ns < 1 << 64:
            raise ValueError(f"Invalid timestamp at packet {count + 1}")
        if len(packet.data) > _MAX_PAYLOAD:
            raise ValueError(f"Oversized datagram at packet {count + 1}")
        record = _HEADER.pack(packet.elapsed_ns, len(packet.data)) + packet.data
        _write(stream, record + _CHECKSUM.pack(crc32(record)))
        previous_ns = packet.elapsed_ns
        count += 1
    footer = _HEADER.pack(count, _END)
    _write(stream, footer + _CHECKSUM.pack(crc32(footer)))
    return count


def read_capture(stream: BinaryIO) -> Iterator[Datagram]:
    """Verify each datagram before yielding it and check the footer on exhaustion."""
    if _read(stream, len(_MAGIC)) != _MAGIC:
        raise ValueError("Invalid capture signature or unsupported version")
    previous_ns = 0
    count = 0
    while True:
        header = _read(stream, _HEADER.size)
        timestamp, length = _HEADER.unpack(header)
        if length == _END:
            if _read(stream, _CHECKSUM.size) != _CHECKSUM.pack(crc32(header)) or timestamp != count:
                raise ValueError("Invalid capture footer")
            if stream.read(1):
                raise ValueError("Trailing bytes after capture footer")
            return
        if length > _MAX_PAYLOAD:
            raise ValueError(f"Invalid datagram size at packet {count + 1}")
        data = _read(stream, length)
        if _read(stream, _CHECKSUM.size) != _CHECKSUM.pack(crc32(data, crc32(header))):
            raise ValueError(f"Checksum mismatch at packet {count + 1}")
        if timestamp < previous_ns:
            raise ValueError(f"Decreasing timestamp at packet {count + 1}")
        previous_ns = timestamp
        count += 1
        yield Datagram(timestamp, data)


def replay(
    packets: Iterable[Datagram],
    *,
    speed: float = 1.0,
    drop_every: int = 0,
    step: Callable[[], None] | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> Iterator[Datagram]:
    """Keep the original timeline across drops. Step overrides pacing, zero speed skips waits."""
    if not math.isfinite(speed) or speed < 0:
        raise ValueError("Replay speed must be finite and nonnegative")
    if drop_every < 0:
        raise ValueError("Drop interval must be nonnegative")

    origin_ns: int | None = None
    started = 0.0
    for index, packet in enumerate(packets, 1):
        if drop_every and index % drop_every == 0:
            continue
        if step is not None:
            step()
        elif speed:
            if origin_ns is None:
                origin_ns = packet.elapsed_ns
                started = clock()
            else:
                # Absolute deadlines account for time spent decoding preceding packets.
                offset_s = (packet.elapsed_ns - origin_ns) / 1_000_000_000 / speed
                remaining = offset_s - (clock() - started)
                if remaining > 0:
                    sleep(remaining)
        yield packet
